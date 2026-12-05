# -*- coding: utf-8 -*-
"""抖音官方 CLI 只读发现通道回归：包络解析、错误归一与 HTTP 端点契约。

全部离线：subprocess 与官方 CLI 都用假 runner 替代；HTTP 端点走进程内 ASGI
调用，不启动服务、不联网、不读写生产数据。
"""
import asyncio
import base64
import json
import os
import subprocess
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

import db
import douyin_official
import main


# ------------------------------------------------------------------ 实测包络
def _envelope(payload, ok=True, error=None):
    envelope = {"ok": ok, "data": payload, "meta": {"cli_version": "1.0.12"}}
    if error is not None:
        envelope["error"] = error
    return envelope


VIDEO_LIST_PAYLOAD = {
    "err_no": 0,
    "err_msg": "",
    "log_id": "20261205120000ABCDEF",
    "data": {
        "Cursor": 1700000000000,
        "HasMore": True,
        "ItemIds": [7300000000000000001, 7300000000000000002,
                    7300000000000000003],
        "AwemeList": [
            {"ItemInfo": {
                "BaseInfo": {
                    "Id": 7300000000000000001,
                    "Caption": "标题A",
                    "Desc": "描述A",
                    "ItemTitle": "作品标题A",
                    "CreateTime": 1690000000,
                    "GroupId": "g-1",
                    "OpenUserId": "u-1",
                },
                "ShareInfo": {
                    "Url": "https://www.iesdouyin.com/share/video/"
                           "7300000000000000001/"},
                "VideoInfo": {"Cover": "https://example.invalid/cover.jpg"},
                "StatisticsInfo": {},
                "StatusInfo": {},
                "MarkerInfo": {},
            }, "RelatedUserInfo": {}},
            {"ItemInfo": {
                "BaseInfo": {
                    "Id": 7300000000000000002,
                    "Caption": "标题B",
                    "Desc": "描述B",
                    "ItemTitle": "",
                    "CreateTime": 1690000100,
                },
                "ShareInfo": {},
            }, "RelatedUserInfo": {}},
            {"ItemInfo": {
                "BaseInfo": {
                    "Id": 7300000000000000003,
                    "Caption": "",
                    "Desc": "描述C",
                    "ItemTitle": "",
                    "CreateTime": 1690000200,
                },
            }, "RelatedUserInfo": {}},
            {"ItemInfo": {"BaseInfo": {
                "Caption": "无 ID 应被跳过",
                "CreateTime": 1690000300,
            }}, "RelatedUserInfo": {}},
        ],
    },
}

FAVORITES_PAYLOAD = {
    "err_no": 0,
    "err_msg": "",
    "log_id": "20261205120100FEDCBA",
    "data": {
        "Cursor": 1700000000000000000,
        "HasMore": False,
        "ItemIds": [7300000000000000001],
        "AwemeList": VIDEO_LIST_PAYLOAD["data"]["AwemeList"][:1],
    },
}

AUTH_OK_PAYLOAD = {
    "logged_in": True,
    "credential_status": "valid",
    "expires_at": "2027-01-01T00:00:00Z",
    "missing_scopes": [],
}

AUTH_REQUIRED_PAYLOAD = {
    "err_no": 2190008,
    "err_msg": "AUTH_REQUIRED: access token 已失效",
    "log_id": "20261205120200AUTH",
    "data": {},
}


def _proc(payload, returncode=0):
    return {
        "returncode": returncode,
        "stdout": json.dumps(payload, ensure_ascii=False),
        "stderr": "",
    }


PNG_BYTES = b"\x89PNG\r\n\x1a\nscan-me"
PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(
    PNG_BYTES).decode("ascii")


def _login_proc(status, **extra):
    data = {"status": status}
    data.update(extra)
    return _proc(_envelope(data))


def _login_runner(proc=None, error=None):
    calls = []

    def runner(argv, timeout=30):
        calls.append({"argv": list(argv), "timeout": timeout})
        if error is not None:
            raise error
        return proc

    return runner, calls


