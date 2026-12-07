# -*- coding: utf-8 -*-
"""B站外部 CLI（bili-tools / bit）只读发现通道回归。

全部离线：subprocess 与 bit 都用假 runner 替代；HTTP 端点走进程内 ASGI 调用，
不启动服务、不联网、不读写生产数据，也不读取 bit 的 cookies.json。

JSON 信封与条目字段是为容错解析写下的**结构假设**（README 未给出字段表）：
- 成功：``{"ok": true, "data": ...}``，也接受 ``success`` 与无 ok 键；
- 列表常见位置：``data.items`` / ``data.list`` / ``data.medias`` /
  ``data.media_list`` / ``data.videos`` / ``data.archives`` / ``data.folders``，
  以及再嵌套一层的 ``data.data.*``；
- 条目别名：``bvid``/``bv_id``、``title``/``name``、``author``/``owner.name``/
  ``upper.name``、``duration``/``length``、``cover``/``pic``、``pubdate``/``ctime``；
- 失败：``ok=false`` + ``error.code``/``error.message``（也接受字符串 error）。

用户安装 bit 后需要用真实输出校准这些假设。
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

import bili_tools
import cli_versions
import db
import main


# ------------------------------------------------------------------ 结构假设 fixture
def _envelope(payload, ok=True, error=None):
    envelope = {"ok": ok, "data": payload}
    if error is not None:
        envelope["error"] = error
    return envelope


AUTH_OK_PAYLOAD = {
    "logged_in": True,
    "uid": 12345678,
    "username": "测试账号",
}

AUTH_MISSING_PAYLOAD = {
    "logged_in": False,
    "uid": None,
}

FOLDERS_PAYLOAD = {
    "items": [
        {"media_id": 111111, "title": "默认收藏夹", "count": 3,
         "cover": "https://i0.hdslb.com/bfs/folder1.jpg"},
        {"id": 222222, "name": "稍后再看备份"},
    ],
}

FAV_PAYLOAD = {
    "list": [
        {
            "bvid": "BV1xx411c7mD",
            "title": "视频A",
            "author": "UP主A",
            "duration": 125,
            "pic": "https://i0.hdslb.com/bfs/a.jpg",
            "pubdate": 1690000000,
        },
        {
            "bvid": "",
            "title": "视频B",
            "duration": "03:07",
            "owner": {"name": "UP主B"},
            "url": "https://www.bilibili.com/video/BV1yy411c7mE",
            "ctime": 1690000100,
        },
        {
            "bvid": "BV1zz411c7mF",
            "title": "视频C",
            "upper": {"name": "UP主C"},
            "length": "1:02:03",
        },
    ],
    "has_more": True,
    "next_page": 2,
}

OWN_VIDEOS_PAYLOAD = {
    "list": {
        # 真实返回同时带 slist/tlist；own_videos 必须只取 vlist。
        "slist": [{"bvid": "BV1ss411c7mS", "title": "搜索命中"}],
        "tlist": [],
        "vlist": [
            {
                "aid": 1001,
                "bvid": "BV1oo411c7mO",
                "title": "我的作品A",
                "author": "我自己",
                "length": "05:10",
                "pic": "https://i0.hdslb.com/bfs/own-a.jpg",
                "created": 1690000400,
            },
            {
                "aid": 1002,
                "bvid": "BV1pp411c7mP",
                "title": "我的作品B",
                "author": "我自己",
                "duration": 61,
            },
        ],
    },
    "page": {"count": 5, "pn": 1, "ps": 2},
}

HISTORY_PAYLOAD = {
    "medias": [
        {"bvid": "BV1hh411c7mH", "title": "历史A", "duration": 60},
        {"bv_id": "BV1ii411c7mI", "name": "历史B", "author": "UP主I"},
    ],
    "has_more": False,
}

LATER_PAYLOAD = {
    "medialist": [
        {"bvid": "BV1ll411c7mL", "title": "稍后A", "duration": 90},
    ],
}

RESOLVE_PAYLOAD = {
    "bvid": "BV1rr411c7mR",
    "title": "解析标题",
    "owner": {"name": "UP主R"},
    "duration": 300,
    "pic": "https://i0.hdslb.com/bfs/r.jpg",
    "pubdate": 1690000200,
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


class FakeStdin:
    def __init__(self):
        self.writes = []
        self.flushed = False
        self.closed = False

    def write(self, data):
        self.writes.append(data)

    def flush(self):
        self.flushed = True

    def close(self):
        self.closed = True


class FakeProcess:
    def __init__(self, returncode=None):
        self.returncode = returncode
        self.stdin = FakeStdin()
        self.terminated = False
        self.killed = False
        self.waited = 0

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        self.waited += 1
        return self.returncode


def _write_qr(path, content=PNG_BYTES):
    with open(path, "wb") as file:
        file.write(content)


class FakeSpawner:
    """bit auth login 子进程替身：记录 argv，可选在启动时写入二维码。"""

    def __init__(self, qr_path=None, qr_content=PNG_BYTES, returncode=None,
                 error=None, write_on_enter=False):
        self.qr_path = qr_path
        self.qr_content = qr_content
        self.returncode = returncode
        self.error = error
        self.write_on_enter = write_on_enter
        self.calls = []
        self.process = None

    def __call__(self, argv):
        self.calls.append(list(argv))
        if self.error is not None:
            raise self.error
        self.process = FakeProcess(self.returncode)
        if self.qr_path and not self.write_on_enter:
            _write_qr(self.qr_path, self.qr_content)
        if self.qr_path and self.write_on_enter:
            spawner = self

            original_flush = self.process.stdin.flush

            def flush():
                original_flush()
                _write_qr(spawner.qr_path, spawner.qr_content)

            self.process.stdin.flush = flush
        return self.process


class FakeStopper:
    """登录子进程清理替身：记录调用次数，供过期/登出清理断言。"""

    def __init__(self):
        self.calls = 0

    def __call__(self):
        self.calls += 1


class FakeRunner:
    """可注入 runner：按 argv 尾部识别 --version、auth status 与 auth logout。"""

    def __init__(self, version=None, auth=None, business=None, error=None,
                 logout=None):
        self.version = version if version is not None else _proc(
            {"ok": True, "data": {"version": "1.0.4"}})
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
        if tail[:2] == ["auth", "status"]:
            return self.auth(argv, timeout) if callable(self.auth) else self.auth
        if tail[:2] == ["auth", "logout"]:
            return self.logout
        if callable(self.business):
            return self.business(argv, timeout)
        return self.business


class CliPathTests(unittest.TestCase):
    def test_env_override_wins(self):
        self.assertEqual(
            bili_tools.cli_path(env={"AIVIDEO_BIT_CLI": r"C:\tools\bit.exe"},
                                which=lambda name: r"C:\bin\bit.exe"),
            r"C:\tools\bit.exe")

    def test_which_hit_wins(self):
        with tempfile.TemporaryDirectory(prefix="bit-cli-") as temp:
            self.assertEqual(
                bili_tools.cli_path(
                    env={"LOCALAPPDATA": temp, "USERPROFILE": temp},
                    which=lambda name: r"C:\bin\bit.exe"),
                r"C:\bin\bit.exe")

    def test_managed_copy_wins_over_path_and_winget_link(self):
        with tempfile.TemporaryDirectory(prefix="bit-cli-") as temp:
            managed = os.path.join(temp, "AIVideoStudio", "external-cli",
                                   "bit", "bit.exe")
            os.makedirs(os.path.dirname(managed))
            with open(managed, "wb") as file:
                file.write(b"stub")
            winget = os.path.join(temp, "Microsoft", "WinGet", "Links",
                                  "bit.exe")
            os.makedirs(os.path.dirname(winget))
            with open(winget, "wb") as file:
                file.write(b"external")
            self.assertEqual(
                bili_tools.cli_path(
                    env={"LOCALAPPDATA": temp, "USERPROFILE": temp},
                    which=lambda name: r"C:\bin\bit.exe"),
                managed)

    def test_env_override_wins_over_managed_copy(self):
        with tempfile.TemporaryDirectory(prefix="bit-cli-") as temp:
            managed = os.path.join(temp, "AIVideoStudio", "external-cli",
                                   "bit", "bit.exe")
            os.makedirs(os.path.dirname(managed))
            with open(managed, "wb") as file:
                file.write(b"stub")
            self.assertEqual(
                bili_tools.cli_path(
                    env={"LOCALAPPDATA": temp,
                         "AIVIDEO_BIT_CLI": r"C:\tools\bit.exe"},
                    which=lambda name: r"C:\bin\bit.exe"),
                r"C:\tools\bit.exe")

    def test_managed_copy_missing_falls_back_to_winget_link(self):
        with tempfile.TemporaryDirectory(prefix="bit-cli-") as temp:
            winget = os.path.join(temp, "Microsoft", "WinGet", "Links",
                                  "bit.exe")
            os.makedirs(os.path.dirname(winget))
            with open(winget, "wb") as file:
                file.write(b"external")
            self.assertEqual(
                bili_tools.cli_path(
                    env={"LOCALAPPDATA": temp, "USERPROFILE": temp},
                    which=lambda name: None),
                winget)

    def test_winget_link_location(self):
        with tempfile.TemporaryDirectory(prefix="bit-cli-") as temp:
            expected = os.path.join(temp, "Microsoft", "WinGet", "Links",
                                    "bit.exe")
            os.makedirs(os.path.dirname(expected))
            with open(expected, "wb") as file:
                file.write(b"stub")
            self.assertEqual(
                bili_tools.cli_path(env={"LOCALAPPDATA": temp,
                                         "USERPROFILE": temp},
                                    which=lambda name: None),
                expected)

    def test_cargo_bin_fallback(self):
        with tempfile.TemporaryDirectory(prefix="bit-cli-") as temp:
            local = os.path.join(temp, "local")
            home = os.path.join(temp, "home")
            os.makedirs(local)
            os.makedirs(os.path.join(home, ".cargo", "bin"))
            expected = os.path.join(home, ".cargo", "bin", "bit.exe")
            with open(expected, "wb") as file:
                file.write(b"stub")
            self.assertEqual(
                bili_tools.cli_path(env={"LOCALAPPDATA": local,
                                         "USERPROFILE": home},
                                    which=lambda name: None),
                expected)

    def test_missing_returns_empty(self):
        with tempfile.TemporaryDirectory(prefix="bit-cli-") as temp:
            self.assertEqual(
                bili_tools.cli_path(env={"LOCALAPPDATA": temp,
                                         "USERPROFILE": temp},
                                    which=lambda name: None),
                "")


class RunCliTests(unittest.TestCase):
    def test_appends_json_flag_and_parses_envelope(self):
        runner = FakeRunner(business=_proc(_envelope(FOLDERS_PAYLOAD)))
        payload = bili_tools.run_cli(["fav", "list"], runner=runner,
                                     path="bit")
        self.assertTrue(payload["ok"])
        self.assertEqual(runner.calls[0]["argv"],
                         ["bit", "fav", "list", "--json"])

    def test_does_not_duplicate_json_flag(self):
        runner = FakeRunner(business=_proc(_envelope(FOLDERS_PAYLOAD)))
        bili_tools.run_cli(["fav", "list", "--json"], runner=runner,
                           path="bit")
        self.assertEqual(runner.calls[0]["argv"],
                         ["bit", "fav", "list", "--json"])

    def test_accepts_completed_process_runner(self):
        completed = subprocess.CompletedProcess(
            ["bit"], 0, json.dumps(_envelope(FOLDERS_PAYLOAD)), "")
        payload = bili_tools.run_cli(
            ["fav", "list"], runner=lambda argv, timeout: completed,
            path="bit")
        self.assertTrue(payload["ok"])

    def test_ok_false_is_normalized(self):
        runner = FakeRunner(business=_proc({
            "ok": False,
            "error": {"code": "NETWORK", "message": "network unreachable"},
        }))
        with self.assertRaises(bili_tools.BiliCliError) as caught:
            bili_tools.run_cli(["fav", "list"], runner=runner, path="bit")
        self.assertIn("network unreachable", str(caught.exception))

    def test_success_false_is_normalized(self):
        runner = FakeRunner(business=_proc({
            "success": False,
            "error": {"code": "NETWORK", "message": "boom"},
        }))
        with self.assertRaises(bili_tools.BiliCliError):
            bili_tools.run_cli(["fav", "list"], runner=runner, path="bit")

    def test_error_without_ok_flag_is_normalized(self):
        runner = FakeRunner(business=_proc({
            "error": {"code": "NETWORK", "message": "boom"},
        }))
        with self.assertRaises(bili_tools.BiliCliError):
            bili_tools.run_cli(["fav", "list"], runner=runner, path="bit")

    def test_auth_required_maps_to_dedicated_error(self):
        runner = FakeRunner(business=_proc({
            "ok": False,
            "error": {"code": "NOT_LOGGED_IN", "message": "not logged in"},
        }))
        with self.assertRaises(bili_tools.AuthRequiredError) as caught:
            bili_tools.run_cli(["fav", "list"], runner=runner, path="bit")
        self.assertIn("bit auth login", str(caught.exception))

    def test_auth_marker_in_chinese_message_is_detected(self):
        runner = FakeRunner(business=_proc({
            "ok": False,
            "error": {"code": "OTHER", "message": "登录已失效，请重新登录"},
        }))
        with self.assertRaises(bili_tools.AuthRequiredError):
            bili_tools.run_cli(["fav", "list"], runner=runner, path="bit")

    def test_non_json_stdout_is_error(self):
        runner = FakeRunner(business={
            "returncode": 0, "stdout": "not-json\n", "stderr": ""})
        with self.assertRaises(bili_tools.BiliCliError) as caught:
            bili_tools.run_cli(["fav", "list"], runner=runner, path="bit")
        self.assertIn("JSON", str(caught.exception))

    def test_timeout_is_reported(self):
        error = subprocess.TimeoutExpired(["bit", "fav", "list"], 30)
        runner = FakeRunner(error=error)
        with self.assertRaises(bili_tools.BiliCliError) as caught:
            bili_tools.run_cli(["fav", "list"], runner=runner, path="bit")
        self.assertIn("超时", str(caught.exception))

    def test_nonzero_exit_uses_stderr(self):
        runner = FakeRunner(business={
            "returncode": 2, "stdout": "", "stderr": "boom"})
        with self.assertRaises(bili_tools.BiliCliError) as caught:
            bili_tools.run_cli(["fav", "list"], runner=runner, path="bit")
        self.assertIn("boom", str(caught.exception))

    def test_error_text_redacts_cookies_and_tokens(self):
        secrets = (
            "SESSDATA=abc123secret; bili_jct=csrf-secret; "
            "access_token=token-secret; cookie=cookie-secret"
        )
        runner = FakeRunner(business={
            "returncode": 2, "stdout": "", "stderr": secrets + " boom"})
        with self.assertRaises(bili_tools.BiliCliError) as caught:
            bili_tools.run_cli(["fav", "list"], runner=runner, path="bit")
        message = str(caught.exception)
        for secret in ("abc123secret", "csrf-secret", "token-secret",
                       "cookie-secret"):
            self.assertNotIn(secret, message)
        self.assertIn("boom", message)

    def test_vanished_executable_maps_to_not_installed(self):
        runner = FakeRunner(error=FileNotFoundError("missing"))
        with self.assertRaises(bili_tools.NotInstalledError):
            bili_tools.run_cli(["fav", "list"], runner=runner, path="bit")

    def test_not_installed_raises_before_runner(self):
        with self.assertRaises(bili_tools.NotInstalledError) as caught:
            bili_tools.run_cli(["fav", "list"], path="")
        self.assertIn("winget install QwerProg.bili-tools",
                      str(caught.exception))

    def test_default_runner_uses_subprocess_without_shell(self):
        completed = subprocess.CompletedProcess(["bit", "--version"], 0,
                                                '{"ok": true}', "")
        with mock.patch("subprocess.run", return_value=completed) as run:
            result = bili_tools.default_runner(["bit", "--version"],
                                               timeout=5)
        self.assertEqual(result["returncode"], 0)
        self.assertEqual(result["stdout"], '{"ok": true}')
        self.assertEqual(run.call_args.args[0], ["bit", "--version"])
        self.assertEqual(run.call_args.kwargs["timeout"], 5)

    def test_cookies_file_is_never_read(self):
        with open(bili_tools.__file__, encoding="utf-8") as file:
            source = file.read()
        self.assertNotIn("cookies.json\")", source)
        self.assertNotIn("cookies.json')", source)


class StatusTests(unittest.TestCase):
    def test_not_installed_reports_hint_without_raising(self):
        data = bili_tools.status(path="")
        self.assertFalse(data["installed"])
        self.assertFalse(data["logged_in"])
        self.assertIsNone(data["cli_version"])
        self.assertIn("winget install QwerProg.bili-tools", data["hint"])

    def test_logged_in_reports_uid_and_version(self):
        runner = FakeRunner(
            version={"returncode": 0, "stdout": "bit 0.4.2\n", "stderr": ""},
            auth=_proc(_envelope(AUTH_OK_PAYLOAD)))
        data = bili_tools.status(runner=runner, path="bit")
        self.assertTrue(data["installed"])
        self.assertTrue(data["logged_in"])
        self.assertEqual(data["cli_version"], "0.4.2")
        self.assertEqual(data["uid"], "12345678")
        self.assertIn("只读", data["hint"])
        self.assertEqual(runner.calls[-1]["argv"],
                         ["bit", "auth", "status", "--json"])

    def test_logged_out_points_to_auth_login(self):
        runner = FakeRunner(auth=_proc(_envelope(AUTH_MISSING_PAYLOAD)))
        data = bili_tools.status(runner=runner, path="bit")
        self.assertTrue(data["installed"])
        self.assertFalse(data["logged_in"])
        self.assertIsNone(data["uid"])
        self.assertIn("bit auth login", data["hint"])
        self.assertIn("cookies.json", data["hint"])
        self.assertIn("不会读取", data["hint"])

    def test_auth_required_is_reported_as_not_logged_in(self):
        runner = FakeRunner(auth=_proc({
            "ok": False,
            "error": {"code": "AUTH_REQUIRED", "message": "expired"},
        }))
        data = bili_tools.status(runner=runner, path="bit")
        self.assertTrue(data["installed"])
        self.assertFalse(data["logged_in"])
        self.assertIn("bit auth login", data["hint"])

    def test_other_cli_failure_degrades_with_manual_path(self):
        runner = FakeRunner(auth=_proc({
            "ok": False,
            "error": {"code": "NETWORK", "message": "network unreachable"},
        }))
        data = bili_tools.status(runner=runner, path="bit")
        self.assertTrue(data["installed"])
        self.assertFalse(data["logged_in"])
        self.assertIn("手动粘贴", data["hint"])

    def test_uid_aliases_are_tolerated(self):
        runner = FakeRunner(auth=_proc(_envelope({
            "authenticated": True, "user": {"mid": 987654}})))
        data = bili_tools.status(runner=runner, path="bit")
        self.assertTrue(data["logged_in"])
        self.assertEqual(data["uid"], "987654")

    def test_status_exposes_account_id_and_version_fields(self):
        runner = FakeRunner(
            version={"returncode": 0, "stdout": "bit 1.0.4\n", "stderr": ""},
            auth=_proc(_envelope(AUTH_OK_PAYLOAD)))
        data = bili_tools.status(runner=runner, path="bit-status")
        self.assertEqual(data["account_id"], "12345678")
        self.assertEqual(data["uid"], "12345678")
        self.assertEqual(data["cli_version"], "1.0.4")
        self.assertTrue(data["compatible"])
        self.assertFalse(data["update_available"])

    def test_status_reads_managed_copy_after_one_click_install(self):
        with tempfile.TemporaryDirectory(prefix="bit-managed-") as temp:
            managed = os.path.join(temp, "AIVideoStudio", "external-cli",
                                   "bit", "bit.exe")
            os.makedirs(os.path.dirname(managed))
            with open(managed, "wb") as file:
                file.write(b"stub")
            runner = FakeRunner(auth=_proc(_envelope(AUTH_OK_PAYLOAD)))
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": temp,
                                              "USERPROFILE": temp}):
                data = bili_tools.status(runner=runner)
        self.assertTrue(data["installed"])
        self.assertEqual(data["cli_version"], "1.0.4")
        self.assertEqual(runner.calls[0]["argv"][0], managed)

    def test_status_reads_update_available_from_cache(self):
        temp = tempfile.TemporaryDirectory(prefix="bili-version-cache-")
        self.addCleanup(temp.cleanup)
        cli_versions.write_cache(temp.name, cli_versions.build_payload(
            {"douyin": "1.0.12", "bili": "1.0.4"},
            {"douyin": "1.0.12", "bili": "1.0.5"}, now=1700000000))
        runner = FakeRunner(auth=_proc(_envelope(AUTH_OK_PAYLOAD)))
        data = bili_tools.status(runner=runner, path="bit",
                                 data_dir=temp.name)
        self.assertTrue(data["update_available"])

    def test_major_version_out_of_range_degrades_but_status_stays_ok(self):
        runner = FakeRunner(
            version={"returncode": 0, "stdout": "bit 2.0.0\n", "stderr": ""},
            auth=_proc(_envelope(AUTH_OK_PAYLOAD)))
        data = bili_tools.status(runner=runner, path="bit-v2")
        self.assertEqual(data["cli_version"], "2.0.0")
        self.assertFalse(data["compatible"])

        business = FakeRunner(
            version={"returncode": 0, "stdout": "bit 2.0.0\n", "stderr": ""},
            business=_proc(_envelope(FOLDERS_PAYLOAD)))
        with self.assertRaises(bili_tools.IncompatibleCliError) as caught:
            bili_tools.folders(runner=business, path="bit-v2")
        self.assertIn("大版本不兼容", str(caught.exception))
        self.assertIn("手动粘贴链接导入不受影响", str(caught.exception))

    def test_incompatible_blocks_login_begin(self):
        runner = FakeRunner(
            version={"returncode": 0, "stdout": "bit 2.0.0\n", "stderr": ""},
            auth=_proc(_envelope(AUTH_OK_PAYLOAD)))
        bili_tools.status(runner=runner, path="bit-v3")
        with self.assertRaises(bili_tools.IncompatibleCliError):
            bili_tools.login_begin(runner=runner, path="bit-v3")

    def test_known_incompatible_is_rechecked_with_current_runner(self):
        old = FakeRunner(
            version={"returncode": 0, "stdout": "bit 2.0.0\n", "stderr": ""},
            auth=_proc(_envelope(AUTH_OK_PAYLOAD)))
        bili_tools.status(runner=old, path="bit-recheck")
        current = FakeRunner(business=_proc(_envelope(FOLDERS_PAYLOAD)))
        result = bili_tools.folders(runner=current, path="bit-recheck")
        self.assertEqual(result["items"][0]["media_id"], "111111")
        self.assertEqual(current.calls[0]["argv"],
                         ["bit-recheck", "--version"])


class ProbeCliTests(unittest.TestCase):
    def setUp(self):
        bili_tools.reset_probe_cache()
        self.addCleanup(bili_tools.reset_probe_cache)

    def test_ready_version_is_cached_per_process(self):
        runner = FakeRunner()
        with mock.patch.object(bili_tools, "default_runner", runner):
            first = bili_tools.probe_cli("bit-probe")
            second = bili_tools.probe_cli("bit-probe")
        self.assertEqual(first, {"state": "ready", "version": "1.0.4"})
        self.assertEqual(second, first)
        self.assertEqual([call["argv"] for call in runner.calls],
                         [["bit-probe", "--version"]])

    def test_timeout_is_checking_not_missing(self):
        error = subprocess.TimeoutExpired(["bit-timeout"], 5)
        with mock.patch.object(bili_tools, "default_runner",
                               side_effect=error):
            result = bili_tools.probe_cli("bit-timeout")
        self.assertEqual(result["state"], "checking")

    def test_locked_file_is_checking(self):
        with mock.patch.object(bili_tools, "default_runner",
                               side_effect=OSError("file in use")):
            self.assertEqual(bili_tools.probe_cli("bit-locked")["state"],
                             "checking")

    def test_missing_executable(self):
        with mock.patch.object(bili_tools, "default_runner",
                               side_effect=FileNotFoundError("missing")):
            self.assertEqual(bili_tools.probe_cli("bit-missing"),
                             {"state": "missing", "version": None})

    def test_nonzero_version_flag_still_ready(self):
        runner = FakeRunner(version={"returncode": 1, "stdout": "",
                                     "stderr": "unknown flag"})
        self.assertEqual(
            bili_tools.probe_cli("bit-nonzero", runner=runner),
            {"state": "ready", "version": None})


class StatusCheckingTests(unittest.TestCase):
    def setUp(self):
        bili_tools.reset_probe_cache()
        bili_tools.reset_status_cache()
        self.addCleanup(bili_tools.reset_probe_cache)
        self.addCleanup(bili_tools.reset_status_cache)
        self.temp = tempfile.TemporaryDirectory(prefix="bili-checking-")
        self.addCleanup(self.temp.cleanup)

    def test_probe_transient_failure_is_checking(self):
        error = subprocess.TimeoutExpired(["bit-transient"], 5)
        with mock.patch.object(bili_tools, "default_runner",
                               side_effect=error) as runner:
            data = bili_tools.status(path="bit-transient",
                                     data_dir=self.temp.name)
        self.assertTrue(data["installed"])
        self.assertTrue(data["checking"])
        self.assertFalse(data["logged_in"])
        self.assertIn("检查", data["hint"])
        self.assertEqual(runner.call_count, 1)

    def test_managed_replacement_is_checking_not_missing(self):
        with mock.patch.object(bili_tools.cli_install,
                               "install_in_progress", return_value=True):
            data = bili_tools.status(path="", data_dir=self.temp.name)
        self.assertFalse(data["installed"])
        self.assertTrue(data["checking"])
        self.assertIn("正在", data["hint"])

    def test_idle_missing_still_reports_not_installed(self):
        with mock.patch.object(bili_tools.cli_install,
                               "install_in_progress", return_value=False), \
                mock.patch.object(bili_tools.cli_install, "progress",
                                  return_value={"state": "idle"}):
            data = bili_tools.status(path="", data_dir=self.temp.name)
        self.assertFalse(data["installed"])
        self.assertFalse(data["checking"])
        self.assertEqual(data["hint"], bili_tools.INSTALL_HINT)


class StatusCacheTests(unittest.TestCase):
    def setUp(self):
        bili_tools.reset_status_cache()
        bili_tools.reset_probe_cache()
        self.addCleanup(bili_tools.reset_status_cache)
        self.addCleanup(bili_tools.reset_probe_cache)
        self.temp = tempfile.TemporaryDirectory(prefix="bili-status-cache-")
        self.addCleanup(self.temp.cleanup)

    def _status(self, path):
        return bili_tools.status(path=path, data_dir=self.temp.name)

    def test_second_call_is_served_from_cache(self):
        runner = FakeRunner(auth=_proc(_envelope(AUTH_OK_PAYLOAD)))
        with mock.patch.object(bili_tools, "default_runner", runner):
            first = self._status("bit-status-cache")
            second = self._status("bit-status-cache")
        self.assertFalse(first["from_cache"])
        self.assertTrue(second["from_cache"])
        self.assertEqual([call["argv"] for call in runner.calls],
                         [["bit-status-cache", "--version"],
                          ["bit-status-cache", "auth", "status", "--json"]])

    def test_logout_invalidates_status_cache(self):
        runner = FakeRunner(auth=_proc(_envelope(AUTH_OK_PAYLOAD)),
                            logout=_proc(_envelope({})))
        with mock.patch.object(bili_tools, "default_runner", runner):
            self._status("bit-status-logout")
            bili_tools.logout(path="bit-status-logout")
            after = self._status("bit-status-logout")
        self.assertFalse(after["from_cache"])


class LogoutTests(unittest.TestCase):
    def test_logout_calls_auth_logout_with_yes_and_returns_ok(self):
        runner = FakeRunner(logout=_proc(_envelope({"logged_out": True})))
        self.assertEqual(
            bili_tools.logout(runner=runner, path="bit"), {"ok": True})
        self.assertEqual(runner.calls[0]["argv"],
                         ["bit", "auth", "logout", "-y", "--json"])

    def test_logout_when_already_logged_out_still_ok(self):
        runner = FakeRunner(logout=_proc({
            "ok": False,
            "error": {"code": "AUTH_REQUIRED", "message": "not logged in"},
        }))
        self.assertEqual(
            bili_tools.logout(runner=runner, path="bit"), {"ok": True})

    def test_logout_not_installed_raises(self):
        with self.assertRaises(bili_tools.NotInstalledError):
            bili_tools.logout(path="")

    def test_logout_cli_failure_is_reported(self):
        runner = FakeRunner(logout=_proc({
            "ok": False,
            "error": {"code": "NETWORK", "message": "unreachable"},
        }))
        with self.assertRaises(bili_tools.CliCallError):
            bili_tools.logout(runner=runner, path="bit")

    def test_logout_terminates_pending_login_session(self):
        bili_tools.reset_login_state()
        self.addCleanup(bili_tools.reset_login_state)
        temp = tempfile.TemporaryDirectory(prefix="bili-logout-")
        self.addCleanup(temp.cleanup)
        qr_path = os.path.join(temp.name, "qrcode.png")
        spawner = FakeSpawner(qr_path=qr_path)
        stopper = FakeStopper()
        begin_runner = FakeRunner(auth=_proc(_envelope(AUTH_MISSING_PAYLOAD)),
                                  logout=_proc(_envelope({})))
        bili_tools.login_begin(runner=begin_runner, path="bit-logout",
                               qr_file=qr_path, spawner=spawner,
                               stopper=stopper, qr_wait_seconds=0.5)
        self.assertEqual(len(spawner.calls), 1)
        self.assertEqual(
            bili_tools.logout(runner=begin_runner, path="bit-logout"),
            {"ok": True})
        self.assertEqual(stopper.calls, 1,
                         "退出登录必须清理后台登录进程")


class LoginBeginTests(unittest.TestCase):
    def setUp(self):
        bili_tools.reset_login_state()
        self.addCleanup(bili_tools.reset_login_state)
        self.temp = tempfile.TemporaryDirectory(prefix="bili-login-begin-")
        self.addCleanup(self.temp.cleanup)
        self.qr_path = os.path.join(self.temp.name, "qrcode.png")

    def _runner(self, auth=None):
        return FakeRunner(auth=auth or _proc(
            _envelope(AUTH_MISSING_PAYLOAD)))

    def test_already_logged_in_skips_spawn(self):
        spawner = FakeSpawner(qr_path=self.qr_path)
        data = bili_tools.login_begin(
            runner=self._runner(_proc(_envelope(AUTH_OK_PAYLOAD))),
            path="bit-begin", qr_file=self.qr_path, spawner=spawner,
            qr_wait_seconds=0.2)
        self.assertEqual(data, {"state": "logged_in"})
        self.assertEqual(spawner.calls, [])

    def test_pending_embeds_qr_for_in_app_preview(self):
        spawner = FakeSpawner(qr_path=self.qr_path)
        data = bili_tools.login_begin(
            runner=self._runner(), path="bit-begin", qr_file=self.qr_path,
            spawner=spawner, qr_wait_seconds=0.5)
        self.assertEqual(data["state"], "pending")
        self.assertEqual(data["qr_data_url"], PNG_DATA_URL)
        self.assertEqual(data["qr_image_path"], self.qr_path)
        self.assertTrue(data["expires_at"].endswith("Z"))
        self.assertEqual(data["retry_after_seconds"], 2)
        self.assertEqual(spawner.calls,
                         [["bit-begin", "auth", "login", "--method", "qr"]])
        self.assertEqual(spawner.process.stdin.writes, [],
                         "后台登录不向 stdin 写回车")

    def test_second_begin_reuses_live_session(self):
        spawner = FakeSpawner(qr_path=self.qr_path)
        runner = self._runner()
        first = bili_tools.login_begin(
            runner=runner, path="bit-begin", qr_file=self.qr_path,
            spawner=spawner, qr_wait_seconds=0.5)
        second = bili_tools.login_begin(
            runner=runner, path="bit-begin", qr_file=self.qr_path,
            spawner=spawner, qr_wait_seconds=0.5)
        self.assertEqual(first["state"], "pending")
        self.assertEqual(second["state"], "pending")
        self.assertEqual(first["qr_data_url"], second["qr_data_url"])
        self.assertEqual(len(spawner.calls), 1)

    def test_missing_qr_still_pending_without_preview(self):
        _write_qr(self.qr_path)
        spawner = FakeSpawner(qr_path=None)
        data = bili_tools.login_begin(
            runner=self._runner(), path="bit-begin", qr_file=self.qr_path,
            spawner=spawner, qr_wait_seconds=0.2)
        self.assertEqual(data["state"], "pending")
        self.assertIsNone(data["qr_data_url"],
                          "未生成 PNG 时没有可展示的二维码预览")
        self.assertNotIn("终端窗口", data["detail"],
                         "后台隐藏登录不得谎称二维码在终端窗口")
        self.assertIn("预览", data["detail"])
        self.assertEqual(len(spawner.calls), 1)

    def test_qr_created_while_waiting_is_embedded(self):
        def write_later():
            time.sleep(0.05)
            _write_qr(self.qr_path)

        thread = threading.Thread(target=write_later, daemon=True)
        spawner = FakeSpawner(qr_path=None)
        thread.start()
        data = bili_tools.login_begin(
            runner=self._runner(), path="bit-begin", qr_file=self.qr_path,
            spawner=spawner, qr_wait_seconds=0.5)
        thread.join(1)
        self.assertEqual(data["state"], "pending")
        self.assertEqual(data["qr_data_url"], PNG_DATA_URL)

    def test_spawn_failure_maps_to_errors(self):
        spawner = FakeSpawner(error=FileNotFoundError("missing"))
        with self.assertRaises(bili_tools.NotInstalledError):
            bili_tools.login_begin(
                runner=self._runner(), path="bit-begin",
                qr_file=self.qr_path, spawner=spawner)
        spawner = FakeSpawner(error=OSError("cannot spawn"))
        with self.assertRaises(bili_tools.CliCallError):
            bili_tools.login_begin(
                runner=self._runner(), path="bit-begin",
                qr_file=self.qr_path, spawner=spawner)

    def test_missing_executable_raises_before_spawn(self):
        spawner = FakeSpawner(qr_path=self.qr_path)
        with self.assertRaises(bili_tools.NotInstalledError):
            bili_tools.login_begin(runner=self._runner(), path="",
                                   qr_file=self.qr_path, spawner=spawner)
        self.assertEqual(spawner.calls, [])

    def test_empty_qr_file_still_pending(self):
        spawner = FakeSpawner(qr_path=self.qr_path, qr_content=b"")
        data = bili_tools.login_begin(
            runner=self._runner(), path="bit-begin",
            qr_file=self.qr_path, spawner=spawner,
            qr_wait_seconds=0.5)
        self.assertEqual(data["state"], "pending")
        self.assertIsNone(data["qr_data_url"])


class HiddenSpawnerTests(unittest.TestCase):
    def test_default_spawner_launches_hidden_process_without_terminal(self):
        exe = r"C:\Program Files\bit\bit.exe"
        with mock.patch.object(bili_tools.subprocess, "Popen") as popen:
            bili_tools.default_spawner(
                [exe, "auth", "login", "--method", "qr"])
        self.assertEqual(popen.call_count, 1)
        command = popen.call_args.args[0]
        self.assertIsInstance(command, list)
        self.assertEqual(command, [exe, "auth", "login", "--method", "qr"])
        kwargs = popen.call_args.kwargs
        self.assertEqual(kwargs.get("creationflags"),
                         bili_tools.CREATE_NO_WINDOW,
                         "后台隐藏进程必须带 CREATE_NO_WINDOW，不再弹终端")
        self.assertEqual(kwargs.get("stdin"), subprocess.DEVNULL)
        self.assertEqual(kwargs.get("stdout"), subprocess.DEVNULL,
                         "不消费的输出必须丢弃，挂 PIPE 不读会阻塞登录")
        self.assertEqual(kwargs.get("stderr"), subprocess.DEVNULL)

    def test_spawner_preserves_executable_path_with_spaces(self):
        with mock.patch.object(bili_tools.subprocess, "Popen") as popen:
            bili_tools.default_spawner(
                [r"C:\Program Files\bit\bit.exe", "auth", "login",
                 "--method", "qr"])
        command = popen.call_args.args[0]
        self.assertEqual(command[0], r"C:\Program Files\bit\bit.exe",
                         "含空格路径按参数列表原样传递，不经 shell 引号处理")


class LoginCompleteTests(unittest.TestCase):
    def setUp(self):
        bili_tools.reset_login_state()
        self.addCleanup(bili_tools.reset_login_state)
        self.temp = tempfile.TemporaryDirectory(prefix="bili-login-complete-")
        self.addCleanup(self.temp.cleanup)
        self.qr_path = os.path.join(self.temp.name, "qrcode.png")
        self.stopper = FakeStopper()

    def _begin(self, runner, spawner=None):
        spawner = spawner or FakeSpawner(qr_path=self.qr_path)
        bili_tools.login_begin(runner=runner, path="bit-complete",
                               qr_file=self.qr_path, spawner=spawner,
                               stopper=self.stopper, qr_wait_seconds=0.5)
        return spawner.process

    def test_logged_in_cleans_session(self):
        state = {"calls": 0}

        def auth(argv, timeout=30):
            state["calls"] += 1
            payload = (AUTH_MISSING_PAYLOAD if state["calls"] == 1
                       else AUTH_OK_PAYLOAD)
            return _proc(_envelope(payload))

        runner = FakeRunner(auth=auth)
        self._begin(runner)
        data = bili_tools.login_complete(runner=runner, path="bit-complete")
        self.assertEqual(data["state"], "logged_in")
        self.assertEqual(data["detail"], "登录成功")
        self.assertEqual(self.stopper.calls, 1,
                         "登录成功后必须清理后台登录进程")

    def test_pending_returns_retry_interval(self):
        runner = FakeRunner(auth=_proc(_envelope(AUTH_MISSING_PAYLOAD)))
        self._begin(runner)
        data = bili_tools.login_complete(runner=runner, path="bit-complete")
        self.assertEqual(data["state"], "pending")
        self.assertEqual(data["retry_after_seconds"], 2)
        self.assertIn("等待扫码", data["detail"])
        self.assertEqual(self.stopper.calls, 0)

    def test_expired_cleans_visible_terminal(self):
        runner = FakeRunner(auth=_proc(_envelope(AUTH_MISSING_PAYLOAD)))
        self._begin(runner)
        data = bili_tools.login_complete(
            runner=runner, path="bit-complete",
            now=time.time() + bili_tools.LOGIN_TIMEOUT_SECONDS + 1)
        self.assertEqual(data["state"], "expired")
        self.assertIn("过期", data["detail"])
        self.assertEqual(self.stopper.calls, 1)

    def test_exited_login_process_keeps_pending(self):
        runner = FakeRunner(auth=_proc(_envelope(AUTH_MISSING_PAYLOAD)))
        process = self._begin(runner)
        process.returncode = 1
        data = bili_tools.login_complete(runner=runner, path="bit-complete")
        self.assertEqual(data["state"], "pending",
                         "登录状态以 auth status 为准，子进程退出不直接判失败")

    def test_no_session_is_expired(self):
        runner = FakeRunner(auth=_proc(_envelope(AUTH_MISSING_PAYLOAD)))
        data = bili_tools.login_complete(runner=runner, path="bit-complete")
        self.assertEqual(data["state"], "expired")
        self.assertIn("重新获取二维码", data["detail"])

    def test_qr_file_missing_keeps_pending(self):
        runner = FakeRunner(auth=_proc(_envelope(AUTH_MISSING_PAYLOAD)))
        self._begin(runner)
        os.remove(self.qr_path)
        data = bili_tools.login_complete(runner=runner, path="bit-complete")
        self.assertEqual(data["state"], "pending")
        self.assertEqual(self.stopper.calls, 0)

    def test_status_failure_is_error_state(self):
        runner = FakeRunner(auth=_proc({
            "ok": False,
            "error": {"code": "NETWORK", "message": "unreachable"},
        }))
        data = bili_tools.login_complete(runner=runner, path="bit-complete")
        self.assertEqual(data["state"], "error")
        self.assertIn("unreachable", data["detail"])

    def test_complete_calls_are_serialized(self):
        state = {"active": 0, "max_active": 0, "calls": 0}
        guard = threading.Lock()

        def auth(argv, timeout=30):
            with guard:
                state["active"] += 1
                state["calls"] += 1
                state["max_active"] = max(state["max_active"],
                                          state["active"])
            time.sleep(0.08)
            with guard:
                state["active"] -= 1
            return _proc(_envelope(AUTH_MISSING_PAYLOAD))

        runner = FakeRunner(auth=auth)
        results = []

        def call():
            results.append(bili_tools.login_complete(
                runner=runner, path="bit-complete"))

        threads = [threading.Thread(target=call) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(3)
        self.assertEqual(len(results), 2)
        self.assertEqual(state["calls"], 2)
        self.assertEqual(state["max_active"], 1)

    def test_not_installed_raises(self):
        with self.assertRaises(bili_tools.NotInstalledError):
            bili_tools.login_complete(path="")


class FoldersTests(unittest.TestCase):
    def test_extracts_folder_aliases(self):
        runner = FakeRunner(business=_proc(_envelope(FOLDERS_PAYLOAD)))
        result = bili_tools.folders(runner=runner, path="bit")
        self.assertEqual([item["media_id"] for item in result["items"]],
                         ["111111", "222222"])
        self.assertEqual(result["items"][0]["title"], "默认收藏夹")
        self.assertEqual(result["items"][0]["count"], 3)
        self.assertEqual(result["items"][1]["title"], "稍后再看备份")
        self.assertIsNone(result["items"][1].get("count"))
        self.assertEqual(runner.calls[0]["argv"],
                         ["bit", "fav", "list", "--json"])

    def test_nested_data_data_items_is_tolerated(self):
        runner = FakeRunner(business=_proc(_envelope(
            {"data": {"items": [{"media_id": "9", "title": "嵌套"}]}})))
        result = bili_tools.folders(runner=runner, path="bit")
        self.assertEqual(result["items"][0]["media_id"], "9")

    def test_missing_list_is_empty_result(self):
        runner = FakeRunner(business=_proc(_envelope({"uid": 1})))
        self.assertEqual(bili_tools.folders(runner=runner, path="bit"),
                         {"items": []})

    def test_not_installed_before_running(self):
        with self.assertRaises(bili_tools.NotInstalledError):
            bili_tools.folders(path="")


class FavContentsTests(unittest.TestCase):
    def test_extracts_items_and_pagination(self):
        runner = FakeRunner(business=_proc(_envelope(FAV_PAYLOAD)))
        result = bili_tools.fav_contents("111111", runner=runner, path="bit",
                                         page=1)
        self.assertEqual(result["media_id"], "111111")
        self.assertEqual(result["page"], 1)
        self.assertTrue(result["has_more"])
        self.assertEqual(result["next_page"], 2)
        items = result["items"]
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0], {
            "bvid": "BV1xx411c7mD",
            "title": "视频A",
            "url": "https://www.bilibili.com/video/BV1xx411c7mD",
            "author": "UP主A",
            "duration": 125,
            "cover": "https://i0.hdslb.com/bfs/a.jpg",
            "pubdate": 1690000000,
        })
        self.assertEqual(items[1]["bvid"], "BV1yy411c7mE")
        self.assertEqual(items[1]["url"],
                         "https://www.bilibili.com/video/BV1yy411c7mE")
        self.assertEqual(items[1]["author"], "UP主B")
        self.assertEqual(items[1]["duration"], 187)
        self.assertEqual(items[1]["pubdate"], 1690000100)
        self.assertEqual(items[2]["author"], "UP主C")
        self.assertEqual(items[2]["duration"], 3723)
        self.assertIsNone(items[2]["cover"])
        self.assertEqual(runner.calls[0]["argv"],
                         ["bit", "fav", "show", "111111", "--page-size", "20",
                          "--json"])

    def test_page_flag_is_forwarded(self):
        runner = FakeRunner(business=_proc(_envelope(FAV_PAYLOAD)))
        bili_tools.fav_contents("111111", runner=runner, path="bit", page=3)
        self.assertEqual(runner.calls[0]["argv"],
                         ["bit", "fav", "show", "111111", "--page", "3",
                          "--page-size", "20", "--json"])

    def test_page_size_flag_is_forwarded(self):
        runner = FakeRunner(business=_proc(_envelope(FAV_PAYLOAD)))
        bili_tools.fav_contents("111111", runner=runner, path="bit", page=2,
                                page_size=5)
        self.assertEqual(runner.calls[0]["argv"],
                         ["bit", "fav", "show", "111111", "--page", "2",
                          "--page-size", "5", "--json"])

    def test_page_size_is_validated(self):
        runner = FakeRunner(business=_proc(_envelope(FAV_PAYLOAD)))
        for value in (0, 21, "abc", 1.5, True):
            with self.subTest(page_size=value):
                with self.assertRaises(ValueError):
                    bili_tools.fav_contents("1", runner=runner, path="bit",
                                            page_size=value)
        for value in (1, 20):
            with self.subTest(page_size=value):
                result = bili_tools.fav_contents("1", runner=runner,
                                                 path="bit", page_size=value)
                self.assertIn("items", result)

    def test_full_page_infers_has_more(self):
        payload = {"items": [{"bvid": "BV1xx411c7mD"},
                             {"bvid": "BV1yy411c7mE"}]}
        runner = FakeRunner(business=_proc(_envelope(payload)))
        full = bili_tools.fav_contents("1", runner=runner, path="bit",
                                       page=1, page_size=2)
        self.assertTrue(full["has_more"])
        self.assertEqual(full["next_page"], 2)
        partial = bili_tools.fav_contents("1", runner=runner, path="bit",
                                          page=1, page_size=3)
        self.assertFalse(partial["has_more"])
        self.assertIsNone(partial["next_page"])

    def test_camel_case_and_total_pagination_are_tolerated(self):
        runner = FakeRunner(business=_proc(_envelope({
            "items": [{"bvid": "BV1xx411c7mD"}],
            "hasMore": True,
        })))
        camel = bili_tools.fav_contents("1", runner=runner, path="bit",
                                        page=4)
        self.assertTrue(camel["has_more"])
        self.assertEqual(camel["next_page"], 5)

        runner = FakeRunner(business=_proc(_envelope({
            "items": [{"bvid": "BV1xx411c7mD"}],
            "total": 3,
        })))
        total = bili_tools.fav_contents("1", runner=runner, path="bit",
                                        page=1)
        self.assertTrue(total["has_more"])
        self.assertEqual(total["next_page"], 2)

    def test_shared_name_is_tolerated(self):
        runner = FakeRunner(business=_proc(_envelope({
            "medias": [{"bvid": "BV1xx411c7mD", "name": "共享标题"}]})))
        result = bili_tools.fav_contents("1", runner=runner, path="bit")
        self.assertEqual(result["items"][0]["title"], "共享标题")
        self.assertFalse(result["has_more"])
        self.assertIsNone(result["next_page"])

    def test_page_defaults_to_next_page_when_absent(self):
        runner = FakeRunner(business=_proc(_envelope({
            "items": [{"bvid": "BV1xx411c7mD"}], "has_more": True})))
        result = bili_tools.fav_contents("1", runner=runner, path="bit",
                                         page=2)
        self.assertEqual(result["next_page"], 3)

    def test_entries_without_identity_are_skipped(self):
        runner = FakeRunner(business=_proc(_envelope({
            "items": [{"title": ""}, {"title": "只有标题"}]})))
        result = bili_tools.fav_contents("1", runner=runner, path="bit")
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["title"], "只有标题")
        self.assertEqual(result["items"][0]["bvid"], "")
        self.assertEqual(result["items"][0]["url"], "")

    def test_nested_media_object_is_tolerated(self):
        runner = FakeRunner(business=_proc(_envelope({
            "items": [{"media": {"bvid": "BV1nn411c7mN",
                                 "title": "嵌套条目",
                                 "duration": 45}}],
            "has_more": False,
        })))
        result = bili_tools.fav_contents("1", runner=runner, path="bit")
        item = result["items"][0]
        self.assertEqual(item["bvid"], "BV1nn411c7mN")
        self.assertEqual(item["title"], "嵌套条目")
        self.assertEqual(item["duration"], 45)
        self.assertEqual(item["url"],
                         "https://www.bilibili.com/video/BV1nn411c7mN")

    def test_invalid_arguments(self):
        for value in ("", "   ", None):
            with self.subTest(media_id=value):
                with self.assertRaises(ValueError):
                    bili_tools.fav_contents(value, path="bit")
        for value in (0, -1, "abc", 1.5, True):
            with self.subTest(page=value):
                with self.assertRaises(ValueError):
                    bili_tools.fav_contents("1", path="bit", page=value)


class OwnVideosTests(unittest.TestCase):
    def test_extracts_vlist_and_page_pagination(self):
        runner = FakeRunner(business=_proc(_envelope(OWN_VIDEOS_PAYLOAD)))
        result = bili_tools.own_videos(runner=runner, path="bit")
        self.assertEqual(runner.calls[0]["argv"],
                         ["bit", "user", "videos", "--page", "1",
                          "--page-size", "20", "--json"],
                         "uid 为空时不得传 USER 参数")
        self.assertEqual(result["total"], 5)
        self.assertEqual(result["page"], 1)
        self.assertTrue(result["has_more"])
        self.assertEqual(result["next_page"], 2)
        items = result["items"]
        self.assertEqual([item["bvid"] for item in items],
                         ["BV1oo411c7mO", "BV1pp411c7mP"],
                         "只能读取 data.list.vlist，不能误取 slist")
        self.assertEqual(items[0], {
            "bvid": "BV1oo411c7mO",
            "title": "我的作品A",
            "url": "https://www.bilibili.com/video/BV1oo411c7mO",
            "author": "我自己",
            "duration": 310,
            "cover": "https://i0.hdslb.com/bfs/own-a.jpg",
            "pubdate": 1690000400,
        })
        self.assertEqual(items[1]["duration"], 61)
        self.assertEqual(items[1]["url"],
                         "https://www.bilibili.com/video/BV1pp411c7mP")

    def test_uid_and_paging_flags_are_forwarded(self):
        runner = FakeRunner(business=_proc(_envelope(OWN_VIDEOS_PAYLOAD)))
        result = bili_tools.own_videos("123456", page=2, page_size=2,
                                       runner=runner, path="bit")
        self.assertEqual(runner.calls[0]["argv"],
                         ["bit", "user", "videos", "123456", "--page", "2",
                          "--page-size", "2", "--json"])
        self.assertEqual(result["page"], 2)

    def test_blank_uid_is_omitted(self):
        runner = FakeRunner(business=_proc(_envelope(OWN_VIDEOS_PAYLOAD)))
        bili_tools.own_videos("   ", runner=runner, path="bit")
        self.assertEqual(runner.calls[0]["argv"][:4],
                         ["bit", "user", "videos", "--page"])

    def test_last_page_has_no_more(self):
        payload = {
            "list": {"vlist": [{"bvid": "BV1oo411c7mO"}]},
            "page": {"count": 5, "pn": 3, "ps": 2},
        }
        runner = FakeRunner(business=_proc(_envelope(payload)))
        result = bili_tools.own_videos(runner=runner, path="bit", page=3,
                                       page_size=2)
        self.assertEqual(result["page"], 3)
        self.assertFalse(result["has_more"])
        self.assertIsNone(result["next_page"])
        self.assertEqual(result["total"], 5)

    def test_missing_page_node_falls_back_to_full_page_inference(self):
        payload = {"list": {"vlist": [{"bvid": "BV1aa411c7mA"},
                                     {"bvid": "BV1bb411c7mB"}]}}
        runner = FakeRunner(business=_proc(_envelope(payload)))
        result = bili_tools.own_videos(runner=runner, path="bit", page=1,
                                       page_size=2)
        self.assertTrue(result["has_more"])
        self.assertEqual(result["next_page"], 2)
        self.assertIsNone(result["total"])

    def test_page_and_page_size_are_validated(self):
        runner = FakeRunner(business=_proc(_envelope(OWN_VIDEOS_PAYLOAD)))
        for value in (0, -1, "abc", 1.5, True):
            with self.subTest(page=value):
                with self.assertRaises(ValueError):
                    bili_tools.own_videos(path="bit", runner=runner,
                                          page=value)
        for value in (0, 51, -1, "abc", 1.5, True):
            with self.subTest(page_size=value):
                with self.assertRaises(ValueError):
                    bili_tools.own_videos(path="bit", runner=runner,
                                          page_size=value)
        result = bili_tools.own_videos(path="bit", runner=runner,
                                       page_size=50)
        self.assertIn("items", result)


class HistoryTests(unittest.TestCase):
    def test_extracts_history_aliases(self):
        runner = FakeRunner(business=_proc(_envelope(HISTORY_PAYLOAD)))
        result = bili_tools.history(runner=runner, path="bit", limit=5)
        self.assertEqual(result["limit"], 5)
        self.assertFalse(result["has_more"])
        items = result["items"]
        self.assertEqual(items[0]["bvid"], "BV1hh411c7mH")
        self.assertEqual(items[1]["bvid"], "BV1ii411c7mI")
        self.assertEqual(items[1]["title"], "历史B")
        self.assertEqual(items[1]["author"], "UP主I")
        self.assertEqual(runner.calls[0]["argv"],
                         ["bit", "history", "list", "--limit", "5",
                          "-c", "archive", "--json"])

    def test_default_limit(self):
        runner = FakeRunner(business=_proc(_envelope(HISTORY_PAYLOAD)))
        result = bili_tools.history(runner=runner, path="bit")
        self.assertEqual(result["limit"], 30)
        self.assertIn("--limit", runner.calls[0]["argv"])
        self.assertIn("30", runner.calls[0]["argv"])

    def test_invalid_limit(self):
        for value in (0, 101, -3, "abc", 1.5, True):
            with self.subTest(limit=value):
                with self.assertRaises(ValueError):
                    bili_tools.history(path="bit", limit=value)


class LaterTests(unittest.TestCase):
    def test_extracts_later_items(self):
        runner = FakeRunner(business=_proc(_envelope(LATER_PAYLOAD)))
        result = bili_tools.later(runner=runner, path="bit")
        self.assertEqual(result["items"][0]["bvid"], "BV1ll411c7mL")
        self.assertEqual(result["items"][0]["title"], "稍后A")
        self.assertEqual(runner.calls[0]["argv"],
                         ["bit", "later", "list", "--json"])

    def test_missing_list_is_empty(self):
        runner = FakeRunner(business=_proc(_envelope({})))
        self.assertEqual(bili_tools.later(runner=runner, path="bit"),
                         {"items": []})

    def test_watch_later_key_is_tolerated(self):
        runner = FakeRunner(business=_proc(_envelope(
            {"watch_later": [{"bvid": "BV1ww411c7mW", "title": "别名"}]})))
        result = bili_tools.later(runner=runner, path="bit")
        self.assertEqual(result["items"][0]["bvid"], "BV1ww411c7mW")


class ResolveTests(unittest.TestCase):
    def test_resolves_single_item(self):
        runner = FakeRunner(business=_proc(_envelope(RESOLVE_PAYLOAD)))
        result = bili_tools.resolve("BV1rr411c7mR", runner=runner, path="bit")
        self.assertEqual(result["item"]["bvid"], "BV1rr411c7mR")
        self.assertEqual(result["item"]["title"], "解析标题")
        self.assertEqual(result["item"]["author"], "UP主R")
        self.assertEqual(result["item"]["duration"], 300)
        self.assertEqual(runner.calls[0]["argv"],
                         ["bit", "resolve", "BV1rr411c7mR", "--json"])

    def test_resolve_list_payload_takes_first(self):
        runner = FakeRunner(business=_proc(_envelope(
            {"items": [{"bvid": "BV1a"}, {"bvid": "BV1b"}]})))
        result = bili_tools.resolve("https://b23.tv/abc", runner=runner,
                                    path="bit")
        self.assertEqual(result["item"]["bvid"], "BV1a")

    def test_resolve_without_recognizable_item_is_error(self):
        runner = FakeRunner(business=_proc(_envelope({})))
        with self.assertRaises(bili_tools.BiliCliError) as caught:
            bili_tools.resolve("BV1xx411c7mD", runner=runner, path="bit")
        self.assertIn("解析", str(caught.exception))

    def test_empty_text_is_value_error(self):
        for value in ("", "   ", None):
            with self.subTest(text=value):
                with self.assertRaises(ValueError):
                    bili_tools.resolve(value, path="bit")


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
        self.temp = tempfile.TemporaryDirectory(prefix="bili-tools-api-")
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


class BiliStatusEndpointTests(_ApiBase):
    def test_requires_app_token(self):
        status, _ = self._get("/api/bili/status", authorized=False)
        self.assertEqual(status, 403)

    def test_returns_contract_payload(self):
        expected = {"installed": True, "logged_in": True,
                    "cli_version": "0.4.2", "uid": "1", "hint": "B站通道可用"}
        with mock.patch.object(bili_tools, "status",
                               return_value=expected) as called:
            status, payload = self._get("/api/bili/status")
        self.assertEqual(status, 200)
        self.assertEqual(payload, expected)
        called.assert_called_once_with(data_dir=main._data_dir())


class BiliFoldersEndpointTests(_ApiBase):
    def test_requires_app_token(self):
        status, _ = self._get("/api/bili/folders", authorized=False)
        self.assertEqual(status, 403)

    def test_returns_items(self):
        expected = {"items": [{"media_id": "111111",
                               "title": "默认收藏夹"}]}
        with mock.patch.object(bili_tools, "folders",
                               return_value=expected) as called:
            status, payload = self._get("/api/bili/folders")
        self.assertEqual(status, 200)
        self.assertEqual(payload, expected)
        called.assert_called_once_with()

    def test_not_installed_is_503_with_install_hint(self):
        with mock.patch.object(
                bili_tools, "folders",
                side_effect=bili_tools.NotInstalledError(
                    bili_tools.INSTALL_HINT)):
            status, payload = self._get("/api/bili/folders")
        self.assertEqual(status, 503)
        self.assertIn("winget install QwerProg.bili-tools",
                      payload["detail"])

    def test_auth_required_is_503_with_login_hint(self):
        with mock.patch.object(
                bili_tools, "folders",
                side_effect=bili_tools.AuthRequiredError(
                    bili_tools.LOGIN_HINT)):
            status, payload = self._get("/api/bili/folders")
        self.assertEqual(status, 503)
        self.assertIn("bit auth login", payload["detail"])

    def test_cli_failure_is_502(self):
        with mock.patch.object(
                bili_tools, "folders",
                side_effect=bili_tools.BiliCliError("bit 调用失败")):
            status, payload = self._get("/api/bili/folders")
        self.assertEqual(status, 502)
        self.assertIn("bit 调用失败", payload["detail"])


class BiliFavEndpointTests(_ApiBase):
    def test_requires_app_token(self):
        status, _ = self._get("/api/bili/fav", b"media_id=1",
                              authorized=False)
        self.assertEqual(status, 403)

    def test_defaults_to_page_one(self):
        expected = {"media_id": "111111", "page": 1, "items": [],
                    "has_more": False, "next_page": None}
        with mock.patch.object(bili_tools, "fav_contents",
                               return_value=expected) as called:
            status, payload = self._get("/api/bili/fav", b"media_id=111111")
        self.assertEqual(status, 200)
        self.assertEqual(payload, expected)
        called.assert_called_once_with("111111", page=1)

    def test_forwards_page(self):
        with mock.patch.object(bili_tools, "fav_contents",
                               return_value={"items": []}) as called:
            status, _ = self._get(
                "/api/bili/fav", b"media_id=111111&page=3")
        self.assertEqual(status, 200)
        called.assert_called_once_with("111111", page=3)

    def test_missing_or_blank_media_id_is_400_without_cli_call(self):
        for query in (b"", b"media_id=", b"media_id=%20%20"):
            with self.subTest(query=query):
                with mock.patch.object(bili_tools, "fav_contents") as called:
                    status, payload = self._get("/api/bili/fav", query)
                self.assertEqual(status, 400)
                self.assertIn("media_id", payload["detail"])
                called.assert_not_called()

    def test_invalid_page_is_400_without_cli_call(self):
        for value in (b"abc", b"0", b"-1", b"1.5"):
            with self.subTest(page=value):
                with mock.patch.object(bili_tools, "fav_contents") as called:
                    status, payload = self._get(
                        "/api/bili/fav", b"media_id=1&page=" + value)
                self.assertEqual(status, 400)
                self.assertIn("page", payload["detail"])
                called.assert_not_called()

    def test_error_mapping(self):
        cases = (
            (bili_tools.NotInstalledError("请先安装"), 503),
            (bili_tools.AuthRequiredError("请登录"), 503),
            (bili_tools.BiliCliError("执行失败"), 502),
        )
        for error, code in cases:
            with self.subTest(error=type(error).__name__):
                with mock.patch.object(bili_tools, "fav_contents",
                                       side_effect=error):
                    status, payload = self._get(
                        "/api/bili/fav", b"media_id=111111")
                self.assertEqual(status, code)
                self.assertIn(str(error), payload["detail"])


class BiliHistoryEndpointTests(_ApiBase):
    def test_requires_app_token(self):
        status, _ = self._get("/api/bili/history", authorized=False)
        self.assertEqual(status, 403)

    def test_defaults_to_thirty(self):
        with mock.patch.object(bili_tools, "history",
                               return_value={"items": []}) as called:
            status, _ = self._get("/api/bili/history")
        self.assertEqual(status, 200)
        called.assert_called_once_with(30)

    def test_forwards_limit(self):
        with mock.patch.object(bili_tools, "history",
                               return_value={"items": []}) as called:
            status, _ = self._get("/api/bili/history", b"limit=5")
        self.assertEqual(status, 200)
        called.assert_called_once_with(5)

    def test_invalid_limit_is_400_without_cli_call(self):
        for value in (b"0", b"101", b"abc", b"-1", b"1.5"):
            with self.subTest(limit=value):
                with mock.patch.object(bili_tools, "history") as called:
                    status, payload = self._get(
                        "/api/bili/history", b"limit=" + value)
                self.assertEqual(status, 400)
                self.assertIn("limit", payload["detail"])
                called.assert_not_called()

    def test_error_mapping(self):
        for error, code in (
                (bili_tools.NotInstalledError("请先安装"), 503),
                (bili_tools.AuthRequiredError("请登录"), 503),
                (bili_tools.BiliCliError("执行失败"), 502)):
            with self.subTest(error=type(error).__name__):
                with mock.patch.object(bili_tools, "history",
                                       side_effect=error):
                    status, _ = self._get("/api/bili/history")
                self.assertEqual(status, code)


class BiliLaterEndpointTests(_ApiBase):
    def test_requires_app_token(self):
        status, _ = self._get("/api/bili/later", authorized=False)
        self.assertEqual(status, 403)

    def test_returns_items(self):
        with mock.patch.object(bili_tools, "later",
                               return_value={"items": []}) as called:
            status, payload = self._get("/api/bili/later")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"items": []})
        called.assert_called_once_with()

    def test_error_mapping(self):
        for error, code in (
                (bili_tools.NotInstalledError("请先安装"), 503),
                (bili_tools.AuthRequiredError("请登录"), 503),
                (bili_tools.BiliCliError("执行失败"), 502)):
            with self.subTest(error=type(error).__name__):
                with mock.patch.object(bili_tools, "later",
                                       side_effect=error):
                    status, _ = self._get("/api/bili/later")
                self.assertEqual(status, code)


class BiliResolveEndpointTests(_ApiBase):
    def test_requires_app_token(self):
        status, _ = self._get("/api/bili/resolve", b"text=BV1xx",
                              authorized=False)
        self.assertEqual(status, 403)

    def test_forwards_text(self):
        expected = {"item": {"bvid": "BV1xx", "title": "标题",
                             "url": "https://www.bilibili.com/video/BV1xx",
                             "author": "", "duration": None}}
        with mock.patch.object(bili_tools, "resolve",
                               return_value=expected) as called:
            status, payload = self._get(
                "/api/bili/resolve", b"text=https%3A%2F%2Fb23.tv%2Fabc")
        self.assertEqual(status, 200)
        self.assertEqual(payload, expected)
        called.assert_called_once_with("https://b23.tv/abc")

    def test_missing_or_blank_text_is_400_without_cli_call(self):
        for query in (b"", b"text=", b"text=%20%20"):
            with self.subTest(query=query):
                with mock.patch.object(bili_tools, "resolve") as called:
                    status, payload = self._get("/api/bili/resolve", query)
                self.assertEqual(status, 400)
                self.assertIn("text", payload["detail"])
                called.assert_not_called()

    def test_error_mapping(self):
        for error, code in (
                (bili_tools.NotInstalledError("请先安装"), 503),
                (bili_tools.AuthRequiredError("请登录"), 503),
                (bili_tools.BiliCliError("执行失败"), 502)):
            with self.subTest(error=type(error).__name__):
                with mock.patch.object(bili_tools, "resolve",
                                       side_effect=error):
                    status, _ = self._get("/api/bili/resolve", b"text=BV1xx")
                self.assertEqual(status, code)


class BiliLogoutEndpointTests(_ApiBase):
    def test_requires_app_token(self):
        status, _ = self._post("/api/bili/logout", authorized=False)
        self.assertEqual(status, 403)

    def test_returns_ok(self):
        with mock.patch.object(bili_tools, "logout",
                               return_value={"ok": True}) as called:
            status, payload = self._post("/api/bili/logout")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"ok": True})
        called.assert_called_once_with()

    def test_error_mapping(self):
        for error, code in (
                (bili_tools.NotInstalledError("请先安装"), 503),
                (bili_tools.BiliCliError("退出失败"), 502)):
            with self.subTest(error=type(error).__name__):
                with mock.patch.object(bili_tools, "logout",
                                       side_effect=error):
                    status, payload = self._post("/api/bili/logout")
                self.assertEqual(status, code)
                self.assertIn(str(error), payload["detail"])


class BiliLoginEndpointTests(_ApiBase):
    def test_begin_requires_app_token(self):
        status, _ = self._post("/api/bili/login/begin", authorized=False)
        self.assertEqual(status, 403)

    def test_complete_requires_app_token(self):
        status, _ = self._get("/api/bili/login/complete", authorized=False)
        self.assertEqual(status, 403)

    def test_begin_returns_pending_payload(self):
        expected = {"state": "pending", "qr_data_url": PNG_DATA_URL,
                    "qr_image_path": "C:\\qr\\qrcode.png",
                    "expires_at": "2026-12-05T12:00:00Z",
                    "retry_after_seconds": 2}
        with mock.patch.object(bili_tools, "login_begin",
                               return_value=expected) as called:
            status, payload = self._post("/api/bili/login/begin")
        self.assertEqual(status, 200)
        self.assertEqual(payload, expected)
        called.assert_called_once_with()

    def test_begin_returns_logged_in(self):
        with mock.patch.object(bili_tools, "login_begin",
                               return_value={"state": "logged_in"}):
            status, payload = self._post("/api/bili/login/begin")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"state": "logged_in"})

    def test_complete_passthrough_four_states(self):
        cases = (
            {"state": "logged_in", "detail": "登录成功"},
            {"state": "pending", "detail": "等待扫码确认",
             "retry_after_seconds": 2},
            {"state": "expired", "detail": "二维码已过期"},
            {"state": "error", "detail": "登录进程已退出"},
        )
        for expected in cases:
            with self.subTest(state=expected["state"]):
                with mock.patch.object(bili_tools, "login_complete",
                                       return_value=expected):
                    status, payload = self._get("/api/bili/login/complete")
                self.assertEqual(status, 200)
                self.assertEqual(payload, expected)

    def test_error_mapping(self):
        for target, method, path in (
                ("login_begin", "POST", "/api/bili/login/begin"),
                ("login_complete", "GET", "/api/bili/login/complete")):
            for error, code in (
                    (bili_tools.NotInstalledError("请先安装"), 503),
                    (bili_tools.IncompatibleCliError(
                        bili_tools.INCOMPATIBLE_HINT), 503),
                    (bili_tools.BiliCliError("执行失败"), 502)):
                with self.subTest(target=target, error=type(error).__name__):
                    with mock.patch.object(bili_tools, target,
                                           side_effect=error):
                        status, payload = self._request(method, path)
                    self.assertEqual(status, code)
                    self.assertIn(str(error), payload["detail"])


class BiliIncompatibleEndpointTests(_ApiBase):
    def test_channel_endpoints_return_503_with_chinese_hint(self):
        cases = (
            ("GET", "/api/bili/folders", "folders", b""),
            ("GET", "/api/bili/fav", "fav_contents", b"media_id=1"),
            ("GET", "/api/bili/history", "history", b""),
            ("GET", "/api/bili/later", "later", b""),
            ("GET", "/api/bili/resolve", "resolve", b"text=BV1xx"),
        )
        for method, path, name, query in cases:
            with self.subTest(path=path):
                with mock.patch.object(
                        bili_tools, name,
                        side_effect=bili_tools.IncompatibleCliError(
                            bili_tools.INCOMPATIBLE_HINT)):
                    status, payload = self._request(method, path,
                                                    query_string=query)
                self.assertEqual(status, 503)
                self.assertIn("大版本不兼容", payload["detail"])
                self.assertIn("手动粘贴链接导入不受影响", payload["detail"])


if __name__ == "__main__":
    unittest.main()


class RealEnvelopeRegressionTests(unittest.TestCase):
    """按 bit 真实返回补的回归：顶层数组、history.bvid、URI 与作者字段。"""

    def test_history_bare_array_is_accepted(self):
        payload = [{
            "author_face": "https://i2.hdslb.com/x.jpg",
            "author_name": "凌翼R",
            "cover": "http://i1.hdslb.com/c.jpg",
            "duration": 40,
            "history": {"business": "archive", "bvid": "BV1vP1yz7EEG",
                        "part": "重装快拆机构演示"},
            "title": " ignored ",
            "uri": "bilibili://video/117700290413931",
            "view_at": 1796061201,
        }]
        runner = FakeRunner(business=_proc(payload))
        result = bili_tools.history(2, runner=runner, path="bit")
        self.assertEqual(len(result["items"]), 1)
        item = result["items"][0]
        self.assertEqual(item["bvid"], "BV1vP1yz7EEG")
        self.assertEqual(item["url"],
                         "https://www.bilibili.com/video/BV1vP1yz7EEG")
        self.assertEqual(item["author"], "凌翼R")
        self.assertEqual(item["pubdate"], 1796061201)

    def test_fav_bilibili_scheme_url_becomes_https(self):
        payload = {"has_more": True, "info": {}, "medias": [
            {"bvid": "BV1XdHT6eEg6", "title": "T",
             "url": "bilibili://video/117496631921636",
             "author_name": "P1nkDog", "duration": 734}]}
        runner = FakeRunner(business=_proc(payload))
        result = bili_tools.fav_contents("1", 1, 1, runner=runner, path="bit")
        self.assertEqual(result["items"][0]["url"],
                         "https://www.bilibili.com/video/BV1XdHT6eEg6")
        self.assertEqual(result["items"][0]["author"], "P1nkDog")


class OwnVideosTopLevelEnvelopeTests(unittest.TestCase):
    """bit user videos 顶层无 data 信封时仍能取到作品与分页。"""

    def test_top_level_list_vlist_is_parsed(self):
        payload = {
            "episodic_button": {},
            "gaia_data": None,
            "gaia_res_type": 0,
            "is_risk": False,
            "list": {"slist": [], "tlist": {},
                     "vlist": [{"aid": 117155165114096,
                                "author": "皓南电子", "bvid": "BV1FChG6nEvo",
                                "created": 1787646226, "length": "00:59",
                                "pic": "http://i2.hdslb.com/p.jpg",
                                "title": "光剑plus肩键微动改装教程"}]},
            "page": {"count": 6, "pn": 1, "ps": 2},
        }
        runner = FakeRunner(business=_proc(payload))
        result = bili_tools.own_videos(page_size=2, runner=runner, path="bit")
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["total"], 6)
        self.assertTrue(result["has_more"])
        self.assertEqual(result["next_page"], 2)
        self.assertEqual(result["items"][0]["author"], "皓南电子")
        self.assertEqual(result["items"][0]["url"],
                         "https://www.bilibili.com/video/BV1FChG6nEvo")
