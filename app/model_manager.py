# -*- coding: utf-8 -*-
"""本地模型管理：说话人分离模型按需下载 + faster-whisper 下载进度可视化。

合规边界（方案 A）：
- 模型不随软件分发，只在用户明确同意（``consent_accepted=True``）后按需下载；
- 每个模型都记录来源项目、许可证与归属声明，下载完成后在
  ``models/diarization/LICENSE_NOTICE.txt`` 落一份可随目录迁移的许可说明；
- SHA-256 强制校验：清单必须固定校验值与不可变 revision；空校验值 fail closed，
  下载与使用已有文件前都校验，未通过校验的文件绝不落到最终路径或被使用；
- 流式写入 ``.part``，校验/取消/失败都不会留下半截成品。

本模块不做任何隐式联网：只有显式调用 ``download_diarization_models`` 或
``download_local_transcription_model`` 才会发起下载。``WhisperDownloadTracker``
与 ``local_transcription_model_status`` 只读取本地缓存目录。

国内网络默认走 ``https://hf-mirror.com``（可用环境变量 ``HF_ENDPOINT`` 覆盖）；
镜像只改变下载路由，SHA-256 校验仍强制。
"""
import hashlib
import os
import re
import threading
import time
import urllib.parse
import urllib.request

CHUNK_SIZE = 1024 * 1024
DOWNLOAD_USER_AGENT = "VideoInfoExtractor/2.0 (local model downloader)"
HF_ENDPOINT_DEFAULT = "https://hf-mirror.com"
HF_ENDPOINT_ENV = "HF_ENDPOINT"
LICENSE_NOTICE_NAME = "LICENSE_NOTICE.txt"
DIARIZATION_SUBDIR = "diarization"

# 推荐大小只用于进度百分比与下载后的粗略核对，不是硬性校验；
# 真正的完整性校验以 sha256 为准。两个哈希均已用官方文件核对，revision
# 固定到不可变的 commit，避免上游替换文件后悄悄改变内容。
# embedding 的 GitHub Release 资产只能按可变 tag 下载（API 标记 immutable=false），
# 因此改用 sherpa-onnx 维护者同步发布的 HF 仓库，并把 URL 直接固定到真实 commit；
# 该 commit 下文件的 SHA-256 与 GitHub Release 资产 digest 完全一致
# （release tag speaker-recongition-models -> 0e23f82691d3ea3a2fca7e698684e2c0c89eb95c）。
DIARIZATION_CATALOG = {
    "segmentation": {
        "filename": "segmentation.onnx",
        "url": ("https://huggingface.co/csukuangfj/"
                "sherpa-onnx-pyannote-segmentation-3-0/resolve/"
                "9403a6902bb58e3d5ae8c7e77c3422de279db2e0/model.onnx"),
        "revision": "9403a6902bb58e3d5ae8c7e77c3422de279db2e0",
        "upstream_url": "https://huggingface.co/pyannote/segmentation-3.0",
        "source": "pyannote/segmentation-3.0",
        "license": "MIT",
        "license_url": "https://github.com/pyannote/pyannote-audio/blob/develop/LICENSE",
        "attribution": ("pyannote/segmentation-3.0，作者 Hervé Bredin / pyannoteAI，"
                        "以 MIT 许可证发布；ONNX 转换与分发来自 k2-fsa/sherpa-onnx。"),
        "sha256": "220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079",
        "size_bytes": 5_993_000,
    },
    "embedding": {
        "filename": "embedding.onnx",
        "url": ("https://huggingface.co/csukuangfj/speaker-embedding-models/resolve/"
                "a8055d6daef723a6a4ecf4de233708575bf4994f/"
                "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"),
        "revision": "a8055d6daef723a6a4ecf4de233708575bf4994f",
        "distribution_url": "https://huggingface.co/csukuangfj/speaker-embedding-models",
        "upstream_url": "https://github.com/modelscope/3D-Speaker",
        "source": "3D-Speaker CAM++",
        "license": "Apache-2.0",
        "license_url": "https://github.com/modelscope/3D-Speaker/blob/main/LICENSE",
        "attribution": ("3D-Speaker CAM++（speech_campplus_sv_zh-cn_16k-common），"
                        "以 Apache-2.0 许可证发布；ONNX 转换与分发来自 k2-fsa/sherpa-onnx。"),
        "sha256": "e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25",
        "size_bytes": 28_300_000,
    },
}

