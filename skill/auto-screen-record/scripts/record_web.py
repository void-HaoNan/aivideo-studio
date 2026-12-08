# -*- coding: utf-8 -*-
"""Web 路径录制器：Playwright 一体化（context 隔离 + 内置录屏 + 光标 overlay + locator 驱动）。

替代 gdigrab+SendInput 全屏抓屏：直接录浏览器视口，天然无"非目标入镜"污染、无 gdigrab 光标闪烁。
驱动用 Playwright page（getByRole/getByText/自动等待），由 agent 按 driver-guide 现写，提供 run(page, args)。

用法:
  python record_web.py --url <目标URL> --out <视频目录> --driver <web驱动.py> [--driver-arg "..."]
                       [--width 1920 --height 1032] [--profile <独立Profile>] [--headless 0]
产出: <视频目录>/<随机>.webm（context 关闭时收尾），可 ffmpeg 转 mp4。
"""
import argparse, importlib.util, os, shlex, sys, time
from playwright.sync_api import sync_playwright

CURSOR_JS = """
(() => {
  if (window.__demoCursor) return;
  const c = document.createElement("div");
  c.id = "__demoCursor";
  c.style.cssText = "position:fixed;z-index:2147483647;width:18px;height:18px;margin:-9px 0 0 -9px;border-radius:50%;background:rgba(255,80,0,.85);border:2px solid #fff;pointer-events:none;box-shadow:0 0 6px rgba(0,0,0,.5);transition:transform .05s;left:-100px;top:-100px;";
  document.documentElement.appendChild(c);
  window.__demoCursor = c;
  const move = (x,y) => { c.style.left = x+"px"; c.style.top = y+"px"; };
  document.addEventListener("mousemove", e => move(e.clientX, e.clientY), true);
  document.addEventListener("mousedown", () => { c.style.transform="scale(.7)"; }, true);
  document.addEventListener("mouseup", () => { c.style.transform="scale(1)"; }, true);
})();
"""

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--out", required=True, help="视频输出目录")
    ap.add_argument("--driver", required=True, help="web 驱动 .py，提供 run(page, args)")
    ap.add_argument("--driver-arg", default="")
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--height", type=int, default=1032)
    ap.add_argument("--profile", default="", help="独立持久化 Profile（隐私隔离）；缺省用临时 context")
    ap.add_argument("--headless", default="0")
    ap.add_argument("--pre", type=float, default=1.0)
    ap.add_argument("--post", type=float, default=2.0)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    drv_args = shlex.split(a.driver_arg)

    with sync_playwright() as pw:
        if a.profile:
            ctx = pw.chromium.launch_persistent_context(
                a.profile, channel="msedge", headless=a.headless=="1",
                viewport={"width":a.width,"height":a.height},
                record_video_dir=a.out, record_video_size={"width":a.width,"height":a.height},
                args=["--disable-blink-features=AutomationControlled"])
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            browser = None
        else:
            browser = pw.chromium.launch(channel="msedge", headless=a.headless=="1",
                args=["--disable-blink-features=AutomationControlled"])
            ctx = browser.new_context(viewport={"width":a.width,"height":a.height},
                record_video_dir=a.out, record_video_size={"width":a.width,"height":a.height})
            page = ctx.new_page()
        ctx.add_init_script(CURSOR_JS)
        page.goto(a.url)
        try: page.wait_for_load_state("domcontentloaded", timeout=30000)
        except Exception: pass
        page.evaluate(CURSOR_JS)
        time.sleep(a.pre)
        # 载入并运行 web 驱动
        spec = importlib.util.spec_from_file_location("web_driver", a.driver)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        rc = 0
        try:
            if hasattr(mod, "run"):
                mod.run(page, drv_args)
            else:
                print("驱动缺少 run(page, args)", flush=True); rc = 2
        except Exception as ex:
            print("驱动异常:", repr(ex), flush=True); rc = 1
        time.sleep(a.post)
        video = page.video
        ctx.close()
        if browser: browser.close()
        if video:
            print("VIDEO", video.path(), flush=True)
        print("record_web rc", rc, flush=True)

if __name__ == "__main__":
    main()