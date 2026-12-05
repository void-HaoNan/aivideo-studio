# -*- coding: utf-8 -*-
"""PySide6 启动窗：无边框圆角卡片，视觉令牌取自 ``web/app.css``。

设计边界：

- 模块顶层不 import PySide6：``available`` 只做 ``find_spec`` 探测，
  ``preload`` / ``show`` 才真正导入 Qt。导入失败时 ``preload`` 返回 False，
  由 ``desktop_shell`` 回退到 ``startup_ui.StartupWindow``（GDI 窗）。
- 状态机与 GDI 启动窗一致：``set_stage`` / ``set_elapsed`` / ``set_progress``
  / ``show_error`` 可从任意线程调用，跨线程更新排队，由 UI 线程的 ``pump``
  统一应用；Qt 控件只在创建窗口的线程里访问。
- 不调用 ``QApplication.exec()``：桌面外壳保留自己的消息泵，``pump`` 内用
  ``processEvents`` 驱动 Qt；同一线程里的 ctypes 托盘窗口消息仍由外壳的
  ``tray.pump`` 正常派发，两者互不接管。
- ``close`` 是程序化收起（服务就绪后切换到托盘），不触发 ``on_close``；
  用户点「取消」、窗口按钮或 Alt+F4 才触发一次 ``on_close``。
"""
from __future__ import annotations

import importlib.util
import logging
import math
import os
import sys
import threading
from collections import deque

LOGGER = logging.getLogger("aivideo.startup_qt")

APP_TITLE = "视频信息提取台"
DEFAULT_STAGE = "正在启动本机服务"
RETRY_STAGE = "正在重新启动本机服务"
DEFAULT_ERROR = "启动失败，请查看日志。"
EXPLANATION = (
    "服务就绪后会自动打开界面，无需重复点击。\n"
    "关闭浏览器不会退出服务，可通过系统托盘打开或退出。"
)
FOOTER_NOTE = "本地运行，数据默认留在本机"

CARD_WIDTH = 560
CARD_HEIGHT = 430
CARD_ERROR_HEIGHT = 470
SHADOW_MARGIN = 28
TITLE_HEIGHT = 44
STAGE_TEXT_WIDTH = 470

THEME = {
    "card": "#ffffff",
    "surface_2": "#f4f6f9",
    "line": "#e3e7ee",
    "line_strong": "#d5dae3",
    "text": "#1b1f24",
    "text_2": "#5b6472",
    "text_3": "#8a93a0",
    "accent": "#2563eb",
    "accent_deep": "#1d4ed8",
    "accent_ink": "#1e40af",
    "accent_weak": "#eff6ff",
    "accent_fg": "#ffffff",
    "track": "#dfe6e9",
    "track_line": "#d5dee3",
    "err": "#b42318",
    "err_bg": "#fdecea",
    "err_line": "#f0c9c9",
    "close_hover": "#e81123",
}

_QT_MODULES = None
_QT_FAILED = False
_QAPP = None


def available():
    """PySide6 可导入才为 True；只用 find_spec 探测，不实际 import Qt。"""
    try:
        return importlib.util.find_spec("PySide6") is not None
    except (ImportError, ValueError):
        return False


def _load_qt():
    global _QT_MODULES, _QT_FAILED
    if _QT_MODULES is not None:
        return _QT_MODULES
    if _QT_FAILED:
        return None
    try:
        from PySide6 import QtCore, QtGui, QtWidgets
    except Exception:
        _QT_FAILED = True
        LOGGER.warning("PySide6 导入失败，启动窗回退原生 GDI", exc_info=True)
        return None
    _QT_MODULES = (QtCore, QtGui, QtWidgets)
    return _QT_MODULES


def preload():
    """在决定使用 Qt 启动窗后提前导入 PySide6；失败返回 False。"""
    return _load_qt() is not None


def _ensure_app(QtWidgets):
    global _QAPP
    app = QtWidgets.QApplication.instance()
    if app is None:
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("Qt 启动窗必须在主线程创建")
        app = QtWidgets.QApplication([])
    _QAPP = app
    try:
        app.setQuitOnLastWindowClosed(False)
    except Exception:
        LOGGER.warning("无法关闭 Qt 的最后一个窗口自动退出", exc_info=True)
    return app