class FakeRunner:
    """可注入 runner：argv[1:] 决定返回哪份预置响应。"""

    def __init__(self, version=None, auth=None, business=None, error=None):
        self.version = version if version is not None else _proc(
            {"ok": True, "data": {"version": "1.0.12"}})
        self.auth = auth
        self.business = business
        self.error = error
        self.calls = []

    def __call__(self, argv, timeout=30):
        self.calls.append({"argv": list(argv), "timeout": timeout})
        if self.error is not None:
            raise self.error
        tail = list(argv[1:])
        if tail == ["--version"]:
            return self.version
        if tail == ["auth", "status"]:
            return self.auth
        if callable(self.business):
            return self.business(argv, timeout)
        return self.business


class CliPathTests(unittest.TestCase):
    def test_which_hit_wins(self):
        self.assertEqual(
            douyin_official.cli_path(which=lambda name: r"C:\bin\douyin-open-cli.exe"),
            r"C:\bin\douyin-open-cli.exe")

    def test_localappdata_default_install_location(self):
        with tempfile.TemporaryDirectory(prefix="douyin-cli-") as temp:
            expected = os.path.join(temp, "douyin-open-cli", "bin",
                                    "douyin-open-cli.exe")
            os.makedirs(os.path.dirname(expected))
            with open(expected, "wb") as file:
                file.write(b"stub")
            self.assertEqual(
                douyin_official.cli_path(env={"LOCALAPPDATA": temp},
                                         which=lambda name: None),
                expected)

    def test_missing_returns_empty(self):
        with tempfile.TemporaryDirectory(prefix="douyin-cli-") as temp:
            self.assertEqual(
                douyin_official.cli_path(env={"LOCALAPPDATA": temp},
                                         which=lambda name: None),
                "")


