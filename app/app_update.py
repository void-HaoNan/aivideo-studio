# -*- coding: utf-8 -*-
"""应用自更新：检查 GitHub Releases 最新版、下载安装包、调用安装器升级。

检查走带超时的只读请求；下载/安装是显式状态机
（idle → downloading → ready → installing → done / error），与 cli_install
同一套进度契约。安装器为 Inno Setup，静默升级并关闭运行中的应用；触发安装后
由调用方优雅停机。所有网络与子进程操作都可注入替身，便于无网络/无安装测试。
"""
import json
import os
import re
import subprocess
import threading
import time
import urllib.request

import runtime_paths

RELEASES_LATEST = ("https://api.github.com/repos/void-HaoNan/"
                   "aivideo-studio/releases/latest")
FETCH_TIMEOUT = 10
ASSET_PREFIX = "AIVideoStudio-Setup-"
ASSET_SUFFIX = ".exe"
CREATE_NO_WINDOW = 0x08000000

_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def parse_version(text):
    """从任意版本文本（含 v 前缀）解析 (major, minor, patch)；无法解析返回 None。"""
    match = _VERSION_RE.search(str(text or ""))
    return tuple(int(group) for group in match.groups()) if match else None


def is_newer(latest, current):
    latest_v, current_v = parse_version(latest), parse_version(current)
    return bool(latest_v and current_v and latest_v > current_v)


def fetch_latest(url=RELEASES_LATEST, timeout=FETCH_TIMEOUT):
    """只读拉取最新 release JSON；失败抛异常由调用方处理。"""
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "AIVideoStudio-update-check",
    })
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.load(response)


def _pick_asset(release):
    """从 release 资产里挑 Windows 安装包（AIVideoStudio-Setup-*.exe）。"""
    for asset in release.get("assets") or []:
        name = str(asset.get("name") or "")
        if name.startswith(ASSET_PREFIX) and name.endswith(ASSET_SUFFIX):
            return {
                "name": name,
                "url": str(asset.get("browser_download_url") or ""),
                "size": int(asset.get("size") or 0),
            }
    return None


def parse_release(release, current_version):
    """把 release JSON 收敛成前端可用的更新信息（纯函数，可单测）。"""
    release = release if isinstance(release, dict) else {}
    latest = str(release.get("tag_name") or "").lstrip("vV")
    asset = _pick_asset(release)
    available = bool(asset and asset["url"] and is_newer(latest, current_version))
    return {
        "current": str(current_version or ""),
        "latest": latest,
        "update_available": available,
        "asset_name": asset["name"] if asset else "",
        "asset_url": asset["url"] if asset else "",
        "asset_size": asset["size"] if asset else 0,
        "notes_url": str(release.get("html_url") or ""),
        "published_at": str(release.get("published_at") or ""),
    }


# ------------------------------------------------------------------ 检查缓存
_CHECK_LOCK = threading.Lock()
_CHECK_CACHE = {"at": 0.0, "info": None, "error": ""}
CHECK_TTL_SECONDS = 3600


def check_update(current_version, force=False, fetcher=fetch_latest,
                 now=None, ttl=CHECK_TTL_SECONDS):
    """检查更新（带缓存）。返回更新信息 dict；网络失败保留上次结果并附 error。"""
    clock = time.time if now is None else now
    with _CHECK_LOCK:
        cached = _CHECK_CACHE["info"]
        if (not force and cached is not None
                and clock() - _CHECK_CACHE["at"] < ttl):
            return dict(cached, error=_CHECK_CACHE["error"], cached=True)
    error = ""
    info = None
    try:
        info = parse_release(fetcher(), current_version)
    except Exception as exc:  # noqa: BLE001 - 网络层错误统一归类
        error = f"{type(exc).__name__}: {exc}"[:200]
    with _CHECK_LOCK:
        if info is not None:
            _CHECK_CACHE.update(at=clock(), info=info, error="")
            return dict(info, error="", cached=False)
        _CHECK_CACHE["error"] = error
        if cached is not None:
            return dict(cached, error=error, cached=True)
        return {"current": str(current_version or ""), "latest": "",
                "update_available": False, "asset_name": "", "asset_url": "",
                "asset_size": 0, "notes_url": "", "published_at": "",
                "error": error, "cached": False}


def reset_check_cache():
    with _CHECK_LOCK:
        _CHECK_CACHE.update(at=0.0, info=None, error="")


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


def apply_update(spawn=None, base=None):
    """启动已下载的安装器静默升级；返回安装器路径。调用方随后优雅停机。"""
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
