# -*- coding: utf-8 -*-
"""打开资源管理器到指定文件夹，返回窗口句柄（写到 explorer_hwnd.txt）。

不做任何窗口操作：不最大化、不置前、不关闭已有窗口。窗口大小和位置由 Windows 自己决定。
"""
import argparse, os, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import win as W

HWND_FILE = os.environ.get('SCREENREC_EXPLORER_HWND_FILE') or os.path.join(os.environ.get('SCREENREC_LOG_DIR') or os.getcwd(), 'explorer_hwnd.txt')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--folder', required=True)
    ap.add_argument('--hwnd-file', default='')
    a = ap.parse_args()
    hwnd_file = a.hwnd_file or HWND_FILE
    os.makedirs(os.path.dirname(os.path.abspath(hwnd_file)), exist_ok=True)
    folder = os.path.normpath(a.folder)
    base = os.path.basename(folder)
    subprocess.Popen(['explorer.exe', folder])
    h = None
    t0 = time.time()
    while time.time() - t0 < 20:
        time.sleep(1.0)
        for w in W.list_windows():
            if w['class'] != 'CabinetWClass' or w['iconic']:
                continue
            if base and base not in (w['title'] or ''):
                continue
            h = w['hwnd']
            break
        if h:
            break
    if not h:
        print('NO EXPLORER WINDOW for', folder)
        raise SystemExit(1)
    with open(hwnd_file, 'w', encoding='ascii') as f:
        f.write(str(h))
    print('hwnd=%d rect=%s title=%r' % (h, W.get_rect(h), W.get_text(h)[:40]))
    print('提示：窗口大小/位置由 Windows 决定，录制前请自行把它调整到你要的状态')


if __name__ == '__main__':
    main()
