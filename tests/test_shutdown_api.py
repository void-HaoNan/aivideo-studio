# -*- coding: utf-8 -*-
"""停止端点回归：鉴权、先应答后停机、reason 透传、异常隔离与开发态回退。

全部离线：只直接调用 ASGI 应用与端点函数，handler/os._exit 均用替身，
不启动服务、不真正退出进程。
"""
import asyncio
import json
import os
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
import main

TOKEN = "shutdown-test-token"
PATH = "/api/system/shutdown"


def _scope(headers, method="POST", path=PATH):
    return {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "path": path, "raw_path": path.encode("utf-8"),
        "query_string": b"", "root_path": "", "headers": headers,
        "client": ("127.0.0.1", 12345), "server": ("127.0.0.1", 8000),
        "scheme": "http",
    }


async def _receive(body):
    return {"type": "http.request", "body": body, "more_body": False}


def _response(messages):
    status = messages[0]["status"]
    body = b"".join(message.get("body", b"") for message in messages
                    if message.get("type") == "http.response.body")
    return status, body


class _TempDbCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="aivideo_shutdown_")
        self.addCleanup(self.temp.cleanup)
        self._old_db_path = db.DB_PATH
        self._old_base = main.BASE
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        main.BASE = self.temp.name
        self.addCleanup(setattr, db, "DB_PATH", self._old_db_path)
        self.addCleanup(setattr, main, "BASE", self._old_base)
        os.makedirs(os.path.dirname(db.DB_PATH), exist_ok=True)
        with open(main._app_token_path(), "w", encoding="utf-8") as file:
            file.write(TOKEN)
        main._TOKEN_FILE_CACHE.clear()
        self.addCleanup(main._TOKEN_FILE_CACHE.clear)
        db.init()
        main._reset_shutdown_state()
        self.addCleanup(main._reset_shutdown_state)

    def _call_app(self, body=None, token=TOKEN):
        raw = b"" if body is None else json.dumps(body).encode("utf-8")
        headers = [(b"host", b"127.0.0.1"),
                   (b"content-type", b"application/json")]
        if token:
            headers.append((b"x-app-token", token.encode("utf-8")))
        messages = []

        async def send(message):
            messages.append(message)

        asyncio.run(main.app(_scope(headers), lambda: _receive(raw), send))
        return messages


class ShutdownRouteTest(_TempDbCase):
    def test_route_is_registered(self):
        paths = {(route.path, tuple(sorted(route.methods or ())))
                 for route in main.app.routes}
        self.assertIn((PATH, ("POST",)), paths)

    def test_endpoint_requires_app_token(self):
        self.assertTrue(main._app_token_required("POST", PATH))

    def test_missing_token_is_rejected_before_endpoint(self):
        messages = self._call_app(token=None)
        self.assertEqual(_response(messages)[0], 403)
        self.assertFalse(main._shutdown_scheduled,
                         "鉴权失败时不得调度停机")

    def test_valid_token_reaches_endpoint(self):
        seen = threading.Event()

        def handler(reason):
            seen.set()

        main.set_shutdown_handler(handler)
        with mock.patch.object(main, "SHUTDOWN_DELAY_SECONDS", 0.01):
            messages = self._call_app()
            self.assertEqual(_response(messages)[0], 200)
            self.assertTrue(seen.wait(3), "handler 未被调用")


class ShutdownHandlerTest(_TempDbCase):
    def test_response_is_sent_before_handler_runs(self):
        seen = threading.Event()
        reasons = []

        def handler(reason):
            reasons.append(reason)
            seen.set()

        main.set_shutdown_handler(handler)
        messages = self._call_app({"reason": "from-test"})
        status, body = _response(messages)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body.decode("utf-8")), {"ok": True})
        self.assertFalse(seen.is_set(), "响应返回时 handler 不得已执行")
        self.assertTrue(seen.wait(3), "handler 未被调用")
        self.assertEqual(reasons, ["from-test"])

    def test_default_reason_is_api(self):
        reasons = []
        done = threading.Event()

        def handler(reason):
            reasons.append(reason)
            done.set()

        main.set_shutdown_handler(handler)
        with mock.patch.object(main, "SHUTDOWN_DELAY_SECONDS", 0.01):
            self.assertEqual(main.system_shutdown(None), {"ok": True})
            self.assertTrue(done.wait(3))
        self.assertEqual(reasons, ["api"])

    def test_blank_reason_falls_back_to_api(self):
        reasons = []
        done = threading.Event()

        def handler(reason):
            reasons.append(reason)
            done.set()

        main.set_shutdown_handler(handler)
        with mock.patch.object(main, "SHUTDOWN_DELAY_SECONDS", 0.01):
            main.system_shutdown(main.ShutdownReq(reason="   "))
            self.assertTrue(done.wait(3))
        self.assertEqual(reasons, ["api"])

    def test_handler_exception_does_not_affect_response(self):
        done = threading.Event()

        def handler(_reason):
            done.set()
            raise RuntimeError("handler boom")

        main.set_shutdown_handler(handler)
        with mock.patch.object(main, "SHUTDOWN_DELAY_SECONDS", 0.01), \
                mock.patch.object(main._shutdown_log, "exception") as logged:
            messages = self._call_app()
            self.assertEqual(_response(messages)[0], 200)
            self.assertTrue(done.wait(3))
            logged.assert_called_once()

    def test_repeated_calls_schedule_only_once(self):
        calls = []
        done = threading.Event()

        def handler(reason):
            calls.append(reason)
            done.set()

        main.set_shutdown_handler(handler)
        with mock.patch.object(main, "SHUTDOWN_DELAY_SECONDS", 0.05):
            self.assertEqual(main.system_shutdown(None), {"ok": True})
            self.assertEqual(main.system_shutdown(main.ShutdownReq(reason="again")),
                             {"ok": True})
            self.assertTrue(done.wait(3))
            self.assertEqual(calls, ["api"])

    def test_handler_registration_can_be_cleared(self):
        main.set_shutdown_handler(lambda _reason: None)
        main.set_shutdown_handler(None)
        exited = threading.Event()

        def fake_exit(_code):
            exited.set()

        with mock.patch.object(main, "SHUTDOWN_FALLBACK_DELAY_SECONDS", 0.01), \
                mock.patch.object(main.events, "mark_app_closing") as marked, \
                mock.patch.object(main.os, "_exit", side_effect=fake_exit) as exit_mock:
            main.system_shutdown(None)
            self.assertTrue(exited.wait(3))
        marked.assert_called_once_with("api")
        exit_mock.assert_called_once_with(0)

    def test_delay_leaves_time_for_the_response(self):
        self.assertGreaterEqual(main.SHUTDOWN_DELAY_SECONDS, 0.3)
        self.assertLessEqual(main.SHUTDOWN_DELAY_SECONDS, 1.0)


class ShutdownFallbackTest(_TempDbCase):
    def test_unregistered_handler_marks_closing_then_exits(self):
        order = []
        exited = threading.Event()

        def fake_exit(code):
            order.append(("exit", code))
            exited.set()

        with mock.patch.object(main, "SHUTDOWN_FALLBACK_DELAY_SECONDS", 0.01), \
                mock.patch.object(main.events, "mark_app_closing",
                                  side_effect=lambda reason:
                                  order.append(("mark", reason))), \
                mock.patch.object(main.os, "_exit", side_effect=fake_exit):
            self.assertEqual(main.system_shutdown(None), {"ok": True})
            self.assertTrue(exited.wait(3), "未注册 handler 时必须回退退出")

        self.assertEqual(order, [("mark", "api"), ("exit", 0)])


if __name__ == "__main__":
    unittest.main()