class RunCliTests(unittest.TestCase):
    def test_parses_json_envelope(self):
        runner = FakeRunner(business=_proc(_envelope(VIDEO_LIST_PAYLOAD)))
        payload = douyin_official.run_cli(
            ["video", "list", "--count", "2"], runner=runner, path="cli")
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["data"]["data"]["HasMore"], True)
        self.assertEqual(runner.calls[0]["argv"],
                         ["cli", "video", "list", "--count", "2"])

    def test_accepts_completed_process_runner(self):
        completed = subprocess.CompletedProcess(
            ["cli"], 0, json.dumps(_envelope(VIDEO_LIST_PAYLOAD)), "")
        payload = douyin_official.run_cli(
            ["video", "list"], runner=lambda argv, timeout: completed,
            path="cli")
        self.assertTrue(payload["ok"])

    def test_ok_false_is_normalized(self):
        runner = FakeRunner(business=_proc(_envelope(
            {"err_no": 2100005, "err_msg": "invalid param", "log_id": "x"},
            ok=False, error={"code": "PARAM_ERROR", "message": "invalid param"})))
        with self.assertRaises(douyin_official.CliCallError) as caught:
            douyin_official.run_cli(["user", "favorites"], runner=runner,
                                    path="cli")
        self.assertIn("invalid param", str(caught.exception))

    def test_auth_required_maps_to_dedicated_error(self):
        runner = FakeRunner(business=_proc(_envelope(
            AUTH_REQUIRED_PAYLOAD, ok=False,
            error={"code": "AUTH_REQUIRED", "message": "authorization required"})))
        with self.assertRaises(douyin_official.AuthRequiredError) as caught:
            douyin_official.run_cli(["video", "list"], runner=runner, path="cli")
        self.assertIn("auth login", str(caught.exception))

    def test_err_no_nonzero_is_error_even_when_ok_true(self):
        runner = FakeRunner(business=_proc(_envelope(
            {"err_no": 2190008, "err_msg": "AUTH_REQUIRED: expired"})))
        with self.assertRaises(douyin_official.AuthRequiredError):
            douyin_official.run_cli(["video", "list"], runner=runner, path="cli")

    def test_non_json_stdout_is_error(self):
        runner = FakeRunner(business={
            "returncode": 0, "stdout": "not-json\n", "stderr": ""})
        with self.assertRaises(douyin_official.CliCallError) as caught:
            douyin_official.run_cli(["video", "list"], runner=runner, path="cli")
        self.assertIn("JSON", str(caught.exception))

    def test_timeout_is_reported(self):
        error = subprocess.TimeoutExpired(["cli", "video", "list"], 30)
        runner = FakeRunner(error=error)
        with self.assertRaises(douyin_official.CliCallError) as caught:
            douyin_official.run_cli(["video", "list"], runner=runner, path="cli")
        self.assertIn("超时", str(caught.exception))

    def test_nonzero_exit_uses_stderr(self):
        runner = FakeRunner(business={
            "returncode": 2, "stdout": "", "stderr": "boom"})
        with self.assertRaises(douyin_official.CliCallError) as caught:
            douyin_official.run_cli(["video", "list"], runner=runner, path="cli")
        self.assertIn("boom", str(caught.exception))

    def test_error_text_redacts_credentials(self):
        runner = FakeRunner(business={
            "returncode": 2, "stdout": "",
            "stderr": "access_token=abc123secret boom"})
        with self.assertRaises(douyin_official.CliCallError) as caught:
            douyin_official.run_cli(["video", "list"], runner=runner, path="cli")
        self.assertIn("boom", str(caught.exception))
        self.assertNotIn("abc123secret", str(caught.exception))

    def test_vanished_executable_maps_to_not_installed(self):
        runner = FakeRunner(error=FileNotFoundError("missing"))
        with self.assertRaises(douyin_official.NotInstalledError):
            douyin_official.run_cli(["video", "list"], runner=runner, path="cli")

    def test_not_installed_raises(self):
        with self.assertRaises(douyin_official.NotInstalledError) as caught:
            douyin_official.run_cli(["video", "list"], path="")
        self.assertIn("安装", str(caught.exception))

    def test_default_runner_uses_subprocess_without_shell(self):
        completed = subprocess.CompletedProcess(["cli", "--version"], 0,
                                                '{"ok": true}', "")
        with mock.patch("subprocess.run", return_value=completed) as run:
            result = douyin_official.default_runner(["cli", "--version"],
                                                     timeout=5)
        self.assertEqual(result["returncode"], 0)
        self.assertEqual(result["stdout"], '{"ok": true}')
        self.assertEqual(run.call_args.args[0], ["cli", "--version"])
        self.assertEqual(run.call_args.kwargs["timeout"], 5)


class StatusTests(unittest.TestCase):
    def test_not_installed_reports_hint_without_raising(self):
        data = douyin_official.status(path="")
        self.assertFalse(data["installed"])
        self.assertFalse(data["logged_in"])
        self.assertIsNone(data["cli_version"])
        self.assertIn("douyin-open-cli", data["hint"])

    def test_logged_in_with_valid_credential(self):
        runner = FakeRunner(
            version={"returncode": 0, "stdout": "douyin-open-cli 1.0.12\n",
                     "stderr": ""},
            auth=_proc(_envelope(AUTH_OK_PAYLOAD)))
        data = douyin_official.status(runner=runner, path="cli")
        self.assertTrue(data["installed"])
        self.assertTrue(data["logged_in"])
        self.assertEqual(data["cli_version"], "1.0.12")
        self.assertIn("Edge", data["hint"])

    def test_logged_out_points_to_auth_login(self):
        runner = FakeRunner(auth=_proc(_envelope({
            "logged_in": False, "credential_status": "missing",
            "missing_scopes": []})))
        data = douyin_official.status(runner=runner, path="cli")
        self.assertTrue(data["installed"])
        self.assertFalse(data["logged_in"])
        self.assertIn("auth login", data["hint"])

    def test_missing_required_scope_is_treated_as_not_logged_in(self):
        runner = FakeRunner(auth=_proc(_envelope({
            "logged_in": True,
            "credential_status": "valid",
            "missing_scopes": ["user.video.list.info"]})))
        data = douyin_official.status(runner=runner, path="cli")
        self.assertFalse(data["logged_in"])
        self.assertIn("auth login", data["hint"])

    def test_unrelated_missing_scope_keeps_login(self):
        runner = FakeRunner(auth=_proc(_envelope({
            "logged_in": True,
            "credential_status": "valid",
            "missing_scopes": ["user_info"]})))
        data = douyin_official.status(runner=runner, path="cli")
        self.assertTrue(data["logged_in"])

    def test_auth_required_is_reported_as_not_logged_in(self):
        runner = FakeRunner(auth=_proc(_envelope(
            AUTH_REQUIRED_PAYLOAD, ok=False,
            error={"code": "AUTH_REQUIRED"})))
        data = douyin_official.status(runner=runner, path="cli")
        self.assertTrue(data["installed"])
        self.assertFalse(data["logged_in"])
        self.assertIn("auth login", data["hint"])

    def test_other_cli_failure_degrades_with_manual_path(self):
        runner = FakeRunner(auth=_proc(_envelope(
            {"err_no": 500, "err_msg": "server error"}, ok=False,
            error={"code": "SERVER_ERROR", "message": "server error"})))
        data = douyin_official.status(runner=runner, path="cli")
        self.assertTrue(data["installed"])
        self.assertFalse(data["logged_in"])
        self.assertIn("手动粘贴链接", data["hint"])


