# -*- coding: utf-8 -*-
"""原生系统托盘：仅用 ctypes 调用 Win32 Shell_NotifyIconW，零新依赖。

设计边界：

- 所有 Win32 调用（建窗、Shell_NotifyIcon、菜单、消息泵、销毁）都必须在创建
  托盘窗口的同一个 UI 线程执行；跨线程调用抛 ``TrayThreadError``。
- 左键或双击通过短时间去重，避免 Windows 依次投递 ``WM_LBUTTONUP`` 与
  ``WM_LBUTTONDBLCLK`` 时重复打开界面。
- 退出菜单只调用一次 ``on_exit`` 请求收尾，绝不在这里终止进程或线程。
- 「设置向导」只调用 ``on_wizard``；向导必须在 UI 线程运行，由集成层负责。
- Explorer 重启后收到 ``TaskbarCreated`` 时重新注册图标，保留当前工具提示；
  重注册失败仍保留 NIM_DELETE 清理路径，避免幽灵图标。
- ``hide`` 完整执行 NIM_DELETE、DestroyWindow 和自有图标 DestroyIcon；
  DestroyWindow 失败时保留窗口句柄和 WndProc，供 UI 线程重试，不留下悬空回调。
- ``post_status`` / ``request_hide`` 可从任意线程投递，由 UI 线程的 ``pump``
  串行执行，便于主线程泵消息和 finally 清理。
- 退出菜单只发请求；``on_exit`` 返回 ``False`` 或抛异常时自动复位，用户取消
  确认后可以再次从菜单退出。
- 初始化/注册失败抛 ``TrayError``，由集成层决定回退到浏览器模式，服务本身
  不因托盘不可用而启动失败。
"""
import ctypes
import itertools
import logging
import os
import queue
import sys
import threading
import time

DEFAULT_STATUS = "视频信息提取台"
WM_APP = 0x8000
WM_TRAY = WM_APP + 1
WM_COMMAND = 0x0111
WM_CONTEXTMENU = 0x007B
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_NULL = 0x0000
WM_QUIT = 0x0012

TRAY_UID = 1
ID_OPEN = 1001
ID_OPEN_LOGS = 1002
ID_EXIT = 1003
ID_WIZARD = 1004
MENU_ITEMS = (
    (ID_OPEN, "打开界面"),
    (ID_OPEN_LOGS, "打开日志"),
    (ID_WIZARD, "设置向导"),
    (ID_EXIT, "退出视频信息提取台"),
)

# Windows 双击消息通常紧跟第一次单击的 WM_LBUTTONUP；用短时间去重，
# 保证“单击”和“双击”合计最多打开一次界面。
OPEN_DEDUPE_SECONDS = 0.6

NIM_ADD = 0
NIM_MODIFY = 1
NIM_DELETE = 2
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040
IDI_APPLICATION = 32512
MF_STRING = 0x00000000
TPM_RETURNCMD = 0x0100
TPM_RIGHTBUTTON = 0x0002
PM_REMOVE = 0x0001

_IS_WINDOWS = sys.platform == "win32"
_CLASS_SEQ = itertools.count(1)
LOGGER = logging.getLogger("aivideo.tray")

if hasattr(ctypes, "WINFUNCTYPE"):
    _WNDPROC_FACTORY = ctypes.WINFUNCTYPE
else:  # 仅用于非 Windows 环境下的导入/语法检查，实际调用会抛 TrayError。
    _WNDPROC_FACTORY = ctypes.CFUNCTYPE

HWND = ctypes.c_void_p
UINT = ctypes.c_uint
DWORD = ctypes.c_ulong
BOOL = ctypes.c_int
HICON = ctypes.c_void_p
HINSTANCE = ctypes.c_void_p
HMENU = ctypes.c_void_p
LPCWSTR = ctypes.c_wchar_p
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
LRESULT = ctypes.c_ssize_t


class TrayError(RuntimeError):
    """托盘不可用或 Win32 调用失败；集成层可捕获后回退到浏览器模式。"""


