# -*- coding: utf-8 -*-
import io
import os
import sys
import threading
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.join(ROOT, "packaging") not in sys.path:
    sys.path.insert(0, os.path.join(ROOT, "packaging"))

import desktop_launcher
import desktop_shell


class FakeStartup:
    def __init__(self):
        self.events = []
        self.shell = None
        self.fail_next_pump = False

    def show(self): self.events.append("show")
    def set_stage(self, text): self.events.append(("stage", text))
    def set_elapsed(self, seconds): self.events.append(("elapsed", seconds))
    def set_progress(self, percent): self.events.append(("progress", percent))
    def show_error(self, message): self.events.append(("error", message))
    def close(self): self.events.append("close")

    def pump(self):
        self.events.append("pump")
        if self.fail_next_pump:
            self.fail_next_pump = False
            self.shell._on_retry()
        return True


class FakeTray:
    def __init__(self, fail_show=False, fail_hide=False):
        self.events = []
        self.shell = None
        self.fail_show = fail_show
        self.fail_hide = fail_hide
        self.cancel_count = 0

    def show(self, status=None):
        self.events.append(("show", status))
        if self.fail_show:
            raise RuntimeError("tray unavailable")

    def set_status(self, text): self.events.append(("status", text))
    def post_status(self, text): self.set_status(text)

    def hide(self):
        self.events.append("hide")
        if self.fail_hide:
            raise RuntimeError("hide failed")
    def request_hide(self): self.hide()
    def cancel_exit(self): self.cancel_count += 1

    def pump(self):
        self.events.append("pump")
        self.shell._on_tray_open()
        self.shell._on_tray_exit()
        return True


class FakeApp:
    def __init__(self, error=None, active=False):
        self.error = error
        self.active = active
        self.url = "http://127.0.0.1:8000"
        self.events = []
        self.stop = threading.Event()
        self.progress = None
        self.open_count = 0
        self.window_mode = "browser"

    def start(self):
        self.events.append("start")
        if self.progress:
            self.progress({"stage": "load_server", "elapsed": 0.1})
        if isinstance(self.error, desktop_launcher.StartupCancelled):
            while not self.stop.is_set():
                self.stop.wait(0.01)
        if self.error:
            raise self.error

    def open_window(self):
        self.events.append("open")
        self.open_count += 1
        return "browser"

    def request_shutdown(self):
        self.events.append("request")
        self.stop.set()
        return True

    def service_alive(self): return not self.stop.is_set()

    def has_active_tasks(self): return self.active

    def wait_for_exit(self): self.events.append("wait")

    def shutdown(self): self.events.append("shutdown")


class FakeWizard:
    def __init__(self, available=True, completed=True, error=None):
        self.available = available
        self.completed = completed
        self.error = error
        self.calls = []

    def wizard_available(self):
        return self.available

    def run_wizard(self, base_url, token, parent=None):
        self.calls.append((base_url, token))
        if self.error is not None:
            raise self.error
        return self.completed


class QuietTray(FakeTray):
    """只响应退出，不模拟用户点击“打开界面”。"""

    def pump(self):
        self.events.append("pump")
        self.shell._on_tray_exit()
        return True