class ListWorksTests(unittest.TestCase):
    def _works(self, payload, source="own", count=3, now_ms=1700000000000):
        runner = FakeRunner(business=_proc(_envelope(payload)))
        result = douyin_official.list_works(source, count, runner=runner,
                                            path="cli", now_ms=now_ms)
        return result, runner

    def test_own_works_extraction_and_title_fallbacks(self):
        result, runner = self._works(VIDEO_LIST_PAYLOAD)
        items = result["items"]
        self.assertTrue(result["has_more"])
        self.assertEqual(result["next_max_time"], 1700000000000)
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0], {
            "item_id": "7300000000000000001",
            "title": "作品标题A",
            "url": "https://www.iesdouyin.com/share/video/"
                   "7300000000000000001/",
            "create_time": 1690000000,
        })
        self.assertEqual(items[1]["title"], "标题B")
        self.assertEqual(items[1]["url"],
                         "https://www.douyin.com/video/7300000000000000002")
        self.assertEqual(items[2]["title"], "描述C")
        self.assertEqual(items[2]["url"],
                         "https://www.douyin.com/video/7300000000000000003")
        self.assertEqual(runner.calls[0]["argv"],
                         ["cli", "video", "list", "--count", "3",
                          "--max-time", "1700000000000"])

    def test_favorites_uses_microsecond_max_time(self):
        result, runner = self._works(FAVORITES_PAYLOAD, source="favorites",
                                     count=1)
        self.assertFalse(result["has_more"])
        self.assertIsNone(result["next_max_time"])
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(runner.calls[0]["argv"],
                         ["cli", "user", "favorites", "--count", "1",
                          "--max-time", "1700000000000000"])

    def test_explicit_max_time_is_passed_through_in_native_unit(self):
        runner = FakeRunner(business=_proc(_envelope(VIDEO_LIST_PAYLOAD)))
        douyin_official.list_works("own", 5, runner=runner, path="cli",
                                   max_time=1700000000123)
        self.assertEqual(runner.calls[0]["argv"],
                         ["cli", "video", "list", "--count", "5",
                          "--max-time", "1700000000123"])

        runner = FakeRunner(business=_proc(_envelope(FAVORITES_PAYLOAD)))
        douyin_official.list_works("favorites", 5, runner=runner, path="cli",
                                   max_time=1700000000123456)
        self.assertEqual(runner.calls[0]["argv"],
                         ["cli", "user", "favorites", "--count", "5",
                          "--max-time", "1700000000123456"])

    def test_next_max_time_is_null_without_cursor(self):
        result, _ = self._works({
            "err_no": 0, "err_msg": "",
            "data": {"HasMore": True, "AwemeList": []}})
        self.assertTrue(result["has_more"])
        self.assertIsNone(result["next_max_time"])

    def test_ok_false_maps_to_cli_error(self):
        with self.assertRaises(douyin_official.CliCallError):
            self._works({"err_no": 2100005, "err_msg": "invalid param"})
        runner = FakeRunner(business=_proc(_envelope(
            {"err_no": 2100005, "err_msg": "invalid param"}, ok=False,
            error={"code": "PARAM_ERROR", "message": "invalid param"})))
        with self.assertRaises(douyin_official.CliCallError):
            douyin_official.list_works("own", 5, runner=runner, path="cli")

    def test_auth_required_on_business_call(self):
        payload = dict(AUTH_REQUIRED_PAYLOAD)
        runner = FakeRunner(business=_proc(_envelope(
            payload, ok=False, error={"code": "AUTH_REQUIRED"})))
        with self.assertRaises(douyin_official.AuthRequiredError):
            douyin_official.list_works("favorites", 5, runner=runner, path="cli")

    def test_missing_inner_data_is_empty_result(self):
        result, _ = self._works({"err_no": 0, "err_msg": ""})
        self.assertEqual(result, {"items": [], "has_more": False,
                                  "next_max_time": None})

    def test_invalid_arguments(self):
        with self.assertRaises(ValueError):
            douyin_official.list_works("likes", 5, path="cli")
        with self.assertRaises(ValueError):
            douyin_official.list_works("own", 0, path="cli")
        with self.assertRaises(ValueError):
            douyin_official.list_works("own", 31, path="cli")
        for value in ("abc", -1, 1.5):
            with self.subTest(max_time=value):
                with self.assertRaises(ValueError):
                    douyin_official.list_works("own", 5, path="cli",
                                               max_time=value)

    def test_not_installed_before_running(self):
        with self.assertRaises(douyin_official.NotInstalledError):
            douyin_official.list_works("own", 5, path="")