# 本地字幕转写模型：faster-whisper 的 HF 缓存布局，供首次向导主动预下载。
# 文件清单来自仓库 mobiuslabsgmbh/faster-whisper-large-v3-turbo 的
# commit 0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf（逐文件累计 1.62 GB）。
# 只做缓存填充，不做 SHA 校验：下载后仍由 faster-whisper/HF 缓存本身校验 etag。
LOCAL_ASR_MODEL_FILES = (
    ("config.json", 2_263),
    ("model.bin", 1_617_884_929),
    ("preprocessor_config.json", 340),
    ("tokenizer.json", 2_710_337),
    ("vocabulary.json", 1_068_114),
)
LOCAL_ASR_MODEL = {
    "key": "large-v3-turbo",
    "repo_id": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    "revision": "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf",
    "source": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    "license": "MIT",
    "license_url": "https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    "files": LOCAL_ASR_MODEL_FILES,
    "size_bytes": sum(size for _name, size in LOCAL_ASR_MODEL_FILES),
}

# HuggingFace 上该仓库已从 mobiuslabsgmbh 迁移到 dropbox-dash（旧地址 307
# 跳转到新地址，commit 相同）。预下载目录名沿用旧仓库名，faster-whisper 或
# 新版本也可能按新名字建缓存目录，读取状态/查找本地快照时两者都认，避免
# 已有缓存被当成“未下载”而再次联网或重下 1.6 GB。
LOCAL_ASR_REPO_ALIAS = "dropbox-dash/faster-whisper-large-v3-turbo"
LOCAL_ASR_REPO_IDS = (LOCAL_ASR_MODEL["repo_id"], LOCAL_ASR_REPO_ALIAS)

# faster-whisper 首次运行从 HF 缓存下载时的近似成品大小，仅用于百分比展示。
# 键按长度降序匹配，避免 large-v3-turbo 被 large-v3 抢先命中。
WHISPER_MODEL_SIZE_HINTS = (
    ("large-v3-turbo", 1_620_000_000),
    ("large-v3", 3_090_000_000),
    ("large-v2", 3_090_000_000),
    ("large-v1", 3_090_000_000),
    ("distil-large-v3", 1_510_000_000),
    ("distil-medium.en", 790_000_000),
    ("distil-small.en", 340_000_000),
    ("medium", 1_530_000_000),
    ("small", 484_000_000),
    ("base", 145_000_000),
    ("tiny", 75_000_000),
)


class ModelDownloadError(Exception):
    """模型下载失败基类。"""


class ConsentRequired(ModelDownloadError):
    """用户尚未阅读并同意模型许可证。"""


class DownloadCancelled(ModelDownloadError):
    """调用方通过 should_stop 中止了下载。"""


class ChecksumUnavailable(ModelDownloadError):
    """目录清单未固定 SHA-256：生产环境拒绝下载/使用未校验模型。"""


class ChecksumMismatch(ModelDownloadError):
    """下载内容或本地已有文件与目录清单中的 SHA-256 不一致。"""


class ModelFileMissing(ModelDownloadError):
    """本地模型文件不存在，无法完成完整性校验。"""


class IncompleteDownload(ModelDownloadError):
    """读取到的字节数少于 Content-Length 声明的长度。"""


def _emit(on_progress, payload):
    """进度回调失败只影响展示，不阻断下载本身。"""
    if not callable(on_progress):
        return
    try:
        on_progress(payload)
    except Exception:
        pass


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _declared_content_length(response):
    """只读服务器声明的长度；缺失时返回 0，不能把推荐大小当成硬校验。"""
    headers = getattr(response, "headers", None)
    raw = ""
    if headers is not None:
        try:
            raw = headers.get("Content-Length") or headers.get("content-length") or ""
        except Exception:
            raw = ""
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 0
    return value if value > 0 else 0


def _safe_filename(catalog_key, spec):
    name = os.path.basename(str(spec.get("filename") or f"{catalog_key}.onnx"))
    if not name or name in (".", ".."):
        name = f"{catalog_key}.onnx"
    return name


