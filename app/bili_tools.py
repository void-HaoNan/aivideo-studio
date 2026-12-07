# -*- coding: utf-8 -*-
"""B站外部 CLI（bili-tools，命令名 ``bit``）只读发现通道。

``bit`` 是社区工具，凭据由它自己保存在 ``%APPDATA%\\bit\\cookies.json``；本模块
只调用本机已安装的 ``bit``，**不读取、不打印凭据文件**，也不提供任何内容写操作
（收藏夹增删、点赞、投币、上传等）。内容侧只做只读发现：当前账号投稿、
收藏夹、观看历史、稍后再看与链接解析；拿到 ``url`` 后媒体仍由现有下载管线
获取。账号会话管理
包含扫码登录（``login_begin`` / ``login_complete``）与退出登录（``logout``）。

``--json`` 是 ``bit`` 的全局旗标，这里自动附加。成功/失败都要求 JSON 信封，
但官方 README 未给出字段表，因此列表与条目字段都按常见键做容错探测：

- 列表：``data.items`` / ``data.list`` / ``data.medias`` / ``data.media_list`` /
  ``data.medialist`` / ``data.videos`` / ``data.archives`` / ``data.folders`` /
  ``data.favorites`` / ``data.favs``，允许再嵌套一层 ``data.data.*``；
- 视频条目：``bvid``/``bv_id``、``title``/``name``、``author``/``owner.name``/
  ``upper.name``、``duration``/``length``（秒或 ``mm:ss``/``hh:mm:ss``）、
  ``cover``/``pic``、``pubdate``/``ctime``；条目可能再包一层
  ``media``/``archive``/``video``/``item`` 对象；
- 分页：``has_more``/``hasMore``/``more``、``next_page``/``nextPage``，或按
  当前页 +1 推断；``fav show`` 使用 ``--page N``（1 起）与
  ``--page-size N``（1-20，默认 20），无分页旗标时按满页推断还有下一页；
  ``user videos`` 使用 ``--page N`` 与 ``--page-size N``（1-50，默认 20），
  分页读取 ``data.page.{count,pn,ps}``（``pn*ps < count`` 表示还有下一页）。

这些是待真实安装后联调校准的**结构假设**，缺失字段一律容忍，不让单条坏数据
拖垮整页。所有函数都支持注入 ``runner``；默认 runner 不访问网络、不起 shell。
"""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

import cli_install
import cli_versions

CLI_NAME = "bit"
DEFAULT_TIMEOUT = 30
DOWNLOAD_TIMEOUT = 600
CREATE_NO_WINDOW = 0x08000000

# bit video download -Q 的画质编号；1080P 及以上依赖登录态，未登录时只能拿到低清。
QUALITY_IDS = {"360p": 16, "480p": 32, "720p": 64, "1080p": 80,
               "1080p60": 116, "4k": 120}
QUALITY_LADDER = ("4k", "1080p60", "1080p", "720p", "480p", "360p")
DEFAULT_QUALITY = "720p"
FALLBACK_QUALITY = "720p"
# 命中这些词说明失败与“该视频没有请求的清晰度”有关，可降级重试；单纯网络/登录
# 错误不重试，交给管线回退 yt-dlp。
_QUALITY_ERROR_MARKERS = ("清晰度", "画质", "quality", "qn", "unsupported",
                          "not support")
_MEDIA_EXTENSIONS = (".mp4", ".mkv", ".webm", ".flv", ".mov", ".m4v", ".ts",
                     ".m4a", ".mp3", ".aac", ".flac", ".wav", ".opus")

SUPPORTED_MAJOR = cli_versions.SUPPORTED_MAJOR
INCOMPATIBLE_HINT = cli_versions.INCOMPATIBLE_HINT

QR_FILENAME = "qrcode.png"
LOGIN_WINDOW_TITLE = "B站登录"
LOGIN_METHOD = "qr"
LOGIN_TIMEOUT_SECONDS = 180
LOGIN_QR_WAIT_SECONDS = 3.0
LOGIN_RETRY_SECONDS = 2
LOGIN_POLL_INTERVAL = 0.05
PROBE_TIMEOUT = 5.0
PROBE_CACHE_TTL_SECONDS = 30.0
STATUS_CACHE_TTL_SECONDS = 10.0

DEFAULT_HISTORY_LIMIT = 30
MIN_HISTORY_LIMIT = 1
MAX_HISTORY_LIMIT = 100

DEFAULT_FAV_PAGE_SIZE = 20
MIN_FAV_PAGE_SIZE = 1
MAX_FAV_PAGE_SIZE = 20

# ``bit user videos`` 的分页上限；与收藏夹的 1-20 不同，作品列表允许到 50。
DEFAULT_OWN_PAGE_SIZE = 20
MIN_OWN_PAGE_SIZE = 1
MAX_OWN_PAGE_SIZE = 50

INSTALL_HINT = (
    "未检测到 B站命令行工具 bit（bili-tools）。请在终端运行 "
    "winget install QwerProg.bili-tools 安装，或按 "
    "https://github.com/qwerprog/bili-tools 的说明自行安装；安装后重新打开"
    "终端再试。本软件只读调用该工具，不随包分发。也可继续手动粘贴 B站视频"
    "链接导入，媒体获取仍由本机下载管线完成。")
LOGIN_HINT = (
    "B站通道未登录或凭据已失效。请在终端运行 bit auth login 由你本人完成登录；"
    "凭据由 bit 自行保存在 %APPDATA%\\bit\\cookies.json，本软件不会读取该文件，"
    "也不会代你登录。也可继续手动粘贴视频链接导入。")
FALLBACK_HINT = (
    "无法读取 bit 状态；可继续手动粘贴 B站视频链接导入，媒体获取仍由本机"
    "下载管线完成。")
READY_HINT = (
    "B站通道已就绪：仅用于只读发现收藏夹、观看历史、稍后再看与解析链接；"
    "媒体获取仍走本机下载管线。")
CHECKING_HINT = (
    "正在检查或更新 B站 CLI（bit），请稍候；检查完成后会自动恢复读取，"
    "也可继续手动粘贴视频链接导入。")

_AUTH_MARKERS = (
    "AUTH_REQUIRED",
    "AUTH_REFRESH_FAILED",
    "AUTH_EXPIRED",
    "UNAUTHORIZED",
    "NOT_LOGGED_IN",
    "LOGIN_REQUIRED",
    "COOKIE_EXPIRED",
    "未登录",
    "登录已失效",
    "登录状态已失效",
    "授权已失效",
    "需要重新登录",
    "重新登录",
    "cookies 已过期",
)
_STATUS_FAILURES = frozenset({"error", "failed", "failure", "fail"})
_LOGGED_IN_KEYS = ("logged_in", "loggedIn", "is_login", "isLogin",
                   "authenticated", "authorized")