class DesktopShellTest(unittest.TestCase):
    def make_shell(self, startup, tray, active_confirm=None, setup_complete=True,
                   wizard=None, notice=None, wizard_request=None,
                   setup_check=None, token_reader=None):
        import desktop_shell
        opened = []
        shell = desktop_shell.DesktopShell(
            log_path="logs/app.log", startup=startup, tray=tray,
            open_ui=lambda url: opened.append(url) or 0,
            sleep=lambda _seconds: None,
            confirm_exit=active_confirm or (lambda: True),
            setup_check=(setup_check if setup_check is not None
                         else (lambda: setup_complete)),
            wizard_loader=lambda: wizard,
            notice=notice or (lambda _text: True),
            token_reader=token_reader or (lambda: "test-token"),
            wizard_request=wizard_request or (lambda: False))
        shell.opened = opened
        startup.shell = shell
        tray.shell = shell
        return shell

    def test_ready_opens_once_and_tray_exit_shuts_down(self):
        startup, tray = FakeStartup(), FakeTray()
        shell = self.make_shell(startup, tray)
        app = FakeApp()
        app.progress = shell.progress
        self.assertEqual(shell.run(app), 0)
        self.assertEqual(app.open_count, 1)
        self.assertIn("close", startup.events)
        self.assertTrue(any(item[0] == "show" for item in tray.events))
        self.assertIn("request", app.events)
        self.assertIn("shutdown", app.events)
        self.assertIn("hide", tray.events)
        self.assertIn(("stage", "正在启动本机服务"), startup.events)

    def test_failure_offers_retry_without_opening_browser(self):
        startup = FakeStartup()
        startup.fail_next_pump = True
        tray = FakeTray()
        shell = self.make_shell(startup, tray)
        app = FakeApp(error=RuntimeError("startup failed"))
        app.progress = shell.progress
        self.assertEqual(shell.run(app), desktop_shell.RETRY)
        self.assertEqual(app.open_count, 0)
        self.assertTrue(any(item[0] == "error" for item in startup.events))
        self.assertEqual(tray.events, [])
        self.assertIn("shutdown", app.events)

    def test_lost_failure_window_does_not_wait_forever(self):
        class LostStartup(FakeStartup):
            def pump(self):
                if any(item[0] == "error" for item in self.events):
                    return False
                return True

        startup, tray = LostStartup(), FakeTray()
        shell = self.make_shell(startup, tray)
        calls = []
        def bounded_sleep(_seconds):
            calls.append(1)
            if len(calls) > 3:
                raise AssertionError("failure window loss must exit")
        shell._sleep = bounded_sleep
        app = FakeApp(error=RuntimeError("startup failed"))
        with mock.patch.object(desktop_shell.LOGGER, "error") as log_error:
            self.assertEqual(shell.run(app), 1,
                             "启动失败窗口丢失必须返回非零")
        log_error.assert_called()
        self.assertIn("shutdown", app.events)

    def test_startup_pump_loss_cancels_with_zero_exit(self):
        class LostStartup(FakeStartup):
            def pump(self):
                return False

        startup, tray = LostStartup(), FakeTray()
        shell = self.make_shell(startup, tray)

        class BoundedApp(FakeApp):
            def start(self):
                self.events.append("start")
                self.stop.wait(0.4)
                if self.error:
                    raise self.error

        app = BoundedApp(error=desktop_launcher.StartupCancelled("cancelled"))
        app.progress = shell.progress
        self.assertEqual(shell.run(app), 0)
        self.assertEqual(app.open_count, 0)
        self.assertIn("request", app.events)
        self.assertIn("shutdown", app.events)

    def test_failure_exit_returns_nonzero_and_logs(self):
        class FailingStartup(FakeStartup):
            def pump(self):
                if any(item[0] == "error" for item in self.events):
                    self.shell._on_startup_close()
                    return False
                return True

        startup, tray = FailingStartup(), FakeTray()
        shell = self.make_shell(startup, tray)
        app = FakeApp(error=RuntimeError("startup failed"))
        with mock.patch.object(desktop_shell.LOGGER, "error") as log_error:
            self.assertEqual(shell.run(app), 1)
        log_error.assert_called()
        self.assertIn("shutdown", app.events)

    def test_tray_hide_failure_still_shuts_down_app(self):
        startup, tray = FakeStartup(), FakeTray(fail_hide=True)
        shell = self.make_shell(startup, tray)
        app = FakeApp()
        app.progress = shell.progress
        with mock.patch.object(desktop_shell.LOGGER, "exception") as log_exc:
            self.assertEqual(shell.run(app), 0)
        log_exc.assert_called()
        self.assertIn("hide", tray.events)
        self.assertIn("shutdown", app.events,
                      "tray.hide 异常不得跳过 app.shutdown")

    def test_close_cancels_start_without_opening_browser(self):
        class ClosingStartup(FakeStartup):
            def pump(self):
                self.shell._on_startup_close()
                return False

        startup, tray = ClosingStartup(), FakeTray()
        shell = self.make_shell(startup, tray)
        app = FakeApp(error=desktop_launcher.StartupCancelled("cancelled"))
        app.progress = shell.progress
        self.assertEqual(shell.run(app), 0)
        self.assertEqual(app.open_count, 0)
        self.assertIn("request", app.events)
        self.assertIn("shutdown", app.events)
        self.assertEqual(tray.events, [])

    def test_tray_failure_falls_back_to_existing_wait_loop(self):
        startup, tray = FakeStartup(), FakeTray(fail_show=True)
        shell = self.make_shell(startup, tray)
        app = FakeApp()
        app.progress = shell.progress
        self.assertEqual(shell.run(app), 0)
        self.assertEqual(app.open_count, 1)
        self.assertIn("wait", app.events)
        self.assertIn("shutdown", app.events)

    def test_active_exit_cancel_can_be_retried(self):
        startup, tray = FakeStartup(), FakeTray()
        answers = iter((False, True))
        shell = self.make_shell(startup, tray, active_confirm=lambda: next(answers))
        app = FakeApp(active=True)
        shell._app = app
        self.assertFalse(shell._on_tray_exit())
        self.assertFalse(app.stop.is_set())
        self.assertEqual(tray.cancel_count, 1)
        self.assertTrue(shell._on_tray_exit())
        self.assertTrue(app.stop.is_set())

    def test_no_active_tasks_exits_without_confirmation(self):
        startup, tray = FakeStartup(), FakeTray()
        confirm = mock.Mock(return_value=True)
        shell = self.make_shell(startup, tray, active_confirm=confirm)
        app = FakeApp(active=False)
        shell._app = app
        self.assertTrue(shell._on_tray_exit())
        confirm.assert_not_called()
        self.assertTrue(app.stop.is_set())

    def test_repeated_tray_open_does_not_duplicate_tabs(self):
        startup, tray = FakeStartup(), FakeTray()
        shell = self.make_shell(startup, tray)
        app = FakeApp()
        shell._app = app
        times = iter((100.0, 100.1, 101.0))
        shell._monotonic = lambda: next(times)

        self.assertEqual(shell._on_tray_open(), 0)
        self.assertEqual(shell._on_tray_open(), 0)
        self.assertEqual(shell._on_tray_open(), 0)

        self.assertEqual(shell.opened, [app.url, app.url],
                         "短时间内的重复托盘回调不得重复开标签")

    def test_default_tray_uses_wizard_callback(self):
        with mock.patch.object(desktop_shell, "TrayIcon") as factory:
            desktop_shell.DesktopShell(startup=FakeStartup())
        self.assertTrue(callable(factory.call_args.kwargs["on_wizard"]))

    def test_first_launch_runs_wizard_before_opening_browser(self):
        startup, tray = FakeStartup(), QuietTray()
        wizard = FakeWizard(completed=True)
        shell = self.make_shell(startup, tray, setup_complete=False,
                                wizard=wizard)
        app = FakeApp()
        shell._app = app
        self.assertEqual(shell.run(app), 0)
        self.assertEqual(wizard.calls, [(app.url, "test-token")])
        self.assertEqual(shell.opened, [app.url],
                         "向导完成后才打开主界面")
        self.assertEqual(app.open_count, 0,
                         "首次设置门禁不得自动调用 open_window")
        self.assertTrue(any(event[0] == "show" for event in tray.events))

    def test_cancelled_wizard_keeps_tray_without_opening_browser(self):
        startup, tray = FakeStartup(), QuietTray()
        wizard = FakeWizard(completed=False)
        shell = self.make_shell(startup, tray, setup_complete=False,
                                wizard=wizard)
        app = FakeApp()
        self.assertEqual(shell.run(app), 0)
        self.assertEqual(wizard.calls, [(app.url, "test-token")])
        self.assertEqual(shell.opened, [])
        self.assertEqual(app.open_count, 0)
        self.assertTrue(any(event[0] == "show" for event in tray.events),
                        "未完成设置时托盘仍须常驻")

    def test_missing_qt_falls_back_to_notice_and_browser(self):
        startup, tray = FakeStartup(), QuietTray()
        wizard = FakeWizard(available=False)
        notices = []
        shell = self.make_shell(startup, tray, setup_complete=False,
                                wizard=wizard, notice=notices.append)
        app = FakeApp()
        self.assertEqual(shell.run(app), 0)
        self.assertEqual(wizard.calls, [], "无 Qt 时不得调用 run_wizard")
        self.assertEqual(notices, [desktop_shell.WIZARD_FALLBACK_NOTICE])
        self.assertEqual(shell.opened, [app.url])
        self.assertTrue(any(event[0] == "show" for event in tray.events))

    def test_completed_setup_keeps_existing_fast_path(self):
        startup, tray = FakeStartup(), QuietTray()
        wizard = FakeWizard(completed=True)
        shell = self.make_shell(startup, tray, setup_complete=True,
                                wizard=wizard)
        app = FakeApp()
        self.assertEqual(shell.run(app), 0)
        self.assertEqual(wizard.calls, [])
        self.assertEqual(app.open_count, 1)
        self.assertEqual(shell.opened, [])

    def test_setup_check_failure_fails_closed_into_wizard(self):
        def broken_check():
            raise RuntimeError("settings unavailable")

        startup, tray = FakeStartup(), QuietTray()
        wizard = FakeWizard(completed=True)
        shell = self.make_shell(startup, tray, setup_check=broken_check,
                                wizard=wizard)
        app = FakeApp()
        self.assertEqual(shell.run(app), 0)
        self.assertEqual(wizard.calls, [(app.url, "test-token")],
                         "读取设置失败必须走向导，不能按已完成放行")
        self.assertEqual(app.open_count, 0)
        self.assertEqual(shell.opened, [app.url])

    def test_wizard_request_file_is_consumed_in_tray_loop(self):
        startup, tray = FakeStartup(), QuietTray()
        wizard = FakeWizard(completed=True)
        requests = []
        shell = self.make_shell(startup, tray, setup_complete=True,
                                wizard=wizard,
                                wizard_request=lambda:
                                requests.append(1) or bool(requests))
        app = FakeApp()
        self.assertEqual(shell.run(app), 0)
        self.assertTrue(requests)
        self.assertEqual(wizard.calls, [(app.url, "test-token")],
                         "wizard-request 必须由主线程消费并打开向导")
        self.assertEqual(shell.opened, [],
                         "重开向导不会额外打开浏览器标签")

    def test_unavailable_wizard_on_reopen_opens_browser_settings(self):
        startup, tray = FakeStartup(), QuietTray()
        notices = []
        shell = self.make_shell(startup, tray, wizard=FakeWizard(available=False),
                                notice=notices.append)
        app = FakeApp()
        shell._app = app
        self.assertFalse(shell.open_setup_wizard())
        self.assertEqual(notices, [desktop_shell.WIZARD_FALLBACK_NOTICE])
        self.assertEqual(shell.opened, [app.url])

    def test_tray_wizard_callback_opens_wizard(self):
        startup, tray = FakeStartup(), QuietTray()
        wizard = FakeWizard(completed=True)
        shell = self.make_shell(startup, tray, setup_complete=True,
                                wizard=wizard)
        app = FakeApp()
        shell._app = app
        shell._on_tray_wizard()
        self.assertEqual(wizard.calls, [(app.url, "test-token")])
        self.assertEqual(shell.opened, [])

    def test_default_tray_uses_brand_icon(self):
        with mock.patch.object(desktop_shell, "TrayIcon") as factory:
            desktop_shell.DesktopShell(startup=FakeStartup())
        icon_path = factory.call_args.kwargs["icon_path"]
        self.assertTrue(icon_path.endswith(os.path.join("icons", "start.ico")))

    def test_existing_notice_shows_url_without_opening_browser(self):
        startup, tray = FakeStartup(), FakeTray()
        times = iter((0.0, 0.0, 2.0))
        shell = self.make_shell(startup, tray)
        shell._monotonic = lambda: next(times)
        output = io.StringIO()
        with mock.patch("sys.stdout", output):
            self.assertEqual(shell.show_existing("http://127.0.0.1:8000"), 0)
        stages = [item[1] for item in startup.events if item[0] == "stage"]
        self.assertTrue(any("http://127.0.0.1:8000" in text for text in stages),
                        "已有实例提示必须显示可访问地址")
        self.assertIn("http://127.0.0.1:8000", output.getvalue())
        self.assertIn("close", startup.events)
        self.assertEqual(shell.opened, [])
        self.assertEqual(tray.events, [])

    def test_existing_instance_does_not_open_or_create_tray(self):
        startup, tray = FakeStartup(), FakeTray()
        shell = self.make_shell(startup, tray)
        app = FakeApp(error=desktop_launcher.ExistingInstanceError(app_url := "http://127.0.0.1:8001"))
        app.progress = shell.progress
        self.assertEqual(shell.run(app), 0)
        self.assertEqual(app.open_count, 0)
        self.assertEqual(tray.events, [])
        self.assertIn("shutdown", app.events)
        self.assertIn("close", startup.events)

    def test_default_startup_prefers_qt_when_available(self):
        created = []

        class QtStartup(FakeStartup):
            def __init__(self, **kwargs):
                super().__init__()
                created.append(kwargs)

        fake = mock.MagicMock()
        fake.available.return_value = True
        fake.preload.return_value = True
        fake.StartupWindow.side_effect = lambda **kwargs: QtStartup(**kwargs)
        with mock.patch.object(desktop_shell, "startup_qt", fake), \
                mock.patch.object(desktop_shell, "TrayIcon"):
            shell = desktop_shell.DesktopShell()
        self.assertIsInstance(shell._startup, QtStartup)
        self.assertTrue(fake.preload.called)
        self.assertEqual(len(created), 1)
        callbacks = created[0]
        for name in ("on_close", "on_open_logs", "on_retry"):
            self.assertTrue(callable(callbacks[name]))
        callbacks["on_close"]()
        self.assertEqual(shell._action, "exit",
                         "Qt 启动窗的关闭必须走现有取消路径")

    def test_default_startup_falls_back_to_gdi_without_qt(self):
        fake = mock.MagicMock()
        fake.available.return_value = False
        with mock.patch.object(desktop_shell, "startup_qt", fake), \
                mock.patch.object(desktop_shell, "StartupWindow") as gdi, \
                mock.patch.object(desktop_shell, "TrayIcon"):
            desktop_shell.DesktopShell()
        gdi.assert_called_once()
        fake.StartupWindow.assert_not_called()

    def test_default_startup_falls_back_when_qt_preload_fails(self):
        fake = mock.MagicMock()
        fake.available.return_value = True
        fake.preload.return_value = False
        with mock.patch.object(desktop_shell, "startup_qt", fake), \
                mock.patch.object(desktop_shell, "StartupWindow") as gdi, \
                mock.patch.object(desktop_shell, "TrayIcon"):
            desktop_shell.DesktopShell()
        gdi.assert_called_once()
        fake.StartupWindow.assert_not_called()

    def test_default_startup_falls_back_when_qt_construction_fails(self):
        fake = mock.MagicMock()
        fake.available.return_value = True
        fake.preload.return_value = True
        fake.StartupWindow.side_effect = RuntimeError("qt broken")
        with mock.patch.object(desktop_shell, "startup_qt", fake), \
                mock.patch.object(desktop_shell, "StartupWindow") as gdi, \
                mock.patch.object(desktop_shell, "TrayIcon"):
            desktop_shell.DesktopShell()
        gdi.assert_called_once()

    def test_progress_forwards_stage_percent_to_window(self):
        startup, tray = FakeStartup(), FakeTray()
        shell = self.make_shell(startup, tray)
        shell.progress({"stage": "load_server"})
        self.assertIn(
            ("stage", desktop_shell.STAGE_TEXTS["load_server"]),
            startup.events)
        self.assertIn(
            ("progress", desktop_shell.STAGE_PROGRESS["load_server"]),
            startup.events)
        shell.progress("open_ui")
        self.assertIn(("progress", 100), startup.events)

    def test_progress_tolerates_startup_without_progress_api(self):
        startup, tray = FakeStartup(), FakeTray()
        startup.set_progress = None
        shell = self.make_shell(startup, tray)
        shell.progress({"stage": "wait_health"})
        self.assertIn(
            ("stage", desktop_shell.STAGE_TEXTS["wait_health"]),
            startup.events)

    def test_tray_menu_stays_usable_after_startup_window_closes(self):
        startup, tray = FakeStartup(), QuietTray()
        wizard = FakeWizard(completed=True)
        shell = self.make_shell(startup, tray, wizard=wizard)
        app = FakeApp()
        app.progress = shell.progress
        self.assertEqual(shell.run(app), 0)
        self.assertIn("close", startup.events)
        shell._app = app
        self.assertEqual(shell._on_tray_open(), 0)
        self.assertEqual(shell.opened, [app.url],
                         "启动窗销毁后托盘仍能打开界面")
        shell._on_tray_wizard()
        self.assertEqual(wizard.calls, [(app.url, "test-token")],
                         "启动窗销毁后托盘仍能重开设置向导")

    def test_runtime_qt_show_failure_falls_back_to_gdi(self):
        created = []

        class BrokenQtStartup(FakeStartup):
            def __init__(self, on_close=None, on_open_logs=None, on_retry=None):
                super().__init__()
                self.callbacks = (on_close, on_open_logs, on_retry)

            def show(self):
                self.events.append("show")
                raise RuntimeError("qt window unavailable")

        class GdiStartup(FakeStartup):
            def __init__(self, **kwargs):
                super().__init__()
                self.callbacks = kwargs
                created.append(self)

        fake_module = types.SimpleNamespace(
            available=lambda: True,
            preload=lambda: True,
            StartupWindow=BrokenQtStartup,
        )
        startup, tray = BrokenQtStartup(), QuietTray()
        with mock.patch.object(desktop_shell, "startup_qt", fake_module), \
                mock.patch.object(desktop_shell, "StartupWindow", GdiStartup):
            shell = self.make_shell(startup, tray)
            app = FakeApp()
            self.assertEqual(shell.run(app), 0)
        self.assertIsInstance(shell._startup, GdiStartup)
        self.assertEqual(len(created), 1)
        self.assertIn("show", created[0].events)
        self.assertEqual(app.open_count, 1)

    def test_qt_startup_cancel_uses_shared_cancel_path(self):
        created = {}

        class QtStartup(FakeStartup):
            def __init__(self, **kwargs):
                super().__init__()
                created.update(kwargs)

            def pump(self):
                if "cancel" not in self.events:
                    self.events.append("cancel")
                    created["on_close"]()
                return True

        fake = mock.MagicMock()
        fake.available.return_value = True
        fake.preload.return_value = True
        fake.StartupWindow.side_effect = lambda **kwargs: QtStartup(**kwargs)
        tray = FakeTray()
        with mock.patch.object(desktop_shell, "startup_qt", fake), \
                mock.patch.object(desktop_shell, "TrayIcon", return_value=tray):
            shell = desktop_shell.DesktopShell(
                log_path="logs/app.log",
                open_ui=lambda url: 0,
                sleep=lambda _seconds: None,
                confirm_exit=lambda: True,
                setup_check=lambda: True,
                wizard_loader=lambda: None,
                notice=lambda _text: True,
                token_reader=lambda: "test-token",
                wizard_request=lambda: False)
        tray.shell = shell

        class BoundedApp(FakeApp):
            def start(self):
                self.events.append("start")
                self.stop.wait(0.4)
                if self.error:
                    raise self.error

        app = BoundedApp(error=desktop_launcher.StartupCancelled("cancelled"))
        app.progress = shell.progress
        self.assertEqual(shell.run(app), 0)
        self.assertEqual(app.open_count, 0)
        self.assertIn("request", app.events)
        self.assertIn("shutdown", app.events)
        self.assertEqual(tray.events, [],
                         "启动窗取消后不得创建托盘")


if __name__ == "__main__":
    unittest.main()