def verify_model_file(path, role, catalog=None):
    """校验本地已有模型的 SHA-256；只读文件，不联网。

    使用模型前调用。清单未固定哈希、文件缺失或内容不匹配都 fail closed，
    由调用方拒绝启动对应的本地推理。
    """
    catalog = catalog or DIARIZATION_CATALOG
    spec = catalog.get(role) or {}
    filename = _safe_filename(role, spec)
    expected_sha = str(spec.get("sha256") or "").strip().lower()
    if not expected_sha:
        raise ChecksumUnavailable(
            f"{filename} 未固定 SHA-256，已拒绝使用未校验模型")
    path = os.fspath(path) if path else ""
    if not path or not os.path.isfile(path):
        raise ModelFileMissing(f"{filename} 不存在，无法校验完整性：{path or '（空路径）'}")
    actual_sha = _sha256_file(path).lower()
    if actual_sha != expected_sha:
        raise ChecksumMismatch(
            f"{filename} SHA-256 校验失败：本地文件已损坏，请重新下载")
    return {
        "file": filename,
        "path": path,
        "bytes": os.path.getsize(path),
        "sha256": actual_sha,
        "revision": str(spec.get("revision") or ""),
    }


def verify_diarization_models(models, catalog=None):
    """按 ``{role: path}`` 逐个校验说话人模型；任一项失败即抛出。"""
    return [verify_model_file(path, role, catalog=catalog)
            for role, path in (models or {}).items()]


def _license_notice(catalog):
    lines = [
        "模型许可与来源声明",
        "=" * 24,
        "",
        "本目录中的模型文件由用户在阅读并同意下列许可证后按需下载，"
        "不随「视频信息提取台」软件本体分发。",
        "如再分发这些模型文件，请同时保留本声明与各项目的许可证文本。",
        "",
    ]
    for key, spec in catalog.items():
        lines.extend([
            f"[{spec.get('filename') or key}]",
            f"来源项目: {spec.get('source', '')}",
            f"上游地址: {spec.get('upstream_url', '')}",
            f"下载地址: {spec.get('url', '')}",
            f"revision: {spec.get('revision') or '（未固定）'}",
            f"许可证: {spec.get('license', '')}",
            f"许可证地址: {spec.get('license_url', '')}",
            f"归属声明: {spec.get('attribution', '')}",
            f"SHA-256: {spec.get('sha256') or '（未固定，已拒绝下载）'}",
            "",
        ])
    return "\n".join(lines).rstrip() + "\n"


def _write_license_notice(target_dir, catalog):
    """原子写入许可声明；已存在也覆盖，保证清单更新后声明同步。"""
    os.makedirs(target_dir, exist_ok=True)
    path = os.path.join(target_dir, LICENSE_NOTICE_NAME)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(_license_notice(catalog))
    os.replace(tmp, path)
    return path


def hf_endpoint(env=None):
    """HF 下载端点：环境变量 ``HF_ENDPOINT`` 优先，否则默认国内镜像。"""
    env = os.environ if env is None else env
    value = str(env.get(HF_ENDPOINT_ENV) or "").strip().rstrip("/")
    return value or HF_ENDPOINT_DEFAULT


def mirror_hf_url(url, endpoint=None):
    """把 huggingface.co 文件地址改写到镜像端点；其他域名原样返回。"""
    endpoint = (endpoint or hf_endpoint()).rstrip("/")
    parsed = urllib.parse.urlsplit(str(url or ""))
    if parsed.netloc.lower() not in ("huggingface.co", "www.huggingface.co"):
        return str(url or "")
    target = urllib.parse.urlsplit(endpoint)
    if not target.netloc:
        return str(url or "")
    return urllib.parse.urlunsplit((target.scheme or "https", target.netloc,
                                    parsed.path, parsed.query, parsed.fragment))


