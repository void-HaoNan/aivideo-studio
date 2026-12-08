# -*- coding: utf-8 -*-
"""干净启动录制用 Edge：可选先清掉会话/历史，返回主窗口句柄并写入句柄文件。

通用化：Profile / EXE / 句柄文件均可配置（参数或环境变量），不写死工程路径。
  --profile      独立 Profile 目录（必填；或环境变量 SCREENREC_EDGE_PROFILE）
  --exe          Edge 可执行文件（默认自动探测 Program Files）
  --hwnd-file    句柄输出文件（默认 SCREENREC_LOG_DIR/edge_hwnd.txt）
"""
import argparse, glob, os, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import win as W

CLEAN_FILES = ['History', 'History-journal', 'Current Session', 'Current Tabs',
               'Last Session', 'Last Tabs', 'Top Sites', 'Top Sites-journal',
               'Shortcuts', 'Shortcuts-journal', 'Visited Links', 'Favicons',
               'Favicons-journal', 'Network Action Predictor']
CLEAN_DIRS = ['Sessions']


def find_edge_exe():
    for p in [r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
              r'C:\Program Files\Microsoft\Edge\Application\msedge.exe']:
        if os.path.exists(p):
            return p
    return 'msedge.exe'


def kill_edge(profile):
    # 只杀「命令行里带本 Profile 路径」的 Edge 进程，绝不误杀用户自己的 Edge
    needle = os.path.basename(os.path.normpath(profile))
    subprocess.run(['powershell', '-NoProfile', '-Command',
                    "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
                    "Where-Object { $_.CommandLine -like '*" + needle + "*' } | "
                    "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"],
                   capture_output=True)
    time.sleep(3)


def profile_dir(profile):
    """Edge 的 profile 目录可能是 Default 或 Profile N，按 Preferences 文件定位。"""
    for d in sorted(glob.glob(os.path.join(profile, '*'))):
        if os.path.isdir(d) and os.path.exists(os.path.join(d, 'Preferences')):
            return d
    return os.path.join(profile, 'Default')


def clean(profile):
    base = profile_dir(profile)
    print('profile dir:', base)
    n = 0
    for f in CLEAN_FILES:
        p = os.path.join(base, f)
        if os.path.exists(p):
            try:
                os.remove(p); n += 1
            except Exception as ex:
                print('skip', f, ex)
    for d in CLEAN_DIRS:
        p = os.path.join(base, d)
        if os.path.isdir(p):
            for f in glob.glob(os.path.join(p, '*')):
                try:
                    os.remove(f); n += 1
                except Exception:
                    pass
    return n


def patch_prefs(profile):
    """把退出状态改成「正常退出」，否则 Edge 会弹「还原页面」对话框，
    它正好盖住右上角的下载进度面板。"""
    import json
    p = os.path.join(profile_dir(profile), 'Preferences')
    try:
        j = json.load(open(p, encoding='utf-8'))
    except Exception as ex:
        print('prefs read failed:', ex)
        return False
    prof = j.setdefault('profile', {})
    prof['exit_type'] = 'Normal'
    prof['exited_cleanly'] = True
    try:
        with open(p, 'w', encoding='utf-8') as f:
            json.dump(j, f, ensure_ascii=False)
        return True
    except Exception as ex:
        print('prefs write failed:', ex)
        return False


def find_main():
    best = None
    for w in W.list_windows():
        if w['class'] != 'Chrome_WidgetWin_1' or w['iconic']:
            continue
        l, t, r, b = w['rect']
        if l == 0 and t == 0 and (r - l) >= 1900:
            best = w['hwnd']
            break
    return best


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--clean', action='store_true')
    ap.add_argument('--port', type=int, default=9222)
    ap.add_argument('--url', default='about:blank')
    ap.add_argument('--profile', default=os.environ.get('SCREENREC_EDGE_PROFILE', ''),
                    help='独立 Profile 目录（必填或设 SCREENREC_EDGE_PROFILE）')
    ap.add_argument('--exe', default='')
    ap.add_argument('--hwnd-file', default='')
    ap.add_argument('--load-extension', default='',
                    help='以未打包扩展方式加载的目录（可选）')
    ap.add_argument('--disable-gpu', action='store_true',
                    help='强制软件渲染：gdigrab 抓 GPU 加速画面会闪帧，软件渲染可稳定抓取')
    a = ap.parse_args()
    profile = a.profile
    if not profile:
        print('必须提供 --profile 或环境变量 SCREENREC_EDGE_PROFILE（独立录制 Profile）')
        raise SystemExit(2)
    exe = a.exe or find_edge_exe()
    hwnd_file = a.hwnd_file or os.path.join(
        os.environ.get('SCREENREC_LOG_DIR') or os.getcwd(), 'edge_hwnd.txt')
    os.makedirs(os.path.dirname(os.path.abspath(hwnd_file)), exist_ok=True)
    if a.clean:
        kill_edge(profile)
        print('cleaned files:', clean(profile))
        print('prefs patched:', patch_prefs(profile))
    args = ['--user-data-dir=' + os.path.abspath(profile), '--no-first-run',
            '--no-default-browser-check', '--window-position=0,0',
            '--window-size=1920,1080', '--remote-debugging-port=%d' % a.port]
    if a.load_extension:
        args.append('--load-extension=' + os.path.abspath(a.load_extension))
    if a.disable_gpu:
        args.append('--disable-gpu')
    args.append(a.url)
    subprocess.Popen([exe] + args)
    time.sleep(7)
    h = find_main()
    if not h:
        print('NO MAIN WINDOW')
        raise SystemExit(1)
    with open(hwnd_file, 'w', encoding='ascii') as f:
        f.write(str(h))
    print('hwnd=%d rect=%s' % (h, W.get_rect(h)))
    try:
        import cdp
        e = cdp.Edge(a.port)
        pages = e.pages()
        # Edge 启动时可能自己多开一个新标签页（资讯页，带个性化内容），
        # 只保留一个 about:blank，其余全部关掉。
        keep = None
        for p in pages:
            try:
                if p.url in ('about:blank', ''):
                    keep = p
                    break
            except Exception:
                pass
        if keep is None and pages:
            keep = pages[0]
        for p in pages:
            if p is not keep:
                try:
                    p.close()
                except Exception:
                    pass
        if keep:
            try:
                if keep.url != 'about:blank':
                    keep.goto('about:blank')
                keep.bring_to_front()
            except Exception:
                pass
        time.sleep(1.0)
        for i, p in enumerate(e.pages()):
            print('  tab%d %s' % (i, p.url))
        e.close()
    except Exception as ex:
        print('cdp check failed:', ex)


if __name__ == '__main__':
    main()
