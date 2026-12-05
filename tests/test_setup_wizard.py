# -*- coding: utf-8 -*-
"""首次设置向导（五页版）离线回归：控制器、下载状态机、偏好写入与 Qt 视图。

不联网、不启动服务：HTTP 由假 transport 回放；Qt 用例在 PySide6 缺失时 skip，
控制器用例无条件运行。所有下载相关请求都由假 transport 应答，绝不发真实请求。
"""
import importlib.util
import os
import subprocess
import sys
import threading
import unittest
from unittest import mock
from urllib.parse import urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGING = os.path.join(ROOT, "packaging")
for _path in (ROOT, PACKAGING):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import setup_wizard

BASE = "http://127.0.0.1:8000"
TOKEN = "test-token"
SETUP_PATH = "/api/system/setup-wizard"
ENVIRONMENT_PATH = "/api/system/environment"
SETTINGS_PATH = "/api/settings"
DIARIZATION_PATH = "/api/models/diarization"
DIARIZATION_DOWNLOAD = "/api/models/diarization/download"
DIARIZATION_PROGRESS = "/api/models/diarization/progress"
DIARIZATION_CANCEL = "/api/models/diarization/cancel"


class FakeHttp:
    """按 (方法, 路径) 回放预设响应；队列只剩一条时重复使用，便于测试重试。"""

    def __init__(self, responses=None, raise_error=None):
        self.calls = []
        self.responses = {key: list(value) for key, value in (responses or {}).items()}
        self.raise_error = raise_error

    def __call__(self, method, url, payload=None, headers=None, timeout=None):
        self.calls.append({
            "method": method,
            "url": url,
            "payload": payload,
            "headers": dict(headers or {}),
            "timeout": timeout,
        })
        if self.raise_error is not None:
            raise self.raise_error
        key = (method.upper(), urlsplit(url).path)
        queue = self.responses.get(key)
        if not queue:
            return setup_wizard.HttpResponse(404, {"detail": "未登记的路由"})
        status, body = queue.pop(0) if len(queue) > 1 else queue[0]
        return setup_wizard.HttpResponse(status, body)

    def methods(self):
        return [(call["method"], urlsplit(call["url"]).path) for call in self.calls]


ENV_READY = {
    "ffmpeg": {"ok": True, "path": "C:/bin/ffmpeg.exe", "version": "9.0.2"},
    "ffprobe": {"ok": True, "path": "C:/bin/ffprobe.exe"},
    "curl": {"ok": False, "path": ""},
    "yt_dlp": {"ok": False, "path": ""},
    "edge": {"ok": True, "path": "C:/Edge/msedge.exe"},
    "gpu": {"cuda_available": True, "device_name": "RTX 5060"},
    "whisper_models": [{
        "name": "models--mobiuslabsgmbh--faster-whisper-large-v3-turbo",
        "complete": True, "size_bytes": 1_620_000_000,
    }],
    "diarization_ready": False,
    "paths": {},
}

ENV_NO_MODELS = dict(ENV_READY, whisper_models=[])

DIA_MISSING = {
    "models": [
        {"key": "segmentation", "filename": "segmentation.onnx",
         "installed": False, "size_bytes": 5_993_000},
        {"key": "embedding", "filename": "embedding.onnx",
         "installed": False, "size_bytes": 28_300_000},
    ],
    "ready": False,
    "progress": {"status": "idle", "percent": 0.0,
                 "downloaded_bytes": 0, "total_bytes": 0, "file": ""},
}

DIA_READY = {
    "models": [
        {"key": "segmentation", "filename": "segmentation.onnx",
         "installed": True, "size_bytes": 5_993_000},
        {"key": "embedding", "filename": "embedding.onnx",
         "installed": True, "size_bytes": 28_300_000},
    ],
    "ready": True,
    "progress": {"status": "idle", "percent": 0.0},
}

SETTINGS = {
    "api_key_set": True, "asr_doubao_key_set": False,
    "vision_api_key_set": False, "search_api_key_set": True,
    "auto_summarize_enabled": True, "asr_enabled": True,
    "ocr_enabled": True, "vision_enabled": False,
    "diarization_enabled": False, "asr_backend": "local",
    "ui_theme": "light", "model": "deepseek-v4-pro",
    "vision_model": "qwen3.8-omni-flash",
    "asr_doubao_resource_id": "volc.seedasr.auc",
}


