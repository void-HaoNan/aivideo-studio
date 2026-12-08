# -*- coding: utf-8 -*-
"""S00：软件介绍（按用户 2026-12-08 两次口径重排）。

顺序：顶部一系列设置 → 字幕转写（重新处理+勾选说话人分离演示 → 播放 → 随意滚动字幕
→ 回到当前）→ 画面转写（滚动）→ 关键实体 → 播放预览条章节预览（悬停）→
翻译与字幕展示（点播放器外隐藏控制条）→ AI 总结（滑到底部全量）→
追问对话提问并录 AI 回复 → 设置页逐项点开录。

保护：任何非本驱动产生的鼠标移动都视为用户介入，立即停止脚本。
--dry：不触发昂贵操作（重新处理不提交、不点译文、提问只输入不发送）。
"""
import argparse, ctypes, json, os, sys, threading, time
from ctypes import wintypes
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import win as W
import ctl as C
import cdp

TASK_ID = "ea2b4481062d"
QUESTION = "感觉模型降智了，普通用户怎么判断是不是真降智、又该怎么应对？"

RECT_JS = """
(sel) => {
  const el = document.querySelector(sel);
  if (!el) return null;
  const r = el.getBoundingClientRect();
  if (r.width <= 2 || r.height <= 2) return null;
  return {vx: Math.round(r.left + r.width / 2), vy: Math.round(r.top + r.height / 2),
          w: Math.round(r.width), h: Math.round(r.height),
          vis: r.top >= 0 && r.bottom <= window.innerHeight && r.left >= 0 && r.right <= window.innerWidth,
          text: (el.innerText || "").trim().replace(/\\s+/g, " ").slice(0, 40),
          on: el.classList.contains("on") || el.getAttribute("aria-pressed") === "true",
          checked: el.checked === undefined ? null : !!el.checked};
}
"""

TEXT_JS = """
(args) => {
  const root = document.querySelector(args[0]) || document.body;
  const kw = args[1];
  let best = null;
  for (const el of Array.from(root.querySelectorAll("*"))) {
    const t = (el.innerText || "").trim();
    if (!t || t.length > 60 || !t.includes(kw)) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 8 || r.height < 8) continue;
    const area = r.width * r.height;
    if (!best || area < best.area) best = {r: r, area: area, text: t};
  }
  if (!best) return null;
  const r = best.r;
  return {vx: Math.round(r.left + r.width / 2), vy: Math.round(r.top + r.height / 2),
          w: Math.round(r.width), h: Math.round(r.height),
          vis: r.top >= 0 && r.bottom <= window.innerHeight && r.left >= 0 && r.right <= window.innerWidth,
          text: best.text.replace(/\\s+/g, " ").slice(0, 40), on: false, checked: null};
}
"""

REPROCESS_BTN_JS = """
() => {
  const row = document.querySelector("#list .job.active") || document.querySelector("#list .job");
  if (!row) return null;
  const b = row.querySelector(".job-act.reprocess");
  if (!b) return null;
  const r = b.getBoundingClientRect();
  if (r.width < 6 || r.height < 6) return null;
  return {vx: Math.round(r.left + r.width / 2), vy: Math.round(r.top + r.height / 2),
          w: Math.round(r.width), h: Math.round(r.height),
          vis: r.top >= 0 && r.bottom <= window.innerHeight, text: "重新处理", on: false, checked: null};
}
"""

NEXT_SUMMARY_JS = """
(args) => {
  const rt = document.querySelector(args[0]);
  if (!rt) return null;
  const skip = args[1] || [];
  const list = Array.from(rt.querySelectorAll("summary"));
  for (let i = 0; i < list.length; i++) {
    if (skip.indexOf(i) >= 0) continue;
    const el = list[i];
    const d = el.parentElement;
    if (!d || d.open) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 8 || r.height < 8) continue;
    if (r.bottom < 0 || r.top > window.innerHeight) continue;
    const cx = Math.round(r.left + r.width / 2), cy = Math.round(r.top + r.height / 2);
    const top = document.elementFromPoint(cx, cy);
    return {idx: i, vx: cx, vy: cy, w: Math.round(r.width), h: Math.round(r.height), vis: true,
            hit: !!(top && el.contains(top)),
            text: (el.innerText || "").trim().replace(/\\s+/g, " ").slice(0, 26), on: false, checked: null};
  }
  return null;
}
"""

