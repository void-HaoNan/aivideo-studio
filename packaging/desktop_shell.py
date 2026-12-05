# -*- coding: utf-8 -*-
"""原生启动窗、系统托盘与 DesktopApp 生命周期的主线程编排。

启动窗优先使用 PySide6（``startup_qt``）：无边框圆角卡片、与 web UI 同一套
配色；PySide6 不可导入时回退 ``startup_ui.StartupWindow``（Win32/GDI）。两种
窗口共享同一状态机契约（show / set_stage / set_elapsed / show_error / close /
pump）与取消路径。

首次启动在服务就绪后读取同进程设置：设置未完成时先运行打包向导
（PySide6 可用）或回退浏览器设置页；托盘常驻期间还会消费 DATA_DIR 下
``wizard-request`` 文件，把重开请求交给主线程的向导。
"""
import logging
import os
import sys
import threading
import time

from desktop_tray import OPEN_DEDUPE_SECONDS, TrayIcon
from startup_ui import StartupWindow

try:
    import startup_qt
except Exception:  # pragma: no cover - 部署缺文件时仍可回退 GDI
    startup_qt = None


LOGGER = logging.getLogger(__name__)
RETRY = "retry"
WIZARD_FALLBACK_NOTICE = (
    "首次使用请完成设置向导（当前环境缺少界面组件，将打开浏览器设置页）")
STAGE_TEXTS = {
    "check_instance": "正在检查已有实例",
    "select_port": "正在选择本机端口",
    "prepare_runtime": "正在准备本机运行环境",
    "load_server": "正在启动本机服务",
    "wait_health": "正在准备界面",
    "open_ui": "已就绪，正在打开界面",
}
STAGE_PROGRESS = {
    "check_instance": 8,
    "select_port": 20,
    "prepare_runtime": 36,
    "load_server": 54,
    "wait_health": 76,
    "open_ui": 100,
}


def create_startup_window(on_close=None, on_open_logs=None, on_retry=None):
    """优先创建 Qt 启动窗；PySide6 缺失或导入失败时回退 GDI 启动窗。"""
    if startup_qt is not None:
        try:
            if startup_qt.available() and startup_qt.preload():
                return startup_qt.StartupWindow(
                    on_close=on_close,
                    on_open_logs=on_open_logs,
                    on_retry=on_retry,
                )
        except Exception:
            LOGGER.exception("Qt 启动窗不可用，回退到原生启动窗")
    return StartupWindow(
        on_close=on_close,
        on_open_logs=on_open_logs,
        on_retry=on_retry,
    )


def _default_setup_check():
    from desktop_launcher import is_setup_complete
    return is_setup_complete()


def _default_wizard_loader():
    from desktop_launcher import load_setup_wizard
    return load_setup_wizard()


def _default_token_reader():
    from desktop_launcher import read_app_token
    return read_app_token()


def _default_wizard_request():
    from desktop_launcher import consume_wizard_request
    return consume_wizard_request()


