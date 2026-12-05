# -*- coding: utf-8 -*-
"""原生启动窗：Win32/GDI 绘制，不依赖 WebView 或第三方 GUI 库。

设计约束：

- ``StartupWindow`` 只负责状态机与消息分发，Win32 调用全部经过可注入的后端；
  离线测试用假后端验证命令映射，真实渲染仍走 user32/gdi32。
- 构造只记录回调和线程归属，不加载 DLL、不设置 DPI、不注册窗口类；``show``
  才创建后端。``enabled=False`` 或 ``StartupWindow.headless()`` 可让 CLI 在
  构造前彻底避开 Win32，GUI 初始化异常由调用方捕获后回退。
- 窗口、GDI 字体缓存与消息泵都属于创建 ``StartupWindow`` 的线程。后台线程可以
  调用 ``set_stage`` / ``set_elapsed`` / ``show_error``，更新会排队，在下一次
  ``pump`` 时由 UI 线程应用。
- ``close`` 是程序化收起窗口（服务就绪后切换到托盘），不触发 ``on_close``；
  用户点关闭按钮、按系统关闭或失败页的「退出」才会触发一次 ``on_close``。
- 进度条是不确定动画，模型中没有百分比字段，也不绘制任何百分比。
"""
from __future__ import annotations

import ctypes
import logging
import math
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass

LOGGER = logging.getLogger("aivideo.startup_ui")

APP_TITLE = "视频信息提取台"
CONTENT_WIDTH = 560
TITLEBAR_HEIGHT = 42
FOOTER_HEIGHT = 64
STARTUP_HEIGHT = 430
ERROR_HEIGHT = 470
ACCENT = "#2563eb"
FONT_FAMILIES = ("Segoe UI", "Microsoft YaHei")
DEFAULT_STAGE = "正在启动本机服务"
RETRY_STAGE = "正在重新启动本机服务"
DEFAULT_ERROR = "启动失败，请查看日志。"
EXPLANATION = (
    "服务就绪后会自动打开界面，无需重复点击。\n"
    "关闭浏览器不会退出服务，可通过系统托盘打开或退出。"
)
FOOTER_NOTE = "本地运行，数据默认留在本机"

CONTROL_ICON_SIZE = 16
CONTROL_ICON_STROKE = 1.8

# Feather 风格的 24 网格路径。窗口按钮只由这些折线经 GDI 描边绘制，
# 不使用任何 Unicode 符号冒充图标。
CONTROL_ICON_PATHS = {
    "minimize": (
        ((5, 12), (19, 12)),
    ),
    "maximize": (
        ((8, 3), (5, 3), (3, 5), (3, 8)),
        ((16, 3), (19, 3), (21, 5), (21, 8)),
        ((21, 16), (21, 19), (19, 21), (16, 21)),
        ((8, 21), (5, 21), (3, 19), (3, 16)),
    ),
    "restore": (
        ((9, 9), (20, 9), (20, 20), (9, 20), (9, 9)),
        ((5, 15), (4, 15), (4, 4), (15, 4), (15, 5)),
    ),
    "close": (
        ((6, 6), (18, 18)),
        ((18, 6), (6, 18)),
    ),
}


def _rgb(value):
    value = value.lstrip("#")
    red, green, blue = (int(value[index:index + 2], 16) for index in (0, 2, 4))
    return red | (green << 8) | (blue << 16)


def control_icon_segments(kind, left, top, size):
    """把 24 网格图标换算到以 DIP 为单位的折线坐标。"""
    try:
        paths = CONTROL_ICON_PATHS[kind]
    except KeyError:
        raise ValueError("未知窗口图标：%s" % (kind,)) from None
    factor = float(size) / 24.0
    return tuple(
        tuple((left + px * factor, top + py * factor) for px, py in path)
        for path in paths
    )


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    width: int
    height: int

    @property
    def right(self):
        return self.x + self.width

    @property
    def bottom(self):
        return self.y + self.height

    @property
    def center(self):
        return (self.x + self.width // 2, self.y + self.height // 2)

    def contains(self, x, y):
        return self.x <= x < self.right and self.y <= y < self.bottom


@dataclass(frozen=True)
class Control:
    command: str
    icon: str
    rect: Rect
    hovered: bool = False


@dataclass(frozen=True)
class Button:
    command: str
    label: str
    rect: Rect
    primary: bool = False
    hovered: bool = False


@dataclass(frozen=True)
class StartupLayout:
    width: int
    height: int
    titlebar: Rect
    footer: Rect
    content: Rect
    controls: tuple
    buttons: tuple

    def control_at(self, x, y):
        for item in self.controls:
            if item.rect.contains(x, y):
                return item.command
        return None

    def button_at(self, x, y):
        for item in self.buttons:
            if item.rect.contains(x, y):
                return item.command
        return None

    def hit(self, x, y):
        return self.control_at(x, y) or self.button_at(x, y)


@dataclass(frozen=True)
class StartupView:
    state: str
    title: str
    stage_text: str
    elapsed_text: str
    error_message: str
    explanation: str
    footer_note: str
    width: int
    height: int
    accent: str
    font_family: str
    cjk_font_family: str
    show_progress: bool
    progress_indeterminate: bool
    progress_value: None
    maximized: bool
    controls: tuple
    buttons: tuple
    layout: StartupLayout


def build_layout(width, height, state, maximized=False):
    """按 DIP 生成布局；内容列固定 560，窗口更宽时居中。"""
    width = max(CONTENT_WIDTH, int(width))
    base_height = ERROR_HEIGHT if state == "error" else STARTUP_HEIGHT
    height = max(base_height, int(height))
    footer_top = height - FOOTER_HEIGHT
    content_left = (width - CONTENT_WIDTH) // 2

    controls = []
    control_x = width - 6 - 46 * 3 - 2 * 2
    specs = (
        ("minimize", "minimize"),
        ("maximize", "restore" if maximized else "maximize"),
        ("close", "close"),
    )
    for index, (command, icon) in enumerate(specs):
        controls.append(Control(
            command=command,
            icon=icon,
            rect=Rect(control_x + index * 48, 1, 46, 40),
        ))

    buttons = []
    button_y = footer_top + (FOOTER_HEIGHT - 36) // 2
    if state == "error":
        retry_x = width - 24 - 76
        logs_x = retry_x - 8 - 88
        exit_x = logs_x - 8 - 64
        buttons.append(Button("exit", "退出", Rect(exit_x, button_y, 64, 36)))
        buttons.append(Button(
            "open_logs", "查看日志", Rect(logs_x, button_y, 88, 36)))
        buttons.append(Button(
            "retry", "重试", Rect(retry_x, button_y, 76, 36),
            primary=True))
    else:
        buttons.append(Button(
            "open_logs", "查看日志",
            Rect(width - 24 - 88, button_y, 88, 36)))

    return StartupLayout(
        width=width,
        height=height,
        titlebar=Rect(0, 0, width, TITLEBAR_HEIGHT),
        footer=Rect(0, footer_top, width, FOOTER_HEIGHT),
        content=Rect(0, TITLEBAR_HEIGHT, width, footer_top - TITLEBAR_HEIGHT),
        controls=tuple(controls),
        buttons=tuple(buttons),
    )


def _clean_single_line(value, limit=200):
    text = " ".join(str(value or "").split())
    return text[:limit]


def _clean_message(value, limit=500):
    text = str(value or "").replace("\x00", "").strip()
    lines = [" ".join(line.split()) for line in text.splitlines()]
    text = " ".join(line for line in lines if line)
    return text[:limit]


class _HeadlessBackend:
    """非 Windows 或显式禁用 GUI 时的占位后端，不创建任何窗口。"""

    def __init__(self):
        self._size = (CONTENT_WIDTH, STARTUP_HEIGHT)
        self._open = False
        self.redraws = []

    def create_window(self, title, width, height, on_message):
        self._size = (width, height)
        self._open = True
        return 1

    def show(self, hwnd):
        self._open = True

    def destroy(self, hwnd):
        was_open = self._open
        self._open = False
        if was_open:
            self.redraws.append(hwnd)

    def pump(self, on_message):
        return self._open

    def client_size(self, hwnd):
        return self._size

    def render(self, hwnd, view):
        return None

    def invalidate(self, hwnd):
        return None

    def resize(self, hwnd, width, height):
        self._size = (width, height)
        return True

    def minimize(self, hwnd):
        return None

    def toggle_maximize(self, hwnd):
        return False

    def is_maximized(self, hwnd):
        return False

    def set_timer(self, hwnd, interval_ms):
        return None

    def stop_timer(self, hwnd):
        return None

    def set_cursor(self, cursor):
        return None


if sys.platform == "win32":
    from ctypes import wintypes

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(
        LRESULT, wintypes.HWND, wintypes.UINT,
        wintypes.WPARAM, wintypes.LPARAM)

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    class POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG), ("top", wintypes.LONG),
            ("right", wintypes.LONG), ("bottom", wintypes.LONG),
        ]

    class MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("message", wintypes.UINT),
            ("wParam", wintypes.WPARAM),
            ("lParam", wintypes.LPARAM),
            ("time", wintypes.DWORD),
            ("pt", POINT),
            ("lPrivate", wintypes.DWORD),
        ]

    class PAINTSTRUCT(ctypes.Structure):
        _fields_ = [
            ("hdc", wintypes.HDC),
            ("fErase", wintypes.BOOL),
            ("rcPaint", RECT),
            ("fRestore", wintypes.BOOL),
            ("fIncUpdate", wintypes.BOOL),
            ("rgbReserved", ctypes.c_ubyte * 32),
        ]

    class LOGFONTW(ctypes.Structure):
        _fields_ = [
            ("lfHeight", wintypes.LONG),
            ("lfWidth", wintypes.LONG),
            ("lfEscapement", wintypes.LONG),
            ("lfOrientation", wintypes.LONG),
            ("lfWeight", wintypes.LONG),
            ("lfItalic", ctypes.c_ubyte),
            ("lfUnderline", ctypes.c_ubyte),
            ("lfStrikeOut", ctypes.c_ubyte),
            ("lfCharSet", ctypes.c_ubyte),
            ("lfOutPrecision", ctypes.c_ubyte),
            ("lfClipPrecision", ctypes.c_ubyte),
            ("lfQuality", ctypes.c_ubyte),
            ("lfPitchAndFamily", ctypes.c_ubyte),
            ("lfFaceName", ctypes.c_wchar * 32),
        ]

    class SIZE(ctypes.Structure):
        _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]

    class LOGBRUSH(ctypes.Structure):
        _fields_ = [
            ("lbStyle", wintypes.UINT),
            ("lbColor", wintypes.COLORREF),
            ("lbHatch", ctypes.c_size_t),
        ]

    class TRACKMOUSEEVENT(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("hwndTrack", wintypes.HWND),
            ("dwHoverTime", wintypes.DWORD),
        ]

    class MINMAXINFO(ctypes.Structure):
        _fields_ = [
            ("ptReserved", POINT),
            ("ptMaxSize", POINT),
            ("ptMaxPosition", POINT),
            ("ptMinTrackSize", POINT),
            ("ptMaxTrackSize", POINT),
        ]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", RECT),
            ("rcWork", RECT),
            ("dwFlags", wintypes.DWORD),
        ]


