# -*- coding: utf-8 -*-
"""统一流式客户端与流式总结/问答/画面语义回归。

全部走 127.0.0.1 回环或内存替身，不产生外网请求、不消耗真实额度。
"""
import http.server
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import db
import llm_stream
import llm_summary
import vision_understanding

SSE_HEADERS = {"Content-Type": "text/event-stream; charset=utf-8"}
JSON_HEADERS = {"Content-Type": "application/json"}


# ------------------------------------------------------------------ 离线工具
def sse_body(events, done=True):
    """把事件序列拼成真实 SSE 报文：每个事件后必须有一个空行。"""
    blocks = []
    for event in events:
        payload = event if isinstance(event, str) else json.dumps(
            event, ensure_ascii=False)
        blocks.append("data: " + payload)
    if done:
        blocks.append("data: [DONE]")
    return ("\n\n".join(blocks) + "\n\n").encode("utf-8")


def json_body(payload):
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def delta_events(text, size=24, usage=None):
    events = [{"choices": [{"delta": {"content": text[i:i + size]}}]}
              for i in range(0, len(text), size)]
    events.append({"choices": [{"delta": {}, "finish_reason": "stop"}]})
    if usage:
        events.append({"choices": [], "usage": usage})
    return events


class OfflineServer:
    """本地 HTTP 服务：记录每个请求，由 responder 决定响应。"""

    def __init__(self, responder):
        self.responder = responder
        self.requests = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw.decode("utf-8") or "{}")
                except ValueError:
                    body = {"_raw": raw.decode("utf-8", "ignore")}
                record = {"path": self.path,
                          "headers": {key.lower(): value
                                      for key, value in self.headers.items()},
                          "body": body}
                outer.requests.append(record)
                status, headers, payload = outer.responder(
                    len(outer.requests), record)
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                if payload:
                    self.wfile.write(payload)

            def do_GET(self):
                # 同源 302 后共享层按语义把 POST 降级为 GET；记录并正常响应。
                record = {"path": self.path,
                          "headers": {key.lower(): value
                                      for key, value in self.headers.items()},
                          "body": {}}
                outer.requests.append(record)
                status, headers, payload = outer.responder(
                    len(outer.requests), record)
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                if payload:
                    self.wfile.write(payload)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class _DbTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-stream-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        self.addCleanup(lambda: setattr(db, "DB_PATH", self.old_db_path))
        db.init()
        db.save_settings({"web_search": False})
        self.vid = db.create_video("local://stream-" + self.id(), "local")
        db.update(self.vid, status="done", title="流式测试")

    def _segments(self, count=2):
        for idx in range(count):
            db.append_segment(self.vid, {
                "start": float(idx * 2), "end": float(idx * 2 + 1),
                "text": f"第{idx:03d}段 流式内容 真实实体",
            }, idx)


# ------------------------------------------------------------------ SSE 分帧
class SseFramingTest(unittest.TestCase):
    def test_single_and_multiple_events(self):
        lines = ['data: {"a":1}\n', '\n', 'data: {"b":2}\n', '\n']
        self.assertEqual(list(llm_stream.iter_sse_payloads(lines)),
                         ['{"a":1}', '{"b":2}'])

    def test_multiline_data_is_joined_with_newline(self):
        lines = ['data: {"choices":\n', 'data: [{"delta":{}}]}\n', '\n']
        payloads = list(llm_stream.iter_sse_payloads(lines))
        self.assertEqual(len(payloads), 1)
        self.assertEqual(json.loads(payloads[0]),
                         {"choices": [{"delta": {}}]})

    def test_crlf_comments_and_unknown_fields(self):
        body = ("event: message\r\n"
                "id: 7\r\n"
                ": keep-alive\r\n"
                "data: {\"x\":1}\r\n\r\n").splitlines(True)
        self.assertEqual(list(llm_stream.iter_sse_payloads(body)), ['{"x":1}'])

    def test_payload_without_trailing_blank_is_still_dispatched(self):
        self.assertEqual(list(llm_stream.iter_sse_payloads(['data: [DONE]'])),
                         ['[DONE]'])

    def test_response_lines_supports_read_only_response(self):
        class ReadOnly:
            def read(self):
                return b'data: {"a":1}\n\ndata: [DONE]\n\n'

        payloads = list(llm_stream.iter_sse_payloads(
            llm_stream.response_lines(ReadOnly())))
        self.assertEqual(payloads, ['{"a":1}', '[DONE]'])


