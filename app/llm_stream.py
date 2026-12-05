# -*- coding: utf-8 -*-
"""OpenAI 兼容的流式（SSE）客户端。

职责边界：
- 只负责「发请求 + 解析 SSE + 归类错误」，不读数据库、不拼业务提示词；
- 密钥只随同源请求发送，跨主机/端口/协议降级的重定向一律拒绝；
- 流式状态全部来自真实分片：没有收到 delta 就绝不伪造 delta；
- 仅在「尚未产出任何内容」且服务端明确不支持 stream 时，才回退到普通
  非流式请求，并把回退原因原样交给调用方（status="fallback"）。

典型响应：
    data: {"choices":[{"delta":{"content":"你"}}]}
    data: {"choices":[{"delta":{"content":"好"}}],"usage":{...}}
    data: [DONE]
"""
import json
import socket
import urllib.error
import urllib.request

import http_redirect

DEFAULT_TIMEOUT = 180
DEFAULT_MAX_REDIRECTS = http_redirect.DEFAULT_MAX_REDIRECTS

# 服务端「明确不支持 stream」的常见措辞；只有 HTTP 4xx/501 + 同时命中
# stream 关键字与下列措辞时才视为可回退，其他错误一律按真实失败上抛。
_UNSUPPORTED_MARKERS = (
    "not support", "not supported", "unsupported", "does not support",
    "unknown parameter", "unrecognized", "unrecognised", "invalid parameter",
    "不支持", "无法使用流",
)


class StreamError(Exception):
    """流式调用失败基类；partial/usage 保留断流前已收到的真实内容。"""

    code = "stream_error"

    def __init__(self, message, status=None, detail="", partial="", usage=None):
        super().__init__(message)
        self.status = status
        self.detail = detail or ""
        self.partial = partial or ""
        self.usage = usage if isinstance(usage, dict) else {}


class StreamUnsupported(StreamError):
    """服务端明确表示不支持 stream，可在未产出内容时回退到非流式。"""

    code = "unsupported"


class StreamCancelled(StreamError):
    code = "cancelled"


class StreamTimeout(StreamError):
    code = "timeout"


class StreamDisconnected(StreamError):
    """连接在 [DONE]/finish_reason 之前中断。"""

    code = "disconnected"


class StreamHTTPError(StreamError):
    code = "http"


class StreamResult:
    """一次（流式或普通回退）调用的最终结果。"""

    def __init__(self, content="", usage=None, status="streamed",
                 fallback_reason="", chunks=0, finish_reason=""):
        self.content = content or ""
        self.usage = usage if isinstance(usage, dict) else {}
        # status: "streamed" 真实流式；"fallback" 普通非流式回退
        self.status = status
        self.fallback_reason = fallback_reason or ""
        self.chunks = int(chunks or 0)
        self.finish_reason = finish_reason or ""

    @property
    def streamed(self):
        return self.status == "streamed"

    @property
    def fallback(self):
        return self.status == "fallback"

    def as_dict(self):
        return {"content": self.content, "usage": dict(self.usage),
                "status": self.status, "streamed": self.streamed,
                "fallback": self.fallback, "fallback_reason": self.fallback_reason,
                "chunks": self.chunks, "finish_reason": self.finish_reason}

    def __repr__(self):
        return (f"StreamResult(status={self.status!r}, chars={len(self.content)}, "
                f"chunks={self.chunks})")