def _download_one(spec, target_dir, on_progress, should_stop, timeout):
    filename = _safe_filename("model", spec)
    final_path = os.path.join(target_dir, filename)
    expected_sha = str(spec.get("sha256") or "").strip().lower()
    if not expected_sha:
        # 空哈希等于没有完整性校验：生产环境必须 fail closed，而不是
        # 把任何下载/缓存文件当成可信模型。
        raise ChecksumUnavailable(
            f"{filename} 未固定 SHA-256，已拒绝下载或使用未校验模型")

    if os.path.isfile(final_path):
        # 有校验值时先确认已有文件；不匹配就重新下载，避免把损坏缓存当成成品。
        if _sha256_file(final_path).lower() == expected_sha:
            size = os.path.getsize(final_path)
            _emit(on_progress, {"file": filename, "downloaded_bytes": size,
                                "total_bytes": size, "percent": 100.0})
            return {"file": filename, "path": final_path, "bytes": size,
                    "sha256": expected_sha, "skipped": True}
        try:
            os.remove(final_path)
        except OSError:
            pass

    if callable(should_stop) and should_stop():
        raise DownloadCancelled(f"已取消下载 {filename}")

    req = urllib.request.Request(mirror_hf_url(spec["url"]), headers={
        "User-Agent": DOWNLOAD_USER_AGENT,
        "Accept": "application/octet-stream",
    })
    part_path = final_path + ".part"
    downloaded = 0
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            declared = _declared_content_length(response)
            total = declared or int(spec.get("size_bytes") or 0)
            with open(part_path, "wb") as handle:
                while True:
                    if callable(should_stop) and should_stop():
                        raise DownloadCancelled(f"已取消下载 {filename}")
                    chunk = response.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    handle.write(chunk)
                    digest.update(chunk)
                    downloaded += len(chunk)
                    percent = (round(downloaded * 100.0 / total, 1)
                               if total > 0 else 0.0)
                    _emit(on_progress, {"file": filename,
                                        "downloaded_bytes": downloaded,
                                        "total_bytes": total,
                                        "percent": min(100.0, percent)})
        if declared and downloaded < declared:
            raise IncompleteDownload(
                f"{filename} 下载不完整：{downloaded}/{declared} 字节")
        if callable(should_stop) and should_stop():
            raise DownloadCancelled(f"已取消下载 {filename}")
        actual_sha = digest.hexdigest()
        if expected_sha and actual_sha.lower() != expected_sha:
            raise ChecksumMismatch(f"{filename} SHA-256 校验失败")
        os.replace(part_path, final_path)
    except BaseException:
        # BaseException 也清理 .part：KeyboardInterrupt / 系统退出不应留下半截文件。
        try:
            if os.path.exists(part_path):
                os.remove(part_path)
        except OSError:
            pass
        raise

    _emit(on_progress, {"file": filename, "downloaded_bytes": downloaded,
                        "total_bytes": total or downloaded, "percent": 100.0})
    return {"file": filename, "path": final_path, "bytes": downloaded,
            "sha256": actual_sha, "skipped": False}


def download_diarization_models(models_dir, on_progress=None, should_stop=None,
                                consent_accepted=False, catalog=None, timeout=60):
    """按需下载说话人分离模型到 ``<models_dir>/diarization``。

    ``models_dir`` 是模型根目录（与 config.json 的 ``paths.models`` 一致），
    ONNX 文件落到其下的 ``diarization/``。未显式同意许可证时抛
    ``ConsentRequired``，不创建目录、不发请求。
    返回每个文件的下载结果列表；已有且校验通过的文件标记 ``skipped=True``。
    """
    if not consent_accepted:
        raise ConsentRequired("下载说话人分离模型前必须阅读并同意模型许可证")
    catalog = catalog or DIARIZATION_CATALOG
    target_dir = os.path.join(models_dir, DIARIZATION_SUBDIR)
    os.makedirs(target_dir, exist_ok=True)
    results = []
    try:
        for spec in catalog.values():
            results.append(_download_one(spec, target_dir, on_progress,
                                         should_stop, timeout))
    except BaseException:
        # 已经落盘一个模型时也要留下许可声明，不能因为第二个失败就没有归属说明。
        if results:
            _write_license_notice(target_dir, catalog)
        raise
    _write_license_notice(target_dir, catalog)
    return results


def _dir_bytes(path):
    total = 0
    for dirpath, _dirs, files in os.walk(path):
        for filename in files:
            try:
                total += os.path.getsize(os.path.join(dirpath, filename))
            except OSError:
                pass
    return total


def local_model_cache_dir(models_dir, repo_id=None):
    """HF 缓存里该仓库的目录：``models--<org>--<name>``。"""
    repo_id = str(repo_id or LOCAL_ASR_MODEL["repo_id"])
    return os.path.join(os.fspath(models_dir),
                        "models--" + repo_id.replace("/", "--"))


