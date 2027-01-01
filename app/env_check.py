# -*- coding: utf-8 -*-
"""运行环境体检与磁盘空间统计/清理。

供设置页「运行环境状态」卡片与「存储空间统计」接口使用，全部逻辑离线执行：
只探测本机可执行文件、可选依赖与模型目录，不发起任何网络请求。
"""
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys

import model_manager
import runtime_paths

VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".ts", ".m2ts", ".mts",
    ".wmv", ".m4v", ".3gp", ".mpg", ".mpeg", ".vob", ".rmvb", ".rm",
}
AUDIO_EXTENSIONS = {
    ".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".amr",
    ".mka", ".ac3", ".wv",
}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}

# pyannote / WeSpeaker 官方模型（ONNX 由官方权重转换而来）。前端模型管理器按
# source 下载并在分发时保留许可声明；哈希与 revision 直接取下载清单，避免
# 体检报告与真实下载校验值各写一份而漂移。
def _catalog_pin(role):
    spec = model_manager.DIARIZATION_CATALOG.get(role) or {}
    return str(spec.get("sha256") or "").lower(), str(spec.get("revision") or "")


_SEG_SHA, _SEG_REVISION = _catalog_pin("segmentation")
_EMB_SHA, _EMB_REVISION = _catalog_pin("embedding")

DIARIZATION_MODEL_SPECS = (
    {
        "role": "segmentation",
        "filename": "segmentation.onnx",
        "name": "pyannote segmentation-3.0",
        "license": "MIT",
        "source": "https://huggingface.co/pyannote/segmentation-3.0",
        "sha256": _SEG_SHA,
        "revision": _SEG_REVISION,
        "note": "官方说话人分割模型；ONNX 转换来自 k2-fsa/sherpa-onnx，"
                "用户按需下载时随附 MIT 许可声明与来源。",
    },
    {
        "role": "embedding",
        "filename": "embedding.onnx",
        "name": "3D-Speaker CAM++",
        "license": "Apache-2.0",
        "source": "https://github.com/modelscope/3D-Speaker",
        "sha256": _EMB_SHA,
        "revision": _EMB_REVISION,
        "note": "官方声纹嵌入模型（speech_campplus_sv_zh-cn_16k-common），"
                "ONNX 转换来自 k2-fsa/sherpa-onnx，分发与展示时保留 Apache-2.0 声明。",
    },
)

_CREATE_NO_WINDOW = 0x08000000


# ------------------------------------------------------------------ 基础工具
def _run(args, timeout=8):
    """执行只读探测命令；超时/缺失/异常一律返回 None，体检不能因此中断。"""
    kwargs = dict(capture_output=True, text=True, encoding="utf-8",
                  errors="ignore", timeout=timeout)
    if sys.platform == "win32":
        kwargs["creationflags"] = _CREATE_NO_WINDOW
    try:
        return subprocess.run(list(args), **kwargs)
    except (OSError, subprocess.SubprocessError):
        return None


def _find_executable(name):
    """优先程序目录自带（含 bin/），其次系统 PATH。"""
    exe = name + ".exe" if sys.platform == "win32" else name
    for rel in (exe, os.path.join("bin", exe)):
        candidate = runtime_paths.program_path(rel)
        if os.path.isfile(candidate):
            return candidate
    return shutil.which(name)


def _find_edge():
    exe = _find_executable("msedge")
    if exe:
        return exe
    if sys.platform != "win32":
        return ""
    candidates = []
    for env_name in ("PROGRAMFILES(X86)", "PROGRAMFILES", "PROGRAMW6432"):
        root = os.environ.get(env_name, "")
        if root:
            candidates.append(os.path.join(root, "Microsoft", "Edge", "Application",
                                           "msedge.exe"))
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        candidates.append(os.path.join(local, "Microsoft", "Edge", "Application",
                                       "msedge.exe"))
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    return ""


def _dir_size(path):
    total = 0
    try:
        for dirpath, _, filenames in os.walk(path):
            for name in filenames:
                try:
                    total += os.path.getsize(os.path.join(dirpath, name))
                except OSError:
                    continue
    except (OSError, TypeError):
        pass
    return total


