# -*- coding: utf-8 -*-
import base64
import difflib
import io
import json
import os
import re
import tempfile
import urllib.error
import urllib.request

import db
import http_redirect
import llm_stream


PROMPT = """你是视频画面证据提取器。输入图片按给定帧名排列。
只描述图片中清楚可见且对理解视频有价值的文字、图表关系、界面操作、物体或动作。
不得根据常识补充不可见事实，不得识别人物真实身份。
只输出严格 JSON：{"observations":[{"frame":"输入帧名","text":"画面语义","verbatim":"画面原文，没有则为空"}]}。
没有可靠信息时返回空数组。frame 必须原样使用输入帧名。"""

REPAIR_HINT = ("上次输出不符合要求（%s）。请只输出一个完整的 JSON 对象，格式为 "
               '{"observations":[{"frame":"输入帧名","text":"画面语义",'
               '"verbatim":"画面原文"}]}，不要输出任何其他文字，确保 JSON 完整不被截断。')

TRUNCATION_MESSAGE = ("画面语义模型输出被截断（finish_reason=length）："
                      "请减小 vision.batch_size；vision.max_tokens 已达上限，"
                      "无法再调大")
TRUNCATION_USER_MESSAGE = "画面语义输出过长，已自动降低批次仍失败，可尝试更换视觉模型"
# 批次已拆到单帧仍被截断：没有再拆的余地，文案不能声称"已自动降低批次"。
TRUNCATION_SINGLE_MESSAGE = "画面语义输出过长，单帧批次仍被截断，可尝试更换视觉模型"
# 拆批递归有全局调用预算；耗尽后继续拆只会放大计费与耗时。
TRUNCATION_BUDGET_MESSAGE = "画面语义输出过长，拆分批次已达调用预算上限，已停止继续拆分"

DEFAULT_MODEL = "qwen3.8-omni-flash"
VISION_MODEL_WARNING = "该模型可能不支持视觉理解"
VISION_MODEL_PRIORITY = ("qwen-vl-plus", "qwen-vl-max", "qwen3-omni-flash")
DEFAULT_MAX_TOKENS = 4096
DEFAULT_MAX_FRAMES = 24
DEFAULT_MAX_BATCHES = 6
MAX_TOKENS_LIMIT = 4096
MAX_FRAMES_LIMIT = 48
MAX_BATCHES_LIMIT = 8
MAX_IMAGE_BYTES = 2 * 1024 * 1024       # 单图 base64 前的原始体积上限
_IMAGE_MAX_DIMENSION = 2048


class VisionConfigError(RuntimeError):
    """画面语义配置缺失：不发起请求，也不重试。"""


class VisionHTTPError(VisionConfigError):
    """配置/鉴权类 HTTP 错误（400/401/403）：不重试，直接暴露给调用方。"""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class _VisionReply(str):
    """兼容既有“_post 返回字符串”的契约，同时携带上游 usage 与真实流式状态。"""

    def __new__(cls, content, usage=None):
        obj = super().__new__(cls, content)
        obj.usage = usage if isinstance(usage, dict) else {}
        obj.streamed = False
        obj.fallback = False
        obj.fallback_reason = ""
        return obj


def _emit_status(on_status, event):
    """批次状态只是旁路通知，回调异常不得打断画面语义转写。"""
    if not callable(on_status):
        return
    try:
        on_status(event)
    except Exception:
        pass


def _bounded_int(conf, key, default, low, high):
    try:
        value = int(conf.get(key, default))
    except (TypeError, ValueError):
        value = default
    return max(low, min(value, high))


def _api_base(conf):
    return (conf.get("api_base") or "").strip().rstrip("/")


def _api_key(conf):
    return conf.get("api_key") or os.environ.get("VISION_API_KEY", "")


def _config_error(conf):
    if not _api_base(conf):
        return ("未配置画面语义模型 API 地址和密钥，已跳过画面语义转写"
                if not _api_key(conf) else "未配置画面语义模型 API 地址，已跳过画面语义转写")
    if not _api_key(conf):
        return "未配置画面语义模型 API 密钥，已跳过画面语义转写"
    return None