def _ready_snapshot(cache_dir):
    """返回缓存目录中含 ``model.bin`` 的 snapshot 路径；未就绪返回空串。"""
    snapshots = os.path.join(cache_dir, "snapshots")
    try:
        names = sorted(os.listdir(snapshots))
    except OSError:
        names = []
    for name in names:
        candidate = os.path.join(snapshots, name)
        try:
            if os.path.isfile(os.path.join(candidate, "model.bin")):
                return candidate
        except OSError:
            continue
    return ""


def local_transcription_model_status(models_dir, repo_id=None):
    """只读 HF 缓存判定本地转写模型是否就绪（不联网）。

    就绪口径与 ``env_check._whisper_models`` 一致：任一 snapshot 下存在
    ``model.bin`` 即视为完整缓存。``path`` 指向该 snapshot；未就绪时为空。
    未指定 ``repo_id`` 时同时检查新旧仓库目录名。
    """
    repo_ids = ([str(repo_id)] if repo_id is not None
                else list(LOCAL_ASR_REPO_IDS))
    first = None
    for candidate_repo in repo_ids:
        cache_dir = local_model_cache_dir(models_dir, candidate_repo)
        ready_path = _ready_snapshot(cache_dir)
        info = {
            "repo_id": candidate_repo,
            "cache_dir": cache_dir,
            "ready": bool(ready_path),
            "path": ready_path,
            "size_bytes": _dir_bytes(cache_dir),
        }
        if info["ready"]:
            return info
        if first is None:
            first = info
    return first or {
        "repo_id": LOCAL_ASR_MODEL["repo_id"],
        "cache_dir": local_model_cache_dir(models_dir),
        "ready": False,
        "path": "",
        "size_bytes": 0,
    }


def local_model_repo_ids(model_name):
    """把配置的模型名（或 HF repo id）映射为要查找的缓存仓库列表。"""
    name = str(model_name or "").strip()
    repo_ids = []
    if name:
        if "/" in name:
            repo_ids.append(name)
        else:
            try:
                from faster_whisper.utils import _MODELS
            except Exception:
                _MODELS = {}
            repo = _MODELS.get(name)
            if repo and repo not in repo_ids:
                repo_ids.append(repo)
        if name in ("large-v3-turbo", "turbo") or name in LOCAL_ASR_REPO_IDS:
            for repo in LOCAL_ASR_REPO_IDS:
                if repo not in repo_ids:
                    repo_ids.append(repo)
    return repo_ids


def resolve_local_transcription_model(models_dir, model_name):
    """返回已缓存 Whisper 模型的本地 snapshot 目录；找不到返回空串。

    直接把本地目录交给 faster-whisper 加载，绕开 snapshot_download 对
    refs/main 与在线解析的依赖（离线、缓存缺 refs/main 或仓库重定向时
    都不会再报找不到 snapshot）。新旧仓库缓存目录都会检查。
    """
    for repo in local_model_repo_ids(model_name):
        ready = _ready_snapshot(local_model_cache_dir(models_dir, repo))
        if ready:
            return os.path.abspath(ready)
    return ""


def ensure_local_transcription_refs(models_dir, revision=None):
    """给已下载的本地转写模型补写 ``refs/main``，返回写入的路径列表。

    ``hf_hub_download(revision=<commit>)`` 预下载不会写 refs/main，而
    ``huggingface_hub`` 离线解析 ``revision="main"`` 时只认 refs/main。
    按实际含 model.bin 的 snapshot 目录名补写；失败静默跳过，不影响主流程。
    """
    written = []
    fallback = str(revision or LOCAL_ASR_MODEL["revision"])
    for repo in LOCAL_ASR_REPO_IDS:
        cache_dir = local_model_cache_dir(models_dir, repo)
        ready = _ready_snapshot(cache_dir)
        if not ready:
            continue
        commit = os.path.basename(os.path.normpath(os.path.abspath(ready))) or fallback
        ref_path = os.path.join(cache_dir, "refs", "main")
        try:
            if os.path.isfile(ref_path):
                with open(ref_path, "r", encoding="utf-8") as handle:
                    if handle.read().strip() == commit:
                        continue
            os.makedirs(os.path.dirname(ref_path), exist_ok=True)
            tmp_path = ref_path + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as handle:
                handle.write(commit)
            os.replace(tmp_path, ref_path)
            written.append(ref_path)
        except OSError:
            continue
    return written


