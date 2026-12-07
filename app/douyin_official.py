# -*- coding: utf-8 -*-
"""抖音官方 CLI（douyin-open-cli）只读发现通道。

官方 CLI 只提供扫码授权、自有作品列表、作品文本与收藏作品等接口，**没有**
媒体直链或下载能力。因此这里只把它当作“作品发现”通道：拿到作品 ID、标题与
分享 URL 后，媒体获取仍由现有 Edge 抓取管线（``app/pipeline.py``）完成。

未安装或未授权时返回结构化降级信息，不影响用户继续手动粘贴作品链接导入。
所有函数都支持注入 ``runner``，便于离线测试；默认 runner 只调用本机 CLI，
不访问网络，也不会打印令牌或凭据。

账号会话只包含扫码登录（``login_begin`` / ``login_complete``）与退出登录
（``logout``）；内容侧仍是只读发现，不写任何抖音数据。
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
from concurrent.futures import ThreadPoolExecutor

import cli_install
import cli_versions

CLI_NAME = "douyin-open-cli"
DEFAULT_TIMEOUT = 30
CREATE_NO_WINDOW = 0x08000000

SUPPORTED_MAJOR = cli_versions.SUPPORTED_MAJOR
INCOMPATIBLE_HINT = cli_versions.INCOMPATIBLE_HINT

SOURCES = ("own", "favorites")
REQUIRED_SCOPES = frozenset({
    "user.video.list.info",
    "user.video.engagement.records",
})

LOGGED_IN_STATUSES = frozenset({
    "success", "ok", "logged_in", "loggedin", "authorized", "valid", "done",
})
PENDING_STATUSES = frozenset({
    "pending", "waiting", "scanning", "scanned", "awaiting_scan",
})
EXPIRED_STATUSES = frozenset({"expired", "timeout", "timed_out"})
DEFAULT_RETRY_SECONDS = 2
PROBE_TIMEOUT = 25.0
PROBE_CACHE_TTL_SECONDS = 3600.0
STATUS_CACHE_TTL_SECONDS = 10.0

INSTALL_HINT = (
    "未检测到抖音官方命令行工具 douyin-open-cli。请按官方文档安装（Windows 默认"
    "安装到 %LOCALAPPDATA%\\douyin-open-cli\\bin，可选加入 PATH），安装后重新打开"
    "终端再试；本软件只读调用该工具。也可继续手动粘贴作品链接导入，媒体获取仍由"
    "本机 Edge 抓取管线完成。")
LOGIN_HINT = (
    "抖音官方通道未登录或授权已失效。展开「从抖音账号导入」会自动弹出二维码，"
    "用抖音扫一扫完成登录（需要 scope：user_info、user.video.list.info、"
    "user.video.engagement.records）；也可在终端运行 douyin-open-cli auth login，"
    "或继续手动粘贴作品链接导入。")
FALLBACK_HINT = (
    "无法读取官方账号状态；可继续手动粘贴链接导入，媒体获取仍由本机 Edge "
    "抓取管线完成。")
READY_HINT = (
    "官方通道已就绪：仅用于发现自有作品与收藏；媒体获取仍走本机 Edge 抓取管线。")
CHECKING_HINT = (
    "正在检查或更新抖音官方 CLI，请稍候；检查完成后会自动恢复读取，"
    "也可继续手动粘贴作品链接导入。")

_AUTH_MARKERS = (
    "AUTH_REQUIRED",
    "AUTH_REFRESH_FAILED",
    "AUTH_EXPIRED",
    "UNAUTHORIZED",
    "NOT_LOGGED_IN",
    "未登录",
    "登录已失效",
    "授权已失效",
    "需要重新登录",
    "重新扫码",
)
_SECRET_PATTERN = re.compile(
    r"(?i)\b(access_token|refresh_token|token|secret|authorization|password)"
    r"\s*[:=]\s*[\"']?([^\s\"',}]+)")


class OfficialCliError(Exception):
    """官方通道错误基类；``category`` 供端点映射状态码。"""

    category = "cli_error"


class NotInstalledError(OfficialCliError):
    category = "not_installed"


class AuthRequiredError(OfficialCliError):
    category = "auth_required"


class CliCallError(OfficialCliError):
    category = "cli_error"


class IncompatibleCliError(OfficialCliError):
    category = "incompatible"


# 已探测到的 CLI 版本按可执行路径缓存：数据端点据此做兼容门禁，不再额外调用
# 一次 --version（避免每次请求多起一个进程）。
_KNOWN_VERSIONS = {}


def remember_cli_version(version, path):
    if version and path:
        _KNOWN_VERSIONS[str(path)] = str(version)


def known_cli_version(path=None):
    return _KNOWN_VERSIONS.get(str(path or ""))


# 昵称只来自自有作品条目的 RelatedUserInfo.BaseInfo.Nickname；收藏夹里的昵称
# 是原作者的，不能冒充当前登录账号。按可执行文件路径登记，登出时清除。
_KNOWN_NICKNAMES = {}
_NICKNAME_LOCK = threading.RLock()


def remember_nickname(nickname, path=None):
    text = str(nickname or "").strip()
    key = str(path or "")
    if not text or not key:
        return
    with _NICKNAME_LOCK:
        changed = _KNOWN_NICKNAMES.get(key) != text
        _KNOWN_NICKNAMES[key] = text
    if changed:
        # 昵称刚被作品列表发现时，让下一次 status 立即展示，而不是等 TTL。
        reset_status_cache()


def known_nickname(path=None):
    with _NICKNAME_LOCK:
        return _KNOWN_NICKNAMES.get(str(path or ""))


def forget_nickname(path=None):
    with _NICKNAME_LOCK:
        _KNOWN_NICKNAMES.pop(str(path or ""), None)


# --version 探测：只看文件是否存在不足以判断 CLI 可用。注入 runner 时（测试）
# 每次都真实探测，避免不同假 runner 之间串味；真实 runner 的结果按进程缓存。
_PROBE_CACHE = {}
_PROBE_LOCK = threading.RLock()
_STATUS_CACHE = {}
_STATUS_LOCK = threading.RLock()


def reset_probe_cache():
    with _PROBE_LOCK:
        _PROBE_CACHE.clear()


def reset_status_cache(data_dir=None):
    with _STATUS_LOCK:
        _STATUS_CACHE.clear()
    path = _persistent_status_path(data_dir)
    if path:
        try:
            os.remove(path)
        except OSError:
            pass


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
    """执行 ``<exe> --version`` 判定 CLI 可用性。

    返回 ``{"state": "ready"|"checking"|"missing", "version": ...}``：
    能启动即 ready（版本可能解析不出）；超时、文件被占用等瞬时失败判
    checking，绝不误报未安装；只有文件不存在/无法启动才判 missing。
    """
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
        outcome = {"state": "degraded", "version": None}
    except (OSError, subprocess.SubprocessError):
        outcome = {"state": "degraded", "version": None}
    else:
        _returncode, stdout, stderr = _unpack(result)
        # 能启动就说明已安装；--version 不支持的 CLI 也只是版本未知，
        # 继续走 auth status，不能因为版本旗标失败就判“未安装”。
        outcome = {"state": "ready",
                   "version": _parse_version_output(stdout or stderr)}
    # missing 不缓存：用户可能刚在另一个终端装好，下一次 status 应立即看到。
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


_STATUS_REFRESH_LOCK = threading.Lock()
_STATUS_REFRESH_THREADS = {}


def _persistent_status_path(data_dir):
    if not data_dir:
        return ""
    return os.path.join(os.path.abspath(data_dir), "cache",
                        "douyin-official-status.json")


def _read_persistent_status(data_dir):
    path = _persistent_status_path(data_dir)
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as file:
            payload = json.load(file)
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(payload, dict) or not payload.get("installed") \
            or payload.get("checking"):
        return None
    return payload


def _write_persistent_status(data_dir, payload):
    path = _persistent_status_path(data_dir)
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temp = "%s.%d.tmp" % (path, threading.get_ident())
        with open(temp, "w", encoding="utf-8") as file:
            json.dump(payload, file, ensure_ascii=False)
        os.replace(temp, path)
    except OSError:
        pass


def _refresh_status_async(exe, update_available, data_dir):
    key = os.path.normcase(str(exe or ""))
    if not key:
        return
    with _STATUS_REFRESH_LOCK:
        current = _STATUS_REFRESH_THREADS.get(key)
        if current is not None and current.is_alive():
            return

        def refresh():
            try:
                payload = _status_payload(None, exe, update_available)
                if payload.get("installed") and not payload.get("checking"):
                    cache_key = _status_cache_key(exe, data_dir)
                    _status_cache_put(cache_key, payload)
                    _write_persistent_status(data_dir, payload)
            except Exception:
                pass
            finally:
                with _STATUS_REFRESH_LOCK:
                    _STATUS_REFRESH_THREADS.pop(key, None)

        thread = threading.Thread(target=refresh, daemon=True,
                                  name="douyin-status-refresh")
        _STATUS_REFRESH_THREADS[key] = thread
        thread.start()


def _ensure_compatible(path=None, runner=None):
    exe = cli_path() if path is None else path
    version = known_cli_version(exe) if exe else None
    if not version:
        return
    if runner is not None and not cli_versions.is_compatible(version):
        # 进程内已知越界时用本次调用的 runner 复核一次，避免旧状态卡死新版本；
        # 兼容时零额外调用。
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
    """返回 douyin-open-cli 可执行文件路径；找不到时返回空字符串。

    优先级：``AIVIDEO_DOUYIN_CLI`` 显式覆盖 → 本软件受控副本（一键安装）→
    PATH → 官方默认安装位置。用户自装的副本只在受控副本存在时被让位，绝不改写。
    """
    env = os.environ if env is None else env
    which = shutil.which if which is None else which
    override = (env.get("AIVIDEO_DOUYIN_CLI") or "").strip()
    if override:
        return override
    managed = cli_install.managed_cli_path("douyin", env=env)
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
    candidate = os.path.join(local, CLI_NAME, "bin", CLI_NAME + ".exe")
    return candidate if os.path.isfile(candidate) else ""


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
    """收集信封中的错误字段，用于识别 AUTH_REQUIRED 类错误。"""
    parts = []

    def add(value):
        if isinstance(value, (str, int)) and str(value).strip():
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
    data = payload.get("data")
    if isinstance(data, dict):
        for key in ("err_msg", "message", "error"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _safe_text(value)
    return ""


def _err_no(payload):
    data = payload.get("data")
    return data.get("err_no") if isinstance(data, dict) else None


def _payload_data(envelope):
    data = envelope.get("data") if isinstance(envelope, dict) else None
    return data if isinstance(data, dict) else {}


def _status_text(data):
    for key in ("status", "state", "phase"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().lower()
    return ""


def _retry_seconds(value):
    """扫码轮询间隔：非法值回退 2 秒，且不低于 2 秒避免并发扫接口。"""
    try:
        seconds = int(float(value))
    except (TypeError, ValueError):
        seconds = DEFAULT_RETRY_SECONDS
    return max(DEFAULT_RETRY_SECONDS, seconds)


def _qr_data_url(raw_path):
    path = os.path.expanduser(str(raw_path or "").strip())
    if not path:
        raise CliCallError("抖音官方 CLI 未返回二维码文件路径")
    try:
        with open(path, "rb") as file:
            content = file.read()
    except OSError as exc:
        raise CliCallError("无法读取抖音登录二维码文件：%s（%s）" % (
            _safe_text(path), _safe_text(exc)))
    if not content:
        raise CliCallError("抖音登录二维码文件为空：%s" % _safe_text(path))
    suffix = os.path.splitext(path)[1].lower()
    mime = "image/jpeg" if suffix in (".jpg", ".jpeg") else "image/png"
    return "data:%s;base64,%s" % (
        mime, base64.b64encode(content).decode("ascii"))


def login_begin(runner=None, path=None, data_dir=None):
    """启动扫码登录；已登录直接返回，待扫码时返回二维码 data URL 与轮询参数。

    ``data_dir`` 用于登录成功时一并作废持久化状态快照，否则下次冷启动
    仍会读回旧的未登录快照。
    """
    _ensure_compatible(path, runner)
    envelope = run_cli(["auth", "login", "--begin"], runner=runner, path=path)
    data = _payload_data(envelope)
    status = _status_text(data)
    if status in LOGGED_IN_STATUSES:
        reset_status_cache(data_dir)
        return {"state": "logged_in"}
    if status in PENDING_STATUSES:
        raw_path = data.get("qr_image_path") or data.get("qr_path") or ""
        return {
            "state": "pending",
            "qr_data_url": _qr_data_url(raw_path),
            "qr_image_path": str(raw_path),
            "expires_at": data.get("expires_at"),
            "retry_after_seconds": _retry_seconds(
                data.get("retry_after_seconds")),
        }
    if status in EXPIRED_STATUSES:
        raise CliCallError(
            "抖音登录二维码已过期（%s），请重新获取二维码。" % status)
    detail = _error_message(envelope) or _safe_text(
        data.get("message") or data.get("err_msg"))
    raise CliCallError("抖音官方登录未返回可识别的状态%s" % (
        "：%s" % detail if detail else ""))


def login_complete(runner=None, path=None, data_dir=None):
    """串行查询一次扫码结果，返回 logged_in/pending/expired/error 四态之一。

    ``data_dir`` 用于登录成功时一并作废持久化状态快照，否则下次冷启动
    仍会读回旧的未登录快照。
    """
    _ensure_compatible(path, runner)
    try:
        envelope = run_cli(["auth", "login", "--complete"],
                           runner=runner, path=path)
    except AuthRequiredError as exc:
        return {"state": "error", "detail": _safe_text(exc)}
    data = _payload_data(envelope)
    status = _status_text(data)
    detail = _error_message(envelope) or _safe_text(
        data.get("message") or data.get("err_msg"))
    if status in LOGGED_IN_STATUSES:
        reset_status_cache(data_dir)
        return {"state": "logged_in", "detail": detail or "登录成功"}
    if status in PENDING_STATUSES:
        return {
            "state": "pending",
            "detail": detail or "等待扫码确认",
            "retry_after_seconds": _retry_seconds(
                data.get("retry_after_seconds")),
        }
    if status in EXPIRED_STATUSES:
        return {"state": "expired",
                "detail": detail or "二维码已过期，请重新获取二维码。"}
    return {"state": "error",
            "detail": detail or "无法识别的登录状态：%s" % (status or "空")}


def run_cli(args, timeout=DEFAULT_TIMEOUT, runner=None, path=None):
    """执行官方 CLI 并返回解析后的 JSON 信封。

    非 JSON、``ok=false``、``err_no`` 非 0、超时与非零退出码都归一为结构化
    错误；错误文本会脱敏，不包含令牌或凭据。
    """
    exe = cli_path() if path is None else path
    if not exe:
        raise NotInstalledError(INSTALL_HINT)
    argv = [exe] + [str(item) for item in args]
    runner = default_runner if runner is None else runner
    try:
        result = runner(argv, timeout)
    except FileNotFoundError:
        raise NotInstalledError(INSTALL_HINT)
    except subprocess.TimeoutExpired:
        raise CliCallError("抖音官方 CLI 调用超时（%s 秒）" % timeout)
    except (TimeoutError, OSError, subprocess.SubprocessError) as exc:
        raise CliCallError("抖音官方 CLI 无法执行：%s" % _safe_text(exc))

    returncode, stdout, stderr = _unpack(result)
    text = (stdout or "").strip()
    payload = None
    if text:
        try:
            payload = json.loads(text)
        except ValueError:
            payload = None
    if not isinstance(payload, dict):
        detail = _safe_text(stderr or stdout)
        raise CliCallError(
            "抖音官方 CLI 返回的不是可解析的 JSON" +
            ("：%s" % detail if detail else ""))

    error_text = _collect_error_text(payload)
    failed = payload.get("ok") is False or _err_no(payload) not in (0, None, "0")
    if failed:
        if _is_auth_required(error_text):
            raise AuthRequiredError(LOGIN_HINT)
        message = _error_message(payload) or "未提供错误说明"
        raise CliCallError("抖音官方 CLI 调用失败：%s" % message)
    if returncode not in (0, None):
        detail = _safe_text(stderr) or "未提供错误信息"
        raise CliCallError("抖音官方 CLI 退出码 %s：%s" % (returncode, detail))
    return payload


def _cli_version(exe, runner=None):
    version = cli_versions.detect_version(exe, runner)
    remember_cli_version(version, exe)
    return version


def _account_id(data):
    for key in ("open_id", "openid", "openId", "account_id"):
        value = data.get(key)
        if value not in (None, ""):
            return str(value).strip() or None
    user = data.get("user")
    if isinstance(user, dict):
        for key in ("open_id", "openid", "openId"):
            value = user.get(key)
            if value not in (None, ""):
                return str(value).strip() or None
    return None


def mask_account_id(value, head=8, tail=4):
    """长账号 ID 只保留前 8 位与后 4 位，短 ID 原样返回。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) <= head + tail:
        return text
    return text[:head] + "…" + text[-tail:]


