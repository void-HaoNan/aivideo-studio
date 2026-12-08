# -*- coding: utf-8 -*-
"""WGC 单窗口捕获：按 hwnd 抓目标窗口（被遮挡/移动也能抓），管道喂 ffmpeg 编码。
替代 gdigrab 全屏：无需目标置前铺满、无非目标入镜污染。需 windows-capture 库。
用法: python capture_wgc.py --hwnd <窗口句柄> --out <输出.mp4> [--fps 30]；stdin 写 q 停止。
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
    ff = None
    stop = threading.Event()
    capture = WindowsCapture(cursor_capture=a.cursor=="1", draw_border=False, window_hwnd=a.hwnd)

    # WGC 送帧率随显示器刷新率波动：全帧写入，ffmpeg 用墙钟时间戳对齐时长（勿按 -r 拉伸/节流丢帧）
    @capture.event
    def on_frame_arrived(frame: Frame, control: InternalCaptureControl):
        nonlocal ff
        try:
            if ff is None:
                w, h = frame.width, frame.height
                ff = subprocess.Popen(["ffmpeg","-v","error","-y",
                    "-use_wallclock_as_timestamps","1",
                    "-f","rawvideo","-pix_fmt","bgra","-s","%dx%d"%(w,h),"-i","-",
                    "-c:v","libx264","-preset","veryfast","-crf","18",
                    "-pix_fmt","yuv420p","-r",a.fps,"-movflags","+faststart",a.out], stdin=subprocess.PIPE)
            ff.stdin.write(frame.frame_buffer.tobytes())
        except Exception as ex:
            print("frame err", repr(ex), flush=True)
        if stop.is_set():
            control.stop()

    @capture.event
    def on_closed():
        if ff:
            try: ff.stdin.close(); ff.wait(timeout=30)
            except Exception: pass
        print("wgc closed", flush=True)

    def watch_stdin():
        try:
            while True:
                ch = sys.stdin.read(1)
                if ch in ("q",""):
                    stop.set(); break
        except Exception:
            stop.set()
    threading.Thread(target=watch_stdin, daemon=True).start()
    print("wgc start hwnd", a.hwnd, flush=True)
    capture.start()

if __name__ == "__main__":
    main()