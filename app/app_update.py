# -*- coding: utf-8 -*-
"""应用自更新：检查 GitHub Releases 最新版、下载安装包、调用安装器升级。

检查走带超时的只读请求；下载/安装是显式状态机
（idle → downloading → ready → installing → done / error），与 cli_install
同一套进度契约。安装器为 Inno Setup，静默升级并关闭运行中的应用；触发安装后
由调用方优雅停机。所有网络与子进程操作都可注入替身，便于无网络/无安装测试。
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile

import runtime_paths

RELEASES_LATEST = ("https://api.github.com/repos/void-HaoNan/"
                   "aivideo-studio/releases/latest")
# api.github.com 未认证限流 60 次/小时/IP，撞限流时改走网页重定向通道（不占 API 配额）
RELEASES_PAGE = "https://github.com/void-HaoNan/aivideo-studio/releases/latest"
REPO_PAGE = "https://github.com/void-HaoNan/aivideo-studio"
FETCH_TIMEOUT = 10
ASSET_PREFIX = "AIVideoStudio-Setup-"
ASSET_SUFFIX = ".exe"
PATCH_PREFIX = "AIVideoStudio-Patch-"
PATCH_SUFFIX = ".zip"
CREATE_NO_WINDOW = 0x08000000

_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def parse_version(text):
    """从任意版本文本（含 v 前缀）解析 (major, minor, patch)；无法解析返回 None。"""
    match = _VERSION_RE.search(str(text or ""))
    return tuple(int(group) for group in match.groups()) if match else None


def is_newer(latest, current):
    latest_v, current_v = parse_version(latest), parse_version(current)
    return bool(latest_v and current_v and latest_v > current_v)


def _fetch_api(url, timeout):
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "AIVideoStudio-update-check",
    })
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.load(response)


def fetch_latest(url=RELEASES_LATEST, timeout=FETCH_TIMEOUT):
    """只读拉取最新 release；API 被拒（限流 403/429 等）时改走网页通道。

    网页通道失败则抛原始 API 异常，由调用方归类提示。
    """
    try:
        return _fetch_api(url, timeout)
    except urllib.error.HTTPError as api_exc:
        try:
            return fetch_latest_page(timeout=timeout)
        except Exception:  # noqa: BLE001 - 备用通道失败不掩盖原始错误
            raise api_exc


def fetch_latest_page(timeout=FETCH_TIMEOUT, opener=None):
    """备用通道：github.com/releases/latest 重定向到 tag 页，不占 API 配额。

    安装包地址按命名约定构造，大小用 HEAD 取 Content-Length；
    HEAD 404 视为资产缺失（返回空 assets），其它 HEAD 失败仅置大小 0。
    """
    open_url = opener or urllib.request.urlopen
    req = urllib.request.Request(RELEASES_PAGE, headers={
        "User-Agent": "AIVideoStudio-update-check",
    })
    with open_url(req, timeout=timeout) as response:
        final_url = response.geturl()
    match = re.search(r"/releases/tag/([^/?#]+)", final_url)
    if not match:
        raise ValueError("GitHub 页面未返回版本标签")
    tag = match.group(1)
    ver = tag.lstrip("vV")
    assets = []
    for prefix, suffix in ((ASSET_PREFIX, ASSET_SUFFIX), (PATCH_PREFIX, PATCH_SUFFIX)):
        name = f"{prefix}{ver}{suffix}"
        download_url = f"{REPO_PAGE}/releases/download/{tag}/{name}"
        size = _head_size(download_url, timeout, open_url)
        if size is not None:
            assets.append({
                "name": name, "browser_download_url": download_url, "size": size,
            })
    return {"tag_name": tag, "html_url": final_url,
            "published_at": "", "assets": assets}


def _head_size(url, timeout, open_url):
    req = urllib.request.Request(url, method="HEAD", headers={
        "User-Agent": "AIVideoStudio-update-check",
    })
    try:
        with open_url(req, timeout=timeout) as response:
            return int(response.headers.get("Content-Length") or 0)
    except urllib.error.HTTPError as exc:
        return None if exc.code == 404 else 0
    except Exception:  # noqa: BLE001 - 大小未知不阻断更新（下载时跳过大小校验）
        return 0


def _install_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return ""


def _has_gpu_runtime(install_dir=None):
    """检查当前安装目录是否已具备完整的 GPU/CUDA 运行库底座。"""
    root = install_dir if install_dir is not None else _install_dir()
    if not root:
        return False
    internal = os.path.join(root, "_internal")
    if os.path.isdir(os.path.join(internal, "nvidia")):
        return True
    try:
        for name in os.listdir(internal):
            low = name.lower()
            if low.startswith(("cublas64_", "cudnn", "cudart64_")) and low.endswith(".dll"):
                return True
    except OSError:
        return False
    return False


def _can_use_patch(latest, current, frozen=None, install_dir=None):
    """同 minor 系列且本机底座完整时优先走 ~26MB 轻量增量补丁包；否则走完整安装器。"""
    is_frozen = getattr(sys, "frozen", False) if frozen is None else bool(frozen)
    if not is_frozen:
        return False
    lv, cv = parse_version(latest), parse_version(current)
    if not (lv and cv and lv > cv and lv[:2] == cv[:2]):
        return False
    return _has_gpu_runtime(install_dir)


def _pick_asset(release, prefer_patch=False):
    """从 release 资产挑选轻量补丁包（AIVideoStudio-Patch-*.zip）或完整安装器。"""
    patch_asset = None
    setup_asset = None
    for asset in release.get("assets") or []:
        name = str(asset.get("name") or "")
        item = {
            "name": name,
            "url": str(asset.get("browser_download_url") or ""),
            "size": int(asset.get("size") or 0),
        }
        if name.startswith(PATCH_PREFIX) and name.endswith(PATCH_SUFFIX):
            patch_asset = dict(item, mode="patch")
        elif name.startswith(ASSET_PREFIX) and name.endswith(ASSET_SUFFIX):
            setup_asset = dict(item, mode="full")
    if prefer_patch and patch_asset and patch_asset["url"]:
        return patch_asset
    if setup_asset and setup_asset["url"]:
        return setup_asset
    return patch_asset


def parse_release(release, current_version, prefer_patch=None):
    """把 release JSON 收敛成前端可用的更新信息（纯函数，可单测）。"""
    release = release if isinstance(release, dict) else {}
    latest = str(release.get("tag_name") or "").lstrip("vV")
    want_patch = (_can_use_patch(latest, current_version)
                  if prefer_patch is None else bool(prefer_patch))
    asset = _pick_asset(release, prefer_patch=want_patch)
    available = bool(asset and asset["url"] and is_newer(latest, current_version))
    return {
        "current": str(current_version or ""),
        "latest": latest,
        "update_available": available,
        "update_mode": asset["mode"] if asset else "full",
        "asset_name": asset["name"] if asset else "",
        "asset_url": asset["url"] if asset else "",
        "asset_size": asset["size"] if asset else 0,
        "notes_url": str(release.get("html_url") or ""),
        "published_at": str(release.get("published_at") or ""),
    }


# ------------------------------------------------------------------ 检查缓存
_CHECK_LOCK = threading.Lock()
_CHECK_CACHE = {"at": 0.0, "info": None, "error": "", "error_at": 0.0}
CHECK_TTL_SECONDS = 3600
# 失败后的最短重试间隔：连点「检查更新」/反复打开设置页不再重复撞限流
ERROR_RETRY_SECONDS = 60


def _describe_error(exc):
    if getattr(exc, "code", None) in (403, 429):
        return f"GitHub 接口限流（HTTP {exc.code}）：请求过于频繁，请稍后重试"
    return f"{type(exc).__name__}: {exc}"[:200]


def check_update(current_version, force=False, fetcher=fetch_latest,
                 now=None, ttl=CHECK_TTL_SECONDS):
    """检查更新（带缓存）。返回更新信息 dict；网络失败保留上次结果并附 error。

    失败后 ERROR_RETRY_SECONDS 内不再发起新请求（force 也遵守），避免撞限流。
    """
    clock = time.time if now is None else now
    with _CHECK_LOCK:
        cached = _CHECK_CACHE["info"]
        if (not force and cached is not None
                and clock() - _CHECK_CACHE["at"] < ttl):
            return dict(cached, error=_CHECK_CACHE["error"], cached=True)
        if (_CHECK_CACHE["error"]
                and clock() - _CHECK_CACHE["error_at"] < ERROR_RETRY_SECONDS):
            if cached is not None:
                return dict(cached, error=_CHECK_CACHE["error"], cached=True)
            return {"current": str(current_version or ""), "latest": "",
                    "update_available": False, "asset_name": "", "asset_url": "",
                    "asset_size": 0, "notes_url": "", "published_at": "",
                    "error": _CHECK_CACHE["error"], "cached": False}
    error = ""
    info = None
    try:
        info = parse_release(fetcher(), current_version)
    except Exception as exc:  # noqa: BLE001 - 网络层错误统一归类
        error = _describe_error(exc)
    with _CHECK_LOCK:
        if info is not None:
            _CHECK_CACHE.update(at=clock(), info=info, error="", error_at=0.0)
            return dict(info, error="", cached=False)
        _CHECK_CACHE.update(error=error, error_at=clock())
        if cached is not None:
            return dict(cached, error=error, cached=True)
        return {"current": str(current_version or ""), "latest": "",
                "update_available": False, "asset_name": "", "asset_url": "",
                "asset_size": 0, "notes_url": "", "published_at": "",
                "error": error, "cached": False}


def reset_check_cache():
    with _CHECK_LOCK:
        _CHECK_CACHE.update(at=0.0, info=None, error="", error_at=0.0)


# ------------------------------------------------------------------ 下载/安装状态机
_STATE_LOCK = threading.RLock()
_STATE = {"state": "idle", "downloaded_bytes": 0, "total_bytes": None,
          "error": None, "version": "", "path": ""}
_DOWNLOAD_THREAD = None


def _fresh_state():
    return {"state": "idle", "downloaded_bytes": 0, "total_bytes": None,
            "error": None, "version": "", "path": ""}


def reset_state():
    global _DOWNLOAD_THREAD
    with _STATE_LOCK:
        _STATE.clear()
        _STATE.update(_fresh_state())
        _DOWNLOAD_THREAD = None


def progress():
    with _STATE_LOCK:
        return dict(_STATE)


def _set(**kwargs):
    with _STATE_LOCK:
        _STATE.update(kwargs)


def download_dir(base=None):
    root = base or runtime_paths.data_path()
    directory = os.path.join(root, "update")
    os.makedirs(directory, exist_ok=True)
    return directory


def _download_worker(url, dest, expected_size):
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "AIVideoStudio-update-download"})
        downloaded = 0
        with urllib.request.urlopen(req, timeout=60) as response, \
                open(dest, "wb") as out:
            total = expected_size or None
            _set(state="downloading", total_bytes=total, path=dest)
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                downloaded += len(chunk)
                _set(downloaded_bytes=downloaded)
        if expected_size and downloaded != expected_size:
            raise ValueError(f"下载大小不符（{downloaded}/{expected_size}）")
        _set(state="ready", downloaded_bytes=downloaded,
             total_bytes=downloaded)
    except Exception as exc:  # noqa: BLE001
        _set(state="error", error=f"{type(exc).__name__}: {exc}"[:300])


def start_download(info, base=None, opener=None):
    """开始下载安装包；已在下载/就绪则幂等返回当前进度。"""
    global _DOWNLOAD_THREAD
    url = str((info or {}).get("asset_url") or "")
    if not url:
        raise ValueError("没有可用的安装包下载地址")
    with _STATE_LOCK:
        if _STATE["state"] in ("downloading", "installing"):
            return dict(_STATE)
        if _STATE["state"] == "ready" and _STATE.get("path"):
            return dict(_STATE)
        dest = os.path.join(download_dir(base),
                            (info or {}).get("asset_name") or "AIVideoStudio-Setup.exe")
        _STATE.clear()
        _STATE.update(_fresh_state())
        _STATE.update(state="downloading", version=(info or {}).get("latest", ""),
                      path=dest, total_bytes=(info or {}).get("asset_size") or None)
    worker = _download_worker if opener is None else opener
    thread = threading.Thread(target=worker, args=(url, dest,
                              (info or {}).get("asset_size") or 0),
                              name="app-update-download", daemon=True)
    with _STATE_LOCK:
        _DOWNLOAD_THREAD = thread
    thread.start()
    return progress()


# Inno Setup 静默升级：抑制消息框、不重启系统、关闭并重启应用。
INSTALL_FLAGS = ["/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
                 "/CLOSEAPPLICATIONS", "/RESTARTAPPLICATIONS"]


def _extract_and_verify_patch(zip_path, stage_dir):
    """校验补丁包 patch-manifest.json 中所有文件 SHA-256 并解压 payload/ 到暂存目录。"""
    if os.path.isdir(stage_dir):
        shutil.rmtree(stage_dir, ignore_errors=True)
    os.makedirs(stage_dir, exist_ok=True)
    payload_root = os.path.abspath(os.path.join(stage_dir, "payload"))
    with zipfile.ZipFile(zip_path, "r") as zf:
        try:
            manifest = json.loads(zf.read("patch-manifest.json").decode("utf-8"))
        except Exception as exc:
            raise ValueError(f"增量补丁包缺少有效清单：{exc}") from exc
        files = manifest.get("files") if isinstance(manifest, dict) else None
        if not isinstance(files, list) or not files:
            raise ValueError("增量补丁包文件清单为空")
        for entry in files:
            rel = str(entry.get("path") or "").replace("\\", "/").lstrip("/")
            expected_sha = str(entry.get("sha256") or "").lower()
            if not rel or ".." in rel.split("/"):
                raise ValueError(f"增量补丁路径非法：{rel}")
            raw = zf.read(f"payload/{rel}")
            actual_sha = hashlib.sha256(raw).hexdigest().lower()
            if expected_sha and actual_sha != expected_sha:
                raise ValueError(f"增量补丁文件校验失败：{rel}")
            dest = os.path.abspath(os.path.join(payload_root, *rel.split("/")))
            if os.path.commonpath([payload_root, dest]) != payload_root:
                raise ValueError(f"增量补丁目标越界：{rel}")
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as out:
                out.write(raw)
    return payload_root


def _spawn_patch_updater(payload_dir, target_dir, stage_dir, spawn=None):
    """生成并启动静默覆盖脚本：等旧进程退出 → 覆盖业务文件 → 重启应用 → 清理暂存。"""
    bat_path = os.path.join(stage_dir, "_apply_patch_auto.cmd")
    exe_path = os.path.join(target_dir, "AIVideoStudio.exe")
    script = (
        "@echo off\r\n"
        "setlocal\r\n"
        "timeout /t 2 /nobreak >nul\r\n"
        f'xcopy /E /Y /I /Q "{payload_dir}\\*" "{target_dir}\\" >nul\r\n'
        f'if exist "{exe_path}" start "" "{exe_path}"\r\n'
        f'rmdir /S /Q "{stage_dir}" >nul 2>&1\r\n'
    )
    with open(bat_path, "w", encoding="utf-8", newline="") as fh:
        fh.write(script)
    launcher = spawn or _default_spawn
    launcher("cmd.exe", ["/c", bat_path])
    return bat_path


def apply_update(spawn=None, base=None):
    """启动已下载的安装器或轻量增量补丁包静默升级；返回更新文件路径。调用方随后优雅停机。"""
    with _STATE_LOCK:
        if _STATE["state"] != "ready" or not _STATE.get("path"):
            raise ValueError("安装包尚未下载就绪")
        path = _STATE["path"]
        _STATE["state"] = "installing"
    if not os.path.isfile(path):
        _set(state="error", error="安装包文件缺失")
        raise ValueError("安装包文件缺失")
    launcher = spawn or _default_spawn
    try:
        if path.lower().endswith(PATCH_SUFFIX):
            target_dir = _install_dir()
            if not target_dir:
                raise ValueError("仅安装版支持轻量增量补丁自动覆盖")
            stage_dir = os.path.join(download_dir(base), "patch_stage")
            payload_dir = _extract_and_verify_patch(path, stage_dir)
            _spawn_patch_updater(payload_dir, target_dir, stage_dir, spawn=launcher)
        else:
            launcher(path, INSTALL_FLAGS)
    except Exception as exc:  # noqa: BLE001
        _set(state="error", error=f"{type(exc).__name__}: {exc}"[:300])
        raise
    _set(state="done")
    return path


def _default_spawn(path, flags):
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    subprocess.Popen([path, *flags], close_fds=True, **kwargs)
