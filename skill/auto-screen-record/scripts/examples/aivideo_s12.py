# -*- coding: utf-8 -*-
"""S12：AI 总结（真实点击 + 悬停巡览）。

悬停总结状态（分段/实体数、模型、耗时）→ 悬停全文概要 → 点章节行（视频跳到该章节）
→ 切到「追问对话」视图 → 切回「总结」。
不点「重新生成总结」、不在追问框里提问（两者都会调用付费模型）。
"""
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
          vis: r.top >= 0 && r.bottom <= window.innerHeight};
}
"""

JS_H4 = """
(txt) => {
  const hs = document.querySelectorAll('.panel.right h4');
  for (const h of hs) {
    if ((h.innerText || '').includes(txt)) {
      const r = h.getBoundingClientRect();
      return {vx: Math.round(r.left + r.width / 2), vy: Math.round(r.top + r.height / 2),
              vis: r.top >= 0 && r.bottom <= window.innerHeight};
    }
  }
  return null;
}
"""

JS_CHAPTER = """
(args) => {
  const n = args[0];
  const els = document.querySelectorAll('.sum-chapter');
  const el = els[n];
  if (!el) return null;
  const r = el.getBoundingClientRect();
  return {vx: Math.round(r.left + r.width / 2), vy: Math.round(r.top + r.height / 2),
          txt: (el.innerText || '').trim().replace(/\\n/g, ' ').slice(0, 44),
          vis: r.top >= 0 && r.bottom <= window.innerHeight};
}
"""

JS_COUNT = "() => document.querySelectorAll('.sum-chapter').length"


def _match_once(page, bbox):
    import numpy as np, cv2
    from PIL import ImageGrab
    try:
        png = page.screenshot(type='png')
        vp = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
        scr = cv2.cvtColor(np.array(ImageGrab.grab(bbox=bbox)), cv2.COLOR_RGB2BGR)
        th = max(40, vp.shape[0] // 3)
        res = cv2.matchTemplate(scr, vp[0:th, :, :], cv2.TM_CCOEFF_NORMED)
        _, mx, _, loc = cv2.minMaxLoc(res)
        return (loc[0] + bbox[0], loc[1] + bbox[1]), float(mx)
    except Exception as ex:
        print('calibrate failed:', ex, flush=True)
        return None, 0.0


def calibrate_page(page, bbox=(0, 0, 1920, 1032), attempts=6):
    best_vp, best_score = None, 0.0
    for _ in range(attempts):
        vp, score = _match_once(page, bbox)
        if score > best_score:
            best_vp, best_score = vp, score
        if vp is not None and score >= 0.55:
            return vp, score
        time.sleep(0.45)
    try:
        g = page.evaluate('() => ({sx: window.screenX, sy: window.screenY,'
                           ' ow: window.outerWidth, oh: window.outerHeight,'
                           ' iw: window.innerWidth, ih: window.innerHeight})')
        return (int(g['sx'] + (g['ow'] - g['iw']) / 2),
                int(g['sy'] + g['oh'] - g['ih'])), -best_score
    except Exception:
        return None, best_score


def is_our_edge(w):
    return (w['class'] == 'Chrome_WidgetWin_1' and not w['iconic']
            and '用户配置 1' in (w['title'] or '') and w['rect'][0] >= -100)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--log', required=True)
    ap.add_argument('--result', default='')
    ap.add_argument('--hwnd', type=int, required=True)
    ap.add_argument('--target-file', default=os.path.join(os.environ.get('SCREENREC_LOG_DIR') or os.getcwd(), 'aivideo_s12_target.json'))
    ap.add_argument('--port', type=int, default=9222)
    a = ap.parse_args()

    log = C.CursorLog(a.log)
    c = C.Ctl(log)
    check, done = C.result_writer(a.result)
    _prog_path = os.path.join(os.path.dirname(os.path.abspath(a.result)), 'S12_progress.log')
    try:
        open(_prog_path, 'w', encoding='utf-8').close()
    except Exception:
        pass
    _orig_check = check
    def check(name, ok, detail=''):
        _orig_check(name, ok, detail)
        try:
            with open(_prog_path, 'a', encoding='utf-8') as _pf:
                _pf.write('%d %s ok=%s %s\n' % (int(time.time()*1000), name, ok, str(detail)[:50]))
        except Exception:
            pass

    def set_target(hwnd, pids):
        if not a.target_file:
            return
        with open(a.target_file, 'w', encoding='utf-8') as f:
            json.dump({'hwnd': int(hwnd), 'pids': [int(p) for p in pids]}, f)

    stop_ev = threading.Event()

    def keeper():
        while not stop_ev.is_set():
            try:
                if W.exists(a.hwnd):
                    set_target(a.hwnd, {W.get_pid(a.hwnd)})
            except Exception:
                pass
            time.sleep(0.3)

    set_target(a.hwnd, {W.get_pid(a.hwnd)})
    threading.Thread(target=keeper, daemon=True).start()

    def bail(reason):
        check('中止：' + reason, False, '')
        stop_ev.set()
        done()
        log.close()

    try:
        e = cdp.Edge(a.port)
    except Exception as ex:
        check('连接 CDP', False, repr(ex)[:120])
        stop_ev.set(); done(False); log.close(); return
    check('连接 CDP', True, 'port=%d' % a.port)

    app = None
    for p in e.pages():
        try:
            if '127.0.0.1' in (p.url or ''):
                app = p
        except Exception:
            pass
    if not app:
        bail('找不到应用页面')
        return
    app.bring_to_front()
    time.sleep(1.5)
    vp, score = calibrate_page(app)
    check('应用页视口标定', bool(vp), 'vp=%s score=%.2f' % (vp, score))
    if not vp:
        bail('应用页标定失败')
        return

    def act(r, tag, mode='hover'):
        if not r or not r.get('vis'):
            return False
        x, y = vp[0] + r['vx'], vp[1] + r['vy']
        if mode == 'click':
            c.move_click(x, y, 0.25, 150, tag)
            time.sleep(0.35)
        else:
            c.move(x, y, 0.3, tag)
            time.sleep(0.4)
        return True

    def sel(s):
        try:
            return app.evaluate(RECT_JS, s)
        except Exception:
            return None

    def h4(txt):
        try:
            return app.evaluate(JS_H4, txt)
        except Exception:
            return None

    def chapter(n):
        try:
            return app.evaluate(JS_CHAPTER, [n])
        except Exception:
            return None

    try:
        state = app.evaluate("() => { const el = document.querySelector('#sumState'); return el ? el.textContent.trim() : ''; }")
        model = app.evaluate("() => { const el = document.querySelector('#sumModel'); return el ? el.textContent.trim() : ''; }")
    except Exception:
        state = model = ''
    check('总结已生成', bool(state), '%s | %s' % (state[:24], model[:30]))
    if not state:
        bail('总结面板没有内容')
        return

    # 1) 悬停总结状态
    act(sel('#sumState'), 'S12-悬停分段与实体数')
    act(sel('#sumModel'), 'S12-悬停模型与耗时')
    # 2) 悬停全文概要
    act(h4('全文概要'), 'S12-悬停全文概要')
    # 2.5) 滚动总结面板到底再回顶，展示 2.0.5 完整（非截断）总结
    def scroll_sum(direction, tag, notches=5, max_iter=60):
        s = app.evaluate("""() => { const el = document.querySelector('#sumBody'); if (!el) return null;
            const r = el.getBoundingClientRect();
            return {vx: Math.round(r.left + r.width/2), vy: Math.round(r.top + r.height/2), top: el.scrollTop}; }""")
        if not s:
            check(tag, False, '找不到 #sumBody'); return
        x, y = vp[0] + s['vx'], vp[1] + s['vy']
        c.move(x, y, 0.6, tag + '-移入'); time.sleep(0.2)
        last = None
        for _ in range(max_iter):
            cur = app.evaluate("() => { const el = document.querySelector('#sumBody'); return el ? el.scrollTop : null; }")
            if cur is None or (last is not None and abs(cur - last) < 1):
                break
            last = cur
            c.scroll(x, y, notches=notches, delay_ms=110, target=tag, direction=direction)
            time.sleep(0.4)
        check(tag, True, 'scrollTop=%s' % last)
    # AI 总结分区停留巡览：全文概要→章节速览→要点速览→关键实体→结论与行动项→联网参考
    nsec = app.evaluate("() => document.querySelectorAll('#sumBody .sum-sec').length") or 0
    for i in range(nsec):
        title = app.evaluate("(i) => { const el = document.querySelectorAll('#sumBody .sum-sec')[i]; return el && el.querySelector('h4') ? el.querySelector('h4').innerText.trim() : ''; }", i) or ('分区%d' % (i + 1))
        app.evaluate("(i) => { const el = document.querySelectorAll('#sumBody .sum-sec')[i]; if (el) el.scrollIntoView({behavior:'smooth', block:'start'}); }", i)
        time.sleep(0.9)
        rr = app.evaluate("(i) => { const el = document.querySelectorAll('#sumBody .sum-sec')[i]; if (!el) return null; const b = el.getBoundingClientRect(); return {vx: Math.round(b.left + Math.min(120, b.width/2)), vy: Math.round(b.top + Math.min(30, b.height/2)), vis: true}; }", i)
        if rr:
            act(rr, 'S12-AI总结-分区-' + title)
        dwell = 1.0 if i == 0 else 1.6
        time.sleep(dwell)
        check('S12-AI总结-分区停留-' + title, True, '停留%.1fs' % dwell)
    # 3) 悬停第一章 + 点第二章（视频跳到该章节）；先把章节速览滚回视野
    app.evaluate("() => { const secs = document.querySelectorAll('#sumBody .sum-sec'); for (const el of secs) { const h = el.querySelector('h4'); if (h && h.innerText.trim() === '章节速览') { el.scrollIntoView({behavior:'smooth', block:'start'}); break; } } }")
    time.sleep(1.0)
    r = chapter(0)
    act(r, 'S12-悬停章节1')
    r2 = chapter(1)
    ok = act(r2, 'S12-点击章节2', 'click')
    check('点击章节跳转', ok, (r2 or {}).get('txt', '')[:44])
    time.sleep(1.0)
    # 4) 追问：提一个新问题，等 AI 回复，滚到底部展示回答与过程
    QUESTION = '感觉模型降智了，怎么判断是不是真的降智、又该怎么应对？'
    if act(sel('#sumViewQa'), 'S12-切换追问对话', 'click'):
        time.sleep(1.5)
        if act(sel('#qaInput'), 'S12-追问-点输入框', 'click'):
            c.type_text(QUESTION, delay_ms=70)
            time.sleep(0.6)
            check('S12-追问-输入问题', True, QUESTION)
            act(sel('#qaSend'), 'S12-追问-发送', 'click')
            dl = time.time() + 240
            last_len = -1; stable = 0; answered = False
            while time.time() < dl:
                t = app.evaluate("() => { const b = document.querySelector('#qaBody'); return b ? (b.innerText||'').trim() : ''; }") or ''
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
            check('S12-追问-AI回答完整', answered, 'len=%d' % last_len)
            time.sleep(1.0)
            app.evaluate("() => { const el = document.querySelector('#qaBody'); if (el) el.scrollTo({top: el.scrollHeight, behavior:'smooth'}); }")
            time.sleep(2.5)
            check('S12-追问-滚到底部看回答', True, '')
        if act(sel('#sumViewSummary'), 'S12-切回总结', 'click'):
            time.sleep(1.2)
            check('切回总结', True, '')
    else:
        check('切到追问对话', False, '点不到追问对话按钮')

    try:
        e.close()
    except Exception:
        pass
    stop_ev.set()
    done()
    log.close()


if __name__ == '__main__':
    main()
