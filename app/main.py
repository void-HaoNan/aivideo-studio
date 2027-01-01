# -*- coding: utf-8 -*-
"""FastAPI 服务：任务接口 + 媒体流 + 单页面板"""
import asyncio
import html
import json
import logging
import mimetypes
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, quote, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel
from starlette.datastructures import Headers
from starlette.middleware.trustedhost import TrustedHostMiddleware

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DEFAULT_BASE = os.path.abspath(BASE)
for _p in (BASE, os.path.dirname(os.path.abspath(__file__))):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import control
import content_assets
import db
import douyin_browser
import douyin_official
import env_check
import events
import exporter
import http_redirect
import model_manager
import entity_links
import transcript_translate
import pipeline
import runtime_paths
import secretbox
import text_sanitize
import uploads
import websearch
import worker
import llm_summary
import metadata
import asr_config
import app_update
import bili_tools
import cli_install
import cli_runtime
import cli_versions
import providers
import vision_understanding
import asr_backends
try:
    asr_backends._configure_cuda_ptx_cache()
except Exception:
    pass

APP_VERSION = "2.1.4"
SERVICE_ID = "video-asr"
# 启动后的版本检查延迟：先让首屏与数据库就绪，再在后台访问两个版本接口。
# 生产环境默认关闭交互式 API 文档；桌面壳/开发环境可显式打开。
ENABLE_DOCS = os.environ.get("AIVIDEO_ENABLE_DOCS") == "1"

# 停机日志单独命名：handler 异常只落日志，绝不能冒泡到请求线程。
_shutdown_log = logging.getLogger("aivideo.shutdown")


def _warm_cli_status(module, data_dir):
    """预热单个平台的 CLI 状态缓存；失败静默，绝不影响启动。"""
    try:
        if module is douyin_official:
            module.status(data_dir=data_dir, refresh=True)
        else:
            module.status(data_dir=data_dir)
    except Exception:
        pass


def _prewarm_cli_status(data_dir=None):
    """启动后每个平台各预热一次状态探测，daemon 线程执行且不阻塞启动。

    两个 CLI 冷启动都要起子进程（实测约 10 秒），先预热可以让用户展开账号
    卡片时直接命中状态缓存；预热失败只影响首屏提示文案。
    """
    root = _data_dir() if data_dir is None else data_dir
    threads = []
    for module, name in ((douyin_official, "douyin"), (bili_tools, "bili")):
        thread = threading.Thread(
            target=_warm_cli_status, args=(module, root), daemon=True,
            name="cli-status-warmup-%s" % name)
        thread.start()
        threads.append(thread)
    return threads


@asynccontextmanager
async def _lifespan(_app):
    """标准 lifespan：保留 ``_startup()`` 供既有测试/脚本直接调用。"""
    _startup()
    # 版本检查、受控 CLI 版本对齐与两平台状态预热都放后台，不阻塞启动；
    # 版本检查在停机时取消，预热线程是 daemon，随进程退出。
    data_dir = _data_dir()
    version_check = cli_versions.start_check(data_dir)
    cli_install.ensure_supported(data_dir)
    _prewarm_cli_status(data_dir)
    try:
        yield
    finally:
        cli_versions.stop_check(version_check)
        bili_tools.reset_login_state()
        worker.shutdown()


app = FastAPI(
    title="视频信息提取台",
    version=APP_VERSION,
    lifespan=_lifespan,
    docs_url="/api/docs" if ENABLE_DOCS else None,
    redoc_url="/api/redoc" if ENABLE_DOCS else None,
    openapi_url="/api/openapi.json" if ENABLE_DOCS else None,
)
WEB = os.path.join(BASE, "web")

# ------------------------------------------------------------------ 安全边界
# 服务只允许本机访问：Host 只认 127.0.0.1 / localhost（TrustedHostMiddleware 忽略端口比较）。
ALLOWED_HOSTS = ("127.0.0.1", "localhost")
LOCAL_HOSTS = set(ALLOWED_HOSTS)

# 本地导入与流媒体白名单：只接受明确视频/音频扩展名（大小写不敏感）。
VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".ts", ".m2ts", ".mts",
    ".wmv", ".m4v", ".3gp", ".mpg", ".mpeg", ".vob", ".rmvb", ".rm",
}
AUDIO_EXTENSIONS = {
    ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".amr",
    ".mka", ".ac3", ".wv",
}
MEDIA_EXTENSIONS = VIDEO_EXTENSIONS | AUDIO_EXTENSIONS
# 流媒体按真实扩展名返回 Content-Type：容器/编码不同，统一 video/mp4 会让
# 浏览器用错解码器（例如 mkv/flac）。
MEDIA_MIME_TYPES = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".mkv": "video/x-matroska",
    ".mov": "video/quicktime", ".avi": "video/x-msvideo", ".webm": "video/webm",
    ".flv": "video/x-flv", ".ts": "video/mp2t", ".m2ts": "video/mp2t",
    ".mts": "video/mp2t", ".wmv": "video/x-ms-wmv", ".3gp": "video/3gpp",
    ".mpg": "video/mpeg", ".mpeg": "video/mpeg", ".vob": "video/dvd",
    ".rmvb": "application/vnd.rn-realmedia-vbr",
    ".rm": "application/vnd.rn-realmedia",
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4",
    ".aac": "audio/aac", ".flac": "audio/flac", ".ogg": "audio/ogg",
    ".opus": "audio/opus", ".wma": "audio/x-ms-wma", ".amr": "audio/amr",
    ".mka": "audio/x-matroska", ".ac3": "audio/ac3", ".wv": "audio/x-wavpack",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
}

# 设置值长度上限（字符串键与密钥）。
MAX_SETTING_STR_LEN = 512

# OpenAI 兼容 /models 发现：固定上限，避免慢接口或超大响应拖垮本机服务。
MODELS_TIMEOUT = 20
MODELS_MAX_BYTES = 2 * 1024 * 1024
MODELS_MAX_COUNT = 500

# 服务重启恢复：辅助模块不会再产出结果，落 cancelled 时给出的可读原因。
_OCR_RESTART_REASON = "服务重启，任务中断，画面文字转写已取消"
_VISION_RESTART_REASON = "服务重启，任务中断，画面语义转写已取消"

# 需要布尔类型的设置键；其余非密钥字符串键在 PUT 时强制为 str。
BOOL_SETTING_KEYS = {
    "web_search", "asr_enabled", "ocr_enabled", "vision_enabled", "diarization_enabled",
    "auto_summarize_enabled", "speaker_auto_name_enabled",
    "ocr_dedup_phash", "ocr_scene_detect",
    "translate_default_on", "subs_default_on",
    "auto_update_enabled",
}
# 合规声明只能由安装向导专用端点写入；通用 PUT /api/settings 必须拒绝，
# 否则等于绕过首次启动的隐私/版权确认。
SETUP_SETTING_KEYS = {"privacy_accepted", "copyright_accepted", "setup_completed"}
# 需要非负整数类型的设置键（上限防止误填天文数字导致预算护栏失效）。
INT_SETTING_KEYS = {"token_budget_per_task"}
INT_SETTING_MAX = 10_000_000
# 需要区间校验的整数设置键及取值上下限（闭区间）。
RANGED_INT_SETTING_KEYS = {"subs_font_size": (12, 28),
                           "subs_font_size_fullscreen": (12, 48),
                           "subs_bg_opacity": (0, 100)}
SEARCH_PROVIDER_KEYS = ("", "deepseek")
DOWNLOAD_QUALITIES = tuple(bili_tools.QUALITY_IDS)

# 插件配对相关设置只能由专用端点维护：通用 PUT 直接改写等于绕过配对与一次性配对码。
EXTENSION_CONTROL_SETTINGS = {"extension_token", "extension_origin", "extension_pair_code"}

# 全局四项开关与 task_preset 的“读→合并→校验→写”必须串行，否则并发部分保存会
# 让预设与开关互相错位，或让密钥清除与其它字段写入混搭成半个请求。
_SETTINGS_LOCK = threading.RLock()

# Origin / Sec-Fetch-Site 防护只作用于会改变状态的方法，GET/SSE 不受影响。
STATE_CHANGING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _is_local_host(hostname) -> bool:
    return (hostname or "").lower() in LOCAL_HOSTS


def _is_local_origin(origin: str) -> bool:
    """Origin 只能是本机 http(s) 来源（含任意端口）。"""
    if not origin:
        return False
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and _is_local_host(parts.hostname)


def _is_media_path(path) -> bool:
    try:
        return os.path.splitext(path)[1].lower() in MEDIA_EXTENSIONS
    except (TypeError, ValueError):
        return False


def _media_type(path) -> str:
    try:
        ext = os.path.splitext(path)[1].lower()
    except (TypeError, ValueError):
        return "application/octet-stream"
    return MEDIA_MIME_TYPES.get(ext, "application/octet-stream")


def _realpath(path):
    try:
        return os.path.realpath(os.path.abspath(path))
    except (OSError, ValueError):
        return None


def _within_dir(path, root) -> bool:
    """path 是否严格位于 root 目录内部（不含 root 自身）。跨盘/异常均返回 False。"""
    pr = _realpath(path)
    rr = _realpath(root)
    if not pr or not rr:
        return False
    try:
        return os.path.commonpath([pr, rr]) == rr and pr != rr
    except ValueError:
        return False


def _is_extension_origin(origin):
    # Edge 的扩展 Origin 是 extension://，Chrome 是 chrome-extension://，两者都要认。
    return bool(re.fullmatch(r"(?:chrome-)?extension://[a-p]{32}", origin or ""))


def _paired_extension(origin, headers):
    if not _is_extension_origin(origin) or origin != db.get_setting("extension_origin", ""):
        return False
    expected = db.get_setting("extension_token", "")
    supplied = headers.get("authorization", "").removeprefix("Bearer ")
    return bool(expected) and db.secret_equal(expected, supplied)


def _cors_headers(origin):
    return {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Headers": "Authorization, Content-Type, X-App-Token",
        "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
        "Access-Control-Max-Age": "600",
        "Vary": "Origin",
    }


def _cors_response(payload, status_code, origin):
    """插件 Origin 的 JSON 响应（含 403）。

    未配对的 403 也必须带回精确 Origin：否则浏览器把响应挡在 CORS 之外，
    插件只能看到网络错误，读不到“插件未配对”这个可执行提示。
    """
    return JSONResponse(payload, status_code=status_code, headers=_cors_headers(origin))


# 访问令牌：启动器/安装器可经环境变量注入；否则首次运行在数据目录持久生成。
# 令牌只用于本机回环边界，不写日志、不出现在错误体里。
APP_TOKEN_ENV = "AIVIDEO_APP_TOKEN"
APP_TOKEN_HEADER = "x-app-token"
APP_TOKEN_COOKIE = "aivideo_app_token"
APP_TOKEN_FILENAME = "app_token"
_TOKEN_FILE_CACHE = {}


def _app_token_path() -> str:
    """令牌文件跟随数据库位置，测试/绿色版切换 DB_PATH 时不会读到旧令牌。"""
    return os.path.join(os.path.dirname(os.path.abspath(db.DB_PATH)),
                        APP_TOKEN_FILENAME)


def _read_persisted_token() -> str:
    path = _app_token_path()
    try:
        stat = os.stat(path)
    except OSError:
        return ""
    cached = _TOKEN_FILE_CACHE.get(path)
    if cached and cached[0] == stat.st_mtime_ns:
        return cached[1]
    try:
        with open(path, encoding="utf-8") as file:
            token = file.read(4096).strip()
    except OSError:
        return ""
    _TOKEN_FILE_CACHE[path] = (stat.st_mtime_ns, token)
    return token


def _write_persisted_token() -> str:
    """原子创建令牌文件（0600）；并发写时以先创建成功的文件为准。"""
    path = _app_token_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    token = secrets.token_urlsafe(32)
    tmp = path + "." + secrets.token_hex(4) + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(token)
            file.flush()
            os.fsync(file.fileno())
        try:
            os.replace(tmp, path)
        except OSError:
            # 竞态输家不能覆盖赢家：已有令牌就复用，没有才报错。
            if _read_persisted_token():
                return _read_persisted_token()
            raise
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    try:
        _TOKEN_FILE_CACHE[path] = (os.stat(path).st_mtime_ns, token)
    except OSError:
        _TOKEN_FILE_CACHE.pop(path, None)
    return token


def _ensure_app_token() -> str:
    """返回进程访问令牌：环境变量优先，其次读取/生成数据目录里的持久令牌。"""
    env_token = (os.environ.get(APP_TOKEN_ENV, "") or "").strip()
    if env_token:
        return env_token
    token = _read_persisted_token()
    if token:
        return token
    return _write_persisted_token()


def _app_token_value() -> str:
    """请求期只读取令牌，不在 GET 路径上生成文件；生成统一放在启动阶段。"""
    env_token = (os.environ.get(APP_TOKEN_ENV, "") or "").strip()
    return env_token or _read_persisted_token()


def _app_token_required(method: str, path: str) -> bool:
    """默认保护全部 /api/*；健康检查、页面配置与静态资源不在 /api 下。

    配对入口必须免令牌：插件首次配对时还没有任何令牌，只能凭一次性配对码。
    """
    if method == "OPTIONS" or path == "/api/extension/pair":
        return False
    return path == "/api" or path.startswith("/api/")


def _cookie_token(headers) -> str:
    """从 Cookie 头取同源页面令牌；畸形 Cookie 一律按未提供处理。"""
    raw = headers.get("cookie", "") or ""
    for part in raw.split(";"):
        name, _, value = part.strip().partition("=")
        if name == APP_TOKEN_COOKIE:
            return value.strip().strip('"')
    return ""


def _paired_bearer(headers) -> bool:
    """已配对插件的 Bearer 本身即可读：GET 不应因缺少 Origin 头被误伤。

    浏览器里非扩展页面无法在不触发预检的情况下携带 Authorization，且预检
    只对登记过的插件 Origin 放行，因此不会给普通本地网页新增读取通道。
    """
    try:
        expected = db.get_setting("extension_token", "")
    except Exception:
        return False
    supplied = (headers.get("authorization", "") or "").removeprefix("Bearer ")
    return bool(expected) and db.secret_equal(expected, supplied)


def _app_token_allows(headers, paired: bool, pair_path: bool,
                      query_token: str = "", method: str = "") -> bool:
    """校验 X-App-Token、SSE 查询参数、同源 Cookie 或已配对插件 Bearer。

    EventSource 无法自定义请求头，因此只对 GET 开放 app_token 查询参数；
    <img>/<video> 也无法带头，同源 /config.js 会下发 HttpOnly+SameSite=Strict
    的 Cookie 供媒体 GET 使用。Cookie 只用于 GET，写请求必须走请求头或已配对
    Bearer，避免本地其他网页借 Cookie 发起写操作。
    """
    token = _app_token_value()
    if not token or pair_path:
        return True
    supplied = headers.get(APP_TOKEN_HEADER, "")
    if supplied and db.secret_equal(token, supplied):
        return True
    if method == "GET":
        if query_token and db.secret_equal(token, query_token):
            return True
        cookie = _cookie_token(headers)
        if cookie and db.secret_equal(token, cookie):
            return True
    return bool(paired) or _paired_bearer(headers)


def _query_token(scope) -> str:
    try:
        values = parse_qs(scope.get("query_string", b"").decode("latin-1")).get("app_token")
    except (AttributeError, UnicodeDecodeError, ValueError):
        return ""
    return values[0] if values else ""


class LocalOriginMiddleware:
    """本机网页与已配对插件共享的写请求边界。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        origin = headers.get("origin", "")
        is_extension = _is_extension_origin(origin)
        path = scope.get("path") or ""
        pair_path = path == "/api/extension/pair"
        paired = _paired_extension(origin, headers) if is_extension else False
        method = scope.get("method", "")
        query_token = _query_token(scope)
        # 插件未配对必须先于令牌校验明确告知：否则插件只看到“缺少 X-App-Token”，
        # 无法得知需要重新配对。预检与配对入口仍走各自分支。
        if method in STATE_CHANGING_METHODS and is_extension \
                and not pair_path and not paired:
            await _cors_response({"detail": "插件未配对"}, 403, origin)(
                scope, receive, send)
            return
        if method != "OPTIONS" and _app_token_required(method, path) \
                and not _app_token_allows(headers, paired, pair_path, query_token,
                                          method=method):
            if is_extension:
                await _cors_response({"detail": "缺少或无效的 X-App-Token"}, 403, origin)(
                    scope, receive, send)
            else:
                await JSONResponse({"detail": "缺少或无效的 X-App-Token"},
                                   status_code=403)(scope, receive, send)
            return
        if method == "OPTIONS" and is_extension:
            # 预检按 CORS 规范不携带 Authorization，因此只校验登记过的插件 Origin；
            # 真正的写请求仍要求已配对 Bearer，预检放行不代表授权。
            registered = bool(origin) and origin == db.get_setting("extension_origin", "")
            if pair_path or paired or registered:
                await JSONResponse({"ok": True}, headers=_cors_headers(origin))(scope, receive, send)
            else:
                await _cors_response({"detail": "插件未配对"}, 403, origin)(scope, receive, send)
            return
        if method in STATE_CHANGING_METHODS and not is_extension:
            if (headers.get("sec-fetch-site") or "").lower() == "cross-site":
                await JSONResponse({"detail": "跨站请求被拒绝"}, status_code=403)(scope, receive, send)
                return
            if origin and not _is_local_origin(origin):
                await JSONResponse({"detail": "跨站请求被拒绝"}, status_code=403)(scope, receive, send)
                return

        async def cors_send(message):
            if message["type"] == "http.response.start" and is_extension and (paired or pair_path):
                message = dict(message)
                message["headers"] = list(message.get("headers", [])) + [
                    (key.lower().encode(), value.encode()) for key, value in _cors_headers(origin).items()]
            await send(message)

        await self.app(scope, receive, cors_send)


class SecurityHeadersMiddleware:
    """统一安全响应头：禁止被第三方页面 iframe 套壳，禁止 MIME 嗅探。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                message = dict(message)
                headers = list(message.get("headers", []))
                headers.extend([
                    (b"x-frame-options", b"DENY"),
                    (b"content-security-policy", (
                        b"default-src 'self'; script-src 'self'; "
                        b"style-src 'self' 'unsafe-inline'; "
                        b"img-src 'self' data: blob:; media-src 'self' blob:; "
                        b"connect-src 'self'; frame-ancestors 'none'")),
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-app-version", APP_VERSION.encode("ascii")),
                ])
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_wrapper)


# 错误体/日志脱敏统一收敛到 text_sanitize：响应出口、落库错误字段与日志共用
# 同一套“已配置密钥”识别，避免同一份密钥在不同出口各写一遍规则而漏掉。
SECRET_ENV_KEYS = text_sanitize.SECRET_ENV_KEYS
_REDACTION_BUFFER_LIMIT = 4 * 1024 * 1024


def _configured_secrets():
    """所有可能出现在错误体里的已配置密钥：设置表 + 环境变量 + config.json。"""
    return text_sanitize.configured_secrets()


def _secret_variants(secrets):
    return text_sanitize.secret_variants(secrets)


def _redact_text(text, extra=()):
    """给直接返回错误字典的端点用：返回字符串，不含任何已配置/本次草稿密钥。"""
    return text_sanitize.redact_text(text, extra)


def _redact_bytes(data, secrets=None):
    return text_sanitize.redact_bytes(data, secrets)


text_sanitize.install_log_redaction()


