# -*- coding: utf-8 -*-
"""标注工具：把录屏 + 光标日志变成可交付的标注素材。
产出：
  <名>.坐标.csv / .json   每帧：帧号 / 时间戳 / 墙钟 / 光标 x,y（帧内坐标）/ 动作 / 目标
  <名>.标注版.mp4          左上角 HUD + 光标十字准星与坐标气泡
  <名>.标注帧/*.jpg        每个动作点的关键帧，叠加时间戳/坐标/动作/目标框
  <名>.camera.json         跟随鼠标的镜头数据 {t, scale, cx, cy}
  <名>.区域截图/*.png      每个动作点的重点区域截图
  <名>.回放/*.mp4          以该区域放大回放 2.5 秒
"""
import argparse, csv, json, os, subprocess, sys
import numpy as np, cv2
sys.stdout.reconfigure(encoding='utf-8')

def save_image(path, img, params=None, ext='.jpg'):
    """用 imencode + Python 写文件。

    本机实测：cv2.imwrite 写 D 盘路径（含 ASCII 名）会静默返回 False，
    导致「标注帧」「区域截图」两个目录一直是空的；imencode + open() 正常，
    且能正确处理中文路径。
    """
    ok, buf = cv2.imencode(ext, img, params or [])
    if not ok:
        print('WARN imencode 失败: %s' % path)
        return False
    with open(path, 'wb') as f:
        f.write(buf.tobytes())
    return True


def load_log(path):
    ev = []
    if not os.path.exists(path):
        return ev
    for line in open(path, encoding='utf-8', errors='replace'):
        line = line.strip()
        if not line:
            continue
        try:
            ev.append(json.loads(line))
        except Exception:
            pass
    ev.sort(key=lambda e: e['t'])
    return ev