class LoginBeginTests(unittest.TestCase):
    def test_reuses_existing_login(self):
        runner, calls = _login_runner(_login_proc("success", logged_in=True))
        result = douyin_official.login_begin(runner=runner, path="cli")
        self.assertEqual(result, {"state": "logged_in"})
        self.assertEqual(calls[0]["argv"],
                         ["cli", "auth", "login", "--begin"])

    def test_pending_returns_data_url_and_metadata(self):
        with tempfile.TemporaryDirectory(prefix="douyin-qr-") as temp:
            qr_path = os.path.join(temp, "qr.png")
            with open(qr_path, "wb") as file:
                file.write(PNG_BYTES)
            runner, calls = _login_runner(_login_proc(
                "pending", qr_image_path=qr_path,
                expires_at="2026-12-05T12:00:00Z",
                retry_after_seconds=3))
            result = douyin_official.login_begin(runner=runner, path="cli")
        self.assertEqual(result["state"], "pending")
        self.assertEqual(result["qr_data_url"], PNG_DATA_URL)
        self.assertEqual(result["qr_image_path"], qr_path)
        self.assertEqual(result["expires_at"], "2026-12-05T12:00:00Z")
        self.assertEqual(result["retry_after_seconds"], 3)
        self.assertNotIn("base64", json.dumps(calls, ensure_ascii=False))
        self.assertEqual(calls[0]["argv"],
                         ["cli", "auth", "login", "--begin"])

    def test_retry_after_seconds_has_safe_default_and_floor(self):
        with tempfile.TemporaryDirectory(prefix="douyin-qr-") as temp:
            qr_path = os.path.join(temp, "qr.png")
            with open(qr_path, "wb") as file:
                file.write(PNG_BYTES)
            runner, _ = _login_runner(_login_proc(
                "pending", qr_image_path=qr_path))
            result = douyin_official.login_begin(runner=runner, path="cli")
            self.assertEqual(result["retry_after_seconds"], 2)
            runner, _ = _login_runner(_login_proc(
                "pending", qr_image_path=qr_path, retry_after_seconds=1))
            result = douyin_official.login_begin(runner=runner, path="cli")
            self.assertEqual(result["retry_after_seconds"], 2)

    def test_missing_qr_file_is_cli_error(self):
        runner, _ = _login_runner(_login_proc(
            "pending", qr_image_path=os.path.join("missing", "qr.png")))
        with self.assertRaises(douyin_official.CliCallError) as caught:
            douyin_official.login_begin(runner=runner, path="cli")
        self.assertIn("二维码", str(caught.exception))

    def test_missing_qr_path_is_cli_error(self):
        runner, _ = _login_runner(_login_proc("pending"))
        with self.assertRaises(douyin_official.CliCallError):
            douyin_official.login_begin(runner=runner, path="cli")

    def test_cli_failure_is_cli_error(self):
        runner, _ = _login_runner(_proc(_envelope(
            {"err_no": 500, "err_msg": "server error"}, ok=False,
            error={"code": "SERVER_ERROR", "message": "server error"})))
        with self.assertRaises(douyin_official.CliCallError):
            douyin_official.login_begin(runner=runner, path="cli")

    def test_unexpected_status_is_cli_error(self):
        runner, _ = _login_runner(_login_proc("expired"))
        with self.assertRaises(douyin_official.CliCallError) as caught:
            douyin_official.login_begin(runner=runner, path="cli")
        self.assertIn("expired", str(caught.exception))

    def test_not_installed(self):
        with self.assertRaises(douyin_official.NotInstalledError):
            douyin_official.login_begin(path="")


