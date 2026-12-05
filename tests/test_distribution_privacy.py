# -*- coding: utf-8 -*-
"""随包公开元数据隐私回归：不得暴露本机绝对路径或内部扫描状态。

覆盖两处生成器：

- ``packaging/collect_notices.py``：``THIRD_PARTY_BUNDLE/MANIFEST.json`` 与
  ``compliance_report.json``；
- ``packaging/vendor_tools.py``：包内 ``vendor_binaries.json``。

测试只使用临时目录，不触发 PyInstaller、网络或宿主机服务。
"""
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGING = os.path.join(ROOT, "packaging")
for _path in (ROOT, PACKAGING):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import compliance_filters  # noqa: F401  collect_notices 依赖本名导入
import source_offer


def _load_packaging_module(module_name, filename):
    path = os.path.join(PACKAGING, filename)
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


collect_notices = _load_packaging_module(
    "privacy_collect_notices", "collect_notices.py")
vendor_tools = _load_packaging_module(
    "privacy_vendor_tools", "vendor_tools.py")

_WINDOWS_ABSOLUTE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]")
_POSIX_ABSOLUTE = re.compile(
    r"(?:^|[\s\"'=(])/(?:home|Users|root|mnt|tmp|opt|usr|var)/")
_REPO_URL = "https://github.com/release-owner/aivideo-studio"
_COMMIT = "0123456789abcdef0123456789abcdef01234567"
_TAG = "v2.0.0"


def _write(path, data=b"x", mode="wb"):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if mode == "wb":
        with open(path, "wb") as file:
            file.write(data)
    else:
        with open(path, "w", encoding="utf-8") as file:
            file.write(data)
    return path


def _walk_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _walk_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk_strings(item)


class _PublicMetadataAssertions(unittest.TestCase):
    def assertNoLocalPaths(self, payload, markers=()):
        text = json.dumps(payload, ensure_ascii=False)
        for marker in markers:
            self.assertNotIn(marker, text,
                             "公开 JSON 不得包含本机路径：%s" % marker)
        for value in _walk_strings(payload):
            self.assertIsNone(_WINDOWS_ABSOLUTE.search(value),
                              "公开 JSON 出现 Windows 绝对路径：%r" % value)
            self.assertIsNone(_POSIX_ABSOLUTE.search(value),
                              "公开 JSON 出现 POSIX 绝对路径：%r" % value)

    def tmpdir(self):
        path = tempfile.mkdtemp(prefix="aivideo_privacy_")
        self.addCleanup(shutil.rmtree, path, True)
        return path

    def fake_dist(self, root, name, version, files, license_expr="MIT"):
        class _FakeDist:
            def __init__(self):
                self.metadata = {"Name": name, "Version": version,
                                 "License-Expression": license_expr}
                self.version = version
                self.files = files

            def locate_file(self, entry):
                return os.path.join(root, os.fspath(entry))

        return _FakeDist()


class CollectNoticesManifestPrivacyTest(_PublicMetadataAssertions):
    def test_manifest_uses_generic_source_and_keeps_license_facts(self):
        root = os.path.join(self.tmpdir(), "site-packages")
        _write(os.path.join(root, "demo-1.0.dist-info/licenses/LICENSE"),
               b"MIT license text")
        dist = self.fake_dist(
            root, "Demo", "1.0",
            ["demo-1.0.dist-info/licenses/LICENSE"])
        bundle = os.path.join(self.tmpdir(), "bundle")
        collect_notices.collect_environment_licenses(
            bundle, distributions=[dist])
        manifest_path = os.path.join(bundle, collect_notices.MANIFEST_NAME)
        with open(manifest_path, encoding="utf-8") as file:
            payload = json.load(file)

        self.assertNoLocalPaths(payload, markers=(root, self.tmpdir()))
        package = payload["packages"][0]
        self.assertEqual(package["name"], "Demo")
        self.assertEqual(package["version"], "1.0")
        self.assertEqual(package["license"], "MIT")
        file_record = package["files"][0]
        self.assertTrue(file_record["dest"].endswith("LICENSE"))
        self.assertEqual(len(file_record["sha256"]), 64)
        self.assertGreater(file_record["bytes"], 0)
        self.assertEqual(file_record["source"], "python-environment")

    def test_seeded_license_records_use_portable_source_labels(self):
        bundle = os.path.join(self.tmpdir(), "bundle")
        records = collect_notices.seed_license_texts(bundle)
        self.assertTrue(records)
        for record in records:
            self.assertNoLocalPaths(record)
            self.assertNotIn("\\", record["source"])
            self.assertNotIn(":", record["source"])


