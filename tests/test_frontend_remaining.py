# -*- coding: utf-8 -*-
"""剩余前端审计项的行为契约。

覆盖：设置背景 inert 与焦点恢复、字幕/OCR/搜索/章节行键盘可操作、
320px 控制条不溢出、空简介不占位、手动重总结同步实体链接与右侧实体、
loadSummary 不重置本次译文/字幕开关、主视频失败可重试、摘要轮询超时可操作、
新轮次完整清理（实体链接轮询 / 译文缓存 / 阶段历史）、倍率不串任务。

行为场景复用 test_frontend_v2 的 Node vm 夹具；不联网、不读写真实数据。
"""
import json
import os
import re
import subprocess
import tempfile
import unittest

from tests.test_frontend_v2 import (
    APP_JS, BASE_SETTINGS, FIXTURE_ITEMS, NODE, ROOT, V2_HARNESS,
)

with open(APP_JS, encoding="utf-8") as _file:
    JS = _file.read()
with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as _file:
    CSS = _file.read()
with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as _file:
    HTML = _file.read()

RP_SCENARIOS_JS = r"""
const rpTranslateData = count => {
  const segments = [];
  for (let i = 0; i < count; i++) {
    segments.push({idx: i, start: i, end: i + 1, text: 'line ' + i, speaker: null});
  }
  return {
    video: {id: 'v1', status: 'done', tags: [], ocr_status: 'skipped',
            vision_status: 'skipped'},
    segments, speakers: [], ocr: [], visual: [], llm_entities: []
  };
};
const rpTranslateUi = () => {
  const trans = v2q('.player-controls .pc-trans');
  return {
    toast: v2q('#toast') ? v2q('#toast').textContent : '',
    toastClass: v2q('#toast') ? v2q('#toast').className : '',
    loading: trans.classList.contains('loading'),
    busy: trans.getAttribute('aria-busy'),
    tip: trans.getAttribute('data-tip'),
    pressed: trans.getAttribute('aria-pressed'),
    poll: intervalSpecs().includes(2000),
    translations: Object.keys(translateState.items || {}).length,
    paneTrans: [...document.querySelectorAll('#pane .txt-trans')].map(el => el.textContent)
  };
};
const rpTranslatePosts = () => v2details()
  .filter(row => row.method === 'POST' && row.url.indexOf('/translate') >= 0).length;

globalThis.__v2scenarios = Object.assign(globalThis.__v2scenarios || {}, {
  async rp_settings_inert() {
    await v2flush(120);
    const trigger = v2q('#settingsBtn');
    trigger.focus();
    trigger.onclick();
    await v2flush(120);
    const header = v2q('header'), main = v2q('main'), banner = v2q('#banner');
    const panel = v2q('#settings');
    const snapshot = () => ({
      headerInert: header.hasAttribute('inert'),
      mainInert: main.hasAttribute('inert'),
      bannerInert: banner.hasAttribute('inert'),
      headerHidden: header.getAttribute('aria-hidden'),
      settingsInert: panel.hasAttribute('inert'),
      settingsShown: panel.classList.contains('show')
    });
    const opened = snapshot();
    v2q('#settingsClose').onclick();
    await v2flush(20);
    return {
      opened,
      closed: snapshot(),
      focusRestored: document.activeElement === trigger
    };
  },

  async rp_rows_keyboard() {
    await v2flush(120);
    const data = {
      video: {id: 'v1', status: 'done', video_path: 'v1.mp4', tags: [],
              ocr_status: 'ok', vision_status: 'skipped'},
      segments: [{idx: 0, start: 12, end: 14, text: '键盘字幕'}],
      speakers: [],
      ocr: [{start: 21, text: '键盘画面文字', frame: 'f_00001.jpg'}],
      visual: [],
      llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    player.duration = 100;
    render();
    await v2flush(20);
    const info = el => el ? {
      tag: el.tagName,
      role: el.getAttribute('role'),
      tabindex: el.getAttribute('tabindex')
    } : null;
    const press = (el, key) => v2fire(el, 'keydown',
      {key, target: el, preventDefault() {}});

    const trow = v2q('#pane .row');
    const transcript = info(trow);
    press(trow, 'Enter');
    const transcriptTime = player.currentTime;

    const tabs = [...document.querySelectorAll('#tabs .tab')];
    const ocrTab = tabs.find(tab => tab.dataset.tab === 'ocr');
    switchTab(ocrTab);
    await v2flush(20);
    const orow = v2q('#pane .row');
    const ocr = info(orow);
    press(orow, ' ');
    const ocrTime = player.currentTime;
    player.paused = false;
    v2fire(document, 'keydown', {key: ' ', target: orow, preventDefault() {}});
    const globalSpaceIgnored = player.paused === false;

    const asrTab = tabs.find(tab => tab.dataset.tab === 'asr');
    switchTab(asrTab);
    v2q('#search').value = '键盘字幕';
    await doSearch();
    await v2flush(20);
    const srow = v2q('#pane .search-row');
    const search = info(srow);
    press(srow, 'Enter');
    const searchTime = player.currentTime;

    // 章节行：必须是原生 button，点击能跳到章节起点
    globalThis.__app.set({summary: {
      id: 's1', status: 'done', overview: '总结',
      chapters: [{title: '第一章', summary: '章节', t: 40, score: 80}]
    }});
    renderSummary();
    await v2flush(20);
    const sumChapter = v2q('#sumBody .sum-chapter');
    const sumChapterInfo = info(sumChapter);
    press(sumChapter, ' ');
    const sumChapterTime = player.currentTime;
    const chapter = v2q('.pb-seg');
    const chapterInfo = chapter ? {
      tag: chapter.tagName,
      type: chapter.getAttribute('type'),
      aria: chapter.getAttribute('aria-label')
    } : null;
    const bubble = v2q('.pb');
    if (chapter) {
      v2fire(bubble, 'click', {target: chapter, preventDefault() {}, stopPropagation() {}});
    }
    const chapterTime = player.currentTime;
    return {transcript, transcriptTime, ocr, ocrTime, globalSpaceIgnored,
            search, searchTime, sumChapter: sumChapterInfo, sumChapterTime,
            chapter: chapterInfo, chapterTime};
  },

  async rp_manual_summary_entity_links() {
    await v2flush(120);
    const data = {
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'skipped',
              vision_status: 'skipped'},
      segments: [], speakers: [], ocr: [], visual: [],
      llm_entities: [{type: 'person', name: '旧人物', t: 0}]
    };
    globalThis.__app.set({
      current: 'v1', data, tab: 'ent', searchActive: false,
      summary: {id: 's1', status: 'done', overview: '旧总结',
                entities: [{type: 'person', name: '旧人物', t: 0}]}
    });
    render(); renderSummary();
    await v2flush(20);
    await v2q('#sumRefresh').onclick();
    await v2flush(200);
    const link = v2q('#pane .ent-link');
    const summaryLink = v2q('#sumBody .ent-link');
    return {
      overview: v2q('#sumBody').textContent,
      entities: __app.peek().data.llm_entities,
      pane: v2q('#pane').textContent,
      linkHref: link ? link.getAttribute('href') : null,
      summaryLinkHref: summaryLink ? summaryLink.getAttribute('href') : null,
      linkRequests: v2records().filter(url => url.indexOf('/entity-links') >= 0)
    };
  },

  async rp_load_summary_keeps_toggles() {
    await v2flush(120);
    const data = {
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'skipped',
              vision_status: 'skipped'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    await v2flush(20);
    const subs = v2q('.player-controls .pc-subs');
    const trans = v2q('.player-controls .pc-trans');
    await subs.onclick();
    await trans.onclick();
    await v2flush(100);
    const before = {
      subs: subs.getAttribute('aria-pressed'),
      trans: trans.getAttribute('aria-pressed')
    };
    await __app.fns.loadSummary();
    await v2flush(100);
    return {
      before,
      after: {
        subs: subs.getAttribute('aria-pressed'),
        trans: trans.getAttribute('aria-pressed')
      }
    };
  },

  async rp_translate_subs_linkage() {
    await v2flush(120);
    const data = {
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'skipped',
              vision_status: 'skipped'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    await v2flush(20);
    const subs = v2q('.player-controls .pc-subs');
    const trans = v2q('.player-controls .pc-trans');
    const snap = () => ({
      trans: trans.getAttribute('aria-pressed'),
      subs: subs.getAttribute('aria-pressed')
    });
    const initial = snap();
    await trans.onclick();
    await v2flush(50);
    const translated = snap();
    await subs.onclick();
    await v2flush(20);
    const subsClosed = snap();
    await subs.onclick();
    await v2flush(20);
    const subsReopened = snap();
    await trans.onclick();
    await v2flush(20);
    const translateClosed = snap();
    return {initial, translated, subsClosed, subsReopened, translateClosed};
  },

  async rp_player_error_retry() {
    await v2flush(120);
    const data = {
      video: {id: 'v1', status: 'done', video_path: 'v1.mp4', tags: [],
              ocr_status: 'skipped', vision_status: 'skipped'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    showPlayerPh(null);
    v2fire(player, 'error', {target: player});
    const broken = {
      phHidden: v2q('#playerPh').hidden,
      text: v2q('#playerPhText').textContent,
      retryHidden: v2q('#playerRetry').hidden,
      retryText: v2q('#playerRetry').textContent
    };
    v2q('#playerRetry').onclick();
    const retried = {
      src: player.src,
      phHidden: v2q('#playerPh').hidden,
      text: v2q('#playerPhText').textContent,
      retryHidden: v2q('#playerRetry').hidden
    };
    v2fire(player, 'loadeddata', {target: player});
    return {broken, retried, loaded: {phHidden: v2q('#playerPh').hidden}};
  },

  async rp_summary_timeout() {
    await v2flush(120);
    const data = {
      video: {id: 'v1', status: 'processing', tags: [], ocr_status: 'skipped',
              vision_status: 'skipped'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    await __app.fns.loadSummary();
    await v2flush(20);
    const before = {body: v2q('#sumBody').textContent};
    for (let i = 0; i < 65; i++) {
      tickIntervals();
      await v2flush(4);
    }
    return {
      before,
      body: v2q('#sumBody').textContent,
      model: v2q('#sumModel').textContent,
      phase: __app.peek().summaryPhase,
      elapsedHidden: v2q('#sumElapsed').hidden,
      intervals: intervalSpecs()
    };
  },

  async rp_round_cleanup() {
    await v2flush(120);
    const data = {
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'skipped',
              vision_status: 'skipped'},
      segments: [{idx: 0, start: 0, end: 1, text: '旧字幕'}],
      speakers: [], ocr: [], visual: [],
      llm_entities: [{type: 'person', name: '旧人物', t: 0}]
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    const trans = v2q('.player-controls .pc-trans');
    await trans.onclick();
    await v2flush(100);
    await __app.fns.loadSummary();
    await v2flush(200);
    const before = {
      translations: Object.keys(translateState.items || {}).length,
      entityTimer: entityLinkState.timer ? 1 : 0
    };
    summaryStageHistory.push('旧阶段');
    const staleLoad = __app.fns.loadSummary();
    streamOn = true;
    openStream('v1', 0, 0);
    __app.emitStream({type: 'stage', stage: '继续处理'});
    await staleLoad;
    await v2flush(300);
    return {
      before,
      translations: Object.keys(translateState.items || {}).length,
      entityTimer: entityLinkState.timer ? 1 : 0,
      summary: __app.peek().summary,
      phase: __app.peek().summaryPhase,
      segments: (__app.peek().data.segments || []).length,
      stages: __app.peek().summaryStages.length,
      body: v2q('#sumBody').textContent
    };
  },

  async rp_rate_switch() {
    await v2flush(120);
    const data = {
      video: {id: 'v1', status: 'done', video_path: 'v1.mp4', tags: [],
              ocr_status: 'skipped', vision_status: 'skipped'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    player.playbackRate = 1.5;
    v2fire(player, 'ratechange', {target: player});
    const chip = v2q('#rateChip');
    chip.hidden = false;
    chip.textContent = '1.5×';
    await __app.fns.select('v2');
    await v2flush(120);
    const afterSwitch = {
      rate: player.playbackRate,
      chipHidden: chip.hidden,
      chipText: chip.textContent,
      button: v2q('.pc-rate').textContent
    };
    v2q('.pc-rate').onclick();
    return {
      afterSwitch,
      afterClick: {
        rate: player.playbackRate,
        button: v2q('.pc-rate').textContent
      }
    };
  },

  async rp_translate_job_progress() {
    await v2flush(160);
    globalThis.__app.set({current: 'v1', data: rpTranslateData(4), tab: 'asr',
                          searchActive: false});
    render();
    const tip = v2q('.player-controls .pc-trans').getAttribute('data-tip');
    const before = rpTranslateUi();
    await v2q('.player-controls .pc-trans').onclick();
    await v2flush(200);
    const started = rpTranslateUi();
    tickIntervals();
    await v2flush(200);
    const partial = rpTranslateUi();
    tickIntervals();
    await v2flush(200);
    const done = rpTranslateUi();
    return {tip, before, started, partial, done};
  },

  async rp_translate_job_failure() {
    await v2flush(160);
    globalThis.__app.set({current: 'v1', data: rpTranslateData(4), tab: 'asr',
                          searchActive: false});
    render();
    await v2q('.player-controls .pc-trans').onclick();
    await v2flush(200);
    const started = rpTranslateUi();
    tickIntervals();
    await v2flush(200);
    return {started, failed: rpTranslateUi()};
  },

  async rp_translate_adopts_running_job() {
    await v2flush(160);
    globalThis.__app.set({current: 'v1', data: rpTranslateData(3), tab: 'asr',
                          searchActive: false});
    render();
    await v2q('.player-controls .pc-trans').onclick();
    await v2flush(200);
    const adopted = rpTranslateUi();
    const posts = rpTranslatePosts();
    tickIntervals();
    await v2flush(200);
    return {adopted, posts, done: rpTranslateUi()};
  },

  async rp_translate_retry_after_failure() {
    await v2flush(160);
    globalThis.__app.set({current: 'v1', data: rpTranslateData(2), tab: 'asr',
                          searchActive: false});
    render();
    const trans = v2q('.player-controls .pc-trans');
    await trans.onclick();
    await v2flush(200);
    tickIntervals();
    await v2flush(200);
    const failed = rpTranslateUi();
    await trans.onclick();
    await v2flush(60);
    await trans.onclick();
    await v2flush(200);
    const posts = v2details().filter(row => row.method === 'POST' &&
      row.url.indexOf('/translate') >= 0);
    return {
      failed,
      retried: rpTranslateUi(),
      posts: posts.map(row => row.body),
      previousPosts: posts.slice(0, -1).map(row => row.body)
    };
  },

  async rp_translate_legacy_sync_post() {
    await v2flush(160);
    globalThis.__app.set({current: 'v1', data: rpTranslateData(2), tab: 'asr',
                          searchActive: false});
    render();
    await v2q('.player-controls .pc-trans').onclick();
    await v2flush(200);
    return rpTranslateUi();
  },

  async rp_translate_cache_hit() {
    await v2flush(160);
    globalThis.__app.set({current: 'v1', data: rpTranslateData(2), tab: 'asr',
                          searchActive: false});
    render();
    const postsBefore = rpTranslatePosts();
    await v2q('.player-controls .pc-trans').onclick();
    await v2flush(200);
    return Object.assign({posts: rpTranslatePosts() - postsBefore}, rpTranslateUi());
  },

  async rp_translate_not_needed_same_language() {
    await v2flush(160);
    globalThis.__app.set({current: 'v1', data: rpTranslateData(2), tab: 'asr',
                          searchActive: false});
    render();
    const postsBefore = rpTranslatePosts();
    await v2q('.player-controls .pc-trans').onclick();
    await v2flush(200);
    return Object.assign({posts: rpTranslatePosts() - postsBefore}, rpTranslateUi());
  },

  async rp_translate_not_needed_no_subtitles() {
    await v2flush(160);
    globalThis.__app.set({current: 'v1', data: rpTranslateData(0), tab: 'asr',
                          searchActive: false});
    render();
    const postsBefore = rpTranslatePosts();
    await v2q('.player-controls .pc-trans').onclick();
    await v2flush(200);
    return Object.assign({posts: rpTranslatePosts() - postsBefore}, rpTranslateUi());
  },

  async rp_translate_not_needed_unknown_language() {
    await v2flush(160);
    globalThis.__app.set({current: 'v1', data: rpTranslateData(2), tab: 'asr',
                          searchActive: false});
    render();
    const postsBefore = rpTranslatePosts();
    await v2q('.player-controls .pc-trans').onclick();
    await v2flush(200);
    return Object.assign({posts: rpTranslatePosts() - postsBefore}, rpTranslateUi());
  },

  async rp_translate_poll_toggle_cleanup() {
    await v2flush(160);
    globalThis.__app.set({current: 'v1', data: rpTranslateData(2), tab: 'asr',
                          searchActive: false});
    render();
    const trans = v2q('.player-controls .pc-trans');
    await trans.onclick();
    await v2flush(200);
    const running = rpTranslateUi();
    await trans.onclick();
    await v2flush(80);
    const closed = rpTranslateUi();
    // 重新打开：补一次 GET 就能拿到终态，不需要再发 POST
    const postsBefore = rpTranslatePosts();
    await trans.onclick();
    await v2flush(200);
    return {
      running, closed,
      reopened: Object.assign({posts: rpTranslatePosts() - postsBefore}, rpTranslateUi())
    };
  },

  async rp_translate_poll_task_switch() {
    await v2flush(160);
    globalThis.__app.set({current: 'v1', data: rpTranslateData(2), tab: 'asr',
                          searchActive: false});
    render();
    await v2q('.player-controls .pc-trans').onclick();
    await v2flush(200);
    const running = rpTranslateUi();
    await __app.fns.select('v2');
    await v2flush(240);
    return {
      running,
      afterSwitch: Object.assign({current: __app.peek().current}, rpTranslateUi())
    };
  },

  async rp_translate_poll_app_shutdown() {
    await v2flush(160);
    globalThis.__app.set({current: 'v1', data: rpTranslateData(2), tab: 'asr',
                          searchActive: false});
    render();
    await v2q('.player-controls .pc-trans').onclick();
    await v2flush(200);
    const running = rpTranslateUi();
    const appSource = openedStreams.find(source =>
      source.url.indexOf('/api/app/events') === 0);
    if (appSource) appSource.emit('app_shutdown', {reason: 'test'});
    await v2flush(80);
    return {
      running,
      intervals: intervalSpecs(),
      translating: translateState.translating,
      title: document.title
    };
  }
});
"""


