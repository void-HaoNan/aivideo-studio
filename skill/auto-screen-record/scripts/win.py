# -*- coding: utf-8 -*-
"""Win32 只读查询封装（纯 ctypes）。

按用户要求：这里不再有任何"改窗口"的函数——不最小化、不还原、不置前、不关闭。
只提供读取：窗口是否存在、是否最小化、矩形、进程号、前台窗口、窗口列表。
"""
import ctypes
from ctypes import wintypes

u32 = ctypes.WinDLL('user32', use_last_error=True)

SW_MINIMIZE = 6
SW_RESTORE = 9


class RECT(ctypes.Structure):
    _fields_ = [('left', wintypes.LONG), ('top', wintypes.LONG),
                ('right', wintypes.LONG), ('bottom', wintypes.LONG)]


WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

u32.GetForegroundWindow.restype = wintypes.HWND
u32.GetForegroundWindow.argtypes = []
u32.IsWindowVisible.argtypes = [wintypes.HWND]
u32.IsWindowVisible.restype = wintypes.BOOL
u32.IsIconic.argtypes = [wintypes.HWND]
u32.IsIconic.restype = wintypes.BOOL
u32.IsWindow.argtypes = [wintypes.HWND]
u32.IsWindow.restype = wintypes.BOOL
u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
u32.GetWindowRect.restype = wintypes.BOOL
u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
u32.GetWindowTextW.restype = ctypes.c_int
u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
u32.GetClassNameW.restype = ctypes.c_int
u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
u32.GetWindowThreadProcessId.restype = wintypes.DWORD
u32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
u32.EnumWindows.restype = wintypes.BOOL


def get_foreground():
    return int(u32.GetForegroundWindow())


def get_pid(hwnd):
    p = wintypes.DWORD()
    u32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(p))
    return int(p.value)


def exists(hwnd):
    return bool(u32.IsWindow(wintypes.HWND(hwnd)))


def is_iconic(hwnd):
    return bool(u32.IsIconic(wintypes.HWND(hwnd)))


def get_rect(hwnd):
    r = RECT()
    if not u32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r)):
        return None
    return (int(r.left), int(r.top), int(r.right), int(r.bottom))


def get_text(hwnd):
    buf = ctypes.create_unicode_buffer(512)
    u32.GetWindowTextW(wintypes.HWND(hwnd), buf, 512)
    return buf.value


def get_class(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    u32.GetClassNameW(wintypes.HWND(hwnd), buf, 256)
    return buf.value


def list_windows():
    out = []

    def cb(h, _l):
        if u32.IsWindowVisible(h):
            r = get_rect(h)
            if r:
                out.append({
                    'hwnd': int(h), 'title': get_text(h), 'class': get_class(h),
                    'rect': r, 'w': r[2] - r[0], 'h': r[3] - r[1],
                    'iconic': bool(u32.IsIconic(h)),
                })
        return True

    u32.EnumWindows(WNDENUMPROC(cb), 0)
    return out


TH32CS_SNAPPROCESS = 0x00000002


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD),
                ('th32ProcessID', wintypes.DWORD), ('th32DefaultHeapID', ctypes.c_size_t),
                ('th32ModuleID', wintypes.DWORD), ('cntThreads', wintypes.DWORD),
                ('th32ParentProcessID', wintypes.DWORD), ('pcPriClassBase', ctypes.c_long),
                ('dwFlags', wintypes.DWORD), ('szExeFile', ctypes.c_wchar * 260)]


k32 = ctypes.WinDLL('kernel32', use_last_error=True)
k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
k32.Process32FirstW.restype = wintypes.BOOL
k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.Process32NextW.restype = wintypes.BOOL
k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.CloseHandle.argtypes = [wintypes.HANDLE]


def list_pids(name_prefixes):
    """只读进程快照：返回进程名以任一前缀开头（不区分大小写）的 pid 集合。

    进程内完成，不拉起 tasklist（原先每 0.3 秒 spawn 一次，且 tasklist 的
    IMAGENAME 过滤匹配不到 Inno Setup 的 .tmp 进程）。不修改任何进程或窗口。
    """
    prefixes = tuple(p.lower() for p in name_prefixes)
    out = set()
    h = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not h:
        return out
    try:
        e = PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(h, ctypes.byref(e))
        while ok:
            try:
                if e.szExeFile.lower().startswith(prefixes):
                    out.add(int(e.th32ProcessID))
            except Exception:
                pass
            ok = k32.Process32NextW(h, ctypes.byref(e))
    finally:
        k32.CloseHandle(h)
    return out


def intersect(a, b):
    """两个 (l,t,r,b) 的重叠宽高；不重叠返回 (0,0)。"""
    l = max(a[0], b[0]); t = max(a[1], b[1])
    r = min(a[2], b[2]); bt = min(a[3], b[3])
    return (r - l, bt - t) if (r > l and bt > t) else (0, 0)
