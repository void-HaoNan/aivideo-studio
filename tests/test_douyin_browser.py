# -*- coding: utf-8 -*-
"""抖音下载浏览器登录态与端点回归。

下载浏览器（``browser_profile``）与官方 ``douyin-open-cli`` 是两套独立会话：
这里只检查浏览器配置里是否存在 ``sessionid`` / ``sessionid_ss`` Cookie，只读
Cookie 的 host/name，不读取值；查询前把数据库复制到临时目录，避免与正在运行
的 Edge 争锁。Cookie 库锁库/缺失/损坏时走 DOM 备用检测（测试注入探测桩，绝不
启动真实浏览器）；登录窗口置顶只验证调用顺序与失败降级，ctypes 枚举被 mock。
所有用例离线：SQLite 夹具自建 Cookie 文件，启动器全部 mock，HTTP 端点走进程内
ASGI 调用。
"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time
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
        # 单测一律离线：默认 DOM 检测桩返回“无法判定”，需要覆写的用例显式注入。
        self.probe = mock.patch.object(
            douyin_browser, "_dom_login_probe", return_value=None)
        self.probe.start()
        self.addCleanup(self.probe.stop)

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
        self.assertEqual(state["via"], "dom",
                         "Cookie 库读不到时必须走 DOM 备用检测")
        self.assertEqual(state["reason"], "dom_unavailable")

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
        self.assertEqual(state["via"], "dom",
                         "Cookie 库损坏时必须尝试 DOM 备用检测")
        self.assertEqual(state["reason"], "dom_unavailable")

    def test_original_cookie_file_is_left_untouched(self):
        path = self._network_cookie_path()
        _write_cookies(path, [(".douyin.com", "sessionid", "value-a")])
        before = os.path.getsize(path)
        douyin_browser.browser_session_state(self.data_dir)
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(os.path.getsize(path), before)

    def test_sqlite_verdict_skips_dom_probe_and_reports_via(self):
        _write_cookies(self._network_cookie_path(), [
            (".douyin.com", "sessionid", "value-a"),
        ])
        probe = mock.patch.object(
            douyin_browser, "_dom_login_probe",
            side_effect=AssertionError("sqlite 可读时不得启动浏览器探测"))
        with probe as called:
            state = douyin_browser.browser_session_state(self.data_dir)
        called.assert_not_called()
        self.assertEqual(state["via"], "sqlite")
        self.assertEqual(state["reason"], "cookie_found")

    def test_readable_cookie_file_without_login_cookie_is_definitive(self):
        _write_cookies(self._network_cookie_path(), [
            (".douyin.com", "ttwid", "value-b"),
        ])
        with mock.patch.object(
                douyin_browser, "_dom_login_probe",
                side_effect=AssertionError("无需回退")):
            state = douyin_browser.browser_session_state(self.data_dir)
        self.assertFalse(state["logged_in"])
        self.assertEqual(state["via"], "sqlite")
        self.assertEqual(state["reason"], "cookie_absent")

    def test_missing_profile_is_definitive_without_probe(self):
        with mock.patch.object(
                douyin_browser, "_dom_login_probe",
                side_effect=AssertionError("无 profile 时没有可探测的会话")):
            state = douyin_browser.browser_session_state(self.data_dir)
        self.assertEqual(state["via"], "sqlite")
        self.assertEqual(state["reason"], "profile_missing")
        self.assertIn("未创建配置", state["hint"])

    def test_logged_in_hint_mentions_saved_login_state(self):
        _write_cookies(self._network_cookie_path(), [
            (".douyin.com", "sessionid", "value-a"),
        ])
        state = douyin_browser.browser_session_state(self.data_dir)
        self.assertIn("已保存登录状态到本机浏览器配置，后续下载自动生效",
                      state["hint"])
        self.assertIn("已保存登录状态到本机浏览器配置，后续下载自动生效",
                      douyin_browser.READY_HINT)


class DomFallbackTests(unittest.TestCase):
    """sqlite 读不到（锁库/文件不存在/损坏）时用 playwright 页面检测兜底。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="douyin-dom-fallback-")
        self.addCleanup(self.temp.cleanup)
        self.data_dir = self.temp.name
        self.profile = os.path.join(self.data_dir, "browser_profile")
        self.cookie_path = os.path.join(
            self.profile, "Default", "Network", "Cookies")

    def _state(self, probe, timeout=15.0):
        return douyin_browser.browser_session_state(
            self.data_dir, dom_probe=probe, probe_timeout=timeout)

    def test_locked_database_falls_back_to_dom_login(self):
        os.makedirs(os.path.dirname(self.cookie_path))
        with mock.patch.object(
                douyin_browser, "_count_login_cookies",
                side_effect=sqlite3.OperationalError("database is locked")):
            state = self._state(lambda *a, **k: True)
        self.assertTrue(state["logged_in"])
        self.assertEqual(state["via"], "dom")
        self.assertEqual(state["reason"], "dom_logged_in")
        self.assertIn("已保存登录状态到本机浏览器配置，后续下载自动生效",
                      state["hint"])

    def test_missing_cookie_file_falls_back_to_dom(self):
        os.makedirs(self.profile)
        probe = mock.Mock(return_value=True)
        state = self._state(probe)
        probe.assert_called_once()
        self.assertTrue(state["logged_in"])
        self.assertEqual(state["via"], "dom")

    def test_dom_probe_not_logged_in_reports_reason(self):
        os.makedirs(self.profile)
        state = self._state(lambda *a, **k: False)
        self.assertFalse(state["logged_in"])
        self.assertEqual(state["via"], "dom")
        self.assertEqual(state["reason"], "dom_logged_out")
        self.assertIn("登录浏览器", state["hint"])

    def test_dom_probe_exception_does_not_block(self):
        os.makedirs(self.profile)

        def probe(*_args, **_kwargs):
            raise OSError("browser launch failed")

        state = self._state(probe)
        self.assertFalse(state["logged_in"])
        self.assertEqual(state["via"], "dom")
        self.assertEqual(state["reason"], "dom_unavailable")

    def test_dom_probe_timeout_is_bounded_and_reports_timeout(self):
        os.makedirs(self.profile)

        def slow_probe(*_args, **_kwargs):
            time.sleep(0.6)
            return True

        started = time.monotonic()
        state = self._state(slow_probe, timeout=0.1)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 0.5, "DOM 检测超时必须按时返回，不阻塞状态接口")
        self.assertFalse(state["logged_in"])
        self.assertEqual(state["via"], "dom")
        self.assertEqual(state["reason"], "dom_timeout")

    def test_timeout_is_capped_at_fifteen_seconds(self):
        self.assertLessEqual(douyin_browser.DOM_PROBE_TIMEOUT, 15.0)

    def test_probe_dict_result_is_honoured(self):
        os.makedirs(self.profile)
        state = self._state(lambda *a, **k: {
            "logged_in": True, "reason": "dom_avatar_visible"})
        self.assertTrue(state["logged_in"])
        self.assertEqual(state["via"], "dom")
        self.assertEqual(state["reason"], "dom_avatar_visible")

    def test_dom_classifier_uses_login_indicators(self):
        classify = douyin_browser.classify_login_dom
        self.assertTrue(classify("发布作品 私信", False))
        self.assertTrue(classify("随便什么", True))
        self.assertFalse(classify("扫码登录 打开抖音", False))
        self.assertFalse(classify("登录", False))
        self.assertIsNone(classify("", False))


class BrowserLoginTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="douyin-browser-open-")
        self.addCleanup(self.temp.cleanup)
        self.data_dir = self.temp.name
        self.edge = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
        # 单测绝不枚举真实窗口：默认置顶桩直接返回成功。
        self.pin = mock.patch.object(
            douyin_browser, "pin_login_window_topmost",
            return_value={"pinned": True, "hwnd": 1, "reason": "topmost_set"})
        self.pin_mock = self.pin.start()
        self.addCleanup(self.pin.stop)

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

    def test_open_pins_login_window_after_spawn(self):
        order = []

        def spawner(argv):
            order.append("spawn")

        def pin():
            order.append("pin")
            return {"pinned": True, "hwnd": 7, "reason": "topmost_set"}

        with mock.patch.object(
                douyin_browser, "pin_login_window_topmost", side_effect=pin):
            self._open(spawner)
        self.assertEqual(order, ["spawn", "pin"],
                         "登录窗口必须在启动浏览器之后置顶")

    def test_pin_failure_does_not_block_login(self):
        with mock.patch.object(
                douyin_browser, "pin_login_window_topmost",
                side_effect=RuntimeError("SetWindowPos failed")):
            result = self._open(lambda argv: None)
        self.assertTrue(result["opened"], "置顶失败不能阻断登录流程")


class LoginWindowTopmostTests(unittest.TestCase):
    """Win32 置顶：标题匹配登录窗口，失败只记录不抛错，非 Windows 静默跳过。"""

    def _pin(self, finder, setter):
        return douyin_browser.pin_login_window_topmost(
            attempts=3, interval=0, finder=finder, setter=setter)

    def test_non_windows_returns_silently_without_enumeration(self):
        finder = mock.Mock(return_value=0)
        with mock.patch.object(douyin_browser, "PLATFORM_WINDOWS", False):
            result = douyin_browser.pin_login_window_topmost(
                attempts=2, interval=0, finder=finder, setter=mock.Mock())
        finder.assert_not_called()
        self.assertFalse(result["pinned"])
        self.assertEqual(result["reason"], "not_windows")

    def test_matching_window_is_raised_topmost(self):
        setter = mock.Mock(return_value=True)
        result = self._pin(mock.Mock(return_value=4242), setter)
        setter.assert_called_once_with(4242)
        self.assertTrue(result["pinned"])
        self.assertEqual(result["hwnd"], 4242)

    def test_retries_until_window_appears(self):
        finder = mock.Mock(side_effect=[0, 0, 777])
        setter = mock.Mock(return_value=True)
        result = self._pin(finder, setter)
        self.assertEqual(finder.call_count, 3)
        setter.assert_called_once_with(777)
        self.assertTrue(result["pinned"])

    def test_gives_up_without_crashing_when_window_missing(self):
        setter = mock.Mock(return_value=True)
        result = self._pin(mock.Mock(return_value=0), setter)
        setter.assert_not_called()
        self.assertFalse(result["pinned"])
        self.assertEqual(result["reason"], "window_not_found")

    def test_set_window_pos_failure_is_reported_not_raised(self):
        result = self._pin(mock.Mock(return_value=99),
                           mock.Mock(return_value=False))
        self.assertFalse(result["pinned"])

    def test_window_title_match_accepts_douyin_and_bili_titles(self):
        self.assertIn("抖音", douyin_browser.LOGIN_WINDOW_TITLES)
        self.assertIn("B站登录", douyin_browser.LOGIN_WINDOW_TITLES)
        helper = douyin_browser._title_matches_login_window
        self.assertTrue(helper("抖音 - Microsoft Edge"))
        self.assertTrue(helper("B站登录 - Microsoft Edge"))
        self.assertFalse(helper("Microsoft Edge 新标签页"))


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
