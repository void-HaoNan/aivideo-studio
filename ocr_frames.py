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
import weakref
from concurrent.futures import ThreadPoolExecutor

URL_RE = re.compile(r"(https?://[^\s，。；、）)\]]+|www\.[^\s，。；、）)\]]+|[a-zA-Z0-9-]+\.(?:com|cn|net|org|io|ai)(?:/[^\s，。；、）)\]]*)?)")
EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # Windows 下不弹黑窗
_SHOWINFO_RE = re.compile(
    r"Parsed_showinfo.*?\bn:\s*(\d+).*?\bpts_time:\s*(-?\d+(?:\.\d+)?)")
_FFMPEG_VERSION_RE = re.compile(r"ffmpeg version\s+(\d+)\.(\d+)")
_ffmpeg_version_cache = None
_ffmpeg_version_checked = False
_HWACCEL_CHOICES = ("none", "auto", "d3d11va", "cuda", "dxva2", "vaapi", "videotoolbox")
_hwaccel_available_cache = None
_hwaccel_failed_modes = set()
_hwaccel_lock = threading.Lock()


def _ffmpeg_hwaccels():
    """返回 ffmpeg -hwaccels 报告的可用硬件加速方法集合（小写）。"""
    global _hwaccel_available_cache
    with _hwaccel_lock:
        if _hwaccel_available_cache is not None:
            return _hwaccel_available_cache
    kwargs = {"capture_output": True, "text": True, "timeout": 10}
    if os.name == "nt" and _CREATE_NO_WINDOW:
        kwargs["creationflags"] = _CREATE_NO_WINDOW
    try:
        proc = subprocess.run(["ffmpeg", "-hide_banner", "-hwaccels"], **kwargs)
        lines = (proc.stdout or "").splitlines()
    except Exception:
        return set()
    methods = set()
    for line in lines:
        token = line.strip().lower()
        if not token or token.endswith(":") or " " in token:
            continue
        methods.add(token)
    with _hwaccel_lock:
        _hwaccel_available_cache = methods
    return methods


def _resolve_hwaccel(requested):
    """解析有效的 ffmpeg -hwaccel 模式；不可用或已失败过的模式返回空串。"""
    mode = str(requested or "none").strip().lower()
    if not mode or mode in ("none", "off", "false", "0"):
        return ""
    with _hwaccel_lock:
        failed = set(_hwaccel_failed_modes)
    if mode == "auto":
        candidates = ("d3d11va", "cuda", "dxva2") if os.name == "nt" else ("cuda", "vaapi", "videotoolbox")
        available = _ffmpeg_hwaccels()
        for candidate in candidates:
            if candidate in available and candidate not in failed:
                return candidate
        return ""
    if mode in failed:
        return ""
    return mode


def _mark_hwaccel_failed(mode):
    if mode:
        with _hwaccel_lock:
            _hwaccel_failed_modes.add(str(mode).strip().lower())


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


def _dhash_from_gray(gray, hash_size=8):
    getter = getattr(gray, "get_flattened_data", None)
    pixels = list(getter() if callable(getter) else gray.getdata())
    bits = 0
    index = 0
    for row in range(hash_size):
        base = row * (hash_size + 1)
        for col in range(hash_size):
            if pixels[base + col] > pixels[base + col + 1]:
                bits |= 1 << index
            index += 1
    return bits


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
            return _dhash_from_gray(gray, hash_size=hash_size)
    except Exception:
        return None


def frame_grid_dhash(path, grid=(2, 2), hash_size=8):
    """2×2 分块感知哈希：把画面切为 rows×cols 象限分别算 64-bit dHash。

    全屏背景静止、仅局部代码框/聊天气泡更新时，单张全局 dHash 可能漏检；
    分块哈希让任一象限发生变化都能触发识别。读不到/解码失败返回 None。
    """
    try:
        from PIL import Image
    except ImportError:
        return None
    rows, cols = grid
    try:
        with Image.open(path) as image:
            resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
            gray_full = image.convert("L")
            width, height = gray_full.size
            if width < cols or height < rows:
                return None
            out = []
            for r in range(rows):
                y0 = r * height // rows
                y1 = (r + 1) * height // rows
                for c in range(cols):
                    x0 = c * width // cols
                    x1 = (c + 1) * width // cols
                    tile = gray_full.crop((x0, y0, x1, y1)).resize(
                        (hash_size + 1, hash_size), resample)
                    out.append(_dhash_from_gray(tile, hash_size=hash_size))
            return tuple(out)
    except Exception:
        return None