class ControllerTests(unittest.TestCase):
    def make(self, http=None, token=TOKEN):
        return setup_wizard.WizardController(BASE, token, http=http or FakeHttp())

    # ---------------------------------------------------------------- 合规门槛
    def test_welcome_requires_both_acknowledgements(self):
        controller = self.make()
        self.assertFalse(controller.compliance_ready())
        self.assertFalse(controller.can_leave_step(setup_wizard.STEP_WELCOME))
        self.assertIsNone(controller.next_step(setup_wizard.STEP_WELCOME))

        controller.set_compliance(True, False)
        self.assertFalse(controller.can_leave_step(setup_wizard.STEP_WELCOME))
        self.assertIsNone(controller.next_step(setup_wizard.STEP_WELCOME))

        controller.set_compliance(False, True)
        self.assertFalse(controller.can_leave_step(setup_wizard.STEP_WELCOME))

        controller.set_compliance(True, True)
        self.assertTrue(controller.can_leave_step(setup_wizard.STEP_WELCOME))
        self.assertEqual(controller.next_step(setup_wizard.STEP_WELCOME),
                         setup_wizard.STEP_COMPONENTS)

    def test_all_later_steps_are_skippable(self):
        controller = self.make()
        controller.set_compliance(True, True)
        for step in (setup_wizard.STEP_COMPONENTS,
                     setup_wizard.STEP_PREFERENCES,
                     setup_wizard.STEP_CLOUD):
            self.assertTrue(controller.can_leave_step(step))
            self.assertEqual(controller.next_step(step), step + 1)
        self.assertIsNone(controller.next_step(setup_wizard.STEP_FINISH))

    # ---------------------------------------------------------------- 环境与组件
    def test_environment_failure_does_not_block(self):
        http = FakeHttp({("GET", ENVIRONMENT_PATH): [(500, {"detail": "boom"})]})
        controller = self.make(http)
        self.assertFalse(controller.load_environment())
        self.assertTrue(controller.environment_error)
        self.assertTrue(controller.can_leave_step(setup_wizard.STEP_COMPONENTS))
        self.assertEqual(controller.next_step(setup_wizard.STEP_COMPONENTS),
                         setup_wizard.STEP_PREFERENCES)

    def test_environment_transport_error_does_not_raise(self):
        controller = self.make(FakeHttp(raise_error=OSError("connection refused")))
        self.assertFalse(controller.load_environment())
        self.assertIn("connection refused", controller.environment_error)

    def test_load_components_reads_environment_and_diarization(self):
        http = FakeHttp({
            ("GET", ENVIRONMENT_PATH): [(200, ENV_READY)],
            ("GET", DIARIZATION_PATH): [(200, DIA_MISSING)],
        })
        controller = self.make(http)
        self.assertTrue(controller.load_components())
        self.assertEqual(http.calls[0]["url"], BASE + ENVIRONMENT_PATH)
        self.assertEqual(http.calls[1]["url"], BASE + DIARIZATION_PATH)
        self.assertEqual(http.calls[0]["timeout"], 5.0)
        self.assertEqual(http.calls[0]["headers"].get("X-App-Token"), TOKEN)

        rows = {row["key"]: row for row in controller.component_items()}
        self.assertEqual(set(rows), {"whisper", "diarization", "environment"})
        self.assertEqual(rows["whisper"]["badge"], "已就绪")
        self.assertFalse(rows["whisper"]["action_enabled"])
        self.assertIn("faster-whisper-large-v3-turbo", rows["whisper"]["detail"])

        self.assertEqual(rows["diarization"]["badge"], "未下载")
        self.assertEqual(rows["diarization"]["action"], "下载")
        self.assertTrue(rows["diarization"]["action_enabled"])
        self.assertIn("34 MB", rows["diarization"]["detail"])

        self.assertEqual(rows["environment"]["badge"], "已就绪")
        self.assertIn("FFmpeg", rows["environment"]["detail"])
        self.assertIn("Edge", rows["environment"]["detail"])

    def test_missing_local_model_is_reported_as_first_use_download(self):
        http = FakeHttp({
            ("GET", ENVIRONMENT_PATH): [(200, ENV_NO_MODELS)],
            ("GET", DIARIZATION_PATH): [(200, DIA_MISSING)],
        })
        controller = self.make(http)
        controller.load_components()
        whisper = {row["key"]: row for row in controller.component_items()}["whisper"]
        self.assertEqual(whisper["badge"], "未下载")
        self.assertFalse(whisper["action_enabled"])
        self.assertIn("自动下载", whisper["detail"])

    def test_component_items_survive_detection_failure(self):
        controller = self.make(FakeHttp({
            ("GET", ENVIRONMENT_PATH): [(500, {})],
            ("GET", DIARIZATION_PATH): [(500, {})],
        }))
        self.assertFalse(controller.load_components())
        rows = {row["key"]: row for row in controller.component_items()}
        self.assertEqual(rows["whisper"]["badge"], "检测失败")
        self.assertEqual(rows["diarization"]["badge"], "检测失败")
        self.assertTrue(controller.can_leave_step(setup_wizard.STEP_COMPONENTS))

    def test_skip_components_advances_without_requests(self):
        http = FakeHttp()
        controller = self.make(http)
        before = len(http.calls)
        controller.skip_components()
        self.assertTrue(controller.components_skipped)
        self.assertTrue(controller.can_leave_step(setup_wizard.STEP_COMPONENTS))
        self.assertEqual(len(http.calls), before)

    # ---------------------------------------------------------------- 下载状态机
    def test_diarization_download_state_machine(self):
        http = FakeHttp({
            ("GET", ENVIRONMENT_PATH): [(200, ENV_READY)],
            ("GET", DIARIZATION_PATH): [(200, DIA_MISSING), (200, DIA_READY)],
            ("POST", DIARIZATION_DOWNLOAD): [(200, {
                "ok": True, "started": True,
                "progress": {"status": "running", "percent": 0.0}})],
            ("GET", DIARIZATION_PROGRESS): [
                (200, {"status": "running", "percent": 45.0,
                       "downloaded_bytes": 15_000_000,
                       "total_bytes": 34_293_000,
                       "file": "embedding.onnx"}),
                (200, {"status": "done", "percent": 100.0}),
            ],
        })
        controller = self.make(http)
        controller.load_components()
        self.assertTrue(controller.start_diarization_download())
        self.assertTrue(controller.download_active())
        self.assertEqual(controller.download_state["status"], "running")
        post = http.calls[-1]
        self.assertEqual(post["method"], "POST")
        self.assertEqual(post["url"], BASE + DIARIZATION_DOWNLOAD)
        self.assertEqual(post["payload"], {"consent_accepted": True})

        state = controller.poll_download()
        self.assertEqual(state["status"], "running")
        self.assertEqual(state["percent"], 45.0)
        row = {row["key"]: row for row in controller.component_items()}["diarization"]
        self.assertEqual(row["badge"], "下载中 45%")
        self.assertEqual(row["action"], "取消")
        self.assertAlmostEqual(row["progress"], 45.0)

        state = controller.poll_download()
        self.assertEqual(state["status"], "done")
        self.assertFalse(controller.download_active())
        row = {row["key"]: row for row in controller.component_items()}["diarization"]
        self.assertEqual(row["badge"], "已就绪")
        self.assertEqual(row["action"], "已下载")
        self.assertTrue(controller.diarization_ready)

    def test_download_start_failure_is_retryable(self):
        http = FakeHttp({
            ("GET", ENVIRONMENT_PATH): [(200, ENV_READY)],
            ("GET", DIARIZATION_PATH): [(200, DIA_MISSING)],
            ("POST", DIARIZATION_DOWNLOAD): [
                (500, {"detail": "database is locked"}),
                (200, {"ok": True, "progress": {"status": "running"}}),
            ],
        })
        controller = self.make(http)
        controller.load_components()
        self.assertFalse(controller.start_diarization_download())
        self.assertEqual(controller.download_state["status"], "failed")
        self.assertIn("500", controller.download_state["error"])
        self.assertFalse(controller.download_active())
        self.assertTrue(controller.start_diarization_download())
        self.assertTrue(controller.download_active())

    def test_download_progress_error_keeps_last_state(self):
        http = FakeHttp({
            ("POST", DIARIZATION_DOWNLOAD): [(200, {
                "ok": True, "progress": {"status": "running"}})],
            ("GET", DIARIZATION_PROGRESS): [(500, {})],
        })
        controller = self.make(http)
        controller.start_diarization_download()
        state = controller.poll_download()
        self.assertEqual(state["status"], "running")
        self.assertIn("500", state["error"])
        self.assertTrue(controller.download_active())

    def test_cancel_download_marks_cancelling_then_cancelled(self):
        http = FakeHttp({
            ("POST", DIARIZATION_DOWNLOAD): [(200, {
                "ok": True, "progress": {"status": "running"}})],
            ("POST", DIARIZATION_CANCEL): [(200, {
                "ok": True, "cancelled": True,
                "progress": {"status": "running", "percent": 20.0}})],
            ("GET", DIARIZATION_PROGRESS): [(200, {
                "status": "failed", "cancelled": True,
                "percent": 20.0, "error": "已取消下载"})],
        })
        controller = self.make(http)
        controller.start_diarization_download()
        self.assertTrue(controller.cancel_download())
        self.assertEqual(controller.download_state["status"], "cancelling")
        self.assertEqual(http.calls[-1]["url"], BASE + DIARIZATION_CANCEL)
        state = controller.poll_download()
        self.assertEqual(state["status"], "cancelled")
        self.assertFalse(controller.download_active())

    def test_cancel_without_running_download_is_safe(self):
        http = FakeHttp()
        controller = self.make(http)
        self.assertFalse(controller.cancel_download())
        self.assertEqual(controller.download_state["status"], "idle")

    # ---------------------------------------------------------------- 偏好暂存
    def test_preferences_default_to_settings_and_skip_writes_nothing(self):
        http = FakeHttp({
            ("GET", SETTINGS_PATH): [(200, SETTINGS)],
            ("POST", SETUP_PATH): [(200, {"ok": True})],
        })
        controller = self.make(http)
        self.assertTrue(controller.load_settings())
        self.assertEqual(controller.preference_value("asr_backend"), "local")
        self.assertTrue(controller.preference_value("auto_summarize_enabled"))
        self.assertFalse(controller.preference_value("diarization_enabled"))
        self.assertTrue(controller.preference_value("ocr_enabled"))
        self.assertEqual(controller.preference_payload(), {})

        controller.skip_preferences()
        self.assertTrue(controller.preferences_skipped)
        self.assertTrue(controller.complete())
        self.assertEqual([call[0] for call in http.methods()],
                         ["GET", "POST"])
        self.assertEqual(http.methods()[-1], ("POST", SETUP_PATH))
        self.assertEqual(http.calls[-1]["payload"],
                         {"privacy_accepted": True, "copyright_accepted": True})

    def test_preference_changes_are_staged_until_complete(self):
        http = FakeHttp({
            ("GET", SETTINGS_PATH): [(200, SETTINGS)],
            ("PUT", SETTINGS_PATH): [(200, {"ok": True})],
            ("POST", SETUP_PATH): [(200, {"ok": True})],
        })
        controller = self.make(http)
        controller.load_settings()
        controller.set_preference("asr_backend", "doubao")
        controller.set_preference("auto_summarize_enabled", False)
        payload = {
            "asr_backend": "doubao",
            "auto_summarize_enabled": False,
        }
        self.assertEqual(controller.preference_payload(), payload)
        self.assertEqual([call[0] for call in http.methods()], ["GET"])

        self.assertTrue(controller.complete())
        self.assertEqual([call[0] for call in http.methods()],
                         ["GET", "PUT", "POST"])
        self.assertEqual(http.calls[1]["url"], BASE + SETTINGS_PATH)
        self.assertEqual(http.calls[1]["payload"], {"values": payload})
        self.assertEqual(http.calls[2]["payload"],
                         {"privacy_accepted": True, "copyright_accepted": True})

    def test_setting_a_value_back_to_current_clears_staged_change(self):
        controller = self.make(FakeHttp({
            ("GET", SETTINGS_PATH): [(200, SETTINGS)]}))
        controller.load_settings()
        controller.set_preference("ocr_enabled", False)
        self.assertEqual(controller.preference_payload(), {"ocr_enabled": False})
        controller.set_preference("ocr_enabled", True)
        self.assertEqual(controller.preference_payload(), {})
        self.assertFalse(controller.preferences_dirty)

    def test_unknown_preference_key_is_rejected(self):
        controller = self.make()
        with self.assertRaises(ValueError):
            controller.set_preference("api_key", "sk-x")
        with self.assertRaises(ValueError):
            controller.set_preference("auto_summarize_enabled", "yes")
        with self.assertRaises(ValueError):
            controller.set_preference("asr_backend", "whisper")

    def test_diarization_forces_asr_on_when_asr_disabled(self):
        settings = dict(SETTINGS, asr_enabled=False)
        controller = self.make(FakeHttp({
            ("GET", SETTINGS_PATH): [(200, settings)]}))
        controller.load_settings()
        controller.set_preference("diarization_enabled", True)
        payload = controller.preference_payload()
        self.assertTrue(payload["diarization_enabled"])
        self.assertTrue(payload["asr_enabled"])

    def test_disabling_every_channel_keeps_asr_on(self):
        settings = dict(SETTINGS, asr_enabled=False)
        controller = self.make(FakeHttp({
            ("GET", SETTINGS_PATH): [(200, settings)]}))
        controller.load_settings()
        controller.set_preference("ocr_enabled", False)
        self.assertTrue(controller.preference_payload()["asr_enabled"])

    def test_skip_preferences_discards_staged_changes(self):
        controller = self.make(FakeHttp({
            ("GET", SETTINGS_PATH): [(200, SETTINGS)]}))
        controller.load_settings()
        controller.set_preference("auto_summarize_enabled", False)
        controller.skip_preferences()
        self.assertFalse(controller.preferences_dirty)
        self.assertEqual(controller.preference_payload(), {})

    # ---------------------------------------------------------------- 云服务
    def test_cloud_step_shows_state_and_can_be_skipped(self):
        http = FakeHttp({("GET", SETTINGS_PATH): [(200, SETTINGS)]})
        controller = self.make(http)
        self.assertTrue(controller.load_settings())
        cloud = {item["label"]: item for item in controller.cloud_items()}
        summary = next(item for label, item in cloud.items() if "AI 总结" in label)
        asr = next(item for label, item in cloud.items() if "语音转写" in label)
        self.assertTrue(summary["configured"])
        self.assertFalse(asr["configured"])
        self.assertIn("deepseek", summary["detail"].lower())

        controller.skip_cloud()
        self.assertTrue(controller.cloud_skipped)
        self.assertTrue(controller.can_leave_step(setup_wizard.STEP_CLOUD))
        self.assertEqual(controller.next_step(setup_wizard.STEP_CLOUD),
                         setup_wizard.STEP_FINISH)

    def test_cloud_state_unknown_when_settings_unreadable(self):
        controller = self.make(FakeHttp({("GET", SETTINGS_PATH): [(500, {})]}))
        self.assertFalse(controller.load_settings())
        cloud = controller.cloud_items()
        self.assertEqual(len(cloud), len(setup_wizard.CLOUD_ROWS))
        self.assertTrue(all(item["configured"] is None for item in cloud))
        self.assertTrue(controller.can_leave_step(setup_wizard.STEP_CLOUD))

    # ---------------------------------------------------------------- 完成
    def test_complete_posts_acknowledgements(self):
        http = FakeHttp({("POST", SETUP_PATH): [(200, {"ok": True, "completed": True})]})
        controller = self.make(http)
        self.assertTrue(controller.complete())
        self.assertTrue(controller.completed)
        self.assertTrue(controller.result())
        self.assertEqual(controller.last_error, "")

        call = http.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], BASE + SETUP_PATH)
        self.assertEqual(call["payload"],
                         {"privacy_accepted": True, "copyright_accepted": True})
        self.assertEqual(call["headers"].get("X-App-Token"), TOKEN)
        self.assertEqual(call["timeout"], 5.0)

    def test_settings_failure_blocks_setup_post_and_can_retry(self):
        http = FakeHttp({
            ("GET", SETTINGS_PATH): [(200, SETTINGS)],
            ("PUT", SETTINGS_PATH): [(400, {"detail": "非法组合"}),
                                     (200, {"ok": True})],
            ("POST", SETUP_PATH): [(200, {"ok": True, "completed": True})],
        })
        controller = self.make(http)
        controller.load_settings()
        controller.set_preference("auto_summarize_enabled", False)

        self.assertFalse(controller.complete())
        self.assertFalse(controller.completed)
        self.assertIn("400", controller.last_error)
        self.assertEqual(http.methods()[-1][0], "PUT")

        self.assertTrue(controller.complete())
        self.assertTrue(controller.completed)
        self.assertEqual([call[0] for call in http.methods()],
                         ["GET", "PUT", "PUT", "POST"])

    def test_complete_failure_can_retry(self):
        http = FakeHttp({("POST", SETUP_PATH): [
            (500, {"detail": "database is locked"}),
            (200, {"ok": True, "completed": True}),
        ]})
        controller = self.make(http)
        self.assertFalse(controller.complete())
        self.assertFalse(controller.completed)
        self.assertIn("500", controller.last_error)
        self.assertTrue(controller.complete())
        self.assertTrue(controller.completed)
        self.assertEqual(len(http.calls), 2)

    def test_complete_rejects_explicit_error_payload(self):
        http = FakeHttp({("POST", SETUP_PATH): [(200, {"ok": False, "error": "保存失败"})]})
        controller = self.make(http)
        self.assertFalse(controller.complete())
        self.assertIn("保存失败", controller.last_error)

    def test_cancel_returns_false(self):
        controller = self.make()
        controller.set_compliance(True, True)
        controller.cancel()
        self.assertTrue(controller.cancelled)
        self.assertFalse(controller.completed)
        self.assertFalse(controller.result())

    def test_cancel_stops_download_polling_state(self):
        http = FakeHttp({
            ("POST", DIARIZATION_DOWNLOAD): [(200, {
                "ok": True, "progress": {"status": "running"}})],
            ("POST", DIARIZATION_CANCEL): [(200, {"ok": True, "cancelled": True})],
        })
        controller = self.make(http)
        controller.start_diarization_download()
        controller.cancel()
        self.assertFalse(controller.download_active())