def _uniform_budget_frames(frames, limit):
    """旧契约：按预算均匀保留帧，且首尾帧一定保留。"""
    if limit <= 0 or len(frames) <= limit:
        return list(frames)
    if limit == 1:
        return [frames[0]]
    step = (len(frames) - 1) / (limit - 1)
    return [frames[int(round(index * step))] for index in range(limit)]


def _frame_ocr_text(ts, blocks):
    texts = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        try:
            start = float(block.get("start") or 0)
            end = float(block.get("end") or start)
        except (TypeError, ValueError):
            continue
        if start <= ts <= end:
            text = str(block.get("text") or "").strip()
            if text:
                texts.append(text)
    return " ".join(texts)


def _thumb_signature(path, size=32):
    """Pillow 轻量缩略图灰度像素，用于帧间 L1 差分；失败返回 None。"""
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(path) as image:
            resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR")
            gray = image.convert("L").resize((size, size), resample)
            getter = getattr(gray, "get_flattened_data", None)
            return list(getter() if callable(getter) else gray.getdata())
    except Exception:
        return None


def _pixel_change(prev, current):
    if not prev or not current or len(prev) != len(current):
        return 0.0
    diff = sum(abs(a - b) for a, b in zip(prev, current))
    return diff / (len(prev) * 255.0)


def _weighted_budget_frames(frames, limit, ocr_blocks):
    """信息量加权选帧：首尾必留，其余优先给画面变化大/出现新文字的帧。"""
    count = len(frames)
    if limit <= 0 or count <= limit:
        return list(frames)
    if limit == 1:
        return [frames[0]]
    if limit == 2:
        return [frames[0], frames[-1]]

    # 允许直接传每帧分数（与 frames 等长）；否则用 OCR 文本 + 缩略图像素差分。
    if isinstance(ocr_blocks, dict):
        ocr_blocks = [ocr_blocks]
    elif not isinstance(ocr_blocks, (list, tuple)):
        try:
            ocr_blocks = list(ocr_blocks)
        except TypeError:
            ocr_blocks = []
    if not ocr_blocks:
        return _uniform_budget_frames(frames, limit)
    numeric_scores = None
    if ocr_blocks and all(isinstance(value, (int, float)) for value in ocr_blocks):
        numeric_scores = [float(value) for value in ocr_blocks]
    blocks = [] if numeric_scores is not None else list(ocr_blocks or [])

    texts = [_frame_ocr_text(float(ts), blocks) for _, ts, _ in frames]
    signatures = [None] * count
    if numeric_scores is None:
        signatures = [_thumb_signature(path) for _, _, path in frames]

    scores = [0.0] * count
    for index in range(1, count):
        if numeric_scores is not None:
            scores[index] = (numeric_scores[index]
                             if index < len(numeric_scores) else 0.0)
            continue
        pixel = _pixel_change(signatures[index - 1], signatures[index])
        ratio = difflib.SequenceMatcher(
            None, texts[index - 1], texts[index]).ratio()
        text_change = 1.0 - ratio
        new_text = 1.0 if texts[index] and texts[index] != texts[index - 1] else 0.0
        scores[index] = 0.6 * pixel + 0.3 * text_change + 0.1 * new_text

    interior = list(range(1, count - 1))
    ranked = sorted(interior, key=lambda index: (-scores[index], index))
    chosen = set(ranked[:limit - 2])
    indices = sorted({0, count - 1, *chosen})
    return [frames[index] for index in indices]


def _budget_frames(frames, limit, ocr_blocks=None):
    """按预算保留帧，且首尾帧一定保留。

    未提供 ocr_blocks（或为空）时完全沿用旧的均匀采样契约；提供时启用
    信息量加权：缩略图 L1 像素差分 + OCR 文本变化度，预算优先分配给关键帧。
    """
    if ocr_blocks is None:
        return _uniform_budget_frames(frames, limit)
    try:
        if len(ocr_blocks) == 0:
            return _uniform_budget_frames(frames, limit)
    except TypeError:
        pass
    return _weighted_budget_frames(frames, limit, ocr_blocks)


