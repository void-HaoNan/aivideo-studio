# -*- coding: utf-8 -*-
"""外部 CLI 版本检测、最新版查询、兼容基线与结果缓存。

抖音官方 ``douyin-open-cli`` 与 B站社区工具 ``bit`` 都不随本软件分发，版本
可能随时变化。这里只做三件只读的事：读本机 CLI 的 ``--version``、查官方
发布页的最新版、把结果写进数据目录缓存。所有网络访问都在后台 daemon 线程
里执行，带 5 秒超时，失败静默，绝不阻塞服务启动或用户请求。

兼容基线只认主版本 1.x：越过主版本时通道端点降级为中文提示，手动粘贴链接
导入不受影响。版本未知（未安装或输出无法解析）时不拦截。
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone

SUPPORTED_MAJOR = (1,)
PLATFORMS = ("douyin", "bili")
CACHE_FILENAME = "cli-versions.json"
FETCH_TIMEOUT = 5
DEFAULT_VERSION_TIMEOUT = 10
CREATE_NO_WINDOW = 0x08000000
# 后台检查默认等 50ms 再发请求：给 lifespan 的 finally 一个取消窗口，测试或
# 快速停机时不会真的联网；正常启动几乎无感。
STARTUP_DELAY_SECONDS = 0.05

LATEST_URLS = {
    "douyin": "https://open.douyin.com/api/douyin/v1/cli/version/",
    "bili": "https://api.github.com/repos/qwerprog/bili-tools/releases/latest",
}
INSTALL_URLS = {
    "douyin": ("https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/"
               "douyin-open-cli-installation-guide.md"),
    "bili": "https://github.com/qwerprog/bili-tools/releases/latest",
}
INCOMPATIBLE_HINT = (
    "CLI 大版本不兼容，请等待软件更新或安装 1.x 版本；"
    "手动粘贴链接导入不受影响")

_VERSION_PATTERN = re.compile(r"(?<![0-9])(\d+)(?:\.(\d+))?(?:\.(\d+))?")


def parse_version(value):
    """把任意版本文本归一为 ``(major, minor, patch)``；无法解析返回 None。"""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    match = _VERSION_PATTERN.search(text)
    if not match:
        return None
    parts = [int(group) if group is not None else 0
             for group in match.groups()]
    return tuple(parts)


def format_version(parts):
    return ".".join(str(part) for part in parts) if parts else None


def is_compatible(version):
    """主版本在 ``SUPPORTED_MAJOR`` 内；版本未知时放行，避免误伤手动导入。"""
    parts = parse_version(version)
    if parts is None:
        return True
    return parts[0] in SUPPORTED_MAJOR


def is_newer(installed, latest):
    """``latest`` 是否严格高于 ``installed``；任一侧缺失或非法都返回 False。"""
    current = parse_version(installed)
    available = parse_version(latest)
    if current is None or available is None:
        return False
    return available > current


def _unpack(result):
    if isinstance(result, dict):
        return (result.get("returncode"), result.get("stdout") or "",
                result.get("stderr") or "")
    if hasattr(result, "returncode"):
        return (result.returncode, result.stdout or "", result.stderr or "")
    return (result[0], result[1] or "", result[2] or "")


def _default_version_runner(argv, timeout=DEFAULT_VERSION_TIMEOUT):
    kwargs = dict(capture_output=True, text=True, encoding="utf-8",
                  errors="replace", timeout=timeout)
    if sys.platform == "win32":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    proc = subprocess.run(list(argv), **kwargs)
    return {"returncode": proc.returncode, "stdout": proc.stdout,
            "stderr": proc.stderr}


def detect_version(exe, runner=None, timeout=DEFAULT_VERSION_TIMEOUT):
    """执行 ``<exe> --version`` 并解析版本；任何失败都静默返回 None。"""
    exe = str(exe or "").strip()
    if not exe:
        return None
    runner = _default_version_runner if runner is None else runner
    try:
        result = runner([exe, "--version"], timeout)
    except Exception:
        return None
    _returncode, stdout, stderr = _unpack(result)
    text = (stdout or stderr or "").strip()
    if not text:
        return None
    if text.startswith("{"):
        try:
            payload = json.loads(text)
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            data = payload.get("data")
            candidates = [payload.get("version")]
            if isinstance(data, dict):
                candidates.append(data.get("version"))
            elif isinstance(data, str):
                candidates.append(data)
            for candidate in candidates:
                parts = parse_version(candidate)
                if parts is not None:
                    return format_version(parts)
            return None
    parts = parse_version(text)
    return format_version(parts) if parts is not None else None


def default_fetcher(url, timeout=FETCH_TIMEOUT):
    """真实 HTTP 抓取；调用方负责捕获异常，超时由 urllib 控制。"""
    request = urllib.request.Request(
        url, headers={"User-Agent": "AIVideoStudio/2.0 (+cli-version-check)"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", "replace")


def _latest_from_payload(platform, payload):
    if not isinstance(payload, dict):
        return None
    candidates = []
    if platform == "douyin":
        data = payload.get("data")
        if isinstance(data, dict):
            candidates.extend([data.get("latest_version"),
                               data.get("version")])
        candidates.append(payload.get("latest_version"))
    elif platform == "bili":
        candidates.extend([payload.get("tag_name"),
                           payload.get("name")])
    for candidate in candidates:
        parts = parse_version(candidate)
        if parts is not None:
            return format_version(parts)
    return None


def fetch_latest(platform, fetcher=None):
    """查询平台最新版；未知平台、网络失败或 JSON 非法都返回 None。"""
    url = LATEST_URLS.get(platform)
    if not url:
        return None
    fetcher = default_fetcher if fetcher is None else fetcher
    try:
        text = fetcher(url, FETCH_TIMEOUT)
        payload = json.loads(text)
    except Exception:
        return None
    return _latest_from_payload(platform, payload)


def cache_path(data_dir):
    return os.path.join(os.path.abspath(data_dir), CACHE_FILENAME)


def read_cache(data_dir):
    """读取版本检查缓存；文件缺失、损坏或不是对象都返回 None。"""
    if not data_dir:
        return None
    try:
        with open(cache_path(data_dir), encoding="utf-8") as file:
            payload = json.load(file)
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def write_cache(data_dir, payload):
    """原子写入缓存；目录不存在时创建，写失败由调用方决定是否忽略。"""
    if not data_dir:
        return
    target = cache_path(data_dir)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    temp = "%s.%d.tmp" % (target, threading.get_ident())
    try:
        with open(temp, "w", encoding="utf-8") as file:
            json.dump(payload, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, target)
    finally:
        try:
            os.remove(temp)
        except OSError:
            pass


def _checked_at(now=None):
    if now is None:
        return None
    moment = (datetime.fromtimestamp(float(now), timezone.utc)
              if isinstance(now, (int, float))
              else now)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def entry_for(platform, installed, latest):
    version = installed or None
    return {
        "installed": bool(version),
        "version": version,
        "latest": latest or None,
        "update_available": is_newer(version, latest),
        "compatible": is_compatible(version),
        "install_url": INSTALL_URLS[platform],
    }


def build_payload(installed, latest, now=None):
    installed = installed or {}
    latest = latest or {}
    return {
        "checked_at": _checked_at(now),
        "douyin": entry_for("douyin", installed.get("douyin"),
                            latest.get("douyin")),
        "bili": entry_for("bili", installed.get("bili"), latest.get("bili")),
    }


def _adapter_modules():
    import bili_tools
    import douyin_official
    return {"douyin": douyin_official, "bili": bili_tools}


def detect_installed(runner=None):
    """探测两个 CLI 的本机版本，并把结果登记到适配器的兼容缓存。"""
    installed = {}
    try:
        modules = _adapter_modules()
    except Exception:
        return {platform: None for platform in PLATFORMS}
    for platform in PLATFORMS:
        module = modules[platform]
        version = None
        exe = ""
        try:
            exe = module.cli_path()
            if exe:
                version = detect_version(exe, runner)
                if version:
                    module.remember_cli_version(version, exe)
        except Exception:
            version = None
        installed[platform] = version
    return installed


def check(data_dir, installed=None, fetcher=None, runner=None, now=None):
    """同步执行一次版本检查并写缓存；网络失败只影响 latest 字段。"""
    if installed is None:
        installed = detect_installed(runner)
    latest = {platform: fetch_latest(platform, fetcher)
              for platform in PLATFORMS}
    payload = build_payload(installed, latest, now=now)
    try:
        write_cache(data_dir, payload)
    except OSError:
        pass
    return payload


def start_check(data_dir, fetcher=None, runner=None, delay=None):
    """后台 daemon 线程执行检查；立即返回线程句柄，任何异常都静默。"""
    if delay is None:
        delay = STARTUP_DELAY_SECONDS
    stop = threading.Event()

    def run():
        if delay and stop.wait(delay):
            return
        kwargs = {}
        if fetcher is not None:
            kwargs["fetcher"] = fetcher
        if runner is not None:
            kwargs["runner"] = runner
        try:
            check(data_dir, **kwargs)
        except Exception:
            pass

    thread = threading.Thread(target=run, daemon=True,
                              name="cli-version-check")
    thread._cli_version_stop = stop
    thread.start()
    return thread


def stop_check(thread):
    event = getattr(thread, "_cli_version_stop", None) if thread else None
    if event is not None:
        event.set()


def update_available(platform, data_dir):
    """只读缓存里的检查结果；无缓存或无该平台条目时返回 False。"""
    if platform not in PLATFORMS:
        return False
    cached = read_cache(data_dir)
    entry = cached.get(platform) if isinstance(cached, dict) else None
    return bool(isinstance(entry, dict) and entry.get("update_available"))


def cached_version(platform, data_dir):
    cached = read_cache(data_dir)
    entry = cached.get(platform) if isinstance(cached, dict) else None
    return entry.get("version") if isinstance(entry, dict) else None


def current(data_dir, installed=None):
    """返回缓存结果；尚无缓存时返回一份不含 latest 的占位快照。

    请求路径只读缓存，绝不在 HTTP 线程里执行 CLI 或访问网络；本机版本探测
    由启动检查（``start_check``）负责。
    """
    cached = read_cache(data_dir)
    if cached is not None:
        return cached
    if installed is None:
        installed = {platform: None for platform in PLATFORMS}
    return build_payload(installed, {}, now=None)