def _icon_path():
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", "") or os.path.dirname(
            os.path.abspath(sys.executable))
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(base, "icons", "start.ico")
    return path if os.path.isfile(path) else None


def _clean_single_line(value, limit=200):
    return " ".join(str(value or "").split())[:limit]


def _clean_message(value, limit=500):
    text = str(value or "").replace("\x00", "").strip()
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return " ".join(line for line in lines if line)[:limit]


def _stylesheet(theme):
    return """
QWidget#startupCard { background: transparent; }
QWidget { font-family: "Microsoft YaHei", "Segoe UI", sans-serif;
          color: %(text)s; }
QFrame#card { background: %(card)s; border: 1px solid %(line)s;
              border-radius: 16px; }
QLabel#appTitle { color: %(text_2)s; font-size: 12px; }
QLabel#headline { color: %(text)s; font-size: 20px; font-weight: 600; }
QLabel#stageText { color: %(accent_ink)s; font-size: 14px; font-weight: 600; }
QLabel#elapsedText { color: %(text_3)s; font-size: 11px; }
QLabel#explanation { color: %(text_2)s; font-size: 12px; }
QLabel#footerNote { color: %(text_2)s; font-size: 11px; }
QLabel#stageDot { background: %(accent)s; border-radius: 4px; }
QLabel#brandBadge { background: transparent; color: #ffffff;
                    font-size: 28px; font-weight: 600; }
QLabel#brandBadge[placeholder="true"] { background: %(accent)s;
                    border-radius: 16px; }
QLabel#errorTitle { color: %(text)s; font-size: 20px; font-weight: 600; }
QLabel#errorText { color: %(err)s; font-size: 12px; }
QLabel#errorHint { color: %(text_2)s; font-size: 11px; }
QFrame#errorPanel { background: %(err_bg)s; border: 1px solid %(err_line)s;
                    border-radius: 10px; }
QFrame#footer { background: %(surface_2)s; border-top: 1px solid %(line)s;
                border-bottom-left-radius: 15px;
                border-bottom-right-radius: 15px; }
QToolButton#windowButton { border: 0; border-radius: 6px;
    background: transparent; color: %(text_2)s; font-size: 13px; }
QToolButton#windowButton:hover { background: %(surface_2)s; }
QToolButton#closeButton { border: 0; border-radius: 6px;
    background: transparent; color: %(text_2)s; font-size: 15px; }
QToolButton#closeButton:hover { background: %(close_hover)s; color: #ffffff; }
QPushButton[kind="footer"] { background: %(card)s; color: %(text)s;
    border: 1px solid %(line_strong)s; border-radius: 10px;
    padding: 0 14px; font-size: 12px; }
QPushButton[kind="footer"]:hover { background: %(accent_weak)s;
    border-color: %(accent)s; color: %(accent_ink)s; }
QPushButton[kind="primary"] { background: %(accent)s; color: %(accent_fg)s;
    border: 1px solid %(accent_deep)s; border-radius: 10px;
    padding: 0 16px; font-size: 12px; font-weight: 600; }
QPushButton[kind="primary"]:hover { background: %(accent_deep)s; }
""" % theme


