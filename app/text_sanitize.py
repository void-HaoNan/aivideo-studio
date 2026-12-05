# -*- coding: utf-8 -*-
"""统一脱敏：响应文本、落库错误字段与日志共用同一入口。

两层处理：
1. 已配置密钥精确替换——设置表（加密存储）、环境变量、config.json 里的真实
   密钥，即使错误文本里没有 ``api_key=`` 这类写法，只要回显了就擦掉；
2. 常见凭证写法兜底——Bearer、api_key=/token=、URL 查询参数、sk- 前缀。

脱敏处在错误处理末端，任何配置读取失败都按“无密钥”处理，绝不把脱敏本身
的异常抛给调用方。
"""
import json
import logging
import os
import re
import sqlite3
import threading
from urllib.parse import quote

# 与 main.SECRET_ENV_KEYS 保持一致：应用自身令牌也属于不能出现在日志里的密钥。
SECRET_ENV_KEYS = ("DEEPSEEK_API_KEY", "DOUBAO_API_KEY", "VISION_API_KEY",
                   "AIVIDEO_APP_TOKEN")
MIN_SECRET_LENGTH = 6
MASK = "***"

_SECRET_KEY_RE = re.compile(
    r"(api[_-]?key|token|secret|password|passwd|authorization)", re.I)
_CACHE = {"stamp": None, "values": ()}
_CACHE_LOCK = threading.Lock()
_STATE = threading.local()


# ------------------------------------------------------------------ 已配置密钥
def _file_stamp(path):
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def _db_path():
    try:
        import db
        return db.DB_PATH
    except Exception:
        return ""


def _iter_config_secrets(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(value, str) and len(value) >= MIN_SECRET_LENGTH \
                    and _SECRET_KEY_RE.search(str(key)):
                yield value
            else:
                yield from _iter_config_secrets(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _iter_config_secrets(item)


def _setting_secrets():
    """设置表里已保存的密钥（读取前先解密；读不出来就跳过，不阻断脱敏）。"""
    try:
        import db
        import secretbox
    except Exception:
        return ()
    path = db.DB_PATH
    if not os.path.isfile(path):
        return ()
    keys = tuple(sorted(db.SECRET_SETTINGS))
    try:
        # 只读短连接：WAL 下读不会阻塞写；1 秒忙等上限避免拖住错误响应。
        conn = sqlite3.connect(path, timeout=1)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=1000")
            rows = conn.execute(
                "SELECT key,value FROM settings WHERE key IN (%s)" %
                ",".join("?" for _ in keys), keys).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return ()
    found = []
    for row in rows:
        try:
            raw = json.loads(row["value"])
        except (TypeError, ValueError):
            raw = row["value"]
        try:
            value = secretbox.unseal(raw) if isinstance(raw, str) else ""
        except Exception:
            continue
        if isinstance(value, str) and len(value) >= MIN_SECRET_LENGTH:
            found.append(value)
    return tuple(found)


def _config_secrets():
    try:
        # 延迟导入：pipeline 会加载配置并间接依赖 db/runtime_paths。
        import pipeline
        cfg = pipeline.load_config()
    except Exception:
        return ()
    return tuple(_iter_config_secrets(cfg))


def configured_secrets():
    """当前配置里所有可能出现在错误文本中的密钥，按长度倒序返回。"""
    path = _db_path()
    try:
        import runtime_paths
        config_path = runtime_paths.config_path()
    except Exception:
        config_path = ""
    stamp = (
        _file_stamp(path),
        _file_stamp(path + "-wal") if path else None,
        _file_stamp(config_path),
        tuple((os.environ.get(key, "") or "").strip() for key in SECRET_ENV_KEYS),
    )
    with _CACHE_LOCK:
        if _CACHE["stamp"] == stamp:
            return _CACHE["values"]
    # 读取设置/配置时若触发日志记录，本线程内的过滤器不再递归取密钥。
    if getattr(_STATE, "busy", False):
        return ()
    _STATE.busy = True
    values = ()
    try:
        found = {value for value in
                 ((os.environ.get(key, "") or "").strip() for key in SECRET_ENV_KEYS)
                 if len(value) >= MIN_SECRET_LENGTH}
        for loader in (_setting_secrets, _config_secrets):
            try:
                found.update(value for value in loader()
                             if len(value) >= MIN_SECRET_LENGTH)
            except Exception:
                continue
        values = tuple(sorted(found, key=len, reverse=True))
    finally:
        _STATE.busy = False
    with _CACHE_LOCK:
        _CACHE["stamp"] = stamp
        _CACHE["values"] = values
    return values


def reset_cache():
    """丢弃密钥缓存（测试在切换数据库/配置后使用）。"""
    with _CACHE_LOCK:
        _CACHE["stamp"] = None
        _CACHE["values"] = ()


def secret_variants(secrets):
    """密钥在文本里可能以 URL 编码或 JSON 转义形式出现，一并擦除。"""
    variants = set()
    for secret in secrets:
        variants.add(secret)
        encoded = quote(secret, safe="")
        if encoded and encoded != secret:
            variants.add(encoded)
        escaped = json.dumps(secret, ensure_ascii=False)[1:-1]
        if escaped and escaped != secret:
            variants.add(escaped)
    return tuple(sorted(variants, key=len, reverse=True))


# ------------------------------------------------------------------ 文本/字节
_BEARER_RE = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{6,}")
_SK_KEY_RE = re.compile(r"(?i)\bsk-[A-Za-z0-9_-]{6,}\b")
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)(?P<quote>[\"']?)\b(?P<key>api[_-]?key|apikey|access[_-]?token|"
    r"refresh[_-]?token|auth[_-]?token|secret[_-]?key|client[_-]?secret|"
    r"secret|password|passwd|token|key)\b(?P=quote)(?P<sep>\s*[:=]\s*)"
    r"(?P<vq>[\"']?)(?P<value>[A-Za-z0-9._~+/=-]{6,})(?P=vq)")
_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:api[_-]?key|apikey|key|token|access[_-]?token|secret)=)[^&\s]+")