_LIST_KEYS = ("items", "list", "medias", "media_list", "medialist",
              "mediaList", "videos", "archives", "favorites", "favs",
              "folders")
_CONTAINER_KEYS = ("data", "result", "results", "response", "payload")
_SINGLE_KEYS = ("video", "archive", "media", "item")

_BVID_PATTERN = re.compile(r"BV[0-9A-Za-z]{8,12}")
_SECRET_PATTERN = re.compile(
    r"(?i)\b(access_token|refresh_token|access_key|token|secret|"
    r"authorization|password|cookie|sessdata|bili_jct|buvid3|dedeuserid)"
    r"\s*[:=]\s*[\"']?([^\s\"',}&]+)")
_DURATION_PART = re.compile(r"[0-9]+(?:\.[0-9]+)?")


class BiliCliError(Exception):
    """B站通道错误基类；``category`` 供端点映射状态码。"""

    category = "cli_error"


class NotInstalledError(BiliCliError):
    category = "not_installed"


class AuthRequiredError(BiliCliError):
    category = "auth_required"


class CliCallError(BiliCliError):
    category = "cli_error"


class IncompatibleCliError(BiliCliError):
    category = "incompatible"


_KNOWN_VERSIONS = {}


def remember_cli_version(version, path):
    if version and path:
        _KNOWN_VERSIONS[str(path)] = str(version)


def known_cli_version(path=None):
    return _KNOWN_VERSIONS.get(str(path or ""))


# --version 探测与状态缓存：只看文件存在不足以判断 bit 可用。注入 runner 时
#（测试）每次都真实探测；真实 runner 的结果按进程缓存，避免每次展开面板都
# 多起一个进程。安装/替换文件的瞬时失败判“检查中”，不误报未安装。
_PROBE_CACHE = {}
_PROBE_LOCK = threading.RLock()
_STATUS_CACHE = {}
_STATUS_LOCK = threading.RLock()


def reset_probe_cache():
    with _PROBE_LOCK:
        _PROBE_CACHE.clear()


def reset_status_cache():
    with _STATUS_LOCK:
        _STATUS_CACHE.clear()


def _parse_version_output(text):
    text = str(text or "").strip()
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
                parts = cli_versions.parse_version(candidate)
                if parts is not None:
                    return cli_versions.format_version(parts)
            return None
    parts = cli_versions.parse_version(text)
    return cli_versions.format_version(parts) if parts is not None else None


def probe_cli(path, runner=None, timeout=PROBE_TIMEOUT, force=False):
    """执行 ``<exe> --version`` 判定 bit 可用性（ready/checking/missing）。"""
    exe = str(path or "").strip()
    if not exe:
        return {"state": "missing", "version": None}
    cacheable = runner is None
    moment = time.monotonic()
    key = os.path.normcase(exe)
    if cacheable and not force:
        with _PROBE_LOCK:
            entry = _PROBE_CACHE.get(key)
            if entry is not None and entry[0] > moment:
                return dict(entry[1])
    runner = default_runner if runner is None else runner
    try:
        result = runner([exe, "--version"], timeout)
    except FileNotFoundError:
        outcome = {"state": "missing", "version": None}
    except (subprocess.TimeoutExpired, TimeoutError):
        outcome = {"state": "checking", "version": None}
    except (OSError, subprocess.SubprocessError):
        outcome = {"state": "checking", "version": None}
    else:
        _returncode, stdout, stderr = _unpack(result)
        outcome = {"state": "ready",
                   "version": _parse_version_output(stdout or stderr)}
    if cacheable and outcome["state"] != "missing":
        with _PROBE_LOCK:
            _PROBE_CACHE[key] = (
                moment + PROBE_CACHE_TTL_SECONDS, dict(outcome))
    return outcome


def _install_pending(platform):
    try:
        if cli_install.install_in_progress(platform):
            return True
        state = (cli_install.progress(platform) or {}).get("state")
    except Exception:
        return False
    return state in ("downloading", "installing")


def _status_cache_key(exe, data_dir):
    root = os.path.abspath(data_dir) if data_dir else ""
    return (str(exe or ""), root)


def _status_cache_get(key, now=None):
    moment = time.monotonic() if now is None else now
    with _STATUS_LOCK:
        entry = _STATUS_CACHE.get(key)
        if entry is None or entry[0] <= moment:
            _STATUS_CACHE.pop(key, None)
            return None
        return dict(entry[1])


def _status_cache_put(key, payload, now=None):
    moment = time.monotonic() if now is None else now
    with _STATUS_LOCK:
        _STATUS_CACHE[key] = (
            moment + STATUS_CACHE_TTL_SECONDS, dict(payload))


def _ensure_compatible(path=None, runner=None):
    exe = cli_path() if path is None else path
    version = known_cli_version(exe) if exe else None
    if not version:
        return
    if runner is not None and not cli_versions.is_compatible(version):
        fresh = _cli_version(exe, runner)
        if fresh is not None:
            version = fresh
    if version and not cli_versions.is_compatible(version):
        raise IncompatibleCliError(INCOMPATIBLE_HINT)


def _safe_text(value, limit=300):
    """单行化、脱敏并截断 CLI 输出，避免把凭据或超长报文带给前端。"""
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    text = _SECRET_PATTERN.sub(lambda m: m.group(1) + "=***", text)
    return text[:limit]


def cli_path(env=None, which=None):
    """返回 bit 可执行文件路径；找不到时返回空字符串。

    查找顺序：``AIVIDEO_BIT_CLI`` 显式覆盖 → 本软件受控副本（一键安装）→
    PATH → winget Links → ``~/.cargo/bin``。用户自装的副本只在受控副本存在时
    被让位，绝不改写。
    """
    env = os.environ if env is None else env
    which = shutil.which if which is None else which

    override = (env.get("AIVIDEO_BIT_CLI") or "").strip()
    if override:
        return override

    managed = cli_install.managed_cli_path("bili", env=env)
    if managed:
        return managed

    for name in (CLI_NAME, CLI_NAME + ".exe"):
        found = which(name)
        if found:
            return found

    local = (env.get("LOCALAPPDATA") or "").strip()
    if not local:
        home = (env.get("USERPROFILE") or "").strip() or os.path.expanduser("~")
        local = os.path.join(home, "AppData", "Local")
    candidate = os.path.join(local, "Microsoft", "WinGet", "Links",
                             CLI_NAME + ".exe")
    if os.path.isfile(candidate):
        return candidate

    home = (env.get("USERPROFILE") or "").strip() or os.path.expanduser("~")
    for name in (CLI_NAME + ".exe", CLI_NAME):
        candidate = os.path.join(home, ".cargo", "bin", name)
        if os.path.isfile(candidate):
            return candidate
    return ""