class SecretRedactionMiddleware:
    """在响应出口擦除已配置密钥；JSON/text 缓冲后改写，SSE 按块擦除。

    只处理 JSON、text/plain 与 text/event-stream，避免缓冲媒体流或静态资源；
    改写后重算 Content-Length，防止响应体与头部不一致。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        # /healthz 是启动探测的热路径，正文固定且无密钥；/config.js 必须原样
        # 把 appToken 交给同源页面。配对码生成与配对响应是“有意交付的一次性凭据”
        # （前者只回给持本机令牌的设置页，后者只回给通过一次性码校验的插件），
        # 通用脱敏会把 token/access_token 字段抹成 ***，导致配对必然失败，故跳过。
        if scope.get("path") in ("/healthz", "/config.js",
                                 "/api/settings/extension-token",
                                 "/api/extension/pair"):
            await self.app(scope, receive, send)
            return
        state = {"mode": "pass", "start": None, "parts": [], "size": 0}

        async def flush_buffered():
            start = dict(state["start"])
            body = b"".join(state["parts"])
            if state["size"] <= _REDACTION_BUFFER_LIMIT:
                body = _redact_bytes(body)
                headers = [(key, value) for key, value in start.get("headers", [])
                           if key.lower() != b"content-length"]
                headers.append((b"content-length", str(len(body)).encode("ascii")))
                start["headers"] = headers
            await send(start)
            await send({"type": "http.response.body", "body": body,
                        "more_body": False})

        async def send_wrapper(message):
            kind = message["type"]
            if kind == "http.response.start":
                ctype = ""
                for key, value in message.get("headers", []):
                    if key.lower() == b"content-type":
                        ctype = value.decode("latin-1").lower()
                        break
                if ctype.startswith("text/event-stream"):
                    state["mode"] = "sse"
                elif ctype.startswith(("application/json", "text/plain")):
                    state["mode"] = "buffer"
                    state["start"] = message
                    state["parts"] = []
                    state["size"] = 0
                    return
                else:
                    state["mode"] = "pass"
                await send(message)
                return
            if kind != "http.response.body":
                await send(message)
                return
            body = message.get("body", b"") or b""
            if state["mode"] == "pass":
                await send(message)
            elif state["mode"] == "sse":
                if body:
                    message = dict(message)
                    message["body"] = _redact_bytes(body)
                await send(message)
            else:
                state["parts"].append(body)
                state["size"] += len(body)
                more = bool(message.get("more_body"))
                if state["size"] > _REDACTION_BUFFER_LIMIT:
                    # 超大响应不整包缓冲：把已收块原样发完后转为透传，避免内存峰值。
                    await send(state["start"])
                    buffered = state["parts"]
                    for index, part in enumerate(buffered):
                        await send({"type": "http.response.body", "body": part,
                                    "more_body": index + 1 < len(buffered) or more})
                    state["parts"] = []
                    state["mode"] = "pass"
                elif not more:
                    await flush_buffered()

        await self.app(scope, receive, send_wrapper)


# 最外层先做 Host 校验，再进入 Origin 防护；GET/SSE 不经过 Origin 检查。
app.add_middleware(LocalOriginMiddleware)
app.add_middleware(SecretRedactionMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)


class CreateReq(BaseModel):
    url: str
    force: bool = False
    asr_enabled: bool | None = None
    ocr_enabled: bool | None = None
    vision_enabled: bool | None = None
    diarization_enabled: bool | None = None


def _global_options():
    """当前全局四项开关；未保存过时回退 DEFAULT_SETTINGS。"""
    return {key: bool(db.get_setting(key)) for key in db.OPTION_KEYS}


def _task_effective_options(video):
    """任务执行时的有效四项：只有 options_customized=1 才读任务局部值。"""
    if not video:
        return _global_options()
    if not video.get("options_customized"):
        return _global_options()
    return {key: bool(video.get(key)) if video.get(key) is not None
            else bool(db.get_setting(key))
            for key in db.OPTION_KEYS}


def _validate_option_combination(values):
    """四项开关的业务约束：至少开一个字幕/画面通道，且说话人分离依赖字幕转写。"""
    if not any(values.get(key) for key in ("asr_enabled", "ocr_enabled", "vision_enabled")):
        raise HTTPException(400, "字幕转写、画面文字转写和画面语义转写不能同时关闭")
    if values.get("diarization_enabled") and not values.get("asr_enabled"):
        raise HTTPException(400, "关闭字幕转写时不能启用说话人分离")


def _option_values(req, base=None):
    """解析并校验四项开关；base 为未显式传字段时的回退值。"""
    base = _global_options() if base is None else base
    values = {}
    for key in db.OPTION_KEYS:
        value = getattr(req, key, None)
        if value is None:
            value = base.get(key)
        if value is None:
            value = db.get_setting(key)
        values[key] = bool(value)
    _validate_option_combination(values)
    return values


def _save_global_options(values):
    """保存全局四项开关，并把 task_preset 同步为匹配的固定预设或 custom。"""
    payload = {key: bool(values[key]) for key in db.OPTION_KEYS}
    with _SETTINGS_LOCK:
        _validate_option_combination(payload)
        payload["task_preset"] = db.preset_for_options(payload)
        db.save_settings(payload)


class SettingsReq(BaseModel):
    values: dict


# ------------------------------------------------------------------ 自动更新调度
AUTO_UPDATE_INTERVAL_SECONDS = 6 * 3600


def _auto_update_due(settings, frozen, active):
    """自动更新触发条件：显式开启 + 安装版（冻结态）+ 当前无活动任务。"""
    return bool(settings.get("auto_update_enabled")) and bool(frozen) and int(active) == 0


def _auto_update_loop():
    """后台周期检查；开启自动更新且空闲时自动下载并静默升级（随后停机）。

    默认关闭（opt-in）；有任务在跑时推迟到空闲，绝不中断用户处理。
    """
    log = logging.getLogger("aivideo.update")
    time.sleep(60)                      # 避开启动高峰再首检
    while not _shutdown_scheduled:
        try:
            settings = db.get_settings()
            if _auto_update_due(settings, runtime_paths.is_frozen(), worker.active_count()):
                info = app_update.check_update(APP_VERSION, force=True)
                if info.get("update_available") and worker.active_count() == 0:
                    log.info("自动更新：发现 v%s，开始下载", info.get("latest"))
                    app_update.start_download(info, base=_data_dir())
                    for _ in range(1800):
                        if app_update.progress()["state"] in ("ready", "error"):
                            break
                        time.sleep(1)
                    if (app_update.progress()["state"] == "ready"
                            and worker.active_count() == 0):
                        app_update.apply_update(base=_data_dir())
                        system_shutdown(ShutdownReq(reason="auto-update"))
                        return
        except Exception:               # noqa: BLE001 - 自动更新失败不影响主服务
            log.warning("自动更新检查失败（已忽略）", exc_info=True)
        for _ in range(AUTO_UPDATE_INTERVAL_SECONDS):
            if _shutdown_scheduled:
                return
            time.sleep(1)


def _startup():
    db.init()
    # 升级刷新：重装/升级不重跑首次向导，用户目录的插件副本会滞留旧版本；
    # 冻结态启动时按随包版本同步。失败只记录，不阻塞启动。
    if getattr(sys, "frozen", False):
        try:
            try:
                from packaging import setup_wizard
            except ImportError:
                import setup_wizard
            outcome = setup_wizard.refresh_extension_copy()
            if outcome.get("refreshed"):
                logging.getLogger("aivideo.extension").info(
                    "浏览器插件副本已同步：%s → %s",
                    outcome.get("from"), outcome.get("to"))
            elif outcome.get("error"):
                logging.getLogger("aivideo.extension").warning(
                    "浏览器插件副本刷新失败（已忽略）：%s", outcome["error"])
        except Exception:
            logging.getLogger("aivideo.extension").warning(
                "浏览器插件副本刷新跳过", exc_info=True)
    # 首次运行/安装后没有环境变量时，生成并持久化本机访问令牌；页面通过
    # 同源 /config.js 读取它，插件则使用自己的配对 Bearer。
    _ensure_app_token()
    # 重启恢复：遗留 running 总结不是本轮在跑，转成可重试终态，避免前端永久计时
    db.recover_running_summaries()
    # 重启恢复：上次进程里正在跑的任务，队列已丢失，标为中断而不是永远"处理中"。
    # 辅助模块不会再有结果落库，仍停在 pending/running 会让前端一直显示“转写中”；
    # 旧库补列留下的 NULL 同样处理（前端会把它回退显示成等待中）。
    # 统一落 cancelled 并写明原因；已完成/失败的历史行不受影响。
    with db.conn() as c:
        c.execute(
            "UPDATE videos SET status='interrupted', stage='服务重启，任务中断', "
            "finished_at=?, error='进程已重启，请点击重试', "
            "ocr_status=CASE WHEN COALESCE(ocr_status,'') IN ('','pending','running') "
            "THEN 'cancelled' ELSE ocr_status END, "
            "ocr_error=CASE WHEN COALESCE(ocr_status,'') IN ('','pending','running') "
            "THEN ? ELSE ocr_error END, "
            "vision_status=CASE WHEN COALESCE(vision_status,'') IN ('','pending','running') "
            "THEN 'cancelled' ELSE vision_status END, "
            "vision_error=CASE WHEN COALESCE(vision_status,'') IN ('','pending','running') "
            "THEN ? ELSE vision_error END "
            "WHERE status IN ('downloading','processing','pending')",
            (db.now(), _OCR_RESTART_REASON, _VISION_RESTART_REASON)
        )
    worker.start()
    threading.Thread(target=_auto_update_loop, name="app-auto-update",
                     daemon=True).start()


@app.get("/healthz")
def healthz():
    """固定服务标识：启动脚本据此区分本服务与占用 8000 端口的其他程序。

    契约测试要求响应体精确等于 {"service": "video-asr", "status": "ok"}；
    版本信息通过 /api/system/info 与 X-App-Version 响应头暴露。
    """
    return {"service": SERVICE_ID, "status": "ok"}


# ------------------------------------------------------------------ 系统运维
def _data_dir():
    """用户可写数据目录；既有测试 patch main.BASE 时仍按 BASE 隔离。"""
    return os.path.abspath(BASE) if os.path.abspath(BASE) != _DEFAULT_BASE else runtime_paths.DATA_DIR


def _work_root():
    return os.path.join(_data_dir(), "work")


def _models_root():
    try:
        cfg = pipeline.load_config()
    except Exception:
        cfg = {}
    try:
        return env_check._models_root(cfg)
    except Exception:
        return runtime_paths.models_dir()


@app.get("/api/system/info")
def system_info():
    """桌面壳首屏需要的版本、运行路径与用量汇总。"""
    return {
        "service": SERVICE_ID,
        "version": APP_VERSION,
        "frozen": runtime_paths.is_frozen(),
        "desktop_shell": bool(runtime_paths.is_frozen()
                              or os.environ.get("AIVIDEO_DESKTOP_SHELL")),
        "paths": runtime_paths.paths(),
        "usage": db.usage_totals(),
    }


def _cli_updates_with_install(payload):
    """给版本缓存补上“受支持版本/受控副本版本/安装中”三个只读字段。

    ``update_available`` 仍表示“本机版本 vs 上游最新版”，语义不变；这里只浅拷贝
    顶层与各平台字典，绝不给缓存文件本身写入扩展字段。
    """
    result = dict(payload) if isinstance(payload, dict) else {}
    for platform in cli_install.PLATFORMS:
        entry = result.get(platform)
        entry = dict(entry) if isinstance(entry, dict) else {}
        entry["supported_version"] = cli_install.PINNED_VERSIONS[platform]
        entry["managed_version"] = cli_install.managed_version(platform)
        entry["install_in_progress"] = cli_install.install_in_progress(platform)
        result[platform] = entry
    return result


@app.get("/api/system/cli-updates")
def system_cli_updates():
    """两个外部 CLI 的本机版本、最新版与兼容/升级提示（只读缓存）。"""
    return _cli_updates_with_install(cli_versions.current(_data_dir()))


# ------------------------------------------------------------------ 应用自更新
def _app_update_status(check=False):
    info = app_update.check_update(APP_VERSION, force=check)
    settings = db.get_settings()
    return {
        "current": APP_VERSION,
        "frozen": runtime_paths.is_frozen(),
        "auto_update_enabled": bool(settings.get("auto_update_enabled", False)),
        "latest": info.get("latest", ""),
        "update_available": bool(info.get("update_available")),
        "asset_name": info.get("asset_name", ""),
        "asset_size": info.get("asset_size", 0),
        "notes_url": info.get("notes_url", ""),
        "published_at": info.get("published_at", ""),
        "error": info.get("error", ""),
        "progress": app_update.progress(),
    }


@app.get("/api/system/app-update")
def system_app_update():
    """应用更新状态：当前/最新版本、是否可更新、下载进度、自动更新开关。"""
    return _app_update_status()


@app.post("/api/system/app-update/check")
def system_app_update_check():
    """强制重新检查更新（绕过缓存）。"""
    return _app_update_status(check=True)


@app.post("/api/system/app-update/download")
def system_app_update_download():
    """开始下载最新安装包；仅安装版（冻结态）且有可用更新时允许。"""
    if not runtime_paths.is_frozen():
        raise HTTPException(400, "源码运行模式不支持安装包自更新，请 git pull 升级")
    info = app_update.check_update(APP_VERSION)
    if not info.get("update_available") or not info.get("asset_url"):
        raise HTTPException(409, "当前没有可用的新版本安装包")
    try:
        app_update.start_download(info, base=_data_dir())
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return _app_update_status()


@app.post("/api/system/app-update/install")
def system_app_update_install():
    """运行已下载的安装器静默升级，随后优雅停机（安装器会重启应用）。"""
    if not runtime_paths.is_frozen():
        raise HTTPException(400, "源码运行模式不支持安装包自更新")
    try:
        app_update.apply_update(base=_data_dir())
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    system_shutdown(ShutdownReq(reason="update"))
    return {"ok": True, "installing": True}


@app.get("/api/system/environment")
def system_environment():
    """完整运行环境体检（GPU/CUDA/FFmpeg/工具/模型），全部离线执行。"""
    try:
        cfg = pipeline.load_config()
    except Exception as exc:
        raise HTTPException(500, f"读取运行配置失败：{str(exc)[:200]}")
    return env_check.check_environment(cfg)


@app.get("/api/system/storage")
def system_storage():
    return env_check.storage_stats(_work_root(), db.DB_PATH, _models_root())


class StorageCleanupReq(BaseModel):
    remove_video: bool = True
    remove_frames: bool = True
    remove_audio: bool = True


@app.post("/api/system/storage/cleanup")
def system_storage_cleanup(req: StorageCleanupReq | None = None):
    """清理已完成任务的原视频/抽帧/音频，文字与总结保留。"""
    req = req or StorageCleanupReq()
    completed = db.list_completed_videos()
    result = env_check.cleanup_completed_media(
        _work_root(), completed,
        remove_video=bool(req.remove_video),
        remove_frames=bool(req.remove_frames),
        remove_audio=bool(req.remove_audio))
    result["ok"] = True
    return result


# ------------------------------------------------------------------ 抖音官方发现通道
# 官方 douyin-open-cli 只有授权/作品列表/作品文本/收藏等接口，没有媒体直链或
# 下载能力；这里只读发现作品，媒体获取仍由 app/pipeline.py 的 Edge 抓取管线完成。
@app.get("/api/douyin/official/status")
def douyin_official_status():
    """官方 CLI 安装与登录状态；未安装/未登录也返回 200 与中文指引。"""
    return douyin_official.status(data_dir=_data_dir())


# 作品发现结果的进程内缓存：同键 (source, count, max_time) 在 TTL 内直接复用，
# 并用逐键锁做单飞，避免两个 tab 并发时重复启动约 11 秒的 CLI 调用。
_DOUYIN_WORKS_TTL_SECONDS = 120.0
_douyin_works_cache = {}
_douyin_works_locks = {}
_douyin_works_guard = threading.Lock()
_douyin_works_generation = 0


def _douyin_works_key(source, count, max_time):
    return (str(source), int(count),
            None if max_time is None else int(max_time))


def _douyin_works_key_lock(key):
    with _douyin_works_guard:
        lock = _douyin_works_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _douyin_works_locks[key] = lock
        return lock


def _douyin_works_cache_clear():
    """登录身份变化后必须清空，避免把上一个账号的作品返回给新账号。"""
    global _douyin_works_generation
    with _douyin_works_guard:
        _douyin_works_generation += 1
        _douyin_works_cache.clear()


def _douyin_works_generation_value():
    with _douyin_works_guard:
        return _douyin_works_generation


def _douyin_works_cache_get(key, now=None):
    moment = time.monotonic() if now is None else now
    with _douyin_works_guard:
        entry = _douyin_works_cache.get(key)
        if entry is None:
            return None
        expires_at, payload = entry
        if expires_at <= moment:
            _douyin_works_cache.pop(key, None)
            return None
        return dict(payload)


def _douyin_works_cache_put(key, payload, now=None, generation=None):
    moment = time.monotonic() if now is None else now
    expires_at = moment + float(_DOUYIN_WORKS_TTL_SECONDS)
    with _douyin_works_guard:
        if (generation is not None and
                generation != _douyin_works_generation):
            return False
        stale = [item for item, (expiry, _) in _douyin_works_cache.items()
                 if expiry <= moment]
        for item in stale:
            _douyin_works_cache.pop(item, None)
        _douyin_works_cache[key] = (expires_at, dict(payload))
        return True


@app.get("/api/douyin/official/works")
def douyin_official_works(source: str = "own", count: str = "10",
                          max_time: str | None = None):
    """列出官方通道可见的自有作品或收藏；只读发现，不创建任务。"""
    if source not in douyin_official.SOURCES:
        raise HTTPException(400, "source 只支持 own 或 favorites")
    try:
        count_value = int(count)
    except (TypeError, ValueError):
        raise HTTPException(400, "count 必须是 1-30 的整数")
    if not 1 <= count_value <= 30:
        raise HTTPException(400, "count 取值范围是 1-30")
    max_time_value = None
    if max_time is not None:
        try:
            max_time_value = int(max_time.strip())
        except (AttributeError, TypeError, ValueError):
            raise HTTPException(
                400, "max_time 必须是非负整数（own 毫秒 / favorites 微秒）")
        if max_time_value < 0:
            raise HTTPException(
                400, "max_time 必须是非负整数（own 毫秒 / favorites 微秒）")
    key = _douyin_works_key(source, count_value, max_time_value)
    generation = _douyin_works_generation_value()
    cached = _douyin_works_cache_get(key)
    if cached is not None:
        cached["from_cache"] = True
        return cached
    with _douyin_works_key_lock(key):
        cached = _douyin_works_cache_get(key)
        if cached is not None:
            cached["from_cache"] = True
            return cached
        try:
            result = douyin_official.list_works(
                source, count_value, max_time=max_time_value)
        except douyin_official.IncompatibleCliError as exc:
            raise HTTPException(503, str(exc))
        except douyin_official.NotInstalledError as exc:
            raise HTTPException(503, str(exc))
        except douyin_official.AuthRequiredError as exc:
            raise HTTPException(503, str(exc))
        except douyin_official.OfficialCliError as exc:
            raise HTTPException(502, str(exc))
        payload = dict(result)
        payload["from_cache"] = False
        _douyin_works_cache_put(key, payload, generation=generation)
        return payload


@app.post("/api/douyin/official/login/begin")
def douyin_official_login_begin():
    """扫码登录第一步：已登录返回 logged_in，待扫码返回二维码 data URL。"""
    try:
        result = douyin_official.login_begin(data_dir=_data_dir())
        if result.get("state") == "logged_in":
            _douyin_works_cache_clear()
            cli_runtime.invalidate("douyin")
        return result
    except douyin_official.IncompatibleCliError as exc:
        raise HTTPException(503, str(exc))
    except douyin_official.NotInstalledError as exc:
        raise HTTPException(503, str(exc))
    except douyin_official.OfficialCliError as exc:
        raise HTTPException(502, str(exc))


# 官方 CLI 的 login --complete 只查一次 pending，串行调用避免并发轮询同一授权。
_douyin_login_lock = threading.Lock()


@app.get("/api/douyin/official/login/complete")
def douyin_official_login_complete():
    """扫码登录状态查询；加锁保证同一时刻只查一次。"""
    try:
        with _douyin_login_lock:
            result = douyin_official.login_complete(data_dir=_data_dir())
        if result.get("state") == "logged_in":
            _douyin_works_cache_clear()
            cli_runtime.invalidate("douyin")
        return result
    except douyin_official.IncompatibleCliError as exc:
        raise HTTPException(503, str(exc))
    except douyin_official.NotInstalledError as exc:
        raise HTTPException(503, str(exc))
    except douyin_official.OfficialCliError as exc:
        raise HTTPException(502, str(exc))


@app.post("/api/douyin/official/logout")
def douyin_official_logout():
    """退出官方 CLI 登录态；调用方需确认后再触发。"""
    try:
        result = douyin_official.logout(data_dir=_data_dir())
        _douyin_works_cache_clear()
        cli_runtime.invalidate("douyin")
        return result
    except douyin_official.NotInstalledError as exc:
        raise HTTPException(503, str(exc))
    except douyin_official.OfficialCliError as exc:
        raise HTTPException(502, str(exc))


# ------------------------------------------------------------------ 抖音下载浏览器
# 下载媒体用的 browser_profile 与官方 CLI 是两套独立会话：CLI 令牌无法转换成
# 网页 Cookie，浏览器需用户本人登录一次并持久化。
@app.get("/api/douyin/browser/status")
def douyin_browser_status():
    """下载浏览器 profile 与登录态；只读 Cookie 的 host/name，不读值。"""
    return douyin_browser.browser_session_state(_data_dir())


@app.post("/api/douyin/browser/login")
def douyin_browser_login():
    """可见窗口打开抖音首页，让用户完成一次性登录；已登录也允许换号。"""
    try:
        return douyin_browser.open_browser_login(_data_dir())
    except douyin_browser.EdgeNotFoundError as exc:
        raise HTTPException(503, str(exc))
    except douyin_browser.BrowserOpenError as exc:
        raise HTTPException(502, str(exc))


# ------------------------------------------------------------------ 受控 CLI 一键安装
# 只安装/更新本软件自己的受控副本（%LOCALAPPDATA%\AIVideoStudio\external-cli），
# 用户经 winget/官方渠道自装的副本绝不被静默改写。
def _reset_cli_caches(platform):
    """安装/登录变化后清空探测、状态与作业缓存，避免读到旧副本或旧账号。"""
    adapter = douyin_official if platform == "douyin" else bili_tools
    try:
        adapter.reset_probe_cache()
        adapter.reset_status_cache()
    except Exception:
        pass
    try:
        cli_runtime.invalidate(platform)
    except Exception:
        pass


def _cli_install_start(platform):
    """一键安装共用入口：进行中 409，安装失败 502，其余返回状态快照。"""
    try:
        result = cli_install.request_install(platform)
    except cli_install.InstallBusyError as exc:
        raise HTTPException(409, str(exc))
    except cli_install.InstallError as exc:
        raise HTTPException(502, str(exc))
    _reset_cli_caches(platform)
    return result


@app.post("/api/douyin/official/install")
def douyin_official_install():
    """一键安装受控 douyin-open-cli 副本（锁定的支持版本）。"""
    return _cli_install_start("douyin")


@app.get("/api/douyin/official/install/progress")
def douyin_official_install_progress():
    """受控 douyin-open-cli 安装进度（只读）。"""
    return cli_install.progress("douyin")


# ------------------------------------------------------------------ B站外部 CLI 发现通道
# 社区工具 bili-tools（命令名 bit）只做只读发现：收藏夹、观看历史、稍后再看与
# 链接解析；没有写操作，也不提供媒体直链，媒体仍由本机下载管线获取。凭据由 bit
# 自己保存在 %APPDATA%\bit\cookies.json，本服务不读取该文件，也不代登录。
def _bili_int_param(value, name, minimum, maximum=None):
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        number = None
    if number is None or number < minimum or (
            maximum is not None and number > maximum):
        if maximum is None:
            raise HTTPException(400, "%s 必须是 ≥%d 的整数" % (name, minimum))
        raise HTTPException(400, "%s 必须是 %d-%d 的整数" % (
            name, minimum, maximum))
    return number


@app.get("/api/bili/status")
def bili_status():
    """bit 安装与登录状态；未安装/未登录也返回 200 与中文指引。"""
    return bili_tools.status(data_dir=_data_dir())


@app.post("/api/bili/login/begin")
def bili_login_begin():
    """启动 bit 扫码登录：已登录返回 logged_in，否则返回二维码 data URL。"""
    try:
        result = bili_tools.login_begin()
        if result.get("state") == "logged_in":
            cli_runtime.invalidate("bili")
        return result
    except bili_tools.IncompatibleCliError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.NotInstalledError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.BiliCliError as exc:
        raise HTTPException(502, str(exc))


@app.get("/api/bili/login/complete")
def bili_login_complete():
    """扫码登录状态查询；适配器内部串行锁保证同一时刻只查一次。"""
    try:
        result = bili_tools.login_complete()
        if result.get("state") == "logged_in":
            cli_runtime.invalidate("bili")
        return result
    except bili_tools.IncompatibleCliError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.NotInstalledError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.BiliCliError as exc:
        raise HTTPException(502, str(exc))


@app.post("/api/bili/logout")
def bili_logout():
    """退出 bit 登录态；调用方需确认后再触发。"""
    try:
        result = bili_tools.logout()
        cli_runtime.invalidate("bili")
        return result
    except bili_tools.NotInstalledError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.BiliCliError as exc:
        raise HTTPException(502, str(exc))


@app.post("/api/bili/install")
def bili_install():
    """一键安装受控 bit 副本（锁定的支持版本）。"""
    return _cli_install_start("bili")


@app.get("/api/bili/install/progress")
def bili_install_progress():
    """受控 bit 安装进度（只读）。"""
    return cli_install.progress("bili")


@app.get("/api/bili/folders")
def bili_folders():
    """收藏夹列表；只读发现，不创建任务。"""
    try:
        return bili_tools.folders()
    except bili_tools.IncompatibleCliError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.NotInstalledError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.AuthRequiredError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.BiliCliError as exc:
        raise HTTPException(502, str(exc))


@app.get("/api/bili/fav")
def bili_fav(media_id: str = "", page: str = "1"):
    """收藏夹内容；page 从 1 起。"""
    media_id = (media_id or "").strip()
    if not media_id:
        raise HTTPException(400, "media_id 不能为空")
    page_value = _bili_int_param(page, "page", 1)
    try:
        return bili_tools.fav_contents(media_id, page=page_value)
    except bili_tools.IncompatibleCliError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.NotInstalledError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.AuthRequiredError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.BiliCliError as exc:
        raise HTTPException(502, str(exc))


@app.get("/api/bili/history")
def bili_history(limit: str = "30"):
    """观看历史（archive 分类）；limit 范围 1-100。"""
    limit_value = _bili_int_param(limit, "limit", 1, 100)
    try:
        return bili_tools.history(limit_value)
    except bili_tools.IncompatibleCliError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.NotInstalledError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.AuthRequiredError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.BiliCliError as exc:
        raise HTTPException(502, str(exc))


@app.get("/api/bili/later")
def bili_later():
    """稍后再看列表；只读发现，不创建任务。"""
    try:
        return bili_tools.later()
    except bili_tools.IncompatibleCliError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.NotInstalledError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.AuthRequiredError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.BiliCliError as exc:
        raise HTTPException(502, str(exc))


@app.get("/api/bili/resolve")
def bili_resolve(text: str = ""):
    """解析 URL/BV/b23.tv 短链为视频条目；只读，不创建任务。"""
    text = (text or "").strip()
    if not text:
        raise HTTPException(400, "text 不能为空")
    try:
        return bili_tools.resolve(text)
    except bili_tools.IncompatibleCliError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.NotInstalledError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.AuthRequiredError as exc:
        raise HTTPException(503, str(exc))
    except bili_tools.BiliCliError as exc:
        raise HTTPException(502, str(exc))


# ------------------------------------------------------------------ 外部 CLI 异步作业
# 每次 CLI 调用都要起子进程并初始化 SDK（实测冷启动约 10 秒）。同步端点会把
# 等待压在前端请求上，因此新增作业端点：POST 立即返回 job_id，GET 轮询状态；
# 同键单飞去重、成功结果按平台缓存，登录/退出时由上面的登录端点失效。
class CliJobReq(BaseModel):
    platform: str
    action: str = "works"
    source: str | None = None
    count: int | None = None
    max_time: int | None = None
    media_id: str | int | None = None
    uid: str | int | None = None
    page: int | str | None = None
    page_size: int | str | None = None


@app.post("/api/cli-jobs", status_code=202)
def cli_job_create(req: CliJobReq):
    """提交只读发现作业；非法参数 400，缓存命中直接返回 done 快照。"""
    try:
        return cli_runtime.submit(
            req.platform, action=req.action, source=req.source,
            count=req.count, max_time=req.max_time,
            media_id=req.media_id, uid=req.uid, page=req.page,
            page_size=req.page_size)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/cli-jobs/{job_id}")
def cli_job_get(job_id: str):
    """作业快照：running/done/error；未知或过期 404。"""
    payload = cli_runtime.snapshot(job_id)
    if payload is None:
        raise HTTPException(404, "作业不存在或已过期")
    return payload


# ------------------------------------------------------------------ 停止服务
SHUTDOWN_DELAY_SECONDS = 0.5            # 先让 HTTP 响应送达，再执行停机
SHUTDOWN_FALLBACK_DELAY_SECONDS = 0.3   # 开发态标记关闭后留给 SSE 的窗口

_shutdown_lock = threading.Lock()
_shutdown_handler = None
_shutdown_scheduled = False


class ShutdownReq(BaseModel):
    reason: str = "api"


def set_shutdown_handler(handler=None):
    """注册进程级停机入口；传 None 清除。

    桌面壳在服务就绪后把 ``DesktopApp.request_shutdown`` 注册进来，让
    ``POST /api/system/shutdown`` 与托盘退出走同一条优雅停机路径。
    """
    global _shutdown_handler
    with _shutdown_lock:
        _shutdown_handler = handler if callable(handler) else None


def _reset_shutdown_state():
    """清除注册与“已调度”标记：仅测试与同进程反复启停时使用。"""
    global _shutdown_handler, _shutdown_scheduled
    with _shutdown_lock:
        _shutdown_handler = None
        _shutdown_scheduled = False


def _run_shutdown_handler(handler, reason):
    try:
        handler(reason)
    except Exception:
        _shutdown_log.exception("停机处理器执行失败（reason=%s），未外抛", reason)


def _run_shutdown_fallback(reason):
    """开发态回退：标记 app_closing 后直接退出。

    该路径不做 worker/子进程清理，仅用于 ``run_server.py`` 这类无桌面壳的
    开发运行；正式桌面壳必须通过 set_shutdown_handler 注册优雅停机入口。
    """
    try:
        events.mark_app_closing(reason)
    except Exception:
        _shutdown_log.exception("标记进程关闭失败（reason=%s）", reason)
    time.sleep(SHUTDOWN_FALLBACK_DELAY_SECONDS)
    os._exit(0)


def _shutdown_worker(handler, reason):
    if callable(handler):
        time.sleep(SHUTDOWN_DELAY_SECONDS)
        _run_shutdown_handler(handler, reason)
        return
    _run_shutdown_fallback(reason)


@app.post("/api/system/shutdown")
def system_shutdown(req: ShutdownReq | None = None):
    """请求停止整个服务：先返回 ``{"ok": true}``，再由守护线程执行停机。

    已注册 handler（桌面壳）走优雅停机；未注册（开发态 run_server）回退为
    标记 app_closing → 0.3 秒 → ``os._exit(0)``，不做 worker/子进程清理。
    重复调用幂等：只有首次请求会调度停机。
    """
    global _shutdown_scheduled
    reason = ((req.reason if req and req.reason else "api") or "").strip() or "api"
    with _shutdown_lock:
        if _shutdown_scheduled:
            return {"ok": True}
        _shutdown_scheduled = True
        handler = _shutdown_handler
    threading.Thread(target=_shutdown_worker, args=(handler, reason),
                     name="app-shutdown", daemon=True).start()
    return {"ok": True}


# ------------------------------------------------------------------ 安装向导
WIZARD_REQUEST_FILENAME = "wizard-request"


class SetupWizardReq(BaseModel):
    privacy_accepted: bool = False
    copyright_accepted: bool = False


def _setup_wizard_state():
    """老装机没有 setup_completed：两项声明都已接受即视为已完成。"""
    settings = db.get_settings()
    privacy = bool(settings.get("privacy_accepted"))
    copyright_ = bool(settings.get("copyright_accepted"))
    return {
        "completed": bool(settings.get("setup_completed")) or (privacy and copyright_),
        "privacy_accepted": privacy,
        "copyright_accepted": copyright_,
    }


SETUP_GATE_MESSAGE = "请先完成隐私与版权确认后再创建任务"


def _require_setup_completed():
    """创建任务前的合规门禁：未完成向导（含老装机两项声明）一律 409。"""
    if not _setup_wizard_state()["completed"]:
        raise HTTPException(409, SETUP_GATE_MESSAGE)


@app.get("/api/system/setup-wizard")
def setup_wizard_state():
    return _setup_wizard_state()


@app.post("/api/system/setup-wizard")
def complete_setup_wizard(req: SetupWizardReq | None = None):
    """首次安装向导完成：三项声明一次事务写入，避免只落半组。"""
    req = req or SetupWizardReq()
    if not (req.privacy_accepted and req.copyright_accepted):
        raise HTTPException(400, "需要同时接受隐私政策与版权合规声明")
    with _SETTINGS_LOCK:
        _save_settings_atomic({"setup_completed": True, "privacy_accepted": True,
                               "copyright_accepted": True})
    return _setup_wizard_state()


@app.post("/api/system/setup-wizard/reopen")
def reopen_setup_wizard():
    """请求桌面壳重新打开向导：写请求文件，由壳进程轮询消费。"""
    target = os.path.join(_data_dir(), WIZARD_REQUEST_FILENAME)
    tmp = target + "." + secrets.token_hex(4) + ".tmp"
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as file:
            json.dump({"requested_at": time.time()}, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp, target)
    except OSError as exc:
        raise HTTPException(500, f"写入向导请求失败：{str(exc)[:200]}")
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return {"ok": True}


# ------------------------------------------------------------------ 说话人模型
_DIARIZATION_LOCK = threading.Lock()
# 协作取消标志：下载线程每个 1 MB 分片检查一次，取消后 .part 由 model_manager 清理。
# 每次开始新下载都会 clear()，避免上一次取消影响下一次。
_DIARIZATION_CANCEL = threading.Event()
_DIARIZATION_PROGRESS = {
    "status": "idle",
    "percent": 0.0,
    "downloaded_bytes": 0,
    "total_bytes": 0,
    "file": "",
    "files": [],
    "error": "",
    # 取消以 status="failed" 收尾，兼容只认 done/failed 的现有前端；
    # cancelled=true 供新客户端区分“用户取消”和“下载失败”。
    "cancelled": False,
    "started_at": "",
    "finished_at": "",
}


def _diarization_progress():
    with _DIARIZATION_LOCK:
        return json.loads(json.dumps(_DIARIZATION_PROGRESS, ensure_ascii=False))


def _diarization_models_payload():
    models_dir = os.path.join(_models_root(), model_manager.DIARIZATION_SUBDIR)
    models = []
    for key, spec in model_manager.DIARIZATION_CATALOG.items():
        path = os.path.join(models_dir, spec.get("filename") or "")
        try:
            actual = os.path.getsize(path) if os.path.isfile(path) else 0
        except OSError:
            actual = 0
        corrupted = False
        installed = actual > 0
        if installed:
            expected_sha = (spec.get("sha256") or "").strip().lower()
            if expected_sha:
                try:
                    if model_manager._sha256_file(path).lower() != expected_sha:
                        corrupted = True
                        installed = False
                except Exception:
                    corrupted = True
                    installed = False
        models.append({
            "key": key,
            "filename": spec.get("filename") or "",
            "source": spec.get("source") or "",
            "license": spec.get("license") or "",
            "license_url": spec.get("license_url") or "",
            "size_bytes": int(spec.get("size_bytes") or 0),
            "actual_bytes": actual,
            "installed": installed,
            "corrupted": corrupted,
            "path": path,
        })
    return {
        "models": models,
        "dir": models_dir,
        "ready": bool(models) and all(item["installed"] for item in models),
        "corrupted": any(item["corrupted"] for item in models),
        "specs": list(env_check.DIARIZATION_MODEL_SPECS),
    }


@app.get("/api/models/diarization")
def list_diarization_models():
    payload = _diarization_models_payload()
    payload["progress"] = _diarization_progress()
    return payload


class DiarizationDownloadReq(BaseModel):
    consent_accepted: bool = False


def _run_diarization_download(models_dir):
    def on_progress(payload):
        if not isinstance(payload, dict):
            return
        with _DIARIZATION_LOCK:
            _DIARIZATION_PROGRESS["file"] = str(payload.get("file") or "")
            for key in ("downloaded_bytes", "total_bytes"):
                value = payload.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    _DIARIZATION_PROGRESS[key] = int(value)
            percent = payload.get("percent")
            if isinstance(percent, (int, float)) and not isinstance(percent, bool):
                _DIARIZATION_PROGRESS["percent"] = round(float(percent), 1)

    try:
        results = model_manager.download_diarization_models(
            models_dir, on_progress=on_progress,
            should_stop=_DIARIZATION_CANCEL.is_set, consent_accepted=True)
    except model_manager.DownloadCancelled:
        with _DIARIZATION_LOCK:
            _DIARIZATION_PROGRESS.update(status="failed", error="已取消下载",
                                         cancelled=True, finished_at=db.now())
        return
    except Exception as exc:  # noqa: BLE001 - 下载失败写入进度供前端展示
        with _DIARIZATION_LOCK:
            _DIARIZATION_PROGRESS.update(
                status="failed",
                error=_redact_text(f"{type(exc).__name__}: {str(exc)[:300]}"),
                finished_at=db.now())
        return
    with _DIARIZATION_LOCK:
        _DIARIZATION_PROGRESS.update(
            status="done", percent=100.0, files=results or [], error="",
            finished_at=db.now())


@app.post("/api/models/diarization/download")
def download_diarization_models(req: DiarizationDownloadReq):
    if not req.consent_accepted:
        raise HTTPException(400, "下载前必须阅读并同意模型许可证")
    with _DIARIZATION_LOCK:
        if _DIARIZATION_PROGRESS["status"] == "running":
            raise HTTPException(409, "说话人模型正在下载中")
        _DIARIZATION_CANCEL.clear()
        _DIARIZATION_PROGRESS.update(
            status="running", percent=0.0, downloaded_bytes=0, total_bytes=0,
            file="", files=[], error="", cancelled=False,
            started_at=db.now(), finished_at="")
    models_dir = _models_root()
    thread = threading.Thread(
        target=_run_diarization_download, args=(models_dir,),
        name="diarization-model-download", daemon=True)
    thread.start()
    return {"ok": True, "started": True, "progress": _diarization_progress()}


@app.get("/api/models/diarization/progress")
def diarization_download_progress():
    return _diarization_progress()


@app.post("/api/models/diarization/cancel")
def cancel_diarization_download():
    """请求取消正在进行的说话人模型下载；下载线程在下一个分片检查时退出。"""
    with _DIARIZATION_LOCK:
        running = _DIARIZATION_PROGRESS["status"] == "running"
        if running:
            _DIARIZATION_CANCEL.set()
    return {"ok": True, "cancelled": running,
            "progress": _diarization_progress()}


# ------------------------------------------------------------ 本地转写模型下载
_LOCAL_MODEL_LOCK = threading.Lock()
# 与说话人模型同一套协作取消：逐文件、逐 1 MB 分片检查，取消后由 model_manager
# 清理 .incomplete 残留。每次新下载 clear()，避免上次取消影响下一次。
_LOCAL_MODEL_CANCEL = threading.Event()
_LOCAL_MODEL_PROGRESS = {
    "status": "idle",
    "percent": 0.0,
    "downloaded_bytes": 0,
    "total_bytes": 0,
    "file": "",
    "files": [],
    "error": "",
    # 与说话人模型一致：取消以 failed + cancelled 收尾，兼容只认 done/failed 的
    # 现有前端；cancelled=true 供新客户端区分“用户取消”和“下载失败”。
    "cancelled": False,
    "ready": False,
    "started_at": "",
    "finished_at": "",
}


def _local_model_progress():
    with _LOCAL_MODEL_LOCK:
        return json.loads(json.dumps(_LOCAL_MODEL_PROGRESS, ensure_ascii=False))


def _local_model_ready(models_dir):
    try:
        return bool(model_manager.local_transcription_model_status(
            models_dir)["ready"])
    except Exception:
        return False


def _run_local_model_download(models_dir):
    def on_progress(payload):
        if not isinstance(payload, dict):
            return
        with _LOCAL_MODEL_LOCK:
            _LOCAL_MODEL_PROGRESS["file"] = str(payload.get("file") or "")
            for key in ("downloaded_bytes", "total_bytes"):
                value = payload.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    _LOCAL_MODEL_PROGRESS[key] = int(value)
            percent = payload.get("percent")
            if isinstance(percent, (int, float)) and not isinstance(percent, bool):
                _LOCAL_MODEL_PROGRESS["percent"] = round(float(percent), 1)

    try:
        result = model_manager.download_local_transcription_model(
            models_dir, on_progress=on_progress,
            should_stop=_LOCAL_MODEL_CANCEL.is_set)
    except model_manager.DownloadCancelled:
        with _LOCAL_MODEL_LOCK:
            _LOCAL_MODEL_PROGRESS.update(
                status="failed", error="已取消下载", cancelled=True,
                ready=_local_model_ready(models_dir), finished_at=db.now())
        return
    except Exception as exc:  # noqa: BLE001 - 下载失败写入进度供前端展示
        with _LOCAL_MODEL_LOCK:
            _LOCAL_MODEL_PROGRESS.update(
                status="failed",
                error=_redact_text(f"{type(exc).__name__}: {str(exc)[:300]}"),
                ready=_local_model_ready(models_dir), finished_at=db.now())
        return
    with _LOCAL_MODEL_LOCK:
        _LOCAL_MODEL_PROGRESS.update(
            status="done", percent=100.0,
            downloaded_bytes=int(result.get("size_bytes")
                                 or _LOCAL_MODEL_PROGRESS["total_bytes"]),
            total_bytes=int(result.get("size_bytes")
                            or _LOCAL_MODEL_PROGRESS["total_bytes"]),
            files=(result or {}).get("files") or [], error="",
            ready=_local_model_ready(models_dir), finished_at=db.now())


@app.get("/api/models/local")
def local_model_status():
    """查询本地字幕转写模型（faster-whisper large-v3-turbo）就绪状态与下载进度。"""
    models_dir = _models_root()
    info = model_manager.local_transcription_model_status(models_dir)
    prog = _local_model_progress()
    ready = bool(info.get("ready"))
    if prog.get("status") != "running":
        prog["ready"] = ready
    return {
        "installed": ready,
        "ready": ready,
        "model": info.get("model") or info.get("key") or model_manager.LOCAL_ASR_MODEL.get("key", "large-v3-turbo"),
        "repo": info.get("repo") or info.get("repo_id") or model_manager.LOCAL_ASR_MODEL.get("repo_id", ""),
        "path": info.get("path") or "",
        "size_bytes": int(info.get("size_bytes") or model_manager.LOCAL_ASR_MODEL.get("size_bytes", 0)),
        "progress": prog,
    }


@app.post("/api/models/local/download")
def download_local_model():
    """启动本地转写模型（faster-whisper large-v3-turbo）预下载。"""
    with _LOCAL_MODEL_LOCK:
        if _LOCAL_MODEL_PROGRESS["status"] == "running":
            raise HTTPException(409, "本地转写模型正在下载中")
        _LOCAL_MODEL_CANCEL.clear()
        _LOCAL_MODEL_PROGRESS.update(
            status="running", percent=0.0, downloaded_bytes=0,
            total_bytes=int(model_manager.LOCAL_ASR_MODEL["size_bytes"]),
            file="", files=[], error="", cancelled=False, ready=False,
            started_at=db.now(), finished_at="")
    models_dir = _models_root()
    thread = threading.Thread(
        target=_run_local_model_download, args=(models_dir,),
        name="local-model-download", daemon=True)
    thread.start()
    return {"ok": True, "started": True, "progress": _local_model_progress()}


@app.get("/api/models/local/progress")
def local_model_download_progress():
    return _local_model_progress()


@app.post("/api/models/local/cancel")
def cancel_local_model_download():
    """协作取消本地转写模型下载；下载线程在下一个分片检查时退出。"""
    with _LOCAL_MODEL_LOCK:
        running = _LOCAL_MODEL_PROGRESS["status"] == "running"
        if running:
            _LOCAL_MODEL_CANCEL.set()
    return {"ok": True, "cancelled": running,
            "progress": _local_model_progress()}


# ------------------------------------------------------------------ 热词表 terms.txt
TERMS_MAX_COUNT = 5000
TERM_MAX_LEN = 100


def _terms_path():
    return runtime_paths.terms_path()


def _normalize_terms(raw, filter_dirty=True):
    if isinstance(raw, str):
        raw = raw.splitlines()
    terms = []
    for item in raw or []:
        if not isinstance(item, str):
            continue
        for line in item.splitlines():
            term = line.strip()
            if not term:
                continue
            if len(term) > TERM_MAX_LEN:
                raise HTTPException(400, f"热词长度不能超过 {TERM_MAX_LEN} 个字符")
            if filter_dirty and asr_backends.is_dirty_term(term):
                continue
            terms.append(term)
    return terms


def _dedupe_terms(terms):
    seen = set()
    out = []
    for term in terms:
        key = term.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(term)
    return out


def _read_terms():
    try:
        with open(_terms_path(), encoding="utf-8-sig") as file:
            return [line.strip() for line in file.read().splitlines() if line.strip()]
    except OSError:
        return []


def _write_terms(terms):
    if len(terms) > TERMS_MAX_COUNT:
        raise HTTPException(400, f"热词表最多 {TERMS_MAX_COUNT} 条")
    path = _terms_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as file:
        file.write("\n".join(terms))
        if terms:
            file.write("\n")
    os.replace(tmp, path)
    return terms


class TermsReq(BaseModel):
    terms: list[str] | str | None = None
    content: str | None = None


class TermsAddReq(BaseModel):
    terms: list[str] | None = None
    vid: str | None = None
    video_id: str | None = None


@app.get("/api/terms")
def get_terms():
    terms = _read_terms()
    return {"terms": terms, "count": len(terms)}


@app.put("/api/terms")
def put_terms(req: TermsReq):
    raw = req.terms if req.terms is not None else (req.content or "")
    raw_lines = [ln.strip() for ln in (raw.splitlines() if isinstance(raw, str) else raw)
                 if isinstance(ln, str) and ln.strip()]
    terms = _dedupe_terms(_normalize_terms(raw, filter_dirty=True))
    skipped = max(0, len(raw_lines) - len(terms))
    _write_terms(terms)
    return {"ok": True, "terms": terms, "count": len(terms), "skipped_count": skipped}


def _entity_terms(vid):
    timeline = db.get_timeline(vid)
    terms = []
    for item in (timeline.get("llm_entities") or []):
        if isinstance(item, dict):
            name = item.get("name") or item.get("value")
            if name:
                terms.append(str(name))
    for item in (timeline.get("entities") or []):
        if isinstance(item, dict):
            name = item.get("name") or item.get("value")
            if name:
                terms.append(str(name))
    return terms


@app.post("/api/terms/add")
def add_terms(req: TermsAddReq):
    vid = (req.vid or req.video_id or "").strip()
    incoming = list(req.terms or [])
    if vid:
        if not db.get(vid):
            raise HTTPException(404, "任务不存在")
        incoming.extend(_entity_terms(vid))
    if not incoming:
        raise HTTPException(400, "请提供要添加的热词或选择包含关键实体的任务")
    existing = _read_terms()
    before = {term.casefold() for term in existing}
    merged = _dedupe_terms(existing + _normalize_terms(incoming))
    added = [term for term in merged if term.casefold() not in before]
    _write_terms(merged)
    return {"ok": True, "added": added, "added_count": len(added),
            "terms": merged, "count": len(merged)}


@app.get("/")
def index():
    return FileResponse(os.path.join(WEB, "index.html"),
                        headers={"Cache-Control": "no-cache"})


@app.get("/config.js")
def app_config_js(request: Request):
    """页面配置：把进程级访问令牌交给同源前端，避免设置令牌后所有写操作 403。

    独立脚本而非内联脚本：CSP 只允许 `script-src 'self'`；令牌不写日志。
    拒绝跨站脚本包含：否则任意网页可用 <script src> 把令牌读进自己的全局变量。
    """
    server_token = _app_token_value()
    site = (request.headers.get("sec-fetch-site") or "").lower()
    referer = request.headers.get("referer") or ""
    origin = request.headers.get("origin") or ""
    # 令牌只发给同源页面自身的脚本请求：same-origin 或（旧浏览器）没有
    # Fetch Metadata 但 Referer 指向本机。插件/其他扩展哪怕有 127.0.0.1
    # host 权限，也不能通过 /config.js 读到页面令牌。
    dest = (request.headers.get("sec-fetch-dest") or "").lower()
    same_origin_page = site == "same-origin" or (
        not site and bool(referer) and _is_local_origin(referer))
    if dest and dest != "script":
        same_origin_page = False     # 直接导航/扩展 fetch 不拿页面令牌
    foreign = not same_origin_page or (
        bool(origin) and not _is_local_origin(origin))
    token = "" if foreign else server_token
    payload = {"appToken": token, "appTokenRequired": bool(server_token)}
    body = "window.__AIVIDEO_CONFIG__=" + json.dumps(payload, ensure_ascii=False) + ";"
    response = Response(body, media_type="application/javascript",
                        headers={"Cache-Control": "no-store",
                                 "Cross-Origin-Resource-Policy": "same-origin"})
    if token and same_origin_page:
        # <img>/<video>/<source> 无法附加自定义头；同源页面加载配置脚本时同步
        # 下发仅用于 GET 的令牌 Cookie。HttpOnly 防止被页面脚本读取。
        response.set_cookie(APP_TOKEN_COOKIE, token, path="/", httponly=True,
                            samesite="strict")
    return response


# 第4批：前端拆分后的静态资源（精确路由，避免 StaticFiles 挂载 "/" 抢 API 路由）
@app.get("/app.css")
def app_css():
    return FileResponse(os.path.join(WEB, "app.css"), media_type="text/css",
                        headers={"Cache-Control": "no-cache"})


@app.get("/app.js")
def app_js():
    return FileResponse(os.path.join(WEB, "app.js"), media_type="application/javascript",
                        headers={"Cache-Control": "no-cache"})


@app.get("/presets.js")
def presets_js():
    return FileResponse(os.path.join(BASE, "extension", "presets.js"), media_type="text/javascript")


@app.get("/pay-wechat.png")
def pay_wechat_png():
    """自愿赞助页面的微信收款码（仅静态图片，不参与任何功能解锁）。"""
    return FileResponse(os.path.join(WEB, "pay-wechat.png"), media_type="image/png")


@app.get("/pay-alipay.png")
def pay_alipay_png():
    """自愿赞助页面的支付宝收款码（仅静态图片，不参与任何功能解锁）。"""
    return FileResponse(os.path.join(WEB, "pay-alipay.png"), media_type="image/png")


@app.get("/brand.svg")
def brand_svg():
    """品牌标识：网页 favicon 与标题共用同一 SVG，插件 PNG 由它派生。"""
    return FileResponse(os.path.join(WEB, "brand.svg"), media_type="image/svg+xml")


@app.get("/api/videos")
def list_videos():
    rows = db.list_videos(100)
    pending_ids = worker.pending_ids()
    positions = {vid: index + 1 for index, vid in enumerate(pending_ids)}
    for row in rows:
        row["queue_position"] = positions.get(row["id"])
        if row.get("title"):
            row["title"] = metadata.clean_title(row["title"]) or row["title"]
        if row.get("error"):
            row["error"] = text_sanitize.redact_text(row["error"])
    return {"items": rows, "queue": len(pending_ids)}


def _meta_for(raw: str, is_local: bool) -> dict:
    if is_local:
        return {"source": os.path.abspath(raw), "platform": "local",
                "title": os.path.splitext(os.path.basename(raw))[0], "author": "",
                "tags": [], "thumbnail_url": "", "duration": 0.0}
    return metadata.parse(raw)


def _normalize_input(raw: str, is_local: bool):
    """零网络规范化：(规范 source, 分享文案话题)。

    本地文件取绝对路径；网络链接只做分享文案清洗 + 去追踪参数，不调用
    metadata.parse（那一步会起 yt-dlp 子进程）。这一步必须先于查重执行，
    才能用同一把键命中已有任务而不产生任何网络请求。
    """
    if is_local:
        return os.path.abspath(raw), []
    try:
        share = metadata.clean_share_text(raw)
        link = share.get("url") or (raw or "").strip()
        return metadata.normalize_url(link), list(share.get("tags") or [])
    except (TypeError, ValueError):
        return (raw or "").strip(), []


def _validate_source_url(source: str):
    """落库前校验链接：畸形 URL（如 http://[::1:bad）直接 400，不建 pending 行。"""
    try:
        host = urlsplit(source).hostname
    except ValueError:
        raise HTTPException(400, "链接格式无效，请检查后重新粘贴")
    if not host:
        raise HTTPException(400, "链接格式无效，请检查后重新粘贴")