def grid_dhash_close(a, b, threshold=4):
    """两个分块哈希是否所有象限均在阈值内；任一缺失或维度不符返回 False。"""
    if not a or not b or len(a) != len(b):
        return False
    return all(hamming_distance(x, y) <= threshold for x, y in zip(a, b))


def _image_size(path):
    try:
        from PIL import Image
        with Image.open(path) as im:
            w, h = im.size
            return (float(w), float(h)) if w > 0 and h > 0 else None
    except Exception:
        return None


def _parse_box(box):
    """把 RapidOCR 四点坐标解析为 (x0, y0, x1, y1)；无效时返回 None。"""
    if not isinstance(box, (list, tuple)) or len(box) < 4:
        return None
    xs, ys = [], []
    for pt in box:
        if not isinstance(pt, (list, tuple)) or len(pt) < 2:
            return None
        try:
            xs.append(float(pt[0]))
            ys.append(float(pt[1]))
        except (TypeError, ValueError):
            return None
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    if x1 <= x0 or y1 <= y0:
        return None
    return x0, y0, x1, y1


def _format_layout_lines(lines):
    """按 dt_boxes 坐标还原真实阅读序（同行从左到右，多行从上到下）。

    缺少有效坐标（如离线单测简化 mock）时平滑退回原有 ``" | "`` 扁平拼接。
    """
    if not lines:
        return ""
    if not all(isinstance(ln.get("_box"), tuple) for ln in lines):
        return " | ".join(ln["text"] for ln in lines)

    ordered = sorted(lines, key=lambda ln: (ln["_box"][1] + ln["_box"][3]) / 2.0)
    rows = []
    for ln in ordered:
        x0, y0, x1, y1 = ln["_box"]
        cy = (y0 + y1) / 2.0
        h = max(1.0, y1 - y0)
        placed = False
        for row in rows:
            ref_cy = row["cy"]
            ref_h = row["h"]
            if abs(cy - ref_cy) <= 0.5 * min(h, ref_h):
                row["items"].append(ln)
                n = len(row["items"])
                row["cy"] = (ref_cy * (n - 1) + cy) / n
                row["h"] = max(ref_h, h)
                placed = True
                break
        if not placed:
            rows.append({"cy": cy, "h": h, "items": [ln]})

    rows.sort(key=lambda r: r["cy"])
    rendered_rows = []
    for row in rows:
        items = sorted(row["items"], key=lambda ln: ln["_box"][0])
        parts = [items[0]["text"]]
        for idx in range(1, len(items)):
            prev_box = items[idx - 1]["_box"]
            cur_box = items[idx]["_box"]
            prev_text = items[idx - 1]["text"]
            prev_w = max(1.0, prev_box[2] - prev_box[0])
            char_w = prev_w / max(1, len(prev_text))
            gap = cur_box[0] - prev_box[2]
            sep = " | " if gap > max(2.5 * char_w, 0.8 * row["h"]) else " "
            parts.append(sep + items[idx]["text"])
        rendered_rows.append("".join(parts))
    return "\n".join(rendered_rows)


def _is_edge_bbox(bbox):
    if not bbox or len(bbox) != 4:
        return False
    cx = (bbox[0] + bbox[2]) / 2.0
    cy = (bbox[1] + bbox[3]) / 2.0
    return cx <= 0.15 or cx >= 0.85 or cy <= 0.15 or cy >= 0.85