def qr_path(env=None):
    """bit 登录二维码路径；默认 ``%APPDATA%\\bit\\qrcode.png``。

    结构假设：bit 的 ``auth login`` 交互菜单会把二维码 PNG 写到该位置。
    可用 ``AIVIDEO_BIT_QR`` 覆盖，便于绿色版与测试隔离。
    """
    env = os.environ if env is None else env
    override = (env.get("AIVIDEO_BIT_QR") or "").strip()
    if override:
        return os.path.expanduser(override)
    base = (env.get("APPDATA") or "").strip()
    if not base:
        home = (env.get("USERPROFILE") or "").strip() or os.path.expanduser("~")
        base = os.path.join(home, "AppData", "Roaming")
    return os.path.join(base, "bit", QR_FILENAME)


def default_runner(argv, timeout=DEFAULT_TIMEOUT):
    """真实 subprocess runner；返回与假 runner 相同的 dict 契约。"""
    kwargs = dict(capture_output=True, text=True, encoding="utf-8",
                  errors="replace", timeout=timeout)
    if sys.platform == "win32":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    proc = subprocess.run(list(argv), **kwargs)
    return {
        "returncode": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
    }


def _unpack(result):
    if isinstance(result, dict):
        return (result.get("returncode"), result.get("stdout") or "",
                result.get("stderr") or "")
    if hasattr(result, "returncode"):
        return (result.returncode, result.stdout or "", result.stderr or "")
    return (result[0], result[1] or "", result[2] or "")


def _collect_error_text(payload):
    """收集信封中的错误字段，用于识别登录失效类错误。"""
    parts = []

    def add(value):
        if isinstance(value, (str, int, float)) and str(value).strip():
            parts.append(str(value))

    error = payload.get("error")
    if isinstance(error, dict):
        for key in ("code", "type", "message", "detail", "details", "reason"):
            value = error.get(key)
            if isinstance(value, dict):
                for sub in value.values():
                    add(sub)
            else:
                add(value)
    else:
        add(error)
    for key in ("message", "detail", "status"):
        add(payload.get(key))
    data = payload.get("data")
    if isinstance(data, dict):
        for key in ("err_no", "err_msg", "message", "error", "detail"):
            add(data.get(key))
    return " ".join(parts)


def _is_auth_required(text):
    upper = text.upper()
    return any(marker.upper() in upper for marker in _AUTH_MARKERS)