DOUYIN_NON_WORK_MESSAGE = "请粘贴作品链接（需要包含 video/note 编号，不能是用户主页或搜索页）"


def _reject_non_work_douyin(source: str):
    """抖音主页/搜索页/首页无法定位作品：建任务前直接 400，不启动浏览器探针。"""
    if metadata.is_douyin_non_work_url(source):
        raise HTTPException(400, DOUYIN_NON_WORK_MESSAGE)


def _abort_create(vid, created, error):
    """新建/重建任务在解析、写库或入队阶段失败时的收尾。

    新建行删除（含子表），不留永久 pending 孤儿，同 source 可再次尝试；
    force 重建的是用户已有任务：先回滚重建前备份（结果 + 视频元数据），
    再落 failed 并保留该行，绝不删除，也不把旧总结藏在普通 API 看不到的备份里。
    """
    message = f"创建任务失败：{type(error).__name__}: {str(error)[:200]}"
    if created:
        try:
            with db.conn() as c:
                cur = c.execute("DELETE FROM videos WHERE id=? AND status='pending'", (vid,))
                if cur.rowcount == 1:
                    for table in db.TASK_TABLES:
                        c.execute(f"DELETE FROM {table} WHERE video_id=?", (vid,))
                    return
        except Exception:
            pass
    else:
        # 重建失败不能让 timeline/summary 只剩空表；rollback_staging 自带轮次栅栏，
        # 只恢复归属当前重建轮次的快照。
        try:
            db.rollback_staging(vid)
        except Exception:
            pass
    try:
        db.update(vid, _force_status=True, status="failed",
                  stage="创建任务失败", error=message[:400])
    except Exception:
        pass