def is_vision_model(model_id):
    """按模型 id 启发式判断是否可能支持视觉输入。

    只做保守的命名匹配：``vl`` / ``vision`` / ``omni`` / ``gpt-4o`` /
    ``gemini`` / ``claude`` 等常见视觉模型标记。未匹配不代表一定不支持，
    因此调用方只给出警告，不阻止保存或手动输入。
    """
    text = str(model_id or "").strip().lower()
    if not text:
        return False
    if "gpt-4o" in text or "internvl" in text:
        return True
    tokens = {token for token in re.split(r"[^a-z0-9]+", text) if token}
    if tokens & {"vl", "vision", "omni", "gemini", "claude"}:
        return True
    return bool(re.search(r"(?:^|[^a-z0-9])\d+v(?:[^a-z0-9]|$)", text))


def vision_model_warning(model_id):
    """不支持视觉启发式时返回中文提醒；空字符串表示未发现问题。"""
    if is_vision_model(model_id):
        return ""
    return ("%s，请确认该模型支持图片输入；仍可保存并在设置页手动更换"
            % VISION_MODEL_WARNING)


def pick_vision_model(models):
    """从模型列表自动选择视觉模型：优先 qwen-vl-plus/max/omni，再首个视觉模型。"""
    ordered = []
    for value in models or []:
        model = str(value or "").strip()
        if model and model not in ordered:
            ordered.append(model)
    if not ordered:
        return ""
    by_lower = {model.lower(): model for model in ordered}
    for preferred in VISION_MODEL_PRIORITY:
        if preferred in by_lower:
            return by_lower[preferred]
    for model in ordered:
        if is_vision_model(model):
            return model
    return ordered[0]


def test_connection(conf):
    error = _config_error(conf)
    if error:
        raise VisionConfigError(error)
    from PIL import Image
    with tempfile.TemporaryDirectory(prefix="video-asr-vision-test-") as temp:
        path = os.path.join(temp, "test.jpg")
        Image.new("RGB", (32, 32), "white").save(path, "JPEG")
        reply = _post(conf, [(1, 0.0, path)])
    values = _observations(reply)
    model = (conf.get("model") or DEFAULT_MODEL).strip() or DEFAULT_MODEL
    return f"结构校验通过：observations {len(values)} 条", model


def _image_limit(conf):
    try:
        limit = int(conf.get("max_image_bytes", MAX_IMAGE_BYTES))
    except (TypeError, ValueError):
        limit = MAX_IMAGE_BYTES
    return max(1, limit)


