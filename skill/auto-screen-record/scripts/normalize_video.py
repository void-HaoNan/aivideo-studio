# -*- coding: utf-8 -*-
"""把 VFR 录屏规整成 30fps 恒定帧率（掉帧处补上一帧），可选修复「整页空白」的单帧闪烁。

背景：gdigrab 抓屏达不到 30fps 时 ffmpeg 会丢帧，产物是 VFR；
而 annotate.py 按 i/fps 推算每帧墙钟时间，VFR 下会越走越偏。
规整成 CFR 后，帧 i 与 start + i/30 严格对应，标注逻辑即为正确。

用法：normalize_video.py --video <mp4> [--fix-blank] [--region y0,y1,x0,x1]
"""
import argparse, json, math, os, shutil, subprocess, sys
import cv2
import numpy as np


def probe_pts(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "frame=pts_time", "-of", "csv=p=0", path],
                       capture_output=True, text=True)
    pts = []
    for line in p.stdout.splitlines():
        t = line.split(",")[0].strip()
        if t:
            try:
                pts.append(float(t))
            except ValueError:
                pass
    return pts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--fix-blank", action="store_true")
    ap.add_argument("--region", default="110,1020,0,1900")
    ap.add_argument("--backup-dir", default="")
    ap.add_argument("--fps", type=int, default=30)
    a = ap.parse_args()
    y0, y1, x0, x1 = [int(v) for v in a.region.split(",")]
    pts = probe_pts(a.video)
    if len(pts) < 2:
        raise SystemExit("PTS 解析失败")

    cap = cv2.VideoCapture(a.video)
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

    # 第 1 遍：量页面区域的标准差，找出「持续空白」的起点（应用退出后的空页面不算闪烁）
    stds = []
    while True:
        ok, f = cap.read()
        if not ok:
            break
        stds.append(float(np.std(f[y0:y1, x0:x1])))
    cap.release()
    n = len(stds)
    if n != len(pts):
        print("警告：解码帧数 %d 与 PTS 数 %d 不一致" % (n, len(pts)), flush=True)

    sustained = None
    for i in range(0, n - 15):
        if all(s < 20 for s in stds[i:i + 15]):
            sustained = i
            break
    limit = sustained if sustained is not None else n
    med = float(np.median(stds[:limit])) if limit > 0 else 0.0
    thr = 0.5 * med
    blank = set()
    if a.fix_blank:
        if med < 25.0:
            print("页面区域方差偏低（median=%.1f），跳过空白帧修复以免误伤正常画面" % med, flush=True)
        else:
            cand = [i for i in range(limit) if stds[i] < thr]
            runs = []
            for i in cand:
                if runs and i == runs[-1][-1] + 1:
                    runs[-1].append(i)
                else:
                    runs.append([i])
            for run in runs:
                if len(run) <= 2:          # 只修孤立闪烁，连续空白属于正常状态
                    blank.update(run)
            print("空白候选 %d 帧，其中孤立（<=2 帧）%d 帧纳入修复" % (len(cand), len(blank)), flush=True)

    dur = pts[-1] + 1.0 / a.fps
    n_out = int(round(dur * a.fps))
    gaps = sum(1 for i in range(1, len(pts)) if pts[i] - pts[i - 1] > 0.04)
    print("源帧 %d  时长 %.3fs  掉帧 %d  输出帧 %d  空白帧 %d  持续空白起点 %s"
          % (n, dur, gaps, n_out, len(blank), sustained), flush=True)

    tmp = os.path.splitext(a.video)[0] + ".norm.tmp.mp4"
    ff = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
                           "-s", "%dx%d" % (w, h), "-framerate", str(a.fps), "-i", "-",
                           "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                           "-pix_fmt", "yuv420p", "-movflags", "+faststart", tmp],
                          stdin=subprocess.PIPE)

    cap = cv2.VideoCapture(a.video)
    j = 0
    last_good = None
    fixed = 0
    for k in range(n):
        ok, f = cap.read()
        if not ok:
            break
        if k in blank:
            if last_good is not None:
                use = last_good
                fixed += 1
            else:
                use = f
        else:
            use = f
            if k < limit:
                last_good = f
        t0 = pts[k]
        t1 = pts[k + 1] if k + 1 < len(pts) else pts[k] + 1.0 / a.fps
        js = 0 if k == 0 else max(j, int(math.ceil(t0 * a.fps - 1e-6)))
        je = min(n_out, int(math.ceil(t1 * a.fps - 1e-6)))
        for _ in range(js, je):
            ff.stdin.write(use.tobytes())
            j += 1
    while j < n_out and last_good is not None:
        ff.stdin.write(last_good.tobytes())
        j += 1
    cap.release()
    ff.stdin.close()
    rc = ff.wait()
    if rc != 0:
        raise SystemExit("ffmpeg 编码失败 rc=%d" % rc)

    base = os.path.splitext(os.path.basename(a.video))[0]
    bdir = a.backup_dir or os.environ.get("SCREENREC_LOG_DIR") or os.path.dirname(os.path.abspath(a.video))
    os.makedirs(bdir, exist_ok=True)
    bak = os.path.join(bdir, base + ".原始VFR.mp4")
    if not os.path.exists(bak):
        shutil.copy2(a.video, bak)
    os.replace(tmp, a.video)

    side_path = os.path.splitext(a.video)[0] + ".sidecar.json"
    if os.path.exists(side_path):
        side = json.load(open(side_path, encoding="utf-8"))
        side["normalized"] = {
            "to_cfr_fps": a.fps,
            "source_frames": n,
            "output_frames": n_out,
            "dropped_frames_filled": gaps,
            "blank_frames_repaired": fixed,
            "blank_region": [y0, y1, x0, x1],
            "backup": bak,
            "note": "原片为 VFR（gdigrab 掉帧），已规整为 30fps 恒定帧率；标注按 i/30 推算墙钟时间才准确",
        }
        with open(side_path, "w", encoding="utf-8") as fh:
            json.dump(side, fh, ensure_ascii=False, indent=1)

    print("完成：%s  输出帧 %d  修复空白帧 %d  备份 %s" % (a.video, n_out, fixed, bak), flush=True)


if __name__ == "__main__":
    main()