def _reused_payload(vid, platform, tags):
    v = db.get(vid) or {}
    return {"id": vid, "platform": v.get("platform") or platform,
            "title": v.get("title") or "",
            "tags": list(tags or []),
            "reused": True, "status": v.get("status"),
            "message": "该视频已在任务列表中，已为你打开（不会重复下载与字幕转写）"}


def _rebuild_existing(existing, platform):
    """force 重建：运行中/暂停中直接 409；条件更新未命中同样 409。"""
    if existing["status"] in db.BUSY_STATUSES:
        raise HTTPException(409, "该视频正在处理中，无法强制重建，请稍后再试")
    vid = db.rebuild_video(existing["id"], platform,
                           workdir=os.path.join(_work_root(), existing["id"]))
    if vid is None:
        raise HTTPException(409, "该视频状态已变化，请刷新后重试")
    _forget_summary_lock(vid)   # 重建后旧总结锁登记随新轮次作废
    events.clear(vid)           # 重建成功后清掉上一轮 SSE 缓冲，避免旧事件混入新轮次
    return vid



@app.post("/api/parse")
def parse_link(req: CreateReq):
    """导入前预览：清洗分享文案，返回规范链接、标题、标签、封面。"""
    raw = (req.url or "").strip()
    if not raw:
        raise HTTPException(400, "请输入链接或分享文案")
    if os.path.isfile(raw):
        if not _is_media_path(raw):
            raise HTTPException(400, "本地导入仅支持明确的视频/音频/图片文件")
        return _meta_for(raw, True)
    source, _ = _normalize_input(raw, False)
    _reject_non_work_douyin(source)
    try:
        return _meta_for(raw, False)
    except ValueError:
        raise HTTPException(400, "链接格式无效，请检查后重新粘贴")


_UPLOAD_LIMITER = uploads.UploadRateLimiter()


@app.post("/api/uploads")
async def upload_local_media(request: Request, filename: str):
    """把浏览器拖入但无法提供绝对路径的音视频流式落到本机导入目录。

    读取请求体之前先做频率、Content-Length 与磁盘余量检查；真正写入时仍按
    块累计大小，分块传输无法绕过上限。
    """
    _require_setup_completed()
    try:
        _UPLOAD_LIMITER.acquire()
    except uploads.UploadRateLimited as exc:
        raise HTTPException(429, str(exc), headers={
            "Retry-After": str(max(1, int(round(exc.retry_after))))})
    if not (filename or "").strip():
        raise HTTPException(400, "缺少文件名")
    try:
        declared = uploads.parse_content_length(
            request.headers.get("content-length"))
        uploads.check_upload_size(declared)
        uploads.ensure_disk_space(uploads.imports_root(), declared or 0)
    except uploads.UploadTooLarge as exc:
        raise HTTPException(413, str(exc))
    except uploads.UploadStorageFull as exc:
        raise HTTPException(507, str(exc))
    except uploads.UploadError as exc:
        raise HTTPException(400, str(exc))
    try:
        path = await uploads.save_upload_async(request.stream(), filename.strip())
    except uploads.UnsupportedMediaType as exc:
        raise HTTPException(400, str(exc))
    except uploads.UploadTooLarge as exc:
        raise HTTPException(413, str(exc))
    except uploads.UploadStorageFull as exc:
        raise HTTPException(507, str(exc))
    except uploads.UploadError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "path": path, "source": path,
            "filename": os.path.basename(path), "platform": "local"}


@app.post("/api/videos")
def create(req: CreateReq):
    _require_setup_completed()
    raw = (req.url or "").strip()
    is_local = os.path.isfile(raw)
    if is_local and not _is_media_path(raw):
        raise HTTPException(400, "本地导入仅支持明确的视频/音频文件")
    if not is_local and not (raw.startswith("http://") or raw.startswith("https://")
                             or re.search(r"https?://", raw)):
        raise HTTPException(400, "请输入 http/https 链接、分享文案，或已存在的本地文件路径")
    # T1 去重第一步：先做零网络规范化拿到规范 source，再用它查重。
    # 命中就立即复用，绝不为一条已有任务跑 yt-dlp 或抓封面。
    source, share_tags = _normalize_input(raw, is_local)
    if not is_local:
        if not source.startswith(("http://", "https://")):
            raise HTTPException(400, "未从分享文案中解析出有效链接")
        _validate_source_url(source)
        _reject_non_work_douyin(source)
    platform = "local" if is_local else metadata.detect_platform(source)
    # 旧 API 仍携带四项字段：只做合法性校验，不写任务局部覆盖，也不改全局设置。
    # 新任务执行时读取最新全局设置；只有重新处理会把当前选择固化到任务。
    _option_values(req)
    # force=true 时复用同一 vid 重建（清空旧结果重新排队），避免产生重复 source 行。
    existing = db.find_by_source(source)
    if existing and not req.force:
        return _reused_payload(existing["id"], platform, share_tags)
    created = False
    if existing:
        vid = _rebuild_existing(existing, platform)
    else:
        # 并发窗口（两个请求都没查到）由 source 唯一索引兜底：撞约束就重新查重复用
        vid, created = db.create_video_unique(source, platform)
        if not created:
            if not req.force:
                return _reused_payload(vid, platform, share_tags)
            winner = db.get(vid)
            if not winner:
                raise HTTPException(409, "该视频状态已变化，请刷新后重试")
            vid = _rebuild_existing(winner, platform)
    # 只有确实要新建/重建的路径才解析元数据（可能调用 yt-dlp）；封面不在这里抓。
    # 这一步之后任何失败都不能留下永久 pending 孤儿：新建行删除、重建行落 failed。
    try:
        meta = _meta_for(raw, is_local) if is_local else metadata.parse(raw)
        url = meta.get("source") or source
        platform = meta.get("platform") or platform
        # 封面不在创建路径同步抓取（会吃掉插件的 40 秒预算）：只保存 thumbnail_url，
        # cover_path 留空，由 GET /cover 按需下载，处理阶段也可从成片抽帧。
        db.update(
            vid, title=(meta.get("title") or os.path.basename(url))[:120],
            description=str(meta.get("description") or "")[:2000],
            platform=platform, thumbnail_url=meta.get("thumbnail_url", ""), cover_path="",
            tags=json.dumps(meta.get("tags") or [], ensure_ascii=False), author=meta.get("author", ""),
            force=1 if req.force else 0, stage="排队中", options_customized=0,
        )
        worker.submit(vid)
        payload = {"id": vid, "platform": platform, "title": db.get(vid)["title"],
                   "tags": meta.get("tags") or []}
    except Exception as exc:
        _abort_create(vid, created, exc)
        raise
    return payload


def _prepare_staging(vid, previous_status, rollback=False, restore_fields=None):
    """入队前的 staging 准备：先收口残留备份再重新备份，失败则把状态退回原值，任务仍可重试。

    rollback_staging 自行判断残留备份的归属：已完整轮次的备份（done 后提交备份
    失败留下的）直接丢弃，未完成轮次才回滚；随后把当前结果备份为新一轮快照。
    失败时除 status/stage 外，还要恢复 transition 已写入的 force/options_customized/
    skip_download/asr_backend_override 等字段，否则一次失败的重处理会把任务永久
    标成“已自定义”。
    """
    try:
        if rollback and db.has_staging(vid):
            db.rollback_staging(vid)
        if not db.has_staging(vid):
            db.backup_results(vid)
    except Exception:
        fields = dict(restore_fields or {})
        fields.update(status=previous_status, stage="重新处理准备失败")
        db.update(vid, _force_status=True, **fields)
        raise


@app.post("/api/videos/{vid}/continue")
def proceed(vid: str):
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    if v["status"] in db.RUNNABLE_STATUSES:
        raise HTTPException(409, "该任务正在处理中，请刷新后重试")
    if v["status"] not in ("interrupted", "awaiting_confirm"):
        raise HTTPException(400, f"当前状态为 {v['status']}，无需确认")
    target = {"status": "processing", "error": None}
    if v["status"] == "interrupted":
        # 第1批-1（H1）：重试前备份旧结果，二次失败时 worker 自动回滚，避免净数据损失
        target["stage"] = "重试中"
    else:
        # 超长视频确认继续：同样先备份（避免覆盖可能存在的旧结果）
        target.update(force=1, stage="已确认，继续处理")
    # 检查+切换是一条条件 UPDATE：并发重复点击只有第一个能命中并入队
    if not db.transition(vid, ("interrupted", "awaiting_confirm"), **target):
        raise HTTPException(409, "该任务已在处理中，请刷新后重试")
    restore = {key: v.get(key) for key in ("force", "progress", "error")}
    _prepare_staging(vid, v["status"], rollback=True, restore_fields=restore)
    # 上一轮总结锁对象已无用；重试后新轮次重新登记，避免锁表长期增长。
    _forget_summary_lock(vid)
    # 新一轮开始前清空上一轮 SSE 缓冲（events.clear 不重置 seq，重连游标仍单调）
    events.clear(vid)
    worker.submit(vid)
    return {"ok": True}


class ReprocessReq(BaseModel):
    backend: str | None = None       # local / doubao；None=保留本任务已有引擎
    asr_enabled: bool | None = None
    ocr_enabled: bool | None = None
    vision_enabled: bool | None = None
    diarization_enabled: bool | None = None


def _task_backend(v):
    """本任务当前使用的字幕转写引擎：任务级覆盖优先，其次上一轮实际 backend。"""
    for key in ("asr_backend_override", "backend"):
        value = (v.get(key) or "").strip().lower()
        if value in ("local", "doubao"):
            return value
    return None


@app.post("/api/videos/{vid}/reprocess")
def reprocess(vid: str, req: ReprocessReq):
    """步骤5：对已有任务重新处理（scope=all）。

    - 允许状态：done / failed / interrupted / awaiting_confirm
    - 先整包备份旧结果，重新处理成功才提交；失败/异常自动回滚，绝不丢旧数据
    - backend 只覆盖本任务，不污染全局设置；未提供时保留本任务已有引擎
    - 复用已下载视频，避免为更换字幕转写引擎重复下载
    """
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    if v["status"] in db.RUNNABLE_STATUSES:
        raise HTTPException(409, "该任务正在处理中，请刷新后重试")
    allowed = ("done", "failed", "interrupted", "awaiting_confirm")
    if v["status"] not in allowed:
        raise HTTPException(400, f"当前状态为 {v['status']}，无法重新处理")
    backend = (req.backend or "").strip().lower()
    if backend and backend not in ("local", "doubao"):
        raise HTTPException(400, "backend 只能是 local 或 doubao")
    # 显式 backend 覆盖本任务；未提供时沿用本任务已有引擎（覆盖优先，其次实际 backend），
    # 不清空成 NULL 后再回退到可能已被改动的全局设置。
    override = backend or _task_backend(v)
    # 重新处理把当前选择（显式字段优先，否则任务局部值/最新全局值）固化为局部覆盖。
    options = _option_values(req, _task_effective_options(v))
    # 检查+切换是一条条件 UPDATE：并发重复请求只有第一个能命中并入队
    if not db.transition(
            vid, allowed, status="processing",
            stage="重新处理中" + (f" · {backend}" if backend else ""),
            progress=10, error=None, force=1,
            asr_backend_override=override, skip_download=1, options_customized=1,
            **{key: int(value) for key, value in options.items()}):
        raise HTTPException(409, "该任务已在处理中，请刷新后重试")
    # 若上次重新处理中途服务重启，先回滚残留备份，恢复到完整旧结果再重新备份
    # 备份旧结果（含 summaries），清空主表；worker 会在终态提交/回滚
    restore = {key: v.get(key) for key in (
        "force", "progress", "error", "asr_backend_override", "skip_download",
        "options_customized", *db.OPTION_KEYS)}
    _prepare_staging(vid, v["status"], rollback=True, restore_fields=restore)
    # 重新处理后旧总结锁登记不再对应本轮结果，清掉避免锁表随重处理次数增长。
    _forget_summary_lock(vid)
    # 新一轮开始前清空上一轮 SSE 缓冲（events.clear 不重置 seq，重连游标仍单调）
    events.clear(vid)
    events.publish(vid, {"type": "status", "status": "processing", "stage": "重新处理中"})
    worker.submit(vid)
    return {"ok": True, "id": vid, "backend": backend or "current"}


class SpeakerNameReq(BaseModel):
    name: str


@app.put("/api/videos/{vid}/speakers/{speaker}")
def rename_speaker(vid: str, speaker: str, req: SpeakerNameReq):
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    name = req.name.strip()
    if not name or len(name) > 30:
        raise HTTPException(400, "说话人名称应为 1–30 个字符")
    segments = db.get_timeline(vid)["segments"]
    selected = [s for s in segments if s.get("speaker") == speaker]
    if not selected:
        raise HTTPException(404, "说话人不存在")
    db.save_speaker_alias(vid, speaker, name, selected[0].get("idx"), "manual",
                          db.speaker_signature(segments, speaker), True)
    events.publish(vid, {"type": "speakers", "speaker_defs": db.get_speakers(vid),
                         "speakers": [s.get("speaker") for s in segments]})
    return {"ok": True, "speaker": speaker, "name": name}


