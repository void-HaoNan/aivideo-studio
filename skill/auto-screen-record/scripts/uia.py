# -*- coding: utf-8 -*-
"""进程内 UIA 封装（uiautomation）：安装器 / 向导 / 托盘用。

替代原来的 PowerShell 全树遍历：这里用 UIA 原生条件查找，不逐个元素跨托管边界。
"""
import time
import uiautomation as auto

# uiautomation 的 ControlTypeName 形如 'ButtonControl'，统一去掉后缀
def _t(el):
    n = getattr(el, 'ControlTypeName', '') or ''
    return n.replace('Control', '')


def find_window(class_name=None, name=None, regex_name=None, timeout=10.0):
    kw = {}
    if class_name:
        kw['ClassName'] = class_name
    if name:
        kw['Name'] = name
    if regex_name:
        kw['RegexName'] = regex_name
    w = auto.WindowControl(**kw)
    try:
        if w.Exists(timeout):
            return w
    except Exception:
        pass
    return None


def descendants(win, max_depth=8):
    """广度优先遍历（带深度上限），返回元素列表。"""
    out = []
    frontier = [(win, 0)]
    while frontier:
        el, d = frontier.pop(0)
        if d >= max_depth:
            continue
        try:
            kids = el.GetChildren()
        except Exception:
            kids = []
        for k in kids:
            out.append(k)
            frontier.append((k, d + 1))
    return out


def controls(win, max_depth=8):
    out = []
    for el in descendants(win, max_depth):
        try:
            r = el.BoundingRectangle
            # 只跳过最小化窗口（-32000 哨兵值）；副屏窗口的 left 是负数但合法，
            # 原来用 left < -1000 会把副屏上的控件全部筛掉。
            if not r or r.width() <= 2 or r.height() <= 2 or r.left < -30000:
                continue
            out.append({'el': el, 'name': (el.Name or '').strip(), 'id': el.AutomationId or '',
                        'type': _t(el), 'rect': r,
                        'cx': int(r.left + r.width() / 2), 'cy': int(r.top + r.height() / 2)})
        except Exception:
            continue
    return out


def sig(win, max_depth=8):
    return '|'.join(c['name'] for c in controls(win, max_depth))


def find(win, pattern, types=('Button',), max_depth=8, regex=False):
    import re
    for c in controls(win, max_depth):
        if types and c['type'] not in types:
            continue
        hit = re.search(pattern, c['name']) if regex else (pattern in c['name'])
        if hit:
            return c
    return None


def toggle_state(el):
    """复选框状态：0=未勾选 1=已勾选；取不到返回 None。"""
    try:
        return el.GetTogglePattern().ToggleState
    except Exception:
        return None


def value_of(el):
    """输入框当前值；取不到返回空串。"""
    try:
        return el.GetValuePattern().Value or ''
    except Exception:
        return ''


def from_handle(hwnd):
    """按窗口句柄取 UIA 控件。"""
    import uiautomation as auto
    return auto.ControlFromHandle(hwnd)


def find_in_pid(pid, names, types=('Button',), max_depth=25):
    """在指定进程的顶层窗口里找控件（用于下载提示框等浏览器自带弹窗）。"""
    import uiautomation as auto
    try:
        roots = auto.GetRootControl().GetChildren()
    except Exception:
        return None
    for w in roots:
        try:
            if w.ProcessId != pid:
                continue
        except Exception:
            continue
        for c in controls(w, max_depth):
            if types and c['type'] not in types:
                continue
            if any(n in c['name'] for n in names):
                return c
    return None


def focus(win):
    try:
        win.SetFocus()
    except Exception:
        pass
    time.sleep(0.25)
