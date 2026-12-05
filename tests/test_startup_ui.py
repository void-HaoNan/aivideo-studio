# -*- coding: utf-8 -*-
"""原生启动窗离线回归：状态转换、按钮/标题栏命令映射、关闭语义与矢量图标。

不创建真实窗口、不加载 Win32 DLL：StartupWindow 的 Win32 后端全部由 FakeApi
替代，只验证窗口线程内的状态机与消息分发。真实渲染由 VM 验收。
"""
import ctypes
import os
import sys
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGING = os.path.join(ROOT, "packaging")
for _path in (ROOT, PACKAGING):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import startup_ui


class FakeApi:
    """记录 Win32 调用，并提供可注入的语义消息队列。"""

    def __init__(self):
        self.created = []
        self.shown = []
        self.destroyed = []
        self.redraws = []
        self.rendered = []
        self.resized = []
        self.minimized = []
        self.toggled = []
        self.invalidated = []
        self.timers = []
        self.cursors = []
        self.messages = []
        self.size = (startup_ui.CONTENT_WIDTH, startup_ui.STARTUP_HEIGHT)
        self.maximized = False
        self.quit = False
        self.hwnd = 7001
        self.render_error = None

    def create_window(self, title, width, height, on_message):
        self.created.append((title, width, height))
        self.size = (width, height)
        return self.hwnd

    def show(self, hwnd):
        self.shown.append(hwnd)

    def destroy(self, hwnd):
        self.destroyed.append(hwnd)
        self.redraws.append(hwnd)

    def pump(self, on_message):
        while self.messages:
            event = self.messages.pop(0)
            if event[0] == "quit":
                self.quit = True
                return False
            on_message(*event)
            if self.quit:
                return False
        return True

    def client_size(self, hwnd):
        return self.size

    def render(self, hwnd, view):
        if self.render_error is not None:
            raise self.render_error
        self.rendered.append(view)

    def invalidate(self, hwnd):
        self.invalidated.append(hwnd)

    def resize(self, hwnd, width, height):
        self.resized.append((hwnd, width, height))
        self.size = (width, height)
        return True

    def minimize(self, hwnd):
        self.minimized.append(hwnd)

    def toggle_maximize(self, hwnd):
        self.toggled.append(hwnd)
        self.maximized = not self.maximized
        return self.maximized

    def is_maximized(self, hwnd):
        return self.maximized

    def set_timer(self, hwnd, interval_ms):
        self.timers.append((hwnd, interval_ms))

    def stop_timer(self, hwnd):
        self.timers.append((hwnd, None))

    def set_cursor(self, cursor):
        self.cursors.append(cursor)

    def push(self, *event):
        self.messages.append(tuple(event))


class WndprocUser32:
    """最小的 user32 替身，只覆盖 _wndproc 用到的同步调用。"""

    def __init__(self):
        self.def_calls = []
        self.client_size = (560, 430)
        self.captured = []
        self.session = []
        self.timers = []

    def GetClientRect(self, hwnd, pointer):
        rect = ctypes.cast(
            pointer, ctypes.POINTER(startup_ui.RECT)).contents
        rect.left = 0
        rect.top = 0
        rect.right, rect.bottom = self.client_size
        return 1

    def ScreenToClient(self, hwnd, pointer):
        return 1

    def DefWindowProcW(self, hwnd, message, wparam, lparam):
        self.def_calls.append((message, wparam, lparam))
        return 77

    def SetCapture(self, hwnd):
        self.captured.append(hwnd)
        return 0

    def ReleaseCapture(self):
        self.captured.append(None)
        return 1

    def TrackMouseEvent(self, pointer):
        return 1

    def MonitorFromWindow(self, hwnd, flags):
        return 0

    def GetMonitorInfoW(self, monitor, pointer):
        return 0

    def SetTimer(self, hwnd, timer_id, interval, callback):
        self.timers.append(("set", hwnd, timer_id, interval))
        return 1

    def KillTimer(self, hwnd, timer_id):
        self.timers.append(("kill", hwnd, timer_id))
        return 1