def _cleanup_incomplete(cache_dir):
    """删除取消/失败后残留的 ``*.incomplete``，下次下载从头续传不混入半截文件。"""
    if not os.path.isdir(cache_dir):
        return []
    removed = []
    for dirpath, _dirs, files in os.walk(cache_dir):
        for filename in files:
            if not filename.endswith(".incomplete"):
                continue
            path = os.path.join(dirpath, filename)
            try:
                os.remove(path)
                removed.append(path)
            except OSError:
                pass
    return removed


def _byte_progress_tqdm(filename, on_bytes, should_stop):
    """给 hf_hub_download 的自定义 tqdm：按字节累计并在分片间检查取消。"""
    try:
        from tqdm import tqdm as _tqdm
    except Exception:      # tqdm 随 huggingface_hub 安装；缺失时退化为文件级进度
        return None

    class _ByteProgressTqdm(_tqdm):
        def update(self, n=1):
            if callable(should_stop) and should_stop():
                raise DownloadCancelled(f"已取消下载 {filename}")
            result = super().update(n)
            try:
                on_bytes(int(getattr(self, "n", 0) or 0))
            except Exception:
                pass
            return result

    return _ByteProgressTqdm


def download_local_transcription_model(models_dir, on_progress=None,
                                       should_stop=None, timeout=60,
                                       repo_id=None, revision=None):
    """把本地转写模型逐文件下载进 HF 缓存（``<models_dir>`` 根目录）。

    进度按字节累积：``{file, downloaded_bytes, total_bytes, percent}``。
    每个分片前检查 ``should_stop``，取消时抛 ``DownloadCancelled``；取消或
    失败都会清理 ``*.incomplete`` 残留，已完成的缓存文件保留可复用。
    返回 ``{repo_id, revision, cache_dir, size_bytes, files}``。
    """
    try:
        import huggingface_hub
    except Exception as exc:      # 打包环境缺依赖时给出可读错误
        raise ModelDownloadError(f"缺少 huggingface_hub，无法下载本地转写模型：{exc}")
    explicit_repo = repo_id is not None
    repo_id = str(repo_id or LOCAL_ASR_MODEL["repo_id"])
    revision = str(revision or LOCAL_ASR_MODEL["revision"])
    files = tuple(LOCAL_ASR_MODEL["files"])
    total = sum(int(size) for _name, size in files)
    if not explicit_repo:
        existing = local_transcription_model_status(models_dir)
        if existing["ready"]:
            # 已存在完整缓存（含另一仓库别名的目录）时直接复用，不再联网重下。
            ensure_local_transcription_refs(models_dir, revision)
            existing_files = []
            for name, expected in files:
                path = os.path.join(existing["path"], name)
                try:
                    actual = (os.path.getsize(path) if os.path.isfile(path)
                              else int(expected))
                except OSError:
                    actual = int(expected)
                existing_files.append({"file": name, "path": path,
                                       "bytes": actual})
            _emit(on_progress, {"file": files[-1][0] if files else "",
                                "downloaded_bytes": total,
                                "total_bytes": total, "percent": 100.0})
            return {"repo_id": existing["repo_id"], "revision": revision,
                    "cache_dir": existing["cache_dir"], "size_bytes": total,
                    "files": existing_files, "skipped": True}
    cache_dir = local_model_cache_dir(models_dir, repo_id)
    os.makedirs(models_dir, exist_ok=True)
    state = {"completed": 0}
    results = []

    def _stop_check():
        if callable(should_stop) and should_stop():
            raise DownloadCancelled("已取消下载本地转写模型")

    def _report(filename, current=0):
        downloaded = min(total, state["completed"] + max(0, int(current)))
        percent = round(downloaded * 100.0 / total, 1) if total > 0 else 0.0
        _emit(on_progress, {"file": filename,
                            "downloaded_bytes": downloaded,
                            "total_bytes": total,
                            "percent": min(100.0, percent)})

    try:
        _stop_check()
        for name, expected in files:
            _stop_check()
            tqdm_class = _byte_progress_tqdm(
                name, lambda value, name=name: _report(name, value), should_stop)
            kwargs = {"repo_id": repo_id, "filename": name,
                      "revision": revision, "cache_dir": os.fspath(models_dir),
                      "endpoint": hf_endpoint(),
                      "etag_timeout": max(1.0, float(timeout or 60))}
            if tqdm_class is not None:
                kwargs["tqdm_class"] = tqdm_class
            path = huggingface_hub.hf_hub_download(**kwargs)
            _stop_check()
            state["completed"] += int(expected)
            _report(name, 0)
            try:
                actual = os.path.getsize(path)
            except OSError:
                actual = int(expected)
            results.append({"file": name, "path": os.fspath(path),
                            "bytes": actual})
    except BaseException:
        # 取消/失败/中断都不留半截文件；已完整的文件仍在缓存中可复用。
        _cleanup_incomplete(cache_dir)
        raise
    # hf_hub_download(revision=<commit>) 不写 refs/main；补上后离线按
    # revision="main" 查找 snapshot 才成立。
    ensure_local_transcription_refs(models_dir, revision)
    _report(files[-1][0] if files else "", 0)
    return {"repo_id": repo_id, "revision": revision, "cache_dir": cache_dir,
            "size_bytes": total, "files": results}