class LoginCompleteTests(unittest.TestCase):
    def _complete(self, status, **extra):
        runner, calls = _login_runner(_login_proc(status, **extra))
        result = douyin_official.login_complete(runner=runner, path="cli")
        return result, calls

    def test_logged_in(self):
        result, calls = self._complete("success", logged_in=True)
        self.assertEqual(result["state"], "logged_in")
        self.assertEqual(calls[0]["argv"],
                         ["cli", "auth", "login", "--complete"])

    def test_pending_passes_retry_after_seconds(self):
        result, _ = self._complete("pending", retry_after_seconds=4)
        self.assertEqual(result["state"], "pending")
        self.assertEqual(result["retry_after_seconds"], 4)
        self.assertIn("扫码", result["detail"])

    def test_expired(self):
        result, _ = self._complete("expired")
        self.assertEqual(result["state"], "expired")
        self.assertIn("过期", result["detail"])

    def test_error_state_carries_detail(self):
        result, _ = self._complete("error", message="device code revoked")
        self.assertEqual(result["state"], "error")
        self.assertIn("device code revoked", result["detail"])

    def test_business_failure_is_raised_for_endpoint_mapping(self):
        runner, _ = _login_runner(_proc(_envelope(
            {"err_no": 500, "err_msg": "server error"}, ok=False,
            error={"code": "SERVER_ERROR", "message": "server error"})))
        with self.assertRaises(douyin_official.CliCallError) as caught:
            douyin_official.login_complete(runner=runner, path="cli")
        self.assertIn("server error", str(caught.exception))

    def test_not_installed_is_raised(self):
        with self.assertRaises(douyin_official.NotInstalledError):
            douyin_official.login_complete(path="")


# ------------------------------------------------------------------ HTTP 端点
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
        self.temp = tempfile.TemporaryDirectory(prefix="douyin-official-api-")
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


class OfficialStatusEndpointTests(_ApiBase):
    def test_requires_app_token(self):
        status, _ = self._get("/api/douyin/official/status",
                              authorized=False)
        self.assertEqual(status, 403)

    def test_returns_contract_payload(self):
        expected = {"installed": True, "logged_in": True,
                    "cli_version": "1.0.12", "hint": "官方通道可用"}
        with mock.patch.object(douyin_official, "status",
                               return_value=expected) as called:
            status, payload = self._get("/api/douyin/official/status")
        self.assertEqual(status, 200)
        self.assertEqual(payload, expected)
        called.assert_called_once_with()