def _create_widget(owner, qt):
    QtCore, QtGui, QtWidgets = qt
    _ensure_app(QtWidgets)

    class ProgressPill(QtWidgets.QWidget):
        """细进度条：未知总进度时跑忙碌动画，已知时按百分比填充。"""

        def __init__(self, parent=None):
            super().__init__(parent)
            self.setObjectName("progressPill")
            self.setFixedHeight(8)
            self.setMinimumWidth(80)
            self._value = None
            self._phase = 0.0
            self._timer = QtCore.QTimer(self)
            self._timer.setInterval(33)
            self._timer.timeout.connect(self._tick)

        @property
        def busy(self):
            return self._value is None

        @property
        def value(self):
            return self._value

        def set_value(self, value):
            value = None if value is None else max(0, min(100, int(value)))
            if value == self._value:
                return
            self._value = value
            if value is None:
                if self.isVisible() and not self._timer.isActive():
                    self._timer.start()
            else:
                self._timer.stop()
            self.update()

        def showEvent(self, event):
            super().showEvent(event)
            if self._value is None and not self._timer.isActive():
                self._timer.start()

        def hideEvent(self, event):
            self._timer.stop()
            super().hideEvent(event)

        def _tick(self):
            self._phase = (self._phase + 0.03) % 1.0
            self.update()

        def paintEvent(self, event):
            painter = QtGui.QPainter(self)
            painter.setRenderHint(
                QtGui.QPainter.RenderHint.Antialiasing, True)
            rect = QtCore.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            radius = rect.height() / 2.0
            path = QtGui.QPainterPath()
            path.addRoundedRect(rect, radius, radius)
            painter.setPen(QtGui.QPen(QtGui.QColor(THEME["track_line"]), 1))
            painter.setBrush(QtGui.QColor(THEME["track"]))
            painter.drawPath(path)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(THEME["accent"]))
            painter.setClipPath(path)
            if self._value is None:
                width = rect.width() * 0.30
                span = rect.width() + width
                left = rect.left() - width + self._phase * span
                painter.drawRoundedRect(
                    QtCore.QRectF(left, rect.top(), width, rect.height()),
                    radius, radius)
            elif self._value > 0:
                filled = rect.width() * self._value / 100.0
                painter.drawRoundedRect(
                    QtCore.QRectF(rect.left(), rect.top(),
                                  max(radius * 2.0, filled), rect.height()),
                    radius, radius)
            painter.end()

    class TitleBar(QtWidgets.QWidget):
        def __init__(self, parent):
            super().__init__(parent)
            self.setObjectName("titlebar")
            self.setFixedHeight(TITLE_HEIGHT)
            self._drag_offset = None
            row = QtWidgets.QHBoxLayout(self)
            row.setContentsMargins(18, 8, 10, 0)
            row.setSpacing(8)

            icon = QtWidgets.QLabel(self)
            icon.setFixedSize(18, 18)
            path = _icon_path()
            if path:
                pixmap = QtGui.QIcon(path).pixmap(18, 18)
                if not pixmap.isNull():
                    icon.setPixmap(pixmap)
            row.addWidget(icon)

            title = QtWidgets.QLabel(APP_TITLE, self)
            title.setObjectName("appTitle")
            row.addWidget(title)
            row.addStretch(1)

            self.minimize_button = QtWidgets.QToolButton(self)
            self.minimize_button.setObjectName("windowButton")
            self.minimize_button.setText("\u2014")
            self.minimize_button.setFixedSize(30, 26)
            self.minimize_button.setToolTip("最小化")
            self.minimize_button.setCursor(
                QtCore.Qt.CursorShape.PointingHandCursor)
            self.minimize_button.clicked.connect(
                lambda: self.window().showMinimized())
            row.addWidget(self.minimize_button)

            self.close_button = QtWidgets.QToolButton(self)
            self.close_button.setObjectName("closeButton")
            self.close_button.setText("\u00d7")
            self.close_button.setFixedSize(30, 26)
            self.close_button.setToolTip("取消启动并退出")
            self.close_button.setCursor(
                QtCore.Qt.CursorShape.PointingHandCursor)
            self.close_button.clicked.connect(owner._request_user_close)
            row.addWidget(self.close_button)

        def mousePressEvent(self, event):
            if event.button() != QtCore.Qt.MouseButton.LeftButton:
                super().mousePressEvent(event)
                return
            handle = self.window().windowHandle()
            moved = False
            if handle is not None:
                try:
                    moved = bool(handle.startSystemMove())
                except Exception:
                    moved = False
            if not moved:
                self._drag_offset = (
                    event.globalPosition().toPoint()
                    - self.window().frameGeometry().topLeft())
            event.accept()

        def mouseMoveEvent(self, event):
            if (self._drag_offset is not None
                    and event.buttons() & QtCore.Qt.MouseButton.LeftButton):
                self.window().move(
                    event.globalPosition().toPoint() - self._drag_offset)
                event.accept()
                return
            super().mouseMoveEvent(event)

        def mouseReleaseEvent(self, event):
            self._drag_offset = None
            super().mouseReleaseEvent(event)

    class StartupCard(QtWidgets.QWidget):
        def __init__(self):
            super().__init__(None)
            self._owner = owner
            self.setObjectName("startupCard")
            self.setWindowTitle(APP_TITLE)
            self.setWindowFlags(
                QtCore.Qt.WindowType.Window
                | QtCore.Qt.WindowType.FramelessWindowHint)
            self.setAttribute(
                QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
            icon_path = _icon_path()
            if icon_path:
                self.setWindowIcon(QtGui.QIcon(icon_path))
            self.setStyleSheet(_stylesheet(THEME))

            outer = QtWidgets.QVBoxLayout(self)
            outer.setContentsMargins(
                SHADOW_MARGIN, SHADOW_MARGIN, SHADOW_MARGIN, SHADOW_MARGIN)
            self.card = QtWidgets.QFrame(self)
            self.card.setObjectName("card")
            outer.addWidget(self.card)
            shadow = QtWidgets.QGraphicsDropShadowEffect(self.card)
            shadow.setBlurRadius(24)
            shadow.setOffset(0, 6)
            shadow.setColor(QtGui.QColor(15, 23, 42, 55))
            self.card.setGraphicsEffect(shadow)

            column = QtWidgets.QVBoxLayout(self.card)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(0)
            self.titlebar = TitleBar(self.card)
            column.addWidget(self.titlebar)
            divider = QtWidgets.QFrame(self.card)
            divider.setObjectName("divider")
            divider.setFixedHeight(1)
            divider.setStyleSheet(
                "background: %s; border: 0;" % THEME["line"])
            column.addWidget(divider)

            body = QtWidgets.QWidget(self.card)
            body_layout = QtWidgets.QVBoxLayout(body)
            body_layout.setContentsMargins(32, 2, 32, 12)
            body_layout.setSpacing(0)
            column.addWidget(body, 1)

            self.stack = QtWidgets.QStackedWidget(body)
            body_layout.addWidget(self.stack)
            self.starting_page = self._build_starting_page()
            self.error_page = self._build_error_page()
            self.stack.addWidget(self.starting_page)
            self.stack.addWidget(self.error_page)

            self.footer = self._build_footer(self.card)
            column.addWidget(self.footer)

            self._apply_size(CARD_WIDTH, CARD_HEIGHT)
            self._center()

        def _badge(self, size, parent):
            badge = QtWidgets.QLabel(parent)
            badge.setObjectName("brandBadge")
            badge.setFixedSize(size, size)
            badge.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            path = _icon_path()
            pixmap = QtGui.QIcon(path).pixmap(size, size) if path else None
            if pixmap is not None and not pixmap.isNull():
                badge.setPixmap(pixmap)
            else:
                badge.setProperty("placeholder", "true")
                badge.setText("提")
            return badge

        def _build_starting_page(self):
            page = QtWidgets.QWidget()
            column = QtWidgets.QVBoxLayout(page)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(0)
            column.addStretch(1)
            column.addSpacing(8)
            column.addWidget(self._badge(64, page), 0,
                             QtCore.Qt.AlignmentFlag.AlignHCenter)
            column.addSpacing(12)

            self.headline = QtWidgets.QLabel("正在启动视频信息提取台", page)
            self.headline.setObjectName("headline")
            self.headline.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            column.addWidget(self.headline)
            column.addSpacing(8)

            stage_row = QtWidgets.QHBoxLayout()
            stage_row.setContentsMargins(0, 0, 0, 0)
            stage_row.setSpacing(8)
            stage_row.addStretch(1)
            dot = QtWidgets.QLabel(page)
            dot.setObjectName("stageDot")
            dot.setFixedSize(8, 8)
            stage_row.addWidget(dot)
            self.stage_label = QtWidgets.QLabel(DEFAULT_STAGE, page)
            self.stage_label.setObjectName("stageText")
            stage_row.addWidget(self.stage_label)
            stage_row.addStretch(1)
            column.addLayout(stage_row)
            column.addSpacing(18)

            self.progress = ProgressPill(page)
            column.addWidget(self.progress)
            column.addSpacing(6)

            self.elapsed_label = QtWidgets.QLabel("已等待 0 秒", page)
            self.elapsed_label.setObjectName("elapsedText")
            self.elapsed_label.setAlignment(
                QtCore.Qt.AlignmentFlag.AlignRight)
            column.addWidget(self.elapsed_label)
            column.addSpacing(14)

            self.explanation = QtWidgets.QLabel(EXPLANATION, page)
            self.explanation.setObjectName("explanation")
            self.explanation.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            self.explanation.setWordWrap(True)
            column.addWidget(self.explanation)
            column.addStretch(1)
            return page

        def _build_error_page(self):
            page = QtWidgets.QWidget()
            column = QtWidgets.QVBoxLayout(page)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(0)
            column.addStretch(1)
            column.addSpacing(6)
            column.addWidget(self._badge(56, page), 0,
                             QtCore.Qt.AlignmentFlag.AlignHCenter)
            column.addSpacing(10)

            title = QtWidgets.QLabel("启动失败", page)
            title.setObjectName("errorTitle")
            title.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            column.addWidget(title)
            column.addSpacing(12)

            self.error_panel = QtWidgets.QFrame(page)
            self.error_panel.setObjectName("errorPanel")
            panel_layout = QtWidgets.QVBoxLayout(self.error_panel)
            panel_layout.setContentsMargins(18, 14, 18, 14)
            self.error_label = QtWidgets.QLabel(DEFAULT_ERROR, self.error_panel)
            self.error_label.setObjectName("errorText")
            self.error_label.setAlignment(
                QtCore.Qt.AlignmentFlag.AlignCenter)
            self.error_label.setWordWrap(True)
            panel_layout.addWidget(self.error_label)
            column.addWidget(self.error_panel)
            column.addSpacing(12)

            hint = QtWidgets.QLabel(
                "可以查看日志了解详情，然后重试或退出。", page)
            hint.setObjectName("errorHint")
            hint.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            column.addWidget(hint)
            column.addStretch(1)
            return page

        def _build_footer(self, parent):
            footer = QtWidgets.QFrame(parent)
            footer.setObjectName("footer")
            footer.setFixedHeight(64)
            row = QtWidgets.QHBoxLayout(footer)
            row.setContentsMargins(20, 0, 20, 0)
            row.setSpacing(8)

            note = QtWidgets.QLabel(FOOTER_NOTE, footer)
            note.setObjectName("footerNote")
            row.addWidget(note)
            row.addStretch(1)

            self.cancel_button = self._button(
                footer, "cancelButton", "取消", 64)
            self.cancel_button.clicked.connect(owner._request_user_close)
            row.addWidget(self.cancel_button)

            self.logs_button = self._button(
                footer, "logsButton", "查看日志", 84)
            self.logs_button.clicked.connect(owner._trigger_logs)
            row.addWidget(self.logs_button)

            self.exit_button = self._button(
                footer, "exitButton", "退出", 60)
            self.exit_button.clicked.connect(owner._request_user_close)
            self.exit_button.hide()
            row.addWidget(self.exit_button)

            self.retry_button = self._button(
                footer, "retryButton", "重试", 72, primary=True)
            self.retry_button.clicked.connect(owner._trigger_retry)
            self.retry_button.hide()
            row.addWidget(self.retry_button)
            return footer

        def _button(self, parent, name, text, width, primary=False):
            button = QtWidgets.QPushButton(text, parent)
            button.setObjectName(name)
            button.setProperty("kind", "primary" if primary else "footer")
            button.setFixedSize(width, 34)
            button.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            return button

        def apply_stage(self, text):
            self.stage_label.setText(text)
            self.stage_label.ensurePolished()
            width = self.stage_label.fontMetrics().horizontalAdvance(text)
            if width > STAGE_TEXT_WIDTH:
                self.stage_label.setWordWrap(True)
                self.stage_label.setFixedWidth(STAGE_TEXT_WIDTH)
            else:
                self.stage_label.setWordWrap(False)
                self.stage_label.setFixedWidth(max(40, width + 4))

        def apply_elapsed(self, seconds):
            self.elapsed_label.setText("已等待 %d 秒" % max(0, int(seconds)))

        def apply_progress(self, value):
            self.progress.set_value(value)

        def apply_error(self, message):
            self.error_label.setText(message)
            self.stack.setCurrentWidget(self.error_page)
            self.cancel_button.hide()
            self.exit_button.show()
            self.retry_button.show()
            self._apply_size(CARD_WIDTH, CARD_ERROR_HEIGHT)

        def apply_retry(self, stage_text):
            self.apply_stage(stage_text)
            self.elapsed_label.setText("已等待 0 秒")
            self.progress.set_value(None)
            self.stack.setCurrentWidget(self.starting_page)
            self.cancel_button.show()
            self.exit_button.hide()
            self.retry_button.hide()
            self._apply_size(CARD_WIDTH, CARD_HEIGHT)

        def _apply_size(self, width, height):
            self.card.setFixedSize(width, height)
            self.setFixedSize(width + SHADOW_MARGIN * 2,
                              height + SHADOW_MARGIN * 2)

        def _center(self):
            screen = self.screen()
            if screen is None:
                screen = QtGui.QGuiApplication.primaryScreen()
            if screen is None:
                return
            area = screen.availableGeometry()
            self.move(area.x() + (area.width() - self.width()) // 2,
                      area.y() + (area.height() - self.height()) // 2)

        def closeEvent(self, event):
            if owner.is_closed:
                event.accept()
                return
            owner._request_user_close()
            event.accept()

    return StartupCard()


class StartupWindow:
    """PySide6 启动窗；构造后由创建线程调用 ``show`` 与 ``pump``。"""

    def __init__(self, on_close=None, on_open_logs=None, on_retry=None):
        self._on_close = on_close
        self._on_open_logs = on_open_logs
        self._on_retry = on_retry
        self._ui_thread = threading.get_ident()
        self._lock = threading.RLock()
        self._pending = deque()
        self._widget = None
        self._closed = False
        self._state = "idle"
        self._stage = DEFAULT_STAGE
        self._elapsed = 0
        self._progress = None
        self._error = ""
        self._close_notified = False

    @property
    def state(self):
        with self._lock:
            return "closed" if self._closed else self._state

    @property
    def is_open(self):
        with self._lock:
            return self._widget is not None and not self._closed

    @property
    def is_closed(self):
        with self._lock:
            return self._closed

    @property
    def visible(self):
        with self._lock:
            widget = self._widget
            closed = self._closed
        if widget is None or closed:
            return False
        return bool(widget.isVisible())

    @property
    def stage_text(self):
        with self._lock:
            return self._stage

    @property
    def elapsed_seconds(self):
        with self._lock:
            return self._elapsed

    @property
    def progress_value(self):
        with self._lock:
            return self._progress

    @property
    def error_message(self):
        with self._lock:
            return self._error

    def show(self):
        self._require_ui_thread("show")
        self._drain()
        with self._lock:
            if self._closed:
                return
            widget = self._widget
        if widget is not None:
            widget.show()
            widget.raise_()
            widget.activateWindow()
            return
        qt = _load_qt()
        if qt is None:
            raise RuntimeError("PySide6 不可用，无法创建 Qt 启动窗")
        widget = _create_widget(self, qt)
        with self._lock:
            if self._closed:
                widget = None
            else:
                self._widget = widget
                self._state = ("error" if self._state == "error"
                               else "starting")
                stage, elapsed = self._stage, self._elapsed
                progress, error = self._progress, self._error
                state = self._state
        if widget is None:
            return
        widget.apply_stage(stage)
        widget.apply_elapsed(elapsed)
        widget.apply_progress(progress)
        if state == "error":
            widget.apply_error(error)
        widget.show()
        widget.raise_()
        widget.activateWindow()

    def set_stage(self, text):
        text = _clean_single_line(text)
        if not text:
            return
        self._post("stage", text)

    def set_elapsed(self, seconds):
        try:
            value = float(seconds)
            if not math.isfinite(value):
                return
            value = int(value)
        except (TypeError, ValueError, OverflowError):
            return
        self._post("elapsed", max(0, value))

    def set_progress(self, percent):
        if percent is None:
            value = None
        else:
            try:
                value = int(percent)
            except (TypeError, ValueError, OverflowError):
                return
            value = max(0, min(100, value))
        self._post("progress", value)

    def show_error(self, message):
        message = _clean_message(message) or DEFAULT_ERROR
        self._post("error", message)

    def close(self):
        if threading.get_ident() != self._ui_thread:
            with self._lock:
                if not self._closed:
                    self._pending.append(("close",))
            return
        self._finish_close()
        self._flush_deletes()

    def pump(self):
        self._require_ui_thread("pump")
        self._drain()
        with self._lock:
            closed = self._closed
            widget = self._widget
        if closed or widget is None:
            if closed:
                self._flush_deletes()
            return False
        qt = _load_qt()
        try:
            if qt is not None:
                qt[2].QApplication.processEvents()
        except Exception:
            LOGGER.exception("Qt 启动窗事件处理失败")
            return False
        self._drain()
        with self._lock:
            alive = not self._closed and self._widget is not None
        if not alive:
            self._flush_deletes()
        return alive

    def _flush_deletes(self):
        """在主线程、Qt 信号处理之外清理 deleteLater 的窗口对象。"""
        qt = _load_qt()
        if qt is None:
            return
        try:
            qt[0].QCoreApplication.sendPostedEvents(
                None, qt[0].QEvent.Type.DeferredDelete)
        except Exception:
            LOGGER.warning("清理 Qt 启动窗延迟删除失败", exc_info=True)

    def _require_ui_thread(self, name):
        if threading.get_ident() != self._ui_thread:
            raise RuntimeError(
                "%s() 必须在创建 Qt 启动窗的线程调用" % (name,))

    def _post(self, kind, *args):
        with self._lock:
            if self._closed:
                return
            if threading.get_ident() == self._ui_thread:
                getattr(self, "_apply_" + kind)(*args)
            else:
                self._pending.append((kind,) + args)

    def _drain(self):
        while True:
            with self._lock:
                if not self._pending:
                    return
                kind, *args = self._pending.popleft()
            getattr(self, "_apply_" + kind)(*args)

    def _apply_stage(self, text):
        with self._lock:
            if self._closed or text == self._stage:
                return
            self._stage = text
            widget = self._widget
        if widget is not None:
            widget.apply_stage(text)

    def _apply_elapsed(self, seconds):
        with self._lock:
            if self._closed or seconds == self._elapsed:
                return
            self._elapsed = int(seconds)
            widget = self._widget
        if widget is not None:
            widget.apply_elapsed(self._elapsed)

    def _apply_progress(self, value):
        with self._lock:
            if self._closed or value == self._progress:
                return
            self._progress = value
            widget = self._widget
        if widget is not None:
            widget.apply_progress(value)

    def _apply_error(self, message):
        with self._lock:
            if self._closed:
                return
            self._state = "error"
            self._error = message
            widget = self._widget
        if widget is not None:
            widget.apply_error(message)

    def _apply_close(self):
        self._finish_close()

    def _apply_retry(self):
        with self._lock:
            if self._closed:
                return
            self._state = "starting"
            self._error = ""
            self._stage = RETRY_STAGE
            self._elapsed = 0
            self._progress = None
            widget = self._widget
        if widget is not None:
            widget.apply_retry(RETRY_STAGE)

    def _finish_close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._state = "closed"
            widget = self._widget
            self._widget = None
            self._pending.clear()
        if widget is not None:
            try:
                widget.close()
                widget.deleteLater()
            except Exception:
                LOGGER.exception("销毁 Qt 启动窗失败")

    def _trigger_logs(self):
        self._require_ui_thread("logs")
        self._invoke(self._on_open_logs, "on_open_logs")

    def _trigger_retry(self):
        self._require_ui_thread("retry")
        with self._lock:
            if self._closed or self._state != "error":
                return
        self._apply_retry()
        self._invoke(self._on_retry, "on_retry")

    def _request_user_close(self):
        self._require_ui_thread("close")
        with self._lock:
            if self._closed:
                return
        self._notify_close()
        self._finish_close()

    def _notify_close(self):
        with self._lock:
            if self._close_notified:
                return
            self._close_notified = True
            callback = self._on_close
        self._invoke(callback, "on_close")

    def _invoke(self, callback, label, *args):
        if callback is None:
            return
        try:
            callback(*args)
        except Exception:
            LOGGER.exception("%s 回调失败", label)