def _sha256_file(path):
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def _load_cfg(cfg):
    if isinstance(cfg, dict):
        return cfg
    path = runtime_paths.config_path()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            loaded = json.load(fh)
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


# ------------------------------------------------------------------ 环境体检
def _check_ffmpeg():
    path = _find_executable("ffmpeg")
    if not path:
        return {"ok": False, "path": "", "version": "", "is_gpl": False,
                "license_hint": "未找到 ffmpeg：请随软件附带或安装 LGPL 构建。"}
    proc = _run([path, "-version"], timeout=8)
    output = ""
    if proc is not None:
        output = (proc.stdout or "") + "\n" + (proc.stderr or "")
    match = re.search(r"ffmpeg version\s+(\S+)", output, re.I)
    version = match.group(1) if match else ""
    ok = bool(proc is not None and getattr(proc, "returncode", 1) == 0)
    is_gpl = "--enable-gpl" in output
    if is_gpl:
        hint = ("检测到 --enable-gpl 的 GPL 构建：随商业软件分发需按 GPL 履行"
                "源码提供等义务，建议改用 LGPL 构建。")
    elif version:
        hint = "未检测到 --enable-gpl，按 LGPL 构建处理；分发时保留版权与许可声明。"
    else:
        hint = "未能读取 ffmpeg 配置信息，无法确认许可证，建议随软件附带 LGPL 构建。"
    return {"ok": ok, "path": path, "version": version, "is_gpl": is_gpl,
            "license_hint": hint}


def _check_tool(name, finder=None):
    path = (finder or _find_executable)(name) or ""
    return {"ok": bool(path and os.path.isfile(path)), "path": path}


ASR_DEVICE_CHOICES = ("auto", "cpu", "cuda")


def _cuda_device_count():
    import ctranslate2
    return int(ctranslate2.get_cuda_device_count())


def _gpu_device_name():
    exe = _find_executable("nvidia-smi")
    if not exe:
        return ""
    proc = _run([exe, "--query-gpu=name", "--format=csv,noheader"], timeout=6)
    if proc is None or getattr(proc, "returncode", 1) != 0:
        return ""
    names = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
    return names[0][:120] if names else ""


def _asr_device_setting():
    """读取全局转写设备；App 层不可用时按默认 auto 处理。"""
    try:
        import db
        value = db.get_setting("asr_device", "auto")
    except Exception:
        return "auto"
    return value if value in ASR_DEVICE_CHOICES else "auto"


def _cuda_libraries_status():
    """复用转写引擎的 cuBLAS/cuDNN 加载检查，失败时按齐全处理以免误报。"""
    try:
        import asr_backends
        return asr_backends._cuda_libraries_status()
    except Exception:
        return True, []


def _ocr_gpu_available():
    """检查本地 OCR 是否具备可用的 CUDAExecutionProvider。"""
    try:
        import ocr_frames
        return bool(ocr_frames.probe_ocr_device({"device": "cuda"}).get("available"))
    except Exception:
        return False


def _gpu_report(requested, available, count, name, reason):
    if requested == "cpu":
        effective_device, effective_compute = "cpu", "int8"
        status, usable = "ok", True
        reason = ""
    elif available:
        effective_device, effective_compute = "cuda", "float16"
        status, usable = "ok", True
        reason = ""
    elif requested == "cuda":
        # 强制 GPU 但验证失败：不伪装成回退，明确告知转写会直接报错。
        effective_device, effective_compute = "cuda", "float16"
        status, usable = "error", False
        reason = ("已强制使用 GPU（asr_device=cuda），但%s；转写会直接报错，"
                  "请把「转写设备」改回 auto 或 cpu" % reason.rstrip("。"))
    else:
        effective_device, effective_compute = "cpu", "int8"
        status, usable = "warn", True
        reason = reason or "CUDA 不可用，将使用 CPU/int8。"
    ocr_gpu_ready = bool(available and _ocr_gpu_available())
    ocr_effective = "cuda" if (requested != "cpu" and ocr_gpu_ready) else "cpu"
    return {
        "cuda_available": available,
        "ocr_gpu_available": ocr_gpu_ready,
        "ocr_effective_device": ocr_effective,
        "ocr_det_limit_side_len": 1280 if ocr_effective == "cuda" else 960,
        "device_count": count if available else 0,
        "device_name": name if available else "",
        "recommended_device": "cuda" if available else "cpu",
        "recommended_compute": "float16" if available else "int8",
        "fallback_reason": reason,
        "requested_device": requested,
        "effective_device": effective_device,
        "effective_compute": effective_compute,
        "usable": usable,
        "status": status,
    }


