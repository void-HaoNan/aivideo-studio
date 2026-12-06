# -*- coding: utf-8 -*-
"""统一账号会话、CLI 版本端点与 lifespan 启动检查的 HTTP 契约。

全部进程内 ASGI 调用：不启动服务、不联网、不调用真实 CLI，也不读写生产数据。
"""
import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import bili_tools
import cli_install
import cli_versions
import db
import douyin_official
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


async def _asgi_call(method="GET", path="/api/x", headers=None,
                     query_string=b""):
    messages = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    await main.app(_scope(method=method, path=path, headers=headers,
                          query_string=query_string), receive, send)
    status = next(m["status"] for m in messages
                  if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in messages
                    if m["type"] == "http.response.body")
    return status, body


class _ApiBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="accounts-api-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        self.old_base = main.BASE
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        main.BASE = self.temp.name
        self.addCleanup(self._restore)
        db.init()
        self.env = mock.patch.dict(os.environ,
                                   {main.APP_TOKEN_ENV: "test-token",
                                    "AIVIDEO_EXTERNAL_CLI_DIR":
                                        os.path.join(self.temp.name, "external-cli")})
        self.env.start()
        self.addCleanup(self.env.stop)
        bili_tools.reset_login_state()
        self.addCleanup(bili_tools.reset_login_state)
        self.token_headers = [
            (b"host", b"127.0.0.1:8000"),
            (b"x-app-token", b"test-token"),
        ]

    def _restore(self):
        db.DB_PATH = self.old_db_path
        main.BASE = self.old_base

    def _request(self, method, path, query_string=b"", authorized=True):
        headers = list(self.token_headers) if authorized else [
            (b"host", b"127.0.0.1:8000")]
        status, body = asyncio.run(_asgi_call(
            method=method, path=path, headers=headers,
            query_string=query_string))
        try:
            payload = json.loads(body.decode("utf-8"))
        except ValueError:
            payload = body.decode("utf-8", "replace")
        return status, payload

    def _get(self, path, query_string=b"", authorized=True):
        return self._request("GET", path, query_string=query_string,
                             authorized=authorized)

    def _post(self, path, query_string=b"", authorized=True):
        return self._request("POST", path, query_string=query_string,
                             authorized=authorized)


class CliUpdatesEndpointTests(_ApiBase):
    def test_requires_app_token(self):
        status, _ = self._get("/api/system/cli-updates", authorized=False)
        self.assertEqual(status, 403)

    def test_returns_cached_contract_payload(self):
        expected = cli_versions.build_payload(
            {"douyin": "1.0.12", "bili": "1.0.4"},
            {"douyin": "1.0.13", "bili": "1.0.4"}, now=1700000000)
        with mock.patch.object(cli_versions, "current",
                               return_value=expected) as called:
            status, payload = self._get("/api/system/cli-updates")
        self.assertEqual(status, 200)
        called.assert_called_once_with(main._data_dir())
        self.assertEqual(payload["checked_at"], "2023-11-14T22:13:20Z")
        for platform in ("douyin", "bili"):
            for key in ("installed", "version", "latest", "update_available",
                        "compatible", "install_url"):
                self.assertEqual(payload[platform][key],
                                 expected[platform][key], key)
            self.assertEqual(payload[platform]["supported_version"],
                             "1.0.12" if platform == "douyin" else "1.0.4")
            self.assertIsNone(payload[platform]["managed_version"])
            self.assertIsInstance(payload[platform]["install_in_progress"], bool)
            self.assertEqual(set(expected[platform]), {
                "installed", "version", "latest", "update_available",
                "compatible", "install_url"},
                "扩展字段不得回写缓存对象")

    def test_endpoint_reads_written_cache(self):
        cache = cli_versions.build_payload(
            {"douyin": "1.0.12", "bili": "1.0.4"},
            {"douyin": "1.0.13", "bili": "1.0.4"}, now=1700000000)
        cli_versions.write_cache(main._data_dir(), cache)
        status, payload = self._get("/api/system/cli-updates")
        self.assertEqual(status, 200)
        for platform in ("douyin", "bili"):
            for key in ("installed", "version", "latest", "update_available",
                        "compatible", "install_url"):
                self.assertEqual(payload[platform][key], cache[platform][key], key)
            self.assertEqual(payload[platform]["supported_version"],
                             "1.0.12" if platform == "douyin" else "1.0.4")
            self.assertIsNone(payload[platform]["managed_version"])
            self.assertIsInstance(payload[platform]["install_in_progress"], bool)
            self.assertEqual(set(cache[platform]), {
                "installed", "version", "latest", "update_available",
                "compatible", "install_url"},
                "缓存文件对象不得被扩展字段污染")


class LifespanVersionCheckTests(_ApiBase):
    def test_lifespan_schedules_and_cancels_background_check(self):
        handle = object()
        with mock.patch.object(main, "_startup") as startup, \
                mock.patch.object(main.worker, "shutdown") as shutdown, \
                mock.patch.object(main, "_prewarm_cli_status") as warmup, \
                mock.patch.object(cli_versions, "start_check",
                                  return_value=handle) as start, \
                mock.patch.object(cli_versions, "stop_check") as stop:
            async def run():
                async with main._lifespan(main.app):
                    pass
            asyncio.run(run())
        startup.assert_called_once_with()
        start.assert_called_once_with(main._data_dir())
        stop.assert_called_once_with(handle)
        shutdown.assert_called_once_with()
        warmup.assert_called_once_with(main._data_dir())


