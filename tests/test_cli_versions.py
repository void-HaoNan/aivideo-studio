# -*- coding: utf-8 -*-
"""CLI 版本检测、最新版查询、缓存与启动异步检查回归。

全部离线：CLI 版本探测注入 fake runner，最新版查询注入 fake fetcher；
不启动服务、不联网、不调用真实 CLI。
"""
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
import cli_versions
import douyin_official


def _proc(payload, returncode=0):
    return {
        "returncode": returncode,
        "stdout": json.dumps(payload, ensure_ascii=False),
        "stderr": "",
    }


def _text_proc(text, returncode=0):
    return {"returncode": returncode, "stdout": text, "stderr": ""}


class ParseVersionTests(unittest.TestCase):
    def test_parses_plain_and_prefixed_versions(self):
        cases = {
            "1.0.12": (1, 0, 12),
            "v1.0.4": (1, 0, 4),
            "bit 1.0.4": (1, 0, 4),
            "douyin-open-cli 1.0.12\n": (1, 0, 12),
            "1.2": (1, 2, 0),
            "1": (1, 0, 0),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(cli_versions.parse_version(text), expected)

    def test_invalid_versions_return_none(self):
        for value in (None, "", "   ", "latest", "v", 0, []):
            with self.subTest(value=value):
                self.assertIsNone(cli_versions.parse_version(value))


class CompatibilityTests(unittest.TestCase):
    def test_major_one_is_compatible(self):
        for version in ("1.0.0", "1.0.12", "1.9.9"):
            with self.subTest(version=version):
                self.assertTrue(cli_versions.is_compatible(version))

    def test_other_majors_are_incompatible(self):
        for version in ("2.0.0", "0.4.2", "10.1.0"):
            with self.subTest(version=version):
                self.assertFalse(cli_versions.is_compatible(version))

    def test_unknown_version_does_not_block(self):
        for version in (None, "", "unknown"):
            with self.subTest(version=version):
                self.assertTrue(cli_versions.is_compatible(version))

    def test_supported_major_constant(self):
        self.assertEqual(tuple(cli_versions.SUPPORTED_MAJOR), (1,))


class UpdateComparisonTests(unittest.TestCase):
    def test_newer_latest_is_reported(self):
        self.assertTrue(cli_versions.is_newer("1.0.4", "1.0.5"))
        self.assertTrue(cli_versions.is_newer("1.0.9", "1.1.0"))
        self.assertFalse(cli_versions.is_newer("1.0.5", "1.0.5"))
        self.assertFalse(cli_versions.is_newer("1.1.0", "1.0.9"))

    def test_missing_side_is_never_an_update(self):
        for installed, latest in ((None, "1.0.5"), ("1.0.4", None),
                                  (None, None), ("bad", "1.0.5")):
            with self.subTest(installed=installed, latest=latest):
                self.assertFalse(cli_versions.is_newer(installed, latest))


class DetectVersionTests(unittest.TestCase):
    def test_probes_version_flag(self):
        runner = mock.Mock(return_value=_text_proc("bit 1.0.4\n"))
        self.assertEqual(cli_versions.detect_version("bit", runner=runner),
                         "1.0.4")
        runner.assert_called_once()
        self.assertEqual(runner.call_args.args[0], ["bit", "--version"])

    def test_reads_version_from_json_envelope(self):
        runner = mock.Mock(return_value=_proc(
            {"ok": True, "data": {"version": "1.0.12"}}))
        self.assertEqual(
            cli_versions.detect_version("douyin-open-cli", runner=runner),
            "1.0.12")

    def test_stderr_is_used_when_stdout_is_empty(self):
        runner = mock.Mock(return_value={"returncode": 0, "stdout": "",
                                         "stderr": "bit 1.1.0"})
        self.assertEqual(cli_versions.detect_version("bit", runner=runner),
                         "1.1.0")

    def test_missing_executable_or_failure_returns_none(self):
        runner = mock.Mock()
        self.assertIsNone(cli_versions.detect_version("", runner=runner))
        runner.assert_not_called()
        runner.side_effect = OSError("boom")
        self.assertIsNone(cli_versions.detect_version("bit", runner=runner))
        runner.side_effect = TimeoutError("slow")
        self.assertIsNone(cli_versions.detect_version("bit", runner=runner))

    def test_unparseable_output_returns_none(self):
        runner = mock.Mock(return_value=_text_proc("no version here"))
        self.assertIsNone(cli_versions.detect_version("bit", runner=runner))


class FetchLatestTests(unittest.TestCase):
    def test_douyin_version_endpoint(self):
        seen = {}

        def fetcher(url, timeout):
            seen["url"] = url
            seen["timeout"] = timeout
            return json.dumps({"data": {"latest_version": "1.0.13"}})

        self.assertEqual(cli_versions.fetch_latest("douyin", fetcher=fetcher),
                         "1.0.13")
        self.assertIn("open.douyin.com", seen["url"])
        self.assertIn("cli/version", seen["url"])
        self.assertEqual(seen["timeout"], cli_versions.FETCH_TIMEOUT)

    def test_bili_github_release_tag(self):
        def fetcher(url, timeout):
            return json.dumps({"tag_name": "v1.0.5"})

        self.assertEqual(cli_versions.fetch_latest("bili", fetcher=fetcher),
                         "1.0.5")

    def test_failures_are_silent(self):
        def broken(url, timeout):
            raise OSError("offline")

        self.assertIsNone(cli_versions.fetch_latest("douyin", fetcher=broken))
        self.assertIsNone(cli_versions.fetch_latest(
            "bili", fetcher=lambda url, timeout: "not json"))
        self.assertIsNone(cli_versions.fetch_latest(
            "bili", fetcher=lambda url, timeout: json.dumps({})))
        self.assertIsNone(cli_versions.fetch_latest("unknown", fetcher=broken))

    def test_install_urls_match_contract(self):
        self.assertIn("douyin-open-cli-installation-guide.md",
                      cli_versions.INSTALL_URLS["douyin"])
        self.assertEqual(cli_versions.INSTALL_URLS["bili"],
                         "https://github.com/qwerprog/bili-tools/releases/latest")


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="cli-versions-")
        self.addCleanup(self.temp.cleanup)

    def test_write_and_read_roundtrip(self):
        payload = cli_versions.build_payload(
            {"douyin": "1.0.12", "bili": "1.0.4"},
            {"douyin": "1.0.13", "bili": "1.0.4"},
            now=1700000000)
        cli_versions.write_cache(self.temp.name, payload)
        self.assertTrue(os.path.isfile(
            os.path.join(self.temp.name, "cli-versions.json")))
        self.assertEqual(cli_versions.read_cache(self.temp.name), payload)

    def test_missing_or_malformed_cache_returns_none(self):
        self.assertIsNone(cli_versions.read_cache(self.temp.name))
        os.makedirs(self.temp.name, exist_ok=True)
        with open(os.path.join(self.temp.name, "cli-versions.json"),
                  "w", encoding="utf-8") as file:
            file.write("{not json")
        self.assertIsNone(cli_versions.read_cache(self.temp.name))

    def test_update_available_reads_cache_without_network(self):
        payload = cli_versions.build_payload(
            {"douyin": "1.0.12", "bili": "1.0.4"},
            {"douyin": "1.0.13", "bili": "1.0.4"},
            now=1700000000)
        cli_versions.write_cache(self.temp.name, payload)
        self.assertTrue(cli_versions.update_available("douyin", self.temp.name))
        self.assertFalse(cli_versions.update_available("bili", self.temp.name))
        self.assertFalse(cli_versions.update_available("douyin", None))


