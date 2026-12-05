#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
画面文字转写（OCR）
流程：完整时间轴抽帧 → RapidOCR 文字识别 → 过滤低置信 → 相邻同文合并 → 抽取 URL/邮箱
输出：
{
  "enabled": true,
  "engine": "rapidocr-onnxruntime",
  "frames": 120,
  "frames_total": 120,          # 时间轴位置总数
  "frames_reused": 7,           # SHA-256 精确复用 + 可选 dHash 相邻帧复用位置数
  "engines_initialized": 4,     # 实际构造成功的 RapidOCR 实例数
  "init_ms": 523.4,             # 引擎构造耗时之和（累计墙钟，不含识别）
  "inference_ms": 1820.7,       # 引擎识别调用耗时之和（累计墙钟，不含构造/哈希/合并）
  "interval": 5.0,
  "blocks": [{"start": 0.0, "end": 15.0, "text": "...", "lines": [...], "urls": [...],
              "frame_path": "frames/f_00001.jpg"}],
  "urls": ["https://..."],
  "status": "ok|partial|failed|cancelled",
  "error": null
}
"""
import difflib
import hashlib
import os
import re
import subprocess
import sys
import threading
import time
import warnings
from concurrent.futures import ThreadPoolExecutor

URL_RE = re.compile(r"(https?://[^\s，。；、）)\]]+|www\.[^\s，。；、）)\]]+|[a-zA-Z0-9-]+\.(?:com|cn|net|org|io|ai)(?:/[^\s，。；、）)\]]*)?)")
EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # Windows 下不弹黑窗
_SHOWINFO_RE = re.compile(
    r"Parsed_showinfo.*?\bn:\s*(\d+).*?\bpts_time:\s*(-?\d+(?:\.\d+)?)")
_FFMPEG_VERSION_RE = re.compile(r"ffmpeg version\s+(\d+)\.(\d+)")
_ffmpeg_version_cache = None
_ffmpeg_version_checked = False


def _ffmpeg_version():
    """返回 (major, minor, patch) 或 None；探测失败不缓存失败结果。"""
    global _ffmpeg_version_cache, _ffmpeg_version_checked
    if _ffmpeg_version_checked:
        return _ffmpeg_version_cache
    kwargs = {"capture_output": True, "text": True, "timeout": 10}
    if os.name == "nt" and _CREATE_NO_WINDOW:
        kwargs["creationflags"] = _CREATE_NO_WINDOW
    try:
        proc = subprocess.run(["ffmpeg", "-version"], **kwargs)
        text = (proc.stdout or "") + " " + (proc.stderr or "")
    except Exception:
        return None
    match = _FFMPEG_VERSION_RE.search(text)
    if not match:
        return None
    version = (int(match.group(1)), int(match.group(2)))
    _ffmpeg_version_cache = version
    _ffmpeg_version_checked = True
    return version


def scene_detection_support():
    """场景检测是否可用；不可用时返回可读的禁用原因。

    ``-fps_mode vfr`` 从 FFmpeg 5.1 才开始提供。旧版没有等价的可靠替代，
    直接降级为定时抽帧并明确告知原因，不能恢复旧的 ``-vsync``。
    """
    version = _ffmpeg_version()
    if version is not None and version < (5, 1):
        return False, (f"当前 FFmpeg {version[0]}.{version[1]} 不支持 -fps_mode"
                       "（需 ≥5.1），场景检测已禁用并改用定时抽帧；请升级 FFmpeg 后重试")
    return True, ""


def _next_frame_end(frames, position, ts, interval, real_frame_times=False):
    """块的结束时间：场景检测用下一真实帧时间，定时抽帧用固定间隔。"""
    if real_frame_times and position + 1 < len(frames):
        return frames[position + 1][1]
    return ts + interval


class _Cancelled(Exception):
    """协作式取消：抽帧子进程轮询期间 should_stop 命中。"""


def _cancel_proc(proc, timeout=10):
    """terminate → wait → kill 清理子进程，绝不留下永久挂起的进程。"""
    proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=timeout)


def _run_process(cmd, timeout, should_stop=None):
    """Popen 运行外部命令并轮询 should_stop / 超时；停止或超时都会清理子进程。"""
    popen_kw = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE,
                "text": True, "errors": "ignore"}
    if os.name == "nt":
        popen_kw["creationflags"] = _CREATE_NO_WINDOW
    proc = subprocess.Popen(cmd, **popen_kw)
    deadline = time.time() + timeout
    while True:
        if should_stop and should_stop():
            _cancel_proc(proc)
            raise _Cancelled()
        if time.time() > deadline:
            _cancel_proc(proc)
            raise RuntimeError(f"子进程超时（>{timeout}s）")
        try:
            stdout, stderr = proc.communicate(timeout=0.2)
        except subprocess.TimeoutExpired:
            continue
        return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def _probe_duration(path, should_stop=None, timeout=60):
    p = _run_process(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
        timeout=timeout, should_stop=should_stop,
    )
    try:
        return float((p.stdout or "").strip())
    except ValueError:
        return 0.0


def _cleanup_frames(out_dir):
    """删除本次抽帧留下的 f_*.jpg 半成品；失败/取消时不污染时间轴。"""
    try:
        names = os.listdir(out_dir)
    except OSError:
        return
    for name in names:
        if name.startswith("f_") and name.endswith(".jpg"):
            try:
                os.remove(os.path.join(out_dir, name))
            except OSError:
                pass


def _scene_frame_times(stderr, count, interval):
    """从 showinfo 提取场景帧的真实 pts_time；日志缺号的位置退回定时序号。"""
    parsed = {}
    for line in str(stderr or "").splitlines():
        if "Parsed_showinfo" not in line:
            continue
        match = _SHOWINFO_RE.search(line)
        if not match:
            continue
        try:
            index = int(match.group(1))
            value = float(match.group(2))
        except (TypeError, ValueError):
            continue
        parsed[index] = max(0.0, value)
    return [parsed.get(index, index * interval) for index in range(count)]


def _norm(s):
    return re.sub(r"\s+", "", s).lower()


def _content_hash(path, chunk_size=1 << 20):
    """帧文件的 SHA-256；读不到文件返回 None（该帧不参与内容去重）。"""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as file:
            while True:
                chunk = file.read(chunk_size)
                if not chunk:
                    break
                digest.update(chunk)
    except (OSError, TypeError, ValueError):
        return None
    return digest.hexdigest()


def frame_dhash(path, hash_size=8):
    """64-bit dHash 感知哈希；只用 Pillow，读不到/解码失败返回 None。

    做法：转灰度缩到 (hash_size+1, hash_size)，逐行比较相邻像素亮度，
    左亮于右记 1。静态画面轻微抖动/压缩噪声不会改变大部分位。
    """
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(path) as image:
            resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
            gray = image.convert("L").resize(
                (hash_size + 1, hash_size), resample)
            getter = getattr(gray, "get_flattened_data", None)
            pixels = list(getter() if callable(getter) else gray.getdata())
    except Exception:
        return None
    bits = 0
    index = 0
    for row in range(hash_size):
        base = row * (hash_size + 1)
        for col in range(hash_size):
            if pixels[base + col] > pixels[base + col + 1]:
                bits |= 1 << index
            index += 1
    return bits


def hamming_distance(a, b):
    """两个 dHash 的汉明距离；任一缺失时返回 64（视为完全不同）。"""
    if a is None or b is None:
        return 64
    try:
        value = int(a) ^ int(b)
    except (TypeError, ValueError):
        return 64
    return bin(value).count("1")


def sample_frames(video, out_dir, fps=0.2, max_frames=400, max_width=1280,
                  should_stop=None, probe_timeout=60, ffmpeg_timeout=3600,
                  scene_detect=False, scene_threshold=0.3, conf=None):
    """抽帧并返回 ([(序号, 秒, 路径)], interval, duration)。

    普通模式按固定 interval 采样；场景检测模式用 ``-fps_mode vfr`` 只输出
    select 选中的帧，并从 ffmpeg showinfo 读取每帧真实 pts_time。ffmpeg
    失败或取消时删除本次写出的 f_*.jpg，避免半成品进入后续时间轴。
    """
    if conf:
        # 兼容直接传 OCR 配置字典的调用方（run_ocr 会显式传参）。
        scene_detect = bool(conf.get("scene_detect", scene_detect))
        scene_threshold = conf.get("scene_threshold", scene_threshold)
    try:
        scene_threshold = float(scene_threshold)
    except (TypeError, ValueError):
        scene_threshold = 0.3
    if scene_detect:
        supported, reason = scene_detection_support()
        if not supported:
            warnings.warn(reason, RuntimeWarning, stacklevel=2)
            scene_detect = False
    os.makedirs(out_dir, exist_ok=True)
    _cleanup_frames(out_dir)

    duration = _probe_duration(video, should_stop=should_stop, timeout=probe_timeout)
    if duration <= 0:
        raise RuntimeError("无法读取视频时长，抽帧中止")

    interval = max(1.0 / max(fps, 0.01), duration / max(max_frames, 1))
    scale = f"scale='min({max_width},iw)':-2"
    if scene_detect:
        # 场景切换 + 定时间隔双保险：快速切画面立刻抓帧，静态画面仍按
        # interval 保底采样，避免时间轴出现大段空洞。showinfo 提供每帧
        # 真实 pts_time，场景帧不再按固定间隔伪造时间戳。
        vf = (f"select='gt(scene,{float(scene_threshold):g})+"
              f"isnan(prev_selected_t)+gte(t-prev_selected_t,{interval:.6f})',"
              f"{scale},showinfo")
        loglevel = "info"
        fps_mode = ["-fps_mode", "vfr"]
    else:
        vf = f"fps=1/{interval:.6f},{scale}"
        loglevel = "error"
        fps_mode = []
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", loglevel, "-y", "-i", video,
           "-vf", vf, *fps_mode, "-strict", "unofficial", "-q:v", "3",
           os.path.join(out_dir, "f_%05d.jpg")]
    try:
        p = _run_process(cmd, timeout=ffmpeg_timeout, should_stop=should_stop)
        if p.returncode != 0:
            stderr_text = ""
            if p.stderr is not None:
                try:
                    stderr_text = (p.stderr.read() or "")[-400:]
                except (AttributeError, TypeError):
                    stderr_text = str(p.stderr)[-400:]
            raise RuntimeError(f"抽帧失败：{stderr_text}")
    except Exception:
        _cleanup_frames(out_dir)
        raise

    files = sorted(f for f in os.listdir(out_dir) if f.startswith("f_") and f.endswith(".jpg"))
    if scene_detect:
        stamps = _scene_frame_times(getattr(p, "stderr", ""), len(files), interval)
        return ([(i, stamps[i - 1], os.path.join(out_dir, name))
                 for i, name in enumerate(files, 1)], interval, duration)
    return ([(i, (i - 1) * interval, os.path.join(out_dir, name))
             for i, name in enumerate(files, 1)], interval, duration)


def _thread_params(conf):
    try:
        threads = int(conf.get("num_threads", 2))
        if isinstance(conf.get("num_threads"), bool) or not 1 <= threads <= 8:
            threads = 2
    except (TypeError, ValueError):
        threads = 2
    params = {"intra_op_num_threads": threads, "inter_op_num_threads": threads}
    for prefix in ("det_", "cls_", "rec_"):
        params[prefix + "intra_op_num_threads"] = threads
        params[prefix + "inter_op_num_threads"] = threads
    return params


def _worker_count(conf):
    try:
        workers = int(conf.get("max_workers", 4))
        if isinstance(conf.get("max_workers"), bool) or not 1 <= workers <= 4:
            return 4
        return workers
    except (TypeError, ValueError):
        return 4



def create_engine(conf):
    """构造可跨多次 ``run_ocr`` 调用复用的 RapidOCR 实例。

    图片任务逐张调用 OCR 时，每张重建引擎约 125 ms；由调用方持有一个实例
    并传入 ``run_ocr(engine=...)`` 即可复用。
    """
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR(**_thread_params(conf))


def run_ocr(video, frames_dir, conf, should_stop=None, sampled=None, on_progress=None,
            engine=None):
    """完整时间轴 OCR。

    内容完全相同（文件 SHA-256 一致）的帧只调用一次识别引擎，其余同内容位置
    直接复用结果、各自保留时间戳。conf.dedup_phash 为真时，还会对相邻帧比较
    64-bit dHash，汉明距离 <= phash_threshold（默认 4）的静态抖动帧复用上一帧
    结果；时间轴位置与时间戳全部保留。相邻同文合并仍按文本相似度进行，与
    去重无关。

    指标口径（全部为真实测量，不估算）：
    - frames_total：时间轴位置总数，等于 frames。
    - frames_reused：命中精确/感知哈希复用、未调用引擎的位置数。
    - frames_done：已处理完成的时间轴位置数（正常结束时等于 frames_total；
      取消时等于取消前真正完成的位置数，不再固定为 0）。
    - engines_initialized：构造成功的 RapidOCR 实例数。
    - init_ms：所有实例构造耗时之和（累计墙钟；并行构造时会按实例累加，
      因此可能超过整体墙钟），不含识别调用。
    - inference_ms：所有引擎识别调用耗时之和（累计墙钟，含失败的调用），
      不含引擎初始化、文件哈希与合并。

    同内容位置直接继承代表帧的识别结果；代表帧识别失败时，复用位置同样按
    失败计入 partial 提示。

    on_progress：可选回调，每个时间轴位置完成后以 dict 调用一次，内容为
    frames_total / frames_done / frames_reused / init_ms / inference_ms 的
    当下累计快照；回调抛出的异常会被吞掉，不影响 OCR 结果。

    engine：可选的预构造 RapidOCR 实例。图片任务逐张处理时由调用方复用
    同一实例；传入后本函数不再构造引擎，engines_initialized 为 0。
    """
    metrics = {"init_ms": 0.0, "inference_ms": 0.0,
               "engines_initialized": 0, "frames_reused": 0}
    metrics_lock = threading.Lock()
    result = {
        "enabled": True,
        "engine": "rapidocr-onnxruntime",
        "frames": 0,
        "frames_total": 0,
        "frames_reused": 0,
        "frames_done": 0,
        "engines_initialized": 0,
        "init_ms": 0.0,
        "inference_ms": 0.0,
        "interval": None,
        "duration": None,
        "blocks": [],
        "urls": [],
        "status": "ok",
        "error": None,
        "scene_detect_disabled_reason": None,
    }

    def sync_metrics():
        with metrics_lock:
            snapshot = {key: metrics[key] for key in metrics}
        result["frames_reused"] = snapshot["frames_reused"]
        result["engines_initialized"] = snapshot["engines_initialized"]
        result["init_ms"] = round(snapshot["init_ms"], 3)
        result["inference_ms"] = round(snapshot["inference_ms"], 3)
        return snapshot

    frames_done = 0

    def cancelled():
        sync_metrics()
        result.update(status="cancelled", blocks=[], urls=[], error=None)
        result["frames_done"] = frames_done
        return result

    if should_stop and should_stop():
        return cancelled()

    if engine is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as e:
            result.update(status="failed", error=f"未安装 rapidocr-onnxruntime：{e}")
            return result

    scene_enabled = bool(conf.get("scene_detect", False))
    try:
        if sampled is None:
            if scene_enabled:
                supported, reason = scene_detection_support()
                if not supported:
                    conf = dict(conf, scene_detect=False)
                    result["scene_detect_disabled_reason"] = reason
                    warnings.warn(reason, RuntimeWarning, stacklevel=2)
                    scene_enabled = False
            sampled = sample_frames(
                video, frames_dir,
                fps=conf.get("fps", 0.2),
                max_frames=conf.get("max_frames", 400),
                max_width=conf.get("max_width", 1280),
                should_stop=should_stop,
                scene_detect=scene_enabled,
                scene_threshold=conf.get("scene_threshold", 0.3),
            )
        frames, interval, duration = sampled
    except _Cancelled:
        return cancelled()
    except Exception as e:
        result.update(status="failed", error=str(e))
        return result

    result.update(frames=len(frames), frames_total=len(frames),
                  interval=round(interval, 3), duration=round(duration, 3))
    if not frames:
        result.update(status="partial", error="未抽到任何帧")
        return result

    workers = _worker_count(conf)
    thread_params = _thread_params(conf)
    local = threading.local()
    serial_engine = None
    init_errors = []

    def build_engine():
        started = time.perf_counter()
        engine = RapidOCR(**thread_params)
        elapsed = (time.perf_counter() - started) * 1000.0
        with metrics_lock:
            metrics["engines_initialized"] += 1
            metrics["init_ms"] += elapsed
        return engine

    def engine_for_call():
        nonlocal serial_engine
        if engine is not None:
            return engine
        if workers == 1:
            if serial_engine is None:
                serial_engine = build_engine()
            return serial_engine
        current = getattr(local, "engine", None)
        if current is None:
            current = build_engine()
            local.engine = current
        return current

    def recognize(path):
        # 引擎初始化失败与逐帧识别失败必须分开记录：前者是整体失败，
        # 后者只让对应位置缺失文字。
        try:
            engine = engine_for_call()
        except Exception as e:
            with metrics_lock:
                init_errors.append(e)
            return False, None
        started = time.perf_counter()
        try:
            res, _ = engine(path)
            return True, res
        except Exception:
            return False, None
        finally:
            elapsed = (time.perf_counter() - started) * 1000.0
            with metrics_lock:
                metrics["inference_ms"] += elapsed

    min_conf = float(conf.get("min_confidence", 0.55))
    min_len = int(conf.get("min_text_len", 2))
    sim = float(conf.get("similarity", 0.85))

    # 内容去重：SHA-256 精确复用优先；可选 dHash 再接管相邻静态抖动帧。
    # representative 必须始终指向真正会被识别的代表位置（而不是另一个复用位置），
    # 否则后续同内容帧取 resolved[source] 会 KeyError。
    dedup_phash = bool(conf.get("dedup_phash", False))
    try:
        phash_threshold = int(conf.get("phash_threshold", 4))
    except (TypeError, ValueError):
        phash_threshold = 4
    phash_threshold = max(0, min(64, phash_threshold))

    hashes = [_content_hash(frame[2]) for frame in frames]
    phashes = ([frame_dhash(frame[2]) for frame in frames]
               if dedup_phash else [None] * len(frames))
    representative = []
    first_position = {}
    for position, digest in enumerate(hashes):
        if digest is not None and digest in first_position:
            representative.append(first_position[digest])
            continue
        source = position
        if (dedup_phash and position > 0
                and phashes[position] is not None and phashes[position - 1] is not None
                and hamming_distance(phashes[position], phashes[position - 1])
                <= phash_threshold):
            # 静态画面轻微抖动：复用上一时间轴位置的结果，但保留本帧时间戳。
            source = representative[position - 1]
        representative.append(source)
        if digest is not None:
            first_position[digest] = source

    per_frame = []
    failed = 0
    resolved = {}
    init_failed = False

    def emit_progress(done):
        if on_progress is None:
            return
        snapshot = sync_metrics()
        report = {
            "frames_total": len(frames),
            "frames_done": done,
            "frames_reused": snapshot["frames_reused"],
            "init_ms": result["init_ms"],
            "inference_ms": result["inference_ms"],
        }
        try:
            on_progress(report)
        except Exception:
            pass

    executor = ThreadPoolExecutor(max_workers=workers) if workers > 1 else None
    futures = ({position: executor.submit(recognize, frames[position][2])
                for position in range(len(frames))
                if representative[position] == position} if executor else {})
    try:
        for position, frame in enumerate(frames):
            if should_stop and should_stop():
                return cancelled()
            source = representative[position]
            if source != position:
                ok, res = resolved[source]
                with metrics_lock:
                    metrics["frames_reused"] += 1
            elif executor:
                ok, res = futures[position].result()
                resolved[position] = (ok, res)
            else:
                ok, res = recognize(frame[2])
                resolved[position] = (ok, res)
            if init_errors:
                init_failed = True
                break
            frames_done = position + 1
            _, ts, _ = frame
            if not ok:
                failed += 1
            else:
                lines = []
                for item in res or []:
                    text = (item[1] or "").strip()
                    score = float(item[2]) if len(item) > 2 else 0.0
                    if len(text) >= min_len and score >= min_conf:
                        lines.append({"text": text, "score": round(score, 3)})
                if lines:
                    per_frame.append({"pos": position, "ts": ts, "lines": lines,
                                      "text": " | ".join(l["text"] for l in lines)})
            emit_progress(frames_done)
    finally:
        if executor:
            executor.shutdown(wait=True, cancel_futures=True)

    result["frames_done"] = frames_done
    sync_metrics()
    if init_failed:
        detail = str(init_errors[0]) or init_errors[0].__class__.__name__
        result.update(status="failed", blocks=[], urls=[],
                      error=f"OCR 引擎初始化失败：{detail}")
        return result

    # 相邻帧同文合并：只允许相邻采样位置（列表位置连续）合并，
    # 空帧/识别失败/低置信过滤后无文字的位置不在 per_frame 中，因此自然打断块。
    blocks = []
    last_position = None
    for fr in per_frame:
        if blocks and fr["pos"] == last_position + 1:
            prev = blocks[-1]
            ratio = difflib.SequenceMatcher(None, _norm(prev["text"]), _norm(fr["text"])).ratio()
            if ratio >= sim:
                prev["end"] = round(
                    _next_frame_end(frames, fr["pos"], fr["ts"], interval,
                                    real_frame_times=scene_enabled), 3)
                prev["frames"] += 1
                # 保留置信度更高的版本
                if sum(l["score"] for l in fr["lines"]) > sum(l["score"] for l in prev["lines"]):
                    prev["text"], prev["lines"] = fr["text"], fr["lines"]
                last_position = fr["pos"]
                continue
        blocks.append({
            "start": round(fr["ts"], 3),
            "end": round(_next_frame_end(frames, fr["pos"], fr["ts"], interval,
                                         real_frame_times=scene_enabled), 3),
            "text": fr["text"],
            "lines": fr["lines"],
            "frames": 1,
            "urls": [],
            "frame_path": frames[fr["pos"]][2],
        })
        last_position = fr["pos"]

    all_urls = []
    for b in blocks:
        found = URL_RE.findall(b["text"]) or EMAIL_RE.findall(b["text"])
        b["urls"] = sorted(set(u if isinstance(u, str) else u[0] for u in found))
        all_urls.extend(b["urls"])
    result["urls"] = sorted(set(all_urls))
    result["blocks"] = blocks
    if failed:
        result["status"] = "partial"
        result["error"] = f"{failed} 帧文字识别失败（已跳过）"
    return result