def _gpu_architecture_hint(name):
    """识别已知需要更新 CUDA 运行库的新架构，给用户具体原因。"""
    text = str(name or "").lower()
    if ("rtx 50" in text or "blackwell" in text or "b200" in text
            or "gb200" in text or "rtx pro 6000" in text):
        return "Blackwell 架构过新（RTX 50 系列），"
    return ""


def _check_gpu():
    requested = _asr_device_setting()
    try:
        count = _cuda_device_count()
    except ImportError:
        return _gpu_report(
            requested, False, 0, "",
            "未安装 ctranslate2，无法使用 GPU 加速，将使用 CPU/int8")
    except Exception as exc:
        return _gpu_report(
            requested, False, 0, "",
            "CUDA 检测失败（%s），将使用 CPU/int8" % type(exc).__name__)
    if count <= 0:
        return _gpu_report(
            requested, False, 0, "",
            "未检测到可用的 CUDA 设备（ctranslate2 返回 0），"
            "将使用 CPU/int8，速度较慢但更稳定")
    libraries_ok, missing = _cuda_libraries_status()
    name = _gpu_device_name()
    if not libraries_ok:
        hint = _gpu_architecture_hint(name)
        if hint:
            reason = ("%s当前 CUDA 运行库不兼容（缺少 %s），已使用 CPU/int8；"
                      "请更新显卡驱动或安装匹配的 CUDA/cuDNN 运行库"
                      % (hint, "、".join(missing)))
        else:
            reason = ("当前 CUDA 运行库不完整（缺少 %s），将使用 CPU/int8；"
                      "请更新显卡驱动或安装匹配的 CUDA/cuDNN 运行库"
                      % "、".join(missing))
        return _gpu_report(requested, False, count, name, reason)
    return _gpu_report(requested, True, count, name, "")


def _models_root(cfg):
    raw = str((cfg.get("paths") or {}).get("models") or "").strip()
    if not raw:
        return runtime_paths.models_dir()
    if os.path.isabs(raw):
        return os.path.abspath(raw)
    normalized = raw.replace("\\", "/")
    if normalized == "models":
        return runtime_paths.models_dir()
    if normalized.startswith("models/"):
        return os.path.join(runtime_paths.models_dir(), normalized[len("models/"):])
    return os.path.abspath(os.path.join(runtime_paths.DATA_DIR, raw))


def _whisper_models(models_root):
    if not os.path.isdir(models_root):
        return []
    rows = []
    for name in sorted(os.listdir(models_root)):
        if name.startswith(".") or name == "diarization":
            continue
        path = os.path.join(models_root, name)
        if not os.path.isdir(path):
            continue
        files = []
        for dirpath, _, filenames in os.walk(path):
            files.extend(filenames)
        if not any(f in ("model.bin", "model.bin.index.json", "config.json")
                   for f in files):
            continue
        rows.append({
            "name": name,
            "path": path,
            "size_bytes": _dir_size(path),
            "file_count": len(files),
            "complete": "model.bin" in files,
        })
    return rows


def _diarization_path(cfg, key, filename, models_root):
    raw = str((cfg.get("diarization") or {}).get(key) or "").strip()
    if not raw:
        return os.path.join(models_root, "diarization", filename)
    if os.path.isabs(raw):
        return os.path.abspath(raw)
    normalized = raw.replace("\\", "/")
    if normalized.startswith("models/"):
        rebased = os.path.join(models_root, normalized[len("models/"):])
        if os.path.isfile(rebased):
            return rebased
    direct = os.path.abspath(os.path.join(runtime_paths.DATA_DIR, raw))
    if os.path.isfile(direct):
        return direct
    fallback = os.path.join(models_root, "diarization", filename)
    return fallback if os.path.isfile(fallback) else direct