_WINDOW_BACKENDS = {}
_WNDPROC_REF = None
_CLASS_ATOM = None
_CLASS_NAME = "AIVideoStartupWindow"
_CLASS_LOCK = threading.Lock()


def _install_window_proc(user32):
    global _WNDPROC_REF
    if _WNDPROC_REF is not None:
        return

    @WNDPROC
    def window_proc(hwnd, message, wparam, lparam):
        backend = _WINDOW_BACKENDS.get(int(hwnd or 0))
        if backend is not None:
            try:
                return backend._wndproc(hwnd, message, wparam, lparam)
            except Exception:
                LOGGER.exception("启动窗窗口过程失败：0x%04X", message)
        return user32.DefWindowProcW(hwnd, message, wparam, lparam)

    _WNDPROC_REF = window_proc


class _Win32Backend:
    """user32/gdi32 后端。只应由创建窗口的线程调用。"""

    WS_POPUP = 0x80000000
    WS_THICKFRAME = 0x00040000
    WS_MINIMIZEBOX = 0x00020000
    WS_MAXIMIZEBOX = 0x00010000
    WS_SYSMENU = 0x00080000
    WS_CLIPCHILDREN = 0x02000000
    WS_EX_APPWINDOW = 0x00040000
    CS_DROPSHADOW = 0x00020000
    CS_HREDRAW = 0x0002
    CS_VREDRAW = 0x0001
    CS_DBLCLKS = 0x0008
    CLASS_STYLE = (CS_DROPSHADOW | CS_HREDRAW | CS_VREDRAW | CS_DBLCLKS)
    SW_SHOWNORMAL = 1
    SW_SHOW = 5
    SW_MINIMIZE = 6
    SW_MAXIMIZE = 3
    SW_RESTORE = 9
    SWP_NOSIZE = 0x0001
    SWP_NOMOVE = 0x0002
    SWP_NOZORDER = 0x0004
    SWP_NOACTIVATE = 0x0010
    PM_REMOVE = 0x0001
    WM_NCCREATE = 0x0081
    WM_DESTROY = 0x0002
    WM_SIZE = 0x0005
    WM_PAINT = 0x000F
    WM_CLOSE = 0x0010
    WM_ERASEBKGND = 0x0014
    WM_SETCURSOR = 0x0020
    WM_GETMINMAXINFO = 0x0024
    WM_MOUSEMOVE = 0x0200
    WM_LBUTTONDOWN = 0x0201
    WM_LBUTTONUP = 0x0202
    WM_LBUTTONDBLCLK = 0x0203
    WM_NCHITTEST = 0x0084
    WM_NCLBUTTONDBLCLK = 0x00A3
    WM_TIMER = 0x0113
    WM_MOUSELEAVE = 0x02A3
    WM_DPICHANGED = 0x02E0
    HTCLIENT = 1
    HTCAPTION = 2
    SPI_GETWORKAREA = 0x0030
    LOGPIXELSX = 88
    NULL_BRUSH = 5
    NULL_PEN = 8
    TME_LEAVE = 0x00000002
    MONITOR_DEFAULTTONEAREST = 2
    DWMWA_WINDOW_CORNER_PREFERENCE = 33
    DWMWCP_ROUND = 2
    TRANSPARENT = 1
    BS_SOLID = 0
    PS_GEOMETRIC = 0x00010000
    PS_SOLID = 0
    PS_ENDCAP_ROUND = 0x00000000
    PS_JOIN_ROUND = 0x00000000
    SRCCOPY = 0x00CC0020
    RDW_INVALIDATE = 0x0001
    RDW_ALLCHILDREN = 0x0080
    RDW_UPDATENOW = 0x0100
    REDRAW_FLAGS = RDW_INVALIDATE | RDW_ALLCHILDREN | RDW_UPDATENOW
    DT_LEFT = 0x0000
    DT_CENTER = 0x0001
    DT_RIGHT = 0x0002
    DT_VCENTER = 0x0004
    DT_WORDBREAK = 0x0010
    DT_SINGLELINE = 0x0020
    DT_NOPREFIX = 0x0800
    DT_END_ELLIPSIS = 0x8000
    FW_NORMAL = 400
    FW_SEMIBOLD = 600
    DEFAULT_CHARSET = 1
    CLEARTYPE_QUALITY = 5
    COLOR_BG = _rgb("#fbfdfe")
    COLOR_CARD = _rgb("#ffffff")
    COLOR_TITLE_TEXT = _rgb("#1b1f24")
    COLOR_TEXT = _rgb("#5b6472")
    COLOR_TEXT_SOFT = _rgb("#5b6573")
    COLOR_ACCENT = _rgb(ACCENT)
    COLOR_ACCENT_DEEP = _rgb("#1d4ed8")
    COLOR_ACCENT_INK = _rgb("#1e40af")
    COLOR_ACCENT_WEAK = _rgb("#eff6ff")
    COLOR_TRACK = _rgb("#dfe6e9")
    COLOR_LINE = _rgb("#e3e9ef")
    COLOR_BORDER = _rgb("#cbd5e1")
    COLOR_CLOSE_HOVER = _rgb("#e81123")
    COLOR_DANGER_INK = _rgb("#8a1f1f")
    COLOR_DANGER_BG = _rgb("#fff5f5")
    COLOR_DANGER_LINE = _rgb("#f0c9c9")

    def __init__(self):
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.user32 = user32
        self.gdi32 = gdi32
        self.kernel32 = kernel32
        self._fonts = {}
        self._hwnds = set()
        self._scales = {}
        self._callbacks = {}
        self._dwmapi = None
        self._class_name = _CLASS_NAME
        self._init_api()
        self._enable_dpi_awareness()
        _install_window_proc(user32)
        self._register_class()

    def _init_api(self):
        user32 = self.user32
        gdi32 = self.gdi32
        kernel32 = self.kernel32
        u = user32
        u.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
        u.RegisterClassExW.restype = wintypes.ATOM
        u.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
            wintypes.DWORD, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
            wintypes.HINSTANCE, wintypes.LPVOID]
        u.CreateWindowExW.restype = wintypes.HWND
        u.DefWindowProcW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.DefWindowProcW.restype = LRESULT
        u.DestroyWindow.argtypes = [wintypes.HWND]
        u.DestroyWindow.restype = wintypes.BOOL
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.ShowWindow.restype = wintypes.BOOL
        u.UpdateWindow.argtypes = [wintypes.HWND]
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.SetForegroundWindow.restype = wintypes.BOOL
        u.PeekMessageW.argtypes = [
            ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT,
            wintypes.UINT, wintypes.UINT]
        u.PeekMessageW.restype = wintypes.BOOL
        u.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
        u.TranslateMessage.restype = wintypes.BOOL
        u.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
        u.DispatchMessageW.restype = LRESULT
        u.PostQuitMessage.argtypes = [ctypes.c_int]
        u.PostMessageW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.PostMessageW.restype = wintypes.BOOL
        u.SendMessageW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.SendMessageW.restype = LRESULT
        u.IsZoomed.argtypes = [wintypes.HWND]
        u.IsZoomed.restype = wintypes.BOOL
        u.InvalidateRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT),
                                     wintypes.BOOL]
        u.InvalidateRect.restype = wintypes.BOOL
        u.RedrawWindow.argtypes = [
            wintypes.HWND, ctypes.POINTER(RECT), wintypes.HRGN,
            wintypes.UINT]
        u.RedrawWindow.restype = wintypes.BOOL
        u.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
        u.GetClientRect.restype = wintypes.BOOL
        u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
        u.GetWindowRect.restype = wintypes.BOOL
        u.AdjustWindowRectEx.argtypes = [
            ctypes.POINTER(RECT), wintypes.DWORD, wintypes.BOOL,
            wintypes.DWORD]
        u.AdjustWindowRectEx.restype = wintypes.BOOL
        u.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT]
        u.SetWindowPos.restype = wintypes.BOOL
        u.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
        u.SetWindowRgn.restype = ctypes.c_int
        u.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t,
                               wintypes.UINT, ctypes.c_void_p]
        u.SetTimer.restype = ctypes.c_size_t
        u.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
        u.KillTimer.restype = wintypes.BOOL
        u.GetDC.argtypes = [wintypes.HWND]
        u.GetDC.restype = wintypes.HDC
        u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        u.ReleaseDC.restype = ctypes.c_int
        u.GetSystemMetrics.argtypes = [ctypes.c_int]
        u.GetSystemMetrics.restype = ctypes.c_int
        u.SystemParametersInfoW.argtypes = [
            wintypes.UINT, wintypes.UINT, wintypes.LPVOID, wintypes.UINT]
        u.SystemParametersInfoW.restype = wintypes.BOOL
        if hasattr(u, "GetDpiForWindow"):
            u.GetDpiForWindow.argtypes = [wintypes.HWND]
            u.GetDpiForWindow.restype = wintypes.UINT
        u.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(POINT)]
        u.ScreenToClient.restype = wintypes.BOOL
        u.SetCapture.argtypes = [wintypes.HWND]
        u.SetCapture.restype = wintypes.HWND
        u.ReleaseCapture.argtypes = []
        u.ReleaseCapture.restype = wintypes.BOOL
        u.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        u.LoadCursorW.restype = wintypes.HANDLE
        u.SetCursor.argtypes = [wintypes.HANDLE]
        u.SetCursor.restype = wintypes.HANDLE
        u.TrackMouseEvent.argtypes = [ctypes.POINTER(TRACKMOUSEEVENT)]
        u.TrackMouseEvent.restype = wintypes.BOOL
        u.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        u.MonitorFromWindow.restype = wintypes.HMONITOR
        u.GetMonitorInfoW.argtypes = [
            wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
        u.GetMonitorInfoW.restype = wintypes.BOOL
        if hasattr(u, "SetProcessDpiAwarenessContext"):
            u.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            u.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
        gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
        gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int,
                                    wintypes.COLORREF]
        gdi32.CreatePen.restype = wintypes.HPEN
        gdi32.ExtCreatePen.argtypes = [
            wintypes.DWORD, wintypes.UINT, ctypes.POINTER(LOGBRUSH),
            wintypes.DWORD, ctypes.c_void_p]
        gdi32.ExtCreatePen.restype = wintypes.HPEN
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.CreateFontIndirectW.argtypes = [ctypes.POINTER(LOGFONTW)]
        gdi32.CreateFontIndirectW.restype = wintypes.HFONT
        gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
        gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
        u.DrawTextW.argtypes = [
            wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int,
            ctypes.POINTER(RECT), wintypes.UINT]
        u.DrawTextW.restype = ctypes.c_int
        gdi32.GetTextExtentPoint32W.argtypes = [
            wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int,
            ctypes.POINTER(SIZE)]
        gdi32.GetTextExtentPoint32W.restype = wintypes.BOOL
        gdi32.CreateRoundRectRgn.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int]
        gdi32.CreateRoundRectRgn.restype = wintypes.HRGN
        gdi32.SelectClipRgn.argtypes = [wintypes.HDC, wintypes.HRGN]
        gdi32.SelectClipRgn.restype = ctypes.c_int
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.RoundRect.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, ctypes.c_int]
        gdi32.RoundRect.restype = wintypes.BOOL
        gdi32.Rectangle.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_int]
        gdi32.Rectangle.restype = wintypes.BOOL
        gdi32.Ellipse.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_int]
        gdi32.Ellipse.restype = wintypes.BOOL
        gdi32.Polygon.argtypes = [wintypes.HDC, ctypes.POINTER(POINT),
                                  ctypes.c_int]
        gdi32.Polygon.restype = wintypes.BOOL
        gdi32.MoveToEx.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_void_p]
        gdi32.MoveToEx.restype = wintypes.BOOL
        gdi32.LineTo.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi32.LineTo.restype = wintypes.BOOL
        u.BeginPaint.argtypes = [wintypes.HWND,
                                 ctypes.POINTER(PAINTSTRUCT)]
        u.BeginPaint.restype = wintypes.HDC
        u.EndPaint.argtypes = [wintypes.HWND,
                               ctypes.POINTER(PAINTSTRUCT)]
        u.EndPaint.restype = wintypes.BOOL
        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.CreateCompatibleBitmap.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        gdi32.BitBlt.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int,
            wintypes.DWORD]
        gdi32.BitBlt.restype = wintypes.BOOL
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        gdi32.DeleteDC.restype = wintypes.BOOL
        gdi32.SaveDC.argtypes = [wintypes.HDC]
        gdi32.SaveDC.restype = ctypes.c_int
        gdi32.RestoreDC.argtypes = [wintypes.HDC, ctypes.c_int]
        gdi32.RestoreDC.restype = wintypes.BOOL
        u.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(RECT),
                               wintypes.HBRUSH]
        u.FillRect.restype = ctypes.c_int
        gdi32.GetDeviceCaps.argtypes = [wintypes.HDC, ctypes.c_int]
        gdi32.GetDeviceCaps.restype = ctypes.c_int
        gdi32.GetStockObject.argtypes = [ctypes.c_int]
        gdi32.GetStockObject.restype = wintypes.HGDIOBJ

    def _enable_dpi_awareness(self):
        try:
            self.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            try:
                shcore = ctypes.WinDLL("shcore")
                shcore.SetProcessDpiAwareness(2)
            except Exception:
                pass

    def _register_class(self):
        global _CLASS_ATOM
        with _CLASS_LOCK:
            if _CLASS_ATOM:
                return
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.style = self.CLASS_STYLE
            wc.lpfnWndProc = _WNDPROC_REF
            wc.hInstance = self.kernel32.GetModuleHandleW(None)
            wc.hCursor = self.user32.LoadCursorW(None, ctypes.c_void_p(32512))
            wc.hbrBackground = None
            wc.lpszClassName = self._class_name
            atom = self.user32.RegisterClassExW(ctypes.byref(wc))
            if not atom:
                error = ctypes.get_last_error()
                if error not in (0, 1410):
                    raise ctypes.WinError(error)
            _CLASS_ATOM = atom

    def _system_scale(self):
        hdc = self.user32.GetDC(None)
        if not hdc:
            return 1.0
        try:
            dpi = self.gdi32.GetDeviceCaps(hdc, self.LOGPIXELSX) or 96
        finally:
            self.user32.ReleaseDC(None, hdc)
        return max(1.0, float(dpi) / 96.0)

    def _scale_for(self, hwnd):
        cached = self._scales.get(hwnd)
        if cached:
            return cached
        try:
            dpi = self.user32.GetDpiForWindow(hwnd) or 96
        except Exception:
            dpi = 96
        scale = max(1.0, float(dpi) / 96.0)
        self._scales[hwnd] = scale
        return scale

    def _outer_size(self, width, height, scale):
        style = (self.WS_POPUP | self.WS_THICKFRAME | self.WS_MINIMIZEBOX
                 | self.WS_MAXIMIZEBOX | self.WS_SYSMENU
                 | self.WS_CLIPCHILDREN)
        rect = RECT()
        rect.left = 0
        rect.top = 0
        rect.right = int(round(width * scale))
        rect.bottom = int(round(height * scale))
        self.user32.AdjustWindowRectEx(
            ctypes.byref(rect), style, False, self.WS_EX_APPWINDOW)
        return rect.right - rect.left, rect.bottom - rect.top

    def create_window(self, title, width, height, on_message):
        scale = self._system_scale()
        outer_width, outer_height = self._outer_size(width, height, scale)
        work = RECT()
        self.user32.SystemParametersInfoW(
            self.SPI_GETWORKAREA, 0, ctypes.byref(work), 0)
        left = work.left + max(0, (work.right - work.left - outer_width) // 2)
        top = work.top + max(0, (work.bottom - work.top - outer_height) // 2)
        style = (self.WS_POPUP | self.WS_THICKFRAME | self.WS_MINIMIZEBOX
                 | self.WS_MAXIMIZEBOX | self.WS_SYSMENU
                 | self.WS_CLIPCHILDREN)
        hwnd = self.user32.CreateWindowExW(
            self.WS_EX_APPWINDOW, self._class_name, str(title), style,
            left, top, outer_width, outer_height, None, None,
            self.kernel32.GetModuleHandleW(None), None)
        if not hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        hwnd = int(hwnd)
        self._hwnds.add(hwnd)
        self._scales[hwnd] = self._scale_for(hwnd)
        self._callbacks[hwnd] = on_message
        _WINDOW_BACKENDS[hwnd] = self
        self._apply_region(hwnd)
        return hwnd

    def _apply_region(self, hwnd):
        if sys.getwindowsversion().build >= 22000:
            try:
                if self._dwmapi is None:
                    dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
                    dwmapi.DwmSetWindowAttribute.argtypes = [
                        wintypes.HWND, wintypes.DWORD, ctypes.c_void_p,
                        wintypes.DWORD]
                    dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
                    self._dwmapi = dwmapi
                preference = ctypes.c_int(self.DWMWCP_ROUND)
                result = self._dwmapi.DwmSetWindowAttribute(
                    hwnd, self.DWMWA_WINDOW_CORNER_PREFERENCE,
                    ctypes.byref(preference), ctypes.sizeof(preference))
                if result == 0:
                    return
            except Exception:
                pass
        rect = RECT()
        if not self.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return
        width = max(1, rect.right - rect.left)
        height = max(1, rect.bottom - rect.top)
        diameter = max(2, int(round(32 * self._scale_for(hwnd))))
        region = self.gdi32.CreateRoundRectRgn(
            0, 0, width + 1, height + 1, diameter, diameter)
        if region:
            if not self.user32.SetWindowRgn(hwnd, region, True):
                self.gdi32.DeleteObject(region)

    def show(self, hwnd):
        self.user32.ShowWindow(hwnd, self.SW_SHOWNORMAL)
        self.user32.UpdateWindow(hwnd)
        self.user32.SetForegroundWindow(hwnd)

    def destroy(self, hwnd):
        destroyed = False
        try:
            if hwnd in self._hwnds:
                destroyed = bool(self.user32.DestroyWindow(hwnd))
        finally:
            self._forget(hwnd)
        if destroyed:
            try:
                self.user32.RedrawWindow(
                    None, None, None, self.REDRAW_FLAGS)
            except Exception:
                LOGGER.exception("销毁启动窗后刷新桌面失败")

    def _forget(self, hwnd):
        self._hwnds.discard(hwnd)
        self._scales.pop(hwnd, None)
        self._callbacks.pop(hwnd, None)
        _WINDOW_BACKENDS.pop(hwnd, None)
        for font in self._fonts.values():
            try:
                self.gdi32.DeleteObject(font)
            except Exception:
                pass
        self._fonts.clear()

    def pump(self, on_message):
        message = MSG()
        while self.user32.PeekMessageW(
                ctypes.byref(message), None, 0, 0, self.PM_REMOVE):
            if message.message == 0x0012:  # WM_QUIT
                return False
            self.user32.TranslateMessage(ctypes.byref(message))
            self.user32.DispatchMessageW(ctypes.byref(message))
        return True

    def client_size(self, hwnd):
        rect = RECT()
        if not hwnd or not self.user32.GetClientRect(hwnd,
                                                     ctypes.byref(rect)):
            return (CONTENT_WIDTH, STARTUP_HEIGHT)
        scale = self._scale_for(hwnd)
        return (max(1, int(round((rect.right - rect.left) / scale))),
                max(1, int(round((rect.bottom - rect.top) / scale))))

    def invalidate(self, hwnd):
        if hwnd:
            self.user32.InvalidateRect(hwnd, None, False)

    def resize(self, hwnd, width, height):
        if not hwnd:
            return False
        scale = self._scale_for(hwnd)
        outer_width, outer_height = self._outer_size(width, height, scale)
        rect = RECT()
        if not self.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False
        self.user32.SetWindowPos(
            hwnd, None, rect.left, rect.top, outer_width, outer_height,
            self.SWP_NOZORDER | self.SWP_NOACTIVATE)
        self._apply_region(hwnd)
        self.invalidate(hwnd)
        return True

    def minimize(self, hwnd):
        if hwnd:
            self.user32.ShowWindow(hwnd, self.SW_MINIMIZE)

    def toggle_maximize(self, hwnd):
        if not hwnd:
            return False
        if self.user32.IsZoomed(hwnd):
            self.user32.ShowWindow(hwnd, self.SW_RESTORE)
            return False
        self.user32.ShowWindow(hwnd, self.SW_MAXIMIZE)
        return True

    def is_maximized(self, hwnd):
        return bool(hwnd and self.user32.IsZoomed(hwnd))

    def set_timer(self, hwnd, interval_ms):
        if hwnd:
            self.user32.SetTimer(hwnd, 1, int(interval_ms), None)

    def stop_timer(self, hwnd):
        if hwnd:
            self.user32.KillTimer(hwnd, 1)

    def set_cursor(self, cursor):
        resource = 32649 if cursor == "hand" else 32512
        handle = self.user32.LoadCursorW(None, ctypes.c_void_p(resource))
        self.user32.SetCursor(handle)

    def _wndproc(self, hwnd, message, wparam, lparam):
        hwnd = int(hwnd or 0)
        on_message = self._callbacks.get(hwnd)
        if message == self.WM_NCHITTEST:
            x = ctypes.c_short(lparam & 0xFFFF).value
            y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            point = POINT(x, y)
            self.user32.ScreenToClient(hwnd, ctypes.byref(point))
            client = RECT()
            self.user32.GetClientRect(hwnd, ctypes.byref(client))
            if not (0 <= point.x < client.right - client.left
                    and 0 <= point.y < client.bottom - client.top):
                return self.user32.DefWindowProcW(
                    hwnd, message, wparam, lparam)
            scale = self._scale_for(hwnd)
            result = on_message("nchittest", point.x / scale,
                                point.y / scale) if on_message else None
            return self.HTCAPTION if result == "caption" else self.HTCLIENT
        if message == self.WM_NCLBUTTONDBLCLK:
            if (wparam & 0xFFFF) == self.HTCAPTION:
                if on_message:
                    on_message("caption_doubleclick")
                return 0
            return self.user32.DefWindowProcW(
                hwnd, message, wparam, lparam)
        if message == self.WM_GETMINMAXINFO:
            scale = self._scale_for(hwnd)
            minimum_height = STARTUP_HEIGHT
            if on_message:
                try:
                    requested = on_message("minheight")
                    if isinstance(requested, (int, float)):
                        minimum_height = max(
                            STARTUP_HEIGHT, int(requested))
                except Exception:
                    LOGGER.exception("读取启动窗最小高度失败")
            outer_width, outer_height = self._outer_size(
                CONTENT_WIDTH, minimum_height, scale)
            info = ctypes.cast(
                lparam, ctypes.POINTER(MINMAXINFO)).contents
            info.ptMinTrackSize.x = outer_width
            info.ptMinTrackSize.y = outer_height
            monitor = self.user32.MonitorFromWindow(
                hwnd, self.MONITOR_DEFAULTTONEAREST)
            monitor_info = MONITORINFO()
            monitor_info.cbSize = ctypes.sizeof(MONITORINFO)
            if monitor and self.user32.GetMonitorInfoW(
                    monitor, ctypes.byref(monitor_info)):
                work = monitor_info.rcWork
                screen = monitor_info.rcMonitor
                info.ptMaxPosition.x = work.left - screen.left
                info.ptMaxPosition.y = work.top - screen.top
                info.ptMaxSize.x = work.right - work.left
                info.ptMaxSize.y = work.bottom - work.top
                info.ptMaxTrackSize.x = info.ptMaxSize.x
                info.ptMaxTrackSize.y = info.ptMaxSize.y
            return 0
        if message == self.WM_SETCURSOR:
            if (lparam & 0xFFFF) == self.HTCLIENT:
                return 1
            return self.user32.DefWindowProcW(
                hwnd, message, wparam, lparam)
        if message == self.WM_ERASEBKGND:
            return 1
        if message == self.WM_PAINT:
            if on_message:
                on_message("paint")
            return 0
        if message == self.WM_SIZE:
            if wparam != 1:  # SIZE_MINIMIZED
                self._apply_region(hwnd)
                if on_message:
                    on_message("resize")
            return 0
        if message == self.WM_DPICHANGED:
            try:
                suggested = ctypes.cast(
                    lparam, ctypes.POINTER(RECT)).contents
                self.user32.SetWindowPos(
                    hwnd, None, suggested.left, suggested.top,
                    suggested.right - suggested.left,
                    suggested.bottom - suggested.top,
                    self.SWP_NOZORDER | self.SWP_NOACTIVATE)
            except Exception:
                pass
            self._scales.pop(hwnd, None)
            for font in self._fonts.values():
                try:
                    self.gdi32.DeleteObject(font)
                except Exception:
                    pass
            self._fonts.clear()
            self._apply_region(hwnd)
            if on_message:
                on_message("resize")
            return 0
        if message == self.WM_CLOSE:
            if on_message:
                on_message("close")
            return 0
        if message == self.WM_DESTROY:
            if on_message:
                on_message("destroy")
            self._hwnds.discard(hwnd)
            _WINDOW_BACKENDS.pop(hwnd, None)
            self._forget(hwnd)
            return 0
        if message in (self.WM_MOUSEMOVE, self.WM_LBUTTONDOWN,
                       self.WM_LBUTTONUP, self.WM_LBUTTONDBLCLK):
            x = ctypes.c_short(lparam & 0xFFFF).value
            y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            scale = self._scale_for(hwnd)
            if message == self.WM_LBUTTONDOWN:
                self.user32.SetCapture(hwnd)
                event = "mousedown"
            elif message == self.WM_LBUTTONUP:
                self.user32.ReleaseCapture()
                event = "mouseup"
            elif message == self.WM_LBUTTONDBLCLK:
                event = "doubleclick"
            else:
                event = "mousemove"
                try:
                    track = TRACKMOUSEEVENT()
                    track.cbSize = ctypes.sizeof(TRACKMOUSEEVENT)
                    track.dwFlags = self.TME_LEAVE
                    track.hwndTrack = hwnd
                    track.dwHoverTime = 0
                    self.user32.TrackMouseEvent(ctypes.byref(track))
                except Exception:
                    pass
            if on_message:
                on_message(event, x / scale, y / scale)
            return 0
        if message == self.WM_MOUSELEAVE:
            if on_message:
                on_message("mouseleave")
            return 0
        if message == self.WM_TIMER:
            if on_message:
                on_message("timer")
            return 0
        return self.user32.DefWindowProcW(hwnd, message, wparam, lparam)

    def render(self, hwnd, view):
        paint = PAINTSTRUCT()
        hdc = self.user32.BeginPaint(hwnd, ctypes.byref(paint))
        if not hdc:
            return
        memory = None
        bitmap = None
        previous = None
        try:
            rect = RECT()
            self.user32.GetClientRect(hwnd, ctypes.byref(rect))
            width = max(1, rect.right - rect.left)
            height = max(1, rect.bottom - rect.top)
            memory = self.gdi32.CreateCompatibleDC(hdc)
            bitmap = self.gdi32.CreateCompatibleBitmap(hdc, width, height)
            previous = self.gdi32.SelectObject(memory, bitmap)
            self._paint(memory, view, width, height,
                        self._scale_for(hwnd))
            self.gdi32.BitBlt(hdc, 0, 0, width, height, memory, 0, 0,
                              self.SRCCOPY)
        finally:
            if memory and previous:
                self.gdi32.SelectObject(memory, previous)
            if bitmap:
                self.gdi32.DeleteObject(bitmap)
            if memory:
                self.gdi32.DeleteDC(memory)
            self.user32.EndPaint(hwnd, ctypes.byref(paint))

    def _font(self, scale, pixels, weight, face):
        key = (round(scale, 3), int(pixels), int(weight), face)
        cached = self._fonts.get(key)
        if cached:
            return cached
        logfont = LOGFONTW()
        logfont.lfHeight = -max(1, int(round(pixels * scale)))
        logfont.lfWeight = int(weight)
        logfont.lfCharSet = self.DEFAULT_CHARSET
        logfont.lfQuality = self.CLEARTYPE_QUALITY
        logfont.lfFaceName = face
        font = self.gdi32.CreateFontIndirectW(ctypes.byref(logfont))
        self._fonts[key] = font
        return font

    def _fill(self, hdc, x, y, width, height, color):
        brush = self.gdi32.CreateSolidBrush(color)
        old = None
        try:
            old = self.gdi32.SelectObject(hdc, brush)
            self.gdi32.Rectangle(hdc, int(x), int(y),
                                 int(x + width), int(y + height))
        finally:
            if old:
                self.gdi32.SelectObject(hdc, old)
            self.gdi32.DeleteObject(brush)

    def _line(self, hdc, x1, y1, x2, y2, color, width=1):
        pen = self.gdi32.CreatePen(self.PS_SOLID, max(1, int(width)), color)
        old = None
        try:
            old = self.gdi32.SelectObject(hdc, pen)
            self.gdi32.MoveToEx(hdc, int(x1), int(y1), None)
            self.gdi32.LineTo(hdc, int(x2), int(y2))
        finally:
            if old:
                self.gdi32.SelectObject(hdc, old)
            self.gdi32.DeleteObject(pen)

    def _round_rect(self, hdc, rect, radius, fill=None, border=None,
                    border_width=1):
        brush = None
        pen = None
        selected_brush = None
        selected_pen = None
        old_brush = None
        old_pen = None
        try:
            if fill is not None:
                brush = self.gdi32.CreateSolidBrush(fill)
                selected_brush = brush
            else:
                selected_brush = self.gdi32.GetStockObject(self.NULL_BRUSH)
            if border is not None:
                pen = self.gdi32.CreatePen(
                    self.PS_SOLID, max(1, int(border_width)), border)
                selected_pen = pen
            else:
                selected_pen = self.gdi32.GetStockObject(self.NULL_PEN)
            old_pen = self.gdi32.SelectObject(hdc, selected_pen)
            old_brush = self.gdi32.SelectObject(hdc, selected_brush)
            diameter = max(2, int(round(radius * 2)))
            self.gdi32.RoundRect(
                hdc, int(rect.x), int(rect.y),
                int(rect.right), int(rect.bottom),
                diameter, diameter)
        finally:
            if old_brush:
                self.gdi32.SelectObject(hdc, old_brush)
            if old_pen:
                self.gdi32.SelectObject(hdc, old_pen)
            if brush is not None:
                self.gdi32.DeleteObject(brush)
            if pen is not None:
                self.gdi32.DeleteObject(pen)

    def _ellipse(self, hdc, x, y, width, height, fill):
        brush = self.gdi32.CreateSolidBrush(fill)
        pen = None
        old_brush = None
        old_pen = None
        try:
            pen = self.gdi32.CreatePen(self.PS_SOLID, 1, fill)
            old_brush = self.gdi32.SelectObject(hdc, brush)
            old_pen = self.gdi32.SelectObject(hdc, pen)
            self.gdi32.Ellipse(hdc, int(x), int(y),
                               int(x + width), int(y + height))
        finally:
            if old_pen:
                self.gdi32.SelectObject(hdc, old_pen)
            if old_brush:
                self.gdi32.SelectObject(hdc, old_brush)
            if pen is not None:
                self.gdi32.DeleteObject(pen)
            self.gdi32.DeleteObject(brush)

    def _text(self, hdc, text, rect, scale, pixels, weight, face, color,
              align=None, single_line=True, word_break=False):
        if not text:
            return
        font = self._font(scale, pixels, weight, face)
        old_font = self.gdi32.SelectObject(hdc, font)
        try:
            self.gdi32.SetBkMode(hdc, self.TRANSPARENT)
            self.gdi32.SetTextColor(hdc, color)
            box = RECT(int(rect.x), int(rect.y), int(rect.right),
                       int(rect.bottom))
            flags = self.DT_NOPREFIX
            if align == "center":
                flags |= self.DT_CENTER
            elif align == "right":
                flags |= self.DT_RIGHT
            else:
                flags |= self.DT_LEFT
            if single_line:
                flags |= self.DT_SINGLELINE | self.DT_VCENTER
            if word_break:
                flags |= self.DT_WORDBREAK
            self.user32.DrawTextW(hdc, text, -1, ctypes.byref(box), flags)
        finally:
            if old_font:
                self.gdi32.SelectObject(hdc, old_font)

    def _text_width(self, hdc, text, scale, pixels, weight, face):
        font = self._font(scale, pixels, weight, face)
        old_font = self.gdi32.SelectObject(hdc, font)
        size = SIZE()
        try:
            self.gdi32.GetTextExtentPoint32W(
                hdc, text, len(text), ctypes.byref(size))
            return size.cx
        finally:
            if old_font:
                self.gdi32.SelectObject(hdc, old_font)

    def _paint(self, hdc, view, width, height, scale):
        self._fill(hdc, 0, 0, width, height, self.COLOR_BG)
        self._draw_backdrop(hdc, width, height, scale)
        self._draw_titlebar(hdc, view, scale)
        if view.state == "error":
            self._draw_error(hdc, view, width, scale)
        else:
            self._draw_starting(hdc, view, width, scale)
        self._draw_footer(hdc, view, width, height, scale)

    def _draw_backdrop(self, hdc, width, height, scale):
        """窗口本身就是玻璃卡片，内部只保留近白面板与很轻的顶部光泽。

        预览里的网格和彩色光斑属于卡片外的页面背景，不能穿过正文；
        原生窗口边框和 DWM/CS_DROPSHADOW 柔影由系统提供。
        """
        top = int(round(TITLEBAR_HEIGHT * scale))
        band = max(1, int(round(16 * scale)))
        for color in ("#fefefe", "#fdfefe", "#fcfdfe", "#fbfdfe"):
            if top >= int(round(height)):
                break
            self._fill(hdc, 0, top, width, band, _rgb(color))
            top += band

    def _draw_titlebar(self, hdc, view, scale):
        def s(value):
            return value * scale

        bar = view.layout.titlebar
        self._fill(hdc, 0, 0, s(bar.width), s(bar.height),
                   _rgb("#fbfcfd"))
        self._line(hdc, 0, 0, s(bar.width), 0, _rgb("#ffffff"), 1)
        self._line(hdc, 0, s(bar.height) - 1,
                   s(bar.width), s(bar.height) - 1, self.COLOR_LINE, 1)
        self._draw_brand(hdc, s(16), s(12), s(18), scale)
        self._text(
            hdc, APP_TITLE,
            Rect(s(42), 0, s(180), s(TITLEBAR_HEIGHT)),
            scale, 12, self.FW_NORMAL, "Microsoft YaHei",
            _rgb("#343a43"), align="left")
        for control in view.controls:
            rect = control.rect
            if control.hovered:
                fill = (self.COLOR_CLOSE_HOVER
                        if control.command == "close" else _rgb("#edf1f5"))
                self._round_rect(
                    hdc, Rect(int(s(rect.x)), int(s(rect.y)),
                              int(s(rect.width)), int(s(rect.height))),
                    6, fill=fill)
            color = (_rgb("#ffffff")
                     if control.command == "close" and control.hovered
                     else _rgb("#4b5563"))
            self._draw_control_icon(hdc, control.icon, rect, scale, color)

    def _draw_control_icon(self, hdc, kind, rect, scale, color):
        size = CONTROL_ICON_SIZE * scale
        center_x = (rect.x + rect.width / 2.0) * scale
        center_y = (rect.y + rect.height / 2.0) * scale
        left = center_x - size / 2.0
        top = center_y - size / 2.0
        segments = control_icon_segments(kind, left, top, size)
        brush = LOGBRUSH()
        brush.lbStyle = self.BS_SOLID
        brush.lbColor = color
        brush.lbHatch = 0
        pen = self.gdi32.ExtCreatePen(
            self.PS_GEOMETRIC | self.PS_SOLID | self.PS_ENDCAP_ROUND
            | self.PS_JOIN_ROUND,
            max(1, int(round(CONTROL_ICON_STROKE * scale))),
            ctypes.byref(brush), 0, None)
        old = None
        try:
            old = self.gdi32.SelectObject(hdc, pen)
            for polyline in segments:
                if not polyline:
                    continue
                start = polyline[0]
                self.gdi32.MoveToEx(hdc, int(round(start[0])),
                                    int(round(start[1])), None)
                for point in polyline[1:]:
                    self.gdi32.LineTo(hdc, int(round(point[0])),
                                      int(round(point[1])))
        finally:
            if old:
                self.gdi32.SelectObject(hdc, old)
            self.gdi32.DeleteObject(pen)

    def _draw_brand(self, hdc, x, y, size, scale):
        factor = size / 64.0
        if size >= 32:
            self._round_rect(
                hdc, Rect(int(x + 2), int(y + 4), int(size), int(size)),
                14 * factor, fill=_rgb("#e4ebef"))
            self._round_rect(
                hdc, Rect(int(x + 1), int(y + 2), int(size), int(size)),
                14 * factor, fill=_rgb("#eef3f5"))
        self._round_rect(
            hdc, Rect(int(x), int(y), int(size), int(size)),
            14 * factor, fill=self.COLOR_ACCENT)
        badge_region = self.gdi32.CreateRoundRectRgn(
            int(x), int(y), int(x + size) + 1, int(y + size) + 1,
            max(2, int(round(28 * factor))),
            max(2, int(round(28 * factor))))
        if badge_region:
            saved = 0
            try:
                saved = self.gdi32.SaveDC(hdc)
                self.gdi32.SelectClipRgn(hdc, badge_region)
                self._ellipse(hdc, x - size * 0.10, y - size * 0.28,
                              size * 1.20, size * 0.78, _rgb("#3b82f6"))
            finally:
                self.gdi32.SelectClipRgn(hdc, None)
                if saved:
                    self.gdi32.RestoreDC(hdc, saved)
                self.gdi32.DeleteObject(badge_region)
        points = ((25, 11), (41, 21), (25, 31))
        array = (POINT * len(points))()
        for index, (px, py) in enumerate(points):
            array[index] = POINT(int(x + px * factor),
                                 int(y + py * factor))
        brush = self.gdi32.CreateSolidBrush(_rgb("#ffffff"))
        pen = None
        old_brush = None
        old_pen = None
        try:
            old_brush = self.gdi32.SelectObject(hdc, brush)
            pen = self.gdi32.CreatePen(self.PS_SOLID, 1, _rgb("#ffffff"))
            old_pen = self.gdi32.SelectObject(hdc, pen)
            self.gdi32.Polygon(hdc, array, len(points))
        finally:
            if old_pen:
                self.gdi32.SelectObject(hdc, old_pen)
            if old_brush:
                self.gdi32.SelectObject(hdc, old_brush)
            if pen is not None:
                self.gdi32.DeleteObject(pen)
            self.gdi32.DeleteObject(brush)
        for left, top, bar_width, bar_height in (
                (18, 38, 28, 5), (18, 49, 17, 5)):
            self._round_rect(
                hdc, Rect(int(x + left * factor),
                          int(y + top * factor),
                          int(bar_width * factor),
                          int(bar_height * factor)),
                2.5 * factor, fill=_rgb("#ffffff"))

    def _content_left(self, width):
        return (width / 2.0) - (CONTENT_WIDTH / 2.0)

    def _draw_starting(self, hdc, view, width, scale):
        def s(value):
            return value * scale

        dip_width = width / scale
        left = self._content_left(dip_width)
        center = dip_width / 2.0
        self._draw_brand(hdc, s(center - 32), s(TITLEBAR_HEIGHT + 24),
                         s(64), scale)
        self._text(
            hdc, view.title,
            Rect(s(left + 36), s(TITLEBAR_HEIGHT + 102),
                 s(CONTENT_WIDTH - 72), s(30)),
            scale, 20, self.FW_SEMIBOLD, "Microsoft YaHei",
            self.COLOR_TITLE_TEXT, align="center")

        stage_y = TITLEBAR_HEIGHT + 102 + 40
        stage_width = self._text_width(
            hdc, view.stage_text, scale, 14, self.FW_SEMIBOLD,
            "Microsoft YaHei")
        group_width = stage_width + s(16 + 8)
        stage_x = s(center) - group_width / 2.0
        dot_center = stage_x + s(8)
        self._ellipse(hdc, dot_center - s(8), s(stage_y) + s(3),
                      s(16), s(16), self.COLOR_ACCENT_WEAK)
        self._ellipse(hdc, dot_center - s(4), s(stage_y) + s(7),
                      s(8), s(8), self.COLOR_ACCENT)
        self._text(
            hdc, view.stage_text,
            Rect(int(stage_x + s(16 + 8)), s(stage_y),
                 int(stage_width + s(4)), s(22)),
            scale, 14, self.FW_SEMIBOLD, "Microsoft YaHei",
            self.COLOR_ACCENT_INK, align="left")

        bar_y = stage_y + 22 + 22
        bar = Rect(int(s(left + 36)), int(s(bar_y)),
                   int(s(CONTENT_WIDTH - 72)), int(s(8)))
        self._round_rect(hdc, bar, s(4), fill=self.COLOR_TRACK,
                         border=_rgb("#d5dee3"))
        segment_width = bar.width * 0.30
        phase = (time.monotonic() * 1000.0 % 1500.0) / 1500.0
        segment_x = bar.x - segment_width + phase * (
            bar.width + segment_width)
        region = self.gdi32.CreateRoundRectRgn(
            bar.x, bar.y, bar.right + 1, bar.y + bar.height + 1,
            max(2, bar.height), max(2, bar.height))
        saved = 0
        try:
            saved = self.gdi32.SaveDC(hdc)
            if region:
                self.gdi32.SelectClipRgn(hdc, region)
            self._round_rect(
                hdc, Rect(int(segment_x), bar.y + 1,
                          int(segment_width), max(2, bar.height - 2)),
                max(1, bar.height // 2), fill=self.COLOR_ACCENT)
        finally:
            if region:
                self.gdi32.SelectClipRgn(hdc, None)
            if saved:
                self.gdi32.RestoreDC(hdc, saved)
            if region:
                self.gdi32.DeleteObject(region)

        self._text(
            hdc, view.elapsed_text,
            Rect(int(s(left + 36)), bar.bottom + int(s(6)),
                 int(s(CONTENT_WIDTH - 72)), int(s(15))),
            scale, 11, self.FW_NORMAL, "Segoe UI",
            self.COLOR_TEXT_SOFT, align="right")
        self._text(
            hdc, view.explanation,
            Rect(int(s(left + 36)), bar.bottom + int(s(6 + 15 + 14)),
                 int(s(CONTENT_WIDTH - 72)), int(s(44))),
            scale, 12, self.FW_NORMAL, "Microsoft YaHei",
            self.COLOR_TEXT, align="center", single_line=False,
            word_break=True)

    def _draw_error(self, hdc, view, width, scale):
        def s(value):
            return value * scale

        dip_width = width / scale
        left = self._content_left(dip_width)
        center = dip_width / 2.0
        self._draw_brand(hdc, s(center - 32), s(TITLEBAR_HEIGHT + 20),
                         s(64), scale)
        self._text(
            hdc, "启动失败",
            Rect(s(left + 36), s(TITLEBAR_HEIGHT + 96),
                 s(CONTENT_WIDTH - 72), s(32)),
            scale, 20, self.FW_SEMIBOLD, "Microsoft YaHei",
            self.COLOR_TITLE_TEXT, align="center")
        panel = Rect(int(s(left + 36)), int(s(TITLEBAR_HEIGHT + 142)),
                     int(s(CONTENT_WIDTH - 72)), int(s(104)))
        self._round_rect(hdc, panel, s(10), fill=self.COLOR_DANGER_BG,
                         border=self.COLOR_DANGER_LINE)
        self._text(
            hdc, view.error_message,
            Rect(panel.x + int(s(16)), panel.y + int(s(14)),
                 panel.width - int(s(32)), panel.height - int(s(28))),
            scale, 12, self.FW_NORMAL, "Microsoft YaHei",
            self.COLOR_DANGER_INK, align="center", single_line=False,
            word_break=True)
        self._text(
            hdc, "可以查看日志了解详情，然后重试或退出。",
            Rect(int(s(left + 36)), panel.bottom + int(s(14)),
                 int(s(CONTENT_WIDTH - 72)), int(s(20))),
            scale, 11, self.FW_NORMAL, "Microsoft YaHei",
            self.COLOR_TEXT, align="center")

    def _draw_footer(self, hdc, view, width, height, scale):
        def s(value):
            return value * scale

        footer = view.layout.footer
        self._fill(hdc, 0, s(footer.y), width, s(footer.height),
                   _rgb("#fbfcfd"))
        self._line(hdc, 0, s(footer.y), width, s(footer.y),
                   self.COLOR_LINE, 1)
        left = self._content_left(width / scale)
        icon_x = s(left + 24)
        icon_y = s(footer.y + 24)
        self._round_rect(
            hdc, Rect(int(icon_x + s(2)), int(icon_y + s(6)),
                      int(s(8)), int(s(7))),
            s(1.6), fill=None, border=self.COLOR_ACCENT_INK,
            border_width=max(1, int(round(1.4 * scale))))
        self._line(hdc, icon_x + s(4), icon_y + s(6),
                   icon_x + s(4), icon_y + s(4),
                   self.COLOR_ACCENT_INK, max(1, int(round(1.4 * scale))))
        self._line(hdc, icon_x + s(4), icon_y + s(4),
                   icon_x + s(6), icon_y + s(2),
                   self.COLOR_ACCENT_INK, max(1, int(round(1.4 * scale))))
        self._line(hdc, icon_x + s(6), icon_y + s(2),
                   icon_x + s(8), icon_y + s(4),
                   self.COLOR_ACCENT_INK, max(1, int(round(1.4 * scale))))
        self._line(hdc, icon_x + s(8), icon_y + s(4),
                   icon_x + s(8), icon_y + s(6),
                   self.COLOR_ACCENT_INK, max(1, int(round(1.4 * scale))))
        self._text(
            hdc, view.footer_note,
            Rect(int(icon_x + s(18)), int(icon_y - s(2)),
                 int(s(240)), int(s(20))),
            scale, 12, self.FW_NORMAL, "Microsoft YaHei",
            self.COLOR_TEXT, align="left")
        for button in view.buttons:
            self._draw_button(hdc, button, scale)

    def _draw_button(self, hdc, button, scale):
        rect = button.rect
        if button.primary:
            fill = self.COLOR_ACCENT_DEEP if button.hovered else self.COLOR_ACCENT
            border = self.COLOR_ACCENT_DEEP
            text_color = _rgb("#ffffff")
        else:
            fill = self.COLOR_ACCENT_WEAK if button.hovered else _rgb("#ffffff")
            border = self.COLOR_ACCENT if button.hovered else self.COLOR_BORDER
            text_color = (self.COLOR_ACCENT_INK if button.hovered
                          else self.COLOR_TITLE_TEXT)
        self._round_rect(
            hdc, Rect(int(rect.x * scale), int(rect.y * scale),
                      int(rect.width * scale), int(rect.height * scale)),
            10 * scale, fill=fill, border=border,
            border_width=max(1, int(round(scale))))
        self._text(
            hdc, button.label,
            Rect(int(rect.x * scale), int(rect.y * scale),
                 int(rect.width * scale), int(rect.height * scale)),
            scale, 12, self.FW_NORMAL, "Microsoft YaHei",
            text_color, align="center")


class StartupWindow:
    """原生启动窗。构造后由创建线程调用 ``show`` 与 ``pump``。"""

    def __init__(self, on_close=None, on_open_logs=None, on_retry=None, *,
                 api=None, enabled=True, headless=False):
        self._on_close = on_close
        self._on_open_logs = on_open_logs
        self._on_retry = on_retry
        self._enabled = bool(enabled) and not bool(headless)
        self._api = api
        self._ui_thread = threading.get_ident()
        self._lock = threading.RLock()
        self._pending = deque()
        self._hwnd = None
        self._closed = False
        self._state = "idle"
        self._stage = DEFAULT_STAGE
        self._elapsed = 0
        self._error = ""
        self._hover = None
        self._pressed = None
        self._close_notified = False
        self._timer_running = False
        self._resize_guard = False

    @classmethod
    def headless(cls, on_close=None, on_open_logs=None, on_retry=None, *,
                 api=None):
        """构造不加载 Win32 的 headless 启动窗，供 CLI/无 GUI 场景使用。"""
        return cls(on_close=on_close, on_open_logs=on_open_logs,
                   on_retry=on_retry, api=api, enabled=False, headless=True)

    # ---- read-only state -------------------------------------------------
    @property
    def enabled(self):
        return self._enabled

    @property
    def is_headless(self):
        return (not self._enabled or sys.platform != "win32"
                or isinstance(self._api, _HeadlessBackend))
    @property
    def state(self):
        with self._lock:
            return "closed" if self._closed else self._state

    @property
    def is_open(self):
        with self._lock:
            return self._hwnd is not None and not self._closed

    @property
    def is_closed(self):
        with self._lock:
            return self._closed

    @property
    def view(self):
        with self._lock:
            width, height = self._window_size()
            state = "closed" if self._closed else self._state
            layout = build_layout(width, height, state,
                                  self._maximized())
            hover = self._hover
            controls = tuple(
                Control(item.command, item.icon, item.rect,
                        item.command == hover)
                for item in layout.controls)
            buttons = tuple(
                Button(item.command, item.label, item.rect, item.primary,
                       item.command == hover)
                for item in layout.buttons)
            if state == "error":
                title = "启动失败"
                show_progress = False
            else:
                title = "正在启动视频信息提取台"
                show_progress = True
            return StartupView(
                state=state,
                title=title,
                stage_text=self._stage,
                elapsed_text="已等待 %d 秒" % max(0, int(self._elapsed)),
                error_message=self._error,
                explanation=EXPLANATION,
                footer_note=FOOTER_NOTE,
                width=layout.width,
                height=layout.height,
                accent=ACCENT,
                font_family=FONT_FAMILIES[0],
                cjk_font_family=FONT_FAMILIES[1],
                show_progress=show_progress,
                progress_indeterminate=show_progress,
                progress_value=None,
                maximized=self._maximized(),
                controls=controls,
                buttons=buttons,
                layout=layout,
            )

    def _window_size(self):
        if self._hwnd is not None:
            try:
                width, height = self._api.client_size(self._hwnd)
                base = ERROR_HEIGHT if self._state == "error" else STARTUP_HEIGHT
                return max(CONTENT_WIDTH, int(width)), max(base, int(height))
            except Exception:
                LOGGER.exception("读取启动窗尺寸失败")
        base = ERROR_HEIGHT if self._state == "error" else STARTUP_HEIGHT
        return CONTENT_WIDTH, base

    def _maximized(self):
        if self._hwnd is None:
            return False
        try:
            return bool(self._api.is_maximized(self._hwnd))
        except Exception:
            return False

    # ---- public UI thread API -------------------------------------------
    def _ensure_api(self):
        if self._api is not None:
            return self._api
        if not self._enabled or sys.platform != "win32":
            backend = _HeadlessBackend()
        else:
            backend = _Win32Backend()
        with self._lock:
            if self._api is None:
                self._api = backend
            return self._api

    def show(self):
        self._require_ui_thread("show")
        self._drain()
        with self._lock:
            if self._closed:
                return
            already_open = self._hwnd is not None
        if already_open:
            self._api.show(self._hwnd)
            return
        self._ensure_api()
        with self._lock:
            if self._closed:
                return
            if self._hwnd is not None:
                self._api.show(self._hwnd)
                return
            width, height = self._window_size()
            hwnd = self._api.create_window(
                APP_TITLE, width, height, self._on_message)
            if not hwnd:
                raise RuntimeError("创建原生启动窗失败")
            self._hwnd = int(hwnd)
            self._state = ("error" if self._state == "error"
                           else "starting")
            self._api.show(self._hwnd)
            self._update_timer()
            self._api.invalidate(self._hwnd)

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

    def pump(self):
        self._require_ui_thread("pump")
        self._drain()
        with self._lock:
            if self._closed or self._hwnd is None:
                return False
            hwnd = self._hwnd
        try:
            alive = self._api.pump(self._on_message)
        except Exception:
            LOGGER.exception("启动窗消息泵失败")
            alive = False
        self._drain()
        if not alive:
            self._mark_lost()
        with self._lock:
            return not self._closed and self._hwnd is not None

    # ---- updates and lifecycle ------------------------------------------
    def _require_ui_thread(self, name):
        if threading.get_ident() != self._ui_thread:
            raise RuntimeError(
                "%s() 必须在创建 StartupWindow 的线程调用" % (name,))

    def _post(self, kind, *args):
        with self._lock:
            if self._closed:
                return
            if threading.get_ident() == self._ui_thread:
                handler = getattr(self, "_apply_" + kind)
                handler(*args)
            else:
                self._pending.append((kind,) + args)

    def _drain(self):
        while True:
            with self._lock:
                if not self._pending:
                    return
                kind, *args = self._pending.popleft()
            handler = getattr(self, "_apply_" + kind)
            handler(*args)

    def _apply_stage(self, text):
        with self._lock:
            if self._closed or text == self._stage:
                return
            self._stage = text
            hwnd = self._hwnd
        if hwnd is not None:
            self._api.invalidate(hwnd)

    def _apply_elapsed(self, seconds):
        with self._lock:
            if self._closed or seconds == self._elapsed:
                return
            self._elapsed = int(seconds)
            hwnd = self._hwnd
        if hwnd is not None:
            self._api.invalidate(hwnd)

    def _apply_error(self, message):
        with self._lock:
            if self._closed:
                return
            already = self._state == "error"
            self._state = "error"
            self._error = message
            self._hover = None
            self._pressed = None
            hwnd = self._hwnd
        if hwnd is not None:
            self._api.stop_timer(hwnd)
            self._timer_running = False
            if not already and not self._maximized():
                self._api.resize(hwnd, CONTENT_WIDTH, ERROR_HEIGHT)
            self._api.invalidate(hwnd)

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
            self._hover = None
            self._pressed = None
            hwnd = self._hwnd
        if hwnd is not None:
            if not self._maximized():
                self._api.resize(hwnd, CONTENT_WIDTH, STARTUP_HEIGHT)
            self._update_timer()
            self._api.invalidate(hwnd)

    def _finish_close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._state = "closed"
            hwnd = self._hwnd
            self._hwnd = None
            self._pending.clear()
            self._hover = None
            self._pressed = None
        if hwnd is not None:
            try:
                self._api.stop_timer(hwnd)
            except Exception:
                pass
            self._timer_running = False
            try:
                self._api.destroy(hwnd)
            except Exception:
                LOGGER.exception("销毁启动窗失败")

    def _mark_lost(self, window_destroyed=False):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._state = "closed"
            hwnd = self._hwnd
            self._hwnd = None
            self._pending.clear()
            self._hover = None
            self._pressed = None
            self._timer_running = False
        if hwnd is not None:
            try:
                self._api.stop_timer(hwnd)
            except Exception:
                LOGGER.exception("停止启动窗定时器失败")
            if not window_destroyed:
                try:
                    self._api.destroy(hwnd)
                except Exception:
                    LOGGER.exception("丢失启动窗后清理失败")

    def _update_timer(self):
        with self._lock:
            hwnd = self._hwnd
            starting = self._state != "error" and not self._closed
        if hwnd is None or not starting:
            return
        try:
            self._api.set_timer(hwnd, 40)
            self._timer_running = True
        except Exception:
            LOGGER.exception("启动进度动画定时器失败")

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

    # ---- message dispatch ------------------------------------------------
    def _on_message(self, event, *args):
        try:
            if event == "paint":
                with self._lock:
                    hwnd = self._hwnd
                    view = self.view
                if hwnd is not None:
                    self._api.render(hwnd, view)
                return None
            if event == "timer":
                with self._lock:
                    hwnd = self._hwnd
                    active = (not self._closed and self._state != "error")
                if hwnd is not None and active:
                    self._api.invalidate(hwnd)
                return None
            if event == "close":
                self._request_user_close()
                return None
            if event == "destroy":
                self._mark_lost(window_destroyed=True)
                return None
            if event == "quit":
                self._mark_lost()
                return None
            if event == "minheight":
                with self._lock:
                    state = self._state
                    closed = self._closed
                return (ERROR_HEIGHT
                        if state == "error" and not closed
                        else STARTUP_HEIGHT)
            if event == "caption_doubleclick":
                self._toggle_maximize()
                return None
            if event == "nchittest":
                x, y = args
                return ("caption" if self._is_caption_drag(x, y)
                        else "client")
            if event in ("command", "click"):
                if args and isinstance(args[0], str):
                    self._execute(args[0])
                return None
            if event == "mousedown":
                self._on_mouse_down(*args)
                return None
            if event == "mouseup":
                self._on_mouse_up(*args)
                return None
            if event == "mousemove":
                self._on_mouse_move(*args)
                return None
            if event == "mouseleave":
                self._on_mouse_leave()
                return None
            if event == "doubleclick":
                self._on_double_click(*args)
                return None
            if event == "resize":
                self._on_resize()
                return None
            return None
        except Exception:
            LOGGER.exception("处理启动窗消息失败：%s", event)
            return None

    def _on_resize(self):
        with self._lock:
            if self._closed or self._hwnd is None:
                return
            hwnd = self._hwnd
            state = self._state
            guard = self._resize_guard
        raw_height = ERROR_HEIGHT
        try:
            raw_height = int(self._api.client_size(hwnd)[1])
        except Exception:
            pass
        if (state == "error" and not guard and not self._maximized()
                and raw_height < ERROR_HEIGHT):
            self._resize_guard = True
            try:
                self._api.resize(hwnd, CONTENT_WIDTH, ERROR_HEIGHT)
            finally:
                self._resize_guard = False
        if hwnd is not None:
            self._api.invalidate(hwnd)

    def _is_caption_drag(self, x, y):
        with self._lock:
            if self._closed:
                return False
            layout = self.view.layout
            hit = layout.hit(int(x), int(y))
            return hit is None and 0 <= y < TITLEBAR_HEIGHT

    def _on_mouse_down(self, x, y):
        with self._lock:
            if self._closed:
                return
            hit = self.view.layout.hit(int(x), int(y))
            self._pressed = hit
            changed = hit != self._hover
            self._hover = hit
            hwnd = self._hwnd
        if hwnd is not None:
            self._api.set_cursor("hand" if hit else "arrow")
            if changed:
                self._api.invalidate(hwnd)

    def _on_mouse_up(self, x, y):
        with self._lock:
            if self._closed:
                return
            hit = self.view.layout.hit(int(x), int(y))
            pressed = self._pressed
            self._pressed = None
            self._hover = hit
            hwnd = self._hwnd
        if hwnd is not None:
            self._api.set_cursor("hand" if hit else "arrow")
            self._api.invalidate(hwnd)
        if hit is not None and hit == pressed:
            self._execute(hit)

    def _on_mouse_move(self, x, y):
        with self._lock:
            if self._closed:
                return
            hit = self.view.layout.hit(int(x), int(y))
            changed = hit != self._hover
            self._hover = hit
            hwnd = self._hwnd
        if hwnd is not None:
            self._api.set_cursor("hand" if hit else "arrow")
            if changed:
                self._api.invalidate(hwnd)

    def _on_mouse_leave(self):
        with self._lock:
            if self._closed or self._hover is None:
                return
            self._hover = None
            hwnd = self._hwnd
        if hwnd is not None:
            self._api.set_cursor("arrow")
            self._api.invalidate(hwnd)

    def _on_double_click(self, x, y):
        with self._lock:
            if self._closed:
                return
            hit = self.view.layout.hit(int(x), int(y))
            caption = hit is None and 0 <= y < TITLEBAR_HEIGHT
        if caption:
            self._toggle_maximize()

    def _toggle_maximize(self):
        with self._lock:
            if self._closed or self._hwnd is None:
                return
            hwnd = self._hwnd
        try:
            self._api.toggle_maximize(hwnd)
            self._api.invalidate(hwnd)
        except Exception:
            LOGGER.exception("切换启动窗最大化失败")

    def _execute(self, command):
        with self._lock:
            if self._closed:
                return
            state = self._state
            hwnd = self._hwnd
        if command == "minimize":
            if hwnd is not None:
                self._api.minimize(hwnd)
        elif command == "maximize":
            self._toggle_maximize()
        elif command == "close" or command == "exit":
            self._request_user_close()
        elif command == "open_logs":
            self._invoke(self._on_open_logs, "on_open_logs")
        elif command == "retry":
            if state != "error":
                return
            self._apply_retry()
            self._invoke(self._on_retry, "on_retry")

    def _request_user_close(self):
        with self._lock:
            if self._closed:
                return
        self._notify_close()
        self._finish_close()