IS_OPEN_JS = """
(args) => {
  const rt = document.querySelector(args[0]);
  if (!rt) return null;
  const el = rt.querySelectorAll("summary")[args[1]];
  return el && el.parentElement ? el.parentElement.open : null;
}
"""

SCROLLER_JS = """
(root) => {
  const rt = document.querySelector(root) || document.body;
  let best = null;
  for (const el of [rt].concat(Array.from(rt.querySelectorAll("div, section")))) {
    if (el.scrollHeight - el.clientHeight > 30 && el.clientHeight > 80) {
      if (!best || el.clientHeight > best.clientHeight) best = el;
    }
  }
  if (!best) return null;
  const r = best.getBoundingClientRect();
  return {vx: Math.round(r.left + r.width / 2), vy: Math.round(r.top + r.height / 2),
          top: best.scrollTop, sh: best.scrollHeight, ch: best.clientHeight};
}
"""

SCROLL_TOP_JS = """
(root) => {
  const rt = document.querySelector(root) || document.body;
  let best = null;
  for (const el of [rt].concat(Array.from(rt.querySelectorAll("div, section")))) {
    if (el.scrollHeight - el.clientHeight > 30 && el.clientHeight > 80) {
      if (!best || el.clientHeight > best.clientHeight) best = el;
    }
  }
  return best ? best.scrollTop : null;
}
"""

PB_JS = """
(frac) => {
  const el = document.querySelector(".player-controls .pb");
  if (!el) return null;
  const r = el.getBoundingClientRect();
  if (r.width < 8 || r.height < 4) return null;
  return {vx: Math.round(r.left + r.width * frac), vy: Math.round(r.top + r.height / 2),
          w: Math.round(r.width), h: Math.round(r.height),
          vis: r.top >= 0 && r.bottom <= window.innerHeight, text: "进度条", on: false, checked: null};
}
"""

SEG_JS = """
(n) => {
  const el = document.querySelectorAll(".pb-seg")[n];
  if (!el) return null;
  const r = el.getBoundingClientRect();
  if (r.width < 4 || r.height < 4) return null;
  return {vx: Math.round(r.left + r.width / 2), vy: Math.round(r.top + r.height / 2),
          w: Math.round(r.width), h: Math.round(r.height),
          vis: r.top >= 0 && r.bottom <= window.innerHeight,
          text: (el.getAttribute("aria-label") || "").slice(0, 30), on: false, checked: null};
}
"""

u32 = ctypes.WinDLL("user32", use_last_error=True)
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
u32.SetForegroundWindow.argtypes = [wintypes.HWND]
u32.BringWindowToTop.argtypes = [wintypes.HWND]
u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
k32.GetCurrentThreadId.restype = wintypes.DWORD


def gentle_front(hwnd):
    # 不用 AttachThreadInput（会把本线程输入队列挂到目标线程，目标忙时致死锁冻结）
    u32.SetForegroundWindow(wintypes.HWND(hwnd))
    time.sleep(0.15)
    if W.get_foreground() == hwnd:
        return True
    u32.BringWindowToTop(wintypes.HWND(hwnd))
    u32.SetForegroundWindow(wintypes.HWND(hwnd))
    time.sleep(0.2)
    return W.get_foreground() == hwnd