def _make_wndproc_backend():
    backend = object.__new__(startup_ui._Win32Backend)
    backend.user32 = WndprocUser32()
    backend._callbacks = {}
    backend._scales = {}
    backend._fonts = {}
    backend._hwnds = {7}
    backend._scale_for = lambda hwnd: 1.0
    backend._apply_region = lambda hwnd: None
    backend._outer_size = lambda width, height, scale: (width, height)
    return backend


class DestroyUser32:
    """记录 DestroyWindow / RedrawWindow，不加载真实 DLL。"""

    def __init__(self, destroy_result=1, redraw_result=1,
                 redraw_error=None):
        self.destroy_result = destroy_result
        self.redraw_result = redraw_result
        self.redraw_error = redraw_error
        self.calls = []

    def DestroyWindow(self, hwnd):
        self.calls.append(("destroy", hwnd))
        return self.destroy_result

    def RedrawWindow(self, hwnd, rect, region, flags):
        self.calls.append(("redraw", hwnd, rect, region, flags))
        if self.redraw_error is not None:
            raise self.redraw_error
        return self.redraw_result


def _make_destroy_backend(user32):
    backend = object.__new__(startup_ui._Win32Backend)
    backend.user32 = user32
    backend._hwnds = {11}
    backend._fonts = {}
    backend._scales = {}
    backend._callbacks = {}
    return backend


class BrokenGdi:
    """记录 GDI 对象；绘图函数按需抛错，验证 finally 清理。"""

    def __init__(self, fail_on):
        self.fail_on = fail_on
        self.deleted = []
        self.selected = []
        self.next_object = 100

    def _new(self):
        self.next_object += 1
        return self.next_object

    def CreateSolidBrush(self, color):
        return self._new()

    def CreatePen(self, style, width, color):
        return self._new()

    def ExtCreatePen(self, style, width, brush, count, pointer):
        return self._new()

    def GetStockObject(self, index):
        return self._new()

    def SelectObject(self, hdc, obj):
        self.selected.append(obj)
        return 999

    def DeleteObject(self, obj):
        self.deleted.append(obj)
        return 1

    def Rectangle(self, *args):
        if self.fail_on == "Rectangle":
            raise RuntimeError("rectangle failed")
        return 1

    def RoundRect(self, *args):
        if self.fail_on == "RoundRect":
            raise RuntimeError("round rect failed")
        return 1

    def Ellipse(self, *args):
        if self.fail_on == "Ellipse":
            raise RuntimeError("ellipse failed")
        return 1

    def MoveToEx(self, *args):
        if self.fail_on == "MoveToEx":
            raise RuntimeError("move failed")
        return 1

    def LineTo(self, *args):
        if self.fail_on == "LineTo":
            raise RuntimeError("line failed")
        return 1


def _lparam(x, y):
    return (int(y) << 16) | (int(x) & 0xFFFF)


def _find(items, command):
    for item in items:
        if item.command == command:
            return item
    raise AssertionError(f"缺少命令按钮：{command}")


class AccentThemeTests(unittest.TestCase):
    def test_accent_tokens_are_blue(self):
        self.assertEqual(startup_ui.ACCENT, "#2563eb")
        self.assertEqual(startup_ui._rgb("#2563eb"), 0x00EB6325)
        self.assertEqual(startup_ui._rgb("#1d4ed8"), 0x00D84E1D)
        self.assertEqual(startup_ui._rgb("#1e40af"), 0x00AF401E)
        self.assertEqual(startup_ui._rgb("#eff6ff"), 0x00FFF6EF)
        self.assertEqual(startup_ui._rgb("#3b82f6"), 0x00F6823B)

    def test_backend_colors_use_colorref_byte_order(self):
        backend = startup_ui._Win32Backend
        self.assertEqual(backend.COLOR_ACCENT, 0x00EB6325)
        self.assertEqual(backend.COLOR_ACCENT_DEEP, 0x00D84E1D)
        self.assertEqual(backend.COLOR_ACCENT_INK, 0x00AF401E)
        self.assertEqual(backend.COLOR_ACCENT_WEAK, 0x00FFF6EF)

    def test_legacy_teal_colors_are_gone(self):
        with open(startup_ui.__file__, encoding="utf-8") as handle:
            source = handle.read().lower()
        for legacy in ("#39c5bb", "#2aa89f", "#0c6b64", "#e6f8f6", "#55d2c9"):
            self.assertNotIn(legacy, source)


class StartupWindowTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeApi()
        self.closed = []
        self.logs = []
        self.retries = []
        self.window = startup_ui.StartupWindow(
            on_close=lambda: self.closed.append(True),
            on_open_logs=lambda: self.logs.append(True),
            on_retry=lambda: self.retries.append(True),
            api=self.api,
        )

    def tearDown(self):
        if not self.window.is_closed:
            self.window.close()

    def _click(self, item):
        rect = getattr(item, "rect", item)
        x, y = rect.center
        self.api.push("mousedown", x, y)
        self.api.push("mouseup", x, y)
        self.window.pump()

    def test_visual_contract_matches_preview(self):
        self.assertEqual(startup_ui.CONTENT_WIDTH, 560)
        self.assertEqual(startup_ui.TITLEBAR_HEIGHT, 42)
        self.assertEqual(startup_ui.ACCENT, "#2563eb")
        self.assertEqual(tuple(startup_ui.FONT_FAMILIES),
                         ("Segoe UI", "Microsoft YaHei"))
        view = self.window.view
        self.assertEqual(view.width, 560)
        self.assertEqual(view.accent, "#2563eb")
        self.assertEqual(view.font_family, "Segoe UI")
        self.assertEqual(view.cjk_font_family, "Microsoft YaHei")
        self.assertEqual(view.title, "正在启动视频信息提取台")
        self.assertEqual(view.stage_text, "正在启动本机服务")
        self.assertEqual(view.elapsed_text, "已等待 0 秒")
        self.assertTrue(view.show_progress)
        self.assertIsNone(view.progress_value)
        self.assertTrue(view.progress_indeterminate)
        self.assertEqual(
            {item.command for item in view.controls},
            {"minimize", "maximize", "close"})

    def test_show_creates_single_window_and_is_idempotent(self):
        self.window.show()
        self.window.show()
        self.assertEqual(len(self.api.created), 1)
        title, width, height = self.api.created[0]
        self.assertIn("视频信息提取台", title)
        self.assertEqual((width, height), (560, startup_ui.STARTUP_HEIGHT))
        self.assertEqual(self.api.shown[0], self.api.hwnd)
        self.assertTrue(self.window.is_open)

    def test_stage_and_elapsed_updates(self):
        self.window.set_stage("正在读取本机配置")
        self.window.set_elapsed(7)
        self.window.show()
        self.assertEqual(self.window.view.stage_text, "正在读取本机配置")
        self.assertEqual(self.window.view.elapsed_text, "已等待 7 秒")

        self.window.set_stage("正在等待本机服务就绪")
        self.window.set_elapsed(12)
        self.assertEqual(self.window.view.stage_text, "正在等待本机服务就绪")
        self.assertEqual(self.window.view.elapsed_text, "已等待 12 秒")

        self.window.set_stage("   ")
        self.window.set_elapsed(-3)
        self.assertEqual(self.window.view.stage_text, "正在等待本机服务就绪")
        self.assertEqual(self.window.view.elapsed_text, "已等待 0 秒")

    def test_setters_do_not_fabricate_percentage(self):
        self.window.show()
        self.window.set_stage("正在打开界面")
        self.window.set_elapsed(3)
        view = self.window.view
        labels = [view.stage_text, view.elapsed_text]
        labels.extend(item.label for item in view.buttons)
        self.assertFalse(any("%" in label for label in labels))
        self.assertIsNone(view.progress_value)
        self.assertFalse(hasattr(view, "progress_percent"))

    def test_failure_shows_reason_and_retry_logs_exit_without_progress(self):
        self.window.show()
        self.window.show_error("端口 8000 被其他程序占用")
        view = self.window.view
        self.assertEqual(self.window.state, "error")
        self.assertEqual(view.title, "启动失败")
        self.assertEqual(view.error_message, "端口 8000 被其他程序占用")
        self.assertFalse(view.show_progress)
        self.assertIsNone(view.progress_value)
        self.assertEqual(
            {item.command for item in view.buttons},
            {"retry", "open_logs", "exit"})
        self.assertEqual(self.api.resized[-1],
                         (self.api.hwnd, 560, startup_ui.ERROR_HEIGHT))
        self.assertNotIn("%", view.error_message)

    def test_error_window_regrows_after_restore_from_smaller_size(self):
        self.window.show_error("本机服务启动失败")
        self.window.show()
        self.api.size = (560, startup_ui.STARTUP_HEIGHT)
        self.api.push("resize")
        self.window.pump()
        self.assertEqual(self.api.resized[-1],
                         (self.api.hwnd, 560, startup_ui.ERROR_HEIGHT))
        self.assertEqual(self.window.view.height, startup_ui.ERROR_HEIGHT)
        self.assertTrue(_find(self.window.view.buttons, "retry").primary)

    def test_show_error_defaults_to_actionable_message(self):
        self.window.show_error("   ")
        self.window.show()
        self.assertEqual(self.window.view.error_message,
                         "启动失败，请查看日志。")

    def test_open_logs_button_calls_callback_and_keeps_window(self):
        self.window.show()
        self._click(_find(self.window.view.buttons, "open_logs"))
        self.assertEqual(self.logs, [True])
        self.assertTrue(self.window.is_open)
        self.assertEqual(self.window.state, "starting")

    def test_error_logs_retry_and_exit_mapping(self):
        self.window.show_error("本机服务启动失败")
        self.window.show()
        self._click(_find(self.window.view.buttons, "open_logs"))
        self.assertEqual(self.logs, [True])
        self.assertEqual(self.window.state, "error")

        self._click(_find(self.window.view.buttons, "retry"))
        self.assertEqual(self.retries, [True])
        self.assertEqual(self.window.state, "starting")
        self.assertTrue(self.window.view.show_progress)
        self.assertEqual(self.window.view.stage_text,
                         startup_ui.RETRY_STAGE)
        self.assertEqual(self.api.resized[-1],
                         (self.api.hwnd, 560, startup_ui.STARTUP_HEIGHT))
        self.assertEqual(
            {item.command for item in self.window.view.buttons},
            {"open_logs"})
        self.assertEqual(self.retries, [True])

        self.window.show_error("第二次失败")
        self._click(_find(self.window.view.buttons, "exit"))
        self.assertEqual(self.closed, [True])
        self.assertFalse(self.window.is_open)
        self.assertFalse(self.window.pump())

    def test_user_close_notifies_once_and_pump_stops(self):
        self.window.show()
        self.api.push("close")
        self.assertTrue(self.window.pump() is False)
        self.assertEqual(self.closed, [True])
        self.assertEqual(self.api.destroyed, [self.api.hwnd])
        self.assertEqual(self.window.state, "closed")
        self.assertFalse(self.window.pump())
        self.assertEqual(self.closed, [True])
        self.assertEqual(len(self.api.destroyed), 1)

    def test_programmatic_close_is_silent_and_idempotent(self):
        self.window.show()
        self.window.close()
        self.window.close()
        self.assertEqual(self.closed, [])
        self.assertEqual(self.api.destroyed, [self.api.hwnd])
        self.assertFalse(self.window.pump())
        self.window.set_stage("关闭后不再更新")
        self.assertEqual(self.window.state, "closed")

    def test_titlebar_controls_map_to_window_commands(self):
        self.window.show()
        controls = {item.command: item for item in self.window.view.controls}
        self._click(controls["minimize"].rect)
        self.assertEqual(self.api.minimized, [self.api.hwnd])
        self.assertTrue(self.window.is_open)

        self._click(controls["maximize"].rect)
        self.assertEqual(self.api.toggled, [self.api.hwnd])
        self.assertTrue(self.api.maximized)
        icons = {item.command: item.icon for item in self.window.view.controls}
        self.assertEqual(icons["maximize"], "restore")

        self._click(self.window.view.controls[-1].rect)
        self.assertEqual(self.closed, [True])
        self.assertFalse(self.window.is_open)

    def test_caption_double_click_toggles_maximize_but_buttons_do_not(self):
        self.window.show()
        view = self.window.view
        self.api.push("doubleclick", view.width // 2, 20)
        self.window.pump()
        self.assertEqual(self.api.toggled, [self.api.hwnd])

        control = _find(view.controls, "minimize")
        self.api.push("doubleclick", *control.rect.center)
        self.window.pump()
        self.assertEqual(len(self.api.toggled), 1)

    def test_control_icons_are_gdi_vector_paths_not_unicode_glyphs(self):
        self.assertEqual(startup_ui.CONTROL_ICON_STROKE, 1.8)
        minimize = startup_ui.control_icon_segments("minimize", 0, 0, 16)
        close = startup_ui.control_icon_segments("close", 0, 0, 16)
        maximize = startup_ui.control_icon_segments("maximize", 0, 0, 16)
        self.assertEqual(len(minimize), 1)
        self.assertEqual(len(minimize[0]), 2)
        self.assertEqual(minimize[0][0][1], minimize[0][1][1])
        self.assertEqual(len(close), 2)
        self.assertEqual(len(maximize), 4)
        for polyline in minimize + close + maximize:
            for x, y in polyline:
                self.assertGreaterEqual(min(x, y), 0)
                self.assertLessEqual(max(x, y), 16)

        with open(os.path.join(PACKAGING, "startup_ui.py"),
                  encoding="utf-8") as file:
            source = file.read()
        for glyph in ("×", "✕", "✖", "—", "□", "❐", "🗕", "🗖", "🗙"):
            self.assertNotIn(glyph, source)

    def test_double_click_sequence_on_logs_executes_once(self):
        self.window.show()
        rect = _find(self.window.view.buttons, "open_logs").rect
        x, y = rect.center
        for event in ("mousedown", "mouseup", "doubleclick", "mouseup"):
            self.api.push(event, x, y)
        self.window.pump()
        self.assertEqual(self.logs, [True])
        self.assertTrue(self.window.is_open)

    def test_double_click_sequence_on_retry_does_not_open_logs(self):
        self.window.show_error("本机服务启动失败")
        self.window.show()
        rect = _find(self.window.view.buttons, "retry").rect
        x, y = rect.center
        for event in ("mousedown", "mouseup", "doubleclick", "mouseup"):
            self.api.push(event, x, y)
        self.window.pump()
        self.assertEqual(self.retries, [True])
        self.assertEqual(self.logs, [])
        self.assertEqual(self.window.state, "starting")

    def test_titlebar_double_click_sequence_toggles_once(self):
        self.window.show()
        x, y = self.window.view.width // 2, 20
        for event in ("mousedown", "mouseup", "doubleclick", "mouseup"):
            self.api.push(event, x, y)
        self.window.pump()
        self.assertEqual(self.api.toggled, [self.api.hwnd])

    def test_caption_doubleclick_message_toggles_maximize(self):
        self.window.show()
        self.window._on_message("caption_doubleclick")
        self.assertEqual(self.api.toggled, [self.api.hwnd])

    def test_window_class_has_double_click_style(self):
        self.assertEqual(startup_ui._Win32Backend.CS_DBLCLKS, 0x0008)
        self.assertTrue(
            startup_ui._Win32Backend.CLASS_STYLE
            & startup_ui._Win32Backend.CS_DBLCLKS)

    def test_construction_is_lazy_and_headless_is_explicit(self):
        class SpyApi(FakeApi):
            instances = 0

            def __init__(self):
                type(self).instances += 1
                super().__init__()

        with mock.patch.object(startup_ui.sys, "platform", "win32"):
            with mock.patch.object(startup_ui, "_Win32Backend", SpyApi):
                window = startup_ui.StartupWindow()
                self.assertEqual(SpyApi.instances, 0)
                self.assertFalse(window.is_open)
                window.show()
                self.assertEqual(SpyApi.instances, 1)
                window.close()

        headless = startup_ui.StartupWindow(enabled=False)
        self.assertFalse(headless.enabled)
        self.assertTrue(headless.is_headless)
        headless.show()
        self.assertTrue(headless.is_open)
        self.assertEqual(headless.state, "starting")
        headless.close()

        factory = startup_ui.StartupWindow.headless()
        self.assertFalse(factory.enabled)
        self.assertTrue(factory.is_headless)
        factory.show()
        factory.close()

        flag = startup_ui.StartupWindow(headless=True)
        self.assertFalse(flag.enabled)
        self.assertTrue(flag.is_headless)
        flag.close()

    def test_destroy_event_stops_timer_without_second_destroy(self):
        self.window.show()
        self.api.push("destroy")
        self.window.pump()
        self.assertTrue(self.window.is_closed)
        self.assertEqual(self.api.destroyed, [])
        self.assertEqual(self.api.timers[-1], (self.api.hwnd, None))

    @unittest.skipUnless(sys.platform == "win32", "Win32 only")
    def test_construction_does_not_touch_win_dll(self):
        with mock.patch.object(
                ctypes, "WinDLL",
                side_effect=AssertionError("WinDLL must be lazy")):
            window = startup_ui.StartupWindow()
            self.assertFalse(window.is_open)
            window.close()

    def test_gui_init_failure_is_raised_by_show(self):
        class BrokenApi:
            def __init__(self):
                raise RuntimeError("gui unavailable")

        with mock.patch.object(startup_ui.sys, "platform", "win32"):
            with mock.patch.object(startup_ui, "_Win32Backend", BrokenApi):
                window = startup_ui.StartupWindow()
                self.assertFalse(window.is_open)
                with self.assertRaises(RuntimeError):
                    window.show()
                self.assertFalse(window.is_open)
                window.close()

    def test_set_elapsed_rejects_non_finite_values(self):
        self.window.set_elapsed(5)
        self.window.set_elapsed(float("inf"))
        self.window.set_elapsed(float("-inf"))
        self.window.set_elapsed(float("nan"))
        self.window.set_elapsed("inf")
        self.assertEqual(self.window.view.elapsed_text, "已等待 5 秒")

    def test_minimum_height_tracks_error_state(self):
        self.assertEqual(
            self.window._on_message("minheight"), startup_ui.STARTUP_HEIGHT)
        self.window.show_error("本机服务启动失败")
        self.assertEqual(
            self.window._on_message("minheight"), startup_ui.ERROR_HEIGHT)

    def test_timer_starts_stops_and_restarts(self):
        self.window.show()
        self.assertEqual(self.api.timers[-1], (self.api.hwnd, 40))
        self.window.show_error("本机服务启动失败")
        self.assertEqual(self.api.timers[-1], (self.api.hwnd, None))
        self.api.push("command", "retry")
        self.window.pump()
        self.assertEqual(self.api.timers[-1], (self.api.hwnd, 40))
        self.window.close()
        self.assertEqual(self.api.timers[-1], (self.api.hwnd, None))

    @unittest.skipUnless(sys.platform == "win32", "Win32 only")
    def test_real_wndproc_maps_messages_and_caption_double_click(self):
        backend = _make_wndproc_backend()
        events = []

        def on_message(event, *args):
            events.append((event,) + args)
            if event == "nchittest":
                return "caption"
            return None

        backend._callbacks[7] = on_message

        backend._wndproc(7, backend.WM_CLOSE, 0, 0)
        backend._wndproc(7, backend.WM_TIMER, 1, 0)
        backend._wndproc(7, backend.WM_MOUSEMOVE, 0, _lparam(10, 20))
        backend._wndproc(7, backend.WM_LBUTTONDOWN, 0, _lparam(10, 20))
        backend._wndproc(7, backend.WM_LBUTTONUP, 0, _lparam(10, 20))
        backend._wndproc(7, backend.WM_LBUTTONDBLCLK, 0, _lparam(10, 20))
        self.assertIn(("close",), events)
        self.assertIn(("timer",), events)
        self.assertIn(("mousemove", 10.0, 20.0), events)
        self.assertIn(("mousedown", 10.0, 20.0), events)
        self.assertIn(("mouseup", 10.0, 20.0), events)
        self.assertIn(("doubleclick", 10.0, 20.0), events)

        result = backend._wndproc(
            7, backend.WM_NCLBUTTONDBLCLK,
            backend.HTCAPTION, 0)
        self.assertEqual(result, 0)
        self.assertIn(("caption_doubleclick",), events)

        self.assertEqual(
            backend._wndproc(7, backend.WM_NCHITTEST, 0, _lparam(100, 20)),
            backend.HTCAPTION)
        self.assertEqual(
            backend._wndproc(7, backend.WM_NCHITTEST, 0, _lparam(600, 20)),
            77)
        self.assertTrue(backend.user32.def_calls)

    @unittest.skipUnless(sys.platform == "win32", "Win32 only")
    def test_real_wndproc_uses_error_minimum_height(self):
        backend = _make_wndproc_backend()
        backend._outer_size = lambda width, height, scale: (width, height)
        events = []

        def on_message(event, *args):
            events.append(event)
            if event == "minheight":
                return startup_ui.ERROR_HEIGHT
            return None

        backend._callbacks[7] = on_message
        info = startup_ui.MINMAXINFO()
        backend._wndproc(
            7, backend.WM_GETMINMAXINFO, 0, ctypes.addressof(info))
        self.assertIn("minheight", events)
        self.assertEqual(info.ptMinTrackSize.y, startup_ui.ERROR_HEIGHT)

    def test_real_wndproc_ignores_resize_while_minimized(self):
        backend = _make_wndproc_backend()
        events = []
        backend._callbacks[7] = lambda event, *args: events.append(event)
        backend._wndproc(7, backend.WM_SIZE, 1, 0)
        self.assertNotIn("resize", events)
        backend._wndproc(7, backend.WM_SIZE, 0, 0)
        self.assertIn("resize", events)

    def test_real_backend_timer_mapping(self):
        backend = _make_wndproc_backend()
        backend.set_timer(7, 40)
        backend.stop_timer(7)
        self.assertEqual(backend.user32.timers, [
            ("set", 7, 1, 40),
            ("kill", 7, 1),
        ])

    def test_close_records_redraw_after_backend_destroy(self):
        self.window.show()
        self.window.close()
        self.assertEqual(self.api.destroyed, [self.api.hwnd])
        self.assertEqual(self.api.redraws, [self.api.hwnd])

    def test_headless_destroy_records_redraw(self):
        backend = startup_ui._HeadlessBackend()
        hwnd = backend.create_window("启动窗", 560, 430, lambda *args: None)
        backend.destroy(hwnd)
        self.assertEqual(backend.redraws, [hwnd])

    def test_real_backend_redraws_desktop_after_destroy(self):
        user32 = DestroyUser32()
        backend = _make_destroy_backend(user32)
        backend.destroy(11)

        self.assertEqual(user32.calls[0], ("destroy", 11))
        self.assertEqual(len(user32.calls), 2)
        action, hwnd, rect, region, flags = user32.calls[1]
        required = 0x0001 | 0x0080 | 0x0100
        self.assertEqual(action, "redraw")
        self.assertIsNone(hwnd)
        self.assertIsNone(rect)
        self.assertIsNone(region)
        self.assertEqual(flags & required, required)
        self.assertEqual(backend._hwnds, set())

    def test_real_backend_does_not_redraw_when_destroy_fails(self):
        user32 = DestroyUser32(destroy_result=0)
        backend = _make_destroy_backend(user32)
        backend.destroy(11)
        self.assertEqual(user32.calls, [("destroy", 11)])

    def test_real_backend_contains_redraw_error(self):
        user32 = DestroyUser32(redraw_error=RuntimeError("redraw failed"))
        backend = _make_destroy_backend(user32)
        backend.destroy(11)
        self.assertEqual(user32.calls[0], ("destroy", 11))
        self.assertEqual(len(user32.calls), 2)

    def test_gdi_helpers_cleanup_objects_on_failure(self):
        backend = object.__new__(startup_ui._Win32Backend)
        backend._fonts = {}

        fill_gdi = BrokenGdi("Rectangle")
        backend.gdi32 = fill_gdi
        with self.assertRaises(RuntimeError):
            backend._fill(1, 0, 0, 10, 10, 0)
        self.assertTrue(fill_gdi.deleted)

        rect_gdi = BrokenGdi("RoundRect")
        backend.gdi32 = rect_gdi
        with self.assertRaises(RuntimeError):
            backend._round_rect(
                1, startup_ui.Rect(0, 0, 10, 10), 2, fill=1, border=2)
        self.assertEqual(len(rect_gdi.deleted), 2)

        icon_gdi = BrokenGdi("MoveToEx")
        backend.gdi32 = icon_gdi
        with self.assertRaises(RuntimeError):
            backend._draw_control_icon(
                1, "close", startup_ui.Rect(0, 0, 16, 16), 1.0, 0)
        self.assertTrue(icon_gdi.deleted)

    def test_paint_interior_is_near_white_without_grid_or_blobs(self):
        backend = object.__new__(startup_ui._Win32Backend)
        fills = []
        lines = []
        ellipses = []
        backend._fill = lambda hdc, x, y, w, h, color: fills.append(
            (x, y, w, h, color))
        backend._line = lambda *args: lines.append(args)
        backend._ellipse = lambda *args: ellipses.append(args)
        backend._draw_titlebar = lambda *args: None
        backend._draw_starting = lambda *args: None
        backend._draw_footer = lambda *args: None

        backend._paint(1, self.window.view, 560, 430, 1.0)

        self.assertTrue(fills)
        base = fills[0][4]
        red = base & 0xFF
        green = (base >> 8) & 0xFF
        blue = (base >> 16) & 0xFF
        self.assertGreaterEqual(min(red, green, blue), 250)
        self.assertEqual(lines, [])
        self.assertEqual(ellipses, [])

    def test_titlebar_keeps_top_highlight_without_grid(self):
        backend = object.__new__(startup_ui._Win32Backend)
        lines = []
        backend._fill = lambda *args: None
        backend._line = lambda *args: lines.append(args)
        backend._draw_brand = lambda *args: None
        backend._text = lambda *args, **kwargs: None
        backend._draw_control_icon = lambda *args: None

        backend._draw_titlebar(1, self.window.view, 1.0)

        highlight = startup_ui._rgb("#ffffff")
        self.assertTrue(any(
            args[2] == 0 and args[4] == 0 and args[5] == highlight
            for args in lines))

    def test_paint_renders_current_view(self):
        self.window.show()
        self.window.set_stage("正在等待本机服务就绪")
        self.window.set_elapsed(5)
        self.api.push("paint")
        self.window.pump()
        self.assertTrue(self.api.rendered)
        view = self.api.rendered[-1]
        self.assertEqual(view.stage_text, "正在等待本机服务就绪")
        self.assertEqual(view.elapsed_text, "已等待 5 秒")
        self.assertEqual(view.progress_value, None)

    def test_render_exception_does_not_break_pump(self):
        self.window.show()
        self.api.render_error = RuntimeError("gdi failed")
        with self.assertLogs("aivideo.startup_ui", level="ERROR"):
            self.api.push("paint")
            self.assertTrue(self.window.pump())
        self.assertTrue(self.window.is_open)

    def test_show_requires_creating_thread_and_worker_updates_are_queued(self):
        failure = []

        def wrong_show():
            try:
                self.window.show()
            except RuntimeError as exc:
                failure.append(str(exc))

        worker = threading.Thread(target=wrong_show)
        worker.start()
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertTrue(failure)
        self.assertEqual(self.api.created, [])

        self.window.show()
        self.window.set_stage("正在启动本机服务")
        worker = threading.Thread(
            target=self.window.set_stage, args=("正在后台加载服务",))
        worker.start()
        worker.join(5)
        self.assertEqual(self.window.view.stage_text, "正在启动本机服务")
        self.window.pump()
        self.assertEqual(self.window.view.stage_text, "正在后台加载服务")

    def test_pump_before_show_and_quit_message(self):
        self.assertFalse(self.window.pump())
        self.window.show()
        self.api.push("quit")
        self.assertFalse(self.window.pump())
        self.assertTrue(self.window.is_closed)
        self.assertEqual(self.closed, [])
        self.assertEqual(self.api.destroyed, [self.api.hwnd])
        self.assertEqual(self.api.timers[-1], (self.api.hwnd, None))

    def test_show_after_close_is_ignored(self):
        self.window.close()
        self.window.show()
        self.assertEqual(self.api.created, [])
        self.window.set_elapsed(3)
        self.assertEqual(self.window.view.elapsed_text, "已等待 0 秒")


if __name__ == "__main__":
    unittest.main()
