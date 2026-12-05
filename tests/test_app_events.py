# -*- coding: utf-8 -*-
"""全局退出事件：closing 状态机与 /api/app/events SSE 终态推送。

全部使用临时数据库与临时目录；不联网、不启动真实服务。
"""
import asyncio
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import db
import events
import main


def _scope(method="GET", path="/api/x", headers=None, query_string=b""):
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": query_string,
        "root_path": "",
        "headers": headers or [],
        "server": ("127.0.0.1", 8000),
        "client": ("127.0.0.1", 12345),
    }


def _mock_request(disconnected=False):
    request = mock.Mock()
    request.is_disconnected = mock.AsyncMock(return_value=disconnected)
    return request


def _frames(chunks):
    """把 SSE 文本块拆成 (event, data) 列表；注释行（: ping）不计入。"""
    out = []
    for chunk in chunks:
        lines = chunk.splitlines()
        event, data = None, None
        for line in lines:
            if line.startswith("event: "):
                event = line[len("event: "):]
            elif line.startswith("data: "):
                data = line[len("data: "):]
        if data is not None:
            out.append((event, json.loads(data)))
    return out


class _EventsBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-app-events-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        self.old_base = main.BASE
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        main.BASE = self.temp.name
        env = mock.patch.dict(os.environ, {"AIVIDEO_APP_TOKEN": ""})
        env.start()
        self.addCleanup(env.stop)
        events.reset_app_closing()
        self.addCleanup(events.reset_app_closing)
        self.addCleanup(self._restore)
        db.init()

    def _restore(self):
        db.DB_PATH = self.old_db_path
        main.BASE = self.old_base


class AppClosingStateTest(_EventsBase):
    def test_default_is_open(self):
        self.assertFalse(events.is_app_closing())

    def test_mark_and_reset_roundtrip_keeps_reason(self):
        events.mark_app_closing("restart")
        self.assertTrue(events.is_app_closing())
        self.assertEqual(events.app_closing_reason(), "restart")
        events.reset_app_closing()
        self.assertFalse(events.is_app_closing())
        self.assertEqual(events.app_closing_reason(), "")

    def test_mark_default_reason_is_shutdown(self):
        events.mark_app_closing()
        self.assertEqual(events.app_closing_reason(), "shutdown")

    def test_mark_is_idempotent_and_thread_safe(self):
        errors = []

        def worker(index):
            try:
                events.mark_app_closing(f"worker-{index}")
                events.is_app_closing()
            except Exception as exc:      # noqa: BLE001 - 测试收集线程异常
                errors.append(exc)

        import threading
        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertEqual(errors, [])
        self.assertTrue(events.is_app_closing())
        self.assertTrue(events.app_closing_reason())


class AppEventsStreamTest(_EventsBase):
    def test_already_closing_streams_shutdown_immediately(self):
        events.mark_app_closing("shutdown")

        async def collect():
            response = await main.app_events(_mock_request())
            return [chunk async for chunk in response.body_iterator]

        frames = _frames(asyncio.run(asyncio.wait_for(collect(), 5)))
        self.assertEqual(frames, [("app_shutdown", {"reason": "shutdown"})])

    def test_heartbeat_then_shutdown_when_marked(self):
        chunks = []

        async def scenario():
            response = await main.app_events(_mock_request())
            async def consume():
                async for chunk in response.body_iterator:
                    chunks.append(chunk)
                    if "event: app_shutdown" not in chunk:
                        events.mark_app_closing("shutdown")
            await asyncio.wait_for(consume(), 5)
            return response

        with mock.patch.object(main, "APP_EVENTS_PING_SECONDS", 0):
            response = asyncio.run(scenario())
        self.assertEqual(response.media_type, "text/event-stream")
        self.assertIn(": ping\n\n", chunks)
        frames = _frames(chunks)
        self.assertEqual(frames, [("app_shutdown", {"reason": "shutdown"})])

    def test_disconnected_client_exits_without_shutdown_event(self):
        async def collect():
            response = await main.app_events(_mock_request(disconnected=True))
            return [chunk async for chunk in response.body_iterator]

        with mock.patch.object(main, "APP_EVENTS_PING_SECONDS", 0):
            chunks = asyncio.run(asyncio.wait_for(collect(), 5))
        self.assertEqual(_frames(chunks), [])


class AppEventsAuthTest(_EventsBase):
    async def _asgi_app_events(self, headers, query_string=b""):
        messages = []
        state = {"calls": 0}

        async def receive():
            state["calls"] += 1
            if state["calls"] == 1:
                return {"type": "http.request", "body": b"", "more_body": False}
            return {"type": "http.disconnect"}

        async def send(message):
            messages.append(message)

        await asyncio.wait_for(main.app(
            _scope(path="/api/app/events", headers=headers,
                   query_string=query_string), receive, send), 10)
        status = next(m["status"] for m in messages if m["type"] == "http.response.start")
        response_headers = dict(next(m for m in messages
                                     if m["type"] == "http.response.start")["headers"])
        return status, response_headers

    def test_requires_app_token(self):
        with mock.patch.dict(os.environ, {"AIVIDEO_APP_TOKEN": "shell-token"}):
            status, _ = asyncio.run(self._asgi_app_events(
                [(b"host", b"127.0.0.1:8000")]))
            self.assertEqual(status, 403)
            status, _ = asyncio.run(self._asgi_app_events(
                [(b"host", b"127.0.0.1:8000"), (b"x-app-token", b"wrong")]))
            self.assertEqual(status, 403)

    def test_query_token_is_accepted_for_event_source(self):
        with mock.patch.dict(os.environ, {"AIVIDEO_APP_TOKEN": "shell-token"}):
            with mock.patch.object(main, "APP_EVENTS_PING_SECONDS", 0):
                status, headers = asyncio.run(self._asgi_app_events(
                    [(b"host", b"127.0.0.1:8000")],
                    query_string=b"app_token=shell-token"))
        self.assertEqual(status, 200)
        self.assertTrue(headers[b"content-type"].startswith(b"text/event-stream"))


if __name__ == "__main__":
    unittest.main()
