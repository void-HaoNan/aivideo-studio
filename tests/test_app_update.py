# -*- coding: utf-8 -*-
"""应用自更新回归：版本比较/release 解析/检查缓存/下载安装状态机。
网络与子进程全部注入替身，不联网、不真正安装。"""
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

    def test_rate_limit_error_is_friendly_chinese(self):
        def limited():
            raise _http_error(403)

        result = app_update.check_update("2.0.6", fetcher=limited, now=lambda: 1000.0)
        self.assertIn("限流", result["error"])
        self.assertIn("403", result["error"])
        self.assertIn("稍后重试", result["error"])

    def test_error_backoff_avoids_hammering(self):
        calls = []

        def boom():
            calls.append(1)
            raise OSError("network down")

        app_update.check_update("2.0.6", fetcher=boom, now=lambda: 1000.0)
        again = app_update.check_update("2.0.6", force=True, fetcher=boom,
                                        now=lambda: 1030.0)
        self.assertEqual(len(calls), 1, "失败退避期内不得重复请求（含 force）")
        self.assertIn("network down", again["error"])
        app_update.check_update("2.0.6", force=True, fetcher=boom,
                                now=lambda: 1061.0)
        self.assertEqual(len(calls), 2, "退避期过后应允许重试")

    def test_success_clears_error_backoff(self):
        def boom():
            raise OSError("network down")

        app_update.check_update("2.0.6", fetcher=boom, now=lambda: 1000.0)
        result = app_update.check_update("2.0.6", force=True,
                                         fetcher=lambda: _release(),
                                         now=lambda: 1061.0)
        self.assertTrue(result["update_available"])
        self.assertEqual(result["error"], "")


def _http_error(code, msg="rate limit exceeded"):
    import urllib.error
    return urllib.error.HTTPError("https://api.github.com/x", code, msg, None, None)


class _PageResponse:
    def __init__(self, url):
        self._url = url

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _HeadResponse:
    def __init__(self, size):
        self.headers = {"Content-Length": str(size)}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FetchFallbackTest(unittest.TestCase):
    """API 限流（403/429）时自动改走 github.com 网页通道，不占 API 配额。"""

    def test_api_ok_does_not_touch_page_channel(self):
        import io
        payload = json.dumps(_release()).encode("utf-8")
        with mock.patch.object(app_update.urllib.request, "urlopen",
                               return_value=io.BytesIO(payload)) as opened:
            result = app_update.fetch_latest()
        self.assertEqual(result["tag_name"], "v2.0.7")
        self.assertEqual(opened.call_count, 1)

    def test_api_403_falls_back_to_page_channel(self):
        tag_url = "https://github.com/void-HaoNan/aivideo-studio/releases/tag/v2.1.0"
        effects = [_http_error(403), _PageResponse(tag_url), _HeadResponse(1427540474)]
        with mock.patch.object(app_update.urllib.request, "urlopen",
                               side_effect=effects):
            result = app_update.fetch_latest()
        self.assertEqual(result["tag_name"], "v2.1.0")
        self.assertEqual(result["html_url"], tag_url)
        asset = result["assets"][0]
        self.assertEqual(asset["name"], "AIVideoStudio-Setup-2.1.0.exe")
        self.assertEqual(asset["size"], 1427540474)
        self.assertIn("/releases/download/v2.1.0/", asset["browser_download_url"])

    def test_both_channels_fail_raises_original_api_error(self):
        with mock.patch.object(app_update.urllib.request, "urlopen",
                               side_effect=_http_error(403)):
            with self.assertRaises(app_update.urllib.error.HTTPError) as caught:
                app_update.fetch_latest()
        self.assertEqual(caught.exception.code, 403)

    def test_connection_error_does_not_try_page_channel(self):
        with mock.patch.object(app_update.urllib.request, "urlopen",
                               side_effect=OSError("network down")) as opened:
            with self.assertRaises(OSError):
                app_update.fetch_latest()
        self.assertEqual(opened.call_count, 1)


