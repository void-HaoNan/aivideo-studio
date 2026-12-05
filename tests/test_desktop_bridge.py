# -*- coding: utf-8 -*-
"""WebView2 原生文件选择桥接回归：返回绝对路径、注入 js_api、无桥接时回退上传。

全部离线：pywebview 用最小替身，不创建真实窗口、不启动服务。
"""
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGING = os.path.join(ROOT, "packaging")
for _path in (ROOT, os.path.join(ROOT, "app"), PACKAGING):
    if _path not in sys.path:
        sys.path.insert(0, _path)

_spec = importlib.util.spec_from_file_location(
    "aivideo_desktop_launcher_bridge",
    os.path.join(PACKAGING, "desktop_launcher.py"))
desktop_launcher = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = desktop_launcher
_spec.loader.exec_module(desktop_launcher)


class _Signal:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self


class _FakeWindow:
    def __init__(self, selected=None, error=None):
        self.selected = selected
        self.error = error
        self.calls = []
        self.events = types.SimpleNamespace(closed=_Signal())

    def create_file_dialog(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.selected


class _FakeWebview:
    OPEN_DIALOG = "open-dialog"

    def __init__(self, window=None):
        self.window = window or _FakeWindow()
        self.js_api = None
        self.started = False
        self.create_window_calls = []

    def create_window(self, title, url, **kwargs):
        self.create_window_calls.append((title, url, kwargs))
        self.js_api = kwargs.get("js_api")
        return self.window

    def start(self):
        self.started = True


class NativeFileBridgeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-bridge-")
        self.addCleanup(self.temp.cleanup)
        self.video = self._touch("视频.mp4")
        self.audio = self._touch("audio.mp3")
        self.text = self._touch("notes.txt")

    def _touch(self, name):
        path = os.path.join(self.temp.name, name)
        with open(path, "wb") as file:
            file.write(b"x")
        return path

    def test_picker_returns_absolute_media_paths_only_and_deduplicates(self):
        window = _FakeWindow(selected=(self.video, self.audio, self.text,
                                       self.video))
        bridge = desktop_launcher.NativeFileBridge().attach(
            window, _FakeWebview(window))

        paths = bridge.pick_media_files()

        self.assertEqual(paths, [os.path.abspath(self.video),
                                 os.path.abspath(self.audio)])
        call = window.calls[0]
        self.assertTrue(call["allow_multiple"])
        self.assertEqual(call["dialog_type"], "open-dialog")
        self.assertIn("*.mp4", call["file_types"][0])

    def test_single_string_result_is_supported(self):
        window = _FakeWindow(selected=self.video)
        bridge = desktop_launcher.NativeFileBridge().attach(
            window, _FakeWebview(window))
        self.assertEqual(bridge.pick_files(), [os.path.abspath(self.video)])

    def test_dialog_cancelled_or_failed_returns_empty_for_upload_fallback(self):
        bridge = desktop_launcher.NativeFileBridge().attach(
            _FakeWindow(selected=None), _FakeWebview())
        self.assertEqual(bridge.pick_media_files(), [])

        window = _FakeWindow(error=RuntimeError("dialog unavailable"))
        bridge = desktop_launcher.NativeFileBridge().attach(
            window, _FakeWebview(window))
        self.assertEqual(bridge.pick_media_files(), [])

    def test_missing_dialog_reports_capabilities_with_upload_fallback(self):
        bridge = desktop_launcher.NativeFileBridge()
        self.assertFalse(bridge.available())
        self.assertEqual(bridge.pick_media_files(), [])
        self.assertEqual(bridge.capabilities(), {
            "native_file_dialog": False,
            "fallback_endpoint": "/api/uploads",
        })
        self.assertEqual(desktop_launcher.UPLOAD_FALLBACK_ENDPOINT,
                         "/api/uploads")

    def test_non_media_and_missing_files_are_filtered(self):
        missing = os.path.join(self.temp.name, "missing.mp4")
        window = _FakeWindow(selected=(self.text, missing, 123, None))
        bridge = desktop_launcher.NativeFileBridge().attach(
            window, _FakeWebview(window))
        self.assertEqual(bridge.pick_media_files(), [])


class DesktopAppBridgeInjectionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-bridge-app-")
        self.addCleanup(self.temp.cleanup)
        self.video = os.path.join(self.temp.name, "clip.mkv")
        with open(self.video, "wb") as file:
            file.write(b"x")

    def test_webview_window_receives_js_api_bridge(self):
        window = _FakeWindow(selected=(self.video,))
        webview = _FakeWebview(window)
        app = desktop_launcher.DesktopApp(
            no_browser=False, window_mode="auto",
            webview_loader=lambda: webview)
        app.url = "http://127.0.0.1:8000"

        backend = app.open_window()

        self.assertEqual(backend, "webview")
        self.assertTrue(webview.started)
        self.assertIs(webview.js_api, app._file_bridge)
        self.assertTrue(webview.js_api.available())
        self.assertEqual(webview.js_api.pick_media_files(),
                         [os.path.abspath(self.video)])
        self.assertEqual(webview.create_window_calls[0][0],
                         desktop_launcher.APP_TITLE)

    def test_browser_fallback_has_no_bridge_and_points_at_uploads(self):
        app = desktop_launcher.DesktopApp(
            no_browser=False, window_mode="auto",
            webview_loader=lambda: None)
        app.url = "http://127.0.0.1:8000"
        with mock.patch.object(desktop_launcher.webbrowser, "open",
                               return_value=True):
            backend = app.open_window()

        self.assertEqual(backend, "browser")
        self.assertEqual(app._file_bridge.pick_media_files(), [])
        self.assertEqual(app._file_bridge.capabilities()["fallback_endpoint"],
                         "/api/uploads")
        self.assertFalse(app._file_bridge.capabilities()["native_file_dialog"])


if __name__ == "__main__":
    unittest.main()
