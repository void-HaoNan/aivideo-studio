# -*- coding: utf-8 -*-
"""抖音下载浏览器登录态与端点回归。

下载浏览器（``browser_profile``）与官方 ``douyin-open-cli`` 是两套独立会话：
这里只检查浏览器配置里是否存在 ``sessionid`` / ``sessionid_ss`` Cookie，只读
Cookie 的 host/name，不读取值；查询前把数据库复制到临时目录，避免与正在运行
的 Edge 争锁。所有用例离线：SQLite 夹具自建 Cookie 文件，启动器全部 mock，
HTTP 端点走进程内 ASGI 调用。
"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import db
import douyin_browser
import main


def _write_cookies(path, rows, columns=("host_key", "name", "value")):
    """创建最小 Chromium Cookie 表；rows 为 (host, name, value) 或 (host, name)。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            "CREATE TABLE cookies (%s)" % ", ".join(columns))
        placeholders = ", ".join("?" for _ in columns)
        connection.executemany(
            "INSERT INTO cookies VALUES (%s)" % placeholders, rows)
        connection.commit()
    finally:
        connection.close()


class BrowserSessionStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="douyin-browser-")
        self.addCleanup(self.temp.cleanup)
        self.data_dir = self.temp.name
        self.profile = os.path.join(self.data_dir, "browser_profile")

    def _network_cookie_path(self):
        return os.path.join(self.profile, "Default", "Network", "Cookies")

    def test_missing_profile_reports_not_logged_in(self):
        state = douyin_browser.browser_session_state(self.data_dir)
        self.assertFalse(state["profile_exists"])
        self.assertFalse(state["logged_in"])
        self.assertEqual(state["cookie_count"], 0)
        self.assertIn("登录浏览器", state["hint"])
        self.assertIn("独立", state["hint"])

    def test_profile_without_cookie_file_reports_not_logged_in(self):
        os.makedirs(self.profile)
        state = douyin_browser.browser_session_state(self.data_dir)
        self.assertTrue(state["profile_exists"])
        self.assertFalse(state["logged_in"])
        self.assertEqual(state["cookie_count"], 0)
        self.assertIn("未登录", state["hint"])

    def test_network_cookie_with_sessionid_is_logged_in(self):
        _write_cookies(self._network_cookie_path(), [
            (".douyin.com", "sessionid", "value-a"),
            (".douyin.com", "ttwid", "value-b"),
        ])
        state = douyin_browser.browser_session_state(self.data_dir)
        self.assertTrue(state["logged_in"])
        self.assertEqual(state["cookie_count"], 1)

    def test_both_login_cookies_are_counted_once(self):
        _write_cookies(self._network_cookie_path(), [
            (".douyin.com", "sessionid", "value-a"),
            (".douyin.com", "sessionid_ss", "value-b"),
        ])
        state = douyin_browser.browser_session_state(self.data_dir)
        self.assertTrue(state["logged_in"])
        self.assertEqual(state["cookie_count"], 2)
        self.assertIn("已登录", state["hint"])

    def test_sessionid_ss_alone_is_logged_in(self):
        _write_cookies(self._network_cookie_path(), [
            ("www.douyin.com", "sessionid_ss", "value-a"),
        ])
        self.assertTrue(
            douyin_browser.browser_session_state(self.data_dir)["logged_in"])

    def test_other_sites_cookie_does_not_count_as_douyin_login(self):
        _write_cookies(self._network_cookie_path(), [
            (".example.com", "sessionid", "value-a"),
        ])
        state = douyin_browser.browser_session_state(self.data_dir)
        self.assertFalse(state["logged_in"])
        self.assertEqual(state["cookie_count"], 0)

    def test_default_cookies_is_used_when_network_file_missing(self):
        _write_cookies(os.path.join(self.profile, "Default", "Cookies"), [
            (".douyin.com", "sessionid", "value-a"),
        ])
        state = douyin_browser.browser_session_state(self.data_dir)
        self.assertTrue(state["logged_in"])
        self.assertEqual(state["cookie_count"], 1)

    def test_network_cookie_file_takes_precedence_over_default(self):
        _write_cookies(os.path.join(self.profile, "Default", "Cookies"), [
            (".douyin.com", "sessionid", "root-value"),
        ])
        _write_cookies(self._network_cookie_path(), [
            (".douyin.com", "ttwid", "network-value"),
        ])
        state = douyin_browser.browser_session_state(self.data_dir)
        self.assertFalse(
            state["logged_in"],
            "Network/Cookies 存在时应以它为准，不能回退到旧的 Default/Cookies")

    def test_only_host_and_name_are_read(self):
        # 表里没有 value 列：如果实现读取 value，这里会直接失败。
        _write_cookies(
            self._network_cookie_path(),
            [(".douyin.com", "sessionid"), (".douyin.com", "sessionid_ss")],
            columns=("host_key", "name"))
        state = douyin_browser.browser_session_state(self.data_dir)
        self.assertTrue(state["logged_in"])
        self.assertEqual(state["cookie_count"], 2)

    def test_cookie_value_never_leaks_into_response(self):
        _write_cookies(self._network_cookie_path(), [
            (".douyin.com", "sessionid", "SUPER-SECRET-COOKIE-VALUE"),
        ])
        state = douyin_browser.browser_session_state(self.data_dir)
        self.assertNotIn("SUPER-SECRET-COOKIE-VALUE",
                         json.dumps(state, ensure_ascii=False))

    def test_corrupt_cookie_file_degrades_to_not_logged_in(self):
        os.makedirs(os.path.dirname(self._network_cookie_path()))
        with open(self._network_cookie_path(), "wb") as file:
            file.write(b"not a sqlite database")
        state = douyin_browser.browser_session_state(self.data_dir)
        self.assertTrue(state["profile_exists"])
        self.assertFalse(state["logged_in"])
        self.assertEqual(state["cookie_count"], 0)

    def test_original_cookie_file_is_left_untouched(self):
        path = self._network_cookie_path()
        _write_cookies(path, [(".douyin.com", "sessionid", "value-a")])
        before = os.path.getsize(path)
        douyin_browser.browser_session_state(self.data_dir)
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(os.path.getsize(path), before)


class BrowserLoginTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="douyin-browser-open-")
        self.addCleanup(self.temp.cleanup)
        self.data_dir = self.temp.name
        self.edge = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

    def _open(self, spawner):
        with mock.patch.object(douyin_browser.env_check, "_find_edge",
                               return_value=self.edge):
            return douyin_browser.open_browser_login(
                self.data_dir, spawner=spawner)

    def test_open_uses_persistent_profile_and_douyin_home(self):
        calls = []

        def spawner(argv):
            calls.append(list(argv))

        result = self._open(spawner)
        profile = os.path.join(self.data_dir, "browser_profile")
        self.assertEqual(result, {"opened": True, "profile": profile})
        self.assertTrue(os.path.isdir(profile))
        self.assertEqual(len(calls), 1)
        argv = calls[0]
        self.assertEqual(argv[0], self.edge)
        self.assertIn("--user-data-dir=" + profile, argv)
        self.assertEqual(argv[-1], "https://www.douyin.com/")

    def test_open_is_non_blocking(self):
        calls = []

        def spawner(argv):
            calls.append(list(argv))

        self._open(spawner)
        self.assertEqual(len(calls), 1)
        # 注入的 spawner 立即返回；没有 wait/poll 拦截证明调用方不等待浏览器退出。

    def test_default_spawner_does_not_wait_for_browser_exit(self):
        with mock.patch.object(douyin_browser.subprocess, "Popen") as popen:
            popen.return_value = mock.Mock()
            with mock.patch.object(douyin_browser.env_check, "_find_edge",
                                   return_value=self.edge):
                result = douyin_browser.open_browser_login(self.data_dir)
        self.assertTrue(result["opened"])
        popen.assert_called_once()
        popen.return_value.wait.assert_not_called()

    def test_missing_edge_raises_without_spawning(self):
        calls = []
        with mock.patch.object(douyin_browser.env_check, "_find_edge",
                               return_value=""):
            with self.assertRaises(douyin_browser.EdgeNotFoundError) as caught:
                douyin_browser.open_browser_login(
                    self.data_dir, spawner=lambda argv: calls.append(argv))
        self.assertIn("Edge", str(caught.exception))
        self.assertEqual(calls, [])

    def test_spawn_failure_raises_browser_open_error(self):
        with self.assertRaises(douyin_browser.BrowserOpenError) as caught:
            self._open(lambda argv: (_ for _ in ()).throw(
                OSError("cannot start")))
        self.assertIn("cannot start", str(caught.exception))

    def test_already_logged_in_can_still_open_to_switch_account(self):
        _write_cookies(
            os.path.join(self.data_dir, "browser_profile", "Default",
                         "Network", "Cookies"),
            [(".douyin.com", "sessionid", "value-a")])
        calls = []
        result = self._open(lambda argv: calls.append(argv))
        self.assertTrue(result["opened"])
        self.assertEqual(len(calls), 1)


