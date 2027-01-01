# -*- coding: utf-8 -*-
"""处理流水线：下载后按依赖就绪并行执行音频、字幕转写、说话人分离、共享抽帧、
画面文字转写与画面语义转写。

并行规则：音频提取与共享抽帧可同时跑；字幕转写/说话人分离等音频就绪后启动，
画面文字转写/画面语义转写等共享帧就绪后启动。本地字幕转写、说话人分离与画面
文字转写共用任务内 CPU 许可，同一时刻只有一个真正占用 CPU；云端字幕转写是
网络提交/轮询，画面语义转写是网络请求，二者都不取许可，可与本地计算重叠。
云端字幕转写失败回退本地时重新取得同一许可，回退后的本地转写仍不与画面文字
转写重叠。有音轨的实况图片在主视频/图片模块之后逐段独立抽音频并调用同一
字幕转写入口，字幕挂在对应动图素材上，idx 全局顺延。
"""
import json
import inspect
import logging
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (BASE, os.path.dirname(os.path.abspath(__file__))):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import bili_tools
import control
import db
import events
import metadata
import asr_config
import runtime_paths
import content_assets
from asr_backends import ASRError, ASRConfigError, ASRCancelled, transcribe
import ocr_frames
import vision_understanding
import speaker_names

try:                                    # 可选依赖：缺失时仍可正常跑流水线
    import model_manager
except Exception:                       # pragma: no cover - 仅极端打包环境
    model_manager = None

log = logging.getLogger(__name__)

# 记录导入时的默认根目录：测试会 patch pipeline.BASE / CONFIG_PATH，
# 只有未被 patch 时才走 runtime_paths（冻结模式下的用户数据目录）。
_DEFAULT_BASE = os.path.abspath(BASE)


def _base_overridden():
    return os.path.abspath(BASE) != _DEFAULT_BASE


def _program_dir():
    return os.path.abspath(BASE) if _base_overridden() else runtime_paths.PROGRAM_DIR


def _data_dir():
    return os.path.abspath(BASE) if _base_overridden() else runtime_paths.DATA_DIR


def _repo_path(*parts):
    """项目/打包资源路径；测试 patch BASE 后仍按 BASE 解析。"""
    return os.path.join(_program_dir(), *parts)


def _work_dir(vid=None):
    base = os.path.join(_data_dir(), "work")
    return os.path.join(base, vid) if vid else base


def _config_path():
    if (_DEFAULT_CONFIG_PATH
            and os.path.abspath(CONFIG_PATH) != os.path.abspath(_DEFAULT_CONFIG_PATH)):
        return CONFIG_PATH
    if _base_overridden():
        return os.path.join(os.path.abspath(BASE), "config.json")
    return runtime_paths.config_path()


def _config_example_path():
    if (_DEFAULT_CONFIG_EXAMPLE_PATH
            and os.path.abspath(CONFIG_EXAMPLE_PATH) != os.path.abspath(
                _DEFAULT_CONFIG_EXAMPLE_PATH)):
        return CONFIG_EXAMPLE_PATH
    if _base_overridden():
        return os.path.join(os.path.abspath(BASE), "config.example.json")
    return runtime_paths.program_path("config.example.json")


def _resolve_model_path(value, cfg=None):
    """解析说话人模型路径：``models/...`` 必须落到实际模型根目录。

    冻结模式的模型根目录是 ``DATA_DIR/cache/models``（runtime_paths.MODELS_DIR），
    与 ``_models_dir(cfg)``、模型下载接口一致；直接按 DATA_DIR 拼接会去找
    DATA_DIR/models/diarization 而报 segmentation.onnx 不存在。配置文件里的
    历史相对路径（DATA_DIR 下）仍作兼容回退。
    """
    value = str(value or "")
    if os.path.isabs(value):
        return value
    normalized = value.replace("\\", "/")
    if normalized in ("models", "") or normalized.startswith("models/"):
        rest = normalized[len("models"):].lstrip("/")
        base = _models_dir(cfg or {})
        rebased = os.path.join(base, *rest.split("/")) if rest else base
        if os.path.exists(rebased):
            return rebased
        legacy = os.path.join(_data_dir(), value)
        if os.path.exists(legacy):
            return legacy
        return rebased
    return os.path.join(_data_dir(), value)


def _models_dir(cfg):
    raw = (cfg.get("paths") or {}).get("models") or "models"
    if os.path.isabs(raw):
        return raw
    normalized = raw.replace("\\", "/").strip("/")
    if normalized in ("models", ""):
        if _base_overridden():
            return os.path.join(os.path.abspath(BASE), "models")
        return runtime_paths.models_dir()
    return os.path.join(_data_dir(), raw)


class _Canceled(Exception):
    """任务在暂停/排队期间被删除，安全退出流水线。"""


class _Paused(BaseException):
    """协作式暂停：让出唯一 worker，不阻塞队列。

    继承 BaseException 是有意为之：ASR 段回调出错会被 asr_backends 包装成
    ASRError（段落没落库即整体字幕转写失败，且不触发云端→本地回退），只有
    BaseException 才能让暂停从回调里逃逸，不被误判为字幕转写失败。
    """


def _checkpoint(vid):
    """协作式暂停检查点：任务被删除则取消（优先），暂停则让出 worker。"""
    if not db.get(vid):
        raise _Canceled()
    if control.is_paused(vid):
        raise _Paused()


class _Timings(dict):
    """阶段计时表：并行模块各自写入时用自身锁串行，JSON 序列化不会撞上并发修改。"""

    def __init__(self):
        super().__init__()
        self.lock = threading.Lock()


def _set_timing(timings, name, ms):
    lock = getattr(timings, "lock", None)
    if lock is None:
        timings[name] = ms
        return
    with lock:
        timings[name] = ms


def _dump_timings(timings):
    lock = getattr(timings, "lock", None)
    if lock is None:
        return json.dumps(timings, ensure_ascii=False)
    with lock:
        return json.dumps(timings, ensure_ascii=False)


@contextmanager
def _stage_timer(vid, timings, name):
    started = time.monotonic()
    try:
        yield
    finally:
        _set_timing(timings, name, max(0, round((time.monotonic() - started) * 1000)))
        db.update(vid, stage_timings=_dump_timings(timings))


class _CpuGate:
    """任务内 CPU 重模块许可：同一时刻只允许一个本地计算模块占用 CPU。

    取许可的是本地字幕转写、说话人分离（独立子进程，但同样吃满 CPU）和
    画面文字转写：三者并行只会互相抢核，合起来并不比串行快。云端字幕转写的
    网络提交/轮询与画面语义转写的网络请求都不取许可，可与本地计算重叠；云端
    字幕转写失败回退本地时，回退段通过 local_context 钩子重新取得同一许可，
    因此回退后的本地 ASR 仍不会与画面文字转写重叠。

    许可只属于一个任务（process 内新建），不同任务之间互不阻塞。
    """

    def __init__(self):
        self._sem = threading.BoundedSemaphore(1)

    def acquire(self, should_stop=None, poll=0.1):
        """取许可；排队期间轮询 should_stop，命中则放弃并返回 False。

        取到后再确认一次：许可恰好在暂停瞬间释放时，不能把模块放进去执行。
        """
        return self.acquire_wait(should_stop, poll)[0]

    def acquire_wait(self, should_stop=None, poll=0.1):
        """取许可并返回 (是否取到, 真实排队毫秒)。

        只有真正在信号量上排队时才返回等待毫秒；空闲时返回 (True, None)，
        调用方可据此区分“没排队”和“排了 0ms”。等待只统计信号量阻塞，
        不含 should_stop 检查等周边开销。
        """
        if should_stop and should_stop():
            return False, None
        if self._sem.acquire(blocking=False):
            if should_stop and should_stop():
                self._sem.release()
                return False, None
            return True, None
        started = time.monotonic()
        while True:
            if should_stop and should_stop():
                return False, None
            if self._sem.acquire(timeout=poll):
                waited_ms = max(0, round((time.monotonic() - started) * 1000))
                if should_stop and should_stop():
                    self._sem.release()
                    return False, None
                return True, waited_ms

    def release(self):
        self._sem.release()

    @contextmanager
    def hold(self, should_stop=None):
        """持许可执行；未取到（任务已暂停/删除）时 yield False，由调用方收尾。"""
        if not self.acquire(should_stop):
            yield False
            return
        try:
            yield True
        finally:
            self.release()


class _ResourceGates:
    """双资源门控：分离 CPU 锁与 GPU 锁。

    - GPU ASR（CUDA）持 gpu_gate，不再阻塞 CPU OCR 或 CPU 说话人分离；
    - GPU OCR（CUDA）同持 gpu_gate，与 GPU ASR 串行保护 8 GB 显存防 OOM，
      但与 CPU 说话人分离并发重叠；
    - CPU ASR / CPU OCR / 说话人分离共用 cpu_gate，保持原有 CPU 互斥契约。
    """

    def __init__(self):
        self.cpu = _CpuGate()
        self.gpu = _CpuGate()


def _resolve_local_asr_device(asr_cfg):
    """预判本地 ASR 是否将运行在 CUDA GPU 上（返回 'cuda' 或 'cpu'）。"""
    local_cfg = dict((asr_cfg or {}).get("local") or {})
    setting = None
    try:
        setting = db.get_setting("asr_device", None)
    except Exception:
        setting = None
    requested = str(setting or local_cfg.get("asr_device")
                    or local_cfg.get("device") or "auto").strip().lower()
    if requested == "cpu":
        return "cpu"
    try:
        import asr_backends as _ab
        if _ab.probe_cuda().get("available"):
            return "cuda"
    except Exception:
        pass
    return "cpu"


def _resolve_ocr_device(ocr_cfg):
    try:
        fn = getattr(ocr_frames, "probe_ocr_device", None)
        if callable(fn):
            info = fn(ocr_cfg)
            if isinstance(info, dict) and info.get("device") in ("cuda", "cpu"):
                return info["device"]
    except Exception:
        pass
    return "cpu"


def _mark_abandoned(vid, status_field, setter, abandoned_statuses=("running",)):
    """中止流水线时把仍停在等待/运行态的模块落为 cancelled。

    这些模块的结果不会再落库，留着 running（或等许可时的 pending）会让前端
    一直显示“处理中/等待中”。默认只处理 running；OCR 在等许可期间保持
    pending，因此它的调用方要显式传入 ("pending", "running")。
    """
    row = db.get(vid) or {}
    if row.get(status_field) in abandoned_statuses:
        setter(vid, "cancelled")


_OCR_ABANDONED_STATUSES = ("pending", "running")


def _frames_cancelled(exc):
    """共享抽帧在暂停/删除时抛出的 _Cancelled（不能当成抽帧失败降级）。"""
    cancelled = getattr(ocr_frames, "_Cancelled", None)
    return cancelled is not None and isinstance(exc, cancelled)


@contextmanager
def _abandon_modules_on_yield(abort, vid, ocr_on, vision_on):
    """流水线让出（_Paused/_Canceled）时，把仍在等待/运行的本轮模块落为 cancelled。

    暂停可能发生在任意检查点（音频就绪、共享帧出错等），此时 OCR/画面语义可能
    还停在 pending；取消信号已经发出，不能让这些模块的状态悬空。
    """
    try:
        yield
    except (_Paused, _Canceled):
        abort.set()
        if ocr_on:
            _mark_abandoned(vid, "ocr_status", _set_ocr_status, _OCR_ABANDONED_STATUSES)
        if vision_on:
            _mark_abandoned(vid, "vision_status", _set_vision_status,
                            _OCR_ABANDONED_STATUSES)
        raise