def _brand_icon_path():
    base = (getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
            if getattr(sys, "frozen", False)
            else os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(base, "icons", "start.ico")
    return path if os.path.isfile(path) else None


class DesktopShell:
    """主线程处理所有窗口消息；服务启动在单独工作线程执行。"""

    def __init__(self, log_path=None, startup=None, tray=None, open_ui=None,
                 sleep=None, monotonic=None, confirm_exit=None,
                 setup_check=None, wizard_loader=None, notice=None,
                 token_reader=None, wizard_request=None):
        self.log_path = os.fspath(log_path) if log_path else ""
        self._sleep = sleep or time.sleep
        self._monotonic = monotonic or time.monotonic
        self._confirm_exit = confirm_exit or self._confirm_exit_native
        self._open_ui = open_ui or self._open_existing
        self._setup_check = setup_check or _default_setup_check
        self._wizard_loader = wizard_loader or _default_wizard_loader
        self._notice = notice or self._notice_native
        self._token_reader = token_reader or _default_token_reader
        self._wizard_request = wizard_request or _default_wizard_request
        self._app = None
        self._worker = None
        self._result = None
        self._action = None
        self._tray_ready = False
        self._last_tray_open_at = None
        self._startup = startup or create_startup_window(
            on_close=self._on_startup_close,
            on_open_logs=self.open_logs,
            on_retry=self._on_retry,
        )
        self._tray = tray or TrayIcon(
            on_open=self._on_tray_open,
            on_open_logs=self.open_logs,
            on_exit=self._on_tray_exit,
            on_wizard=self._on_tray_wizard,
            icon_path=_brand_icon_path(),
        )

    def progress(self, stage, *_args):
        name = stage.get("stage") if isinstance(stage, dict) else stage
        text = STAGE_TEXTS.get(name)
        if text:
            self._startup.set_stage(text)
        percent = STAGE_PROGRESS.get(name)
        if percent is None:
            return
        setter = getattr(self._startup, "set_progress", None)
        if callable(setter):
            setter(percent)

    def open_logs(self):
        if not self.log_path:
            return False
        try:
            os.startfile(self.log_path)
            return True
        except (OSError, TypeError):
            LOGGER.exception("无法打开启动日志：%s", self.log_path)
            return False

    def _on_startup_close(self):
        self._action = "exit"
        if self._app is not None:
            self._app.request_shutdown()

    def _on_retry(self):
        self._action = RETRY

    def _on_tray_open(self):
        app = self._app
        if app is None or not app.url:
            return 1
        now = self._monotonic()
        last = self._last_tray_open_at
        if last is not None and now - last < OPEN_DEDUPE_SECONDS:
            return 0
        self._last_tray_open_at = now
        return self._open_ui(app.url)

    def _on_tray_exit(self):
        app = self._app
        if app is None:
            return False
        if app.has_active_tasks() and not self._confirm_exit():
            self._tray.cancel_exit()
            return False
        app.request_shutdown()
        return True

    def _on_tray_wizard(self):
        return self.open_setup_wizard()

    def _notice_native(self, text):
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, str(text), "设置向导", 0x40)
        return True

    def _setup_ready(self):
        try:
            return bool(self._setup_check())
        except Exception:
            # fail-closed：读不到合规状态时必须走首次设置向导，不能静默放行。
            LOGGER.exception("读取设置向导状态失败，按未完成处理并进入向导")
            return False

    def _load_wizard(self):
        try:
            module = self._wizard_loader()
        except Exception:
            LOGGER.exception("加载设置向导失败")
            return None
        if module is None:
            return None
        available = getattr(module, "wizard_available", None)
        if not callable(available):
            return None
        try:
            return module if available() else None
        except Exception:
            LOGGER.exception("检查设置向导可用性失败")
            return None

    def _read_token(self):
        try:
            return self._token_reader()
        except Exception:
            LOGGER.exception("读取本机访问令牌失败，向导将使用 Cookie 鉴权")
            return None

    def _show_wizard_fallback(self):
        try:
            self._notice(WIZARD_FALLBACK_NOTICE)
        except Exception:
            LOGGER.exception("设置向导回退提示不可用")

    def _run_first_setup(self, app):
        """首次启动门禁：返回是否已进入主界面（含无 Qt 的浏览器回退）。"""
        module = self._load_wizard()
        if module is None:
            self._show_wizard_fallback()
            self._open_ui(app.url)
            return False
        try:
            completed = bool(module.run_wizard(app.url, self._read_token()))
        except Exception:
            LOGGER.exception("首次设置向导运行失败，回退浏览器设置页")
            self._show_wizard_fallback()
            self._open_ui(app.url)
            return False
        if completed:
            self._open_ui(app.url)
        return completed

    def open_setup_wizard(self):
        """托盘菜单与 wizard-request 共用入口；必须在主线程调用。"""
        app = self._app
        if app is None or not app.url:
            return False
        module = self._load_wizard()
        if module is None:
            self._show_wizard_fallback()
            self._open_ui(app.url)
            return False
        try:
            return bool(module.run_wizard(app.url, self._read_token()))
        except Exception:
            LOGGER.exception("设置向导运行失败，回退浏览器设置页")
            self._show_wizard_fallback()
            self._open_ui(app.url)
            return False

    def _poll_wizard_request(self):
        try:
            requested = bool(self._wizard_request())
        except Exception:
            LOGGER.exception("检查设置向导请求失败")
            return False
        if not requested:
            return False
        return self.open_setup_wizard()

    def _open_existing(self, url):
        from desktop_launcher import open_existing_ui
        return open_existing_ui(url)

    def _confirm_exit_native(self):
        import ctypes
        text = ("退出会停止本机服务，正在处理的任务会被中断；"
                "已完成的结果会保留。\n\n确定退出视频信息提取台吗？")
        result = ctypes.windll.user32.MessageBoxW(
            None, text, "退出视频信息提取台", 0x4 | 0x30 | 0x100)
        return result == 6

    def _start_worker(self):
        self._result = None

        def start():
            try:
                self._app.start()
                self._result = True
            except Exception as exc:
                self._result = exc

        self._worker = threading.Thread(
            target=start, name="desktop-startup", daemon=True)
        self._worker.start()

    def _replace_with_gdi_startup(self):
        """Qt 启动窗已在 show 阶段失败时，换回 GDI 窗再试一次。"""
        if startup_qt is None:
            return False
        try:
            current = isinstance(self._startup, startup_qt.StartupWindow)
        except TypeError:
            return False
        if not current:
            return False
        try:
            self._startup.close()
        except Exception:
            LOGGER.exception("关闭失败的 Qt 启动窗时出错")
        try:
            fallback = StartupWindow(
                on_close=self._on_startup_close,
                on_open_logs=self.open_logs,
                on_retry=self._on_retry,
            )
            fallback.show()
        except Exception:
            LOGGER.exception("原生启动窗回退失败")
            return False
        self._startup = fallback
        return True

    def _wait_for_failure_action(self):
        while self._action is None:
            if not self._startup.pump():
                LOGGER.error("启动失败窗口已丢失，按启动失败退出")
                return 1
            self._sleep(0.02)
        if self._action == RETRY:
            return RETRY
        LOGGER.error("启动失败后用户选择退出")
        return 1

    def _run_tray_loop(self):
        while self._app.service_alive():
            if not self._tray.pump():
                self._app.request_shutdown()
                break
            self._poll_wizard_request()
            self._sleep(0.05)

    def show_existing(self, url):
        """二次启动提供短暂可见反馈，但不自动重复打开浏览器。"""
        message = f"视频信息提取台已在运行：{url}（可从托盘打开界面）"
        try:
            self._startup.show()
            self._startup.set_stage(message)
            print(f"已有实例在运行：{url}（可从托盘打开界面）")
            deadline = self._monotonic() + 1.5
            while self._monotonic() < deadline:
                if not self._startup.pump():
                    break
                self._sleep(0.02)
            self._startup.close()
        except Exception:
            LOGGER.exception("已有实例提示窗不可用")
            print(f"已有实例在运行：{url}（如需打开界面，请使用托盘菜单）")
        return 0

    def run(self, app):
        """运行一个应用实例；失败且用户选择重试时返回 RETRY。"""
        self._app = app
        self._action = None
        self._result = None
        self._last_tray_open_at = None
        started = self._monotonic()
        try:
            try:
                self._startup.show()
            except Exception:
                LOGGER.exception("启动窗不可用，尝试回退原生启动窗")
                if not self._replace_with_gdi_startup():
                    app.run()
                    return 0

            self._start_worker()
            while self._worker.is_alive():
                self._startup.set_elapsed(int(self._monotonic() - started))
                if not self._startup.pump():
                    LOGGER.warning("启动窗已关闭，取消本次启动")
                    if self._action is None:
                        self._action = "exit"
                    app.request_shutdown()
                    break
                self._sleep(0.02)

            from desktop_launcher import ExistingInstanceError, StartupCancelled
            result = self._result
            if self._action == "exit" and (
                    result is None or result is True
                    or isinstance(result, StartupCancelled)):
                self._startup.close()
                return 0
            if isinstance(result, Exception):
                if isinstance(result, ExistingInstanceError):
                    self._startup.set_stage("视频信息提取台已经在运行")
                    if result.url:
                        print(f"已有实例在运行：{result.url}（可使用托盘打开界面）")
                    self._startup.close()
                    return 0
                if isinstance(result, StartupCancelled):
                    self._startup.close()
                    return 0
                LOGGER.error("应用启动失败：%s", result)
                self._startup.show_error(str(result))
                return self._wait_for_failure_action()
            if result is not True:
                error = RuntimeError("启动未产生有效结果，请查看日志")
                LOGGER.error("应用启动失败：%s", error)
                self._startup.show_error(str(error))
                return self._wait_for_failure_action()

            if not self._setup_ready():
                self._startup.close()
                self._run_first_setup(app)
            else:
                try:
                    app.open_window()
                except Exception as exc:
                    LOGGER.error("打开界面失败：%s", exc)
                    self._startup.show_error(str(exc))
                    return self._wait_for_failure_action()
                self._startup.close()

            try:
                self._tray.show("视频信息提取台 — 正在运行")
                self._tray_ready = True
            except Exception:
                LOGGER.exception("系统托盘不可用，回退到浏览器后台模式")
                app.wait_for_exit()
                return 0
            self._run_tray_loop()
            return 0
        finally:
            try:
                if self._tray_ready:
                    self._tray.hide()
            except Exception:
                LOGGER.exception("隐藏系统托盘失败")
            finally:
                self._tray_ready = False
                app.shutdown()