def _media_block(css, query):
    start = css.index(query)
    brace = css.index("{", start)
    depth = 0
    for index in range(brace, len(css)):
        char = css[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return css[brace:index + 1]
    return ""


class RemainingFrontendContractTest(unittest.TestCase):
    def test_empty_description_does_not_take_up_space(self):
        compact = re.sub(r"\s+", "", CSS)
        self.assertNotIn('content:"暂无简介"', compact,
                         "空简介不得再用伪元素占位")
        self.assertIn(".video-description[hidden]{display:none}", compact)

    def test_320px_control_bar_compacts_instead_of_overflowing(self):
        block = _media_block(CSS, "@media (max-width:380px)")
        compact = re.sub(r"\s+", "", block)
        self.assertIn(".pc-time{display:none}", compact)
        self.assertIn(".pc-btn{width:28px;height:28px}", compact)
        self.assertRegex(compact, r"\.pb\{min-width:3[0-9]px\}")
        self.assertRegex(compact, r"\.player-controls\{[^}]*gap:4px")
        self.assertIn(".pc-rate{", compact)

    def test_row_focus_and_retry_controls_are_declared(self):
        compact = re.sub(r"\s+", "", CSS)
        self.assertIn('.row[role="button"]:focus-visible', compact)
        self.assertIn("bindRowAction", JS)
        self.assertIn('id="playerRetry"', HTML)
        self.assertIn("重新加载", HTML)
        self.assertIn("retryMainVideo", JS)


@unittest.skipUnless(NODE, "需要本机 Node.js 才能执行前端行为测试")
class RemainingFrontendBehaviorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.harness = os.path.join(cls.tmp.name, "harness_remaining.js")
        rp_const = "const RP_SCENARIOS_JS = " + json.dumps(
            RP_SCENARIOS_JS, ensure_ascii=False) + ";\n"
        source = V2_HARNESS.replace("const V2_SCENARIOS_JS = ",
                                    rp_const + "const V2_SCENARIOS_JS = ", 1)
        marker = "globalThis.__app;\n${V2_SCENARIOS_JS}\nglobalThis.__app;\n`;"
        replacement = ("globalThis.__app;\n${V2_SCENARIOS_JS}\n"
                       "${RP_SCENARIOS_JS}\nglobalThis.__app;\n`;")
        source = source.replace(marker, replacement, 1)
        assert "RP_SCENARIOS_JS" in source
        with open(cls.harness, "w", encoding="utf-8") as file:
            file.write(source)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_scenario(self, name, config=None):
        cmd = [NODE, self.harness, APP_JS, name]
        if config is not None:
            cmd.append(json.dumps(config, ensure_ascii=False))
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120, cwd=ROOT)
        lines = [line for line in (proc.stdout or "").splitlines() if line.strip()]
        if not lines:
            self.fail("harness 无输出：rc=%s stderr=%s" % (proc.returncode,
                                                          proc.stderr))
        try:
            payload = json.loads(lines[-1])
        except ValueError:
            self.fail("harness 输出不是 JSON：%r stderr=%s" % (lines[-1],
                                                              proc.stderr))
        if not payload.get("ok"):
            self.fail("场景 %s 执行失败：%s" % (name, payload.get("error")))
        return payload["result"]

    def config(self, **overrides):
        cfg = {
            "data": {},
            "items": FIXTURE_ITEMS,
            "settings": dict(BASE_SETTINGS),
            "summary": {"status": "none"},
        }
        cfg.update(overrides)
        return cfg

    def test_settings_modal_inerts_background_and_restores_focus(self):
        result = self.run_scenario("rp_settings_inert", self.config())
        opened = result["opened"]
        self.assertTrue(opened["settingsShown"])
        self.assertTrue(opened["headerInert"], "设置打开后页头必须 inert")
        self.assertTrue(opened["mainInert"], "设置打开后主内容必须 inert")
        self.assertTrue(opened["bannerInert"], "设置打开后横幅必须 inert")
        self.assertEqual(opened["headerHidden"], "true")
        self.assertFalse(opened["settingsInert"], "设置面板自身不得 inert")
        closed = result["closed"]
        self.assertFalse(closed["headerInert"])
        self.assertFalse(closed["mainInert"])
        self.assertFalse(closed["bannerInert"])
        self.assertIsNone(closed["headerHidden"])
        self.assertTrue(result["focusRestored"],
                        "关闭设置后焦点必须回到打开按钮")

    def test_transcript_ocr_search_and_chapters_are_keyboard_operable(self):
        cfg = self.config(searchBySrc={"asr": [
            {"src": "asr", "text": "键盘字幕", "start": 15, "video_id": "v1"}
        ]})
        result = self.run_scenario("rp_rows_keyboard", cfg)
        for key in ("transcript", "ocr", "search"):
            info = result[key]
            self.assertIsNotNone(info, "%s 行不存在" % key)
            self.assertEqual(info["role"], "button",
                             "%s 行必须是完整 role=button" % key)
            self.assertEqual(info["tabindex"], "0",
                             "%s 行必须可 Tab 聚焦" % key)
        self.assertAlmostEqual(result["transcriptTime"], 12)
        self.assertAlmostEqual(result["ocrTime"], 21)
        self.assertTrue(result["globalSpaceIgnored"],
                        "行内 Space 只激活行，不得同时触发全局播放/暂停")
        self.assertAlmostEqual(result["searchTime"], 15)
        summary_chapter = result["sumChapter"]
        self.assertEqual(summary_chapter["role"], "button",
                         "总结章节行必须可键盘激活")
        self.assertEqual(summary_chapter["tabindex"], "0")
        self.assertAlmostEqual(result["sumChapterTime"], 40)
        chapter = result["chapter"]
        self.assertIsNotNone(chapter, "章节行不存在")
        self.assertEqual(chapter["tag"], "BUTTON",
                         "章节行必须是原生 button")
        self.assertEqual(chapter["type"], "button")
        self.assertIn("第一章", chapter["aria"])
        self.assertAlmostEqual(result["chapterTime"], 40)

    def test_manual_resummary_syncs_entity_links_and_both_entity_views(self):
        cfg = self.config(v2Routes=[
            {"method": "POST", "url": "/api/videos/v1/summarize/stream",
             "format": "sse", "stream": [
                 {"type": "status", "stage": "汇总生成总结…"},
                 {"type": "done", "summary": {
                     "id": "s2", "status": "done", "overview": "新总结",
                     "entities": [{"type": "person", "name": "新人物", "t": 3}]
                 }}
             ]},
            {"method": "GET", "url": "/api/videos/v1/entity-links",
             "response": {"status": "done", "links": {
                 "person|新人物": {"url": "https://example.com/new",
                                  "source": "search", "title": "新人物官网"}
             }}},
        ])
        result = self.run_scenario("rp_manual_summary_entity_links", cfg)
        self.assertIn("新总结", result["overview"], "右侧总结必须更新")
        self.assertEqual(result["entities"][0]["name"], "新人物")
        self.assertEqual(result["entities"][0].get("url"),
                         "https://example.com/new",
                         "手动重总结后必须同步实体链接")
        self.assertIn("新人物", result["pane"], "中间实体面板必须同步")
        self.assertEqual(result["linkHref"], "https://example.com/new")
        self.assertEqual(result["summaryLinkHref"], "https://example.com/new",
                         "右侧总结里的实体链接也必须同步")
        self.assertTrue(any("/entity-links" in url
                            for url in result["linkRequests"]),
                        "手动重总结后必须触发实体链接匹配")

    def test_load_summary_keeps_per_session_translation_and_subtitle_toggles(self):
        result = self.run_scenario("rp_load_summary_keeps_toggles", self.config(
            summary={"status": "done", "overview": "总结", "entities": []}))
        self.assertEqual(result["before"]["subs"], "true")
        self.assertEqual(result["before"]["trans"], "true")
        self.assertEqual(result["after"]["subs"], "true",
                         "loadSummary 不得重置本次字幕开关")
        self.assertEqual(result["after"]["trans"], "true",
                         "loadSummary 不得重置本次译文开关")

    def test_opening_translation_opens_subtitles_without_reverse_link(self):
        result = self.run_scenario("rp_translate_subs_linkage", self.config())
        self.assertEqual(result["initial"], {"trans": "false", "subs": "false"})
        self.assertEqual(result["translated"], {"trans": "true", "subs": "true"},
                         "开译文必须同时打开字幕")
        self.assertEqual(result["subsClosed"], {"trans": "true", "subs": "false"},
                         "关字幕不得联动关闭译文")
        self.assertEqual(result["subsReopened"], {"trans": "true", "subs": "true"},
                         "开字幕不得反向打开译文，也不得改变译文状态")
        self.assertEqual(result["translateClosed"], {"trans": "false", "subs": "true"},
                         "关译文不得联动关闭字幕")

    def test_main_video_error_is_visible_and_retryable(self):
        result = self.run_scenario("rp_player_error_retry", self.config())
        broken = result["broken"]
        self.assertFalse(broken["phHidden"], "主视频失败必须显示占位层")
        self.assertIn("加载失败", broken["text"])
        self.assertFalse(broken["retryHidden"], "主视频失败必须提供重试按钮")
        self.assertIn("重新加载", broken["retryText"])
        retried = result["retried"]
        self.assertIn("/api/videos/v1/stream", retried["src"])
        self.assertIn("retry=", retried["src"], "重试必须强制重新请求")
        self.assertFalse(retried["phHidden"])
        self.assertTrue(retried["retryHidden"])
        self.assertTrue(result["loaded"]["phHidden"],
                        "重试成功加载后必须撤掉占位层")

    def test_summary_poll_timeout_shows_actionable_state(self):
        result = self.run_scenario("rp_summary_timeout", self.config(
            summary={"status": "running", "started_at": "2026-01-01T00:00:00Z"}))
        self.assertIn("超时", result["body"])
        self.assertIn("重试", result["body"], "超时后必须给出可操作的重试提示")
        self.assertEqual(result["phase"], "failed")
        self.assertTrue(result["elapsedHidden"],
                        "超时后必须撤掉仍在走的耗时计时")
        self.assertNotIn(3000, result["intervals"],
                         "超时后必须停止摘要轮询")

    def test_new_round_clears_entity_poll_translations_and_stage_history(self):
        cfg = self.config(
            summary={"status": "done", "overview": "旧总结",
                     "entities": [{"type": "person", "name": "旧人物", "t": 0}]},
            v2Routes=[
                {"method": "GET", "url": "/api/videos/v1/translate",
                 "response": {"needed": True, "detected": "en",
                              "items": {"0": "旧译文"}}},
                {"method": "GET", "url": "/api/videos/v1/entity-links",
                 "response": {"status": "running", "links": {}}},
                {"method": "GET", "url": "/api/videos/v1/timeline",
                 "response": {"video": {"id": "v1", "status": "processing"},
                              "segments": [], "speakers": [], "ocr": [],
                              "visual": [], "llm_entities": []}},
            ])
        result = self.run_scenario("rp_round_cleanup", cfg)
        self.assertGreater(result["before"]["translations"], 0)
        self.assertEqual(result["before"]["entityTimer"], 1)
        self.assertEqual(result["translations"], 0,
                         "新轮次必须清空上一轮译文缓存")
        self.assertEqual(result["entityTimer"], 0,
                         "新轮次必须停止上一轮实体链接轮询")
        self.assertEqual(result["summary"], 0,
                         "新轮次不得被旧总结请求回填")
        self.assertEqual(result["phase"], "none")
        self.assertEqual(result["segments"], 0)
        self.assertEqual(result["stages"], 0,
                         "新轮次必须清空上一轮总结阶段历史")
        self.assertIn("新一轮处理中", result["body"])

    def test_playback_rate_does_not_leak_across_tasks(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/videos/v2/timeline",
             "response": {"video": {"id": "v2", "status": "done",
                                    "video_path": "v2.mp4"},
                          "segments": [], "speakers": [], "ocr": [],
                          "visual": [], "llm_entities": []}},
        ])
        result = self.run_scenario("rp_rate_switch", cfg)
        after = result["afterSwitch"]
        self.assertEqual(after["rate"], 1,
                         "切换任务后倍率必须回到 1×")
        self.assertTrue(after["chipHidden"], "切换任务后倍率角标必须隐藏")
        self.assertEqual(after["button"], "1×",
                         "控制条倍率按钮必须显示新任务的倍率")
        self.assertEqual(result["afterClick"]["rate"], 1.25,
                         "倍率按钮必须作用于新任务的播放器")
        self.assertEqual(result["afterClick"]["button"], "1.25×")

    # ---------------- 译文后台作业：进度 / 终态 / 清理 ----------------
    TRANSLATE_TIP = ("字幕语种与设置中的默认翻译语言不同时，"
                     "在原文下方显示一行译文")

    @staticmethod
    def _snapshot(**overrides):
        payload = {"detected": "en", "target": "zh", "needed": True,
                   "target_name": "中文", "items": {}, "translating": False,
                   "progress": None, "error": None}
        payload.update(overrides)
        return payload

    def _translate_config(self, gets, post=None):
        routes = [{"method": "GET", "url": "/api/videos/v1/translate",
                   "responses": gets}]
        if post is not None:
            routes.append({"method": "POST", "url": "/api/videos/v1/translate",
                           "response": post})
        return self.config(v2Routes=routes)

    def test_translate_job_reports_progress_and_finishes(self):
        cfg = self._translate_config(
            [
                self._snapshot(),
                self._snapshot(translating=True, progress={"done": 2, "total": 4},
                               items={"0": "译文 0", "1": "译文 1"}),
                self._snapshot(progress={"done": 4, "total": 4},
                               items={"0": "译文 0", "1": "译文 1",
                                      "2": "译文 2", "3": "译文 3"}),
            ],
            post=self._snapshot(translating=True, progress={"done": 0, "total": 4}))
        r = self.run_scenario("rp_translate_job_progress", cfg)
        self.assertFalse(r["before"]["loading"], "未开始时按钮不得处于加载态")
        started = r["started"]
        self.assertEqual(started["toast"], "正在翻译字幕…",
                         "启动后台翻译必须给出一条开始提示")
        self.assertTrue(started["loading"], "翻译中按钮必须有 .loading 类")
        self.assertEqual(started["busy"], "true", "翻译中必须标记 aria-busy")
        self.assertEqual(started["tip"], "翻译中 0/4 段",
                         "按钮提示必须显示真实批次进度")
        self.assertTrue(started["poll"], "启动后必须每 2s 轮询进度")
        partial = r["partial"]
        self.assertTrue(partial["loading"], "批次推进期间按钮保持加载态")
        self.assertEqual(partial["tip"], "翻译中 2/4 段",
                         "部分译文到达时必须刷新 x/y 段进度")
        self.assertEqual(partial["translations"], 2,
                         "轮询必须把已完成批次的部分译文写入本地")
        self.assertEqual(partial["paneTrans"], ["译文 0", "译文 1"],
                         "部分译文必须实时落到字幕列表")
        self.assertEqual(partial["toast"], "正在翻译字幕…",
                         "进度推进不应重复弹提示")
        done = r["done"]
        self.assertEqual(done["toast"], "字幕翻译完成（4 段）",
                         "完成后必须给出成功反馈与段数")
        self.assertIn("ok", done["toastClass"], "成功提示使用成功样式")
        self.assertFalse(done["loading"], "完成后必须撤掉加载态")
        self.assertIsNone(done["busy"], "完成后必须清掉 aria-busy")
        self.assertEqual(done["tip"], self.TRANSLATE_TIP,
                         "完成后按钮提示必须恢复")
        self.assertFalse(done["poll"], "完成后必须停止轮询")
        self.assertEqual(done["translations"], 4)

    def test_translate_job_failure_keeps_partial_items(self):
        cfg = self._translate_config(
            [
                self._snapshot(),
                self._snapshot(progress={"done": 1, "total": 4},
                               error="模型连接超时", items={"0": "半截译文"}),
            ],
            post=self._snapshot(translating=True, progress={"done": 0, "total": 4}))
        r = self.run_scenario("rp_translate_job_failure", cfg)
        self.assertTrue(r["started"]["loading"])
        failed = r["failed"]
        self.assertEqual(failed["toast"], "字幕翻译失败：模型连接超时",
                         "失败必须带上后端给出的中文原因")
        self.assertIn("warn", failed["toastClass"])
        self.assertFalse(failed["loading"], "失败后必须撤掉加载态")
        self.assertIsNone(failed["busy"])
        self.assertFalse(failed["poll"], "失败后必须停止轮询")
        self.assertEqual(failed["translations"], 1,
                         "失败必须保留已完成批次的部分译文")
        self.assertEqual(failed["paneTrans"], ["半截译文"])

    def test_translate_adopts_job_already_running_in_background(self):
        cfg = self._translate_config([
            self._snapshot(translating=True, progress={"done": 1, "total": 3},
                           items={"0": "译文 0"}),
            self._snapshot(progress={"done": 3, "total": 3},
                           items={"0": "译文 0", "1": "译文 1", "2": "译文 2"}),
        ])
        r = self.run_scenario("rp_translate_adopts_running_job", cfg)
        adopted = r["adopted"]
        self.assertEqual(adopted["toast"], "正在翻译字幕…",
                         "打开时已有运行中的作业也要给开始提示")
        self.assertTrue(adopted["loading"])
        self.assertEqual(adopted["tip"], "翻译中 1/3 段")
        self.assertTrue(adopted["poll"], "接管运行中的作业必须继续轮询")
        self.assertEqual(adopted["paneTrans"], ["译文 0"],
                         "接管时已有的部分译文要立即显示")
        self.assertEqual(r["posts"], 0, "作业已在运行，不得重复提交")
        self.assertEqual(r["done"]["toast"], "字幕翻译完成（3 段）")
        self.assertFalse(r["done"]["poll"])

    def test_translate_retry_after_failure_uses_force(self):
        cfg = self._translate_config(
            [
                self._snapshot(),
                self._snapshot(progress={"done": 1, "total": 2}, error="模型连接超时",
                               items={"0": "半截译文"}),
            ],
            post=self._snapshot(translating=True, progress={"done": 0, "total": 2}))
        r = self.run_scenario("rp_translate_retry_after_failure", cfg)
        self.assertIn("失败", r["failed"]["toast"])
        self.assertEqual(r["failed"]["toast"], "字幕翻译失败：模型连接超时")
        self.assertTrue(r["retried"]["loading"],
                        "失败后重新打开译文必须重新发起作业")
        self.assertEqual(r["retried"]["toast"], "正在翻译字幕…")
        self.assertTrue(r["retried"]["poll"])
        self.assertNotIn("force", r["previousPosts"][0],
                         "首次翻译不需要 force")
        self.assertTrue(r["posts"][-1].get("force"),
                        "失败后重试必须带 force=true，后端才会重开作业")
        self.assertEqual(r["posts"][-1]["target"], "zh")

    def test_translate_legacy_synchronous_backend_still_reports_success(self):
        cfg = self._translate_config(
            [self._snapshot()],
            post={"detected": "en", "target": "zh", "needed": True,
                  "target_name": "中文",
                  "items": {"0": "译文 0", "1": "译文 1"}})
        r = self.run_scenario("rp_translate_legacy_sync_post", cfg)
        self.assertEqual(r["toast"], "字幕翻译完成（2 段）",
                         "旧后端同步返回时也不能静默")
        self.assertFalse(r["loading"])
        self.assertFalse(r["poll"])
        self.assertEqual(r["translations"], 2)

    def test_translate_cached_items_are_announced(self):
        cfg = self._translate_config([
            self._snapshot(items={"0": "缓存译文"}),
        ])
        r = self.run_scenario("rp_translate_cache_hit", cfg)
        self.assertEqual(r["toast"], "已加载本机缓存译文",
                         "命中本机缓存必须明确提示，不能静默")
        self.assertEqual(r["posts"], 0, "命中缓存不得再次发起翻译")
        self.assertEqual(r["translations"], 1)
        self.assertFalse(r["loading"])
        self.assertFalse(r["poll"])

    def test_translate_not_needed_branches_are_explained(self):
        same = self.run_scenario("rp_translate_not_needed_same_language",
                                 self._translate_config([
                                     self._snapshot(needed=False, detected="zh")]))
        self.assertEqual(same["toast"], "字幕已是中文，无需翻译",
                         "原文已是目标语言时必须说明无需翻译")
        self.assertEqual(same["posts"], 0)
        self.assertFalse(same["poll"])

        empty = self.run_scenario("rp_translate_not_needed_no_subtitles",
                                  self._translate_config([
                                      self._snapshot(needed=False, detected="")]))
        self.assertEqual(empty["toast"], "该任务还没有字幕",
                         "没有字幕时必须说明原因")
        self.assertEqual(empty["posts"], 0)

        unknown = self.run_scenario("rp_translate_not_needed_unknown_language",
                                    self._translate_config([
                                        self._snapshot(needed=False, detected="")]))
        self.assertEqual(unknown["toast"], "未能识别字幕语种，暂不翻译",
                         "语种识别为空时必须说明原因")
        self.assertEqual(unknown["posts"], 0)

    def test_translate_poll_stops_when_toggle_closed_and_resumes(self):
        cfg = self._translate_config(
            [
                self._snapshot(),
                self._snapshot(progress={"done": 2, "total": 2},
                               items={"0": "译文 0", "1": "译文 1"}),
            ],
            post=self._snapshot(translating=True, progress={"done": 0, "total": 2}))
        r = self.run_scenario("rp_translate_poll_toggle_cleanup", cfg)
        self.assertTrue(r["running"]["poll"])
        closed = r["closed"]
        self.assertFalse(closed["poll"], "关闭译文开关必须停止轮询")
        self.assertFalse(closed["loading"], "关闭译文后不得残留加载态")
        self.assertEqual(closed["pressed"], "false")
        reopened = r["reopened"]
        self.assertEqual(reopened["toast"], "字幕翻译完成（2 段）",
                         "重新打开时补一次查询必须能看到终态")
        self.assertFalse(reopened["poll"], "拿到终态后必须停止轮询")
        self.assertEqual(reopened["posts"], 0, "重新打开不得重复提交翻译")

    def test_translate_poll_stops_on_task_switch(self):
        cfg = self._translate_config(
            [self._snapshot()],
            post=self._snapshot(translating=True, progress={"done": 0, "total": 2}))
        cfg["v2Routes"].append({
            "method": "GET", "url": "/api/videos/v2/timeline",
            "response": {"video": {"id": "v2", "status": "done",
                                   "video_path": "v2.mp4"},
                         "segments": [], "speakers": [], "ocr": [],
                         "visual": [], "llm_entities": []},
        })
        r = self.run_scenario("rp_translate_poll_task_switch", cfg)
        self.assertTrue(r["running"]["poll"])
        after = r["afterSwitch"]
        self.assertEqual(after["current"], "v2")
        self.assertFalse(after["poll"], "切换任务必须停止上一任务的翻译轮询")
        self.assertFalse(after["loading"], "切换任务后不得残留加载态")
        self.assertIsNone(after["busy"])
        self.assertEqual(after["tip"], self.TRANSLATE_TIP)
        self.assertEqual(after["translations"], 0,
                         "切换任务必须清空上一任务的译文")

    def test_translate_poll_stops_on_app_shutdown(self):
        cfg = self._translate_config(
            [self._snapshot()],
            post=self._snapshot(translating=True, progress={"done": 0, "total": 2}))
        r = self.run_scenario("rp_translate_poll_app_shutdown", cfg)
        self.assertTrue(r["running"]["poll"])
        self.assertNotIn(2000, r["intervals"], "退出终态必须停止翻译轮询")
        self.assertFalse(r["translating"])
        self.assertIn("已退出", r["title"])

    def test_douyin_login_poll_stops_on_app_shutdown(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": {"installed": True, "logged_in": False,
                          "cli_version": "1.0.12", "hint": ""}},
            {"method": "POST", "url": "/api/douyin/official/login/begin",
             "response": {"state": "pending",
                          "qr_data_url": "data:image/png;base64,AAAA",
                          "expires_at": 4102444800,
                          "retry_after_seconds": 7}},
        ])
        r = self.run_scenario("v2_douyin_login_shutdown_cleanup", cfg)
        self.assertTrue(r["before"]["open"], "未登录展开卡片应弹出扫码模态框")
        self.assertIn(7000, r["before"]["timers"])
        self.assertNotIn(7000, r["after"], "退出终态必须停掉扫码登录轮询")
        self.assertEqual(r["completes"], 0, "终态页之后不得再查询登录状态")
        self.assertTrue(r["terminal"])


if __name__ == "__main__":
    unittest.main()