def _diarization_models(cfg, models_root):
    rows = []
    ready = True
    for spec in DIARIZATION_MODEL_SPECS:
        path = _diarization_path(cfg, spec["role"] + "_model", spec["filename"],
                                 models_root)
        exists = os.path.isfile(path)
        row = dict(spec)
        row.update({
            "path": path,
            "exists": exists,
            "size_bytes": os.path.getsize(path) if exists else 0,
            "sha256": _sha256_file(path) if exists else "",
            "download_dir": os.path.join(models_root, "diarization"),
        })
        expected = (spec.get("sha256") or "").lower()
        row["sha256_ok"] = bool(expected and exists
                                and expected == row["sha256"].lower())
        # 模型存在不等于可用：哈希不匹配（损坏/被替换）时不得标记环境就绪，
        # 与 pipeline 启动分离前的校验保持同一口径。
        if not row["sha256_ok"]:
            ready = False
        rows.append(row)
    return rows, ready


def check_environment(cfg=None):
    """执行完整环境体检；所有子项都返回结构化结果，单项失败不影响其它项。"""
    cfg = _load_cfg(cfg)
    models_root = _models_root(cfg)
    diarization, diarization_ready = _diarization_models(cfg, models_root)
    return {
        "ffmpeg": _check_ffmpeg(),
        "ffprobe": _check_tool("ffprobe"),
        "curl": _check_tool("curl"),
        "yt_dlp": _check_tool("yt-dlp"),
        "edge": _check_tool("msedge", finder=lambda _name: _find_edge()),
        "gpu": _check_gpu(),
        "whisper_models": _whisper_models(models_root),
        "diarization_models": diarization,
        "diarization_ready": diarization_ready,
        "paths": runtime_paths.paths(),
    }


# ------------------------------------------------------------------ 存储统计
def _task_dirs(work_root):
    try:
        entries = list(os.scandir(work_root))
    except (OSError, TypeError):
        return []
    return [entry.path for entry in entries if entry.is_dir(follow_symlinks=False)]


def _classify_task(task_dir):
    """把 work/<vid> 下文件分组：视频原文件、音频、抽帧、封面、其它。"""
    buckets = {"video": [], "audio": [], "frames": [], "cover": [], "other": []}
    sizes = {key: 0 for key in buckets}
    try:
        walker = os.walk(task_dir)
        for dirpath, _, filenames in walker:
            rel = os.path.relpath(dirpath, task_dir)
            in_frames = rel == "frames" or rel.startswith("frames" + os.sep)
            for name in filenames:
                full = os.path.join(dirpath, name)
                try:
                    size = os.path.getsize(full)
                except OSError:
                    continue
                lower = name.lower()
                ext = os.path.splitext(lower)[1]
                if in_frames:
                    kind = "frames"
                elif ext in VIDEO_EXTENSIONS:
                    kind = "video"
                elif ext in AUDIO_EXTENSIONS:
                    kind = "audio"
                elif lower.startswith("cover") and ext in IMAGE_EXTENSIONS:
                    kind = "cover"
                else:
                    kind = "other"
                buckets[kind].append(full)
                sizes[kind] += size
    except OSError:
        pass
    result = {"files": buckets, "sizes": sizes}
    result["total_bytes"] = sum(sizes.values())
    result["reclaimable_bytes"] = (sizes["video"] + sizes["audio"]
                                   + sizes["frames"])
    return result


