# -*- coding: utf-8 -*-
"""PySide6 启动窗回归：懒加载、状态更新、取消/重试语义、与设置向导共存。

Qt 用例全部在 offscreen 平台运行，不创建真实可见窗口；PySide6 缺失时跳过。
"""
import importlib.util
import os
import subprocess
import sys
import threading
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGING = os.path.join(ROOT, "packaging")
if PACKAGING not in sys.path:
    sys.path.insert(0, PACKAGING)

import setup_wizard
import startup_qt

QT_READY = startup_qt.available()


class LazyImportTests(unittest.TestCase):
    def test_module_import_does_not_load_qt(self):
        code = (
            "import sys\n"
            "sys.path.insert(0, " + repr(PACKAGING) + ")\n"
            "import startup_qt\n"
            "print('qt-loaded=' + str('PySide6' in sys.modules))\n"
        )
        env = dict(os.environ, PYTHONIOENCODING="utf-8",
                   QT_QPA_PLATFORM="offscreen")
        completed = subprocess.run(
            [sys.executable, "-c", code], cwd=ROOT, capture_output=True,
            text=True, encoding="utf-8", env=env, timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("qt-loaded=False", completed.stdout)

    def test_available_without_pyside(self):
        with mock.patch.object(importlib.util, "find_spec", return_value=None):
            self.assertFalse(startup_qt.available())

    def test_available_follows_find_spec(self):
        with mock.patch.object(
                importlib.util, "find_spec", return_value=object()) as find:
            self.assertTrue(startup_qt.available())
        find.assert_called_with("PySide6")

    def test_available_handles_find_spec_error(self):
        with mock.patch.object(
                importlib.util, "find_spec", side_effect=ValueError("bad")):
            self.assertFalse(startup_qt.available())

    def test_preload_imports_qt_when_installed(self):
        self.assertEqual(startup_qt.preload(), QT_READY)


class ThemePaletteTests(unittest.TestCase):
    def test_theme_uses_blue_accent_palette(self):
        theme = startup_qt.THEME
        self.assertEqual(theme["accent"], "#2563eb")
        self.assertEqual(theme["accent_deep"], "#1d4ed8")
        self.assertEqual(theme["accent_ink"], "#1e40af")
        self.assertEqual(theme["accent_weak"], "#eff6ff")
        self.assertEqual(theme["accent_fg"], "#ffffff")

    def test_stylesheet_uses_blue_accent_palette(self):
        sheet = startup_qt._stylesheet(startup_qt.THEME)
        self.assertIn("background: #2563eb", sheet)
        self.assertIn("background: #eff6ff", sheet)
        self.assertIn("color: #1e40af", sheet)

    def test_legacy_teal_colors_are_gone(self):
        with open(startup_qt.__file__, encoding="utf-8") as handle:
            source = handle.read().lower()
        for legacy in ("#39c5bb", "#2aa89f", "#0c6b64", "#e6f8f6"):
            self.assertNotIn(legacy, source)


@unittest.skipUnless(QT_READY, "未安装 PySide6")
class StartupWindowQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        modules = startup_qt._load_qt()
        if modules is None:
            raise unittest.SkipTest("PySide6 无法加载")
        cls.QtCore, cls.QtGui, cls.QtWidgets = modules

    def setUp(self):
        self.closed_calls = 0
        self.retry_calls = 0
        self.log_calls = 0
        self.window = startup_qt.StartupWindow(
            on_close=self._on_close,
            on_open_logs=self._on_logs,
            on_retry=self._on_retry,
        )
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        self.window.close()
        app = self.QtWidgets.QApplication.instance()
        if app is not None:
            app.processEvents()

    def _on_close(self):
        self.closed_calls += 1

    def _on_retry(self):
        self.retry_calls += 1

    def _on_logs(self):
        self.log_calls += 1

    def _find(self, kind, name):
        return self.window._widget.findChild(kind, name)

    def test_show_creates_frameless_card_window(self):
        self.window.show()
        self.assertTrue(self.window.is_open)
        self.assertTrue(self.window.visible)
        self.assertIsNotNone(self.QtWidgets.QApplication.instance())
        widget = self.window._widget
        flags = widget.windowFlags()
        self.assertTrue(
            flags & self.QtCore.Qt.WindowType.FramelessWindowHint,
            "启动窗不得使用原生标题栏")
        self.assertFalse(widget.windowIcon().isNull())
        self.assertEqual(self.window.state, "starting")
        self.assertEqual(self.window.stage_text, startup_qt.DEFAULT_STAGE)
        self.assertEqual(widget.windowTitle(), startup_qt.APP_TITLE)
        self.assertGreaterEqual(widget.width(), 540)
        self.assertLessEqual(widget.width(), 700)
        self.assertGreaterEqual(widget.height(), 400)
        self.assertLessEqual(widget.height(), 560)

    def test_stage_elapsed_and_progress_reach_widgets(self):
        self.window.show()
        self.window.set_stage("正在准备本机运行环境")
        self.window.set_elapsed(4)
        self.window.set_progress(42)
        self.assertEqual(self.window.stage_text, "正在准备本机运行环境")
        self.assertEqual(self.window.elapsed_seconds, 4)
        self.assertEqual(self.window.progress_value, 42)
        self.assertEqual(
            self._find(self.QtWidgets.QLabel, "stageText").text(),
            "正在准备本机运行环境")
        self.assertIn("4", self._find(self.QtWidgets.QLabel, "elapsedText").text())
        pill = self._find(self.QtWidgets.QWidget, "progressPill")
        self.assertEqual(pill.value, 42)
        self.assertFalse(pill.busy)

    def test_progress_defaults_to_busy_and_can_resume(self):
        self.window.show()
        pill = self._find(self.QtWidgets.QWidget, "progressPill")
        self.assertTrue(pill.busy)
        self.assertIsNone(self.window.progress_value)
        self.window.set_progress(60)
        self.assertFalse(pill.busy)
        self.window.set_progress(None)
        self.assertTrue(pill.busy)

    def test_long_stage_wraps_inside_card(self):
        self.window.show()
        message = (
            "视频信息提取台已在运行：http://127.0.0.1:8000（可从托盘打开界面）")
        self.window.set_stage(message)
        label = self._find(self.QtWidgets.QLabel, "stageText")
        self.assertEqual(label.text(), message)
        self.assertTrue(label.wordWrap())
        self.assertLessEqual(label.width(), startup_qt.STAGE_TEXT_WIDTH + 1)
        self.window.set_stage("正在启动本机服务")
        self.assertFalse(label.wordWrap())

    def test_cancel_button_fires_close_callback_once(self):
        self.window.show()
        button = self._find(self.QtWidgets.QPushButton, "cancelButton")
        button.click()
        self.assertEqual(self.closed_calls, 1)
        self.assertTrue(self.window.is_closed)
        self.assertFalse(self.window.pump())
        self.assertEqual(self.closed_calls, 1)

    def test_window_close_from_user_fires_close_callback(self):
        self.window.show()
        self.window._widget.close()
        self.assertEqual(self.closed_calls, 1)
        self.assertTrue(self.window.is_closed)

    def test_programmatic_close_does_not_notify(self):
        self.window.show()
        widget = self.window._widget
        self.window.close()
        import shiboken6
        self.assertFalse(shiboken6.isValid(widget), "启动完成后窗口对象应被销毁")
        self.assertEqual(self.closed_calls, 0)
        self.assertTrue(self.window.is_closed)
        self.assertFalse(self.window.is_open)
        self.assertFalse(self.window.pump())

    def test_show_twice_reuses_widget(self):
        self.window.show()
        widget = self.window._widget
        self.window.show()
        self.assertIs(self.window._widget, widget)

    def test_error_state_switches_pages_and_retry_restarts(self):
        self.window.show()
        self.window.show_error("端口被占用")
        self.assertEqual(self.window.state, "error")
        self.assertEqual(self.window.error_message, "端口被占用")
        error_label = self._find(self.QtWidgets.QLabel, "errorText")
        self.assertEqual(error_label.text(), "端口被占用")
        self.assertTrue(error_label.isVisible())
        retry = self._find(self.QtWidgets.QPushButton, "retryButton")
        self.assertTrue(retry.isVisible())
        cancel = self._find(self.QtWidgets.QPushButton, "cancelButton")
        self.assertFalse(cancel.isVisible())
        retry.click()
        self.assertEqual(self.retry_calls, 1)
        self.assertEqual(self.window.state, "starting")
        self.assertEqual(self.window.stage_text, startup_qt.RETRY_STAGE)
        self.assertFalse(error_label.isVisible())
        self.assertTrue(self.window.pump())

    def test_error_exit_button_uses_close_callback(self):
        self.window.show()
        self.window.show_error("启动失败")
        self._find(self.QtWidgets.QPushButton, "exitButton").click()
        self.assertEqual(self.closed_calls, 1)
        self.assertTrue(self.window.is_closed)

    def test_logs_button_invokes_callback_without_closing(self):
        self.window.show()
        self._find(self.QtWidgets.QPushButton, "logsButton").click()
        self.assertEqual(self.log_calls, 1)
        self.assertTrue(self.window.is_open)
        self.assertEqual(self.closed_calls, 0)

    def test_background_stage_is_queued_until_pump(self):
        self.window.show()
        worker = threading.Thread(
            target=self.window.set_stage, args=("后台阶段",))
        worker.start()
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(self.window.stage_text, startup_qt.DEFAULT_STAGE,
                         "工作线程不得直接改 Qt 控件")
        self.assertTrue(self.window.pump())
        self.assertEqual(self.window.stage_text, "后台阶段")

    def test_startup_window_destroy_then_wizard_and_second_window(self):
        self.window.show()
        app = self.QtWidgets.QApplication.instance()
        self.window.close()
        self.assertIsNone(self.window._widget)

        controller = _ControllerStub()
        dialog = setup_wizard._build_dialog(controller)
        try:
            self.assertIs(self.QtWidgets.QApplication.instance(), app,
                          "向导必须复用已有 QApplication")
        finally:
            dialog.close()
            dialog.deleteLater()
            app.processEvents()

        second = startup_qt.StartupWindow()
        try:
            second.show()
            self.assertTrue(second.visible)
        finally:
            second.close()
        self.assertIs(self.QtWidgets.QApplication.instance(), app)

    def test_run_wizard_reuses_existing_application(self):
        self.window.show()
        app = self.QtWidgets.QApplication.instance()
        self.window.close()

        class StubController:
            def __init__(self, base_url, token=None):
                self.completed = True
                self.cancelled = False

            def load_settings(self):
                return True

            def cancel(self):
                self.cancelled = True

        class StubDialog:
            def exec(self):
                return 1

            def deleteLater(self):
                pass

        with mock.patch.object(setup_wizard, "wizard_available",
                               return_value=True), \
                mock.patch.object(setup_wizard, "WizardController",
                                  StubController), \
                mock.patch.object(setup_wizard, "_build_dialog",
                                  return_value=StubDialog()):
            self.assertTrue(setup_wizard.run_wizard("http://127.0.0.1:9"))
        self.assertIs(self.QtWidgets.QApplication.instance(), app)


class _ControllerStub:
    theme = "light"
    completed = False
    cancelled = False
    last_error = ""
    privacy_accepted = False
    copyright_accepted = False
    preferences_skipped = False

    def cancel(self):
        self.cancelled = True

    def complete(self):
        return True

    def compliance_ready(self):
        return False

    def can_leave_step(self, index):
        return True

    def set_compliance(self, kind, value):
        pass

    def set_preference(self, key, value):
        pass

    def preference_value(self, key):
        return None

    def preference_items(self):
        return []

    def component_items(self):
        return []

    def cloud_items(self):
        return []

    def cloud_configured_count(self):
        return 0

    def load_components(self):
        return []

    def load_settings(self):
        return []

    def download_active(self):
        return False

    def poll_download(self):
        return None

    def start_diarization_download(self):
        return None

    def cancel_download(self):
        return None

    def skip_components(self):
        return None

    def skip_cloud(self):
        return None

    def skip_preferences(self):
        return None

    def cloud_provider_options(self, group):
        return [{"label": "DeepSeek", "key": "deepseek"}]


if __name__ == "__main__":
    unittest.main()
