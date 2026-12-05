# -*- coding: utf-8 -*-
"""首次设置向导离线回归：控制器状态机、HTTP 契约与 Qt 视图。

不联网、不启动服务：HTTP 由假 transport 回放，Qt 用例在 PySide6 缺失时 skipIf，
控制器用例无条件运行。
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


class ControllerTests(unittest.TestCase):
    def make(self, http=None, token=TOKEN):
        return setup_wizard.WizardController(BASE, token, http=http or FakeHttp())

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
                         setup_wizard.STEP_ENVIRONMENT)

    def test_environment_failure_does_not_block(self):
        http = FakeHttp({("GET", ENVIRONMENT_PATH): [(500, {"detail": "boom"})]})
        controller = self.make(http)
        self.assertFalse(controller.load_environment())
        self.assertTrue(controller.environment_error)
        self.assertTrue(controller.can_leave_step(setup_wizard.STEP_ENVIRONMENT))
        self.assertEqual(controller.next_step(setup_wizard.STEP_ENVIRONMENT),
                         setup_wizard.STEP_CLOUD)
        items = controller.environment_items()
        self.assertEqual(len(items), len(setup_wizard.ENVIRONMENT_ROWS))
        self.assertTrue(all(not item["ok"] for item in items))
        self.assertTrue(all(controller.environment_error in item["detail"]
                            for item in items))

    def test_environment_transport_error_does_not_raise(self):
        controller = self.make(FakeHttp(raise_error=OSError("connection refused")))
        self.assertFalse(controller.load_environment())
        self.assertIn("connection refused", controller.environment_error)
        self.assertTrue(controller.can_leave_step(setup_wizard.STEP_ENVIRONMENT))

    def test_environment_items_parse_real_payload(self):
        payload = {
            "ffmpeg": {"ok": True, "path": "C:/bin/ffmpeg.exe", "version": "6.1.1"},
            "ffprobe": {"ok": True, "path": "C:/bin/ffprobe.exe"},
            "curl": {"ok": False, "path": ""},
            "yt_dlp": {"ok": False, "path": ""},
            "edge": {"ok": True, "path": "C:/Edge/msedge.exe"},
            "gpu": {"cuda_available": False, "device_name": "",
                    "fallback_reason": "未检测到可用的 CUDA 设备"},
            "whisper_models": [{"name": "faster-whisper-large-v3-turbo",
                                "complete": True}],
            "diarization_models": [],
            "diarization_ready": False,
            "paths": {},
        }
        http = FakeHttp({("GET", ENVIRONMENT_PATH): [(200, payload)]})
        controller = self.make(http)
        self.assertTrue(controller.load_environment())
        self.assertEqual(controller.environment_error, "")
        items = {item["label"]: item for item in controller.environment_items()}
        ffmpeg = next(item for label, item in items.items() if "FFmpeg" in label)
        self.assertTrue(ffmpeg["ok"])
        self.assertIn("6.1.1", ffmpeg["detail"])
        gpu = next(item for label, item in items.items() if "GPU" in label)
        self.assertFalse(gpu["ok"])
        self.assertIn("CUDA", gpu["detail"])
        models = next(item for label, item in items.items()
                      if "语音识别模型" in label)
        self.assertTrue(models["ok"])
        self.assertIn("faster-whisper-large-v3-turbo", models["detail"])

        call = http.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(call["url"], BASE + ENVIRONMENT_PATH)
        self.assertEqual(call["headers"].get("X-App-Token"), TOKEN)
        self.assertEqual(call["timeout"], 5.0)

    def test_missing_token_sends_no_header(self):
        http = FakeHttp({("GET", ENVIRONMENT_PATH): [(200, {})]})
        controller = setup_wizard.WizardController(BASE, None, http=http)
        controller.load_environment()
        self.assertNotIn("X-App-Token", http.calls[0]["headers"])

    def test_cloud_step_shows_state_and_can_be_skipped(self):
        settings = {"api_key_set": True, "asr_doubao_key_set": False,
                    "ui_theme": "dark"}
        http = FakeHttp({("GET", SETTINGS_PATH): [(200, settings)]})
        controller = self.make(http)
        self.assertTrue(controller.load_settings())
        self.assertEqual(controller.theme, "dark")
        cloud = {item["label"]: item for item in controller.cloud_items()}
        summary = next(item for label, item in cloud.items() if "AI 总结" in label)
        asr = next(item for label, item in cloud.items() if "语音转写" in label)
        self.assertTrue(summary["configured"])
        self.assertFalse(asr["configured"])

        controller.skip_cloud()
        self.assertTrue(controller.cloud_skipped)
        self.assertTrue(controller.can_leave_step(setup_wizard.STEP_CLOUD))
        self.assertEqual(controller.next_step(setup_wizard.STEP_CLOUD),
                         setup_wizard.STEP_DEFAULTS)
        self.assertTrue(all(call["method"] == "GET" for call in http.calls))

    def test_cloud_state_unknown_when_settings_unreadable(self):
        controller = self.make(FakeHttp({("GET", SETTINGS_PATH): [(500, {})]}))
        self.assertFalse(controller.load_settings())
        self.assertTrue(controller.settings_error)
        cloud = controller.cloud_items()
        self.assertTrue(cloud)
        self.assertTrue(all(item["configured"] is None for item in cloud))
        self.assertTrue(controller.can_leave_step(setup_wizard.STEP_CLOUD))

    def test_default_options_are_read_only(self):
        settings = {"auto_summarize_enabled": False, "asr_enabled": True,
                    "ocr_enabled": True, "vision_enabled": False,
                    "diarization_enabled": False, "asr_backend": "local",
                    "ui_theme": "light"}
        http = FakeHttp({("GET", SETTINGS_PATH): [(200, settings)]})
        controller = self.make(http)
        self.assertTrue(controller.load_settings())
        rows = {item["label"]: item["value"] for item in controller.default_items()}
        self.assertEqual(rows["新任务完成后自动 AI 总结"], "关闭")
        self.assertEqual(rows["语音转文字"], "开启")
        self.assertEqual(rows["画面语义理解"], "关闭")
        self.assertEqual(rows["语音识别引擎"], "本地（faster-whisper）")
        self.assertTrue(all(call["payload"] is None for call in http.calls))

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

    def test_complete_failure_can_retry(self):
        http = FakeHttp({("POST", SETUP_PATH): [
            (500, {"detail": "database is locked"}),
            (200, {"ok": True, "completed": True}),
        ]})
        controller = self.make(http)
        self.assertFalse(controller.complete())
        self.assertFalse(controller.completed)
        self.assertFalse(controller.result())
        self.assertIn("500", controller.last_error)

        self.assertTrue(controller.complete())
        self.assertTrue(controller.completed)
        self.assertTrue(controller.result())
        self.assertEqual(controller.last_error, "")
        self.assertEqual(len(http.calls), 2)

    def test_complete_rejects_explicit_error_payload(self):
        http = FakeHttp({("POST", SETUP_PATH): [(200, {"ok": False, "error": "保存失败"})]})
        controller = self.make(http)
        self.assertFalse(controller.complete())
        self.assertFalse(controller.completed)
        self.assertIn("保存失败", controller.last_error)

    def test_cancel_returns_false(self):
        controller = self.make()
        controller.set_compliance(True, True)
        controller.cancel()
        self.assertTrue(controller.cancelled)
        self.assertFalse(controller.completed)
        self.assertFalse(controller.result())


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

    def test_dark_theme_uses_blue_accent_palette(self):
        self.assertEqual(setup_wizard.DARK_THEME["accent"], "#3b82f6")
        self.assertEqual(setup_wizard.DARK_THEME["accent_deep"], "#60a5fa")
        self.assertEqual(setup_wizard.DARK_THEME["accent_fg"], "#0b1220")

    def test_legacy_teal_colors_are_gone(self):
        with open(setup_wizard.__file__, encoding="utf-8") as handle:
            source = handle.read().lower()
        for legacy in ("#39c5bb", "#2aa89f", "#0c6b64", "#e6f8f6"):
            self.assertNotIn(legacy, source)


@unittest.skipUnless(setup_wizard.wizard_available(), "未安装 PySide6")
class QtViewTests(unittest.TestCase):
    SETTINGS = {
        "api_key_set": False, "asr_doubao_key_set": False,
        "vision_api_key_set": False, "search_api_key_set": False,
        "auto_summarize_enabled": True, "asr_enabled": True,
        "ocr_enabled": True, "vision_enabled": False,
        "diarization_enabled": False, "asr_backend": "local",
        "ui_theme": "dark",
    }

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

    @staticmethod
    def accept_first_page(dialog):
        page = dialog.page(setup_wizard.STEP_WELCOME)
        page.privacy_box.setChecked(True)
        page.copyright_box.setChecked(True)
        dialog.next()

    def test_window_title_and_dark_theme(self):
        controller, dialog = self.make({
            ("GET", SETTINGS_PATH): [(200, self.SETTINGS)]})
        self.assertEqual(dialog.windowTitle(), setup_wizard.WINDOW_TITLE)
        self.assertEqual(len(dialog.pageIds()), setup_wizard.STEP_COUNT)
        self.assertEqual(controller.theme, "dark")
        sheet = dialog.styleSheet()
        self.assertIn(setup_wizard.DARK_THEME["bg"], sheet)
        self.assertIn("#3b82f6", sheet)
        self.assertIn("color: #0b1220", sheet)
        self.assertNotIn("#39c5bb", sheet)

    def test_light_theme_style_uses_blue_accent(self):
        controller, dialog = self.make(load_settings=False)
        self.assertEqual(controller.theme, "light")
        sheet = dialog.styleSheet()
        self.assertIn("#2563eb", sheet)
        self.assertIn("#1d4ed8", sheet)
        self.assertNotIn("#39c5bb", sheet)

    def test_welcome_page_gates_next_button(self):
        controller, dialog = self.make()
        page = dialog.page(setup_wizard.STEP_WELCOME)
        self.assertFalse(page.isComplete())
        page.privacy_box.setChecked(True)
        self.assertFalse(page.isComplete())
        page.copyright_box.setChecked(True)
        self.assertTrue(page.isComplete())
        self.assertTrue(controller.compliance_ready())

    def test_closing_dialog_cancels(self):
        controller, dialog = self.make()
        dialog.reject()
        self.assertTrue(controller.cancelled)
        self.assertFalse(controller.result())

    def test_environment_failure_still_allows_next(self):
        controller, dialog = self.make({
            ("GET", ENVIRONMENT_PATH): [(500, {"detail": "boom"})]})
        self.accept_first_page(dialog)
        page = dialog.currentPage()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_ENVIRONMENT)
        self.assertEqual(page.rows_layout.count(),
                         len(setup_wizard.ENVIRONMENT_ROWS))
        self.assertIn("500", page.status.text())
        dialog.next()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_CLOUD)

    def test_skip_cloud_advances_to_defaults(self):
        controller, dialog = self.make({
            ("GET", SETTINGS_PATH): [(200, self.SETTINGS)]})
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_CLOUD)
        self.assertEqual(page.rows_layout.count(),
                         len(setup_wizard.CLOUD_ROWS))
        page.skip_button.click()
        self.assertTrue(controller.cloud_skipped)
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_DEFAULTS)

    def test_finish_page_retries_after_failure(self):
        controller, dialog = self.make({
            ("POST", SETUP_PATH): [(500, {"detail": "db locked"}),
                                   (200, {"ok": True, "completed": True})]})
        self.accept_first_page(dialog)
        for _ in range(3):
            dialog.next()
        page = dialog.currentPage()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_FINISH)
        self.assertFalse(page.isComplete())
        self.assertFalse(controller.completed)
        self.assertIn("500", page.status.text())
        self.assertTrue(page.retry.isVisible())
        page.retry.click()
        self.assertTrue(page.isComplete())
        self.assertTrue(controller.completed)
        self.assertIn("设置完成", page.status.text())
        self.assertFalse(page.retry.isVisible())
        dialog.accept()
        self.assertTrue(controller.result())


if __name__ == "__main__":
    unittest.main()