class TrayThreadError(TrayError):
    """Win32 托盘调用离开了创建窗口的 UI 线程。"""


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", HWND),
        ("message", UINT),
        ("wParam", WPARAM),
        ("lParam", LPARAM),
        ("time", DWORD),
        ("pt", POINT),
        ("lPrivate", DWORD),
    ]


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", DWORD),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", DWORD),
        ("hWnd", HWND),
        ("uID", UINT),
        ("uFlags", UINT),
        ("uCallbackMessage", UINT),
        ("hIcon", HICON),
        ("szTip", ctypes.c_wchar * 128),
        ("dwState", DWORD),
        ("dwStateMask", DWORD),
        ("szInfo", ctypes.c_wchar * 256),
        ("uVersion", UINT),
        ("szInfoTitle", ctypes.c_wchar * 64),
        ("dwInfoFlags", DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", HICON),
    ]


WNDPROC = _WNDPROC_FACTORY(LRESULT, HWND, UINT, WPARAM, LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", HINSTANCE),
        ("hIcon", HICON),
        ("hCursor", ctypes.c_void_p),
        ("hbrBackground", ctypes.c_void_p),
        ("lpszMenuName", LPCWSTR),
        ("lpszClassName", LPCWSTR),
    ]


def _monotonic():
    return time.monotonic()


def _handle(value):
    if value is None:
        return 0
    if isinstance(value, ctypes.c_void_p):
        value = value.value
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _normalize_status(text):
    if text is None:
        return DEFAULT_STATUS
    value = str(text).strip()
    return value[:127] if value else DEFAULT_STATUS