class CollectNoticesReportPrivacyTest(_PublicMetadataAssertions):
    def test_public_report_hides_bundle_and_finding_paths_but_keeps_gate(self):
        dist = os.path.join(self.tmpdir(), "dist")
        _write(os.path.join(dist, "av.libs", "libx264-165.dll"), b"MZ x264")
        _write(os.path.join(dist, "ffmpeg.exe"),
               b"configuration: --enable-gpl --enable-version3")
        out = os.path.join(self.tmpdir(), "bundle")
        report_path = os.path.join(self.tmpdir(), "compliance_report.json")
        empty_roots = self.tmpdir()
        with mock.patch.object(collect_notices, "ROOT", empty_roots), \
                mock.patch.object(collect_notices, "_HERE", empty_roots):
            collect_notices.collect(
                out_dir=out, dist_dir=dist, report_path=report_path,
                include_environment=False)
        with open(report_path, encoding="utf-8") as file:
            stored = json.load(file)

        self.assertNoLocalPaths(stored, markers=(dist, self.tmpdir()))
        self.assertNotIn("bundle_root", stored)
        self.assertNotIn("checked_roots", stored["gpl_check"])
        self.assertFalse(stored["gpl_ok"])
        self.assertEqual(
            sorted(item["kind"] for item in stored["gpl_check"]["findings"]),
            ["ffmpeg-gpl", "gpl-encoder"])
        self.assertIn("source_offer", stored["gpl_check"])

    def test_strict_gate_still_passes_with_sanitized_public_report(self):
        dist = os.path.join(self.tmpdir(), "AIVideoStudio")
        _write(os.path.join(dist, "av.libs", "libx264-165.dll"), b"MZ x264")
        _write(os.path.join(dist, "ffmpeg.exe"),
               b"configuration: --enable-gpl --enable-version3")
        license_dir = os.path.join(
            dist, collect_notices.BUNDLE_DIRNAME, collect_notices.LICENSE_SUBDIR)
        for name in source_offer.LICENSE_TEXTS.values():
            shutil.copy2(os.path.join(PACKAGING, "licenses", name),
                         _write(os.path.join(license_dir, name)))
        offer = source_offer.render_offer(
            _REPO_URL, "2.0.0", commit=_COMMIT, tag=_TAG)
        _write(os.path.join(dist, collect_notices.SOURCE_OFFER_NAME),
               offer, mode="w")

        out = os.path.join(self.tmpdir(), "out")
        report_path = os.path.join(self.tmpdir(), "report.json")
        code = collect_notices.main([
            "--no-env", "--strict", "--no-seed-licenses", "--dist", dist,
            "--out", out, "--report", report_path])
        self.assertEqual(code, 0)
        with open(report_path, encoding="utf-8") as file:
            stored = json.load(file)
        self.assertNoLocalPaths(stored, markers=(dist, self.tmpdir()))
        self.assertTrue(stored["gpl_check"]["dist_ok"])
        compliance = stored["gpl_check"]["source_offer"]
        self.assertTrue(compliance["ok"])
        self.assertTrue(compliance["required"])
        self.assertEqual(compliance["missing_license_texts"], [])
        self.assertEqual(compliance["offer_path"],
                         collect_notices.SOURCE_OFFER_NAME)


class SourceOfferQtRuntimeTest(unittest.TestCase):
    def test_offer_documents_pyside6_qt_lgpl_runtime(self):
        text = source_offer.render_offer(
            _REPO_URL, "2.0.0", commit=_COMMIT, tag=_TAG)
        entries = [item for item in source_offer.LGPL_COMPONENTS
                   if "PySide6" in item["component"]]
        self.assertTrue(entries, "SOURCE_OFFER 的 LGPL 组件应包含 PySide6/Qt")
        entry = entries[0]
        self.assertIn("6.8.3", entry["notes"])
        self.assertIn("https://download.qt.io/official_releases/QtForPython/",
                      entry["source"])
        self.assertIn("code.qt.io", entry["notes"])
        self.assertIn("替换", entry["notes"])
        self.assertIn("PySide6", text)
        self.assertIn(
            "https://download.qt.io/official_releases/QtForPython/", text)
        self.assertIn("接收者可替换 Qt/PySide6 库文件", text)


