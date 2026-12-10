# -*- coding: utf-8 -*-
"""应用自更新回归：版本比较/release 解析/检查缓存/下载安装状态机。
网络与子进程全部注入替身，不联网、不真正安装。"""
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import app_update


def _release(tag="v2.0.7", asset=True, size=1411533421):
    assets = []
    if asset:
        assets.append({"name": "AIVideoStudio-Setup-2.0.7.exe",
                       "browser_download_url": "https://example.com/setup.exe",
                       "size": size})
    return {"tag_name": tag, "html_url": "https://example.com/release",
            "published_at": "2026-12-09T00:00:00Z", "assets": assets}


class VersionTest(unittest.TestCase):
    def test_parse_version_handles_v_prefix(self):
        self.assertEqual(app_update.parse_version("v2.0.7"), (2, 0, 7))
        self.assertEqual(app_update.parse_version("2.10.0"), (2, 10, 0))
        self.assertIsNone(app_update.parse_version("abc"))

    def test_is_newer_semver(self):
        self.assertTrue(app_update.is_newer("2.0.7", "2.0.6"))
        self.assertTrue(app_update.is_newer("2.1.0", "2.0.9"))
        self.assertFalse(app_update.is_newer("2.0.6", "2.0.6"))
        self.assertFalse(app_update.is_newer("2.0.5", "2.0.6"))
        self.assertFalse(app_update.is_newer("bad", "2.0.6"))


class ParseReleaseTest(unittest.TestCase):
    def test_picks_setup_asset_and_flags_update(self):
        info = app_update.parse_release(_release(), "2.0.6")
        self.assertTrue(info["update_available"])
        self.assertEqual(info["latest"], "2.0.7")
        self.assertEqual(info["asset_url"], "https://example.com/setup.exe")
        self.assertEqual(info["asset_size"], 1411533421)

    def test_same_version_not_available(self):
        info = app_update.parse_release(_release(tag="v2.0.6"), "2.0.6")
        self.assertFalse(info["update_available"])

    def test_missing_asset_not_available(self):
        info = app_update.parse_release(_release(asset=False), "2.0.6")
        self.assertFalse(info["update_available"])
        self.assertEqual(info["asset_url"], "")


class CheckUpdateTest(unittest.TestCase):
    def setUp(self):
        app_update.reset_check_cache()
        self.addCleanup(app_update.reset_check_cache)

    def test_check_uses_fetcher_and_caches(self):
        calls = []

        def fetcher():
            calls.append(1)
            return _release()

        first = app_update.check_update("2.0.6", fetcher=fetcher, now=lambda: 1000.0)
        self.assertTrue(first["update_available"])
        self.assertFalse(first["cached"])
        second = app_update.check_update("2.0.6", fetcher=fetcher, now=lambda: 1001.0)
        self.assertTrue(second["cached"])
        self.assertEqual(len(calls), 1, "TTL 内不得重复请求")

    def test_force_bypasses_cache(self):
        calls = []

        def fetcher():
            calls.append(1)
            return _release()

        app_update.check_update("2.0.6", fetcher=fetcher, now=lambda: 1000.0)
        app_update.check_update("2.0.6", force=True, fetcher=fetcher, now=lambda: 1001.0)
        self.assertEqual(len(calls), 2)

    def test_network_failure_keeps_cached_result(self):
        app_update.check_update("2.0.6", fetcher=lambda: _release(), now=lambda: 1000.0)

        def boom():
            raise OSError("network down")

        result = app_update.check_update("2.0.6", force=True, fetcher=boom,
                                         now=lambda: 9999.0)
        self.assertTrue(result["update_available"], "失败应保留上次结果")
        self.assertIn("network down", result["error"])

    def test_network_failure_without_cache_reports_error(self):
        def boom():
            raise OSError("network down")

        result = app_update.check_update("2.0.6", fetcher=boom, now=lambda: 1000.0)
        self.assertFalse(result["update_available"])
        self.assertIn("network down", result["error"])


