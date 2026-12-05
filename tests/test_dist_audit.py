# -*- coding: utf-8 -*-
"""dist 完整性审核：假 dist 夹具覆盖清单驱动检查与阻断行为。

测试只操作临时目录，不运行 PyInstaller / Inno Setup，也不启动真实服务。
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGING = os.path.join(ROOT, "packaging")
for _path in (ROOT, PACKAGING):
    if _path not in sys.path:
        sys.path.insert(0, _path)

RAPIDOCR_MODELS = (
    "ch_PP-OCRv4_det_infer.onnx",
    "ch_PP-OCRv4_rec_infer.onnx",
    "ch_ppocr_mobile_v2.0_cls_infer.onnx",
)
LICENSE_NAMES = (
    "GPL-3.0-or-later.txt",
    "GPL-2.0.txt",
    "LGPL-2.1.txt",
    "LGPL-3.0.txt",
)
FULL_TEXT = b"GNU GENERAL PUBLIC LICENSE\n" + b"license text\n" * 256


def _load_audit():
    path = os.path.join(PACKAGING, "audit_dist.py")
    if not os.path.isfile(path):
        raise AssertionError("缺少 packaging/audit_dist.py")
    spec = importlib.util.spec_from_file_location("aivideo_audit_dist", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["aivideo_audit_dist"] = module
    spec.loader.exec_module(module)
    return module


def _write(path, data=b"x"):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "wb") as file:
        file.write(data)
    return path


def _build_dist(root):
    """构造一份最小但完整的假 dist；审核清单中的每一项都存在。"""
    internal = os.path.join(root, "_internal")
    for name in ("AIVideoStudio.exe", "yt-dlp.exe", "aivideo-cli.exe"):
        _write(os.path.join(root, name), b"MZ")
    for name in ("index.html", "app.js", "app.css", "brand.svg",
                 "pay-alipay.png", "pay-wechat.png"):
        _write(os.path.join(internal, "web", name), b"web")
    for name in ("manifest.json", "popup.html", "popup.css", "popup.js",
                 "service-worker.js", "content.js", "sites.js", "presets.js",
                 "PRIVACY_POLICY.md"):
        _write(os.path.join(internal, "extension", name), b"{}")
    for name in ("brand-16.png", "brand-32.png", "brand-48.png",
                 "brand-128.png"):
        _write(os.path.join(internal, "extension", "icons", name), b"png")
    skill = os.path.join(internal, "skill", "aivideo-studio")
    _write(os.path.join(skill, "SKILL.md"), b"# skill\n")
    _write(os.path.join(skill, "references", "api.md"), b"# api\n")
    _write(os.path.join(skill, "references", "commands.md"), b"# commands\n")
    _write(os.path.join(internal, "faster_whisper", "assets",
                        "silero_vad_v6.onnx"), b"onnx")
    _write(os.path.join(internal, "rapidocr_onnxruntime", "config.yaml"),
           b"config")
    for name in RAPIDOCR_MODELS:
        _write(os.path.join(internal, "rapidocr_onnxruntime", "models", name),
               b"onnx")
    _write(os.path.join(internal, "ffmpeg.exe"), b"MZ")
    _write(os.path.join(internal, "ffprobe.exe"), b"MZ")
    manifest = {
        "schema_version": 1,
        "tools": [
            {"name": "ffmpeg", "bundled_path": "ffmpeg.exe"},
            {"name": "ffprobe", "bundled_path": "ffprobe.exe"},
            {"name": "yt-dlp", "bundled_path": "yt-dlp.exe"},
        ],
        "rapidocr": {"config": "config.yaml",
                     "models": list(RAPIDOCR_MODELS)},
    }
    _write(os.path.join(internal, "vendor_binaries.json"),
           json.dumps(manifest).encode("utf-8"))
    _write(os.path.join(internal, "PySide6", "Qt6Core.dll"), b"MZ")
    _write(os.path.join(internal, "PySide6", "plugins", "platforms",
                        "qwindows.dll"), b"MZ")
    _write(os.path.join(internal, "icons", "start.ico"), b"ico")
    for name in ("LICENSE", "PRIVACY.md", "THIRD_PARTY_NOTICES.md",
                 "SOURCE_OFFER.md"):
        _write(os.path.join(internal, name), b"document")
    bundle = os.path.join(internal, "THIRD_PARTY_BUNDLE")
    _write(os.path.join(bundle, "MANIFEST.json"),
           json.dumps({"packages": []}).encode("utf-8"))
    for name in LICENSE_NAMES:
        _write(os.path.join(bundle, "licenses", name), FULL_TEXT)
    return root


def _find(report, check_id):
    for check in report["checks"]:
        if check["id"] == check_id:
            return check
    return None


class DistAuditTest(unittest.TestCase):
    def setUp(self):
        self.audit = _load_audit()
        self.tmp = tempfile.mkdtemp(prefix="aivideo_audit_test_")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _new_dist(self):
        return _build_dist(os.path.join(
            tempfile.mkdtemp(dir=self.tmp), "AIVideoStudio"))

    def test_compliant_dist_passes_all_manifest_checks(self):
        dist = self._new_dist()
        report = self.audit.run_audit(dist)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["summary"]["failed"], 0)
        self.assertEqual(report["summary"]["total"], len(report["checks"]))
        for check in report["checks"]:
            self.assertIn(check["status"], ("pass", "skip"), check)
        expected = (
            "exe.AIVideoStudio.exe",
            "exe.yt-dlp.exe",
            "exe.aivideo-cli.exe",
            "web.index.html",
            "web.app.js",
            "web.pay-alipay.png",
            "extension.manifest.json",
            "extension.service-worker.js",
            "extension.icons.brand-16.png",
            "extension.icons.brand-128.png",
            "skill.SKILL.md",
            "skill.references",
            "vad.silero_vad_v6.onnx",
            "ocr.config",
            "ocr.model.ch_PP-OCRv4_det_infer.onnx",
            "media.ffmpeg",
            "media.ffprobe",
            "qt.qwindows",
            "icon.start.ico",
            "compliance.doc.LICENSE",
            "compliance.doc.PRIVACY.md",
            "compliance.bundle_manifest",
            "compliance.license.GPL-3.0-or-later.txt",
        )
        ids = {check["id"] for check in report["checks"]}
        for check_id in expected:
            with self.subTest(check_id=check_id):
                self.assertIn(check_id, ids)

    def test_each_deleted_critical_asset_blocks_audit(self):
        cases = (
            ("_internal/faster_whisper/assets/silero_vad_v6.onnx",
             "vad.silero_vad_v6.onnx"),
            ("_internal/extension/manifest.json",
             "extension.manifest.json"),
            ("_internal/web/app.js", "web.app.js"),
            ("_internal/PySide6/plugins/platforms/qwindows.dll",
             "qt.qwindows"),
            ("_internal/THIRD_PARTY_BUNDLE/licenses/GPL-3.0-or-later.txt",
             "compliance.license.GPL-3.0-or-later.txt"),
            ("_internal/rapidocr_onnxruntime/models/"
             "ch_PP-OCRv4_det_infer.onnx",
             "ocr.model.ch_PP-OCRv4_det_infer.onnx"),
            ("aivideo-cli.exe", "exe.aivideo-cli.exe"),
            ("_internal/skill/aivideo-studio/references",
             "skill.references"),
        )
        for relative, check_id in cases:
            with self.subTest(relative=relative):
                dist = self._new_dist()
                target = os.path.join(dist, relative)
                if os.path.isdir(target):
                    shutil.rmtree(target)
                else:
                    os.remove(target)
                report = self.audit.run_audit(dist)
                self.assertFalse(report["ok"], report)
                self.assertGreaterEqual(report["summary"]["failed"], 1)
                check = _find(report, check_id)
                self.assertIsNotNone(check, report)
                self.assertEqual(check["status"], "fail")
                self.assertTrue(check["detail"])

    def test_qt_check_is_skipped_when_pyside6_is_not_bundled(self):
        dist = self._new_dist()
        shutil.rmtree(os.path.join(dist, "_internal", "PySide6"))
        report = self.audit.run_audit(dist)
        self.assertTrue(report["ok"], report)
        check = _find(report, "qt.qwindows")
        self.assertIsNotNone(check)
        self.assertEqual(check["status"], "skip")

    def test_empty_compliance_text_is_not_treated_as_full_text(self):
        dist = self._new_dist()
        _write(os.path.join(dist, "_internal", "THIRD_PARTY_BUNDLE",
                            "licenses", "LGPL-3.0.txt"), b"")
        report = self.audit.run_audit(dist)
        self.assertFalse(report["ok"])
        check = _find(report, "compliance.license.LGPL-3.0.txt")
        self.assertEqual(check["status"], "fail")
        self.assertIn("不完整", check["detail"])

    def test_missing_dist_reports_failure_without_crashing(self):
        report = self.audit.run_audit(os.path.join(self.tmp, "not-there"))
        self.assertFalse(report["ok"])
        self.assertGreater(report["summary"]["failed"], 0)

    def test_require_dist_audit_raises_with_failed_check_ids(self):
        dist = self._new_dist()
        os.remove(os.path.join(
            dist, "_internal", "faster_whisper", "assets",
            "silero_vad_v6.onnx"))
        with self.assertRaises(RuntimeError) as caught:
            self.audit.require_dist_audit(dist)
        self.assertIn("silero_vad_v6", str(caught.exception))

    def test_cli_writes_json_report_and_uses_exit_code_zero(self):
        dist = self._new_dist()
        report_path = os.path.join(self.tmp, "audit.json")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = self.audit.main(["--dist", dist, "--json", report_path])
        self.assertEqual(code, 0, output.getvalue())
        with open(report_path, encoding="utf-8") as file:
            payload = json.load(file)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["dist"], os.path.abspath(dist))
        self.assertIn("checks", payload)
        self.assertIn("summary", payload)
        self.assertEqual(payload["summary"]["failed"], 0)
        self.assertEqual(payload["summary"]["total"], len(payload["checks"]))
        for check in payload["checks"]:
            for key in ("id", "category", "path", "status", "detail"):
                self.assertIn(key, check)
        self.assertIn("PASS", output.getvalue())

    def test_cli_returns_exit_code_two_and_failed_json_on_missing_vad(self):
        dist = self._new_dist()
        os.remove(os.path.join(
            dist, "_internal", "faster_whisper", "assets",
            "silero_vad_v6.onnx"))
        report_path = os.path.join(self.tmp, "audit-failed.json")
        with contextlib.redirect_stdout(io.StringIO()):
            code = self.audit.main(["--dist", dist, "--json", report_path])
        self.assertEqual(code, 2)
        with open(report_path, encoding="utf-8") as file:
            payload = json.load(file)
        self.assertFalse(payload["ok"])
        self.assertGreaterEqual(payload["summary"]["failed"], 1)
        ids = {check["id"] for check in payload["checks"]
               if check["status"] == "fail"}
        self.assertIn("vad.silero_vad_v6.onnx", ids)

    def test_cli_json_dash_emits_only_json_on_stdout(self):
        dist = self._new_dist()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = self.audit.main(["--dist", dist, "--json", "-"])
        self.assertEqual(code, 0)
        payload = json.loads(output.getvalue())
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["schema_version"], 1)


if __name__ == "__main__":
    unittest.main()