# ------------------------------------------------------------------ SSE 解析
def _decode(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def response_lines(response):
    """逐行读取响应，兼容 readline()/可迭代/只有 read() 的响应替身。"""
    readline = getattr(response, "readline", None)
    if callable(readline):
        while True:
            line = readline()
            if not line:
                return
            yield line
        return
    iterator = getattr(response, "__iter__", None)
    if callable(iterator) and not isinstance(response, (bytes, bytearray)):
        try:
            for line in response:
                yield line
            return
        except TypeError:
            pass
    body = response.read()
    text = _decode(body)
    for line in text.splitlines(True):
        yield line


def iter_sse_payloads(lines):
    """把 SSE 行流拆成 data 负载。

    - 空行 dispatch 当前事件；文件末尾残留的 data 也要 dispatch；
    - 多行 data 以 "\\n" 连接（SSE 规范）；
    - 注释（以 ":" 开头）与 event/id/retry 字段忽略；
    - 不做 [DONE] 判断，交给调用方。
    """
    buffer = []
    for raw in lines:
        line = _decode(raw).rstrip("\r\n")
        if not line:
            if buffer:
                yield "\n".join(buffer)
                buffer = []
            continue
        if line.startswith(":"):
            continue
        field, sep, value = line.partition(":")
        if not sep:
            # 没有冒号的行按规范属于未知字段，忽略。
            continue
        if value.startswith(" "):
            value = value[1:]
        if field == "data":
            buffer.append(value)
    if buffer:
        yield "\n".join(buffer)


def _looks_like_sse(text):
    return text.startswith(("data:", "event:", "id:", "retry:", ":"))


def content_text(value):
    """delta/message.content 既可能是字符串，也可能是多模态分段数组。"""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") in (None, "text"):
                parts.append(str(item.get("text") or ""))
        return "".join(parts)
    return ""


def _merge_usage(target, value):
    if not isinstance(value, dict):
        return
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        raw = value.get(key)
        if raw is None:
            continue
        try:
            target[key] = max(0, int(raw))
        except (TypeError, ValueError):
            continue


def _error_message(value):
    if isinstance(value, dict):
        return str(value.get("message") or value.get("error") or value)[:300]
    return str(value)[:300]


# ------------------------------------------------------------------ 请求
def _build_request(url, api_key, payload):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json",
                 "Accept": "text/event-stream, application/json"},
        method="POST",
    )
    # 密钥只随第一跳发送，绝不进入 urllib 会自动复制的普通头。
    req.add_unredirected_header("Authorization", f"Bearer {api_key}")
    return req


def _classify_http_error(exc):
    try:
        body = exc.read().decode("utf-8", "replace")
    except Exception:
        body = ""
    low = body.lower()
    if exc.code in (400, 404, 405, 415, 422, 501) and "stream" in low \
            and any(marker in low for marker in _UNSUPPORTED_MARKERS):
        return StreamUnsupported(
            f"服务端不支持流式输出（HTTP {exc.code}）",
            status=exc.code, detail=body[:300])
    return StreamHTTPError(f"HTTP {exc.code}: {body[:200]}",
                           status=exc.code, detail=body[:300])


def _redirect_error(exc):
    if isinstance(exc, http_redirect.TooManyRedirects):
        return StreamError("流式接口重定向次数过多，请直接填写最终 API 地址")
    target = getattr(exc, "target", "")
    return StreamError("流式接口要求重定向到其他主机或降级协议，"
                       "已拒绝发送 API Key；请直接填写最终 API 地址"
                       + (f"（目标：{target}）" if target else ""))


def _open(url, api_key, payload, timeout):
    req = _build_request(url, api_key, payload)
    try:
        return http_redirect.open_same_origin(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        raise _classify_http_error(exc) from exc
    except (http_redirect.RedirectRefused, http_redirect.TooManyRedirects) as exc:
        raise _redirect_error(exc) from exc
    except (socket.timeout, TimeoutError) as exc:
        raise StreamTimeout("流式请求超时") from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (socket.timeout, TimeoutError)):
            raise StreamTimeout("流式请求超时") from exc
        raise StreamError(f"流式请求失败：{reason}") from exc
    except Exception as exc:  # noqa: BLE001 - 网络层错误统一归类
        raise StreamError(f"流式请求失败：{type(exc).__name__} {exc}") from exc


def _content_type(response):
    headers = getattr(response, "headers", None)
    getter = getattr(headers, "get", None)
    if not callable(getter):
        return ""
    try:
        return str(getter("Content-Type") or getter("content-type") or "").lower()
    except Exception:
        return ""


def _read_all(response):
    try:
        body = response.read()
    except (socket.timeout, TimeoutError) as exc:
        raise StreamTimeout("读取流式响应超时") from exc
    except Exception as exc:  # noqa: BLE001
        raise StreamDisconnected(f"读取流式响应失败：{exc}") from exc
    return _decode(body)