def _configure_win32(user32, shell32, kernel32):
    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = ctypes.c_ushort
    user32.UnregisterClassW.argtypes = [LPCWSTR, HINSTANCE]
    user32.UnregisterClassW.restype = BOOL
    user32.CreateWindowExW.argtypes = [
        DWORD, LPCWSTR, LPCWSTR, DWORD, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, HWND, HMENU, HINSTANCE, ctypes.c_void_p,
    ]
    user32.CreateWindowExW.restype = HWND
    user32.DestroyWindow.argtypes = [HWND]
    user32.DestroyWindow.restype = BOOL
    user32.DefWindowProcW.argtypes = [HWND, UINT, WPARAM, LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.PeekMessageW.argtypes = [
        ctypes.POINTER(MSG), HWND, UINT, UINT, UINT]
    user32.PeekMessageW.restype = BOOL
    user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
    user32.TranslateMessage.restype = BOOL
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
    user32.DispatchMessageW.restype = LRESULT
    user32.RegisterWindowMessageW.argtypes = [LPCWSTR]
    user32.RegisterWindowMessageW.restype = UINT
    user32.LoadImageW.argtypes = [
        HINSTANCE, LPCWSTR, UINT, ctypes.c_int, ctypes.c_int, UINT]
    user32.LoadImageW.restype = HICON
    user32.LoadIconW.argtypes = [HINSTANCE, ctypes.c_void_p]
    user32.LoadIconW.restype = HICON
    user32.DestroyIcon.argtypes = [HICON]
    user32.DestroyIcon.restype = BOOL
    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = HMENU
    user32.AppendMenuW.argtypes = [HMENU, UINT, ctypes.c_size_t, LPCWSTR]
    user32.AppendMenuW.restype = BOOL
    user32.TrackPopupMenu.argtypes = [
        HMENU, UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, HWND,
        ctypes.c_void_p,
    ]
    user32.TrackPopupMenu.restype = BOOL
    user32.DestroyMenu.argtypes = [HMENU]
    user32.DestroyMenu.restype = BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    user32.GetCursorPos.restype = BOOL
    user32.SetForegroundWindow.argtypes = [HWND]
    user32.SetForegroundWindow.restype = BOOL
    user32.PostMessageW.argtypes = [HWND, UINT, WPARAM, LPARAM]
    user32.PostMessageW.restype = BOOL

    shell32.Shell_NotifyIconW.argtypes = [
        DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = BOOL

    kernel32.GetModuleHandleW.argtypes = [LPCWSTR]
    kernel32.GetModuleHandleW.restype = HINSTANCE
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = DWORD


class _Win32:
    """Win32 后端：隐藏顶层窗口 + Shell_NotifyIconW。

    ``TrayIcon`` 通过该后端完成全部原生调用；测试可替换此文件中的 ``_Win32``
    为记录型假实现，不触碰真实 Shell。
    """

    def __init__(self):
        if not _IS_WINDOWS:
            raise TrayError("原生系统托盘仅支持 Windows")
        try:
            self._user32 = ctypes.WinDLL("user32", use_last_error=True)
            self._shell32 = ctypes.WinDLL("shell32", use_last_error=True)
            self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            _configure_win32(self._user32, self._shell32, self._kernel32)
            self._hinstance = _handle(
                self._kernel32.GetModuleHandleW(None))
            self.thread_id = int(self._kernel32.GetCurrentThreadId())
            self.taskbar_created = int(
                self._user32.RegisterWindowMessageW("TaskbarCreated"))
        except TrayError:
            raise
        except Exception as exc:
            raise TrayError("加载 Win32 托盘组件失败: %s" % exc) from exc
        if not self._hinstance:
            raise TrayError("无法获取当前模块句柄")
        self._on_message = None
        self._window_proc_ref = None
        self._class_name = None

    def ensure_ui_thread(self):
        if int(self._kernel32.GetCurrentThreadId()) != self.thread_id:
            raise TrayThreadError("托盘 Win32 调用必须在创建窗口的 UI 线程执行")

    def create_notify_window(self, on_message):
        self.ensure_ui_thread()
        self._on_message = on_message
        self._window_proc_ref = WNDPROC(self._wnd_proc)
        class_name = "AIVideoStudioTray_%d_%d" % (
            os.getpid(), next(_CLASS_SEQ))
        window_class = WNDCLASSW()
        window_class.lpfnWndProc = self._window_proc_ref
        window_class.hInstance = HINSTANCE(self._hinstance)
        window_class.lpszClassName = class_name
        if not self._user32.RegisterClassW(ctypes.byref(window_class)):
            code = ctypes.get_last_error()
            self._on_message = None
            self._window_proc_ref = None
            raise TrayError("注册托盘窗口类失败（Win32 错误 %d）" % code)
        hwnd = _handle(self._user32.CreateWindowExW(
            0, class_name, DEFAULT_STATUS, 0, 0, 0, 0, 0,
            None, None, HINSTANCE(self._hinstance), None))
        if not hwnd:
            code = ctypes.get_last_error()
            self._user32.UnregisterClassW(class_name, self._hinstance)
            self._on_message = None
            self._window_proc_ref = None
            raise TrayError("创建托盘消息窗口失败（Win32 错误 %d）" % code)
        self._class_name = class_name
        return hwnd

    def destroy_window(self, hwnd):
        self.ensure_ui_thread()
        destroyed = bool(self._user32.DestroyWindow(hwnd))
        if not destroyed:
            code = ctypes.get_last_error()
            raise TrayError("销毁托盘消息窗口失败（Win32 错误 %d）" % code)
        class_name = self._class_name
        self._class_name = None
        self._on_message = None
        self._window_proc_ref = None
        if class_name:
            self._user32.UnregisterClassW(class_name, self._hinstance)

    def _wnd_proc(self, hwnd, message, wparam, lparam):
        callback = self._on_message
        result = None
        if callback is not None:
            try:
                result = callback(
                    _handle(hwnd), int(message), int(wparam), int(lparam))
            except Exception:
                result = None
        if result is None:
            return int(self._user32.DefWindowProcW(
                hwnd, message, wparam, lparam))
        return int(result)

    def load_icon(self, icon_path):
        self.ensure_ui_thread()
        if icon_path is not None:
            path = os.path.abspath(os.fspath(icon_path))
            if not os.path.isfile(path):
                raise TrayError("托盘图标不存在：%s" % path)
            handle = self._user32.LoadImageW(
                None, path, IMAGE_ICON, 0, 0,
                LR_LOADFROMFILE | LR_DEFAULTSIZE)
            if not handle:
                code = ctypes.get_last_error()
                raise TrayError(
                    "加载托盘图标失败（Win32 错误 %d）：%s" % (code, path))
            return _handle(handle), True
        handle = self._user32.LoadIconW(
            None, ctypes.c_void_p(IDI_APPLICATION))
        if not handle:
            code = ctypes.get_last_error()
            raise TrayError("加载默认托盘图标失败（Win32 错误 %d）" % code)
        return _handle(handle), False

    def destroy_icon(self, icon):
        self.ensure_ui_thread()
        if icon:
            self._user32.DestroyIcon(HICON(icon))

    def _make_nid(self, hwnd, uid, flags, callback_message, icon, tip):
        data = NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        data.hWnd = HWND(hwnd)
        data.uID = uid
        data.uFlags = flags
        data.uCallbackMessage = callback_message
        data.hIcon = HICON(icon)
        data.szTip = str(tip)[:127]
        return data

    def shell_add(self, hwnd, uid, callback_message, icon, tip):
        self.ensure_ui_thread()
        data = self._make_nid(
            hwnd, uid, NIF_MESSAGE | NIF_ICON | NIF_TIP,
            callback_message, icon, tip)
        if not self._shell32.Shell_NotifyIconW(
                NIM_ADD, ctypes.byref(data)):
            code = ctypes.get_last_error()
            raise TrayError("添加系统托盘图标失败（Win32 错误 %d）" % code)
        return True

    def shell_modify(self, hwnd, uid, icon, tip):
        self.ensure_ui_thread()
        # 状态更新也要保持回调消息有效；绝不能带 NIF_MESSAGE 却写 0。
        data = self._make_nid(
            hwnd, uid, NIF_MESSAGE | NIF_ICON | NIF_TIP, WM_TRAY, icon, tip)
        if not self._shell32.Shell_NotifyIconW(
                NIM_MODIFY, ctypes.byref(data)):
            code = ctypes.get_last_error()
            raise TrayError("更新系统托盘提示失败（Win32 错误 %d）" % code)
        return True

    def shell_delete(self, hwnd, uid):
        self.ensure_ui_thread()
        data = NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        data.hWnd = HWND(hwnd)
        data.uID = uid
        return bool(self._shell32.Shell_NotifyIconW(
            NIM_DELETE, ctypes.byref(data)))

    def popup_menu(self, hwnd, items):
        self.ensure_ui_thread()
        menu = self._user32.CreatePopupMenu()
        if not menu:
            code = ctypes.get_last_error()
            raise TrayError("创建托盘菜单失败（Win32 错误 %d）" % code)
        try:
            for command, label in items:
                if not self._user32.AppendMenuW(
                        menu, MF_STRING, int(command), label):
                    raise TrayError("追加托盘菜单项失败：%s" % label)
            point = POINT()
            self._user32.GetCursorPos(ctypes.byref(point))
            self._user32.SetForegroundWindow(hwnd)
            command = self._user32.TrackPopupMenu(
                menu, TPM_RETURNCMD | TPM_RIGHTBUTTON,
                point.x, point.y, 0, hwnd, None)
            self._user32.PostMessageW(hwnd, WM_NULL, 0, 0)
            return int(command)
        finally:
            self._user32.DestroyMenu(menu)

    def pump_messages(self, hwnd):
        self.ensure_ui_thread()
        message = MSG()
        while self._user32.PeekMessageW(
                ctypes.byref(message), hwnd, 0, 0, PM_REMOVE):
            if message.message == WM_QUIT:
                break
            self._user32.TranslateMessage(ctypes.byref(message))
            self._user32.DispatchMessageW(ctypes.byref(message))


class TrayIcon:
    """系统托盘图标；Win32 方法必须在创建窗口的 UI 线程调用。

    ``post_status`` / ``request_hide`` 可从任意线程投递，由 UI 线程的
    ``pump`` 串行执行。``on_exit`` 返回 ``False`` 或抛异常时退出请求会复位，
    便于用户取消确认后再次从菜单退出。
    """

    def __init__(self, on_open, on_open_logs, on_exit, icon_path=None,
                 on_wizard=None):
        self._on_open = on_open
        self._on_open_logs = on_open_logs
        self._on_exit = on_exit
        self._on_wizard = on_wizard
        try:
            self.icon_path = (
                os.fsdecode(os.fspath(icon_path))
                if icon_path is not None else None)
        except Exception as exc:
            raise TrayError("托盘图标路径无效: %s" % exc) from exc
        self._win = None
        self._hwnd = None
        self._uid = TRAY_UID
        self._icon = 0
        self._icon_owned = False
        self._shown = False
        self._icon_registered = False
        self._status = DEFAULT_STATUS
        self._last_open_at = None
        self._exit_requested = False
        self._last_error = None
        self._ui_thread_id = threading.get_ident()
        self._commands = queue.Queue()

    @property
    def last_error(self):
        return self._last_error

    @property
    def icon_registered(self):
        return self._icon_registered

    def _as_tray_error(self, exc, action):
        if isinstance(exc, TrayError):
            return exc
        return TrayError("%s: %s: %s" % (action, type(exc).__name__, exc))

    def _is_ui_thread(self):
        return threading.get_ident() == self._ui_thread_id

    def _ensure_backend(self):
        if self._win is None:
            try:
                self._win = _Win32()
            except Exception as exc:
                error = self._as_tray_error(
                    exc, "创建 Win32 托盘后端失败")
                self._last_error = error
                if error is exc:
                    raise
                raise error from exc
        return self._win

    def show(self, status=None):
        """创建隐藏窗口并注册图标；已显示时只更新工具提示。"""
        if status is not None:
            self._status = _normalize_status(status)
        try:
            backend = self._ensure_backend()
            backend.ensure_ui_thread()
        except Exception as exc:
            error = self._as_tray_error(exc, "初始化系统托盘失败")
            self._last_error = error
            LOGGER.warning("系统托盘初始化失败：%s", error)
            if error is exc:
                raise
            raise error from exc

        self._ui_thread_id = threading.get_ident()
        if self._shown:
            if not self._icon_registered:
                self._reregister()
                if not self._icon_registered:
                    error = self._last_error or TrayError(
                        "系统托盘图标未注册")
                    self._last_error = error
                    LOGGER.warning("重试注册系统托盘图标失败：%s", error)
                    raise error
                return
            self._apply_status()
            return

        try:
            if self._hwnd is None:
                self._hwnd = _handle(
                    backend.create_notify_window(self._on_message))
                if not self._hwnd:
                    raise TrayError("创建托盘消息窗口失败")
            if not self._icon:
                icon, owned = backend.load_icon(self.icon_path)
                self._icon = _handle(icon)
                self._icon_owned = bool(owned)
                if not self._icon:
                    raise TrayError("加载托盘图标失败")
            if not backend.shell_add(
                    self._hwnd, self._uid, WM_TRAY, self._icon,
                    self._status):
                raise TrayError("添加系统托盘图标失败")
        except Exception as exc:
            error = self._as_tray_error(exc, "显示系统托盘失败")
            self._shown = False
            self._icon_registered = False
            self._release_resources()
            self._last_error = error
            LOGGER.warning("系统托盘显示失败，已回退清理：%s", error)
            if error is exc:
                raise
            raise error from exc

        self._shown = True
        self._icon_registered = True
        self._last_error = None
        self._last_open_at = None
        LOGGER.info("系统托盘已显示：%s", self._status)

    def set_status(self, text):
        self._status = _normalize_status(text)
        if (self._win is None or not self._shown
                or not self._icon_registered):
            return
        try:
            self._win.ensure_ui_thread()
        except Exception as exc:
            error = self._as_tray_error(exc, "更新系统托盘提示失败")
            self._last_error = error
            LOGGER.warning("更新系统托盘提示失败：%s", error)
            if error is exc:
                raise
            raise error from exc
        self._apply_status()

    def _apply_status(self):
        try:
            updated = self._win.shell_modify(
                self._hwnd, self._uid, self._icon, self._status)
        except Exception as exc:
            error = self._as_tray_error(exc, "更新系统托盘提示失败")
            self._last_error = error
            LOGGER.warning("更新系统托盘提示失败：%s", error)
            if error is exc:
                raise
            raise error from exc
        if not updated:
            error = TrayError("更新系统托盘提示失败")
            self._last_error = error
            LOGGER.warning("%s", error)
            raise error

    def hide(self):
        """删除图标、销毁消息窗口并释放自有图标；可重复调用。"""
        if self._win is None:
            self._shown = False
            self._icon_registered = False
            self._hwnd = None
            self._icon = 0
            self._icon_owned = False
            return
        try:
            self._win.ensure_ui_thread()
        except Exception as exc:
            error = self._as_tray_error(exc, "隐藏系统托盘失败")
            self._last_error = error
            LOGGER.warning("隐藏系统托盘失败：%s", error)
            if error is exc:
                raise
            raise error from exc
        if self._hwnd and (self._shown or self._icon_registered):
            try:
                deleted = self._win.shell_delete(self._hwnd, self._uid)
            except Exception as exc:
                self._last_error = exc
                LOGGER.warning(
                    "删除系统托盘图标失败，将在销毁窗口时兜底：%s", exc)
            else:
                if not deleted:
                    LOGGER.warning(
                        "Shell_NotifyIconW(NIM_DELETE) 返回失败，"
                        "将在销毁窗口时兜底")
        self._shown = False
        if self._release_resources():
            LOGGER.info("系统托盘已隐藏")

    def _release_resources(self):
        backend = self._win
        if backend is None:
            return True
        if self._hwnd is not None:
            try:
                backend.destroy_window(self._hwnd)
            except Exception as exc:
                self._last_error = exc
                LOGGER.warning(
                    "销毁托盘消息窗口失败，保留句柄和 WndProc 以便重试：%s",
                    exc)
                return False
            self._hwnd = None
        # 窗口已销毁（或本就不存在）时，NID 不再指向有效目标。
        self._icon_registered = False
        if self._icon:
            if self._icon_owned:
                try:
                    backend.destroy_icon(self._icon)
                except Exception as exc:
                    self._last_error = exc
                    LOGGER.warning("释放托盘图标失败：%s", exc)
                    return False
            self._icon = 0
            self._icon_owned = False
        return True

    def pump(self):
        """非阻塞处理托盘消息；图标仍可见时返回 True。"""
        if self._win is None:
            self._drain_commands()
            return False
        try:
            self._win.ensure_ui_thread()
        except Exception as exc:
            error = self._as_tray_error(exc, "处理托盘消息失败")
            self._last_error = error
            LOGGER.warning("%s", error)
            if error is exc:
                raise
            raise error from exc
        if self._shown and self._hwnd:
            try:
                self._win.pump_messages(self._hwnd)
            except Exception as exc:
                error = self._as_tray_error(exc, "处理托盘消息失败")
                self._last_error = error
                LOGGER.warning("%s", error)
                if error is exc:
                    raise
                raise error from exc
        self._drain_commands()
        return bool(self._shown and self._hwnd)

    def _drain_commands(self):
        while True:
            try:
                name, payload = self._commands.get_nowait()
            except queue.Empty:
                return
            try:
                if name == "status":
                    self.set_status(payload)
                elif name == "hide":
                    self.hide()
            except Exception as exc:
                error = self._as_tray_error(
                    exc, "处理托盘队列命令失败")
                self._last_error = error
                LOGGER.warning("%s", error)

    def post_status(self, text):
        """线程安全地投递状态；由 UI 线程的 ``pump`` 应用。"""
        value = _normalize_status(text)
        if self._is_ui_thread():
            self.set_status(value)
        else:
            self._commands.put(("status", value))

    def request_hide(self):
        """线程安全地请求隐藏；UI 线程立即执行，其他线程排队等 ``pump``。"""
        if self._is_ui_thread():
            self.hide()
        else:
            self._commands.put(("hide", None))

    def _on_message(self, hwnd, message, wparam, lparam):
        backend = self._win
        if backend is None:
            return None
        backend.ensure_ui_thread()
        message = int(message)
        if backend.taskbar_created and \
                message == int(backend.taskbar_created):
            self._reregister()
            return 0
        if message == WM_COMMAND:
            self._on_command(int(wparam) & 0xFFFF)
            return 0
        if message == WM_CONTEXTMENU:
            self._show_menu()
            return 0
        if message == WM_TRAY:
            event = int(lparam) & 0xFFFF
            if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                self._open_ui()
            elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                self._show_menu()
            return 0
        return None

    def _reregister(self):
        if not self._shown or not self._hwnd:
            return
        error = None
        try:
            added = self._win.shell_add(
                self._hwnd, self._uid, WM_TRAY, self._icon, self._status)
        except Exception as exc:
            error = self._as_tray_error(
                exc, "Explorer 重启后重新添加托盘图标失败")
            added = False
        if added:
            self._icon_registered = True
            self._last_error = None
            LOGGER.info("Explorer 重启后已恢复系统托盘图标")
            return
        self._icon_registered = False
        self._last_error = error or TrayError(
            "Explorer 重启后重新添加托盘图标失败")
        # 保留 _shown，让 hide 仍能发 NIM_DELETE 清掉可能存在的幽灵图标。
        LOGGER.warning(
            "Explorer 重启后重新添加托盘图标失败，保留清理路径：%s",
            self._last_error)

    def _show_menu(self):
        if not self._shown:
            return
        try:
            command = self._win.popup_menu(self._hwnd, MENU_ITEMS)
        except Exception as exc:
            error = self._as_tray_error(exc, "显示托盘菜单失败")
            self._last_error = error
            LOGGER.warning("%s", error)
            return
        if command:
            self._on_command(int(command))

    def _on_command(self, command):
        if command == ID_OPEN:
            self._open_ui(debounce=False)
        elif command == ID_OPEN_LOGS:
            self._invoke(self._on_open_logs)
        elif command == ID_WIZARD:
            self._invoke(self._on_wizard)
        elif command == ID_EXIT:
            self._request_exit()

    def _open_ui(self, debounce=True):
        now = _monotonic()
        last = self._last_open_at
        if (debounce and last is not None
                and now - last < OPEN_DEDUPE_SECONDS):
            return
        # 菜单打开也刷新去重时间，避免紧随其后的左键再次打开。
        self._last_open_at = now
        self._invoke(self._on_open)

    def _request_exit(self):
        # 只发退出请求；真正停止服务由集成层调用 DesktopApp.shutdown。
        if self._exit_requested:
            return
        self._exit_requested = True
        callback = self._on_exit
        if callback is None:
            return
        try:
            result = callback()
        except Exception as exc:
            self._last_error = exc
            self._exit_requested = False
            LOGGER.warning(
                "退出请求回调失败，已复位以便再次请求：%s", exc)
            return
        if result is False:
            self._exit_requested = False
            LOGGER.info("退出请求被取消，允许再次从托盘退出")

    def cancel_exit(self):
        """用户取消退出确认后复位，允许再次从菜单请求退出。"""
        self._exit_requested = False

    def _invoke(self, callback):
        if callback is None:
            return False
        try:
            callback()
        except Exception as exc:
            self._last_error = exc
            LOGGER.warning("系统托盘回调执行失败：%s", exc)
            return False
        return True