def _real_number(value):
    """只接受真实非负有限数字（排除 bool/NaN/负数）；非法值返回 None，不补造。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    rounded = int(round(value))
    return rounded if rounded >= 0 else None


def _ocr_progress_event(vid, progress):
    """把 run_ocr 的 on_progress 汇报原样转成 SSE；缺失字段不补造。

    run_ocr 汇报的键名以 frames_total/frames_done/frames_reused 为准，
    同时兼容 done/reused/reused_frames 几种写法。
    """
    if not isinstance(progress, dict):
        return None
    event = {"type": "ocr_progress", "id": vid}
    pairs = (
        ("frames_total", progress.get("frames_total")),
        ("frames_done", progress.get("frames_done", progress.get("done"))),
        ("frames_reused", progress.get(
            "frames_reused", progress.get("reused", progress.get("reused_frames")))),
    )
    for name, raw in pairs:
        value = _real_number(raw)
        if value is not None:
            event[name] = value
    return event if len(event) > 2 else None


_OCR_METRIC_KEYS = (
    ("init_ms", "ocr_init_ms"),
    ("inference_ms", "ocr_inference_ms"),
    ("frames_reused", "ocr_reused_frames"),
    ("reused_frames", "ocr_reused_frames"),
    ("engines_initialized", "ocr_engines_initialized"),
    ("frames_total", "ocr_frames_total"),
    ("frames_done", "ocr_frames_done"),
)


def _accepts_keyword(fn, name):
    """目标可调用对象是否显式声明了该关键字参数（用于可选回调的兼容调用）。"""
    try:
        params = inspect.signature(fn).parameters
        return name in params
    except (TypeError, ValueError):
        return False


def _accepts_keyword_or_varkw(fn, name):
    """目标可调用对象声明了该关键字参数或接受 **kwargs（兼容 mock.patch side_effect）。"""
    target = fn
    side_effect = getattr(fn, "side_effect", None)
    if callable(side_effect):
        target = side_effect
    try:
        params = inspect.signature(target).parameters.values()
        return any(p.name == name or p.kind == inspect.Parameter.VAR_KEYWORD
                   for p in params)
    except (TypeError, ValueError):
        return False


def _record_ocr_metrics(timings, result):
    """把 run_ocr 汇报的真实耗时/复用指标落到独立计时键；缺失不写占位。"""
    if not isinstance(result, dict):
        return
    for source, target in _OCR_METRIC_KEYS:
        value = _real_number(result.get(source))
        if value is not None:
            _set_timing(timings, target, value)
    if result.get("device") in ("cuda", "cpu"):
        _set_timing(timings, "ocr_gpu", 1 if result["device"] == "cuda" else 0)
    det_side = _real_number(result.get("det_limit_side_len"))
    if det_side is not None:
        _set_timing(timings, "ocr_det_side", det_side)
    wms = result.get("filtered_watermarks")
    if isinstance(wms, list) and len(wms) > 0:
        _set_timing(timings, "ocr_watermarks_filtered", len(wms))


def _record_asr_metrics(timings, asr_result):
    """仅当 ASR 返回真实 meta 时记录轻量运行指标（全部为非负整数），缺失不写占位。"""
    if not isinstance(asr_result, dict):
        return
    meta = asr_result.get("meta")
    if not isinstance(meta, dict):
        return
    dev = meta.get("device")
    if dev in ("cuda", "cpu"):
        _set_timing(timings, "asr_gpu", 1 if dev == "cuda" else 0)
    bs = _real_number(meta.get("batch_size"))
    if meta.get("batched") and bs is not None and bs > 0:
        _set_timing(timings, "asr_batch_size", bs)
    chunks = _real_number(meta.get("chunk_count"))
    if meta.get("chunked") and chunks is not None and chunks > 1:
        _set_timing(timings, "doubao_chunks", chunks)


def _append_warning(vid, message):
    """追加非致命任务提示（不覆盖先前的回退/跳过警告），自动去重并限长。"""
    text = str(message or "").strip()
    if not text:
        return ""
    try:
        current = str((db.get(vid) or {}).get("error") or "").strip()
    except Exception:
        current = ""
    if current:
        parts = [p.strip() for p in current.split("；") if p.strip()]
        if text not in parts:
            parts.append(text)
        combined = "；".join(parts)[:500]
    else:
        combined = text[:500]
    try:
        db.update(vid, error=combined)
    except Exception:
        pass
    return combined


class _ProgressTracker:
    """按已启用模块动态加权推进 30%→90% 进度，避免 GPU ASR 完成后假死在 70% 或无 ASR 死锁 40%。"""

    def __init__(self, vid, weights, base=30, span=60):
        self.vid = vid
        self.base = base
        self.span = span
        self.weights = {k: float(w) for k, w in weights.items() if w > 0}
        self.total_weight = sum(self.weights.values()) or 1.0
        self.fractions = {k: 0.0 for k in self.weights}
        self.last_pct = base
        self._lock = threading.Lock()

    def set(self, key, fraction, stage=None, publish=True):
        with self._lock:
            if key in self.weights:
                f = max(0.0, min(1.0, float(fraction)))
                if f > self.fractions[key]:
                    self.fractions[key] = f
            done_w = sum(self.weights[k] * self.fractions[k] for k in self.weights)
            pct = self.base + int(round(self.span * (done_w / self.total_weight)))
            pct = max(self.last_pct, min(self.base + self.span, pct))
            self.last_pct = pct
        if stage:
            try:
                db.update(self.vid, progress=pct, stage=str(stage)[:300])
            except Exception:
                pass
            if publish:
                events.publish(self.vid, {"type": "progress", "stage": str(stage)[:300],
                                          "progress": pct})
        elif publish:
            try:
                db.update(self.vid, progress=pct)
            except Exception:
                pass
            events.publish(self.vid, {"type": "progress", "progress": pct})
        return pct

    def current(self):
        with self._lock:
            return self.last_pct


def _set_ocr_status(vid, status, error=None):
    db.update(vid, ocr_status=status, ocr_error=error or None)
    events.publish(vid, {"type": "ocr_status", "id": vid,
                         "status": status, "error": error or ""})


def _set_vision_status(vid, status, error=None):
    db.update(vid, vision_status=status, vision_error=error or None)
    events.publish(vid, {"type": "vision_status", "id": vid,
                         "status": status, "error": error or ""})


def _measure(timings, name, fn):
    started = time.monotonic()
    try:
        return fn()
    finally:
        _set_timing(timings, name, max(0, round((time.monotonic() - started) * 1000)))


CONFIG_PATH = os.path.join(BASE, "config.json")
CONFIG_EXAMPLE_PATH = os.path.join(BASE, "config.example.json")
_DEFAULT_CONFIG_PATH = CONFIG_PATH
_DEFAULT_CONFIG_EXAMPLE_PATH = CONFIG_EXAMPLE_PATH
PY = sys.executable
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # Windows 下不弹黑窗


class ConfigError(RuntimeError):
    """配置文件缺失或损坏：消息直接作为任务失败原因展示给用户。"""


def load_config():
    """读取运行配置；缺 config.json 时回退 config.example.json。

    配置文件损坏时抛出带中文说明的 ConfigError，而不是把
    FileNotFoundError/JSONDecodeError 抛给每个任务。
    """
    path = _config_path()
    example = _config_example_path()
    if not os.path.isfile(path):
        if not os.path.isfile(example):
            raise ConfigError(
                f"缺少配置文件：{os.path.basename(path)} 与 "
                f"{os.path.basename(example)} 均不存在，请恢复默认配置后重试")
        path = example
    name = os.path.basename(path)
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except json.JSONDecodeError as exc:
        raise ConfigError(
            f"配置文件 {name} 不是合法的 JSON（第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}），"
            "请修正 JSON 格式后重试") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"配置文件 {name} 不是 UTF-8 编码，请转存为 UTF-8 后重试") from exc
    except OSError as exc:
        raise ConfigError(f"无法读取配置文件 {name}：{exc}") from exc
    if not isinstance(cfg, dict):
        raise ConfigError(f"配置文件 {name} 的内容必须是 JSON 对象")
    return cfg


# 第2批-2：detect_platform 统一用 metadata.detect_platform（规则更全、大小写安全）
# 调用方：main.py 与下方 download 均直接使用 metadata.detect_platform


def _taskkill_tree(proc, hard=False):
    """Windows：终止整个进程树（抖音浏览器 Edge 子进程也会被清理）。

    taskkill 返回非零（进程已退出、权限不足等）同样视为失败，必须退回
    单进程 terminate/kill，避免调用方误以为进程树已清理而留下孤儿。
    """
    if proc.poll() is not None:
        return
    cmd = ["taskkill", "/PID", str(proc.pid), "/T"]
    if hard:
        cmd.append("/F")
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=10,
                                creationflags=_CREATE_NO_WINDOW)
        if result.returncode == 0:
            return
    except (OSError, subprocess.SubprocessError):
        pass
    # taskkill 不可用/失败：退回单进程终止，尽量不残留
    try:
        if hard:
            proc.kill()
        else:
            proc.terminate()
    except OSError:
        pass


def _stop_process(proc, hard=False, kill_tree=False):
    if kill_tree:
        _taskkill_tree(proc, hard=hard)
    else:
        try:
            if hard:
                proc.kill()
            else:
                proc.terminate()
        except OSError:
            pass


def run(cmd, timeout=1800, checkpoint=None, kill_tree=False, on_stdout=None):
    """可轮询执行外部命令，保留 subprocess.run 的 argv/returncode/stdout/stderr/timeout 契约。

    checkpoint 每次轮询调用；任何异常（含 _Paused/_Canceled 与意外错误）都先
    terminate→wait→kill 收尾再原样抛出。kill_tree=True 时（抖音浏览器）用
    taskkill /T 终止整个进程树，taskkill 非零退出再退回单进程清理，避免 Edge/profile 残留。
    on_stdout 在子进程 stdout 每行到达时调用，用于登录等需要即时展示的状态。
    """
    popen_kw = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE,
                "text": True, "encoding": "utf-8", "errors": "ignore"}
    if os.name == "nt":
        popen_kw["creationflags"] = _CREATE_NO_WINDOW
    proc = subprocess.Popen(cmd, **popen_kw)

    stdout_buf, stderr_buf = [], []

    def _drain(stream, buf, callback=None):
        try:
            for line in stream:
                buf.append(line)
                if callback:
                    try:
                        callback(line)
                    except Exception:
                        pass
        except (OSError, ValueError):
            pass

    threads = [
        threading.Thread(target=_drain, args=(proc.stdout, stdout_buf, on_stdout), daemon=True),
        threading.Thread(target=_drain, args=(proc.stderr, stderr_buf), daemon=True),
    ]
    for t in threads:
        t.start()

    def _output():
        return "".join(stdout_buf), "".join(stderr_buf)

    def _terminate():
        """terminate → wait → kill 收尾；任何需要放弃子进程的路径都走这里。"""
        _stop_process(proc, hard=False, kill_tree=kill_tree)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _stop_process(proc, hard=True, kill_tree=kill_tree)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass

    deadline = time.time() + timeout
    try:
        while proc.poll() is None:
            if checkpoint:
                checkpoint()
            if time.time() > deadline:
                _stop_process(proc, hard=True, kill_tree=kill_tree)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
                out, err = _output()
                raise subprocess.TimeoutExpired(cmd, timeout, output=out, stderr=err)
            time.sleep(0.2)
        for t in threads:
            t.join(timeout=5)
        out, err = _output()
        return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
    except subprocess.TimeoutExpired:
        raise                            # 超时分支已自行 terminate/kill
    except (_Paused, _Canceled):
        _terminate()
        raise
    except BaseException:
        # checkpoint 抛出的非取消异常、KeyboardInterrupt 等同样不能留下孤儿进程
        _terminate()
        raise


def probe_duration(path):
    p = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path], 60)
    try:
        return float(p.stdout.strip())
    except ValueError:
        return 0.0


def probe_streams(path):
    p = run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", path], 60)
    try:
        return json.loads(p.stdout).get("streams", [])
    except Exception:
        return []


def has_audio_track(path):
    streams = probe_streams(path)
    return not streams or any(s.get("codec_type") == "audio" for s in streams)


# 纯音频扩展名：即使 ffprobe 不可用也能明确判定没有视频画面。
PURE_AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg",
                   ".opus", ".wma"}
# 这些容器即使当前只探测到音轨，也可能是尚未抽到视频轨的视频容器；
# 为兼容历史行为（测试以 .mp4 + 纯音轨模拟正常视频），不据此判定纯音频。
VIDEO_CONTAINER_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".flv", ".ts",
                        ".webm", ".wmv", ".m4v", ".3gp"}
PURE_AUDIO_REASON = "纯音频模式（无视频画面）"


def has_video_track(path):
    """是否存在真实视频轨（排除 mp3/m4a 内嵌的 attached_pic 封面图）。"""
    streams = probe_streams(path)
    for stream in streams:
        if (stream.get("codec_type") == "video"
                and not stream.get("attached_pic")
                and not (stream.get("disposition") or {}).get("attached_pic")):
            return True
    return False


def _is_pure_audio_media(path):
    """是否应进入纯音频模式。

    只有两种证据成立时才跳过抽帧/OCR/画面语义：
    - 文件扩展名属于纯音频扩展名；
    - ffprobe 明确探测到音频轨且没有任何非 attached_pic 视频轨，同时扩展名
      不是视频容器（避免把 .mp4 的临时音轨探测结果误判为纯音频）。
    ffprobe 返回空列表时保持原有视频处理路径，绝不误判。
    """
    ext = os.path.splitext(path or "")[1].lower()
    if ext in PURE_AUDIO_EXTS:
        return True
    try:
        streams = probe_streams(path)
    except Exception:
        return False
    if not streams:
        return False
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    has_video = any(
        s.get("codec_type") == "video"
        and not s.get("attached_pic")
        and not (s.get("disposition") or {}).get("attached_pic")
        for s in streams)
    if not has_audio or has_video:
        return False
    return ext not in VIDEO_CONTAINER_EXTS


# ------------------------------------------------------------------ 下载
MEDIA_EXTS = {".3gp", ".aac", ".ac3", ".avi", ".flac", ".flv", ".m4a", ".m4v",
              ".mkv", ".mov", ".mp3", ".mp4", ".ogg", ".opus", ".ts", ".wav",
              ".webm", ".wma", ".wmv"}


def _is_media_file(path):
    """真实媒体成品：扩展名受支持，且不是下载器未完成的 .part/.ytdl 中间文件。"""
    name = os.path.basename(path or "")
    if name.lower().endswith((".part", ".ytdl")):
        return False
    if os.path.splitext(name)[1].lower() not in MEDIA_EXTS:
        return False
    return os.path.isfile(path)


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".bmp", ".heic"}

# 动态图片只取少量代表帧：动图/实况片段很短，按长视频的抽帧密度会浪费 OCR/视觉成本。
MOTION_FRAME_FPS = 2.0
MOTION_FRAME_LIMIT = 4
_MOTION_CLIP_KEYS = ("live_video_path", "live_video_url", "motion_frames", "motion")


def _is_image_source(path):
    return os.path.splitext(str(path or ""))[1].lower() in IMAGE_EXTS


def _norm_asset_path(path):
    """清单内路径比较键：统一分隔符、去掉 ./ 前缀并忽略大小写。"""
    return os.path.normcase(str(path or "").replace("\\", "/").strip().lstrip("./"))


def _manifest_local_file(workdir, value):
    """把清单里的素材路径解析成任务目录内的真实文件；越界或缺失返回空串。"""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        path = content_assets.asset_path(workdir, {"path": text})
    except (content_assets.ManifestPathError, ValueError):
        path = ""
    if not path and os.path.isabs(text):
        root = os.path.realpath(os.path.abspath(workdir))
        target = os.path.realpath(text)
        try:
            if os.path.normcase(os.path.commonpath([root, target])) == os.path.normcase(root):
                path = target
        except ValueError:                      # Windows 不同盘符
            path = ""
    return path or ""


def _manifest_motion(item, workdir):
    """图片的动态信息（motion=still/animation/live/unknown 及其附属资源）。

    动态信息只作为图片的附属字段：实况片段不是主视频，动图与原图是同一素材。
    """
    motion = str(item.get("motion") or "").strip().lower()
    frames = []
    raw_frames = item.get("motion_frames")
    for frame in raw_frames if isinstance(raw_frames, (list, tuple)) else []:
        path = _manifest_local_file(workdir, frame)
        if path:
            frames.append(path)
    return {"motion": motion,
            "motion_frames": frames,
            "live_video_path": _manifest_local_file(workdir, item.get("live_video_path")),
            "live_video_url": str(item.get("live_video_url") or "").strip()}



def load_manifest(workdir):
    """读取任务目录里的混合素材清单；没有清单时返回空结构。"""
    return content_assets.load_manifest(workdir)


def _manifest_file_for(v, workdir):
    raw = str((v or {}).get("manifest_path") or "").strip()
    if raw:
        candidate = raw
        if not os.path.isabs(candidate):
            local = os.path.join(workdir, candidate)
            candidate = local if os.path.exists(local) else os.path.join(_data_dir(), candidate)
        if os.path.isdir(candidate):
            candidate = content_assets.manifest_file(candidate)
        return os.path.abspath(candidate)
    source = str((v or {}).get("source") or "").strip()
    if source and os.path.isfile(source) and os.path.splitext(source)[1].lower() == ".json":
        return os.path.abspath(source)
    if source and os.path.isdir(source):
        candidate = content_assets.manifest_file(source)
        if os.path.isfile(candidate):
            return candidate
    candidate = content_assets.manifest_file(workdir)
    return candidate if os.path.isfile(candidate) else ""


def _manifest_raw_items(path):
    """读取清单原始 JSON 的 items 与简介：规范化白名单之外的附属字段只在这里可见。"""
    try:
        with open(path, encoding="utf-8-sig") as file:
            data = json.load(file)
    except (OSError, ValueError):
        return [], ""
    payload = data.get("content_manifest") if isinstance(data, dict) else None
    if not isinstance(payload, dict):
        payload = data if isinstance(data, dict) else {}
    items = payload.get("items") or payload.get("assets") or []
    description = payload.get("description")
    return (items if isinstance(items, list) else [],
            description.strip() if isinstance(description, str) else "")


def _attach_manifest_extras(manifest, path):
    """把原始清单里的动态图片附属字段与简介挂到规范化结果上。

    content_assets 的规范化只承诺媒体核心字段；motion / live_video_path /
    motion_frames / description 是共同的清单契约，流水线据此决定实况是否
    成为主视频、动图怎么抽样以及简介怎么回填。按 id、路径顺序匹配，不覆盖
    规范化层已给出的核心字段。
    """
    raw_items, description = _manifest_raw_items(path)
    if description and not str(manifest.get("description") or "").strip():
        manifest["description"] = description
    items = [item for item in manifest.get("items") or [] if isinstance(item, dict)]
    used = set()
    for item in items:
        match = None
        item_id = str(item.get("id") or "").strip()
        if item_id:
            for index, raw in enumerate(raw_items):
                if index in used or not isinstance(raw, dict):
                    continue
                if str(raw.get("id") or "").strip() == item_id:
                    match = index
                    break
        if match is None:
            key = _norm_asset_path(item.get("path"))
            for index, raw in enumerate(raw_items):
                if index in used or not isinstance(raw, dict):
                    continue
                if key and _norm_asset_path(raw.get("path")) == key:
                    match = index
                    break
        if match is None:
            continue
        used.add(match)
        raw = raw_items[match]
        for key in _MOTION_CLIP_KEYS:
            if key in raw and item.get(key) in (None, "", []):
                item[key] = raw[key]
    return manifest


def _load_task_manifest(v, workdir, allow_missing=False):
    """读取并规范化清单；没有清单返回 None，显式清单损坏时明确失败。"""
    path = _manifest_file_for(v, workdir)
    if not path:
        return None
    if not os.path.isfile(path):
        if allow_missing:
            return None
        raise RuntimeError(f"素材清单不存在：{path}")
    directory = os.path.dirname(path)
    if os.path.basename(path) != content_assets.MANIFEST_FILENAME:
        try:
            with open(path, encoding="utf-8-sig") as file:
                data = json.load(file)
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"素材清单无法读取：{exc}") from exc
        manifest = content_assets.normalize_manifest(data, workdir=directory)
    else:
        manifest = load_manifest(directory)
    manifest["_workdir"] = directory
    return _attach_manifest_extras(manifest, path)


def _manifest_asset_path(workdir, item):
    path = content_assets.asset_path(workdir, item)
    return path or ""


def _manifest_asset(item, workdir):
    path = _manifest_asset_path(workdir, item)
    asset = {"kind": item.get("kind") or "",
             "path": path,
             "ref": str(item.get("id") or path),
             "label": str(item.get("label") or ""),
             "order": item.get("order"),
             "has_audio": item.get("has_audio"),
             "raw": item}
    if (item.get("kind") or "") == "image":
        asset.update(_manifest_motion(item, workdir))
    return asset


def _manifest_images(manifest, workdir):
    if not manifest:
        return []
    if manifest.get("_synthetic"):
        return list(manifest.get("_assets") or [])
    base = manifest.get("_workdir") or workdir
    # 直接读已规范化的 items：motion / live_video_path 等附属字段不经过
    # items_of_kind 的二次规范化（那会按核心字段白名单把它们丢掉）。
    return [_manifest_asset(item, base)
            for item in manifest.get("items") or []
            if isinstance(item, dict) and item.get("kind") == "image"]


def _live_clip_paths(manifest):
    """图片实况附属片段的路径集合：这些文件不是独立主视频。"""
    paths = set()
    for item in (manifest or {}).get("items") or []:
        if not isinstance(item, dict) or item.get("kind") != "image":
            continue
        rel = str(item.get("live_video_path") or "").strip()
        if rel:
            paths.add(_norm_asset_path(rel))
    return paths


def _is_live_clip_item(item, live_paths):
    path = _norm_asset_path(item.get("path"))
    if path and path in live_paths:
        return True
    return any(item.get(key) for key in ("live_of", "motion_of", "is_live_clip"))


def _manifest_video(manifest, workdir):
    if not manifest or manifest.get("kind") == "image" or manifest.get("_synthetic"):
        return None
    base = manifest.get("_workdir") or workdir
    live_paths = _live_clip_paths(manifest)
    main = str(manifest.get("main_video_path") or "")
    if main and _norm_asset_path(main) in live_paths:
        main = ""                            # 清单误把实况片段标成主视频：不采信
    if main:
        item = {"kind": "video", "path": main, "id": os.path.basename(main),
                "label": "视频"}
        for candidate in manifest.get("items") or []:
            if candidate.get("path") == main:
                item.update(candidate)
                break
        if not _is_live_clip_item(item, live_paths):
            return _manifest_asset(item, base)
    for kind in ("video", "audio"):
        for candidate in manifest.get("items") or []:
            if not isinstance(candidate, dict) or candidate.get("kind") != kind:
                continue
            if _is_live_clip_item(candidate, live_paths):
                continue
            return _manifest_asset(candidate, base)
    return None


def _usable_manifest_video(manifest, workdir):
    """清单主视频必须绑定任务目录内真实存在的文件。

    抓取/历史清单可能只声明了视频（source_url 或空 path）却没有落盘，这类
    未绑定清单不能覆盖已经下载好的真实视频；只有有效主视频才允许接管播放源。
    """
    video = _manifest_video(manifest, workdir)
    if not video:
        return None
    path = str(video.get("path") or "")
    if path and os.path.isfile(path):
        return video
    return None


def _manifest_is_image_only(manifest):
    """清单是否明确只有图片（含实况/动图）：这类任务不应复活旧的主视频。"""
    if not manifest:
        return False
    kind = str(manifest.get("kind") or "").lower()
    if kind:
        return kind == "image"
    items = [item for item in manifest.get("items") or [] if isinstance(item, dict)]
    return bool(items) and not any(item.get("kind") in ("video", "audio")
                                   for item in items)


def _manifest_effective_kind(manifest, images, video):
    """按真实可用素材判定内容形态：实况片段不计入视频，纯图片+实况仍是 image。"""
    if not manifest:
        return ""
    if images:
        return "mixed" if video else "image"
    if video:
        return str(video.get("kind") or "video")
    kind = str(manifest.get("kind") or "").lower()
    return kind if kind in content_assets.MANIFEST_KINDS else ""


def _manifest_live_urls(items):
    """清单里已声明为实况附属资源的直链：下载阶段不能用它们当主视频。"""
    urls = set()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("live_video_url") or "").strip()
        if url:
            urls.add(url)
    return urls



def _synthetic_image_manifest(source):
    path = os.path.abspath(source)
    item = {"id": "image-1", "kind": "image", "order": 1, "label": "图1",
            "path": path, "source_url": "", "duration": None, "has_audio": False}
    return {"kind": "image", "main_video_path": "", "items": [item],
            "_synthetic": True,
            "_assets": [{"kind": "image", "path": path, "ref": "image-1",
                         "label": "图1", "order": 1, "has_audio": False,
                         "raw": item}]}


def _tag_blocks(blocks, source, image=False):
    for block in blocks or []:
        block["source_kind"] = "image" if image else source["kind"]
        block["source_ref"] = source["ref"]
        block["source_label"] = source["label"]
        block["display_order"] = source["order"]
        if image:
            # 静态图片没有视频时间轴：不沿用抽帧间隔，也不写伪造的 00:00。
            block["start"] = None
            block["end"] = None
    return blocks


def _merge_channel_results(results):
    blocks, statuses, errors = [], [], []
    for result in results:
        if not isinstance(result, dict):
            continue
        blocks.extend(result.get("blocks") or [])
        status = result.get("status") or "skipped"
        statuses.append(status)
        error = str(result.get("error") or "").strip()
        if error and error not in errors:
            errors.append(error)
    if "cancelled" in statuses:
        status = "cancelled"
    elif "failed" in statuses:
        status = "partial" if blocks else "failed"
    elif "partial" in statuses:
        status = "partial"
    elif "ok" in statuses:
        status = "ok"
    else:
        status = "skipped"
    return {"blocks": blocks, "status": status,
            "error": "；".join(errors)[:300] or None}


def _cover_rel_to_data(path):
    """把封面路径统一成相对 DATA_DIR 的入库路径。

    ``metadata`` 以程序目录（冻结版是 ``_MEIPASS``）为基准返回相对路径，
    而 ``db.cover_path`` 与 ``main.cover`` 都以 DATA_DIR 为基准；不归一化时
    冻结版会把封面解析到错误目录。
    """
    if not path:
        return ""
    full = path if os.path.isabs(path) else os.path.join(metadata.BASE, path)
    try:
        return os.path.relpath(os.path.abspath(full), _data_dir()).replace("\\", "/")
    except ValueError:
        return ""


def _cover_from_image(path, workdir):
    """把首张静态图片转成任务封面；返回相对数据目录的路径。"""
    if not path or not os.path.isfile(path):
        return ""
    try:
        from PIL import Image
        with Image.open(path) as image:
            image = image.convert("RGB")
            image.thumbnail((640, 640))
            out = os.path.join(workdir, "cover.jpg")
            image.save(out, "JPEG", quality=85)
    except Exception:
        try:
            import shutil
            ext = os.path.splitext(path)[1].lower() or ".jpg"
            out = os.path.join(workdir, "cover" + ext)
            shutil.copyfile(path, out)
        except Exception:
            return ""
    try:
        return os.path.relpath(out, _data_dir()).replace("\\", "/")
    except ValueError:
        return ""


def _motion_frame_samples(image):
    """清单已给出代表帧时直接复用，避免为同一段动图/实况重复跑 ffmpeg。"""
    frames = [path for path in image.get("motion_frames") or [] if os.path.isfile(path)]
    if len(frames) < 2:
        return None
    return ([(index, 0.0, path) for index, path in enumerate(frames, 1)], 0.0, 0.0)


def _image_sampled(image, workdir, ocr_cfg, should_stop):
    """图片的视觉输入：静态图用首帧，动图/实况取少量代表帧。

    实况片段（live_video_path）只属于这张图片的附属信息：抽出的帧仍然挂在
    manifest 给定的来源标签（图N / 动图N）下，OCR/视觉块的时间戳最终会被
    清空，不会伪造图片时间轴。
    """
    still = [(1, 0.0, image["path"])], 0.0, 0.0
    motion = str(image.get("motion") or "").lower()
    if motion not in ("animation", "live"):
        return still
    frames = _motion_frame_samples(image)
    if frames:
        return frames
    source = image.get("live_video_path") if motion == "live" else image["path"]
    if not source or not os.path.isfile(source):
        return still
    out_dir = os.path.join(workdir, "frames",
                           "motion-%02d" % int(image.get("order") or 1))
    try:
        sampled = ocr_frames.sample_frames(
            source, out_dir, fps=MOTION_FRAME_FPS, max_frames=MOTION_FRAME_LIMIT,
            max_width=ocr_cfg.get("max_width", 1280), should_stop=should_stop)
    except Exception as exc:
        if _frames_cancelled(exc):
            raise
        log.info("动图/实况抽样失败，回退首帧：%s", exc)
        return still
    frames = sampled[0] if isinstance(sampled, tuple) else []
    if len(frames) < 2:
        return still
    return sampled


def _live_audio_images(images, asr_enabled):
    """需要独立转写的实况图片：ASR 开启、motion=live、真实有音轨且片段已落盘。

    纯动画图片（motion=animation）没有音轨；has_audio 缺失或为 False 的实况同样
    不转写——清单没声明音轨时宁可跳过，也不拿图片路径去猜。
    """
    if not asr_enabled:
        return []
    selected = []
    for image in images or []:
        if str(image.get("motion") or "").strip().lower() != "live":
            continue
        if image.get("has_audio") is not True:
            continue
        path = str(image.get("live_video_path") or "")
        if path and os.path.isfile(path):
            selected.append(image)
    return selected


def _live_source(image):
    """实况字幕的来源字段：挂在动图素材（image-N / 动图N）上，不生成新素材。"""
    return {"source_kind": "image",
            "source_ref": str(image.get("ref") or ""),
            "source_label": str(image.get("label") or ""),
            "display_order": image.get("order")}


def _transcribe_live_images(vid, images, asr_cfg, models_dir, backend, gate,
                            timings, workdir, checkpoint, should_stop,
                            on_status, local_context, start_index,
                            progress_base=40):
    """逐个有音轨实况独立抽音频并转写；字幕时间沿用片段内真实 ASR 结果。

    - 每段实况使用独立音频目录，不能覆盖主视频的 audio.16k.wav；
    - idx 从 start_index 起全局顺延，主视频字幕的来源字段保持为空；
    - 单段失败只跳过该段（记录原因），静态图片与其他实况结果照常落库。
    """
    if not images:
        return []
    collected = []
    next_index = start_index
    total = len(images)
    extract_ms = asr_ms = 0
    for position, image in enumerate(images, 1):
        checkpoint()
        if should_stop():
            raise ASRCancelled("实况字幕转写已取消")
        source = _live_source(image)
        label = source["source_label"] or "动图"
        progress = progress_base + int(20 * (position - 1) / total)
        stage = f"实况字幕转写中（{label}）"
        db.update(vid, stage=stage, progress=progress)
        events.publish(vid, {"type": "stage", "stage": stage, "progress": progress})

        def on_segment(seg, _idx):
            nonlocal next_index
            seg = dict(seg)
            seg.pop("speaker", None)
            if not db.get(vid):
                raise ASRCancelled("任务已删除")
            if control.is_paused(vid):
                raise _Paused()
            seg.update(source)
            index = next_index
            next_index += 1
            db.append_segment(vid, seg, index, **source)
            collected.append(seg)
            events.publish(vid, {"type": "segment", "idx": index,
                                 "segment": seg, "progress": progress})

        try:
            clip_name = os.path.splitext(
                os.path.basename(image["live_video_path"]))[0]
            audio_dir = os.path.join(
                workdir, "live-audio",
                "asset-%02d-%s" % (int(image.get("order") or position), clip_name))
            os.makedirs(audio_dir, exist_ok=True)
            started = time.monotonic()
            try:
                audio_path = extract_audio(image["live_video_path"], audio_dir,
                                           checkpoint)
            finally:
                extract_ms += max(0, round((time.monotonic() - started) * 1000))
            extra = {}
            if backend != "local":
                # 云端网络期不持许可；回退本地时再取同一 CPU 许可
                extra["local_context"] = local_context
            if _accepts_keyword(transcribe, "on_status"):
                extra["on_status"] = on_status
            started = time.monotonic()
            try:
                if backend == "local":
                    with gate.hold(should_stop) as granted:
                        if not granted:
                            raise ASRCancelled("等待 CPU 许可时任务已暂停或删除")
                        transcribe(audio_path, asr_cfg, models_dir,
                                   on_segment=on_segment,
                                   effective_backend=backend,
                                   should_stop=should_stop, **extra)
                else:
                    transcribe(audio_path, asr_cfg, models_dir,
                               on_segment=on_segment,
                               effective_backend=backend,
                               should_stop=should_stop, **extra)
            finally:
                asr_ms += max(0, round((time.monotonic() - started) * 1000))
        except (_Paused, _Canceled, ASRCancelled):
            raise
        except Exception as exc:
            log.warning("实况字幕转写失败（已跳过 %s）：%s", label, exc)
            _append_warning(vid, f"实况字幕转写失败（已跳过）：{exc}"[:300])
        finally:
            _set_timing(timings, "live_extract_audio", extract_ms)
            _set_timing(timings, "live_asr", asr_ms)
    return collected


def _run_image_assets(vid, images, ocr_on, vision_on, workdir, ocr_cfg,
                      vision_cfg, module_should_stop, gate, timings,
                      on_image_progress=None):
    """逐张图片执行 OCR/视觉；图片只按资产顺序展示，不生成视频时间。

    动图与实况图片在 OCR/视觉里使用少量代表帧，但来源标签始终沿用 manifest
    给出的 图N / 动图N：source_ref 仍指向原图片，不再拼接「图N·实况」。
    """
    ocr_results, vision_results = [], []
    frames_dir = os.path.join(workdir, "frames")
    shared_engine = None
    engine_error = None
    image_ocr_total_ms = 0
    image_vision_total_ms = 0
    total_images = len(images)
    for img_idx, image in enumerate(images, 1):
        if module_should_stop():
            ocr_results.append({"status": "cancelled", "blocks": [], "error": None})
            vision_results.append({"status": "cancelled", "blocks": [], "error": None})
            break
        if callable(on_image_progress):
            try:
                on_image_progress(img_idx - 1, total_images,
                                  f"图片分析中（{img_idx}/{total_images}）")
            except Exception:
                pass
        try:
            sampled = _image_sampled(
                image, workdir, ocr_cfg, module_should_stop)
        except Exception:
            # 抽样观察到暂停/删除：与共享抽帧一致，两个通道都落 cancelled。
            ocr_results.append({"status": "cancelled", "blocks": [], "error": None})
            vision_results.append({"status": "cancelled", "blocks": [], "error": None})
            break
        # 动图/实况块沿用图片自身的 manifest 标签（动图N），source_ref 不变。
        block_source = image
        if ocr_on:
            started = time.monotonic()
            try:
                if engine_error is not None:
                    result = {"status": "failed", "blocks": [], "error": engine_error[:300]}
                else:
                    with gate.hold(module_should_stop) as granted:
                        if not granted:
                            result = {"status": "cancelled", "blocks": [], "error": None}
                        else:
                            if shared_engine is None:
                                try:
                                    shared_engine = ocr_frames.create_engine(ocr_cfg)
                                except ImportError as exc:
                                    engine_error = f"未安装 rapidocr-onnxruntime：{exc}"
                                except Exception as exc:
                                    engine_error = f"OCR 引擎初始化失败：{exc}"
                            if engine_error is not None:
                                result = {"status": "failed", "blocks": [],
                                          "error": engine_error[:300]}
                            else:
                                kwargs = {"should_stop": module_should_stop,
                                          "sampled": sampled, "engine": shared_engine}
                                result = ocr_frames.run_ocr(
                                    image["path"], frames_dir, ocr_cfg, **kwargs)
            except Exception as exc:
                result = {"status": "failed", "blocks": [],
                          "error": f"{type(exc).__name__}: {exc}"[:300]}
            image_ocr_total_ms += max(0, round((time.monotonic() - started) * 1000))
            _set_timing(timings, "image_ocr", image_ocr_total_ms)
            _tag_blocks(result.get("blocks"), block_source, image=True)
            ocr_results.append(result)
        if vision_on:
            started = time.monotonic()
            kwargs = {"should_stop": module_should_stop}
            last_ocr = ocr_results[-1].get("blocks") if ocr_results else None
            if last_ocr and _accepts_keyword(vision_understanding.run_vision,
                                             "ocr_blocks"):
                kwargs["ocr_blocks"] = last_ocr
            if _accepts_keyword(vision_understanding.run_vision, "video_id"):
                kwargs["video_id"] = vid
            try:
                result = vision_understanding.run_vision(sampled, vision_cfg, **kwargs)
            except Exception as exc:
                result = {"status": "failed", "blocks": [],
                          "error": f"{type(exc).__name__}: {exc}"[:300]}
            image_vision_total_ms += max(0, round((time.monotonic() - started) * 1000))
            _set_timing(timings, "image_vision", image_vision_total_ms)
            _tag_blocks(result.get("blocks"), block_source, image=True)
            vision_results.append(result)
        if callable(on_image_progress):
            try:
                on_image_progress(img_idx, total_images,
                                  f"图片分析中（{img_idx}/{total_images}）")
            except Exception:
                pass
        if (ocr_results and ocr_results[-1].get("status") == "cancelled") or (
                vision_results and vision_results[-1].get("status") == "cancelled"):
            break
    ocr = (_merge_channel_results(ocr_results) if ocr_on
           else {"status": "skipped", "blocks": [], "error": None})
    vision = (_merge_channel_results(vision_results) if vision_on
              else {"status": "skipped", "blocks": [], "error": None})
    return ocr, vision



def _printed_media_path(stdout):
    """取 yt-dlp `--print after_move:filepath` 输出中最后一条真实落盘的媒体路径。"""
    for line in reversed((stdout or "").splitlines()):
        path = line.strip().strip('"')
        if path and _is_media_file(path):
            return path
    return None


def _discard_file(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _cleanup_douyin_parts(workdir, keep=()):
    """删除抖音下载临时分片 partN.mp4；keep 中的成品（合并/选中的流）保留。"""
    keep_paths = {os.path.abspath(path) for path in keep if path}
    try:
        names = os.listdir(workdir)
    except OSError:
        return
    for name in names:
        if not re.fullmatch(r"part\d+\.mp4", name, re.I):
            continue
        path = os.path.join(workdir, name)
        if os.path.abspath(path) in keep_paths:
            continue
        _discard_file(path)


def _durations_match(first, second, tolerance=0.25, ratio=0.02):
    """两段流是否属于同一作品：允许 0.25s 或 2% 中更小的偏差。

    旧实现取 ``max``，15s 的视频会和 13s 的音频被判同源；同一作品的分轨时长
    只会差零点几秒，收紧到较小值才能既放行真实分轨又拒绝错配。
    """
    if first <= 0 or second <= 0:
        return False
    return abs(first - second) <= min(tolerance, max(first, second) * ratio)


def _duration_gap(item, duration):
    """候选流与目标视频的时长差；任一时长未知时返回 None。"""
    if item["duration"] <= 0 or duration <= 0:
        return None
    return abs(item["duration"] - duration)


def _select_douyin_streams(parts, video_src=""):
    """确定目标视频流与需拼接的音频流；证据不足时明确失败，不按体积猜。

    parts 每项为 {"path", "url", "kinds", "duration"}。优先使用页面播放器
    src 指向的流；出现多个候选时只接受“时长相符”或“唯一自带音轨”这类
    可验证证据。单条静音视频没有任何音频候选时，明确返回视频本身。
    """
    videos = [p for p in parts if "video" in p["kinds"]]
    audios = [p for p in parts if "audio" in p["kinds"] and "video" not in p["kinds"]]
    if not videos:
        raise RuntimeError("捕获到的流中没有可用视频轨")

    if video_src:
        preferred = [v for v in videos if v["url"] == video_src]
        if preferred:
            videos = preferred

    if len(videos) > 1:
        # 优先用“与独立音频时长相符”这一证据收窄目标视频。
        narrowed = [v for v in videos
                    if any(_durations_match(v["duration"], a["duration"])
                           for a in audios)]
        if len(narrowed) == 1:
            videos = narrowed
        else:
            # 多候选中只有一条自带音轨：它本身是完整成品，是唯一合格候选。
            complete = [v for v in videos if "audio" in v["kinds"]]
            if len(complete) == 1:
                return complete[0], None
            raise RuntimeError("存在多个候选视频流且无法确认目标，已拒绝自动挑选")

    video = videos[0]
    # 视频流自带音频时本身就是同源成品，不需要再拼接其他音频。
    if "audio" in video["kinds"]:
        return video, None
    # 单条视频流且没有任何独立音频候选：这是静音作品，明确返回视频本身。
    if not audios:
        return video, None
    compatible = [a for a in audios
                  if _durations_match(video["duration"], a["duration"])]
    if not compatible:
        raise RuntimeError("无法确认音视频同源（时长缺失或与目标视频不一致），已拒绝拼接")
    # 多条音频都落在容差内时，取与目标视频时长差最小的一条，而不是按文件体积猜。
    return video, min(compatible, key=lambda a: _duration_gap(a, video["duration"]))


_YTDLP_QUALITY_HEIGHT = {
    "480p": 480,
    "720p": 720,
    "1080p": 1080,
    "1080p60": 1080,
    "4k": 2160,
}


def _ytdlp_quality_format(quality, default_fmt="bv*+ba/b"):
    """把设置中的默认下载画质映射为 yt-dlp 高度上限格式表达式。"""
    if default_fmt and default_fmt != "bv*+ba/b":
        return default_fmt
    height = _YTDLP_QUALITY_HEIGHT.get(str(quality or "").strip().lower())
    if not height:
        return default_fmt or "bv*+ba/b"
    return f"bv*[height<={height}]+ba/b[height<={height}]/bv*+ba/b"


def _download_proxy_setting(cfg=None):
    try:
        proxy = str(db.get_setting("download_proxy", "") or "").strip()
        if proxy:
            return proxy
    except Exception:
        pass
    return str(((cfg or {}).get("download") or {}).get("proxy") or "").strip()


def _download_cookies_browser(cfg=None):
    try:
        browser = str(db.get_setting("download_cookies_browser", "") or "").strip().lower()
        if browser in ("edge", "chrome", "firefox"):
            return browser
    except Exception:
        pass
    return str(((cfg or {}).get("download") or {}).get("cookies_from_browser") or "").strip()


def _translate_ytdlp_error(stderr, platform=""):
    """把常见 yt-dlp 英文报错翻译成可操作的中文指引。"""
    raw = str(stderr or "").strip()
    low = raw.lower()
    if "not a bot" in low or "sign in to confirm" in low:
        return ("YouTube 触发人机验证：可在「设置 → 下载画质」选择浏览器 Cookie（Edge/Chrome）"
                "或配置代理后重试")
    if "age-restricted" in low or "confirm your age" in low:
        return "该视频有年龄限制：可在「设置 → 下载画质」启用浏览器 Cookie 后重试"
    if "private video" in low or "members-only" in low:
        return "该视频为私密或会员专享内容，请确认权限或启用已登录浏览器 Cookie"
    if "no video could be found in this tweet" in low:
        return "该 X 推文不包含视频流（图文/纯文推文）"
    if platform == "twitter" and ("nsfw" in low or "sensitive" in low or "login" in low or "authenticate" in low):
        return "该 X 推文需要登录态查看：可在「设置 → 下载画质」启用浏览器 Cookie 后重试"
    if any(k in low for k in ("timed out", "connectionreseterror", "winerror 10054",
                              "unable to download webpage", "proxyerror", "eof occurred")):
        return (f"网络连接超时或被重置（访问 {platform or '目标站点'} 时请在「设置 → 下载画质」"
                "检查代理设置后重试）")
    return f"下载失败：{raw[-500:]}"


def _extract_tweet_id(url):
    m = re.search(r"/(?:status|statuses)/(\d+)", str(url or ""))
    return m.group(1) if m else ""


def _x_syndication_token(tweet_id):
    """X 官方嵌入组件公开 token 算法（用于 cdn.syndication.twimg.com）。"""
    import math
    val = (int(tweet_id) / 1e15) * math.pi
    # Base-36 近似编码，去除前导/尾随 0 与小数点
    int_part = int(val)
    frac = val - int_part
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = []
    if int_part == 0:
        out.append("0")
    else:
        n = int_part
        while n > 0:
            out.append(digits[n % 36])
            n //= 36
        out.reverse()
    frac_chars = []
    for _ in range(12):
        frac *= 36
        d = int(frac)
        frac_chars.append(digits[d])
        frac -= d
    return ("".join(out) + "".join(frac_chars)).replace("0", "").replace(".", "")[:16] or "x"


def _fetch_x_syndication(tweet_id, timeout=15, proxy=""):
    """调用 X 官方公开嵌入接口（cdn.syndication.twimg.com）获取图文推文元数据。"""
    import urllib.request
    token = _x_syndication_token(tweet_id)
    api_url = (f"https://cdn.syndication.twimg.com/tweet-result"
               f"?id={tweet_id}&lang=zh-cn&token={token}")
    req = urllib.request.Request(api_url, headers={
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"),
        "Accept": "application/json",
    })
    handlers = []
    if proxy and proxy.startswith(("http://", "https://")):
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def _download_x_image(img_url, dst_path, proxy="", timeout=30):
    import urllib.parse
    import urllib.request
    host = (urllib.parse.urlsplit(img_url).hostname or "").lower()
    if not (host == "twimg.com" or host.endswith(".twimg.com")):
        raise ValueError(f"拒绝非 X 官方图片域名：{host}")
    req = urllib.request.Request(img_url, headers={
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"),
        "Accept": "image/*",
    })
    handlers = []
    if proxy and proxy.startswith(("http://", "https://")):
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    with opener.open(req, timeout=timeout) as resp:
        data = resp.read(20 * 1024 * 1024)
    if not data:
        raise ValueError("图片为空")
    os.makedirs(os.path.dirname(dst_path), exist_ok=True)
    with open(dst_path, "wb") as f:
        f.write(data)
    return dst_path


def download_twitter(url, workdir, cfg, checkpoint=None, vid=None):
    """X / Twitter：优先 yt-dlp 下载视频；纯图/多图推文回退 X 官方嵌入接口落地图文清单。"""
    proxy = _download_proxy_setting(cfg)
    tweet_id = _extract_tweet_id(url)
    yt_error = None
    try:
        video_path = download_generic(url, workdir, cfg, checkpoint, platform="twitter")
        # 若该推文为“视频 + 图片”混合或有更完整长文，顺手用官方接口补全简介
        if tweet_id:
            try:
                tweet = _fetch_x_syndication(tweet_id, timeout=10, proxy=proxy)
                note = (tweet.get("note_tweet") or {}).get("text") if isinstance(tweet, dict) else ""
                body = str(note or (tweet.get("text") if isinstance(tweet, dict) else "") or "").strip()
                if body:
                    _backfill_description(vid, body)
            except Exception:
                pass
        return video_path
    except Exception as exc:
        yt_error = exc
        msg = str(exc)
        if not tweet_id or ("不包含视频流" not in msg and "No video could be found" not in msg
                            and "未找到媒体文件" not in msg):
            raise

    # 纯图 / 多图推文回退：只访问 X 官方 cdn.syndication.twimg.com 与 pbs.twimg.com
    try:
        tweet = _fetch_x_syndication(tweet_id, timeout=15, proxy=proxy)
    except Exception as syn_exc:
        raise RuntimeError(f"{yt_error}（尝试读取 X 图文推文失败：{syn_exc}）") from syn_exc

    if not isinstance(tweet, dict):
        raise yt_error
    note = (tweet.get("note_tweet") or {}).get("text")
    full_text = str(note or tweet.get("text") or "").strip()
    user = tweet.get("user") if isinstance(tweet.get("user"), dict) else {}
    author = str(user.get("name") or user.get("screen_name") or "").strip()
    if full_text:
        _backfill_description(vid, full_text)
    if author and vid:
        try:
            db.update(vid, author=author[:80])
        except Exception:
            pass

    media_list = tweet.get("mediaDetails") or tweet.get("photos") or []
    items = []
    assets_dir = os.path.join(workdir, "assets")
    for idx, media in enumerate(media_list, 1):
        if not isinstance(media, dict):
            continue
        mtype = str(media.get("type") or "photo").lower()
        img_url = str(media.get("media_url_https") or media.get("url") or "").strip()
        if not img_url or mtype not in ("photo", "image"):
            continue
        ext = os.path.splitext(img_url.split("?", 1)[0])[1].lower()
        if ext not in (".jpg", ".jpeg", ".png", ".webp"):
            ext = ".jpg"
        rel = f"assets/x_photo_{idx}{ext}"
        dst = os.path.join(workdir, rel)
        try:
            _download_x_image(img_url, dst, proxy=proxy)
            items.append({
                "id": f"image-{idx}",
                "kind": "image",
                "motion": "still",
                "path": rel,
                "order": idx,
                "source_url": img_url,
                "caption": str(media.get("ext_alt_text") or "").strip()[:200],
            })
        except Exception as img_exc:
            log.warning("X 配图下载失败（%s）：%s", img_url, img_exc)

    if not items:
        if full_text:
            raise RuntimeError("该 X 推文为纯文字帖（无视频与配图）；完整正文已无法作为媒体导入")
        raise yt_error

    title_line = (full_text.splitlines()[0] if full_text else f"X 图文 {tweet_id}")[:100]
    manifest_payload = {
        "kind": "image",
        "title": title_line,
        "description": full_text,
        "items": items,
    }
    content_assets.write_manifest(workdir, manifest_payload)
    return os.path.join(workdir, items[0]["path"])


def download_generic(url, workdir, cfg, checkpoint=None, platform=""):
    exe = metadata.yt_dlp_exe()          # 第2批-2：复用 metadata 的实现
    if not exe:
        raise RuntimeError("未找到 yt-dlp")

    out_tpl = os.path.join(workdir, "source.%(ext)s")
    fmt = _ytdlp_quality_format(
        _download_quality(),
        (cfg.get("download") or {}).get("format", "bv*+ba/b"),
    )
    cmd = [exe, "-f", fmt, "--no-playlist",
           "-o", out_tpl, "--print", "after_move:filepath", url]
    proxy = _download_proxy_setting(cfg)
    if proxy and proxy.startswith(("http://", "https://", "socks5://", "socks5h://")):
        cmd[1:1] = ["--proxy", proxy]
    ck = _download_cookies_browser(cfg)
    if ck:
        cmd[1:1] = ["--cookies-from-browser", ck]

    p = run(cmd, 3600, checkpoint=checkpoint, kill_tree=True)
    if p.returncode != 0:
        raise RuntimeError(_translate_ytdlp_error(p.stderr or p.stdout or "", platform=platform))

    printed = _printed_media_path(p.stdout)
    if printed:
        return printed

    candidates = [os.path.join(workdir, name) for name in os.listdir(workdir)
                  if name.startswith("source.") and _is_media_file(os.path.join(workdir, name))]
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise RuntimeError(f"下载失败：未找到媒体文件 {(p.stderr or p.stdout or '')[-500:]}")
    names = "、".join(sorted(os.path.basename(c) for c in candidates))
    raise RuntimeError(f"下载完成但无法确定成品文件（存在多个候选：{names}）")


_DOUYIN_HINT_PREFIXES = ("LOGIN_REQUIRED:", "CAPTCHA_REQUIRED:")


def _douyin_hint_from_text(*texts):
    """从 douyin_grab 标准输出/结果 JSON 中提取登录、验证码提示。"""
    for text in texts:
        for line in str(text or "").splitlines():
            for prefix in _DOUYIN_HINT_PREFIXES:
                if prefix in line:
                    return line[line.index(prefix):].strip()
    for text in texts:
        text = str(text or "")
        for keyword in ("验证码", "登录", "安全验证", "人机验证"):
            if keyword in text:
                for line in text.splitlines():
                    if keyword in line:
                        return line.strip()[:300]
    return ""


_DOUYIN_HINT_MESSAGES = {
    "LOGIN_REQUIRED:": "抖音登录提示：请在弹出的 Edge 窗口完成抖音登录后重试",
    "CAPTCHA_REQUIRED:": "抖音验证提示：请在弹出的 Edge 窗口完成验证码验证后重试",
}


def _douyin_hint_message(hint):
    """把结构化 hint 转成用户提示；指引只出现一次，不再重复“弹出窗口”说明。"""
    text = str(hint or "").strip()
    for prefix, message in _DOUYIN_HINT_MESSAGES.items():
        if text.startswith(prefix) or prefix in text:
            return message
    return f"抖音登录/验证提示：{text}（请在弹出的 Edge 窗口完成登录或验证码后重试）"


def _update_douyin_stage(vid, hint):
    """登录态提示同步到任务阶段；下载函数也可能被单独调用（无 vid）。"""
    if not vid:
        return
    stage = str(hint or "").strip()[:200]
    if not stage:
        return
    try:
        db.update(vid, stage=stage)
        events.publish(vid, {"type": "stage", "stage": stage})
    except Exception:
        pass


def _backfill_description(vid, description):
    """把清单/页面简介回填到任务；空简介绝不清掉已有非空简介。

    简介是附属元数据：旧存储层还没有该列时静默降级，不能让整轮处理失败。
    """
    if not vid:
        return False
    text = str(description or "").strip()
    if not text:
        return False
    row = db.get(vid) or {}
    if not row or "description" not in row:
        # 旧存储层还没有简介列：安静跳过（列存在但为空时仍会正常回填）。
        return False
    if str(row.get("description") or "").strip() == text:
        return False
    try:
        db.update(vid, description=text[:2000])
        return True
    except Exception as exc:                    # noqa: BLE001 - 附属信息不能拖垮流水线
        log.warning("简介回填失败（已跳过）：%s", exc)
        return False


def _douyin_description(data):
    """抖音截获结果里的作品简介：清单字段优先，顶层字段兼容旧抓取器。"""
    manifest = data.get("content_manifest")
    if isinstance(manifest, dict):
        text = str(manifest.get("description") or "").strip()
        if text:
            return text
    return str(data.get("description") or "").strip()


def _write_douyin_manifest(workdir, data, video=None, audio=None):
    """把抓取到的资产与下载后的真实文件路径绑定后写入任务目录。"""
    payload = data.get("content_manifest")
    if not isinstance(payload, dict):
        payload = {"items": list(data.get("assets") or [])}
    items = list(payload.get("items") or data.get("assets") or [])
    title = str(payload.get("title") or data.get("title") or "").strip()
    description = str(payload.get("description") or data.get("description") or "").strip()
    if not items and not title:
        return None
    payload = dict(payload, items=items)
    if title:
        payload["title"] = title
    if description:
        payload["description"] = description

    if video:
        video_rel = os.path.relpath(video["path"], workdir).replace("\\", "/")
        video_items = [item for item in items
                       if isinstance(item, dict) and item.get("kind") == "video"]
        selected = None
        for item in video_items:
            if item.get("source_url") == video.get("url"):
                selected = item
                break
        if selected is None and len(video_items) == 1:
            selected = video_items[0]
        if selected is not None:
            selected["path"] = video_rel
            selected["has_audio"] = bool(audio is not None or "audio" in video.get("kinds", set()))
            payload["main_video_path"] = video_rel
    return content_assets.write_manifest(workdir, payload)


def download_douyin(url, workdir, cfg, checkpoint=None, vid=None):
    """抖音：真实浏览器截获 DASH 双流后合并。"""
    grab = _repo_path("douyin_grab.py")
    if not runtime_paths.is_frozen() and not os.path.isfile(grab):
        raise RuntimeError("缺少 douyin_grab.py")
    # 只有抖音下载路径依赖 douyin_grab；顶层导入会让缺失该文件时其他平台也无法启动。
    import douyin_grab

    # 任务级结果文件：避免多任务同时下载时争抢同一个全局结果文件。
    media_json = os.path.join(workdir, "media_urls.json")
    if os.path.exists(media_json):
        os.remove(media_json)

    cmd = runtime_paths.python_command(
        grab, url, "--timeout", "90",
        "--out", media_json,
        "--profile", os.path.join(_data_dir(), "browser_profile"))
    # 第2批-4：可选 cookie 路径来自配置；不填则 douyin_grab 用环境变量/项目内默认
    ck = (cfg.get("download") or {}).get("douyin_cookie", "")
    if ck:
        cmd += ["--cookie", ck]
    def on_grab_stdout(line):
        live_hint = _douyin_hint_from_text(line)
        if live_hint:
            _update_douyin_stage(vid, live_hint)

    p = run(cmd, 700, checkpoint=checkpoint, kill_tree=True,
            on_stdout=on_grab_stdout)

    result_json = media_json
    if not os.path.exists(result_json):
        hint = _douyin_hint_from_text(p.stdout, p.stderr)
        if hint:
            _update_douyin_stage(vid, hint)
            raise RuntimeError(_douyin_hint_message(hint))
        raise RuntimeError(f"抖音页面截获失败：{(p.stdout or '')[-300:]} {(p.stderr or '')[-300:]}")

    try:
        with open(result_json, encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"抖音截获结果无法读取：{exc}") from exc
    hint = str(data.get("hint") or "").strip() or _douyin_hint_from_text(
        p.stdout, p.stderr)
    if data.get("error"):
        _update_douyin_stage(vid, hint)
        message = f"抖音目标作品校验失败：{data['error']}"
        if hint:
            message = f"{message}；{_douyin_hint_message(hint)}"
        raise RuntimeError(message)
    # 只消费目标视频页面播放期间捕获的流：首页/推荐/广告同样有 douyinvod 直链。
    urls = douyin_grab.target_media_urls(data, url)
    manifest_items = (data.get("content_manifest") or {}).get("items") or data.get("assets") or []
    _backfill_description(vid, _douyin_description(data))
    # 实况附属片段的直链属于图片，不是作品主视频：不能下载成 source.mp4。
    live_urls = _manifest_live_urls(manifest_items)
    live_paths = _live_clip_paths({"items": manifest_items})
    urls = [u for u in urls if u not in live_urls]
    has_video_asset = any(
        isinstance(item, dict) and item.get("kind") == "video"
        and _norm_asset_path(item.get("path")) not in live_paths
        and str(item.get("source_url") or "").strip() not in live_urls
        and not any(item.get(key) for key in ("live_of", "motion_of", "is_live_clip"))
        for item in manifest_items)
    if not urls:
        # 纯图文作品没有视频流：仅在目标图片已真实落盘时按图片任务继续。
        saved_images = [item for item in manifest_items
                        if isinstance(item, dict) and item.get("kind") == "image"
                        and item.get("path")]
        if manifest_items and not has_video_asset and saved_images:
            _write_douyin_manifest(workdir, data)
            first = content_assets.asset_path(workdir, saved_images[0])
            if first and os.path.isfile(first):
                return first
        if hint:
            _update_douyin_stage(vid, hint)
            raise RuntimeError(_douyin_hint_message(hint))
        raise RuntimeError("未捕获到抖音媒体流（可能触发验证码或页面不是目标视频）")

    ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
    _cleanup_douyin_parts(workdir)          # 清理上一轮失败遗留的临时分片
    parts = []
    for i, u in enumerate(urls):
        dst = os.path.join(workdir, f"part{i}.mp4")
        p = run(["curl", "-sL", "-m", "600", "-A", ua, "-H", "Referer: https://www.douyin.com/",
                 "-o", dst, u], 700, checkpoint=checkpoint)
        if p.returncode != 0:
            _discard_file(dst)          # curl 失败时文件可能已被截断，不能当成品
            continue
        try:
            size = os.path.getsize(dst)
        except OSError:
            continue
        if size < 10240:
            _discard_file(dst)
            continue
        kinds = {s.get("codec_type") for s in probe_streams(dst)}
        parts.append({"path": dst, "url": u, "kinds": kinds, "duration": probe_duration(dst)})

    try:
        video, audio = _select_douyin_streams(parts, data.get("video_src") or "")
        if audio is None:
            # 选中的视频流本身就是成品：统一改名为 source.mp4，避免把 partN
            # 当作正式产物，也便于后续清理其余临时分片。
            final_path = video["path"]
            if os.path.basename(final_path).lower() != "source.mp4":
                target = os.path.join(workdir, "source.mp4")
                try:
                    os.replace(final_path, target)
                    final_path = target
                except OSError:
                    pass
            video = dict(video, path=final_path)
            _write_douyin_manifest(workdir, data, video=video)
            _cleanup_douyin_parts(workdir, keep=(final_path,))
            return final_path
        merged = os.path.join(workdir, "source.mp4")
        p = run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                 "-i", video["path"], "-i", audio["path"],
                 "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", merged], 1800,
                checkpoint=checkpoint)
        if p.returncode != 0 or not os.path.exists(merged):
            raise RuntimeError(f"音视频合并失败：{p.stderr[-300:]}")
        video = dict(video, path=merged, kinds={"video", "audio"})
        _write_douyin_manifest(workdir, data, video=video, audio=audio)
        _cleanup_douyin_parts(workdir, keep=(merged,))
        return merged
    except BaseException:
        # 选流/合并失败不能留下 partN.mp4 临时分片。
        _cleanup_douyin_parts(workdir)
        raise


def _download_quality():
    """当前下载画质；未知/损坏的存量值一律回落到 720p。"""
    try:
        quality = db.get_setting("download_quality", bili_tools.DEFAULT_QUALITY)
    except Exception:
        quality = bili_tools.DEFAULT_QUALITY
    quality = str(quality or "").strip().lower()
    return quality if quality in bili_tools.QUALITY_IDS else bili_tools.DEFAULT_QUALITY


def _bit_download_ready():
    """bit 已安装且已登录时才走登录态下载；任何探测失败都视为不可用。"""
    try:
        info = bili_tools.status() or {}
    except Exception:
        return False
    return bool(info.get("installed") and info.get("logged_in"))


def download_bili(url, workdir, cfg=None, checkpoint=None, vid=None):
    """按当前画质用 bit 登录态下载 B站视频，返回 download_video 的结果。"""
    quality = _download_quality()
    if checkpoint is not None:
        checkpoint()
    return bili_tools.download_video(
        url, quality, os.path.join(workdir, "source"))


def _bili_stage_text(result):
    quality = result.get("quality") or _download_quality()
    text = "bit 登录态下载完成（%s）" % quality
    fallback = result.get("fallback") or ""
    if fallback:
        text += "，已回退：%s" % fallback
    return text


def download(url, workdir, cfg, checkpoint=None, vid=None):
    if os.path.isfile(url):
        return os.path.abspath(url), "local"
    platform = metadata.detect_platform(url)
    if platform == "douyin":
        return download_douyin(url, workdir, cfg, checkpoint, vid=vid), platform
    if platform == "twitter":
        return download_twitter(url, workdir, cfg, checkpoint, vid=vid), platform
    if platform == "bilibili" and _bit_download_ready():
        try:
            result = download_bili(url, workdir, cfg, checkpoint, vid=vid)
        except Exception as exc:
            # bit 失败（未登录的高清、清晰度不支持、网络/超时）都不阻断任务，
            # 回到原有 yt-dlp 路径继续；暂停/取消是 BaseException，不会进这里。
            message = str(exc).strip()[:200]
            log.warning("B站 bit 下载失败，回退 yt-dlp：%s", message)
            if vid:
                stage = "bit 下载失败，改用 yt-dlp：%s" % message
                db.update(vid, stage=stage)
                events.publish(vid, {"type": "stage", "stage": stage})
        else:
            if vid:
                stage = _bili_stage_text(result)
                db.update(vid, stage=stage)
                events.publish(vid, {"type": "stage", "stage": stage})
            return result["path"], platform
    return download_generic(url, workdir, cfg, checkpoint, platform=platform), platform


# ------------------------------------------------------------------ 音频
def _audio_is_current(video, out):
    """既有音频必须由当前视频文件产出，不能把上一轮视频的音频配给新视频。"""
    try:
        return os.stat(out).st_mtime_ns >= os.stat(video).st_mtime_ns
    except OSError:
        return False


def extract_audio(video, workdir, checkpoint=None, loudnorm=False):
    out = os.path.join(workdir, "audio.16k.wav")
    if os.path.isfile(out) and os.path.getsize(out) > 1024 and _audio_is_current(video, out):
        return out
    # 先写同目录临时 WAV（扩展名不变，ffmpeg 才能按 WAV 封装），成功后原子发布：
    # 失败/取消只留下可清理的临时文件，audio.16k.wav 永远要么不存在要么完整。
    fd, tmp = tempfile.mkstemp(suffix=".wav", prefix=".audio.16k.", dir=workdir)
    os.close(fd)
    af = ("highpass=f=80,loudnorm=I=-16:TP=-1.5:LRA=11"
          if loudnorm else "highpass=f=80")
    try:
        p = run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", video,
                 "-vn", "-map", "0:a:0", "-af", af,
                 "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", tmp], 3600, checkpoint=checkpoint)
        if p.returncode != 0:
            raise RuntimeError(f"抽音频失败：{p.stderr[-300:]}")
        os.replace(tmp, out)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return out


# ------------------------------------------------------------------ 说话人分离
DIARIZE_CLI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "diarize_cli.py")


def _verify_diarization_models(seg_model, emb_model):
    """启动分离前校验两个本地模型的 SHA-256；缺失/损坏都拒绝开始。"""
    if model_manager is None:
        raise RuntimeError("模型完整性校验不可用，已拒绝开始说话人分离")
    try:
        model_manager.verify_diarization_models(
            {"segmentation": seg_model, "embedding": emb_model})
    except model_manager.ModelDownloadError as exc:
        raise RuntimeError(f"说话人模型校验失败，已拒绝开始分离：{exc}") from exc


class Diarizer:
    """说话人分离代理：把持 GIL 的重活放进独立子进程。

    步骤3 根治卡顿：原来的 sd.process() 是单次 C++ 调用，全程持有 GIL，
    会把单进程 uvicorn 的事件循环冻住（6 分钟音频约 46 秒，2 小时约 16 分钟），
    期间视频流和所有 API 全部挂起。改由独立 CLI 进程执行，主进程轮询等待，
    GIL 不被占用，播放与服务照常响应。
    """

    def __init__(self, seg_model, emb_model, threshold=0.5, num_threads=0):
        self.seg_model = seg_model
        self.emb_model = emb_model
        self.threshold = threshold
        self.num_threads = num_threads

    def run(self, wav_path, timeout=7200, should_cancel=None):
        """在子进程执行分离。should_cancel 为可选取消回调（轮询期间调用）。
        timeout 秒后终止子进程；取消时也终止并抛 RuntimeError。
        启动子进程前先校验模型 SHA-256，损坏或缺文件时不开始分离。"""
        _verify_diarization_models(self.seg_model, self.emb_model)
        import tempfile
        fd, out_path = tempfile.mkstemp(suffix=".json", prefix="diar_")
        os.close(fd)
        try:
            script = _repo_path("app", "diarize_cli.py")
            if not runtime_paths.is_frozen() and not os.path.isfile(script):
                script = DIARIZE_CLI
            cli_args = [wav_path, self.seg_model, self.emb_model,
                        str(self.threshold), out_path]
            try:
                nt = int(self.num_threads or 0)
            except (TypeError, ValueError):
                nt = 0
            if nt > 0:
                cli_args.append(str(nt))
            cmd = runtime_paths.python_command(script, *cli_args)
            popen_kw = {"stdout": subprocess.DEVNULL, "stderr": subprocess.PIPE}
            if os.name == "nt":
                popen_kw["creationflags"] = _CREATE_NO_WINDOW
            proc = subprocess.Popen(cmd, **popen_kw)
            stderr_buf = bytearray()

            def _drain_stderr():
                """持续排空 stderr，避免子进程写满管道后阻塞到超时。"""
                try:
                    while True:
                        chunk = proc.stderr.read(4096) if proc.stderr else b""
                        if not chunk:
                            break
                        stderr_buf.extend(chunk)
                        if len(stderr_buf) > 64 * 1024:
                            del stderr_buf[:-16 * 1024]
                except (OSError, ValueError):
                    pass

            stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
            stderr_thread.start()
            deadline = time.time() + timeout
            while proc.poll() is None:
                if should_cancel and should_cancel():
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        try:
                            proc.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            pass
                    raise ASRCancelled("说话人分离已取消")
                if time.time() > deadline:
                    proc.kill()
                    # kill 后必须 wait 回收子进程，避免僵尸/句柄残留。
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        pass
                    raise RuntimeError(f"说话人分离超时（>{timeout}s）")
                time.sleep(0.3)
            stderr_thread.join(timeout=5)
            if proc.returncode != 0:
                err = bytes(stderr_buf)[-500:].decode("utf-8", "ignore")
                raise RuntimeError(f"分离子进程退出码 {proc.returncode}：{err}")
            with open(out_path, encoding="utf-8") as f:
                return json.load(f)
        finally:
            try:
                os.remove(out_path)
            except OSError:
                pass


def assign_speakers(segments, diar):
    if not diar:
        return segments
    for s in segments:
        best, best_ov = None, 0.0
        for d in diar:
            ov = min(s["end"], d["end"]) - max(s["start"], d["start"])
            if ov > best_ov:
                best, best_ov = d["speaker"], ov
        s["speaker"] = best
    return segments


# ------------------------------------------------------------------ 实体抽取
URL_RE = re.compile(r"(https?://[^\s，。；、）)\]}]+|www\.[^\s，。；、）)\]}]+)")
# 注意：不能用 \b —— Python 的 \w 包含中文，"Anthropic做" 之间不存在词边界
EN_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z][A-Za-z0-9\-\.\+]{2,20})(?![A-Za-z0-9])")
QUOTE_RE = re.compile(r"《([^》]{2,20})》")
STOP = {
    "the", "and", "that", "this", "with", "from", "your", "you", "for", "are", "was",
    "have", "has", "not", "but", "can", "will", "they", "our", "its", "his", "her",
    "www", "http", "https", "com", "org", "jpg", "png",
}
HIGH_VALUE = ("提示词", "思维链", "微调", "工作流", "智能体", "知识库", "向量", "检索", "评测")


def extract_entities(segments, ocr_blocks, max_terms=40, max_links=30, max_methods=20):
    """规则抽取：链接（画面+语音）、英文术语（仅语音）、方法关键词（仅语音）
    画面里的大段英文是文章正文，不做逐词抽取，否则噪声爆炸。"""
    bucket = {}

    def hit(t, v, start, meta=None):
        v = (v or "").strip(" .,;:!?()[]{}<>\"'")
        if len(v) < 2:
            return
        key = (t, v.lower())
        if key not in bucket:
            bucket[key] = {"type": t, "value": v, "start": start, "meta": {"starts": [start], **(meta or {})}}
        else:
            e = bucket[key]
            if start not in e["meta"]["starts"]:
                e["meta"]["starts"].append(start)

    for b in ocr_blocks:
        raw_start = b.get("start")
        if raw_start is None or raw_start == "":
            # 静态图片/动图没有时间轴：派生实体保留 None，不能伪造 00:00。
            start = None
        else:
            try:
                start = float(raw_start)
            except (TypeError, ValueError):
                start = 0.0
        meta = {"source": "ocr"}
        for key in ("source_kind", "source_ref", "source_label", "display_order"):
            if b.get(key) is not None:
                meta[key] = b.get(key)
        for u in URL_RE.findall(b.get("text") or ""):
            hit("link", u if u.startswith("http") else "https://" + u, start, meta)

    for s in segments:
        txt = s.get("text") or ""
        for u in URL_RE.findall(txt):
            hit("link", u, s["start"], {"source": "asr"})
        for w in EN_RE.findall(txt):
            if w.lower() not in STOP and 3 <= len(w) <= 20 and not w.isdigit():
                hit("term", w, s["start"], {"source": "asr"})
        for q in QUOTE_RE.findall(txt):
            hit("term", q, s["start"], {"source": "asr", "quoted": True})
        for kw in HIGH_VALUE:
            if kw in txt:
                hit("method", kw, s["start"], {"source": "asr", "context": txt[:60]})

    ents = []
    for e in bucket.values():
        starts = [value for value in e["meta"]["starts"] if value is not None]
        e["meta"]["count"] = len(e["meta"]["starts"])
        e["start"] = min(starts) if starts else None
        ents.append(e)

    def _order(entity):
        # 有真实时间的实体在前；图片派生实体时间未知，排在后面且可相互比较。
        return (entity["start"] is None, entity["start"] if entity["start"] is not None else 0.0)

    caps = {"link": max_links, "term": max_terms, "method": max_methods}
    out = []
    for t, cap in caps.items():
        group = [e for e in ents if e["type"] == t]
        group.sort(key=lambda e: (-e["meta"]["count"], *_order(e)))
        out.extend(group[:cap])
    out.sort(key=_order)
    return out


# ------------------------------------------------------------------ 可选增强
def _ocr_runtime_config(cfg):
    """合并全局 OCR 智能去重开关；DB 显式保存过时优先覆盖配置。"""
    ocr_cfg = dict(cfg.get("ocr") or {})
    for setting_key, config_key in (("ocr_dedup_phash", "dedup_phash"),
                                    ("ocr_scene_detect", "scene_detect")):
        try:
            if db.has_setting(setting_key):
                ocr_cfg[config_key] = bool(db.get_setting(setting_key, False))
        except Exception:
            pass
    return ocr_cfg


def _model_download_event(vid, payload):
    """把 WhisperDownloadTracker 的真实进度转成 SSE 事件；缺失字段不补造。"""
    if not isinstance(payload, dict):
        return None
    event = {"type": "model_download", "id": vid}
    for key in ("downloaded_bytes", "expected_bytes", "speed_bps"):
        value = payload.get(key)
        if (isinstance(value, (int, float)) and not isinstance(value, bool)
                and math.isfinite(value) and value >= 0):
            event[key] = int(round(value))
    percent = payload.get("percent")
    if (isinstance(percent, (int, float)) and not isinstance(percent, bool)
            and math.isfinite(percent)):
        event["percent"] = round(float(percent), 1)
    return event if len(event) > 2 else None


def _start_whisper_tracker(vid, models_dir):
    """本地 Whisper 启动前挂载下载进度跟踪；依赖缺失时安静跳过。"""
    tracker_cls = getattr(model_manager, "WhisperDownloadTracker", None)
    if tracker_cls is None:
        return None

    def on_progress(payload):
        event = _model_download_event(vid, payload)
        if event:
            events.publish(vid, event)

    try:
        tracker = tracker_cls(models_dir, on_progress=on_progress)
        tracker.start()
        return tracker
    except Exception:
        return None


def _stop_tracker(tracker):
    if tracker is None:
        return
    try:
        tracker.stop()
    except Exception:
        pass


# ------------------------------------------------------------------ 自动总结
def _auto_summary(vid):
    """任务完成后的自动总结：把 running → done/failed/skipped 广播给前端。

    llm_summary.summarize_async 的返回契约：成功=结果 dict；手动总结占用锁或
    结果属于已作废的旧轮次={"status":"skipped","error":""}；真实失败=None
    （原因已落库）。跳过不是失败，不能广播成 failed 让前端显示错误；真实失败
    但 DB 仍保留上次成功总结（done+overview）时广播 done+error，与 GET /summary
    的 done 保持一致。

    轮次栅栏：任务已删除或已进入新一轮处理（重处理/重建）时不再启动总结；
    旧轮次的结果迟到返回时，既不广播也不清事件缓冲，避免把新轮次的 SSE 清掉。
    """
    import llm_summary                 # 延迟导入：总结依赖只在真正总结时加载

    v = db.get(vid)
    if not v or v["status"] != "done":
        return                         # 已删除或新一轮已接管：旧轮次不得再启动总结
    epoch = int(v.get("result_epoch") or 0)
    started_at = db.start_summary(vid, expected_epoch=epoch)
    if started_at is None:
        return                         # 检查后轮次已被推进：旧轮次直接作废
    events.publish(vid, {"type": "summary", "status": "running", "id": vid,
                         "started_at": started_at})
    result = None
    def _on_summary_event(evt):
        if not isinstance(evt, dict):
            return
        if evt.get("type") == "status" and db.result_epoch(vid) == epoch:
            events.publish(vid, {"type": "summary_stage", "id": vid, **evt})

    try:
        if _accepts_keyword(llm_summary.summarize_async, "on_event"):
            result = llm_summary.summarize_async(vid, on_event=_on_summary_event)
        else:
            result = llm_summary.summarize_async(vid)
    except Exception as exc:
        db.save_summary(vid, {"status": "failed", "error": llm_summary.friendly_error(exc),
                              "model": "", "provider": "", "epoch": epoch})
    if db.result_epoch(vid) != epoch:
        return                         # 旧轮次迟到结果：不广播、不清新轮次缓冲
    status = (result or {}).get("status")
    if status == "done":
        event = {"status": "done", "error": ""}
    elif status == "skipped":
        event = {"status": "skipped", "error": ""}
    else:
        s = db.get_summary(vid) or {}
        if s.get("status") in ("done", "running") and s.get("overview"):
            # running 也可能包着上次成功总结；真实失败或异常时仍广播旧结果与错误，
            # 与 GET /summary 返回的 done 保持一致，避免前端误判为全新失败
            event = {"status": "done", "error": s.get("error", "")}
        else:
            event = {"status": "failed", "error": s.get("error", "")}
    events.publish(vid, {"type": "summary", "id": vid, **event})
    events.clear(vid)


def _diarization_enabled(cfg):
    if db.has_setting("diarization_enabled"):
        return bool(db.get_setting("diarization_enabled", False))
    return bool(cfg.get("diarization", {}).get("enabled", False))


def _speaker_auto_name_enabled(cfg):
    """说话人自动命名默认关闭：只有显式开关才允许把字幕发给付费 LLM。

    设置项用于桌面端持久开关；config 的 ``diarization.auto_name`` 供绿色版
    或测试显式启用，两者都未开启时保持关闭。
    """
    try:
        if db.has_setting("speaker_auto_name_enabled"):
            return bool(db.get_setting("speaker_auto_name_enabled"))
    except Exception:
        pass
    # 未保存过设置时保留 config 开关，便于绿色版/测试显式启用；
    # 新安装默认仍关闭。
    return bool((cfg.get("diarization") or {}).get("auto_name", False))


def _task_option_enabled(video, key, cfg):
    """任务有效开关：仅 options_customized=1 时读取任务局部值，否则读最新全局。

    旧库迁移留下的非空四项值没有定制标记，不能覆盖全局设置。
    """
    if video and video.get("options_customized") and video.get(key) is not None:
        return bool(video[key])
    if key == "diarization_enabled":
        return _diarization_enabled(cfg)
    if key == "ocr_enabled":
        return bool(db.get_setting(key, cfg.get("ocr", {}).get("enabled", True)))
    if key == "vision_enabled":
        return bool(db.get_setting(key, cfg.get("vision", {}).get("enabled", False)))
    return bool(db.get_setting(key, key == "asr_enabled"))


# ------------------------------------------------------------------ 主流程
def _unchanged_manual_speakers(vid, snapshot):
    """只返回仍与运行前快照一致的 manual 别名。

    用户可能在运行期间通过 API 改名：姓名或签名任一变化都说明库内已有更新的
    用户输入，不能再拿旧快照覆盖；别名被删除时同样不恢复。
    """
    current = {db.speaker_id(row.get("speaker")): row
               for row in db.get_speaker_aliases(vid)
               if row.get("source") == "manual"}
    kept = []
    for alias in snapshot:
        speaker = db.speaker_id(alias.get("speaker"))
        now = current.get(speaker)
        if now is None:
            continue
        if now.get("name") != alias.get("name"):
            continue
        if (now.get("signature") or "") != (alias.get("signature") or ""):
            continue
        kept.append(alias)
    return kept


def process(vid):
    v = db.get(vid)
    if not v or v["status"] not in db.RUNNABLE_STATUSES:
        return                            # 入口守卫：终态/等待确认/暂停一律不执行
    cfg = load_config()
    checkpoint = lambda: _checkpoint(vid)
    should_stop = lambda: not db.get(vid) or control.is_paused(vid)

    workdir = _work_dir(vid)
    os.makedirs(workdir, exist_ok=True)
    _checkpoint(vid)                      # 排队中暂停：下载前停住
    timings = _Timings()
    db.update(vid, workdir=workdir, status="downloading", stage="下载视频中", progress=10,
              started_at=db.now(), stage_timings="{}", ocr_status="pending", ocr_error=None,
              vision_status="pending", vision_error=None)

    # 混合内容清单：图片没有时间轴，清单只负责素材顺序与来源；
    # 视频/音频仍走原有下载、ASR、抽帧、OCR 与视觉路径。
    manifest = _load_task_manifest(v, workdir, allow_missing=True)
    if manifest is None and _is_image_source(v.get("source")):
        manifest = _synthetic_image_manifest(v["source"])
    manifest_images = _manifest_images(manifest, workdir) if manifest else []
    manifest_video = _usable_manifest_video(manifest, workdir) if manifest else None
    manifest_path_value = v.get("manifest_path") or None
    if manifest is not None and not manifest_path_value and not manifest.get("_synthetic"):
        manifest_path_value = _manifest_file_for(v, workdir) or None

    with _stage_timer(vid, timings, "download"):
        if manifest is not None:
            # 清单没有有效主视频时，恢复已有下载产物而不是把 video_path 清空。
            video = manifest_video["path"] if manifest_video else None
            reused_video = v.get("video_path")
            if (not video and not _manifest_is_image_only(manifest)
                    and reused_video and os.path.isfile(reused_video)):
                video = reused_video
            platform = v.get("platform") or "local"
            db.update(vid, stage="读取素材清单", progress=20)
            if v.get("force"):
                _discard_file(os.path.join(workdir, "audio.16k.wav"))
        else:
            # 复用已有下载产物：重新处理与暂停后继续都从磁盘上的视频继续，避免重复下载
            reused_video = v.get("video_path")
            if reused_video and os.path.isfile(reused_video):
                video, platform = reused_video, (v.get("platform") or metadata.detect_platform(v["source"]))
                db.update(vid, stage="复用已下载视频", progress=20)
            else:
                if _accepts_keyword(download, "vid"):
                    video, platform = download(v["source"], workdir, cfg, checkpoint,
                                               vid=vid)
                else:
                    video, platform = download(v["source"], workdir, cfg, checkpoint)
                if v.get("force"):
                    # force 重建会换掉视频文件，上一轮的音频/字幕不能继续复用
                    _discard_file(os.path.join(workdir, "audio.16k.wav"))
            # 下载器可能在下载过程中写入混合素材清单：下载后再读取一次。
            discovered = _load_task_manifest(v, workdir)
            if discovered is not None:
                manifest = discovered
        _checkpoint(vid)

    manifest_images = _manifest_images(manifest, workdir) if manifest else []
    manifest_video = _usable_manifest_video(manifest, workdir) if manifest else None
    if manifest is not None:
        # 主视频只取清单里已真实落盘的有效视频/音频素材：未绑定清单不得覆盖
        # 下载器刚拿到的真实视频；图片任务（含实况附属片段）仍然没有主视频。
        if manifest_video:
            video = manifest_video["path"]
        elif _manifest_is_image_only(manifest):
            video = None
        manifest_path_value = v.get("manifest_path") or None
        if not manifest_path_value and not manifest.get("_synthetic"):
            manifest_path_value = _manifest_file_for(v, workdir) or None
        _backfill_description(vid, manifest.get("description"))
    duration = probe_duration(video) if video else 0.0

    manifest_kind = _manifest_effective_kind(manifest, manifest_images, manifest_video)
    pure_audio = bool(video) and not manifest_images and (
        manifest_kind == "audio" or _is_pure_audio_media(video))
    video_visual = bool(video) and not pure_audio
    if manifest_video and manifest_video.get("kind") == "audio":
        video_visual = False
    if manifest is None:
        content_kind = "audio" if pure_audio else "video"
    else:
        content_kind = manifest_kind or (
            "mixed" if video and manifest_images else
            ("image" if manifest_images else ("audio" if pure_audio else "video")))
    if manifest_video:
        video_source = manifest_video
    else:
        video_source = {"kind": "video", "path": video or "",
                        "ref": os.path.abspath(video) if video else "",
                        "label": "视频", "order": 0, "has_audio": None}

    # 网络平台下载文件名是统一的 source.mp4，不能拿它当标题（会显示 "source"）；
    # 抖音优先采用抓取到的真实页面标题，其他任务沿用创建时的可读标题。
    if manifest is not None:
        fallback = (os.path.basename(manifest_images[0]["path"]) if manifest_images
                    else "图文内容")
        title = manifest.get("title") or v.get("title") or fallback
    elif platform == "local":
        title = os.path.basename(video)
    else:
        title = v.get("title") or os.path.splitext(os.path.basename(video))[0]
    title = metadata.clean_title(title) or title
    extra_meta = {}
    if platform == "bilibili" and metadata.is_bare_bilibili_id(title):
        bmeta = metadata.fetch_bilibili_meta(v.get("source") or url, timeout=10)
        if bmeta.get("title"):
            title = bmeta["title"]
        if not v.get("author") and bmeta.get("author"):
            extra_meta["author"] = bmeta["author"]
        if not v.get("description") and bmeta.get("description"):
            extra_meta["description"] = bmeta["description"]
    db.update(vid, video_path=video, platform=platform, duration=duration, title=title,
              content_kind=content_kind, manifest_path=manifest_path_value,
              status="processing", stage="下载完成", progress=25, **extra_meta)
    # 播放器可以开始加载了（下载阶段选中的任务此刻才拿到可播放地址）
    events.publish(vid, {"type": "ready", "duration": duration, "title": title})

    # 没拿到平台封面（抖音等）时，从成片抽一帧；纯图片任务用首张图片做封面
    if not v.get("cover_path"):
        cover = (_cover_rel_to_data(metadata.cover_from_video(video, workdir, duration))
                 if video_visual else "")
        if not cover and manifest_images:
            cover = _cover_from_image(manifest_images[0]["path"], workdir)
        if cover:
            db.update(vid, cover_path=cover)
            events.publish(vid, {"type": "cover"})

    _checkpoint(vid)
    if duration > 7200 and not v["force"]:
        confirm_stage = f"时长 {duration/3600:.1f} 小时，等待确认"
        db.update(vid, status="awaiting_confirm", stage=confirm_stage, progress=25)
        events.publish(vid, {"type": "status", "status": "awaiting_confirm",
                             "stage": confirm_stage, "progress": 25})
        return

    skip_visual_error = PURE_AUDIO_REASON if pure_audio else None
    if pure_audio:
        # 纯音频没有画面：抽帧、OCR 与画面语义全部跳过，但字幕转写照常进行。
        _set_ocr_status(vid, "skipped", PURE_AUDIO_REASON)
        _set_vision_status(vid, "skipped", PURE_AUDIO_REASON)
        db.update(vid, stage="纯音频模式 · 字幕转写中")
        events.publish(vid, {"type": "stage", "stage": "纯音频模式 · 字幕转写中"})

    visual_capable = video_visual or bool(manifest_images)
    asr_on = bool(video) and _task_option_enabled(v, "asr_enabled", cfg)
    if manifest_video and manifest_video.get("has_audio") is False:
        asr_on = False
    if asr_on and not has_audio_track(video):
        asr_on = False
        _append_warning(vid, "未检测到音轨，已跳过字幕转写")
    # 实况字幕独立于主视频：主视频静音/不存在时，有音轨的实况仍要转写。
    live_audio_images = _live_audio_images(
        manifest_images, _task_option_enabled(v, "asr_enabled", cfg))
    speaker_enabled = asr_on and _task_option_enabled(v, "diarization_enabled", cfg)
    vision_on = visual_capable and _task_option_enabled(v, "vision_enabled", cfg)

    def ocr_current():
        row = db.get(vid)
        if not row:
            return False
        return (_task_option_enabled(row, "ocr_enabled", cfg)
                and bool(cfg.get("ocr", {}).get("enabled", True)))

    ocr_on = visual_capable and ocr_current()
    # 纯图片任务（无主视频）在默认“仅字幕转写”预设下若 OCR 与视觉全关，会静默产出空结果；
    # 除非该任务明确做过单任务自定义，否则自动启用本地离线 OCR（不产生云端费用）。
    if (content_kind == "image" and not video and manifest_images
            and not ocr_on and not vision_on
            and not v.get("options_customized")
            and bool(cfg.get("ocr", {}).get("enabled", True))):
        ocr_on = True
    # 未启用的视觉模块立即落 skipped，避免在下载/抽帧阶段误显示为“等待中”
    if not pure_audio:
        if not ocr_on:
            _set_ocr_status(vid, "skipped", skip_visual_error)
        if not vision_on:
            _set_vision_status(vid, "skipped", skip_visual_error)
    manual_speakers = [a for a in db.get_speaker_aliases(vid) if a.get("source") == "manual"]
    db.clear_results(vid)
    db.update(vid, backend=None, stage="处理中", progress=30)
    asr_cfg = asr_config.resolve(cfg)
    override = (v.get("asr_backend_override") or "").strip()
    if override in ("local", "doubao"):
        asr_cfg["backend"] = override
    backend_actual = (asr_cfg.get("backend") or "local").lower()
    asr_cfg.setdefault("doubao", {})["enable_speaker_info"] = speaker_enabled
    # 把当前视频的标题/简介/标签传给本地转写，只挑选与本视频真正相关的专名进入 prompt
    ctx_parts = [str(v.get("title") or "").strip()]
    if v.get("description"):
        ctx_parts.append(str(v.get("description"))[:800])
    v_tags = v.get("tags") or []
    if isinstance(v_tags, list) and v_tags:
        ctx_parts.append(" ".join(str(t) for t in v_tags if t))
    asr_cfg.setdefault("local", {})["video_context"] = "\n".join(p for p in ctx_parts if p)

    prog = _ProgressTracker(vid, {
        "prep": 8 if (asr_on or (video_visual and (ocr_on or vision_on))) else 0,
        "asr": 36 if asr_on else 0,
        "diarize": 18 if speaker_enabled else 0,
        "ocr": 26 if (video_visual and ocr_on) else 0,
        "vision": 24 if (video_visual and vision_on) else 0,
        "images": 30 if (manifest_images and (ocr_on or vision_on)) else 0,
    }, base=30, span=60)

    if asr_on:
        base_asr_stage = "本地字幕转写中" if backend_actual == "local" else "云端字幕转写中"
        work_stage = f"纯音频 · {base_asr_stage}" if pure_audio else base_asr_stage
    elif video_visual and (ocr_on or vision_on):
        work_stage = "提取视频画面中"
    elif manifest_images:
        work_stage = "图片分析中"
    else:
        work_stage = "处理中"
    db.update(vid, stage=work_stage, progress=30)
    events.publish(vid, {"type": "stage", "stage": work_stage, "progress": 30})

    def _on_segment(seg, idx):
        seg = dict(seg)
        if not speaker_enabled:
            seg.pop("speaker", None)
        if not db.get(vid):
            raise ASRCancelled("任务已删除")
        if control.is_paused(vid):
            raise _Paused()
        db.append_segment(vid, seg, idx)
        frac = min(seg["end"] / max(duration, 1), 1.0)
        stage_txt = f"字幕转写 {int(seg['end'])}s / {int(duration)}s"
        pct = prog.set("asr", frac, stage=stage_txt, publish=False)
        events.publish(vid, {"type": "segment", "idx": idx, "segment": seg,
                             "progress": pct, "stage": stage_txt})

    models_dir = _models_dir(cfg)
    ocr_cfg = _ocr_runtime_config(cfg)
    dcfg = cfg.get("diarization", {})
    vision_cfg = dict(cfg.get("vision", {}))
    for key in ("api_base", "model"):
        saved = db.get_setting("vision_" + key, None)
        if saved:
            vision_cfg[key] = saved
    vision_cfg["api_key"] = db.get_setting("vision_api_key", "")
    abort = threading.Event()
    module_should_stop = lambda: abort.is_set() or should_stop()
    asr = None
    segments = []
    diar = []
    ocr = {"blocks": [], "status": "skipped"}
    vision = {"blocks": [], "status": "skipped"}

    gates = _ResourceGates()
    gate = gates.cpu
    local_asr_dev = _resolve_local_asr_device(asr_cfg) if asr_on else "cpu"
    ocr_dev = _resolve_ocr_device(ocr_cfg) if (video_visual and ocr_on) else "cpu"
    # 本轮是否已有启用模块因取消而交出空结果。即使暂停标志被用户快速清掉，
    # 这种轮次也不能继续落 done，必须让出给 resume 重新入队后的下一轮。
    round_cancelled = False
    with _abandon_modules_on_yield(abort, vid, ocr_on, vision_on), \
            ThreadPoolExecutor(max_workers=6) as pool:
        # 阶段一（外部进程 / IO）：音频提取与共享抽帧互不依赖，可以并行。
        # 二者不占 CPU 许可——ffmpeg 在子进程里跑，这里只轮询。
        audio_future = None
        frames_future = None
        if asr_on:
            audio_loudnorm = bool(asr_cfg.get("audio_loudnorm", False))
            audio_future = pool.submit(
                _measure, timings, "extract_audio",
                lambda: (extract_audio(video, workdir, checkpoint, loudnorm=audio_loudnorm)
                         if _accepts_keyword(extract_audio, "loudnorm")
                         else extract_audio(video, workdir, checkpoint)))
        if video_visual and (ocr_on or vision_on):
            sample_kwargs = {
                "fps": ocr_cfg.get("fps", 0.2),
                "max_frames": ocr_cfg.get("max_frames", 400),
                "max_width": ocr_cfg.get("max_width", 1280),
                "scene_detect": bool(ocr_cfg.get("scene_detect", False)),
                "scene_threshold": ocr_cfg.get("scene_threshold", 0.15),
                "should_stop": module_should_stop,
            }
            if _accepts_keyword(ocr_frames.sample_frames, "min_scene_interval"):
                sample_kwargs["min_scene_interval"] = ocr_cfg.get("min_scene_interval", 1.0)
            if _accepts_keyword(ocr_frames.sample_frames, "hwaccel"):
                sample_kwargs["hwaccel"] = ocr_cfg.get("hwaccel", "none")
            frames_future = pool.submit(
                _measure, timings, "frames",
                lambda: ocr_frames.sample_frames(
                    video, os.path.join(workdir, "frames"), **sample_kwargs))

        # 阶段二（依赖音频）：字幕转写与本地分离都要等音频就绪。本地字幕转写、
        # 本地分离与画面文字转写共用任务内 CPU 许可，任意时刻只有一个真正占 CPU。
        # 云端字幕转写只是网络提交/轮询，不取许可，可让 OCR 并行；只有失败回退
        # 本地时才通过 local_context 重新取同一许可。本地入口自身等许可的时间不
        # 计入 asr 阶段；云端回退等许可的时间属于该次转写墙钟，仍计入 asr。
        if asr_on and video_visual and (ocr_on or vision_on):
            db.update(vid, stage="提取音频与抽帧中")
            events.publish(vid, {"type": "progress", "stage": "提取音频与抽帧中",
                                 "progress": prog.current()})
        elif asr_on:
            db.update(vid, stage="提取音频中")
            events.publish(vid, {"type": "progress", "stage": "提取音频中",
                                 "progress": prog.current()})
        elif video_visual and (ocr_on or vision_on):
            db.update(vid, stage="抽取视频帧中")
            events.publish(vid, {"type": "progress", "stage": "抽取视频帧中",
                                 "progress": prog.current()})
        audio = audio_future.result() if audio_future else None
        if audio_future:
            prog.set("prep", 0.5 if frames_future else 1.0)
        _checkpoint(vid)

        cloud_fallback_held = {"gate": None}

        def _switch_cloud_fallback_to_cpu_gate():
            if cloud_fallback_held["gate"] is gates.cpu:
                return
            if cloud_fallback_held["gate"] is not None:
                cloud_fallback_held["gate"].release()
                cloud_fallback_held["gate"] = None
            if not gates.cpu.acquire(module_should_stop):
                raise ASRCancelled("CUDA 回退 CPU 等待许可时任务已暂停或删除")
            cloud_fallback_held["gate"] = gates.cpu

        @contextmanager
        def local_context():
            """云端回退本地时按本地设备取对应资源许可；拿不到抛 ASRCancelled。"""
            target_gate = gates.gpu if local_asr_dev == "cuda" else gates.cpu
            if not target_gate.acquire(module_should_stop):
                raise ASRCancelled("等待计算许可时任务已暂停或删除")
            cloud_fallback_held["gate"] = target_gate
            try:
                yield
            finally:
                if cloud_fallback_held["gate"] is not None:
                    cloud_fallback_held["gate"].release()
                    cloud_fallback_held["gate"] = None

        def on_asr_status(message):
            """CUDA→CPU 回退等运行提示：同步到任务阶段、SSE 与日志。"""
            text = str(message or "").strip()
            if not text:
                return
            try:
                db.update(vid, stage=text[:300])
                events.publish(vid, {"type": "stage", "stage": text[:300]})
            except Exception:
                pass
            log.info(text)

        def _transcribe(on_device_fallback=None):
            extra = {}
            if backend_actual != "local":
                # 只有云端才可能需要回退，本地入口已由 run_asr 持许可
                extra["local_context"] = local_context
            if _accepts_keyword(transcribe, "on_status"):
                extra["on_status"] = on_asr_status
            if (on_device_fallback is not None
                    and _accepts_keyword_or_varkw(transcribe, "on_device_fallback")):
                extra["on_device_fallback"] = on_device_fallback
            return transcribe(
                audio, asr_cfg, models_dir, on_segment=_on_segment,
                effective_backend=backend_actual, should_stop=module_should_stop,
                **extra)

        def run_asr():
            if backend_actual != "local":
                # 云端网络期不持许可：画面文字转写可同时跑；
                # 若云端回退本地 CUDA 后又动态降级 CPU，通过同一回调切换持锁
                cb = (_switch_cloud_fallback_to_cpu_gate
                      if local_asr_dev == "cuda" else None)
                return _measure(timings, "asr",
                                lambda: _transcribe(on_device_fallback=cb))
            initial_gate = gates.gpu if local_asr_dev == "cuda" else gates.cpu
            if not initial_gate.acquire(module_should_stop):
                raise ASRCancelled("等待计算许可时任务已暂停或删除")
            held = {"gate": initial_gate}

            def switch_to_cpu_gate():
                if held["gate"] is gates.cpu:
                    return
                if held["gate"] is not None:
                    held["gate"].release()
                    held["gate"] = None
                if not gates.cpu.acquire(module_should_stop):
                    raise ASRCancelled("CUDA 回退 CPU 等待许可时任务已暂停或删除")
                held["gate"] = gates.cpu

            try:
                stage = "本地模型准备中（首次运行可能下载）"
                db.update(vid, stage=stage)
                events.publish(vid, {"type": "stage", "stage": stage})
                tracker = _start_whisper_tracker(vid, models_dir)
                try:
                    cb = switch_to_cpu_gate if local_asr_dev == "cuda" else None
                    return _measure(timings, "asr", lambda: _transcribe(on_device_fallback=cb))
                finally:
                    _stop_tracker(tracker)
            finally:
                if held["gate"] is not None:
                    held["gate"].release()
                    held["gate"] = None

        def run_diarization():
            with gates.cpu.hold(module_should_stop) as granted:
                if not granted:
                    # 等许可期间被暂停/删除：明确返回取消，不能当成“分离结果为 0”继续
                    raise ASRCancelled("等待 CPU 许可时任务已暂停或删除")
                prog.set("diarize", 0.1, stage="说话人分离中")
                seg_model = _resolve_model_path(dcfg["segmentation_model"], cfg)
                emb_model = _resolve_model_path(dcfg["embedding_model"], cfg)
                _verify_diarization_models(seg_model, emb_model)
                engine = (Diarizer(seg_model, emb_model,
                                   float(dcfg.get("threshold", 0.5)),
                                   num_threads=dcfg.get("num_threads", 0))
                          if _accepts_keyword(Diarizer, "num_threads")
                          else Diarizer(seg_model, emb_model,
                                        float(dcfg.get("threshold", 0.5))))
                res = _measure(timings, "diarize",
                               lambda: engine.run(audio, should_cancel=module_should_stop))
                prog.set("diarize", 1.0)
                return res

        asr_future = pool.submit(run_asr) if asr_on else None
        diar_future = (pool.submit(run_diarization)
                       if speaker_enabled and backend_actual == "local" else None)
        frame_error = None
        frames_cancelled = False
        try:
            sampled = frames_future.result() if frames_future else None
            if frames_future:
                prog.set("prep", 1.0)
        except Exception as e:
            if _frames_cancelled(e):
                # 抽帧是协作式取消：即使暂停标志刚被快速清掉，也必须落 cancelled 并让出本轮
                frames_cancelled = True
                abort.set()
                _mark_abandoned(vid, "ocr_status", _set_ocr_status, _OCR_ABANDONED_STATUSES)
                _mark_abandoned(vid, "vision_status", _set_vision_status,
                                _OCR_ABANDONED_STATUSES)
                checkpoint()            # 仍在暂停/已删除：按 _Paused/_Canceled 退出
                round_cancelled = True
                sampled = None
            else:
                checkpoint()
                frame_error = e
                sampled = None
        ocr_on = visual_capable and ocr_current()
        if video_visual and ocr_on and sampled is None and frames_future is None:
            try:
                sample_kwargs = {
                    "fps": ocr_cfg.get("fps", 0.2),
                    "max_frames": ocr_cfg.get("max_frames", 400),
                    "max_width": ocr_cfg.get("max_width", 1280),
                    "scene_detect": bool(ocr_cfg.get("scene_detect", False)),
                    "scene_threshold": ocr_cfg.get("scene_threshold", 0.15),
                    "should_stop": module_should_stop,
                }
                if _accepts_keyword(ocr_frames.sample_frames, "min_scene_interval"):
                    sample_kwargs["min_scene_interval"] = ocr_cfg.get("min_scene_interval", 1.0)
                if _accepts_keyword(ocr_frames.sample_frames, "hwaccel"):
                    sample_kwargs["hwaccel"] = ocr_cfg.get("hwaccel", "none")
                sampled = _measure(timings, "frames",
                                   lambda: ocr_frames.sample_frames(
                                       video, os.path.join(workdir, "frames"),
                                       **sample_kwargs))
            except Exception as e:
                if not _frames_cancelled(e):
                    checkpoint()
                    frame_error = e
                else:
                    frames_cancelled = True
                    abort.set()
                    _mark_abandoned(vid, "ocr_status", _set_ocr_status,
                                    _OCR_ABANDONED_STATUSES)
                    checkpoint()
                    round_cancelled = True

        # 阶段三（依赖共享帧）：画面文字转写与画面语义转写。前者是 CPU 重模块，
        # 等许可；后者是网络请求，不占许可，因此每个批次都能与本地计算重叠。
        def on_ocr_progress(progress):
            event = _ocr_progress_event(vid, progress)
            if event:
                events.publish(vid, event)
                total = event.get("frames_total") or 0
                done = event.get("frames_done") or 0
                if total > 0:
                    prog.set("ocr", done / total,
                             stage=f"画面文字转写中 {done}/{total} 帧")

        def on_ocr_status(payload):
            if not isinstance(payload, dict):
                return
            msg = str(payload.get("message") or "").strip()
            if msg:
                db.update(vid, stage=msg[:300])
                events.publish(vid, {"type": "stage", "stage": msg[:300],
                                     "progress": prog.current()})

        # on_progress / on_status 是可选参数：run_ocr 声明了才传，避免旧实现/旧替身因未知关键字失败
        pass_progress = _accepts_keyword(ocr_frames.run_ocr, "on_progress")
        pass_ocr_status = _accepts_keyword(ocr_frames.run_ocr, "on_status")
        ocr_future = None
        ocr_result_holder = {"result": None}

        def run_ocr():
            ocr_gate = gates.gpu if ocr_dev == "cuda" else gates.cpu
            ready_at = time.monotonic()
            granted, queued_ms = ocr_gate.acquire_wait(module_should_stop)
            if not granted:
                # 等许可期间保持 pending；放弃时直接清成 cancelled，不写 running
                _set_ocr_status(vid, "cancelled")
                return {"status": "cancelled", "blocks": [], "error": None}
            # OCR 就绪到取得许可的真实等待；从未排队就不写这个键（不伪造 0 等待）
            waited_ms = (None if queued_ms is None
                         else max(0, round((time.monotonic() - ready_at) * 1000)))
            try:
                if waited_ms is not None and waited_ms >= 100:
                    # 只有实质排队（≥ 一个轮询周期）才落库；纯调度抖动不算等待
                    _set_timing(timings, "ocr_wait_ms", waited_ms)
                _set_ocr_status(vid, "running")
                if module_should_stop():
                    # 取到许可后、写 running 之前恰好被中止：立即纠正，不留 running
                    _set_ocr_status(vid, "cancelled")
                    return {"status": "cancelled", "blocks": [], "error": None}
                kwargs = {"should_stop": module_should_stop, "sampled": sampled}
                if pass_progress:
                    kwargs["on_progress"] = on_ocr_progress
                if pass_ocr_status:
                    kwargs["on_status"] = on_ocr_status
                res = _measure(timings, "ocr", lambda: ocr_frames.run_ocr(
                    video, os.path.join(workdir, "frames"), ocr_cfg, **kwargs))
                prog.set("ocr", 1.0)
                return res
            finally:
                ocr_gate.release()

        def on_vision_status(evt):
            if not isinstance(evt, dict):
                return
            phase = evt.get("phase") or ""
            cur = evt.get("current") or 0
            tot = evt.get("total") or 0
            if phase == "batch" and tot > 0:
                prog.set("vision", cur / tot,
                         stage=f"画面语义转写中 {cur}/{tot} 批")
            elif phase == "batch_retry" and tot > 0:
                stage_txt = f"画面语义第 {cur}/{tot} 批限流/重试中（第 {evt.get('attempt', 2)} 次）"
                db.update(vid, stage=stage_txt[:300])
                events.publish(vid, {"type": "stage", "stage": stage_txt[:300],
                                     "progress": prog.current()})
            elif phase == "batch_split" and tot > 0:
                stage_txt = f"画面语义第 {cur}/{tot} 批输出超长，自动拆批重试"
                db.update(vid, stage=stage_txt[:300])
                events.publish(vid, {"type": "stage", "stage": stage_txt[:300],
                                     "progress": prog.current()})
            events.publish(vid, {"type": "vision_progress", "id": vid, **evt})

        def run_vision():
            # 自适应视觉-OCR 协同：
            # - wait_for_ocr="auto"（默认）：GPU OCR 仅需几秒，等其完成后把干净 OCR
            #   文本喂给视觉模型做深度融合与纠偏；CPU OCR 较慢时不阻塞，立即用像素差分
            #   + 场景聚类并发启动视觉。
            # - wait_for_ocr=True/False：显式覆盖。
            wait_mode = vision_cfg.get("wait_for_ocr", "auto")
            should_wait_ocr = (
                wait_mode is True
                or (str(wait_mode).strip().lower() == "auto" and ocr_dev == "cuda")
            )
            if (ocr_on and ocr_future is not None and not frames_cancelled
                    and frame_error is None):
                if should_wait_ocr or ocr_future.done():
                    try:
                        ocr_result_holder["result"] = ocr_future.result()
                    except Exception:
                        ocr_result_holder["result"] = None
            if module_should_stop():
                _set_vision_status(vid, "cancelled")
                return {"status": "cancelled", "blocks": [], "error": None}
            _set_vision_status(vid, "running")
            kwargs = {"should_stop": module_should_stop}
            result = ocr_result_holder.get("result")
            blocks = result.get("blocks") if isinstance(result, dict) else None
            effective_vision_cfg = dict(vision_cfg)
            if (blocks and _accepts_keyword(vision_understanding.run_vision,
                                            "ocr_blocks")):
                kwargs["ocr_blocks"] = blocks
            elif not blocks:
                effective_vision_cfg.setdefault("pixel_weight", True)
            if _accepts_keyword(vision_understanding.run_vision, "video_id"):
                kwargs["video_id"] = vid
            if _accepts_keyword(vision_understanding.run_vision, "on_status"):
                kwargs["on_status"] = on_vision_status
            res = _measure(timings, "vision",
                           lambda: vision_understanding.run_vision(
                               sampled, effective_vision_cfg, **kwargs))
            prog.set("vision", 1.0)
            return res

        if frames_cancelled:
            pass                         # 状态已在取消分支落为 cancelled，本轮稍后让出
        elif video_visual and ocr_on and frame_error is None:
            # 状态保持 pending：真正拿到许可后由 run_ocr 写 running
            ocr_future = pool.submit(run_ocr)
        elif video_visual and ocr_on:
            timings["ocr"] = 0
            _set_ocr_status(vid, "failed", f"共享抽帧失败（已跳过）：{frame_error}"[:300])
        elif ocr_on and manifest_images:
            pass                         # 静态图片没有共享抽帧，等图片模块落最终状态
        else:
            timings["ocr"] = 0
            if (db.get(vid) or {}).get("ocr_status") != "skipped":
                _set_ocr_status(vid, "skipped", skip_visual_error)
        if frames_cancelled:
            pass
        elif video_visual and vision_on and frame_error is None:
            # 状态保持 pending，待进入 run_vision（完成 OCR 等待后）再置 running
            vision_future = pool.submit(run_vision)
        elif video_visual and vision_on:
            timings["vision"] = 0
            _set_vision_status(vid, "failed", f"共享抽帧失败（已降级）：{frame_error}"[:300])
        elif vision_on and manifest_images:
            pass
        else:
            timings["vision"] = 0
            if (db.get(vid) or {}).get("vision_status") != "skipped":
                _set_vision_status(vid, "skipped", skip_visual_error)

        try:
            if asr_future:
                asr = asr_future.result()
        except (_Paused, _Canceled):
            # 段落回调里抛出的暂停/删除：让仍在跑的模块停下，并把它们标成 cancelled
            abort.set()
            _mark_abandoned(vid, "ocr_status", _set_ocr_status, _OCR_ABANDONED_STATUSES)
            _mark_abandoned(vid, "vision_status", _set_vision_status, _OCR_ABANDONED_STATUSES)
            raise
        except ASRCancelled:
            abort.set()
            _mark_abandoned(vid, "ocr_status", _set_ocr_status, _OCR_ABANDONED_STATUSES)
            _mark_abandoned(vid, "vision_status", _set_vision_status, _OCR_ABANDONED_STATUSES)
            checkpoint()
            return
        except (ASRConfigError, ASRError) as e:
            abort.set()
            _mark_abandoned(vid, "ocr_status", _set_ocr_status, _OCR_ABANDONED_STATUSES)
            _mark_abandoned(vid, "vision_status", _set_vision_status, _OCR_ABANDONED_STATUSES)
            if control.is_paused(vid):
                raise _Paused()
            db.update(vid, status="failed", error=str(e)[:500], stage="字幕转写失败",
                      finished_at=db.now())
            events.publish(vid, {"type": "status", "status": "failed", "error": str(e)[:300]})
            events.clear(vid, keep_last=1)      # 终态：释放本轮阶段事件，只留失败通知
            return

        if asr is not None:
            prog.set("asr", 1.0)
            _record_asr_metrics(timings, asr)
            if asr.get("fallback_from"):
                warn = f"云端字幕转写失败，已自动回退本地字幕转写：{asr.get('fallback_reason', '')}"[:300]
                combined = _append_warning(vid, warn)
                events.publish(vid, {"type": "status", "status": "processing", "error": combined})
            asr_meta = asr.get("meta") if isinstance(asr.get("meta"), dict) else {}
            if asr_meta.get("device_fallback_reason"):
                dev_warn = f"GPU 字幕转写不可用，已回退 CPU：{asr_meta['device_fallback_reason']}"[:300]
                combined = _append_warning(vid, dev_warn)
                events.publish(vid, {"type": "status", "status": "processing", "error": combined})
            segments = asr["segments"]
            if not speaker_enabled:
                for segment in segments:
                    segment.pop("speaker", None)
            db.update(vid, backend=asr["backend"])
            if speaker_enabled and asr["backend"] != "doubao" and diar_future is None:
                diar_future = pool.submit(run_diarization)

        if diar_future:
            try:
                diar = diar_future.result()
            except ASRCancelled:
                # 暂停/删除导致的取消不是“分离失败”，本轮结果不完整，必须让出重跑
                round_cancelled = True
                abort.set()
                _mark_abandoned(vid, "ocr_status", _set_ocr_status, _OCR_ABANDONED_STATUSES)
                _mark_abandoned(vid, "vision_status", _set_vision_status,
                                _OCR_ABANDONED_STATUSES)
                checkpoint()
            except Exception as e:
                # 分离失败是降级跳过，不 abort：画面文字/画面语义转写仍在跑，不能连带取消它们
                checkpoint()
                _append_warning(vid, f"说话人分离失败（已跳过）：{e}"[:300])
        else:
            timings["diarize"] = 0
        if speaker_enabled and segments:
            segments = assign_speakers(segments, diar)
            # 内存段没有 idx（idx 是落库参数）。补上后再算签名与命名，
            # 否则 auto 姓名的签名与库内发言段签名永远不一致。
            for index, segment in enumerate(segments):
                segment["idx"] = index
            db.update_speakers(vid, segments)
            db.restore_manual_speakers(
                vid, _unchanged_manual_speakers(vid, manual_speakers))
            if _speaker_auto_name_enabled(cfg):
                db.update(vid, stage="AI 命名说话人中")
                events.publish(vid, {"type": "progress", "stage": "AI 命名说话人中",
                                     "progress": prog.current()})
                try:
                    speaker_names.resolve_names(vid, segments)
                except Exception as exc:
                    # 自动命名只是增强项，失败不能拖垮任务；但必须可见，
                    # 不能像旧实现那样 except: pass 静默吞掉。
                    message = f"说话人自动命名失败（已跳过）：{type(exc).__name__}: {exc}"[:300]
                    log.warning(message)
                    _append_warning(vid, message)
                    events.publish(vid, {"type": "speaker_names", "status": "failed",
                                         "error": message[:300]})
            events.publish(vid, {"type": "speakers", "speaker_defs": db.get_speakers(vid),
                                 "speakers": [r.get("speaker") for r in segments]})

        if video_visual and ocr_on and frame_error is None and not frames_cancelled \
                and ocr_future is not None:
            try:
                ocr = ocr_future.result()
                _tag_blocks(ocr.get("blocks"), video_source)
                _record_ocr_metrics(timings, ocr)
                if ocr.get("device_fallback_reason"):
                    _append_warning(vid, str(ocr["device_fallback_reason"])[:300])
                if ocr.get("status") == "cancelled":
                    # 模块已取消：即使暂停标志被快速清掉，本轮也不能落 done
                    round_cancelled = True
                    abort.set()
                    _set_ocr_status(vid, "cancelled", ocr.get("error"))
                    checkpoint()
                else:
                    _set_ocr_status(vid, ocr.get("status", "failed"), ocr.get("error"))
            except Exception as e:
                checkpoint()
                _set_ocr_status(vid, "failed", f"画面文字转写失败（已跳过）：{e}"[:300])
        if video_visual and vision_on and frame_error is None and not frames_cancelled \
                and vision_future is not None:
            try:
                vision = vision_future.result()
                _tag_blocks(vision.get("blocks"), video_source)
                if vision.get("status") == "cancelled":
                    round_cancelled = True
                    abort.set()
                    _set_vision_status(vid, "cancelled", vision.get("error"))
                    checkpoint()
                else:
                    _set_vision_status(vid, vision.get("status", "failed"),
                                       vision.get("error"))
            except Exception as e:
                checkpoint()
                _set_vision_status(vid, "failed", f"画面语义转写失败（已降级）：{e}"[:300])

        if (not round_cancelled and not abort.is_set() and manifest_images
                and (ocr_on or vision_on)):
            if ocr_on and not video_visual:
                _set_ocr_status(vid, "running")
            if vision_on and not video_visual:
                _set_vision_status(vid, "running")
            try:
                image_ocr, image_vision = _run_image_assets(
                    vid, manifest_images, ocr_on, vision_on, workdir,
                    ocr_cfg, vision_cfg, module_should_stop, gate, timings,
                    on_image_progress=lambda done, total, st: prog.set(
                        "images", done / max(total, 1), stage=st))
            except Exception as e:
                checkpoint()
                image_ocr = {"status": "failed", "blocks": [], "error": str(e)}
                image_vision = {"status": "failed", "blocks": [], "error": str(e)}
            if (image_ocr.get("status") == "cancelled"
                    or image_vision.get("status") == "cancelled"):
                round_cancelled = True
                abort.set()
                checkpoint()
            if ocr_on:
                ocr = _merge_channel_results([ocr, image_ocr])
                _record_ocr_metrics(timings, image_ocr)
                _set_ocr_status(vid, ocr.get("status", "failed"), ocr.get("error"))
            if vision_on:
                vision = _merge_channel_results([vision, image_vision])
                _set_vision_status(vid, vision.get("status", "failed"),
                                   vision.get("error"))

    # 实况字幕：只针对真实有音轨的实况片段。放在主视频/图片模块之后，
    # 保证单段失败或暂停不会回头取消已完成的结果。
    if live_audio_images and not round_cancelled and not abort.is_set():
        try:
            segments.extend(_transcribe_live_images(
                vid, live_audio_images, asr_cfg, models_dir, backend_actual, gate,
                timings, workdir, checkpoint, module_should_stop, on_asr_status,
                local_context, len(segments),
                progress_base=70 if asr_on else 40))
        except (_Paused, _Canceled):
            abort.set()
            raise
        except ASRCancelled:
            abort.set()
            checkpoint()
            return

    _checkpoint(vid)
    if round_cancelled:
        # 快速 resume 已清掉暂停标志，但本轮启用模块交出了空结果：
        # 不落 done，按让出处理；resume 已把任务重新入队，由下一轮完整重跑，
        # 备份快照也得以保留到下一轮真正成功/失败。
        raise _Paused()
    db.update(vid, stage_timings=_dump_timings(timings))
    with _stage_timer(vid, timings, "finalize"):
        db.update(vid, stage="整理结果中", progress=90)
        events.publish(vid, {"type": "progress", "stage": "整理结果中", "progress": 90})

        def _ocr_score(block):
            score = block.get("score")
            if score is not None:
                return score
            lines = block.get("lines") or []
            return (sum(l.get("score", 0) for l in lines) / len(lines)) if lines else 0

        db.save_ocr(vid, [{"start": b["start"], "end": b["end"], "text": b["text"],
                           "score": _ocr_score(b),
                           "source_kind": b.get("source_kind"),
                           "source_ref": b.get("source_ref"),
                           "source_label": b.get("source_label"),
                           "display_order": b.get("display_order")}
                          for b in ocr.get("blocks", [])])
        db.save_visual(vid, vision.get("blocks", []))
        db.save_entities(vid, extract_entities(segments, ocr.get("blocks", [])))
        events.publish(vid, {"type": "extras", "progress": 96})
        _checkpoint(vid)
    # 真正走完才落 done：db.update 会同时把本轮标记为完整（result_complete=1），
    # 备份的提交/丢弃据此区分“本轮已完成”和“本轮中断”
    db.update(vid, status="done", stage="", progress=100,
              finished_at=db.now())

    # 复核真实状态：暂停若恰好落在最后一个检查点与 done 之间，暂停保护会让状态
    # 仍停在 paused（本轮结果并未完整落库）。此时既不能广播 done，也不能启动
    # 自动总结，按让出处理，保留 paused 与 staging 等 resume。
    final = db.get(vid)
    if not final:
        raise _Canceled()               # 落 done 前后被删除
    if final["status"] != "done":
        raise _Paused()

    # 自动总结：默认开启（与历史行为一致），商业成本护栏允许用户显式关闭；
    # 关闭时只广播 skipped，不启动后台总结，用户仍可手动生成。
    events.publish(vid, {"type": "done", "segments": len(segments)})
    try:
        auto_summary_enabled = db.get_setting("auto_summarize_enabled", True)
    except Exception:
        auto_summary_enabled = True
    if auto_summary_enabled is False:
        events.publish(vid, {"type": "summary", "id": vid, "status": "skipped",
                             "error": "已关闭自动总结，可手动点击生成"})
        events.clear(vid, keep_last=1)      # 终态：保留“已跳过总结”通知即可
        return
    threading.Thread(target=_auto_summary, args=(vid,), daemon=True).start()