def _encode_image(path, limit):
    """读取图片字节；超过上限时用 Pillow 压缩/缩放，避免单图撑爆请求体。"""
    with open(path, "rb") as file:
        raw = file.read()
    if len(raw) <= limit:
        return raw
    try:
        from PIL import Image
    except ImportError:
        return raw
    try:
        with Image.open(io.BytesIO(raw)) as image:
            image = image.convert("RGB")
            resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
            image.thumbnail((_IMAGE_MAX_DIMENSION, _IMAGE_MAX_DIMENSION), resample)
            while True:
                for quality in (85, 70, 55, 40):
                    buffer = io.BytesIO()
                    image.save(buffer, format="JPEG", quality=quality, optimize=True)
                    data = buffer.getvalue()
                    if len(data) <= limit:
                        return data
                width, height = image.size
                if width <= 64 and height <= 64:
                    return data
                image = image.resize(
                    (max(1, width * 3 // 4), max(1, height * 3 // 4)), resample)
    except Exception:
        # 无法解码时保持原字节，至少保持既有上传契约；调用方仍能收到服务端响应。
        return raw


def _add_usage(target, usage):
    if not isinstance(usage, dict):
        return
    try:
        prompt = int(usage.get("prompt_tokens") or 0)
    except (TypeError, ValueError):
        prompt = 0
    try:
        completion = int(usage.get("completion_tokens") or 0)
    except (TypeError, ValueError):
        completion = 0
    try:
        total = int(usage.get("total_tokens"))
    except (TypeError, ValueError):
        total = prompt + completion
    target["prompt_tokens"] += prompt
    target["completion_tokens"] += completion
    target["total_tokens"] += total


def _record_vision_usage(video_id, usage, model, ok):
    """把一次真实拿到上游 usage 的画面语义调用记入全局账本。

    只记录 ``usage`` 非空（上游确实返回了 usage 字段）的调用：空字典/缺失
    一律跳过，宁可不计也不伪造 token。成功与失败都记录，``ok`` 仅用于区分；
    ``calls`` 按一次批次调用计 1，供 usage_totals 汇总调用次数。
    """
    if not video_id or not isinstance(usage, dict) or not usage:
        return
    counts = dict(usage)
    try:
        counts["calls"] = max(1, int(counts.get("calls") or 0))
    except (TypeError, ValueError):
        counts["calls"] = 1
    try:
        db.record_usage(video_id, "vision", counts, model=model or "", ok=ok)
    except Exception:
        # 计量失败不能影响画面语义主流程
        pass


def _post(conf, frames, stream=None, on_status=None, repair_hint=None):
    error = _config_error(conf)
    if error:
        raise VisionConfigError(error)
    base = _api_base(conf)
    key = _api_key(conf)
    model = (conf.get("model") or DEFAULT_MODEL).strip() or DEFAULT_MODEL
    limit = _image_limit(conf)
    content = [{"type": "text", "text": PROMPT}]
    if repair_hint:
        content.append({"type": "text", "text": repair_hint})
    for _, _, path in frames:
        encoded = base64.b64encode(_encode_image(path, limit)).decode("ascii")
        content.append({"type": "text", "text": f"帧名：{os.path.basename(path)}"})
        content.append({"type": "image_url", "image_url": {
            "url": f"data:image/jpeg;base64,{encoded}"}})
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "response_format": {"type": "json_object"},
        "temperature": 0.1,
        "max_tokens": _bounded_int(
            conf, "max_tokens", DEFAULT_MAX_TOKENS, 128, MAX_TOKENS_LIMIT),
    }
    if model.lower() == "qwen3.8-omni-flash":
        payload["reasoning_effort"] = "none"
    url = base + ("" if base.endswith("/chat/completions") else "/chat/completions")

    # 只有显式开启（参数或配置）才走流式；默认保持既有普通响应契约。
    use_stream = bool(conf.get("stream")) if stream is None else bool(stream)
    if use_stream:
        return _post_stream(conf, url, key, payload, model, on_status)

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    # 密钥只随同源请求发送；跨主机/端口/协议降级由 http_redirect 拒绝。
    req.add_unredirected_header("Authorization", f"Bearer {key}")
    try:
        with http_redirect.open_same_origin(
                req, timeout=float(conf.get("timeout_sec", 120))) as response:
            data = json.load(response)
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            body = ""
        message = f"HTTP {status}: {body[:200]}"
        if status in (400, 401, 403):
            # 配置/鉴权错误重试只会拖慢任务，直接按不可重试错误上抛。
            raise VisionHTTPError(
                status, f"画面语义请求鉴权/配置失败（{message}）") from exc
        raise
    usage = data.get("usage") if isinstance(data, dict) else None
    finish_reason = ""
    try:
        finish_reason = str(data["choices"][0].get("finish_reason") or "")
    except (KeyError, IndexError, TypeError, AttributeError):
        pass
    # 截断判定必须排在取 content 之前：被截断的响应常常缺 message，
    # 先取 content 会抛"响应结构不完整"，导致自动拆批降级与跳过重试全部失效。
    # 部分 OpenAI 兼容厂商用 "max_tokens" 作为 length 的别名。
    if finish_reason in ("length", "max_tokens"):
        error = ValueError(TRUNCATION_MESSAGE)
        error.usage = usage
        raise error
    try:
        content_value = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError("画面语义模型响应结构不完整") from exc
    return _VisionReply(content_value, usage)


def _post_stream(conf, url, key, payload, model, on_status=None):
    """真实流式解析：服务端拒绝 stream 时由 llm_stream 做普通回退并如实标记。"""
    try:
        result = llm_stream.stream_chat(
            url, key, payload, timeout=float(conf.get("timeout_sec", 120)))
    except llm_stream.StreamHTTPError as exc:
        if exc.status in (400, 401, 403):
            error = VisionHTTPError(
                exc.status,
                f"画面语义请求鉴权/配置失败（HTTP {exc.status}: {exc.detail[:200]}）")
            # 鉴权失败前若上游已回传 usage，保留给失败计量，不丢弃真实扣费数据。
            error.usage = getattr(exc, "usage", {}) or {}
            raise error from exc
        raise
    except llm_stream.StreamError:
        raise
    reply = _VisionReply(result.content, result.usage)
    reply.streamed = result.streamed
    reply.fallback = result.fallback
    reply.fallback_reason = result.fallback_reason
    _emit_status(on_status, {"type": "status", "phase": "batch_stream",
                             "streamed": result.streamed,
                             "fallback": result.fallback,
                             "fallback_reason": result.fallback_reason,
                             "chunks": result.chunks})
    if result.finish_reason in ("length", "max_tokens"):
        error = ValueError(TRUNCATION_MESSAGE)
        error.usage = result.usage
        raise error
    return reply


def _extract_json(text):
    """模型偶尔把 JSON 包在说明文字里：截取最外层对象/数组再解析。"""
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        end = text.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except ValueError:
                continue
    raise ValueError("画面语义模型输出不是有效 JSON")


def _observations(content):
    if not isinstance(content, str):
        raise ValueError("画面语义模型返回内容不是字符串")
    text = content.strip()
    if text.startswith("```"):
        text = text.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        data = json.loads(text)
    except ValueError:
        data = _extract_json(text)
    if isinstance(data, list):
        return data
    values = data.get("observations") if isinstance(data, dict) else None
    if not isinstance(values, list):
        raise ValueError("画面语义模型缺少 observations 数组")
    return values


def run_vision(sampled, conf, should_stop=None, ocr_blocks=None, on_status=None,
               video_id=None):
    frames, interval, duration = sampled
    result = {"status": "ok", "blocks": [], "error": None,
              "frames": 0, "duration": duration,
              "usage": {"prompt_tokens": 0, "completion_tokens": 0,
                        "total_tokens": 0},
              "streaming": {"enabled": bool(conf.get("stream")),
                            "streamed_batches": 0, "fallback_batches": 0,
                            "fallback_reason": ""}}
    if not frames:
        result["status"] = "skipped"
        _emit_status(on_status, {"type": "status", "phase": "skipped",
                                 "reason": "没有可用的画面帧"})
        return result
    error = _config_error(conf)
    if error:
        result.update(status="skipped", error=error)
        _emit_status(on_status, {"type": "status", "phase": "skipped",
                                 "reason": error})
        return result
    batch_size = _bounded_int(conf, "batch_size", 4, 1, 12)
    retries = _bounded_int(conf, "max_retries", 1, 0, 2)
    max_frames = _bounded_int(conf, "max_frames", DEFAULT_MAX_FRAMES, 1, MAX_FRAMES_LIMIT)
    max_batches = _bounded_int(conf, "max_batches", DEFAULT_MAX_BATCHES, 1, MAX_BATCHES_LIMIT)
    if ocr_blocks is None:
        ocr_blocks = conf.get("ocr_blocks")
    frames = _budget_frames(frames, min(max_frames, max_batches * batch_size),
                            ocr_blocks=ocr_blocks)
    result["frames"] = len(frames)
    by_name = {os.path.basename(path): (ts, path) for _, ts, path in frames}
    ordered_names = [os.path.basename(path) for _, _, path in frames]
    failed = 0
    errors = []
    model = (conf.get("model") or DEFAULT_MODEL).strip() or DEFAULT_MODEL
    stream_enabled = bool(conf.get("stream"))
    streamed_batches = 0
    fallback_batches = 0
    fallback_reason = ""
    batches_total = (len(frames) + batch_size - 1) // batch_size
    # 拆批降级的全局子调用预算。拆批最坏会把调用数放大到 2*batch_size-1 倍
    # （batch_size=4 时每批 1+2+4=7 次），既放大真实计费又可能把单任务拖到
    # timeout_sec×调用数。预算取「帧数」与「单批完整拆分所需」的较大者：
    # 小任务允许完整拆到单帧，大任务在帧数处封顶，避免全量拆分。
    split_budget = max(len(frames), 2 * batch_size - 1)
    split_calls = 0
    _emit_status(on_status, {"type": "status", "phase": "start",
                             "frames": len(frames), "batches": batches_total,
                             "stream": stream_enabled})
    class _BatchCancelled(Exception):
        pass

    def _run_batch(batch, batch_index, split=False):
        """单批请求与重试；确定性截断时自动对半拆批降级。

        返回 ``(values, last_error)``：values 为 None 表示整批失败；
        拆批后部分成功时 values 保留成功半批的结果，last_error 非空。

        ``split=True`` 表示这是拆批产生的子调用，受全局预算约束：预算耗尽后
        不再发起新的子调用，直接如实上报，避免无限放大计费与耗时。
        """
        nonlocal streamed_batches, fallback_batches, fallback_reason, split_calls
        if split:
            if split_calls >= split_budget:
                return None, TRUNCATION_BUDGET_MESSAGE
            split_calls += 1
        values = None
        last_error = ""
        repair_hint = None
        truncated = False
        for attempt in range(retries + 1):
            if should_stop and should_stop():
                _emit_status(on_status, {"type": "status", "phase": "cancelled",
                                         "current": batch_index,
                                         "total": batches_total})
                raise _BatchCancelled()
            attempt_usage = None
            attempt_ok = False
            try:
                reply = (_post(conf, batch, stream=True, on_status=on_status,
                               repair_hint=repair_hint)
                         if stream_enabled else
                         _post(conf, batch, repair_hint=repair_hint))
                usage = getattr(reply, "usage", None)
                if isinstance(reply, tuple) and len(reply) == 2:
                    reply, usage = reply
                if isinstance(usage, dict) and usage:
                    attempt_usage = usage
                values = _observations(reply)
                attempt_ok = True
                repair_hint = None
                if getattr(reply, "streamed", False):
                    streamed_batches += 1
                elif getattr(reply, "fallback", False):
                    fallback_batches += 1
                    fallback_reason = (getattr(reply, "fallback_reason", "") or
                                       fallback_reason)
                _emit_status(on_status, {"type": "status", "phase": "batch",
                                         "current": batch_index,
                                         "total": batches_total, "ok": True,
                                         "streamed": bool(getattr(reply, "streamed", False)),
                                         "fallback": bool(getattr(reply, "fallback", False))})
                break
            except VisionConfigError as exc:
                if attempt_usage is None:
                    failed_usage = getattr(exc, "usage", None)
                    if isinstance(failed_usage, dict) and failed_usage:
                        attempt_usage = failed_usage
                raise
            except urllib.error.HTTPError as exc:
                if exc.code in (400, 401, 403):
                    raise
                last_error = f"HTTPError: {exc}"[:300]
                errors.append(last_error)
            except llm_stream.StreamError as exc:
                if attempt_usage is None:
                    failed_usage = getattr(exc, "usage", None)
                    if isinstance(failed_usage, dict) and failed_usage:
                        attempt_usage = failed_usage
                last_error = f"{type(exc).__name__}: {exc}"[:300]
                errors.append(last_error)
            except Exception as exc:
                if attempt_usage is None:
                    failed_usage = getattr(exc, "usage", None)
                    if isinstance(failed_usage, dict) and failed_usage:
                        attempt_usage = failed_usage
                last_error = f"{type(exc).__name__}: {exc}"[:300]
                errors.append(last_error)
                if isinstance(exc, ValueError):
                    repair_hint = REPAIR_HINT % str(exc)[:120]
                    if str(exc) == TRUNCATION_MESSAGE:
                        # 确定性截断：同样预算重试必然再次截断，转入拆批降级。
                        truncated = True
                        break
            finally:
                # 成功与失败都按上游真实 usage 入账；没拿到 usage 的尝试不写。
                if attempt_usage:
                    _add_usage(result["usage"], attempt_usage)
                    _record_vision_usage(video_id, attempt_usage, model,
                                         attempt_ok)
            if attempt < retries:
                _emit_status(on_status, {"type": "status", "phase": "batch_retry",
                                         "current": batch_index,
                                         "total": batches_total,
                                         "attempt": attempt + 2,
                                         "error": last_error})
        if truncated and len(batch) > 1:
            mid = len(batch) // 2
            _emit_status(on_status, {"type": "status", "phase": "batch_split",
                                     "current": batch_index,
                                     "total": batches_total,
                                     "frames": len(batch),
                                     "into": [mid, len(batch) - mid]})
            left_values, left_error = _run_batch(batch[:mid], batch_index, split=True)
            right_values, right_error = _run_batch(batch[mid:], batch_index, split=True)
            merged = (left_values or []) + (right_values or [])
            error = left_error or right_error
            if left_values is None and right_values is None:
                return None, error or TRUNCATION_USER_MESSAGE
            return merged, error
        if truncated:
            # 批次已拆到单帧，没有再拆的余地：文案不能声称"已自动降低批次"。
            return None, TRUNCATION_SINGLE_MESSAGE
        if values is not None:
            return values, ""
        return None, last_error

    for batch_index, offset in enumerate(range(0, len(frames), batch_size), 1):
        batch = frames[offset:offset + batch_size]
        batch_names = {os.path.basename(path) for _, _, path in batch}
        _emit_status(on_status, {"type": "status", "phase": "batch_start",
                                 "current": batch_index, "total": batches_total,
                                 "frames": len(batch)})
        try:
            values, last_error = _run_batch(batch, batch_index)
        except _BatchCancelled:
            result.update(status="cancelled", blocks=[], error=None)
            return result
        except VisionConfigError as exc:
            result["blocks"].sort(key=lambda block: block["start"])
            result.update(status="skipped", error=str(exc)[:300])
            _emit_status(on_status, {"type": "status", "phase": "skipped",
                                     "reason": str(exc)[:300]})
            return result
        except urllib.error.HTTPError as exc:
            result["blocks"].sort(key=lambda block: block["start"])
            result.update(
                status="skipped",
                error=f"画面语义请求鉴权/配置失败（HTTP {exc.code}）"[:300])
            _emit_status(on_status, {"type": "status", "phase": "skipped",
                                     "reason": result["error"]})
            return result
        if values is None:
            failed += 1
            if last_error:
                errors.append(last_error)
            _emit_status(on_status, {"type": "status", "phase": "batch",
                                     "current": batch_index,
                                     "total": batches_total, "ok": False,
                                     "error": last_error})
            continue
        if last_error:
            # 拆批后部分成功：保留成功半批的块，整批仍计一次失败。
            failed += 1
            errors.append(last_error)
            _emit_status(on_status, {"type": "status", "phase": "batch",
                                     "current": batch_index,
                                     "total": batches_total, "ok": False,
                                     "partial": True, "error": last_error})
        for value in values:
            if not isinstance(value, dict):
                continue
            name = os.path.basename(str(value.get("frame") or ""))
            text = str(value.get("text") or "").strip()
            if name not in batch_names or not text:
                continue
            ts = by_name[name][0]
            pos = ordered_names.index(name)
            end = frames[pos + 1][1] if pos + 1 < len(frames) else ts + interval
            result["blocks"].append({
                "start": ts, "end": end, "text": text[:1000],
                "verbatim": str(value.get("verbatim") or "")[:1000],
                "frame": name, "model": model,
            })
    result["blocks"].sort(key=lambda block: block["start"])
    usage = result["usage"]
    if not usage["total_tokens"]:
        usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
    result["streaming"] = {"enabled": stream_enabled,
                           "streamed_batches": streamed_batches,
                           "fallback_batches": fallback_batches,
                           "fallback_reason": fallback_reason}
    if failed:
        result["status"] = "partial" if result["blocks"] else "failed"
        result["error"] = errors[-1] if errors else "画面语义模型批次失败"
    _emit_status(on_status, {"type": "status", "phase": "done",
                             "status": result["status"],
                             "blocks": len(result["blocks"]),
                             "failed_batches": failed,
                             "streamed_batches": streamed_batches,
                             "fallback_batches": fallback_batches,
                             "usage": dict(usage)})
    return result