def _filter_watermarks(per_frame, conf):
    """跨帧固定边缘水印自动过滤。

    双重安全约束：
    - 仅在有效识别帧数 >= 10 时启用（防短视频/图片误删标题）；
    - 仅针对位于画面边缘 15% 带且在 >= 60% 有文字帧中坐标稳定（漂移 < 8%）、
      文本相似度 >= 0.75 的固定文本簇。
    """
    if not conf.get("filter_watermarks", True) or len(per_frame) < 10:
        return []
    total_frames = len(per_frame)
    clusters = []   # [{"cx", "cy", "norm", "rep", "frames": set(), "members": [(fi, li)]}]

    for fi, fr in enumerate(per_frame):
        for li, ln in enumerate(fr["lines"]):
            bbox = ln.get("bbox")
            if not _is_edge_bbox(bbox):
                continue
            norm_t = _norm(ln["text"])
            if not norm_t:
                continue
            cx = (bbox[0] + bbox[2]) / 2.0
            cy = (bbox[1] + bbox[3]) / 2.0
            matched = None
            for cl in clusters:
                if abs(cx - cl["cx"]) < 0.08 and abs(cy - cl["cy"]) < 0.08:
                    ratio = difflib.SequenceMatcher(None, norm_t, cl["norm"]).ratio()
                    if ratio >= 0.75:
                        matched = cl
                        break
            if matched is None:
                clusters.append({
                    "cx": cx, "cy": cy, "norm": norm_t, "rep": ln["text"],
                    "frames": {fi}, "members": [(fi, li)],
                })
            else:
                n = len(matched["members"])
                matched["cx"] = (matched["cx"] * n + cx) / (n + 1)
                matched["cy"] = (matched["cy"] * n + cy) / (n + 1)
                matched["frames"].add(fi)
                matched["members"].append((fi, li))

    min_frames = max(6, int(total_frames * 0.6))
    wm_clusters = [cl for cl in clusters if len(cl["frames"]) >= min_frames]
    if not wm_clusters:
        return []

    drop_map = {}
    filtered_labels = []
    for cl in wm_clusters:
        filtered_labels.append(cl["rep"])
        for fi, li in cl["members"]:
            drop_map.setdefault(fi, set()).add(li)

    kept_frames = []
    for fi, fr in enumerate(per_frame):
        dropped = drop_map.get(fi)
        if dropped:
            new_lines = [ln for li, ln in enumerate(fr["lines"]) if li not in dropped]
            if not new_lines:
                continue
            fr["lines"] = new_lines
            fr["text"] = _format_layout_lines(new_lines)
        kept_frames.append(fr)
    per_frame[:] = kept_frames
    return filtered_labels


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
                  scene_detect=False, scene_threshold=0.15, min_scene_interval=1.0,
                  hwaccel="none", conf=None):
    """抽帧并返回 ([(序号, 秒, 路径)], interval, duration)。

    普通模式按固定 interval 采样；场景检测模式用 ``-fps_mode vfr`` 只输出
    select 选中的帧（含最小场景冷却间隔，并在超限时均匀封顶至 max_frames），
    从 ffmpeg showinfo 读取每帧真实 pts_time。支持可选硬件解码 ``hwaccel``，
    硬解失败时自动透明回退软解重试。ffmpeg 失败或取消时删除本次写出的
    f_*.jpg，避免半成品进入后续时间轴。
    """
    if conf:
        # 兼容直接传 OCR 配置字典的调用方（run_ocr 会显式传参）。
        scene_detect = bool(conf.get("scene_detect", scene_detect))
        scene_threshold = conf.get("scene_threshold", scene_threshold)
        min_scene_interval = conf.get("min_scene_interval", min_scene_interval)
        hwaccel = conf.get("hwaccel", hwaccel)
    try:
        scene_threshold = float(scene_threshold)
    except (TypeError, ValueError):
        scene_threshold = 0.15
    try:
        min_scene_interval = max(0.0, float(min_scene_interval))
    except (TypeError, ValueError):
        min_scene_interval = 1.0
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
        # 场景切换 + 最小冷却间隔 + 定时间隔保底：既能第一时间捕获翻页/弹窗，
        # 又避免转场/滚屏在 1 秒内炸出几十帧；showinfo 提供每帧真实 pts_time。
        scene_expr = (f"gt(scene,{float(scene_threshold):g})*"
                      f"gte(t-prev_selected_t,{min_scene_interval:.6f})"
                      if min_scene_interval > 0 else
                      f"gt(scene,{float(scene_threshold):g})")
        vf = (f"select='{scene_expr}+"
              f"isnan(prev_selected_t)+gte(t-prev_selected_t,{interval:.6f})',"
              f"{scale},showinfo")
        loglevel = "info"
        fps_mode = ["-fps_mode", "vfr"]
    else:
        vf = f"fps=1/{interval:.6f},{scale}"
        loglevel = "error"
        fps_mode = []

    def _build_cmd(hw_mode):
        prefix = ["ffmpeg", "-hide_banner", "-loglevel", loglevel, "-y"]
        if hw_mode:
            prefix.extend(["-hwaccel", hw_mode])
        return prefix + [
            "-i", video, "-vf", vf, *fps_mode, "-strict", "unofficial",
            "-q:v", "3", os.path.join(out_dir, "f_%05d.jpg"),
        ]

    hw_mode = _resolve_hwaccel(hwaccel)
    cmd = _build_cmd(hw_mode)
    try:
        p = _run_process(cmd, timeout=ffmpeg_timeout, should_stop=should_stop)
        if p.returncode != 0 and hw_mode:
            # 硬件解码失败（驱动/编码格式不兼容等）：自动回退软解重试一次。
            _mark_hwaccel_failed(hw_mode)
            _cleanup_frames(out_dir)
            cmd = _build_cmd("")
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
        items = [(i, stamps[i - 1], os.path.join(out_dir, name))
                 for i, name in enumerate(files, 1)]
        limit = max(int(max_frames), 1)
        if len(items) > limit:
            if limit == 1:
                keep_indices = [0]
            else:
                step = (len(items) - 1) / (limit - 1)
                keep_indices = sorted({int(round(pos * step)) for pos in range(limit)})
            keep_set = set(keep_indices)
            kept = []
            for pos, item in enumerate(items):
                if pos in keep_set:
                    kept.append((len(kept) + 1, item[1], item[2]))
                else:
                    try:
                        os.remove(item[2])
                    except OSError:
                        pass
            items = kept
        return items, interval, duration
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