# ------------------------------------------------------------------ HTTP 端点
def _scope(method="GET", path="/api/x", headers=None):
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": b"",
        "root_path": "",
        "headers": headers or [],
        "server": ("127.0.0.1", 8000),
        "client": ("127.0.0.1", 12345),
    }


async def _asgi_call(method="GET", path="/api/x", headers=None):
    messages = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    await main.app(_scope(method=method, path=path, headers=headers),
                   receive, send)
    status = next(m["status"] for m in messages
                  if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in messages
                    if m["type"] == "http.response.body")
    return status, body


class _ApiBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="douyin-browser-api-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        self.old_base = main.BASE
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        main.BASE = self.temp.name
        self.addCleanup(self._restore)
        db.init()
        self.env = mock.patch.dict(os.environ,
                                   {main.APP_TOKEN_ENV: "test-token"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.token_headers = [
            (b"host", b"127.0.0.1:8000"),
            (b"x-app-token", b"test-token"),
        ]

    def _restore(self):
        db.DB_PATH = self.old_db_path
        main.BASE = self.old_base

    def _request(self, method, path, authorized=True):
        headers = list(self.token_headers) if authorized else [
            (b"host", b"127.0.0.1:8000")]
        status, body = asyncio.run(_asgi_call(
            method=method, path=path, headers=headers))
        try:
            payload = json.loads(body.decode("utf-8"))
        except ValueError:
            payload = body.decode("utf-8", "replace")
        return status, payload

    def _get(self, path, authorized=True):
        return self._request("GET", path, authorized=authorized)

    def _post(self, path, authorized=True):
        return self._request("POST", path, authorized=authorized)


class BrowserEndpointTests(_ApiBase):
    def test_status_requires_app_token(self):
        status, _ = self._get("/api/douyin/browser/status",
                              authorized=False)
        self.assertEqual(status, 403)

    def test_status_returns_browser_session_contract(self):
        expected = {"profile_exists": True, "logged_in": False,
                    "cookie_count": 0, "hint": "请登录下载浏览器"}
        with mock.patch.object(douyin_browser, "browser_session_state",
                               return_value=expected) as called:
            status, payload = self._get("/api/douyin/browser/status")
        self.assertEqual(status, 200)
        self.assertEqual(payload, expected)
        called.assert_called_once_with(main._data_dir())

    def test_login_requires_app_token(self):
        status, _ = self._post("/api/douyin/browser/login",
                               authorized=False)
        self.assertEqual(status, 403)

    def test_login_opens_browser_and_returns_profile(self):
        expected = {"opened": True,
                    "profile": os.path.join(main._data_dir(),
                                            "browser_profile")}
        with mock.patch.object(douyin_browser, "open_browser_login",
                               return_value=expected) as called:
            status, payload = self._post("/api/douyin/browser/login")
        self.assertEqual(status, 200)
        self.assertEqual(payload, expected)
        called.assert_called_once_with(main._data_dir())

    def test_login_without_edge_is_503(self):
        with mock.patch.object(
                douyin_browser, "open_browser_login",
                side_effect=douyin_browser.EdgeNotFoundError(
                    "未检测到 Microsoft Edge")):
            status, payload = self._post("/api/douyin/browser/login")
        self.assertEqual(status, 503)
        self.assertIn("Edge", payload["detail"])

    def test_login_spawn_failure_is_502(self):
        with mock.patch.object(
                douyin_browser, "open_browser_login",
                side_effect=douyin_browser.BrowserOpenError("无法启动浏览器")):
            status, payload = self._post("/api/douyin/browser/login")
        self.assertEqual(status, 502)
        self.assertIn("无法启动", payload["detail"])


if __name__ == "__main__":
    unittest.main()
