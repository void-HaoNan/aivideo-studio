# -*- coding: utf-8 -*-
"""S05：主界面功能区巡览（顶部面板→左侧任务→中间播放器→功能tab→右侧AI面板）。只悬停巡览，不付费。"""
import argparse, json, os, sys, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import win as W
import ctl as C
import cdp

RECT_JS = """
(sel) => {
  const el = document.querySelector(sel);
  if (!el) return null;
  const r = el.getBoundingClientRect();
  if (r.width <= 1 || r.height <= 1) return null;
  return {vx: Math.round(r.left + r.width / 2), vy: Math.round(r.top + r.height / 2),
          vis: r.top >= 0 && r.bottom <= window.innerHeight, text:(el.innerText||"").trim().slice(0,20)};
}
"""

TEXT_JS = """
(kw) => {
  const all = Array.from(document.querySelectorAll("a,button,[role=button]"));
  const hit = all.find(e => e.offsetParent !== null && (e.innerText||"").trim().includes(kw));
  if (!hit) return null;
  const r = hit.getBoundingClientRect();
  return {vx: Math.round(r.left + r.width / 2), vy: Math.round(r.top + r.height / 2),
          vis: r.top >= 0 && r.bottom <= window.innerHeight, text:(hit.innerText||"").trim().slice(0,20)};
}
"""

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", required=True)
    ap.add_argument("--result", default="")
    ap.add_argument("--hwnd", type=int, required=True)
    ap.add_argument("--target-file", default=os.path.join(os.environ.get("SCREENREC_LOG_DIR") or os.getcwd(), "aivideo_s05_target.json"))
    ap.add_argument("--port", type=int, default=9222)
    a = ap.parse_args()
    log = C.CursorLog(a.log); c = C.Ctl(log)
    check, done = C.result_writer(a.result)
    _prog = os.path.join(os.path.dirname(os.path.abspath(a.result)), "S05_progress.log")
    try: open(_prog, "w", encoding="utf-8").close()
    except Exception: pass
    _oc = check
    def check(name, ok, detail=""):
        _oc(name, ok, detail)
        try:
            with open(_prog, "a", encoding="utf-8") as f: f.write("%d %s ok=%s %s\n" % (int(time.time()*1000), name, ok, str(detail)[:50]))
        except Exception: pass
    def set_target(h, pids):
        if a.target_file:
            with open(a.target_file, "w", encoding="utf-8") as f: json.dump({"hwnd": int(h), "pids": [int(p) for p in pids]}, f)
    stop_ev = threading.Event()
    def keeper():
        while not stop_ev.is_set():
            try:
                if W.exists(a.hwnd): set_target(a.hwnd, {W.get_pid(a.hwnd)})
            except Exception: pass
            time.sleep(0.3)
    set_target(a.hwnd, {W.get_pid(a.hwnd)})
    threading.Thread(target=keeper, daemon=True).start()
    try: e = cdp.Edge(a.port)
    except Exception as ex:
        check("连接 CDP", False, repr(ex)[:120]); stop_ev.set(); done(False); log.close(); return
    check("连接 CDP", True, "port=%d" % a.port)
    app = None
    for p in e.pages():
        try:
            if "127.0.0.1" in (p.url or ""): app = p
        except Exception: pass
    if not app:
        check("找应用页", False, ""); stop_ev.set(); done(); log.close(); return
    app.bring_to_front(); time.sleep(1.0)
    vp = e.calibrate()
    check("视口标定", bool(vp), "vp=%s" % (vp,))
    def sel(s):
        try: return app.evaluate(RECT_JS, s)
        except Exception: return None
    def txt(kw):
        try: return app.evaluate(TEXT_JS, kw)
        except Exception: return None
    def hover(r, tag, dwell=0.8):
        if not r or not r.get("vis"):
            check(tag, False, "未找到/不可见"); return False
        x, y = vp[0]+r["vx"], vp[1]+r["vy"]
        c.move(x, y, 0.3, tag); time.sleep(dwell)
        check(tag, True, r.get("text","")[:20]); return True
    # 顶部面板（左→右一遍过）
    hover(sel("#url"), "S05-顶部-链接输入框")
    hover(sel("#go"), "S05-顶部-导入按钮")
    hover(txt("从抖音账号导入"), "S05-顶部-抖音导入")
    hover(txt("从 B站账号导入"), "S05-顶部-B站导入")
    hover(sel("#batchBtn"), "S05-顶部-批量分P")
    hover(sel("#exportBtn"), "S05-顶部-导出")
    hover(sel("#settingsBtn"), "S05-顶部-设置")
    # 左侧任务列表
    hover(sel("#list .job.active"), "S05-左侧-当前任务", dwell=1.2)
    # 中间播放器
    hover(sel("#player"), "S05-中间-播放器", dwell=1.2)
    # 功能 tab
    hover(sel("#tab-asr"), "S05-功能-字幕转写tab")
    hover(sel("#tab-ocr"), "S05-功能-画面转写tab")
    hover(sel("#tab-ent"), "S05-功能-关键实体tab")
    # 右侧 AI 面板
    hover(sel(".panel.right h4"), "S05-右侧-AI总结面板", dwell=1.2)
    try: e.close()
    except Exception: pass
    stop_ev.set(); done(); log.close()

if __name__ == "__main__":
    main()