_GPU_ENGINE_CACHE = weakref.WeakKeyDictionary()
_GPU_ENGINE_LOCK = threading.Lock()
_OCR_DEVICE_CHOICES = ("auto", "cuda", "cpu")


def _cuda_provider_loadable():
    """验证 onnxruntime_providers_cuda.dll 及其 CUDA 依赖（如 cufft64_11.dll）可真实加载。"""
    try:
        import ctypes
        import onnxruntime as ort
        ort_file = getattr(ort, "__file__", None)
        if not ort_file:
            return True, ""
        capi_dir = os.path.join(os.path.dirname(ort_file), "capi")
        dll_name = ("onnxruntime_providers_cuda.dll" if os.name == "nt"
                    else "libonnxruntime_providers_cuda.so")
        dll_path = os.path.join(capi_dir, dll_name)
        if not os.path.isfile(dll_path):
            return True, ""
        loader = getattr(ctypes, "WinDLL", ctypes.CDLL)
        loader(dll_path)
        return True, ""
    except Exception as exc:
        return False, f"CUDA Provider 加载失败：{exc}"


def _is_gpu_runtime_error(exc):
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(tok in text for tok in (
        "cuda", "cudnn", "cublas", "cufft", "onnx", "provider",
        "gpu", "out of memory", "oom", "device",
    ))


def _setup_cuda_dlls():
    """注册 pip nvidia/*/bin 的 CUDA/cuDNN DLL 搜索路径，供 onnxruntime-gpu 加载。"""
    try:
        import asr_backends
        asr_backends._setup_cuda_dlls()
    except Exception:
        pass


def _cuda_runtime_ready():
    """检查 NVIDIA CUDA 驱动与 cuBLAS/cuDNN 运行库是否齐全。"""
    try:
        import asr_backends
        info = asr_backends.probe_cuda()
        return bool(info.get("available")), str(info.get("reason") or "")
    except Exception as exc:
        return False, f"CUDA 探测失败：{exc}"


def _read_global_asr_device():
    try:
        import db
        return db.get_setting("asr_device", None)
    except Exception:
        return None


