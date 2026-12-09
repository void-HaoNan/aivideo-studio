# -*- coding: utf-8 -*-
"""WGC 单窗口捕获：按 hwnd 抓目标窗口（被遮挡/移动也能抓），管道喂 ffmpeg 编码。
替代 gdigrab 全屏：无需目标置前铺满、无非目标入镜污染。需 windows-capture 库。

关键：WGC 只在内容变化时送帧，静止段会丢帧→时长缩短/光标错位。故用「持帧恒速发送」：
回调只更新最新帧，独立发送线程按目标 fps 恒定写帧（静止时补上一帧），保证连续 CFR、时长≈墙钟。
用法: python capture_wgc.py --hwnd <句柄> --out <输出.mp4> [--fps 30]；stdin 写 q 停止。
"""
import argparse, subprocess, sys, threading, time
from windows_capture import WindowsCapture, Frame, InternalCaptureControl

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hwnd", type=int, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--fps", default="30")
    ap.add_argument("--cursor", default="1")
    a = ap.parse_args()
    fps = max(1.0, float(a.fps))
    stop = threading.Event()
    lock = threading.Lock()
    latest = {"buf": None, "w": 0, "h": 0}
    ctl = {"c": None}
    capture = WindowsCapture(cursor_capture=a.cursor == "1", draw_border=False, window_hwnd=a.hwnd)

    @capture.event
    def on_frame_arrived(frame: Frame, control: InternalCaptureControl):
        ctl["c"] = control
        try:
            buf = frame.frame_buffer.tobytes()
            with lock:
                latest["buf"] = buf; latest["w"] = frame.width; latest["h"] = frame.height
        except Exception as ex:
            print("frame err", repr(ex), flush=True)
        if stop.is_set():
            control.stop()

    @capture.event
    def on_closed():
        stop.set()
        print("wgc closed", flush=True)

    def sender():
        interval = 1.0 / fps
        while not stop.is_set():
            with lock:
                have = latest["buf"] is not None
            if have:
                break
            time.sleep(0.01)
        if stop.is_set():
            return
        with lock:
            w, h = latest["w"], latest["h"]
        ff = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgra",
            "-s", "%dx%d" % (w, h), "-r", a.fps, "-i", "-", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "18", "-pix_fmt", "yuv420p", "-r", a.fps, "-movflags", "+faststart", a.out], stdin=subprocess.PIPE)
        expect = w * h * 4
        next_t = time.time()
        try:
            while not stop.is_set():
                with lock:
                    buf = latest["buf"]
                if buf is not None and len(buf) == expect:  # 窗口尺寸变化则跳过该帧，防错位
                    ff.stdin.write(buf)
                next_t += interval
                d = next_t - time.time()
                if d > 0:
                    time.sleep(d)
                elif d < -interval:
                    next_t = time.time()
        except Exception as ex:
            print("sender err", repr(ex), flush=True)
        finally:
            try:
                ff.stdin.close(); ff.wait(timeout=30)
            except Exception:
                try: ff.kill()
                except Exception: pass
        print("wgc sender done", flush=True)

    def watch_stdin():
        try:
            while True:
                ch = sys.stdin.read(1)
                if ch in ("q", ""):
                    stop.set(); break
        except Exception:
            stop.set()

    threading.Thread(target=watch_stdin, daemon=True).start()
    st = threading.Thread(target=sender, daemon=False)
    st.start()
    print("wgc start hwnd", a.hwnd, flush=True)
    capture.start()  # 后台捕获线程
    st.join()        # 等发送线程收尾（ffmpeg flush）
    try:
        if ctl["c"] is not None:
            ctl["c"].stop()
    except Exception:
        pass

if __name__ == "__main__":
    main()
