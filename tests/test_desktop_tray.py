# -*- coding: utf-8 -*-
"""原生系统托盘离线回归：菜单映射、去重、退出、清理、队列与 Explorer 恢复。

不创建真实 Shell 图标、不启动服务、不终止进程。大部分界面用例使用记录型
假后端；NID 字段和 DestroyWindow 保活使用 ``_Win32`` 的真实方法配合底层
Win32 桩，避免“整体替换 FakeWin32”掩盖 uFlags/回调引用问题。
"""
import importlib.util
import os
import sys
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGING = os.path.join(ROOT, "packaging")
for _path in (ROOT, os.path.join(ROOT, "app"), PACKAGING):
    if _path not in sys.path:
        sys.path.insert(0, _path)

MODULE_NAME = "aivideo_desktop_tray"
MODULE_PATH = os.path.join(PACKAGING, "desktop_tray.py")


def _load_module():
    spec = importlib.util.spec_from_file_location(MODULE_NAME, MODULE_PATH)
    if spec is None or spec.loader is None:
        raise AssertionError("缺少 packaging/desktop_tray.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[MODULE_NAME] = module
    spec.loader.exec_module(module)
    return module


desktop_tray = _load_module()


class FakeWin32:
    """记录所有后端调用；消息通过保存的窗口过程同步派发。"""

    taskbar_created = 0x8123

    def __init__(self):
        self.thread_id = threading.get_ident()
        self.calls = []
        self.add_results = []
        self.modify_results = []
        self.delete_results = []
        self.menu_command = 0
        self.hwnd = 4242
        self.icon = 77
        self.icon_owned = True
        self.window_proc = None
        self.create_error = None
        self.destroy_error = None

    def _record(self, name, *args):
        self.calls.append((name,) + args)

    def ensure_ui_thread(self):
        if threading.get_ident() != self.thread_id:
            raise desktop_tray.TrayThreadError("Win32 调用离开了 UI 线程")
        self._record("ensure_ui_thread")

    def create_notify_window(self, window_proc):
        self._record("create_notify_window")
        if self.create_error is not None:
            error = self.create_error
            self.create_error = None
            raise error
        self.window_proc = window_proc
        return self.hwnd

    def destroy_window(self, hwnd):
        self._record("destroy_window", hwnd)
        if self.destroy_error is not None:
            error = self.destroy_error
            self.destroy_error = None
            raise error

    def load_icon(self, icon_path):
        self._record("load_icon", icon_path)
        return self.icon, self.icon_owned

    def destroy_icon(self, icon):
        self._record("destroy_icon", icon)

    def _pop(self, values, default=True):
        return values.pop(0) if values else default

    def shell_add(self, hwnd, uid, callback_message, icon, tip):
        self._record("shell_add", hwnd, uid, callback_message, icon, tip)
        return self._pop(self.add_results)

    def shell_modify(self, hwnd, uid, icon, tip):
        self._record("shell_modify", hwnd, uid, icon, tip)
        return self._pop(self.modify_results)

    def shell_delete(self, hwnd, uid):
        self._record("shell_delete", hwnd, uid)
        return self._pop(self.delete_results)

    def popup_menu(self, hwnd, items):
        self._record("popup_menu", hwnd, tuple(items))
        return self.menu_command

    def pump_messages(self, hwnd):
        self._record("pump_messages", hwnd)

    def emit(self, message, wparam=0, lparam=0):
        if self.window_proc is None:
            raise AssertionError("托盘窗口尚未创建")
        return self.window_proc(self.hwnd, message, wparam, lparam)

    def named(self, name):
        return [call for call in self.calls if call[0] == name]


class FakeKernel32:
    def __init__(self, thread_id=None):
        self.thread_id = (
            threading.get_ident() if thread_id is None else thread_id)

    def GetCurrentThreadId(self):
        return self.thread_id


class FakeShell32:
    def __init__(self, results=None):
        self.operations = []
        self.results = list(results or [])

    def Shell_NotifyIconW(self, operation, data):
        self.operations.append((operation, getattr(data, "_obj", data)))
        return self.results.pop(0) if self.results else 1


class FakeUser32:
    def __init__(self, destroy_result=1):
        self.destroy_result = destroy_result
        self.destroyed = []
        self.unregistered = []
        self.default_proc = []

    def DestroyWindow(self, hwnd):
        self.destroyed.append(hwnd)
        return self.destroy_result

    def UnregisterClassW(self, class_name, instance):
        self.unregistered.append((class_name, instance))
        return 1

    def DefWindowProcW(self, hwnd, message, wparam, lparam):
        self.default_proc.append((hwnd, message, wparam, lparam))
        return 0


class LowLevelWin32Test(unittest.TestCase):
    def _backend(self, user32=None, shell32=None, thread_id=None):
        backend = desktop_tray._Win32.__new__(desktop_tray._Win32)
        kernel32 = FakeKernel32(thread_id)
        backend._user32 = user32 or FakeUser32()
        backend._shell32 = shell32 or FakeShell32()
        backend._kernel32 = kernel32
        backend.thread_id = kernel32.thread_id
        backend.taskbar_created = FakeWin32.taskbar_created
        backend._hinstance = 1
        backend._on_message = None
        backend._window_proc_ref = None
        backend._class_name = None
        return backend

    def test_shell_modify_keeps_wm_tray_callback(self):
        shell32 = FakeShell32()
        backend = self._backend(shell32=shell32)

        backend.shell_modify(
            4242, desktop_tray.TRAY_UID, 77, "已就绪")

        operation, data = shell32.operations[-1]
        self.assertEqual(operation, desktop_tray.NIM_MODIFY)
        self.assertTrue(data.uFlags & desktop_tray.NIF_MESSAGE)
        self.assertEqual(int(data.uCallbackMessage), desktop_tray.WM_TRAY)
        self.assertEqual(desktop_tray._handle(data.hIcon), 77)
        self.assertEqual(data.szTip, "已就绪")

    def test_destroy_failure_keeps_wndproc_and_handle_for_retry(self):
        user32 = FakeUser32(destroy_result=0)
        backend = self._backend(user32=user32)
        callback = mock.Mock(return_value=0)
        proc_ref = object()
        backend._on_message = callback
        backend._window_proc_ref = proc_ref
        backend._class_name = "TrayClass"

        with self.assertRaises(desktop_tray.TrayError):
            backend.destroy_window(4242)

        self.assertIs(backend._on_message, callback)
        self.assertIs(backend._window_proc_ref, proc_ref)
        self.assertEqual(backend._class_name, "TrayClass")
        self.assertEqual(user32.unregistered, [])

        user32.destroy_result = 1
        backend.destroy_window(4242)
        self.assertIsNone(backend._on_message)
        self.assertIsNone(backend._window_proc_ref)
        self.assertIsNone(backend._class_name)
        self.assertEqual(len(user32.unregistered), 1)

    def test_wnd_proc_dispatches_to_retained_callback(self):
        backend = self._backend()
        seen = []
        backend._on_message = lambda hwnd, msg, wparam, lparam: (
            seen.append((hwnd, msg, wparam, lparam)) or 0)

        result = backend._wnd_proc(
            4242, desktop_tray.WM_TRAY, desktop_tray.TRAY_UID,
            desktop_tray.WM_LBUTTONUP)

        self.assertEqual(result, 0)
        self.assertEqual(seen, [(
            4242, desktop_tray.WM_TRAY, desktop_tray.TRAY_UID,
            desktop_tray.WM_LBUTTONUP)])


class TrayIconTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeWin32()
        patcher = mock.patch.object(
            desktop_tray, "_Win32", return_value=self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.counts = {"open": 0, "logs": 0, "wizard": 0, "exit": 0}

    def _bump(self, key):
        self.counts[key] += 1

    def _make(self, icon_path=None, on_exit=None, on_wizard=None):
        return desktop_tray.TrayIcon(
            on_open=lambda: self._bump("open"),
            on_open_logs=lambda: self._bump("logs"),
            on_exit=(on_exit if on_exit is not None
                     else lambda: self._bump("exit")),
            on_wizard=(on_wizard if on_wizard is not None
                       else lambda: self._bump("wizard")),
            icon_path=icon_path,
        )

    def _left(self, event):
        self.fake.emit(desktop_tray.WM_TRAY, desktop_tray.TRAY_UID, event)

    def _right(self, command):
        self.fake.menu_command = command
        self.fake.emit(desktop_tray.WM_TRAY, desktop_tray.TRAY_UID,
                       desktop_tray.WM_RBUTTONUP)

    def test_show_creates_window_adds_icon_and_is_idempotent(self):
        tray = self._make()

        tray.show("正在启动")

        self.assertEqual(len(self.fake.named("create_notify_window")), 1)
        self.assertEqual(self.fake.named("load_icon"), [("load_icon", None)])
        adds = self.fake.named("shell_add")
        self.assertEqual(len(adds), 1)
        self.assertEqual(adds[0], (
            "shell_add", self.fake.hwnd, desktop_tray.TRAY_UID,
            desktop_tray.WM_TRAY, self.fake.icon, "正在启动"))
        self.assertTrue(tray.pump())
        self.assertEqual(len(self.fake.named("pump_messages")), 1)

        tray.show("已就绪")

        self.assertEqual(len(self.fake.named("shell_add")), 1)
        modifies = self.fake.named("shell_modify")
        self.assertEqual(len(modifies), 1)
        self.assertEqual(modifies[0][-1], "已就绪")

    def test_status_set_before_show_is_used_as_tooltip(self):
        tray = self._make()

        tray.set_status("准备中")

        self.assertEqual(self.fake.calls, [])
        tray.show()
        self.assertEqual(self.fake.named("shell_add")[0][-1], "准备中")

    def test_status_update_does_not_break_left_click(self):
        tray = self._make()
        tray.show("启动中")

        tray.set_status("已就绪")
        self._left(desktop_tray.WM_LBUTTONUP)

        self.assertEqual(self.counts["open"], 1)
        self.assertEqual(self.fake.named("shell_modify")[0][-1], "已就绪")

    def test_right_click_menu_has_four_commands_and_maps_them(self):
        tray = self._make()
        tray.show("运行中")
        self.fake.menu_command = 0

        self.fake.emit(desktop_tray.WM_TRAY, desktop_tray.TRAY_UID,
                       desktop_tray.WM_RBUTTONUP)

        menus = self.fake.named("popup_menu")
        self.assertEqual(len(menus), 1)
        self.assertEqual(menus[0][2], desktop_tray.MENU_ITEMS)
        self.assertEqual(desktop_tray.MENU_ITEMS, (
            (desktop_tray.ID_OPEN, "打开界面"),
            (desktop_tray.ID_OPEN_LOGS, "打开日志"),
            (desktop_tray.ID_WIZARD, "设置向导"),
            (desktop_tray.ID_EXIT, "退出视频信息提取台"),
        ))

        self._right(desktop_tray.ID_OPEN)
        self.assertEqual(self.counts["open"], 1)
        self._right(desktop_tray.ID_OPEN_LOGS)
        self.assertEqual(self.counts["logs"], 1)
        self._right(desktop_tray.ID_WIZARD)
        self.assertEqual(self.counts["wizard"], 1)
        self._right(desktop_tray.ID_EXIT)
        self.assertEqual(self.counts["exit"], 1)

    def test_wizard_command_without_handler_is_tolerated(self):
        tray = desktop_tray.TrayIcon(
            on_open=lambda: None,
            on_open_logs=lambda: None,
            on_exit=lambda: None,
        )
        tray.show("运行中")

        self._right(desktop_tray.ID_WIZARD)

        self.assertEqual(self.counts, {"open": 0, "logs": 0,
                                       "wizard": 0, "exit": 0})
        self.assertTrue(tray.pump())

    def test_wm_command_and_context_menu_use_same_mapping(self):
        tray = self._make()
        tray.show("运行中")

        self.fake.emit(desktop_tray.WM_COMMAND, desktop_tray.ID_OPEN_LOGS, 0)
        self.assertEqual(self.counts["logs"], 1)

        self.fake.menu_command = desktop_tray.ID_OPEN
        self.fake.emit(desktop_tray.WM_CONTEXTMENU, 0, 0)
        self.assertEqual(self.counts["open"], 1)

    def test_left_click_and_double_click_open_only_once(self):
        clock = [100.0]
        tray = self._make()
        with mock.patch.object(desktop_tray, "_monotonic",
                               side_effect=lambda: clock[0]):
            tray.show("运行中")

            self._left(desktop_tray.WM_LBUTTONUP)
            self.assertEqual(self.counts["open"], 1)

            clock[0] = 100.1
            self._left(desktop_tray.WM_LBUTTONDBLCLK)
            clock[0] = 100.2
            self._left(desktop_tray.WM_LBUTTONUP)
            self.assertEqual(self.counts["open"], 1)

            clock[0] = 101.0
            self._left(desktop_tray.WM_LBUTTONDBLCLK)
            self.assertEqual(self.counts["open"], 2)

            self._right(desktop_tray.ID_OPEN)
            self.assertEqual(self.counts["open"], 3)

            # 菜单打开也会刷新去重时间，紧随其后的左键不再重复打开。
            clock[0] = 101.1
            self._left(desktop_tray.WM_LBUTTONUP)
            self.assertEqual(self.counts["open"], 3)

    def test_post_status_from_worker_is_applied_by_pump(self):
        tray = self._make()
        tray.show("旧状态")

        thread = threading.Thread(
            target=lambda: tray.post_status("新状态"))
        thread.start()
        thread.join()

        self.assertEqual(self.fake.named("shell_modify"), [])
        tray.pump()
        modifies = self.fake.named("shell_modify")
        self.assertEqual(len(modifies), 1)
        self.assertEqual(modifies[0][-1], "新状态")

    def test_request_hide_from_worker_is_applied_by_pump(self):
        tray = self._make()
        tray.show("运行中")

        thread = threading.Thread(target=tray.request_hide)
        thread.start()
        thread.join()

        self.assertEqual(self.fake.named("shell_delete"), [])
        self.assertFalse(tray.pump())
        self.assertEqual(len(self.fake.named("shell_delete")), 1)
        self.assertEqual(len(self.fake.named("destroy_window")), 1)
        self.assertEqual(len(self.fake.named("destroy_icon")), 1)

    def test_request_hide_on_ui_thread_cleans_immediately(self):
        tray = self._make()
        tray.show("运行中")

        tray.request_hide()

        self.assertEqual(len(self.fake.named("shell_delete")), 1)
        self.assertIsNone(tray._hwnd)
        self.assertFalse(tray.pump())

    def test_exit_request_is_idempotent_and_does_not_hide_or_kill(self):
        tray = self._make()
        tray.show("运行中")

        self._right(desktop_tray.ID_EXIT)
        self._right(desktop_tray.ID_EXIT)
        self.fake.emit(desktop_tray.WM_COMMAND, desktop_tray.ID_EXIT, 0)

        self.assertEqual(self.counts["exit"], 1)
        self.assertEqual(self.fake.named("shell_delete"), [])
        self.assertEqual(self.fake.named("destroy_window"), [])
        self.assertTrue(tray.pump())

    def test_exit_can_retry_after_callback_returns_false(self):
        results = [False, True]

        def on_exit():
            self._bump("exit")
            return results.pop(0)

        tray = self._make(on_exit=on_exit)
        tray.show("运行中")

        self._right(desktop_tray.ID_EXIT)
        self._right(desktop_tray.ID_EXIT)
        self.assertEqual(self.counts["exit"], 2)

        self._right(desktop_tray.ID_EXIT)
        self.assertEqual(self.counts["exit"], 2)

    def test_exit_can_retry_after_callback_failure(self):
        def on_exit():
            self._bump("exit")
            raise RuntimeError("用户取消退出")

        tray = self._make(on_exit=on_exit)
        tray.show("运行中")

        with self.assertLogs("aivideo.tray", level="WARNING"):
            self._right(desktop_tray.ID_EXIT)
            self._right(desktop_tray.ID_EXIT)

        self.assertEqual(self.counts["exit"], 2)

    def test_cancel_exit_allows_a_new_request(self):
        tray = self._make()
        tray.show("运行中")

        self._right(desktop_tray.ID_EXIT)
        self.assertEqual(self.counts["exit"], 1)
        tray.cancel_exit()
        self._right(desktop_tray.ID_EXIT)
        self.assertEqual(self.counts["exit"], 2)

    def test_hide_deletes_icon_destroys_window_then_releases_owned_icon(self):
        tray = self._make()
        tray.show("运行中")
        self.fake.calls.clear()

        tray.hide()

        self.assertEqual([call[0] for call in self.fake.calls], [
            "ensure_ui_thread", "shell_delete", "destroy_window",
            "destroy_icon",
        ])
        self.assertEqual(self.fake.named("shell_delete")[0][1:],
                         (self.fake.hwnd, desktop_tray.TRAY_UID))
        self.assertEqual(self.fake.named("destroy_window")[0][1],
                         self.fake.hwnd)
        self.assertEqual(self.fake.named("destroy_icon")[0][1],
                         self.fake.icon)
        self.assertFalse(tray.pump())

        self.fake.calls.clear()
        tray.hide()
        self.assertEqual(self.fake.named("shell_delete"), [])
        self.assertEqual(self.fake.named("destroy_window"), [])
        self.assertEqual(self.fake.named("destroy_icon"), [])

    def test_hide_retries_window_destroy_without_dangling_callback(self):
        tray = self._make()
        tray.show("运行中")
        self.fake.destroy_error = RuntimeError("DestroyWindow failed")

        with self.assertLogs("aivideo.tray", level="WARNING"):
            tray.hide()

        self.assertFalse(tray._shown)
        self.assertEqual(tray._hwnd, self.fake.hwnd)
        self.assertIsNotNone(self.fake.window_proc)
        self.assertEqual(self.fake.named("destroy_icon"), [])

        self.fake.calls.clear()
        tray.hide()
        self.assertIsNone(tray._hwnd)
        self.assertEqual(len(self.fake.named("destroy_window")), 1)
        self.assertEqual(len(self.fake.named("destroy_icon")), 1)

    def test_shared_default_icon_is_not_destroyed(self):
        self.fake.icon_owned = False
        tray = self._make()
        tray.show("运行中")
        self.fake.calls.clear()

        tray.hide()

        self.assertEqual(self.fake.named("destroy_window")[0][1],
                         self.fake.hwnd)
        self.assertEqual(self.fake.named("destroy_icon"), [])

    def test_taskbar_created_reregisters_icon_with_current_status(self):
        tray = self._make()
        tray.show("启动中")
        tray.set_status("已就绪")
        self.fake.calls.clear()

        self.fake.emit(self.fake.taskbar_created, 0, 0)

        self.assertEqual(self.fake.named("create_notify_window"), [])
        adds = self.fake.named("shell_add")
        self.assertEqual(len(adds), 1)
        self.assertEqual(adds[0][1:], (
            self.fake.hwnd, desktop_tray.TRAY_UID, desktop_tray.WM_TRAY,
            self.fake.icon, "已就绪"))

    def test_taskbar_created_failure_keeps_cleanup_path(self):
        tray = self._make()
        tray.show("运行中")
        self.fake.add_results = [False]

        with self.assertLogs("aivideo.tray", level="WARNING"):
            self.fake.emit(self.fake.taskbar_created, 0, 0)

        self.assertTrue(tray._shown)
        self.assertFalse(tray._icon_registered)
        self.fake.calls.clear()

        tray.hide()

        self.assertEqual(len(self.fake.named("shell_delete")), 1)
        self.assertEqual(len(self.fake.named("destroy_window")), 1)
        self.assertEqual(len(self.fake.named("destroy_icon")), 1)

    def test_add_failure_raises_catchable_error_and_cleans_resources(self):
        self.fake.add_results = [False]
        tray = self._make()

        with self.assertLogs("aivideo.tray", level="WARNING"):
            with self.assertRaises(desktop_tray.TrayError):
                tray.show("运行中")

        names = [call[0] for call in self.fake.calls]
        self.assertIn("destroy_window", names)
        self.assertIn("destroy_icon", names)
        self.assertNotIn("shell_delete", names)
        self.assertFalse(tray.pump())

    def test_show_wraps_unexpected_backend_error_as_tray_error(self):
        self.fake.create_error = RuntimeError("boom")
        tray = self._make()

        with self.assertLogs("aivideo.tray", level="WARNING"):
            with self.assertRaises(desktop_tray.TrayError) as caught:
                tray.show("运行中")

        self.assertIn("boom", str(caught.exception))

    def test_backend_loader_error_is_wrapped_as_tray_error(self):
        with mock.patch.object(
                desktop_tray, "_Win32", side_effect=OSError("load failed")):
            tray = self._make()
            with self.assertLogs("aivideo.tray", level="WARNING"):
                with self.assertRaises(desktop_tray.TrayError):
                    tray.show("运行中")

    def test_invalid_icon_path_is_wrapped_as_tray_error(self):
        with self.assertRaises(desktop_tray.TrayError):
            desktop_tray.TrayIcon(
                on_open=lambda: None,
                on_open_logs=lambda: None,
                on_exit=lambda: None,
                icon_path=object(),
            )

    def test_win32_calls_are_rejected_outside_the_ui_thread(self):
        tray = self._make()
        tray.show("运行中")
        errors = []

        def worker():
            try:
                tray.pump()
            except Exception as exc:  # 仅记录，供主线程断言
                errors.append(exc)

        thread = threading.Thread(target=worker)
        with self.assertLogs("aivideo.tray", level="WARNING"):
            thread.start()
            thread.join()

        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], desktop_tray.TrayThreadError)


if __name__ == "__main__":
    unittest.main()