class ControlReq(BaseModel):
    enabled: bool | None = None


@app.post("/api/videos/{vid}/pause")
def pause(vid: str):
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    if not worker.pause(vid):
        raise HTTPException(400, f"当前状态为 {v['status']}，无法暂停")
    return {"ok": True, "status": "paused"}


@app.post("/api/videos/{vid}/resume")
def resume(vid: str):
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    if not worker.resume(vid):
        raise HTTPException(400, f"当前状态为 {v['status']}，无需继续")
    return {"ok": True, "status": db.get(vid)["status"]}


@app.post("/api/videos/{vid}/ocr")
def set_ocr(vid: str, req: ControlReq):
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    if req.enabled is None:
        raise HTTPException(400, "缺少 enabled 参数")
    if v.get("options_customized"):
        raise HTTPException(
            409, "该任务已保存自定义处理项，任务行开关不会改全局；请用「重新处理」调整本任务")
    # 任务行开关只更新全局设置，不再为单个任务悄悄写入局部覆盖。
    with _SETTINGS_LOCK:
        values = _global_options()
        values["ocr_enabled"] = bool(req.enabled)
        _save_global_options(values)
    events.publish(vid, {"type": "ocr", "enabled": bool(req.enabled)})
    return {"ok": True, "ocr_enabled": bool(req.enabled), "scope": "global"}


def _forget_summary_lock(vid):
    """丢弃该视频的总结锁登记：删除/重处理/重试后旧锁对象不再无限累积。

    在途总结仍持有自己的锁对象直到释放；新轮次使用新锁，结果轮次校验会
    丢弃旧轮次写入，因此不会出现两个轮次结果互相覆盖。
    """
    forget = getattr(llm_summary, "forget_lock", None)
    if callable(forget):
        forget(vid)


def _clear_task_caches(vid):
    """删除任务时清掉翻译与实体链接缓存；任何失败都不得阻断任务删除。"""
    for clear in (entity_links.clear_cache, transcript_translate.clear_cached):
        try:
            clear(vid)
        except Exception:
            pass


def _safe_remove_workdir(vid):
    """删任务时清理磁盘产物（best-effort）。返回 (removed, error)。
    双重校验防误删：vid 必须是 12 位十六进制；目录必须位于项目 work/ 下。
    任何删除失败都只记原因返回，绝不抛出——磁盘清理失败不能阻断任务删除。
    """
    if not re.fullmatch(r"[0-9a-f]{12}", vid or ""):
        return False, "非法任务ID"
    work_root = os.path.realpath(_work_root())
    target = os.path.realpath(os.path.join(work_root, vid))
    try:
        inside = os.path.commonpath([work_root, target]) == work_root
    except (ValueError, OSError):                # 跨盘符 junction/符号链接：commonpath 会抛错
        return False, "路径校验未通过"
    if not inside or target == work_root:
        return False, "路径校验未通过"
    if not os.path.isdir(target):
        return False, ""
    try:
        shutil.rmtree(target)
        return True, ""
    except Exception as e:                       # 任何失败（权限/占用/安全软件/沙箱）都不阻断主流程
        return False, f"{type(e).__name__}: {str(e)[:200]}"


@app.delete("/api/videos/{vid}")
def remove(vid: str):
    if not db.get(vid):
        raise HTTPException(404, "任务不存在")
    disk_removed, disk_error = _delete_video(vid)
    return {"ok": True, "disk_removed": disk_removed, "disk_error": disk_error}


def _delete_video(vid):
    """删除单个任务的数据库记录、缓存与磁盘产物；返回 (disk_removed, disk_error)。"""
    with db.conn() as c:
        c.execute("DELETE FROM videos WHERE id=?", (vid,))
        for t in db.TASK_TABLES:
            c.execute(f"DELETE FROM {t} WHERE video_id=?", (vid,))
    _clear_task_caches(vid)
    disk_removed, disk_error = _safe_remove_workdir(vid)
    events.publish(vid, {"type": "deleted"})
    events.forget(vid)
    control.forget(vid)
    _forget_summary_lock(vid)
    return disk_removed, disk_error


@app.delete("/api/videos")
def remove_all():
    """一键删除所有任务及其结果；返回实际删除数量。"""
    ids = [row["id"] for row in db.list_videos(100000)]
    for vid in ids:
        try:
            _delete_video(vid)
        except Exception:          # noqa: BLE001 - 单个失败不阻断批量删除
            logging.getLogger("aivideo.tasks").warning(
                "批量删除跳过 %s", vid, exc_info=True)
    return {"ok": True, "deleted": len(ids)}


def _summary_entities(vid):
    summary = db.get_summary(vid) or {}
    if summary.get("status") != "done":
        return []
    entities = summary.get("entities")
    if not isinstance(entities, list):
        try:
            entities = json.loads(summary.get("entities") or "[]")
        except (TypeError, ValueError):
            entities = []
    return [e for e in entities if isinstance(e, dict)]


@app.get("/api/videos/{vid}/entity-links")
def get_entity_links(vid: str):
    """实体链接匹配进度与结果。总结已完成但从未匹配过时返回 none，由前端决定是否触发。"""
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    status = entity_links.status_of(vid)
    cache = entity_links.load_cache(vid) or {}
    links = cache.get("links") or {}
    entities = _summary_entities(vid)
    matched = sum(1 for hit in links.values() if hit)
    return {"status": status, "links": {k: hit for k, hit in links.items() if hit},
            "matched": matched, "total": len(entities)}


@app.post("/api/videos/{vid}/entity-links")
def post_entity_links(vid: str):
    """触发实体联网匹配（后台执行，前端轮询 GET）。已在进行或已完成时直接返回当前状态。"""
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    entities = _summary_entities(vid)
    if not entities:
        return {"status": "done", "links": {}, "matched": 0, "total": 0}
    status = entity_links.status_of(vid)
    if status == "done":
        cache = entity_links.load_cache(vid) or {}
        links = cache.get("links") or {}
        return {"status": "done", "links": {k: hit for k, hit in links.items() if hit},
                "matched": sum(1 for hit in links.values() if hit), "total": len(entities)}
    status = entity_links.start(vid, entities, v.get("source") or "")
    return {"status": status, "links": {}, "matched": 0, "total": len(entities)}


@app.get("/api/entity-overview")
def entity_overview():
    """全部已处理视频的实体总览：按类型归类去重，并给出每类的跳转方式与已匹配链接。"""
    videos = db.list_completed_videos(limit=500)
    by_type = {}
    for v in videos:
        vid = v.get("id")
        ents = []
        try:
            ents = _summary_entities(vid)
        except Exception:
            ents = []
        cache = entity_links.load_cache(vid) or {}
        links = cache.get("links") or {}
        for e in ents:
            etype = str(e.get("type") or "term")
            name = str(e.get("name") or e.get("value") or "").strip()
            if not name:
                continue
            key = entity_links.entity_key(etype, name)
            hit = links.get(key) if isinstance(links.get(key), dict) else None
            url = str(e.get("url") or "").strip() or (hit or {}).get("url") or ""
            bucket = by_type.setdefault(etype, {})
            row = bucket.get(name)
            if row is None:
                bucket[name] = {"name": name, "videos": [{"id": vid, "title": v.get("title") or ""}],
                                "url": url, "source": ("official" if e.get("url") else ((hit or {}).get("source") or ""))}
            elif not any(x["id"] == vid for x in row["videos"]):
                row["videos"].append({"id": vid, "title": v.get("title") or ""})
    return {"types": by_type,
            "jump_methods": entity_links_jump_methods()}


def entity_links_jump_methods():
    return {
        "person": "个人主页（视频来源平台的账号页，如 B 站空间、抖音或 YouTube 频道）",
        "company": "官网首页",
        "ai": "模型的官方页面或文档",
        "tool": "项目仓库或官网",
        "term": "百科或官方文档",
        "game": "官方页面或商店页",
        "music": "音乐平台的作品页",
        "media": "影视书籍的条目页（豆瓣 / IMDb）",
        "resource": "资料或课程的官方页面",
    }


class TranslateReq(BaseModel):
    target: str = "zh"
    force: bool = False


# 翻译作业注册表：键 (vid, target)。长视频逐批调用大模型可达分钟级，POST 只负责
# 登记作业并起 daemon 线程，接口线程立即返回；GET 读取这里的快照做进度轮询。
_TRANSLATE_JOBS = {}
_TRANSLATE_JOBS_LOCK = threading.Lock()
TRANSLATE_JOB_TTL_SECONDS = 3600


class _TranslationFailed(RuntimeError):
    """已知的翻译失败：消息本身就是给用户看的中文提示，不再加前缀。"""


def reset_translation_jobs():
    """仅供测试：清空翻译作业注册表，避免用例之间互相看到旧进度。"""
    with _TRANSLATE_JOBS_LOCK:
        _TRANSLATE_JOBS.clear()


def _prune_translation_jobs(now=None):
    """清掉结束很久的作业记录（调用方需持有 _TRANSLATE_JOBS_LOCK）。"""
    now = time.time() if now is None else now
    for key, job in list(_TRANSLATE_JOBS.items()):
        if job.get("running"):
            continue
        finished = job.get("finished_at") or job.get("started_at") or now
        if now - float(finished) > TRANSLATE_JOB_TTL_SECONDS:
            _TRANSLATE_JOBS.pop(key, None)


def _translate_target(value):
    target = str(value or "zh").strip().lower()
    if target not in transcript_translate.TRANSLATE_TARGETS:
        raise HTTPException(400, "不支持的翻译目标语言")
    return target


def _translatable_total(segments):
    return sum(1 for s in segments if str(s.get("text") or "").strip())


def _translation_job(vid, target):
    """作业快照（无作业返回 None）；items 只在原文指纹一致时才可合并。"""
    with _TRANSLATE_JOBS_LOCK:
        job = _TRANSLATE_JOBS.get((vid, target))
        if job is None:
            return None
        return {"running": bool(job.get("running")),
                "done": int(job.get("done") or 0),
                "total": int(job.get("total") or 0),
                "items": dict(job.get("items") or {}),
                "error": job.get("error"),
                "digest": job.get("digest") or ""}


def _translation_job_fields(job):
    if job is None:
        return {"translating": False, "progress": None, "error": None}
    return {"translating": job["running"],
            "progress": {"done": job["done"], "total": job["total"]},
            "error": job["error"]}


def _translation_payload(vid, target, segments):
    detected = transcript_translate.detect_language([s.get("text") for s in segments])
    cached = transcript_translate.load_cached(vid, target)
    items = dict(cached.get("items") or {}) if cached else {}
    needed = bool(segments) and bool(detected) and detected != target
    job = _translation_job(vid, target) if needed else None
    if job and job["items"] \
            and job["digest"] == transcript_translate.source_digest(segments):
        # 运行中/失败的作业可展示部分译文；原文重转写过则不能贴到新字幕上。
        # 段号统一成字符串：与缓存 JSON 的键一致，序列化后前端拿到的就是同一形状
        items.update({str(k): v for k, v in job["items"].items()})
    payload = {"detected": detected, "target": target, "needed": needed,
               "target_name": transcript_translate.TRANSLATE_TARGETS[target],
               "items": items}
    payload.update(_translation_job_fields(job))
    return payload


def _translation_worker(vid, target, segments, detected, key):
    """后台执行逐批翻译；每批把累计进度与部分译文写回注册表。"""
    def on_batch(done, total, items):
        with _TRANSLATE_JOBS_LOCK:
            job = _TRANSLATE_JOBS.get(key)
            if job is None:                 # 作业已被重置/替换，迟到回调直接丢弃
                return
            job["done"] = int(done)
            job["total"] = int(total)
            job["items"] = dict(items or {})

    error = None
    try:
        items = transcript_translate.translate_segments(
            segments, target, detected=detected, on_batch=on_batch)
        if not items:
            raise _TranslationFailed("模型没有返回有效译文，请检查 API Key 与模型设置")
        if db.get(vid):                     # 期间任务被删除时不再落孤儿缓存
            transcript_translate.save_cached(vid, target, detected, items)
    except _TranslationFailed as exc:
        error = str(exc)
    except Exception as exc:                # noqa: BLE001 - 失败要落到接口给用户看
        detail = _redact_text(str(exc)).strip() or type(exc).__name__
        error = f"翻译过程中出错：{detail}"
    with _TRANSLATE_JOBS_LOCK:
        job = _TRANSLATE_JOBS.get(key)
        if job is None:
            return
        job["running"] = False
        job["error"] = error
        job["finished_at"] = time.time()
        if error is None:
            # 成功时译文以缓存（带原文指纹）为准，注册表不再保留旧片段
            job["done"] = job["total"]
            job["items"] = {}


def _start_translation(vid, target, segments, detected):
    key = (vid, target)
    job = {"running": True, "done": 0, "total": _translatable_total(segments),
           "items": {}, "error": None,
           "digest": transcript_translate.source_digest(segments),
           "started_at": time.time()}
    start = False
    with _TRANSLATE_JOBS_LOCK:
        current = _TRANSLATE_JOBS.get(key)
        if current is None or not current.get("running"):
            _prune_translation_jobs()
            _TRANSLATE_JOBS[key] = job
            start = True
    # 构造快照会再次取锁，必须在锁外做；运行中的作业直接复用现有线程
    if start:
        threading.Thread(target=_translation_worker,
                         args=(vid, target, segments, detected, key),
                         name=f"translate-{vid}-{target}", daemon=True).start()
    return _translation_payload(vid, target, segments)


@app.get("/api/videos/{vid}/translate")
def get_translation(vid: str, target: str = "zh"):
    """读取字幕译文缓存与后台翻译进度；原文与译文语种相同或尚无字幕时 needed 为 false。"""
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    return _translation_payload(vid, _translate_target(target), db.get_timeline(vid).get("segments") or [])


@app.post("/api/videos/{vid}/translate")
def post_translation(vid: str, req: TranslateReq | None = None):
    """启动后台翻译作业并立即返回快照；已有缓存或运行中作业时不重复启动。"""
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    target = _translate_target((req.target if req else "") or "zh")
    force = bool(req.force) if req else False
    segments = db.get_timeline(vid).get("segments") or []
    if not segments:
        raise HTTPException(400, "该任务还没有字幕，无法翻译")
    payload = _translation_payload(vid, target, segments)
    if not payload["needed"] or payload["translating"]:
        return payload
    # 判定复用缓存只看缓存本身：上次失败留下的部分译文不能让重试被跳过
    if not force and transcript_translate.load_cached(vid, target):
        return payload
    return _start_translation(vid, target, segments, payload["detected"])


@app.get("/api/videos/{vid}/timeline")
def timeline(vid: str):
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    data = db.get_timeline(vid)
    try:
        v["tags"] = json.loads(v.get("tags") or "[]")
    except Exception:
        v["tags"] = []
    v["stage_timings"] = db.parse_stage_timings(v.get("stage_timings"))
    if v.get("title"):
        v["title"] = metadata.clean_title(v["title"]) or v["title"]
    if v.get("error"):
        v["error"] = text_sanitize.redact_text(v["error"])
    data["video"] = v
    return data


def _sse(payload: dict, event_id=None) -> str:
    """单条 SSE 帧；data 用紧凑 JSON，避免中文转义膨胀。"""
    head = f"id: {event_id}\n" if event_id is not None else ""
    return (head + "data: " + json.dumps(payload, ensure_ascii=False,
                                         separators=(",", ":")) + "\n\n")


def _sse_named(event: str, payload: dict) -> str:
    """带事件名的 SSE 帧：EventSource 需 addEventListener 才能收到。"""
    return ("event: " + event + "\n"
            + "data: " + json.dumps(payload, ensure_ascii=False,
                                    separators=(",", ":")) + "\n\n")


# 全局事件流心跳间隔：与任务事件流的 1s 轮询保持一致。
APP_EVENTS_PING_SECONDS = 1.0


def _event_snapshot(vid, video=None):
    current = video or db.get(vid) or {}
    saved = db.get_summary(vid) or {}
    return {
        "type": "snapshot", "id": vid,
        "stream_id": events.STREAM_ID,
        "status": current.get("status"), "stage": current.get("stage") or "",
        "progress": current.get("progress") or 0,
        "error": text_sanitize.redact_text(current.get("error") or ""),
        "ocr_status": current.get("ocr_status") or "",
        "ocr_error": text_sanitize.redact_text(current.get("ocr_error") or ""),
        "vision_status": current.get("vision_status") or "",
        "vision_error": text_sanitize.redact_text(current.get("vision_error") or ""),
        "summary": {"status": saved.get("status") or "none",
                    "started_at": saved.get("started_at") or "",
                    "error": text_sanitize.redact_text(saved.get("error") or "")},
    }


@app.get("/api/app/events")
async def app_events(request: Request):
    """全局事件流：客户端连上后靠心跳保活，停机前收到一次 app_shutdown。

    EventSource 无法自定义请求头，鉴权由 LocalOriginMiddleware 统一处理
    （X-App-Token 头或 ?app_token= 查询参数）。
    """
    async def gen():
        try:
            while True:
                if events.is_app_closing():
                    yield _sse_named(
                        "app_shutdown",
                        {"reason": events.app_closing_reason() or "shutdown"})
                    return
                if await request.is_disconnected():
                    return
                yield ": ping\n\n"
                await asyncio.sleep(APP_EVENTS_PING_SECONDS)
        except asyncio.CancelledError:
            # 客户端断开时由框架取消生成器；静默退出，不带出异常影响停机。
            return

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "Connection": "keep-alive",
                 "X-Accel-Buffering": "no"})


@app.get("/api/videos/{vid}/events")
async def video_events(vid: str, request: Request, since: int = 0, after: int = 0,
                       stream_id: str = ""):
    """任务实时事件流（含字幕转写增量）。

    since: 断线补发起点（含该 idx）；调用方应传已有最后一段 idx+1
    after: 客户端已收到的最后一条事件 seq；若游标来自旧进程（大于本进程 current_seq）
           或显式 stream_id 不匹配，则按 0 重放本进程事件，避免丢失 ready/extras。
    stream_id: 可选，客户端上次收到的进程级事件流标识；不传时保持旧客户端兼容。
    """
    if not db.get(vid):
        raise HTTPException(404, "任务不存在")

    async def gen():
        q = events.subscribe_async(vid)
        try:
            # 先订阅再取序号/快照，期间的新事件留在队列；快照不占 seq，不改变断线游标。
            seq = events.current_seq(vid)
            cur = db.get(vid)
            snapshot = _event_snapshot(vid, cur)
            snapshot["seq"] = seq
            yield _sse(snapshot)

            # 旧进程的 after 会大于本进程 current_seq；跨 stream_id 的游标同样不可信。
            # 两种情况都从 0 重放，否则 ready/extras 这类一次性事件会永久丢失。
            replay_after = after
            if replay_after < 0 or replay_after > seq \
                    or (stream_id and stream_id != events.STREAM_ID):
                replay_after = 0

            # 1) 先建订阅，再补历史 —— 补发窗口内产生的新事件会留在队列里
            for seg in db.segments_since(vid, since):
                payload = {
                    "type": "segment", "idx": seg["idx"], "resume": True,
                    "segment": {"start": seg["start"], "end": seg["end"],
                                "text": seg["text"], "speaker": seg.get("speaker"),
                                # 动态字幕来源：主视频四列为 NULL，保持旧结构可读
                                "source_kind": seg.get("source_kind"),
                                "source_ref": seg.get("source_ref"),
                                "source_label": seg.get("source_label"),
                                "display_order": seg.get("display_order")},
                }
                yield _sse(payload, f"seg-{seg['idx']}")

            for ev in events.recent(vid, replay_after):
                yield _sse(ev, f"evt-{ev['seq']}")

            # 已完成的任务：总结是独立后台线程，补发一个终态，避免前端永远等待
            last = events.recent(vid, replay_after)
            if cur and cur.get("status") == "done" \
                    and snapshot["summary"]["status"] not in ("done", "failed") and not any(
                    e.get("type") == "summary" for e in last):
                s = db.get_summary(vid) or {}
                if s.get("status") in ("done", "failed"):
                    yield _sse({"type": "summary", "id": vid, "status": s["status"],
                                "error": _redact_text(s.get("error") or "")})
                    return

            # 2) 实时循环：done 后继续等自动总结的终态；超时自动释放连接
            # 事件由 publish 经 call_soon_threadsafe 投递到 asyncio.Queue，
            # 这里只做异步等待，不再占用线程轮询阻塞队列。
            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                if await request.is_disconnected():
                    break
                try:
                    item = await asyncio.wait_for(q.get(), 1.0)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                eid = (f"seg-{item['idx']}" if item.get("type") == "segment"
                       else f"evt-{item.get('seq')}")
                yield _sse(item, eid)
                if (item.get("type") == "summary"
                        and item.get("status") in ("done", "failed", "skipped")):
                    break
        finally:
            events.unsubscribe(vid, q)

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "Connection": "keep-alive",
                 "X-Accel-Buffering": "no"})


def _allowed_stream_path(vid, v, video_path):
    """校验 /stream 可读文件。

    只允许两类：work/<vid> 内产物，或 local 任务 source 指向的同一个已授权
    本地媒体 realpath。返回可安全返回的 realpath；不允许返回 None。
    """
    if not re.fullmatch(r"[0-9a-f]{12}", vid or ""):
        return None
    real = _realpath(video_path)
    if not real or not os.path.isfile(real):
        return None
    workdir = _realpath(os.path.join(_work_root(), vid))
    if workdir and _within_dir(real, workdir):
        return real
    if v.get("platform") == "local":
        src_real = _realpath(v.get("source") or "")
        if src_real == real and _is_media_path(real):
            return real
    return None