def sanitize(text):
    """遮蔽常见凭证写法；非字符串输入按字符串处理，None 返回空字符串。"""
    if text is None:
        return ""
    value = str(text)
    value = _BEARER_RE.sub(r"\1 ***", value)
    value = _SECRET_ASSIGN_RE.sub(
        r"\g<quote>\g<key>\g<sep>***", value)
    value = _QUERY_SECRET_RE.sub(r"\1***", value)
    value = _SK_KEY_RE.sub("sk-***", value)
    return value


def _with_configured(text, extra=()):
    secrets = list(configured_secrets())
    for value in extra:
        if isinstance(value, str) and len(value) >= MIN_SECRET_LENGTH \
                and value not in secrets:
            secrets.append(value)
    if not secrets:
        return text
    for variant in secret_variants(secrets):
        if variant in text:
            text = text.replace(variant, MASK)
    return text


def redact_text(text, extra=()):
    """响应与落库统一的文本脱敏入口；None 返回空字符串，绝不抛出。"""
    if text is None:
        return ""
    try:
        return sanitize(_with_configured(str(text), extra))
    except Exception:
        return sanitize(str(text))


def redact_bytes(data, secrets=None):
    """响应体（JSON/SSE 分块）脱敏；只做已配置密钥的精确替换。"""
    if not data:
        return data
    try:
        values = configured_secrets() if secrets is None else tuple(secrets)
        if not values:
            return data
        for variant in secret_variants(values):
            raw = variant.encode("utf-8", "surrogatepass")
            if raw:
                data = data.replace(raw, MASK.encode())
    except Exception:
        return data
    return data


# ------------------------------------------------------------------ 日志
class RedactFilter(logging.Filter):
    """日志过滤器：在 handler 格式化前擦除已配置密钥与常见凭证写法。"""

    def filter(self, record):
        try:
            message = record.getMessage()
        except Exception:
            return True
        try:
            cleaned = redact_text(message)
        except Exception:
            return True
        if cleaned != message:
            record.msg = cleaned
            record.args = ()
        return True


def install_log_redaction(logger=None):
    """给根 logger 及其已有 handler 安装脱敏过滤器；重复调用不叠加。"""
    root = logging.getLogger()
    targets = [root] + list(root.handlers)
    if logger is not None:
        targets.append(logger)
        targets.extend(logger.handlers)
    changed = False
    for target in targets:
        if not any(isinstance(item, RedactFilter) for item in target.filters):
            target.addFilter(RedactFilter())
            changed = True
    return changed