def _scan_cache_bytes(models_dir):
    total = 0
    try:
        names = os.listdir(models_dir)
    except OSError:
        return 0
    for name in names:
        if not name.startswith("models--"):
            continue
        root = os.path.join(models_dir, name)
        if not os.path.isdir(root):
            continue
        for dirpath, _dirs, files in os.walk(root):
            for filename in files:
                try:
                    total += os.path.getsize(os.path.join(dirpath, filename))
                except OSError:
                    pass
    return total


def _infer_expected_bytes(models_dir):
    try:
        names = [name for name in os.listdir(models_dir)
                 if name.startswith("models--")]
    except OSError:
        return 0
    expected = 0
    for name in names:
        low = name.lower()
        for key, size in WHISPER_MODEL_SIZE_HINTS:
            if key in low:
                expected += size
                break
    return expected


class WhisperDownloadTracker:
    """后台监控 faster-whisper 的 HF 缓存目录（``models--*``）字节增长。

    只读本地目录，不联网。``on_progress`` 收到
    ``{downloaded_bytes, expected_bytes, percent, speed_bps}``，供 pipeline
    推送 SSE ``model_download`` 事件。

    首次 ``poll`` 只建立基线、不上报：pipeline 每次本地 ASR 都会启动跟踪，
    若一上来就把已完整缓存的模型当作进度上报，前端会误报“本地模型下载完成”。
    之后只有缓存字节相对已上报的最高值继续增长时才回调。
    """

    def __init__(self, models_dir, on_progress=None, expected_bytes=0, interval=1.0):
        self.models_dir = models_dir
        self.on_progress = on_progress
        self.expected_bytes = max(0, int(expected_bytes or 0))
        self.interval = max(0.05, float(interval or 1.0))
        self._last_bytes = None
        self._last_time = None
        self._last_reported = None
        self._stop = threading.Event()
        self._thread = None

    def _expected(self):
        if self.expected_bytes > 0:
            return self.expected_bytes
        return _infer_expected_bytes(self.models_dir)

    def poll(self, now=None):
        """扫描一次并返回进度；有增长时触发回调。测试可注入 now。"""
        now = time.monotonic() if now is None else float(now)
        downloaded = _scan_cache_bytes(self.models_dir)
        expected = self._expected()
        speed = 0.0
        if self._last_bytes is not None and self._last_time is not None:
            elapsed = now - self._last_time
            delta = downloaded - self._last_bytes
            if elapsed > 0 and delta > 0:
                speed = round(delta / elapsed, 1)
        percent = (min(100.0, round(downloaded * 100.0 / expected, 1))
                   if expected > 0 else 0.0)
        payload = {
            "downloaded_bytes": downloaded,
            "expected_bytes": expected,
            "percent": percent,
            "speed_bps": speed,
        }
        self._last_bytes = downloaded
        self._last_time = now
        if self._last_reported is None:
            self._last_reported = downloaded      # 首次快照：只建立基线
        elif downloaded > self._last_reported:
            self._last_reported = downloaded
            _emit(self.on_progress, payload)
        return payload

    # 兼容旧调用名；语义与 poll 一致，首次调用同样只建立基线。
    snapshot = poll

    def start(self):
        if self._thread and self._thread.is_alive():
            return self
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="whisper-download-tracker", daemon=True)
        self._thread.start()
        return self

    def _run(self):
        self.poll()
        while not self._stop.wait(self.interval):
            self.poll()

    def stop(self):
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=self.interval * 2 + 1)
        self._thread = None
        return self

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
        return False