def _cover_in_workdir(vid, rel_path) -> bool:
    """封面路径必须严格位于 work/<vid> 目录内。"""
    if not re.fullmatch(r"[0-9a-f]{12}", vid or "") or not rel_path:
        return False
    workdir = _realpath(os.path.join(_work_root(), vid))
    full = _realpath(os.path.join(_data_dir(), rel_path))
    return bool(workdir and _within_dir(full, workdir))


@app.get("/api/videos/{vid}/stream")
def stream(vid: str):
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    path = _allowed_stream_path(vid, v, v.get("video_path") or "")
    if not path:
        raise HTTPException(404, "视频文件不存在")
    return FileResponse(path, media_type=_media_type(path))


COVER_RETRY_SECONDS = 24 * 3600


def _cover_failed_recently(v) -> bool:
    """封面下载是否处于 24h 负缓存期内：失败后短期不再外呼，避免列表反复请求。"""
    raw = v.get("cover_failed_at")
    if not raw:
        return False
    try:
        failed_at = time.mktime(time.strptime(str(raw), "%Y-%m-%d %H:%M:%S"))
    except (TypeError, ValueError, OverflowError):
        return False
    return (time.time() - failed_at) < COVER_RETRY_SECONDS


_COVER_REFRESH_LOCK = threading.Lock()
_COVER_REFRESHING = set()
_COVER_REFRESH_SLOTS = threading.BoundedSemaphore(2)


def _cover_rel_to_data(vid, saved):
    """把 metadata 返回的封面路径换算成相对 DATA_DIR 的入库路径。

    metadata 以程序目录为基准返回路径（冻结版是 ``_MEIPASS``），而封面实际
    落在 ``DATA_DIR/work/<vid>``；把 metadata.BASE 当成 DATA_DIR 拼接会解析到
    错误位置。这里以任务目录为准定位真实文件，再换算回 DATA_DIR：
    - metadata 返回相对路径时依次尝试程序目录、DATA_DIR 与任务目录；
    - 程序目录与 DATA_DIR 不同盘时 ``os.path.relpath`` 抛 ValueError，退回
      ``work/<vid>/<文件名>``。
    返回空串表示找不到任务目录内的封面（含越界路径）。
    """
    if not saved:
        return ""
    workdir = os.path.abspath(os.path.join(_work_root(), vid))
    if os.path.isabs(saved):
        candidates = [saved]
    else:
        candidates = [
            os.path.join(metadata.BASE, saved),
            os.path.join(_data_dir(), saved),
            os.path.join(workdir, os.path.basename(saved)),
        ]
    for candidate in candidates:
        full = os.path.abspath(candidate)
        if not os.path.isfile(full) or not _within_dir(full, workdir):
            continue
        try:
            rel = os.path.relpath(full, _data_dir())
        except ValueError:                  # 跨盘：DATA_DIR 与封面所在盘不同
            rel = ""
        if rel and rel != ".." and not rel.startswith(".." + os.sep):
            return rel.replace("\\", "/")
        inner = os.path.relpath(full, workdir).replace("\\", "/")
        return "work/%s/%s" % (vid, inner)
    return ""


def _refresh_cover(vid, force=False):
    """抓取并缓存远端封面；返回相对数据目录的路径，失败返回空串。

    只在后台线程或显式调用中执行网络与落库，GET /cover 本身保持只读。
    """
    v = db.get(vid)
    if not v:
        return ""
    if not force and _cover_failed_recently(v):
        return ""
    url = v.get("thumbnail_url") or ""
    if not url:
        return ""
    workdir = os.path.join(_work_root(), vid)
    saved = metadata.download_thumbnail(url, workdir)
    rel = _cover_rel_to_data(vid, saved)
    if rel and _cover_in_workdir(vid, rel) \
            and os.path.isfile(os.path.join(_data_dir(), rel)):
        db.update(vid, cover_path=rel, cover_failed_at=None)
        events.publish(vid, {"type": "cover"})
        return rel
    db.update(vid, cover_failed_at=db.now())
    return ""


def _schedule_cover_refresh(vid):
    """为同一视频只调度一个后台封面抓取；返回是否新启动。"""
    with _COVER_REFRESH_LOCK:
        if vid in _COVER_REFRESHING:
            return False
        _COVER_REFRESHING.add(vid)
    if not _COVER_REFRESH_SLOTS.acquire(blocking=False):
        with _COVER_REFRESH_LOCK:
            _COVER_REFRESHING.discard(vid)
        return False

    def work():
        try:
            _refresh_cover(vid)
        except Exception:
            pass
        finally:
            _COVER_REFRESH_SLOTS.release()
            with _COVER_REFRESH_LOCK:
                _COVER_REFRESHING.discard(vid)

    threading.Thread(target=work, daemon=True, name=f"cover-refresh-{vid}").start()
    return True


def _cover_placeholder(v, extra_headers=None):
    label = html.escape((v.get("platform") or "video")[:12])
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="160" height="90" viewBox="0 0 160 90">'
           f'<rect width="160" height="90" rx="10" fill="#e9edf5"/>'
           f'<text x="80" y="52" text-anchor="middle" font-family="sans-serif" '
           f'font-size="14" fill="#7b8492">{label}</text></svg>')
    headers = {"Cache-Control": "no-store"}
    headers.update(extra_headers or {})
    return Response(svg, media_type="image/svg+xml", headers=headers)


@app.get("/api/videos/{vid}/cover")
def cover(vid: str):
    """任务封面：GET 只读缓存/占位图，远端抓取交给后台任务。

    缓存封面只允许来自 work/<vid> 目录，越界/非法路径直接 404，不泄露文件内容。
    缓存未命中且有平台封面时立即返回占位图并调度一次后台抓取；抓取成功后
    发布 cover 事件，列表轮询即可换上新封面。失败记 cover_failed_at 做 24h
    负缓存，避免反复外呼。
    """
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    path = v.get("cover_path")
    if path:
        if not _cover_in_workdir(vid, path):
            raise HTTPException(404, "封面不存在")
        full = os.path.join(_data_dir(), path)
        if os.path.isfile(full):
            return FileResponse(full)
    if v.get("thumbnail_url") and not _cover_failed_recently(v):
        scheduled = _schedule_cover_refresh(vid)
        return _cover_placeholder(
            v, {"X-Cover-Refresh": "1" if scheduled else "0"})
    return _cover_placeholder(v)


def _search_video_meta():
    """全局搜索结果展示“来自哪个视频”：只读 id/title/platform，不改旧字段。"""
    with db.conn() as c:
        rows = c.execute("SELECT id, title, platform FROM videos").fetchall()
    out = {}
    for row in rows:
        title = row["title"] or ""
        out[row["id"]] = {
            "video_title": metadata.clean_title(title) or title,
            "platform": row["platform"] or "",
        }
    return out


def _attach_video_meta(items, meta):
    for item in items:
        info = meta.get(item.get("video_id"))
        if info:
            item.update(info)
    return items


SEARCH_ASSET_FIELDS = ("index", "id", "kind", "label", "url", "motion", "motion_url",
                       "source_ref")


def _search_asset_lookup(video_id, cache):
    """按 id/source_ref/index/label 建素材映射；每个任务只读一次 timeline。"""
    if video_id in cache:
        return cache[video_id]
    lookup = {}
    try:
        assets = db.get_timeline(video_id).get("assets") or []
    except Exception:
        assets = []
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        for key in (asset.get("id"), asset.get("source_ref"),
                    asset.get("index"), asset.get("label")):
            if key is None or key == "":
                continue
            lookup[str(key)] = asset
        # 旧图片块可能只带“图4/动图4”标签，而素材展示名已改成“动图1”；
        # 追加位置别名，保证旧结果仍能定位到同一素材。
        index = asset.get("index")
        if isinstance(index, int) and index > 0:
            lookup.setdefault(f"图{index}", asset)
            lookup.setdefault(f"动图{index}", asset)
    cache[video_id] = lookup
    return lookup


def _attach_search_assets(rows):
    """图片来源命中（字幕/画面文字/画面语义）补可跳转的素材信息。

    主视频行来源字段为 NULL 且不附 asset，前端仍按时间 seek；
    图片行动态带 asset/asset_index，前端切到对应 图N/动图N，
    不会把没有主视频时间轴的图片结果伪装成 00:00。
    """
    cache = {}
    for row in rows:
        if str(row.get("source_kind") or "").lower() != "image":
            continue
        lookup = _search_asset_lookup(row.get("video_id"), cache)
        asset = lookup.get(str(row.get("source_ref") or "").strip()) \
            or lookup.get(str(row.get("source_label") or "").strip())
        if not isinstance(asset, dict):
            continue
        info = {key: asset.get(key) for key in SEARCH_ASSET_FIELDS if key in asset}
        if not info:
            continue
        row["asset"] = info
        if info.get("index") is not None:
            row["asset_index"] = info["index"]


@app.get("/api/search")
def search(q: str, vid: str | None = None, src: str = "all"):
    """按内容类型严格隔离搜索。src: asr | ocr | visual | ent | all。
    - asr：只搜字幕转写 segments
    - ocr：画面范围——同时搜画面文字 ocr_blocks 与画面语义 visual_blocks，
      用 src 区分来源（ocr / visual），每条带 video_id 与 start 供跳转
    - visual：只搜画面语义 visual_blocks
    - ent：只搜 LLM 实体（与中间/右侧实体面板同源，固定类别词表）
    - all：兼容旧调用，字幕转写+画面文字+画面语义（不含实体）
    """
    q = (q or "").strip()
    if len(q) < 1 or src not in ("asr", "ocr", "visual", "ent", "all"):
        return {"items": []}
    needle = q.lower()

    if src == "ent":
        # 实体搜索只读当前 summaries.entities；旧 tools 已在数据库迁移时转换。
        items = []
        with db.conn() as c:
            if vid:
                rows = c.execute(
                    "SELECT video_id, entities FROM summaries "
                    "WHERE video_id=? AND entities!=''", (vid,)).fetchall()
            else:
                rows = c.execute(
                    "SELECT video_id, entities FROM summaries WHERE entities!=''").fetchall()
        for r in rows:
            try:
                ents = json.loads(r["entities"]) if r["entities"] else []
            except Exception:
                ents = []
            for e in (item for item in ents if isinstance(item, dict)):
                blob = " ".join(str(e.get(k) or "") for k in ("name", "context", "evidence", "type"))
                if needle not in blob.lower():
                    continue
                raw_t = e.get("t")
                start = None
                if raw_t not in (None, ""):
                    try:
                        start = float(raw_t)
                    except (TypeError, ValueError):
                        start = None
                item = {"video_id": r["video_id"], "start": start,
                        "text": f"[{e.get('type','')}] {e.get('name','')}",
                        "src": "ent", "type": e.get("type", "")}
                for key in ("source_kind", "source_ref", "source_label",
                            "display_order", "asset_index", "image_index"):
                    if e.get(key) not in (None, ""):
                        item[key] = e[key]
                items.append(item)
        # 图片实体没有主视频时间轴：start 保持 None 并排最后，不伪装成 00:00。
        items.sort(key=lambda x: (x.get("start") is None, x.get("start") or 0))
        items = items[:50]
        _attach_search_assets(items)
        if not vid:
            _attach_video_meta(items, _search_video_meta())
        return {"items": items}

    # LIKE 按字面值匹配：用户输入里的 % / _ / 反斜杠都是普通字符，
    # 先转义再配 ESCAPE '\'，否则 q='%' 会命中全部行。
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    like = f"%{escaped}%"

    def visual_rows(c):
        # 画面语义按描述与画面原文（verbatim）双字段匹配；只在命中原文、描述里
        # 看不到查询词时把原文附上，结果行才看得到命中词（前端高亮依赖 text）。
        out = []
        for r in c.execute(
                "SELECT video_id, start, text, verbatim, frame, "
                "source_kind, source_ref, source_label, display_order "
                "FROM visual_blocks "
                "WHERE text LIKE ? ESCAPE '\\' OR verbatim LIKE ? ESCAPE '\\'",
                (like, like)):
            text = r["text"] or ""
            verbatim = r["verbatim"] or ""
            if verbatim and needle not in text.lower():
                text = f"{text}（画面原文：{verbatim}）" if text else verbatim
            out.append({"video_id": r["video_id"], "start": r["start"],
                        "text": text, "src": "visual",
                        "frame": r["frame"] or "",
                        "source_kind": r["source_kind"],
                        "source_ref": r["source_ref"],
                        "source_label": r["source_label"],
                        "display_order": r["display_order"]})
        return out

    def asr_rows(c):
        return [dict(r) for r in c.execute(
            "SELECT video_id, start, text, 'asr' AS src, "
            "source_kind, source_ref, source_label, display_order FROM segments "
            "WHERE text LIKE ? ESCAPE '\\'",
            (like,))]

    with db.conn() as c:
        if src == "asr":
            rows = asr_rows(c)
        elif src == "visual":
            rows = visual_rows(c)
        elif src == "ocr":
            rows = [dict(r) for r in c.execute(
                "SELECT video_id, start, text, 'ocr' AS src, "
                "source_kind, source_ref, source_label, display_order FROM ocr_blocks "
                "WHERE text LIKE ? ESCAPE '\\'",
                (like,))] + visual_rows(c)
        else:  # all（兼容旧调用：字幕转写+画面文字+画面语义）
            rows = asr_rows(c) + [dict(r) for r in c.execute(
                "SELECT video_id, start, text, 'ocr' AS src, "
                "source_kind, source_ref, source_label, display_order FROM ocr_blocks "
                "WHERE text LIKE ? ESCAPE '\\'",
                (like,))] + visual_rows(c)
    if vid:
        rows = [r for r in rows if r["video_id"] == vid]
    # 图片块没有主视频时间轴（start=NULL），不能和数字直接比较；None 始终排在最后。
    rows.sort(key=lambda x: (x.get("start") is None, x.get("start") or 0))
    rows = rows[:50]
    _attach_search_assets(rows)
    if not vid:
        _attach_video_meta(rows, _search_video_meta())
    return {"items": rows}


# ------------------------------------------------------------------ 多格式导出
EXPORT_FORMATS = {
    "md": ("text/markdown", "md"),
    "srt": ("application/x-subrip", "srt"),
    "vtt": ("text/vtt", "vtt"),
    "txt": ("text/plain", "txt"),
}


def _export_content(vid, video, timeline, fmt):
    # TXT 与 MD 内容一致：都是「YAML + AI 总结 + 字幕/画面时间轴」的完整 Markdown，
    # 只是扩展名/媒体类型不同；纯逐字稿已不再作为 txt 导出。
    if fmt in ("md", "txt"):
        summary = db.get_summary(vid) or {}
        return exporter.export_markdown(video, timeline, summary)
    segments = timeline.get("segments") or []
    speakers = timeline.get("speakers") or []
    if fmt == "srt":
        return exporter.export_srt(segments, speakers)
    return exporter.export_vtt(segments, speakers)


@app.get("/api/videos/{vid}/export")
def export_video(vid: str, fmt: str = "md"):
    """按任务导出 Markdown / SRT / VTT / TXT，响应头使用 RFC 5987 文件名。"""
    fmt = (fmt or "md").strip().lower()
    if fmt not in EXPORT_FORMATS:
        raise HTTPException(400, "fmt 只能是 md/srt/vtt/txt")
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    timeline = db.get_timeline(vid)
    content = _export_content(vid, v, timeline, fmt)
    title = metadata.clean_title(v.get("title") or "") or "未命名"
    filename = exporter.safe_filename(title, fmt)
    ascii_name = filename.encode("ascii", "ignore").decode("ascii") or f"export.{fmt}"
    disposition = (f"attachment; filename=\"{ascii_name}\"; "
                   f"filename*=UTF-8''{quote(filename, safe='')}")
    media_type = EXPORT_FORMATS[fmt][0]
    return Response(content, media_type=media_type,
                    headers={"Content-Disposition": disposition})


@app.get("/api/videos/{vid}/export-video")
def export_video_file(vid: str):
    """视频导出：下载任务的原视频文件（附件下载）。"""
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    path = _allowed_stream_path(vid, v, v.get("video_path") or "")
    if not path:
        raise HTTPException(404, "视频文件不存在")
    title = metadata.clean_title(v.get("title") or "") or "视频"
    ext = os.path.splitext(path)[1].lstrip(".") or "mp4"
    filename = exporter.safe_filename(title, ext)
    return FileResponse(path, media_type=_media_type(path), filename=filename)


@app.post("/api/videos/{vid}/reveal")
def reveal_in_folder(vid: str):
    """在文件管理器中打开该任务视频所在文件夹（或 work/<vid> 产物目录）。"""
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    target = None
    candidates = [v.get("video_path") or ""]
    if v.get("platform") == "local":
        candidates.append(v.get("source") or "")
    for candidate in candidates:
        if not candidate:
            continue
        real = _realpath(candidate)
        if real and os.path.isfile(real):
            target = os.path.dirname(real)
            break
    if not target:
        workdir = _realpath(os.path.join(_work_root(), vid))
        if workdir and os.path.isdir(workdir):
            target = workdir
    if not target:
        raise HTTPException(404, "找不到视频所在文件夹")
    try:
        if os.name == "nt":
            os.startfile(target)      # noqa: S606 - 打开本机文件夹，目标已校验
        else:
            subprocess.Popen(["xdg-open", target])
    except OSError as exc:
        raise HTTPException(500, f"打开文件夹失败：{exc}") from exc
    return {"ok": True, "path": target}


# ------------------------------------------------------------------ Video Q&A
class QaReq(BaseModel):
    question: str


@app.get("/api/videos/{vid}/qa")
def list_qa(vid: str):
    if not db.get(vid):
        raise HTTPException(404, "任务不存在")
    return {"messages": db.list_qa_messages(vid)}


@app.post("/api/videos/{vid}/qa")
def ask_qa(vid: str, req: QaReq):
    if not db.get(vid):
        raise HTTPException(404, "任务不存在")
    question = (req.question or "").strip()
    if not question:
        raise HTTPException(400, "请输入要追问的问题")
    history = db.list_qa_messages(vid, limit=llm_summary.QA_HISTORY_MAX_MESSAGES)
    try:
        result = llm_summary.ask_video(
            vid, question,
            history=[{"role": row["role"], "content": row["content"]} for row in history])
    except llm_summary.SummarizeError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:  # noqa: BLE001 - LLM/网络错误统一转可读响应
        raise HTTPException(500, llm_summary.friendly_error(exc))
    return result


def _ndjson_headers():
    return {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"}


@app.post("/api/videos/{vid}/qa/stream")
def ask_qa_stream(vid: str, req: QaReq):
    """以 SSE 返回追问的真实连接、增量、完成与错误事件。"""
    if not db.get(vid):
        raise HTTPException(404, "任务不存在")
    question = (req.question or "").strip()
    if not question:
        raise HTTPException(400, "请输入要追问的问题")
    history = db.list_qa_messages(vid, limit=llm_summary.QA_HISTORY_MAX_MESSAGES)
    history = [{"role": row["role"], "content": row["content"]} for row in history]

    def gen():
        try:
            for event in llm_summary.ask_video_stream(vid, question, history=history):
                yield _sse(event)
        except Exception as exc:
            yield _sse({"type": "error", "cancelled": False,
                        "message": llm_summary.friendly_error(exc)})

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers=_ndjson_headers())


@app.delete("/api/videos/{vid}/qa")
def clear_qa(vid: str):
    if not db.get(vid):
        raise HTTPException(404, "任务不存在")
    removed = db.clear_qa_messages(vid)
    return {"ok": True, "deleted": removed}


# ------------------------------------------------------------------ 批量导入
class BatchCreateReq(BaseModel):
    urls: list[str]
    force: bool = False
    background: bool = False


BATCH_IMPORT_MAX = 50
BATCH_URL_MAX_CHARS = 2048
BATCH_JOB_TTL_SECONDS = 3600
_BATCH_JOBS = {}
_BATCH_JOBS_LOCK = threading.Lock()


def _batch_urls(raw_urls):
    """统一清洗并限界：条数、单条长度都在读元数据/下载之前拒绝。"""
    urls = []
    for raw in raw_urls or []:
        url = str(raw or "").strip()
        if not url:
            continue
        if len(url) > BATCH_URL_MAX_CHARS:
            raise HTTPException(
                400, f"单条链接最长 {BATCH_URL_MAX_CHARS} 个字符")
        urls.append(url)
    if not urls:
        raise HTTPException(400, "请至少提供一条链接")
    if len(urls) > BATCH_IMPORT_MAX:
        raise HTTPException(400, f"单次最多导入 {BATCH_IMPORT_MAX} 条链接")
    return urls


def _batch_create_one(url, force):
    """单条导入的失败隔离；返回 (item, is_reused)。"""
    try:
        payload = create(CreateReq(url=url, force=force))
    except HTTPException as exc:
        message = _redact_text(str(exc.detail))
        return ({"url": url, "ok": False, "error": message,
                 "status": exc.status_code}, False)
    except Exception as exc:  # noqa: BLE001 - 单条失败不阻断其余链接
        message = _redact_text(f"{type(exc).__name__}: {str(exc)[:200]}")
        return {"url": url, "ok": False, "error": message}, False
    is_reused = bool(payload.get("reused"))
    item = {"url": url, "ok": True, "reused": is_reused}
    item.update(payload)
    return item, is_reused


def _purge_batch_jobs(now=None):
    now = time.time() if now is None else now
    with _BATCH_JOBS_LOCK:
        for job_id, job in list(_BATCH_JOBS.items()):
            if now - job["updated_at"] > BATCH_JOB_TTL_SECONDS:
                _BATCH_JOBS.pop(job_id, None)


def _batch_snapshot(job):
    return {key: (list(value) if isinstance(value, list) else value)
            for key, value in job.items()
            if key not in ("thread",)}