# ------------------------------------------------------------------ 客户端
class StreamClientTest(unittest.TestCase):
    def _serve(self, responder):
        server = OfflineServer(responder)
        self.addCleanup(server.close)
        return server

    def test_request_uses_stream_and_final_usage(self):
        events = delta_events("你好", usage={
            "prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18})
        server = self._serve(lambda n, req: (200, SSE_HEADERS, sse_body(events)))

        seen = []
        result = llm_stream.stream_chat(server.url + "/chat/completions",
                                        "secret-key",
                                        {"model": "m", "messages": []},
                                        timeout=5)

        sent = server.requests[0]
        self.assertTrue(sent["body"]["stream"])
        self.assertEqual(sent["body"]["stream_options"], {"include_usage": True})
        self.assertEqual(sent["headers"].get("authorization"), "Bearer secret-key")
        self.assertEqual(result.status, "streamed")
        self.assertTrue(result.streamed)
        self.assertEqual(result.content, "你好")
        self.assertEqual(result.chunks, 1)
        self.assertEqual(result.usage, {"prompt_tokens": 11, "completion_tokens": 7,
                                        "total_tokens": 18})
        self.assertEqual(seen, [])

    def test_multimodal_delta_parts_are_concatenated(self):
        events = [
            {"choices": [{"delta": {"content": [
                {"type": "text", "text": "架构"},
                {"type": "text", "text": "图"}]}}]},
            {"choices": [{"delta": {"content": "完成"}, "finish_reason": "stop"}]},
        ]
        server = self._serve(lambda n, req: (200, SSE_HEADERS, sse_body(events)))
        result = llm_stream.stream_chat(server.url, "k", {"model": "m"}, timeout=5)
        self.assertEqual(result.content, "架构图完成")

    def test_sse_error_payload_raises_without_fallback(self):
        server = self._serve(lambda n, req: (200, SSE_HEADERS, sse_body([
            {"error": {"message": "quota exhausted"}}], done=False)))
        with self.assertRaises(llm_stream.StreamError) as caught:
            llm_stream.stream_chat(server.url, "k", {"model": "m"}, timeout=5)
        self.assertIn("quota exhausted", str(caught.exception))
        self.assertEqual(len(server.requests), 1, "错误分片不得触发普通回退")

    def test_invalid_json_chunk_raises(self):
        server = self._serve(lambda n, req: (200, SSE_HEADERS, sse_body(
            ["not-json"], done=False)))
        with self.assertRaises(llm_stream.StreamError) as caught:
            llm_stream.stream_chat(server.url, "k", {"model": "m"}, timeout=5)
        self.assertIn("JSON", str(caught.exception))

    def test_disconnect_keeps_partial_and_raises(self):
        events = delta_events("半截回答")[:1]
        server = self._serve(lambda n, req: (200, SSE_HEADERS,
                                             sse_body(events, done=False)))
        with self.assertRaises(llm_stream.StreamDisconnected) as caught:
            llm_stream.stream_chat(server.url, "k", {"model": "m"}, timeout=5)
        self.assertEqual(caught.exception.partial, "半截回答")

    def test_cancel_stops_after_real_partial(self):
        events = delta_events("一二三四", size=1)
        server = self._serve(lambda n, req: (200, SSE_HEADERS, sse_body(events)))
        calls = {"n": 0}

        def should_stop():
            calls["n"] += 1
            return calls["n"] > 2

        with self.assertRaises(llm_stream.StreamCancelled) as caught:
            llm_stream.stream_chat(server.url, "k", {"model": "m"},
                                   timeout=5, should_stop=should_stop)
        self.assertEqual(caught.exception.partial, "一")

    def test_socket_timeout_is_classified(self):
        class TimeoutResponse:
            headers = SSE_HEADERS

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def readline(self):
                raise socket.timeout("timed out")

        with mock.patch.object(llm_stream, "_open", return_value=TimeoutResponse()):
            with self.assertRaises(llm_stream.StreamTimeout):
                llm_stream.stream_chat("http://example.test/v1", "k",
                                       {"model": "m"}, timeout=1)

    def test_http_error_is_not_retried(self):
        server = self._serve(lambda n, req: (
            500, JSON_HEADERS, b'{"error":"boom"}'))
        with self.assertRaises(llm_stream.StreamHTTPError) as caught:
            llm_stream.stream_chat(server.url, "k", {"model": "m"}, timeout=5)
        self.assertEqual(caught.exception.status, 500)
        self.assertEqual(len(server.requests), 1)

    def test_explicit_unsupported_falls_back_to_non_stream(self):
        def responder(index, request):
            if index == 1:
                return (400, JSON_HEADERS, b'{"error":{"message":'
                                            b'"stream is not supported"}}')
            return (200, JSON_HEADERS, json_body({
                "choices": [{"message": {"content": "普通回答"},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3,
                          "total_tokens": 8}}))

        server = self._serve(responder)
        events = list(llm_stream.iter_chat(server.url, "k", {"model": "m"},
                                           timeout=5))
        phases = [e.get("phase") for e in events if e.get("type") == "status"]
        self.assertIn("fallback", phases)
        self.assertFalse([e for e in events if e.get("type") == "delta"],
                         "回退路径不得伪造流式 delta")
        done = events[-1]
        self.assertEqual(done["status"], "fallback")
        self.assertFalse(done["streamed"])
        self.assertEqual(done["content"], "普通回答")
        self.assertEqual(done["usage"]["total_tokens"], 8)
        self.assertEqual(len(server.requests), 2)
        self.assertTrue(server.requests[0]["body"]["stream"])
        self.assertNotIn("stream", server.requests[1]["body"])

    def test_json_response_ignoring_stream_is_real_fallback(self):
        def responder(index, request):
            return (200, JSON_HEADERS, json_body({
                "choices": [{"message": {"content": "普通响应"}}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 1,
                          "total_tokens": 3}}))

        server = self._serve(responder)
        result = llm_stream.stream_chat(server.url, "k", {"model": "m"}, timeout=5)
        self.assertEqual(result.status, "fallback")
        self.assertEqual(result.content, "普通响应")
        self.assertIn("JSON", result.fallback_reason)
        self.assertEqual(len(server.requests), 1,
                         "服务端已给出完整 JSON 时不应再发第二次请求")

    def test_stream_options_rejection_keeps_streaming_without_options(self):
        def responder(index, request):
            if index == 1:
                return (400, JSON_HEADERS, b'{"error":{"message":'
                                            b'"Unrecognized request argument: '
                                            b'stream_options"}}')
            return (200, SSE_HEADERS, sse_body(delta_events("仍然流式")))

        server = self._serve(responder)
        result = llm_stream.stream_chat(server.url, "k", {"model": "m"}, timeout=5)
        self.assertEqual(result.status, "streamed")
        self.assertEqual(result.content, "仍然流式")
        self.assertEqual(len(server.requests), 2)
        self.assertIn("stream_options", server.requests[0]["body"])
        self.assertNotIn("stream_options", server.requests[1]["body"])
        self.assertTrue(server.requests[1]["body"]["stream"])

    def test_same_origin_redirect_keeps_key(self):
        def responder(index, request):
            if request["path"].endswith("/moved"):
                return (200, SSE_HEADERS, sse_body(delta_events("ok")))
            return (302, {"Location": "/v1/moved"}, b"")

        server = self._serve(responder)
        result = llm_stream.stream_chat(server.url + "/chat/completions", "k",
                                        {"model": "m"}, timeout=5)
        self.assertEqual(result.content, "ok")
        self.assertEqual(len(server.requests), 2)
        for request in server.requests:
            self.assertEqual(request["headers"].get("authorization"), "Bearer k")

    def test_cross_origin_redirect_is_refused(self):
        hits = []

        def second(index, request):
            hits.append(index)
            return (200, SSE_HEADERS, sse_body(delta_events("leak")))

        target = self._serve(second)

        def first(index, request):
            return (302, {"Location": target.url + "/moved"}, b"")

        origin = self._serve(first)
        with self.assertRaises(llm_stream.StreamError) as caught:
            llm_stream.stream_chat(origin.url, "k", {"model": "m"}, timeout=5)
        self.assertIn("重定向", str(caught.exception))
        self.assertEqual(hits, [])
        self.assertEqual(origin.requests[0]["headers"].get("authorization"),
                         "Bearer k")


# ------------------------------------------------------------------ 流式总结
class SummaryStreamTest(_DbTest):
    def _run(self, responder, **kwargs):
        server = OfflineServer(responder)
        self.addCleanup(server.close)
        config = (server.url, "test-key", "test-model", "openai")
        with mock.patch.object(llm_summary, "_resolve_config", return_value=config):
            events = []
            result = llm_summary.summarize_stream(
                self.vid, on_event=events.append, **kwargs)
        return result, events, server

    def test_streams_real_reduce_deltas_and_persists(self):
        self._segments(2)
        payload = json.dumps({
            "overview": "流式概要", "highlights": [], "chapters": [],
            "entities": [], "tools": [], "takeaways": ["看完"],
        }, ensure_ascii=False)
        events = delta_events(payload, size=30, usage={
            "prompt_tokens": 100, "completion_tokens": 40,
            "total_tokens": 140})
        result, emitted, server = self._run(
            lambda n, req: (200, SSE_HEADERS, sse_body(events)))

        phases = [e.get("phase") for e in emitted if e.get("type") == "status"]
        self.assertIn("prepare", phases)
        self.assertIn("reduce", phases)
        self.assertTrue([e for e in emitted if e.get("type") == "delta"],
                        "真实 SSE 必须产生 delta 事件")
        self.assertIn("done", phases)
        self.assertEqual(result["overview"], "流式概要")
        self.assertEqual(result["streaming"]["mode"], "streamed")
        self.assertTrue(result["streaming"]["streamed"])
        self.assertEqual(result["scoring"]["stream_mode"], "streamed")
        self.assertEqual(result["scoring"]["usage"],
                         {"prompt_tokens": 100, "completion_tokens": 40,
                          "total_tokens": 140, "calls": 1})
        saved = db.get_summary(self.vid)
        self.assertEqual(saved["overview"], "流式概要")
        self.assertEqual(saved["scoring"]["stream_mode"], "streamed")
        self.assertEqual(len(server.requests), 1)

    def test_server_ignoring_stream_marks_fallback_without_fake_delta(self):
        self._segments(1)
        payload = {"choices": [{"message": {
            "content": json.dumps({"overview": "普通概要", "highlights": [],
                                   "chapters": [], "entities": [],
                                   "tools": [], "takeaways": []},
                                  ensure_ascii=False)},
            "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 6, "completion_tokens": 4,
                      "total_tokens": 10}}
        result, emitted, server = self._run(
            lambda n, req: (200, JSON_HEADERS, json_body(payload)))

        self.assertEqual([e for e in emitted if e.get("type") == "delta"], [],
                         "服务端没流式返回时不得伪造 delta")
        self.assertEqual(result["overview"], "普通概要")
        self.assertEqual(result["streaming"]["mode"], "fallback")
        self.assertFalse(result["streaming"]["streamed"])
        self.assertTrue(result["streaming"]["fallback_reason"])
        self.assertEqual(result["scoring"]["usage"]["total_tokens"], 10)
        self.assertEqual(server.requests[0]["body"]["stream"], True)

    def test_explicit_unsupported_falls_back_once(self):
        self._segments(1)
        payload_text = json.dumps({
            "overview": "回退概要", "highlights": [], "chapters": [],
            "entities": [], "tools": [], "takeaways": []}, ensure_ascii=False)

        def responder(index, request):
            if index == 1:
                return (400, JSON_HEADERS,
                        b'{"error":{"message":"unsupported stream parameter"}}')
            return (200, JSON_HEADERS, json_body({
                "choices": [{"message": {"content": payload_text}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2,
                          "total_tokens": 5}}))

        result, emitted, server = self._run(responder)
        self.assertEqual(result["overview"], "回退概要")
        self.assertEqual(result["streaming"]["mode"], "fallback")
        self.assertEqual(len(server.requests), 2)
        self.assertFalse([e for e in emitted if e.get("type") == "delta"])


# ------------------------------------------------------------------ 流式问答
class QaStreamTest(_DbTest):
    def _run(self, responder, question="讲了什么？"):
        server = OfflineServer(responder)
        self.addCleanup(server.close)
        config = (server.url, "test-key", "test-model", "openai")
        with mock.patch.object(llm_summary, "_resolve_config", return_value=config):
            events = list(llm_summary.ask_video_stream(self.vid, question))
        return events, server

    def test_deltas_citations_usage_and_persistence(self):
        db.append_segment(self.vid, {"start": 252.0, "end": 260.0,
                                     "text": "这里重点讨论了成本控制"}, 0)
        answer = "成本控制是重点 [04:12]。"
        events = delta_events(answer, size=5, usage={
            "prompt_tokens": 20, "completion_tokens": 8, "total_tokens": 28})
        emitted, server = self._run(
            lambda n, req: (200, SSE_HEADERS, sse_body(events)))

        deltas = [e["text"] for e in emitted if e.get("type") == "delta"]
        self.assertEqual("".join(deltas), answer)
        done = emitted[-1]
        self.assertEqual(done["type"], "done")
        self.assertTrue(done["streamed"])
        self.assertFalse(done["fallback"])
        self.assertEqual(done["answer"], answer)
        self.assertEqual(done["citations"], [{"label": "04:12", "t": 252}])
        self.assertEqual(done["usage"]["total_tokens"], 28)
        self.assertEqual(done["model"], "test-model")

        rows = db.list_qa_messages(self.vid)
        self.assertEqual([r["role"] for r in rows], ["user", "assistant"])
        self.assertEqual(rows[1]["content"], answer)
        self.assertEqual(rows[1]["citations"], done["citations"])
        self.assertEqual(rows[1]["usage"], done["usage"])

    def test_fallback_response_is_explicit(self):
        db.append_segment(self.vid, {"start": 0.0, "end": 1.0,
                                     "text": "开场内容"}, 0)
        payload = {"choices": [{"message": {"content": "视频没有提到定价。"}}],
                   "usage": {"prompt_tokens": 4, "completion_tokens": 2,
                             "total_tokens": 6}}
        emitted, server = self._run(
            lambda n, req: (200, JSON_HEADERS, json_body(payload)),
            question="定价是多少？")

        self.assertFalse([e for e in emitted if e.get("type") == "delta"])
        done = emitted[-1]
        self.assertEqual(done["type"], "done")
        self.assertFalse(done["streamed"])
        self.assertTrue(done["fallback"])
        self.assertTrue(done["fallback_reason"])
        self.assertEqual(done["usage"]["total_tokens"], 6)
        self.assertEqual(len(db.list_qa_messages(self.vid)), 2)

    def test_disconnect_emits_error_and_keeps_nothing(self):
        db.append_segment(self.vid, {"start": 0.0, "end": 1.0,
                                     "text": "开场内容"}, 0)
        events = delta_events("未完成", size=2)[:2]
        emitted, _ = self._run(
            lambda n, req: (200, SSE_HEADERS, sse_body(events, done=False)))

        error = emitted[-1]
        self.assertEqual(error["type"], "error")
        self.assertFalse(error["cancelled"])
        self.assertEqual(error["partial"], "未完成")
        self.assertIn("中断", error["detail"])
        self.assertEqual(db.list_qa_messages(self.vid), [])

    def test_cancelled_event_is_marked(self):
        db.append_segment(self.vid, {"start": 0.0, "end": 1.0,
                                     "text": "开场内容"}, 0)

        def cancelled(url, api_key, payload, **kwargs):
            yield {"type": "status", "phase": "connecting"}
            exc = llm_stream.StreamCancelled("用户取消")
            yield {"type": "error", "code": "cancelled", "message": "用户取消",
                   "partial": "", "usage": {}, "_error": exc}

        config = ("http://127.0.0.1:9", "test-key", "test-model", "openai")
        with mock.patch.object(llm_summary, "_resolve_config",
                               return_value=config), \
                mock.patch.object(llm_summary.llm_stream, "iter_chat",
                                  side_effect=cancelled):
            emitted = list(llm_summary.ask_video_stream(self.vid, "问题"))
        self.assertTrue(emitted[-1]["cancelled"])
        self.assertEqual(db.list_qa_messages(self.vid), [])

    def test_blank_question_and_missing_video_raise_before_iteration(self):
        with self.assertRaises(llm_summary.SummarizeError):
            llm_summary.ask_video_stream(self.vid, "   ")
        with self.assertRaises(llm_summary.SummarizeError):
            llm_summary.ask_video_stream("missing-vid", "问题")


# ------------------------------------------------------------------ 画面语义
class VisionStreamTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-vision-stream-")
        self.addCleanup(self.temp.cleanup)
        self.frames = []
        for idx, ts in enumerate((0.0, 5.0, 80.0), 1):
            path = os.path.join(self.temp.name, f"f_{idx:05d}.jpg")
            with open(path, "wb") as file:
                file.write(b"jpeg" + bytes([idx]))
            self.frames.append((idx, ts, path))
        self.sampled = (self.frames, 5.0, 90.0)

    def _conf(self, url, **extra):
        conf = {"api_base": url, "api_key": "test-key", "model": "qwen3.8-omni-flash",
                "batch_size": 2, "max_retries": 0, "timeout_sec": 5, "stream": True}
        conf.update(extra)
        return conf

    def test_streamed_batches_feed_real_status_and_blocks(self):
        payload = json.dumps({"observations": [
            {"frame": "f_00001.jpg", "text": "架构图", "verbatim": "客户端"},
            {"frame": "f_00002.jpg", "text": "运行结果", "verbatim": "运行"},
            {"frame": "f_00003.jpg", "text": "性能对比", "verbatim": "性能"},
        ]}, ensure_ascii=False)
        server = OfflineServer(lambda n, req: (
            200, SSE_HEADERS, sse_body(delta_events(payload, size=25, usage={
                "prompt_tokens": 10, "completion_tokens": 5}))))
        self.addCleanup(server.close)
        statuses = []

        result = vision_understanding.run_vision(
            self.sampled, self._conf(server.url), on_status=statuses.append)

        self.assertEqual(result["status"], "ok")
        self.assertEqual([b["start"] for b in result["blocks"]], [0.0, 5.0, 80.0])
        self.assertEqual(result["streaming"]["streamed_batches"], 2)
        self.assertEqual(result["streaming"]["fallback_batches"], 0)
        self.assertEqual(result["usage"]["prompt_tokens"], 20)
        phases = [event.get("phase") for event in statuses]
        self.assertEqual(phases[0], "start")
        self.assertIn("batch_start", phases)
        self.assertIn("batch", phases)
        self.assertEqual(statuses[-1]["phase"], "done")
        batch_events = [e for e in statuses if e.get("phase") == "batch"]
        self.assertEqual([e["current"] for e in batch_events], [1, 2])
        self.assertTrue(all(e["ok"] for e in batch_events))
        self.assertTrue(all(e["streamed"] for e in batch_events))
        self.assertTrue(server.requests[0]["body"]["stream"])

    def test_json_response_when_stream_ignored_marks_fallback(self):
        payload = {"choices": [{"message": {"content": json.dumps(
            {"observations": [{"frame": "f_00001.jpg", "text": "架构图",
                               "verbatim": "客户端"}]}, ensure_ascii=False)}}],
            "usage": {"prompt_tokens": 2, "completion_tokens": 1,
                      "total_tokens": 3}}
        server = OfflineServer(lambda n, req: (200, JSON_HEADERS, json_body(payload)))
        self.addCleanup(server.close)

        result = vision_understanding.run_vision(
            (self.frames[:1], 5.0, 10.0), self._conf(server.url))

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["blocks"][0]["text"], "架构图")
        self.assertEqual(result["streaming"]["streamed_batches"], 0)
        self.assertEqual(result["streaming"]["fallback_batches"], 1)
        self.assertTrue(result["streaming"]["fallback_reason"])
        self.assertEqual(len(server.requests), 1,
                         "完整 JSON 响应不应再发普通重试请求")

    def test_batch_status_reports_real_retry_and_failure(self):
        def responder(index, request):
            return (500, JSON_HEADERS, b'{"error":"boom"}')

        server = OfflineServer(responder)
        self.addCleanup(server.close)
        statuses = []
        result = vision_understanding.run_vision(
            (self.frames[:1], 5.0, 10.0),
            self._conf(server.url, max_retries=1), on_status=statuses.append)

        phases = [event.get("phase") for event in statuses]
        self.assertIn("batch_retry", phases)
        failed = [e for e in statuses if e.get("phase") == "batch" and not e.get("ok")]
        self.assertEqual(failed[0]["current"], 1)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["streaming"]["streamed_batches"], 0)

    def test_non_stream_config_keeps_old_contract(self):
        payload = json.dumps({"observations": []})
        with mock.patch.object(vision_understanding, "_post",
                               return_value=payload) as post:
            result = vision_understanding.run_vision(self.sampled, {
                "api_base": "https://vision.example.com/v1", "api_key": "k",
                "batch_size": 2, "max_retries": 0})
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["streaming"]["enabled"])
        for call in post.call_args_list:
            self.assertEqual(len(call.args), 2, "默认仍走既有 _post(conf, frames) 契约")


if __name__ == "__main__":
    unittest.main()