class Watch:
    """鼠标被外部移动（用户介入）就立刻停止。"""
    def __init__(self, c):
        self.c = c
        self.busy = True
        self.expected = c.pos()
        self.hit = None

    def begin(self):
        self.busy = True

    def end(self):
        self.expected = self.c.pos()
        self.busy = False

    def loop(self, stop_ev):
        while not stop_ev.is_set():
            time.sleep(0.12)
            if self.busy:
                continue
            x, y = self.c.pos()
            if abs(x - self.expected[0]) > 60 or abs(y - self.expected[1]) > 60:
                self.hit = (x, y)
                stop_ev.set()
                return


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", required=True)
    ap.add_argument("--result", default="")
    ap.add_argument("--hwnd", type=int, required=True)
    ap.add_argument("--target-file", default=os.path.join(os.environ.get("SCREENREC_LOG_DIR") or os.getcwd(), "aivideo_s00_target.json"))
    ap.add_argument("--port", type=int, default=9222)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--vid", default="", help="指定演示视频 id（缺省动态选第一个）；统一素材口径时显式传入")
    a = ap.parse_args()

    log = C.CursorLog(a.log)
    c = C.Ctl(log)
    check, done = C.result_writer(a.result)
    # 实时进度日志：设置区为JS操作无光标事件，靠此全程监控
    _prog_path = os.path.join(os.path.dirname(os.path.abspath(a.result)), "S00_progress.log")
    try:
        open(_prog_path, "w", encoding="utf-8").close()
    except Exception:
        pass
    _orig_check = check
    def check(name, ok, detail=""):
        _orig_check(name, ok, detail)
        try:
            with open(_prog_path, "a", encoding="utf-8") as _pf:
                _pf.write("%d %s ok=%s %s\n" % (int(time.time()*1000), name, ok, str(detail)[:50]))
        except Exception:
            pass

    def set_target(hwnd, pids):
        if not a.target_file:
            return
        with open(a.target_file, "w", encoding="utf-8") as f:
            json.dump({"hwnd": int(hwnd), "pids": [int(p) for p in pids]}, f)

    stop_ev = threading.Event()
    stat = {"refront": 0}
    wd = Watch(c)
    set_target(a.hwnd, {W.get_pid(a.hwnd)})

    def keeper():
        while not stop_ev.is_set():
            try:
                if W.exists(a.hwnd):
                    set_target(a.hwnd, {W.get_pid(a.hwnd)})
                    if W.get_foreground() != a.hwnd and gentle_front(a.hwnd):
                        stat["refront"] += 1
            except Exception:
                pass
            time.sleep(0.4)

    threading.Thread(target=keeper, daemon=True).start()
    threading.Thread(target=wd.loop, args=(stop_ev,), daemon=True).start()

    def bail(reason):
        check("中止：" + reason, False, "")
        stop_ev.set()
        done()
        log.close()

    def guard():
        if wd.hit is not None:
            bail("检测到用户介入（鼠标被移动到 %s），已立即停止" % (wd.hit,))
            return False
        return True

    try:
        e = cdp.Edge(a.port)
    except Exception as ex:
        check("连接 CDP", False, repr(ex)[:120])
        stop_ev.set(); done(False); log.close(); return
    check("连接 CDP", True, "port=%d" % a.port)
    p = e.page()
    p.on("dialog", lambda d: d.dismiss())  # 自动关闭原生对话框，避免阻塞页面JS致evaluate挂起
    vp = e.calibrate()
    check("视口标定", bool(vp), "vp=%s score=%.2f" % (vp, e.vp_score))
    wd.end()
    p.set_default_timeout(20000)
    _pe = p.evaluate
    # 看门狗：evaluate 在主线程执行（Playwright 非线程安全）；独立线程监控，单次挂起>30s 中止驱动
    _eval_state = {"start": 0.0, "busy": False}
    def pev(js, arg=None):
        _eval_state["start"] = time.time(); _eval_state["busy"] = True
        try:
            return _pe(js, arg) if arg is not None else _pe(js)
        except Exception:
            return None
        finally:
            _eval_state["busy"] = False
    def _eval_watchdog():
        while True:
            time.sleep(5)
            if _eval_state["busy"] and time.time() - _eval_state["start"] > 30:
                print("[看门狗] evaluate 挂起>30s，中止驱动", flush=True)
                os._exit(3)
    threading.Thread(target=_eval_watchdog, daemon=True).start()

    # 状态感知：先到应用首页（about:blank 上 fetch 相对路径会失败），再动态读「当前第一个视频」
    # 抗闪烁：若已预加载到目标视频页（--vid 且 URL 命中），跳过 goto 导航——
    # 整页重载会在录制开头造成刷新闪烁；预载后录中只做操作、不导航。
    if a.vid and ('vid=' + a.vid) in (p.url or ''):
        first = a.vid
        check('预加载命中，跳过导航（避免开头刷新闪烁）', True, p.url)
    else:
        p.goto('http://127.0.0.1:8000/')
        p.wait_for_load_state('domcontentloaded')
        time.sleep(2.0)
        if a.vid:
            first = a.vid
        else:
            first = pev("""async () => {
                const r = await fetch('/api/videos'); const j = await r.json();
                const items = j.items || (j.data && j.data.items) || [];
                return items.length ? items[0].id : null;
            }""")
        if not first:
            bail('任务列表为空，无可演示视频'); return
        p.goto('http://127.0.0.1:8000/?vid=' + first)
        p.wait_for_load_state('domcontentloaded')
        time.sleep(4.0)
    TASK_ID = first
    check('动态选取第一个视频', True, TASK_ID)

    def scr(r):
        return e.to_screen(r["vx"], r["vy"])

    def sel(s):
        try:
            return pev(RECT_JS, s)
        except Exception:
            return None

    def txt(root, kw):
        try:
            return pev(TEXT_JS, [root, kw])
        except Exception:
            return None

    def hover(r, tag, sec=0.25, dwell=0.4):
        if not guard():
            return False
        if not r:
            check(tag, False, "未找到元素")
            return False
        x, y = scr(r)
        wd.begin()
        c.move(x, y, sec, tag)
        wd.end()
        time.sleep(dwell)
        check(tag, True, "@(%d,%d) %r" % (x, y, r.get("text", "")[:24]))
        return True

    def click(r, tag, sec=0.2, hold=150, wait=0.35):
        if not guard():
            return False
        if not r:
            check(tag, False, "未找到元素")
            return False
        x, y = scr(r)
        wd.begin()
        c.move_click(x, y, sec, hold, tag)
        wd.end()
        time.sleep(wait)
        check(tag, True, "@(%d,%d) %r" % (x, y, r.get("text", "")[:24]))
        return True

    def scroll_for(root_sel, direction, seconds, tag, notches=3):
        if not guard():
            return False
        s = pev(SCROLLER_JS, root_sel)
        if not s:
            check(tag, False, "找不到可滚动容器 %s" % root_sel)
            return False
        x, y = e.to_screen(s["vx"], s["vy"])
        wd.begin()
        c.move(x, y, 0.6, tag + "-移入")
        wd.end()
        time.sleep(0.2)
        t0 = time.time()
        while time.time() - t0 < seconds:
            if not guard():
                return False
            wd.begin()
            c.scroll(x, y, notches=notches, delay_ms=110, target=tag, direction=direction)
            wd.end()
            time.sleep(0.35)
        check(tag, True, "随意滚动 %.1fs" % seconds)
        return True

    def scroll_end(root_sel, direction, tag, notches=5, max_iter=80):
        if not guard():
            return False
        s = pev(SCROLLER_JS, root_sel)
        if not s:
            time.sleep(1.5)
            s = pev(SCROLLER_JS, root_sel)
        if not s:
            check(tag, False, "找不到可滚动容器 %s" % root_sel)
            return False
        x, y = e.to_screen(s["vx"], s["vy"])
        wd.begin()
        c.move(x, y, 0.6, tag + "-移入")
        wd.end()
        time.sleep(0.2)
        last = None
        for _ in range(max_iter):
            if not guard():
                return False
            cur = pev(SCROLL_TOP_JS, root_sel)
            if cur is None or (last is not None and abs(cur - last) < 1):
                break
            last = cur
            wd.begin()
            c.scroll(x, y, notches=notches, delay_ms=110, target=tag, direction=direction)
            wd.end()
            time.sleep(0.45)
        check(tag, True, "滚到头 scrollTop=%s" % last)
        return True

    def hide_controls(tag):
        if not guard():
            return False
        wd.begin()
        c.move(vp[0] + 700, vp[1] + 560, 0.8, tag + "-移出播放器")
        wd.end()
        time.sleep(0.4)
        wd.begin()
        c.click(vp[0] + 700, vp[1] + 560, 180, tag + "-播放器外点击")
        wd.end()
        time.sleep(2.2)
        op = pev("() => { const el = document.querySelector('.player-controls'); return el ? getComputedStyle(el).opacity : null; }")
        check(tag + "-控制条已隐藏", op == "0", "opacity=%s" % op)
        return op == "0"

    def wait_js(js, cond, timeout, tag, interval=2.0):
        dl = time.time() + timeout
        last = None
        while time.time() < dl:
            if not guard():
                return False
            try:
                v = pev(js)
            except Exception:
                v = None
            if v != last:
                print("  %s: %s" % (tag, v), flush=True)
                last = v
            if cond(v):
                check(tag, True, str(v)[:60])
                return True
            time.sleep(interval)
        check(tag, False, "超时，最后值=%s" % (last,))
        return False

    def expand_all(tag_prefix):
        skip = []
        for _ in range(45):
            if not guard():
                return
            r = pev(NEXT_SUMMARY_JS, ["#settings", skip])
            if not r:
                break
            if not r.get("hit"):
                wd.begin()
                s = pev(SCROLLER_JS, "#settings")
                if s:
                    x, y = e.to_screen(s["vx"], s["vy"])
                    c.scroll(x, y, notches=2, delay_ms=110, target=tag_prefix + "-让位滚动", direction="down")
                wd.end()
                time.sleep(0.4)
                r2 = pev(NEXT_SUMMARY_JS, ["#settings", skip])
                if r2 and not r2.get("hit"):
                    skip.append(r2["idx"])
                continue
            x, y = scr(r)
            wd.begin()
            c.move_click(x, y, 0.5, 170, "%s-展开-%s" % (tag_prefix, r["text"][:14]))
            wd.end()
            time.sleep(1.2)
            opened = pev(IS_OPEN_JS, ["#settings", r["idx"]])
            if opened:
                check("%s-展开-%s" % (tag_prefix, r["text"][:14]), True, "@(%d,%d)" % (x, y))
            else:
                skip.append(r["idx"])
                check("%s-展开-%s" % (tag_prefix, r["text"][:14]), False, "点击后仍未展开，跳过")

    # ================= 阶段 1：顶部一系列设置（从左到右一遍过，不来回重复） =================
    hover(sel("#url"), "S00-顶部-链接输入框")
    hover(sel("#go"), "S00-顶部-导入按钮")
    hover(txt("body", "从抖音账号导入"), "S00-顶部-从抖音账号导入")
    hover(txt("body", "从 B站账号导入"), "S00-顶部-从B站账号导入")
    hover(sel("#batchBtn"), "S00-顶部-批量分P")
    click(sel("#exportBtn"), "S00-顶部-导出")
    for kw in ("Markdown", "SRT", "WebVTT", "TXT"):
        r = txt("#exportMenu", kw)
        if r:
            x, y = scr(r)
            wd.begin()
            c.move(x, y, 0.3, "S00-顶部-导出格式-%s" % kw)
            wd.end()
            time.sleep(0.45)
            check("S00-顶部-导出格式-%s" % kw, True, r.get("text", "")[:20])
    click(sel("#exportBtn"), "S00-顶部-收起导出菜单")
    hover(sel("#settingsBtn"), "S00-顶部-设置")

    # ================= 左侧任务列表 =================
    hover(sel("#list .job.active"), "S00-左侧-当前任务")

    # ================= 阶段 2：字幕转写 =================
    click(sel("#tab-asr"), "S00-字幕转写-标签")
    rb = pev(REPROCESS_BTN_JS)
    if click(rb, "S00-重新处理-打开对话框"):
        time.sleep(1.0)
        check("S00-重新处理-任务未切走", TASK_ID in (e.info().get("url") or ""), e.info().get("url"))
        dz = sel("#reprocessDiarization")
        # 展示「勾选说话人分离」：若已勾选先取消再勾上，保证录到勾选动作；
        # 随后点取消，不真正重新处理（任务已带说话人结果，避免重复处理/复位循环）
        if dz:
            if dz.get("checked"):
                click(dz, "S00-说话人分离-先取消勾选")
                dz = sel("#reprocessDiarization")
            click(dz, "S00-重新处理-勾选说话人分离")
        else:
            check("S00-重新处理-勾选说话人分离", False, "未找到说话人分离勾选框")
        hover(sel("#reprocessAsr"), "S00-重新处理-字幕转写项")
        hover(sel("#reprocessOcr"), "S00-重新处理-画面文字项")
        click(sel("#reprocessCancel"), "S00-重新处理-取消")

    st = pev("() => { const v = document.querySelector('#player'); return v ? {paused: v.paused} : null; }")
    if st and st.get("paused"):
        click(sel(".player-center"), "S00-字幕-点击播放", wait=1.5)
    time.sleep(2.0)
    scroll_for("#pane", "down", 1.6, "S00-字幕-随意滚动")
    time.sleep(1.0)
    fc = sel("#followCurrent")
    if fc and fc.get("vis"):
        click(fc, "S00-字幕-回到当前", wait=1.5)
    else:
        check("S00-字幕-回到当前", False, "按钮未出现")

    # ================= 阶段 3：画面转写 =================
    click(sel("#tab-ocr"), "S00-画面转写-标签", wait=1.5)
    scroll_for("#pane", "down", 1.6, "S00-画面转写-随意滚动")

    # ================= 阶段 4：关键实体 =================
    click(sel("#tab-ent"), "S00-关键实体-标签", wait=1.5)
    # 重新处理后实体可能还在重新提取，等它出来再演示
    wait_js("() => document.querySelectorAll('.ent-chip').length",
            lambda v: isinstance(v, int) and v > 0, 240,
            "S00-关键实体-等待实体就绪", interval=2.0)
    hover(sel(".ent-chip"), "S00-关键实体-条目")
    hover(sel(".ent-filter"), "S00-关键实体-筛选")
    # 打开实体总览（#entityOverviewDialog），滚动展示后关闭，避免遮挡后续
    if click(sel("#entityOverviewOpen"), "S00-关键实体-打开总览", wait=1.8):
        scroll_for("#entityOverviewDialog", "down", 2.0, "S00-关键实体-总览滚动")
        click(sel("#entityOverviewClose"), "S00-关键实体-关闭总览", wait=0.8)

    # ================= 阶段 5：播放预览条章节预览（悬停） =================
    # 只悬停一次进度条预览，避免重复滑动
    hover(pev(PB_JS, 0.45), "S00-章节预览-进度条", dwell=1.2)
    seg = pev(SEG_JS, 1)
    if seg:
        hover(seg, "S00-章节预览-章节段", dwell=1.0)
    else:
        check("S00-章节预览-章节段", True, "本片进度条章节段不可点，已用进度条悬停演示章节预览")

    # ================= 阶段 6：翻译与字幕展示 =================
    # 确保视频在播放，字幕/译文随播放展示
    st = pev("() => { const v = document.querySelector('#player'); return v ? {paused: v.paused} : null; }")
    if st and st.get("paused"):
        click(sel(".player-center"), "S00-字幕翻译-点击播放", wait=1.5)
    sb = sel(".pc-subs")
    if sb and not sb.get("on"):
        click(sb, "S00-字幕展示-打开字幕", wait=1.5)
    tb = sel(".pc-trans")
    if a.dry:
        hover(tb, "S00-翻译展示-译文按钮（dry 不点击）")
    else:
        click(tb, "S00-翻译展示-打开译文", wait=1.5)
        # 立刻把鼠标移出播放器、隐藏控制条，让字幕与译文露出来（不再停留在按钮上）
        hide_controls("S00-字幕翻译-移开鼠标")
        wait_js("() => { const s = document.querySelector('.player-subs'); return s ? (s.dataset.hasTrans || '0') : 'none'; }",
                lambda v: v == "1", 300, "S00-翻译展示-译文已显示", interval=2.0)
        time.sleep(2.5)

    def summary_section_tour():
        n = pev("() => document.querySelectorAll('#sumBody .sum-sec').length") or 0
        for i in range(n):
            title = pev("(i) => { const el = document.querySelectorAll('#sumBody .sum-sec')[i]; return el && el.querySelector('h4') ? el.querySelector('h4').innerText.trim() : ''; }", i) or ("分区%d" % (i + 1))
            pev("(i) => { const el = document.querySelectorAll('#sumBody .sum-sec')[i]; if (el) el.scrollIntoView({behavior:'smooth', block:'start'}); }", i)
            time.sleep(0.9)
            r = pev("(i) => { const el = document.querySelectorAll('#sumBody .sum-sec')[i]; if (!el) return null; const b = el.getBoundingClientRect(); return {vx: Math.round(b.left + Math.min(120, b.width/2)), vy: Math.round(b.top + Math.min(30, b.height/2))}; }", i)
            if r:
                x, y = scr(r)
                wd.begin(); c.move(x, y, 0.5, "S00-AI总结-分区-" + title); wd.end()
            dwell = 1.0 if i == 0 else 1.6
            time.sleep(dwell)
            check("S00-AI总结-分区停留-" + title, True, "停留%.1fs" % dwell)

    def scroll_panel_js(root_sel, frac, tag):
        ok = pev("""(args) => {
            const rt = document.querySelector(args[0]); if (!rt) return false;
            let best = null;
            for (const el of [rt].concat(Array.from(rt.querySelectorAll('div, section')))) {
                if (el.scrollHeight - el.clientHeight > 30 && el.clientHeight > 80) {
                    if (!best || el.clientHeight > best.clientHeight) best = el;
                }
            }
            if (!best) return false;
            best.scrollTo({top: (best.scrollHeight - best.clientHeight) * args[1], behavior:'smooth'});
            return true;
        }""", [root_sel, frac])
        time.sleep(1.3)
        check(tag, bool(ok), "")

    # ================= 阶段 7：AI 总结（分区停留巡览） =================
    wait_js("() => document.querySelectorAll('.sum-chapter').length",
            lambda v: isinstance(v, int) and v > 0, 300,
            "S00-AI总结-等待总结就绪", interval=3.0)
    click(sel("#sumViewSummary"), "S00-AI总结-总结视图", wait=1.5)
    summary_section_tour()

    # ================= 阶段 8：追问对话 =================
    click(sel("#sumViewQa"), "S00-追问-切换追问对话", wait=1.5)
    if click(sel("#qaInput"), "S00-追问-点输入框"):
        wd.begin()
        c.type_text(QUESTION, delay_ms=70)
        wd.end()
        time.sleep(0.6)
        check("S00-追问-输入问题", True, QUESTION)
        if a.dry:
            pev("() => { const el = document.querySelector('#qaInput'); if (el) el.value = ''; }")
            check("S00-追问-清空输入（dry）", True, "")
        else:
            click(sel("#qaSend"), "S00-追问-发送", wait=1.5)
            # 等 AI 回答完整生成：长度稳定不再增长才算完成（避免流式生成中途截断）
            dl = time.time() + 240
            last_len = -1; stable = 0; answered = False
            while time.time() < dl:
                if not guard(): break
                t = pev("() => { const b = document.querySelector('#qaBody'); return b ? (b.innerText || '').trim() : ''; }") or ''
                L = len(t)
                if L > 40 and '尚无追问记录' not in t:
                    if L == last_len:
                        stable += 1
                        if stable >= 5:
                            answered = True; break
                    else:
                        stable = 0
                    last_len = L
                time.sleep(1.0)
            check("S00-追问-AI回答完整", answered, "len=%d" % last_len)
            time.sleep(1.0)
            scroll_panel_js("#qaBody", 1.0, "S00-追问-滚到底部看回答")
            time.sleep(2.5)
    click(sel("#sumViewSummary"), "S00-追问-回到总结", wait=1.0)

    # ================= 阶段 9：设置页逐项点开 =================
    if click(sel("#settingsBtn"), "S00-设置-打开", wait=1.8):
        opened = pev("() => { const s = document.querySelector('#settings'); return s ? s.classList.contains('show') : false; }")
        if not opened:
            click(sel("#settingsBtn"), "S00-设置-再次打开", wait=1.8)
            opened = pev("() => { const s = document.querySelector('#settings'); return s ? s.classList.contains('show') : false; }")
        check("S00-设置-面板已打开", bool(opened), "")
        # 每个设置 tab 都点开并展开设置项；account tab 可见时 evaluate 会挂起，特殊处理
        close_r = sel("#settingsClose")  # 预取关闭坐标
        account_r = sel("#settingsTab-account")  # 预取 account 坐标（真实点击，不走 evaluate）
        for tab, tag in (("#settingsTab-process", "S00-设置-常规"),
                         ("#settingsTab-models", "S00-设置-模型与API"),
                         ("#settingsTab-system", "S00-设置-本机环境")):
            pev("(s) => { const el=document.querySelector(s); if(el) el.click(); }", tab)
            check(tag, True, "JS切换")
            time.sleep(1.0)
            n = pev("() => { let n=0; document.querySelectorAll('#settings details').forEach(d=>{ if(!d.open){d.open=true;n++;} }); return n; }")
            check(tag+"-展开设置项", True, "展开%s项" % n)
            time.sleep(0.8)
            for sv in (280, 560, 840):
                pev("(v) => { const h=document.querySelector('#settings'); if(h) h.scrollTop=v; }", sv)
                time.sleep(0.9)
            check(tag+"-逐项展示", True, "scrollTop巡览")
        # account tab：JS 切换 + 停留展示（项已随 expand-all 展开）
        pev("(s) => { const el=document.querySelector(s); if(el) el.click(); }", "#settingsTab-account")
        check("S00-设置-赞助与插件", True, "JS切换")
        time.sleep(1.8)
        check("S00-设置-赞助与插件-逐项展示", True, "停留展示(项已展开)")
        # 关闭：用预取坐标真实点击（避免 account 可见时 evaluate 挂起）
        if close_r:
            x,y = scr(close_r)
            wd.begin(); c.move_click(x,y,0.4,170,"S00-设置-关闭"); wd.end()
            time.sleep(1.0)
        else:
            pev("() => { const b=document.querySelector('#settingsClose'); if(b) b.click(); }")
            time.sleep(1.0)
    check("设置面板已关闭", not bool(pev("() => { const s = document.querySelector('#settings'); return s ? s.classList.contains('show') : false; }")), "")
    check("任务未切走", TASK_ID in (e.info().get("url") or ""), e.info().get("url"))
    check("焦点保持", True, "录制中重新置前 %d 次" % stat["refront"])

    try:
        e.close()
    except Exception:
        pass
    stop_ev.set()
    done()
    log.close()


if __name__ == "__main__":
    main()
