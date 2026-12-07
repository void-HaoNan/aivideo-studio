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
import cli_versions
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

# 真实收藏夹包络：user favorites 的列表字段是 ``Items``（不是 video list 的
# ``AwemeList``）；条目里的 ``RelatedUserInfo.BaseInfo.Nickname`` 是作者昵称，
# 收藏夹里的昵称不能当成当前登录账号。
FAVORITES_ITEMS_PAYLOAD = {
    "err_no": 0,
    "err_msg": "",
    "log_id": "20261205120100ITEMS1",
    "data": {
        "Cursor": 1700000000000000000,
        "HasMore": True,
        "ItemIds": [7400000000000000001],
        "Items": [
            {
                "ItemInfo": {
                    "BaseInfo": {
                        "Id": 7400000000000000001,
                        "ItemTitle": "收藏作品A",
                        "CreateTime": 1690000400,
                    },
                    "ShareInfo": {
                        "Url": "https://www.douyin.com/video/"
                               "7400000000000000001",
                    },
                },
                "RelatedUserInfo": {
                    "BaseInfo": {"Nickname": "收藏作者甲"},
                },
            },
        ],
        "AwemeList": VIDEO_LIST_PAYLOAD["data"]["AwemeList"][:1],
    },
}

# 图文作品：收藏夹 Items 里部分条目带非空 ``Images``，没有视频媒体；标题优先
# Caption/Desc，链接优先 ShareInfo.Url。``Images`` 为空列表仍按视频处理。
IMAGES_ITEMS_PAYLOAD = {
    "err_no": 0,
    "err_msg": "",
    "data": {
        "Cursor": 1700000000000000000,
        "HasMore": False,
        "Items": [
            {
                "ItemInfo": {
                    "BaseInfo": {
                        "Id": 7500000000000000001,
                        "Caption": "图文标题A",
                        "Desc": "图文描述A",
                        "CreateTime": 1690000500,
                    },
                    "Images": [
                        {"Url": "https://example.invalid/1.jpg"},
                        {"Url": "https://example.invalid/2.jpg"},
                    ],
                    "ShareInfo": {
                        "Url": "https://www.douyin.com/note/"
                               "7500000000000000001",
                    },
                },
            },
            {
                "ItemInfo": {
                    "BaseInfo": {
                        "Id": 7500000000000000002,
                        "Caption": "视频标题B",
                        "CreateTime": 1690000600,
                    },
                    "Images": [],
                    "ShareInfo": {
                        "Url": "https://www.douyin.com/video/"
                               "7500000000000000002",
                    },
                },
            },
            {
                "ItemInfo": {
                    "BaseInfo": {
                        "Id": 7500000000000000003,
                        "ItemTitle": "不应优先的标题",
                        "Caption": "",
                        "Desc": "图文描述C",
                        "CreateTime": 1690000700,
                    },
                    "Images": [{"Url": "https://example.invalid/3.jpg"}],
                    "ShareInfo": {},
                },
            },
        ],
    },
}