class OfficialWorksEndpointTests(_ApiBase):
    def test_requires_app_token(self):
        status, _ = self._get("/api/douyin/official/works", authorized=False)
        self.assertEqual(status, 403)

    def test_returns_items_and_passes_arguments(self):
        expected = {"items": [{"item_id": "1", "title": "标题",
                               "url": "https://www.douyin.com/video/1",
                               "create_time": 1690000000}],
                    "has_more": False}
        with mock.patch.object(douyin_official, "list_works",
                               return_value=expected) as called:
            status, payload = self._get("/api/douyin/official/works",
                                        b"source=favorites&count=5")
        self.assertEqual(status, 200)
        self.assertEqual(payload, expected)
        called.assert_called_once_with("favorites", 5, max_time=None)

    def test_defaults_to_own_and_ten(self):
        with mock.patch.object(douyin_official, "list_works",
                               return_value={"items": [],
                                             "has_more": False}) as called:
            status, _ = self._get("/api/douyin/official/works")
        self.assertEqual(status, 200)
        called.assert_called_once_with("own", 10, max_time=None)

    def test_passes_max_time_and_returns_next_cursor(self):
        expected = {"items": [], "has_more": True,
                    "next_max_time": 1700000000123}
        with mock.patch.object(douyin_official, "list_works",
                               return_value=expected) as called:
            status, payload = self._get(
                "/api/douyin/official/works",
                b"source=own&count=10&max_time=1700000000123")
        self.assertEqual(status, 200)
        self.assertEqual(payload, expected)
        called.assert_called_once_with("own", 10,
                                       max_time=1700000000123)

    def test_invalid_max_time_is_400_without_cli_call(self):
        for value in (b"abc", b"-1", b"1.5", b""):
            with self.subTest(max_time=value):
                with mock.patch.object(douyin_official, "list_works") as called:
                    status, payload = self._get(
                        "/api/douyin/official/works",
                        b"max_time=" + value)
                self.assertEqual(status, 400)
                self.assertIn("max_time", payload["detail"])
                called.assert_not_called()

    def test_invalid_source_is_400_without_cli_call(self):
        with mock.patch.object(douyin_official, "list_works") as called:
            status, payload = self._get("/api/douyin/official/works",
                                        b"source=likes")
        self.assertEqual(status, 400)
        self.assertIn("source", payload["detail"])
        called.assert_not_called()

    def test_invalid_count_is_400_without_cli_call(self):
        for value in (b"0", b"31", b"abc", b"-1"):
            with self.subTest(count=value):
                with mock.patch.object(douyin_official, "list_works") as called:
                    status, payload = self._get("/api/douyin/official/works",
                                                b"count=" + value)
                self.assertEqual(status, 400)
                self.assertIn("count", payload["detail"])
                called.assert_not_called()

    def test_not_installed_is_503_with_install_hint(self):
        hint = "未检测到 douyin-open-cli，请先安装"
        with mock.patch.object(
                douyin_official, "list_works",
                side_effect=douyin_official.NotInstalledError(hint)):
            status, payload = self._get("/api/douyin/official/works")
        self.assertEqual(status, 503)
        self.assertIn("安装", payload["detail"])

    def test_auth_required_is_503_with_login_hint(self):
        with mock.patch.object(
                douyin_official, "list_works",
                side_effect=douyin_official.AuthRequiredError(
                    "请运行 douyin-open-cli auth login")):
            status, payload = self._get("/api/douyin/official/works")
        self.assertEqual(status, 503)
        self.assertIn("auth login", payload["detail"])

    def test_cli_failure_is_502(self):
        with mock.patch.object(
                douyin_official, "list_works",
                side_effect=douyin_official.CliCallError("官方 CLI 执行失败")):
            status, payload = self._get("/api/douyin/official/works")
        self.assertEqual(status, 502)
        self.assertIn("官方 CLI", payload["detail"])


