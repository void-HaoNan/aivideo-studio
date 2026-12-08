# -*- coding: utf-8 -*-
"""输入层：真实系统光标/键盘 + 逐帧光标日志（墙钟毫秒）。

全部在进程内用 ctypes 完成，不为每个动作拉起 PowerShell（原先每次 0.4~0.7s）。
日志格式与 annotate.py 保持一致：{"t":墙钟ms,"x":..,"y":..,"a":move|down|up|scroll,"target":".."}
"""
import ctypes, json, os, subprocess, time
from ctypes import wintypes

u32 = ctypes.WinDLL('user32', use_last_error=True)

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
VK_SHIFT = 0x10
VK_CTRL = 0x11
VK_ALT = 0x12


class POINT(ctypes.Structure):
    _fields_ = [('x', ctypes.c_long), ('y', ctypes.c_long)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [('dx', ctypes.c_long), ('dy', ctypes.c_long), ('mouseData', ctypes.c_long),
                ('dwFlags', wintypes.DWORD), ('time', wintypes.DWORD),
                ('dwExtraInfo', ctypes.c_void_p)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [('wVk', wintypes.WORD), ('wScan', wintypes.WORD), ('dwFlags', wintypes.DWORD),
                ('time', wintypes.DWORD), ('dwExtraInfo', ctypes.c_void_p)]


class _U(ctypes.Union):
    _fields_ = [('mi', MOUSEINPUT), ('ki', KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [('type', wintypes.DWORD), ('u', _U)]


u32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
u32.SetCursorPos.restype = wintypes.BOOL
u32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
u32.GetCursorPos.restype = wintypes.BOOL
u32.mouse_event.argtypes = [wintypes.DWORD, ctypes.c_long, ctypes.c_long, ctypes.c_long,
                            ctypes.c_void_p]
u32.keybd_event.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, wintypes.DWORD, ctypes.c_void_p]
u32.SendInput.argtypes = [ctypes.c_uint, ctypes.POINTER(INPUT), ctypes.c_int]
u32.SendInput.restype = ctypes.c_uint

VK = {' ': 0x20, '/': 0xBF, '.': 0xBE, '-': 0xBD, '=': 0xBB, ',': 0xBC, ';': 0xBA,
      "'": 0xDE, '[': 0xDB, ']': 0xDD, '\\': 0xDC, '`': 0xC0}
SHIFT = {'_': 0xBD, ':': 0xBA, '?': 0xBF, '+': 0xBB, '"': 0xDE, '{': 0xDB, '}': 0xDD,
         '|': 0xDC, '~': 0xC0, '<': 0xBC, '>': 0xBE,
         '!': 0x31, '@': 0x32, '#': 0x33, '$': 0x34, '%': 0x35, '^': 0x36, '&': 0x37,
         '*': 0x38, '(': 0x39, ')': 0x30}


def now_ms():
    return int(time.time() * 1000)


class CursorLog:
    def __init__(self, path):
        self.path = path
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        self.f = open(path, 'w', encoding='utf-8')

    def ev(self, x, y, a, target=''):
        self.f.write(json.dumps({'t': now_ms(), 'x': int(x), 'y': int(y), 'a': a,
                                 'target': target}, ensure_ascii=False) + '\n')
        self.f.flush()

    def close(self):
        try:
            self.f.close()
        except Exception:
            pass


class Ctl:
    def __init__(self, log=None):
        self.log = log

    # ---------- 光标 ----------
    def pos(self):
        p = POINT()
        u32.GetCursorPos(ctypes.byref(p))
        return int(p.x), int(p.y)

    def move(self, x, y, seconds=0.6, target=''):
        """缓入缓出移动，逐点写日志（60Hz）。"""
        x0, y0 = self.pos()
        n = max(8, int(seconds * 60))
        step = seconds / n
        for i in range(1, n + 1):
            u = i / n
            e = u * u * (3 - 2 * u)
            px = int(round(x0 + (x - x0) * e))
            py = int(round(y0 + (y - y0) * e))
            u32.SetCursorPos(px, py)
            if self.log:
                self.log.ev(px, py, 'move', target)
            time.sleep(step)

    def click(self, x, y, hold_ms=180, target='', button='left'):
        u32.SetCursorPos(x, y)
        if self.log:
            self.log.ev(x, y, 'down', target)
        down, up = (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP) if button == 'left' \
            else (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP)
        u32.mouse_event(down, 0, 0, 0, None)
        time.sleep(hold_ms / 1000.0)
        u32.mouse_event(up, 0, 0, 0, None)
        if self.log:
            self.log.ev(x, y, 'up', target)

    def move_click(self, x, y, seconds=0.6, hold_ms=180, target=''):
        self.move(x, y, seconds, target)
        time.sleep(0.08)
        self.click(x, y, hold_ms, target)

    def double_click(self, x, y, target=''):
        u32.SetCursorPos(x, y)
        for _ in range(2):
            if self.log:
                self.log.ev(x, y, 'down', target)
            u32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, None)
            time.sleep(0.06)
            u32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, None)
            if self.log:
                self.log.ev(x, y, 'up', target)
            time.sleep(0.09)

    def scroll(self, x, y, notches=1, delay_ms=140, target='', direction='down'):
        u32.SetCursorPos(x, y)
        if self.log:
            self.log.ev(x, y, 'scroll', target)
        delta = -120 if direction == 'down' else 120
        for _ in range(notches):
            u32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, delta, None)
            time.sleep(delay_ms / 1000.0)

    # ---------- 键盘 ----------
    def key_down(self, vk):
        u32.keybd_event(vk, 0, 0, None)

    def key_up(self, vk):
        u32.keybd_event(vk, 0, 2, None)

    def key(self, vk, hold=0.04):
        self.key_down(vk)
        time.sleep(hold)
        self.key_up(vk)
        time.sleep(0.03)

    def combo(self, *vks):
        for v in vks:
            self.key_down(v)
        time.sleep(0.04)
        for v in reversed(vks):
            self.key_up(v)
        time.sleep(0.05)

    def ctrl(self, vk):
        self.combo(VK_CTRL, vk)

    def send_key(self, vk, scan=0, flags=0):
        """SendInput 发键（可带硬件扫描码）。"""
        for f in (flags, flags | KEYEVENTF_KEYUP):
            inp = INPUT(type=1, u=_U(ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=f,
                                                    time=0, dwExtraInfo=None)))
            u32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
            time.sleep(0.04)

    def enter_omnibox(self):
        """地址栏专用：实测单次回车、方向键+回车、Esc+回车都不可靠，
        新版 Edge 需要连按两次回车（第一次收起下拉/选中建议，第二次才跳转）。"""
        self.send_key(0x0D, 0x1C)
        time.sleep(0.5)
        self.send_key(0x0D, 0x1C)
        time.sleep(0.12)

    def esc(self):
        """关闭地址栏下拉（实测：下拉打开时注入的回车会被新版 Edge 吞掉）。"""
        self.send_key(0x1B, 0x01)
        time.sleep(0.35)

    def enter(self):
        """新版 Edge 地址栏不接受 keybd_event(scan=0) 的 VK_RETURN，
        也不接受 uiautomation.SendKeys；实测要 SendInput 带硬件扫描码 0x1C。"""
        self.send_key(0x0D, 0x1C)
        time.sleep(0.12)

    def send_unicode(self, ch):
        for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
            inp = INPUT(type=1, u=_U(ki=KEYBDINPUT(wVk=0, wScan=ord(ch), dwFlags=flags,
                                                    time=0, dwExtraInfo=None)))
            u32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
        time.sleep(0.02)

    def type_char(self, ch):
        o = ord(ch)
        if 97 <= o <= 122:
            self.key(0x41 + o - 97)
        elif 65 <= o <= 90:
            self.combo(VK_SHIFT, 0x41 + o - 65)
        elif 48 <= o <= 57:
            self.key(0x30 + o - 48)
        elif ch in VK:
            self.key(VK[ch])
        elif ch in SHIFT:
            self.combo(VK_SHIFT, SHIFT[ch])
        else:
            self.send_unicode(ch)

    def type_text(self, s, delay_ms=60):
        for ch in s:
            self.type_char(ch)
            time.sleep(delay_ms / 1000.0)

    def paste(self, s):
        subprocess.run(['powershell', '-NoProfile', '-Command',
                        'Set-Clipboard -Value $env:CLIPTEXT'],
                       env=dict(os.environ, CLIPTEXT=s), capture_output=True)
        time.sleep(0.2)
        self.ctrl(0x56)   # V
        time.sleep(0.2)


def result_writer(path):
    """驱动自校验结果：每个检查点一行，最后写 summary。"""
    state = {'checks': [], 'ok': None}

    def _dump():
        if not path:
            return
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(state, f, ensure_ascii=False, indent=1)

    def check(name, ok, detail=''):
        state['checks'].append({'name': name, 'ok': bool(ok), 'detail': str(detail)[:400],
                                't': now_ms()})
        _dump()   # 每次检查都落盘，录制中途也能看到进度
        print(('OK   ' if ok else 'FAIL ') + name + (' | ' + str(detail)[:200] if detail else ''),
              flush=True)
        return bool(ok)

    def done(ok=None):
        """ok 省略时按全部检查点汇总：必须至少有一个检查点，且全部通过。"""
        if ok is None:
            ok = bool(state['checks']) and all(c['ok'] for c in state['checks'])
        state['ok'] = bool(ok)
        _dump()
        return state

    return check, done