def _error_message(payload):
    error = payload.get("error")
    if isinstance(error, dict):
        for key in ("message", "detail", "details", "code"):
            value = error.get(key)
            if isinstance(value, str) and value.strip():
                return _safe_text(value)
    elif isinstance(error, str) and error.strip():
        return _safe_text(error)
    for key in ("message", "detail"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return _safe_text(value)
    data = payload.get("data")
    if isinstance(data, dict):
        for key in ("err_msg", "message", "error"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _safe_text(value)
    return ""


def _failure_text(payload):
    """返回失败说明；``None`` 表示信封视为成功。"""
    status = payload.get("status")
    status_text = status.strip().lower() if isinstance(status, str) else ""
    failed = (payload.get("ok") is False
              or payload.get("success") is False
              or status_text in _STATUS_FAILURES)
    error = payload.get("error")
    if not failed and error not in (None, "", {}, []):
        failed = True
    if not failed:
        return None
    return _collect_error_text(payload) or status_text


def run_cli(args, timeout=DEFAULT_TIMEOUT, runner=None, path=None):
    """执行 bit 并返回解析后的 JSON 信封。

    ``--json`` 自动附加；非 JSON、``ok=false``/``success=false``、错误字段、
    超时与非零退出码都归一为结构化错误。错误文本会脱敏，且从不读取
    ``cookies.json``。
    """
    exe = cli_path() if path is None else path
    if not exe:
        raise NotInstalledError(INSTALL_HINT)
    items = [str(item) for item in args]
    if "--json" not in items:
        items.append("--json")
    argv = [exe] + items
    runner = default_runner if runner is None else runner
    try:
        result = runner(argv, timeout)
    except FileNotFoundError:
        raise NotInstalledError(INSTALL_HINT)
    except subprocess.TimeoutExpired:
        raise CliCallError("B站 CLI 调用超时（%s 秒）" % timeout)
    except (TimeoutError, OSError, subprocess.SubprocessError) as exc:
        raise CliCallError("B站 CLI 无法执行：%s" % _safe_text(exc))

    returncode, stdout, stderr = _unpack(result)
    text = (stdout or "").strip()
    payload = None
    if text:
        try:
            payload = json.loads(text)
        except ValueError:
            payload = None
    if isinstance(payload, list):
        # bit history/later 等命令直接返回顶层 JSON 数组，没有 data 信封。
        payload = {"ok": True, "data": {"items": payload}}
    if not isinstance(payload, dict):
        detail = _safe_text(stderr or stdout)
        raise CliCallError(
            "B站 CLI 返回的不是可解析的 JSON" +
            ("：%s" % detail if detail else ""))

    failure = _failure_text(payload)
    if failure is not None:
        if _is_auth_required(failure):
            raise AuthRequiredError(LOGIN_HINT)
        message = _error_message(payload) or "未提供错误说明"
        raise CliCallError("B站 CLI 调用失败：%s" % message)
    if returncode not in (0, None):
        detail = _safe_text(stderr) or "未提供错误信息"
        raise CliCallError("B站 CLI 退出码 %s：%s" % (returncode, detail))
    return payload


def _payload_data(envelope):
    if isinstance(envelope, dict):
        data = envelope.get("data")
        if isinstance(data, dict):
            return data
        # bit auth status 直接在顶层给 is_login/mid/level 等字段，没有 data 信封。
        if any(key in envelope for key in ("is_login", "uid", "mid", "user", "level")):
            return envelope
        # bit user videos 等命令顶层直接给 list/page 等业务字段，同样没有 data 信封；
        # 只要不像错误信封，就按业务载荷处理，不能丢成空对象。
        if "error" not in envelope and envelope.get("ok") is not False:
            return envelope
    return {}


def _entry_list(node, depth=0):
    """在信封里探测列表；找不到时返回 ``None``。"""
    if depth > 5:
        return None
    if isinstance(node, list):
        return [entry for entry in node if isinstance(entry, dict)]
    if not isinstance(node, dict):
        return None
    for key in _LIST_KEYS:
        value = node.get(key)
        if isinstance(value, list):
            return [entry for entry in value if isinstance(entry, dict)]
    for key in _CONTAINER_KEYS:
        if key in node:
            found = _entry_list(node[key], depth + 1)
            if found is not None:
                return found
    for key, value in node.items():
        if key in _LIST_KEYS or key in _CONTAINER_KEYS:
            continue
        if isinstance(value, (dict, list)):
            found = _entry_list(value, depth + 1)
            if found is not None:
                return found
    return None


def _entries(envelope):
    found = _entry_list(envelope)
    return found or []


def _single_entry(envelope):
    entries = _entry_list(envelope)
    if entries:
        return entries[0]
    queue = [envelope]
    seen = 0
    while queue and seen < 16:
        node = queue.pop(0)
        seen += 1
        if not isinstance(node, dict):
            continue
        for key in _SINGLE_KEYS:
            value = node.get(key)
            if isinstance(value, dict):
                return value
        for key in ("bvid", "bv_id", "bv"):
            value = node.get(key)
            if isinstance(value, str) and value.strip():
                return node
        for key in _CONTAINER_KEYS:
            value = node.get(key)
            if isinstance(value, dict):
                queue.append(value)
    return None


def _first_text(entry, *keys):
    for key in keys:
        value = entry.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()
    return ""


def _bvid_from_text(text):
    if not text:
        return ""
    match = _BVID_PATTERN.search(str(text))
    return match.group(0) if match else ""


def _author(entry):
    for key in ("author", "author_name", "up_name", "uname", "upper_name",
                "owner_name"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for key in ("owner", "upper", "author", "user"):
        value = entry.get(key)
        if isinstance(value, dict):
            for name_key in ("name", "uname", "nickname"):
                name = value.get(name_key)
                if isinstance(name, str) and name.strip():
                    return name.strip()
    return ""


def _duration(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if value >= 0 else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    parts = text.split(":")
    if 2 <= len(parts) <= 3 and all(_DURATION_PART.fullmatch(part.strip())
                                    for part in parts):
        seconds = 0
        for part in parts:
            seconds = seconds * 60 + int(float(part.strip()))
        return seconds
    return None


def _int_or_none(value):
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _video_item(entry):
    """尽力把一条记录归一为视频发现字段；缺失字段留空而不是报错。"""
    for key in _SINGLE_KEYS:
        nested = entry.get(key)
        if isinstance(nested, dict):
            merged = dict(nested)
            for outer_key, outer_value in entry.items():
                merged.setdefault(outer_key, outer_value)
            entry = merged
            break
    bvid = _first_text(entry, "bvid", "bv_id", "bv", "bvid_str")
    if not bvid:
        hist = entry.get("history")
        if isinstance(hist, dict):
            bvid = _first_text(hist, "bvid", "bv_id", "bv")
    url = _first_text(entry, "url", "link", "share_url", "short_link",
                      "short_url")
    if not url:
        url = _first_text(entry, "uri", "jump_url")
    if not bvid:
        bvid = _bvid_from_text(url) or _bvid_from_text(
            _first_text(entry, "uri", "jump_url"))
    if not url or not url.lower().startswith(("http://", "https://")):
        # bilibili:// 等非网页形式统一换成可点击的原始链接。
        url = "https://www.bilibili.com/video/%s" % bvid if bvid else url
    duration = _duration(entry.get("duration"))
    if duration is None:
        duration = _duration(entry.get("length"))
    cover = _first_text(entry, "cover", "pic", "cover_url", "pic_url")
    pubdate = _int_or_none(entry.get("pubdate"))
    if pubdate is None:
        pubdate = _int_or_none(entry.get("ctime"))
    if pubdate is None:
        pubdate = _int_or_none(entry.get("pub_time"))
    if pubdate is None:
        pubdate = _int_or_none(entry.get("view_at"))
    if pubdate is None:
        pubdate = _int_or_none(entry.get("created"))
    return {
        "bvid": bvid,
        "title": _first_text(entry, "title", "name", "archive_title"),
        "url": url,
        "author": _author(entry),
        "duration": duration,
        "cover": cover or None,
        "pubdate": pubdate,
    }


def _folder_item(entry):
    media_id = _first_text(entry, "media_id", "mediaId", "id", "fid")
    if not media_id:
        return None
    count = _int_or_none(entry.get("count"))
    if count is None:
        count = _int_or_none(entry.get("media_count"))
    return {
        "media_id": media_id,
        "title": _first_text(entry, "title", "name"),
        "count": count,
    }


def _pagination_nodes(envelope):
    nodes = [envelope]
    for key in _CONTAINER_KEYS:
        value = envelope.get(key) if isinstance(envelope, dict) else None
        if isinstance(value, dict):
            nodes.append(value)
    return nodes


def _has_more(envelope, items, page_size=None):
    nodes = _pagination_nodes(envelope)
    for node in nodes:
        for key in ("has_more", "hasMore", "more"):
            value = node.get(key)
            if isinstance(value, bool):
                return value
    for node in nodes:
        for key in ("total", "total_count", "totalCount"):
            total = _int_or_none(node.get(key))
            if total is not None:
                return len(items) < total
    if page_size is not None and page_size > 0:
        return len(items) >= page_size
    return False


def _next_page(envelope, page, has_more):
    if not has_more:
        return None
    for node in _pagination_nodes(envelope):
        for key in ("next_page", "nextPage"):
            value = _int_or_none(node.get(key))
            if value is not None and value > 0:
                return value
    if page is not None:
        return page + 1
    return None


def _positive_int(value, message, minimum=1, maximum=None):
    if isinstance(value, bool):
        raise ValueError(message)
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError(message)
        value = int(value)
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError(message)
    if number < minimum or (maximum is not None and number > maximum):
        raise ValueError(message)
    return number


def _cli_version(exe, runner=None):
    version = cli_versions.detect_version(exe, runner)
    remember_cli_version(version, exe)
    return version


def _logged_in(data):
    for key in _LOGGED_IN_KEYS:
        if key in data:
            return bool(data.get(key))
    for key in ("uid", "mid", "user_id"):
        value = data.get(key)
        if value not in (None, "", 0, "0"):
            return True
    user = data.get("user")
    if isinstance(user, dict):
        for key in ("mid", "uid", "user_id"):
            value = user.get(key)
            if value not in (None, "", 0, "0"):
                return True
    return False


def _uid(data):
    candidates = [data.get("uid"), data.get("mid"), data.get("user_id")]
    user = data.get("user")
    if isinstance(user, dict):
        candidates.extend([user.get("mid"), user.get("uid"),
                           user.get("user_id")])
    for value in candidates:
        if value not in (None, ""):
            return str(value).strip() or None
    return None


def _not_installed_payload(update_available, checking=False,
                           hint=INSTALL_HINT, version=None):
    return {"installed": False, "checking": checking, "logged_in": False,
            "cli_version": version, "uid": None, "account_id": None,
            "compatible": cli_versions.is_compatible(version),
            "update_available": update_available, "hint": hint}


def _checking_payload(update_available, installed=False, version=None):
    return {"installed": bool(installed), "checking": True, "logged_in": False,
            "cli_version": version, "uid": None, "account_id": None,
            "compatible": cli_versions.is_compatible(version),
            "update_available": update_available, "hint": CHECKING_HINT}


def _status_payload(runner, exe, update_available):
    if not exe:
        if _install_pending("bili"):
            return _checking_payload(update_available)
        return _not_installed_payload(update_available)
    probe = probe_cli(exe, runner)
    if probe["state"] == "missing":
        if _install_pending("bili"):
            return _checking_payload(update_available)
        return _not_installed_payload(update_available)
    version = probe["version"] or known_cli_version(exe)
    compatible = cli_versions.is_compatible(version)
    if probe["state"] == "checking":
        return _checking_payload(update_available, installed=True,
                                 version=version)
    if version:
        remember_cli_version(version, exe)
    try:
        envelope = run_cli(["auth", "status"], runner=runner, path=exe)
    except NotInstalledError:
        if _install_pending("bili"):
            return _checking_payload(update_available)
        return _not_installed_payload(update_available)
    except AuthRequiredError:
        return {"installed": True, "checking": False, "logged_in": False,
                "cli_version": version, "uid": None, "account_id": None,
                "compatible": compatible,
                "update_available": update_available, "hint": LOGIN_HINT}
    except BiliCliError as exc:
        return {"installed": True, "checking": False, "logged_in": False,
                "cli_version": version, "uid": None, "account_id": None,
                "compatible": compatible,
                "update_available": update_available,
                "hint": "B站 CLI 状态检查失败：%s；%s" % (
                    _safe_text(exc), FALLBACK_HINT)}

    data = _payload_data(envelope)
    if not _logged_in(data):
        return {"installed": True, "checking": False, "logged_in": False,
                "cli_version": version, "uid": None, "account_id": None,
                "compatible": compatible,
                "update_available": update_available, "hint": LOGIN_HINT}
    uid = _uid(data)
    return {"installed": True, "checking": False, "logged_in": True,
            "cli_version": version, "uid": uid, "account_id": uid,
            "compatible": compatible,
            "update_available": update_available, "hint": READY_HINT}


def status(runner=None, path=None, data_dir=None):
    """B站通道状态；未安装不抛错，返回 installed=False 与中文指引。

    同时给出账号标识、CLI 版本、主版本兼容性与缓存里的升级提示。真实 runner
    的状态检测按 10 秒 TTL 缓存；注入 runner 时不缓存。CLI 正在安装/替换的
    瞬间返回 ``checking=True``，不误报未安装。
    """
    update_available = cli_versions.update_available("bili", data_dir)
    exe = cli_path() if path is None else path
    cacheable = runner is None
    key = _status_cache_key(exe, data_dir)
    if cacheable:
        cached = _status_cache_get(key)
        if cached is not None:
            cached["from_cache"] = True
            return cached
    payload = _status_payload(runner, exe, update_available)
    payload.setdefault("from_cache", False)
    if cacheable and payload.get("installed") and not payload.get("checking"):
        _status_cache_put(key, payload)
    return payload


# ------------------------------------------------------------------ 扫码登录会话
# bit 明确拒绝 ``--method qr --json``（“JSON/自动确认模式下不支持二维码扫码
# 登录”）。定案：后台隐藏启动 ``bit auth login --method qr``（不弹终端窗口），
# 后端只轮询 ``bit auth status --json`` 的 is_login 判定登录；
# ``%APPDATA%\bit\qrcode.png`` 出现时读成 data URL，由界面模态框展示二维码。
# 登录子进程的输出直接丢弃（DEVNULL）：后端不消费它，挂 PIPE 又不读会在
# 管道缓冲区写满后把 bit 阻塞住，扫码登录永远等不到结果。
# 会话以截止时间、``auth status`` 与结束子进程的 stopper 管理，
# 登出/过期/成功都会清理。
_STATE_LOCK = threading.RLock()
_COMPLETE_LOCK = threading.Lock()
_LOGIN_SESSION = None


class _LoginSession(object):
    __slots__ = ("process", "started_at", "deadline", "qr_path", "qr_stamp",
                 "stopper")

    def __init__(self, process, started_at, deadline, qr_path, qr_stamp,
                 stopper=None):
        self.process = process
        self.started_at = started_at
        self.deadline = deadline
        self.qr_path = qr_path
        self.qr_stamp = qr_stamp
        self.stopper = stopper


def default_spawner(argv):
    """后台隐藏启动 bit 登录：不弹终端窗口，二维码由本软件界面展示。

    stdout/stderr 用 DEVNULL 而不是 PIPE：后端不消费登录输出，挂 PIPE
    又不读会在缓冲区写满后阻塞 bit，让扫码登录挂死。
    """
    kwargs = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                  stdin=subprocess.DEVNULL)
    if sys.platform == "win32":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    return subprocess.Popen([str(item) for item in argv], **kwargs)


def default_stopper():
    """结束后台登录进程；句柄在会话里登记，已退出则跳过。"""
    with _STATE_LOCK:
        session = _LOGIN_SESSION
        process = getattr(session, "process", None) if session else None
    if process is None:
        return
    try:
        if process.poll() is None:
            process.terminate()
    except Exception:
        pass


def _iso_utc(epoch):
    return datetime.fromtimestamp(float(epoch), timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def _qr_snapshot(path):
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def _qr_changed(path, baseline):
    current = _qr_snapshot(path)
    return current is not None and current != baseline


def _qr_data_url(path):
    try:
        with open(path, "rb") as file:
            content = file.read()
    except OSError as exc:
        raise CliCallError("无法读取 B站登录二维码文件：%s（%s）" % (
            _safe_text(path), _safe_text(exc)))
    if not content:
        raise CliCallError("B站登录二维码文件为空：%s" % _safe_text(path))
    suffix = os.path.splitext(path)[1].lower()
    mime = "image/jpeg" if suffix in (".jpg", ".jpeg") else "image/png"
    return "data:%s;base64,%s" % (
        mime, base64.b64encode(content).decode("ascii"))


def _proc_alive(process):
    if process is None:
        return False
    try:
        return process.poll() is None
    except (OSError, ValueError):
        return False


def _terminate_process(process):
    """尽力结束登录子进程；任何异常都吞掉，绝不影响 HTTP 响应。"""
    if process is None:
        return
    try:
        if _proc_alive(process):
            try:
                process.terminate()
            except (OSError, ValueError):
                pass
            try:
                process.wait(timeout=1)
            except Exception:
                try:
                    process.kill()
                except (OSError, ValueError):
                    pass
                try:
                    process.wait(timeout=1)
                except Exception:
                    pass
    finally:
        stdin = getattr(process, "stdin", None)
        if stdin is not None:
            try:
                stdin.close()
            except (OSError, ValueError):
                pass


def _cleanup_session():
    global _LOGIN_SESSION
    session, _LOGIN_SESSION = _LOGIN_SESSION, None
    if session is None:
        return
    try:
        if session.stopper is not None:
            session.stopper()
    except Exception:
        pass
    _terminate_process(session.process)


def reset_login_state():
    """仅测试与同进程重复登录时使用：关闭窗口并清空当前登录会话。"""
    with _STATE_LOCK:
        _cleanup_session()


def _auth_status(runner, exe):
    """返回 auth status 数据；未登录/鉴权失败返回 None，未安装继续上抛。"""
    try:
        envelope = run_cli(["auth", "status"], runner=runner, path=exe)
    except NotInstalledError:
        raise
    except AuthRequiredError:
        return None
    except BiliCliError:
        return None
    return _payload_data(envelope)


def _pending_payload(session):
    """待扫码快照；PNG 可读时附 data URL，由界面模态框展示二维码。"""
    payload = {
        "state": "pending",
        "qr_data_url": None,
        "qr_image_path": session.qr_path,
        "expires_at": _iso_utc(session.deadline),
        "retry_after_seconds": LOGIN_RETRY_SECONDS,
        "detail": "等待扫码确认（二维码见弹窗预览）",
    }
    if _qr_changed(session.qr_path, session.qr_stamp):
        try:
            payload["qr_data_url"] = _qr_data_url(session.qr_path)
        except CliCallError:
            payload["qr_data_url"] = None
    if payload["qr_data_url"] is None:
        payload["detail"] = ("等待扫码确认（二维码预览尚未生成，请稍候；"
                             "长时间未出现请重新获取二维码）")
    return payload


def login_begin(runner=None, path=None, qr_file=None, spawner=None,
                now=None, qr_wait_seconds=None, stopper=None):
    """启动 bit 扫码登录，返回 ``logged_in`` 或 ``pending``。

    后台隐藏跑 ``bit auth login --method qr``，不弹终端窗口；二维码由
    ``%APPDATA%\\bit\\qrcode.png`` 读成 data URL 供界面模态框展示。会话登记
    子进程句柄、截止时间与清理器，登录状态以 ``auth status`` 轮询为准。
    """
    global _LOGIN_SESSION
    _ensure_compatible(path, runner)
    exe = cli_path() if path is None else path
    if not exe:
        raise NotInstalledError(INSTALL_HINT)
    now = time.time() if now is None else float(now)
    qr_file = qr_file or qr_path()
    spawner = default_spawner if spawner is None else spawner
    stopper = default_stopper if stopper is None else stopper
    wait_seconds = (LOGIN_QR_WAIT_SECONDS if qr_wait_seconds is None
                    else max(0.0, float(qr_wait_seconds)))

    data = _auth_status(runner, exe)
    if data is not None and _logged_in(data):
        with _STATE_LOCK:
            _cleanup_session()
        reset_status_cache()
        return {"state": "logged_in"}

    with _STATE_LOCK:
        session = _LOGIN_SESSION
        if session is not None and now < session.deadline:
            return _pending_payload(session)
        if session is not None:
            _cleanup_session()

        baseline = _qr_snapshot(qr_file)
        try:
            process = spawner([exe, "auth", "login", "--method", LOGIN_METHOD])
        except FileNotFoundError:
            raise NotInstalledError(INSTALL_HINT)
        except (OSError, subprocess.SubprocessError) as exc:
            raise CliCallError("无法启动 B站登录窗口：%s" % _safe_text(exc))
        session = _LoginSession(process, time.time(),
                                time.time() + LOGIN_TIMEOUT_SECONDS,
                                qr_file, baseline, stopper)
        _LOGIN_SESSION = session

    # 子进程先启动、二维码 PNG 可能稍后才写；等一小段（默认 3 秒），出现就
    # 读成 data URL，没出现也按 pending 返回，由界面提示稍候或重新获取。
    end = time.monotonic() + wait_seconds
    while time.monotonic() < end:
        if _qr_changed(qr_file, baseline):
            break
        time.sleep(LOGIN_POLL_INTERVAL)
    with _STATE_LOCK:
        if _LOGIN_SESSION is not session:
            raise CliCallError("登录会话已取消，请重新获取二维码。")
    return _pending_payload(session)


def login_complete(runner=None, path=None, qr_file=None, now=None):
    """查询一次扫码结果，返回 logged_in/pending/expired/error 四态之一。

    串行锁保证同一时刻只有一个查询；状态以 ``bit auth status --json`` 的
    ``is_login`` 为准，会话超时则清理登录子进程并返回 expired。
    """
    _ensure_compatible(path, runner)
    exe = cli_path() if path is None else path
    if not exe:
        raise NotInstalledError(INSTALL_HINT)
    now = time.time() if now is None else float(now)

    with _COMPLETE_LOCK:
        try:
            envelope = run_cli(["auth", "status"], runner=runner, path=exe)
        except NotInstalledError:
            raise
        except AuthRequiredError:
            data = None
        except BiliCliError as exc:
            return {"state": "error",
                    "detail": "B站登录状态查询失败：%s" % _safe_text(exc)}
        else:
            data = _payload_data(envelope)

        if data is not None and _logged_in(data):
            with _STATE_LOCK:
                _cleanup_session()
            reset_status_cache()
            return {"state": "logged_in", "detail": "登录成功"}

        with _STATE_LOCK:
            session = _LOGIN_SESSION
            if session is None:
                return {"state": "expired",
                        "detail": "登录会话不存在或已结束，请重新获取二维码。"}
            if now >= session.deadline:
                _cleanup_session()
                return {"state": "expired",
                        "detail": "二维码已过期，请重新获取二维码。"}
            return _pending_payload(session)


def logout(runner=None, path=None):
    """退出 B站登录态；先清理后台登录子进程，再调 bit auth logout。

    结构假设：``bit auth logout`` 需要 ``-y`` 免交互；bit 未安装时无法读取
    帮助确认，安装后需校准。已退出（AUTH_REQUIRED）按幂等成功处理。
    """
    with _STATE_LOCK:
        _cleanup_session()
    try:
        run_cli(["auth", "logout", "-y"], runner=runner, path=path)
    except AuthRequiredError:
        pass
    reset_status_cache()
    return {"ok": True}


def folders(runner=None, path=None):
    """收藏夹列表；返回 ``{"items": [{"media_id", "title", "count"}]}``。"""
    _ensure_compatible(path, runner)
    envelope = run_cli(["fav", "list"], runner=runner, path=path)
    items = []
    for entry in _entries(envelope):
        item = _folder_item(entry)
        if item is not None:
            items.append(item)
    return {"items": items}


def fav_contents(media_id, page=1, page_size=DEFAULT_FAV_PAGE_SIZE,
                 runner=None, path=None):
    """收藏夹内容；``page`` 从 1 起，``page_size`` 范围 1-20。

    未显式传 ``page_size`` 时也补上 ``--page-size 20``，与 bit 的默认页宽
    对齐；响应没有分页旗标时按满页推断 ``has_more``。
    """
    media_id = "" if media_id is None else str(media_id).strip()
    if not media_id:
        raise ValueError("media_id 不能为空")
    page = _positive_int(page, "page 必须是 ≥1 的整数")
    page_size = _positive_int(
        page_size,
        "page_size 必须是 %d-%d 的整数" % (MIN_FAV_PAGE_SIZE,
                                           MAX_FAV_PAGE_SIZE),
        minimum=MIN_FAV_PAGE_SIZE, maximum=MAX_FAV_PAGE_SIZE)
    _ensure_compatible(path, runner)
    args = ["fav", "show", media_id]
    if page > 1:
        args.extend(["--page", str(page)])
    args.extend(["--page-size", str(page_size)])
    envelope = run_cli(args, runner=runner, path=path)
    items = []
    for entry in _entries(envelope):
        item = _video_item(entry)
        if item["bvid"] or item["url"] or item["title"]:
            items.append(item)
    has_more = _has_more(envelope, items, page_size)
    return {
        "media_id": media_id,
        "page": page,
        "items": items,
        "has_more": has_more,
        "next_page": _next_page(envelope, page, has_more),
    }


def _own_video_entries(envelope):
    """``bit user videos`` 的 ``data.list.vlist`` 专用提取。

    真实返回的 ``data.list`` 里同时有 ``slist``/``tlist``/``vlist``；通用
    探测会先命中 ``slist``，所以这里必须显式取 ``vlist``。
    """
    data = _payload_data(envelope)
    list_node = data.get("list")
    if isinstance(list_node, dict) and "vlist" in list_node:
        vlist = list_node.get("vlist")
        if isinstance(vlist, list):
            return [entry for entry in vlist if isinstance(entry, dict)]
        return []
    if isinstance(list_node, list):
        return [entry for entry in list_node if isinstance(entry, dict)]
    for key in ("vlist", "items", "videos", "archives"):
        value = data.get(key)
        if isinstance(value, list):
            return [entry for entry in value if isinstance(entry, dict)]
    return _entries(envelope)


def _own_pagination(envelope, items, page, page_size):
    """读取 ``data.page.{count,pn,ps}``，缺失时退回满页推断。"""
    data = _payload_data(envelope)
    node = data.get("page")
    node = node if isinstance(node, dict) else {}
    total = _int_or_none(node.get("count"))
    current = _int_or_none(node.get("pn"))
    width = _int_or_none(node.get("ps"))
    current = current if current is not None and current > 0 else page
    width = width if width is not None and width > 0 else page_size
    if total is not None:
        has_more = current * width < total
    else:
        has_more = _has_more(envelope, items, width)
    next_page = page + 1 if has_more else None
    return page, width, has_more, next_page, total


def own_videos(uid=None, page=1, page_size=DEFAULT_OWN_PAGE_SIZE,
               runner=None, path=None):
    """当前登录账号的投稿作品；``uid`` 为空时用登录账号。

    命令形如 ``bit user videos [UID] --page N --page-size N``；``page`` 从 1
    起，``page_size`` 范围 1-50。返回 ``items/has_more/next_page/total``，
    其中分页直接读取 ``data.page.{count,pn,ps}``（``pn*ps < count`` 即还有
    下一页），缺失时按满页推断。
    """
    if isinstance(uid, bool):
        raise ValueError("uid 必须是数字或字符串")
    uid = "" if uid is None else str(uid).strip()
    page = _positive_int(page, "page 必须是 ≥1 的整数")
    page_size = _positive_int(
        page_size,
        "page_size 必须是 %d-%d 的整数" % (MIN_OWN_PAGE_SIZE,
                                           MAX_OWN_PAGE_SIZE),
        minimum=MIN_OWN_PAGE_SIZE, maximum=MAX_OWN_PAGE_SIZE)
    _ensure_compatible(path, runner)
    args = ["user", "videos"]
    if uid:
        args.append(uid)
    args.extend(["--page", str(page), "--page-size", str(page_size)])
    envelope = run_cli(args, runner=runner, path=path)
    items = []
    for entry in _own_video_entries(envelope):
        item = _video_item(entry)
        if item["bvid"] or item["url"] or item["title"]:
            items.append(item)
    current, width, has_more, next_page, total = _own_pagination(
        envelope, items, page, page_size)
    return {
        "page": current,
        "page_size": width,
        "items": items,
        "has_more": has_more,
        "next_page": next_page,
        "total": total,
    }


def history(limit=DEFAULT_HISTORY_LIMIT, runner=None, path=None):
    """观看历史（archive 分类）；``limit`` 范围 1-100，默认 30。"""
    message = "limit 必须是 %d-%d 的整数" % (MIN_HISTORY_LIMIT,
                                              MAX_HISTORY_LIMIT)
    limit = _positive_int(limit, message, minimum=MIN_HISTORY_LIMIT,
                          maximum=MAX_HISTORY_LIMIT)
    _ensure_compatible(path, runner)
    envelope = run_cli(["history", "list", "--limit", str(limit),
                        "-c", "archive"], runner=runner, path=path)
    items = []
    for entry in _entries(envelope):
        item = _video_item(entry)
        if item["bvid"] or item["url"] or item["title"]:
            items.append(item)
    has_more = _has_more(envelope, items)
    return {"items": items, "limit": limit, "has_more": has_more,
            "next_page": _next_page(envelope, None, has_more)}


def later(runner=None, path=None):
    """稍后再看列表；返回 ``{"items": [...]}``。"""
    _ensure_compatible(path, runner)
    envelope = run_cli(["later", "list"], runner=runner, path=path)
    items = []
    for entry in _entries(envelope):
        item = _video_item(entry)
        if item["bvid"] or item["url"] or item["title"]:
            items.append(item)
    return {"items": items}


def resolve(text, runner=None, path=None):
    """解析 URL/BV/b23.tv 短链，返回 ``{"item": {...}}``。"""
    text = "" if text is None else str(text).strip()
    if not text:
        raise ValueError("text 不能为空")
    _ensure_compatible(path, runner)
    envelope = run_cli(["resolve", text], runner=runner, path=path)
    entry = _single_entry(envelope)
    item = _video_item(entry) if entry is not None else None
    if item is None or not (item["bvid"] or item["url"] or item["title"]):
        raise CliCallError("B站 CLI 未返回可识别的视频信息，无法解析：%s" %
                           _safe_text(text))
    return {"item": item}


# ------------------------------------------------------------------ 登录态下载
def _download_output_dir(template):
    """输出模板所在目录；模板可能带 ``%(ext)s`` 之类的占位符。"""
    return os.path.dirname(os.path.abspath(str(template)))


def _download_output_prefix(template):
    base = os.path.basename(str(template))
    return base.split("%")[0].rstrip(".")


def _payload_path(envelope):
    """从下载结果信封里探测成品路径（字段名按常见写法容错）。"""
    data = _payload_data(envelope)
    nodes = [data]
    for key in ("result", "output", "video", "media", "file"):
        node = data.get(key)
        if isinstance(node, dict):
            nodes.append(node)
    for node in nodes:
        for key in ("path", "file", "filepath", "file_path", "output",
                    "output_path", "video_path", "saved_path", "filename"):
            value = node.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _latest_output_file(template):
    """按模板前缀在输出目录里找最新的媒体文件。"""
    directory = _download_output_dir(template)
    prefix = _download_output_prefix(template).lower()
    try:
        names = os.listdir(directory)
    except OSError:
        return ""
    candidates = []
    for name in names:
        lower = name.lower()
        if prefix and not lower.startswith(prefix):
            continue
        if not lower.endswith(_MEDIA_EXTENSIONS):
            continue
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            continue
        try:
            mtime = os.stat(path).st_mtime_ns
        except OSError:
            continue
        candidates.append((mtime, path))
    if not candidates:
        return ""
    return max(candidates)[1]


def _resolve_output(envelope, template):
    """确定 bit 落盘的成品；信封没给路径时按输出目录扫描。"""
    candidate = _payload_path(envelope)
    if candidate:
        if not os.path.isabs(candidate):
            candidate = os.path.join(_download_output_dir(template), candidate)
        if os.path.isfile(candidate):
            return candidate
    found = _latest_output_file(template)
    if found:
        return found
    raise CliCallError("B站下载完成但未找到媒体文件：%s" %
                       _safe_text(template))


def _is_quality_error(message):
    text = str(message or "").lower()
    return any(marker.lower() in text for marker in _QUALITY_ERROR_MARKERS)


def _spawner_runner(spawner):
    """把 Popen 风格的启动器包装成 run_cli 需要的 runner。"""

    def runner(argv, timeout=DEFAULT_TIMEOUT):
        process = spawner(argv)
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
                process.communicate()
            except Exception:
                pass
            raise
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", "replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", "replace")
        return {"returncode": getattr(process, "returncode", None),
                "stdout": stdout or "", "stderr": stderr or ""}

    return runner


def download_video(url, quality, output_template, runner=None, spawner=None):
    """用 bit 的登录态下载 B站视频并混流，返回落盘路径与实际画质。

    ``quality`` 取 ``QUALITY_IDS`` 的键（360p/480p/720p/1080p/1080p60/4k）。
    若 bit 明确回报“该清晰度不支持”，按 ``QUALITY_LADDER`` 逐级向下回退到
    可用画质并返回 ``fallback="<所选>→<实际>"``；全部失败则抛 ``CliCallError``，
    由管线回退 yt-dlp。``runner`` 与 ``spawner`` 二选一：显式 runner 优先，
    spawner 是 Popen 风格启动器（便于自行承接进度输出）。
    """
    quality = "" if quality is None else str(quality).strip().lower()
    if quality not in QUALITY_IDS:
        raise ValueError("不支持的下载画质：%s（可选 %s）" %
                         (quality, "、".join(QUALITY_IDS)))
    url = "" if url is None else str(url).strip()
    if not url:
        raise ValueError("url 不能为空")
    template = str(output_template)

    if runner is None and spawner is not None:
        runner = _spawner_runner(spawner)

    def attempt(name):
        args = ["video", "download", url, "-Q", str(QUALITY_IDS[name]),
                "-e", "avc", "--json", "-o", template]
        return run_cli(args, timeout=DOWNLOAD_TIMEOUT, runner=runner)

    try:
        envelope = attempt(quality)
    except AuthRequiredError:
        raise
    except CliCallError as exc:
        if not _is_quality_error(str(exc)):
            raise
        # 所选画质不受支持时逐级向下回退到可用画质，而不是只回退 720P。
        last_error = exc
        for fallback in QUALITY_LADDER:
            if QUALITY_IDS[fallback] >= QUALITY_IDS[quality]:
                continue
            try:
                envelope = attempt(fallback)
            except AuthRequiredError:
                raise
            except CliCallError as second:
                last_error = second
                continue
            return {"ok": True, "path": _resolve_output(envelope, template),
                    "quality": fallback,
                    "fallback": "%s→%s" % (quality, fallback)}
        raise CliCallError(
            "B站 %s 下载失败，逐级回退仍失败：%s" %
            (quality, _safe_text(last_error))) from last_error

    return {"ok": True, "path": _resolve_output(envelope, template),
            "quality": quality, "fallback": ""}