def frame_pos(ev, t_ms, ox, oy):
    """t_ms 时刻的光标位置（帧内坐标）与最近动作"""
    if not ev:
        return None
    cur = None
    for e in ev:
        if e['t'] <= t_ms:
            cur = e
        else:
            break
    if cur is None:
        cur = ev[0]
    return cur['x'] - ox, cur['y'] - oy, cur.get('a', ''), cur.get('target', '')

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--video', required=True)
    ap.add_argument('--log', required=True)
    ap.add_argument('--out', required=True, help='输出基名（不含扩展名）')
    ap.add_argument('--zoom', type=float, default=2.0)
    ap.add_argument('--hold', type=float, default=1.2, help='动作后保持放大的秒数')
    ap.add_argument('--lead', type=float, default=0.4, help='动作前多久开始推近')
    ap.add_argument('--hover-points', action='store_true',
                    help='把「移动到新目标」的到达时刻也当成动作点（悬停巡览类素材用）')
    a = ap.parse_args()
    side = json.load(open(os.path.splitext(a.video)[0] + '.sidecar.json', encoding='utf-8'))
    fps = side['fps']; ox, oy = side['rect'][0], side['rect'][1]
    start = side['start_epoch_ms']
    ev = load_log(a.log)
    p = subprocess.run(['ffprobe','-v','error','-select_streams','v:0','-show_entries',
                        'stream=width,height,nb_frames','-of','csv=p=0',a.video],
                       capture_output=True, text=True)
    w, h, nfr = [int(x) for x in p.stdout.strip().split(',')[:3]]
    print('video', w, h, nfr, 'frames; log events', len(ev))

    # ---------- 1) 每帧坐标 ----------
    rows = []
    for i in range(nfr):
        t_ms = start + int(i * 1000.0 / fps)
        fp = frame_pos(ev, t_ms, ox, oy)
        if fp:
            x, y, act, tgt = fp
        else:
            x, y, act, tgt = -1, -1, '', ''
        rows.append({'帧号': i, '时间戳秒': round(i / fps, 3), '墙钟ms': t_ms,
                     '光标x': x, '光标y': y, '动作': act, '目标': tgt})
    with open(a.out + '.坐标.csv', 'w', encoding='utf-8-sig', newline='') as fh:
        wr = csv.DictWriter(fh, fieldnames=list(rows[0].keys())); wr.writeheader(); wr.writerows(rows)
    json.dump({'video': os.path.basename(a.video), 'fps': fps, 'frames': nfr,
               'rect': side['rect'], 'start_epoch_ms': start, 'rows': rows},
              open(a.out + '.坐标.json', 'w', encoding='utf-8'), ensure_ascii=False)
    print('per-frame rows', len(rows))

    # ---------- 2) 动作点 ----------
    acts = [e for e in ev if e.get('a') in ('down', 'up', 'scroll')]
    if a.hover_points:
        # 悬停巡览：每个目标取「最后一次移动到它」的时刻作为到达点
        last_by_target = {}
        for e in ev:
            if e.get('a') == 'move' and e.get('target'):
                last_by_target[e['target']] = e
        acts = acts + list(last_by_target.values())
        acts.sort(key=lambda e: e['t'])
    # 合并同一次点击的 down/up
    points = []
    for e in acts:
        if e['a'] == 'up' and points and points[-1]['a'] == 'down' and \
           abs(points[-1]['t'] - e['t']) < 600:
            points[-1]['t_end'] = e['t']
            continue
        points.append({'t': e['t'], 'a': e['a'], 'x': e['x'] - ox, 'y': e['y'] - oy,
                       'target': e.get('target', ''), 't_end': e['t']})
    print('action points', len(points))

    # ---------- 3) 镜头数据 ----------
    cam = [{'t': 0.0, 'scale': 1.0, 'cx': w / 2, 'cy': h / 2}]
    for p_ in points:
        ts = max(0.0, (p_['t'] - start) / 1000.0)
        te = (p_['t_end'] - start) / 1000.0
        cx, cy = p_['x'], p_['y']
        cam.append({'t': round(max(0.0, ts - a.lead), 3), 'scale': 1.0, 'cx': w / 2, 'cy': h / 2})
        cam.append({'t': round(ts, 3), 'scale': a.zoom, 'cx': cx, 'cy': cy})
        cam.append({'t': round(te + a.hold, 3), 'scale': a.zoom, 'cx': cx, 'cy': cy})
        cam.append({'t': round(te + a.hold + 0.5, 3), 'scale': 1.0, 'cx': w / 2, 'cy': h / 2})
    cam.sort(key=lambda c: c['t'])
    json.dump({'zoom': a.zoom, 'lead': a.lead, 'hold': a.hold, 'frame': [w, h],
               'keyframes': cam}, open(a.out + '.camera.json', 'w', encoding='utf-8'),
              ensure_ascii=False, indent=1)
    print('camera keyframes', len(cam))

    # ---------- 4) 标注版视频（HUD） ----------
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    cap = cv2.VideoCapture(a.video)
    enc = subprocess.Popen(['ffmpeg','-v','error','-y','-f','rawvideo','-pix_fmt','bgr24',
                            '-s','%dx%d' % (w, h), '-r', str(fps), '-i','-',
                            '-c:v','libx264','-preset','veryfast','-crf','18',
                            '-pix_fmt','yuv420p','-movflags','+faststart', a.out + '.标注版.mp4'],
                           stdin=subprocess.PIPE)
    i = 0
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        r = rows[i] if i < len(rows) else None
        if r and r['光标x'] >= 0:
            x, y = int(r['光标x']), int(r['光标y'])
            cv2.line(fr, (max(0, x - 40), y), (min(w - 1, x + 40), y), (0, 220, 255), 1)
            cv2.line(fr, (x, max(0, y - 40)), (x, min(h - 1, y + 40)), (0, 220, 255), 1)
            cv2.circle(fr, (x, y), 9, (0, 220, 255), 2)
            cv2.putText(fr, '(%d,%d)' % (x, y), (min(w - 130, x + 14), max(24, y - 12)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 220, 255), 2, cv2.LINE_AA)
        hud = 'frame %05d  t=%.3fs  cursor=(%s,%s)  %s  %s' % (
            i, i / fps, r['光标x'] if r else '?', r['光标y'] if r else '?',
            r['动作'] if r else '', r['目标'] if r else '')
        cv2.rectangle(fr, (0, 0), (w, 34), (0, 0, 0), -1)
        cv2.putText(fr, hud, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.62, (255, 255, 255), 1, cv2.LINE_AA)
        enc.stdin.write(fr.tobytes())
        i += 1
    enc.stdin.close(); enc.wait(); cap.release()
    print('annotated video frames', i)

    # ---------- 5) 关键帧标注图 + 区域截图 + 回放 ----------
    # 重跑前清空这三个目录：否则上一次的旧动作点会和新结果混在一起
    # （实测 S05 第二次跑出 23 个动作点，目录里却留了 27 个文件）。
    for sub in ('.标注帧', '.区域截图', '.回放'):
        d = a.out + sub
        if os.path.isdir(d):
            for f in os.listdir(d):
                try:
                    os.remove(os.path.join(d, f))
                except Exception as ex:
                    print('skip old file', f, ex)
    os.makedirs(a.out + '.标注帧', exist_ok=True)
    os.makedirs(a.out + '.区域截图', exist_ok=True)
    os.makedirs(a.out + '.回放', exist_ok=True)
    cap = cv2.VideoCapture(a.video)
    meta = []
    for k, p_ in enumerate(points, 1):
        ts = max(0.0, (p_['t'] - start) / 1000.0)
        fi = min(nfr - 1, int(ts * fps))
        cap.set(cv2.CAP_PROP_POS_FRAMES, fi)
        ok, fr = cap.read()
        if not ok:
            continue
        x, y = int(p_['x']), int(p_['y'])
        ann = fr.copy()
        cv2.circle(ann, (x, y), 26, (0, 220, 255), 3)
        cv2.rectangle(ann, (0, 0), (w, 46), (0, 0, 0), -1)
        cv2.putText(ann, '#%02d  t=%.3fs  frame=%d  cursor=(%d,%d)  action=%s  target=%s' % (
            k, ts, fi, x, y, p_['a'], p_['target']), (10, 30),
            cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2, cv2.LINE_AA)
        save_image(os.path.join(a.out + '.标注帧', 'a%02d_t%06.2f.jpg' % (k, ts)), ann,
                   [cv2.IMWRITE_JPEG_QUALITY, 90], '.jpg')
        # 区域截图：以光标为中心的 960x540 窗口
        rw, rh = 960, 540
        rx = max(0, min(w - rw, x - rw // 2)); ry = max(0, min(h - rh, y - rh // 2))
        save_image(os.path.join(a.out + '.区域截图', 'shot%02d_t%06.2f.png' % (k, ts)),
                   fr[ry:ry + rh, rx:rx + rw], [cv2.IMWRITE_PNG_COMPRESSION, 6], '.png')
        meta.append({'序号': k, '时间戳秒': round(ts, 3), '帧号': fi,
                     '光标': [x, y], '动作': p_['a'], '目标': p_['target'],
                     '区域矩形': [rx, ry, rw, rh]})
        # 回放：从该时刻起 2.5 秒，裁到该区域并放大到 1920x1080
        out = os.path.join(a.out + '.回放', 'replay%02d_t%06.2f.mp4' % (k, ts))
        subprocess.run(['ffmpeg','-v','error','-y','-ss',str(ts),'-t','2.5','-i',a.video,
                        '-vf','crop=%d:%d:%d:%d,scale=1920:1080' % (rw, rh, rx, ry),
                        '-c:v','libx264','-preset','veryfast','-crf','18','-pix_fmt','yuv420p',
                        '-movflags','+faststart', out], capture_output=True)
    cap.release()
    json.dump(meta, open(a.out + '.区域截图.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('action shots', len(meta))

if __name__ == '__main__':
    main()