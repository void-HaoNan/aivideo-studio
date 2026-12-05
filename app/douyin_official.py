# -*- coding: utf-8 -*-
"""抖音官方 CLI（douyin-open-cli）只读发现通道。

官方 CLI 只提供扫码授权、自有作品列表、作品文本与收藏作品等接口，**没有**
媒体直链或下载能力。因此这里只把它当作“作品发现”通道：拿到作品 ID、标题与
分享 URL 后，媒体获取仍由现有 Edge 抓取管线（``app/pipeline.py``）完成。

未安装或未授权时返回结构化降级信息，不影响用户继续手动粘贴作品链接导入。
所有函数都支持注入 ``runner``，便于离线测试；默认 runner 只调用本机 CLI，
不访问网络，也不会打印令牌或凭据。
"""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time

CLI_NAME = "douyin-open-cli"
DEFAULT_TIMEOUT = 30
CREATE_NO_WINDOW = 0x08000000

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
_VERSION_PATTERN = re.compile(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.]+)?")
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


def _safe_text(value, limit=300):
    """单行化、脱敏并截断 CLI 输出，避免把凭据或超长报文带给前端。"""
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    text = _SECRET_PATTERN.sub(lambda m: m.group(1) + "=***", text)
    return text[:limit]


def cli_path(env=None, which=None):
    """返回 douyin-open-cli 可执行文件路径；找不到时返回空字符串。"""
    env = os.environ if env is None else env
    which = shutil.which if which is None else which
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


def login_begin(runner=None, path=None):
    """启动扫码登录；已登录直接返回，待扫码时返回二维码 data URL 与轮询参数。"""
    envelope = run_cli(["auth", "login", "--begin"], runner=runner, path=path)
    data = _payload_data(envelope)
    status = _status_text(data)
    if status in LOGGED_IN_STATUSES:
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


def login_complete(runner=None, path=None):
    """串行查询一次扫码结果，返回 logged_in/pending/expired/error 四态之一。"""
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


def _version_text(value):
    text = str(value or "").strip()
    match = _VERSION_PATTERN.search(text)
    if match:
        return match.group(0)
    return text.splitlines()[0][:64] if text else None


def _cli_version(exe, runner=None):
    runner = default_runner if runner is None else runner
    try:
        result = runner([exe, "--version"], 10)
    except (subprocess.SubprocessError, OSError, TimeoutError):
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
                if candidate:
                    return _version_text(candidate)
    return _version_text(text)


def status(runner=None, path=None):
    """官方通道状态；未安装不抛错，返回 installed=False 与中文指引。"""
    exe = cli_path() if path is None else path
    if not exe:
        return {"installed": False, "logged_in": False,
                "cli_version": None, "hint": INSTALL_HINT}
    version = _cli_version(exe, runner)
    try:
        envelope = run_cli(["auth", "status"], runner=runner, path=exe)
    except NotInstalledError:
        return {"installed": False, "logged_in": False,
                "cli_version": None, "hint": INSTALL_HINT}
    except AuthRequiredError:
        return {"installed": True, "logged_in": False,
                "cli_version": version, "hint": LOGIN_HINT}
    except OfficialCliError as exc:
        return {"installed": True, "logged_in": False,
                "cli_version": version,
                "hint": "抖音官方 CLI 状态检查失败：%s；%s" % (
                    _safe_text(exc), FALLBACK_HINT)}

    data = envelope.get("data")
    data = data if isinstance(data, dict) else {}
    if not bool(data.get("logged_in")):
        return {"installed": True, "logged_in": False,
                "cli_version": version, "hint": LOGIN_HINT}
    missing = data.get("missing_scopes")
    missing = [str(scope) for scope in missing] if isinstance(missing, list) else []
    missing_required = [scope for scope in missing if scope in REQUIRED_SCOPES]
    if missing_required:
        return {"installed": True, "logged_in": False,
                "cli_version": version,
                "hint": "授权缺少必要权限（%s）。请运行 douyin-open-cli auth login "
                        "重新扫码授权；也可继续手动粘贴作品链接导入。" %
                        "、".join(missing_required)}
    return {"installed": True, "logged_in": True,
            "cli_version": version, "hint": READY_HINT}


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

    title = ""
    for key in ("ItemTitle", "Caption", "Desc"):
        value = base.get(key)
        if isinstance(value, str) and value.strip():
            title = value.strip()
            break

    url = share.get("Url")
    url = url.strip() if isinstance(url, str) else ""
    if not url:
        url = "https://www.douyin.com/video/%s" % item_id

    try:
        create_time = int(base.get("CreateTime") or 0)
    except (TypeError, ValueError):
        create_time = 0
    return {"item_id": item_id, "title": title, "url": url,
            "create_time": create_time}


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
    items = []
    for entry in inner.get("AwemeList") or []:
        if not isinstance(entry, dict):
            continue
        item = _item_from_entry(entry)
        if item:
            items.append(item)
    has_more = bool(inner.get("HasMore"))
    next_max_time = None
    if has_more:
        raw_cursor = inner.get("Cursor")
        if raw_cursor not in (None, ""):
            try:
                next_max_time = int(raw_cursor)
            except (TypeError, ValueError):
                next_max_time = None
    return {"items": items, "has_more": has_more,
            "next_max_time": next_max_time}