def _db_done_tasks(db_path):
    """只读查询已完成任务；库不存在/无表/被占用时返回空表，绝不写库。"""
    if not db_path or not os.path.isfile(db_path):
        return {}
    try:
        from pathlib import Path
        uri = Path(os.path.abspath(db_path)).resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5)
        try:
            rows = conn.execute(
                "SELECT id, platform, source, video_path FROM videos WHERE status='done'"
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return {}
    return {str(row[0]): {"id": str(row[0]), "platform": row[1] or "",
                          "source": row[2] or "", "video_path": row[3] or ""}
            for row in rows}


def storage_stats(work_root, db_path, models_root):
    """统计 work/ 各分类、数据库、模型的占用，以及可清理的已完成任务数。"""
    totals = {"video": 0, "audio": 0, "frames": 0, "cover": 0, "other": 0}
    task_count = 0
    for task_dir in _task_dirs(work_root):
        task_count += 1
        for key, size in _classify_task(task_dir)["sizes"].items():
            totals[key] += size
    work_bytes = sum(totals.values())

    done = _db_done_tasks(db_path)
    completed = 0
    reclaimable = 0
    for raw_vid in done:
        vid = _safe_vid(raw_vid)
        if not vid:
            continue
        task_dir = os.path.join(work_root, vid)
        if not os.path.isdir(task_dir) or not _inside(work_root, task_dir):
            continue
        info = _classify_task(task_dir)
        if info["reclaimable_bytes"] > 0:
            completed += 1
            reclaimable += info["reclaimable_bytes"]

    db_bytes = os.path.getsize(db_path) if db_path and os.path.isfile(db_path) else 0
    models_bytes = _dir_size(models_root) if models_root else 0
    return {
        "videos_bytes": totals["video"],
        "audio_bytes": totals["audio"],
        "frames_bytes": totals["frames"],
        "cover_bytes": totals["cover"],
        "other_bytes": totals["other"],
        "work_bytes": work_bytes,
        "task_count": task_count,
        "db_bytes": db_bytes,
        "models_bytes": models_bytes,
        "total_bytes": work_bytes + db_bytes + models_bytes,
        "completed_tasks": completed,
        "reclaimable_bytes": reclaimable,
    }


# ------------------------------------------------------------------ 清理
def _safe_vid(vid):
    text = str(vid or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", text):
        return ""
    return text


def _inside(root, path):
    try:
        root_real = os.path.realpath(root)
        target_real = os.path.realpath(path)
        return (os.path.commonpath([root_real, target_real]) == root_real
                and target_real != root_real)
    except (ValueError, OSError):
        return False


def _prune_empty_dirs(root):
    for dirpath, _, _ in os.walk(root, topdown=False):
        try:
            os.rmdir(dirpath)
        except OSError:
            pass


def cleanup_completed_media(work_root, completed_videos, remove_video=True,
                            remove_frames=True, remove_audio=True):
    """清理已完成任务在 work/<vid> 内的原视频、抽帧与中间音频。

    只动 work/<vid> 目录内的文件：platform=local 的外部源文件即使记录在
    video_path 里也不会被触碰；封面、字幕/OCR/语义/总结等数据库内容与
    work 下其它文件全部保留。
    """
    cleaned_ids = []
    freed = 0
    errors = []
    if not work_root or not os.path.isdir(work_root):
        return {"cleaned_tasks": 0, "freed_bytes": 0, "errors": [],
                "cleaned_ids": []}

    for item in completed_videos or []:
        record = item if isinstance(item, dict) else {"id": item}
        vid = _safe_vid(record.get("id"))
        if not vid:
            errors.append("非法任务ID：%r" % (record.get("id"),))
            continue
        task_dir = os.path.join(work_root, vid)
        if not os.path.isdir(task_dir):
            continue
        if not _inside(work_root, task_dir):
            errors.append("%s: 任务目录不在 work 根目录内" % vid)
            continue
        info = _classify_task(task_dir)
        targets = []
        if remove_video:
            targets.extend(info["files"]["video"])
        if remove_audio:
            targets.extend(info["files"]["audio"])
        if remove_frames:
            targets.extend(info["files"]["frames"])

        task_freed = 0
        for path in targets:
            if not _inside(task_dir, path):
                continue
            try:
                size = os.path.getsize(path)
                os.remove(path)
                task_freed += size
            except OSError as exc:
                errors.append("%s: %s: %s" % (vid, os.path.basename(path), exc))
        if remove_frames:
            _prune_empty_dirs(os.path.join(task_dir, "frames"))
        if task_freed:
            cleaned_ids.append(vid)
            freed += task_freed

    return {
        "cleaned_tasks": len(cleaned_ids),
        "freed_bytes": freed,
        "errors": errors,
        "cleaned_ids": cleaned_ids,
    }