class OfficialLoginEndpointTests(_ApiBase):
    def test_begin_requires_app_token(self):
        status, _ = self._post("/api/douyin/official/login/begin",
                               authorized=False)
        self.assertEqual(status, 403)

    def test_complete_requires_app_token(self):
        status, _ = self._get("/api/douyin/official/login/complete",
                              authorized=False)
        self.assertEqual(status, 403)

    def test_begin_returns_pending_payload(self):
        expected = {"state": "pending",
                    "qr_data_url": PNG_DATA_URL,
                    "qr_image_path": "C:\\qr\\code.png",
                    "expires_at": "2026-12-05T12:00:00Z",
                    "retry_after_seconds": 3}
        with mock.patch.object(douyin_official, "login_begin",
                               return_value=expected) as called:
            status, payload = self._post(
                "/api/douyin/official/login/begin")
        self.assertEqual(status, 200)
        self.assertEqual(payload, expected)
        called.assert_called_once_with()

    def test_begin_returns_logged_in(self):
        with mock.patch.object(douyin_official, "login_begin",
                               return_value={"state": "logged_in"}):
            status, payload = self._post(
                "/api/douyin/official/login/begin")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"state": "logged_in"})

    def test_begin_not_installed_is_503(self):
        with mock.patch.object(
                douyin_official, "login_begin",
                side_effect=douyin_official.NotInstalledError("请先安装")):
            status, payload = self._post(
                "/api/douyin/official/login/begin")
        self.assertEqual(status, 503)
        self.assertIn("安装", payload["detail"])

    def test_begin_cli_failure_is_502(self):
        with mock.patch.object(
                douyin_official, "login_begin",
                side_effect=douyin_official.CliCallError("二维码文件读取失败")):
            status, payload = self._post(
                "/api/douyin/official/login/begin")
        self.assertEqual(status, 502)
        self.assertIn("二维码", payload["detail"])

    def test_complete_passthrough_all_states(self):
        cases = (
            ({"state": "logged_in", "detail": "登录成功"}, 200),
            ({"state": "pending", "detail": "等待扫码",
              "retry_after_seconds": 3}, 200),
            ({"state": "expired", "detail": "二维码已过期"}, 200),
            ({"state": "error", "detail": "CLI 返回异常"}, 200),
        )
        for expected, code in cases:
            with self.subTest(state=expected["state"]):
                with mock.patch.object(douyin_official, "login_complete",
                                       return_value=expected):
                    status, payload = self._get(
                        "/api/douyin/official/login/complete")
                self.assertEqual(status, code)
                self.assertEqual(payload, expected)

    def test_complete_not_installed_is_503(self):
        with mock.patch.object(
                douyin_official, "login_complete",
                side_effect=douyin_official.NotInstalledError("请先安装")):
            status, _ = self._get("/api/douyin/official/login/complete")
        self.assertEqual(status, 503)

    def test_complete_cli_failure_is_502(self):
        with mock.patch.object(
                douyin_official, "login_complete",
                side_effect=douyin_official.CliCallError("执行失败")):
            status, payload = self._get("/api/douyin/official/login/complete")
        self.assertEqual(status, 502)
        self.assertIn("执行失败", payload["detail"])

    def test_complete_calls_are_serialized(self):
        state = {"active": 0, "max_active": 0, "calls": 0}
        guard = threading.Lock()

        def slow_complete():
            with guard:
                state["active"] += 1
                state["calls"] += 1
                state["max_active"] = max(state["max_active"],
                                          state["active"])
            time.sleep(0.08)
            with guard:
                state["active"] -= 1
            return {"state": "pending", "detail": "等待扫码",
                    "retry_after_seconds": 2}

        async def scenario():
            return await asyncio.gather(
                _asgi_call(method="GET",
                           path="/api/douyin/official/login/complete",
                           headers=self.token_headers),
                _asgi_call(method="GET",
                           path="/api/douyin/official/login/complete",
                           headers=self.token_headers))

        with mock.patch.object(douyin_official, "login_complete",
                               side_effect=slow_complete):
            results = asyncio.run(scenario())
        self.assertEqual([status for status, _ in results], [200, 200])
        self.assertEqual(state["calls"], 2)
        self.assertEqual(state["max_active"], 1)


if __name__ == "__main__":
    unittest.main()