def _batch_run(job_id, urls, force):
    try:
        for url in urls:
            item, is_reused = _batch_create_one(url, force)
            with _BATCH_JOBS_LOCK:
                job = _BATCH_JOBS.get(job_id)
                if job is None:
                    return
                job["processed"] += 1
                job["updated_at"] = time.time()
                if item.get("ok"):
                    job["reused" if is_reused else "created"] += 1
                else:
                    job["errors"].append({
                        "url": url,
                        "error": item.get("error", ""),
                        **({"status": item["status"]} if "status" in item else {}),
                    })
                job["items"].append(item)
    finally:
        with _BATCH_JOBS_LOCK:
            job = _BATCH_JOBS.get(job_id)
            if job is not None:
                job["status"] = "done"
                job["finished_at"] = db.now()
                job["updated_at"] = time.time()


def _new_batch_job(urls):
    job_id = secrets.token_hex(8)
    job = {
        "job_id": job_id, "status": "running", "total": len(urls),
        "processed": 0, "created": 0, "reused": 0, "errors": [], "items": [],
        "started_at": db.now(), "finished_at": "", "updated_at": time.time(),
    }
    with _BATCH_JOBS_LOCK:
        _BATCH_JOBS[job_id] = job
    return job


@app.post("/api/videos/batch")
def batch_create(req: BatchCreateReq):
    """批量导入：默认同步返回逐条结果；background=true 时返回可轮询的作业号。"""
    _require_setup_completed()
    urls = _batch_urls(req.urls)
    if req.background:
        _purge_batch_jobs()
        job = _new_batch_job(urls)
        thread = threading.Thread(
            target=_batch_run, args=(job["job_id"], urls, bool(req.force)),
            daemon=True, name=f"batch-import-{job['job_id']}")
        job["thread"] = thread
        thread.start()
        return {"job_id": job["job_id"], "status": "running",
                "total": job["total"], "processed": 0,
                "poll": f"/api/batch-imports/{job['job_id']}"}
    items, errors = [], []
    created = reused = 0
    for url in urls:
        item, is_reused = _batch_create_one(url, bool(req.force))
        if not item.get("ok"):
            entry = {"url": url, "error": item.get("error", "")}
            if "status" in item:
                entry["status"] = item["status"]
            errors.append(entry)
        elif is_reused:
            reused += 1
        else:
            created += 1
        items.append(item)
    return {"items": items, "created": created, "reused": reused, "errors": errors}


@app.get("/api/batch-imports/{job_id}")
def batch_status(job_id: str):
    """后台批量导入进度：processed/total 与逐条结果，完成后保留一小时。"""
    _purge_batch_jobs()
    with _BATCH_JOBS_LOCK:
        job = _BATCH_JOBS.get(job_id)
        if job is None:
            raise HTTPException(404, "批量导入任务不存在或已过期")
        return _batch_snapshot(job)


class PlaylistReq(BaseModel):
    url: str


@app.post("/api/parse/playlist")
def parse_playlist(req: PlaylistReq):
    """预览 B 站分 P / 合集，返回可勾选条目；异常降级为单条目。"""
    raw = (req.url or "").strip()
    if not raw:
        raise HTTPException(400, "请输入链接或分享文案")
    try:
        return metadata.parse_playlist(raw)
    except ValueError:
        raise HTTPException(400, "链接格式无效，请检查后重新粘贴")


# ------------------------------------------------------------------ 抽帧缩略图
FRAME_NAME_RE = re.compile(r"^f_\d{5}\.jpg$")


def _frames_dir(vid):
    return os.path.join(_work_root(), vid)


def _valid_task_id(vid):
    return bool(re.fullmatch(r"[0-9a-f]{12}", vid or ""))


@app.get("/api/videos/{vid}/frames")
def list_frames(vid: str):
    if not _valid_task_id(vid):
        raise HTTPException(404, "任务不存在")
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    frame_dir = os.path.join(_frames_dir(vid), "frames")
    try:
        names = sorted(name for name in os.listdir(frame_dir) if FRAME_NAME_RE.match(name))
    except OSError:
        names = []
    try:
        duration = max(0.0, float(v.get("duration") or 0))
    except (TypeError, ValueError):
        duration = 0.0
    interval = (duration / len(names)) if names and duration else 1.0
    items = []
    for name in names:
        index = int(name[2:7])
        items.append({
            "name": name,
            "index": index,
            "t": round((index - 1) * interval, 3),
            "url": f"/api/videos/{vid}/frames/{name}",
        })
    return {"items": items, "count": len(items), "duration": duration}


@app.get("/api/videos/{vid}/frames/{frame_name}")
def get_frame(vid: str, frame_name: str):
    if not _valid_task_id(vid) or not FRAME_NAME_RE.match(frame_name or ""):
        raise HTTPException(404, "帧不存在")
    if not db.get(vid):
        raise HTTPException(404, "任务不存在")
    frame_dir = os.path.join(_frames_dir(vid), "frames")
    full = os.path.join(frame_dir, frame_name)
    if not _within_dir(full, frame_dir) or not os.path.isfile(full):
        raise HTTPException(404, "帧不存在")
    return FileResponse(full, media_type="image/jpeg")


# ------------------------------------------------------------------ 混合内容素材
def _task_assets(vid):
    """返回时间线里经过规范化的图片素材及所属任务。"""
    if not _valid_task_id(vid):
        return None, []
    video = db.get(vid)
    if not video:
        return None, []
    timeline_data = db.get_timeline(vid)
    assets = timeline_data.get("assets") or (timeline_data.get("manifest") or {}).get("assets") or []
    return video, [item for item in assets if isinstance(item, dict)]


@app.get("/api/videos/{vid}/assets")
def list_content_assets(vid: str):
    video, assets = _task_assets(vid)
    if not video:
        raise HTTPException(404, "任务不存在")
    return {"items": assets, "count": len(assets),
            "content_kind": video.get("content_kind") or ""}


def _extension_media_type(path, kind):
    """按扩展名取可靠 MIME：复用 content_assets 的映射，再退回 mimetypes。

    Windows 的 mimetypes 会读注册表，.webp 等类型可能缺失或被改写；素材
    扩展名是确定信息，必须优先于系统猜测。
    """
    ext = os.path.splitext(str(path or ""))[1].lower()
    mapping = {"image": "_IMAGE_EXTENSIONS", "video": "_VIDEO_EXTENSIONS",
               "audio": "_AUDIO_EXTENSIONS"}.get(kind)
    table = getattr(content_assets, mapping, None) if mapping else None
    if isinstance(table, dict) and ext in table:
        return table[ext]
    return mimetypes.guess_type(path, strict=False)[0] or ""


def _asset_media_type(asset, path, kind):
    declared = str(asset.get("content_type") or "").split(";")[0].strip().lower()
    if declared.startswith(kind + "/"):
        return declared
    guessed = _extension_media_type(path, kind)
    return guessed if guessed.startswith(kind + "/") else ""


def _asset_by_index(video, assets, index, kind="image"):
    if not video or index < 1:
        return None
    asset = next((item for item in assets
                  if int(item.get("index") or item.get("order") or 0) == index), None)
    if not asset or str(asset.get("kind") or "image") != kind:
        return None
    return asset


@app.get("/api/videos/{vid}/assets/{index}")
def get_content_asset(vid: str, index: int):
    """只返回清单内、任务目录中的静态图片，拒绝越界和任意文件读取。"""
    video, assets = _task_assets(vid)
    asset = _asset_by_index(video, assets, index, "image")
    if not asset:
        raise HTTPException(404, "素材不存在")
    workdir = db._manifest_workdir(video.get("manifest_path"), video.get("workdir"))
    if not workdir:
        raise HTTPException(404, "素材不存在")
    try:
        path = content_assets.asset_path(workdir, asset)
    except (ValueError, OSError):
        raise HTTPException(404, "素材不存在")
    if not path or not os.path.isfile(path):
        raise HTTPException(404, "素材文件不存在")
    media_type = _asset_media_type(asset, path, "image")
    if not media_type:
        raise HTTPException(404, "素材不是图片")
    return FileResponse(path, media_type=media_type)


@app.get("/api/videos/{vid}/assets/{index}/motion")
def get_content_asset_motion(vid: str, index: int):
    """实况/动图的播放资源：只读任务目录清单内的 live_video_path。

    实况不是 main_video_path，素材 kind 仍是 image；越界路径、目录外文件
    与非视频文件一律 404，绝不透出任意本地文件。
    """
    video, assets = _task_assets(vid)
    asset = _asset_by_index(video, assets, index, "image")
    if not asset:
        raise HTTPException(404, "素材不存在")
    relpath = str(asset.get("live_video_path") or "").strip()
    if not relpath:
        raise HTTPException(404, "该素材没有动态资源")
    workdir = db._manifest_workdir(video.get("manifest_path"), video.get("workdir"))
    if not workdir:
        raise HTTPException(404, "素材不存在")
    try:
        path = content_assets.asset_path(workdir, {"path": relpath})
    except (ValueError, OSError):
        raise HTTPException(404, "动态资源不存在")
    if not path or not os.path.isfile(path):
        raise HTTPException(404, "动态资源文件不存在")
    media_type = _asset_media_type(asset, path, "video")
    if not media_type:
        raise HTTPException(404, "动态资源不是视频")
    return FileResponse(path, media_type=media_type)


# ------------------------------------------------------------------ 说话人撤销
@app.delete("/api/videos/{vid}/speakers/{speaker}")
def delete_speaker_alias(vid: str, speaker: str):
    """撤销说话人的自动/手动别名，并推送最新 speakers 事件。"""
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    speaker = db.speaker_id(speaker)
    with db.conn() as c:
        cur = c.execute(
            "DELETE FROM speaker_aliases WHERE video_id=? AND speaker=?", (vid, speaker))
        removed = cur.rowcount
    segments = db.get_timeline(vid)["segments"]
    events.publish(vid, {"type": "speakers", "speaker_defs": db.get_speakers(vid),
                         "speakers": [s.get("speaker") for s in segments]})
    return {"ok": True, "speaker": speaker, "removed": removed}


# ------------------------------------------------------------------ 设置
class ExtensionPairReq(BaseModel):
    token: str
    # 新版插件显式声明使用短码换独立令牌协议。
    upgrade: bool = True


@app.post("/api/settings/extension-token")
def generate_extension_token():
    """生成一次性配对码，并在本响应里只返回这一次。

    新码同时作废旧配对（清 Origin 与旧 Bearer）。配对码本身不是凭据：
    它只能在配对入口消费一次，由服务端独立签发 Bearer；生成到配对之间
    不存在任何可用的长期令牌。
    """
    token = secrets.token_urlsafe(32)
    db.save_settings({"extension_pair_code": token, "extension_token": "",
                      "extension_origin": ""})
    return {"token": token}


EXTENSION_STORE_URL = (
    "https://microsoftedge.microsoft.com/addons/detail/"
    "kjigmjodcilfkbcbmiejgbhclifipgph"
)


@app.post("/api/system/open-extension-store")
def open_extension_store_api():
    """在用户本机浏览器中直接打开官方 Microsoft Edge 扩展商店安装页。"""
    try:
        from packaging import setup_wizard
        opened, browser, error = setup_wizard.open_extension_store(EXTENSION_STORE_URL)
    except Exception:
        import webbrowser
        opened = bool(webbrowser.open(EXTENSION_STORE_URL))
        browser = "default" if opened else ""
        error = "" if opened else "未能自动打开浏览器"
    return {
        "ok": bool(opened),
        "url": EXTENSION_STORE_URL,
        "browser": browser,
        "error": error,
    }


@app.post("/api/extension/pair")
def pair_extension(req: ExtensionPairReq, request: Request):
    origin = request.headers.get("origin", "")
    if not _is_extension_origin(origin):
        raise HTTPException(403, "插件来源无效")
    # 先校验来源再消费配对码：错误来源不得烧掉用户手里的码。
    # take_pair_code 读+比对+删除，同一个码只有一次成功，成功后码即清除。
    if not db.take_pair_code(req.token):
        raise HTTPException(403, "配对码无效或已被使用")
    access_token = secrets.token_urlsafe(32)
    db.save_settings({"extension_origin": origin, "extension_token": access_token})
    return {"ok": True, "origin": origin, "access_token": access_token,
            "extension_token": access_token, "upgraded": True}


@app.get("/api/settings")
def get_settings():
    return db.get_settings()


def _validate_api_base(value: str):
    """api_base 只允许 https，或 http://127.0.0.1 / http://localhost。"""
    if not value:
        raise HTTPException(400, "api_base 不能为空")
    try:
        parts = urlsplit(value)
    except ValueError:
        raise HTTPException(400, "api_base 格式无效")
    if parts.scheme == "https":
        if not parts.hostname:
            raise HTTPException(400, "api_base 格式无效")
        return
    if parts.scheme == "http" and _is_local_host(parts.hostname):
        return
    raise HTTPException(400, "api_base 仅允许 https 或 http://127.0.0.1/localhost")


@app.get("/api/providers")
def list_providers():
    """固定服务商预设：只有公开路由信息，不含任何密钥或环境变量。"""
    return {"providers": providers.get_presets()}


@app.get("/api/search-providers")
def list_search_providers():
    """联网检索服务商清单（公开信息，不含密钥）。"""
    return {"providers": websearch.list_providers()}


@app.get("/api/summary-templates")
def list_summary_templates():
    """内置总结模板清单，供前端模板选择器渲染。"""
    return {"templates": llm_summary.list_templates()}


def _draft_search_config(values: dict):
    """解析检索测试草稿：空/掩码回退已保存值，__CLEAR__ 只允许环境变量兜底。"""
    raw_provider = values.get("search_provider")
    provider = raw_provider.strip().lower() if isinstance(raw_provider, str) else ""
    if not provider:
        provider = (db.get_setting("search_provider", "") or "").strip().lower()
    provider = provider or websearch.DEFAULT_PROVIDER
    if provider not in websearch.PROVIDERS:
        raise HTTPException(400, "search_provider 只能是 deepseek 或留空")

    cleaned, cleared = _draft_secret_values(values, ("search_api_key",))
    key = cleaned.get("search_api_key") or ""
    if "search_api_key" in cleared:
        key = ""
    elif not key:
        key = db.get_setting("search_api_key", "") or ""
    if not key:
        key = os.environ.get(websearch.PROVIDERS[provider]["env"], "")
    return provider, key


@app.post("/api/settings/test-search")
def test_search(req: SettingsReq | None = None):
    """用未保存的草稿测试联网检索配置，不写库。"""
    values = dict(req.values or {}) if req else {}
    try:
        _validate_settings(values)
        provider, key = _draft_search_config(values)
    except HTTPException as exc:
        return {"ok": False, "error": str(exc.detail)}
    if not key:
        return {"ok": False, "provider": provider,
                "error": "未配置该检索服务商的 API Key"}
    try:
        ok = bool(websearch.test_connection(provider, key))
    except Exception as exc:  # noqa: BLE001 - 网络/解析异常统一转为可读结果
        return {"ok": False, "provider": provider,
                "error": _redact_text(str(exc)[:300], (key,))}
    if not ok:
        return {"ok": False, "provider": provider,
                "error": "检索服务连接失败，请检查 API Key 与网络"}
    return {"ok": True, "provider": provider}


def _models_url(api_base: str) -> str:
    base = (api_base or "").strip().rstrip("/")
    suffix = "/chat/completions"
    if base.endswith(suffix):
        base = base[:-len(suffix)]
    return base + "/models"


def _vision_model_notice(model):
    """保存/测试视觉配置时的中文提醒；空字符串表示模型 id 看起来支持视觉。"""
    return vision_understanding.vision_model_warning(model)


def _models_config(values: dict):
    """草稿优先，空值/掩码才回退已保存设置或环境变量。"""
    if "vision_api_base" in values or "vision_api_key" in values:
        api_base = values.get("vision_api_base", "")
        if not isinstance(api_base, str):
            raise HTTPException(400, "vision_api_base 格式无效")
        api_base = api_base.strip() or db.get_setting("vision_api_base", "")
        if not api_base:
            raise HTTPException(400, "请先填写画面语义模型 API 地址")
        _validate_api_base(api_base)

        api_key = values.get("vision_api_key", "")
        if not isinstance(api_key, str):
            raise HTTPException(400, "vision_api_key 格式无效")
        api_key = api_key.strip()
        if api_key == "__CLEAR__":
            api_key = os.environ.get("VISION_API_KEY", "")
        elif not api_key or "***" in api_key:
            api_key = (db.get_setting("vision_api_key", "")
                       or os.environ.get("VISION_API_KEY", ""))
        return api_base, api_key

    api_base = values.get("api_base", "")
    if not isinstance(api_base, str):
        raise HTTPException(400, "api_base 格式无效")
    api_base = api_base.strip()
    if not api_base:
        api_base = db.get_setting("api_base", "") or db.DEFAULT_SETTINGS["api_base"]
    if not isinstance(api_base, str):
        raise HTTPException(400, "api_base 格式无效")
    _validate_api_base(api_base)

    api_key = values.get("api_key", "")
    if not isinstance(api_key, str):
        raise HTTPException(400, "api_key 格式无效")
    api_key = api_key.strip()
    if api_key == "__CLEAR__":
        # 与 /settings/test* 的三态一致：已清除时不得回退已保存密钥，只允许环境变量兜底。
        api_key = os.environ.get("DEEPSEEK_API_KEY", "")
    elif not api_key or "***" in api_key:
        api_key = db.get_setting("api_key", "") or os.environ.get("DEEPSEEK_API_KEY", "")
    return api_base, api_key


def _models_timeout_error():
    return f"获取模型列表超时（{MODELS_TIMEOUT} 秒），请检查网络或 API 地址"


def _models_http_error(status: int):
    if status in (401, 403):
        return "API Key 无效或无权限，请在设置中检查后重试"
    if status == 404:
        return "该 API 地址不支持模型列表（404），请检查地址是否以 /v1 结尾"
    if status == 429:
        return "请求过于频繁（429），请稍后再试"
    if status >= 500:
        return f"服务商暂时不可用（{status}），请稍后重试"
    return f"获取模型列表失败（HTTP {status}），请检查 API 地址与密钥"


def _models_network_error(error):
    reason = getattr(error, "reason", error)
    text = str(reason).lower()
    if isinstance(reason, TimeoutError) or "timed out" in text or "timeout" in text:
        return _models_timeout_error()
    return "无法连接 API 地址，请检查网络与地址是否正确"


API_MAX_REDIRECTS = http_redirect.DEFAULT_MAX_REDIRECTS


def _read_models_payload(response):
    """最多读取 2MB；读取上限本身就是响应大小限制。"""
    try:
        body = response.read(MODELS_MAX_BYTES + 1)
    except TypeError:  # 兼容只接受无参 read() 的测试/第三方响应对象
        body = response.read()
    if not isinstance(body, (bytes, bytearray)):
        body = str(body).encode("utf-8")
    body = bytes(body)
    limit_mb = MODELS_MAX_BYTES // (1024 * 1024)
    if len(body) > MODELS_MAX_BYTES:
        raise ValueError(f"模型列表响应过大（超过 {limit_mb}MB），请更换 API 地址")
    return body


@app.post("/api/settings/models")
def list_models(req: SettingsReq | None = None):
    """用当前草稿请求 OpenAI 兼容的 /models；只返回列表，不写设置。"""
    values = dict(req.values or {}) if req else {}
    vision_mode = "vision_api_base" in values or "vision_api_key" in values
    try:
        api_base, api_key = _models_config(values)
    except HTTPException as exc:
        return {"ok": False, "error": str(exc.detail)}
    if not api_key:
        env_name = "VISION_API_KEY" if vision_mode else "DEEPSEEK_API_KEY"
        return {"ok": False, "error": "未配置 API Key：请在设置中填写，或设置环境变量 %s"
                % env_name}

    request = urllib.request.Request(
        _models_url(api_base),
        headers={"Accept": "application/json"},
        method="GET",
    )
    # Authorization 只随第一跳发送：即使重定向处理出现异常，urllib 也不会把它
    # 复制到新请求；正常同源跳转由 http_redirect.open_same_origin 逐跳显式补回。
    request.add_unredirected_header("Authorization", f"Bearer {api_key}")
    try:
        response = http_redirect.open_same_origin(request, MODELS_TIMEOUT)
        try:
            body = _read_models_payload(response)
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
    except http_redirect.RedirectRefused:
        return {"ok": False, "error": "API 地址要求重定向到其他主机或降级协议，"
                                      "已拒绝发送 API Key；请直接填写最终 API 地址"}
    except http_redirect.TooManyRedirects:
        return {"ok": False, "error": f"API 地址重定向次数过多（超过 {API_MAX_REDIRECTS} 次），"
                                      "请直接填写最终 API 地址"}
    except urllib.error.HTTPError as exc:
        try:
            exc.read()
        except Exception:
            pass
        return {"ok": False, "error": _models_http_error(exc.code)}
    except TimeoutError:
        return {"ok": False, "error": _models_timeout_error()}
    except urllib.error.URLError as exc:
        return {"ok": False, "error": _models_network_error(exc)}
    except ValueError as exc:
        return {"ok": False, "error": _redact_text(str(exc))}
    except Exception:
        return {"ok": False, "error": "获取模型列表失败，请检查 API 配置或稍后重试"}

    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {"ok": False, "error": "模型列表返回格式异常：不是有效 JSON"}
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return {"ok": False, "error": "模型列表返回格式异常：缺少 data 数组"}

    models = set()
    for item in data:
        model_id = item.get("id") if isinstance(item, dict) else item
        if not isinstance(model_id, str):
            continue
        model_id = model_id.strip()
        if model_id:
            models.add(model_id)
    ordered = sorted(models)[:MODELS_MAX_COUNT]
    return {"ok": True, "models": ordered, "count": len(ordered)}


# 界面主题取值：与 web/app.css 的 [data-theme] / [data-accent] 一致
UI_THEMES = ("light", "dark")
UI_ACCENTS = ("mint", "orange", "sky", "cream", "lavender", "sakura", "rose")