class AvailabilityTests(unittest.TestCase):
    def test_import_does_not_load_qt(self):
        code = (
            "import sys\n"
            "sys.path.insert(0, " + repr(PACKAGING) + ")\n"
            "import setup_wizard\n"
            "print('qt-loaded=' + str(any(m.split('.')[0] == 'PySide6' for m in sys.modules)))\n"
        )
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        completed = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                                   capture_output=True, text=True, encoding="utf-8",
                                   env=env, timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("qt-loaded=False", completed.stdout)
        self.assertTrue(setup_wizard.WINDOW_TITLE.endswith("首次设置向导"))

    def test_wizard_unavailable_without_pyside(self):
        with mock.patch.object(importlib.util, "find_spec", return_value=None):
            self.assertFalse(setup_wizard.wizard_available())

    def test_wizard_available_follows_find_spec(self):
        expected = importlib.util.find_spec("PySide6") is not None
        self.assertEqual(setup_wizard.wizard_available(), expected)

    def test_run_wizard_returns_false_without_qt(self):
        with mock.patch.object(setup_wizard, "wizard_available", return_value=False):
            self.assertFalse(setup_wizard.run_wizard(BASE, TOKEN))

    def test_run_wizard_skips_off_main_thread(self):
        result = {}

        def worker():
            result["value"] = setup_wizard.run_wizard(BASE, TOKEN)

        with mock.patch.object(setup_wizard, "wizard_available", return_value=True):
            thread = threading.Thread(target=worker)
            thread.start()
            thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertIs(result.get("value"), False)

    def test_import_in_qt_blocked_process(self):
        code = (
            "import sys\n"
            "class Blocker:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name.split('.')[0] == 'PySide6':\n"
            "            raise ImportError('PySide6 blocked')\n"
            "        return None\n"
            "sys.meta_path.insert(0, Blocker())\n"
            "sys.path.insert(0, " + repr(PACKAGING) + ")\n"
            "import setup_wizard\n"
            "print(setup_wizard.WINDOW_TITLE)\n"
            "print('qt-loaded=' + str('PySide6' in sys.modules))\n"
        )
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        completed = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                                   capture_output=True, text=True, encoding="utf-8",
                                   env=env, timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("首次设置向导", completed.stdout)
        self.assertIn("qt-loaded=False", completed.stdout)