class DownloadInstallTest(unittest.TestCase):
    def setUp(self):
        app_update.reset_state()
        self.addCleanup(app_update.reset_state)
        self.temp = tempfile.TemporaryDirectory(prefix="app-update-test-")
        self.addCleanup(self.temp.cleanup)

    def _info(self):
        return app_update.parse_release(_release(), "2.0.6")

    def test_download_then_apply(self):
        def fake_opener(url, dest, expected_size):
            with open(dest, "wb") as out:
                out.write(b"x" * expected_size)
            app_update._set(state="ready", downloaded_bytes=expected_size,
                            total_bytes=expected_size, path=dest)

        spawned = []
        info = self._info()
        app_update.start_download(info, base=self.temp.name, opener=fake_opener)
        # 等待下载线程结束
        for _ in range(200):
            if app_update.progress()["state"] in ("ready", "error"):
                break
            import time
            time.sleep(0.01)
        self.assertEqual(app_update.progress()["state"], "ready")
        path = app_update.apply_update(spawn=lambda p, flags: spawned.append((p, flags)),
                                       base=self.temp.name)
        self.assertEqual(len(spawned), 1)
        self.assertIn("/SILENT", spawned[0][1])
        self.assertIn("/CLOSEAPPLICATIONS", spawned[0][1])
        self.assertEqual(app_update.progress()["state"], "done")
        self.assertTrue(os.path.isfile(path))

    def test_apply_before_ready_raises(self):
        with self.assertRaises(ValueError):
            app_update.apply_update(spawn=lambda p, f: None, base=self.temp.name)

    def test_download_without_url_raises(self):
        with self.assertRaises(ValueError):
            app_update.start_download({"asset_url": ""}, base=self.temp.name)

    def test_size_mismatch_marks_error(self):
        # 真实 worker + 替身 urlopen 返回空数据：下载大小不符应判 error。
        info = self._info()
        info["asset_size"] = 100

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n):
                return b""

        with mock.patch.object(app_update.urllib.request, "urlopen",
                               return_value=_Resp()):
            app_update.start_download(info, base=self.temp.name)
            for _ in range(200):
                if app_update.progress()["state"] in ("ready", "error"):
                    break
                import time
                time.sleep(0.01)
        self.assertEqual(app_update.progress()["state"], "error")


class AutoUpdateDueTest(unittest.TestCase):
    def test_due_requires_opt_in_frozen_and_idle(self):
        import main
        base = {"auto_update_enabled": True}
        self.assertTrue(main._auto_update_due(base, frozen=True, active=0))
        self.assertFalse(main._auto_update_due({"auto_update_enabled": False}, True, 0),
                         "未开启不得自动更新")
        self.assertFalse(main._auto_update_due(base, frozen=False, active=0),
                         "源码模式不得自动更新")
        self.assertFalse(main._auto_update_due(base, frozen=True, active=1),
                         "有任务在跑不得自动更新")


class AppUpdateApiTest(unittest.TestCase):
    def setUp(self):
        import main
        self.main = main
        app_update.reset_check_cache()
        app_update.reset_state()
        self.addCleanup(app_update.reset_check_cache)
        self.addCleanup(app_update.reset_state)

    def test_status_reports_version_and_auto_update(self):
        with mock.patch.object(app_update, "check_update",
                               return_value=app_update.parse_release(_release(), "2.0.6")):
            status = self.main.system_app_update()
        self.assertEqual(status["current"], self.main.APP_VERSION)
        self.assertIn("auto_update_enabled", status)
        self.assertIn("progress", status)

    def test_download_rejected_in_source_mode(self):
        with mock.patch.object(self.main.runtime_paths, "is_frozen", return_value=False):
            with self.assertRaises(self.main.HTTPException) as caught:
                self.main.system_app_update_download()
        self.assertEqual(caught.exception.status_code, 400)

    def test_download_rejected_without_update(self):
        with mock.patch.object(self.main.runtime_paths, "is_frozen", return_value=True), \
                mock.patch.object(app_update, "check_update",
                                  return_value=app_update.parse_release(_release(tag="v2.0.6"), "2.0.6")):
            with self.assertRaises(self.main.HTTPException) as caught:
                self.main.system_app_update_download()
        self.assertEqual(caught.exception.status_code, 409)

    def test_install_before_ready_rejected(self):
        with mock.patch.object(self.main.runtime_paths, "is_frozen", return_value=True):
            with self.assertRaises(self.main.HTTPException) as caught:
                self.main.system_app_update_install()
        self.assertEqual(caught.exception.status_code, 409)


if __name__ == "__main__":
    unittest.main()