# 自有作品包络：首个非空 RelatedUserInfo.BaseInfo.Nickname 即本人昵称。
NICKNAME_VIDEO_LIST_PAYLOAD = {
    "err_no": 0,
    "err_msg": "",
    "data": {
        "Cursor": 1700000000000,
        "HasMore": False,
        "AwemeList": [
            {"ItemInfo": {"BaseInfo": {"Id": 7300000000000000001,
                                       "ItemTitle": "我的作品",
                                       "CreateTime": 1690000000}},
             "RelatedUserInfo": {"BaseInfo": {"Nickname": "创作者甲"}}},
            {"ItemInfo": {"BaseInfo": {"Id": 7300000000000000002,
                                       "ItemTitle": "第二条",
                                       "CreateTime": 1690000100}},
             "RelatedUserInfo": {"BaseInfo": {"Nickname": "另一个昵称"}}},
        ],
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

    def __init__(self, version=None, auth=None, business=None, error=None,
                 logout=None):
        self.version = version if version is not None else _proc(
            {"ok": True, "data": {"version": "1.0.12"}})
        self.auth = auth
        self.business = business
        self.error = error
        self.logout = logout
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
        if tail[:2] == ["auth", "logout"]:
            return self.logout
        if callable(self.business):
            return self.business(argv, timeout)
        return self.business


class CliPathTests(unittest.TestCase):
    def test_which_hit_wins(self):
        with tempfile.TemporaryDirectory(prefix="douyin-cli-") as temp:
            self.assertEqual(
                douyin_official.cli_path(
                    env={"LOCALAPPDATA": temp},
                    which=lambda name: r"C:\bin\douyin-open-cli.exe"),
                r"C:\bin\douyin-open-cli.exe")

    def test_managed_copy_wins_over_path_and_default_location(self):
        with tempfile.TemporaryDirectory(prefix="douyin-cli-") as temp:
            managed = os.path.join(temp, "AIVideoStudio", "external-cli",
                                   "douyin-open-cli", "douyin-open-cli.exe")
            os.makedirs(os.path.dirname(managed))
            with open(managed, "wb") as file:
                file.write(b"stub")
            self.assertEqual(
                douyin_official.cli_path(
                    env={"LOCALAPPDATA": temp},
                    which=lambda name: r"C:\bin\douyin-open-cli.exe"),
                managed)

    def test_env_override_wins_over_managed_copy(self):
        with tempfile.TemporaryDirectory(prefix="douyin-cli-") as temp:
            managed = os.path.join(temp, "AIVideoStudio", "external-cli",
                                   "douyin-open-cli", "douyin-open-cli.exe")
            os.makedirs(os.path.dirname(managed))
            with open(managed, "wb") as file:
                file.write(b"stub")
            self.assertEqual(
                douyin_official.cli_path(
                    env={"LOCALAPPDATA": temp,
                         "AIVIDEO_DOUYIN_CLI": r"C:\tools\douyin-open-cli.exe"},
                    which=lambda name: r"C:\bin\douyin-open-cli.exe"),
                r"C:\tools\douyin-open-cli.exe")

    def test_managed_copy_missing_falls_back_to_path(self):
        with tempfile.TemporaryDirectory(prefix="douyin-cli-") as temp:
            self.assertEqual(
                douyin_official.cli_path(
                    env={"LOCALAPPDATA": temp},
                    which=lambda name: r"C:\bin\douyin-open-cli.exe"),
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

    def test_status_exposes_account_id_and_version_fields(self):
        runner = FakeRunner(
            version={"returncode": 0, "stdout": "douyin-open-cli 1.0.12\n",
                     "stderr": ""},
            auth=_proc(_envelope({
                "logged_in": True,
                "credential_status": "valid",
                "open_id": "open-123",
                "missing_scopes": [],
            })))
        data = douyin_official.status(runner=runner, path="cli-status")
        self.assertEqual(data["account_id"], "open-123")
        self.assertEqual(data["display_account"],
                         "已授权账号（OpenID open-123）")
        self.assertEqual(data["cli_version"], "1.0.12")
        self.assertTrue(data["compatible"])
        self.assertFalse(data["update_available"])

    def test_status_display_account_masks_long_open_id(self):
        runner = FakeRunner(auth=_proc(_envelope({
            "logged_in": True,
            "credential_status": "valid",
            "open_id": "_000fyjVabcdefghij8EK",
            "missing_scopes": [],
        })))
        data = douyin_official.status(runner=runner, path="cli-mask")
        self.assertEqual(data["account_id"], "_000fyjVabcdefghij8EK")
        self.assertEqual(data["display_account"],
                         "已授权账号（OpenID _000fyjV…j8EK）")

    def test_status_display_account_is_none_when_logged_out(self):
        runner = FakeRunner(auth=_proc(_envelope({"logged_in": False})))
        data = douyin_official.status(runner=runner, path="cli-logged-out")
        self.assertIsNone(data["account_id"])
        self.assertIsNone(data["display_account"])

    def test_status_reads_managed_copy_after_one_click_install(self):
        with tempfile.TemporaryDirectory(prefix="douyin-managed-") as temp:
            managed = os.path.join(temp, "AIVideoStudio", "external-cli",
                                   "douyin-open-cli", "douyin-open-cli.exe")
            os.makedirs(os.path.dirname(managed))
            with open(managed, "wb") as file:
                file.write(b"stub")
            runner = FakeRunner(
                version={"returncode": 0,
                         "stdout": "douyin-open-cli 1.0.12\n", "stderr": ""},
                auth=_proc(_envelope(AUTH_OK_PAYLOAD)))
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": temp}):
                data = douyin_official.status(runner=runner)
        self.assertTrue(data["installed"])
        self.assertEqual(data["cli_version"], "1.0.12")
        self.assertEqual(runner.calls[0]["argv"][0], managed)

    def test_status_reads_update_available_from_cache(self):
        temp = tempfile.TemporaryDirectory(prefix="douyin-version-cache-")
        self.addCleanup(temp.cleanup)
        cli_versions.write_cache(temp.name, cli_versions.build_payload(
            {"douyin": "1.0.12", "bili": "1.0.4"},
            {"douyin": "1.0.13", "bili": "1.0.4"}, now=1700000000))
        runner = FakeRunner(auth=_proc(_envelope(AUTH_OK_PAYLOAD)))
        data = douyin_official.status(runner=runner, path="cli",
                                      data_dir=temp.name)
        self.assertTrue(data["update_available"])

    def test_major_version_out_of_range_degrades_but_status_stays_ok(self):
        runner = FakeRunner(
            version={"returncode": 0, "stdout": "douyin-open-cli 2.0.0\n",
                     "stderr": ""},
            auth=_proc(_envelope(AUTH_OK_PAYLOAD)))
        data = douyin_official.status(runner=runner, path="cli-v2")
        self.assertEqual(data["cli_version"], "2.0.0")
        self.assertFalse(data["compatible"])
        self.assertIn("Edge", data["hint"])

        business = FakeRunner(
            version={"returncode": 0, "stdout": "douyin-open-cli 2.0.0\n",
                     "stderr": ""},
            business=_proc(_envelope(VIDEO_LIST_PAYLOAD)))
        with self.assertRaises(douyin_official.IncompatibleCliError) as caught:
            douyin_official.list_works("own", 3, runner=business,
                                       path="cli-v2")
        message = str(caught.exception)
        self.assertIn("大版本不兼容", message)
        self.assertIn("手动粘贴链接导入不受影响", message)

    def test_incompatible_blocks_login_begin(self):
        runner = FakeRunner(
            version={"returncode": 0, "stdout": "douyin-open-cli 2.0.0\n",
                     "stderr": ""},
            auth=_proc(_envelope(AUTH_OK_PAYLOAD)))
        douyin_official.status(runner=runner, path="cli-v3")
        with self.assertRaises(douyin_official.IncompatibleCliError):
            douyin_official.login_begin(runner=runner, path="cli-v3")

    def test_known_incompatible_is_rechecked_with_current_runner(self):
        old = FakeRunner(
            version={"returncode": 0, "stdout": "douyin-open-cli 2.0.0\n",
                     "stderr": ""},
            auth=_proc(_envelope(AUTH_OK_PAYLOAD)))
        douyin_official.status(runner=old, path="cli-recheck")
        current = FakeRunner(business=_proc(_envelope(VIDEO_LIST_PAYLOAD)))
        result = douyin_official.list_works("own", 3, runner=current,
                                            path="cli-recheck",
                                            now_ms=1700000000000)
        self.assertEqual(result["items"][0]["item_id"],
                         "7300000000000000001")
        self.assertEqual(current.calls[0]["argv"],
                         ["cli-recheck", "--version"])


class LogoutTests(unittest.TestCase):
    def test_logout_calls_auth_logout_and_returns_ok(self):
        runner = FakeRunner(logout=_proc(_envelope({"logged_out": True})))
        self.assertEqual(
            douyin_official.logout(runner=runner, path="cli"), {"ok": True})
        self.assertEqual(runner.calls[0]["argv"],
                         ["cli", "auth", "logout"])

    def test_logout_when_already_logged_out_still_ok(self):
        runner = FakeRunner(logout=_proc(_envelope(
            AUTH_REQUIRED_PAYLOAD, ok=False,
            error={"code": "AUTH_REQUIRED"})))
        self.assertEqual(
            douyin_official.logout(runner=runner, path="cli"), {"ok": True})

    def test_logout_not_installed_raises(self):
        with self.assertRaises(douyin_official.NotInstalledError):
            douyin_official.logout(path="")

    def test_logout_cli_failure_is_reported(self):
        runner = FakeRunner(logout=_proc(_envelope(
            {"err_no": 500, "err_msg": "server error"}, ok=False,
            error={"code": "SERVER_ERROR", "message": "server error"})))
        with self.assertRaises(douyin_official.CliCallError):
            douyin_official.logout(runner=runner, path="cli")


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
            "kind": "video",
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

    def test_favorites_items_envelope_is_recognized(self):
        result, runner = self._works(FAVORITES_ITEMS_PAYLOAD,
                                     source="favorites", count=5)
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["item_id"],
                         "7400000000000000001")
        self.assertEqual(result["items"][0]["title"], "收藏作品A")
        self.assertEqual(result["items"][0]["url"],
                         "https://www.douyin.com/video/7400000000000000001")
        self.assertTrue(result["has_more"])
        self.assertEqual(result["next_max_time"], 1700000000000000000)
        self.assertEqual(runner.calls[0]["argv"],
                         ["cli", "user", "favorites", "--count", "5",
                          "--max-time", "1700000000000000"])

    def test_images_items_are_kept_with_kind_and_caption_title(self):
        result, _ = self._works(IMAGES_ITEMS_PAYLOAD, source="favorites",
                                count=5)
        items = result["items"]
        self.assertEqual(len(items), 3, "带 Images 的图文作品不得被丢弃")
        self.assertEqual(items[0]["kind"], "images")
        self.assertEqual(items[0]["title"], "图文标题A")
        self.assertEqual(items[0]["url"],
                         "https://www.douyin.com/note/7500000000000000001",
                         "图文作品必须使用 ShareInfo.Url")
        self.assertEqual(items[0]["create_time"], 1690000500)
        self.assertEqual(items[1]["kind"], "video", "Images 为空仍按视频处理")
        self.assertEqual(items[1]["title"], "视频标题B")
        self.assertEqual(items[2]["kind"], "images")
        self.assertEqual(items[2]["title"], "图文描述C",
                         "图文标题必须优先 Caption/Desc，而不是 ItemTitle")
        self.assertEqual(items[2]["url"],
                         "https://www.douyin.com/note/7500000000000000003",
                         "缺少 ShareInfo.Url 时图文回退到 note 链接")

    def test_items_takes_precedence_over_awemelist(self):
        payload = dict(FAVORITES_ITEMS_PAYLOAD)
        payload["data"] = dict(FAVORITES_ITEMS_PAYLOAD["data"])
        payload["data"]["AwemeList"] = [
            {"ItemInfo": {"BaseInfo": {"Id": 7300000000000000001}}}]
        result, _ = self._works(payload, source="favorites", count=5)
        self.assertEqual([item["item_id"] for item in result["items"]],
                         ["7400000000000000001"])

    def test_own_works_nickname_is_extracted(self):
        sdk = douyin_official
        sdk.forget_nickname("cli")
        self.addCleanup(sdk.forget_nickname, "cli")
        result, _ = self._works(NICKNAME_VIDEO_LIST_PAYLOAD)
        self.assertEqual(result.get("account_nickname"), "创作者甲")
        self.assertEqual(sdk.known_nickname("cli"), "创作者甲")

    def test_favorites_nickname_is_not_taken_as_own_account(self):
        sdk = douyin_official
        sdk.forget_nickname("cli-fav-nick")
        runner = FakeRunner(business=_proc(_envelope(FAVORITES_ITEMS_PAYLOAD)))
        result = douyin_official.list_works("favorites", 5, runner=runner,
                                            path="cli-fav-nick",
                                            now_ms=1700000000000)
        self.assertNotIn("account_nickname", result)
        self.assertIsNone(sdk.known_nickname("cli-fav-nick"))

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


class DisplayAccountTests(unittest.TestCase):
    def test_nickname_takes_precedence(self):
        self.assertEqual(
            douyin_official.display_account("open-1", "创作者甲"),
            "已授权账号（昵称：创作者甲）")

    def test_fallback_keeps_masked_open_id(self):
        self.assertEqual(
            douyin_official.display_account("open-1"),
            "已授权账号（OpenID open-1）")
        self.assertEqual(douyin_official.display_account(""), None)


class StatusNicknameTests(unittest.TestCase):
    def setUp(self):
        douyin_official.reset_status_cache()
        self.addCleanup(douyin_official.reset_status_cache)
        self.addCleanup(douyin_official.forget_nickname, "cli-nick-status")

    def test_status_uses_remembered_nickname(self):
        douyin_official.remember_nickname("创作者甲", "cli-nick-status")
        runner = FakeRunner(auth=_proc(_envelope({
            "logged_in": True, "open_id": "open-1", "missing_scopes": []})))
        data = douyin_official.status(runner=runner, path="cli-nick-status")
        self.assertEqual(data["account_id"], "open-1")
        self.assertEqual(data["nickname"], "创作者甲")
        self.assertEqual(data["display_account"],
                         "已授权账号（昵称：创作者甲）")

    def test_status_reads_nickname_from_auth_payload(self):
        runner = FakeRunner(auth=_proc(_envelope({
            "logged_in": True, "open_id": "open-2",
            "nickname": "账号昵称", "missing_scopes": []})))
        data = douyin_official.status(runner=runner, path="cli-nick-auth")
        self.assertEqual(data["nickname"], "账号昵称")
        self.assertEqual(data["display_account"],
                         "已授权账号（昵称：账号昵称）")


class ProbeCliTests(unittest.TestCase):
    def setUp(self):
        douyin_official.reset_probe_cache()
        self.addCleanup(douyin_official.reset_probe_cache)

    def test_ready_version_is_cached_per_process(self):
        runner = FakeRunner()
        with mock.patch.object(douyin_official, "default_runner", runner):
            first = douyin_official.probe_cli("cli-probe")
            second = douyin_official.probe_cli("cli-probe")
        self.assertEqual(first, {"state": "ready", "version": "1.0.12"})
        self.assertEqual(second, first)
        self.assertEqual([call["argv"] for call in runner.calls],
                         [["cli-probe", "--version"]])

    def test_timeout_is_degraded_not_missing(self):
        error = subprocess.TimeoutExpired(["cli-timeout"], 5)
        with mock.patch.object(douyin_official, "default_runner",
                               side_effect=error):
            result = douyin_official.probe_cli("cli-timeout")
        self.assertEqual(result["state"], "degraded")
        self.assertIsNone(result["version"])

    def test_locked_file_is_degraded(self):
        with mock.patch.object(douyin_official, "default_runner",
                               side_effect=OSError("file in use")):
            result = douyin_official.probe_cli("cli-locked")
        self.assertEqual(result["state"], "degraded")

    def test_missing_executable(self):
        with mock.patch.object(douyin_official, "default_runner",
                               side_effect=FileNotFoundError("missing")):
            result = douyin_official.probe_cli("cli-missing")
        self.assertEqual(result, {"state": "missing", "version": None})

    def test_nonzero_version_flag_still_ready(self):
        runner = FakeRunner(version={"returncode": 1, "stdout": "",
                                     "stderr": "unknown flag"})
        result = douyin_official.probe_cli("cli-nonzero", runner=runner)
        self.assertEqual(result, {"state": "ready", "version": None})

    def test_injected_runner_bypasses_cache(self):
        runner = FakeRunner()
        douyin_official.probe_cli("cli-injected", runner=runner)
        douyin_official.probe_cli("cli-injected", runner=runner)
        self.assertEqual(len(runner.calls), 2,
                         "注入 runner 时必须每次真实探测，避免测试间串味")


class StatusCheckingTests(unittest.TestCase):
    def setUp(self):
        douyin_official.reset_probe_cache()
        douyin_official.reset_status_cache()
        self.addCleanup(douyin_official.reset_probe_cache)
        self.addCleanup(douyin_official.reset_status_cache)
        self.temp = tempfile.TemporaryDirectory(prefix="douyin-checking-")
        self.addCleanup(self.temp.cleanup)

    def test_probe_transient_failure_is_degraded_not_stuck(self):
        error = subprocess.TimeoutExpired(["cli-transient"], 5)
        with mock.patch.object(douyin_official, "default_runner",
                               side_effect=error) as runner:
            data = douyin_official.status(path="cli-transient",
                                          data_dir=self.temp.name)
        self.assertTrue(data["installed"])
        self.assertFalse(data["checking"],
                         "探测超时只视为版本未知，不得卡在“正在检查 CLI”")
        self.assertFalse(data["logged_in"])
        self.assertNotEqual(data["hint"], douyin_official.CHECKING_HINT)
        self.assertEqual(runner.call_count, 2,
                         "探测降级后仍应继续读取真实 auth status")

    def test_managed_replacement_is_checking_not_missing(self):
        with mock.patch.object(douyin_official.cli_install,
                               "install_in_progress", return_value=True):
            data = douyin_official.status(path="", data_dir=self.temp.name)
        self.assertFalse(data["installed"])
        self.assertTrue(data["checking"])
        self.assertIn("正在", data["hint"])
        self.assertNotEqual(data["hint"], douyin_official.INSTALL_HINT)

    def test_install_progress_state_fallback(self):
        with mock.patch.object(douyin_official.cli_install,
                               "install_in_progress", return_value=False), \
                mock.patch.object(douyin_official.cli_install, "progress",
                                  return_value={"state": "installing"}):
            data = douyin_official.status(path="", data_dir=self.temp.name)
        self.assertTrue(data["checking"])

    def test_idle_missing_still_reports_not_installed(self):
        with mock.patch.object(douyin_official.cli_install,
                               "install_in_progress", return_value=False), \
                mock.patch.object(douyin_official.cli_install, "progress",
                                  return_value={"state": "idle"}):
            data = douyin_official.status(path="", data_dir=self.temp.name)
        self.assertFalse(data["installed"])
        self.assertFalse(data["checking"])
        self.assertEqual(data["hint"], douyin_official.INSTALL_HINT)


class StatusCacheTests(unittest.TestCase):
    def setUp(self):
        douyin_official.reset_status_cache()
        douyin_official.reset_probe_cache()
        self.addCleanup(douyin_official.reset_status_cache)
        self.addCleanup(douyin_official.reset_probe_cache)
        self.temp = tempfile.TemporaryDirectory(prefix="douyin-status-cache-")
        self.addCleanup(self.temp.cleanup)

    def _status(self, path):
        return douyin_official.status(path=path, data_dir=self.temp.name)

    def test_second_call_is_served_from_cache(self):
        runner = FakeRunner(auth=_proc(_envelope(AUTH_OK_PAYLOAD)))
        with mock.patch.object(douyin_official, "default_runner", runner):
            first = self._status("cli-status-cache")
            second = self._status("cli-status-cache")
        self.assertFalse(first["from_cache"])
        self.assertTrue(second["from_cache"])
        self.assertEqual(second["logged_in"], True)
        self.assertEqual(sorted(call["argv"] for call in runner.calls),
                         [["cli-status-cache", "--version"],
                          ["cli-status-cache", "auth", "status"]],
                         "两次调用并行执行，先后顺序不固定")

    def test_persistent_status_returns_before_slow_refresh_finishes(self):
        first_runner = FakeRunner(auth=_proc(_envelope(AUTH_OK_PAYLOAD)))
        with mock.patch.object(douyin_official, "default_runner", first_runner):
            self._status("cli-persistent")
        douyin_official.reset_status_cache()
        douyin_official.reset_probe_cache()

        calls = []
        release = threading.Event()

        def slow_runner(argv, timeout):
            calls.append(argv)
            release.wait(1.0)
            if argv[1] == "--version":
                return {"returncode": 0, "stdout": "douyin-open-cli 1.0.12\n",
                        "stderr": ""}
            return _proc(_envelope(AUTH_OK_PAYLOAD))

        with mock.patch.object(douyin_official, "default_runner", slow_runner):
            started = time.monotonic()
            cached = self._status("cli-persistent")
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.5)
            self.assertTrue(cached["logged_in"])
            self.assertTrue(cached["refreshing"])
            self.assertTrue(cached["from_cache"])
            release.set()
            deadline = time.monotonic() + 3
            while len(calls) < 2 and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertEqual(sorted(call[1:] for call in calls),
                         [["--version"], ["auth", "status"]])

    def test_logout_invalidates_status_cache(self):
        runner = FakeRunner(auth=_proc(_envelope(AUTH_OK_PAYLOAD)),
                            logout=_proc(_envelope({"logged_out": True})))
        with mock.patch.object(douyin_official, "default_runner", runner):
            self._status("cli-status-logout")
            douyin_official.logout(path="cli-status-logout", data_dir=self.temp.name)
            after = self._status("cli-status-logout")
        self.assertFalse(after["from_cache"])


class StatusParallelTests(unittest.TestCase):
    """status() 的两次 CLI 调用并行：总耗时取最大，而不是相加。"""

    def setUp(self):
        douyin_official.reset_status_cache()
        douyin_official.reset_probe_cache()
        self.addCleanup(douyin_official.reset_status_cache)
        self.addCleanup(douyin_official.reset_probe_cache)

    def test_probe_and_auth_status_overlap(self):
        barrier = threading.Barrier(2, timeout=5)
        lock = threading.Lock()
        active = [0]
        peak = [0]
        delay = 0.2

        def runner(argv, timeout=30):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            try:
                # 串行时第二个调用永远到不了，Barrier 超时会直接判失败。
                barrier.wait()
                time.sleep(delay)
                if list(argv[1:]) == ["--version"]:
                    return {"returncode": 0,
                            "stdout": "douyin-open-cli 1.0.12\n",
                            "stderr": ""}
                return _proc(_envelope(AUTH_OK_PAYLOAD))
            finally:
                with lock:
                    active[0] -= 1

        started = time.monotonic()
        data = douyin_official.status(runner=runner, path="cli-parallel")
        elapsed = time.monotonic() - started

        self.assertTrue(data["installed"])
        self.assertTrue(data["logged_in"])
        self.assertEqual(data["cli_version"], "1.0.12")
        self.assertEqual(peak[0], 2, "probe 与 auth status 必须同时在途")
        self.assertLess(elapsed, delay * 1.6,
                        "并行后总耗时应接近单次调用（实测 %.2f 秒）" % elapsed)

    def test_injected_runner_status_is_never_cached(self):
        runner = FakeRunner(auth=_proc(_envelope(AUTH_OK_PAYLOAD)))
        first = douyin_official.status(runner=runner,
                                       path="cli-parallel-nocache")
        second = douyin_official.status(runner=runner,
                                        path="cli-parallel-nocache")
        self.assertFalse(first["from_cache"])
        self.assertFalse(second["from_cache"])
        auth_calls = [call["argv"] for call in runner.calls
                      if call["argv"][1:] == ["auth", "status"]]
        self.assertEqual(len(auth_calls), 2, "注入 runner 时不得复用状态缓存")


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


class LoginSnapshotInvalidationTests(unittest.TestCase):
    """登录成功必须作废持久化状态快照，否则冷启动仍读回旧的未登录结果。"""

    def setUp(self):
        douyin_official.reset_status_cache()
        douyin_official.reset_probe_cache()
        self.addCleanup(douyin_official.reset_status_cache)
        self.addCleanup(douyin_official.reset_probe_cache)
        self.temp = tempfile.TemporaryDirectory(prefix="douyin-login-snapshot-")
        self.addCleanup(self.temp.cleanup)

    def _snapshot_path(self):
        return os.path.join(self.temp.name, "cache",
                            "douyin-official-status.json")

    def _write_stale_snapshot(self):
        path = self._snapshot_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as file:
            json.dump({"installed": True, "checking": False,
                       "logged_in": False, "cli_version": "1.0.12",
                       "account_id": None, "display_account": None,
                       "nickname": None, "compatible": True,
                       "update_available": False,
                       "hint": douyin_official.LOGIN_HINT}, file)

    def test_login_complete_success_removes_stale_snapshot(self):
        self._write_stale_snapshot()
        runner, _ = _login_runner(_login_proc("success", logged_in=True))
        result = douyin_official.login_complete(
            runner=runner, path="cli", data_dir=self.temp.name)
        self.assertEqual(result["state"], "logged_in")
        self.assertFalse(os.path.exists(self._snapshot_path()),
                         "登录成功后持久化的未登录快照必须被删除")

    def test_login_begin_already_logged_in_removes_stale_snapshot(self):
        self._write_stale_snapshot()
        runner, _ = _login_runner(_login_proc("success", logged_in=True))
        result = douyin_official.login_begin(
            runner=runner, path="cli", data_dir=self.temp.name)
        self.assertEqual(result, {"state": "logged_in"})
        self.assertFalse(os.path.exists(self._snapshot_path()))

    def test_status_after_login_is_fresh_not_stale_snapshot(self):
        self._write_stale_snapshot()
        runner, _ = _login_runner(_login_proc("success", logged_in=True))
        douyin_official.login_complete(
            runner=runner, path="cli-login-fresh", data_dir=self.temp.name)
        fresh_runner = FakeRunner(auth=_proc(_envelope(AUTH_OK_PAYLOAD)))
        with mock.patch.object(douyin_official, "default_runner", fresh_runner):
            data = douyin_official.status(path="cli-login-fresh",
                                          data_dir=self.temp.name)
        self.assertTrue(data["logged_in"])
        self.assertFalse(data["from_cache"],
                         "登录后不得再把旧的未登录快照当作有效状态返回")
        self.assertNotIn("stale", data)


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
        called.assert_called_once_with(data_dir=main._data_dir())


class OfficialWorksEndpointTests(_ApiBase):
    def setUp(self):
        super().setUp()
        main._douyin_works_cache_clear()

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
        self.assertEqual(payload, dict(expected, from_cache=False))
        called.assert_called_once_with("favorites", 5, max_time=None)

    def test_endpoint_passes_images_kind_through(self):
        expected = {"items": [{
            "item_id": "7500000000000000001", "title": "图文标题A",
            "url": "https://www.douyin.com/note/7500000000000000001",
            "create_time": 1690000500, "kind": "images"}],
            "has_more": False}
        with mock.patch.object(douyin_official, "list_works",
                               return_value=expected):
            status, payload = self._get("/api/douyin/official/works",
                                        b"source=favorites&count=5")
        self.assertEqual(status, 200)
        self.assertEqual(payload["items"][0]["kind"], "images",
                         "端点必须原样透传图文 kind")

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
        self.assertEqual(payload, dict(expected, from_cache=False))
        called.assert_called_once_with("own", 10,
                                       max_time=1700000000123)

    def test_cache_hit_skips_cli_and_marks_from_cache(self):
        expected = {"items": [{"item_id": "1", "title": "标题",
                               "url": "https://www.douyin.com/video/1",
                               "create_time": 1690000000}],
                    "has_more": False}
        with mock.patch.object(douyin_official, "list_works",
                               return_value=expected) as called:
            first_status, first = self._get(
                "/api/douyin/official/works", b"source=own&count=30")
            second_status, second = self._get(
                "/api/douyin/official/works", b"source=own&count=30")
        self.assertEqual(first_status, 200)
        self.assertEqual(second_status, 200)
        self.assertFalse(first["from_cache"])
        self.assertTrue(second["from_cache"])
        self.assertEqual(second["items"], expected["items"])
        called.assert_called_once_with("own", 30, max_time=None)

    def test_cache_expires_and_refetches(self):
        expected = {"items": [], "has_more": False}
        with mock.patch.object(main, "_DOUYIN_WORKS_TTL_SECONDS", 0.01), \
                mock.patch.object(douyin_official, "list_works",
                                  return_value=expected) as called:
            _, first = self._get(
                "/api/douyin/official/works", b"source=own&count=30")
            time.sleep(0.03)
            _, second = self._get(
                "/api/douyin/official/works", b"source=own&count=30")
        self.assertFalse(first["from_cache"])
        self.assertFalse(second["from_cache"])
        self.assertEqual(called.call_count, 2)

    def test_same_key_single_flight(self):
        payload = {"items": [], "has_more": False}
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def slow_list_works(*args, **kwargs):
            calls.append((args, kwargs))
            entered.set()
            self.assertTrue(release.wait(5), "单飞测试未能及时释放")
            return payload

        results = {}

        def worker(name):
            results[name] = main.douyin_official_works(
                "own", "30", None)

        with mock.patch.object(douyin_official, "list_works",
                               side_effect=slow_list_works):
            first = threading.Thread(target=worker, args=("first",))
            second = threading.Thread(target=worker, args=("second",))
            first.start()
            self.assertTrue(entered.wait(5), "首个 CLI 调用未开始")
            second.start()
            time.sleep(0.1)
            release.set()
            first.join(5)
            second.join(5)

        self.assertEqual(len(calls), 1, "同键并发只允许一次 CLI 调用")
        self.assertEqual(
            sorted(value["from_cache"] for value in results.values()),
            [False, True])

    def test_cli_failure_is_not_cached(self):
        error = douyin_official.CliCallError("官方 CLI 执行失败")
        with mock.patch.object(douyin_official, "list_works",
                               side_effect=error) as called:
            first_status, _ = self._get("/api/douyin/official/works")
            second_status, _ = self._get("/api/douyin/official/works")
        self.assertEqual(first_status, 502)
        self.assertEqual(second_status, 502)
        self.assertEqual(called.call_count, 2, "失败结果不得写入缓存")

    def test_in_flight_result_is_not_cached_after_logout_clear(self):
        payload = {"items": [], "has_more": False}
        entered = threading.Event()
        release = threading.Event()

        def slow_list_works(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(5), "在途缓存测试未能及时释放")
            return payload

        result = {}

        def worker():
            result["value"] = main.douyin_official_works(
                "own", "30", None)

        with mock.patch.object(douyin_official, "list_works",
                               side_effect=slow_list_works):
            thread = threading.Thread(target=worker)
            thread.start()
            self.assertTrue(entered.wait(5), "CLI 调用未开始")
            main._douyin_works_cache_clear()
            release.set()
            thread.join(5)

        self.assertFalse(result["value"]["from_cache"])
        with mock.patch.object(douyin_official, "list_works",
                               return_value=payload) as called:
            _, fresh = self._get("/api/douyin/official/works",
                                 b"source=own&count=30")
        self.assertFalse(fresh["from_cache"],
                         "清理后不得复用登出前启动的在途结果")
        called.assert_called_once()

    def test_logout_clears_works_cache(self):
        payload = {"items": [], "has_more": False}
        with mock.patch.object(douyin_official, "list_works",
                               return_value=payload):
            self._get("/api/douyin/official/works", b"source=own&count=30")
            _, cached = self._get("/api/douyin/official/works",
                                  b"source=own&count=30")
        self.assertTrue(cached["from_cache"])
        with mock.patch.object(douyin_official, "logout",
                               return_value={"ok": True}):
            status, _ = self._post("/api/douyin/official/logout")
        self.assertEqual(status, 200)
        with mock.patch.object(douyin_official, "list_works",
                               return_value=payload) as called:
            _, fresh = self._get("/api/douyin/official/works",
                                 b"source=own&count=30")
        self.assertFalse(fresh["from_cache"])
        called.assert_called_once()

    def test_successful_login_clears_works_cache(self):
        payload = {"items": [], "has_more": False}
        with mock.patch.object(douyin_official, "list_works",
                               return_value=payload):
            self._get("/api/douyin/official/works", b"source=own&count=30")
        with mock.patch.object(douyin_official, "login_begin",
                               return_value={"state": "logged_in"}):
            status, _ = self._post("/api/douyin/official/login/begin")
        self.assertEqual(status, 200)
        with mock.patch.object(douyin_official, "list_works",
                               return_value=payload) as called:
            _, fresh = self._get("/api/douyin/official/works",
                                 b"source=own&count=30")
        self.assertFalse(fresh["from_cache"])
        called.assert_called_once()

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
        called.assert_called_once_with(data_dir=main._data_dir())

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

        def slow_complete(data_dir=None):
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


class OfficialLogoutEndpointTests(_ApiBase):
    def test_requires_app_token(self):
        status, _ = self._post("/api/douyin/official/logout",
                               authorized=False)
        self.assertEqual(status, 403)

    def test_returns_ok(self):
        with mock.patch.object(douyin_official, "logout",
                               return_value={"ok": True}) as called:
            status, payload = self._post("/api/douyin/official/logout")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"ok": True})
        called.assert_called_once_with(data_dir=main._data_dir())

    def test_not_installed_is_503(self):
        with mock.patch.object(
                douyin_official, "logout",
                side_effect=douyin_official.NotInstalledError("请先安装")):
            status, payload = self._post("/api/douyin/official/logout")
        self.assertEqual(status, 503)
        self.assertIn("安装", payload["detail"])

    def test_cli_failure_is_502(self):
        with mock.patch.object(
                douyin_official, "logout",
                side_effect=douyin_official.CliCallError("退出失败")):
            status, payload = self._post("/api/douyin/official/logout")
        self.assertEqual(status, 502)
        self.assertIn("退出失败", payload["detail"])


class OfficialIncompatibleEndpointTests(_ApiBase):
    def test_channel_endpoints_return_503_with_chinese_hint(self):
        cases = (
            ("GET", "/api/douyin/official/works", douyin_official.list_works),
            ("POST", "/api/douyin/official/login/begin",
             douyin_official.login_begin),
            ("GET", "/api/douyin/official/login/complete",
             douyin_official.login_complete),
        )
        for method, path, target in cases:
            with self.subTest(path=path):
                with mock.patch.object(
                        douyin_official, target.__name__,
                        side_effect=douyin_official.IncompatibleCliError(
                            douyin_official.INCOMPATIBLE_HINT)):
                    status, payload = self._request(method, path)
                self.assertEqual(status, 503)
                self.assertIn("大版本不兼容", payload["detail"])
                self.assertIn("手动粘贴链接导入不受影响", payload["detail"])


if __name__ == "__main__":
    unittest.main()