class ThemePaletteTests(unittest.TestCase):
    def test_light_theme_uses_blue_accent_palette(self):
        self.assertEqual(setup_wizard.LIGHT_THEME["accent"], "#2563eb")
        self.assertEqual(setup_wizard.LIGHT_THEME["accent_deep"], "#1d4ed8")
        self.assertEqual(setup_wizard.LIGHT_THEME["accent_fg"], "#ffffff")
        self.assertEqual(setup_wizard.LIGHT_THEME["accent_weak"], "#eff6ff")
        self.assertEqual(setup_wizard.LIGHT_THEME["accent_ink"], "#1e40af")

    def test_dark_theme_uses_blue_accent_palette(self):
        self.assertEqual(setup_wizard.DARK_THEME["accent"], "#3b82f6")
        self.assertEqual(setup_wizard.DARK_THEME["accent_deep"], "#60a5fa")
        self.assertEqual(setup_wizard.DARK_THEME["accent_fg"], "#0b1220")

    def test_legacy_teal_colors_are_gone(self):
        with open(setup_wizard.__file__, encoding="utf-8") as handle:
            source = handle.read().lower()
        for legacy in ("#39c5bb", "#2aa89f", "#0c6b64", "#e6f8f6"):
            self.assertNotIn(legacy, source)

    def test_wizard_texts_use_glyphs_available_in_yahei(self):
        """预览发现 U+2713 在雅黑里缺字形（渲染成方框），生产文本不得再用。"""
        for value in (setup_wizard.COMPLIANCE_TEXT, setup_wizard.PRIVACY_ACK,
                      setup_wizard.COPYRIGHT_ACK):
            self.assertNotIn("\u2713", value)
        with open(setup_wizard.__file__, encoding="utf-8") as handle:
            self.assertNotIn("\u2713", handle.read())


