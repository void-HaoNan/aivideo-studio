# -*- coding: utf-8 -*-
"""通用「读状态」预检入口：动手操控/录制之前，先读真实环境状态并核对。

本会话最大的教训是「死脚本假设固定状态」：屏幕锁了、窗口被挪到副屏、演示视频被删、
目标窗口销毁……都会让盲跑的脚本出错。本脚本把这些状态先读出来，供上层判断后再执行。

输出 JSON（stdout），字段：
  screen_locked   屏幕是否锁定（抓屏失败/全黑）
  grab_ok         能否抓屏
  foreground      前台窗口 {hwnd,class,title,rect}
  target          --hwnd 指定目标窗口 {exists,iconic,rect,on_primary,title}
  cdp             --port 指定 CDP 是否可达（可选）
  windows         当前可见窗口列表（调试用）

用法：state_probe.py [--hwnd H] [--port P] [--rect x,y,w,h]
退出码：0=状态可读；2=屏幕锁定；3=目标窗口不在主屏/不可用（供上层决策，不自动改窗口）。
"""
import argparse, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import win as W


def grab_state():
    try:
        from PIL import ImageGrab
        im = ImageGrab.grab()
        ex = im.convert('L').getextrema()
        # 全黑/极暗通常意味着锁屏或熄屏
        locked = (ex[1] - ex[0]) < 8
        return {'grab_ok': True, 'size': list(im.size), 'extrema': list(ex), 'screen_locked': locked}
    except Exception as ex:
        return {'grab_ok': False, 'screen_locked': True, 'error': repr(ex)[:120]}


def win_info(hwnd):
    if not hwnd or not W.exists(hwnd):
        return {'exists': False}
    r = W.get_rect(hwnd)
    return {'exists': True, 'iconic': W.is_iconic(hwnd), 'rect': list(r) if r else None,
            'on_primary': bool(r and r[0] >= -100 and r[0] < 1920),
            'title': W.get_text(hwnd)[:60], 'class': W.get_class(hwnd)}


def cdp_reachable(port):
    if not port:
        return None
    import socket
    try:
        s = socket.create_connection(('127.0.0.1', port), timeout=2)
        s.close()
        return True
    except Exception:
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--hwnd', type=int, default=0)
    ap.add_argument('--port', type=int, default=0)
    ap.add_argument('--rect', default='')
    a = ap.parse_args()
    g = grab_state()
    fg = W.get_foreground()
    state = {
        'screen_locked': g.get('screen_locked', True),
        'grab_ok': g.get('grab_ok', False),
        'foreground': {'hwnd': fg, 'class': W.get_class(fg), 'title': W.get_text(fg)[:60],
                       'rect': list(W.get_rect(fg) or [])},
        'target': win_info(a.hwnd) if a.hwnd else None,
        'cdp': cdp_reachable(a.port),
        'windows': [{'hwnd': w['hwnd'], 'class': w['class'], 'title': (w['title'] or '')[:40],
                     'rect': list(w['rect'])} for w in W.list_windows() if w['w'] >= 200 and w['h'] >= 120],
    }
    print(json.dumps(state, ensure_ascii=False, indent=1))
    if state['screen_locked']:
        return 2
    if a.hwnd:
        t = state['target']
        if not t.get('exists') or t.get('iconic') or not t.get('on_primary'):
            return 3
    return 0


if __name__ == '__main__':
    sys.exit(main())