def _validate_settings(vals: dict):
    """按 DEFAULT_SETTINGS 逐键校验，非法请求直接 400，且不会落库。"""
    for key in vals:
        if key in EXTENSION_CONTROL_SETTINGS:
            raise HTTPException(
                400, f"设置项 {key} 由插件配对流程管理，请在设置面板生成配对码后用插件配对")
        if key not in db.DEFAULT_SETTINGS:
            raise HTTPException(400, f"未知设置项：{key}")
    for key, value in vals.items():
        if key in SETUP_SETTING_KEYS:
            # 仅供向导端点内部复用同一套校验；通用 PUT 已在 put_settings 拒绝。
            if not isinstance(value, bool):
                raise HTTPException(400, f"设置项 {key} 必须是布尔值")
        elif key in BOOL_SETTING_KEYS:
            if not isinstance(value, bool):
                raise HTTPException(400, f"设置项 {key} 必须是布尔值")
        elif key in INT_SETTING_KEYS:
            if isinstance(value, bool) or not isinstance(value, int):
                raise HTTPException(400, f"设置项 {key} 必须是非负整数")
            if value < 0 or value > INT_SETTING_MAX:
                raise HTTPException(400, f"设置项 {key} 必须在 0–{INT_SETTING_MAX} 之间")
        elif key in RANGED_INT_SETTING_KEYS:
            low, high = RANGED_INT_SETTING_KEYS[key]
            if isinstance(value, bool) or not isinstance(value, int):
                raise HTTPException(400, f"设置项 {key} 必须是整数")
            if value < low or value > high:
                raise HTTPException(400, f"设置项 {key} 必须在 {low}–{high} 之间")
        else:  # 密钥与其余字符串键都必须是 str，且有长度上限
            if not isinstance(value, str):
                raise HTTPException(400, f"设置项 {key} 必须是字符串")
            if len(value) > MAX_SETTING_STR_LEN:
                raise HTTPException(400, f"设置项 {key} 过长")
    if "translate_target_language" in vals and vals["translate_target_language"] not in transcript_translate.TRANSLATE_TARGETS:
        raise HTTPException(400, "translate_target_language 只能是 zh / en / ja / ko")
    if "ui_theme" in vals and vals["ui_theme"] not in UI_THEMES:
        raise HTTPException(400, "ui_theme 只能是 light 或 dark")
    if "ui_accent" in vals and vals["ui_accent"] not in UI_ACCENTS:
        raise HTTPException(400, "ui_accent 必须是支持的强调色名称")
    if "api_base" in vals:
        _validate_api_base(vals["api_base"])
    if vals.get("vision_api_base"):
        _validate_api_base(vals["vision_api_base"])
    if "vision_provider" in vals:
        provider = vals["vision_provider"].strip().lower()
        if provider == "relay":
            provider = "openai"
        if provider not in ("qwen", "openai"):
            raise HTTPException(400, "vision_provider 只能是 qwen 或 openai")
        vals["vision_provider"] = provider
    if "asr_backend" in vals and vals["asr_backend"] not in ("local", "doubao"):
        raise HTTPException(400, "asr_backend 只能是 local 或 doubao")
    if "asr_device" in vals and vals["asr_device"] not in ("auto", "cpu", "cuda"):
        raise HTTPException(400, "asr_device 只能是 auto、cpu 或 cuda")
    if "asr_doubao_language" in vals:
        import asr_backends
        allowed = ("", asr_backends.DOUBAO_LANGUAGE_AUTO) + asr_backends.DOUBAO_LANGUAGES
        if vals["asr_doubao_language"] not in allowed:
            raise HTTPException(
                400, "asr_doubao_language 只能是 auto、留空或官方支持的语言代码")
    if "task_preset" in vals and vals["task_preset"] not in db.TASK_PRESET_KEYS:
        raise HTTPException(400, "task_preset 只能是固定预设或 custom")
    if "summary_template" in vals \
            and vals["summary_template"] not in llm_summary.SUMMARY_TEMPLATES:
        raise HTTPException(400, "summary_template 必须是内置总结模板之一")
    if "search_provider" in vals and vals["search_provider"] not in SEARCH_PROVIDER_KEYS:
        raise HTTPException(400, "search_provider 只能是 deepseek 或留空")
    if "download_quality" in vals \
            and vals["download_quality"] not in DOWNLOAD_QUALITIES:
        raise HTTPException(
            400, "download_quality 只能是 480p / 720p / 1080p / 1080p60 / 4k")
    if "download_cookies_browser" in vals:
        browser = str(vals["download_cookies_browser"] or "").strip().lower()
        if browser not in ("", "edge", "chrome", "firefox"):
            raise HTTPException(
                400, "download_cookies_browser 只能留空或为 edge / chrome / firefox")
        vals["download_cookies_browser"] = browser
    if "download_proxy" in vals:
        proxy = str(vals["download_proxy"] or "").strip()
        if proxy and not proxy.startswith(("http://", "https://", "socks5://", "socks5h://")):
            raise HTTPException(
                400, "download_proxy 必须留空或以 http:// / https:// / socks5:// 开头")
        vals["download_proxy"] = proxy


def _draft_secret_values(values, keys):
    """按保存/模型列表的语义清理测试请求里的凭据草稿。

    空串与掩码表示“沿用已保存的凭据”，从草稿中移除后由解析层回退数据库；
    __CLEAR__ 表示“已清除”，单独返回，调用方不得再回退到已保存值。
    """
    cleaned = dict(values)
    cleared = set()
    for key in keys:
        if key not in cleaned or not isinstance(cleaned[key], str):
            continue
        value = cleaned[key]
        if value == "__CLEAR__":
            cleaned.pop(key)
            cleared.add(key)
        elif value.strip() == "" or "***" in value:
            cleaned.pop(key)
    return cleaned, cleared


def _merged_global_options(vals):
    """把请求里的四项字段合并到当前全局设置，得到最终会生效的组合。"""
    merged = _global_options()
    merged.update({key: bool(vals[key]) for key in db.OPTION_KEYS if key in vals})
    return merged


def _normalize_task_preset(vals):
    """保持 task_preset 与四项全局开关一致：预设展开为开关，开关反推预设。"""
    merged = _merged_global_options(vals)
    if any(key in vals for key in db.OPTION_KEYS):
        vals["task_preset"] = db.preset_for_options(merged)
    elif vals.get("task_preset") and vals["task_preset"] != "custom":
        vals.update(db.options_for_preset(vals["task_preset"]))


def _save_settings_atomic(values, clears=()):
    """在同一个事务里删除待清除密钥并写入其余字段。

    db.save_settings 与 db.clear_setting 各自开连接，分两次调用会在中途失败时
    留下“密钥已清、其它字段未写”的半请求状态。这里复用同一套存储规则，但把
    删除与 upsert 放进一个连接，失败时整体回滚。
    """
    values = {key: value for key, value in values.items()
              if key in db.DEFAULT_SETTINGS}
    clears = [key for key in clears if key in db.DEFAULT_SETTINGS]
    with db.conn() as conn:
        reentry = db._read_reentry_keys(conn)
        changed = False
        for key in clears:
            conn.execute("DELETE FROM settings WHERE key=?", (key,))
            if key in reentry:
                reentry.discard(key)
                changed = True
        for key, value in values.items():
            stored = secretbox.seal(value) if key in db.SECRET_SETTINGS else value
            conn.execute(
                "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
                "updated_at=excluded.updated_at",
                (key, json.dumps(stored, ensure_ascii=False), db.now()))
            if key in db.SECRET_SETTINGS and key in reentry:
                reentry.discard(key)
                changed = True
        if changed or conn.execute("SELECT 1 FROM settings WHERE key=?",
                                   (db.SECRET_REENTRY_KEY,)).fetchone():
            db._write_reentry_keys(conn, reentry)


@app.put("/api/settings")
def put_settings(req: SettingsReq):
    """保存设置。逐键校验后写入；密钥支持 __CLEAR__ 清除、掩码回传不覆盖、空串不覆盖。"""
    vals = dict(req.values or {})
    blocked = sorted(SETUP_SETTING_KEYS.intersection(vals))
    if blocked:
        raise HTTPException(
            400, f"设置项 {blocked[0]} 由安装向导管理，请通过安装向导完成隐私与版权确认")
    _validate_settings(vals)
    touches_options = any(key in vals for key in db.OPTION_KEYS) or "task_preset" in vals
    # 只有本次请求真的触及四项开关/预设时才做组合校验：历史库里的非法组合
    # 仍应允许用户清除密钥或修改模型，而不是被永久锁死。
    with _SETTINGS_LOCK:
        if touches_options:
            _normalize_task_preset(vals)
            # 合并后的最终四项先校验再落库，非法组合不得产生任何部分写入。
            _validate_option_combination(_merged_global_options(vals))
        clears = set()
        for key in db.SECRET_SETTINGS:
            k = vals.get(key)
            if k == "__CLEAR__":
                clears.add(key)
                vals.pop(key, None)
            elif isinstance(k, str) and ("***" in k or k.strip() == ""):
                # 掩码或空串都表示"不修改"，避免覆盖真实密钥
                vals.pop(key, None)
        if clears:
            _save_settings_atomic(vals, clears)
        else:
            db.save_settings(vals)
        # 设置变更后立刻丢弃密钥缓存：下一条错误响应/日志必须用新密钥集合脱敏。
        text_sanitize.reset_cache()
        saved = db.get_settings()
        if "vision_model" in vals:
            warning = _vision_model_notice(saved.get("vision_model", ""))
            if warning:
                saved["vision_warning"] = warning
        return saved


@app.post("/api/settings/test")
def test_settings(req: SettingsReq | None = None):
    try:
        values = req.values if req else None
        if values is not None:
            _validate_settings(values)
            values, cleared = _draft_secret_values(values, ("api_key",))
            for key in cleared:
                values[key] = ""
        content, model, provider = llm_summary._call_llm([
            {"role": "user", "content": "只回复两个字：可用"}
        ], timeout=30, json_mode=False, config=values)
        return {"ok": True, "model": model, "reply": content[:40]}
    except Exception as e:
        draft = (values or {}).get("api_key", "") if values is not None else ""
        return {"ok": False, "error": _redact_text(str(e)[:300], (draft,))}


def _asr_conf_from_settings(overrides=None):
    """读取当前生效的 ASR 配置；测试时可使用未保存的草稿。

    环境变量 DOUBAO_API_KEY 的注入与真实执行共用 asr_backends 的同一实现，
    保证「测试通过」与「实际能跑」使用的是同一份凭据。
    """
    cfg = pipeline.load_config()
    conf = asr_config.resolve(cfg, overrides=overrides)
    import asr_backends
    return asr_backends._inject_cloud_key(conf)


@app.post("/api/settings/test-asr")
def test_asr(req: SettingsReq | None = None):
    """测试云端字幕转写配置是否可用：仅做鉴权与提交探测，不等待完整字幕转写。"""
    values = req.values if req else None
    if values is not None:
        _validate_settings(values)
        values, cleared = _draft_secret_values(values, ("asr_doubao_key",))
        for key in cleared:
            values[key] = ""
    conf = _asr_conf_from_settings(values)
    doubao = conf.get("doubao") or {}
    key = (doubao.get("api_key") or "").strip()
    if not key:
        return {"ok": False, "error": "未配置云端字幕转写 API Key（既无保存密钥，也无 DOUBAO_API_KEY 环境变量）"}
    # 用一段极短的静音 WAV 做提交探测：能拿到非鉴权错误即视为 Key 可用
    import tempfile, wave, struct, math
    path = os.path.join(tempfile.gettempdir(), "video_asr_probe.wav")
    try:
        with wave.open(path, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
            frames = b"".join(struct.pack("<h", int(300 * math.sin(i / 20))) for i in range(3200))
            w.writeframes(frames)
        # 只验证到 submit 成功；不轮询结果，避免占用额度与等待
        import asr_backends
        asr_backends.doubao_submit_probe(path, doubao)
        return {"ok": True, "message": "云端字幕转写鉴权通过，已成功提交测试音频"}
    except Exception as e:
        draft = (values or {}).get("asr_doubao_key", "") if values is not None else ""
        return {"ok": False, "error": _redact_text(str(e)[:300], (draft,))}
    finally:
        try:
            os.remove(path)
        except Exception:
            pass


@app.post("/api/settings/test-vision")
def test_vision(req: SettingsReq):
    values = req.values or {}
    _validate_settings(values)
    values, cleared = _draft_secret_values(values, ("vision_api_key",))
    key = values.get("vision_api_key") or ""
    if "vision_api_key" in cleared:
        key = ""                       # 已清除：不得回退已保存密钥，交给环境变量兜底
    elif not key:
        key = db.get_setting("vision_api_key", "")
    conf = {
        "api_base": values.get("vision_api_base") or db.get_setting("vision_api_base", ""),
        "model": values.get("vision_model") or db.get_setting("vision_model", "qwen3.8-omni-flash"),
        "api_key": key,
    }
    if not conf["api_base"]:
        return {"ok": False, "error": "请填写画面语义模型 API 地址"}
    _validate_api_base(conf["api_base"])
    try:
        reply, model = vision_understanding.test_connection(conf)
        warning = _vision_model_notice(model)
        result = {"ok": True, "model": model, "reply": str(reply)[:80],
                  "vision_supported": not warning}
        if warning:
            result["warning"] = warning
        return result
    except Exception as e:
        return {"ok": False,
                "error": _redact_text(llm_summary.friendly_error(e), (key,))}


# ------------------------------------------------------------------ 总结
@app.get("/api/videos/{vid}/summary")
def get_summary(vid: str):
    s = db.get_summary(vid)
    if not s:
        v = db.get(vid) or {}
        return {"status": "none", "description": v.get("description") or ""}
    if s.get("error"):
        s["error"] = text_sanitize.redact_text(s["error"])
    return s


def _resolve_summary_options(template, custom_prompt):
    """解析本次总结模板/额外要求：显式参数 > 数据库设置 > 默认值。

    生成侧 llm_summary._summary_options 用同一顺序解析；缓存指纹必须复用
    这份结果，否则未显式传模板时会拿 general 去比对 interview 等已存库指纹，
    导致每次打开总结都重复调用大模型。
    """
    if template is not None:
        key = str(template).strip().lower()
        if key not in llm_summary.SUMMARY_TEMPLATES:
            raise HTTPException(400, "总结模板不存在")
    if custom_prompt is not None and \
            len(str(custom_prompt).strip()) > llm_summary.CUSTOM_PROMPT_MAX_CHARS:
        raise HTTPException(
            400, f"额外总结要求不能超过 {llm_summary.CUSTOM_PROMPT_MAX_CHARS} 个字符")
    return llm_summary._summary_options(template, custom_prompt)


def _cached_summary_matches(saved, timeline_data, template, custom_prompt):
    """done 总结的缓存校验：三通道条目数 + 输入指纹都必须与当前结果一致。

    error 只用于展示提示（例如服务重启/回滚把 running 收口成 done+error），
    不否定已有成功总结本身；force=true 由调用方绕过缓存。
    """
    if not saved or saved.get("status") != "done" or not saved.get("overview"):
        return False
    scoring = saved.get("scoring") if isinstance(saved.get("scoring"), dict) else {}
    counts = (len(timeline_data["segments"]), len(timeline_data["ocr"]),
              len(timeline_data.get("visual") or []))
    cached_counts = (scoring.get("segments_total"), scoring.get("ocr_total"),
                     scoring.get("visual_total"))
    return bool(scoring.get("input_digest")) and counts == cached_counts \
        and scoring["input_digest"] == llm_summary.input_digest(
            timeline_data, template=template, custom_prompt=custom_prompt)


def _summary_failure_event(vid, message):
    """本次总结失败后的 SSE 终态：旧成功总结仍在就以它为准。

    save_summary 的失败语义是「保留旧 done+overview，只补 error」；此时再推
    error 事件会让前端遮住旧结果。终态改为 done + 旧结果 + error，前端按既有
    summary.error 提示「上次生成失败，下方为之前成功的结果」。
    """
    try:
        saved = db.get_summary(vid) or {}
    except Exception:
        saved = {}
    if saved.get("status") == "done" and saved.get("overview"):
        return {"type": "done", "summary": saved, "error": message}
    return {"type": "error", "cancelled": False, "message": message}


@app.post("/api/videos/{vid}/summarize")
def summarize(vid: str, force: bool = False, template: str | None = None,
              custom_prompt: str | None = None):
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    if v["status"] != "done":
        raise HTTPException(400, "任务尚未完成，无法生成总结")
    explicit_options = template is not None or custom_prompt is not None
    template, custom_prompt = _resolve_summary_options(template, custom_prompt)
    # 缓存命中条件：成功、有内容，且字幕转写/画面文字/画面语义三通道的
    # 条目数与内容指纹都和当前结果一致（只比字幕转写段数会漏掉画面被重新处理
    # 改写的情况）。旧缓存缺指纹一律视为不可信；force=true 无条件重新生成。
    # 模板与额外要求参与指纹：切换模板后旧缓存必须自动失效。
    s = db.get_summary(vid)
    if not force and s and _cached_summary_matches(
            s, db.get_timeline(vid), template, custom_prompt):
        return s
    # 并发保护：同一 vid 正在生成时不再发起第二次 LLM 调用
    lock = llm_summary.summary_lock(vid)
    if not lock.acquire(blocking=False):
        raise HTTPException(409, "该视频的总结正在生成中，请稍候刷新")
    epoch = None
    try:
        if db.start_summary(vid, expected_epoch=int(v.get("result_epoch") or 0)) is None:
            # 检查状态后轮次已被推进（任务刚开始重处理/重建）：本次总结作废
            raise HTTPException(409, "该视频已开始新一轮处理，本次总结结果已作废，请刷新后重试")
        epoch = db.summary_attempt_epoch(vid)
        if explicit_options:
            result = llm_summary.summarize(
                vid, template=template, custom_prompt=custom_prompt)
        else:
            # 不显式传模板时保持既有调用签名（旧测试/旧补丁依赖它）。
            result = llm_summary.summarize(vid)
        # 总结期间任务被重处理/重建/删除：本次结果属于已作废的旧轮次，
        # 不能再当作当前结果返回（写入已被 save_summary 的轮次校验拒绝）
        _ensure_summary_round(vid, epoch)
        return result
    except HTTPException:
        raise
    except Exception as e:
        msg = llm_summary.friendly_error(e)
        # 手动生成失败也落库（与自动总结一致），刷新后仍能看到失败原因（step34 P2）。
        # 非流式保持既有 500 契约：旧 done+overview 仍在库里（只补 error），
        # 客户端刷新 GET /summary 或后续缓存读取即可看到旧结果与失败说明，
        # 不把错误伪装成成功响应。
        db.save_summary(vid, {"status": "failed", "error": msg, "model": "", "provider": "",
                              "epoch": epoch})
        _ensure_summary_round(vid, epoch)
        raise HTTPException(500, msg)
    finally:
        lock.release()


@app.post("/api/videos/{vid}/summarize/stream")
def summarize_stream(vid: str, force: bool = False, template: str | None = None,
                     custom_prompt: str | None = None):
    """流式生成总结：返回真实阶段、增量和最终结构化结果。"""
    v = db.get(vid)
    if not v:
        raise HTTPException(404, "任务不存在")
    if v["status"] != "done":
        raise HTTPException(400, "任务尚未完成，无法生成总结")
    template, custom_prompt = _resolve_summary_options(template, custom_prompt)
    if not force:
        saved = db.get_summary(vid)
        if saved and _cached_summary_matches(
                saved, db.get_timeline(vid), template, custom_prompt):
            return saved

    lock = llm_summary.summary_lock(vid)
    if not lock.acquire(blocking=False):
        raise HTTPException(409, "该视频的总结正在生成中，请稍候刷新")
    epoch = None
    try:
        if db.start_summary(vid, expected_epoch=int(v.get("result_epoch") or 0)) is None:
            raise HTTPException(409, "该视频已开始新一轮处理，本次总结结果已作废，请刷新后重试")
        epoch = db.summary_attempt_epoch(vid)
    except Exception:
        # 只在这里释放一次：409 分支直接抛给本处理器，避免二次 release 误放新锁。
        lock.release()
        raise

    def gen():
        events_queue = queue.Queue()

        def on_event(event):
            # 生成器内部先推 error 再抛异常；若 running 里裹着旧成功总结，
            # 立刻推 error 会让前端遮住旧结果。等 save_summary 落库后统一判定
            # 终态：仍保留 done+overview 就推 done，否则才推 error。
            if str(event.get("type") or "") == "error" and not event.get("cancelled"):
                try:
                    saved = db.get_summary(vid) or {}
                except Exception:
                    saved = {}
                if saved.get("overview"):
                    return
            events_queue.put(("event", event))

        def work():
            try:
                result = llm_summary.summarize_stream(
                    vid, template=template, custom_prompt=custom_prompt,
                    on_event=on_event)
                _ensure_summary_round(vid, epoch)
                events_queue.put(("result", result))
            except Exception as exc:
                message = llm_summary.friendly_error(exc)
                try:
                    db.save_summary(vid, {"status": "failed", "error": message,
                                          "model": "", "provider": "", "epoch": epoch})
                except Exception:
                    pass
                events_queue.put(("event", _summary_failure_event(vid, message)))
            finally:
                lock.release()
                events_queue.put(None)

        threading.Thread(target=work, daemon=True, name=f"summary-stream-{vid}").start()
        while True:
            item = events_queue.get()
            if item is None:
                break
            kind, payload = item
            if kind == "result":
                yield _sse({"type": "done", "summary": payload})
            else:
                yield _sse(payload)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers=_ndjson_headers())


def _ensure_summary_round(vid, epoch):
    """总结开始后结果轮次是否仍是本次尝试的那一轮；不是则以 409 明确作废。"""
    if epoch is None or db.result_epoch(vid) == epoch:
        return
    raise HTTPException(409, "该视频已开始新一轮处理，本次总结结果已作废，请刷新后重试")