class LifespanWarmupTests(_ApiBase):
    def test_warmup_runs_each_platform_once_without_blocking_startup(self):
        release = threading.Event()
        started = threading.Event()
        both = threading.Event()
        lock = threading.Lock()
        seen = []

        def slow_status(data_dir=None, refresh=False):
            with lock:
                seen.append(data_dir)
                if len(seen) >= 2:
                    both.set()
            started.set()
            release.wait(3)
            return {}

        with mock.patch.object(main, "_startup"), \
                mock.patch.object(main.worker, "shutdown"), \
                mock.patch.object(cli_versions, "start_check",
                                  return_value=object()), \
                mock.patch.object(cli_versions, "stop_check"), \
                mock.patch.object(cli_install, "ensure_supported"), \
                mock.patch.object(douyin_official, "status",
                                  side_effect=slow_status) as douyin, \
                mock.patch.object(bili_tools, "status",
                                  side_effect=slow_status) as bili:
            began = time.monotonic()

            async def run():
                async with main._lifespan(main.app):
                    self.assertTrue(started.wait(5),
                                    "启动后应调度 CLI 状态预热")
                    self.assertTrue(both.wait(5),
                                    "抖音与 B 站应各预热一次")

            asyncio.run(run())
            elapsed = time.monotonic() - began
            self.assertLess(elapsed, 2.0, "预热不得阻塞启动")
            douyin.assert_called_once_with(data_dir=main._data_dir(), refresh=True)
            bili.assert_called_once_with(data_dir=main._data_dir())
            release.set()
        self.assertEqual(
            sorted(seen), sorted([main._data_dir(), main._data_dir()]))

    def test_warmup_swallows_status_errors(self):
        module = mock.Mock()
        module.status.side_effect = RuntimeError("boom")
        self.assertIsNone(main._warm_cli_status(module, "warm-root"))
        module.status.assert_called_once_with(data_dir="warm-root")


class StatusForwardingTests(_ApiBase):
    def test_douyin_status_forwards_data_dir(self):
        expected = {"installed": True, "logged_in": True,
                    "cli_version": "1.0.12", "account_id": "open-1",
                    "compatible": True, "update_available": False,
                    "hint": "官方通道可用"}
        with mock.patch.object(douyin_official, "status",
                               return_value=expected) as called:
            status, payload = self._get("/api/douyin/official/status")
        self.assertEqual(status, 200)
        self.assertEqual(payload, expected)
        called.assert_called_once_with(data_dir=main._data_dir())

    def test_bili_status_forwards_data_dir(self):
        expected = {"installed": True, "logged_in": True,
                    "cli_version": "1.0.4", "uid": "1", "account_id": "1",
                    "compatible": True, "update_available": False,
                    "hint": "B站通道可用"}
        with mock.patch.object(bili_tools, "status",
                               return_value=expected) as called:
            status, payload = self._get("/api/bili/status")
        self.assertEqual(status, 200)
        self.assertEqual(payload, expected)
        called.assert_called_once_with(data_dir=main._data_dir())

    def test_incompatible_status_is_still_200(self):
        expected = {"installed": True, "logged_in": True,
                    "cli_version": "2.0.0", "account_id": "open-1",
                    "compatible": False, "update_available": False,
                    "hint": "官方通道可用"}
        with mock.patch.object(douyin_official, "status",
                               return_value=expected):
            status, payload = self._get("/api/douyin/official/status")
        self.assertEqual(status, 200)
        self.assertFalse(payload["compatible"])


class LogoutEndpointTests(_ApiBase):
    def test_both_platforms_require_app_token(self):
        for path in ("/api/douyin/official/logout", "/api/bili/logout"):
            with self.subTest(path=path):
                status, _ = self._post(path, authorized=False)
                self.assertEqual(status, 403)

    def test_both_platforms_return_ok(self):
        with mock.patch.object(douyin_official, "logout",
                               return_value={"ok": True}) as dy, \
                mock.patch.object(bili_tools, "logout",
                                  return_value={"ok": True}) as bi:
            status, payload = self._post("/api/douyin/official/logout")
            self.assertEqual(status, 200)
            self.assertEqual(payload, {"ok": True})
            status, payload = self._post("/api/bili/logout")
            self.assertEqual(status, 200)
            self.assertEqual(payload, {"ok": True})
        dy.assert_called_once_with(data_dir=main._data_dir())
        bi.assert_called_once_with()


class BiliLoginEndpointTests(_ApiBase):
    def test_begin_requires_app_token(self):
        status, _ = self._post("/api/bili/login/begin", authorized=False)
        self.assertEqual(status, 403)

    def test_complete_requires_app_token(self):
        status, _ = self._get("/api/bili/login/complete", authorized=False)
        self.assertEqual(status, 403)

    def test_begin_and_complete_forward_payloads(self):
        pending = {"state": "pending", "qr_data_url": "data:image/png;base64,x",
                   "expires_at": "2026-12-05T12:00:00Z",
                   "retry_after_seconds": 2}
        complete = {"state": "pending", "detail": "等待扫码确认",
                    "retry_after_seconds": 2}
        with mock.patch.object(bili_tools, "login_begin",
                               return_value=pending) as begin, \
                mock.patch.object(bili_tools, "login_complete",
                                  return_value=complete) as end:
            status, payload = self._post("/api/bili/login/begin")
            self.assertEqual(status, 200)
            self.assertEqual(payload, pending)
            status, payload = self._get("/api/bili/login/complete")
            self.assertEqual(status, 200)
            self.assertEqual(payload, complete)
        begin.assert_called_once_with()
        end.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
