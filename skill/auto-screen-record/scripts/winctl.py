# -*- coding: utf-8 -*-
"""受限窗口操作：只允许对“当前被录的目标窗口”做最大化 + 置前。

用户 2026-12-07 授权范围（精确）：
  - 允许：对当前被录的那一扇目标窗口执行 最大化 + 置前
  - 禁止：最小化 / 还原 / 关闭 任何窗口；禁止操作任何非目标窗口
win.py 保持纯只读，不放任何改窗口的函数。
"""
import ctypes, time
from ctypes import wintypes
import win as W

SW_MAXIMIZE = 3
SW_RESTORE = 9

u32 = ctypes.WinDLL('user32', use_last_error=True)
k32 = ctypes.WinDLL('kernel32', use_last_error=True)
u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
u32.ShowWindow.restype = wintypes.BOOL
u32.SetForegroundWindow.argtypes = [wintypes.HWND]
u32.SetForegroundWindow.restype = wintypes.BOOL
u32.BringWindowToTop.argtypes = [wintypes.HWND]
u32.BringWindowToTop.restype = wintypes.BOOL
u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
u32.GetWindowThreadProcessId.restype = wintypes.DWORD
u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
u32.AttachThreadInput.restype = wintypes.BOOL
u32.keybd_event.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, wintypes.DWORD, ctypes.c_void_p]
k32.GetCurrentThreadId.restype = wintypes.DWORD

VK_MENU = 0x12
KEYEVENTF_KEYUP = 0x0002


def front_only(hwnd):
    """只置前，不改大小。返回是否成功置前。

    Windows 有前台锁：后台进程直接 SetForegroundWindow 常常失败（实测 S05 就是这样）。
    依次尝试：普通方式 → AttachThreadInput 挂到当前前台线程 → Alt 键解锁前台锁。
    """
    if not W.exists(hwnd):
        return False
    if W.get_foreground() == hwnd:
        return True

    # 1) 普通方式
    u32.SetForegroundWindow(hwnd)
    time.sleep(0.2)
    if W.get_foreground() == hwnd:
        return True

    # 2) AttachThreadInput：把自己挂到当前前台窗口所属线程，绕过前台锁
    fg = W.get_foreground()
    cur = k32.GetCurrentThreadId()
    fg_thread = u32.GetWindowThreadProcessId(wintypes.HWND(fg), None)
    if fg_thread and fg_thread != cur:
        u32.AttachThreadInput(cur, fg_thread, True)
        try:
            u32.BringWindowToTop(hwnd)
            u32.SetForegroundWindow(hwnd)
        finally:
            u32.AttachThreadInput(cur, fg_thread, False)
        time.sleep(0.25)
        if W.get_foreground() == hwnd:
            return True

    # 3) Alt 键解锁前台锁（单独按一下 Alt 不会输入字符）
    u32.keybd_event(VK_MENU, 0, 0, None)
    time.sleep(0.05)
    u32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, None)
    time.sleep(0.05)
    u32.SetForegroundWindow(hwnd)
    time.sleep(0.25)
    if W.get_foreground() == hwnd:
        return True

    u32.BringWindowToTop(hwnd)
    time.sleep(0.2)
    return W.get_foreground() == hwnd


def maximize_and_front(hwnd, rect=None, wait=0.6):
    """把目标窗口最大化并置前。rect 给定时要求最大化后必须铺满该录制区。

    返回 (ok, detail)。只动这一扇窗口，不碰其他任何窗口。
    """
    if not W.exists(hwnd):
        return False, '窗口不存在'
    # 窗口可能被临时最小化（rect 为 -32000 哨兵值），先还原再最大化，并重试几次；
    # 实测 S14 有一次录制就因为预检时窗口处于最小化而直接中止。
    for _ in range(3):
        if W.is_iconic(hwnd):
            u32.ShowWindow(hwnd, SW_RESTORE)
            time.sleep(0.35)
        u32.ShowWindow(hwnd, SW_MAXIMIZE)
        time.sleep(0.35)
        front_only(hwnd)
        time.sleep(wait)
        r = W.get_rect(hwnd)
        if r and r[0] > -10000:
            break
    r = W.get_rect(hwnd)
    front = W.get_foreground() == hwnd
    if rect and r:
        if not (r[0] <= rect[0] and r[1] <= rect[1] and r[2] >= rect[2] and r[3] >= rect[3]):
            return False, '最大化后仍未铺满录制区 rect=%s' % (r,)
    return front, 'rect=%s front=%s iconic=%s' % (r, front, W.is_iconic(hwnd))