@unittest.skipUnless(setup_wizard.wizard_available(), "未安装 PySide6")
class QtViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6 import QtWidgets
        cls.QtWidgets = QtWidgets
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def make(self, responses=None, load_settings=True):
        controller = setup_wizard.WizardController(
            BASE, TOKEN, http=FakeHttp(responses))
        if load_settings:
            controller.load_settings()
        dialog = setup_wizard._build_dialog(controller)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        return controller, dialog

    def base_responses(self, extra=None):
        responses = {
            ("GET", SETTINGS_PATH): [(200, SETTINGS)],
            ("GET", ENVIRONMENT_PATH): [(200, ENV_READY)],
            ("GET", DIARIZATION_PATH): [(200, DIA_MISSING)],
        }
        responses.update(extra or {})
        return responses

    @staticmethod
    def accept_first_page(dialog):
        page = dialog.page(setup_wizard.STEP_WELCOME)
        page.privacy_box.setChecked(True)
        page.copyright_box.setChecked(True)

    def test_window_has_five_pages_in_new_order(self):
        controller, dialog = self.make(self.base_responses())
        self.assertEqual(dialog.windowTitle(), setup_wizard.WINDOW_TITLE)
        self.assertEqual(len(dialog.pageIds()), setup_wizard.STEP_COUNT)
        self.assertEqual(dialog.page_title(setup_wizard.STEP_WELCOME), "欢迎使用视频信息提取台")
        self.assertEqual(dialog.page_title(setup_wizard.STEP_COMPONENTS), "组件与下载")
        self.assertEqual(dialog.page_title(setup_wizard.STEP_PREFERENCES), "处理偏好")
        self.assertEqual(dialog.page_title(setup_wizard.STEP_CLOUD), "云服务（可选）")
        self.assertEqual(dialog.page_title(setup_wizard.STEP_FINISH), "完成")

    def test_dark_theme_style_uses_blue_accent(self):
        controller, dialog = self.make({
            ("GET", SETTINGS_PATH): [(200, dict(SETTINGS, ui_theme="dark"))]})
        self.assertEqual(controller.theme, "dark")
        sheet = dialog.styleSheet()
        self.assertIn(setup_wizard.DARK_THEME["bg"], sheet)
        self.assertIn("#3b82f6", sheet)
        self.assertIn("color: #0b1220", sheet)

    def test_light_theme_style_uses_blue_accent(self):
        controller, dialog = self.make(self.base_responses(), load_settings=False)
        self.assertEqual(controller.theme, "light")
        sheet = dialog.styleSheet()
        self.assertIn("#2563eb", sheet)
        self.assertIn("#1d4ed8", sheet)
        self.assertNotIn("#39c5bb", sheet)

    def test_welcome_page_gates_primary_button(self):
        controller, dialog = self.make(self.base_responses())
        page = dialog.page(setup_wizard.STEP_WELCOME)
        self.assertFalse(page.is_complete())
        self.assertFalse(dialog.primary_button.isEnabled())
        page.privacy_box.setChecked(True)
        self.assertFalse(page.is_complete())
        self.assertFalse(dialog.primary_button.isEnabled())
        page.copyright_box.setChecked(True)
        self.assertTrue(page.is_complete())
        self.assertTrue(dialog.primary_button.isEnabled())
        self.assertTrue(controller.compliance_ready())

    def test_next_moves_through_five_steps(self):
        controller, dialog = self.make(self.base_responses())
        self.accept_first_page(dialog)
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_WELCOME)
        dialog.next()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_COMPONENTS)
        dialog.next()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_PREFERENCES)
        dialog.next()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_CLOUD)
        dialog.next()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_FINISH)

    def test_components_page_shows_three_rows(self):
        controller, dialog = self.make(self.base_responses())
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_COMPONENTS)
        self.assertEqual(page.row_count(), 3)
        badges = [row.badge_text() for row in page.rows]
        self.assertEqual(badges[0], "已就绪")
        self.assertEqual(badges[1], "未下载")
        self.assertEqual(badges[2], "已就绪")

    def test_component_rows_and_footer_button_sizes(self):
        controller, dialog = self.make(self.base_responses())
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        for row in page.rows:
            self.assertEqual((row.action_button.width(),
                              row.action_button.height()), (96, 32))
        for button in (dialog.back_button, dialog.primary_button):
            self.assertEqual(button.height(), 36)
        dialog.next()
        self.assertEqual(dialog.skip_button.height(), 36)

    def test_components_skip_link_advances(self):
        controller, dialog = self.make(self.base_responses())
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        page.skip_all_button.click()
        self.assertTrue(controller.components_skipped)
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_PREFERENCES)

    def test_preferences_page_controls_update_controller(self):
        controller, dialog = self.make(self.base_responses())
        self.accept_first_page(dialog)
        dialog.next()
        dialog.next()
        page = dialog.currentPage()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_PREFERENCES)
        self.assertEqual(page.engine_combo.currentData(), "local")
        self.assertTrue(page.summary_switch.isOn())
        self.assertFalse(page.diarization_switch.isOn())
        self.assertTrue(page.ocr_switch.isOn())

        page.summary_switch.setOn(False)
        page.diarization_switch.setOn(True)
        page.engine_combo.setCurrentIndex(1)
        self.assertFalse(controller.preference_value("auto_summarize_enabled"))
        self.assertTrue(controller.preference_value("diarization_enabled"))
        self.assertEqual(controller.preference_value("asr_backend"), "doubao")

    def test_skip_buttons_exist_on_components_preferences_cloud(self):
        controller, dialog = self.make(self.base_responses())
        self.accept_first_page(dialog)
        dialog.next()
        self.assertFalse(dialog.skip_button.isVisible())
        self.assertTrue(dialog.currentPage().skip_all_button.isVisible())

        dialog.next()
        self.assertTrue(dialog.skip_button.isVisible())
        self.assertEqual(dialog.skip_button.text(), "跳过，使用默认设置")

        dialog.next()
        self.assertTrue(dialog.skip_button.isVisible())
        self.assertEqual(dialog.skip_button.text(), "跳过")

    def test_preferences_skip_advances_without_staged_changes(self):
        controller, dialog = self.make(self.base_responses())
        self.accept_first_page(dialog)
        dialog.next()
        dialog.next()
        page = dialog.currentPage()
        page.summary_switch.setOn(False)
        dialog.skip_button.click()
        self.assertTrue(controller.preferences_skipped)
        self.assertFalse(controller.preferences_dirty)
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_CLOUD)

    def test_cloud_page_lists_four_keys(self):
        controller, dialog = self.make(self.base_responses())
        self.accept_first_page(dialog)
        for _ in range(3):
            dialog.next()
        page = dialog.currentPage()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_CLOUD)
        self.assertEqual(page.card_count(), 4)
        dialog.skip_button.click()
        self.assertTrue(controller.cloud_skipped)
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_FINISH)

    def test_finish_page_writes_preferences_before_setup(self):
        http = FakeHttp(self.base_responses({
            ("PUT", SETTINGS_PATH): [(200, {"ok": True})],
            ("POST", SETUP_PATH): [(200, {"ok": True})],
        }))
        controller = setup_wizard.WizardController(BASE, TOKEN, http=http)
        controller.load_settings()
        dialog = setup_wizard._build_dialog(controller)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        self.accept_first_page(dialog)
        dialog.next()  # 组件
        dialog.next()  # 偏好
        dialog.currentPage().summary_switch.setOn(False)
        dialog.next()  # 云服务
        dialog.next()  # 完成
        page = dialog.currentPage()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_FINISH)
        dialog.primary_button.click()
        self.assertTrue(controller.completed)
        self.assertEqual([call[0] for call in http.methods()][-2:], ["PUT", "POST"])
        self.assertIn("设置完成", page.status_label.text())

    def test_finish_failure_can_retry(self):
        http = FakeHttp(self.base_responses({
            ("POST", SETUP_PATH): [(500, {"detail": "db locked"}),
                                   (200, {"ok": True, "completed": True})],
        }))
        controller = setup_wizard.WizardController(BASE, TOKEN, http=http)
        controller.load_settings()
        dialog = setup_wizard._build_dialog(controller)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        self.accept_first_page(dialog)
        for _ in range(4):
            dialog.next()
        page = dialog.currentPage()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_FINISH)
        dialog.primary_button.click()
        self.assertFalse(controller.completed)
        self.assertIn("500", page.status_label.text())
        self.assertTrue(page.retry_button.isVisible())
        page.retry_button.click()
        self.assertTrue(controller.completed)
        self.assertIn("设置完成", page.status_label.text())

    def test_full_flow_with_download_and_preferences(self):
        http = FakeHttp(self.base_responses({
            ("POST", DIARIZATION_DOWNLOAD): [(200, {
                "ok": True, "progress": {"status": "running"}})],
            ("GET", DIARIZATION_PROGRESS): [
                (200, {"status": "running", "percent": 45.0,
                       "downloaded_bytes": 15_000_000, "total_bytes": 34_293_000}),
                (200, {"status": "done", "percent": 100.0}),
            ],
            ("GET", DIARIZATION_PATH): [(200, DIA_MISSING), (200, DIA_READY)],
            ("PUT", SETTINGS_PATH): [(200, {"ok": True})],
            ("POST", SETUP_PATH): [(200, {"ok": True})],
        }))
        controller = setup_wizard.WizardController(BASE, TOKEN, http=http)
        controller.load_settings()
        dialog = setup_wizard._build_dialog(controller)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        self.accept_first_page(dialog)

        dialog.next()  # 组件
        page = dialog.currentPage()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_COMPONENTS)
        page.rows[1].action_button.click()
        self.assertTrue(controller.download_active())
        dialog._poll_download()
        self.assertEqual(page.rows[1].badge_text(), "下载中 45%")
        dialog._poll_download()
        self.assertEqual(page.rows[1].badge_text(), "已就绪")
        self.assertFalse(controller.download_active())

        dialog.next()  # 偏好
        dialog.currentPage().summary_switch.setOn(False)
        dialog.next()  # 云服务
        dialog.next()  # 完成
        page = dialog.currentPage()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_FINISH)
        summary = " ".join(
            label.text() for label in page.findChildren(self.QtWidgets.QLabel))
        self.assertIn("已下载 2 / 跳过 0", summary)
        dialog.primary_button.click()
        self.assertTrue(controller.completed)
        self.assertEqual([call[0] for call in http.methods()][-2:], ["PUT", "POST"])
        self.assertIn("设置完成", page.status_label.text())

    def test_cancel_download_updates_row_to_cancelled(self):
        http = FakeHttp(self.base_responses({
            ("POST", DIARIZATION_DOWNLOAD): [(200, {
                "ok": True, "progress": {"status": "running"}})],
            ("POST", DIARIZATION_CANCEL): [(200, {"ok": True, "cancelled": True})],
            ("GET", DIARIZATION_PROGRESS): [(200, {
                "status": "failed", "cancelled": True, "percent": 20.0,
                "error": "已取消下载"})],
        }))
        controller = setup_wizard.WizardController(BASE, TOKEN, http=http)
        controller.load_settings()
        dialog = setup_wizard._build_dialog(controller)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        row = page.rows[1]
        row.action_button.click()          # 开始下载
        self.assertEqual(row.badge_text(), "下载中 0%")
        row.action_button.click()          # 取消
        dialog._poll_download()
        self.assertEqual(row.badge_text(), "已取消")
        self.assertEqual(row.action_button.text(), "下载")
        self.assertFalse(controller.download_active())

    def test_closing_dialog_cancels(self):
        controller, dialog = self.make(self.base_responses())
        dialog.reject()
        self.assertTrue(controller.cancelled)
        self.assertFalse(controller.result())

    def test_closing_dialog_cancels_running_download(self):
        http = FakeHttp(self.base_responses({
            ("POST", DIARIZATION_DOWNLOAD): [(200, {
                "ok": True, "progress": {"status": "running"}})],
            ("POST", DIARIZATION_CANCEL): [(200, {"ok": True, "cancelled": True})],
        }))
        controller = setup_wizard.WizardController(BASE, TOKEN, http=http)
        controller.load_settings()
        dialog = setup_wizard._build_dialog(controller)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        page.rows[1].action_button.click()
        self.assertTrue(controller.download_active())
        dialog.reject()
        self.assertTrue(controller.cancelled)
        self.assertIn(("POST", DIARIZATION_CANCEL), http.methods())


if __name__ == "__main__":
    unittest.main()