class PageChannelTest(unittest.TestCase):
    def test_parses_tag_asset_and_size(self):
        tag_url = "https://github.com/void-HaoNan/aivideo-studio/releases/tag/v2.2.0"

        def opener(req, timeout=None):
            if req.get_method() == "HEAD":
                return _HeadResponse(123)
            return _PageResponse(tag_url)

        result = app_update.fetch_latest_page(opener=opener)
        info = app_update.parse_release(result, "2.1.0")
        self.assertTrue(info["update_available"])
        self.assertEqual(info["latest"], "2.2.0")
        self.assertEqual(info["asset_size"], 123)

    def test_head_404_means_missing_asset(self):
        tag_url = "https://github.com/void-HaoNan/aivideo-studio/releases/tag/v2.2.0"

        def opener(req, timeout=None):
            if req.get_method() == "HEAD":
                raise _http_error(404, "Not Found")
            return _PageResponse(tag_url)

        result = app_update.fetch_latest_page(opener=opener)
        info = app_update.parse_release(result, "2.1.0")
        self.assertFalse(info["update_available"])
        self.assertEqual(info["asset_url"], "")

    def test_head_other_error_keeps_asset_with_unknown_size(self):
        tag_url = "https://github.com/void-HaoNan/aivideo-studio/releases/tag/v2.2.0"

        def opener(req, timeout=None):
            if req.get_method() == "HEAD":
                raise OSError("head failed")
            return _PageResponse(tag_url)

        result = app_update.fetch_latest_page(opener=opener)
        self.assertEqual(result["assets"][0]["size"], 0)

    def test_no_tag_in_final_url_raises(self):
        def opener(req, timeout=None):
            return _PageResponse("https://github.com/void-HaoNan/aivideo-studio/releases")

        with self.assertRaises(ValueError):
            app_update.fetch_latest_page(opener=opener)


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
        # 等待下载线程结束（夹具约 1.4GB，磁盘慢时需更长窗口）
        for _ in range(2000):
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

    def test_patch_asset_preferred_when_gpu_runtime_exists_and_same_minor(self):
        import hashlib
        import zipfile

        release = {
            "tag_name": "v2.1.4",
            "html_url": "https://example.com/release",
            "published_at": "2027-01-02T00:00:00Z",
            "assets": [
                {"name": "AIVideoStudio-Setup-2.1.4.exe",
                 "browser_download_url": "https://example.com/setup.exe",
                 "size": 1400000000},
                {"name": "AIVideoStudio-Patch-2.1.4.zip",
                 "browser_download_url": "https://example.com/patch.zip",
                 "size": 27000000},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "_internal", "nvidia"), exist_ok=True)
            self.assertTrue(app_update._can_use_patch("2.1.4", "2.1.3", frozen=True, install_dir=tmp))
            self.assertFalse(app_update._can_use_patch("2.2.0", "2.1.3", frozen=True, install_dir=tmp))
            info_patch = app_update.parse_release(release, "2.1.3", prefer_patch=True)
            self.assertEqual(info_patch["update_mode"], "patch")
            self.assertEqual(info_patch["asset_name"], "AIVideoStudio-Patch-2.1.4.zip")

            # 缺失 GPU 运行库底座时自动回退完整安装器
            empty_dir = os.path.join(tmp, "cpu_only")
            os.makedirs(os.path.join(empty_dir, "_internal"), exist_ok=True)
            self.assertFalse(app_update._can_use_patch("2.1.4", "2.1.3", frozen=True, install_dir=empty_dir))
            info_full = app_update.parse_release(release, "2.1.3", prefer_patch=False)
            self.assertEqual(info_full["update_mode"], "full")
            self.assertEqual(info_full["asset_name"], "AIVideoStudio-Setup-2.1.4.exe")

            # 验证补丁包 SHA-256 校验与解压
            zip_path = os.path.join(tmp, "AIVideoStudio-Patch-2.1.4.zip")
            raw = b"updated-web-content"
            manifest = {
                "version": "2.1.4",
                "files": [{"path": "_internal/web/app.js", "size": len(raw),
                           "sha256": hashlib.sha256(raw).hexdigest()}],
            }
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("patch-manifest.json", json.dumps(manifest))
                zf.writestr("payload/_internal/web/app.js", raw)
            payload_dir = app_update._extract_and_verify_patch(zip_path, os.path.join(tmp, "stage"))
            with open(os.path.join(payload_dir, "_internal", "web", "app.js"), "rb") as fh:
                self.assertEqual(fh.read(), raw)

    def test_local_model_status_endpoint_returns_ready_flag(self):
        with mock.patch.object(self.main.model_manager, "local_transcription_model_status",
                               return_value={"ready": True, "model": "large-v3-turbo",
                                             "repo": "r", "path": "/tmp/m", "size_bytes": 1600}):
            res = self.main.local_model_status()
        self.assertTrue(res["installed"])
        self.assertTrue(res["ready"])
        self.assertEqual(res["model"], "large-v3-turbo")
        self.assertIn("progress", res)


if __name__ == "__main__":
    unittest.main()