class PayloadTests(unittest.TestCase):
    def test_contract_shape_and_compatibility(self):
        payload = cli_versions.build_payload(
            {"douyin": "2.0.0", "bili": "1.0.4"},
            {"douyin": "2.0.1", "bili": "1.0.5"},
            now=1700000000)
        self.assertEqual(payload["checked_at"], "2023-11-14T22:13:20Z")
        self.assertEqual(set(payload["douyin"]), {
            "installed", "version", "latest", "update_available",
            "compatible", "install_url"})
        self.assertEqual(payload["douyin"]["version"], "2.0.0")
        self.assertEqual(payload["douyin"]["latest"], "2.0.1")
        self.assertTrue(payload["douyin"]["update_available"])
        self.assertFalse(payload["douyin"]["compatible"])
        self.assertTrue(payload["bili"]["compatible"])
        self.assertTrue(payload["bili"]["update_available"])

    def test_not_installed_entry(self):
        payload = cli_versions.build_payload(
            {"douyin": None, "bili": None}, {}, now=1700000000)
        self.assertFalse(payload["douyin"]["installed"])
        self.assertIsNone(payload["douyin"]["version"])
        self.assertFalse(payload["douyin"]["update_available"])
        self.assertTrue(payload["douyin"]["compatible"])


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="cli-check-")
        self.addCleanup(self.temp.cleanup)

    def _fetcher(self, payloads):
        def fetcher(url, timeout):
            for key, value in payloads.items():
                if key in url:
                    return json.dumps(value)
            raise OSError("unexpected url %s" % url)
        return fetcher

    def test_check_fetches_both_platforms_and_caches(self):
        fetcher = self._fetcher({
            "open.douyin.com": {"data": {"latest_version": "1.0.13"}},
            "api.github.com": {"tag_name": "v1.0.5"},
        })
        payload = cli_versions.check(
            self.temp.name,
            installed={"douyin": "1.0.12", "bili": "1.0.4"},
            fetcher=fetcher, now=1700000000)
        self.assertTrue(payload["douyin"]["update_available"])
        self.assertTrue(payload["bili"]["update_available"])
        self.assertEqual(cli_versions.read_cache(self.temp.name), payload)

    def test_check_survives_fetch_failures(self):
        def broken(url, timeout):
            raise OSError("offline")

        payload = cli_versions.check(
            self.temp.name, installed={"douyin": "1.0.12", "bili": "1.0.4"},
            fetcher=broken, now=1700000000)
        self.assertIsNone(payload["douyin"]["latest"])
        self.assertFalse(payload["douyin"]["update_available"])
        self.assertTrue(cli_versions.read_cache(self.temp.name))

    def test_detect_installed_feeds_adapter_version_cache(self):
        with mock.patch.object(douyin_official, "cli_path",
                               return_value="dy-cli"), \
                mock.patch.object(bili_tools, "cli_path",
                                  return_value="bit-cli"), \
                mock.patch.object(cli_versions, "detect_version",
                                  side_effect=["1.0.12", "1.0.4"]):
            installed = cli_versions.detect_installed()
        self.assertEqual(installed, {"douyin": "1.0.12", "bili": "1.0.4"})
        self.assertEqual(douyin_official.known_cli_version("dy-cli"),
                         "1.0.12")
        self.assertEqual(bili_tools.known_cli_version("bit-cli"), "1.0.4")

    def test_current_without_cache_returns_contract_without_latest(self):
        payload = cli_versions.current(
            self.temp.name, installed={"douyin": "1.0.12", "bili": None})
        self.assertIsNone(payload["checked_at"])
        self.assertTrue(payload["douyin"]["installed"])
        self.assertIsNone(payload["douyin"]["latest"])
        self.assertFalse(payload["douyin"]["update_available"])
        self.assertFalse(payload["bili"]["installed"])

    def test_current_prefers_cache(self):
        cached = cli_versions.build_payload(
            {"douyin": "1.0.12", "bili": "1.0.4"},
            {"douyin": "1.0.13", "bili": "1.0.4"}, now=1700000000)
        cli_versions.write_cache(self.temp.name, cached)
        self.assertEqual(cli_versions.current(self.temp.name), cached)


class StartCheckTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="cli-start-")
        self.addCleanup(self.temp.cleanup)

    def test_start_returns_immediately_and_runs_in_background(self):
        started = threading.Event()
        release = threading.Event()

        def slow_check(data_dir, **kwargs):
            started.set()
            release.wait(2)
            return {"ok": True}

        with mock.patch.object(cli_versions, "check",
                               side_effect=slow_check) as called:
            before = time.monotonic()
            thread = cli_versions.start_check(self.temp.name)
            elapsed = time.monotonic() - before
            self.assertLess(elapsed, 0.3)
            self.assertTrue(started.wait(2))
            self.assertTrue(thread.is_alive())
            release.set()
            thread.join(2)
        self.assertFalse(thread.is_alive())
        called.assert_called_once()

    def test_failure_is_silent(self):
        def broken(data_dir, **kwargs):
            raise RuntimeError("boom")

        with mock.patch.object(cli_versions, "check", side_effect=broken):
            thread = cli_versions.start_check(self.temp.name)
            thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_stop_check_cancels_delayed_run(self):
        with mock.patch.object(cli_versions, "check") as called:
            thread = cli_versions.start_check(self.temp.name, delay=5)
            cli_versions.stop_check(thread)
            thread.join(1)
        self.assertFalse(thread.is_alive())
        called.assert_not_called()


if __name__ == "__main__":
    unittest.main()