class VendorManifestPrivacyTest(_PublicMetadataAssertions):
    def test_vendor_manifest_hides_paths_but_returns_hash_and_binaries(self):
        tool_path = _write(os.path.join(self.tmpdir(), "bin", "ffmpeg.exe"),
                           b"MZ fake ffmpeg")

        def _run(command, **kwargs):
            return types.SimpleNamespace(
                stdout=b"ffmpeg version 7.1.0-test Copyright (c)")

        record = vendor_tools.tool_record("ffmpeg", tool_path, run=_run)
        self.assertEqual(vendor_tools.binary_entries([record]),
                         [(os.path.abspath(tool_path), ".")])

        yt_record = {
            "name": "yt-dlp",
            "version": "2026.1.1",
            "source": "PyInstaller console exe from %s" % tool_path,
            "source_path": tool_path,
            "path": tool_path,
            "source_kind": "project-venv-package",
            "bundled_path": "yt-dlp.exe",
            "bytes": 0,
            "sha256": "",
            "license": "Unlicense",
        }
        manifest_path = os.path.join(self.tmpdir(), "vendor_binaries.json")
        vendor_tools.write_bundle_manifest(
            manifest_path, [record, yt_record], [])
        with open(manifest_path, encoding="utf-8") as file:
            payload = json.load(file)

        self.assertNoLocalPaths(payload, markers=(tool_path, self.tmpdir()))
        by_name = {item["name"]: item for item in payload["tools"]}
        ffmpeg = by_name["ffmpeg"]
        for key in ("path", "source_path"):
            self.assertNotIn(key, ffmpeg)
        self.assertEqual(ffmpeg["version"], "7.1.0-test")
        self.assertEqual(ffmpeg["bundled_path"], "ffmpeg.exe")
        self.assertEqual(len(ffmpeg["sha256"]), 64)
        self.assertEqual(ffmpeg["license"], "GPL-3.0-or-later")
        self.assertIn("GPL", ffmpeg["commercial_obligation"])
        self.assertTrue(ffmpeg["source"])
        for key in ("path", "source_path"):
            self.assertNotIn(key, by_name["yt-dlp"])

    def test_yt_dlp_package_record_is_publicly_serializable(self):
        record = vendor_tools.yt_dlp_package_record("2026.1.1")
        manifest_path = os.path.join(self.tmpdir(), "vendor_binaries.json")
        vendor_tools.write_bundle_manifest(manifest_path, [record], [])
        with open(manifest_path, encoding="utf-8") as file:
            payload = json.load(file)
        self.assertNoLocalPaths(payload)
        self.assertEqual(payload["tools"][0]["version"], "2026.1.1")
        self.assertEqual(payload["tools"][0]["bundled_path"], "yt-dlp.exe")


class CheckedInMetadataTest(_PublicMetadataAssertions):
    def test_installed_documents_have_no_machine_paths_or_local_status(self):
        for relative in ("PRIVACY.md", "THIRD_PARTY_NOTICES.md", "TRADEMARK.md", "CONTRIBUTING.md"):
            path = os.path.join(ROOT, relative)
            with self.subTest(path=relative), open(path, encoding="utf-8") as file:
                text = file.read()
            self.assertIsNone(_WINDOWS_ABSOLUTE.search(text), relative)
            for marker in ("当前开发机", "当前机器实测", "本机实测版本"):
                self.assertNotIn(marker, text, relative)

    def test_repository_public_metadata_has_no_local_absolute_paths(self):
        for relative in (
            os.path.join("THIRD_PARTY_BUNDLE", "MANIFEST.json"),
            os.path.join("THIRD_PARTY_BUNDLE", "compliance_report.json"),
            os.path.join("packaging", "vendor_binaries.json"),
        ):
            path = os.path.join(ROOT, relative)
            if not os.path.isfile(path):
                continue
            with self.subTest(path=relative), \
                    open(path, encoding="utf-8") as file:
                payload = json.load(file)
            self.assertNoLocalPaths(payload)


if __name__ == "__main__":
    unittest.main()