def display_account(account_id, nickname=None):
    """返回可读的授权账号文案；有真实昵称时优先展示，否则回退掩码 OpenID。"""
    nick = str(nickname or "").strip()
    if nick:
        return "已授权账号（昵称：%s）" % nick
    masked = mask_account_id(account_id)
    if not masked:
        return None
    return "已授权账号（OpenID %s）" % masked


def _nickname_from_status(data):
    """auth status 可能带昵称；缺省时由作品条目登记池补位。"""
    if not isinstance(data, dict):
        return None
    nodes = [data]
    for key in ("user", "UserInfo", "RelatedUserInfo"):
        value = data.get(key)
        if isinstance(value, dict):
            nodes.append(value)
            base = value.get("BaseInfo")
            if isinstance(base, dict):
                nodes.append(base)
    for node in nodes:
        for name_key in ("Nickname", "nickname", "NickName", "nick_name",
                         "name"):
            value = node.get(name_key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _not_installed_payload(update_available, checking=False,
                           hint=INSTALL_HINT, version=None):
    return {"installed": False, "checking": checking, "logged_in": False,
            "cli_version": version, "account_id": None,
            "display_account": None, "nickname": None,
            "compatible": cli_versions.is_compatible(version),
            "update_available": update_available, "hint": hint}


def _checking_payload(update_available, installed=False, version=None):
    return {"installed": bool(installed), "checking": True, "logged_in": False,
            "cli_version": version, "account_id": None,
            "display_account": None, "nickname": None,
            "compatible": cli_versions.is_compatible(version),
            "update_available": update_available, "hint": CHECKING_HINT}


def _auth_status(runner, exe):
    """并行线程里读取一次 ``auth status``；错误留给调用方统一降级。

    返回 ``(envelope, error)``，二者必有其一；非 CLI 语义的错误照常抛出，
    避免把代码缺陷静默改写成“未登录”。
    """
    try:
        return run_cli(["auth", "status"], runner=runner, path=exe), None
    except OfficialCliError as exc:
        return None, exc


def _status_payload(runner, exe, update_available):
    if not exe:
        if _install_pending("douyin"):
            return _checking_payload(update_available)
        return _not_installed_payload(update_available)
    # --version 探测与 auth status 互不依赖：并行执行后状态耗时取两者最大值，
    # 而不是相加。probe 判 missing 时 auth 的失败结果直接忽略，语义与串行一致。
    with ThreadPoolExecutor(max_workers=2,
                            thread_name_prefix="douyin-status") as pool:
        probe_future = pool.submit(probe_cli, exe, runner)
        auth_future = pool.submit(_auth_status, runner, exe)
        probe = probe_future.result()
        envelope, auth_error = auth_future.result()
    if probe["state"] == "missing":
        if _install_pending("douyin"):
            return _checking_payload(update_available)
        return _not_installed_payload(update_available)
    version = probe["version"] or known_cli_version(exe)
    compatible = cli_versions.is_compatible(version)
    if probe["state"] == "degraded" and _install_pending("douyin"):
        # 只有真实安装/替换进行时才显示“检查中”；探测超时仅视为版本未知，
        # 不再让界面卡在“正在检查 CLI”。
        return _checking_payload(update_available, installed=True,
                                 version=version)
    if version:
        remember_cli_version(version, exe)
    if auth_error is not None:
        if isinstance(auth_error, NotInstalledError):
            if _install_pending("douyin"):
                return _checking_payload(update_available)
            return _not_installed_payload(update_available)
        if isinstance(auth_error, AuthRequiredError):
            return {"installed": True, "checking": False, "logged_in": False,
                    "cli_version": version, "account_id": None,
                    "display_account": None, "nickname": None,
                    "compatible": compatible,
                    "update_available": update_available, "hint": LOGIN_HINT}
        return {"installed": True, "checking": False, "logged_in": False,
                "cli_version": version, "account_id": None,
                "display_account": None, "nickname": None,
                "compatible": compatible,
                "update_available": update_available,
                "hint": "抖音官方 CLI 状态检查失败：%s；%s" % (
                    _safe_text(auth_error), FALLBACK_HINT)}

    data = envelope.get("data")
    data = data if isinstance(data, dict) else {}
    if not bool(data.get("logged_in")):
        return {"installed": True, "checking": False, "logged_in": False,
                "cli_version": version, "account_id": None,
                "display_account": None, "nickname": None,
                "compatible": compatible,
                "update_available": update_available, "hint": LOGIN_HINT}
    missing = data.get("missing_scopes")
    missing = [str(scope) for scope in missing] if isinstance(missing, list) else []
    missing_required = [scope for scope in missing if scope in REQUIRED_SCOPES]
    if missing_required:
        return {"installed": True, "checking": False, "logged_in": False,
                "cli_version": version, "account_id": None,
                "display_account": None, "nickname": None,
                "compatible": compatible,
                "update_available": update_available,
                "hint": "授权缺少必要权限（%s）。请运行 douyin-open-cli auth login "
                        "重新扫码授权；也可继续手动粘贴作品链接导入。" %
                        "、".join(missing_required)}
    account_id = _account_id(data)
    nickname = _nickname_from_status(data) or known_nickname(exe)
    if nickname:
        remember_nickname(nickname, exe)
    return {"installed": True, "checking": False, "logged_in": True,
            "cli_version": version, "account_id": account_id,
            "display_account": display_account(account_id, nickname),
            "nickname": nickname,
            "compatible": compatible,
            "update_available": update_available, "hint": READY_HINT}


def status(runner=None, path=None, data_dir=None, refresh=False):
    """官方通道状态；未安装不抛错，返回 installed=False 与中文指引。

    同时给出账号标识、CLI 版本、主版本兼容性与缓存里的升级提示。
    ``--version`` 探测与 ``auth status`` 并行执行，耗时取两者最大值。
    真实 runner 的状态检测按 10 秒 TTL 缓存；上次成功结果持久化到数据目录，
    启动时先返回该结果并后台刷新，避免每次都等待官方 CLI 冷启动。
    """
    update_available = cli_versions.update_available("douyin", data_dir)
    exe = cli_path() if path is None else path
    cacheable = runner is None
    key = _status_cache_key(exe, data_dir)
    if cacheable and not refresh:
        cached = _status_cache_get(key)
        if cached is not None:
            cached["from_cache"] = True
            return cached
        persistent = _read_persistent_status(data_dir)
        if persistent is not None:
            _status_cache_put(key, persistent)
            _refresh_status_async(exe, update_available, data_dir)
            return dict(persistent, from_cache=True, stale=True, refreshing=True)
    payload = _status_payload(runner, exe, update_available)
    payload.setdefault("from_cache", False)
    # 检查中/未安装都是瞬时态，不写缓存：安装或外部安装完成后下一次请求立即恢复。
    if cacheable and payload.get("installed") and not payload.get("checking"):
        _status_cache_put(key, payload)
        _write_persistent_status(data_dir, payload)
    return payload


def logout(runner=None, path=None, data_dir=None):
    """退出官方通道登录态；已退出（AUTH_REQUIRED）也按幂等成功处理。"""
    try:
        run_cli(["auth", "logout"], runner=runner, path=path)
    except AuthRequiredError:
        pass
    exe = cli_path() if path is None else path
    forget_nickname(exe)
    reset_status_cache(data_dir)
    return {"ok": True}


def _item_from_entry(entry):
    info = entry.get("ItemInfo")
    info = info if isinstance(info, dict) else entry
    base = info.get("BaseInfo")
    base = base if isinstance(base, dict) else {}
    share = info.get("ShareInfo")
    share = share if isinstance(share, dict) else {}

    item_id = base.get("Id")
    if item_id in (None, ""):
        item_id = base.get("ItemId") or base.get("AwemeId")
    if item_id in (None, ""):
        return None
    item_id = str(item_id).strip()
    if not item_id:
        return None

    # 收藏夹 Items 里图文作品带非空 ``Images``，没有视频媒体；保留下来供前端
    # 标注并打开分享页，而不是当作无效条目丢弃。
    images = info.get("Images")
    if images is None:
        images = entry.get("Images")
    kind = "images" if isinstance(images, (list, dict)) and images else "video"

    title = ""
    title_keys = (("Caption", "Desc", "ItemTitle") if kind == "images"
                  else ("ItemTitle", "Caption", "Desc"))
    for key in title_keys:
        value = base.get(key)
        if isinstance(value, str) and value.strip():
            title = value.strip()
            break

    url = share.get("Url")
    url = url.strip() if isinstance(url, str) else ""
    if not url:
        url = ("https://www.douyin.com/note/%s" if kind == "images"
               else "https://www.douyin.com/video/%s") % item_id

    try:
        create_time = int(base.get("CreateTime") or 0)
    except (TypeError, ValueError):
        create_time = 0
    return {"item_id": item_id, "title": title, "url": url,
            "create_time": create_time, "kind": kind}


def _nickname_from_entry(entry):
    """从作品条目的 RelatedUserInfo/UserInfo 里取昵称；无则返回 None。"""
    if not isinstance(entry, dict):
        return None
    nodes = [entry]
    info = entry.get("ItemInfo")
    if isinstance(info, dict):
        nodes.append(info)
    for node in nodes:
        for key in ("RelatedUserInfo", "UserInfo"):
            value = node.get(key)
            if not isinstance(value, dict):
                continue
            base = value.get("BaseInfo")
            if not isinstance(base, dict):
                base = value
            for name_key in ("Nickname", "NickName", "nickname", "Name"):
                nickname = base.get(name_key)
                if isinstance(nickname, str) and nickname.strip():
                    return nickname.strip()
    return None


def _cursor_value(value):
    if isinstance(value, bool):
        raise ValueError("max_time 必须是非负整数（own 毫秒 / favorites 微秒）")
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError("max_time 必须是非负整数（own 毫秒 / favorites 微秒）")
        value = int(value)
    text = str(value).strip()
    if not re.fullmatch(r"[0-9]+", text):
        raise ValueError("max_time 必须是非负整数（own 毫秒 / favorites 微秒）")
    return int(text)


def list_works(source, count, runner=None, path=None, now_ms=None,
               max_time=None):
    """列出自己的作品或收藏作品，返回 ``{"items", "has_more", "next_max_time"}``。

    只读发现：不下载媒体、不创建任务。时间上界按接口单位显式传入，
    ``video list`` 用毫秒、``user favorites`` 用微秒；``max_time`` 是上一页
    返回的 ``next_max_time`` 原样游标，不再做单位换算。
    """
    if source not in SOURCES:
        raise ValueError("source 只支持 own 或 favorites")
    _ensure_compatible(path, runner)
    try:
        count = int(count)
    except (TypeError, ValueError):
        raise ValueError("count 必须是 1-30 的整数")
    if not 1 <= count <= 30:
        raise ValueError("count 取值范围是 1-30")

    bound_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    if max_time is None:
        cursor = bound_ms * 1000 if source == "favorites" else bound_ms
    else:
        cursor = _cursor_value(max_time)
    if source == "favorites":
        args = ["user", "favorites", "--count", str(count),
                "--max-time", str(cursor)]
    else:
        args = ["video", "list", "--count", str(count),
                "--max-time", str(cursor)]

    envelope = run_cli(args, runner=runner, path=path)
    data = envelope.get("data")
    data = data if isinstance(data, dict) else {}
    err_no = data.get("err_no")
    if err_no not in (0, None, "0"):
        if _is_auth_required(_collect_error_text(envelope)):
            raise AuthRequiredError(LOGIN_HINT)
        message = _safe_text(data.get("err_msg") or data.get("message") or
                             "未提供错误说明")
        raise CliCallError("抖音官方 CLI 返回错误（err_no=%s）：%s" %
                           (err_no, message))

    inner = data.get("data")
    inner = inner if isinstance(inner, dict) else {}
    # ``user favorites`` 的列表字段是 Items；``video list`` 用 AwemeList。
    # 两者都识别，Items 优先，避免真实收藏夹包络永远读成空列表。
    entries = []
    for key in ("Items", "items"):
        value = inner.get(key)
        if isinstance(value, list) and value:
            entries = value
            break
    if not entries:
        entries = inner.get("AwemeList") or []
    items = []
    nickname = None
    exe = cli_path() if path is None else path
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if source == "own" and nickname is None:
            nickname = _nickname_from_entry(entry)
        item = _item_from_entry(entry)
        if item:
            items.append(item)
    if nickname:
        remember_nickname(nickname, exe)
    has_more = bool(inner.get("HasMore"))
    next_max_time = None
    if has_more:
        raw_cursor = inner.get("Cursor")
        if raw_cursor not in (None, ""):
            try:
                next_max_time = int(raw_cursor)
            except (TypeError, ValueError):
                next_max_time = None
    result = {"items": items, "has_more": has_more,
              "next_max_time": next_max_time}
    if nickname:
        result["account_nickname"] = nickname
    return result
