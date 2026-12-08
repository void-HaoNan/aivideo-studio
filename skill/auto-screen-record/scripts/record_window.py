# -*- coding: utf-8 -*-
"""窗口矩形录制 v6：不做任何窗口最小化。

按用户要求：录制器不最小化、不还原、不关闭任何窗口。
用户 2026-12-07 追加授权：开录前可以对「当前被录的目标窗口」做最大化 + 置前（--auto-front），
其他窗口一律不碰；录制过程中不做任何窗口操作。
只保留两件事：
  - 开录前确认目标窗口在前台（避免按键落到别的窗口）
  - 录制中目标窗口消失超过 8 秒 → 中止录制（避免拍到主屏上的其他内容）
多窗口步骤（资源管理器 → 安装器 → 主窗口）通过 --target-file 切换目标。
"""
import argparse, json, os, shlex, subprocess, sys, threading, time
sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import win as W
import winctl


def fg_state(hwnd, rect, pids):
    fg = W.get_foreground()
    if fg == hwnd:
        return 'OK', fg
    try:
        if W.get_pid(fg) in pids:
            return 'OK', fg
    except Exception:
        pass
    r = W.get_rect(fg)
    if r and W.intersect(r, rect)[0] > 0 and W.intersect(r, rect)[1] > 0:
        return 'OVERLAP', fg
    return 'OFFSCREEN', fg