def _result_from_json(body, reason):
    """服务端忽略 stream、直接回普通 JSON：这就是真实的非流式响应。"""
    try:
        data = json.loads(body)
    except (TypeError, ValueError) as exc:
        raise StreamError("服务端返回的 JSON 无法解析", detail=body[:300]) from exc
    if not isinstance(data, dict):
        raise StreamError("服务端返回的 JSON 结构异常", detail=body[:300])
    if data.get("error"):
        raise StreamError("流式接口返回错误：" + _error_message(data["error"]),
                          detail=body[:300])
    try:
        message = data["choices"][0]["message"]
        content = content_text(message.get("content"))
    except (KeyError, IndexError, TypeError) as exc:
        raise StreamError("服务端返回格式异常", detail=body[:300]) from exc
    usage = {}
    _merge_usage(usage, data.get("usage"))
    finish_reason = ""
    try:
        finish_reason = str(data["choices"][0].get("finish_reason") or "")
    except (KeyError, IndexError, TypeError, AttributeError):
        pass
    return StreamResult(content=content, usage=usage, status="fallback",
                        fallback_reason=reason, chunks=0,
                        finish_reason=finish_reason)


def _fallback_payload(payload):
    data = dict(payload or {})
    data.pop("stream", None)
    data.pop("stream_options", None)
    return data


def chat_once(url, api_key, payload, timeout=DEFAULT_TIMEOUT, should_stop=None,
              reason="服务端不支持流式输出"):
    """普通非流式请求；返回 status="fallback" 的真实结果。"""
    if callable(should_stop) and should_stop():
        raise StreamCancelled("已取消")
    response = _open(url, api_key, _fallback_payload(payload), timeout)
    with response:
        body = _read_all(response)
    return _result_from_json(body, reason)


# ------------------------------------------------------------------ 流式主循环
def _stream_events(url, api_key, payload, timeout, should_stop):
    """真实流式事件：status/delta/done，异常由 iter_chat 统一归类。"""
    if callable(should_stop) and should_stop():
        raise StreamCancelled("已取消")
    data = dict(payload or {})
    data["stream"] = True
    if "stream_options" not in data:
        data["stream_options"] = {"include_usage": True}

    try:
        response = _open(url, api_key, data, timeout)
    except StreamUnsupported as exc:
        # 只拒绝 stream_options 的服务端仍支持真流式：去掉该参数重试，
        # 避免把「不支持用量统计开关」误判成「不支持流式」。
        if "stream_options" in str(getattr(exc, "detail", "")).lower():
            data.pop("stream_options", None)
            response = _open(url, api_key, data, timeout)
        else:
            raise
    with response:
        ctype = _content_type(response)
        if "json" in ctype:
            yield {"type": "done", **_result_from_json(
                _read_all(response), "服务端返回普通 JSON（忽略 stream 参数）").as_dict()}
            return

        lines = response_lines(response)
        first = None
        for raw in lines:
            text = _decode(raw).strip()
            if not text:
                continue
            if _looks_like_sse(text):
                first = raw
                break
            body = _decode(raw) + "".join(_decode(line) for line in lines)
            if body.lstrip()[:1] in "{[":
                yield {"type": "done", **_result_from_json(
                    body, "服务端返回普通 JSON（忽略 stream 参数）").as_dict()}
                return
            raise StreamError("流式响应格式无法识别", detail=body[:300])
        if first is None:
            if "event-stream" in ctype:
                raise StreamDisconnected("流式连接在收到任何数据前中断")
            raise StreamError("流式响应为空")

        def all_lines():
            yield first
            for line in lines:
                yield line

        content_parts = []
        usage = {}
        finish_reason = ""
        chunks = 0
        done = False
        for raw_payload in iter_sse_payloads(all_lines()):
            if callable(should_stop) and should_stop():
                raise StreamCancelled(
                    "已取消", partial="".join(content_parts), usage=usage)
            if not raw_payload.strip():
                continue
            if raw_payload.strip() == "[DONE]":
                done = True
                break
            try:
                chunk = json.loads(raw_payload)
            except (TypeError, ValueError) as exc:
                raise StreamError("流式响应分片不是合法 JSON",
                                  detail=raw_payload[:300]) from exc
            if not isinstance(chunk, dict):
                raise StreamError("流式响应分片结构异常", detail=raw_payload[:300])
            if chunk.get("error"):
                raise StreamError(
                    "流式接口返回错误：" + _error_message(chunk["error"]),
                    detail=raw_payload[:300])
            _merge_usage(usage, chunk.get("usage"))
            choices = chunk.get("choices")
            if not isinstance(choices, list):
                continue
            for choice in choices:
                if not isinstance(choice, dict):
                    continue
                if choice.get("finish_reason"):
                    finish_reason = str(choice["finish_reason"])
                delta = choice.get("delta")
                if not isinstance(delta, dict):
                    delta = choice.get("message") if isinstance(
                        choice.get("message"), dict) else {}
                text = content_text(delta.get("content"))
                if not text:
                    continue
                content_parts.append(text)
                chunks += 1
                yield {"type": "delta", "text": text}
                if chunks == 1 or chunks % 10 == 0:
                    yield {"type": "status", "phase": "receiving",
                           "chunks": chunks,
                           "chars": len("".join(content_parts))}

        content = "".join(content_parts)
        if not done and not finish_reason:
            raise StreamDisconnected("流式连接提前中断（未收到 [DONE]）",
                                     partial=content, usage=usage)
        result = StreamResult(content=content, usage=usage, status="streamed",
                              chunks=chunks, finish_reason=finish_reason)
        yield {"type": "done", **result.as_dict()}