def probe_ocr_device(conf=None):
    """探测本地 OCR 实际运行设备，返回 {device, available, reason}。

    当用户在设置页显式将 ``asr_device`` 设为 ``cpu`` 且 ``ocr.device == auto`` 时，
    OCR 自动跟随走 CPU，避免“禁用 GPU”后 OCR 仍占用显存。
    """
    raw = str((conf or {}).get("device") or "auto").strip().lower()
    requested = raw if raw in _OCR_DEVICE_CHOICES else "auto"
    if requested == "cpu":
        return {"device": "cpu", "available": False, "reason": ""}
    if requested == "auto" and _read_global_asr_device() == "cpu":
        return {"device": "cpu", "available": False,
                "reason": "全局转写设备已设为 cpu"}
    _setup_cuda_dlls()
    try:
        import onnxruntime as ort
        providers = list(ort.get_available_providers() or [])
    except Exception as exc:
        return {"device": "cpu", "available": False,
                "reason": f"onnxruntime 不可用：{exc}"}
    if "CUDAExecutionProvider" not in providers:
        return {"device": "cpu", "available": False,
                "reason": "当前 onnxruntime 未包含 CUDAExecutionProvider"}
    cuda_ok, cuda_reason = _cuda_runtime_ready()
    if not cuda_ok:
        return {"device": "cpu", "available": False,
                "reason": cuda_reason or "CUDA 运行库不可用"}
    ep_ok, ep_reason = _cuda_provider_loadable()
    if not ep_ok:
        return {"device": "cpu", "available": False,
                "reason": ep_reason}
    return {"device": "cuda", "available": True, "reason": ""}


def _bounded_side_len(conf, key, default):
    raw = conf.get(key, default)
    if isinstance(raw, bool):
        return default
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return default
    return max(320, min(2560, val))


def _engine_params(conf, device="cpu"):
    params = _thread_params(conf)
    use_cls = bool(conf.get("use_cls", False))
    params["use_cls"] = use_cls
    params["det_limit_type"] = "max"
    if device == "cuda":
        params["det_limit_side_len"] = _bounded_side_len(
            conf, "det_limit_side_len_gpu", 1280)
        params["det_use_cuda"] = True
        params["rec_use_cuda"] = True
        if use_cls:
            params["cls_use_cuda"] = True
    else:
        params["det_limit_side_len"] = _bounded_side_len(
            conf, "det_limit_side_len_cpu", 960)
    return params


def _patch_rapidocr_cudnn_search():
    """把 RapidOCR 硬编码的 EXHAUSTIVE 卷积搜索改为 HEURISTIC，避免新卡首帧卡死 40+ 秒。"""
    try:
        from rapidocr_onnxruntime.utils import infer_engine
    except Exception:
        return
    if getattr(infer_engine.OrtInferSession, "_aivideo_heuristic_patched", False):
        return
    orig_get_ep = infer_engine.OrtInferSession._get_ep_list

    def _fast_ep_list(self):
        eps = orig_get_ep(self)
        out = []
        for ep_name, opts in eps:
            if (ep_name == "CUDAExecutionProvider" and isinstance(opts, dict)
                    and opts.get("cudnn_conv_algo_search") == "EXHAUSTIVE"):
                opts = dict(opts, cudnn_conv_algo_search="HEURISTIC")
            out.append((ep_name, opts))
        return out

    infer_engine.OrtInferSession._get_ep_list = _fast_ep_list
    infer_engine.OrtInferSession._aivideo_heuristic_patched = True


def create_engine(conf):
    """构造可跨多次 ``run_ocr`` 调用复用的 RapidOCR 实例。

    图片任务逐张调用 OCR 时，每张重建引擎约 125 ms；由调用方持有一个实例
    并传入 ``run_ocr(engine=...)`` 即可复用。GPU 模式下同步复用进程级
    ``_GPU_ENGINE_CACHE``，避免多次图片任务重复分配 CUDA Session。
    """
    dev = probe_ocr_device(conf)["device"]
    from rapidocr_onnxruntime import RapidOCR
    if dev == "cuda":
        _patch_rapidocr_cudnn_search()
        gpu_params = _engine_params(conf, "cuda")
        gpu_params_key = tuple(sorted(gpu_params.items()))
        with _GPU_ENGINE_LOCK:
            by_params = _GPU_ENGINE_CACHE.get(RapidOCR)
            cached = by_params.get(gpu_params_key) if isinstance(by_params, dict) else None
            if cached is not None:
                return cached
            try:
                inst = RapidOCR(**gpu_params)
                try:
                    setattr(inst, "_aivideo_device", "cuda")
                except Exception:
                    pass
            except Exception:
                inst = RapidOCR(**_engine_params(conf, "cpu"))
                try:
                    setattr(inst, "_aivideo_device", "cpu")
                except Exception:
                    pass
                return inst
            if isinstance(by_params, dict):
                by_params[gpu_params_key] = inst
            else:
                try:
                    _GPU_ENGINE_CACHE[RapidOCR] = {gpu_params_key: inst}
                except TypeError:
                    pass
            return inst
    inst = RapidOCR(**_engine_params(conf, "cpu"))
    try:
        setattr(inst, "_aivideo_device", "cpu")
    except Exception:
        pass
    return inst


