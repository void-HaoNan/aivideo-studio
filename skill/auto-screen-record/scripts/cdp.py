# -*- coding: utf-8 -*-
"""浏览器控制：CDP 只用于读状态与取元素坐标；点击/键入一律走真实系统输入。

坐标：CDP 给的是视口坐标，需要换算成屏幕坐标。这里用一次「视口截图 vs 屏幕截图」
模板匹配做标定，比 screenX/outerHeight 公式可靠（最大化窗口有 8px 不可见边框）。
"""
import time
from playwright.sync_api import sync_playwright

FIND_BY_TEXT = """
([text, exact]) => {
  const want = text.trim();
  const all = Array.from(document.querySelectorAll('a,button,[role=button],[role=link]'));
  const hit = all.find(e => {
    if (e.offsetParent === null) return false;
    const t = (e.innerText || e.textContent || '').trim();
    return exact ? t === want : t.includes(want);
  });
  if (!hit) return null;
  hit.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
  const r = hit.getBoundingClientRect();
  const vis = r.top >= 0 && r.bottom <= window.innerHeight && r.left >= 0 && r.right <= window.innerWidth;
  return {vx: Math.round(r.left + r.width / 2), vy: Math.round(r.top + r.height / 2),
          w: Math.round(r.width), h: Math.round(r.height), vis: vis,
          text: (hit.innerText || '').trim().slice(0, 80), href: hit.href || ''};
}
"""


class Edge:
    def __init__(self, port=9222, download_dir=None):
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.connect_over_cdp('http://127.0.0.1:%d' % port)
        self.ctx = self.browser.contexts[0]
        self.vp = None      # 视口左上角的屏幕坐标 (x, y)
        self.vp_score = 0.0
        self._dl_session = None
        if download_dir:
            self.set_download_dir(download_dir)

    def set_download_dir(self, path):
        """让浏览器自己处理下载。

        默认情况下 Playwright 会把下载劫持到它的临时目录：Edge 的下载面板是空的、
        文件也不会落到 Downloads（之前「点了下载没反应」就是这个问题）。
        """
        try:
            sess = self.browser.new_browser_cdp_session()
            sess.send('Browser.setDownloadBehavior',
                      {'behavior': 'allow', 'downloadPath': path, 'eventsEnabled': True})
            self._dl_session = sess
            return True
        except Exception as ex:
            print('set_download_dir failed:', ex, flush=True)
            return False

    # ---------- 页面 ----------
    def pages(self):
        return list(self.ctx.pages)

    def page(self):
        """选当前真正显示的标签页（后台标签 visibilityState=hidden）。"""
        ps = self.pages()
        if not ps:
            raise RuntimeError('no page attached')
        vis = []
        for p in ps:
            try:
                st = p.evaluate('() => ({v: document.visibilityState, f: document.hasFocus()})')
            except Exception:
                continue
            if st.get('v') == 'visible':
                vis.append((p, st.get('f')))
        for p, f in vis:
            if f:
                return p
        if vis:
            return vis[0][0]
        for p in reversed(ps):
            try:
                if p.url and p.url != 'about:blank':
                    return p
            except Exception:
                continue
        return ps[-1]

    def info(self):
        p = self.page()
        return {'url': p.url, 'title': p.title()}

    def wait_url(self, substr, timeout=30.0):
        """等地址栏出现指定片段（避免刚按键还没跳转就判定）。"""
        deadline = time.time() + timeout
        last = {}
        while time.time() < deadline:
            try:
                last = self.info()
                if substr.lower() in (last['url'] or '').lower():
                    try:
                        self.page().wait_for_load_state('load', timeout=15000)
                    except Exception:
                        pass
                    time.sleep(0.5)
                    return self.info()
            except Exception:
                pass
            time.sleep(0.3)
        return last

    def wait_loaded(self, timeout=30000):
        p = self.page()
        p.wait_for_load_state('load', timeout=timeout)
        time.sleep(0.5)
        return self.info()

    # ---------- 标定 ----------
    def calibrate(self, bbox=(0, 0, 1920, 1080)):
        """用视口截图在屏幕截图里定位，得到视口左上角的屏幕坐标。"""
        import numpy as np, cv2
        from PIL import ImageGrab
        try:
            png = self.page().screenshot(type='png')
            vpimg = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
            scr = cv2.cvtColor(np.array(ImageGrab.grab(bbox=bbox)), cv2.COLOR_RGB2BGR)
            th = max(40, vpimg.shape[0] // 3)
            tpl = vpimg[0:th, :, :]
            res = cv2.matchTemplate(scr, tpl, cv2.TM_CCOEFF_NORMED)
            _, mx, _, loc = cv2.minMaxLoc(res)
            if mx >= 0.55:
                self.vp = (loc[0] + bbox[0], loc[1] + bbox[1])
                self.vp_score = float(mx)
                return self.vp
        except Exception as ex:
            print('calibrate failed:', ex, flush=True)
        # 兜底：screenX + 边框补偿
        try:
            g = self.page().evaluate(
                '() => ({sx: window.screenX, sy: window.screenY, ow: window.outerWidth,'
                ' oh: window.outerHeight, iw: window.innerWidth, ih: window.innerHeight})')
            self.vp = (int(g['sx'] + (g['ow'] - g['iw']) / 2), int(g['sy'] + g['oh'] - g['ih']))
            self.vp_score = 0.0
        except Exception:
            self.vp = (0, 0)
        return self.vp

    def to_screen(self, vx, vy):
        if not self.vp:
            self.calibrate()
        return int(round(self.vp[0] + vx)), int(round(self.vp[1] + vy))

    # ---------- 元素 ----------
    def find_text(self, text, exact=False, timeout=15.0, page=None, scroll=True):
        """返回 {'x','y'（屏幕坐标）, 'vx','vy'（视口坐标）, 'text','href'}；找不到 None。"""
        p = page or self.page()
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                r = p.evaluate(FIND_BY_TEXT, [text, exact])
            except Exception:
                r = None
            if r:
                # 平滑滚动会让第一次测量落在视口外，再量一次
                if not r.get('vis'):
                    time.sleep(0.35)
                    try:
                        r2 = p.evaluate(FIND_BY_TEXT, [text, exact])
                    except Exception:
                        r2 = None
                    if not r2 or not r2.get('vis'):
                        time.sleep(0.4)
                        continue
                    r = r2
                x, y = self.to_screen(r['vx'], r['vy'])
                r['x'], r['y'] = x, y
                return r
            time.sleep(0.4)
        return None

    def release_and_close(self):
        """恢复浏览器默认下载行为并断开 CDP 连接。

        实测：只要 CDP 连接还在，Edge 的下载面板就是空白的（下载被自动化接管），
        文件也不会按浏览器默认方式出现。所以真正点下载之前必须先断开。
        """
        try:
            sess = self.browser.new_browser_cdp_session()
            sess.send('Browser.setDownloadBehavior', {'behavior': 'default'})
        except Exception as ex:
            print('reset download behavior failed:', ex, flush=True)
        self.close()

    def close(self):
        try:
            self.browser.close()
        except Exception:
            pass
        try:
            self.pw.stop()
        except Exception:
            pass