def iter_chat(url, api_key, payload, timeout=DEFAULT_TIMEOUT, should_stop=None,
              allow_fallback=True):
    """迭代一个 OpenAI 兼容对话请求，产出真实事件字典。

    事件类型：
      {"type": "status", "phase": "connecting"}
      {"type": "status", "phase": "receiving", "chunks": n, "chars": n}
      {"type": "status", "phase": "fallback", "reason": "..."}
      {"type": "delta", "text": "..."}
      {"type": "done", "content": "...", "usage": {...}, "status": "streamed|fallback",
       "streamed": bool, "fallback": bool, "fallback_reason": "", "chunks": n,
       "finish_reason": ""}
      {"type": "error", "code": "...", "message": "...", "detail": "...",
       "partial": "...", "usage": {...}, "_error": StreamError}
    """
    yield {"type": "status", "phase": "connecting"}
    progressed = False
    try:
        for event in _stream_events(url, api_key, payload, timeout, should_stop):
            if event.get("type") == "delta":
                progressed = True
            yield event
        return
    except StreamUnsupported as exc:
        if not allow_fallback or progressed:
            yield _error_event(exc)
            return
        yield {"type": "status", "phase": "fallback", "reason": str(exc)}
    except StreamError as exc:
        yield _error_event(exc)
        return
    except (socket.timeout, TimeoutError):
        yield _error_event(StreamTimeout("读取流式响应超时"))
        return
    except Exception as exc:  # noqa: BLE001 - 未知异常也要成为可读事件
        yield _error_event(StreamError(
            f"流式调用失败：{type(exc).__name__} {exc}"))
        return

    # 只有走到这里才说明：HTTP 明确拒绝 stream，且此前没有产出任何内容。
    try:
        result = chat_once(url, api_key, payload, timeout=timeout,
                           should_stop=should_stop,
                           reason="服务端明确不支持流式输出")
    except StreamError as exc:
        yield _error_event(exc)
        return
    yield {"type": "done", **result.as_dict()}


def _error_event(exc):
    return {"type": "error", "code": getattr(exc, "code", "stream_error"),
            "message": str(exc), "detail": getattr(exc, "detail", ""),
            "partial": getattr(exc, "partial", ""),
            "usage": getattr(exc, "usage", {}) or {}, "_error": exc}


def stream_chat(url, api_key, payload, timeout=DEFAULT_TIMEOUT, should_stop=None,
                allow_fallback=True):
    """阻塞版：消费 iter_chat，返回 StreamResult；失败抛出 StreamError 子类。"""
    result = None
    for event in iter_chat(url, api_key, payload, timeout=timeout,
                           should_stop=should_stop,
                           allow_fallback=allow_fallback):
        if event.get("type") == "done":
            result = StreamResult(
                content=event.get("content", ""), usage=event.get("usage"),
                status=event.get("status", "streamed"),
                fallback_reason=event.get("fallback_reason", ""),
                chunks=event.get("chunks", 0),
                finish_reason=event.get("finish_reason", ""))
        elif event.get("type") == "error":
            raise event.get("_error") or StreamError(event.get("message", "流式调用失败"))
    if result is None:
        raise StreamError("流式调用未返回结果")
    return result