def run_ocr(video, frames_dir, conf, should_stop=None, sampled=None, on_progress=None,
            engine=None, on_status=None):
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
        "device": "cpu",
        "device_fallback_reason": None,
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
        "filtered_watermarks": [],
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
                scene_threshold=conf.get("scene_threshold", 0.15),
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

    prebuilt_dev = (getattr(engine, "_aivideo_device", None)
                    if engine is not None else None)
    if prebuilt_dev in ("cuda", "cpu"):
        probe = {"device": prebuilt_dev, "reason": ""}
    elif engine is None:
        probe = probe_ocr_device(conf)
    else:
        probe = {"device": "cpu", "reason": ""}
    effective_device = probe["device"]
    fallback_reason = None
    gpu_params_key = None
    gpu_engine_obj = None
    gpu_succeeded_once = False

    def emit_status(payload):
        if on_status is None:
            return
        try:
            on_status(payload)
        except Exception:
            pass

    if engine is None and effective_device == "cuda":
        _patch_rapidocr_cudnn_search()
        gpu_params = _engine_params(conf, "cuda")
        gpu_params_key = tuple(sorted(gpu_params.items()))
        with _GPU_ENGINE_LOCK:
            by_params = _GPU_ENGINE_CACHE.get(RapidOCR)
            cached = by_params.get(gpu_params_key) if isinstance(by_params, dict) else None
            if cached is not None:
                gpu_engine_obj = cached
                gpu_succeeded_once = True
            else:
                try:
                    started = time.perf_counter()
                    gpu_engine_obj = RapidOCR(**gpu_params)
                    elapsed = (time.perf_counter() - started) * 1000.0
                    with metrics_lock:
                        metrics["engines_initialized"] += 1
                        metrics["init_ms"] += elapsed
                    if isinstance(by_params, dict):
                        by_params[gpu_params_key] = gpu_engine_obj
                    else:
                        try:
                            _GPU_ENGINE_CACHE[RapidOCR] = {gpu_params_key: gpu_engine_obj}
                        except TypeError:
                            pass
                except Exception as exc:
                    effective_device = "cpu"
                    fallback_reason = f"GPU OCR 初始化失败，已自动回退 CPU：{exc}"
                    gpu_engine_obj = None

    result["device"] = effective_device
    result["device_fallback_reason"] = fallback_reason
    result["det_limit_side_len"] = _bounded_side_len(
        conf,
        "det_limit_side_len_gpu" if effective_device == "cuda" else "det_limit_side_len_cpu",
        1280 if effective_device == "cuda" else 960,
    )
    if fallback_reason:
        emit_status({"phase": "fallback", "device": "cpu", "message": fallback_reason})

    workers = 1 if effective_device == "cuda" else _worker_count(conf)
    cpu_params = _engine_params(conf, "cpu")
    local = threading.local()
    serial_engine = None
    init_errors = []

    def build_cpu_engine():
        started = time.perf_counter()
        built = RapidOCR(**cpu_params)
        elapsed = (time.perf_counter() - started) * 1000.0
        with metrics_lock:
            metrics["engines_initialized"] += 1
            metrics["init_ms"] += elapsed
        return built

    def engine_for_call():
        nonlocal serial_engine
        if engine is not None:
            return engine
        if effective_device == "cuda" and gpu_engine_obj is not None:
            return gpu_engine_obj
        if workers == 1:
            if serial_engine is None:
                serial_engine = build_cpu_engine()
            return serial_engine
        current = getattr(local, "engine", None)
        if current is None:
            current = build_cpu_engine()
            local.engine = current
        return current

    def recognize(path):
        nonlocal effective_device, fallback_reason, gpu_engine_obj, gpu_succeeded_once
        # 引擎初始化失败与逐帧识别失败必须分开记录：前者是整体失败，
        # 后者只让对应位置缺失文字。
        try:
            current_engine = engine_for_call()
        except Exception as e:
            with metrics_lock:
                init_errors.append(e)
            return False, None
        started = time.perf_counter()
        try:
            if effective_device == "cuda" and engine is None:
                if not gpu_succeeded_once:
                    emit_status({
                        "phase": "gpu_init",
                        "device": "cuda",
                        "message": "正在初始化 GPU 画面文字内核（首次编译约需数十秒，后续重启秒开）",
                    })
                with _GPU_ENGINE_LOCK:
                    res, _ = current_engine(path)
                gpu_succeeded_once = True
            else:
                res, _ = current_engine(path)
            return True, res
        except Exception as gpu_exc:
            if (effective_device == "cuda" and engine is None
                    and not gpu_succeeded_once and _is_gpu_runtime_error(gpu_exc)):
                # GPU 首次推理失败（如架构/cuDNN 不兼容）：清缓存并回退 CPU 重试该帧；
                # 已经成功推理过至少一帧后，单帧异常按逐帧失败计入 partial，不再反复切换。
                with _GPU_ENGINE_LOCK:
                    by_params = _GPU_ENGINE_CACHE.get(RapidOCR)
                    if isinstance(by_params, dict) and gpu_params_key is not None:
                        by_params.pop(gpu_params_key, None)
                    gpu_engine_obj = None
                effective_device = "cpu"
                fallback_reason = f"GPU OCR 推理失败，已自动回退 CPU：{gpu_exc}"
                result["device"] = "cpu"
                result["det_limit_side_len"] = _bounded_side_len(
                    conf, "det_limit_side_len_cpu", 960)
                result["device_fallback_reason"] = fallback_reason
                emit_status({"phase": "fallback", "device": "cpu", "message": fallback_reason})
                try:
                    fallback_engine = engine_for_call()
                    res, _ = fallback_engine(path)
                    return True, res
                except Exception:
                    return False, None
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
    phashes = ([frame_grid_dhash(frame[2]) for frame in frames]
               if dedup_phash else [None] * len(frames))
    representative = []
    first_position = {}
    for position, digest in enumerate(hashes):
        if digest is not None and digest in first_position:
            representative.append(first_position[digest])
            continue
        source = position
        if (dedup_phash and position > 0
                and grid_dhash_close(phashes[position], phashes[position - 1],
                                     phash_threshold)):
            # 静态画面轻微抖动：所有象限均未变化时复用上一帧结果，保留本帧时间戳。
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
                img_size = None
                lines = []
                for item in res or []:
                    text = (item[1] or "").strip()
                    score = float(item[2]) if len(item) > 2 else 0.0
                    if len(text) >= min_len and score >= min_conf:
                        box = _parse_box(item[0]) if len(item) > 0 else None
                        entry = {"text": text, "score": round(score, 3)}
                        if box is not None:
                            entry["_box"] = box
                            if img_size is None:
                                img_size = _image_size(frame[2])
                            if img_size is not None:
                                iw, ih = img_size
                                entry["bbox"] = [
                                    round(box[0] / iw, 4), round(box[1] / ih, 4),
                                    round(box[2] / iw, 4), round(box[3] / ih, 4),
                                ]
                        lines.append(entry)
                if lines:
                    per_frame.append({"pos": position, "ts": ts, "lines": lines,
                                      "text": _format_layout_lines(lines)})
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

    # 跨帧固定边缘水印过滤：在块合并前移除噪声，既清理输出又恢复相邻块合并。
    result["filtered_watermarks"] = _filter_watermarks(per_frame, conf)
    for fr in per_frame:
        for ln in fr["lines"]:
            ln.pop("_box", None)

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