def target_ok(hwnd, rect, pids=None):
    """目标窗口是否可用；窗口切换时只要允许列表里还有别的窗口在录制区就算可用。"""
    if W.exists(hwnd) and not W.is_iconic(hwnd):
        r = W.get_rect(hwnd)
        if r and W.intersect(r, rect)[0] > 0 and W.intersect(r, rect)[1] > 0:
            return True, ''
    if pids:
        for w in W.list_windows():
            if w['iconic'] or w['w'] < 200 or w['h'] < 120:
                continue
            try:
                if W.get_pid(w['hwnd']) not in pids:
                    continue
            except Exception:
                continue
            if W.intersect(w['rect'], rect)[0] > 0 and W.intersect(w['rect'], rect)[1] > 0:
                return True, ''
    if not W.exists(hwnd):
        return False, '目标窗口已销毁'
    if W.is_iconic(hwnd):
        return False, '目标窗口被最小化'
    return False, '目标窗口不在录制区内'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--rect', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--hwnd', type=int, required=True, help='初始被录窗口句柄')
    ap.add_argument('--target-file', default='', help='驱动可改写的目标窗口/允许进程列表')
    ap.add_argument('--ps1', default='')
    ap.add_argument('--driver', default='')
    ap.add_argument('--driver-arg', default='')
    ap.add_argument('--log', default='')
    ap.add_argument('--result', default='')
    ap.add_argument('--log-dir', default='', help='光标日志/自检结果目录；默认 SCREENREC_LOG_DIR 或输出同级目录')
    ap.add_argument('--arg', default='')
    ap.add_argument('--fps', default='30')
    ap.add_argument('--draw-mouse', default='1', help='gdigrab 画光标 1/0；多屏/高DPI 光标闪烁可设0（光标不入镜）或改 ddagrab')
    ap.add_argument('--capture', default='gdigrab', choices=['gdigrab','ddagrab','wgc'], help='采集后端：wgc=单窗口捕获(被遮挡也能抓,无需置前,需windows-capture)；ddagrab=DXGI桌面复制(低CPU/无光标闪烁)；gdigrab=GDI(兼容旧,有光标闪烁bug)')
    ap.add_argument('--timeout', type=int, default=900)
    ap.add_argument('--pre', type=float, default=1.0)
    ap.add_argument('--post', type=float, default=2.0)
    ap.add_argument('--auto-front', action='store_true',
                    help='开录前把 --hwnd 指定的这一扇目标窗口最大化并置前（其他窗口不碰）')
    a = ap.parse_args()
    if not a.driver and not a.ps1:
        raise SystemExit('必须给 --driver 或 --ps1')

    # 防重入：同一个输出文件不允许两个录制器同时写（启动命令偶尔会被执行两次，
    # 两个驱动会抢鼠标并写坏同一个 mp4）。命名互斥量是原子的，进程退出自动释放。
    import ctypes as _ct
    from ctypes import wintypes as _wt
    import hashlib as _hl
    _k32 = _ct.WinDLL('kernel32', use_last_error=True)
    _k32.CreateMutexW.restype = _wt.HANDLE
    _k32.CreateMutexW.argtypes = [_ct.c_void_p, _wt.BOOL, _wt.LPCWSTR]
    _name = 'Global\\AutoScreenRec_' + _hl.md5(os.path.abspath(a.out).lower().encode('utf-8')).hexdigest()
    _MUTEX = _k32.CreateMutexW(None, False, _name)
    if _ct.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        print('ABORT: 已有录制器在写同一个输出文件：%s' % a.out)
        raise SystemExit(3)
    base = os.path.splitext(os.path.basename(a.out))[0]
    log_dir = a.log_dir or os.environ.get('SCREENREC_LOG_DIR') or os.path.dirname(os.path.abspath(a.out))
    os.makedirs(log_dir, exist_ok=True)
    log_path = a.log or os.path.join(log_dir, base + '_cursor.jsonl')
    result_path = a.result or os.path.join(log_dir, base + '_result.json')
    x, y, w, h = [int(v) for v in a.rect.split(',')]
    rect = (x, y, x + w, y + h)
    pid0 = W.get_pid(a.hwnd)
    pids0 = {pid0}
    os.makedirs(os.path.dirname(a.out), exist_ok=True)

    def cur():
        if a.target_file and os.path.exists(a.target_file):
            try:
                j = json.load(open(a.target_file, encoding='utf-8'))
                hh = int(j.get('hwnd', a.hwnd))
                ps = set(int(v) for v in (j.get('pids') or []))
                return hh, (ps or {W.get_pid(hh)})
            except Exception:
                pass
        return a.hwnd, pids0

    if a.target_file:
        os.makedirs(os.path.dirname(a.target_file), exist_ok=True)
        with open(a.target_file, 'w', encoding='utf-8') as f:
            json.dump({'hwnd': int(a.hwnd), 'pids': [int(pid0)]}, f)

    # 用户授权范围：只对「当前被录的目标窗口」最大化 + 置前，录制开始后不再操作任何窗口
    if a.auto_front:
        ok, detail = winctl.maximize_and_front(a.hwnd, rect)
        print('auto-front:', ok, detail)
        if not ok:
            print('ABORT: 自动最大化/置前后目标窗口仍不可用：%s' % detail)
            raise SystemExit(2)

    # 只检查、不操作：gdigrab/ddagrab 需目标在前台且在录制区；wgc 单窗口捕获可被遮挡，只需窗口存活
    alive, why = target_ok(a.hwnd, rect, pids0)
    if a.capture == 'wgc':
        print('pre-check(wgc): alive=%s %s（单窗口捕获，无需置前铺满）' % (alive, why))
        if not W.exists(a.hwnd) or W.is_iconic(a.hwnd):
            print('ABORT: 目标窗口不存在或已最小化（WGC 无法捕获最小化窗口）')
            raise SystemExit(2)
    else:
        st, fg = fg_state(a.hwnd, rect, pids0)
        print('pre-check foreground:', st, 'fg=%d target=%d pid=%d alive=%s %s'
              % (fg, a.hwnd, pid0, alive, why))
        if st != 'OK' or not alive:
            print('ABORT: 目标窗口不在前台或不可用，请先手动把它放到前台再录（录制器不会替你操作窗口）')
            raise SystemExit(2)

    if a.capture == 'wgc':
        # WGC 单窗口捕获：按 hwnd 抓目标窗口（被遮挡/移动也能抓），无需置前铺满、无非目标入镜污染
        cmd = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'capture_wgc.py'),
               '--hwnd', str(a.hwnd), '--out', a.out, '--fps', a.fps, '--cursor', a.draw_mouse]
    elif a.capture == 'ddagrab':
        # DXGI 桌面复制：GPU 纹理零拷贝、无 gdigrab 的 SetCursorPos 光标闪烁；draw_mouse 由 ddagrab 支持
        cmd = ['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi',
               '-i', 'ddagrab=framerate=%s:video_size=%dx%d:offset_x=%d:offset_y=%d' % (a.fps, w, h, x, y),
               '-vf', 'hwdownload,format=bgra',
               '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18',
               '-pix_fmt', 'yuv420p', '-movflags', '+faststart', a.out]
    else:
        cmd = ['ffmpeg', '-v', 'error', '-y', '-f', 'gdigrab', '-framerate', a.fps,
               '-offset_x', str(x), '-offset_y', str(y), '-video_size', '%dx%d' % (w, h),
               '-i', 'desktop', '-draw_mouse', a.draw_mouse, '-c:v', 'libx264', '-preset', 'veryfast',
               '-crf', '18', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', a.out]
    t0 = int(time.time() * 1000)
    ff = subprocess.Popen(cmd, stdin=subprocess.PIPE)

    stop = threading.Event()
    bad, lost = [], []
    cur_bad = cur_lost = None
    abort = {'reason': ''}

    def watch():
        nonlocal cur_bad, cur_lost
        missing_since = None
        while not stop.is_set():
            hh, ps = cur()
            alive, why = target_ok(hh, rect, ps)
            if not alive:
                if missing_since is None:
                    missing_since = time.time()
                elif time.time() - missing_since > 8:
                    abort['reason'] = why
                    stop.set()
                    return
            else:
                missing_since = None
            st, _fg = fg_state(hh, rect, ps)
            now = int(time.time() * 1000)
            if st == 'OK':
                if cur_bad is not None:
                    cur_bad[1] = now; bad.append(cur_bad); cur_bad = None
                if cur_lost is not None:
                    cur_lost[1] = now; lost.append(cur_lost); cur_lost = None
            elif st == 'OVERLAP':
                if cur_bad is None:
                    cur_bad = [now, None]
            else:
                if cur_lost is None:
                    cur_lost = [now, None]
            time.sleep(0.2)

    th = None
    if a.capture != 'wgc':  # wgc 单窗口捕获无遮挡污染，无需前台/污染监控
        th = threading.Thread(target=watch, daemon=True)
        th.start()
    time.sleep(a.pre)

    if a.driver:
        drv = [sys.executable, a.driver, '--log', log_path, '--result', result_path]
        if a.driver_arg:
            drv += shlex.split(a.driver_arg)
    else:
        drv = ['powershell', '-ExecutionPolicy', 'Bypass', '-File', a.ps1]
        if a.arg:
            drv += a.arg.split()

    rc, err, out = None, '', ''
    p = subprocess.Popen(drv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, encoding='utf-8', errors='replace')
    # 持续抽干驱动 stdout/stderr：否则管道缓冲区写满后驱动 print 阻塞，录制中途卡死
    _out_buf, _err_buf = [], []
    def _drain(stream, buf):
        try:
            for line in stream:
                buf.append(line)
        except Exception:
            pass
    _drain_threads = [threading.Thread(target=_drain, args=(p.stdout, _out_buf), daemon=True),
                      threading.Thread(target=_drain, args=(p.stderr, _err_buf), daemon=True)]
    for _t in _drain_threads:
        _t.start()
    t_start = time.time()
    while True:
        if abort['reason']:
            try:
                p.terminate()
            except Exception:
                pass
            break
        if p.poll() is not None:
            break
        if time.time() - t_start > a.timeout:
            try:
                p.kill()
            except Exception:
                pass
            rc = -1
            out = 'TIMEOUT'
            break
        time.sleep(0.3)
    try:
        p.wait(timeout=15)
        for _t in _drain_threads:
            _t.join(timeout=2)
        if rc != -1:
            out = ''.join(_out_buf)[-1500:]
        err = ''.join(_err_buf)[-800:]
        if rc is None:
            rc = p.returncode
    except Exception:
        pass

    time.sleep(a.post)
    stop.set()
    if th:
        th.join(timeout=3)
    now = int(time.time() * 1000)
    if cur_bad is not None:
        cur_bad[1] = now; bad.append(cur_bad)
    if cur_lost is not None:
        cur_lost[1] = now; lost.append(cur_lost)
    t1 = now

    try:
        ff.stdin.write(b'q'); ff.stdin.flush()
    except Exception:
        pass
    try:
        ff.wait(timeout=30)
    except Exception:
        ff.kill()

    side = {
        'out': a.out, 'rect': [x, y, w, h], 'fps': int(a.fps), 'hwnd': a.hwnd, 'pid': pid0,
        'target_file': a.target_file,
        'start_epoch_ms': t0, 'end_epoch_ms': t1, 'driver_rc': rc,
        'driver': a.driver or a.ps1, 'cursor_log': log_path, 'result': result_path,
        'driver_out': out, 'driver_err': err,
        'aborted': abort['reason'],
        'contaminated_ms': [[b[0], b[1]] for b in bad],
        'focus_lost_offscreen_ms': [[b[0], b[1]] for b in lost],
    }
    with open(os.path.splitext(a.out)[0] + '.sidecar.json', 'w', encoding='utf-8') as f:
        json.dump(side, f, ensure_ascii=False, indent=1)

    print('recorded', a.out, 'rc', rc, 'contaminated', len(bad), 'offscreen-focus', len(lost))
    if abort['reason']:
        print('!! 录制中止：%s（这段素材不可用，请删除）' % abort['reason'])
    for b in bad:
        print('  污染 %.2fs – %.2fs（相对录制起点）' % ((b[0] - t0) / 1000, (b[1] - t0) / 1000))
    for b in lost:
        print('  副屏抢焦点 %.2fs – %.2fs（未污染画面）' % ((b[0] - t0) / 1000, (b[1] - t0) / 1000))
    if err:
        print('stderr:', err)


if __name__ == '__main__':
    main()
