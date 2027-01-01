# -*- coding: utf-8 -*-
"""二代商业桌面版前端行为测试（Node vm + 最小 DOM 夹具）。

复用 test_frontend_behavior 的 DOM 夹具与场景调度，但在沙箱内注入：
- 可按 (method, url) 返回固定响应的 v2Routes；
- 一组覆盖二代新增交互的 __v2scenarios 场景。

每个场景在独立 Node 进程中运行，不联网、不读写真实数据。
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from tests.test_frontend_behavior import APP_JS, HARNESS_JS, NODE, ROOT

V2_SCENARIOS_JS = r"""
const v2flush = async (rounds) => {
  for (let i = 0; i < (rounds || 60); i++) await Promise.resolve();
};
const v2q = selector => document.querySelector(selector);
const v2all = selector => [...document.querySelectorAll(selector)];
const v2fire = (el, type, evt) => globalThis.__app.fire(el, type, evt);
const v2records = () => requests.slice();
const v2details = () => requestDetails.slice();
const v2body = (method, prefix) => {
  const row = v2details().find(item => item.method === method && item.url.indexOf(prefix) === 0);
  return row ? row.body : null;
};
const v2params = prefix => {
  const row = v2records().find(url => url.indexOf(prefix) >= 0);
  return row || '';
};


globalThis.__v2scenarios = {
  async v2_video_error_status_copy() {
    await v2flush(40);
    const fire = data => {
      globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
      render();
      const player = v2q('#player');
      player.src = '/api/videos/v1/stream';
      showPlayerPh(null);
      v2fire(player, 'error', {target: player});
      return {
        text: v2q('#playerPhText').textContent,
        hidden: v2q('#playerPh').hidden,
        retryHidden: v2q('#playerRetry').hidden
      };
    };
    const base = {
      video: {id: 'v1', tags: [], ocr_status: 'skipped', vision_status: 'skipped'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    const withStatus = (status) => {
      const data = JSON.parse(JSON.stringify(base));
      data.video.status = status;
      data.video.video_path = 'v1.mp4';
      return data;
    };
    const ready = fire(withStatus('done'));
    const pending = fire(withStatus('downloading'));
    return {ready, pending};
  },

  async v2_video_not_ready_copy() {
    await v2flush(40);
    await select('v1');
    await v2flush(80);
    const before = {
      text: v2q('#playerPhText').textContent,
      hidden: v2q('#playerPh').hidden,
      retryHidden: v2q('#playerRetry').hidden,
      retryText: v2q('#playerRetry').textContent,
      pane: v2q('#pane').textContent
    };
    const callsBefore = v2records().filter(url => url.indexOf('/api/videos/v1/timeline') >= 0).length;
    if (v2q('#playerRetry')) v2q('#playerRetry').onclick();
    await v2flush(120);
    const callsAfter = v2records().filter(url => url.indexOf('/api/videos/v1/timeline') >= 0).length;
    return {
      before, callsBefore, callsAfter,
      after: {
        text: v2q('#playerPhText').textContent,
        hidden: v2q('#playerPh').hidden,
        retryHidden: v2q('#playerRetry').hidden
      }
    };
  },

  async v2_video_pending_copy() {
    await v2flush(40);
    await select('v1');
    await v2flush(100);
    return {
      text: v2q('#playerPhText').textContent,
      hidden: v2q('#playerPh').hidden,
      retryHidden: v2q('#playerRetry').hidden
    };
  },

  async v2_theme_migration() {
    const root = document.documentElement;
    return {
      accent: root.dataset.accent,
      stored: localStorage.getItem('accent'),
      labels: v2all('.swatch').map(button => [button.dataset.a, button.getAttribute('aria-label')]),
      pressedMint: v2q('.swatch[data-a="mint"]').getAttribute('aria-pressed'),
      pressedMiku: !!v2q('.swatch[data-a="miku"]')
    };
  },

  async v2_export_controls() {
    await v2flush();
    const button = v2q('#exportBtn'), menu = v2q('#exportMenu');
    const items = () => menu ? v2all('#exportMenu [role="menuitem"]') : [];
    const initial = {
      buttonDisabled: button.disabled,
      expanded: button.getAttribute('aria-expanded'),
      menuHidden: menu ? menu.hidden : null,
      items: items().length,
      legacyFormat: !!v2q('#exportFmt'),
      templateBar: !!v2q('#sumTemplateBar')
    };
    await select('aaaa11112222');
    await v2flush();
    const selected = { buttonDisabled: button.disabled };
    button.onclick();
    const vtt = items().find(item => item.dataset.fmt === 'vtt') || items()[2];
    v2fire(menu, 'click', { target: vtt, preventDefault() {} });
    await v2flush();
    return {
      initial, selected,
      format: vtt ? vtt.dataset.fmt : '',
      href: location.href,
      closed: { hidden: menu.hidden, expanded: button.getAttribute('aria-expanded') }
    };
  },

  async v2_blank_import() {
    await v2flush();
    const before = v2details().filter(row => row.method === 'POST' && row.url === '/api/videos').length;
    const input = v2q('#url'), dialog = v2q('#importDialog');
    input.value = '   ';
    await v2q('#go').onclick();
    const blocked = {
      posts: v2details().filter(row => row.method === 'POST' && row.url === '/api/videos').length - before,
      open: dialog ? dialog.open : false,
      message: v2q('#importDialogMessage') ? v2q('#importDialogMessage').textContent : '',
      inlineError: v2q('#urlError') ? v2q('#urlError').textContent : '',
      invalid: input.getAttribute('aria-invalid'),
      describedBy: input.getAttribute('aria-describedby'),
      focused: !!(dialog && dialog.contains(document.activeElement)),
      goDisabled: v2q('#go').disabled,
      value: input.value
    };
    if (v2q('#importDialogClose')) v2q('#importDialogClose').onclick();
    input.value = 'https://www.bilibili.com/video/BV1xx411c7mD';
    v2fire(input, 'input', { target: input });
    const cleared = {
      open: dialog ? dialog.open : false,
      error: v2q('#urlError') ? v2q('#urlError').textContent : '',
      invalid: input.getAttribute('aria-invalid'),
      describedBy: input.getAttribute('aria-describedby')
    };
    return { blocked, cleared };
  },

  async v2_import_dedup() {
    await v2flush();
    const input = v2q('#url');
    input.value = 'https://www.bilibili.com/video/BV1xx411c7mD';
    const before = v2details().filter(row => row.method === 'POST' && row.url === '/api/videos').length;
    const first = v2q('#go').onclick();
    const second = v2q('#go').onclick();
    await Promise.all([first, second]);
    await v2flush(30);
    return {
      posts: v2details().filter(row => row.method === 'POST' && row.url === '/api/videos').length - before,
      input: input.value,
      goDisabled: v2q('#go').disabled
    };
  },

  async v2_settings_tabs_dirty() {
    await v2flush();
    v2q('#settingsBtn').onclick();
    await v2flush(120);
    const tabs = v2all('#settings [role="tab"]').filter(tab => tab.id.indexOf('settingsTab-') === 0);
    const sections = tabs.map(tab => {
      const id = tab.getAttribute('aria-controls');
      return id ? v2q('#' + id) : null;
    });
    const initial = {
      open: v2q('#settings').classList.contains('show'),
      tabCount: tabs.length,
      focusIsTab: tabs.includes(document.activeElement),
      selected: tabs.filter(tab => tab.getAttribute('aria-selected') === 'true').length,
      roving: tabs.filter(tab => tab.tabIndex === 0).length,
      visibleSections: sections.filter(box => box && !box.hidden).length,
      saveText: v2q('#setSave').textContent,
      saveDisabled: v2q('#setSave').disabled
    };
    const second = tabs[1];
    v2fire(v2q('#settings'), 'click', { target: second });
    const switched = {
      selected: second.getAttribute('aria-selected'),
      tabIndex: second.tabIndex,
      sectionHidden: (() => { const panel = v2q('#' + second.getAttribute('aria-controls')); return panel ? panel.hidden : null; })(),
      othersHidden: sections.filter(box => box && box !== v2q('#' + second.getAttribute('aria-controls'))).every(box => box.hidden),
      focus: document.activeElement === second
    };
    v2fire(v2q('#settings'), 'keydown', { key: 'ArrowRight', preventDefault() {}, target: second });
    const afterArrow = {
      focusedIndex: tabs.indexOf(document.activeElement),
      selectedIndex: tabs.findIndex(tab => tab.getAttribute('aria-selected') === 'true')
    };
    const budget = v2q('#setTokenBudget');
    budget.value = '12000';
    v2fire(budget, 'input', { target: budget });
    const dirtyText = v2q('#setSave').textContent;
    // 测试连接与获取模型列表只验证草稿，不得被当成已保存
    v2q('#setKey').value = 'sk-draft';
    v2fire(v2q('#setKey'), 'input', { target: v2q('#setKey') });
    await v2q('#setTest').onclick();
    await v2q('#setModelFetch').onclick();
    await v2flush(30);
    const afterTests = { saveText: v2q('#setSave').textContent };
    const putsBefore = v2details().filter(row => row.method === 'PUT' && row.url === '/api/settings').length;
    await v2q('#setSave').onclick();
    await v2flush(120);
    const saved = {
      saveText: v2q('#setSave').textContent,
      puts: v2details().filter(row => row.method === 'PUT' && row.url === '/api/settings').length - putsBefore,
      putBody: v2body('PUT', '/api/settings')
    };
    v2q('#settingsClose').onclick();
    await v2flush(30);
    return {
      initial, switched, afterArrow,
      dirtyText,
      afterTests,
      saved,
      closed: {
        open: v2q('#settings').classList.contains('show'),
        puts: v2details().filter(row => row.method === 'PUT' && row.url === '/api/settings').length
      }
    };
  },

  async v2_download_quality_setting() {
    await v2flush(120);
    const select = v2q('#setDownloadQuality');
    const hint = v2q('#setDownloadQualityHint');
    const before = {
      value: select ? select.value : null,
      options: select ? v2all('#setDownloadQuality option')
        .map(option => [option.value, option.textContent]) : [],
      hint: hint ? hint.textContent : ''
    };
    v2q('#settingsBtn').onclick();
    await v2flush(120);
    select.value = '1080p';
    v2fire(select, 'change', { target: select });
    const dirty = v2q('#setSave').textContent;
    await v2q('#setSave').onclick();
    await v2flush(120);
    return {
      before,
      dirty,
      savedValue: v2body('PUT', '/api/settings') ?
        v2body('PUT', '/api/settings').values.download_quality : null
    };
  },

  async v2_qa_flow() {
    const data = {
      video: { status: 'done', tags: [], ocr_status: 'ok', vision_status: 'skipped' },
      segments: [{ idx: 0, start: 0, end: 3, text: '开场', speaker: null }],
      speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({ current: 'v1', data, tab: 'asr', searchActive: false });
    render();
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    v2q('#sumViewQa').onclick();
    await v2flush();
    const switched = {
      sumHidden: v2q('#sumBody').hidden,
      qaHidden: v2q('#qaBody').hidden,
      formHidden: v2q('#qaForm').hidden,
      tabSelected: v2q('#sumViewQa').getAttribute('aria-selected')
    };
    const loaded = {
      messages: v2all('#qaBody .qa-msg').length,
      cites: v2all('#qaBody .qa-cite').map(button => button.dataset.t),
      requested: v2params('/api/videos/v1/qa')
    };
    const firstCite = v2q('#qaBody .qa-cite');
    v2fire(v2q('#qaBody'), 'click', { target: firstCite });
    const jumped = player.currentTime;
    v2q('#qaInput').value = '第二个问题';
    v2fire(v2q('#qaForm'), 'submit', { preventDefault() {} });
    await v2flush(30);
    const sent = {
      body: v2body('POST', '/api/videos/v1/qa/stream'),
      messages: v2all('#qaBody .qa-msg').length,
      text: v2q('#qaBody').textContent,
      cites: v2all('#qaBody .qa-cite').map(button => button.dataset.t),
      status: v2q('#qaStatusText').textContent,
      state: v2q('#qaStatus').dataset.state,
      elapsed: v2q('#qaStatusTime').textContent,
      input: v2q('#qaInput').value,
      cancelHidden: v2q('#qaCancel').hidden,
      retryHidden: v2q('#qaRetry').hidden,
      clearHidden: v2q('#qaClearStatus').hidden,
      statuses: (globalThis.__app.peek().qaStatusHistory || []).map(row => row.phase + ':' + row.text)
    };
    await v2q('#qaClear').onclick();
    await v2flush();
    return {
      switched, loaded, jumped, sent,
      cleared: {
        messages: v2all('#qaBody .qa-msg').length,
        text: v2q('#qaBody').textContent,
        deleted: v2params('/api/videos/v1/qa') && v2records().some(url => url === 'DELETE /api/videos/v1/qa')
      }
    };
  },

  async v2_qa_failure_retry() {
    const data = {
      video: { status: 'done', tags: [] }, segments: [], speakers: [],
      ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({ current: 'v1', data, tab: 'asr', searchActive: false });
    render();
    v2q('#sumViewQa').onclick();
    await v2flush();
    v2q('#qaInput').value = '失败也要保留的问题';
    v2fire(v2q('#qaForm'), 'submit', { preventDefault() {} });
    await v2flush(30);
    const failed = {
      state: v2q('#qaStatus').dataset.state,
      text: v2q('#qaStatusText').textContent,
      messages: v2all('#qaBody .qa-msg').length,
      input: v2q('#qaInput').value,
      retryHidden: v2q('#qaRetry').hidden,
      cancelHidden: v2q('#qaCancel').hidden
    };
    await v2q('#qaRetry').onclick();
    await v2flush(30);
    return {
      failed,
      retried: {
        state: v2q('#qaStatus').dataset.state,
        input: v2q('#qaInput').value,
        posts: v2records().filter(url => url === 'POST /api/videos/v1/qa/stream').length
      }
    };
  },

  async v2_qa_cancel() {
    const data = {
      video: { status: 'done', tags: [] }, segments: [], speakers: [],
      ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({ current: 'v1', data, tab: 'asr', searchActive: false });
    render();
    v2q('#sumViewQa').onclick();
    await v2flush();
    v2q('#qaInput').value = '取消中的问题';
    v2fire(v2q('#qaForm'), 'submit', { preventDefault() {} });
    await v2flush(5);
    v2q('#qaCancel').onclick();
    await v2flush(30);
    return {
      state: v2q('#qaStatus').dataset.state,
      text: v2q('#qaStatusText').textContent,
      messages: v2all('#qaBody .qa-msg').length,
      input: v2q('#qaInput').value,
      cancelHidden: v2q('#qaCancel').hidden
    };
  },

  async v2_global_search() {
    await v2flush();
    const data = {
      video: { status: 'done', tags: [] },
      segments: [{ idx: 0, start: 0, end: 2, text: '本地片段', speaker: null }],
      speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({ current: 'v1', data, tab: 'asr', searchActive: false });
    render();
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    const evt = { key: 'k', ctrlKey: true, preventDefault() { this.defaultPrevented = true; } };
    v2fire(document, 'keydown', evt);
    const opened = {
      open: v2q('#globalSearchDialog').open,
      prevented: !!evt.defaultPrevented
    };
    v2q('#globalSearchInput').value = '关键词';
    v2fire(v2q('#globalSearchForm'), 'submit', { preventDefault() {} });
    await v2flush();
    const items = v2all('#globalSearchResults .gs-item');
    const rendered = items.map(item => item.textContent);
    const meta = items.length ? items[0].textContent : '';
    items[0].onclick();
    await v2flush();
    const currentJump = {
      closed: !v2q('#globalSearchDialog').open,
      time: player.currentTime,
      current: globalThis.__app.peek().current
    };
    const second = v2all('#globalSearchResults .gs-item')[1];
    second.onclick();
    await v2flush();
    const crossJump = {
      current: globalThis.__app.peek().current,
      pendingVid: pendingSeek ? pendingSeek.vid : null,
      pendingT: pendingSeek ? pendingSeek.t : null
    };
    v2q('#globalSearchScope').value = 'ocr';
    v2fire(v2q('#globalSearchScope'), 'change', { target: v2q('#globalSearchScope') });
    await v2flush();
    return {
      opened,
      searchRequests: v2records().filter(url => url.indexOf('/api/search?') >= 0),
      noVid: v2records().filter(url => url.indexOf('/api/search?') >= 0)
        .every(url => url.indexOf('vid=') < 0),
      count: items.length,
      rendered,
      meta,
      currentJump,
      crossJump,
      scopeRequest: v2records().filter(url => url.indexOf('src=ocr') > 0).slice(-1)[0] || ''
    };
  },

  async v2_shortcuts() {
    const data = {
      video: { status: 'done', tags: [] },
      segments: [
        { idx: 0, start: 0, end: 5, text: '第一段', speaker: null },
        { idx: 1, start: 30, end: 35, text: '第二段', speaker: null },
        { idx: 2, start: 60, end: 65, text: '第三段', speaker: null }
      ],
      speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({ current: 'v1', data, tab: 'asr', searchActive: false });
    render();
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    player.currentTime = 31;
    player.paused = true;
    const press = (key, extra) => {
      const target = extra && extra.target ? extra.target : document.body;
      const evt = Object.assign({ key, target, preventDefault() {} }, extra || {});
      v2fire(document, 'keydown', evt);
      return evt;
    };
    press(' ');
    const playing = !player.paused;
    player.currentTime = 10;
    press('ArrowRight');
    const forward = player.currentTime;
    press('j');
    const prevSegment = player.currentTime;
    press('k');
    const nextSegment = player.currentTime;
    press(']');
    const rate1 = player.playbackRate;
    press(']');
    const rate2 = player.playbackRate;
    press('[');
    const rate3 = player.playbackRate;
    const chip = v2q('#rateChip');
    const rateChip = { hidden: chip.hidden, text: chip.textContent };
    const before = player.currentTime;
    v2q('#qaInput').focus();
    press('ArrowLeft', { target: v2q('#qaInput') });
    const typingIgnored = player.currentTime === before;
    v2q('#globalSearchDialog').showModal();
    press('ArrowRight');
    const dialogIgnored = player.currentTime === before;
    v2q('#globalSearchDialog').close();
    return { playing, forward, prevSegment, nextSegment, rate1, rate2, rate3, rateChip, typingIgnored, dialogIgnored };
  },

  async v2_entity_filters() {
    const entities = [
      { type: 'person', name: '人物甲', t: 1, score: 80 },
      { type: 'company', name: '公司乙', t: 2, score: 70 },
      { type: 'ai', name: 'AI丙', t: 3, score: 75 },
      { type: 'tool', name: '工具丁', t: 4, score: 76 },
      { type: 'term', name: '术语戊', t: 5, score: 60 },
      { type: 'game', name: '游戏己', t: 6, score: 65 },
      { type: 'music', name: '音乐庚', t: 7, score: 66 },
      { type: 'media', name: '影视辛', t: 8, score: 67 },
      { type: 'resource', name: '课程壬', t: 9, score: 68 }
    ];
    const data = {
      video: { status: 'done', tags: [] },
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: entities
    };
    globalThis.__app.set({ current: 'v1', data, tab: 'asr', speakerFilter: null, searchActive: false });
    render();
    switchTab(v2q('.tab[data-tab="ent"]'));
    const filters = v2all('#pane [data-ent-filter]').map(button => ({
      value: button.dataset.entFilter, text: button.textContent
    }));
    v2q('#pane [data-ent-filter="person"]').onclick();
    const personView = {
      chips: v2all('#pane .ent-chip').map(chip => chip.textContent),
      pressed: v2q('#pane [data-ent-filter="person"]').getAttribute('aria-pressed')
    };
    const termsButton = v2q('#pane #entityTermsAdd');
    termsButton.onclick();
    await v2flush();
    return {
      filters,
      personView,
      termsButton: !!termsButton,
      termsBody: v2body('POST', '/api/terms/add')
    };
  },

  async v2_summary_stream() {
    await v2flush();
    const data = {
      video: { status: 'done', tags: [] }, segments: [], speakers: [],
      ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({ current: 'v1', data, summary: null, summaryPhase: 'none' });
    await v2q('#sumRefresh').onclick();
    await v2flush(30);
    const summarizePosts = v2records().filter(url => url.indexOf('/summarize') >= 0);
    const post = summarizePosts.slice(-1)[0] || '';
    const body = v2q('#sumBody');
    return {
      post,
      postDecoded: decodeURIComponent(post),
      body: v2body('POST', '/api/videos/v1/summarize/stream'),
      sumText: body.textContent,
      hasUsage: body.textContent.indexOf('本次 Token') >= 0,
      buttonText: v2q('#sumRefresh').textContent,
      fade: !!body.querySelector('.sum-body.sum-enter'),
      stages: (globalThis.__app.peek().summaryStages || []).slice(),
      templateBar: !!v2q('#sumTemplateBar'),
      templateOptions: v2all('#sumTemplate option').length
    };
  },

  async v2_env_storage() {
    await v2flush();
    v2q('#settingsBtn').onclick();
    await v2flush(120);
    const envText = v2q('#envStatus').textContent;
    const storageText = v2q('#storageStats').textContent;
    const diaVisible = !v2q('#diaBox').hidden;
    const diaHint = v2q('#diaHint').textContent;
    await v2q('#storageCleanup').onclick();
    await v2flush();
    const cleanupToast = v2q('#toast').textContent;
    v2q('#diaConsent').checked = true;
    await v2q('#diaDownload').onclick();
    await v2flush();
    tickIntervals();
    await v2flush();
    return {
      envText,
      envRows: Object.fromEntries(v2all('#envStatus .env-row').map(row => [
        row.querySelector('.k').textContent,
        row.querySelector('.v').className
      ])),
      storageText,
      diaVisible,
      diaHint,
      cleanupBody: v2body('POST', '/api/system/storage/cleanup'),
      cleanupToast,
      downloadBody: v2body('POST', '/api/models/diarization/download'),
      progressText: v2q('#diaProgressText').textContent,
      progressValue: v2q('#diaProgressBar').getAttribute('value')
    };
  },

  async v2_env_row_states() {
    await v2flush();
    v2q('#settingsBtn').onclick();
    await v2flush(120);
    return {
      text: v2q('#envStatus').textContent,
      rows: Object.fromEntries(v2all('#envStatus .env-row').map(row => [
        row.querySelector('.k').textContent,
        row.querySelector('.v').className
      ]))
    };
  },

  async v2_asr_device_setting() {
    await v2flush(120);
    v2q('#settingsBtn').onclick();
    await v2flush(120);
    const select = v2q('#setAsrDevice');
    const before = {
      value: select ? select.value : null,
      options: select
        ? [...select.querySelectorAll('option')].map(o => [o.value, o.textContent])
        : []
    };
    if (select) {
      select.value = 'cuda';
      v2fire(select, 'change', { target: select });
    }
    const dirty = v2q('#setSave').textContent;
    await v2q('#setSave').onclick();
    await v2flush(120);
    return {
      before,
      dirty,
      putBody: v2body('PUT', '/api/settings'),
      after: select ? select.value : null
    };
  },

  async v2_env_gpu_device() {
    await v2flush();
    v2q('#settingsBtn').onclick();
    await v2flush(120);
    const row = v2all('#envStatus .env-row')
      .find(el => el.textContent.indexOf('GPU') >= 0) || null;
    return {
      text: v2q('#envStatus').textContent,
      rowText: row ? row.textContent : '',
      rowClass: row ? row.querySelector('.v').className : ''
    };
  },

  async v2_env_verify_failure() {
    await v2flush();
    v2q('#settingsBtn').onclick();
    await v2flush(120);
    const row = v2all('#envStatus .env-row')
      .find(el => el.textContent.indexOf('说话人模型') >= 0) || null;
    return {
      text: v2q('#envStatus').textContent,
      rowText: row ? row.textContent : '',
      rowClass: row ? row.querySelector('.v').className : ''
    };
  },

  async v2_terms_editor() {
    const entities = [{ type: 'tool', name: '工具甲', t: 1, score: 80 }];
    const data = {
      video: { status: 'done', tags: [] }, segments: [], speakers: [],
      ocr: [], visual: [], llm_entities: entities
    };
    globalThis.__app.set({ current: 'v1', data, tab: 'asr', searchActive: false });
    render();
    const editor = v2q('#termsEditor');
    editor.open = true;
    v2fire(editor, 'toggle', {});
    await v2flush();
    const initial = v2q('#termsText').value;
    v2q('#termsText').value = '甲词\n乙词\n丙词';
    await v2q('#termsSave').onclick();
    await v2flush();
    const countAfterSave = v2q('#termsCount').textContent;
    const saveToast = v2q('#toast').textContent;
    switchTab(v2q('.tab[data-tab="ent"]'));
    v2q('#pane #entityTermsAdd').onclick();
    await v2flush();
    return {
      initial,
      count: countAfterSave,
      saveToast,
      putBody: v2body('PUT', '/api/terms'),
      toast: v2q('#toast').textContent,
      addBody: v2body('POST', '/api/terms/add')
    };
  },

  async v2_model_download() {
    const data = { video: { status: 'processing', tags: [] }, segments: [], speakers: [], ocr: [], visual: [], llm_entities: [] };
    globalThis.__app.set({ current: 'v1', data, tab: 'asr', searchActive: false, streamOn: true });
    render();
    await globalThis.__app.fns.loadList();
    openStream('v1', 0, 0);
    const source = openedStreams[openedStreams.length - 1];
    source.onmessage({ data: JSON.stringify({
      type: 'model_download', id: 'v1', percent: 42.5,
      downloaded_bytes: 713031680, expected_bytes: 1610612736, speed_bps: 12897484
    }) });
    const status = v2q('#list .job[data-id="v1"] .job-live');
    return status ? { hidden: status.hidden, text: status.textContent,
      title: status.getAttribute('title') } : { hidden: true, text: '', title: '' };
  },

  async v2_setup_confirm_gate() {
    await v2flush(160);
    const dialog = v2q('#setupConfirmDialog');
    const submit = v2q('#setupConfirmSubmit');
    const privacy = v2q('#setupConfirmPrivacy');
    const copyright = v2q('#setupConfirmCopyright');
    const status = v2q('#setupWizardStatus');
    const initial = {
      open: !!(dialog && dialog.open),
      cancelButtons: dialog
        ? v2all('#setupConfirmDialog [data-close], #setupConfirmDialog #setupConfirmCancel').length
        : -1,
      privacy: !!(privacy && privacy.checked),
      copyright: !!(copyright && copyright.checked),
      disabled: submit ? submit.disabled : null,
      status: status ? status.textContent : ''
    };
    if (privacy) {
      privacy.checked = true;
      v2fire(privacy, 'change', { target: privacy });
    }
    const afterPrivacy = { disabled: submit ? submit.disabled : null };
    if (copyright) {
      copyright.checked = true;
      v2fire(copyright, 'change', { target: copyright });
    }
    const afterBoth = { disabled: submit ? submit.disabled : null };
    if (submit) await submit.onclick();
    await v2flush(120);
    const posts = v2details().filter(row =>
      row.method === 'POST' && row.url === '/api/system/setup-wizard');
    return {
      initial,
      afterPrivacy,
      afterBoth,
      statusBefore: status ? status.textContent : '',
      posts: posts.length,
      body: posts.length ? posts[0].body : null,
      openAfter: !!(dialog && dialog.open),
      toast: v2q('#toast') ? v2q('#toast').textContent : '',
      statusAfter: status ? status.textContent : ''
    };
  },

  async v2_setup_confirm_skipped() {
    await v2flush(160);
    return {
      open: !!(v2q('#setupConfirmDialog') && v2q('#setupConfirmDialog').open),
      status: v2q('#setupWizardStatus') ? v2q('#setupWizardStatus').textContent : ''
    };
  },

  async v2_setup_confirm_error() {
    await v2flush(160);
    const dialog = v2q('#setupConfirmDialog');
    const submit = v2q('#setupConfirmSubmit');
    const privacy = v2q('#setupConfirmPrivacy');
    const copyright = v2q('#setupConfirmCopyright');
    if (privacy) {
      privacy.checked = true;
      v2fire(privacy, 'change', { target: privacy });
    }
    if (copyright) {
      copyright.checked = true;
      v2fire(copyright, 'change', { target: copyright });
    }
    if (submit) await submit.onclick();
    await v2flush(120);
    return {
      open: !!(dialog && dialog.open),
      error: v2q('#setupConfirmError') ? v2q('#setupConfirmError').textContent : '',
      disabled: submit ? submit.disabled : null,
      text: submit ? submit.textContent : ''
    };
  },

  async v2_sponsor_flow() {
    await v2flush(120);
    v2q('#settingsBtn').onclick();
    await v2flush(60);
    const tierOf = amount => v2all('.tier').find(el => el.dataset.amount === amount);
    const defaultTier = tierOf('19.9');
    const rec = defaultTier.querySelector('.tier-rec');
    const initial = {
      defaultOn: defaultTier.classList.contains('on'),
      defaultChecked: defaultTier.getAttribute('aria-checked'),
      recommended: rec ? rec.textContent : '',
      amount: v2q('#sponsorAmount').textContent,
      qrHidden: v2q('#sponsorQr').hidden,
      confirmHidden: v2q('#sponsorConfirm').hidden,
      confirmText: v2q('#sponsorConfirm').textContent.trim(),
      resetHidden: v2q('#sponsorReset').hidden,
      resetText: v2q('#sponsorReset').textContent.trim(),
      contactHidden: v2q('#sponsorContact').hidden
    };
    await v2q('#sponsorConfirm').onclick();
    await v2flush();
    const afterDefault = {
      storedTier: localStorage.getItem('sponsorTier'),
      acknowledged: localStorage.getItem('sponsorAcknowledged'),
      contactHidden: v2q('#sponsorContact').hidden,
      contactText: v2q('#sponsorContactText').textContent,
      linksHidden: v2q('#sponsorContactLinks').hidden,
      confirmHidden: v2q('#sponsorConfirm').hidden,
      resetHidden: v2q('#sponsorReset').hidden,
      hint: v2q('#sponsorHint').textContent
    };
    await v2q('#sponsorReset').onclick();
    await v2flush();
    const afterReset = {
      storedTier: localStorage.getItem('sponsorTier'),
      acknowledged: localStorage.getItem('sponsorAcknowledged'),
      contactHidden: v2q('#sponsorContact').hidden,
      defaultOn: tierOf('19.9').classList.contains('on'),
      amount: v2q('#sponsorAmount').textContent,
      confirmHidden: v2q('#sponsorConfirm').hidden,
      hint: v2q('#sponsorHint').textContent
    };
    tierOf('49.9').onclick();
    await v2flush();
    await v2q('#sponsorConfirm').onclick();
    await v2flush();
    const links = v2all('#sponsorContactLinks a');
    const phone = links.find(a => (a.getAttribute('href') || '').indexOf('tel:') === 0) || null;
    const qq = links.find(a => (a.getAttribute('href') || '').indexOf('wpa.qq.com') >= 0) || null;
    const afterTop = {
      storedTier: localStorage.getItem('sponsorTier'),
      contactHidden: v2q('#sponsorContact').hidden,
      contactText: v2q('#sponsorContactThanks').textContent,
      linksHidden: v2q('#sponsorContactLinks').hidden,
      phoneHref: phone ? phone.getAttribute('href') : '',
      phoneText: phone ? phone.textContent : '',
      qqHref: qq ? qq.getAttribute('href') : '',
      qqText: qq ? qq.textContent : ''
    };
    return { initial, afterDefault, afterReset, afterTop };
  },

  async v2_setup_wizard_reopen() {
    await v2flush(120);
    v2q('#settingsBtn').onclick();
    await v2flush(60);
    const button = v2q('#setupWizardReopen');
    const section = v2q('#settingsSection-system');
    const exists = !!button;
    const inSystem = !!(button && section && section.contains(button));
    if (button) await button.onclick();
    await v2flush();
    return {
      exists,
      inSystem,
      posted: v2records().includes('POST /api/system/setup-wizard/reopen'),
      toast: v2q('#toast').textContent
    };
  },

  async v2_subs_scope_isolation() {
    await v2flush(160);
    const live = {
      index: 1, id: 'image-1', kind: 'image', motion: 'live', label: '图1',
      name: 'a.jpg', path: 'assets/a.jpg', url: '/api/videos/v1/assets/1',
      motion_url: '/api/videos/v1/assets/1/motion', motion_frames: 12,
      duration: 10, has_audio: true
    };
    const data = {
      content_kind: 'mixed',
      manifest: {kind: 'mixed', assets: [live], main_video_path: 'video.mp4'},
      assets: [live],
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'skipped',
              vision_status: 'skipped'},
      segments: [
        {idx: 0, start: 0, end: 20, text: '主视频字幕'},
        {idx: 1, start: 0, end: 20, text: '实况字幕', source_kind: 'image',
         source_ref: 'image-1', source_label: '图1', asset_index: 1,
         image_index: 1, asset_id: 'image-1'}
      ],
      speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    render();
    await v2flush(20);
    translateState.on = false;
    translateState.items = {};
    subsState.on = true;
    const subsText = () => {
      const el = v2q('.player-subs .subs-src .subs-track');
      return el ? el.textContent : '';
    };
    player.currentTime = 5;
    v2fire(document, 'timeupdate', { target: player });
    const videoText = subsText();
    if (v2q('#carouselNext')) v2q('#carouselNext').onclick();
    await v2flush(60);
    const motion = v2q('#playerTrack .carousel-motion');
    if (motion) {
      motion.currentTime = 5;
      v2fire(document, 'timeupdate', { target: motion });
    }
    const subs = v2q('.player-subs');
    return {
      videoText,
      liveText: subsText(),
      hidden: subs ? subs.hidden : null,
      counter: v2q('#carouselCounter') ? v2q('#carouselCounter').textContent : '',
      hasMotion: !!motion
    };
  },

  async v2_subs_next_line_fallback() {
    await v2flush(120);
    const data = {
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'skipped',
              vision_status: 'skipped'},
      segments: [
        {idx: 0, start: 0, end: 10, text: '当前第一句'},
        {idx: 1, start: 10, end: 20, text: '下一句原文'},
        {idx: 2, start: 20, end: 30, text: '最后一句原文'}
      ],
      speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    player.paused = false;
    v2q('.player-wrap').classList.remove('paused');
    subsState.on = true;
    subsState.fontSize = 15;
    subsState.bgOpacity = 62;
    const snap = () => {
      const el = v2q('.player-subs');
      const text = cls => {
        const node = v2q('.player-subs .subs-' + cls + ' .subs-track');
        return node ? node.textContent : null;
      };
      return {
        hidden: el ? el.hidden : null,
        hasTrans: el ? el.dataset.hasTrans : null,
        hasNext: el ? el.dataset.subsNext : null,
        rows: v2all('.player-subs .subs-row').length,
        classes: v2all('.player-subs .subs-row').map(row => row.className),
        src: text('src'),
        trans: text('trans'),
        next: text('next')
      };
    };
    const at = time => {
      player.currentTime = time;
      v2fire(document, 'timeupdate', {target: player});
      return snap();
    };
    translateState.on = false;
    translateState.items = {};
    const noTrans = at(5);
    translateState.on = true;
    translateState.items = {0: '第一句译文'};
    const withTrans = at(5);
    translateState.items = {2: '最后一句译文'};
    const missingTrans = at(5);
    translateState.items = {};
    const lastNoNext = at(25);
    translateState.on = false;
    const lastNoNextOff = at(25);
    const backToFirst = at(5);
    return {noTrans, withTrans, missingTrans, lastNoNext, lastNoNextOff, backToFirst};
  },

  async v2_subs_next_line_scope() {
    await v2flush(160);
    const live = {
      index: 1, id: 'image-1', kind: 'image', motion: 'live', label: '图1',
      name: 'a.jpg', path: 'assets/a.jpg', url: '/api/videos/v1/assets/1',
      motion_url: '/api/videos/v1/assets/1/motion', motion_frames: 12,
      duration: 10, has_audio: true
    };
    const liveSeg = (idx, start, end, text) => ({
      idx, start, end, text, source_kind: 'image', source_ref: 'image-1',
      source_label: '图1', asset_index: 1, image_index: 1, asset_id: 'image-1'
    });
    const data = {
      content_kind: 'mixed',
      manifest: {kind: 'mixed', assets: [live], main_video_path: 'video.mp4'},
      assets: [live],
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'skipped',
              vision_status: 'skipped'},
      segments: [
        {idx: 0, start: 0, end: 10, text: '主视频一'},
        liveSeg(1, 0, 10, '实况一'),
        {idx: 2, start: 10, end: 20, text: '主视频二'},
        liveSeg(3, 10, 20, '实况二')
      ],
      speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    render();
    await v2flush(20);
    translateState.on = false;
    translateState.items = {};
    subsState.on = true;
    const read = () => {
      const text = cls => {
        const node = v2q('.player-subs .subs-' + cls + ' .subs-track');
        return node ? node.textContent : null;
      };
      return {
        src: text('src'), next: text('next'),
        rows: v2all('.player-subs .subs-row').length,
        hasNext: v2q('.player-subs') ? v2q('.player-subs').dataset.subsNext : null
      };
    };
    player.currentTime = 5;
    v2fire(document, 'timeupdate', {target: player});
    const video = read();
    if (v2q('#carouselNext')) v2q('#carouselNext').onclick();
    await v2flush(60);
    const motion = v2q('#playerTrack .carousel-motion');
    if (motion) {
      motion.currentTime = 5;
      v2fire(document, 'timeupdate', {target: motion});
    }
    const asset = read();
    return {
      video, asset,
      counter: v2q('#carouselCounter') ? v2q('#carouselCounter').textContent : '',
      hasMotion: !!motion
    };
  },

  async v2_subs_next_line_scroll() {
    await v2flush(120);
    // 逐字不同的长句：分段块之间必须能区分，避免“同文重复”掩盖切块错误。
    const longText = base => Array.from({length: 300},
      (_, i) => String.fromCharCode(base + i)).join('');
    const cur = longText(0x4e00);
    const nxt = longText(0x5000);
    const data = {
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'skipped',
              vision_status: 'skipped'},
      segments: [
        {idx: 0, start: 0, end: 4, text: cur},
        {idx: 1, start: 4, end: 8, text: nxt}
      ],
      speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    player.paused = false;
    v2q('.player-wrap').classList.remove('paused');
    translateState.on = false;
    translateState.items = {};
    subsState.on = true;
    subsState.fontSize = 15;
    subsState.bgOpacity = 62;
    let rafSeq = 0;
    globalThis.requestAnimationFrame = () => 5000 + (++rafSeq);
    globalThis.cancelAnimationFrame = () => {};
    const metrics = () => {
      v2all('.player-subs .subs-row').forEach(row => {
        row.clientWidth = 300;
        row.clientHeight = 24;
      });
      v2all('.player-subs .subs-track').forEach(track => {
        const full = track.__subsFullText != null ? track.__subsFullText : track.textContent;
        track.scrollWidth = 100 * Array.from(String(full)).length;
        track.scrollHeight = 24;
      });
    };
    const trackOf = cls => v2q('.player-subs .subs-' + cls + ' .subs-track');
    const snap = () => ({
      src: trackOf('src') ? trackOf('src').textContent : null,
      next: trackOf('next') ? trackOf('next').textContent : null,
      srcTransform: trackOf('src') ? trackOf('src').style.transform : null,
      nextTransform: trackOf('next') ? trackOf('next').style.transform : null,
      rows: v2all('.player-subs .subs-row').length,
      hasTrans: v2q('.player-subs').dataset.hasTrans,
      hasNext: v2q('.player-subs').dataset.subsNext,
      pending: globalThis.__app.subsRafPending()
    });
    player.currentTime = 0;
    v2fire(document, 'timeupdate', {target: player});
    metrics();
    v2fire(document, 'seeked', {target: player});
    metrics();
    v2fire(document, 'seeked', {target: player});
    const start = snap();
    player.currentTime = 2;
    v2fire(document, 'seeked', {target: player});
    const mid = snap();
    player.paused = true;
    v2fire(document, 'pause', {target: player});
    const paused = snap();
    player.paused = false;
    v2fire(document, 'play', {target: player});
    const resumed = snap();
    const planOf = text => globalThis.__app.fns.subsScrollPlan({
      start: 0, duration: 4, overflow: 100 * Array.from(text).length - 300,
      charPx: 100, windowPx: 300, text
    });
    const planCur = planOf(cur), planNext = planOf(nxt);
    return {
      start, mid, paused, resumed,
      planMode: planCur.mode,
      planSrcChunks: planCur.chunks.map(chunk => chunk.text),
      planNextChunks: planNext.chunks.map(chunk => chunk.text),
      midIndex: globalThis.__app.fns.subsChunkIndex(planCur, 2)
    };
  },

  async v2_job_machine_codes() {
    await v2flush(160);
    const rows = {};
    v2all('#list .job').forEach(row => {
      const live = row.querySelector('.job-live');
      rows[row.dataset.id] = {
        text: live ? live.textContent : '',
        title: live ? live.getAttribute('title') : ''
      };
    });
    return rows;
  },

  async v2_app_shutdown_terminal() {
    await v2flush(120);
    await select('v1');
    await v2flush(20);
    openStream('v1', 0, 0);
    streamOn = true;
    const appSource = openedStreams.find(source => source.url.indexOf('/api/app/events') === 0);
    const taskSource = openedStreams.find(source => source.url.indexOf('/api/videos/v1/events') === 0);
    const url = appSource ? appSource.url : '';
    if (appSource) appSource.emit('app_shutdown', { reason: '<img src=x onerror=alert(1)>' });
    await v2flush();
    const firstPaint = document.body.textContent;
    const title = document.title;
    globalThis.__app.fire(document, 'pageshow', { persisted: true });
    await v2flush();
    return {
      url,
      appClosed: !!(appSource && appSource.closed),
      taskClosed: !!(taskSource && taskSource.closed),
      intervals: intervalSpecs(),
      streamOn: globalThis.__app.peek().streamOn,
      title,
      firstPaint,
      afterPageshow: document.body.textContent,
      controlsGone: !v2q('#settingsBtn')
    };
  },

  async v2_license_search() {
    await v2flush();
    v2q('#settingsBtn').onclick();
    await v2flush(120);
    const gate = v2q('#extensionGate');
    const lockedBefore = gate.classList.contains('locked');
    const tokenDisabledBefore = v2q('#setExtensionToken').disabled;
    const gateControlsDisabled = Array.from(gate.querySelectorAll('button,input')).map(el => !!el.disabled);
    // 未付款也能直接生成配对码
    await v2q('#setExtensionToken').onclick();
    await v2flush();
    const pairFieldHidden = v2q('#extensionPairField').hidden;
    const pairCode = v2q('#extensionPairCode').value;
    const lockedAfter = gate.classList.contains('locked');
    const tokenDisabledAfter = v2q('#setExtensionToken').disabled;
    const providers = v2all('#setSearchProvider option').map(option => [option.value, option.textContent]);
    const hiddenBefore = v2q('#searchBox').hidden;
    v2q('#setWeb').checked = true;
    v2fire(v2q('#setWeb'), 'change', { target: v2q('#setWeb') });
    const hiddenAfter = v2q('#searchBox').hidden;
    v2q('#setSearchKey').value = 'sk-search';
    await v2q('#setSearchTest').onclick();
    await v2flush();
    v2q('#setAutoSummary').checked = false;
    v2q('#setTokenBudget').value = '12000';
    v2q('#setOcrDedup').checked = true;
    v2q('#setOcrScene').checked = true;
    await v2q('#setSave').onclick();
    await v2flush();
    const settingsPuts = v2details().filter(item => item.method === 'PUT' && item.url.indexOf('/api/settings') === 0);
    const legacyUnlockWrites = settingsPuts.filter(item => item.body && item.body.values
      && Object.prototype.hasOwnProperty.call(item.body.values, 'premium_unlocked'));
    return {
      lockedBefore, tokenDisabledBefore, gateControlsDisabled,
      pairFieldHidden, pairCode, lockedAfter, tokenDisabledAfter,
      pairRequests: v2records().filter(url => url === 'POST /api/settings/extension-token'),
      legacyUnlockWrites,
      providers,
      hiddenBefore,
      hiddenAfter,
      testBody: v2body('POST', '/api/settings/test-search'),
      saveBody: settingsPuts[settingsPuts.length - 1].body
    };
  },

  async v2_speaker_ai_reset() {
    const data = {
      video: { status: 'done', tags: [] },
      segments: [{ idx: 0, start: 0, end: 2, text: '发言', speaker: 0 }],
      speakers: [{ id: '0', name: '张三', label: '张三', source: 'auto' }],
      ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({ current: 'v1', data, tab: 'asr', speakerFilter: null, searchActive: false });
    render();
    const tab = v2q('#speakerTabs .speaker-tab[data-speaker="0"]');
    const badge = tab.querySelector('.ai-badge');
    const title = tab.getAttribute('title');
    speakerFilter = '0';
    renderSpeakerTabs();
    openRenameDialog();
    await submitRenameReset();
    await v2flush();
    const after = v2q('#speakerTabs .speaker-tab[data-speaker="0"]');
    return {
      hasBadge: !!badge,
      badgeText: badge ? badge.textContent : '',
      title,
      deleteRequest: v2records().filter(url => url === 'DELETE /api/videos/v1/speakers/0'),
      afterText: after ? after.textContent : '',
      afterBadge: !!(after && after.querySelector('.ai-badge'))
    };
  },

  async v2_batch_playlist() {
    v2q('#batchBtn').onclick();
    const opened = v2q('#batchDialog').open;
    v2q('#batchUrls').value = 'https://www.bilibili.com/video/BV1xx411c7mD?p=1';
    await parsePlaylist();
    await v2flush();
    const checks = v2all('#playlistBox .playlist-check');
    const playlist = {
      visible: !v2q('#playlistBox').hidden,
      count: checks.length,
      text: v2q('#playlistBox').textContent
    };
    checks[1].checked = false;
    await submitBatch();
    await v2flush();
    return {
      opened,
      playlist,
      batchBody: v2body('POST', '/api/videos/batch'),
      toast: v2q('#toast').textContent,
      closed: !v2q('#batchDialog').open
    };
  },

  async v2_batch_files() {
    await v2flush(120);
    v2q('#batchBtn').onclick();
    v2fire(v2q('#batchDrop'), 'drop', {
      preventDefault() {},
      dataTransfer: { files: [
        { name: 'a.mp4' },
        { name: 'b.mp4' }
      ] }
    });
    await v2flush(60);
    return {
      urls: v2q('#batchUrls').value,
      lastDir: v2q('#batchLastDir').textContent,
      put: v2body('PUT', '/api/settings'),
      status: v2q('#uploadStatus').textContent,
      rows: v2all('#uploadStatus .upload-row').map(row => row.className + '|' + row.textContent),
      uploads: v2records().filter(url => url.indexOf('/api/uploads?filename=') >= 0)
    };
  },

  async v2_native_file_picker() {
    await v2flush(120);
    v2q('#batchBtn').onclick();
    window.pywebview = { api: { pick_media_files: async () => ['D:\\videos\\picked.mp4'] } };
    await v2q('#batchPick').onclick();
    await v2flush(30);
    return {
      urls: v2q('#batchUrls').value,
      lastDir: v2q('#batchLastDir').textContent,
      status: v2q('#uploadStatus').textContent,
      uploads: v2records().filter(url => url.indexOf('/api/uploads') >= 0)
    };
  },

  async v2_batch_bridge_path() {
    await v2flush(120);
    v2q('#batchBtn').onclick();
    v2fire(v2q('#batchDrop'), 'drop', {
      preventDefault() {},
      dataTransfer: { files: [
        { name: 'desktop.mp4', path: 'D:\\videos\\desktop.mp4' }
      ] }
    });
    await v2flush(30);
    return {
      urls: v2q('#batchUrls').value,
      lastDir: v2q('#batchLastDir').textContent,
      status: v2q('#uploadStatus').textContent,
      uploads: v2records().filter(url => url.indexOf('/api/uploads') >= 0)
    };
  },

  async v2_frames_preview() {
    await select('v1');
    await v2flush(120);
    switchTab(v2q('.tab[data-tab="ocr"]'));
    await v2flush();
    const row = v2q('#pane .visual-row');
    const pane = v2q('#pane'), card = v2q('.transcript-card');
    pane.getBoundingClientRect = () => ({top: 100, bottom: 700, left: 0, right: 800, width: 800, height: 600});
    if (card) card.getBoundingClientRect = () => ({top: 80, bottom: 720, left: 0, right: 800, width: 800, height: 640});
    if (row) row.getBoundingClientRect = () => ({top: 300, bottom: 340, left: 20, right: 780, width: 760, height: 40});
    const frames = {
      attr: row ? row.getAttribute('data-frame') : null,
      count: v2all('#pane .visual-row[data-frame]').length
    };
    const thumbBtn = row ? row.querySelector('.visual-thumb') : null;
    const thumbImg = thumbBtn ? thumbBtn.querySelector('img') : null;
    if (row) v2fire(row, 'mouseenter', {});
    const hoverHidden = v2q('#framePreview').hidden;
    if (thumbBtn && thumbBtn.onclick) thumbBtn.onclick({stopPropagation() {}});
    const lightbox = {
      open: !!(v2q('#mediaLightbox') && v2q('#mediaLightbox').open),
      src: v2q('#mediaLightboxImg').getAttribute('src')
    };
    if (v2q('#mediaLightboxClose') && v2q('#mediaLightboxClose').onclick) v2q('#mediaLightboxClose').onclick();
    const afterClose = !(v2q('#mediaLightbox') && v2q('#mediaLightbox').open);
    return {
      frames,
      thumbSrc: thumbImg ? thumbImg.getAttribute('src') : null,
      hoverHidden,
      lightbox,
      afterClose
    };
  },

  async v2_frames_cycle() {
    await select('v1');
    await v2flush(120);
    switchTab(v2q('.tab[data-tab="ocr"]'));
    await v2flush();
    const row = v2q('#pane .visual-row');
    const pane = v2q('#pane'), card = v2q('.transcript-card');
    pane.getBoundingClientRect = () => ({top: 100, bottom: 700, left: 0, right: 800, width: 800, height: 600});
    if (card) card.getBoundingClientRect = () => ({top: 80, bottom: 720, left: 0, right: 800, width: 800, height: 640});
    if (row) row.getBoundingClientRect = () => ({top: 300, bottom: 340, left: 20, right: 780, width: 760, height: 40});
    const src = () => v2q('#framePreviewImg').getAttribute('src');
    if (row) showFramePreview(row.dataset.frame, row, row.dataset.frameKind);
    const initial = src();
    globalThis.__app.tickIntervals();
    const second = src();
    globalThis.__app.tickIntervals();
    const third = src();
    globalThis.__app.tickIntervals();
    const wrapped = src();
    const timerMs = globalThis.__app.intervalSpecs().filter(ms => ms === 700);
    hideFramePreview();
    const stopped = src();
    globalThis.__app.tickIntervals();
    return {
      initial, second, third, wrapped, timerMs,
      afterLeave: {
        hidden: v2q('#framePreview').hidden,
        src: src(),
        unchanged: src() === stopped,
        timerMs: globalThis.__app.intervalSpecs().filter(ms => ms === 700)
      }
    };
  },

  async v2_frames_absent() {
    await select('v1');
    await v2flush(120);
    switchTab(v2q('.tab[data-tab="ocr"]'));
    await v2flush();
    return {
      rows: v2all('#pane .visual-row').length,
      framed: v2all('#pane .visual-row[data-frame]').length
    };
  },

  async v2_mixed_image_assets() {
    await select('v1');
    await v2flush(120);
    switchTab(v2q('.tab[data-tab="ocr"]'));
    await v2flush();
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    const box = v2q('#assetPreview');
    const thumbs = v2all('#assetStrip .asset-thumb');
    const selection = () => ({
      counter: v2q('#carouselCounter').textContent,
      activeThumb: v2all('#assetStrip .asset-thumb[aria-current="true"]')
        .map(el => el.getAttribute('data-asset-index')),
      dialogCount: v2all('#imagePreviewDialog').length,
      time: player.currentTime,
      paused: player.paused
    });
    const rowInfo = () => v2all('#pane .visual-row').map(row => ({
      asset: row.getAttribute('data-asset-index'),
      time: row.getAttribute('data-t'),
      text: row.querySelector('.ts').textContent
    }));
    const preview = {
      visible: !box.hidden,
      title: v2q('#assetPreviewTitle').textContent,
      labels: thumbs.map(button => button.textContent.trim()),
      srcs: thumbs.map(button => {
        const img = button.querySelector('img');
        return img ? img.getAttribute('src') : null;
      })
    };
    const initial = selection();
    const initialRows = rowInfo();
    if (thumbs[1]) thumbs[1].onclick();
    await v2flush(5);
    const thumbSelect = selection();
    const thumbRows = rowInfo();
    const before = player.currentTime;
    const row2 = v2q('#pane .visual-row');
    if (row2) row2.onclick();
    await v2flush(5);
    const rowSelect2 = selection();
    if (thumbs[0]) thumbs[0].onclick();
    await v2flush(5);
    const thumbRows1 = rowInfo();
    const row1 = v2q('#pane .visual-row');
    if (row1) row1.onclick();
    await v2flush(5);
    const rowSelect1 = selection();
    return {
      preview, initial, initialRows, thumbSelect, thumbRows, rowSelect2,
      thumbRows1, rowSelect1,
      seekButtons: v2all('#pane .row[data-t]').length,
      tabCount: v2all('#tabs .tab').length,
      playerHint: v2q('#playerPhText').textContent,
      noDialogDom: v2all('#imagePreviewDialog').length === 0,
      seeked: player.currentTime !== before
    };
  },

  async v2_mixed_media_rows() {
    const assets = [
      {index: 1, id: 'image-1', kind: 'image', label: '图1', name: 'a.jpg',
       caption: '', path: 'assets/a.jpg', url: '/api/videos/v1/assets/1',
       source_ref: 'image-1', display_order: 2}
    ];
    const data = {
      content_kind: 'mixed',
      manifest: {kind: 'mixed', assets, main_video_path: 'video.mp4'},
      assets,
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], visual: [], llm_entities: [],
      ocr: [
        {start: 0, text: '图上的字', source_kind: 'image', source_ref: 'image-1',
         source_label: '图1', asset_index: 1, image_index: 1, asset_id: 'image-1',
         display_order: 2},
        {start: 12, text: '视频画面文字', frame: 'f_00012.jpg',
         source_kind: 'video', display_order: 1}
      ]
    };
    globalThis.__app.set({current: 'v1', data, tab: 'ocr', searchActive: false});
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    render();
    renderPane();
    await v2flush();
    const initialRows = v2all('#pane .visual-row');
    const initialImageRow = initialRows.find(row => row.getAttribute('data-asset-index'));
    const videoRow = initialRows.find(row => row.getAttribute('data-t'));
    const before = player.currentTime;
    if (videoRow) videoRow.onclick();
    await v2flush(5);
    const videoJump = player.currentTime;
    const videoSeeked = player.currentTime !== before;
    const thumbs = v2all('#assetStrip .asset-thumb');
    if (thumbs[0]) thumbs[0].onclick();
    await v2flush(5);
    const imageRows = v2all('#pane .visual-row');
    const imageRow = imageRows.find(row => row.getAttribute('data-asset-index'));
    const beforeImage = player.currentTime;
    if (imageRow) imageRow.onclick();
    await v2flush(5);
    const imageClick = {
      counter: v2q('#carouselCounter').textContent,
      activeThumb: v2all('#assetStrip .asset-thumb[aria-current="true"]')
        .map(el => el.getAttribute('data-asset-index')),
      dialogCount: v2all('#imagePreviewDialog').length,
      time: player.currentTime,
      paused: player.paused
    };
    return {
      initialImageRow: initialImageRow ? {
        asset: initialImageRow.getAttribute('data-asset-index')
      } : null,
      imageRow: imageRow ? {
        asset: imageRow.getAttribute('data-asset-index'),
        time: imageRow.getAttribute('data-t'),
        text: imageRow.querySelector('.ts').textContent
      } : null,
      videoRow: videoRow ? {
        asset: videoRow.getAttribute('data-asset-index'),
        time: videoRow.getAttribute('data-t'),
        text: videoRow.querySelector('.ts').textContent
      } : null,
      imageRowsAfterVideo: imageRows.length,
      imageClick,
      imageSeeked: player.currentTime !== beforeImage,
      videoJump,
      videoSeeked,
      previewLabels: v2all('#assetStrip .asset-thumb-label').map(el => el.textContent)
    };
  },

  async v2_qa_image_cite() {
    const assets = [
      {index: 1, name: 'cover.jpg', url: '/api/videos/v1/assets/1'},
      {index: 2, name: 'chart.png', url: '/api/videos/v1/assets/2'}
    ];
    const data = {
      content_kind: 'image', assets,
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    v2q('#sumViewQa').onclick();
    await v2flush();
    const box = v2q('#qaBody');
    const imageCites = v2all('#qaBody .qa-image-cite');
    const timeCites = v2all('#qaBody .qa-cite');
    const before = player.currentTime;
    if (imageCites[0]) v2fire(box, 'click', { target: imageCites[0] });
    await v2flush(5);
    const imageSelected = {
      counter: v2q('#carouselCounter').textContent,
      activeThumb: v2all('#assetStrip .asset-thumb[aria-current="true"]')
        .map(el => el.getAttribute('data-asset-index')),
      dialogCount: v2all('#imagePreviewDialog').length,
      time: player.currentTime,
      seeked: player.currentTime !== before,
      paused: player.paused
    };
    const timeBefore = player.currentTime;
    if (timeCites[0]) v2fire(box, 'click', { target: timeCites[0] });
    await v2flush(5);
    return {
      imageCites: imageCites.map(button => [button.textContent, button.getAttribute('data-asset-index')]),
      timeCites: timeCites.map(button => button.getAttribute('data-t')),
      imageSelected,
      timeJump: player.currentTime,
      timeJumped: player.currentTime !== timeBefore,
      rowAssets: v2all('#qaBody .qa-image-cite[data-asset-index]').length
    };
  },

  async v2_asset_click_selects_only() {
    const assets = [1, 2, 3].map(i => ({
      index: i, id: 'img-' + i, kind: 'image', label: '图' + i,
      caption: i === 1 ? '第一张说明' : '', name: i + '.webp',
      url: '/api/videos/v1/assets/' + i
    }));
    const data = {
      content_kind: 'image', assets,
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const player = v2q('#player');
    const state = () => ({
      counter: v2q('#carouselCounter').textContent,
      activeThumb: v2all('#assetStrip .asset-thumb[aria-current="true"]')
        .map(el => el.getAttribute('data-asset-index')),
      scrollLeft: v2q('#playerTrack').scrollLeft,
      dialogCount: v2all('#imagePreviewDialog').length,
      lightboxOpen: !!(v2q('#mediaLightbox') && v2q('#mediaLightbox').open),
      time: player.currentTime,
      paused: player.paused
    });
    const close = () => {
      const button = v2q('#mediaLightboxClose');
      if (button && button.onclick) button.onclick({target: button, preventDefault() {}});
    };
    const initial = state();
    const main = v2q('#playerTrack .carousel-slide.on .carousel-open');
    if (main) main.onclick();
    await v2flush(2);
    const afterMain = state();
    close();
    const thumbs = v2all('#assetStrip .asset-thumb');
    if (thumbs[2]) thumbs[2].onclick();
    await v2flush(2);
    const afterThumb3 = state();
    close();
    if (thumbs[0]) thumbs[0].onclick();
    await v2flush(2);
    const afterThumb1 = state();
    const track = v2q('#playerTrack');
    const hud = v2q('.carousel-hud');
    return {
      initial, afterMain, afterThumb3, afterThumb1,
      noDialogDom: v2all('#imagePreviewDialog').length === 0,
      captionOverlays: v2all('#playerTrack .carousel-caption').length,
      hudOutsideTrack: !!(track && hud && !track.contains(hud))
    };
  },

  async v2_carousel_layout_and_title() {
    const still = {index: 1, id: 'still', kind: 'image', motion: 'still',
                   label: '图1', name: '1.webp', url: '/api/videos/v1/assets/1'};
    const animation = {index: 2, id: 'anim', kind: 'image', motion: 'animation',
                       label: '图2', name: '2.webp', url: '/api/videos/v1/assets/2'};
    const live = {index: 2, id: 'live', kind: 'image', motion: 'live',
                  label: '图2', name: '2.webp', url: '/api/videos/v1/assets/2',
                  motion_url: '/api/videos/v1/assets/2/motion'};
    const makeData = assets => ({
      content_kind: 'image', assets,
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    });
    const wrap = v2q('.player-wrap'), card = v2q('.video-card'), stack = v2q('.center-stack');
    const snap = () => ({
      wrap: wrap.classList.contains('carousel-active'),
      card: card.classList.contains('carousel-active'),
      stack: stack.classList.contains('carousel-active'),
      title: v2q('#assetPreviewTitle').textContent
    });
    globalThis.__app.set({current: 'v1', data: makeData([still, animation]),
      tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const animationOnly = snap();
    globalThis.__app.set({data: makeData([still, live])});
    render();
    await v2flush(5);
    const withLive = snap();
    globalThis.__app.set({data: {
      content_kind: 'video',
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    }});
    render();
    await v2flush(5);
    const videoTask = snap();
    return {animationOnly, withLive, videoTask};
  },

  async v2_global_search_image_select() {
    await v2flush(60);
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    const evt = {key: 'k', ctrlKey: true, preventDefault() { this.defaultPrevented = true; }};
    v2fire(document, 'keydown', evt);
    v2q('#globalSearchInput').value = '图';
    v2fire(v2q('#globalSearchForm'), 'submit', {preventDefault() {}});
    await v2flush(30);
    const item = v2q('#globalSearchResults .gs-item');
    if (!item) return {missing: true};
    const rendered = item.textContent;
    item.onclick();
    await v2flush(10);
    return {
      missing: false,
      rendered,
      counter: v2q('#carouselCounter').textContent,
      activeThumb: v2all('#assetStrip .asset-thumb[aria-current="true"]')
        .map(el => el.getAttribute('data-asset-index')),
      dialogCount: v2all('#imagePreviewDialog').length,
      time: player.currentTime,
      paused: player.paused
    };
  },

  async v2_qa_404_hint() {
    const data = {
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'skipped'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    v2q('#sumViewQa').onclick();
    await v2flush();
    v2q('#qaInput').value = '旧进程上的问题';
    v2fire(v2q('#qaForm'), 'submit', { preventDefault() {} });
    await v2flush(30);
    return {
      state: v2q('#qaStatus').dataset.state,
      text: v2q('#qaStatusText').textContent,
      toast: v2q('#toast').textContent,
      messages: v2all('#qaBody .qa-msg').length,
      input: v2q('#qaInput').value,
      retryHidden: v2q('#qaRetry').hidden,
      cancelHidden: v2q('#qaCancel').hidden,
      clearHidden: v2q('#qaClearStatus').hidden,
      posts: v2records().filter(url => url === 'POST /api/videos/v1/qa/stream').length
    };
  },

  async v2_last_vid_restore() {
    await v2flush(120);
    const player = v2q('#player');
    return {
      current: globalThis.__app.peek().current,
      search: location.search,
      href: location.href,
      stored: localStorage.getItem('last_vid'),
      summaryGets: v2records().filter(url =>
        url === 'GET /api/videos/aaaa11112222/summary').length,
      summarizePosts: v2records().filter(url =>
        url.indexOf('POST ') === 0 && url.indexOf('/summarize') >= 0).length,
      playerSrc: player ? player.src : null,
      status: globalThis.__app.peek().data && globalThis.__app.peek().data.video
        ? globalThis.__app.peek().data.video.status : ''
    };
  },

  async v2_deep_link_priority() {
    await v2flush(120);
    return {
      current: globalThis.__app.peek().current,
      search: location.search,
      stored: localStorage.getItem('last_vid')
    };
  },

  async v2_last_vid_404_cleanup() {
    await v2flush(120);
    return {
      current: globalThis.__app.peek().current,
      search: location.search,
      stored: localStorage.getItem('last_vid'),
      pane: v2q('#pane').textContent,
      rows: v2all('#list .job.active').length
    };
  },

  async v2_select_syncs_last_vid() {
    await v2flush(60);
    await select('aaaa11112222');
    await v2flush(20);
    const first = {
      current: globalThis.__app.peek().current,
      search: location.search,
      stored: localStorage.getItem('last_vid')
    };
    await select('bbbb33334444');
    await v2flush(20);
    const second = {
      current: globalThis.__app.peek().current,
      search: location.search,
      stored: localStorage.getItem('last_vid')
    };
    return { first, second };
  },

  async v2_carousel_paging() {
    const assets = [1, 2, 3, 4].map(i => ({
      index: i, id: 'img-' + i, kind: 'image', label: '图' + i,
      name: i + '.webp', path: 'assets/' + i + '.webp',
      url: '/api/videos/v1/assets/' + i
    }));
    const data = {
      content_kind: 'image',
      assets, manifest: {kind: 'image', assets},
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const carousel = v2q('#playerCarousel');
    if (!carousel) return {missing: true};
    const track = v2q('#playerTrack');
    const counter = v2q('#carouselCounter');
    const prev = v2q('#carouselPrev'), next = v2q('#carouselNext');
    const state = () => ({
      counter: counter ? counter.textContent : '',
      scrollLeft: track ? track.scrollLeft : -1,
      prevDisabled: prev ? prev.disabled : null,
      nextDisabled: next ? next.disabled : null,
      activeDot: v2all('#carouselDots [data-dot-index]')
        .filter(el => el.getAttribute('aria-current') === 'true')
        .map(el => el.getAttribute('data-dot-index')),
      activeThumb: v2all('#assetStrip .asset-thumb[aria-current="true"]')
        .map(el => el.getAttribute('data-asset-index')),
      playerSrc: v2q('#player').src,
      playerTime: v2q('#player').currentTime,
      playerHidden: v2q('#player').hidden
    });
    const initial = state();
    if (next) next.onclick();
    const afterNext = state();
    v2fire(document, 'keydown', {key: 'ArrowRight', target: document.body, preventDefault() {}});
    const afterKey = state();
    v2fire(document, 'keydown', {key: 'ArrowRight', target: v2q('#url'), preventDefault() {}});
    const afterInput = state();
    v2q('#importDialog').showModal();
    v2fire(document, 'keydown', {key: 'ArrowRight', target: document.body, preventDefault() {}});
    const afterDialog = state();
    v2q('#importDialog').close();
    if (prev) prev.onclick();
    if (prev) prev.onclick();
    const afterPrev = state();
    return {
      missing: false,
      visible: !carousel.hidden,
      slides: v2all('#playerTrack .carousel-slide').length,
      imgs: v2all('#playerTrack .carousel-slide img').map(img => img.getAttribute('src')),
      dots: v2all('#carouselDots [data-dot-index]').length,
      labels: v2all('#carouselDots [data-dot-index]').map(el => el.getAttribute('aria-label')),
      prevLabel: prev ? prev.getAttribute('aria-label') : null,
      nextLabel: next ? next.getAttribute('aria-label') : null,
      initial, afterNext, afterKey, afterInput, afterDialog, afterPrev,
      fakeTimes: v2all('#playerTrack .carousel-slide[data-t]').length
    };
  },

  async v2_carousel_live_media() {
    const assets = [
      {index: 1, id: 'still', kind: 'image', motion: 'still', label: '图1',
       name: '1.webp', url: '/api/videos/v1/assets/1'},
      {index: 2, id: 'anim', kind: 'image', motion: 'animation', label: '图2',
       name: '2.webp', url: '/api/videos/v1/assets/2'},
      {index: 3, id: 'live', kind: 'image', motion: 'live', label: '图3',
       name: '3.webp', url: '/api/videos/v1/assets/3',
       motion_url: '/api/videos/v1/assets/3/motion', motion_frames: 24,
       duration: 3.2, has_audio: true}
    ];
    const data = {
      content_kind: 'image', assets, manifest: {kind: 'image', assets},
      video: {id: 'v1', status: 'done', tags: [], video_path: '',
              ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const carousel = v2q('#playerCarousel');
    if (!carousel) return {missing: true};
    const slides = v2all('#playerTrack .carousel-slide');
    const motion = v2q('#playerTrack .carousel-motion');
    const player = v2q('#player');
    const motionInfo = motion ? {
      src: motion.getAttribute('src'),
      controls: motion.hasAttribute('controls'),
      playsinline: motion.hasAttribute('playsinline'),
      muted: motion.hasAttribute('muted') || motion.muted === true
    } : null;
    if (v2q('#carouselNext')) v2q('#carouselNext').onclick();
    if (v2q('#carouselNext')) v2q('#carouselNext').onclick();
    const atLive = v2q('#carouselCounter').textContent;
    if (motion) motion.play();
    const playing = motion ? motion.paused : null;
    if (v2q('#carouselPrev')) v2q('#carouselPrev').onclick();
    const pausedAfterPaging = motion ? motion.paused : null;
    if (motion) motion.play();
    if (v2q('#assetStrip .asset-thumb')) v2q('#assetStrip .asset-thumb').onclick();
    const pausedAfterThumb = motion ? motion.paused : null;
    return {
      missing: false,
      slides: slides.length,
      slideKinds: slides.map(slide => slide.getAttribute('data-slide-kind')),
      atLive,
      motion: motionInfo,
      playing,
      pausedAfterPaging,
      pausedAfterThumb,
      playerSrc: player.src,
      playerHidden: player.hidden,
      playerTime: player.currentTime,
      fakeTimes: v2all('#playerTrack .carousel-slide[data-t]').length,
      duration: globalThis.__app.peek().data.assets[2].duration,
      hasAudio: globalThis.__app.peek().data.assets[2].has_audio
    };
  },

  async v2_asset_relative_path_fallback() {
    const assets = [
      {index: 1, id: 'a', kind: 'image', label: '图1', name: 'a.webp',
       path: 'assets/a.webp'}
    ];
    const data = {
      content_kind: 'image', assets,
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const thumbImg = v2q('#assetStrip .asset-thumb img');
    const slide = v2q('#playerTrack .carousel-slide img');
    const thumb = v2q('#assetStrip .asset-thumb');
    if (thumb) thumb.onclick();
    return {
      thumb: thumbImg ? thumbImg.getAttribute('src') : null,
      slide: slide ? slide.getAttribute('src') : null,
      counter: v2q('#carouselCounter').textContent,
      dialogCount: v2all('#imagePreviewDialog').length
    };
  },

  async v2_mixed_carousel_pauses_video() {
    const assets = [
      {index: 1, id: 'a', kind: 'image', label: '图1', name: 'a.jpg',
       url: '/api/videos/v1/assets/1'},
      {index: 2, id: 'b', kind: 'image', label: '图2', name: 'b.jpg',
       url: '/api/videos/v1/assets/2'}
    ];
    const data = {
      content_kind: 'mixed', assets,
      manifest: {kind: 'mixed', assets, main_video_path: 'video.mp4'},
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    render();
    await v2flush(5);
    const carousel = v2q('#playerCarousel');
    if (!carousel) return {missing: true};
    const slides = v2all('#playerTrack .carousel-slide');
    const state = () => ({
      counter: v2q('#carouselCounter').textContent,
      paused: player.paused,
      hidden: player.hidden,
      parent: player.parentNode ? player.parentNode.className : ''
    });
    const initial = state();
    player.play();
    const playing = player.paused;
    if (v2q('#carouselNext')) v2q('#carouselNext').onclick();
    const afterNext = state();
    if (v2q('#carouselPrev')) v2q('#carouselPrev').onclick();
    const afterBack = state();
    return {
      missing: false,
      slides: slides.length,
      firstKind: slides[0] ? slides[0].getAttribute('data-slide-kind') : null,
      initial, playing, afterNext, afterBack,
      playerElementReused: v2q('#player') === player
    };
  },

  async v2_description_display() {
    const longText = '简介包含 <b>标签</b><img src=x onerror="alert(1)"> 与 ' +
      '很长的说明文字。'.repeat(30);
    const data = {
      content_kind: 'video',
      video: {id: 'v1', status: 'done', tags: ['标签一'], description: longText,
              ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const box = v2q('#videoDescription');
    if (!box) return {missing: true};
    const text = v2q('#videoDescriptionText');
    const toggle = v2q('#videoDescriptionToggle');
    const shown = {
      hidden: box.hidden,
      text: text ? text.textContent : '',
      toggleHidden: toggle ? toggle.hidden : null,
      expanded: toggle ? toggle.getAttribute('aria-expanded') : null,
      injected: v2all('#videoDescription img, #videoDescription b, #videoDescription script').length
    };
    if (toggle) toggle.onclick();
    const expanded = {
      className: box.className,
      toggle: toggle ? toggle.textContent : '',
      aria: toggle ? toggle.getAttribute('aria-expanded') : null,
      dataExpanded: box.dataset.expanded,
      maxHeight: text ? text.style.maxHeight : null
    };
    if (toggle) toggle.onclick();
    const collapsed = {
      className: box.className,
      toggle: toggle ? toggle.textContent : '',
      aria: toggle ? toggle.getAttribute('aria-expanded') : null,
      dataExpanded: box.dataset.expanded,
      maxHeight: text ? text.style.maxHeight : null
    };
    if (toggle) toggle.onclick();
    const reExpanded = {
      className: box.className,
      toggle: toggle ? toggle.textContent : '',
      aria: toggle ? toggle.getAttribute('aria-expanded') : null,
      dataExpanded: box.dataset.expanded,
      maxHeight: text ? text.style.maxHeight : null
    };
    render();
    globalThis.__app.fns.refreshDescriptionToggle();
    const afterRenderResize = {
      className: box.className,
      toggle: toggle ? toggle.textContent : '',
      aria: toggle ? toggle.getAttribute('aria-expanded') : null,
      maxHeight: text ? text.style.maxHeight : null
    };
    if (toggle) toggle.onclick();
    const collapsedAgain = {
      className: box.className,
      toggle: toggle ? toggle.textContent : '',
      aria: toggle ? toggle.getAttribute('aria-expanded') : null
    };
    data.video.description = '';
    globalThis.__app.set({data});
    render();
    await v2flush(2);
    const empty = {
      hidden: box.hidden,
      text: text ? text.textContent : '',
      toggleHidden: toggle ? toggle.hidden : null
    };
    delete data.video.description;
    data.manifest = {kind: 'image', description: '来自 manifest 的简介'};
    globalThis.__app.set({data});
    render();
    await v2flush(2);
    const fromManifest = {
      hidden: box.hidden,
      text: text ? text.textContent : ''
    };
    return {missing: false, shown, expanded, collapsed, reExpanded,
      afterRenderResize, collapsedAgain, empty, fromManifest};
  },

  async v2_carousel_eager_active_image() {
    const assets = [1, 2, 3].map(i => ({
      index: i, id: 'img-' + i, kind: 'image', label: '图' + i,
      name: i + '.webp', url: '/api/videos/v1/assets/' + i
    }));
    const data = {
      content_kind: 'image', assets,
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const carousel = v2q('#playerCarousel');
    if (!carousel) return {missing: true};
    const loadings = () => v2all('#playerTrack .carousel-slide').map(slide => {
      const img = slide.querySelector('img');
      return img ? img.getAttribute('loading') : null;
    });
    const initial = loadings();
    const thumbLoadings = v2all('#assetStrip .asset-thumb img')
      .map(img => img.getAttribute('loading'));
    if (v2q('#carouselNext')) v2q('#carouselNext').onclick();
    const afterNext = loadings();
    return {missing: false, initial, thumbLoadings, afterNext};
  },

  async v2_carousel_image_error_retry() {
    const assets = [
      {index: 1, id: 'a', kind: 'image', label: '图1', name: 'a.webp',
       url: '/api/videos/v1/assets/1'},
      {index: 2, id: 'b', kind: 'image', label: '图2', name: 'b.webp',
       url: '/api/videos/v1/assets/2'}
    ];
    const data = {
      content_kind: 'image', assets,
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const slide = v2q('#playerTrack .carousel-slide.on');
    const img = slide ? slide.querySelector('.carousel-img') : null;
    const fail = slide ? slide.querySelector('.media-error') : null;
    const open = slide ? slide.querySelector('.carousel-open') : null;
    if (!img || !fail || !open) return {missing: true};
    v2fire(img, 'error', {});
    const broken = {
      failHidden: fail.hidden,
      failText: fail.textContent,
      imgDisplay: String(img.style.display || ''),
      slideHidden: slide.hidden,
      openAria: open.getAttribute('aria-label')
    };
    open.onclick();
    const retried = {
      src: img.getAttribute('src'),
      failHidden: fail.hidden,
      dialogCount: v2all('#imagePreviewDialog').length
    };
    v2fire(img, 'load', {});
    const loaded = {failHidden: fail.hidden};
    v2fire(img, 'error', {});
    const failedAgain = {failHidden: fail.hidden};
    const thumb = v2q('#assetStrip .asset-thumb');
    const thumbImg = thumb ? thumb.querySelector('img') : null;
    if (!thumb || !thumbImg) return {missing: true, broken, retried, loaded, failedAgain};
    v2fire(thumbImg, 'error', {});
    const thumbFail = thumb.querySelector('.asset-thumb-fail');
    const thumbBroken = {
      failHidden: thumbFail ? thumbFail.hidden : null,
      failText: thumbFail ? thumbFail.textContent : '',
      imgDisplay: String(thumbImg.style.display || '')
    };
    thumb.onclick();
    const thumbRetry = {
      src: thumbImg.getAttribute('src'),
      failHidden: thumbFail.hidden,
      dialogCount: v2all('#imagePreviewDialog').length
    };
    return {missing: false, broken, retried, loaded, failedAgain, thumbBroken, thumbRetry};
  },

  async v2_carousel_live_video_error_retry() {
    const assets = [
      {index: 1, id: 'live', kind: 'image', motion: 'live', label: '图1',
       name: '1.webp', url: '/api/videos/v1/assets/1',
       motion_url: '/api/videos/v1/assets/1/motion'}
    ];
    const data = {
      content_kind: 'image', assets,
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const video = v2q('#playerTrack .carousel-motion');
    const retry = v2q('#playerTrack .media-retry');
    if (!video || !retry) return {missing: true};
    v2fire(video, 'error', {});
    const broken = {hidden: retry.hidden, text: retry.textContent};
    retry.onclick();
    const retried = {src: video.getAttribute('src'), hidden: retry.hidden};
    v2fire(video, 'loadeddata', {});
    const loaded = {hidden: retry.hidden};
    return {missing: false, broken, retried, loaded};
  },

  async v2_keyboard_media_scope() {
    const assets = [
      {index: 1, id: 'still', kind: 'image', label: '图1', name: '1.webp',
       url: '/api/videos/v1/assets/1'},
      {index: 2, id: 'live', kind: 'image', motion: 'live', label: '图2',
       name: '2.webp', url: '/api/videos/v1/assets/2',
       motion_url: '/api/videos/v1/assets/2/motion'}
    ];
    const data = {
      content_kind: 'mixed', assets,
      manifest: {kind: 'mixed', assets, main_video_path: 'video.mp4'},
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    render();
    await v2flush(5);
    if (!v2q('#playerCarousel')) return {missing: true};
    const press = (key, target) => v2fire(document, 'keydown',
      {key, target: target || document.body, preventDefault() {}});
    const counter = () => v2q('#carouselCounter').textContent;
    press(' ');
    const mainPlaying = !player.paused;
    press(' ');
    const mainPaused = player.paused;
    v2q('#carouselNext').onclick();
    press(' ');
    const stillSpace = {paused: player.paused, counter: counter()};
    press('ArrowRight', player);
    const videoFocusArrow = {counter: counter()};
    press(' ', player);
    const videoFocusSpace = {paused: player.paused, counter: counter()};
    v2q('#carouselNext').onclick();
    const motion = v2q('#playerTrack .carousel-motion');
    const liveAutoplay = motion ? !motion.paused : null;
    press(' ');
    const livePaused = motion ? motion.paused : null;
    press(' ');
    const livePlaying = motion ? !motion.paused : null;
    v2q('#carouselPrev').onclick();
    v2q('#carouselPrev').onclick();
    player.play();
    globalThis.__app.set({data: {
      content_kind: 'video',
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    }});
    render();
    const resetPaused = player.paused;
    player.play();
    render();
    const videoReRenderPaused = player.paused;
    return {
      missing: false,
      mainPlaying, mainPaused, stillSpace, videoFocusArrow, videoFocusSpace,
      liveAutoplay, livePlaying, livePaused, resetPaused, videoReRenderPaused,
      carouselHidden: v2q('#playerCarousel').hidden
    };
  },

  async v2_live_without_local_motion_keeps_still() {
    const assets = [
      {index: 1, id: 'live', kind: 'image', motion: 'live', label: '图1',
       name: '1.webp', url: '/api/videos/v1/assets/1',
       live_video_url: 'https://cdn.example.com/1.mp4',
       live_video_path: 'assets/1.mp4'}
    ];
    const data = {
      content_kind: 'image', assets,
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const slide = v2q('#playerTrack .carousel-slide.on');
    const img = slide ? slide.querySelector('.carousel-img') : null;
    const warning = v2q('#carouselNotice');
    return {
      missing: !slide,
      kind: slide ? slide.getAttribute('data-slide-kind') : null,
      video: !!v2q('#playerTrack .carousel-motion'),
      img: img ? img.getAttribute('src') : null,
      warning: warning ? warning.textContent : '',
      warningHidden: warning ? warning.hidden : null,
      noticeOutsideTrack: !!(warning && !v2q('#playerTrack').contains(warning)),
      captionOverlays: v2all('#playerTrack .carousel-caption').length,
      playerSrc: v2q('#player').src
    };
  },

  async v2_carousel_signature_includes_text() {
    const assets = [
      {index: 1, id: 'a', kind: 'image', label: '图1', caption: '旧说明',
       name: 'a.webp', url: '/api/videos/v1/assets/1'}
    ];
    const data = {
      content_kind: 'image', assets,
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const snap = () => {
      const slide = v2q('#playerTrack .carousel-slide.on');
      const open = slide ? slide.querySelector('.carousel-open') : null;
      return {
        openAria: open ? open.getAttribute('aria-label') : '',
        slideAria: slide ? slide.getAttribute('aria-label') : '',
        captionOverlays: v2all('#playerTrack .carousel-caption').length
      };
    };
    const initial = snap();
    data.assets[0].label = '图A';
    data.assets[0].caption = '新说明';
    globalThis.__app.set({data});
    render();
    await v2flush(2);
    const updated = snap();
    return {initial, updated};
  },

  async v2_description_resize_recompute() {
    const data = {
      content_kind: 'video',
      video: {id: 'v1', status: 'done', tags: [], description: '短简介',
              ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const text = v2q('#videoDescriptionText');
    const toggle = v2q('#videoDescriptionToggle');
    if (!text || !toggle || !globalThis.__app.fns.refreshDescriptionToggle)
      return {missing: true};
    const before = {hidden: toggle.hidden};
    text.scrollHeight = 620;
    text.clientHeight = 600;
    globalThis.__app.fns.refreshDescriptionToggle();
    const grown = {hidden: toggle.hidden, text: toggle.textContent};
    text.scrollHeight = 600;
    text.clientHeight = 600;
    globalThis.__app.fns.refreshDescriptionToggle();
    const shrunk = {hidden: toggle.hidden};
    return {missing: false, before, grown, shrunk};
  },

  async v2_video_rows_still_seek() {
    const data = {
      content_kind: 'video',
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'skipped'},
      segments: [{idx: 0, start: 0, end: 2, text: '第一段', speaker: null}],
      speakers: [],
      ocr: [{start: 5, text: '画面文字五', frame: 'f_00005.jpg'}],
      visual: [],
      llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'ocr', searchActive: false});
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    render();
    renderPane();
    await v2flush();
    const row = v2q('#pane .visual-row');
    const before = player.currentTime;
    if (row) row.onclick();
    await v2flush(5);
    return {
      previewHidden: v2q('#assetPreview').hidden,
      ts: row ? row.querySelector('.ts').textContent : '',
      dataT: row ? row.getAttribute('data-t') : null,
      assetAttr: row ? row.getAttribute('data-asset-index') : null,
      jumped: player.currentTime,
      seeked: player.currentTime !== before,
      playerHint: v2q('#playerPhText').textContent
    };
  },

  async v3_entity_links_contract() {
    const entities = [
      { type: 'tool', name: '官网工具', t: 5, score: 88, url: 'https://example.com/tool' },
      { type: 'term', name: '危险实体', t: 9, score: 70, url: 'javascript:alert(1)' },
      { type: 'term', name: '相对路径', t: 10, score: 65, url: '/relative/path' },
      { type: 'term', name: '锚点实体', t: 11, score: 64, url: '#fragment' },
      { type: 'term', name: '无链接实体', t: 12, score: 66 }
    ];
    const data = {
      content_kind: 'video',
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'skipped'},
      segments: [{idx: 0, start: 0, end: 2, text: '语音', speaker: null}],
      speakers: [], ocr: [], visual: [], llm_entities: entities
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    switchTab(v2q('.tab[data-tab="ent"]'));
    const chips = v2all('#pane .ent-chip');
    const byName = name => chips.find(chip => chip.textContent.indexOf(name) >= 0);
    const read = name => {
      const chip = byName(name);
      const link = chip ? chip.querySelector('.ent-link') : null;
      const search = chip ? chip.querySelector('.ent-search') : null;
      return {
        linkTag: link ? link._tag : null,
        linkHref: link ? link.getAttribute('href') : null,
        ariaDisabled: link ? link.getAttribute('aria-disabled') : null,
        linkClass: link ? link.className : '',
        searchHref: search ? search.getAttribute('href') : null
      };
    };
    const legend = v2q('#pane .ent-legend');
    globalThis.__app.set({ summary: {
      status: 'done', model: 'mock', provider: 'test', overview: '概要',
      highlights: [], chapters: [], tools: [], takeaways: [], sources: [],
      entities, scoring: {}
    } });
    globalThis.__app.fns.renderSummary();
    const sumLegend = v2q('#sumBody .ent-legend');
    return {
      valid: read('官网工具'),
      unsafe: read('危险实体'),
      relative: read('相对路径'),
      fragment: read('锚点实体'),
      plain: read('无链接实体'),
      legend: legend ? legend.textContent : '',
      sumLegend: sumLegend ? sumLegend.textContent : ''
    };
  },

  async v3_carousel_pending_settled() {
    globalThis.CSS = { supports: () => true };
    const assets = [1, 2, 3, 4].map(i => ({
      index: i, id: 'img-' + i, kind: 'image', label: '图' + i,
      name: i + '.webp', url: '/api/videos/v1/assets/' + i
    }));
    const data = {
      content_kind: 'image', assets,
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const track = v2q('#playerTrack');
    const state = () => ({
      counter: v2q('#carouselCounter').textContent,
      settledDots: v2all('#carouselDots [data-dot-index]')
        .filter(el => el.getAttribute('aria-current') === 'true')
        .map(el => el.getAttribute('data-dot-index')),
      pendingDots: v2all('#carouselDots [data-dot-index].pending')
        .map(el => el.getAttribute('data-dot-index')),
      settledThumbs: v2all('#assetStrip .asset-thumb[aria-current="true"]')
        .map(el => el.getAttribute('data-asset-index')),
      pendingThumbs: v2all('#assetStrip .asset-thumb.pending')
        .map(el => el.getAttribute('data-asset-index'))
    });
    const initial = state();
    v2q('#carouselNext').onclick();
    const afterClick = state();
    track.scrollLeft = 800;
    v2fire(track, 'scroll', {});
    const midScroll = state();
    v2fire(track, 'scrollend', {});
    const afterEnd = state();
    v2q('#carouselNext').onclick();
    v2q('#carouselNext').onclick();
    const rapidPending = state();
    track.scrollLeft = 800;
    v2fire(track, 'scroll', {});
    v2fire(track, 'scrollend', {});
    const staleEnd = state();
    track.scrollLeft = 2400;
    v2fire(track, 'scroll', {});
    v2fire(track, 'scrollend', {});
    const rapidSettled = state();
    return {initial, afterClick, midScroll, afterEnd, rapidPending, staleEnd, rapidSettled};
  },

  async v3_asset_visual_rows() {
    const assets = [
      {index: 1, id: 'image-1', kind: 'image', motion: 'still', label: '图1',
       name: '1.webp', url: '/api/videos/v1/assets/1'},
      {index: 2, id: 'image-2', kind: 'image', motion: 'animation', label: '图2',
       name: '2.webp', url: '/api/videos/v1/assets/2'},
      {index: 3, id: 'image-3', kind: 'image', motion: 'still', label: '图3',
       name: '3.webp', url: '/api/videos/v1/assets/3'},
      {index: 4, id: 'image-4', kind: 'image', motion: 'live', label: '图4',
       name: '4.webp', url: '/api/videos/v1/assets/4',
       motion_url: '/api/videos/v1/assets/4/motion'}
    ];
    const data = {
      content_kind: 'image', assets,
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], visual: [],
      ocr: [
        {start: 1, text: '静态一', source_kind: 'image', source_ref: 'image-1',
         source_label: '图1', asset_index: 1, asset_id: 'image-1'},
        {start: 2, text: '动图一', source_kind: 'image', source_ref: 'image-2',
         source_label: '图2', asset_index: 2, asset_id: 'image-2'},
        {start: 3, text: '静态二', source_kind: 'image', source_ref: 'image-3',
         source_label: '图3', asset_index: 3, asset_id: 'image-3'},
        {start: 4, text: '实况二', source_kind: 'image', source_ref: 'image-4',
         source_label: '图4', asset_index: 4, asset_id: 'image-4'}
      ],
      llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'ocr', searchActive: false});
    render();
    await v2flush(5);
    const rowsNow = () => v2all('#pane .visual-row');
    const rowInfo = () => rowsNow().map(row => ({
      ts: row.querySelector('.ts').textContent,
      asset: row.getAttribute('data-asset-index'),
      frame: row.getAttribute('data-frame'),
      frameKind: row.getAttribute('data-frame-kind')
    }));
    const pane = v2q('#pane'), card = v2q('.transcript-card');
    pane.getBoundingClientRect = () => ({top: 100, bottom: 700, left: 0, right: 800, width: 800, height: 600});
    if (card) card.getBoundingClientRect = () => ({top: 80, bottom: 720, left: 0, right: 800, width: 800, height: 640});
    const placeRows = () => rowsNow().forEach((row, i) => {
      const top = 300 + i * 50;
      row.getBoundingClientRect = () => ({top, bottom: top + 40, left: 20, right: 780, width: 760, height: 40});
    });
    placeRows();
    const byAsset = {};
    byAsset['1'] = rowInfo();
    const pick = async index => {
      const thumb = v2all('#assetStrip .asset-thumb')[index];
      if (thumb) thumb.onclick();
      await v2flush(5);
      placeRows();
      return rowInfo();
    };
    byAsset['2'] = await pick(1);
    byAsset['3'] = await pick(2);
    byAsset['4'] = await pick(3);
    const previewFor = async row => {
      if (!row) return null;
      showFramePreview(row.dataset.frame, row, row.dataset.frameKind);
      await v2flush(2);
      const out = {
        img: v2q('#framePreviewImg').getAttribute('src'),
        imgHidden: v2q('#framePreviewImg').hidden,
        video: v2q('#framePreviewVideo').getAttribute('src'),
        videoHidden: v2q('#framePreviewVideo').hidden,
        placement: v2q('#framePreview').dataset.placement || ''
      };
      hideFramePreview();
      return out;
    };
    const selectAssetRow = async index => {
      const thumb = v2all('#assetStrip .asset-thumb')[index];
      if (thumb) thumb.onclick();
      await v2flush(5);
      placeRows();
    };
    await selectAssetRow(0);
    const stillPreview = await previewFor(rowsNow()[0]);
    if (rowsNow()[0]) v2fire(rowsNow()[0], 'mouseleave', {});
    await selectAssetRow(3);
    const livePreview = await previewFor(rowsNow()[0]);
    if (rowsNow()[0]) v2fire(rowsNow()[0], 'mouseleave', {});
    v2q('#sumViewQa').onclick();
    await v2flush(60);
    const cites = v2all('#qaBody .qa-image-cite').map(el => ({
      text: el.textContent,
      asset: el.getAttribute('data-asset-index')
    }));
    return {
      labels: v2all('#assetStrip .asset-thumb-label').map(el => el.textContent),
      byAsset,
      stillPreview,
      livePreview,
      cites
    };
  },

  async v3_frame_preview_position() {
    const assets = [
      {index: 1, id: 'image-1', kind: 'image', motion: 'still', label: '图1',
       name: '1.webp', url: '/api/videos/v1/assets/1'},
      {index: 2, id: 'image-2', kind: 'image', motion: 'still', label: '图2',
       name: '2.webp', url: '/api/videos/v1/assets/2'}
    ];
    const data = {
      content_kind: 'image', assets,
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'skipped'},
      segments: [], speakers: [], visual: [],
      ocr: [
        {start: 1, text: '上方行', source_kind: 'image', source_ref: 'image-1',
         source_label: '图1', asset_index: 1},
        {start: 2, text: '顶部行', source_kind: 'image', source_ref: 'image-1',
         source_label: '图1', asset_index: 1}
      ],
      llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'ocr', searchActive: false});
    render();
    renderPane();
    await v2flush(5);
    const pane = v2q('#pane');
    const card = v2q('.transcript-card');
    let paneRect = {top: 100, bottom: 700, left: 0, right: 800, width: 800, height: 600, x: 0, y: 100};
    pane.getBoundingClientRect = () => paneRect;
    if (card) card.getBoundingClientRect = () => ({top: 80, bottom: 720, left: 0, right: 800, width: 800, height: 640, x: 0, y: 80});
    const rows = v2all('#pane .visual-row');
    const rect = (row, top, height) => {
      row.getBoundingClientRect = () => ({top, bottom: top + height, left: 20, right: 780, width: 760, height, x: 20, y: top});
    };
    const box = v2q('#framePreview');
    const read = () => ({
      hidden: box.hidden,
      placement: box.dataset.placement || '',
      top: Number(String(box.style.top || '').replace('px', '')),
      left: Number(String(box.style.left || '').replace('px', '')),
      width: Number(String(box.style.width || '').replace('px', '')),
      height: Number(String(box.style.height || '').replace('px', ''))
    });
    const image = v2q('#framePreviewImg');
    image.naturalWidth = 1280;
    image.naturalHeight = 720;
    rect(rows[0], 400, 40);
    showFramePreview(rows[0].dataset.frame, rows[0], rows[0].dataset.frameKind);
    v2fire(image, 'load', {});
    const above = read();
    paneRect = {top: 100, bottom: 200, left: 0, right: 800, width: 800, height: 100, x: 0, y: 100};
    rect(rows[1], 110, 40);
    showFramePreview(rows[1].dataset.frame, rows[1], rows[1].dataset.frameKind);
    v2fire(image, 'load', {});
    const nearTop = read();
    paneRect = {top: 100, bottom: 700, left: 0, right: 800, width: 800, height: 600, x: 0, y: 100};
    rect(rows[1], 560, 40);
    v2fire(pane, 'scroll', {});
    v2fire(image, 'load', {});
    const afterScroll = read();
    hideFramePreview();
    const afterLeave = read();
    return {above, nearTop, afterScroll, afterLeave};
  },

  async v3_live_autoplay() {
    const make = assets => ({
      content_kind: 'image', assets,
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    });
    const still = {index: 1, id: 'still', kind: 'image', motion: 'still', label: '图1',
                   name: '1.webp', url: '/api/videos/v1/assets/1'};
    const live = {index: 2, id: 'live', kind: 'image', motion: 'live', label: '图2',
                  name: '2.webp', url: '/api/videos/v1/assets/2',
                  motion_url: '/api/videos/v1/assets/2/motion'};
    globalThis.__app.set({current: 'v1', data: make([still, live]), tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const motion = v2q('#playerTrack .carousel-motion');
    const overlay = v2q('#playerTrack .media-autoplay');
    const initialPaused = motion ? motion.paused : null;
    v2q('#carouselNext').onclick();
    await v2flush(2);
    const autoPlaying = motion ? !motion.paused : null;
    v2q('#carouselPrev').onclick();
    await v2flush(2);
    const pausedOnLeave = motion ? motion.paused : null;
    if (motion) motion.play = () => { motion.paused = true; return Promise.reject(new Error('blocked')); };
    v2q('#carouselNext').onclick();
    await v2flush(10);
    const blocked = {
      paused: motion.paused,
      overlayHidden: overlay ? overlay.hidden : null,
      overlayText: overlay ? overlay.textContent : ''
    };
    if (motion) motion.play = () => { motion.paused = false; return Promise.resolve(); };
    if (overlay) overlay.onclick({ stopPropagation() {} });
    await v2flush(5);
    const resumed = {paused: motion.paused, overlayHidden: overlay.hidden};
    globalThis.__app.set({current: 'v1', data: make([live]), tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const initialLive = v2q('#playerTrack .carousel-motion');
    return {
      initialPaused, autoPlaying, pausedOnLeave, blocked, resumed,
      initialLivePaused: initialLive ? initialLive.paused : null
    };
  },

  async v3_live_end_rewind_subtitle_time() {
    const assets = [
      {index: 1, id: 'still', kind: 'image', motion: 'still', label: '图1',
       name: '1.webp', url: '/api/videos/v1/assets/1'},
      {index: 2, id: 'live', kind: 'image', motion: 'live', label: '动图1',
       name: '2.webp', url: '/api/videos/v1/assets/2',
       motion_url: '/api/videos/v1/assets/2/motion', has_audio: true}
    ];
    const data = {
      content_kind: 'image', assets,
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [{idx: 0, start: 7, end: 8, text: '实况语音', speaker: null,
                  source_kind: 'image', source_ref: 'live', source_label: '动图1'}],
      speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const motion = v2q('#playerTrack .carousel-motion');
    const state = () => ({time: Number(motion.currentTime) || 0, paused: motion.paused});

    motion.duration = 30;
    motion.currentTime = 30;
    motion.ended = true;
    v2q('#carouselNext').onclick();
    await v2flush(5);
    const endedSwitch = state();

    motion.currentTime = 12;
    motion.ended = false;
    v2q('#carouselPrev').onclick();
    await v2flush(2);
    v2q('#carouselNext').onclick();
    await v2flush(5);
    const resumed = state();

    motion.currentTime = 30;
    motion.ended = false;
    v2q('#carouselPrev').onclick();
    await v2flush(2);
    v2q('#carouselNext').onclick();
    await v2flush(5);
    const tailSwitch = state();

    motion.currentTime = 30;
    motion.ended = true;
    v2q('#carouselPrev').onclick();
    await v2flush(2);
    // 静态图不显示动图字幕：先切到实况素材，再验证字幕点击 seek。
    v2q('#carouselNext').onclick();
    await v2flush(5);
    const playTimes = [];
    const basePlay = motion.play.bind(motion);
    motion.play = () => { playTimes.push(Number(motion.currentTime) || 0); return basePlay(); };
    const row = v2q('#pane .row[data-live-asset]');
    if (row) row.onclick();
    await v2flush(5);
    const subtitle = {
      time: Number(motion.currentTime) || 0,
      paused: motion.paused,
      asset: row ? row.getAttribute('data-live-asset') : null,
      start: row ? row.getAttribute('data-live-start') : null,
      playTimes
    };
    return {endedSwitch, resumed, tailSwitch, subtitle};
  },

  async v3_entity_play_scope() {
    const assets = [
      {index: 1, id: 'image-1', kind: 'image', motion: 'still', label: '图1',
       name: '1.webp', url: '/api/videos/v1/assets/1'},
      {index: 2, id: 'image-2', kind: 'image', motion: 'live', label: '动图1',
       name: '2.webp', url: '/api/videos/v1/assets/2',
       motion_url: '/api/videos/v1/assets/2/motion', has_audio: true},
      {index: 3, id: 'image-3', kind: 'image', motion: 'still', label: '图2',
       name: '3.webp', url: '/api/videos/v1/assets/3'}
    ];
    const entities = [
      {type: 'tool', name: '静态工具', t: 0, source_kind: 'image',
       source_ref: 'image-1', asset_index: 1},
      {type: 'tool', name: '实况工具', t: 4, source_kind: 'image',
       source_ref: 'image-2', asset_index: 2},
      {type: 'term', name: '第二张图里的字', t: 6},
      {type: 'person', name: '主讲人', t: 9, source_kind: 'video'},
      {type: 'tool', name: '无关工具', t: 0}
    ];
    const data = {
      content_kind: 'mixed', assets,
      manifest: {kind: 'mixed', assets, main_video_path: 'video.mp4'},
      video: {id: 'v1', status: 'done', tags: [], video_path: 'video.mp4',
              ocr_status: 'ok', vision_status: 'ok'},
      segments: [],
      speakers: [],
      ocr: [
        {start: 0, text: '第二张图里的字', source_kind: 'image',
         source_ref: 'image-2', asset_index: 2},
        {start: 12, text: '主视频画面文字', source_kind: 'video'}
      ],
      visual: [],
      llm_entities: entities
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    player.currentTime = 0;
    render();
    switchTab(v2q('.tab[data-tab="ent"]'));
    globalThis.__app.set({ summary: {
      status: 'done', model: 'mock', provider: 'test', overview: '概要',
      highlights: [], chapters: [], tools: [], takeaways: [], sources: [],
      entities, scoring: {}
    } });
    globalThis.__app.fns.renderSummary();
    await v2flush(5);
    const motion = v2q('#playerTrack .carousel-motion');
    const chips = v2all('#sumBody .ent-chip');
    const chip = name => chips.find(el => el.textContent.indexOf(name) >= 0);
    const play = name => {
      const c = chip(name);
      const btn = c ? c.querySelector('.ent-play') : null;
      if (btn) btn.onclick();
    };
    const state = () => ({
      counter: v2q('#carouselCounter').textContent,
      mainTime: player.currentTime,
      motionTime: motion ? motion.currentTime : null,
      motionPaused: motion ? motion.paused : null
    });
    play('静态工具');
    await v2flush(5);
    const staticTarget = state();
    play('实况工具');
    await v2flush(5);
    const liveTarget = state();
    play('静态工具');
    await v2flush(3);
    const staticAgain = state();
    play('第二张图里的字');
    await v2flush(5);
    const textTarget = state();
    play('主讲人');
    await v2flush(5);
    const videoTarget = state();
    const toastBefore = v2q('#toast') ? v2q('#toast').textContent : '';
    play('无关工具');
    await v2flush(5);
    const unmapped = Object.assign(state(), {
      toast: v2q('#toast') ? v2q('#toast').textContent : '',
      changed: v2q('#toast') ? v2q('#toast').textContent !== toastBefore : false
    });
    const sumChip = chips.find(el => el.textContent.indexOf('实况工具') >= 0);
    const sumPlay = sumChip ? sumChip.querySelector('.ent-play') : null;
    if (sumPlay) sumPlay.onclick();
    await v2flush(5);
    const summaryLive = state();
    return {staticTarget, liveTarget, staticAgain, textTarget, videoTarget, unmapped, summaryLive};
  },

  async v3_task_row_live_status() {
    await v2flush(120);
    await select('v1');
    await v2flush(60);
    const row = v2q('#list .job[data-id="v1"]');
    const line = row ? row.querySelector('.job-live') : null;
    const read = () => ({
      text: line ? line.textContent : '',
      title: line ? line.getAttribute('title') : null,
      hidden: line ? line.hidden : null,
      ariaLive: line ? line.getAttribute('aria-live') : null
    });
    globalThis.__app.fns.openStream('v1', 0, 0);
    globalThis.__app.emitStream({type: 'stage', stage: '画面文字转写中', progress: 35});
    const staged = read();
    globalThis.__app.fns.onOcrStatus({id: 'v1', status: 'running',
      frames_total: 10, frames_done: 3, frames_reused: 1});
    const progressed = read();
    globalThis.__app.emitStream({type: 'model_download', id: 'v1', percent: 42.5,
      downloaded_bytes: 1024, expected_bytes: 4096, speed_bps: 512});
    const model = read();
    globalThis.__app.fns.closeStream();
    return {staged, progressed, model, rowExists: !!row,
      hasStage: !!v2q('#stage'), hasStageText: !!v2q('#stageText'),
      hasModule: !!v2q('#moduleStatus')};
  },

  async v2_dynamic_subtitle_playback() {
    const assets = [
      {index: 1, id: 'image-1', kind: 'image', motion: 'still', label: '图1',
       name: '1.jpg', url: '/api/videos/v1/assets/1'},
      {index: 2, id: 'image-2', kind: 'image', motion: 'live', label: '动图1',
       name: '2.webp', url: '/api/videos/v1/assets/2',
       motion_url: '/api/videos/v1/assets/2/motion', has_audio: true}
    ];
    const data = {
      content_kind: 'image', assets, manifest: {kind: 'image', assets},
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'skipped',
              vision_status: 'skipped'},
      segments: [{idx: 0, start: 2, end: 3.5, text: '实况语音', speaker: null,
                  source_kind: 'image', source_ref: 'image-2',
                  source_label: '动图1', display_order: 2}],
      speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false,
                          lastIdx: 0, streamOn: true});
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    player.currentTime = 0;
    render();
    await v2flush(5);
    // 静态图不显示动图字幕：先切到所属动图，再验证动态字幕行与播放。
    v2q('#carouselNext').onclick();
    await v2flush(5);

    const row = v2q('#pane .row');
    const counter = v2q('#carouselCounter');
    const labelEl = row ? row.querySelector('.asset-ref') : null;
    const timeEl = row ? row.querySelector('.seg-time') : null;
    const before = {
      counter: counter ? counter.textContent : '',
      ts: row ? row.querySelector('.ts').textContent : ''
    };
    if (row) row.onclick();
    await v2flush(5);
    const motion = v2q('#playerTrack .carousel-motion');
    const played = {
      counter: counter ? counter.textContent : '',
      liveAsset: row ? row.getAttribute('data-live-asset') : null,
      liveStart: row ? row.getAttribute('data-live-start') : null,
      mainTime: player.currentTime,
      motionTime: motion ? motion.currentTime : null,
      motionPlaying: motion ? !motion.paused : null,
      motionSrc: motion ? motion.getAttribute('src') : null
    };

    // 实时新增的动态字幕走 appendSegmentRow：同样显示动图标签并可播放实况
    globalThis.__app.fns.openStream('v1', 0, 0);
    globalThis.__app.emitStream({type: 'segment', idx: 1, progress: 55, segment: {
      start: 4, end: 4.8, text: '第二段实况', source_kind: 'image',
      source_ref: 'image-2', source_label: '动图1', display_order: 2}});
    await v2flush(5);
    const streamed = v2q('#pane .row.live-in');
    const streamedInfo = {
      label: streamed && streamed.querySelector('.asset-ref')
        ? streamed.querySelector('.asset-ref').textContent : '',
      time: streamed && streamed.querySelector('.seg-time')
        ? streamed.querySelector('.seg-time').textContent : '',
      liveAsset: streamed ? streamed.getAttribute('data-live-asset') : null
    };
    if (streamed) streamed.onclick();
    await v2flush(5);
    streamedInfo.motionTime = motion ? motion.currentTime : null;
    streamedInfo.motionPlaying = motion ? !motion.paused : null;
    globalThis.__app.fns.closeStream();

    // 混合任务：主视频播放到 2s 时，片段内时间同为 2s 的动态字幕不得被当成当前行
    const mixed = {
      content_kind: 'mixed',
      video: {id: 'v1', status: 'done', tags: [], video_path: 'video.mp4',
              duration: 60, ocr_status: 'skipped', vision_status: 'skipped'},
      assets: [assets[1]], manifest: {kind: 'mixed', assets: [assets[1]],
                                       main_video_path: 'video.mp4'},
      segments: [
        {idx: 0, start: 2, end: 3.5, text: '实况语音', speaker: null,
         source_kind: 'image', source_ref: 'image-2', source_label: '动图1',
         display_order: 2},
        {idx: 1, start: 10, end: 12, text: '主视频字幕', speaker: null}
      ],
      speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data: mixed, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    player.currentTime = 2;
    v2fire(player, 'timeupdate', {});
    const mixedHighlight = v2all('#pane .row').map(el => ({
      live: el.getAttribute('data-live-asset') || '',
      on: el.classList.contains('on')
    }));

    // 普通视频字幕仍只控制主视频，不得被图片素材逻辑接管
    const plain = {
      content_kind: 'video',
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok',
              vision_status: 'skipped'},
      segments: [{idx: 0, start: 7, end: 8, text: '普通字幕', speaker: null}],
      speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data: plain, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const plainRow = v2q('#pane .row');
    player.currentTime = 0;
    if (plainRow) plainRow.onclick();
    await v2flush(5);
    const plainInfo = {
      ts: plainRow ? plainRow.querySelector('.ts').textContent : '',
      label: plainRow && plainRow.querySelector('.asset-ref') ? 'has-label' : '',
      liveAsset: plainRow ? plainRow.getAttribute('data-live-asset') : null,
      mainTime: player.currentTime
    };

    return {
      missing: !row,
      label: labelEl ? labelEl.textContent : '',
      time: timeEl ? timeEl.textContent : '',
      before, played, streamedInfo, mixedHighlight, plainInfo
    };
  },

  async v3_asset_scope_isolation() {
    const assets = [
      {index: 1, id: 'image-1', kind: 'image', motion: 'still', label: '图1',
       name: '1.webp', url: '/api/videos/v1/assets/1'},
      {index: 2, id: 'image-2', kind: 'image', motion: 'animation', label: '动图1',
       name: '2.webp', url: '/api/videos/v1/assets/2'},
      {index: 3, id: 'image-3', kind: 'image', motion: 'still', label: '图2',
       name: '3.webp', url: '/api/videos/v1/assets/3'},
      {index: 4, id: 'image-4', kind: 'image', motion: 'live', label: '动图2',
       name: '4.webp', url: '/api/videos/v1/assets/4',
       motion_url: '/api/videos/v1/assets/4/motion'}
    ];
    const entities = [
      {type: 'term', name: '静图一实体', context: '静图一独有文字',
       evidence: '静图一独有文字', t: 1, score: 80},
      {type: 'term', name: '动图一实体', source_ref: 'image-2',
       source_label: '动图1', evidence: '动图一独有文字', t: 2, score: 80},
      {type: 'term', name: '静图二实体', evidence: '静图二独有文字', t: 3, score: 80},
      {type: 'term', name: '动图二实体', context: '动图二画面描述',
       evidence: '动图二画面描述', t: 4, score: 80},
      {type: 'term', name: '无法归属实体', context: '完全无关内容',
       evidence: '完全无关内容', t: 9, score: 60}
    ];
    const data = {
      content_kind: 'image', assets, manifest: {kind: 'image', assets},
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [
        {idx: 0, start: 1, end: 2, text: '动图一独有字幕', speaker: '0',
         source_kind: 'image', source_ref: 'image-2', source_label: '动图1',
         asset_index: 2, display_order: 2},
        {idx: 1, start: 2, end: 3, text: '动图二独有字幕', speaker: '1',
         source_kind: 'image', source_ref: 'image-4', source_label: '动图2',
         asset_index: 4, display_order: 4}
      ],
      speakers: [{id: '0', label: '说话人一'}, {id: '1', label: '说话人二'}],
      ocr: [
        {start: 0, text: '静图一独有文字', source_kind: 'image',
         source_ref: 'image-1', source_label: '图1', asset_index: 1},
        {start: 1, text: '动图一独有文字', source_kind: 'image',
         source_ref: 'image-2', source_label: '动图1', asset_index: 2},
        {start: 2, text: '静图二独有文字', source_kind: 'image',
         source_ref: 'image-3', source_label: '图2', asset_index: 3},
        {start: 3, text: '动图二独有文字', source_kind: 'image',
         source_ref: 'image-4', source_label: '动图2', asset_index: 4}
      ],
      visual: [
        {start: 0, text: '静图一画面描述', source_kind: 'image',
         source_ref: 'image-1', source_label: '图1', asset_index: 1},
        {start: 1, text: '动图一画面描述', source_kind: 'image',
         source_ref: 'image-2', source_label: '动图1', asset_index: 2},
        {start: 2, text: '静图二画面描述', source_kind: 'image',
         source_ref: 'image-3', source_label: '图2', asset_index: 3},
        {start: 3, text: '动图二画面描述', source_kind: 'image',
         source_ref: 'image-4', source_label: '动图2', asset_index: 4}
      ],
      llm_entities: entities
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const rowText = () => v2all('#pane .row .txt').map(el => el.textContent);
    const entText = () => v2all('#pane .ent-chip').map(el => el.textContent);
    const snap = () => {
      switchTab(v2q('.tab[data-tab="asr"]'));
      const transcript = rowText();
      switchTab(v2q('.tab[data-tab="ocr"]'));
      const visual = rowText();
      switchTab(v2q('.tab[data-tab="ent"]'));
      const entity = entText();
      switchTab(v2q('.tab[data-tab="asr"]'));
      const speakerHidden = v2q('#speakerBar').hidden;
      return {transcript, visual, entity, speakerHidden};
    };
    const pick = async index => {
      const thumb = v2all('#assetStrip .asset-thumb')[index];
      if (thumb) thumb.onclick();
      await v2flush(5);
    };
    const still1 = snap();
    await pick(1);
    const motion1 = snap();
    await pick(2);
    const still2 = snap();
    await pick(3);
    const motion2 = snap();
    globalThis.__app.set({summary: {
      status: 'done', model: 'mock', provider: 'test', overview: '概要',
      highlights: [], chapters: [], tools: [], takeaways: [], sources: [],
      entities, scoring: {}
    }});
    renderSummary();
    return {
      still1, motion1, still2, motion2,
      summaryEntities: v2all('#sumBody .ent-chip').map(el => el.textContent),
      dataEntities: (globalThis.__app.peek().data.llm_entities || []).length
    };
  },

  async v3_mixed_main_video_scope() {
    const assets = [
      {index: 1, id: 'image-1', kind: 'image', motion: 'still', label: '图1',
       name: '1.webp', url: '/api/videos/v1/assets/1'},
      {index: 2, id: 'image-2', kind: 'image', motion: 'live', label: '动图1',
       name: '2.webp', url: '/api/videos/v1/assets/2',
       motion_url: '/api/videos/v1/assets/2/motion'}
    ];
    const data = {
      content_kind: 'mixed', assets,
      manifest: {kind: 'mixed', assets, main_video_path: 'video.mp4'},
      main_video_path: 'video.mp4',
      video: {id: 'v1', status: 'done', tags: [], video_path: 'video.mp4',
              duration: 60, ocr_status: 'ok', vision_status: 'ok'},
      segments: [
        {idx: 0, start: 0, end: 4, text: '主视频字幕', speaker: '0'},
        {idx: 1, start: 1, end: 2, text: '动图一独有字幕', speaker: '1',
         source_kind: 'image', source_ref: 'image-2', source_label: '动图1',
         asset_index: 2, display_order: 2}
      ],
      speakers: [{id: '0', label: '说话人一'}, {id: '1', label: '说话人二'}],
      ocr: [
        {start: 0, text: '主视频独有文字', frame: 'f_00000.jpg',
         source_kind: 'video'},
        {start: 1, text: '图一独有文字', source_kind: 'image',
         source_ref: 'image-1', source_label: '图1', asset_index: 1},
        {start: 2, text: '动图一独有文字', source_kind: 'image',
         source_ref: 'image-2', source_label: '动图1', asset_index: 2}
      ],
      visual: [
        {start: 0, text: '主视频画面描述', frame: 'f_00000.jpg',
         source_kind: 'video'},
        {start: 1, text: '图一画面描述', source_kind: 'image',
         source_ref: 'image-1', source_label: '图1', asset_index: 1},
        {start: 2, text: '动图一画面描述', source_kind: 'image',
         source_ref: 'image-2', source_label: '动图1', asset_index: 2}
      ],
      llm_entities: [
        {type: 'term', name: '视频实体', evidence: '主视频独有文字', t: 0, score: 80},
        {type: 'term', name: '图一实体', source_ref: 'image-1', t: 1, score: 80},
        {type: 'term', name: '动图一实体', source_ref: 'image-2', t: 2, score: 80},
        {type: 'term', name: '无法归属实体', context: '完全无关', t: 9, score: 60}
      ]
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const rowText = () => v2all('#pane .row .txt').map(el => el.textContent);
    const entText = () => v2all('#pane .ent-chip').map(el => el.textContent);
    const snap = () => {
      switchTab(v2q('.tab[data-tab="asr"]'));
      const transcript = rowText();
      switchTab(v2q('.tab[data-tab="ocr"]'));
      const visual = rowText();
      switchTab(v2q('.tab[data-tab="ent"]'));
      const entity = entText();
      switchTab(v2q('.tab[data-tab="asr"]'));
      return {transcript, visual, entity};
    };
    const pick = async index => {
      const thumb = v2all('#assetStrip .asset-thumb')[index];
      if (thumb) thumb.onclick();
      await v2flush(5);
    };
    const main = snap();
    await pick(0);
    const still = snap();
    await pick(1);
    const live = snap();
    return {main, still, live};
  },

  async v2_engine_switch_notice() {
    await v2flush(120);
    const dialog = v2q('#engineNoticeDialog');
    if (!dialog) return {missing: true};
    const select = v2q('#setAsrBackend');
    const cloudBox = v2q('#asrCloudBox');
    const languageField = v2q('#asrLanguageField');
    const info = () => ({
      open: !!dialog.open,
      title: (v2q('#engineNoticeTitle') || {}).textContent || '',
      body: (v2q('#engineNoticeBody') || {}).textContent || '',
      cloudHidden: !!(cloudBox && cloudBox.hidden),
      languageVisible: !!(languageField && !languageField.hidden &&
        cloudBox && !cloudBox.hidden)
    });
    const initial = info();
    select.value = 'doubao';
    v2fire(select, 'change', { target: select });
    const cloud = info();
    if (v2q('#engineNoticeClose')) v2q('#engineNoticeClose').onclick();
    select.value = 'local';
    v2fire(select, 'change', { target: select });
    const local = info();
    if (v2q('#engineNoticeClose')) v2q('#engineNoticeClose').onclick();
    select.value = 'doubao';
    const silent = info();
    const languageValues = v2all('#setAsrLanguage option').map(option => option.value);

    const currentData = {
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok',
              vision_status: 'skipped'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    Object.assign(currentData.video, {
      backend: 'local', asr_backend_override: null, options_customized: 0
    });
    globalThis.__app.set({current: 'v1', data: currentData, tab: 'asr',
                          speakerFilter: null, searchActive: false});
    await globalThis.__app.fns.openReprocessDialog('v1');
    const reprocess = v2q('#reprocessDialog');
    const repBackend = v2q('#reprocessBackend');
    repBackend.value = 'doubao';
    v2fire(repBackend, 'change', { target: repBackend });
    const reprocessNotice = {
      open: !!dialog.open,
      title: (v2q('#engineNoticeTitle') || {}).textContent || '',
      body: (v2q('#engineNoticeBody') || {}).textContent || '',
      reprocessOpen: !!(reprocess && reprocess.open),
      languageInReprocess: !!v2q('#reprocessDialog #setAsrLanguage') ||
        v2all('#reprocessDialog select').some(select =>
          String(select.getAttribute('name') || '').indexOf('language') >= 0)
    };
    if (v2q('#engineNoticeClose')) v2q('#engineNoticeClose').onclick();
    if (reprocess) reprocess.close();
    return {
      missing: false, initial, cloud, local, silent, languageValues, reprocessNotice
    };
  },

  async v2_language_setting_roundtrip() {
    await v2flush(120);
    const box = v2q('#asrCloudBox');
    const field = v2q('#asrLanguageField');
    const select = v2q('#setAsrLanguage');
    const initial = {
      value: select.value,
      cloudHidden: !!(box && box.hidden),
      fieldHidden: !!(field && field.hidden),
      selectHidden: !!(select && select.hidden)
    };
    select.value = 'yue-CN';
    v2fire(select, 'change', { target: select });
    const dirty = v2q('#setSave').textContent;
    await v2q('#setSave').onclick();
    await v2flush(120);
    const put = v2details().find(row =>
      row.method === 'PUT' && row.url === '/api/settings');
    return {
      initial,
      dirty,
      body: put ? put.body : null,
      stored: localStorage.getItem('asr_doubao_language')
    };
  },

  async v3_hint_tooltip_viewport() {
    await v2flush(120);
    const trigger = v2q('#keyHint');
    const tip = v2q('#hintTooltip');
    if (!trigger || !tip) return {missing: true};
    const setRect = (left, top, width, height) => {
      trigger.getBoundingClientRect = () => ({
        left, top, right: left + width, bottom: top + height,
        width, height, x: left, y: top
      });
    };
    tip.offsetWidth = 220;
    tip.offsetHeight = 90;
    tip.getBoundingClientRect = () => ({
      left: 0, top: 0, right: 220, bottom: 90, width: 220, height: 90, x: 0, y: 0
    });
    globalThis.innerWidth = 800;
    globalThis.innerHeight = 600;

    setRect(740, 520, 32, 24);
    trigger.onclick({ stopPropagation() {} });
    const pinned = {
      hidden: tip.hidden,
      text: tip.textContent,
      left: tip.style.left,
      top: tip.style.top,
      placement: tip.getAttribute('data-placement') || '',
      bodyChild: document.body.contains(tip),
      inSettings: v2q('#settings').contains(tip)
    };
    v2fire(trigger, 'mouseleave', {});
    const afterPinnedLeave = { hidden: tip.hidden };
    v2fire(document, 'keydown', { key: 'Escape', preventDefault() {} });
    const afterEsc = {
      hidden: tip.hidden,
      dismissed: trigger.classList.contains('tip-dismissed'),
      tipOpen: trigger.classList.contains('tip-open')
    };

    trigger.classList.remove('tip-dismissed');
    setRect(740, 10, 32, 24);
    v2fire(trigger, 'mouseenter', {});
    const hover = {
      hidden: tip.hidden,
      left: tip.style.left,
      top: tip.style.top,
      placement: tip.getAttribute('data-placement') || ''
    };
    setRect(740, 30, 32, 24);
    v2fire(document, 'scroll', {});
    const scrolled = {
      left: tip.style.left,
      top: tip.style.top,
      placement: tip.getAttribute('data-placement') || ''
    };
    v2fire(trigger, 'mouseleave', {});
    const afterHoverLeave = { hidden: tip.hidden };

    trigger.focus();
    v2fire(trigger, 'focus', {});
    const focused = { hidden: tip.hidden };
    v2fire(trigger, 'blur', {});
    return {
      missing: false, pinned, afterPinnedLeave, afterEsc, hover, scrolled,
      afterHoverLeave, focused
    };
  },

  async v2_speaker_auto_name_setting() {
    await v2flush(120);
    v2q('#settingsBtn').onclick();
    await v2flush(120);
    const box = v2q('#setSpeakerAutoName');
    const before = box ? box.checked : null;
    if (box) {
      box.checked = true;
      v2fire(box, 'change', { target: box });
    }
    const dirty = v2q('#setSave').textContent;
    await v2q('#setSave').onclick();
    await v2flush(120);
    return {
      has: !!box,
      before,
      dirty,
      after: box ? box.checked : null,
      putBody: v2body('PUT', '/api/settings')
    };
  },

  async v2_save_translation_settings() {
    await v2flush(120);
    v2q('#settingsBtn').onclick();
    await v2flush(120);
    const lang = v2q('#setTranslateLang');
    lang.value = 'ja';
    v2fire(lang, 'change', { target: lang });
    const autoTranslate = v2q('#setAutoTranslate');
    autoTranslate.checked = true;
    v2fire(autoTranslate, 'change', { target: autoTranslate });
    const autoSubs = v2q('#setAutoSubs');
    autoSubs.checked = true;
    v2fire(autoSubs, 'change', { target: autoSubs });
    const before = {
      target: translateState.target,
      translateDefault: translateState.defaultOn,
      subsDefault: subsState.defaultOn
    };
    await v2q('#setSave').onclick();
    await v2flush(120);
    return {
      before,
      putBody: v2body('PUT', '/api/settings'),
      after: {
        target: translateState.target,
        translateDefault: translateState.defaultOn,
        subsDefault: subsState.defaultOn,
        translateOn: translateState.on,
        subsOn: subsState.on,
        lang: v2q('#setTranslateLang').value,
        autoTranslate: v2q('#setAutoTranslate').checked,
        autoSubs: v2q('#setAutoSubs').checked
      }
    };
  },

  async v2_default_translate_restore_keeps_subs_off() {
    await v2flush(120);
    applyDefaultPlayerToggles();
    const subs = v2q('.player-controls .pc-subs');
    const trans = v2q('.player-controls .pc-trans');
    const snap = () => ({
      trans: trans.getAttribute('aria-pressed'),
      subs: subs.getAttribute('aria-pressed')
    });
    const restored = snap();
    await trans.onclick();
    await v2flush(20);
    const closed = snap();
    await trans.onclick();
    await v2flush(50);
    const reopened = snap();
    return {restored, closed, reopened};
  },

  async v2_summary_skipped_stops() {
    await v2flush(120);
    const data = {
      video: { status: 'done', tags: [], ocr_status: 'ok', vision_status: 'skipped' },
      segments: [{ idx: 0, start: 0, end: 2, text: '片段', speaker: null }],
      speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({ current: 'v1', data, tab: 'asr', speakerFilter: null, searchActive: false });
    render();
    const snapshot = () => ({
      model: v2q('#sumModel').textContent,
      body: v2q('#sumBody').textContent,
      phase: globalThis.__app.peek().summaryPhase,
      pollTimers: intervalSpecs().filter(ms => ms === 3000).length
    });
    onSummary({ id: 'v1', status: 'skipped', error: '已关闭自动总结，可手动点击生成' });
    const afterEvent = snapshot();
    await loadSummary();
    const afterLoad = snapshot();
    return { afterEvent, afterLoad };
  },

  async v2_qa_pending_switch_task() {
    await v2flush(120);
    const data = {
      video: { status: 'done', tags: [] }, segments: [], speakers: [],
      ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({ current: 'v1', data, tab: 'asr', speakerFilter: null, searchActive: false });
    render();
    v2q('#sumViewQa').onclick();
    await v2flush();
    v2q('#qaInput').value = '切换任务时还在跑的问题';
    v2fire(v2q('#qaForm'), 'submit', { preventDefault() {} });
    await v2flush(5);
    const pendingDisabled = v2q('#qaSend').disabled;
    await select('v2');
    await v2flush(60);
    return {
      pendingDisabled,
      afterDisabled: v2q('#qaSend').disabled,
      current: globalThis.__app.peek().current,
      qaBody: v2q('#qaBody').textContent
    };
  },

  async v2_active_polling_survives_filter() {
    await v2flush(120);
    const done = {
      id: 'done00000001', title: '已完成', platform: 'local', status: 'done',
      progress: 100, cover_path: '', duration: 60, source: 'D:\\videos\\done.mp4'
    };
    const active = {
      id: 'actv00000001', title: '进行中', platform: 'local', status: 'processing',
      progress: 30, cover_path: '', duration: 60, source: 'D:\\videos\\active.mp4'
    };
    setListItems([done]);
    await loadList();
    const before = intervalSpecs().includes(2000);
    setListItems([active, done]);
    const status = v2q('#statusFilter');
    status.value = 'done';
    v2fire(status, 'change', { target: status });
    await v2flush(10);
    return {
      before,
      after: intervalSpecs().includes(2000),
      visibleRows: v2all('#list .job').length
    };
  },

  async v2_terms_load_failure_no_overwrite() {
    await v2flush(120);
    const editor = v2q('#termsEditor');
    editor.open = true;
    v2fire(editor, 'toggle', {});
    await v2flush();
    const count = v2q('#termsCount').textContent;
    v2q('#termsText').value = '手工维护的词';
    await v2q('#termsSave').onclick();
    await v2flush();
    return {
      count,
      putCount: v2records().filter(url => url === 'PUT /api/terms').length,
      text: v2q('#termsText').value,
      toast: v2q('#toast').textContent
    };
  },

  async v2_search_null_start() {
    await v2flush(120);
    const data = {
      video: { status: 'done', tags: [], ocr_status: 'ok', vision_status: 'skipped' },
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({ current: 'v1', data, tab: 'asr', speakerFilter: null, searchActive: false });
    render();
    switchTab(v2q('.tab[data-tab="ocr"]'));
    v2q('#search').value = '图片';
    await doSearch();
    const rows = v2all('#pane .search-row').map(row => ({
      ts: row.querySelector('.ts').textContent,
      hasTime: row.hasAttribute('data-t'),
      assetIndex: row.getAttribute('data-asset-index'),
      text: row.textContent
    }));
    return { exists: rows.length > 0, rows };
  },

  async v2_player_controls_target() {
    const assets = [
      {index: 1, id: 'still', kind: 'image', motion: 'still', label: '图1',
       name: '1.webp', url: '/api/videos/v1/assets/1'},
      {index: 2, id: 'live', kind: 'image', motion: 'live', label: '图2',
       name: '2.webp', url: '/api/videos/v1/assets/2',
       motion_url: '/api/videos/v1/assets/2/motion', motion_frames: 24,
       duration: 3.2, has_audio: true}
    ];
    const imageData = {
      content_kind: 'image', assets, manifest: {kind: 'image', assets},
      video: {id: 'v1', status: 'done', tags: [], video_path: '',
              ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data: imageData, tab: 'asr', searchActive: false});
    render();
    await v2flush(10);
    const wrap = v2q('.player-wrap');
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    const snapshot = () => ({
      hasMedia: wrap.classList.contains('has-media'),
      playerPaused: player.paused,
      playerSrc: player.src
    });
    const initial = snapshot();
    // 静态图期间主视频的迟到 metadata 不得重新亮起控制条
    v2fire(player, 'loadedmetadata', {target: player});
    playerControlsSync();
    const afterStalePlayer = snapshot();
    // 静态图页点击控制条也不得操作主视频
    let staticClickError = '';
    try { v2q('.player-controls .pc-play').onclick(); }
    catch (e) { staticClickError = String(e); }
    const afterStaticClick = snapshot();

    // 切到 live：控制条出现并绑定当前 .carousel-motion
    setCarouselIndex(1, {scroll: false, silent: true});
    const live = snapshot();
    const motion = v2q('#playerTrack .carousel-motion');
    v2q('.player-controls .pc-play').onclick();
    const liveAfterPlay = {
      motionPaused: motion ? motion.paused : null,
      playerPaused: player.paused
    };
    let pauseCalls = 0;
    const originalPause = motion.pause.bind(motion);
    motion.pause = () => { pauseCalls++; originalPause(); };
    motion.currentTime = 1.25;
    playerControlsSync();
    playerControlsSync();
    const idempotent = {
      ...snapshot(),
      pauseCalls,
      motionTime: motion.currentTime
    };

    // 回到静态图：旧 live 的迟到事件也不得复活控制条
    setCarouselIndex(0, {scroll: false, silent: true});
    v2fire(motion, 'loadedmetadata', {target: motion});
    playerControlsSync();
    const afterStaleMotion = snapshot();

    // 切到普通视频任务：控制条出现并绑定 #player
    await select('v2');
    await v2flush(20);
    const video = snapshot();
    v2q('.player-controls .pc-play').onclick();
    const videoAfterPlay = snapshot();

    // 再切回图片任务：控制条必须再次隐藏
    await select('v1');
    await v2flush(20);
    const back = snapshot();
    let backClickError = '';
    try { v2q('.player-controls .pc-play').onclick(); }
    catch (e) { backClickError = String(e); }
    const afterBackClick = snapshot();
    return {
      initial, afterStalePlayer, staticClickError, afterStaticClick,
      live, liveAfterPlay, idempotent, afterStaleMotion,
      video, videoAfterPlay, back, backClickError, afterBackClick
    };
  },

  async v2_subs_overflow_math() {
    const { subsScrollPlan, subsScrollOffset, subsChunkIndex, subsCharWidth,
            subsBaseFontPx } = globalThis.__app.fns;
    const text = '字幕文字'.repeat(10); // 40 个汉字
    const plan = subsScrollPlan({
      start: 10, duration: 20, overflow: 300, charPx: 10,
      windowPx: 300, text
    });
    const chunkPlan = subsScrollPlan({
      start: 0, duration: 20, overflow: 100000, charPx: 10,
      windowPx: 300, text: 'a'.repeat(200)
    });
    const mergePlan = subsScrollPlan({
      start: 0, duration: 2, overflow: 100000, charPx: 10,
      windowPx: 20, text: 'abcdefghij'
    });
    const shortPlan = subsScrollPlan({
      start: 0, duration: 1.2, overflow: 400, charPx: 10,
      windowPx: 300, text
    });
    const latin = ('word '.repeat(30)).trim();
    const wordPlan = subsScrollPlan({
      start: 0, duration: 20, overflow: 100000, charPx: 10,
      windowPx: 60, text: latin
    });
    const durations = chunkPlan.chunks.map(chunk => chunk.end - chunk.start);
    return {
      fontOneArg: subsBaseFontPx(15),
      fontFullscreen: subsBaseFontPx(15, 1080),
      fontLow: subsBaseFontPx(5),
      fontHigh: subsBaseFontPx(40),
      fontDefault: subsBaseFontPx(undefined),
      charCjk: subsCharWidth('中文字', 15),
      charLatin: subsCharWidth('abc', 10),
      mode: plan.mode,
      holdIn: plan.holdIn,
      holdOut: plan.holdOut,
      scrollWindow: plan.scrollWindow,
      offsets: [subsScrollOffset(plan, 9), subsScrollOffset(plan, 10),
                subsScrollOffset(plan, 11.5), subsScrollOffset(plan, 20.25),
                subsScrollOffset(plan, 29), subsScrollOffset(plan, 30),
                subsScrollOffset(plan, 45)],
      chunkMode: chunkPlan.mode,
      chunkCount: chunkPlan.chunks.length,
      chunkTotal: chunkPlan.chunks.reduce((n, chunk) => n + chunk.text.length, 0),
      chunkJoined: chunkPlan.chunks.map(chunk => chunk.text).join(''),
      chunkDurations: durations,
      chunkSpan: chunkPlan.chunks.length
        ? chunkPlan.chunks[chunkPlan.chunks.length - 1].end - chunkPlan.chunks[0].start : 0,
      chunkIndexes: {
        start: subsChunkIndex(chunkPlan, 0),
        second: subsChunkIndex(chunkPlan, chunkPlan.chunks[1].start + 0.001),
        last: subsChunkIndex(chunkPlan, chunkPlan.chunks[6].end - 0.001),
        after: subsChunkIndex(chunkPlan, 999)
      },
      mergeCount: mergePlan.chunks.length,
      mergeMin: Math.min.apply(null, mergePlan.chunks.map(chunk => chunk.end - chunk.start)),
      mergeSpan: mergePlan.chunks.length
        ? mergePlan.chunks[mergePlan.chunks.length - 1].end - mergePlan.chunks[0].start : 0,
      shortMode: shortPlan.mode,
      shortCount: shortPlan.chunks.length,
      shortText: shortPlan.chunks.length ? shortPlan.chunks[0].text : '',
      shortDuration: shortPlan.chunks.length
        ? shortPlan.chunks[0].end - shortPlan.chunks[0].start : 0,
      wordJoined: wordPlan.chunks.map(chunk => chunk.text).join(''),
      wordText: latin,
      wordCount: wordPlan.chunks.length,
      wordLeadingSpace: wordPlan.chunks.filter(chunk => /^\s/.test(chunk.text)).length,
      overflowMode: typeof globalThis.__app.fns.subsFitSize
    };
  },

  async v2_subs_settings_controls() {
    await v2flush(120);
    v2q('#settingsBtn').onclick();
    await v2flush(120);
    const font = v2q('#setSubsFontSize');
    const fullscreen = v2q('#setSubsFontSizeFullscreen');
    const opacity = v2q('#setSubsBgOpacity');
    const initial = {
      font: font.value,
      fullscreen: fullscreen ? fullscreen.value : null,
      opacity: opacity.value,
      opacityLabel: v2q('#setSubsBgOpacityValue').textContent,
      hasModeSelect: !!v2q('#setSubsOverflow')
    };
    font.value = '22';
    v2fire(font, 'input', { target: font });
    if (fullscreen) {
      fullscreen.value = '32';
      v2fire(fullscreen, 'input', { target: fullscreen });
    }
    opacity.value = '35';
    v2fire(opacity, 'input', { target: opacity });
    const labelAfter = v2q('#setSubsBgOpacityValue').textContent;
    await v2q('#setSave').onclick();
    await v2flush(120);
    return {
      initial,
      labelAfter,
      putBody: v2body('PUT', '/api/settings'),
      subs: globalThis.__app.peek().subs
    };
  },

  async v2_subs_render_modes() {
    await v2flush(120);
    const data = {
      video: { id: 'v1', status: 'done', tags: [], ocr_status: 'skipped',
              vision_status: 'skipped' },
      segments: [{ idx: 0, start: 0, end: 20,
                  text: '这是一个很长很长的字幕内容'.repeat(3) }],
      speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({ current: 'v1', data, tab: 'asr', searchActive: false });
    render();
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    player.currentTime = 10;
    player.paused = false;
    const wrap = v2q('.player-wrap');
    wrap.classList.remove('paused');
    const metrics = () => {
      v2all('.player-subs .subs-row').forEach(row => {
        row.clientWidth = 300;
        row.clientHeight = 48;
      });
      v2all('.player-subs .subs-track').forEach(track => {
        track.scrollWidth = 800;
        track.scrollHeight = 48;
      });
    };
    translateState.on = false;
    translateState.items = {};
    subsState.on = true;
    subsState.fontSize = 15;
    subsState.bgOpacity = 62;
    v2fire(document, 'timeupdate', { target: player });
    const plainEl = v2q('.player-subs');
    const plain = {
      hidden: plainEl.hidden,
      hasTrans: plainEl.dataset.hasTrans,
      rows: v2all('.player-subs .subs-row').length,
      hasOverflowAttr: !!plainEl.dataset.overflow,
      background: plainEl.style.background,
      fontVar: plainEl.style.getPropertyValue('--subs-font-size'),
      lineVar: plainEl.style.getPropertyValue('--subs-line-box')
    };

    translateState.on = true;
    translateState.items = { 0: '这是译文行' };
    v2fire(document, 'seeked', { target: player });
    const transEl = v2q('.player-subs');
    const translated = {
      hasTrans: transEl.dataset.hasTrans,
      rows: v2all('.player-subs .subs-row').length,
      src: v2q('.player-subs .subs-src .subs-track').textContent,
      trans: v2q('.player-subs .subs-trans .subs-track').textContent,
      hasTruncate: !!transEl.dataset.truncate
    };

    subsState.bgOpacity = 30;
    v2fire(document, 'seeked', { target: player });
    metrics();
    player.currentTime = 10;
    v2fire(document, 'seeked', { target: player });
    const midTransform = v2q('.player-subs .subs-src .subs-track').style.transform;
    player.currentTime = 0;
    v2fire(document, 'seeked', { target: player });
    const startTransform = v2q('.player-subs .subs-src .subs-track').style.transform;
    const background = v2q('.player-subs').style.background;
    return { plain, translated, midTransform, startTransform, background };
  },

  async v2_subs_chunk_switch() {
    await v2flush(120);
    const text = '这是需要分段展示的超长字幕内容'.repeat(6);
    const data = {
      video: { id: 'v1', status: 'done', tags: [], ocr_status: 'skipped',
              vision_status: 'skipped' },
      segments: [{ idx: 0, start: 0, end: 4, text }],
      speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({ current: 'v1', data, tab: 'asr', searchActive: false });
    render();
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    player.currentTime = 0;
    player.paused = false;
    v2q('.player-wrap').classList.remove('paused');
    translateState.on = true;
    translateState.items = { 0: '译文' };
    subsState.on = true;
    subsState.fontSize = 15;
    subsState.bgOpacity = 62;
    const metrics = () => {
      v2all('.player-subs .subs-row').forEach(row => {
        row.clientWidth = 300; row.clientHeight = 48;
      });
      v2all('.player-subs .subs-src .subs-track').forEach(track => {
        track.scrollWidth = 3000; track.scrollHeight = 48;
      });
      v2all('.player-subs .subs-trans .subs-track').forEach(track => {
        track.scrollWidth = 0; track.scrollHeight = 48;
      });
    };
    metrics();
    v2fire(document, 'seeked', { target: player });
    metrics();
    v2fire(document, 'seeked', { target: player });
    const track = () => v2q('.player-subs .subs-src .subs-track');
    const firstNode = track();
    const first = { text: firstNode.textContent, transform: firstNode.style.transform };
    player.currentTime = 1.5;
    v2fire(document, 'seeked', { target: player });
    const secondNode = track();
    const second = { text: secondNode.textContent, transform: secondNode.style.transform,
                     sameNode: secondNode === firstNode };
    player.currentTime = 2.5;
    v2fire(document, 'seeked', { target: player });
    const third = { text: track().textContent };
    player.currentTime = 3.5;
    v2fire(document, 'seeked', { target: player });
    const fourth = { text: track().textContent };
    player.paused = true;
    v2fire(document, 'pause', { target: player });
    const paused = { text: track().textContent,
                     pending: globalThis.__app.subsRafPending() };
    const plan = globalThis.__app.fns.subsScrollPlan({
      start: 0, duration: 4, overflow: 2700,
      charPx: 3000 / Array.from(text).length, windowPx: 300, text
    });
    return {
      first, second, third, fourth, paused,
      planMode: plan.mode,
      planChunks: plan.chunks.map(chunk => chunk.text),
      planDurations: plan.chunks.map(chunk => chunk.end - chunk.start),
      hasTrans: v2q('.player-subs').dataset.hasTrans
    };
  },

  async v2_subs_raf_shutdown() {
    await v2flush(120);
    const data = {
      video: { id: 'v1', status: 'done', tags: [], ocr_status: 'skipped',
              vision_status: 'skipped' },
      segments: [{ idx: 0, start: 0, end: 20, text: '滚动字幕'.repeat(20) }],
      speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({ current: 'v1', data, tab: 'asr', searchActive: false });
    render();
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    player.currentTime = 10;
    player.paused = false;
    v2q('.player-wrap').classList.remove('paused');
    translateState.on = false;
    translateState.items = {};
    subsState.on = true;
    const cancelled = [];
    let requested = 0;
    globalThis.requestAnimationFrame = () => { requested += 1; return 4242; };
    globalThis.cancelAnimationFrame = id => cancelled.push(id);
    v2fire(document, 'timeupdate', { target: player });
    const pendingBefore = globalThis.__app.subsRafPending();
    player.paused = true;
    v2fire(document, 'pause', { target: player });
    const paused = {
      hidden: v2q('.player-subs') ? v2q('.player-subs').hidden : null,
      pending: globalThis.__app.subsRafPending()
    };
    const appSource = openedStreams.find(source =>
      source.url.indexOf('/api/app/events') === 0);
    if (appSource) appSource.emit('app_shutdown', { reason: 'test' });
    await v2flush();
    return {
      requested,
      pendingBefore,
      paused,
      pendingAfter: globalThis.__app.subsRafPending(),
      cancelled
    };
  },

  async v2_save_settings_keeps_open_player_toggles() {
    await v2flush(120);
    const data = {
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'skipped',
              vision_status: 'skipped'},
      segments: [{idx: 0, start: 0, end: 20, text: '字幕内容'}],
      speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    player.currentTime = 5;
    player.paused = true;
    v2q('.player-wrap').classList.remove('paused');
    // 用户手动打开字幕与译文：与设置里的默认开关无关
    await v2q('.player-controls .pc-subs').onclick();
    await v2q('.player-controls .pc-trans').onclick();
    await v2flush(160);
    v2fire(document, 'timeupdate', {target: player});
    const toggleState = () => ({
      subs: v2q('.player-controls .pc-subs').getAttribute('aria-pressed'),
      trans: v2q('.player-controls .pc-trans').getAttribute('aria-pressed'),
      subsOn: subsState.on, transOn: translateState.on
    });
    const before = toggleState();
    const subsBefore = v2q('.player-subs');
    const beforeStyle = {
      hidden: subsBefore.hidden,
      fontVar: subsBefore.style.getPropertyValue('--subs-font-size'),
      background: subsBefore.style.background
    };
    v2q('#settingsBtn').onclick();
    await v2flush(80);
    const font = v2q('#setSubsFontSize');
    font.value = '22';
    v2fire(font, 'input', {target: font});
    const opacity = v2q('#setSubsBgOpacity');
    opacity.value = '30';
    v2fire(opacity, 'input', {target: opacity});
    const lang = v2q('#setTranslateLang');
    lang.value = 'ja';
    v2fire(lang, 'change', {target: lang});
    await v2q('#setSave').onclick();
    await v2flush(240);
    v2fire(document, 'timeupdate', {target: player});
    const subsAfter = v2q('.player-subs');
    const translateUrls = v2details()
      .filter(row => row.url.indexOf('/translate') >= 0)
      .map(row => row.method + ' ' + row.url);
    return {
      before,
      beforeStyle,
      after: toggleState(),
      afterStyle: {
        hidden: subsAfter.hidden,
        fontVar: subsAfter.style.getPropertyValue('--subs-font-size'),
        background: subsAfter.style.background
      },
      target: translateState.target,
      items: Object.keys(translateState.items || {}).length,
      putBody: v2body('PUT', '/api/settings'),
      translateUrls
    };
  },

  async v2_save_settings_keeps_closed_translation() {
    await v2flush(120);
    const data = {
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'skipped',
              vision_status: 'skipped'},
      segments: [{idx: 0, start: 0, end: 20, text: '字幕内容'}],
      speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    const player = v2q('#player');
    player.src = '/api/videos/v1/stream';
    player.currentTime = 5;
    player.paused = true;
    v2q('.player-wrap').classList.remove('paused');
    await v2q('.player-controls .pc-subs').onclick();
    await v2flush(80);
    v2fire(document, 'timeupdate', {target: player});
    const toggleState = () => ({
      subs: v2q('.player-controls .pc-subs').getAttribute('aria-pressed'),
      trans: v2q('.player-controls .pc-trans').getAttribute('aria-pressed'),
      subsOn: subsState.on, transOn: translateState.on
    });
    const before = toggleState();
    v2q('#settingsBtn').onclick();
    await v2flush(80);
    const font = v2q('#setSubsFontSize');
    font.value = '20';
    v2fire(font, 'input', {target: font});
    const autoTranslate = v2q('#setAutoTranslate');
    autoTranslate.checked = true;
    v2fire(autoTranslate, 'change', {target: autoTranslate});
    const autoSubs = v2q('#setAutoSubs');
    autoSubs.checked = true;
    v2fire(autoSubs, 'change', {target: autoSubs});
    await v2q('#setSave').onclick();
    await v2flush(240);
    v2fire(document, 'timeupdate', {target: player});
    const subsAfter = v2q('.player-subs');
    return {
      before,
      after: toggleState(),
      defaults: {translate: translateState.defaultOn, subs: subsState.defaultOn},
      fontVar: subsAfter.style.getPropertyValue('--subs-font-size'),
      translateCalls: v2details()
        .filter(row => row.url.indexOf('/translate') >= 0).length,
      putBody: v2body('PUT', '/api/settings')
    };
  },

  async v2_subs_layout_geometry() {
    await v2flush(120);
    const data = {
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'skipped',
              vision_status: 'skipped'},
      segments: [{idx: 0, start: 0, end: 20, text: '字幕内容'}],
      speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    const player = v2q('#player');
    const wrap = v2q('.player-wrap');
    player.src = '/api/videos/v1/stream';
    player.currentTime = 5;
    player.paused = true;
    wrap.clientWidth = 800;
    wrap.clientHeight = 600;
    player.videoWidth = 1600;
    player.videoHeight = 900;
    subsState.on = true;
    subsState.fontSize = 15;
    subsState.fullscreenFontSize = 25;
    translateState.on = false;
    v2fire(document, 'timeupdate', {target: player});
    const read = () => {
      const el = v2q('.player-subs');
      return {hidden: el.hidden, left: el.style.left, width: el.style.width,
              right: el.style.right, bottom: el.style.bottom,
              fontVar: el.style.getPropertyValue('--subs-font-size')};
    };
    const wide = read();
    // 方画幅：画面区域被 letterbox 收窄，字幕条只能跟随实际画面宽度
    player.videoWidth = 1080;
    player.videoHeight = 1080;
    globalThis.__app.fns.applySubsSettings(
      {subs_font_size: 15, subs_font_size_fullscreen: 25, subs_bg_opacity: 62},
      {applyLive: true});
    await v2flush(20);
    const square = read();
    // 全屏：位置回到标准字幕位，字号切换到全屏专用设置
    document.fullscreenElement = wrap;
    v2fire(document, 'fullscreenchange', {target: document});
    runTimers();
    v2fire(document, 'seeked', {target: player});
    const fullscreen = read();
    globalThis.__app.fns.applySubsSettings(
      {subs_font_size: 15, subs_font_size_fullscreen: 32, subs_bg_opacity: 62},
      {applyLive: true});
    await v2flush(20);
    const fullscreenCustom = read();
    document.fullscreenElement = null;
    v2fire(document, 'fullscreenchange', {target: document});
    runTimers();
    v2fire(document, 'seeked', {target: player});
    const restored = read();
    return {wide, square, fullscreen, fullscreenCustom, restored,
            wrapWidth: 800, wrapHeight: 600};
  },

  async v2_douyin_ready_lists_and_imports() {
    await v2flush(120);
    const status = v2q('#douyinStatus');
    const actions = v2q('#douyinActions');
    const list = v2q('#douyinList');
    const ready = {
      text: status ? status.textContent : '',
      actionsHidden: actions ? actions.hidden : null,
      hasOwn: !!v2q('#douyinOwn'),
      hasFavorites: !!v2q('#douyinFav')
    };
    await v2q('#douyinOwn').onclick();
    await v2flush(80);
    const rows = [...list.querySelectorAll('.douyin-item')];
    const rowData = rows.map(row => ({
      title: row.querySelector('.douyin-item-title').textContent,
      time: row.querySelector('.douyin-item-time').textContent,
      button: row.querySelector('.douyin-item-import').textContent.trim()
    }));
    const postsBefore = v2details()
      .filter(row => row.method === 'POST' && row.url === '/api/videos').length;
    rows[0].querySelector('.douyin-item-import').click();
    await v2flush(150);
    const posts = v2details()
      .filter(row => row.method === 'POST' && row.url === '/api/videos');
    return {
      ready,
      rowCount: rows.length,
      rowData,
      worksUrl: v2records()
        .filter(url => url.indexOf('/api/douyin/official/works') >= 0).slice(-1)[0] || '',
      posted: posts.length - postsBefore,
      postedUrl: posts.length ? posts[posts.length - 1].body.url : '',
      urlErrorHidden: v2q('#urlError').hidden
    };
  },

  async v2_douyin_status_states() {
    await v2flush(120);
    const status = v2q('#douyinStatus');
    const actions = v2q('#douyinActions');
    return {
      text: status ? status.textContent : '',
      actionsHidden: actions ? actions.hidden : null,
      worksButtonsDisabled: ['#douyinOwn', '#douyinFav'].map(selector => {
        const el = v2q(selector);
        return el ? !!el.disabled : null;
      })
    };
  },

  async v2_douyin_works_loading() {
    await v2flush(120);
    const list = v2q('#douyinList');
    v2q('#douyinOwn').onclick();
    await v2flush(10);
    return {
      text: list.textContent,
      items: list.querySelectorAll('.douyin-item').length
    };
  },

  async v2_douyin_works_empty_and_503() {
    await v2flush(120);
    const list = v2q('#douyinList');
    await v2q('#douyinOwn').onclick();
    await v2flush(80);
    const empty = {
      text: list.textContent,
      items: list.querySelectorAll('.douyin-item').length
    };
    await v2q('#douyinFav').onclick();
    await v2flush(80);
    const failed = {
      text: list.textContent,
      items: list.querySelectorAll('.douyin-item').length
    };
    return { empty, failed, actionsHidden: v2q('#douyinActions').hidden };
  },

  async v2_douyin_status_failure() {
    await v2flush(120);
    const status = v2q('#douyinStatus');
    return {
      text: status ? status.textContent : '',
      actionsHidden: v2q('#douyinActions').hidden,
      listExists: !!v2q('#douyinList')
    };
  },

  async v2_douyin_import_keeps_compliance_gate() {
    await v2flush(120);
    await v2q('#douyinOwn').onclick();
    await v2flush(80);
    const rows = [...v2q('#douyinList').querySelectorAll('.douyin-item')];
    rows[0].querySelector('.douyin-item-import').click();
    await v2flush(150);
    const error = v2q('#urlError');
    return {
      rowCount: rows.length,
      errorHidden: error.hidden,
      errorText: error.textContent,
      goDisabled: v2q('#go').disabled,
      posts: v2details().filter(row => row.method === 'POST' && row.url === '/api/videos').length
    };
  },

  async v2_app_token_headers() {
    await v2flush(120);
    await api('/api/videos/v1/timeline');
    const apiRecord = v2details().filter(row => row.method === 'GET' &&
      row.url === '/api/videos/v1/timeline').slice(-1)[0] || {};
    openStream('v1', 0, 0);
    const streamUrl = globalThis.__app.streamUrls().slice(-1)[0] || '';
    closeStream();
    streamOn = false;
    await uploadLocalFile({ name: 'a.txt' });
    const uploadRecord = v2details().filter(row => row.method === 'POST' &&
      row.url.indexOf('/api/uploads') === 0).slice(-1)[0] || {};
    const appEventSource = openedStreams.find(source =>
      source.url.indexOf('/api/app/events') === 0);
    return {
      apiHeaders: apiRecord.headers || {},
      streamUrl,
      appEventUrl: appEventSource ? appEventSource.url : '',
      uploadHeaders: uploadRecord.headers || {}
    };
  }
};
"""

# 抖音扫码登录 / 双 tab 分页 / 多选批量：场景追加在 __v2scenarios 字面量之后。
# 组合式写法避免改动既有场景列表，也避免与模板字符串的 ${} 插值冲突。
DOUYIN_SCENARIOS_JS = r"""
const dyText = selector => { const el = v2q(selector); return el ? el.textContent : ''; };
const dyProp = (selector, name) => { const el = v2q(selector); return el ? el[name] : null; };
const dyClick = selector => {
  const el = v2q(selector);
  if (!el || typeof el.onclick !== 'function') return null;
  return el.onclick({ target: el, preventDefault() {} });
};
const dyCount = url => v2details().filter(row => row.url === url).length;
const dyPosts = () => v2details()
  .filter(row => row.method === 'POST' && row.url === '/api/videos');
const dyOpenCard = async () => {
  const card = v2q('#douyinCard');
  card.open = true;
  v2fire(card, 'toggle', { target: card });
  await v2flush(240);
};

globalThis.__v2scenarios = Object.assign(globalThis.__v2scenarios || {}, {

  async v2_douyin_login_qr_flow() {
    await v2flush(160);
    await dyOpenCard();
    const begun = {
      open: dyProp('#accountLoginDialog', 'open'),
      src: dyProp('#accountQrImage', 'src'),
      hint: dyText('#accountLoginHint'),
      countdown: dyText('#accountLoginCountdown'),
      begins: dyCount('/api/douyin/official/login/begin'),
      timers: timerSpecs(),
      status: dyText('#douyinStatus'),
      tabsHidden: dyProp('#douyinActions', 'hidden'),
      bodyHidden: dyProp('#douyinBody', 'hidden'),
      worksBefore: v2records().length
    };
    runTimers();
    await v2flush(240);
    const firstPoll = {
      completes: dyCount('/api/douyin/official/login/complete'),
      timers: timerSpecs(),
      open: dyProp('#accountLoginDialog', 'open')
    };
    runTimers();
    await v2flush(320);
    const done = {
      completes: dyCount('/api/douyin/official/login/complete'),
      open: dyProp('#accountLoginDialog', 'open'),
      timers: timerSpecs(),
      tabsHidden: dyProp('#douyinActions', 'hidden'),
      bodyHidden: dyProp('#douyinBody', 'hidden'),
      works: v2records().slice(begun.worksBefore)
        .filter(url => url.indexOf('/api/douyin/official/works') >= 0),
      rows: v2q('#douyinList').querySelectorAll('.douyin-item').length,
      titles: [...v2q('#douyinList').querySelectorAll('.douyin-item-title')]
        .slice(0, 2).map(el => el.textContent),
      selectedTab: (v2q('#douyinOwn') || {}).getAttribute
        ? v2q('#douyinOwn').getAttribute('aria-selected') : null,
      status: dyText('#douyinStatus'),
      batchLabel: dyText('#douyinImportSelected')
    };
    return { begun, firstPoll, done };
  },

  async v2_douyin_login_immediate_loading() {
    await v2flush(160);
    await dyOpenCard();
    await v2flush(60);
    return {
      open: dyProp('#accountLoginDialog', 'open'),
      loadingHidden: dyProp('#accountQrLoading', 'hidden'),
      loadingText: dyText('#accountQrLoading'),
      src: dyProp('#accountQrImage', 'src'),
      hint: dyText('#accountLoginHint'),
      begins: dyCount('/api/douyin/official/login/begin')
    };
  },

  async v2_douyin_login_expired_retry() {
    await v2flush(160);
    await dyOpenCard();
    runTimers();
    await v2flush(240);
    const expired = {
      open: dyProp('#accountLoginDialog', 'open'),
      error: dyText('#accountLoginError'),
      errorHidden: dyProp('#accountLoginError', 'hidden'),
      retryHidden: dyProp('#accountLoginRetry', 'hidden'),
      timers: timerSpecs(),
      countdown: dyText('#accountLoginCountdown'),
      status: dyText('#douyinStatus'),
      completed: dyCount('/api/douyin/official/login/complete')
    };
    await dyClick('#accountLoginRetry');
    await v2flush(240);
    const retried = {
      open: dyProp('#accountLoginDialog', 'open'),
      src: dyProp('#accountQrImage', 'src'),
      retryHidden: dyProp('#accountLoginRetry', 'hidden'),
      errorHidden: dyProp('#accountLoginError', 'hidden'),
      begins: dyCount('/api/douyin/official/login/begin'),
      timers: timerSpecs()
    };
    return { expired, retried };
  },

  async v2_douyin_login_cancel_and_task_switch() {
    await v2flush(160);
    await dyOpenCard();
    const opened = {
      open: dyProp('#accountLoginDialog', 'open'),
      timers: timerSpecs(),
      loginHidden: dyProp('#douyinLogin', 'hidden')
    };
    await dyClick('#accountLoginCancel');
    await v2flush(120);
    runTimers();
    await v2flush(120);
    const cancelled = {
      open: dyProp('#accountLoginDialog', 'open'),
      timers: timerSpecs(),
      completes: dyCount('/api/douyin/official/login/complete'),
      status: dyText('#douyinStatus'),
      loginHidden: dyProp('#douyinLogin', 'hidden')
    };
    await dyClick('#douyinLogin');
    await v2flush(240);
    const reopened = {
      open: dyProp('#accountLoginDialog', 'open'),
      timers: timerSpecs(),
      begins: dyCount('/api/douyin/official/login/begin')
    };
    await select('aaaa11112222');
    await v2flush(200);
    runTimers();
    await v2flush(120);
    const switched = {
      open: dyProp('#accountLoginDialog', 'open'),
      timers: timerSpecs(),
      completes: dyCount('/api/douyin/official/login/complete')
    };
    return { opened, cancelled, reopened, switched };
  },

  async v2_douyin_works_pagination() {
    await v2flush(160);
    await dyOpenCard();
    const rowsOf = () => [...v2q('#douyinList').querySelectorAll('.douyin-item')];
    const first = {
      rows: rowsOf().length,
      moreHidden: dyProp('#douyinMore', 'hidden'),
      moreText: dyText('#douyinMore'),
      endHidden: dyProp('#douyinEnd', 'hidden')
    };
    await dyClick('#douyinMore');
    await v2flush(240);
    const rows = rowsOf();
    return {
      first,
      rows: rows.length,
      titles: rows.slice(-2).map(row => row.querySelector('.douyin-item-title').textContent),
      indexes: rows.slice(-2).map(row => row.dataset.index),
      moreHidden: dyProp('#douyinMore', 'hidden'),
      endHidden: dyProp('#douyinEnd', 'hidden'),
      endText: dyText('#douyinEnd'),
      selected: rows.slice(-2).map(row => row.querySelector('.douyin-item-select').checked),
      urls: v2records().filter(url => url.indexOf('/api/douyin/official/works') >= 0)
    };
  },

  async v2_douyin_batch_import_selected() {
    await v2flush(160);
    await dyOpenCard();
    const list = v2q('#douyinList');
    const rowsOf = () => [...list.querySelectorAll('.douyin-item')];
    const noteOf = row => {
      const note = row.querySelector('.douyin-item-note');
      return note ? note.textContent : '';
    };
    const pick = index => {
      const box = rowsOf()[index].querySelector('.douyin-item-select');
      box.checked = true;
      v2fire(box, 'change', { target: box });
    };
    const label0 = dyText('#douyinImportSelected');
    pick(0);
    pick(2);
    const picked = {
      label: dyText('#douyinImportSelected'),
      disabled: dyProp('#douyinImportSelected', 'disabled'),
      selectedClass: rowsOf()[0].classList.contains('selected'),
      unselectedClass: rowsOf()[1].classList.contains('selected')
    };
    await dyClick('#douyinSelectAll');
    const all = {
      label: dyText('#douyinImportSelected'),
      pressed: v2q('#douyinSelectAll').getAttribute('aria-pressed'),
      checked: rowsOf().every(row => row.querySelector('.douyin-item-select').checked)
    };
    await dyClick('#douyinSelectAll');
    const cleared = {
      label: dyText('#douyinImportSelected'),
      checked: rowsOf().filter(row => row.querySelector('.douyin-item-select').checked).length
    };
    pick(0);
    pick(2);
    await dyClick('#douyinImportSelected');
    await v2flush(400);
    const rows = rowsOf();
    return {
      label0,
      picked,
      all,
      cleared,
      posts: dyPosts().map(row => row.body && row.body.url),
      progress: dyText('#douyinProgress'),
      progressHidden: dyProp('#douyinProgress', 'hidden'),
      states: rows.map(row => ({
        failed: row.classList.contains('failed'),
        state: row.dataset.state || '',
        note: noteOf(row)
      })),
      urlErrorHidden: dyProp('#urlError', 'hidden'),
      urlErrorText: dyText('#urlError'),
      toast: dyText('#toast'),
      batchLabel: dyText('#douyinImportSelected'),
      batchDisabled: dyProp('#douyinImportSelected', 'disabled')
    };
  },

  async v2_douyin_batch_progress() {
    await v2flush(160);
    await dyOpenCard();
    await dyClick('#douyinSelectAll');
    dyClick('#douyinImportSelected');
    await v2flush(400);
    const rows = [...v2q('#douyinList').querySelectorAll('.douyin-item')];
    const noteOf = row => {
      const note = row.querySelector('.douyin-item-note');
      return note ? note.textContent : '';
    };
    return {
      progress: dyText('#douyinProgress'),
      posts: dyPosts().length,
      notes: rows.map(noteOf),
      batchDisabled: dyProp('#douyinImportSelected', 'disabled')
    };
  },

  async v2_douyin_login_shutdown_cleanup() {
    await v2flush(160);
    await dyOpenCard();
    const before = {
      open: dyProp('#accountLoginDialog', 'open'),
      timers: timerSpecs()
    };
    const appSource = openedStreams.find(source =>
      source.url.indexOf('/api/app/events') === 0);
    if (appSource) appSource.emit('app_shutdown', { reason: 'test' });
    await v2flush(160);
    runTimers();
    await v2flush(160);
    return {
      before,
      after: timerSpecs(),
      completes: dyCount('/api/douyin/official/login/complete'),
      terminal: document.body.textContent.indexOf('已退出') >= 0
    };
  }
});
"""

ACCOUNT_SCENARIOS_JS = r"""
const acText = selector => { const el = v2q(selector); return el ? el.textContent : ''; };
const acHidden = selector => { const el = v2q(selector); return el ? !!el.hidden : null; };
const acClass = selector => { const el = v2q(selector); return el ? el.className : ''; };
const acCount = url => v2details().filter(row => row.url === url).length;
const acAction = (platform, action) => {
  const el = v2q('#accountActions-' + platform + ' [data-account-action="' + action + '"]');
  if (!el || typeof el.onclick !== 'function') return null;
  return el.onclick({ target: el, preventDefault() {} });
};
const acLabels = platform => {
  const box = v2q('#accountActions-' + platform);
  return box ? [...box.querySelectorAll('button')].map(el => el.textContent) : [];
};
const acOpenSettings = async () => {
  v2q('#settingsBtn').onclick();
  await v2flush(200);
  v2fire(v2q('#settings'), 'click', { target: v2q('#settingsTab-system') });
  await v2flush(200);
};
const acIndex = (method, url) => v2details()
  .findIndex(row => row.method === method && row.url === url);

globalThis.__v2scenarios = Object.assign(globalThis.__v2scenarios || {}, {

  async v2_account_bili_login_flow() {
    await v2flush(240);
    await acOpenSettings();
    const initial = {
      badge: acText('#accountBadge-bili'),
      meta: acText('#accountMeta-bili'),
      labels: acLabels('bili'),
      update: acText('#accountUpdate-bili'),
      updateHidden: acHidden('#accountUpdate-bili'),
      incompatHidden: acHidden('#accountIncompat-bili')
    };
    await acAction('bili', 'login');
    await v2flush(240);
    const begun = {
      open: dyProp('#accountLoginDialog', 'open'),
      title: acText('#accountLoginTitle'),
      hint: acText('#accountLoginHint'),
      src: dyProp('#accountQrImage', 'src'),
      begins: acCount('/api/bili/login/begin'),
      timers: timerSpecs()
    };
    runTimers();
    await v2flush(360);
    const done = {
      open: dyProp('#accountLoginDialog', 'open'),
      completes: acCount('/api/bili/login/complete'),
      statusCalls: acCount('/api/bili/status'),
      badge: acText('#accountBadge-bili'),
      meta: acText('#accountMeta-bili'),
      labels: acLabels('bili'),
      timers: timerSpecs()
    };
    return { initial, begun, done };
  },

  async v2_account_bili_switch_flow() {
    await v2flush(240);
    await acOpenSettings();
    await acAction('bili', 'switch');
    await v2flush(120);
    const confirm = {
      open: dyProp('#accountConfirmDialog', 'open'),
      title: acText('#accountConfirmTitle'),
      message: acText('#accountConfirmMessage'),
      okLabel: acText('#accountConfirmOk')
    };
    v2q('#accountConfirmOk').onclick();
    await v2flush(360);
    const afterConfirm = {
      logout: acCount('/api/bili/logout'),
      begins: acCount('/api/bili/login/begin'),
      logoutIndex: acIndex('POST', '/api/bili/logout'),
      beginIndex: acIndex('POST', '/api/bili/login/begin'),
      loginOpen: dyProp('#accountLoginDialog', 'open'),
      confirmOpen: dyProp('#accountConfirmDialog', 'open'),
      timers: timerSpecs()
    };
    runTimers();
    await v2flush(360);
    const done = {
      completes: acCount('/api/bili/login/complete'),
      loginOpen: dyProp('#accountLoginDialog', 'open'),
      statusCalls: acCount('/api/bili/status'),
      badge: acText('#accountBadge-bili'),
      meta: acText('#accountMeta-bili'),
      labels: acLabels('bili')
    };
    return { confirm, afterConfirm, done };
  },

  async v2_account_bili_logout_flow() {
    await v2flush(240);
    await acOpenSettings();
    await acAction('bili', 'logout');
    await v2flush(120);
    const confirm = {
      open: dyProp('#accountConfirmDialog', 'open'),
      message: acText('#accountConfirmMessage')
    };
    v2q('#accountConfirmOk').onclick();
    await v2flush(300);
    return {
      confirm,
      logout: acCount('/api/bili/logout'),
      begins: acCount('/api/bili/login/begin'),
      confirmOpen: dyProp('#accountConfirmDialog', 'open'),
      badge: acText('#accountBadge-bili'),
      meta: acText('#accountMeta-bili'),
      labels: acLabels('bili')
    };
  },

  async v2_account_display_labels() {
    await v2flush(260);
    await acOpenSettings();
    return {
      douyin: {
        text: acText('#accountMeta-douyin'),
        title: v2q('#accountMeta-douyin') ? v2q('#accountMeta-douyin').title : ''
      },
      bili: {
        text: acText('#accountMeta-bili'),
        title: v2q('#accountMeta-bili') ? v2q('#accountMeta-bili').title : ''
      }
    };
  },

  async v2_account_no_switch_when_supported() {
    await v2flush(260);
    await acOpenSettings();
    const btn = v2q('#accountActions-douyin [data-account-action="cli_install"]');
    return {
      installBtn: !!btn,
      installLabel: btn ? btn.textContent : '',
      noteHidden: acHidden('#accountInstallNote-douyin')
    };
  },

  async v2_cli_updates_reminder() {
    await v2flush(260);
    await acOpenSettings();
    return {
      cliCalls: acCount('/api/system/cli-updates'),
      douyin: {
        text: acText('#accountUpdate-douyin'),
        hidden: acHidden('#accountUpdate-douyin'),
        badge: acText('#accountBadge-douyin')
      },
      bili: {
        text: acText('#accountUpdate-bili'),
        hidden: acHidden('#accountUpdate-bili'),
        badge: acText('#accountBadge-bili')
      }
    };
  },

  async v2_account_incompatible() {
    await v2flush(260);
    await acOpenSettings();
    const bili = {
      text: acText('#accountIncompat-bili'),
      hidden: acHidden('#accountIncompat-bili'),
      cls: acClass('#accountIncompat-bili'),
      labels: acLabels('bili'),
      badge: acText('#accountBadge-bili')
    };
    await dyOpenCard();
    const douyin = {
      status: dyText('#douyinStatus'),
      statusClass: acClass('#douyinStatus'),
      actionsHidden: dyProp('#douyinActions', 'hidden'),
      loginHidden: dyProp('#douyinLogin', 'hidden'),
      works: v2records().filter(url => url.indexOf('/api/douyin/official/works') >= 0)
    };
    return { bili, douyin };
  },

  async v2_account_install_guidance() {
    await v2flush(260);
    await acOpenSettings();
    const labels = { douyin: acLabels('douyin'), bili: acLabels('bili') };
    await acAction('douyin', 'install');
    await v2flush(60);
    const douyin = {
      hidden: acHidden('#accountInstall-douyin'),
      text: acText('#accountInstall-douyin'),
      link: v2q('#accountInstall-douyin a') ? v2q('#accountInstall-douyin a').getAttribute('href') : '',
      target: v2q('#accountInstall-douyin a') ? v2q('#accountInstall-douyin a').getAttribute('target') : ''
    };
    await acAction('bili', 'install');
    await v2flush(60);
    const bili = {
      hidden: acHidden('#accountInstall-bili'),
      text: acText('#accountInstall-bili'),
      link: v2q('#accountInstall-bili a') ? v2q('#accountInstall-bili a').getAttribute('href') : '',
      rel: v2q('#accountInstall-bili a') ? v2q('#accountInstall-bili a').getAttribute('rel') : ''
    };
    await acAction('douyin', 'install');
    await v2flush(60);
    const collapsed = acHidden('#accountInstall-douyin');
    return { labels, douyin, bili, collapsed };
  },

  async v2_account_bili_poll_cleanup() {
    await v2flush(240);
    await acOpenSettings();
    await acAction('bili', 'login');
    await v2flush(240);
    const opened = {
      open: dyProp('#accountLoginDialog', 'open'),
      timers: timerSpecs()
    };
    await dyClick('#accountLoginCancel');
    await v2flush(120);
    runTimers();
    await v2flush(160);
    const cancelled = {
      open: dyProp('#accountLoginDialog', 'open'),
      timers: timerSpecs(),
      completes: acCount('/api/bili/login/complete')
    };
    await acAction('bili', 'login');
    await v2flush(240);
    const reopened = {
      open: dyProp('#accountLoginDialog', 'open'),
      timers: timerSpecs()
    };
    await select('aaaa11112222');
    await v2flush(200);
    runTimers();
    await v2flush(160);
    const switched = {
      open: dyProp('#accountLoginDialog', 'open'),
      timers: timerSpecs(),
      completes: acCount('/api/bili/login/complete')
    };
    await acAction('bili', 'login');
    await v2flush(240);
    const beforeShutdown = { timers: timerSpecs() };
    const appSource = openedStreams.find(source =>
      source.url.indexOf('/api/app/events') === 0);
    if (appSource) appSource.emit('app_shutdown', { reason: 'test' });
    await v2flush(200);
    runTimers();
    await v2flush(160);
    return {
      opened, cancelled, reopened, switched, beforeShutdown,
      afterShutdown: { timers: timerSpecs(), completes: acCount('/api/bili/login/complete') },
      terminal: document.body.textContent.indexOf('已退出') >= 0
    };
  },

  async v2_account_switch_confirm_cleanup() {
    await v2flush(240);
    await acOpenSettings();
    await acAction('bili', 'switch');
    await v2flush(120);
    const opened = { open: dyProp('#accountConfirmDialog', 'open') };
    await select('aaaa11112222');
    await v2flush(220);
    return {
      opened,
      confirmOpen: dyProp('#accountConfirmDialog', 'open'),
      logout: acCount('/api/bili/logout'),
      begins: acCount('/api/bili/login/begin'),
      loginOpen: dyProp('#accountLoginDialog', 'open'),
      timers: timerSpecs()
    };
  },

  async v2_douyin_account_entry() {
    await v2flush(240);
    await dyOpenCard();
    await v2flush(240);
    const bar = {
      hidden: dyProp('#douyinAccountBar', 'hidden'),
      text: dyText('#douyinAccountId'),
      title: v2q('#douyinAccountId') ? v2q('#douyinAccountId').title : '',
      switchExists: !!v2q('#douyinAccountSwitch'),
      switchLabel: dyText('#douyinAccountSwitch')
    };
    dyClick('#douyinAccountSwitch');
    await v2flush(120);
    return {
      bar,
      confirmOpen: dyProp('#accountConfirmDialog', 'open'),
      confirmMessage: acText('#accountConfirmMessage'),
      logout: acCount('/api/douyin/official/logout')
    };
  },

  async v2_douyin_parallel_prefetch() {
    await v2flush(160);
    const realFetch = globalThis.fetch;
    const gates = [];
    const started = [];
    globalThis.fetch = (url, opts) => {
      const target = String(url);
      if (target.indexOf('/api/douyin/official/works') === 0) {
        started.push(target);
        return new Promise((resolve, reject) => {
          gates.push(() => Promise.resolve(realFetch(url, opts)).then(resolve, reject));
        });
      }
      return realFetch(url, opts);
    };
    try {
      const card = v2q('#douyinCard');
      card.open = true;
      v2fire(card, 'toggle', { target: card });
      await v2flush(120);
      const before = {
        started: started.slice(),
        rows: v2q('#douyinList').querySelectorAll('.douyin-item').length,
        text: dyText('#douyinList')
      };
      gates.slice().forEach(release => release());
      await v2flush(300);
      const rows = [...v2q('#douyinList').querySelectorAll('.douyin-item')];
      const after = {
        rows: rows.length,
        titles: rows.slice(0, 2).map(row => row.querySelector('.douyin-item-title').textContent),
        urls: v2records().filter(url => url.indexOf('/api/douyin/official/works') >= 0)
      };
      await dyClick('#douyinFav');
      await v2flush(160);
      const favRows = [...v2q('#douyinList').querySelectorAll('.douyin-item')];
      return {
        before,
        after,
        switched: {
          rows: favRows.length,
          titles: favRows.map(row => row.querySelector('.douyin-item-title').textContent),
          selected: v2q('#douyinFav').getAttribute('aria-selected'),
          urls: v2records().filter(url => url.indexOf('/api/douyin/official/works') >= 0)
        }
      };
    } finally {
      globalThis.fetch = realFetch;
    }
  },

  async v2_douyin_switch_flow() {
    await v2flush(240);
    await dyOpenCard();
    await v2flush(240);
    dyClick('#douyinAccountSwitch');
    await v2flush(120);
    const confirm = {
      open: dyProp('#accountConfirmDialog', 'open'),
      message: acText('#accountConfirmMessage')
    };
    v2q('#accountConfirmOk').onclick();
    await v2flush(360);
    const afterConfirm = {
      logout: acCount('/api/douyin/official/logout'),
      begins: acCount('/api/douyin/official/login/begin'),
      logoutIndex: acIndex('POST', '/api/douyin/official/logout'),
      beginIndex: acIndex('POST', '/api/douyin/official/login/begin'),
      loginOpen: dyProp('#accountLoginDialog', 'open'),
      qr: dyProp('#accountQrImage', 'src'),
      accountBarHidden: dyProp('#douyinAccountBar', 'hidden')
    };
    runTimers();
    await v2flush(360);
    return {
      confirm,
      afterConfirm,
      done: {
        completes: acCount('/api/douyin/official/login/complete'),
        loginOpen: dyProp('#accountLoginDialog', 'open'),
        status: dyText('#douyinStatus'),
        barText: dyText('#douyinAccountId'),
        barHidden: dyProp('#douyinAccountBar', 'hidden'),
        works: v2records().filter(url => url.indexOf('/api/douyin/official/works') >= 0).length
      }
    };
  },

  async v2_account_cli_install_flow() {
    await v2flush(240);
    await acOpenSettings();
    const installBtn = () =>
      v2q('#accountActions-douyin [data-account-action="cli_install"]');
    const initial = {
      labels: acLabels('douyin'),
      note: acText('#accountInstallNote-douyin'),
      noteHidden: acHidden('#accountInstallNote-douyin'),
      progressHidden: acHidden('#accountInstallProgress-douyin'),
      disabled: installBtn() ? installBtn().disabled : null
    };
    await acAction('douyin', 'cli_install');
    await v2flush(80);
    const started = {
      posts: acCount('/api/douyin/official/install'),
      disabled: installBtn() ? installBtn().disabled : null,
      label: installBtn() ? installBtn().textContent : '',
      noteHidden: acHidden('#accountInstallNote-douyin'),
      progressHidden: acHidden('#accountInstallProgress-douyin'),
      text: acText('#accountInstallText-douyin'),
      timers: timerSpecs()
    };
    runTimers();
    await v2flush(80);
    const downloading = {
      text: acText('#accountInstallText-douyin'),
      progressHidden: acHidden('#accountInstallProgress-douyin'),
      barValue: v2q('#accountInstallBar-douyin') ? v2q('#accountInstallBar-douyin').value : '',
      barIndeterminate: v2q('#accountInstallBar-douyin') ? v2q('#accountInstallBar-douyin').getAttribute('value') === null : null
    };
    runTimers();
    await v2flush(80);
    const installing = {
      text: acText('#accountInstallText-douyin'),
      disabled: installBtn() ? installBtn().disabled : null
    };
    runTimers();
    await v2flush(200);
    const done = {
      labels: acLabels('douyin'),
      installButton: !!installBtn(),
      badge: acText('#accountBadge-douyin'),
      meta: acText('#accountMeta-douyin'),
      noteHidden: acHidden('#accountInstallNote-douyin'),
      progressHidden: acHidden('#accountInstallProgress-douyin'),
      text: acText('#accountInstallText-douyin'),
      statusCalls: acCount('/api/douyin/official/status'),
      cliCalls: acCount('/api/system/cli-updates'),
      timers: timerSpecs()
    };
    return { initial, started, downloading, installing, done };
  },

  async v2_account_cli_install_failure_retry() {
    await v2flush(240);
    await acOpenSettings();
    const installBtn = () =>
      v2q('#accountActions-douyin [data-account-action="cli_install"]');
    await acAction('douyin', 'cli_install');
    await v2flush(60);
    runTimers();
    await v2flush(100);
    const failed = {
      posts: acCount('/api/douyin/official/install'),
      label: installBtn() ? installBtn().textContent : '',
      enabled: installBtn() ? !installBtn().disabled : null,
      text: acText('#accountInstallText-douyin'),
      progressHidden: acHidden('#accountInstallProgress-douyin'),
      badge: acText('#accountBadge-douyin'),
      timers: timerSpecs()
    };
    await acAction('douyin', 'cli_install');
    await v2flush(60);
    const retryStarted = {
      posts: acCount('/api/douyin/official/install'),
      disabled: installBtn() ? installBtn().disabled : null
    };
    runTimers();
    await v2flush(80);
    runTimers();
    await v2flush(200);
    const done = {
      labels: acLabels('douyin'),
      badge: acText('#accountBadge-douyin'),
      meta: acText('#accountMeta-douyin'),
      installButton: !!installBtn(),
      progressHidden: acHidden('#accountInstallProgress-douyin'),
      text: acText('#accountInstallText-douyin')
    };
    return { failed, retryStarted, done };
  },

  async v2_account_external_switch_hint() {
    await v2flush(240);
    await acOpenSettings();
    return {
      labels: acLabels('douyin'),
      note: acText('#accountInstallNote-douyin'),
      noteHidden: acHidden('#accountInstallNote-douyin'),
      badge: acText('#accountBadge-douyin'),
      meta: acText('#accountMeta-douyin')
    };
  },

  async v2_account_cli_install_in_progress() {
    await v2flush(240);
    await acOpenSettings();
    const installBtn = () =>
      v2q('#accountActions-douyin [data-account-action="cli_install"]');
    return {
      labels: acLabels('douyin'),
      disabled: installBtn() ? installBtn().disabled : null,
      progressHidden: acHidden('#accountInstallProgress-douyin'),
      text: acText('#accountInstallText-douyin'),
      posts: acCount('/api/douyin/official/install')
    };
  },

  async v2_douyin_original_links_and_images() {
    await v2flush(160);
    await dyOpenCard();
    await v2flush(260);
    const rows = [...v2q('#douyinList').querySelectorAll('.douyin-item')];
    return {
      rows: rows.map(row => {
        const title = row.querySelector('.douyin-item-title');
        const link = row.querySelector('a.douyin-item-title');
        const badge = row.querySelector('.douyin-item-kind');
        return {
          title: title ? title.textContent : '',
          tag: title ? title.tagName : '',
          href: link ? link.getAttribute('href') : '',
          target: link ? link.getAttribute('target') : '',
          rel: link ? link.getAttribute('rel') : '',
          badge: badge ? badge.textContent : ''
        };
      })
    };
  }
});
"""

CLI_JOB_SCENARIOS_JS = r"""
const cjPosts = () => v2details()
  .filter(row => row.method === 'POST' && row.url === '/api/cli-jobs');
const cjGets = () => v2details()
  .filter(row => row.method === 'GET' && row.url.indexOf('/api/cli-jobs/') === 0);
const cjBodies = () => cjPosts().map(row => row.body || {});
const cjRows = selector => [...v2q(selector).querySelectorAll('.douyin-item')];
const cjTitles = selector => cjRows(selector)
  .map(row => row.querySelector('.douyin-item-title').textContent);

globalThis.__v2scenarios = Object.assign(globalThis.__v2scenarios || {}, {

  async v2_cli_jobs_progress_and_cache() {
    await v2flush(160);
    await dyOpenCard();
    const starting = {
      posts: cjPosts().length,
      bodies: cjBodies(),
      text: dyText('#douyinList'),
      moreHidden: dyProp('#douyinMore', 'hidden')
    };
    runTimers();
    await v2flush(180);
    const running = {
      text: dyText('#douyinList'),
      gets: cjGets().length,
      timers: timerSpecs(),
      rows: cjRows('#douyinList').length
    };
    runTimers();
    await v2flush(220);
    const done = {
      rows: cjRows('#douyinList').length,
      titles: cjTitles('#douyinList'),
      gets: cjGets().length,
      timers: timerSpecs(),
      moreHidden: dyProp('#douyinMore', 'hidden')
    };
    const postsBefore = cjPosts().length;
    await dyClick('#douyinFav');
    await v2flush(80);
    const cached = {
      rows: cjRows('#douyinList').length,
      titles: cjTitles('#douyinList'),
      posts: cjPosts().length - postsBefore,
      selected: v2q('#douyinFav').getAttribute('aria-selected'),
      fromCache: v2q('#douyinList').dataset.fromCache,
      text: dyText('#douyinList')
    };
    return { starting, running, done, cached };
  },

  async v2_bili_checking_state() {
    await v2flush(260);
    return {
      text: dyText('#biliStatus'),
      actionsHidden: dyProp('#biliActions', 'hidden'),
      loginHidden: dyProp('#biliLogin', 'hidden'),
      badge: acText('#accountBadge-bili'),
      actionsText: acText('#accountActions-bili')
    };
  },

  async v2_cli_jobs_immediate_cache() {
    await v2flush(160);
    await dyOpenCard();
    const rows = cjRows('#douyinList');
    return {
      rows: rows.length,
      titles: cjTitles('#douyinList'),
      posts: cjPosts().length,
      gets: cjGets().length,
      timers: timerSpecs(),
      fromCache: v2q('#douyinList').dataset.fromCache
    };
  },

  async v2_cli_jobs_error() {
    await v2flush(160);
    await dyOpenCard();
    runTimers();
    await v2flush(220);
    return {
      text: dyText('#douyinList'),
      className: cjRows('#douyinList').length
        ? '' : (v2q('#douyinList .douyin-empty') || {}).className || '',
      gets: cjGets().length
    };
  },

  async v2_cli_jobs_pagination() {
    await v2flush(160);
    await dyOpenCard();
    runTimers();
    await v2flush(220);
    const first = {
      rows: cjRows('#douyinList').length,
      moreHidden: dyProp('#douyinMore', 'hidden'),
      endHidden: dyProp('#douyinEnd', 'hidden')
    };
    const moreTask = dyClick('#douyinMore');
    await v2flush(160);
    const pending = {
      label: dyText('#douyinMore'),
      gets: cjGets().length,
      bodies: cjBodies()
    };
    runTimers();
    await v2flush(240);
    runTimers();
    await v2flush(240);
    await moreTask;    return {
      first,
      pending,
      rows: cjRows('#douyinList').length,
      titles: cjTitles('#douyinList'),
      bodies: cjBodies(),
      moreHidden: dyProp('#douyinMore', 'hidden'),
      endHidden: dyProp('#douyinEnd', 'hidden')
    };
  },

  async v2_cli_jobs_cleanup() {
    await v2flush(160);
    await dyOpenCard();
    runTimers();
    await v2flush(180);
    const before = { gets: cjGets().length, timers: timerSpecs() };
    await select('aaaa11112222');
    await v2flush(240);
    const switched = { gets: cjGets().length, timers: timerSpecs() };
    runTimers();
    await v2flush(160);
    const afterSwitch = { gets: cjGets().length };
    await dyOpenCard();
    runTimers();
    await v2flush(180);
    const beforeShutdown = { gets: cjGets().length, timers: timerSpecs() };
    const appSource = openedStreams.find(source =>
      source.url.indexOf('/api/app/events') === 0);
    if (appSource) appSource.emit('app_shutdown', { reason: 'test' });
    await v2flush(180);
    runTimers();
    await v2flush(160);
    return {
      before,
      switched,
      afterSwitch,
      beforeShutdown,
      afterShutdown: { gets: cjGets().length, timers: timerSpecs() },
      terminal: document.body.textContent.indexOf('已退出') >= 0
    };
  },

  async v2_account_cli_install_keeps_settings() {
    await v2flush(240);
    await acOpenSettings();
    const panel = v2q('#settings');
    const installBtn = () =>
      v2q('#accountActions-douyin [data-account-action="cli_install"]');
    const snap = () => ({
      shown: panel.classList.contains('show'),
      expanded: v2q('#settingsBtn').getAttribute('aria-expanded'),
      label: installBtn() ? installBtn().textContent : '',
      text: acText('#accountInstallText-douyin'),
      progressHidden: acHidden('#accountInstallProgress-douyin'),
      activeAction: document.activeElement && document.activeElement.dataset
        ? (document.activeElement.dataset.accountAction || '') : ''
    });
    const target = installBtn();
    let stopped = false;
    await target.onclick({
      target,
      preventDefault() {},
      stopPropagation() { stopped = true; }
    });
    if (!stopped) {
      (document._listeners.click || []).slice().forEach(fn => fn({
        target,
        preventDefault() {},
        stopPropagation() {}
      }));
    }
    await v2flush(100);
    const started = Object.assign({ stopped }, snap());
    runTimers();
    await v2flush(120);
    const downloading = snap();
    runTimers();
    await v2flush(120);
    const installing = snap();
    runTimers();
    await v2flush(260);
    const done = snap();
    return { started, downloading, installing, done };
  },

  async v2_export_menu_hover_intent() {
    await v2flush(160);
    await select('aaaa11112222');
    await v2flush(160);
    const btn = v2q('#exportBtn');
    const menu = v2q('#exportMenu');
    btn.onclick();
    const opened = {
      hidden: menu.hidden,
      expanded: btn.getAttribute('aria-expanded')
    };
    v2fire(menu, 'mouseleave', { target: menu, relatedTarget: document.body });
    const armed = { hidden: menu.hidden, timers: timerSpecs() };
    runTimers();
    await v2flush(60);
    const leftMenu = {
      hidden: menu.hidden,
      expanded: btn.getAttribute('aria-expanded'),
      timers: timerSpecs()
    };
    btn.onclick();
    v2fire(menu, 'mouseleave', { target: menu, relatedTarget: btn });
    runTimers();
    await v2flush(60);
    const movedToButton = { hidden: menu.hidden };
    v2fire(btn, 'mouseleave', { target: btn, relatedTarget: menu });
    runTimers();
    await v2flush(60);
    const movedIntoMenu = { hidden: menu.hidden };
    v2fire(btn, 'mouseleave', { target: btn, relatedTarget: document.body });
    runTimers();
    await v2flush(60);
    const leftBoth = { hidden: menu.hidden };
    btn.onclick();
    (document._listeners.click || []).slice().forEach(fn => fn({ target: v2q('#url') }));
    await v2flush(40);
    const outsideClick = { hidden: menu.hidden };
    btn.onclick();
    v2fire(menu, 'keydown', {
      key: 'Escape', target: menu, preventDefault() {}, stopPropagation() {}
    });
    await v2flush(40);
    const escaped = { hidden: menu.hidden, expanded: btn.getAttribute('aria-expanded') };
    return { opened, armed, leftMenu, movedToButton, movedIntoMenu, leftBoth,
             outsideClick, escaped };
  },

  async v2_bili_discovery_jobs() {
    await v2flush(240);
    const card = v2q('#biliCard');
    card.open = true;
    v2fire(card, 'toggle', { target: card });
    await v2flush(160);
    const starting = {
      posts: cjBodies().filter(body => body.platform === 'bili'),
      sources: cjBodies().filter(body => body.platform === 'bili').map(body => body.source),
      text: dyText('#biliList'),
      actionsHidden: dyProp('#biliActions', 'hidden'),
      tabs: ['#biliOwn', '#biliFav'].map(selector => v2q(selector)
        ? v2q(selector).textContent.trim() : null),
      historyTab: !!v2q('#biliHistory')
    };
    runTimers();
    await v2flush(180);
    runTimers();
    await v2flush(240);
    const done = {
      rows: cjRows('#biliList').length,
      titles: cjTitles('#biliList'),
      text: dyText('#biliList'),
      gets: cjGets().length,
      links: cjRows('#biliList').map(row => {
        const link = row.querySelector('a.douyin-item-title');
        return link ? {
          tag: link.tagName,
          href: link.getAttribute('href'),
          target: link.getAttribute('target'),
          rel: link.getAttribute('rel')
        } : null;
      })
    };
    await dyClick('#biliOwn');
    await v2flush(80);
    const own = {
      rows: cjRows('#biliList').length,
      titles: cjTitles('#biliList'),
      selected: v2q('#biliOwn').getAttribute('aria-selected'),
      endText: dyText('#biliEnd'),
      endHidden: dyProp('#biliEnd', 'hidden')
    };
    const box = cjRows('#biliList')[0] ? cjRows('#biliList')[0].querySelector('.douyin-item-select') : null;
    if (box) {
      box.checked = true;
      v2fire(box, 'change', { target: box });
    }
    await dyClick('#biliImportSelected');
    await v2flush(300);
    return {
      starting,
      done,
      own,
      posts: dyPosts().map(row => row.body && row.body.url),
      progress: dyText('#biliProgress'),
      laterExists: !!v2q('#biliLater')
    };
  },

  async v2_bili_own_pagination() {
    await v2flush(240);
    const card = v2q('#biliCard');
    card.open = true;
    v2fire(card, 'toggle', { target: card });
    await v2flush(180);
    runTimers();
    await v2flush(200);
    const ownPosts = () => cjBodies().filter(body =>
      body.platform === 'bili' && body.action === 'own');
    const first = {
      rows: cjRows('#biliList').length,
      titles: cjTitles('#biliList'),
      moreHidden: dyProp('#biliMore', 'hidden'),
      endHidden: dyProp('#biliEnd', 'hidden'),
      posts: ownPosts()
    };
    const moreTask = dyClick('#biliMore');
    await v2flush(60);
    const pending = {
      label: dyText('#biliMore'),
      disabled: dyProp('#biliMore', 'disabled'),
      hidden: dyProp('#biliMore', 'hidden')
    };
    runTimers();
    await v2flush(80);
    runTimers();
    await v2flush(140);
    await moreTask;
    return {
      first,
      pending,
      rows: cjRows('#biliList').length,
      titles: cjTitles('#biliList'),
      posts: ownPosts(),
      moreHidden: dyProp('#biliMore', 'hidden'),
      endHidden: dyProp('#biliEnd', 'hidden'),
      endText: dyText('#biliEnd')
    };
  },

  async v2_bili_fav_jobs() {
    await v2flush(240);
    const card = v2q('#biliCard');
    card.open = true;
    v2fire(card, 'toggle', { target: card });
    await v2flush(160);
    await dyClick('#biliFav');
    await v2flush(160);
    const folderSelect = v2q('#biliFolderSelect');
    const folderCalls = v2details()
      .filter(row => row.url === '/api/bili/folders').length;
    const favPosts = () => cjBodies().filter(body =>
      body.platform === 'bili' && body.action === 'fav');
    const first = {
      folderCalls,
      options: [...folderSelect.querySelectorAll('option')]
        .map(option => option.textContent),
      value: folderSelect.value,
      folderBarHidden: dyProp('#biliFolderBar', 'hidden'),
      posts: favPosts(),
      rows: cjRows('#biliList').length,
      titles: cjTitles('#biliList'),
      links: cjRows('#biliList').map(row => {
        const link = row.querySelector('a.douyin-item-title');
        return link ? {
          href: link.getAttribute('href'),
          target: link.getAttribute('target'),
          rel: link.getAttribute('rel')
        } : null;
      }),
      moreHidden: dyProp('#biliMore', 'hidden'),
      endHidden: dyProp('#biliEnd', 'hidden')
    };
    const moreTask = dyClick('#biliMore');
    await v2flush(60);
    const pending = {
      label: dyText('#biliMore'),
      disabled: dyProp('#biliMore', 'disabled'),
      hidden: dyProp('#biliMore', 'hidden'),
      posts: favPosts().length
    };
    runTimers();
    await v2flush(80);
    runTimers();
    await v2flush(120);
    await moreTask;
    const appended = {
      rows: cjRows('#biliList').length,
      titles: cjTitles('#biliList'),
      posts: favPosts(),
      moreHidden: dyProp('#biliMore', 'hidden'),
      endHidden: dyProp('#biliEnd', 'hidden'),
      endText: dyText('#biliEnd')
    };
    const rows = cjRows('#biliList');
    [0, 1].forEach(index => {
      const box = rows[index].querySelector('.douyin-item-select');
      box.checked = true;
      v2fire(box, 'change', { target: box });
    });
    await dyClick('#biliImportSelected');
    await v2flush(400);
    const imported = {
      posts: dyPosts().map(row => row.body && row.body.url),
      progress: dyText('#biliProgress'),
      failed: rows.filter(row => row.dataset.state === 'failed').length,
      notes: rows.map(row => {
        const note = row.querySelector('.douyin-item-note');
        return note ? note.textContent : '';
      }),
      batchLabel: dyText('#biliImportSelected')
    };
    folderSelect.value = '222';
    v2fire(folderSelect, 'change', { target: folderSelect });
    await v2flush(160);
    const switched = {
      value: v2q('#biliFolderSelect').value,
      rows: cjRows('#biliList').length,
      titles: cjTitles('#biliList'),
      posts: favPosts().slice(-1)[0],
      moreHidden: dyProp('#biliMore', 'hidden'),
      endHidden: dyProp('#biliEnd', 'hidden'),
      endText: dyText('#biliEnd'),
      checked: cjRows('#biliList')
        .filter(row => row.querySelector('.douyin-item-select').checked).length
    };
    await dyClick('#biliOwn');
    await v2flush(120);
    const back = {
      folderBarHidden: dyProp('#biliFolderBar', 'hidden'),
      selected: v2q('#biliOwn').getAttribute('aria-selected'),
      rows: cjRows('#biliList').length
    };
    return { first, pending, appended, imported, switched, back };
  },

  async v2_douyin_browser_status_login() {
    await v2flush(240);
    const initial = {
      cliStatus: dyText('#douyinStatus'),
      cardState: dyText('#douyinBrowserState'),
      accountState: acText('#accountBrowserState-douyin'),
      cardLoginHidden: dyProp('#douyinBrowserLogin', 'hidden'),
      accountLoginHidden: dyProp('#accountBrowserLogin-douyin', 'hidden'),
      statusCalls: acCount('/api/douyin/browser/status')
    };
    await dyOpenCard();
    const opened = {
      cardState: dyText('#douyinBrowserState'),
      cardLoginHidden: dyProp('#douyinBrowserLogin', 'hidden'),
      statusCalls: acCount('/api/douyin/browser/status')
    };
    dyClick('#douyinBrowserLogin');
    await v2flush(180);
    const afterLogin = {
      posts: acCount('/api/douyin/browser/login'),
      toast: dyText('#toast'),
      cardState: dyText('#douyinBrowserState')
    };
    dyClick('#accountBrowserRefresh-douyin');
    await v2flush(180);
    return {
      initial,
      opened,
      afterLogin,
      refreshed: {
        cardState: dyText('#douyinBrowserState'),
        accountState: acText('#accountBrowserState-douyin'),
        cardLoginHidden: dyProp('#douyinBrowserLogin', 'hidden'),
        accountLoginHidden: dyProp('#accountBrowserLogin-douyin', 'hidden'),
        statusCalls: acCount('/api/douyin/browser/status')
      }
    };
  },

  async v2_douyin_open_parallel() {
    await v2flush(160);
    const statusBefore = dyCount('/api/douyin/official/status');
    const postsBefore = cjPosts().length;
    const card = v2q('#douyinCard');
    card.open = true;
    v2fire(card, 'toggle', { target: card });
    await v2flush(160);
    return {
      statusBefore,
      statusAfter: dyCount('/api/douyin/official/status'),
      postsBefore,
      posts: cjPosts().length,
      bodies: cjBodies(),
      statusText: dyText('#douyinStatus'),
      tabsHidden: dyProp('#douyinActions', 'hidden'),
      loginOpen: dyProp('#accountLoginDialog', 'open'),
      loginBegins: dyCount('/api/douyin/official/login/begin')
    };
  }
});
"""
LIGHTBOX_SCENARIOS_JS = r"""
const lbQ = selector => v2q(selector);
const lbState = () => {
  const box = lbQ('#mediaLightbox');
  const img = lbQ('#mediaLightboxImg');
  const counter = lbQ('#mediaLightboxCounter');
  const prev = lbQ('#mediaLightboxPrev');
  const next = lbQ('#mediaLightboxNext');
  return {
    exists: !!box,
    open: !!(box && box.open),
    img: img ? (img.getAttribute('src') || '') : '',
    alt: img ? img.getAttribute('alt') : '',
    counter: counter ? counter.textContent : '',
    prevDisabled: prev ? prev.disabled : null,
    nextDisabled: next ? next.disabled : null,
    aria: box ? box.getAttribute('aria-label') : '',
    bodyLocked: document.body.classList.contains('lightbox-open'),
    carouselCounter: (lbQ('#carouselCounter') || {}).textContent || '',
    activeThumb: v2all('#assetStrip .asset-thumb[aria-current="true"]')
      .map(el => el.getAttribute('data-asset-index')),
    activeDot: v2all('#carouselDots [data-dot-index]')
      .filter(el => el.getAttribute('aria-current') === 'true')
      .map(el => el.getAttribute('data-dot-index'))
  };
};
const lbKey = key => v2fire(document, 'keydown',
  {key, target: document.body, preventDefault() {}});

globalThis.__v2scenarios = Object.assign(globalThis.__v2scenarios || {}, {
  async v2_media_lightbox() {
    const assets = [1, 2, 3].map(i => ({
      index: i, id: 'img-' + i, kind: 'image', label: '图' + i,
      caption: '说明' + i, name: i + '.webp',
      url: '/api/videos/v1/assets/' + i
    }));
    const data = {
      content_kind: 'image', assets, manifest: {kind: 'image', assets},
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const initial = lbState();
    if (!initial.exists) return {missing: true};
    const main = v2q('#playerTrack .carousel-slide.on .carousel-open');
    if (main) main.onclick();
    await v2flush(2);
    const opened = lbState();
    lbKey('ArrowRight');
    await v2flush(2);
    const afterRight = lbState();
    lbKey('ArrowRight');
    await v2flush(2);
    const atEnd = lbState();
    lbKey('ArrowRight');
    await v2flush(2);
    const clampedEnd = lbState();
    lbKey('ArrowLeft');
    await v2flush(2);
    const afterLeft = lbState();
    const next = v2q('#mediaLightboxNext');
    if (next && next.onclick) next.onclick({target: next, preventDefault() {}});
    await v2flush(2);
    const afterNextButton = lbState();
    const box = v2q('#mediaLightbox');
    v2fire(box, 'click', {target: box});
    await v2flush(2);
    const afterBackdrop = lbState();
    const thumbs = v2all('#assetStrip .asset-thumb');
    if (thumbs[2]) thumbs[2].onclick();
    await v2flush(2);
    const fromThumb = lbState();
    const close = v2q('#mediaLightboxClose');
    if (close && close.onclick) close.onclick({target: close, preventDefault() {}});
    await v2flush(2);
    const afterCloseButton = lbState();
    if (thumbs[0]) thumbs[0].onclick();
    await v2flush(2);
    const reopenedFirst = lbState();
    lbKey('Escape');
    await v2flush(2);
    const afterEscape = lbState();
    return {missing: false, initial, opened, afterRight, atEnd, clampedEnd,
      afterLeft, afterNextButton, afterBackdrop, fromThumb,
      afterCloseButton, reopenedFirst, afterEscape,
      slides: v2all('#playerTrack .carousel-slide').length};
  },

  async v2_description_clamp_state() {
    const longText = '很长的简介说明。'.repeat(40);
    const data = {
      content_kind: 'video',
      video: {id: 'v1', status: 'done', tags: [], description: longText,
              ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const box = v2q('#videoDescription');
    const text = v2q('#videoDescriptionText');
    const toggle = v2q('#videoDescriptionToggle');
    if (!box || !text || !toggle) return {missing: true};
    const snap = () => ({
      clamped: box.classList.contains('is-clamped'),
      expanded: toggle.getAttribute('aria-expanded'),
      toggleHidden: toggle.hidden,
      toggleText: toggle.textContent
    });
    const initial = snap();
    toggle.onclick();
    const expanded = snap();
    toggle.onclick();
    const collapsed = snap();
    data.video.description = '短简介';
    globalThis.__app.set({data});
    render();
    await v2flush(2);
    text.scrollHeight = 420;
    text.clientHeight = 40;
    globalThis.__app.fns.refreshDescriptionToggle();
    const narrowShort = snap();
    return {missing: false, initial, expanded, collapsed, narrowShort};
  }
});
"""
JOB_CARD_SCENARIOS_JS = r"""
globalThis.__v2scenarios = Object.assign(globalThis.__v2scenarios || {}, {
  async v2_job_card_layout() {
    await v2flush();
    const css = globalThis.__v2Css || '';
    const ruleText = selector => {
      const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      const match = new RegExp(escaped + '[^{}]*\\{([^}]*)\\}').exec(css);
      return match ? match[1] : '';
    };
    const declarations = selector => {
      const result = {};
      ruleText(selector).split(';').forEach(part => {
        const text = part.trim();
        if (!text) return;
        const at = text.indexOf(':');
        if (at > 0) result[text.slice(0, at).trim()] = text.slice(at + 1).trim();
      });
      return result;
    };
    const longTitle = '超长标题用于验证两行截断'.repeat(12);
    await globalThis.__app.fns.loadList();
    const rows = v2all('#list .job');
    const snapshot = row => {
      const main = row.querySelector('.job-main');
      const title = row.querySelector('.t');
      const meta = row.querySelector('.m');
      const live = row.querySelector('.job-live');
      const acts = row.querySelector('.job-acts');
      return {
        mainChildren: main ? [...main.children].map(el => el.className) : [],
        titleText: title ? title.textContent : '',
        titleAttr: title ? title.getAttribute('title') : '',
        metaText: meta ? meta.textContent : '',
        liveText: live ? live.textContent : '',
        liveTitle: live ? live.getAttribute('title') : '',
        actsInsideMain: !!(main && acts && main.contains(acts)),
        actCount: acts ? [...acts.querySelectorAll('.job-act')].length : 0,
        actionTags: acts ? [...acts.querySelectorAll('.job-act')].map(el =>
          el.getAttribute('data-act') ||
          (el.classList.contains('job-link') ? 'link' : el._tag)) : []
      };
    };
    const stateOpacity = (hover, focusWithin) => {
      const base = declarations('.job-acts').opacity;
      const revealed = declarations('.job:hover .job-acts').opacity;
      return hover || focusWithin ? (revealed || base) : base;
    };
    return {
      rows: rows.length,
      done: snapshot(rows[0]),
      running: snapshot(rows[1]),
      css: {
        job: declarations('.job'),
        cover: declarations('.job-cover'),
        title: declarations('.job .t'),
        meta: declarations('.job .m'),
        live: declarations('.job-live'),
        bar: declarations('.job .bar'),
        acts: declarations('.job-acts'),
        reveal: declarations('.job:hover .job-acts')
      },
      opacity: {
        idle: stateOpacity(false, false),
        hover: stateOpacity(true, false),
        focusWithin: stateOpacity(false, true)
      }
    };
  }
});
"""

CENTER_LAYOUT_SCENARIOS_JS = r"""
globalThis.__v2scenarios = Object.assign(globalThis.__v2scenarios || {}, {
  // 每次打开任务按内容类型决定默认 tab：纯静态图→画面转写，动图/实况/视频/图文→字幕转写；
  // 同一轮里重点验证「图文(ocr) → 视频(asr)」不会停留在画面转写，且高亮/aria/占位符跟着 tab 走。
  async v2_default_tab_follows_content_kind() {
    await v2flush(60);
    const tabsState = () => {
      const tabs = v2all('#tabs .tab');
      return {
        tab: globalThis.__app.peek().tab,
        on: tabs.filter(t => t.classList.contains('on')).map(t => t.dataset.tab),
        selected: tabs.filter(t => t.getAttribute('aria-selected') === 'true')
          .map(t => t.dataset.tab),
        roving: tabs.filter(t => t.tabIndex === 0).map(t => t.dataset.tab),
        labelledBy: v2q('#pane').getAttribute('aria-labelledby'),
        placeholder: v2q('#search').placeholder,
        visualRows: v2all('#pane .visual-row').length,
        subtitleRows: v2all('#pane .row').length - v2all('#pane .visual-row').length
      };
    };
    const still = {index: 1, id: 's1', kind: 'image', motion: 'still',
                   label: '图1', name: '1.webp', url: '/api/videos/v1/assets/1'};
    const animation = {index: 1, id: 'a1', kind: 'image', motion: 'animation',
                       label: '动图1', name: '1.gif', url: '/api/videos/v1/assets/1'};
    const live = {index: 1, id: 'l1', kind: 'image', motion: 'live',
                  label: '实况1', name: '1.jpg', url: '/api/videos/v1/assets/1',
                  motion_url: '/api/videos/v1/assets/1/motion'};
    const makeData = (kind, extra) => Object.assign({
      content_kind: kind,
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'skipped'},
      segments: [{idx: 0, start: 0, end: 2, text: '第一段', speaker: null}],
      speakers: [], ocr: [], visual: [], llm_entities: []
    }, extra || {});
    const staticImageData = () => makeData('image', {
      assets: [still],
      ocr: [{start: 1, text: '图中文案', frame: 'f_00001.jpg'}]
    });
    const cases = [
      ['staticImage', staticImageData()],
      ['animation', makeData('image', {assets: [animation]})],
      ['live', makeData('image', {assets: [live]})],
      ['video', makeData('video', {main_video_path: 'D:/videos/v1.mp4'})],
      ['mixed', makeData('mixed', {assets: [still], main_video_path: 'D:/videos/v1.mp4'})],
      ['staticImageAgain', staticImageData()]
    ];
    const snapshots = {};
    for (const [key, payload] of cases) {
      globalThis.__app.setTimeline(payload);
      await select('v1');
      await v2flush(60);
      snapshots[key] = tabsState();
    }
    // tab 变量一旦变化（深链恢复/事件回填），重绘也必须把高亮、aria、占位符同步过去
    globalThis.__app.set({tab: 'ent'});
    render();
    snapshots.afterRenderWithEnt = tabsState();
    return snapshots;
  },

  // 轮播里的图片/实况比例与舞台接近时，旧实现会加 .fit-cover 裁掉画面；现在只允许主视频铺满。
  async v2_carousel_media_keeps_aspect_contained() {
    const still = {index: 1, id: 's1', kind: 'image', motion: 'still',
                   label: '图1', name: '1.webp', url: '/api/videos/v1/assets/1'};
    const live = {index: 2, id: 'l1', kind: 'image', motion: 'live',
                  label: '实况1', name: '2.jpg', url: '/api/videos/v1/assets/2',
                  motion_url: '/api/videos/v1/assets/2/motion'};
    const data = {
      content_kind: 'image', assets: [still, live],
      video: {id: 'v1', status: 'done', tags: [], ocr_status: 'ok', vision_status: 'skipped'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'ocr', searchActive: false});
    render();
    await v2flush(10);
    const player = v2q('#player');
    const img = v2q('#playerTrack .carousel-slide[data-slide-kind="image"] img');
    const motion = v2q('#playerTrack .carousel-slide[data-slide-kind="live"] .carousel-motion');
    if (!img || !motion) return {missing: true, img: !!img, motion: !!motion};
    player.clientWidth = 800; player.clientHeight = 450;
    player.videoWidth = 1600; player.videoHeight = 900;
    [img, motion].forEach(el => {
      el.clientWidth = 800; el.clientHeight = 450;
      el.naturalWidth = 800; el.naturalHeight = 450;
      el.videoWidth = 800; el.videoHeight = 450;
    });
    v2fire(player, 'resize', {});
    return {
      missing: false,
      imgFitCover: img.classList.contains('fit-cover'),
      motionFitCover: motion.classList.contains('fit-cover'),
      playerFitCover: player.classList.contains('fit-cover'),
      imgClass: img.className
    };
  },

  // 简介展开后文本可滚动，切换按钮必须是文本的兄弟节点且始终可点；滚动到末尾也能收起。
  async v2_description_toggle_survives_text_scroll() {
    const longText = '简介正文很长，用于验证展开后按钮仍在滚动区外。'.repeat(40);
    const data = {
      content_kind: 'video',
      video: {id: 'v1', status: 'done', tags: [], description: longText,
              ocr_status: 'ok', vision_status: 'ok'},
      segments: [], speakers: [], ocr: [], visual: [], llm_entities: []
    };
    globalThis.__app.set({current: 'v1', data, tab: 'asr', searchActive: false});
    render();
    await v2flush(5);
    const box = v2q('#videoDescription');
    const text = v2q('#videoDescriptionText');
    const toggle = v2q('#videoDescriptionToggle');
    if (!box || !text || !toggle) return {missing: true};
    const children = [...box.children];
    const structure = {
      toggleParentIsBox: toggle.parentNode === box,
      textParentIsBox: text.parentNode === box,
      textBeforeToggle: children.indexOf(text) < children.indexOf(toggle),
      toggleInsideText: text.contains(toggle)
    };
    const snap = () => ({
      expanded: box.classList.contains('expanded'),
      aria: toggle.getAttribute('aria-expanded'),
      label: toggle.textContent,
      scrollTop: text.scrollTop
    });
    toggle.onclick();
    const expanded = snap();
    text.scrollTop = 9999;
    toggle.onclick();
    const collapsedAfterScroll = snap();
    toggle.onclick();
    text.scrollTop = 9999;
    toggle.onclick();
    const collapsedAgain = snap();
    return {missing: false, structure, expanded, collapsedAfterScroll, collapsedAgain};
  }
});
"""

DISCOVERY_BADGE_SCENARIOS_JS = r"""
const dpbBadge = selector => {
  const el = v2q(selector);
  return el ? { hidden: !!el.hidden, text: el.textContent } : null;
};
const dpbOpenCard = async selector => {
  const card = v2q(selector);
  card.open = true;
  v2fire(card, 'toggle', { target: card });
  await v2flush(240);
};
const dpbCloseCard = selector => {
  const card = v2q(selector);
  card.open = false;
  v2fire(card, 'toggle', { target: card });
};

globalThis.__v2scenarios = Object.assign(globalThis.__v2scenarios || {}, {

  async v2_discovery_progress_badge() {
    await v2flush(160);
    await dpbOpenCard('#douyinCard');
    const running = {
      badge: dpbBadge('#douyinJobBadge'),
      rows: cjRows('#douyinList').length,
      posts: cjPosts().length
    };
    runTimers();
    await v2flush(220);
    runTimers();
    await v2flush(240);
    const done = {
      badge: dpbBadge('#douyinJobBadge'),
      rows: cjRows('#douyinList').length,
      titles: cjTitles('#douyinList')
    };
    const moreTask = dyClick('#douyinMore');
    await v2flush(220);
    const more = {
      badge: dpbBadge('#douyinJobBadge'),
      rows: cjRows('#douyinList').length
    };
    await dyClick('#douyinFav');
    await v2flush(220);
    const switched = {
      badge: dpbBadge('#douyinJobBadge'),
      selected: v2q('#douyinFav').getAttribute('aria-selected'),
      rows: cjRows('#douyinList').length,
      titles: cjTitles('#douyinList'),
      fromCache: v2q('#douyinList').dataset.fromCache
    };
    await dyClick('#douyinOwn');
    await v2flush(160);
    const back = { badge: dpbBadge('#douyinJobBadge') };
    dpbCloseCard('#douyinCard');
    await v2flush(60);
    const closed = { badge: dpbBadge('#douyinJobBadge') };
    await dpbOpenCard('#douyinCard');
    const reopened = { badge: dpbBadge('#douyinJobBadge') };
    await select('v1');
    await v2flush(120);
    const taskSwitched = { badge: dpbBadge('#douyinJobBadge') };
    if (moreTask) await moreTask;
    return { running, done, more, switched, back, closed, reopened, taskSwitched };
  },

  async v2_discovery_panel_mutex() {
    await v2flush(200);
    await dpbOpenCard('#douyinCard');
    const douyin = {
      douyinOpen: !!dyProp('#douyinCard', 'open'),
      biliOpen: !!dyProp('#biliCard', 'open'),
      douyinBadge: dpbBadge('#douyinJobBadge'),
      biliBadge: dpbBadge('#biliJobBadge')
    };
    await dpbOpenCard('#biliCard');
    const bili = {
      douyinOpen: !!dyProp('#douyinCard', 'open'),
      biliOpen: !!dyProp('#biliCard', 'open'),
      douyinBadge: dpbBadge('#douyinJobBadge'),
      biliBadge: dpbBadge('#biliJobBadge')
    };
    await dpbOpenCard('#douyinCard');
    const back = {
      douyinOpen: !!dyProp('#douyinCard', 'open'),
      biliOpen: !!dyProp('#biliCard', 'open'),
      biliBadge: dpbBadge('#biliJobBadge'),
      douyinBadge: dpbBadge('#douyinJobBadge')
    };
    return { douyin, bili, back };
  }
});
"""

BROWSER_SAVED_NOTICE_SCENARIOS_JS = r"""
globalThis.__v2scenarios = Object.assign(globalThis.__v2scenarios || {}, {

  async v2_douyin_browser_saved_notice() {
    await v2flush(240);
    const initial = {
      state: dyText('#douyinBrowserState'),
      accountState: acText('#accountBrowserState-douyin'),
      title: (v2q('#douyinBrowserState') || {}).title || ''
    };
    const clearToast = () => {
      const el = v2q('#toast');
      if (el) el.textContent = '';
    };
    clearToast();
    await dyClick('#douyinBrowserRefresh');
    await v2flush(220);
    const stateEl = v2q('#douyinBrowserState');
    const accountEl = v2q('#accountBrowserState-douyin');
    const saved = {
      toast: dyText('#toast'),
      state: dyText('#douyinBrowserState'),
      cardTitle: stateEl ? (stateEl.title || '') : '',
      accountTitle: accountEl ? (accountEl.title || '') : '',
      cardLoginHidden: dyProp('#douyinBrowserLogin', 'hidden')
    };
    clearToast();
    await dyClick('#douyinBrowserRefresh');
    await v2flush(220);
    const repeated = { toast: dyText('#toast'), state: dyText('#douyinBrowserState') };
    return { initial, saved, repeated };
  }
});
"""

V2_SCENARIOS_JS = (V2_SCENARIOS_JS + DOUYIN_SCENARIOS_JS + ACCOUNT_SCENARIOS_JS +
                   CLI_JOB_SCENARIOS_JS + LIGHTBOX_SCENARIOS_JS + JOB_CARD_SCENARIOS_JS +
                   CENTER_LAYOUT_SCENARIOS_JS + DISCOVERY_BADGE_SCENARIOS_JS +
                   BROWSER_SAVED_NOTICE_SCENARIOS_JS)


V2_HARNESS = HARNESS_JS
# 0) 任务卡布局场景需要读取生产 CSS，注入沙箱供场景做状态推演
V2_HARNESS = V2_HARNESS.replace(
    "sandbox.window = sandbox;",
    "sandbox.window = sandbox;\n"
    "sandbox.__v2Css = fs.readFileSync(path.join(path.dirname(appPath), 'app.css'), 'utf8');")
assert "sandbox.__v2Css" in V2_HARNESS, "任务卡布局场景缺少 CSS 注入"
# 0) 补充字幕曲线纯函数到 __app.fns 桥接表（harness 共享夹具未列出的新函数）
V2_HARNESS = V2_HARNESS.replace(
    "subsBaseFontPx, subsFullscreenFontPx, subsScrollOffset, stopSubsRaf,\n"
    "         applySubsSettings, applyTranslateSettings }",
    "subsBaseFontPx, subsFullscreenFontPx, subsScrollOffset, stopSubsRaf,\n"
    "         applySubsSettings, applyTranslateSettings,\n"
    "         subsScrollPlan, subsChunkIndex, subsCharWidth }")
assert "subsFullscreenFontPx, subsScrollOffset, stopSubsRaf" in V2_HARNESS, "字幕纯函数桥接失败"
# 1) 场景源码作为 JSON 字符串注入，避免与 harness 模板字符串冲突
V2_HARNESS = V2_HARNESS.replace(
    "const appSource = fs.readFileSync(appPath, 'utf8');",
    "const V2_SCENARIOS_JS = " + json.dumps(V2_SCENARIOS_JS, ensure_ascii=False) +
    ";\nconst appSource = fs.readFileSync(appPath, 'utf8');")
# 2) 在沙箱 fetch 之前插入按路由返回固定响应的包装
V2_HARNESS = V2_HARNESS.replace(
    "sandbox.window = sandbox;",
    r"""sandbox.window = sandbox;
const baseFetchImpl = fetchImpl;
const v2Routes = Array.isArray(config.v2Routes) ? config.v2Routes : [];
const v2RouteState = new Map();
// CLI 发现作业夹具：POST /api/cli-jobs 按 platform/source/max_time 选中定义，
// GET /api/cli-jobs/{id} 顺序返回 states；重复最后一项，便于模拟长轮询。
const v2JobDefs = Array.isArray(config.v2Jobs)
  ? config.v2Jobs.map(def => Object.assign({}, def)) : [];
const v2JobRunning = new Map();
let v2JobSeq = 0;
function v2JobPick(body) {
  return v2JobDefs.find(def => {
    if (def._used && !def.reuse) return false;
    if (String(def.platform || 'douyin') !== String(body.platform || '')) return false;
    if (String(def.action || 'works') !== String(body.action || 'works')) return false;
    if (def.source !== undefined && String(def.source) !== String(body.source || '')) return false;
    if (def.max_time !== undefined && Number(def.max_time) !== Number(body.max_time)) return false;
    if (def.count !== undefined && Number(def.count) !== Number(body.count)) return false;
    if (def.media_id !== undefined && String(def.media_id) !== String(body.media_id)) return false;
    if (def.page !== undefined && Number(def.page) !== Number(body.page)) return false;
    if (def.page_size !== undefined && Number(def.page_size) !== Number(body.page_size)) return false;
    return true;
  });
}
function v2JobPost(body) {
  const def = v2JobPick(body || {});
  if (!def) return jsonResponse({});
  def._used = true;
  const id = 'job-' + String(body.platform || 'douyin') + '-' +
    String(body.source || '') + '-' + (++v2JobSeq);
  if (def.immediate) {
    return jsonResponse(Object.assign({
      job_id: id,
      platform: String(body.platform || 'douyin'),
      action: String(body.action || 'works'),
      source: String(body.source || '')
    }, def.immediate));
  }
  v2JobRunning.set(id, { def, index: 0 });
  return jsonResponse({ job_id: id });
}
function v2JobGet(id, opts) {
  const job = v2JobRunning.get(id);
  if (!job) return errorResponse(404, '作业不存在');
  const states = Array.isArray(job.def.states) ? job.def.states : [];
  const entry = states.length
    ? states[Math.min(job.index, states.length - 1)]
    : { state: 'done', result: job.def.result || {} };
  job.index += 1;
  if (entry.pending) return v2PendingResponse(opts);
  if (entry.status && entry.status >= 400) {
    return errorResponse(entry.status, entry.detail || '');
  }
  return jsonResponse(entry);
}
const v2SafeBody = body => {
  if (body === undefined || body === null) return null;
  if (typeof body !== 'string') return '[binary]';
  try { return JSON.parse(body); } catch (e) { return body; }
};
function v2Record(method, url, opts) {
  requests.push(method + ' ' + url);
  requestDetails.push({
    method, url,
    body: v2SafeBody(opts && opts.body),
    headers: Object.assign({}, (opts && opts.headers) || {}),
    contentType: opts && opts.headers ? opts.headers['Content-Type'] : null
  });
}
function v2AbortError() {
  const err = new Error('aborted');
  err.name = 'AbortError';
  return err;
}
function v2StreamResponse(events, format, opts) {
  const sse = format !== 'ndjson';
  const text = events.map(event => sse
    ? 'data: ' + JSON.stringify(event) + '\n\n'
    : JSON.stringify(event) + '\n').join('');
  const bytes = new TextEncoder().encode(text);
  return Promise.resolve({
    ok: true,
    status: 200,
    headers: { get: () => sse ? 'text/event-stream' : 'application/x-ndjson' },
    text: async () => text,
    json: async () => JSON.parse(text),
    body: {
      getReader() {
        let sent = false;
        return {
          read: async () => {
            if (sent) return { done: true };
            sent = true;
            return { done: false, value: bytes };
          },
          cancel() {}
        };
      }
    }
  });
}
function v2PendingResponse(opts) {
  return new Promise((resolve, reject) => {
    const signal = opts && opts.signal;
    if (!signal) return;
    if (signal.aborted) return reject(v2AbortError());
    signal.addEventListener('abort', () => reject(v2AbortError()), { once: true });
  });
}
sandbox.fetch = function(url, opts) {
  const method = (opts && opts.method) || 'GET';
  const target = String(url);
  if (method === 'POST' && target === '/api/cli-jobs') {
    v2Record(method, target, opts);
    return v2JobPost(v2SafeBody(opts && opts.body));
  }
  const jobGet = target.match(/^\/api\/cli-jobs\/([^/?]+)/);
  if (method === 'GET' && jobGet) {
    v2Record(method, target, opts);
    return v2JobGet(decodeURIComponent(jobGet[1]), opts);
  }
  const route = v2Routes.find(row => (row.method || 'GET') === method &&
    (target === row.url || target.indexOf(row.url + '?') === 0));
  if (route) {
    v2Record(method, target, opts);
    if (route.status && route.status >= 400) {
      const detail = route.detail !== undefined ? route.detail
        : (route.response && route.response.detail !== undefined ? route.response.detail : '');
      return errorResponse(route.status, detail);
    }
    if (route.pending) return v2PendingResponse(opts);
    if (Array.isArray(route.responses)) {
      const index = v2RouteState.get(route.url) || 0;
      v2RouteState.set(route.url, index + 1);
      const response = route.responses[Math.min(index, route.responses.length - 1)] || {};
      return jsonResponse(response);
    }
    if (Array.isArray(route.stream)) return v2StreamResponse(route.stream, route.format, opts);
    return jsonResponse(route.response || {});
  }
  return baseFetchImpl(url, opts);
};""")
# 3) 场景调度表同时接受 __v2scenarios（位于沙箱全局，而非宿主 globalThis）
V2_HARNESS = V2_HARNESS.replace(
    "if (!scenarios[scenarioName]) throw new Error('unknown scenario: ' + scenarioName);\n"
    "    payload = { ok: true, result: await scenarios[scenarioName]() };",
    "const table = Object.assign({}, scenarios, sandbox.__v2scenarios || {});\n"
    "    if (!table[scenarioName]) throw new Error('unknown scenario: ' + scenarioName);\n"
    "    payload = { ok: true, result: await table[scenarioName]() };")
# 4) 在 __app 定义之后、同一脚本作用域内追加 v2 场景；末尾重申 __app 作为完成值
V2_HARNESS = V2_HARNESS.replace(
    "globalThis.__app\n`;",
    "globalThis.__app;\n${V2_SCENARIOS_JS}\nglobalThis.__app;\n`;")
assert "globalThis.__v2scenarios" in V2_HARNESS, "v2 场景注入失败"
assert "v2Routes" in V2_HARNESS, "v2 路由注入失败"
# 具名 SSE 事件（app_shutdown）需要可派发的 addEventListener；生产对象仍是原生 EventSource。
V2_HARNESS = V2_HARNESS.replace(
    "  close() { this.closed = true; }\n  addEventListener() {}\n}",
    "  close() { this.closed = true; }\n"
    "  addEventListener(type, fn) {\n"
    "    this._listeners = this._listeners || {};\n"
    "    (this._listeners[type] = this._listeners[type] || []).push(fn);\n"
    "  }\n"
    "  emit(type, data) {\n"
    "    this._listeners = this._listeners || {};\n"
    "    (this._listeners[type] || []).forEach(fn => fn({\n"
    "      type, data: JSON.stringify(data)\n"
    "    }));\n"
    "  }\n}")
assert "emit(type, data)" in V2_HARNESS, "EventSource 具名事件派发补丁失败"
# 5) 可控 setTimeout：扫码轮询按 retry_after_seconds 延迟触发，场景显式推进，绝不真实等待
V2_HARNESS = V2_HARNESS.replace(
    "  setTimeout: () => 0,\n  clearTimeout() {},",
    "  setTimeout: (fn, ms) => {\n"
    "    const id = ++timerSeq;\n"
    "    timeouts.set(id, { fn, ms });\n"
    "    return id;\n"
    "  },\n"
    "  clearTimeout: id => { timeouts.delete(id); },\n"
    "  timerSpecs: () => [...timeouts.values()].map(item => item.ms),\n"
    "  runTimers: () => {\n"
    "    const due = [...timeouts.entries()].sort((a, b) => a[1].ms - b[1].ms);\n"
    "    let count = 0;\n"
    "    due.forEach(([id, item]) => {\n"
    "      if (!timeouts.has(id)) return;\n"
    "      timeouts.delete(id);\n"
    "      count += 1;\n"
    "      item.fn();\n"
    "    });\n"
    "    return count;\n"
    "  },")
assert "runTimers" in V2_HARNESS, "可控 setTimeout 补丁失败"
V2_HARNESS = V2_HARNESS.replace(
    "const sandbox = {\n  document,",
    "const timeouts = new Map();\nconst sandbox = {\n  document,")
assert "const timeouts = new Map();" in V2_HARNESS, "可控定时器容器注入失败"
# 6) 顺序响应支持逐条状态码：批量导入需要「成功 + 409」连续两次 POST 的差异化结果
V2_HARNESS = V2_HARNESS.replace(
    "      const response = route.responses[Math.min(index, route.responses.length - 1)] || {};\n"
    "      return jsonResponse(response);",
    "      const entry = route.responses[Math.min(index, route.responses.length - 1)] || {};\n"
    "      const payload = entry.response !== undefined ? entry.response : entry;\n"
    "      if (entry.pending) return v2PendingResponse(opts);\n"
    "      if (entry.status && entry.status >= 400) {\n"
    "        const detail = entry.detail !== undefined ? entry.detail : '';\n"
    "        return errorResponse(entry.status, detail);\n"
    "      }\n"
    "      return jsonResponse(payload);")
assert "entry.pending" in V2_HARNESS, "顺序响应状态码补丁失败"

FIXTURE_DATA = {
    "video": {"id": "v1", "status": "done", "tags": [], "ocr_status": "ok",
              "vision_status": "skipped"},
    "segments": [{"idx": 0, "start": 0, "end": 2, "text": "第一段", "speaker": None}],
    "speakers": [],
    "ocr": [{"start": 1, "text": "画面文字一", "frame": "f_00001.jpg"}],
    "visual": [],
    "llm_entities": [],
}

FIXTURE_ITEMS = [
    {"id": "aaaa11112222", "title": "示例任务", "platform": "bilibili", "status": "done",
     "progress": 100, "cover_path": "", "duration": 60,
     "source": "https://www.bilibili.com/video/BV1xx411c7mD"},
]

BASE_SETTINGS = {
    "provider": "deepseek", "model": "deepseek-chat", "api_base": "",
    "web_search": False, "asr_enabled": True, "ocr_enabled": True,
    "diarization_enabled": False, "vision_enabled": False, "task_preset": "asr_ocr",
    "vision_api_base": "", "vision_model": "", "api_key": "", "asr_backend": "local",
    "asr_doubao_key": "", "vision_api_key": "", "search_provider": "",
    "search_api_key": "", "auto_summarize_enabled": True,
    "speaker_auto_name_enabled": False, "token_budget_per_task": 0,
    "ocr_dedup_phash": False, "ocr_scene_detect": False,
    "subs_font_size": 15, "subs_font_size_fullscreen": 25,
    "subs_bg_opacity": 62,
    "last_local_dir": "", "privacy_accepted": True,
}


@unittest.skipUnless(NODE, "需要本机 Node.js 才能执行前端行为测试")
class FrontendV2Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.harness = os.path.join(cls.tmp.name, "harness_v2.js")
        with open(cls.harness, "w", encoding="utf-8") as file:
            file.write(V2_HARNESS)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_scenario(self, name, config=None):
        cmd = [NODE, self.harness, APP_JS, name]
        if config is not None:
            cmd.append(json.dumps(config, ensure_ascii=False))
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=120, cwd=ROOT)
        lines = [line for line in (proc.stdout or "").splitlines() if line.strip()]
        if not lines:
            self.fail("harness 无输出：rc=%s stderr=%s" % (proc.returncode, proc.stderr))
        try:
            payload = json.loads(lines[-1])
        except ValueError:
            self.fail("harness 输出不是 JSON：%r stderr=%s" % (lines[-1], proc.stderr))
        if not payload.get("ok"):
            self.fail("场景 %s 执行失败：%s" % (name, payload.get("error")))
        return payload["result"]

    def config(self, **overrides):
        cfg = {
            "data": FIXTURE_DATA,
            "items": FIXTURE_ITEMS,
            "settings": dict(BASE_SETTINGS),
            "summary": {"status": "none"},
        }
        cfg.update(overrides)
        return cfg

    # ---------------- 主题 ----------------
    def test_legacy_miku_accent_migrates_to_mint(self):
        r = self.run_scenario("v2_theme_migration", self.config(
            storage={"accent": "miku"}))
        self.assertEqual(r["accent"], "mint")
        self.assertEqual(r["stored"], "mint", "旧 miku 值没有静默迁移")
        self.assertFalse(r["pressedMiku"], "页面不应再存在 miku 色块")
        self.assertEqual(r["labels"][0], ["mint", "品牌蓝"])
        self.assertEqual(r["pressedMint"], "true")
        self.assertEqual(len(r["labels"]), 7)

    # ---------------- 导出 ----------------
    def test_top_export_is_disabled_until_task_and_uses_selected_format(self):
        r = self.run_scenario("v2_export_controls", self.config())
        self.assertTrue(r["initial"]["buttonDisabled"], "未选任务时导出按钮应禁用")
        self.assertEqual(r["initial"]["expanded"], "false")
        self.assertTrue(r["initial"]["menuHidden"], "未选任务时导出菜单应收起")
        self.assertEqual(r["initial"]["items"], 5, "导出菜单应提供视频导出与四种格式")
        self.assertFalse(r["initial"]["legacyFormat"], "顶部不应再保留导出格式下拉框")
        self.assertFalse(r["initial"]["templateBar"], "模板/补充要求栏应删除")
        self.assertFalse(r["selected"]["buttonDisabled"])
        self.assertTrue(r["closed"]["hidden"], "选择格式后菜单应关闭")
        self.assertEqual(r["closed"]["expanded"], "false")
        self.assertEqual(r["format"], "vtt")
        self.assertEqual(r["href"], "/api/videos/aaaa11112222/export?fmt=vtt")

    # ---------------- 空白导入 / 防重复 ----------------
    def test_blank_import_shows_modal_without_layout_error(self):
        r = self.run_scenario("v2_blank_import", self.config())
        self.assertEqual(r["blocked"]["posts"], 0, "空白导入绝不能发请求")
        self.assertTrue(r["blocked"]["open"], "空白导入应打开模态提示")
        self.assertEqual(r["blocked"]["message"], "请输入本地视频文件路径或网络视频地址。")
        self.assertEqual(r["blocked"]["inlineError"], "", "模态提示不得撑开顶部内联错误区")
        self.assertEqual(r["blocked"]["invalid"], "true")
        self.assertEqual(r["blocked"]["describedBy"], "importDialogMessage")
        self.assertTrue(r["blocked"]["focused"], "模态打开后焦点应进入对话框")
        self.assertFalse(r["blocked"]["goDisabled"], "空白导入不应禁用导入按钮")
        self.assertEqual(r["blocked"]["value"], "   ", "空白校验不得清空原始输入")
        self.assertEqual(r["cleared"], {
            "open": False, "error": "", "invalid": None, "describedBy": None
        }, "关闭弹窗并重新输入后应清除错误状态")

    def test_import_sends_only_one_create_while_submitting(self):
        r = self.run_scenario("v2_import_dedup", self.config())
        self.assertEqual(r["posts"], 1, "有效提交期间连点不得重复创建任务")
        self.assertEqual(r["input"], "", "创建成功后才清空输入")
        self.assertFalse(r["goDisabled"])

    # ---------------- 设置 tabs / dirty ----------------
    def test_settings_tabs_switch_visible_section_with_roving_focus(self):
        cfg = self.config(v2Routes=[
            {"method": "POST", "url": "/api/settings/test", "response": {"ok": True, "model": "m"}},
            {"method": "POST", "url": "/api/settings/models", "response": {"models": ["deepseek-chat"]}},
            {"method": "PUT", "url": "/api/settings", "response": {"asr_enabled": True}},
        ])
        r = self.run_scenario("v2_settings_tabs_dirty", cfg)
        initial = r["initial"]
        self.assertTrue(initial["open"])
        self.assertGreaterEqual(initial["tabCount"], 2, "设置页应提供分类 tabs")
        self.assertTrue(initial["focusIsTab"], "打开设置后焦点应落在分类 tab 上")
        self.assertEqual(initial["selected"], 1, "同一时间只能选中一个设置 tab")
        self.assertEqual(initial["roving"], 1, "设置 tabs 必须使用 roving tabindex")
        self.assertEqual(initial["visibleSections"], 1, "只应显示当前 tab 对应的分区")
        self.assertEqual(initial["saveText"], "保存设置")
        self.assertFalse(initial["saveDisabled"])
        switched = r["switched"]
        self.assertEqual(switched["selected"], "true")
        self.assertEqual(switched["tabIndex"], 0)
        self.assertFalse(switched["sectionHidden"])
        self.assertTrue(switched["othersHidden"], "切换 tab 必须同步隐藏其他分区")
        self.assertTrue(switched["focus"], "切换 tab 后焦点应停留在该 tab")
        self.assertEqual(r["afterArrow"]["focusedIndex"], r["afterArrow"]["selectedIndex"],
                         "方向键移动必须同步焦点与选中态")
        self.assertEqual(r["dirtyText"], "保存设置（有未保存修改）")
        self.assertEqual(r["afterTests"]["saveText"], "保存设置（有未保存修改）",
                         "测试连接与模型列表不得清除未保存标记")
        self.assertEqual(r["saved"]["saveText"], "保存设置", "保存成功应恢复默认按钮文案")
        self.assertEqual(r["saved"]["puts"], 1)
        self.assertEqual(r["saved"]["putBody"]["values"]["token_budget_per_task"], 12000)
        self.assertFalse(r["closed"]["open"])
        self.assertEqual(r["closed"]["puts"], 1, "关闭设置不得写入后端")

    def test_download_quality_setting_defaults_to_720p_and_saves_selected_value(self):
        r = self.run_scenario("v2_download_quality_setting", self.config())
        before = r["before"]
        self.assertEqual(before["value"], "720p", "未保存时默认 720P")
        self.assertEqual(before["options"], [
            ["480p", "480P"], ["720p", "720P"], ["1080p", "1080P"],
            ["1080p60", "1080P60"], ["4k", "4K"],
        ])
        self.assertIn("当前视频不支持所选画质时自动逐级回退到可用画质",
                      before["hint"])
        self.assertEqual(r["dirty"], "保存设置（有未保存修改）")
        self.assertEqual(r["savedValue"], "1080p",
                         "保存载荷必须携带 download_quality")

    def test_download_quality_setting_loads_saved_value(self):
        cfg = self.config(settings=dict(BASE_SETTINGS, download_quality="4k"))
        r = self.run_scenario("v2_download_quality_setting", cfg)
        self.assertEqual(r["before"]["value"], "4k",
                         "已保存的画质必须在设置页回显")

    # ---------------- Q&A ----------------
    def test_qa_stream_load_render_status_and_clear(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/videos/v1/qa", "response": {"messages": [
                {"role": "user", "content": "第一个问题"},
                {"role": "assistant", "content": "答案见 [00:05] 和 [01:02:03]",
                 "citations": [{"label": "00:05", "t": 5}]},
            ]}},
            {"method": "POST", "url": "/api/videos/v1/qa/stream", "stream": [
                {"type": "status", "phase": "context"},
                {"type": "status", "phase": "connecting", "model": "m"},
                {"type": "status", "phase": "receiving", "chars": 5},
                {"type": "delta", "text": "新的回答 "},
                {"type": "delta", "text": "[00:08]"},
                {"type": "done", "answer": "新的回答 [00:08]",
                 "citations": [{"label": "00:08", "t": 8}],
                 "model": "m", "provider": "p", "usage": {}, "elapsed_ms": 1500},
            ]},
            {"method": "DELETE", "url": "/api/videos/v1/qa", "response": {"ok": True, "deleted": 2}},
        ])
        r = self.run_scenario("v2_qa_flow", cfg)
        self.assertTrue(r["switched"]["sumHidden"], "切到追问应隐藏总结正文")
        self.assertFalse(r["switched"]["qaHidden"])
        self.assertFalse(r["switched"]["formHidden"])
        self.assertEqual(r["switched"]["tabSelected"], "true")
        self.assertEqual(r["loaded"]["messages"], 2)
        self.assertEqual(r["loaded"]["cites"], ["5", "3723"],
                         "回答中的 [MM:SS]/[HH:MM:SS] 都应渲染为时间戳按钮")
        self.assertEqual(r["jumped"], 5, "点击引用未跳播")
        self.assertEqual(r["sent"]["body"], {"question": "第二个问题"})
        self.assertEqual(r["sent"]["messages"], 4)
        self.assertIn("新的回答", r["sent"]["text"])
        self.assertIn("8", r["sent"]["cites"])
        self.assertEqual(r["sent"]["state"], "done")
        self.assertIn("回答完成", r["sent"]["status"])
        self.assertIn("1.5秒", r["sent"]["elapsed"])
        self.assertEqual(r["sent"]["input"], "", "成功后才清空输入框")
        self.assertTrue(r["sent"]["cancelHidden"])
        self.assertTrue(r["sent"]["retryHidden"])
        self.assertFalse(r["sent"]["clearHidden"])
        statuses = r["sent"]["statuses"]
        self.assertTrue(any("准备上下文" in row for row in statuses))
        self.assertTrue(any("正在连接" in row for row in statuses))
        self.assertTrue(any("正在接收回答" in row for row in statuses))
        self.assertTrue(any(row.startswith("done:") for row in statuses))
        self.assertEqual(r["cleared"]["messages"], 0)
        self.assertIn("尚无追问记录", r["cleared"]["text"])
        self.assertTrue(r["cleared"]["deleted"], "清空记录应调用 DELETE")

    def test_qa_failure_keeps_draft_without_fake_ai_message_and_can_retry(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/videos/v1/qa", "response": {"messages": []}},
            {"method": "POST", "url": "/api/videos/v1/qa/stream", "format": "ndjson", "stream": [
                {"type": "status", "stage": "准备上下文"},
                {"type": "error", "message": "模型超时"},
            ]},
        ])
        r = self.run_scenario("v2_qa_failure_retry", cfg)
        self.assertEqual(r["failed"]["state"], "failed")
        self.assertIn("模型超时", r["failed"]["text"])
        self.assertEqual(r["failed"]["messages"], 0, "失败不得追加 AI 消息")
        self.assertEqual(r["failed"]["input"], "失败也要保留的问题", "失败必须保留草稿")
        self.assertFalse(r["failed"]["retryHidden"])
        self.assertTrue(r["failed"]["cancelHidden"])
        self.assertEqual(r["retried"]["posts"], 2, "重试应重新发起一次流式请求")
        self.assertEqual(r["retried"]["input"], "失败也要保留的问题")

    def test_qa_cancel_aborts_stream_and_preserves_draft(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/videos/v1/qa", "response": {"messages": []}},
            {"method": "POST", "url": "/api/videos/v1/qa/stream", "pending": True},
        ])
        r = self.run_scenario("v2_qa_cancel", cfg)
        self.assertEqual(r["state"], "cancelled")
        self.assertIn("已取消", r["text"])
        self.assertEqual(r["messages"], 0, "取消后不得留下 AI 消息")
        self.assertEqual(r["input"], "取消中的问题", "取消后应保留草稿")
        self.assertTrue(r["cancelHidden"])

    # ---------------- 全局搜索 ----------------
    def test_ctrl_k_global_search_across_videos(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/search", "response": {"items": [
                {"video_id": "v1", "video_title": "当前视频", "platform": "bilibili",
                 "start": 42, "text": "关键词 出现在这里", "src": "asr"},
                {"video_id": "v2", "video_title": "另一个视频", "platform": "youtube",
                 "start": 7, "text": "关键词 另一处", "src": "ocr"},
            ]}},
        ])
        r = self.run_scenario("v2_global_search", cfg)
        self.assertTrue(r["opened"]["open"], "Ctrl+K 未打开全局搜索")
        self.assertTrue(r["opened"]["prevented"])
        self.assertGreaterEqual(len(r["searchRequests"]), 2)
        self.assertIn("src=all", r["searchRequests"][0])
        self.assertTrue(r["noVid"], "全局搜索不得携带 vid 限定当前任务")
        self.assertEqual(r["count"], 2)
        self.assertTrue(any("当前视频" in text for text in r["rendered"]))
        self.assertTrue(any("B站" in text for text in r["rendered"]))
        self.assertIn("00:42", r["meta"])
        self.assertTrue(r["currentJump"]["closed"], "点击结果应关闭弹窗")
        self.assertEqual(r["currentJump"]["time"], 42, "当前任务结果未跳转到时间点")
        self.assertEqual(r["crossJump"]["current"], "v2", "跨任务结果未切换任务")
        self.assertEqual(r["crossJump"]["pendingVid"], "v2")
        self.assertEqual(r["crossJump"]["pendingT"], 7)
        self.assertIn("src=ocr", r["scopeRequest"])

    # ---------------- 快捷键 ----------------
    def test_player_shortcuts_and_playback_rate(self):
        r = self.run_scenario("v2_shortcuts", self.config())
        self.assertTrue(r["playing"], "空格未切换播放")
        self.assertAlmostEqual(r["forward"], 15, places=1, msg="→ 应快进 5 秒")
        self.assertAlmostEqual(r["prevSegment"], 0, places=1, msg="J 应跳到上一条字幕")
        self.assertAlmostEqual(r["nextSegment"], 30, places=1, msg="K 应跳到下一条字幕")
        self.assertEqual(r["rate1"], 1.25)
        self.assertEqual(r["rate2"], 1.5)
        self.assertEqual(r["rate3"], 1.25)
        self.assertFalse(r["rateChip"]["hidden"])
        self.assertIn("1.25", r["rateChip"]["text"])
        self.assertTrue(r["typingIgnored"], "输入框聚焦时快捷键不应生效")
        self.assertTrue(r["dialogIgnored"], "弹窗打开时快捷键不应生效")

    # ---------------- 实体九类筛选 ----------------
    def test_entity_filters_cover_all_nine_types_and_keep_all_tool_first(self):
        r = self.run_scenario("v2_entity_filters", self.config(v2Routes=[
            {"method": "POST", "url": "/api/terms/add",
             "response": {"ok": True, "added": ["人物甲"], "added_count": 1}},
        ]))
        values = [item["value"] for item in r["filters"]]
        self.assertEqual(values[:2], ["all", "tool"], "全部/工具必须保留在最前")
        self.assertEqual(values[2:], ["person", "company", "ai", "term",
                                      "game", "music", "media", "resource"])
        self.assertIn("全部 9", r["filters"][0]["text"])
        self.assertIn("工具 1", r["filters"][1]["text"])
        self.assertEqual(len(r["personView"]["chips"]), 1)
        self.assertIn("人物甲", r["personView"]["chips"][0])
        self.assertEqual(r["personView"]["pressed"], "true")
        self.assertTrue(r["termsButton"])
        self.assertEqual(r["termsBody"], {"vid": "v1"})

    # ---------------- 总结流 ----------------
    def test_summary_stream_shows_real_stages_and_fades_in_without_fake_progress(self):
        summary = {
            "status": "done", "model": "mock-model", "provider": "mock",
            "overview": "这次总结的概要", "highlights": [], "chapters": [],
            "entities": [], "tools": [], "takeaways": [], "sources": [],
            "scoring": {"total_ms": 800, "min_entity": 50, "min_highlight": 45,
                        "usage": {"prompt_tokens": 10, "completion_tokens": 5,
                                  "total_tokens": 15}},
        }
        cfg = self.config(
            summary={"status": "none"},
            v2Routes=[
                {"method": "POST", "url": "/api/videos/v1/summarize/stream", "stream": [
                    {"type": "status", "phase": "prepare"},
                    {"type": "status", "phase": "map_start"},
                    {"type": "status", "phase": "map_done"},
                    {"type": "status", "phase": "reduce"},
                    {"type": "status", "phase": "receiving", "chars": 42},
                    {"type": "status", "phase": "done"},
                    {"type": "done", "summary": summary},
                ]},
            ])
        r = self.run_scenario("v2_summary_stream", cfg)
        self.assertIn("/summarize/stream?force=1", r["post"])
        self.assertNotIn("template=", r["post"])
        self.assertNotIn("custom_prompt=", r["post"])
        self.assertEqual(r["stages"], ["准备总结…", "开始分段分析…", "分段分析完成",
                                       "汇总生成总结…", "正在接收总结…（42 字）",
                                       "总结完成"],
                         "只展示服务端真实阶段")
        self.assertIn("这次总结的概要", r["sumText"])
        self.assertTrue(r["hasUsage"], "总结底部应显示服务端返回的 Token 消耗")
        self.assertIn("合计 15", r["sumText"])
        self.assertTrue(r["fade"], "完成后总结正文应淡入")
        self.assertFalse(r["templateBar"], "模板/补充要求栏应删除")
        self.assertEqual(r["templateOptions"], 0)
        self.assertIn("生成总结", r["buttonText"])

    # ---------------- 环境体检 / 存储 / 说话人模型 ----------------
    def test_environment_storage_and_diarization_download(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/system/environment", "response": {
                "ffmpeg": {"ok": True, "version": "6.1", "is_gpl": True,
                           "license_hint": "GPL 构建"},
                "ffprobe": {"ok": True}, "curl": {"ok": False},
                "yt_dlp": {"ok": True}, "edge": {"ok": True},
                "gpu": {"cuda_available": False, "recommended_compute": "int8",
                        "fallback_reason": "未检测到 CUDA 设备"},
                "whisper_models": [{"name": "base", "complete": True}],
                "diarization_models": [{"name": "segmentation", "exists": False,
                                        "license": "MIT"}],
                "diarization_ready": False,
                "paths": {"models": "D:/models"},
            }},
            {"method": "GET", "url": "/api/system/storage", "response": {
                "videos_bytes": 1610612736, "audio_bytes": 1024, "frames_bytes": 2048,
                "cover_bytes": 0, "db_bytes": 4096, "models_bytes": 8192,
                "total_bytes": 1610624000, "completed_tasks": 2,
                "reclaimable_bytes": 1048576,
            }},
            {"method": "POST", "url": "/api/system/storage/cleanup", "response": {
                "ok": True, "cleaned_tasks": 2, "freed_bytes": 1048576, "errors": []}},
            {"method": "GET", "url": "/api/models/diarization", "response": {
                "models": [{"filename": "segmentation.onnx", "license": "MIT",
                            "installed": False}], "ready": False}},
            {"method": "POST", "url": "/api/models/diarization/download",
             "response": {"ok": True, "started": True}},
            {"method": "GET", "url": "/api/models/diarization/progress", "response": {
                "status": "running", "percent": 42.5,
                "downloaded_bytes": 713031680, "total_bytes": 1610612736}},
        ])
        r = self.run_scenario("v2_env_storage", cfg)
        self.assertIn("GPU / CUDA", r["envText"])
        self.assertIn("CPU/int8", r["envText"])
        self.assertIn("音视频处理组件", r["envText"],
                      "ffmpeg 行应显示统一组件说明")
        self.assertNotIn("GPL", r["envText"],
                         "环境行不得再展示 GPL 许可建议")
        self.assertNotIn("LGPL", r["envText"],
                         "环境行不得再展示 LGPL 许可建议")
        self.assertIn("env-warn", r["envRows"]["GPU / CUDA"],
                      "GPU 不可用应显示黄色警告")
        self.assertIn("env-warn", r["envRows"]["curl"],
                      "未安装的 curl 应显示黄色警告")
        self.assertIn("env-ok", r["envRows"]["ffmpeg"],
                      "已安装 ffmpeg 应显示绿色正常状态")
        self.assertIn("yt-dlp", r["envText"])
        self.assertIn("base", r["envText"])
        self.assertIn("原视频", r["storageText"])
        self.assertIn("1.5 GB", r["storageText"])
        self.assertIn("可清理", r["storageText"])
        self.assertTrue(r["diaVisible"])
        self.assertIn("MIT", r["diaHint"])
        self.assertEqual(r["cleanupBody"],
                         {"remove_video": True, "remove_frames": True, "remove_audio": True})
        self.assertIn("释放 1.0 MB", r["cleanupToast"])
        self.assertEqual(r["downloadBody"], {"consent_accepted": True})
        self.assertIn("42.5%", r["progressText"])
        self.assertEqual(r["progressValue"], "42.5")

    def test_asr_device_defaults_to_auto_and_saves_selected_value(self):
        r = self.run_scenario("v2_asr_device_setting", self.config())
        self.assertEqual(r["before"]["value"], "auto", "默认自动选择设备")
        self.assertEqual([value for value, _ in r["before"]["options"]],
                         ["auto", "cpu", "cuda"])
        self.assertIn("未保存", r["dirty"])
        self.assertEqual(r["putBody"]["values"]["asr_device"], "cuda",
                         "保存载荷必须携带 asr_device")

    def test_asr_device_loads_saved_value(self):
        cfg = self.config(settings=dict(BASE_SETTINGS, asr_device="cpu"))
        r = self.run_scenario("v2_asr_device_setting", cfg)
        self.assertEqual(r["before"]["value"], "cpu",
                         "已保存的转写设备必须在设置页回显")

    def test_env_gpu_row_colors_and_device_copy(self):
        cases = (
            ({"cuda_available": True, "device_name": "RTX 4090",
              "device_count": 1, "requested_device": "auto",
              "effective_device": "cuda", "effective_compute": "float16",
              "status": "ok", "usable": True, "fallback_reason": ""},
             "env-ok", "使用 GPU"),
            ({"cuda_available": False, "requested_device": "auto",
              "effective_device": "cpu", "effective_compute": "int8",
              "status": "warn", "usable": True,
              "fallback_reason": "CUDA 运行库缺失：cuBLAS"},
             "env-warn", "使用 CPU"),
            ({"cuda_available": False, "requested_device": "cuda",
              "effective_device": "cuda", "effective_compute": "",
              "status": "error", "usable": False,
              "fallback_reason": "未检测到可用的 NVIDIA CUDA 设备"},
             "env-err", "强制"),
        )
        for gpu, css_class, text in cases:
            with self.subTest(gpu=gpu):
                cfg = self.config(v2Routes=[
                    {"method": "GET", "url": "/api/system/environment",
                     "response": {
                         "ffmpeg": {"ok": True}, "ffprobe": {"ok": True},
                         "curl": {"ok": True}, "yt_dlp": {"ok": True},
                         "edge": {"ok": True}, "gpu": gpu,
                         "whisper_models": [], "diarization_models": [],
                         "diarization_ready": False, "paths": {},
                     }},
                    {"method": "GET", "url": "/api/system/storage",
                     "response": {"total_bytes": 0, "completed_tasks": 0,
                                  "reclaimable_bytes": 0}},
                    {"method": "GET", "url": "/api/models/diarization",
                     "response": {"models": [], "ready": False}},
                ])
                r = self.run_scenario("v2_env_gpu_device", cfg)
                self.assertIn(css_class, r["rowClass"])
                self.assertIn(text, r["rowText"])
                self.assertIn("GPU / CUDA", r["text"])

    def test_environment_shows_sha256_verification_failure(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/system/environment", "response": {
                "ffmpeg": {"ok": True, "version": "6.1", "is_gpl": False,
                           "license_hint": "按 LGPL 构建处理"},
                "ffprobe": {"ok": True}, "curl": {"ok": True},
                "yt_dlp": {"ok": True}, "edge": {"ok": True},
                "gpu": {"cuda_available": False, "recommended_compute": "int8"},
                "whisper_models": [],
                "diarization_models": [
                    {"name": "pyannote segmentation-3.0",
                     "filename": "segmentation.onnx", "exists": True,
                     "sha256_ok": False, "license": "MIT"},
                    {"name": "3D-Speaker CAM++", "filename": "embedding.onnx",
                     "exists": True, "sha256_ok": True, "license": "Apache-2.0"}],
                "diarization_ready": False,
                "paths": {},
            }},
        ])
        r = self.run_scenario("v2_env_verify_failure", cfg)
        self.assertIn("说话人模型", r["rowText"])
        self.assertIn("校验失败", r["rowText"], "哈希不匹配必须在前端可见")
        self.assertIn("校验通过", r["rowText"])
        self.assertIn("env-err", r["rowClass"],
                      "存在但校验失败的模型应标红，而不是普通警告")
        self.assertNotIn("LGPL", r["text"],
                         "环境行不得再展示 LGPL 许可建议")

    def test_environment_missing_components_are_yellow_and_corruption_red(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/system/environment", "response": {
                "ffmpeg": {"ok": False, "is_gpl": True,
                           "license_hint": "GPL 构建（分发需履行 GPL 义务）"},
                "ffprobe": {"ok": False}, "curl": {"ok": False},
                "yt_dlp": {"ok": False}, "edge": {"ok": False},
                "gpu": {"cuda_available": False, "recommended_compute": "int8"},
                "whisper_models": [{"name": "base", "complete": False}],
                "diarization_models": [
                    {"name": "segmentation", "exists": True,
                     "sha256_ok": False}],
                "diarization_ready": False,
                "paths": {},
            }},
        ])
        r = self.run_scenario("v2_env_row_states", cfg)
        for key in ("ffmpeg", "ffprobe", "curl", "yt-dlp", "Edge",
                    "GPU / CUDA", "本地 Whisper"):
            self.assertIn("env-warn", r["rows"][key],
                          "%s 未安装/不可用时应为黄色警告" % key)
        self.assertIn("env-err", r["rows"]["说话人模型"],
                      "模型校验失败属于错误，应为红色")
        self.assertNotIn("GPL", r["text"])
        self.assertNotIn("LGPL", r["text"])
        self.assertNotIn("license_hint", r["text"])

    # ---------------- 热词表 ----------------
    def test_terms_editor_and_entity_batch_add(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/terms",
             "response": {"terms": ["甲词", "乙词"], "count": 2}},
            {"method": "PUT", "url": "/api/terms",
             "response": {"ok": True, "terms": ["甲词", "乙词", "丙词"], "count": 3}},
            {"method": "POST", "url": "/api/terms/add",
             "response": {"ok": True, "added": ["工具甲"], "added_count": 1}},
        ])
        r = self.run_scenario("v2_terms_editor", cfg)
        self.assertEqual(r["initial"], "甲词\n乙词")
        self.assertEqual(r["putBody"], {"terms": ["甲词", "乙词", "丙词"]})
        self.assertIn("3", r["count"])
        self.assertIn("热词表已保存", r["saveToast"])
        self.assertEqual(r["addBody"], {"vid": "v1"})

    # ---------------- 模型下载 SSE ----------------
    def test_model_download_event_renders_percent_and_speed(self):
        items = [{
            "id": "v1", "title": "模型下载任务", "platform": "local",
            "status": "processing", "progress": 10, "cover_path": "",
            "duration": 60, "source": "D:\\videos\\v1.mp4",
        }]
        r = self.run_scenario("v2_model_download", self.config(items=items))
        self.assertFalse(r["hidden"])
        self.assertIn("本地模型下载中 42.5%", r["text"])
        self.assertIn("680", r["text"])
        self.assertIn("/s", r["text"])
        self.assertEqual(r["title"], r["text"],
                         "模型下载状态也必须提供完整 title")

    # ---------------- 首次确认 / 赞助 / 设置向导 ----------------
    def test_setup_confirmation_blocks_until_both_acknowledged(self):
        cfg = self.config(
            settings=dict(BASE_SETTINGS, privacy_accepted=False),
            v2Routes=[
                {"method": "GET", "url": "/api/system/setup-wizard",
                 "response": {"completed": False, "privacy_accepted": False,
                              "copyright_accepted": False}},
                {"method": "POST", "url": "/api/system/setup-wizard",
                 "response": {"completed": True, "privacy_accepted": True,
                              "copyright_accepted": True}},
            ])
        r = self.run_scenario("v2_setup_confirm_gate", cfg)
        initial = r["initial"]
        self.assertTrue(initial["open"], "未确认时加载页面必须显示阻塞式确认框")
        self.assertEqual(initial["cancelButtons"], 0, "确认框不得提供跳过/关闭入口")
        self.assertFalse(initial["privacy"])
        self.assertFalse(initial["copyright"])
        self.assertTrue(initial["disabled"], "两项都未勾选时确认按钮必须禁用")
        self.assertIn("尚未完成隐私与版权确认", initial["status"])
        self.assertTrue(r["afterPrivacy"]["disabled"], "只勾选一项仍不得提交")
        self.assertFalse(r["afterBoth"]["disabled"], "两项都勾选后确认按钮应可用")
        self.assertEqual(r["posts"], 1, "确认操作应只提交一次")
        self.assertEqual(r["body"], {"privacy_accepted": True,
                                     "copyright_accepted": True})
        self.assertFalse(r["openAfter"], "确认成功后应解除阻塞")
        self.assertIn("已确认隐私与版权声明", r["toast"])
        self.assertIn("已完成隐私与版权确认", r["statusAfter"])

    def test_setup_confirmation_not_shown_when_completed(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/system/setup-wizard",
             "response": {"completed": True, "privacy_accepted": True,
                          "copyright_accepted": True}},
        ])
        r = self.run_scenario("v2_setup_confirm_skipped", cfg)
        self.assertFalse(r["open"], "已完成确认的用户不应再看到阻塞框")
        self.assertIn("已完成隐私与版权确认", r["status"])

    def test_setup_confirmation_failure_keeps_blocking(self):
        cfg = self.config(
            settings=dict(BASE_SETTINGS, privacy_accepted=False),
            v2Routes=[
                {"method": "GET", "url": "/api/system/setup-wizard",
                 "response": {"completed": False, "privacy_accepted": False,
                              "copyright_accepted": False}},
                {"method": "POST", "url": "/api/system/setup-wizard",
                 "status": 400, "detail": "需要同时接受隐私政策与版权合规声明"},
            ])
        r = self.run_scenario("v2_setup_confirm_error", cfg)
        self.assertTrue(r["open"], "确认失败必须保持阻塞")
        self.assertIn("需要同时接受隐私政策与版权合规声明", r["error"])
        self.assertFalse(r["disabled"], "失败后应允许重试")
        self.assertEqual(r["text"], "确认并继续")

    def test_sponsor_flow_default_top_tier_contact_and_reset(self):
        cfg = self.config(v2Routes=[
            {"method": "POST", "url": "/api/settings/extension-token",
             "response": {"token": "pair-code-123"}},
            {"method": "POST", "url": "/api/settings/test-search", "response": {
                "ok": True, "provider": "deepseek"}},
            {"method": "PUT", "url": "/api/settings", "response": {"asr_enabled": True}},
        ])
        r = self.run_scenario("v2_sponsor_flow", cfg)
        initial = r["initial"]
        self.assertTrue(initial["defaultOn"], "¥19.9 日常维护应为默认档")
        self.assertEqual(initial["defaultChecked"], "true")
        self.assertIn("推荐", initial["recommended"])
        self.assertIn("¥19.9", initial["amount"])
        self.assertFalse(initial["qrHidden"], "默认档应直接展示收款码")
        self.assertFalse(initial["confirmHidden"])
        self.assertEqual(initial["confirmText"], "我已完成赞助")
        self.assertTrue(initial["resetHidden"], "未记录赞助时不显示撤回按钮")
        self.assertEqual(initial["resetText"], "撤回本机赞助记录")
        self.assertTrue(initial["contactHidden"])

        default = r["afterDefault"]
        self.assertEqual(default["storedTier"], "19.9")
        self.assertEqual(default["acknowledged"], "1")
        self.assertFalse(default["contactHidden"], "完成后应在按钮下方显示本机记录说明")
        self.assertIn("已记录你的支持。该记录仅保存在本机，不上传服务器。",
                      default["contactText"])
        self.assertTrue(default["linksHidden"], "低于 ¥49.9 不应展示作者联系方式")
        self.assertTrue(default["confirmHidden"])
        self.assertFalse(default["resetHidden"])
        self.assertIn("已在本机记录", default["hint"],
                      "赞助确认后应通过状态行反馈记录结果")

        reset = r["afterReset"]
        self.assertIsNone(reset["storedTier"])
        self.assertIsNone(reset["acknowledged"])
        self.assertTrue(reset["contactHidden"], "撤回后应清除联系方式展示")
        self.assertTrue(reset["defaultOn"])
        self.assertIn("¥19.9", reset["amount"])
        self.assertFalse(reset["confirmHidden"])
        self.assertIn("已撤回", reset["hint"],
                      "撤回后应通过状态行反馈")

        top = r["afterTop"]
        self.assertEqual(top["storedTier"], "49.9")
        self.assertFalse(top["contactHidden"])
        self.assertIn("感谢你的深度支持。以下是作者联系方式，可用于问题反馈与交流",
                      top["contactText"])
        self.assertFalse(top["linksHidden"], "¥49.9 档完成后应展示作者联系方式")
        self.assertEqual(top["phoneHref"], "tel:13402897089")
        self.assertIn("13402897089", top["phoneText"])
        self.assertIn("wpa.qq.com/msgrd?v=3&uin=2190344209", top["qqHref"])
        self.assertIn("2190344209", top["qqText"])

    def test_setup_wizard_reopen_requests_desktop_window(self):
        cfg = self.config(v2Routes=[
            {"method": "POST", "url": "/api/system/setup-wizard/reopen",
             "response": {"ok": True}},
        ])
        r = self.run_scenario("v2_setup_wizard_reopen", cfg)
        self.assertTrue(r["exists"], "本机环境页应提供重新打开向导按钮")
        self.assertTrue(r["inSystem"], "重新打开向导应放在本机环境页")
        self.assertTrue(r["posted"], "点击后应请求桌面重新打开向导")
        self.assertIn("已请求打开设置向导，请留意桌面窗口", r["toast"])

    def test_global_app_shutdown_stops_everything_and_paints_terminal(self):
        r = self.run_scenario("v2_app_shutdown_terminal", self.config())
        self.assertIn("/api/app/events", r["url"], "应建立全局 app 事件流")
        self.assertTrue(r["appClosed"], "收到退出事件后必须关闭全局事件流")
        self.assertTrue(r["taskClosed"], "收到退出事件后必须关闭任务 SSE")
        self.assertEqual(r["intervals"], [], "退出后不得保留轮询定时器")
        self.assertFalse(r["streamOn"])
        self.assertEqual(r["title"], "视频信息提取台已退出")
        self.assertIn("视频信息提取台已退出", r["firstPaint"])
        self.assertIn("服务已停止，可手动关闭此标签页。", r["firstPaint"])
        self.assertNotIn("alert(1)", r["firstPaint"], "终态文案不得拼接事件 data")
        self.assertEqual(r["afterPageshow"], r["firstPaint"],
                         "bfcache 恢复后必须保持终态")
        self.assertTrue(r["controlsGone"], "终态页应替换整个文档内容")

    # ---------------- 搜索 API / 设置保存 ----------------
    def test_extension_search_api_and_extended_save(self):
        cfg = self.config(v2Routes=[
            {"method": "POST", "url": "/api/settings/extension-token",
             "response": {"token": "pair-code-123"}},
            {"method": "POST", "url": "/api/settings/test-search", "response": {
                "ok": True, "provider": "deepseek"}},
            {"method": "PUT", "url": "/api/settings", "response": {"asr_enabled": True}},
        ])
        r = self.run_scenario("v2_license_search", cfg)
        self.assertFalse(r["lockedBefore"], "插件配对应保持可用")
        self.assertFalse(r["tokenDisabledBefore"])
        self.assertTrue(all(not disabled for disabled in r["gateControlsDisabled"]),
                        "插件配对控件不应再被置灰")
        self.assertEqual(r["pairRequests"], ["POST /api/settings/extension-token"])
        self.assertFalse(r["pairFieldHidden"], "配对码生成后应显示")
        self.assertEqual(r["pairCode"], "pair-code-123")
        self.assertFalse(r["lockedAfter"], "赞助标记不改变插件配对可用状态")
        self.assertFalse(r["tokenDisabledAfter"])
        self.assertEqual(r["legacyUnlockWrites"], [],
                         "前端不应再写入 premium_unlocked，旧设置值只作历史数据")
        self.assertEqual([row[0] for row in r["providers"]], ["deepseek"],
                         "搜索服务商只保留 DeepSeek")
        self.assertTrue(r["hiddenBefore"], "未勾选联网检索时搜索配置应收起")
        self.assertFalse(r["hiddenAfter"])
        self.assertEqual(r["testBody"]["values"]["search_provider"], "deepseek")
        self.assertEqual(r["testBody"]["values"]["search_api_key"], "sk-search")

    def test_auto_speaker_badge_and_reset_endpoint(self):
        r = self.run_scenario("v2_speaker_ai_reset", self.config())
        self.assertTrue(r["hasBadge"], "自动推断的说话人应带 AI 徽标")
        self.assertEqual(r["badgeText"], "AI")
        self.assertIn("AI 自动推断", r["title"])
        self.assertTrue(r["deleteRequest"], "恢复默认编号应调用 DELETE speakers 接口")
        self.assertIn("说话人一", r["afterText"])
        self.assertFalse(r["afterBadge"])

    # ---------------- 批量导入 / 分 P ----------------
    def test_batch_playlist_import_uses_checked_items(self):
        cfg = self.config(v2Routes=[
            {"method": "POST", "url": "/api/parse/playlist", "response": {
                "is_collection": True, "title": "合集",
                "items": [
                    {"index": 1, "title": "第一 P", "url": "https://www.bilibili.com/video/BV1?p=1"},
                    {"index": 2, "title": "第二 P", "url": "https://www.bilibili.com/video/BV1?p=2"},
                ]}},
            {"method": "POST", "url": "/api/videos/batch", "response": {
                "items": [{"url": "https://www.bilibili.com/video/BV1?p=1",
                           "ok": True, "reused": False, "id": "aaaa11112222"}],
                "created": 1, "reused": 0, "errors": []}},
        ])
        r = self.run_scenario("v2_batch_playlist", cfg)
        self.assertTrue(r["opened"])
        self.assertTrue(r["playlist"]["visible"])
        self.assertEqual(r["playlist"]["count"], 2)
        self.assertIn("第一 P", r["playlist"]["text"])
        self.assertEqual(r["batchBody"],
                         {"urls": ["https://www.bilibili.com/video/BV1?p=1"]},
                         "只应提交勾选的分 P")
        self.assertIn("新建 1", r["toast"])
        self.assertTrue(r["closed"])

    def test_batch_file_drop_uploads_without_desktop_bridge_and_shows_real_paths(self):
        cfg = self.config(v2Routes=[
            {"method": "POST", "url": "/api/uploads", "responses": [
                {"ok": True, "path": "D:\\uploads\\a.mp4"},
                {"ok": True, "path": "D:\\uploads\\b.mp4"},
            ]},
            {"method": "PUT", "url": "/api/settings", "response": {"asr_enabled": True}},
        ])
        r = self.run_scenario("v2_batch_files", cfg)
        self.assertIn("D:\\uploads\\a.mp4", r["urls"])
        self.assertIn("D:\\uploads\\b.mp4", r["urls"])
        self.assertNotIn("a.mp4", r["urls"].splitlines(),
                         "不得把文件名冒充成本机路径")
        self.assertEqual(r["put"]["values"]["last_local_dir"], "D:\\uploads")
        self.assertIn("上次目录", r["lastDir"])
        self.assertEqual(len(r["uploads"]), 2, "每个文件都应单独上传")
        self.assertIn("a.mp4", r["status"])
        self.assertIn("已上传并取得本机路径", r["status"])
        self.assertTrue(all("ok" in row for row in r["rows"]))

    def test_batch_file_drop_uses_desktop_bridge_absolute_path_without_upload(self):
        r = self.run_scenario("v2_batch_bridge_path", self.config())
        self.assertIn("D:\\videos\\desktop.mp4", r["urls"])
        self.assertEqual(r["uploads"], [], "桌面桥接可用时不应再上传")
        self.assertIn("已读取本机路径", r["status"])
        self.assertEqual(r["lastDir"], "上次目录：D:\\videos")

    def test_native_picker_uses_desktop_bridge_paths_without_upload(self):
        r = self.run_scenario("v2_native_file_picker", self.config())
        self.assertIn("D:\\videos\\picked.mp4", r["urls"])
        self.assertEqual(r["uploads"], [], "原生文件对话框不应再上传")
        self.assertIn("已读取本机路径", r["status"])
        self.assertEqual(r["lastDir"], "上次目录：D:\\videos")

    # ---------------- 抽帧预览 ----------------
    def test_visual_rows_attach_nearest_frame_preview(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/videos/v1/frames", "response": {"items": [
                {"name": "f_00001.jpg", "t": 0, "url": "/api/videos/v1/frames/f_00001.jpg"},
                {"name": "f_00002.jpg", "t": 10, "url": "/api/videos/v1/frames/f_00002.jpg"},
            ]}},
        ])
        r = self.run_scenario("v2_frames_preview", cfg)
        self.assertEqual(r["frames"]["count"], 1)
        self.assertEqual(r["frames"]["attr"], "/api/videos/v1/frames/f_00001.jpg")
        self.assertEqual(r["thumbSrc"], "/api/videos/v1/frames/f_00001.jpg",
                         "画面行左侧应固定显示对应抽帧缩略图")
        self.assertTrue(r["hoverHidden"], "悬停画面行不得弹出遮挡文字的浮窗")
        self.assertTrue(r["lightbox"]["open"], "点击左侧缩略图应打开大图灯箱")
        self.assertEqual(r["lightbox"]["src"], "/api/videos/v1/frames/f_00001.jpg")
        self.assertTrue(r["afterClose"])

    def test_frame_preview_cycles_only_frames_inside_current_row_interval(self):
        data = dict(FIXTURE_DATA)
        data["ocr"] = [{"start": 5, "end": 20, "text": "多帧区间",
                        "frame": "f_00002.jpg"}]
        cfg = self.config(data=data, v2Routes=[
            {"method": "GET", "url": "/api/videos/v1/frames", "response": {"items": [
                {"name": f"f_{index:05d}.jpg", "t": timestamp,
                 "url": f"/api/videos/v1/frames/f_{index:05d}.jpg"}
                for index, timestamp in enumerate(range(0, 30, 5), 1)
            ]}},
        ])
        r = self.run_scenario("v2_frames_cycle", cfg)
        self.assertEqual(r["initial"], "/api/videos/v1/frames/f_00002.jpg")
        self.assertEqual(r["second"], "/api/videos/v1/frames/f_00003.jpg")
        self.assertEqual(r["third"], "/api/videos/v1/frames/f_00004.jpg")
        self.assertEqual(r["wrapped"], "/api/videos/v1/frames/f_00002.jpg",
                         "轮播不得进入当前行 20 秒结束点及之后的帧")
        self.assertEqual(r["timerMs"], [700])
        self.assertTrue(r["afterLeave"]["hidden"])
        self.assertTrue(r["afterLeave"]["unchanged"], "离开悬停后不得继续换帧")
        self.assertEqual(r["afterLeave"]["timerMs"], [])

    def test_visual_rows_omit_preview_without_frames(self):
        r = self.run_scenario("v2_frames_absent", self.config())
        self.assertEqual(r["rows"], 1)
        self.assertEqual(r["framed"], 0, "没有帧文件时应静默不显示预览")

    # ---------------- 混合素材 / 图片引用 / 追问 404 ----------------
    # 与 app/db.py 时间线一致：assets 带 index/label/url，图片块带 asset_index
    IMAGE_ASSETS = [
        {"index": 1, "id": "image-1", "kind": "image", "label": "图1",
         "name": "a.jpg", "caption": "", "path": "assets/a.jpg",
         "url": "/api/videos/v1/assets/1", "source_ref": "image-1",
         "display_order": 1},
        {"index": 2, "id": "image-2", "kind": "image", "label": "图2",
         "name": "b.png", "caption": "", "path": "assets/b.png",
         "url": "/api/videos/v1/assets/2", "source_ref": "image-2",
         "display_order": 3},
    ]

    def image_block(self, asset, text, order):
        return {"start": 0, "text": text, "source_kind": "image",
                "source_ref": asset["source_ref"], "source_label": asset["label"],
                "asset_index": asset["index"], "image_index": asset["index"],
                "asset_id": asset["id"], "display_order": order}

    def image_config(self, **config_overrides):
        data = {
            "content_kind": "image",
            "manifest": {"kind": "image", "assets": self.IMAGE_ASSETS,
                         "main_video_path": ""},
            "assets": self.IMAGE_ASSETS,
            "video": {"id": "v1", "status": "done", "tags": [],
                      "ocr_status": "ok", "vision_status": "ok"},
            "segments": [], "speakers": [],
            "ocr": [self.image_block(self.IMAGE_ASSETS[1], "第二张图的文字", 3)],
            "visual": [self.image_block(self.IMAGE_ASSETS[0], "第一张图的画面", 1)],
            "llm_entities": [],
        }
        return self.config(data=data, **config_overrides)

    def test_image_assets_preview_labels_and_never_fake_video_time(self):
        r = self.run_scenario("v2_mixed_image_assets", self.image_config())
        self.assertTrue(r["preview"]["visible"], "有图片素材时应显示中栏素材预览")
        self.assertEqual(r["preview"]["title"], "图片素材（2）",
                         "普通图片素材不应再叫静态素材")
        self.assertEqual(r["preview"]["labels"], ["图1", "图2"])
        self.assertEqual(r["preview"]["srcs"],
                         ["/api/videos/v1/assets/1", "/api/videos/v1/assets/2"])
        self.assertEqual(r["initialRows"], [
            {"asset": "1", "time": None, "text": "图1"},
        ], "静态图只显示当前素材的画面结果")
        self.assertEqual(r["thumbRows"], [
            {"asset": "2", "time": None, "text": "图2"},
        ], "切到图2后只显示图2的画面结果")
        self.assertEqual(r["thumbRows1"], [
            {"asset": "1", "time": None, "text": "图1"},
        ], "切回图1后不得残留图2结果")
        self.assertEqual(r["seekButtons"], 0, "图片行不应提供视频跳转")
        self.assertEqual(r["tabCount"], 3, "三个结果 tab 必须保持不变")
        self.assertIn("静态图片任务", r["playerHint"])
        self.assertTrue(r["noDialogDom"], "不再保留独立大图弹窗 DOM")
        self.assertEqual(r["initial"]["counter"], "1/2")
        self.assertEqual(r["thumbSelect"]["counter"], "2/2",
                         "点击缩略图只切换播放器当前图")
        self.assertEqual(r["thumbSelect"]["activeThumb"], ["2"])
        self.assertEqual(r["thumbSelect"]["dialogCount"], 0,
                         "缩略图不得再打开大图弹窗")
        self.assertTrue(r["thumbSelect"]["paused"],
                        "切换图片不得开始播放隐藏主视频")
        self.assertEqual(r["thumbSelect"]["time"], r["initial"]["time"],
                         "切换图片不得 seek")
        self.assertEqual(r["rowSelect2"]["counter"], "2/2",
                         "OCR 图2 行应选择播放器图2")
        self.assertEqual(r["rowSelect1"]["counter"], "1/2",
                         "OCR 图1 行应选择播放器图1")
        self.assertEqual(r["rowSelect1"]["activeThumb"], ["1"])
        self.assertEqual(r["rowSelect1"]["dialogCount"], 0)
        self.assertFalse(r["seeked"], "图片行选择不得 seek")

    def test_mixed_media_scope_switches_between_main_video_and_image(self):
        r = self.run_scenario("v2_mixed_media_rows", self.config())
        self.assertIsNone(r["initialImageRow"],
                          "主视频页不得显示图片素材的文字")
        self.assertEqual(r["videoRow"], {"asset": None, "time": "12", "text": "00:12"},
                         "主视频页继续显示真实视频时间")
        self.assertEqual(r["videoJump"], 12, "视频行必须继续按 MM:SS 跳播")
        self.assertTrue(r["videoSeeked"])
        self.assertEqual(r["imageRow"], {"asset": "1", "time": None, "text": "图1"},
                         "切到图1后只显示图片素材的文字")
        self.assertEqual(r["imageRowsAfterVideo"], 1,
                         "图片页不得混入主视频画面文字")
        self.assertEqual(r["previewLabels"], ["图1"])
        self.assertEqual(r["imageClick"]["counter"], "2/2",
                         "图片行应选择混合内容里的图1页")
        self.assertEqual(r["imageClick"]["activeThumb"], ["1"])
        self.assertEqual(r["imageClick"]["dialogCount"], 0,
                         "图片行不得再打开独立大图弹窗")
        self.assertEqual(r["imageClick"]["time"], r["videoJump"],
                         "图片行选择不得把主视频时间重置")
        self.assertTrue(r["imageClick"]["paused"], "图片行不得触发播放")
        self.assertFalse(r["imageSeeked"], "图片行选择不得 seek")

    def test_qa_image_cite_selects_asset_while_time_cite_still_seeks(self):
        cfg = self.image_config(v2Routes=[
            {"method": "GET", "url": "/api/videos/v1/qa", "response": {"messages": [
                {"role": "user", "content": "图里是什么"},
                {"role": "assistant", "content": "第一张见 [图2]，整体见 [00:07] 与 [01:02:03]"},
            ]}},
        ])
        r = self.run_scenario("v2_qa_image_cite", cfg)
        self.assertEqual(r["imageCites"], [["图2", "2"]],
                         "[图N] 应只渲染为图片引用按钮")
        self.assertEqual(r["timeCites"], ["7", "3723"],
                         "时间引用仍应按 MM:SS/HH:MM:SS 渲染")
        self.assertEqual(r["imageSelected"]["counter"], "2/2",
                         "点击 [图N] 应选择播放器图2")
        self.assertEqual(r["imageSelected"]["activeThumb"], ["2"])
        self.assertEqual(r["imageSelected"]["dialogCount"], 0)
        self.assertFalse(r["imageSelected"]["seeked"], "点击 [图N] 不得 seek 到 0")
        self.assertTrue(r["imageSelected"]["paused"])
        self.assertEqual(r["timeJump"], 7, "时间引用点击仍应跳播")
        self.assertTrue(r["timeJumped"])
        self.assertEqual(r["rowAssets"], 1)

    def test_main_image_and_thumbnails_open_lightbox_and_sync_carousel(self):
        r = self.run_scenario("v2_asset_click_selects_only", self.config())
        self.assertTrue(r["noDialogDom"], "旧大图弹窗 DOM 应删除")
        self.assertEqual(r["captionOverlays"], 0, "图片上不得再覆盖 caption 文字")
        self.assertTrue(r["hudOutsideTrack"],
                        "页码/圆点应放在轨道外，不覆盖图片主体")
        self.assertEqual(r["initial"]["counter"], "1/3")
        self.assertFalse(r["initial"]["lightboxOpen"])
        self.assertEqual(r["afterMain"]["counter"], "1/3")
        self.assertTrue(r["afterMain"]["lightboxOpen"],
                        "点击主图应打开新 lightbox")
        self.assertEqual(r["afterMain"]["dialogCount"], 0,
                         "不得复活旧 imagePreviewDialog")
        self.assertEqual(r["afterThumb3"]["counter"], "3/3",
                         "点击缩略图应切换到第三张")
        self.assertEqual(r["afterThumb3"]["activeThumb"], ["3"])
        self.assertEqual(r["afterThumb3"]["scrollLeft"], 1600,
                         "切换应横向滚动到对应素材")
        self.assertTrue(r["afterThumb3"]["lightboxOpen"],
                        "点击缩略图应打开对应大图")
        self.assertEqual(r["afterThumb3"]["dialogCount"], 0)
        self.assertEqual(r["afterThumb1"]["counter"], "1/3")
        self.assertEqual(r["afterThumb1"]["time"], 0, "图片选择不得伪造时间轴")

    def test_carousel_active_class_and_motion_aware_asset_title(self):
        r = self.run_scenario("v2_carousel_layout_and_title", self.config())
        animation = r["animationOnly"]
        self.assertTrue(animation["wrap"], "轮播激活时 .player-wrap 应有专用 class")
        self.assertTrue(animation["card"], "轮播激活时视频卡应有专用 class")
        self.assertTrue(animation["stack"], "轮播激活时应调整中栏网格行高")
        self.assertEqual(animation["title"], "图片素材（2）",
                         "有动画图时不能继续叫静态素材")
        live = r["withLive"]
        self.assertEqual(live["title"], "图片与实况素材（2）",
                         "有 motion=live 时应显示图片与实况素材")
        self.assertTrue(live["wrap"])
        video = r["videoTask"]
        self.assertFalse(video["wrap"], "普通视频任务不得启用轮播专用高度")
        self.assertFalse(video["card"])
        self.assertFalse(video["stack"])

    def test_global_search_image_result_selects_asset_without_modal(self):
        cfg = self.image_config(v2Routes=[
            {"method": "GET", "url": "/api/search", "response": {"items": [
                {"video_id": "v1", "video_title": "图片任务", "platform": "douyin",
                 "start": 0, "text": "第二张图的文字", "src": "ocr", "asset_index": 2},
            ]}},
        ])
        r = self.run_scenario("v2_global_search_image_select", cfg)
        self.assertFalse(r.get("missing"), "全局搜索没有渲染图片结果")
        self.assertIn("图2", r["rendered"], "全局搜索图片结果应显示图N 而非伪造时间")
        self.assertNotIn("00:00", r["rendered"])
        self.assertEqual(r["counter"], "2/2",
                         "全局搜索图N结果应选择播放器对应素材")
        self.assertEqual(r["activeThumb"], ["2"])
        self.assertEqual(r["dialogCount"], 0, "全局搜索不得再打开大图弹窗")
        self.assertEqual(r["time"], 0, "图片结果不得 seek")
        self.assertTrue(r["paused"])

    def test_qa_404_generic_not_found_explains_missing_stream_endpoint(self):
        r = self.run_scenario("v2_qa_404_hint", self.config(v2Routes=[
            {"method": "POST", "url": "/api/videos/v1/qa/stream",
             "status": 404, "detail": "Not Found"},
        ]))
        self.assertEqual(r["state"], "failed")
        self.assertIn("当前主程序尚未加载流式追问接口，请重启或升级主程序后重试",
                      r["text"])
        self.assertIn("当前主程序尚未加载流式追问接口", r["toast"])
        self.assertEqual(r["messages"], 0, "404 不得留下伪造的 AI 回答")
        self.assertEqual(r["input"], "旧进程上的问题", "失败必须保留草稿")
        self.assertFalse(r["retryHidden"], "失败后仍可重试")
        self.assertTrue(r["cancelHidden"])
        self.assertFalse(r["clearHidden"])
        self.assertEqual(r["posts"], 1)

    def test_qa_404_real_missing_task_keeps_its_own_message(self):
        r = self.run_scenario("v2_qa_404_hint", self.config(
            items=[], v2Routes=[
                {"method": "POST", "url": "/api/videos/v1/qa/stream",
                 "status": 404, "detail": "任务不存在"},
            ]))
        self.assertEqual(r["state"], "failed")
        self.assertIn("任务不存在", r["text"])
        self.assertNotIn("尚未加载流式追问接口", r["text"],
                         "真正的任务不存在不能被改写成旧进程提示")

    def test_plain_video_rows_keep_mmss_and_seek(self):
        r = self.run_scenario("v2_video_rows_still_seek", self.config())
        self.assertTrue(r["previewHidden"], "普通视频没有图片素材时不显示素材预览")
        self.assertEqual(r["ts"], "00:05", "视频行必须继续显示 MM:SS")
        self.assertEqual(r["dataT"], "5")
        self.assertIsNone(r["assetAttr"])
        self.assertEqual(r["jumped"], 5, "视频行点击必须继续跳播")
        self.assertTrue(r["seeked"])

    # ---------------- 实况/动图音频字幕 ----------------
    def test_dynamic_subtitle_shows_motion_label_and_plays_live_clip(self):
        r = self.run_scenario("v2_dynamic_subtitle_playback", self.config())
        self.assertFalse(r["missing"], "动态字幕行未渲染")
        self.assertEqual(r["label"], "动图1",
                         "动态字幕必须显示所属动图的 动图N 标签")
        self.assertEqual(r["time"], "00:02",
                         "动态字幕必须显示片段内的真实 MM:SS")
        self.assertEqual(r["before"]["counter"], "2/2",
                         "静态图不显示动图字幕，验证前应先切到所属动图")

        played = r["played"]
        self.assertEqual(played["liveAsset"], "2",
                         "动态字幕行必须携带对应动图素材编号")
        self.assertEqual(played["liveStart"], "2",
                         "动态字幕行必须携带真实片段内起点")
        self.assertEqual(played["counter"], "2/2",
                         "点击动态字幕必须切到对应动图素材")
        self.assertEqual(played["motionSrc"], "/api/videos/v1/assets/2/motion")
        self.assertEqual(played["motionTime"], 2,
                         "实况视频必须 seek 到字幕片段内真实时间")
        self.assertTrue(played["motionPlaying"], "点击动态字幕后实况必须播放")
        self.assertEqual(played["mainTime"], 0,
                         "动态字幕不得 seek 主视频播放器")

        streamed = r["streamedInfo"]
        self.assertEqual(streamed["label"], "动图1",
                         "实时新增的动态字幕同样显示动图标签")
        self.assertEqual(streamed["time"], "00:04")
        self.assertEqual(streamed["liveAsset"], "2")
        self.assertEqual(streamed["motionTime"], 4,
                         "实时动态字幕点击后同样 seek 到真实片段时间")
        self.assertTrue(streamed["motionPlaying"])

        mixed = r["mixedHighlight"]
        self.assertEqual(len(mixed), 1,
                         "主视频页不得混入图片素材的动态字幕")
        self.assertFalse([row for row in mixed if row["live"]],
                         "主视频页不应出现动态字幕行")
        self.assertFalse([row for row in mixed if row["on"]],
                         "主视频播放到 2s 时 10s 的主字幕也不应高亮")

        plain = r["plainInfo"]
        self.assertEqual(plain["ts"], "00:07", "普通字幕仍显示 MM:SS")
        self.assertIsNone(plain["liveAsset"], "普通字幕不得挂图片素材编号")
        self.assertEqual(plain["label"], "", "普通字幕不得出现动图标签")
        self.assertEqual(plain["mainTime"], 7, "普通字幕点击必须继续控制主视频")

    # ---------------- 刷新/重启后的任务恢复 ----------------
    def test_restores_last_video_and_syncs_url_without_regenerating_summary(self):
        r = self.run_scenario("v2_last_vid_restore", self.config(
            storage={"last_vid": "aaaa11112222"}))
        self.assertEqual(r["current"], "aaaa11112222",
                         "刷新后应恢复上次选中的任务")
        self.assertIn("vid=aaaa11112222", r["search"],
                      "选中任务必须同步到 ?vid= 便于刷新/分享")
        self.assertEqual(r["stored"], "aaaa11112222")
        self.assertGreaterEqual(r["summaryGets"], 1, "恢复任务应只读取已有总结")
        self.assertEqual(r["summarizePosts"], 0,
                         "恢复任务不得自动 POST 生成总结，避免产生费用")
        self.assertEqual(r["playerSrc"], "",
                         "普通任务恢复时不应伪造播放器地址")
        self.assertEqual(r["status"], "done")

    def test_deep_link_takes_priority_over_last_video(self):
        r = self.run_scenario("v2_deep_link_priority", self.config(
            search="?vid=bbbb33334444", storage={"last_vid": "aaaa11112222"}))
        self.assertEqual(r["current"], "bbbb33334444",
                         "地址里的 ?vid= 必须优先于上次选中任务")
        self.assertIn("vid=bbbb33334444", r["search"])
        self.assertNotIn("aaaa11112222", r["search"])

    def test_deleted_last_video_is_cleared_after_timeline_404(self):
        r = self.run_scenario("v2_last_vid_404_cleanup", self.config(
            storage={"last_vid": "cccc44445555"},
            missingTimeline=["cccc44445555"]))
        self.assertIsNone(r["current"], "404 后不得保留幽灵选中任务")
        self.assertIsNone(r["stored"], "404 后应清理失效的 last_vid")
        self.assertEqual(r["search"], "", "404 后 URL 不应继续携带失效 vid")
        self.assertIn("未找到链接中的任务", r["pane"])
        self.assertEqual(r["rows"], 0)

    def test_selecting_tasks_keeps_last_vid_and_url_in_sync(self):
        r = self.run_scenario("v2_select_syncs_last_vid", self.config())
        self.assertEqual(r["first"]["current"], "aaaa11112222")
        self.assertEqual(r["first"]["stored"], "aaaa11112222")
        self.assertIn("vid=aaaa11112222", r["first"]["search"])
        self.assertEqual(r["second"]["current"], "bbbb33334444")
        self.assertEqual(r["second"]["stored"], "bbbb33334444")
        self.assertIn("vid=bbbb33334444", r["second"]["search"])
        self.assertNotIn("aaaa11112222", r["second"]["search"])

    # ---------------- 播放器素材翻页 ----------------
    def test_image_carousel_pages_with_buttons_counter_dots_and_arrow_keys(self):
        r = self.run_scenario("v2_carousel_paging", self.config())
        self.assertFalse(r.get("missing"), "播放器区域缺少图片翻页结构")
        self.assertTrue(r["visible"])
        self.assertEqual(r["slides"], 4)
        self.assertEqual(r["dots"], 4)
        self.assertEqual(r["prevLabel"], "上一张")
        self.assertEqual(r["nextLabel"], "下一张")
        self.assertEqual(r["initial"]["counter"], "1/4")
        self.assertEqual(r["initial"]["scrollLeft"], 0)
        self.assertTrue(r["initial"]["prevDisabled"], "第一张时上一张应禁用")
        self.assertFalse(r["initial"]["nextDisabled"])
        self.assertEqual(r["initial"]["activeDot"], ["0"])
        self.assertEqual(r["initial"]["activeThumb"], ["1"])
        self.assertTrue(r["initial"]["playerHidden"],
                        "纯图片任务不应显示空视频播放器")
        self.assertEqual(r["initial"]["playerSrc"], "")
        self.assertEqual(r["afterNext"]["counter"], "2/4")
        self.assertEqual(r["afterNext"]["scrollLeft"], 800,
                         "翻页必须驱动原生横向滚动位置")
        self.assertEqual(r["afterNext"]["activeDot"], ["1"])
        self.assertEqual(r["afterNext"]["activeThumb"], ["2"])
        self.assertEqual(r["afterKey"]["counter"], "3/4",
                         "方向键应翻页图片素材")
        self.assertEqual(r["afterInput"]["counter"], "3/4",
                         "输入框聚焦时方向键不得被翻页拦截")
        self.assertEqual(r["afterDialog"]["counter"], "3/4",
                         "原生对话框打开时方向键不得被翻页拦截")
        self.assertEqual(r["afterPrev"]["counter"], "1/4")
        self.assertTrue(r["afterPrev"]["prevDisabled"])
        self.assertFalse(r["afterPrev"]["nextDisabled"])
        self.assertEqual(r["afterPrev"]["playerTime"], 0,
                         "图片翻页不得伪造视频时间轴或 seek")
        self.assertEqual(r["fakeTimes"], 0, "图片 slide 不得伪造时间点")
        self.assertEqual(r["imgs"], ["/api/videos/v1/assets/%d" % i for i in (1, 2, 3, 4)])

    def test_live_photo_uses_motion_video_with_sound_and_pauses_on_switch(self):
        r = self.run_scenario("v2_carousel_live_media", self.config())
        self.assertFalse(r.get("missing"), "实况素材未使用独立的 motion 播放器")
        self.assertEqual(r["slides"], 3)
        self.assertEqual(r["slideKinds"], ["image", "image", "live"])
        self.assertEqual(r["atLive"], "3/3", "应翻到第三张实况素材")
        motion = r["motion"]
        self.assertEqual(motion["src"], "/api/videos/v1/assets/3/motion")
        # 实况视频不再使用原生控件：与主视频共用玻璃风格控制条，切换幻灯片时由 playerControlsSync 重新绑定受控媒体
        self.assertFalse(motion["controls"], "实况视频应改用统一的玻璃控制条，不再叠加原生控件")
        with open(os.path.join("web", "app.js"), encoding="utf-8") as handle:
            self.assertIn("playerControlsSync", handle.read(), "轮播切换时必须通知控制条重新绑定当前幻灯片的视频")
        self.assertTrue(motion["playsinline"], "移动端实况视频必须 playsinline")
        self.assertFalse(motion["muted"], "实况视频不得默认静音，用户应能听到声音")
        self.assertFalse(r["playing"], "播放实况后应处于播放状态")
        self.assertTrue(r["pausedAfterPaging"], "切页必须暂停其他媒体")
        self.assertTrue(r["pausedAfterThumb"], "点击缩略图切到静态图必须暂停实况")
        self.assertEqual(r["playerSrc"], "",
                         "实况不是 main_video_path，不得冒充主视频")
        self.assertTrue(r["playerHidden"])
        self.assertEqual(r["fakeTimes"], 0)
        self.assertAlmostEqual(r["duration"], 3.2)
        self.assertTrue(r["hasAudio"])

    def test_player_controls_follow_static_live_video_and_survive_task_switch(self):
        assets = [
            {"index": 1, "id": "still", "kind": "image", "motion": "still",
             "label": "图1", "name": "1.webp", "url": "/api/videos/v1/assets/1"},
            {"index": 2, "id": "live", "kind": "image", "motion": "live",
             "label": "图2", "name": "2.webp", "url": "/api/videos/v1/assets/2",
             "motion_url": "/api/videos/v1/assets/2/motion", "motion_frames": 24,
             "duration": 3.2, "has_audio": True},
        ]
        image_data = {
            "content_kind": "image",
            "assets": assets, "manifest": {"kind": "image", "assets": assets},
            "video": {"id": "v1", "status": "done", "tags": [], "video_path": "",
                      "ocr_status": "ok", "vision_status": "ok"},
            "segments": [], "speakers": [], "ocr": [], "visual": [], "llm_entities": [],
        }
        video_data = {
            "content_kind": "video",
            "video": {"id": "v2", "status": "done", "tags": [],
                      "video_path": "D:/videos/v2.mp4",
                      "ocr_status": "skipped", "vision_status": "skipped"},
            "segments": [], "speakers": [], "ocr": [], "visual": [], "llm_entities": [],
        }
        cfg = self.config(data=image_data, v2Routes=[
            {"method": "GET", "url": "/api/videos/v2/timeline", "response": video_data},
        ])
        r = self.run_scenario("v2_player_controls_target", cfg)
        self.assertFalse(r["initial"]["hasMedia"], "静态图片页不得显示播放控制条")
        self.assertFalse(r["afterStalePlayer"]["hasMedia"],
                         "静态图片页收到主视频迟到 metadata 后仍不得显示控制条")
        self.assertEqual(r["staticClickError"], "",
                         "静态图片页的隐藏控制条不应仍绑定主视频")
        self.assertTrue(r["afterStaticClick"]["playerPaused"])
        self.assertTrue(r["live"]["hasMedia"], "live 动图页应显示控制条")
        self.assertFalse(r["liveAfterPlay"]["motionPaused"],
                         "live 页控制条应绑定当前 .carousel-motion")
        self.assertTrue(r["liveAfterPlay"]["playerPaused"],
                        "live 页控制条不得误操作主视频")
        self.assertEqual(r["idempotent"]["pauseCalls"], 0,
                         "无变化同步不得反复暂停媒体")
        self.assertTrue(r["idempotent"]["hasMedia"])
        self.assertAlmostEqual(r["idempotent"]["motionTime"], 1.25,
                               msg="无变化同步不得重置播放进度")
        self.assertFalse(r["afterStaleMotion"]["hasMedia"],
                         "返回静态图后旧 live 的迟到事件不得复活控制条")
        self.assertTrue(r["video"]["hasMedia"], "普通视频任务应显示控制条")
        self.assertFalse(r["videoAfterPlay"]["playerPaused"],
                         "普通视频任务控制条应绑定 #player")
        self.assertFalse(r["back"]["hasMedia"], "切回图片任务后控制条应再次隐藏")
        self.assertEqual(r["backClickError"], "")
        self.assertTrue(r["afterBackClick"]["playerPaused"])

    def test_relative_asset_path_without_url_uses_safe_asset_endpoint(self):
        r = self.run_scenario("v2_asset_relative_path_fallback", self.config())
        self.assertEqual(r["thumb"], "/api/videos/v1/assets/1")
        self.assertEqual(r["slide"], "/api/videos/v1/assets/1")
        self.assertEqual(r["counter"], "1/1")
        self.assertEqual(r["dialogCount"], 0,
                         "相对 path 不得直接暴露为可请求地址，也不得开弹窗")

    def test_mixed_carousel_reuses_player_and_pauses_when_leaving_video_slide(self):
        r = self.run_scenario("v2_mixed_carousel_pauses_video", self.config())
        self.assertFalse(r.get("missing"), "混合素材缺少播放器翻页结构")
        self.assertEqual(r["slides"], 3, "混合素材应包含主视频 + 两张图片")
        self.assertEqual(r["firstKind"], "video")
        self.assertEqual(r["initial"]["counter"], "1/3")
        self.assertIn("carousel-slide-video", r["initial"]["parent"])
        self.assertFalse(r["playing"], "主视频应可播放")
        self.assertTrue(r["afterNext"]["paused"], "切到图片页必须暂停主视频")
        self.assertTrue(r["afterNext"]["hidden"], "图片页不应被视频覆盖")
        self.assertEqual(r["afterNext"]["counter"], "2/3")
        self.assertFalse(r["afterBack"]["hidden"], "返回视频页应恢复播放器")
        self.assertEqual(r["afterBack"]["counter"], "1/3")
        self.assertTrue(r["playerElementReused"], "翻页不得重建视频元素")

    # ---------------- 视频简介 ----------------
    def test_description_is_rendered_safely_below_player_and_expands(self):
        r = self.run_scenario("v2_description_display", self.config())
        self.assertFalse(r.get("missing"), "播放器下方缺少简介区")
        shown = r["shown"]
        self.assertFalse(shown["hidden"], "非空简介必须展示")
        self.assertIn("<b>标签</b>", shown["text"], "简介必须保留原文")
        self.assertIn("onerror", shown["text"], "简介中的 HTML 必须作为文本显示")
        self.assertEqual(shown["injected"], 0, "简介不得注入 HTML 节点")
        self.assertFalse(shown["toggleHidden"], "长简介应提供展开按钮")
        self.assertEqual(shown["expanded"], "false")
        self.assertIn("expanded", r["expanded"]["className"])
        self.assertEqual(r["expanded"]["toggle"], "收起")
        self.assertEqual(r["expanded"]["aria"], "true")
        self.assertEqual(r["expanded"]["dataExpanded"], "true")
        self.assertIn("min(34dvh, 320px)", r["expanded"]["maxHeight"])
        self.assertNotIn("expanded", r["collapsed"]["className"],
                         "再次点击必须真正收回简介")
        self.assertEqual(r["collapsed"]["toggle"], "展开")
        self.assertEqual(r["collapsed"]["aria"], "false")
        self.assertEqual(r["collapsed"]["dataExpanded"], "false")
        self.assertEqual(r["collapsed"]["maxHeight"], "")
        self.assertIn("expanded", r["reExpanded"]["className"],
                      "收回后必须还能再次展开")
        self.assertEqual(r["reExpanded"]["aria"], "true")
        self.assertEqual(r["reExpanded"]["toggle"], "收起")
        self.assertIn("expanded", r["afterRenderResize"]["className"],
                      "重绘/resize 不得重置用户的展开状态")
        self.assertEqual(r["afterRenderResize"]["aria"], "true")
        self.assertEqual(r["afterRenderResize"]["maxHeight"],
                         r["reExpanded"]["maxHeight"])
        self.assertNotIn("expanded", r["collapsedAgain"]["className"])
        self.assertEqual(r["collapsedAgain"]["aria"], "false")
        self.assertEqual(r["collapsedAgain"]["toggle"], "展开")
        self.assertTrue(r["empty"]["hidden"], "空简介不得占位")
        self.assertEqual(r["empty"]["text"], "")
        self.assertTrue(r["empty"]["toggleHidden"])
        self.assertFalse(r["fromManifest"]["hidden"],
                         "manifest.description 也应作为简介来源")
        self.assertEqual(r["fromManifest"]["text"], "来自 manifest 的简介")

    # ---------------- 轮播/键盘实际边界 ----------------
    def test_active_carousel_image_is_eager_while_thumbnails_stay_lazy(self):
        r = self.run_scenario("v2_carousel_eager_active_image", self.config())
        self.assertFalse(r.get("missing"))
        self.assertEqual(r["initial"], ["eager", "lazy", "lazy"],
                         "当前可见轮播图必须立即加载，首帧不能空窗")
        self.assertEqual(r["thumbLoadings"], ["lazy", "lazy", "lazy"],
                         "缩略图仍应延迟加载")
        self.assertEqual(r["afterNext"], ["lazy", "eager", "lazy"],
                         "翻页后新的当前图应切换为 eager")

    def test_image_and_thumbnail_errors_show_retryable_placeholder(self):
        r = self.run_scenario("v2_carousel_image_error_retry", self.config())
        self.assertFalse(r.get("missing"))
        broken = r["broken"]
        self.assertFalse(broken["failHidden"], "图片加载失败必须显示可见占位")
        self.assertIn("图片加载失败", broken["failText"])
        self.assertNotEqual(broken["imgDisplay"], "none",
                            "不得再用 display:none 永久藏掉失败图片")
        self.assertFalse(broken["slideHidden"])
        self.assertIn("点击重试", broken["openAria"])
        retried = r["retried"]
        self.assertIn("retry=", retried["src"], "点击失败占位应重试同一图片")
        self.assertTrue(retried["failHidden"], "重试进行时应收起错误提示")
        self.assertEqual(retried["dialogCount"], 0,
                         "失败重试不得误开大图对话框")
        self.assertTrue(r["loaded"]["failHidden"])
        self.assertFalse(r["failedAgain"]["failHidden"], "重试失败后应再次提示")
        self.assertFalse(r["thumbBroken"]["failHidden"], "缩略图失败也要有可见占位")
        self.assertIn("加载失败", r["thumbBroken"]["failText"])
        self.assertNotEqual(r["thumbBroken"]["imgDisplay"], "none")
        self.assertIn("retry=", r["thumbRetry"]["src"])
        self.assertEqual(r["thumbRetry"]["dialogCount"], 0,
                         "缩略图重试不得误开大图对话框")

    def test_live_video_error_shows_retry_control(self):
        r = self.run_scenario("v2_carousel_live_video_error_retry", self.config())
        self.assertFalse(r.get("missing"))
        self.assertFalse(r["broken"]["hidden"], "实况视频失败必须显示提示")
        self.assertIn("实况视频加载失败", r["broken"]["text"])
        self.assertIn("retry=", r["retried"]["src"], "实况失败应允许点击重试")
        self.assertTrue(r["retried"]["hidden"])
        self.assertTrue(r["loaded"]["hidden"])

    def test_keyboard_space_and_arrows_respect_active_media_and_focus(self):
        r = self.run_scenario("v2_keyboard_media_scope", self.config())
        self.assertFalse(r.get("missing"))
        self.assertTrue(r["mainPlaying"], "主视频页 Space 应控制主视频")
        self.assertTrue(r["mainPaused"], "再次 Space 应暂停主视频")
        self.assertTrue(r["stillSpace"]["paused"],
                        "静态图页 Space 不得播放隐藏主视频")
        self.assertEqual(r["stillSpace"]["counter"], "2/3",
                         "静态图页 Space 不得改变当前页")
        self.assertEqual(r["videoFocusArrow"]["counter"], "2/3",
                         "VIDEO 控件获得焦点时方向键交给原生处理")
        self.assertTrue(r["videoFocusSpace"]["paused"],
                        "VIDEO 控件获得焦点时 Space 不得控制隐藏主视频")
        self.assertTrue(r["liveAutoplay"], "用户切到实况页应自动播放")
        self.assertTrue(r["livePaused"], "实况播放中按 Space 应暂停")
        self.assertTrue(r["livePlaying"], "再次 Space 应恢复播放实况")
        self.assertTrue(r["resetPaused"], "轮播 reset 必须兜底暂停主视频")
        self.assertFalse(r["videoReRenderPaused"],
                         "纯视频任务重复 render 不得暂停正在播放的主视频")
        self.assertTrue(r["carouselHidden"])

    def test_live_without_local_motion_keeps_still_and_warns(self):
        r = self.run_scenario("v2_live_without_local_motion_keeps_still", self.config())
        self.assertFalse(r.get("missing"))
        self.assertEqual(r["kind"], "image", "无本地 motion_url 时保留静态图")
        self.assertFalse(r["video"], "不得依赖远端 live_video_url 播放实况")
        self.assertEqual(r["img"], "/api/videos/v1/assets/1")
        self.assertIn("实况资源不可用", r["warning"])
        self.assertFalse(r["warningHidden"])
        self.assertTrue(r["noticeOutsideTrack"],
                        "不可用提示必须放在轨道外，不遮挡图片主体")
        self.assertEqual(r["captionOverlays"], 0)
        self.assertEqual(r["playerSrc"], "", "不得用隐藏主视频冒充实况")

    def test_carousel_signature_refreshes_caption_and_label(self):
        r = self.run_scenario("v2_carousel_signature_includes_text", self.config())
        self.assertIn("图1", r["initial"]["slideAria"])
        self.assertIn("旧说明", r["initial"]["slideAria"])
        self.assertEqual(r["initial"]["openAria"], "选择素材：图1 · 旧说明")
        self.assertIn("图A", r["updated"]["slideAria"],
                      "label 变化必须触发轮播重建")
        self.assertIn("新说明", r["updated"]["slideAria"],
                      "caption 变化必须触发轮播重建")
        self.assertEqual(r["updated"]["openAria"], "选择素材：图A · 新说明")
        self.assertEqual(r["updated"]["captionOverlays"], 0,
                         "caption 只进入可访问名称，不得覆盖图片")

    def test_description_toggle_recomputes_after_width_change(self):
        r = self.run_scenario("v2_description_resize_recompute", self.config())
        self.assertFalse(r.get("missing"),
                         "简介缺少 resize 后的重算入口")
        self.assertTrue(r["before"]["hidden"], "短简介初始无需展开按钮")
        self.assertFalse(r["grown"]["hidden"],
                         "变窄溢出后应重新显示展开按钮")
        self.assertTrue(r["shrunk"]["hidden"],
                        "变宽不再溢出后应收起展开按钮")

    def test_media_lightbox_opens_navigates_and_closes_without_losing_index(self):
        r = self.run_scenario("v2_media_lightbox", self.config())
        self.assertFalse(r.get("missing"), "缺少图片放大 lightbox")
        self.assertFalse(r["initial"]["open"], "初始不得展开大图")
        opened = r["opened"]
        self.assertTrue(opened["open"], "点击轮播主图应打开 lightbox")
        self.assertEqual(opened["img"], "/api/videos/v1/assets/1")
        self.assertEqual(opened["counter"], "1/3")
        self.assertEqual(opened["carouselCounter"], "1/3",
                         "大图与轮播页码必须同步")
        self.assertEqual(opened["activeThumb"], ["1"])
        self.assertTrue(opened["bodyLocked"], "大图打开时必须锁定背景滚动")
        self.assertEqual(opened["aria"], "图片放大查看，第 1 张，共 3 张")
        right = r["afterRight"]
        self.assertEqual(right["img"], "/api/videos/v1/assets/2",
                         "键盘→应切到下一张并复用轮播索引")
        self.assertEqual(right["counter"], "2/3")
        self.assertEqual(right["carouselCounter"], "2/3")
        self.assertEqual(right["activeThumb"], ["2"])
        self.assertEqual(right["activeDot"], ["1"])
        self.assertEqual(r["atEnd"]["img"], "/api/videos/v1/assets/3")
        self.assertTrue(r["atEnd"]["nextDisabled"], "最后一张应禁用下一张")
        self.assertEqual(r["clampedEnd"]["img"], "/api/videos/v1/assets/3",
                         "末张继续按 → 不得越界")
        self.assertEqual(r["afterLeft"]["img"], "/api/videos/v1/assets/2",
                         "键盘←应返回上一张")
        self.assertEqual(r["afterNextButton"]["img"],
                         "/api/videos/v1/assets/3", "按钮→应切图")
        self.assertFalse(r["afterBackdrop"]["open"], "点击背景应关闭 lightbox")
        self.assertFalse(r["afterBackdrop"]["bodyLocked"],
                         "关闭后必须解除背景滚动锁定")
        self.assertTrue(r["fromThumb"]["open"], "点击缩略图应打开对应大图")
        self.assertEqual(r["fromThumb"]["img"], "/api/videos/v1/assets/3")
        self.assertEqual(r["fromThumb"]["counter"], "3/3")
        self.assertEqual(r["fromThumb"]["carouselCounter"], "3/3",
                         "缩略图打开时必须同步轮播索引")
        self.assertEqual(r["fromThumb"]["activeThumb"], ["3"])
        self.assertFalse(r["afterCloseButton"]["open"], "关闭按钮应关闭 lightbox")
        self.assertTrue(r["reopenedFirst"]["open"], "关闭后可再次打开")
        self.assertEqual(r["reopenedFirst"]["img"], "/api/videos/v1/assets/1")
        self.assertFalse(r["afterEscape"]["open"], "Esc 应关闭 lightbox")
        self.assertEqual(r["afterEscape"]["carouselCounter"], "1/3",
                         "关闭大图不得重置轮播索引")

    def test_description_clamp_keeps_toggle_visible_when_narrow(self):
        r = self.run_scenario("v2_description_clamp_state", self.config())
        self.assertFalse(r.get("missing"))
        self.assertFalse(r["initial"]["toggleHidden"], "长简介必须显示展开按钮")
        self.assertTrue(r["initial"]["clamped"],
                        "折叠且超限时必须启用渐变遮罩")
        self.assertEqual(r["initial"]["toggleText"], "展开")
        self.assertFalse(r["expanded"]["clamped"],
                         "展开后必须移除渐变遮罩")
        self.assertEqual(r["expanded"]["expanded"], "true")
        self.assertTrue(r["collapsed"]["clamped"],
                        "再次收起后必须恢复渐变遮罩")
        self.assertFalse(r["narrowShort"]["toggleHidden"],
                         "窄宽/小窗口溢出时展开按钮不得被挤掉")
        self.assertTrue(r["narrowShort"]["clamped"],
                        "窄宽溢出时必须显示可展开提示")

    # ---------------- 本轮修复契约 ----------------
    def test_entity_link_without_valid_url_is_disabled_search_icon_stays_separate(self):
        r = self.run_scenario("v3_entity_links_contract", self.config())
        valid = r["valid"]
        self.assertEqual(valid["linkTag"], "a")
        self.assertEqual(valid["linkHref"], "https://example.com/tool")
        self.assertIsNone(valid["ariaDisabled"])
        for key in ("unsafe", "relative", "fragment", "plain"):
            row = r[key]
            self.assertEqual(row["linkTag"], "span",
                             "%s 无有效 http/https 时链接图标不应是可点击链接" % key)
            self.assertIsNone(row["linkHref"], "%s 不得保留 href" % key)
            self.assertEqual(row["ariaDisabled"], "true",
                             "%s 的链接图标应标记 aria-disabled" % key)
            self.assertIn("is-disabled", row["linkClass"])
            self.assertTrue(row["searchHref"].startswith("https://www.bing.com/search?q="),
                            "%s 的独立搜索图标必须保留" % key)
        for text in (r["legend"], r["sumLegend"]):
            self.assertIn("链接", text)
            self.assertNotIn("链接/搜索", text,
                             "图例应把链接与搜索拆成两个独立动作")

    def test_carousel_keeps_pending_separate_from_settled_and_last_click_wins(self):
        r = self.run_scenario("v3_carousel_pending_settled", self.config())
        self.assertEqual(r["initial"]["counter"], "1/4")
        self.assertEqual(r["initial"]["settledDots"], ["0"])
        self.assertEqual(r["afterClick"]["counter"], "1/4",
                         "滚动未结束前序号必须停留在已落定的位置")
        self.assertEqual(r["afterClick"]["settledDots"], ["0"])
        self.assertEqual(r["afterClick"]["pendingDots"], ["1"])
        self.assertEqual(r["afterClick"]["pendingThumbs"], ["2"])
        self.assertEqual(r["midScroll"]["counter"], "1/4",
                         "scroll 中间帧不得污染最终序号")
        self.assertEqual(r["midScroll"]["settledDots"], ["0"])
        self.assertEqual(r["afterEnd"]["counter"], "2/4")
        self.assertEqual(r["afterEnd"]["settledDots"], ["1"])
        self.assertEqual(r["afterEnd"]["pendingDots"], [])
        self.assertEqual(r["rapidPending"]["pendingDots"], ["3"],
                         "快速连点应以最后目标为 pending")
        self.assertEqual(r["rapidPending"]["counter"], "2/4")
        self.assertEqual(r["staleEnd"]["settledDots"], ["1"],
                         "旧滚动结束事件不得落定到过期目标")
        self.assertEqual(r["rapidSettled"]["counter"], "4/4")
        self.assertEqual(r["rapidSettled"]["settledDots"], ["3"])
        self.assertEqual(r["rapidSettled"]["settledThumbs"], ["4"])
        self.assertEqual(r["rapidSettled"]["pendingDots"], [])

    def test_motion_assets_use_own_labels_and_rows_preview_their_media(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/videos/v1/qa", "response": {"messages": [
                {"role": "assistant", "content": "见 [动图2] 与 [图1]"},
            ]}},
        ])
        r = self.run_scenario("v3_asset_visual_rows", cfg)
        self.assertEqual(r["labels"], ["图1", "动图1", "图2", "动图2"],
                         "静态图与动图必须各自按自身顺序编号")
        expected = {
            "1": {"ts": "图1", "frame": "/api/videos/v1/assets/1", "kind": "image"},
            "2": {"ts": "动图1", "frame": "/api/videos/v1/assets/2", "kind": "image"},
            "3": {"ts": "图2", "frame": "/api/videos/v1/assets/3", "kind": "image"},
            "4": {"ts": "动图2", "frame": "/api/videos/v1/assets/4/motion",
                  "kind": "motion"},
        }
        for index, want in expected.items():
            rows = r["byAsset"][index]
            self.assertEqual(len(rows), 1,
                             "素材 %s 只显示自身的画面结果" % index)
            row = rows[0]
            self.assertEqual(row["asset"], index,
                             "显示名变化不得改写 asset index")
            self.assertEqual(row["ts"], want["ts"])
            self.assertEqual(row["frame"], want["frame"])
            self.assertEqual(row["frameKind"], want["kind"])
        self.assertFalse(r["stillPreview"]["imgHidden"])
        self.assertEqual(r["stillPreview"]["img"], "/api/videos/v1/assets/1")
        self.assertTrue(r["stillPreview"]["videoHidden"])
        self.assertFalse(r["livePreview"]["videoHidden"])
        self.assertEqual(r["livePreview"]["video"], "/api/videos/v1/assets/4/motion")
        self.assertEqual(r["cites"], [
            {"text": "动图2", "asset": "4"},
            {"text": "图1", "asset": "1"},
        ], "Q&A 的 [动图N] 必须映射回原 asset index")

    def test_ocr_frame_preview_stays_left_visible_and_scales_to_available_space(self):
        r = self.run_scenario("v3_frame_preview_position", self.config())
        self.assertFalse(r["above"]["hidden"])
        self.assertEqual(r["above"]["placement"], "left")
        self.assertEqual(r["above"]["left"], 8, "预览应像任务封面一样固定在内容区最左侧")
        self.assertAlmostEqual(r["above"]["width"] / r["above"]["height"], 16 / 9,
                               msg="预览框必须跟随图片宽高比，避免留白")
        self.assertFalse(r["nearTop"]["hidden"], "上下空间都不足时仍必须显示预览")
        self.assertEqual(r["nearTop"]["placement"], "left")
        self.assertGreaterEqual(r["nearTop"]["top"], 108)
        self.assertLessEqual(r["nearTop"]["top"] + r["nearTop"]["height"], 192)
        self.assertLessEqual(r["nearTop"]["height"], 84,
                             "低高度容器中应等比缩小，而不是隐藏或裁切")
        self.assertAlmostEqual(r["nearTop"]["width"] / r["nearTop"]["height"], 16 / 9)
        self.assertEqual(r["afterScroll"]["placement"], "left")
        self.assertEqual(r["afterScroll"]["left"], 8)
        self.assertGreaterEqual(r["afterScroll"]["top"], 108)
        self.assertLessEqual(r["afterScroll"]["top"] + r["afterScroll"]["height"], 692)
        self.assertTrue(r["afterLeave"]["hidden"], "离开当前行必须隐藏预览")

    def test_switching_to_live_autoplays_and_blocked_autoplay_is_clickable(self):
        r = self.run_scenario("v3_live_autoplay", self.config())
        self.assertTrue(r["initialPaused"], "初次打开任务不得自动播放")
        self.assertTrue(r["autoPlaying"], "用户切到实况页应自动播放")
        self.assertTrue(r["pausedOnLeave"], "离开实况页必须暂停")
        self.assertTrue(r["blocked"]["paused"])
        self.assertFalse(r["blocked"]["overlayHidden"],
                         "自动播放被拒绝时应显示可点击播放状态")
        self.assertIn("点击播放", r["blocked"]["overlayText"])
        self.assertFalse(r["resumed"]["paused"])
        self.assertTrue(r["resumed"]["overlayHidden"])
        self.assertTrue(r["initialLivePaused"],
                        "任务打开时首张即实况也不得未经操作自动播放")

    def test_live_end_rewinds_on_switch_but_subtitle_seek_keeps_target(self):
        r = self.run_scenario("v3_live_end_rewind_subtitle_time", self.config())
        self.assertEqual(r["endedSwitch"]["time"], 0,
                         "已结束的实况再次切入时必须先回到 0")
        self.assertFalse(r["endedSwitch"]["paused"])
        self.assertEqual(r["resumed"]["time"], 12,
                         "切出后返回未完成片段应续播，不能归零")
        self.assertFalse(r["resumed"]["paused"])
        self.assertEqual(r["tailSwitch"]["time"], 0,
                         "currentTime 已到末尾时也必须归零")
        self.assertFalse(r["tailSwitch"]["paused"])
        self.assertEqual(r["subtitle"]["asset"], "2")
        self.assertEqual(r["subtitle"]["start"], "7")
        self.assertEqual(r["subtitle"]["time"], 7,
                         "动态字幕点击必须使用字幕指定时间，不得被归零逻辑覆盖")
        self.assertIn(7, r["subtitle"]["playTimes"],
                      "动态字幕点击应在字幕时间播放")
        self.assertNotIn(0, r["subtitle"]["playTimes"],
                         "动态字幕点击不得先以 0 秒触发自动播放")
        self.assertFalse(r["subtitle"]["paused"])

    def test_entity_play_maps_to_own_asset_and_never_silently_seeks_main_video(self):
        r = self.run_scenario("v3_entity_play_scope", self.config())
        static = r["staticTarget"]
        self.assertEqual(static["counter"], "2/4",
                         "静态图实体应选中对应图片")
        self.assertEqual(static["mainTime"], 0, "图片实体不得 seek 主视频")
        live = r["liveTarget"]
        self.assertEqual(live["counter"], "3/4",
                         "动图实体应切到对应动图")
        self.assertEqual(live["motionTime"], 4,
                         "动图实体应使用其实体时间播放实况")
        self.assertFalse(live["motionPaused"])
        self.assertEqual(live["mainTime"], 0, "动图实体不得 seek 主视频")
        again = r["staticAgain"]
        self.assertEqual(again["counter"], "2/4")
        self.assertTrue(again["motionPaused"], "切回静态图必须暂停实况")
        text = r["textTarget"]
        self.assertEqual(text["counter"], "3/4",
                         "无直接来源的实体应通过当前素材文本匹配到动图")
        self.assertEqual(text["motionTime"], 6)
        video = r["videoTarget"]
        self.assertEqual(video["mainTime"], 9,
                         "主视频实体仍应 seek 常规视频")
        unmapped = r["unmapped"]
        self.assertIn("未找到该实体对应的", unmapped["toast"])
        self.assertEqual(unmapped["mainTime"], 9,
                         "无法映射时不得静默 seek 主视频")
        self.assertEqual(unmapped["counter"], "3/4")
        summary = r["summaryLive"]
        self.assertEqual(summary["motionTime"], 4,
                         "总结面板的实体播放也必须定位到对应动图")
        self.assertFalse(summary["motionPaused"])

    def test_task_row_is_the_only_live_status_and_stays_single_line(self):
        items = [{
            "id": "v1", "title": "长标题任务", "platform": "local",
            "status": "processing", "progress": 20, "cover_path": "",
            "duration": 60, "source": "D:\\videos\\v1.mp4",
            "stage": "下载中", "ocr_status": "pending", "vision_status": "pending",
        }]
        r = self.run_scenario("v3_task_row_live_status", self.config(items=items))
        self.assertTrue(r["rowExists"], "任务行未渲染")
        self.assertFalse(r["hasStage"], "播放器下方不得再保留 #stage")
        self.assertFalse(r["hasStageText"], "播放器下方不得再保留 #stageText")
        self.assertFalse(r["hasModule"], "播放器下方不得再保留 #moduleStatus")
        staged = r["staged"]
        self.assertIn("画面文字转写中", staged["text"])
        self.assertEqual(staged["title"], staged["text"],
                         "任务行状态必须用 title 提供完整文本")
        self.assertEqual(staged["ariaLive"], "polite")
        progressed = r["progressed"]
        self.assertIn("3/10", progressed["text"])
        self.assertIn("复用 1", progressed["text"])
        self.assertEqual(progressed["title"], progressed["text"])
        model = r["model"]
        self.assertIn("本地模型下载中 42.5%", model["text"])
        self.assertNotIn("\n", model["text"], "任务行状态绝不允许换行")
        self.assertEqual(model["title"], model["text"])

    # ---------------- 图片素材区布局 ----------------
    def test_asset_preview_sits_in_center_video_card_without_extra_tabs(self):
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as file:
            html = file.read()
        video_start = html.index('class="panel video-card glass-panel"')
        transcript_start = html.index('class="panel transcript-card glass-panel"')
        preview_at = html.index('id="assetPreview"')
        self.assertLess(video_start, preview_at)
        self.assertLess(preview_at, transcript_start,
                        "图片素材预览应在中栏视频卡内，不新增结果 tab")
        self.assertNotIn('id="imagePreviewDialog"', html,
                         "缩略图/主图应只切换播放器，不再保留独立大图弹窗")
        self.assertIn('id="carouselNotice"', html)
        self.assertEqual(html.count('data-tab="'), 3, "现有三个结果 tab 必须保留")

    # ---------------- 高影响修复回归 ----------------
    def test_speaker_auto_name_setting_defaults_off_and_saves(self):
        cfg = self.config(
            settings=dict(BASE_SETTINGS, speaker_auto_name_enabled=False),
            v2Routes=[{"method": "PUT", "url": "/api/settings", "response": {
                "asr_enabled": True, "ocr_enabled": True, "vision_enabled": False,
                "diarization_enabled": False, "speaker_auto_name_enabled": True,
            }}])
        r = self.run_scenario("v2_speaker_auto_name_setting", cfg)
        self.assertTrue(r["has"], "设置页必须提供 AI 自动命名说话人开关")
        self.assertFalse(r["before"], "默认必须关闭")
        self.assertTrue(r["after"])
        self.assertIn("未保存", r["dirty"])
        self.assertTrue(r["putBody"]["values"]["speaker_auto_name_enabled"],
                        "保存请求必须携带 speaker_auto_name_enabled=true")

    def test_translation_defaults_are_not_forced_on_current_player(self):
        cfg = self.config(v2Routes=[
            {"method": "PUT", "url": "/api/settings", "response": {
                "asr_enabled": True, "ocr_enabled": True, "vision_enabled": False,
                "diarization_enabled": False, "translate_target_language": "ja",
                "translate_default_on": True, "subs_default_on": True,
            }},
        ])
        r = self.run_scenario("v2_save_translation_settings", cfg)
        values = r["putBody"]["values"]
        self.assertEqual(values["translate_target_language"], "ja")
        self.assertTrue(values["translate_default_on"])
        self.assertTrue(values["subs_default_on"])
        self.assertEqual(r["after"]["target"], "ja", "保存后翻译目标应立即生效")
        self.assertTrue(r["after"]["translateDefault"])
        self.assertTrue(r["after"]["subsDefault"])
        self.assertFalse(r["after"]["translateOn"],
                         "默认开关只影响之后新打开的任务，不得强制打开当前译文")
        self.assertFalse(r["after"]["subsOn"],
                         "默认开关只影响之后新打开的任务，不得强制打开当前字幕")
        self.assertEqual(r["after"]["lang"], "ja")
        self.assertTrue(r["after"]["autoTranslate"])
        self.assertTrue(r["after"]["autoSubs"])

    def test_default_translate_restore_does_not_auto_enable_subs(self):
        cfg = self.config(settings=dict(BASE_SETTINGS, translate_default_on=True,
                                        subs_default_on=False))
        r = self.run_scenario("v2_default_translate_restore_keeps_subs_off", cfg)
        self.assertEqual(r["restored"], {"trans": "true", "subs": "false"},
                         "默认恢复只恢复各自开关，不得触发联动")
        self.assertEqual(r["closed"], {"trans": "false", "subs": "false"})
        self.assertEqual(r["reopened"], {"trans": "true", "subs": "true"},
                         "用户点击译文开关时才联动打开字幕")

    # ---------------- 悬浮字幕溢出与外观 ----------------
    def test_subtitle_font_size_is_fixed_and_scroll_uses_hold_ease(self):
        r = self.run_scenario("v2_subs_overflow_math", self.config())
        self.assertEqual(r["fontOneArg"], 15, "字号即设置值")
        self.assertEqual(r["fontFullscreen"], 15,
                         "全屏（1080 高）不得再放大字号，必须与窗口一致")
        self.assertEqual(r["fontLow"], 12, "字号下限 12px")
        self.assertEqual(r["fontHigh"], 28, "字号上限 28px")
        self.assertEqual(r["fontDefault"], 15, "非法设置回落到默认字号")
        self.assertAlmostEqual(r["charCjk"], 15, msg="CJK 平均字宽约 1em")
        self.assertAlmostEqual(r["charLatin"], 5.5, msg="拉丁字母平均字宽约 0.55em")

        self.assertEqual(r["mode"], "scroll")
        self.assertAlmostEqual(r["holdIn"], 1.5, "开头停留 = clamp(0.25D,0.8,1.5)")
        self.assertAlmostEqual(r["holdOut"], 1.0, "结尾停留 = clamp(0.15D,0.5,1.0)")
        self.assertAlmostEqual(r["scrollWindow"], 17.5)
        offsets = r["offsets"]
        self.assertEqual(offsets[0], 0, "段开始前停在起点")
        self.assertEqual(offsets[1], 0, "段一开始处于开头停留区间")
        self.assertEqual(offsets[2], 0, "停留区间内偏移必须恒为 0")
        self.assertAlmostEqual(offsets[3], -150,
                               msg="滚动窗口中点对应 smoothstep(0.5)")
        self.assertAlmostEqual(offsets[4], -300, msg="滚动结束停在溢出位置")
        self.assertAlmostEqual(offsets[5], -300, msg="结尾停留保持滚完位置")
        self.assertAlmostEqual(offsets[6], -300, msg="段结束后 clamp 到滚完位置")

        self.assertEqual(r["chunkMode"], "chunks", "超过 20CPS 必须降级为分段")
        self.assertEqual(r["chunkCount"], 7)
        self.assertGreaterEqual(min(r["chunkDurations"]), 0.833 - 1e-9,
                                "单块最短 0.833 秒")
        self.assertAlmostEqual(sum(r["chunkDurations"]), 20, places=6,
                               msg="块时长总和等于段时长")
        self.assertAlmostEqual(r["chunkSpan"], 20, places=6)
        self.assertEqual(r["chunkTotal"], 200)
        self.assertEqual(r["chunkJoined"], "a" * 200, "分段不得丢字或改字")
        self.assertEqual(r["chunkIndexes"],
                         {"start": 0, "second": 1, "last": 6, "after": 6},
                         "按时间必须选中正确的静态块")

        self.assertEqual(r["mergeCount"], 2, "时长不足时合并块，保证每块≥0.833s")
        self.assertGreaterEqual(r["mergeMin"], 0.833 - 1e-9)
        self.assertAlmostEqual(r["mergeSpan"], 2, places=6)

        self.assertEqual(r["shortMode"], "chunks", "极短段不得高速滚动")
        self.assertEqual(r["shortCount"], 1, "极短段直接静态展示整段")
        self.assertEqual(r["shortText"], "字幕文字" * 10)
        self.assertAlmostEqual(r["shortDuration"], 1.2, places=6)

        self.assertEqual(r["wordJoined"], r["wordText"], "拉丁分词拼接必须等于原文")
        self.assertGreater(r["wordCount"], 1)
        self.assertEqual(r["wordLeadingSpace"], 0, "块首不得以空格开头")
        self.assertEqual(r["overflowMode"], "undefined",
                         "自动缩字（fit）实现必须彻底删除")

    def test_subtitle_settings_controls_are_loaded_and_saved(self):
        cfg = self.config(
            settings=dict(BASE_SETTINGS, subs_font_size=18, subs_bg_opacity=45),
            v2Routes=[{"method": "PUT", "url": "/api/settings", "response": {
                "asr_enabled": True, "ocr_enabled": True, "vision_enabled": False,
                "diarization_enabled": False, "subs_font_size": 22,
                "subs_bg_opacity": 35,
            }}])
        r = self.run_scenario("v2_subs_settings_controls", cfg)
        initial = r["initial"]
        self.assertEqual(initial["font"], "18")
        self.assertEqual(initial["fullscreen"], "25",
                         "全屏字幕字号应独立加载，默认 25")
        self.assertEqual(initial["opacity"], "45")
        self.assertEqual(initial["opacityLabel"], "45%")
        self.assertFalse(initial["hasModeSelect"],
                         "溢出模式下拉框必须删除，只保留平滑滚动")
        self.assertEqual(r["labelAfter"], "35%", "滑杆必须实时显示百分比")
        values = r["putBody"]["values"]
        self.assertEqual(values["subs_font_size"], 22)
        self.assertEqual(values["subs_font_size_fullscreen"], 32,
                         "预览与全屏字号必须分别提交")
        self.assertEqual(values["subs_bg_opacity"], 35)
        self.assertNotIn("subs_overflow", values,
                         "保存载荷不得再携带已删除的 subs_overflow")
        self.assertEqual(r["subs"], {"fontSize": 22, "fullscreenFontSize": 32,
                                     "bgOpacity": 35,
                                     "on": False, "defaultOn": False},
                         "保存后必须立即应用新的字幕外观")

    def test_subtitle_render_keeps_two_line_structure_and_applies_style(self):
        r = self.run_scenario("v2_subs_render_modes", self.config())
        plain = r["plain"]
        self.assertFalse(plain["hidden"])
        self.assertEqual(plain["hasTrans"], "0")
        self.assertEqual(plain["rows"], 1, "无译文时只有一个原文行组")
        self.assertFalse(plain["hasOverflowAttr"],
                         "字幕条不得再写 data-overflow 模式属性")
        self.assertIn("rgba(17,24,32,0.62", plain["background"],
                      "背景不透明度必须以内联 rgba 应用")
        self.assertEqual(plain["fontVar"], "15px",
                         "字号必须直接等于设置值，不再随画面高度缩放")
        self.assertEqual(plain["lineVar"], "23px")
        translated = r["translated"]
        self.assertEqual(translated["hasTrans"], "1")
        self.assertEqual(translated["rows"], 2, "有译文时必须是原文一行 + 译文一行")
        self.assertEqual(translated["src"], "这是一个很长很长的字幕内容" * 3)
        self.assertEqual(translated["trans"], "这是译文行")
        self.assertFalse(translated["hasTruncate"],
                         "截断省略已删除，不得再写 data-truncate")
        self.assertEqual(r["midTransform"], "translateX(-239px)",
                         "段中点按 smoothstep 曲线滚到约一半（停留段压缩了行程）")
        self.assertEqual(r["startTransform"], "translateX(0px)",
                         "段开始时必须从头显示")
        self.assertIn("rgba(17,24,32,0.3", r["background"])

    def test_save_settings_keeps_open_toggles_and_applies_live(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/videos/v1/translate", "responses": [
                {"needed": True, "detected": "en", "items": {}, "translating": False},
                {"needed": True, "detected": "en", "items": {}, "translating": False},
            ]},
            {"method": "POST", "url": "/api/videos/v1/translate", "response": {
                "translating": False, "detected": "en", "items": {"0": "译文"}}},
            {"method": "PUT", "url": "/api/settings", "response": {
                "asr_enabled": True, "ocr_enabled": True, "vision_enabled": False,
                "diarization_enabled": False}},
        ])
        r = self.run_scenario("v2_save_settings_keeps_open_player_toggles", cfg)
        self.assertEqual(r["before"]["subs"], "true")
        self.assertEqual(r["before"]["trans"], "true")
        self.assertEqual(r["after"]["subs"], "true",
                         "保存设置不得关闭用户手动打开的字幕")
        self.assertEqual(r["after"]["trans"], "true",
                         "保存设置不得关闭用户手动打开的译文")
        self.assertTrue(r["after"]["subsOn"])
        self.assertTrue(r["after"]["transOn"])
        self.assertFalse(r["afterStyle"]["hidden"])
        self.assertEqual(r["afterStyle"]["fontVar"], "22px",
                         "保存后字号必须立即应用到当前字幕")
        self.assertIn("rgba(17,24,32,0.3", r["afterStyle"]["background"],
                      "保存后背景不透明度必须立即应用")
        self.assertEqual(r["target"], "ja")
        self.assertNotIn("subs_overflow", r["putBody"]["values"],
                         "保存载荷不得携带已删除的 subs_overflow")
        self.assertGreaterEqual(r["items"], 1, "目标语言变更后必须重新取回译文")
        self.assertIn("GET /api/videos/v1/translate?target=ja", r["translateUrls"],
                      "目标语言变化后必须按新语言重新查询")
        self.assertTrue(any(url.startswith("POST /api/videos/v1/translate")
                            for url in r["translateUrls"]),
                        "目标语言变化后必须立即重新启动翻译")

    def test_save_settings_defaults_do_not_open_closed_translation(self):
        cfg = self.config(v2Routes=[
            {"method": "PUT", "url": "/api/settings", "response": {
                "asr_enabled": True, "ocr_enabled": True, "vision_enabled": False,
                "diarization_enabled": False}},
        ])
        r = self.run_scenario("v2_save_settings_keeps_closed_translation", cfg)
        self.assertEqual(r["before"], {"subs": "true", "trans": "false",
                                       "subsOn": True, "transOn": False})
        self.assertEqual(r["after"], {"subs": "true", "trans": "false",
                                      "subsOn": True, "transOn": False},
                         "默认开关只影响之后新打开的任务，不得改动当前开关")
        self.assertTrue(r["defaults"]["translate"])
        self.assertTrue(r["defaults"]["subs"])
        self.assertEqual(r["fontVar"], "20px", "字号必须实时应用")
        self.assertEqual(r["translateCalls"], 0,
                         "译文保持关闭时保存设置不得触发翻译请求")

    def test_subtitle_bar_spans_96_percent_of_the_picture(self):
        r = self.run_scenario("v2_subs_layout_geometry", self.config())
        wide, square = r["wide"], r["square"]
        self.assertFalse(wide["hidden"])
        self.assertEqual(wide["left"], "16px", "16:9 画面左侧留 2% 边距")
        self.assertEqual(wide["width"], "768px",
                         "字幕条宽度为实际画面宽度的 96%")
        self.assertEqual(wide["right"], "auto")
        self.assertEqual(wide["bottom"], "8px",
                         "预览窗口字幕贴近预览进度条")
        self.assertEqual(wide["fontVar"], "15px",
                         "预览窗口使用 preview 字号")
        self.assertEqual(square["left"], "112px",
                         "方画幅 letterbox 下按实际画面宽度居中再加 2% 边距")
        self.assertEqual(square["width"], "576px",
                         "letterbox 下字幕条跟随收窄后的实际画面宽度")
        self.assertLess(int(square["width"][:-2]), r["wrapWidth"],
                        "字幕条必须比播放器区域略短，而不是铺满")

    def test_fullscreen_subtitle_uses_standard_position_and_own_font_size(self):
        r = self.run_scenario("v2_subs_layout_geometry", self.config())
        fullscreen = r["fullscreen"]
        self.assertEqual(fullscreen["bottom"], "84px",
                         "全屏保持标准字幕位，避开控制条")
        self.assertEqual(fullscreen["fontVar"], "25px",
                         "全屏使用独立的全屏字幕字号")
        self.assertEqual(r["fullscreenCustom"]["bottom"], "84px")
        self.assertEqual(r["fullscreenCustom"]["fontVar"], "32px",
                         "全屏字号修改后必须实时重算")
        self.assertEqual(r["restored"]["bottom"], "8px",
                         "退出全屏后必须回到预览窗口字幕位")
        self.assertEqual(r["restored"]["fontVar"], "15px",
                         "退出全屏后必须恢复预览窗口字号")

    def test_subtitle_chunks_switch_in_place_and_freeze_on_pause(self):
        r = self.run_scenario("v2_subs_chunk_switch", self.config())
        self.assertEqual(r["hasTrans"], "1")
        self.assertEqual(r["planMode"], "chunks", "超速滚动必须降级为分段")
        self.assertEqual(len(r["planChunks"]), 4)
        self.assertEqual(r["first"]["text"], r["planChunks"][0])
        self.assertEqual(r["second"]["text"], r["planChunks"][1],
                         "1.5s 时必须切到第二块")
        self.assertEqual(r["third"]["text"], r["planChunks"][2],
                         "2.5s 时必须切到第三块")
        self.assertEqual(r["fourth"]["text"], r["planChunks"][3],
                         "3.5s 时必须切到第四块")
        self.assertTrue(r["second"]["sameNode"],
                        "切换块只能替换文本，不得重建字幕条 DOM")
        self.assertEqual(r["first"]["transform"], "",
                         "分段模式是静态块，不得残留位移")
        self.assertEqual(r["second"]["transform"], "")
        self.assertEqual(r["paused"]["text"], r["planChunks"][3],
                         "暂停时必须冻结在当前块")
        self.assertEqual(r["paused"]["pending"], 0, "暂停后不得保留动画帧")
        self.assertGreaterEqual(min(r["planDurations"]), 0.833 - 1e-9)

    def test_subtitle_raf_is_cancelled_on_app_shutdown(self):
        r = self.run_scenario("v2_subs_raf_shutdown", self.config())
        self.assertGreaterEqual(r["requested"], 1,
                                "滚动字幕可见时必须启动 requestAnimationFrame")
        self.assertEqual(r["pendingBefore"], 4242)
        self.assertFalse(r["paused"]["hidden"], "暂停时字幕应保留并冻结")
        self.assertEqual(r["paused"]["pending"], 0, "暂停后必须停止滚动动画")
        self.assertIn(4242, r["cancelled"])
        self.assertEqual(r["pendingAfter"], 0, "app_shutdown 必须取消字幕滚动动画")

    def test_floating_subtitles_follow_carousel_scope(self):
        r = self.run_scenario("v2_subs_scope_isolation", self.config())
        self.assertTrue(r["hasMotion"], "混合素材应渲染实况视频")
        self.assertEqual(r["counter"], "2/2", "应切到实况素材页")
        self.assertEqual(r["videoText"], "主视频字幕",
                         "主视频页只显示主视频字幕")
        self.assertEqual(r["liveText"], "实况字幕",
                         "实况页只能显示当前素材的字幕，不得串到主视频字幕")
        self.assertFalse(r["hidden"])

    def test_second_line_shows_next_segment_when_translation_is_missing(self):
        r = self.run_scenario("v2_subs_next_line_fallback", self.config())
        no_trans = r["noTrans"]
        self.assertFalse(no_trans["hidden"])
        self.assertEqual(no_trans["hasTrans"], "0")
        self.assertEqual(no_trans["hasNext"], "1")
        self.assertEqual(no_trans["rows"], 2, "无译文时也必须占满固定两行")
        self.assertEqual(no_trans["classes"],
                         ["subs-row subs-src", "subs-row subs-next"])
        self.assertEqual(no_trans["src"], "当前第一句")
        self.assertEqual(no_trans["next"], "下一句原文",
                         "无译文时第二行必须是下一句原文")
        self.assertIsNone(no_trans["trans"])

        with_trans = r["withTrans"]
        self.assertEqual(with_trans["hasTrans"], "1")
        self.assertEqual(with_trans["hasNext"], "0")
        self.assertEqual(with_trans["rows"], 2, "有译文时仍是原文一行 + 译文一行")
        self.assertEqual(with_trans["src"], "当前第一句")
        self.assertEqual(with_trans["trans"], "第一句译文")
        self.assertIsNone(with_trans["next"], "有译文时第二行只能放译文")

        missing = r["missingTrans"]
        self.assertEqual(missing["hasTrans"], "0")
        self.assertEqual(missing["hasNext"], "1")
        self.assertEqual(missing["next"], "下一句原文",
                         "当前段在 items 里没有译文时同样走下一句策略")

        for last in (r["lastNoNext"], r["lastNoNextOff"]):
            self.assertEqual(last["hasNext"], "0")
            self.assertEqual(last["rows"], 1, "没有下一句时回退到当前原文两行折行")
            self.assertEqual(last["src"], "最后一句原文")
            self.assertIsNone(last["next"])

        self.assertEqual(r["backToFirst"]["next"], "下一句原文",
                         "关闭译文后第二行必须实时切回下一句原文")

    def test_next_segment_line_respects_carousel_scope(self):
        r = self.run_scenario("v2_subs_next_line_scope", self.config())
        self.assertTrue(r["hasMotion"], "混合素材应渲染实况视频")
        self.assertEqual(r["counter"], "2/2", "应切到实况素材页")
        self.assertEqual(r["video"]["src"], "主视频一")
        self.assertEqual(r["video"]["next"], "主视频二",
                         "下一句必须与当前句同素材，不得串到实况字幕")
        self.assertEqual(r["video"]["rows"], 2)
        self.assertEqual(r["asset"]["src"], "实况一")
        self.assertEqual(r["asset"]["next"], "实况二",
                         "实况页的下一句也只能取当前素材")
        self.assertEqual(r["asset"]["rows"], 2)

    def test_next_line_scrolls_and_freezes_with_the_current_subtitle(self):
        r = self.run_scenario("v2_subs_next_line_scroll", self.config())
        start, mid = r["start"], r["mid"]
        paused, resumed = r["paused"], r["resumed"]
        self.assertEqual(r["planMode"], "chunks", "超速滚动必须降级为分段")
        self.assertEqual(start["rows"], 2)
        self.assertEqual(start["hasTrans"], "0")
        self.assertEqual(start["hasNext"], "1")
        self.assertEqual(start["src"], r["planSrcChunks"][0])
        self.assertEqual(start["next"], r["planNextChunks"][0])
        self.assertEqual(start["srcTransform"], "")
        self.assertEqual(start["nextTransform"], "")
        self.assertEqual(mid["src"], r["planSrcChunks"][r["midIndex"]])
        self.assertEqual(mid["next"], r["planNextChunks"][r["midIndex"]],
                         "第二行必须与第一行同步切块")
        self.assertNotEqual(mid["src"], start["src"], "播放推进必须切到下一块")
        self.assertEqual(paused["pending"], 0, "暂停后不得保留滚动动画")
        self.assertEqual(paused["src"], mid["src"], "暂停必须冻结当前块")
        self.assertEqual(paused["next"], mid["next"])
        self.assertNotEqual(resumed["pending"], 0, "继续播放必须恢复滚动动画")

    def test_job_rows_map_douyin_machine_codes_to_chinese(self):
        items = [
            {"id": "aaaa11112222", "title": "需要登录", "platform": "douyin",
             "status": "failed", "progress": 0, "duration": 0,
             "stage": "LOGIN_REQUIRED: 请在弹出的 Edge 窗口中完成抖音登录后重试",
             "error": "LOGIN_REQUIRED"},
            {"id": "bbbb11112222", "title": "需要验证码", "platform": "douyin",
             "status": "failed", "progress": 0, "duration": 0,
             "stage": "CAPTCHA_REQUIRED: 请完成验证码", "error": ""},
        ]
        r = self.run_scenario("v2_job_machine_codes", self.config(items=items))
        login = r["aaaa11112222"]["text"]
        captcha = r["bbbb11112222"]["text"]
        self.assertIn("需要登录抖音", login)
        self.assertIn("需要完成验证码", captcha)
        for text in (login, captcha,
                     r["aaaa11112222"]["title"], r["bbbb11112222"]["title"]):
            self.assertNotIn("LOGIN_REQUIRED", text)
            self.assertNotIn("CAPTCHA_REQUIRED", text)

    def test_summary_skipped_does_not_show_generating_or_keep_polling(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/videos/v1/summary",
             "response": {"status": "skipped", "error": "已关闭自动总结，可手动点击生成"}},
        ])
        r = self.run_scenario("v2_summary_skipped_stops", cfg)
        for key in ("afterEvent", "afterLoad"):
            snapshot = r[key]
            self.assertEqual(snapshot["phase"], "skipped")
            self.assertNotIn("生成中", snapshot["model"])
            self.assertIn("跳过", snapshot["body"])
            self.assertEqual(snapshot["pollTimers"], 0,
                             "skipped 后不得继续 3 秒轮询总结状态")

    def test_qa_send_recovers_after_switching_task_while_pending(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/videos/v1/qa", "response": {"messages": []}},
            {"method": "POST", "url": "/api/videos/v1/qa/stream", "pending": True},
        ])
        r = self.run_scenario("v2_qa_pending_switch_task", cfg)
        self.assertTrue(r["pendingDisabled"], "请求进行中发送按钮应禁用")
        self.assertFalse(r["afterDisabled"], "切换任务后必须恢复发送按钮")
        self.assertEqual(r["current"], "v2")

    def test_active_task_keeps_polling_when_filter_hides_it(self):
        r = self.run_scenario("v2_active_polling_survives_filter", self.config())
        self.assertFalse(r["before"], "只有终态任务时不应保留 2 秒轮询")
        self.assertTrue(r["after"], "筛选到已完成时，后台进行中任务仍必须轮询")
        self.assertEqual(r["visibleRows"], 1, "筛选只影响渲染")

    def test_terms_save_is_blocked_when_loading_failed(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/terms", "status": 500,
             "detail": "热词表读取失败（模拟）"},
        ])
        r = self.run_scenario("v2_terms_load_failure_no_overwrite", cfg)
        self.assertIn("加载失败", r["count"])
        self.assertEqual(r["putCount"], 0, "加载失败时禁止保存覆盖现有热词表")
        self.assertEqual(r["text"], "手工维护的词", "加载失败不得清空编辑框")
        self.assertIn("取消保存", r["toast"])

    def test_visual_search_without_start_does_not_fake_zero_timestamp(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/search", "response": {"items": [
                {"video_id": "v1", "src": "ocr", "start": None, "text": "没有定位的图片词"},
                {"video_id": "v2", "video_title": "另一个图片任务", "src": "ocr",
                 "start": None, "text": "图片里的词", "asset_index": 2,
                 "asset": {"index": 2, "label": "图2", "motion": "still"}},
            ]}},
        ])
        r = self.run_scenario("v2_search_null_start", cfg)
        self.assertTrue(r["exists"])
        plain, located = r["rows"]
        self.assertNotIn("00:00", plain["ts"])
        self.assertFalse(plain["hasTime"], "无定位也无时间的图片结果不得伪造时间跳转")
        self.assertIn("没有定位的图片词", plain["text"])
        self.assertNotIn("00:00", located["ts"])
        self.assertFalse(located["hasTime"], "图片素材结果不应输出伪造的时间跳转")
        self.assertEqual(located["assetIndex"], "2",
                         "跨任务图片结果也必须保留素材定位，切任务后可跳图")
        self.assertIn("图片里的词", located["text"])

    def test_app_token_is_sent_by_api_sse_and_upload(self):
        cfg = self.config(
            appConfig={"appToken": "test-token", "appTokenRequired": True},
            v2Routes=[
                {"method": "GET", "url": "/api/videos/v1/timeline", "response": {}},
                {"method": "POST", "url": "/api/uploads",
                 "response": {"path": "D:/tmp/a.txt"}},
            ])
        r = self.run_scenario("v2_app_token_headers", cfg)
        self.assertEqual(r["apiHeaders"].get("X-App-Token"), "test-token")
        self.assertIn("app_token=test-token", r["streamUrl"])
        self.assertIn("app_token=test-token", r["appEventUrl"])
        self.assertEqual(r["uploadHeaders"].get("X-App-Token"), "test-token")

    # ---------------- 抖音官方 CLI：作品发现通道 ----------------
    def _douyin_status(self, installed=True, logged_in=True, version="1.0.12", hint=""):
        return {
            "installed": installed, "logged_in": logged_in,
            "cli_version": version, "hint": hint,
        }

    def test_douyin_ready_lists_works_and_import_reuses_single_add_flow(self):
        works = {"items": [
            {"item_id": "7300000000000000001", "title": "第一条作品",
             "url": "https://www.douyin.com/video/7300000000000000001",
             "create_time": 1700000000},
            {"item_id": "7300000000000000002", "title": "",
             "url": "https://www.douyin.com/video/7300000000000000002",
             "create_time": 1700000100},
        ], "has_more": True}
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status()},
            {"method": "GET", "url": "/api/douyin/official/works", "response": works},
            {"method": "POST", "url": "/api/videos",
             "response": {"id": "new1", "reused": False}},
        ])
        r = self.run_scenario("v2_douyin_ready_lists_and_imports", cfg)
        self.assertIn("已就绪", r["ready"]["text"])
        self.assertIn("1.0.12", r["ready"]["text"])
        self.assertFalse(r["ready"]["actionsHidden"], "已登录后应显示作品/收藏按钮")
        self.assertTrue(r["ready"]["hasOwn"] and r["ready"]["hasFavorites"])
        self.assertEqual(r["rowCount"], 2)
        self.assertEqual(r["rowData"][0]["title"], "第一条作品")
        self.assertRegex(r["rowData"][0]["time"], r"\d{4}-\d{2}-\d{2}")
        self.assertEqual(r["rowData"][1]["title"], "未命名作品",
                         "标题缺失时应回退到可读占位")
        self.assertTrue(all(row["button"] == "导入" for row in r["rowData"]))
        self.assertIn("source=own", r["worksUrl"])
        self.assertIn("count=30", r["worksUrl"])
        self.assertEqual(r["posted"], 1, "导入必须复用单条创建流程且只提交一次")
        self.assertEqual(r["postedUrl"],
                         "https://www.douyin.com/video/7300000000000000001")
        self.assertTrue(r["urlErrorHidden"], "正常导入不得留下输入错误")

    def test_douyin_not_installed_shows_official_install_guidance(self):
        hint = ("未检测到抖音官方 CLI。请先安装 douyin-open-cli，"
                "安装后重新打开本页面。")
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status(installed=False, logged_in=False,
                                             version=None, hint=hint)},
        ])
        r = self.run_scenario("v2_douyin_status_states", cfg)
        self.assertIn("douyin-open-cli", r["text"])
        self.assertIn("安装", r["text"])
        self.assertTrue(r["actionsHidden"], "未安装时不得显示作品/收藏按钮")

    def test_douyin_not_logged_in_asks_for_auth_login(self):
        hint = "尚未登录。请在终端运行 douyin-open-cli auth login 扫码授权。"
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status(logged_in=False, hint=hint)},
        ])
        r = self.run_scenario("v2_douyin_status_states", cfg)
        self.assertIn("auth login", r["text"])
        self.assertIn("扫码", r["text"])
        self.assertTrue(r["actionsHidden"], "未登录时不得显示作品/收藏按钮")

    def test_douyin_works_show_loading_state_before_results(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status()},
            {"method": "GET", "url": "/api/douyin/official/works", "pending": True},
        ])
        r = self.run_scenario("v2_douyin_works_loading", cfg)
        self.assertEqual(r["items"], 0)
        self.assertIn("正在读取", r["text"])

    def test_douyin_empty_favorites_503_show_guidance_without_crash(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status()},
            {"method": "GET",
             "url": "/api/douyin/official/works?source=own&count=30",
             "response": {"items": [], "has_more": False}},
            {"method": "GET",
             "url": "/api/douyin/official/works?source=favorites&count=30",
             "status": 503,
             "detail": "抖音官方 CLI 暂时不可用"},
        ])
        r = self.run_scenario("v2_douyin_works_empty_and_503", cfg)
        self.assertEqual(r["empty"]["items"], 0)
        self.assertIn("暂无", r["empty"]["text"])
        self.assertEqual(r["failed"]["items"], 0)
        self.assertIn("暂时无法读取", r["failed"]["text"])
        self.assertIn("auth login", r["failed"]["text"],
                      "503 未带具体指引时也要给出扫码登录指引")
        self.assertFalse(r["actionsHidden"], "503 只降级列表，不隐藏重新检测入口")

    def test_douyin_checking_state_is_not_reported_as_not_installed(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": {"installed": False, "checking": True,
                          "logged_in": False, "cli_version": None,
                          "compatible": True, "hint": ""}},
        ])
        r = self.run_scenario("v2_douyin_status_states", cfg)
        self.assertIn("正在检查", r["text"])
        self.assertNotIn("未检测到", r["text"],
                         "受控更新替换文件瞬间不得误报未安装")
        self.assertTrue(r["actionsHidden"])

    def test_bili_checking_state_is_not_reported_as_not_logged_in(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/bili/status",
             "response": {"installed": True, "checking": True,
                          "logged_in": False, "cli_version": None,
                          "compatible": True, "hint": ""}},
        ])
        r = self.run_scenario("v2_bili_checking_state", cfg)
        self.assertIn("正在检查", r["text"])
        self.assertNotIn("尚未登录", r["text"])
        self.assertTrue(r["actionsHidden"])
        self.assertTrue(r["loginHidden"], "检查中不得提供登录入口")
        self.assertEqual(r["badge"], "检测中…")
        self.assertEqual(r["actionsText"], "",
                         "检查中不得提供安装/登录等会与探测竞争的入口")

    def test_douyin_status_failure_stays_inline_and_does_not_crash(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "status": 500, "detail": "状态读取失败（模拟）"},
        ])
        r = self.run_scenario("v2_douyin_status_failure", cfg)
        self.assertIn("无法读取", r["text"])
        self.assertIn("状态读取失败", r["text"])
        self.assertTrue(r["actionsHidden"])
        self.assertTrue(r["listExists"])

    def test_douyin_import_keeps_compliance_gate_on_409(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status()},
            {"method": "GET", "url": "/api/douyin/official/works",
             "response": {"items": [
                 {"item_id": "7300000000000000003", "title": "待确认作品",
                  "url": "https://www.douyin.com/video/7300000000000000003",
                  "create_time": 1700000200},
             ], "has_more": False}},
            {"method": "POST", "url": "/api/videos", "status": 409,
             "detail": "请先确认隐私与版权声明"},
        ])
        r = self.run_scenario("v2_douyin_import_keeps_compliance_gate", cfg)
        self.assertEqual(r["rowCount"], 1)
        self.assertFalse(r["errorHidden"], "409 应就地显示现有导入错误")
        self.assertIn("创建失败", r["errorText"])
        self.assertIn("请先确认隐私与版权声明", r["errorText"])
        self.assertEqual(r["posts"], 1)
        self.assertFalse(r["goDisabled"], "失败后导入按钮必须恢复可用")

    # ---------------- 抖音扫码登录 / 双 tab 分页 / 多选批量 ----------------
    def _douyin_items(self, count=10, start=1):
        rows = []
        for i in range(count):
            seq = start + i
            rows.append({
                "item_id": str(7300000000000000000 + seq),
                "title": "作品%d" % seq,
                "url": "https://www.douyin.com/video/%d" % (7300000000000000000 + seq),
                "create_time": 1700000000 + seq,
            })
        return rows

    def _future_iso(self, seconds=180):
        moment = datetime.now(timezone.utc) + timedelta(seconds=seconds)
        return moment.isoformat().replace("+00:00", "Z")

    def _qr(self, tag="AAAA", retry=2, expires=None):
        return {
            "state": "pending",
            "qr_data_url": "data:image/png;base64," + tag,
            "expires_at": expires or self._future_iso(),
            "retry_after_seconds": retry,
        }

    def test_douyin_login_qr_modal_polls_serially_then_loads_works(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             # 首屏一次、展开时并行刷新一次（均为未登录），登录成功后再刷新一次。
             "responses": [self._douyin_status(logged_in=False),
                           self._douyin_status(logged_in=False),
                           self._douyin_status(logged_in=True)]},
            {"method": "POST", "url": "/api/douyin/official/login/begin",
             "response": self._qr("AAAA", retry=2)},
            {"method": "GET", "url": "/api/douyin/official/login/complete",
             "responses": [{"state": "pending", "retry_after_seconds": 3},
                           {"state": "logged_in", "detail": ""}]},
            {"method": "GET", "url": "/api/douyin/official/works",
             "response": {"items": self._douyin_items(10), "has_more": False,
                          "next_max_time": None}},
        ])
        r = self.run_scenario("v2_douyin_login_qr_flow", cfg)
        begun = r["begun"]
        self.assertTrue(begun["open"], "未登录展开卡片必须自动弹出扫码模态框")
        self.assertTrue(str(begun["src"]).startswith("data:image/png;base64,"),
                        "二维码必须以内联 data URL 呈现")
        self.assertIn("扫一扫", begun["hint"])
        self.assertIn("二维码", begun["hint"])
        self.assertRegex(begun["countdown"], r"剩余\s*\d+\s*秒", "二维码必须显示有效期倒计时")
        self.assertEqual(begun["begins"], 1, "首次展开只自动请求一次二维码")
        self.assertIn(2000, begun["timers"], "轮询延迟必须使用 retry_after_seconds")
        self.assertIn("扫码", begun["status"])
        self.assertTrue(begun["tabsHidden"], "登录完成前不得展示作品/收藏 tab")
        self.assertTrue(begun["bodyHidden"])
        self.assertEqual(r["firstPoll"]["completes"], 1, "串行轮询一次只查一次登录状态")
        self.assertIn(3000, r["firstPoll"]["timers"],
                      "pending 时应按透传的 retry_after_seconds 继续轮询")
        self.assertTrue(r["firstPoll"]["open"], "等待期间模态框保持打开")
        done = r["done"]
        self.assertEqual(done["completes"], 2)
        self.assertFalse(done["open"], "登录成功后必须关闭扫码模态框")
        self.assertNotIn(3000, done["timers"], "登录成功后不得继续轮询")
        self.assertFalse(done["tabsHidden"], "登录成功后直接展示双 tab")
        self.assertFalse(done["bodyHidden"])
        self.assertEqual(done["rows"], 10, "登录成功应自动加载我的作品")
        self.assertEqual(done["titles"], ["作品1", "作品2"])
        own_works = [url for url in done["works"] if "source=own" in url]
        self.assertEqual(len(own_works), 1, "登录成功后应并行预取两个 tab")
        self.assertIn("count=30", own_works[0])
        self.assertTrue(any("source=favorites" in url for url in done["works"]),
                        "收藏 tab 应在同一批并行预取")
        self.assertEqual(done["selectedTab"], "true", "默认选中“我的作品”")
        self.assertIn("已就绪", done["status"])
        self.assertEqual(done["batchLabel"], "导入所选 (0)")

    def test_douyin_login_shows_immediate_loading_feedback(self):
        """扫码 begin 约耗时 10 秒：必须立即弹窗并显示加载指示，不能让用户干等。"""
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status(logged_in=False)},
            {"method": "POST", "url": "/api/douyin/official/login/begin",
             "pending": True},
        ])
        r = self.run_scenario("v2_douyin_login_immediate_loading", cfg)
        self.assertEqual(r["begins"], 1)
        self.assertIs(r.get("open"), True, "发起扫码后必须立即弹出模态框，不能等二维码返回才弹")
        self.assertIs(r.get("loadingHidden"), False, "二维码返回前必须显示加载指示")
        self.assertIn("获取", r.get("loadingText") or "")
        self.assertFalse(str(r.get("src") or "").startswith("data:image"),
                         "加载中不得残留旧二维码")

    def test_douyin_login_expired_shows_retry_and_reuses_begin(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status(logged_in=False)},
            {"method": "POST", "url": "/api/douyin/official/login/begin",
             "responses": [self._qr("AAAA", retry=2), self._qr("BBBB", retry=2)]},
            {"method": "GET", "url": "/api/douyin/official/login/complete",
             "responses": [{"state": "expired", "detail": "二维码已过期，请重新获取。"}]},
        ])
        r = self.run_scenario("v2_douyin_login_expired_retry", cfg)
        expired = r["expired"]
        self.assertTrue(expired["open"])
        self.assertFalse(expired["errorHidden"])
        self.assertIn("过期", expired["error"])
        self.assertFalse(expired["retryHidden"], "过期后必须给出“重新获取二维码”")
        self.assertNotIn(2000, expired["timers"], "过期后停止轮询")
        self.assertIn("过期", expired["countdown"])
        self.assertIn("过期", expired["status"])
        self.assertEqual(expired["completed"], 1)
        retried = r["retried"]
        self.assertTrue(retried["open"])
        self.assertTrue(retried["src"].endswith("BBBB"), "重试必须换成新的二维码")
        self.assertTrue(retried["retryHidden"])
        self.assertTrue(retried["errorHidden"])
        self.assertEqual(retried["begins"], 2)
        self.assertIn(2000, retried["timers"], "重试后重新开始串行轮询")

    def test_douyin_login_cancel_and_task_switch_stop_polling(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status(logged_in=False)},
            {"method": "POST", "url": "/api/douyin/official/login/begin",
             "response": self._qr("AAAA", retry=7)},
            {"method": "GET", "url": "/api/douyin/official/login/complete",
             "response": {"state": "pending", "retry_after_seconds": 7}},
        ])
        r = self.run_scenario("v2_douyin_login_cancel_and_task_switch", cfg)
        self.assertTrue(r["opened"]["open"])
        self.assertIn(7000, r["opened"]["timers"])
        self.assertTrue(r["opened"]["loginHidden"], "等待扫码时不再重复显示登录按钮")
        cancelled = r["cancelled"]
        self.assertFalse(cancelled["open"], "取消必须关闭模态框")
        self.assertNotIn(7000, cancelled["timers"], "取消必须清除轮询定时器")
        self.assertEqual(cancelled["completes"], 0, "取消后不得再查询登录状态")
        self.assertIn("取消", cancelled["status"])
        self.assertFalse(cancelled["loginHidden"], "取消后仍可手动扫码登录")
        reopened = r["reopened"]
        self.assertTrue(reopened["open"])
        self.assertIn(7000, reopened["timers"])
        self.assertEqual(reopened["begins"], 2)
        switched = r["switched"]
        self.assertFalse(switched["open"], "切换任务必须清理扫码模态框")
        self.assertNotIn(7000, switched["timers"], "切换任务必须停掉登录轮询")
        self.assertEqual(switched["completes"], 0)

    def test_douyin_works_paginate_with_next_max_time(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status()},
            {"method": "GET",
             "url": "/api/douyin/official/works?source=own&count=30",
             "response": {"items": self._douyin_items(10), "has_more": True,
                          "next_max_time": 1666000000000}},
            {"method": "GET",
             "url": ("/api/douyin/official/works?source=own&count=30"
                     "&max_time=1666000000000"),
             "response": {"items": self._douyin_items(2, start=11),
                          "has_more": False, "next_max_time": None}},
            {"method": "GET",
             "url": "/api/douyin/official/works?source=favorites&count=30",
             "response": {"items": [], "has_more": False,
                          "next_max_time": None}},
        ])
        r = self.run_scenario("v2_douyin_works_pagination", cfg)
        first = r["first"]
        self.assertEqual(first["rows"], 10, "首屏按接口返回条数渲染")
        self.assertFalse(first["moreHidden"], "还有更多时必须显示“加载更多”")
        self.assertEqual(first["moreText"], "加载更多")
        self.assertTrue(first["endHidden"], "还有更多时不得显示“已全部加载”")
        self.assertEqual(r["rows"], 12, "加载更多必须追加而不是替换")
        self.assertEqual(r["titles"], ["作品11", "作品12"])
        self.assertEqual(r["indexes"], ["10", "11"], "追加条目索引必须连续")
        self.assertTrue(r["moreHidden"], "没有更多时隐藏“加载更多”")
        self.assertFalse(r["endHidden"])
        self.assertEqual(r["endText"], "已全部加载")
        self.assertEqual(r["selected"], [False, False], "新追加条目默认不选中")
        self.assertIn("source=own", r["urls"][-1])
        self.assertIn("count=30", r["urls"][-1])
        self.assertIn("max_time=1666000000000", r["urls"][-1],
                      "加载更多必须带上一页的 next_max_time 游标")

    def test_douyin_multi_select_import_marks_failures_and_continues(self):
        items = self._douyin_items(3)
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status()},
            {"method": "GET", "url": "/api/douyin/official/works",
             "response": {"items": items, "has_more": False, "next_max_time": None}},
            {"method": "POST", "url": "/api/videos",
             "responses": [{"status": 409, "detail": "请先确认隐私与版权声明"},
                           {"id": "n3", "reused": False}]},
        ])
        r = self.run_scenario("v2_douyin_batch_import_selected", cfg)
        self.assertEqual(r["label0"], "导入所选 (0)")
        self.assertEqual(r["picked"]["label"], "导入所选 (2)", "勾选后按钮必须显示数量")
        self.assertFalse(r["picked"]["disabled"])
        self.assertTrue(r["picked"]["selectedClass"], "选中条目必须有高亮状态")
        self.assertFalse(r["picked"]["unselectedClass"])
        self.assertEqual(r["all"]["label"], "导入所选 (3)")
        self.assertEqual(r["all"]["pressed"], "true")
        self.assertTrue(r["all"]["checked"], "全选必须勾选当前页全部条目")
        self.assertEqual(r["cleared"]["label"], "导入所选 (0)")
        self.assertEqual(r["cleared"]["checked"], 0, "再次点击全选必须取消选择")
        self.assertEqual(r["posts"], [
            "https://www.douyin.com/video/7300000000000000001",
            "https://www.douyin.com/video/7300000000000000003",
        ], "批量导入必须逐条走现有单条添加流程")
        self.assertIn("导入完成", r["progress"])
        self.assertIn("成功 1", r["progress"])
        self.assertIn("失败 1", r["progress"])
        self.assertFalse(r["progressHidden"])
        self.assertTrue(r["states"][0]["failed"], "失败条目必须标红")
        self.assertEqual(r["states"][0]["note"], "导入失败")
        self.assertEqual(r["states"][1], {"failed": False, "state": "", "note": ""},
                         "未选中的条目不得被标记")
        self.assertEqual(r["states"][2], {"failed": False, "state": "ok", "note": "已导入"},
                         "一条失败不得中断后续条目")
        self.assertEqual(r["batchLabel"], "导入所选 (1)", "失败条目保留选中便于重试")
        self.assertFalse(r["batchDisabled"])

    def test_douyin_batch_import_reports_progress_while_running(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status()},
            {"method": "GET", "url": "/api/douyin/official/works",
             "response": {"items": self._douyin_items(3), "has_more": False,
                          "next_max_time": None}},
            {"method": "POST", "url": "/api/videos",
             "responses": [{"id": "n1", "reused": False}, {"pending": True}]},
        ])
        r = self.run_scenario("v2_douyin_batch_progress", cfg)
        self.assertIn("正在导入 2/3", r["progress"], "批量导入必须显示逐条进度")
        self.assertEqual(r["posts"], 2)
        self.assertEqual(r["notes"][0], "已导入")
        self.assertEqual(r["notes"][1], "", "在途条目尚未有结论")
        self.assertTrue(r["batchDisabled"], "批量导入期间按钮必须禁用")

    # ---------------- CLI 发现作业：1s 轮询、缓存、清理 ----------------
    def _cli_updates(self, douyin=None, bili=None):
        base = {
            "douyin": {
                "installed": True, "version": "1.0.12", "latest": "1.0.12",
                "update_available": False, "compatible": True,
                "install_url": ("https://lf-aihub.douyinpic.com/obj/developer/"
                                "douyin-open-cli/douyin-open-cli-installation-guide.md"),
            },
            "bili": {
                "installed": True, "version": "1.0.4", "latest": "1.0.4",
                "update_available": False, "compatible": True,
                "install_url": "https://github.com/qwerprog/bili-tools/releases/latest",
            },
        }
        base["douyin"].update(douyin or {})
        base["bili"].update(bili or {})
        return {"checked_at": "2026-12-05T00:00:00Z", **base}

    def _bili_items(self, count=2, start=1):
        rows = []
        for i in range(count):
            seq = start + i
            rows.append({
                "bvid": "BV1xx411c7m%d" % seq,
                "title": "B站视频%d" % seq,
                "url": "https://www.bilibili.com/video/BV1xx411c7m%d" % seq,
                "author": "UP主%d" % seq,
                "duration": 60 + seq,
                "pubdate": 1700000000 + seq,
            })
        return rows

    def test_douyin_jobs_show_running_elapsed_then_render_and_cache(self):
        own = self._douyin_items(2)
        favorites = self._douyin_items(2, start=4)
        r = self.run_scenario(
            "v2_cli_jobs_progress_and_cache",
            self.config(v2Routes=[
                {"method": "GET", "url": "/api/douyin/official/status",
                 "response": self._douyin_status()},
            ], v2Jobs=[
                {"platform": "douyin", "source": "own", "states": [
                    {"state": "running", "progress": 20, "stage": "设备同步",
                     "elapsed_seconds": 7},
                    {"state": "done", "result": {"items": own, "has_more": False,
                                                "next_max_time": None,
                                                "from_cache": False}},
                ]},
                {"platform": "douyin", "source": "favorites", "states": [
                    {"state": "running", "progress": 40},
                    {"state": "done", "result": {"items": favorites,
                                                "has_more": False,
                                                "next_max_time": None,
                                                "from_cache": True}},
                ]},
            ]))
        starting = r["starting"]
        self.assertEqual(starting["posts"], 2, "两个 tab 必须同时提交作业，而不是串行等待")
        self.assertEqual([body.get("platform") for body in starting["bodies"]],
                         ["douyin", "douyin"])
        self.assertEqual([body.get("action") for body in starting["bodies"]],
                         ["works", "works"])
        self.assertEqual(sorted(body.get("source") for body in starting["bodies"]),
                         ["favorites", "own"])
        self.assertTrue(all(body.get("count") == 30 for body in starting["bodies"]),
                        "作业请求必须沿用每页 30 条")
        self.assertRegex(starting["text"], r"正在读取作品…（已用 \d+ 秒）")
        running = r["running"]
        self.assertIn("正在读取作品", running["text"])
        self.assertIn("设备同步", running["text"], "running 状态必须透传可读阶段")
        self.assertRegex(running["text"], r"已用 \d+ 秒")
        self.assertIn("已用 7 秒", running["text"],
                      "有服务端 elapsed_seconds 时应以其为准")
        self.assertEqual(running["gets"], 2, "作业提交后必须每秒轮询一次")
        self.assertEqual(running["rows"], 0, "running 状态不得提前渲染半成品")
        self.assertIn(1000, running["timers"], "轮询间隔必须是 1 秒")
        done = r["done"]
        self.assertEqual(done["rows"], 2)
        self.assertEqual(done["titles"], ["作品1", "作品2"])
        self.assertNotIn(1000, done["timers"], "终态必须停止轮询")
        cached = r["cached"]
        self.assertEqual(cached["posts"], 0, "120 秒内切回已预取的 tab 不得重复请求")
        self.assertEqual(cached["rows"], 2)
        self.assertEqual(cached["titles"], ["作品4", "作品5"])
        self.assertEqual(cached["selected"], "true")
        self.assertEqual(cached["fromCache"], "1",
                         "缓存命中必须消费后端 from_cache 并标记当前列表")

    def test_douyin_card_open_starts_status_and_works_in_parallel(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "pending": True},
        ], v2Jobs=[
            {"platform": "douyin", "source": "own", "states": [
                {"state": "running", "stage": "设备同步"}]},
            {"platform": "douyin", "source": "favorites", "states": [
                {"state": "running", "stage": "设备同步"}]},
        ])
        r = self.run_scenario("v2_douyin_open_parallel", cfg)
        self.assertEqual(r["postsBefore"], 0)
        self.assertEqual(r["posts"], 2,
                         "状态请求尚未返回时必须已提交两个作品作业")
        self.assertEqual(sorted(body.get("source") for body in r["bodies"]),
                         ["favorites", "own"])
        self.assertTrue(all(body.get("action") == "works"
                            for body in r["bodies"]))
        self.assertEqual(r["statusAfter"], r["statusBefore"],
                         "状态请求仍在途，不得为等它而推迟作品作业")
        self.assertIn("正在检查", r["statusText"])
        self.assertTrue(r["tabsHidden"],
                        "状态未确认前不得展示作品/收藏 tab")

    def test_douyin_card_open_refreshes_status_with_works_in_parallel(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status()},
        ], v2Jobs=[
            {"platform": "douyin", "source": "own", "states": [
                {"state": "running"}]},
            {"platform": "douyin", "source": "favorites", "states": [
                {"state": "running"}]},
        ])
        r = self.run_scenario("v2_douyin_open_parallel", cfg)
        self.assertEqual(r["postsBefore"], 0)
        self.assertEqual(r["posts"], 2, "展开即提交两个作品作业")
        self.assertEqual(r["statusAfter"], r["statusBefore"] + 1,
                         "展开时必须发起一次状态刷新")
        self.assertFalse(r["tabsHidden"], "状态确认已登录后展示双 tab")

    def test_douyin_card_open_logged_out_keeps_login_modal_with_parallel_jobs(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status(logged_in=False)},
            {"method": "POST", "url": "/api/douyin/official/login/begin",
             "response": self._qr("AAAA", retry=2)},
        ], v2Jobs=[
            {"platform": "douyin", "source": "own", "states": [
                {"state": "error", "error": "抖音官方 CLI 尚未登录"}]},
            {"platform": "douyin", "source": "favorites", "states": [
                {"state": "error", "error": "抖音官方 CLI 尚未登录"}]},
        ])
        r = self.run_scenario("v2_douyin_open_parallel", cfg)
        self.assertEqual(r["posts"], 2, "作品作业与状态请求并行提交")
        self.assertTrue(r["loginOpen"], "未登录时仍必须弹出扫码登录模态框")
        self.assertEqual(r["loginBegins"], 1)

    def test_douyin_job_error_is_shown_inline_with_actionable_guidance(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status()},
        ], v2Jobs=[
            {"platform": "douyin", "source": "own", "states": [
                {"state": "error", "error": "抖音官方 CLI 暂时不可用"},
            ]},
            {"platform": "douyin", "source": "favorites", "states": [
                {"state": "done", "result": {"items": [], "has_more": False,
                                            "next_max_time": None}},
            ]},
        ])
        r = self.run_scenario("v2_cli_jobs_error", cfg)
        self.assertIn("抖音官方 CLI 暂时不可用", r["text"])
        self.assertIn("auth login", r["text"], "作业失败也要给出可操作的登录指引")
        self.assertIn("error", r["className"])
        self.assertEqual(r["gets"], 2)

    def test_job_post_cache_hit_renders_immediately_without_polling(self):
        own = self._douyin_items(2)
        favorites = self._douyin_items(1, start=5)
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status()},
        ], v2Jobs=[
            {"platform": "douyin", "source": "own", "immediate": {
                "state": "done", "result": {"items": own, "has_more": False,
                                            "next_max_time": None,
                                            "from_cache": True}}},
            {"platform": "douyin", "source": "favorites", "immediate": {
                "state": "done", "result": {"items": favorites,
                                            "has_more": False,
                                            "next_max_time": None,
                                            "from_cache": True}}},
        ])
        r = self.run_scenario("v2_cli_jobs_immediate_cache", cfg)
        self.assertEqual(r["posts"], 2, "两个 tab 仍要并行提交作业")
        self.assertEqual(r["gets"], 0, "POST 已返回 done 快照时不得再轮询")
        self.assertNotIn(1000, r["timers"], "缓存命中不得留下轮询定时器")
        self.assertEqual(r["rows"], 2)
        self.assertEqual(r["titles"], ["作品1", "作品2"])
        self.assertEqual(r["fromCache"], "1")

    def test_douyin_job_pagination_uses_next_max_time(self):
        first_page = self._douyin_items(2)
        second_page = self._douyin_items(1, start=11)
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status()},
        ], v2Jobs=[
            {"platform": "douyin", "source": "own", "states": [
                {"state": "done", "result": {"items": first_page, "has_more": True,
                                            "next_max_time": 1666000000000}},
            ]},
            {"platform": "douyin", "source": "favorites", "states": [
                {"state": "done", "result": {"items": [], "has_more": False,
                                            "next_max_time": None}},
            ]},
            {"platform": "douyin", "source": "own", "max_time": 1666000000000,
             "states": [
                 {"state": "running"},
                 {"state": "done", "result": {"items": second_page,
                                             "has_more": False,
                                             "next_max_time": None}},
             ]},
        ])
        r = self.run_scenario("v2_cli_jobs_pagination", cfg)
        self.assertEqual(r["first"]["rows"], 2)
        self.assertFalse(r["first"]["moreHidden"])
        self.assertIn("max_time", [key for body in r["bodies"] for key in body])
        self.assertEqual(r["pending"]["label"], "正在加载…")
        self.assertEqual(r["rows"], 3, "加载更多必须追加而不是替换")
        self.assertEqual(r["titles"], ["作品1", "作品2", "作品11"])
        self.assertTrue(any(body.get("max_time") == 1666000000000 for body in r["bodies"]),
                        "加载更多必须把 next_max_time 作为游标传给作业端点")
        self.assertTrue(r["moreHidden"])
        self.assertFalse(r["endHidden"])

    def test_cli_job_polling_stops_on_task_switch_and_app_shutdown(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status()},
        ], v2Jobs=[
            {"platform": "douyin", "source": "own", "reuse": True,
             "states": [{"state": "running"}]},
            {"platform": "douyin", "source": "favorites", "reuse": True,
             "states": [{"state": "running"}]},
        ])
        r = self.run_scenario("v2_cli_jobs_cleanup", cfg)
        self.assertIn(1000, r["before"]["timers"])
        self.assertGreaterEqual(r["before"]["gets"], 2)
        self.assertEqual(r["switched"]["gets"], r["before"]["gets"],
                         "切换任务后必须先取消，不得在 select 过程中继续查询")
        self.assertEqual(r["afterSwitch"]["gets"], r["before"]["gets"],
                         "切换任务后残留的轮询必须全部停下")
        self.assertNotIn(1000, r["switched"]["timers"])
        self.assertGreaterEqual(r["beforeShutdown"]["gets"], r["before"]["gets"] + 2,
                                "返回发现卡片后应能重新创建作业")
        self.assertIn(1000, r["beforeShutdown"]["timers"])
        self.assertEqual(r["afterShutdown"]["gets"], r["beforeShutdown"]["gets"],
                         "服务退出终态页不得继续轮询作业")
        self.assertTrue(r["terminal"])

    def test_export_menu_closes_after_hover_intent_and_keeps_keyboard_paths(self):
        r = self.run_scenario("v2_export_menu_hover_intent")
        self.assertFalse(r["opened"]["hidden"])
        self.assertEqual(r["opened"]["expanded"], "true")
        self.assertFalse(r["armed"]["hidden"], "mouseleave 后必须留出 hover-intent 宽限期")
        self.assertIn(200, r["armed"]["timers"], "hover-intent 约 200ms")
        self.assertTrue(r["leftMenu"]["hidden"], "鼠标移出菜单后应自动收起")
        self.assertEqual(r["leftMenu"]["expanded"], "false")
        self.assertNotIn(200, r["leftMenu"]["timers"], "收起后不得残留关闭计时器")
        self.assertFalse(r["movedToButton"]["hidden"], "移回按钮必须取消关闭计时")
        self.assertFalse(r["movedIntoMenu"]["hidden"], "移入菜单必须取消关闭计时")
        self.assertTrue(r["leftBoth"]["hidden"], "按钮与菜单都移出后仍需收起")
        self.assertTrue(r["outsideClick"]["hidden"], "外侧点击关闭必须保留")
        self.assertTrue(r["escaped"]["hidden"], "Esc 关闭必须保留")
        self.assertEqual(r["escaped"]["expanded"], "false")

    def test_bili_discovery_uses_own_jobs_only(self):
        own_first = self._bili_items(2)
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/bili/status",
             "response": {"installed": True, "logged_in": True,
                          "cli_version": "1.0.4", "account_id": "42",
                          "compatible": True, "hint": ""}},
            {"method": "POST", "url": "/api/videos",
             "response": {"id": "new1", "reused": False}},
        ], v2Jobs=[
            {"platform": "bili", "action": "own", "source": "own",
             "states": [
                 {"state": "running"},
                 {"state": "done", "result": {"items": own_first,
                                             "has_more": False,
                                             "next_page": None,
                                             "total": 2}},
             ]},
        ])
        r = self.run_scenario("v2_bili_discovery_jobs", cfg)
        self.assertEqual(r["starting"]["sources"], ["own"],
                         "展开 B站卡片只预取我的作品")
        self.assertEqual(r["starting"]["tabs"], ["我的作品", "我的收藏"],
                         "两平台 tab 文案必须完全统一")
        self.assertFalse(r["starting"]["historyTab"],
                         "B站“观看历史”tab 必须从面板删除")
        self.assertFalse(r["starting"]["actionsHidden"])
        self.assertIn("正在读取", r["starting"]["text"])
        self.assertEqual(r["done"]["rows"], 2)
        self.assertEqual(r["done"]["titles"], ["B站视频1", "B站视频2"])
        self.assertFalse(r["laterExists"],
                         "B站“稍后再看”tab 必须从面板删除")
        self.assertEqual(r["done"]["links"], [
            {"tag": "A", "href": "https://www.bilibili.com/video/BV1xx411c7m1",
             "target": "_blank", "rel": "noopener noreferrer"},
            {"tag": "A", "href": "https://www.bilibili.com/video/BV1xx411c7m2",
             "target": "_blank", "rel": "noopener noreferrer"},
        ], "B站条目标题必须渲染为新窗口打开的原始链接")
        self.assertEqual(r["own"]["rows"], 2, "我的作品 tab 仍复用预取缓存")
        self.assertEqual(r["own"]["titles"], ["B站视频1", "B站视频2"])
        self.assertEqual(r["own"]["selected"], "true")
        self.assertFalse(r["own"]["endHidden"])
        self.assertEqual(r["own"]["endText"], "已全部加载")
        self.assertEqual(r["posts"], ["https://www.bilibili.com/video/BV1xx411c7m1"],
                         "B站发现列表必须复用单条导入流程")
        self.assertIn("导入完成", r["progress"])
        self.assertFalse(any(body.get("max_time") for body in r["starting"]["posts"]),
                         "B站作业不得发送只属于抖音的 max_time 游标")
        self.assertTrue(all(body.get("action") == "own"
                            for body in r["starting"]["posts"]),
                        "我的作品 tab 必须提交 action=own 作业")
        self.assertTrue(all(body.get("page") == 1 and
                            body.get("page_size") for body in r["starting"]["posts"]),
                        "我的作品作业必须携带 page/page_size")

    def test_bili_own_tab_paginates_with_next_page(self):
        first_page = self._bili_items(2)
        second_page = self._bili_items(1, start=11)
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/bili/status",
             "response": {"installed": True, "logged_in": True,
                          "cli_version": "1.0.4", "account_id": "42",
                          "compatible": True, "hint": ""}},
        ], v2Jobs=[
            {"platform": "bili", "action": "own", "source": "own",
             "page": 1, "page_size": 20, "immediate": {
                 "state": "done", "result": {
                     "page": 1, "page_size": 20, "items": first_page,
                     "has_more": True, "next_page": 2, "total": 3,
                     "from_cache": False}}},
            {"platform": "bili", "action": "own", "source": "own",
             "page": 2, "page_size": 20, "states": [
                 {"state": "running"},
                 {"state": "done", "result": {
                     "page": 2, "page_size": 20, "items": second_page,
                     "has_more": False, "next_page": None, "total": 3,
                     "from_cache": False}}]},
        ])
        r = self.run_scenario("v2_bili_own_pagination", cfg)
        self.assertEqual(r["first"]["rows"], 2)
        self.assertEqual(r["first"]["titles"], ["B站视频1", "B站视频2"])
        self.assertFalse(r["first"]["moreHidden"], "还有下一页时必须显示加载更多")
        self.assertTrue(r["first"]["endHidden"], "还有下一页时不得显示已全部加载")
        self.assertEqual(r["first"]["posts"], [{
            "platform": "bili", "action": "own", "source": "own",
            "page": 1, "page_size": 20}])
        self.assertEqual(r["pending"]["label"], "正在加载…")
        self.assertTrue(r["pending"]["disabled"])
        self.assertFalse(r["pending"]["hidden"])
        self.assertEqual(r["rows"], 3, "加载更多必须追加而不是替换")
        self.assertEqual(r["titles"], ["B站视频1", "B站视频2", "B站视频11"])
        self.assertEqual(r["posts"][-1], {
            "platform": "bili", "action": "own", "source": "own",
            "page": 2, "page_size": 20}, "下一页必须透传 next_page")
        self.assertTrue(r["moreHidden"])
        self.assertFalse(r["endHidden"])
        self.assertEqual(r["endText"], "已全部加载")

    def test_bili_favorites_folder_select_pagination_and_batch_import(self):
        first_page = self._bili_items(2)
        second_page = self._bili_items(1, start=11)
        other_folder = self._bili_items(2, start=21)
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/bili/status",
             "response": {"installed": True, "logged_in": True,
                          "cli_version": "1.0.4", "account_id": "42",
                          "compatible": True, "hint": ""}},
            {"method": "GET", "url": "/api/bili/folders",
             "response": {"items": [
                 {"media_id": "111", "title": "默认收藏夹", "count": 3},
                 {"media_id": "222", "title": "学习收藏", "count": 1},
             ]}},
            {"method": "POST", "url": "/api/videos", "responses": [
                {"id": "new1", "reused": False},
                {"status": 409, "detail": "该链接已在任务列表中"},
            ]},
        ], v2Jobs=[
            {"platform": "bili", "action": "own", "source": "own",
             "immediate": {
                 "state": "done", "result": {"items": self._bili_items(2),
                                             "has_more": False,
                                             "next_page": None,
                                             "total": 2}}},
            {"platform": "bili", "action": "fav", "source": "fav",
             "media_id": "111", "page": 1, "page_size": 20, "immediate": {
                 "state": "done", "result": {
                     "media_id": "111", "page": 1, "items": first_page,
                     "has_more": True, "next_page": 2, "from_cache": False}}},
            {"platform": "bili", "action": "fav", "source": "fav",
             "media_id": "111", "page": 2, "page_size": 20, "states": [
                 {"state": "running"},
                 {"state": "done", "result": {
                     "media_id": "111", "page": 2, "items": second_page,
                     "has_more": False, "next_page": None,
                     "from_cache": False}}]},
            {"platform": "bili", "action": "fav", "source": "fav",
             "media_id": "222", "page": 1, "page_size": 20, "immediate": {
                 "state": "done", "result": {
                     "media_id": "222", "page": 1, "items": other_folder,
                     "has_more": False, "next_page": None,
                     "from_cache": False}}},
        ])
        r = self.run_scenario("v2_bili_fav_jobs", cfg)
        first = r["first"]
        self.assertEqual(first["folderCalls"], 1, "收藏 tab 必须读取一次收藏夹列表")
        self.assertEqual(first["options"],
                         ["默认收藏夹（3）", "学习收藏（1）"],
                         "下拉必须显示标题与数量")
        self.assertEqual(first["value"], "111", "默认选中第一个收藏夹")
        self.assertFalse(first["folderBarHidden"])
        self.assertEqual(len(first["posts"]), 1)
        self.assertEqual(first["posts"][0], {
            "platform": "bili", "action": "fav", "source": "fav",
            "media_id": "111", "page": 1, "page_size": 20})
        self.assertEqual(first["rows"], 2)
        self.assertEqual(first["titles"], ["B站视频1", "B站视频2"])
        self.assertEqual([link["href"] for link in first["links"]], [
            "https://www.bilibili.com/video/BV1xx411c7m1",
            "https://www.bilibili.com/video/BV1xx411c7m2",
        ], "收藏 tab 条目同样要能点击原标题链接")
        for link in first["links"]:
            self.assertEqual(link["target"], "_blank")
            self.assertEqual(link["rel"], "noopener noreferrer")
        self.assertFalse(first["moreHidden"], "还有下一页时必须显示加载更多")
        self.assertTrue(first["endHidden"], "还有下一页时不得显示已全部加载")
        self.assertEqual(r["pending"]["label"], "正在加载…")
        self.assertTrue(r["pending"]["disabled"])
        self.assertFalse(r["pending"]["hidden"])
        appended = r["appended"]
        self.assertEqual(appended["rows"], 3, "加载更多必须追加而不是替换")
        self.assertEqual(appended["titles"],
                         ["B站视频1", "B站视频2", "B站视频11"])
        self.assertEqual(appended["posts"][-1], {
            "platform": "bili", "action": "fav", "source": "fav",
            "media_id": "111", "page": 2, "page_size": 20})
        self.assertTrue(appended["moreHidden"])
        self.assertFalse(appended["endHidden"])
        self.assertEqual(appended["endText"], "已全部加载")
        imported = r["imported"]
        self.assertEqual(imported["posts"], [
            "https://www.bilibili.com/video/BV1xx411c7m1",
            "https://www.bilibili.com/video/BV1xx411c7m2",
        ], "收藏夹多选必须复用现有单条导入流程")
        self.assertIn("成功 1 条", imported["progress"])
        self.assertIn("失败 1 条", imported["progress"], "409 必须计入失败")
        self.assertEqual(imported["failed"], 1)
        self.assertIn("已导入", imported["notes"])
        self.assertIn("导入失败", imported["notes"])
        switched = r["switched"]
        self.assertEqual(switched["value"], "222")
        self.assertEqual(switched["rows"], 2, "切换收藏夹必须重置列表与分页")
        self.assertEqual(switched["titles"], ["B站视频21", "B站视频22"])
        self.assertEqual(switched["posts"]["media_id"], "222")
        self.assertEqual(switched["posts"]["page"], 1)
        self.assertEqual(switched["checked"], 0, "切换收藏夹必须清空勾选")
        self.assertTrue(switched["moreHidden"])
        self.assertFalse(switched["endHidden"])
        self.assertEqual(switched["endText"], "已全部加载")
        self.assertTrue(r["back"]["folderBarHidden"],
                        "切回我的作品必须收起收藏夹下拉")
        self.assertEqual(r["back"]["selected"], "true")
        self.assertEqual(r["back"]["rows"], 2,
                         "切回我的作品必须复用已预取的作品列表")

    def test_bili_account_prefers_display_account_nickname(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/bili/status",
             "response": {"installed": True, "logged_in": True,
                          "cli_version": "1.0.4", "account_id": "1876543210987654321",
                          "display_account": "哔哩小明",
                          "compatible": True, "hint": ""}},
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status()},
        ])
        r = self.run_scenario("v2_account_display_labels", cfg)
        self.assertIn("哔哩小明", r["bili"]["text"])
        self.assertNotIn("UID", r["bili"]["text"],
                         "后端给出真实昵称时必须直接显示昵称")
        self.assertIn("1876543210987654321", r["bili"]["title"])

    def test_one_click_install_keeps_settings_open_even_when_target_is_rebuilt(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/system/cli-updates", "responses": [
                self._cli_updates(douyin={"installed": False, "version": None,
                                          "supported_version": "1.0.12",
                                          "managed_version": None,
                                          "install_in_progress": False}),
                self._cli_updates(douyin={"installed": True, "version": "1.0.12",
                                          "supported_version": "1.0.12",
                                          "managed_version": "1.0.12",
                                          "install_in_progress": False}),
            ]},
            {"method": "GET", "url": "/api/douyin/official/status", "responses": [
                {"installed": False, "logged_in": False, "cli_version": None,
                 "compatible": True, "hint": ""},
                {"installed": True, "logged_in": False, "cli_version": "1.0.12",
                 "compatible": True, "hint": ""},
            ]},
            {"method": "POST", "url": "/api/douyin/official/install",
             "response": {"state": "installing", "version": "1.0.12"}},
            {"method": "GET", "url": "/api/douyin/official/install/progress",
             "responses": [
                 {"state": "downloading", "version": "1.0.12",
                  "downloaded_bytes": 50, "total_bytes": 100, "error": None},
                 {"state": "installing", "version": "1.0.12",
                  "downloaded_bytes": 100, "total_bytes": 100, "error": None},
                 {"state": "done", "version": "1.0.12",
                  "downloaded_bytes": 100, "total_bytes": 100, "error": None},
             ]},
        ])
        r = self.run_scenario("v2_account_cli_install_keeps_settings", cfg)
        self.assertTrue(r["started"]["stopped"],
                        "账号动作必须阻止事件继续冒泡到 document 外侧点击判定")
        for name in ("started", "downloading", "installing", "done"):
            state = r[name]
            self.assertTrue(state["shown"], "一键安装的 %s 状态不得关闭设置页" % name)
            self.assertEqual(state["expanded"], "true")
        self.assertEqual(r["started"]["label"], "一键安装")
        self.assertIn("下载", r["downloading"]["text"])
        self.assertIn("安装", r["installing"]["text"])
        self.assertIn("安装完成", r["done"]["text"])
        self.assertEqual(r["started"]["activeAction"], "cli_install",
                         "重建按钮后必须把焦点还给同一动作，避免键盘用户丢失位置")

    def test_no_version_switch_when_installed_is_supported(self):
        """外部已装版本即支持版本（无受控副本）时，不得出现版本切换按钮/提示。"""
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/system/cli-updates",
             "response": self._cli_updates(douyin={
                 "installed": True, "version": "1.0.12",
                 "supported_version": "1.0.12", "managed_version": None,
                 "install_in_progress": False})},
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status()},
        ])
        r = self.run_scenario("v2_account_no_switch_when_supported", cfg)
        self.assertFalse(r["installBtn"], "已是支持版本时不得出现版本切换按钮")
        self.assertTrue(r["noteHidden"], "已是支持版本时不得出现切换提示")

    # ---------------- 任务列表：方案 A 固定行高 + 浮层操作 ----------------
    def test_job_card_fixed_height_keeps_long_titles_and_overlay_actions(self):
        long_title = "超长标题用于验证两行截断" * 12
        items = [
            {"id": "laydone", "title": long_title, "platform": "local",
             "status": "done", "progress": 100, "cover_path": "", "ocr_enabled": 1,
             "duration": 60, "source": "D:\\videos\\laydone.mp4"},
            {"id": "layrun", "title": long_title, "platform": "bilibili",
             "status": "processing", "stage": "字幕转写", "progress": 37,
             "cover_path": "", "ocr_enabled": 1, "duration": 3600,
             "source": "https://www.bilibili.com/video/BV1xx411c7mD"},
        ]
        cfg = self.config(items=items, v2Routes=[
            {"method": "GET", "url": "/api/videos", "response": {"items": items}},
        ])
        r = self.run_scenario("v2_job_card_layout", cfg)
        self.assertEqual(r["rows"], 2, "长标题不得改变任务行数量")
        done, running = r["done"], r["running"]
        self.assertEqual(done["mainChildren"],
                         ["t", "m", "job-live", "job-acts"],
                         "已完成任务的固定内容行被撑开")
        self.assertEqual(running["mainChildren"],
                         ["t", "m", "job-live", "bar", "job-acts"],
                         "进行中任务的内容行被撑开")
        self.assertEqual(done["titleText"], long_title)
        self.assertEqual(done["titleAttr"], long_title, "完整标题应保留在 title 属性")
        self.assertEqual(running["liveTitle"], running["liveText"],
                         "实时状态单行省略后需在 title 中保留全文")
        self.assertTrue(done["actsInsideMain"])
        self.assertEqual(done["actCount"], 4,
                         "本地已完成任务应有重处理/暂停/打开文件夹/删除")
        self.assertEqual(running["actionTags"], ["pause", "link", "reveal", "del"],
                         "进行中任务应保留暂停、原链接、打开文件夹、删除")
        css = r["css"]
        self.assertEqual(css["job"]["height"], "96px")
        self.assertEqual(css["job"]["box-sizing"], "border-box")
        self.assertEqual(css["cover"]["width"], "96px")
        self.assertEqual(css["cover"]["height"], "72px")
        self.assertEqual(css["cover"]["align-self"], "start")
        self.assertIn("-webkit-line-clamp", css["title"])
        self.assertEqual(css["meta"]["white-space"], "nowrap")
        self.assertEqual(css["meta"]["text-overflow"], "ellipsis")
        self.assertEqual(css["live"]["white-space"], "nowrap")
        self.assertEqual(css["bar"]["position"], "absolute")
        self.assertEqual(css["acts"]["position"], "absolute")
        self.assertEqual(css["acts"]["right"], "8px")
        self.assertEqual(css["acts"]["bottom"], "8px")
        self.assertEqual(r["opacity"], {"idle": "0", "hover": "1", "focusWithin": "1"},
                         "操作浮层应仅在 hover 或键盘 focus-within 时可见")

    # ---------------- 中心列默认视图 / 图片不裁切 / 简介按钮可达 ----------------
    def test_default_tab_follows_content_kind_and_highlight_stays_in_sync(self):
        r = self.run_scenario("v2_default_tab_follows_content_kind", self.config())
        expected = {
            "staticImage": ("ocr", "tab-ocr", "搜索画面文字与画面语义…"),
            "animation": ("asr", "tab-asr", "搜索字幕转写…"),
            "live": ("asr", "tab-asr", "搜索字幕转写…"),
            "video": ("asr", "tab-asr", "搜索字幕转写…"),
            "mixed": ("asr", "tab-asr", "搜索字幕转写…"),
            "staticImageAgain": ("ocr", "tab-ocr", "搜索画面文字与画面语义…"),
        }
        for key, (tab, labelled_by, placeholder) in expected.items():
            state = r[key]
            self.assertEqual(state["tab"], tab, "%s 的默认 tab 不正确" % key)
            self.assertEqual(state["on"], [tab],
                             "%s 的高亮必须与默认 tab 一致" % key)
            self.assertEqual(state["selected"], [tab],
                             "%s 的 aria-selected 必须与默认 tab 一致" % key)
            self.assertEqual(state["roving"], [tab],
                             "%s 只能有一个可聚焦 tab" % key)
            self.assertEqual(state["labelledBy"], labelled_by)
            self.assertEqual(state["placeholder"], placeholder,
                             "%s 的搜索占位符必须跟随当前视图" % key)

        self.assertGreaterEqual(r["staticImage"]["visualRows"], 1,
                                "静态图默认画面转写，面板里必须是画面行")
        self.assertEqual(r["staticImage"]["subtitleRows"], 0,
                         "静态图默认视图不得渲染字幕行")
        self.assertEqual(r["video"]["visualRows"], 0,
                         "视频默认字幕转写，面板里不得残留画面行")
        self.assertGreaterEqual(r["video"]["subtitleRows"], 1,
                                "视频默认字幕转写，面板里必须是字幕行")
        self.assertGreaterEqual(r["staticImageAgain"]["visualRows"], 1,
                                "从视频切回静态图必须重新回到画面转写内容")
        self.assertEqual(r["staticImageAgain"]["subtitleRows"], 0)
        self.assertEqual(r["animation"]["visualRows"], 0,
                         "动图默认字幕转写，不得渲染画面行")
        self.assertEqual(r["live"]["visualRows"], 0,
                         "实况默认字幕转写，不得渲染画面行")

        after = r["afterRenderWithEnt"]
        self.assertEqual(after["tab"], "ent")
        self.assertEqual(after["on"], ["ent"],
                         "tab 状态变化后重绘必须同步高亮")
        self.assertEqual(after["selected"], ["ent"])
        self.assertEqual(after["roving"], ["ent"])
        self.assertEqual(after["labelledBy"], "tab-ent")
        self.assertEqual(after["placeholder"], "搜索关键实体…")

    def test_carousel_media_is_never_cover_cropped(self):
        r = self.run_scenario("v2_carousel_media_keeps_aspect_contained", self.config())
        self.assertFalse(r.get("missing"), "轮播场景缺少图片或实况节点")
        self.assertFalse(r["imgFitCover"],
                         "图片比例接近舞台时也不得切 cover 裁掉画面内容")
        self.assertFalse(r["motionFitCover"],
                         "实况视频同样不得被 cover 裁切")
        self.assertTrue(r["playerFitCover"],
                         "主视频仍保留比例接近时的铺满消边策略")

    def test_description_toggle_lives_outside_the_scroll_area_and_works_after_scroll(self):
        r = self.run_scenario("v2_description_toggle_survives_text_scroll", self.config())
        self.assertFalse(r.get("missing"))
        self.assertTrue(r["structure"]["toggleParentIsBox"])
        self.assertTrue(r["structure"]["textParentIsBox"])
        self.assertTrue(r["structure"]["textBeforeToggle"])
        self.assertFalse(r["structure"]["toggleInsideText"],
                         "切换按钮不得位于滚动文本内部")
        self.assertTrue(r["expanded"]["expanded"])
        self.assertEqual(r["expanded"]["aria"], "true")
        self.assertEqual(r["expanded"]["label"], "收起")
        self.assertFalse(r["collapsedAfterScroll"]["expanded"],
                         "文本滚到末尾后仍必须能收起")
        self.assertEqual(r["collapsedAfterScroll"]["label"], "展开")
        self.assertFalse(r["collapsedAgain"]["expanded"],
                         "再次展开并滚动后仍必须能收起")
        self.assertEqual(r["collapsedAgain"]["aria"], "false")

    # ---------------- CSP：无内联事件 ----------------
    def test_frontend_has_no_inline_event_handlers(self):
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as file:
            html = file.read()
        with open(APP_JS, encoding="utf-8") as file:
            js = file.read()
        self.assertNotIn("onerror=", html)
        self.assertNotIn('onerror="', js)
        self.assertNotIn('onclick="', html)
        self.assertNotIn('onclick="', js)
        self.assertNotRegex(html, r'\sstyle="')
        self.assertIn("img.addEventListener(\"error\"", js)
        self.assertIn('class="btn ghost sum-refresh"', html)

    # ---------------- 视频尚未就绪提示 ----------------
    def test_timeline_failure_uses_not_ready_copy_and_keeps_retry(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/videos/v1/timeline",
             "status": 503, "detail": "服务启动中"},
        ])
        r = self.run_scenario("v2_video_not_ready_copy", cfg)
        before = r["before"]
        self.assertFalse(before["hidden"], "加载失败时必须显示占位层")
        self.assertEqual(
            before["text"],
            "视频尚未就绪，可稍后重试或先查看素材预览/其他内容")
        self.assertNotIn("失败", before["text"],
                         "首次启动未就绪不应使用误导性的“失败”")
        self.assertFalse(before["retryHidden"], "必须保留重试按钮")
        self.assertIn("重新加载", before["retryText"])
        self.assertGreater(r["callsAfter"], r["callsBefore"],
                           "点重试必须重新请求 timeline")
        self.assertFalse(r["after"]["hidden"])
        self.assertEqual(r["after"]["text"], before["text"])

    def test_pending_task_uses_not_ready_copy_without_retry_noise(self):
        data = json.loads(json.dumps(FIXTURE_DATA))
        data["video"]["status"] = "queued"
        r = self.run_scenario("v2_video_pending_copy", self.config(data=data))
        self.assertEqual(
            r["text"], "视频尚未就绪，可稍后重试或先查看素材预览/其他内容")
        self.assertNotIn("失败", r["text"])
        self.assertTrue(r["retryHidden"], "仅真正失败时才显示重试按钮")

    def test_player_error_wording_depends_on_task_readiness(self):
        r = self.run_scenario("v2_video_error_status_copy", self.config())
        self.assertIn("加载失败", r["ready"]["text"],
                      "任务已结束仍播放失败属于真正失败")
        self.assertFalse(r["ready"]["retryHidden"])
        self.assertEqual(
            r["pending"]["text"],
            "视频尚未就绪，可稍后重试或先查看素材预览/其他内容")
        self.assertNotIn("失败", r["pending"]["text"])
        self.assertFalse(r["pending"]["retryHidden"],
                         "下载中失败也要保留重试按钮")

    # ---------------- 发现列表：后台更新徽标与面板互斥 ----------------
    def _discovery_badge_routes(self):
        return [
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status()},
        ]

    def test_discovery_badge_follows_jobs_tab_close_and_task_switch(self):
        own = [{"item_id": "7300000000000000001", "title": "作品1",
                "url": "https://www.douyin.com/video/7300000000000000001",
                "create_time": 1700000000}]
        favorites = [{"item_id": "7300000000000000002", "title": "作品2",
                      "url": "https://www.douyin.com/video/7300000000000000002",
                      "create_time": 1700000100}]
        r = self.run_scenario(
            "v2_discovery_progress_badge",
            self.config(v2Routes=self._discovery_badge_routes(), v2Jobs=[
                {"platform": "douyin", "source": "own", "states": [
                    {"state": "running", "stage": "设备同步"},
                    {"state": "done", "result": {
                        "items": own, "has_more": True,
                        "next_max_time": 123, "from_cache": False}},
                ]},
                {"platform": "douyin", "source": "favorites", "states": [
                    {"state": "running", "stage": "设备同步"},
                    {"state": "done", "result": {
                        "items": favorites, "has_more": False,
                        "next_max_time": None, "from_cache": True}},
                ]},
                {"platform": "douyin", "source": "own", "max_time": 123,
                 "states": [{"state": "running", "stage": "刷新中"}]},
            ]))
        running = r["running"]
        self.assertFalse(running["badge"]["hidden"],
                         "作品/收藏作业运行时必须显示后台更新徽标")
        self.assertEqual(running["badge"]["text"], "后台正在更新…")
        done = r["done"]
        self.assertTrue(done["badge"]["hidden"],
                        "作业完成后必须隐藏后台更新徽标")
        self.assertEqual(done["rows"], 1)
        self.assertFalse(r["more"]["badge"]["hidden"],
                         "加载更多也是后台作业，必须继续显示徽标")
        self.assertTrue(r["switched"]["badge"]["hidden"],
                        "切到无进行中作业的 tab 时不得沿用上一个 tab 的徽标")
        self.assertEqual(r["switched"]["selected"], "true")
        self.assertEqual(r["switched"]["rows"], 1)
        self.assertEqual(r["switched"]["titles"], ["作品2"])
        self.assertEqual(r["switched"]["fromCache"], "1",
                         "from_cache 结果必须先渲染缓存列表，再等后台作业")
        self.assertFalse(r["back"]["badge"]["hidden"],
                         "切回仍有进行中作业的 tab 时应恢复徽标")
        self.assertTrue(r["closed"]["badge"]["hidden"],
                        "收起面板必须清理徽标")
        self.assertFalse(r["reopened"]["badge"]["hidden"],
                         "重新展开且作业仍在运行时必须恢复徽标")
        self.assertTrue(r["taskSwitched"]["badge"]["hidden"],
                        "切换任务取消作业后必须清理徽标")

    def test_opening_one_discovery_card_closes_the_other(self):
        r = self.run_scenario(
            "v2_discovery_panel_mutex",
            self.config(v2Routes=[
                {"method": "GET", "url": "/api/douyin/official/status",
                 "response": self._douyin_status()},
                {"method": "GET", "url": "/api/bili/status",
                 "response": {"installed": True, "logged_in": True,
                              "cli_version": "1.0.4", "account_id": "42",
                              "compatible": True, "hint": ""}},
            ], v2Jobs=[
                {"platform": "douyin", "source": "own",
                 "states": [{"state": "running", "stage": "设备同步"}]},
                {"platform": "douyin", "source": "favorites",
                 "states": [{"state": "running", "stage": "设备同步"}]},
                {"platform": "bili", "action": "own", "source": "own",
                 "states": [{"state": "running", "stage": "读取中"}]},
            ]))
        opening = r["douyin"]
        self.assertTrue(opening["douyinOpen"])
        self.assertFalse(opening["biliOpen"], "打开抖音面板必须关闭 B站面板")
        self.assertFalse(opening["douyinBadge"]["hidden"])
        bili = r["bili"]
        self.assertFalse(bili["douyinOpen"], "打开 B站面板必须关闭抖音面板")
        self.assertTrue(bili["biliOpen"])
        self.assertTrue(bili["douyinBadge"]["hidden"],
                        "被关闭面板的徽标必须一并隐藏")
        self.assertFalse(bili["biliBadge"]["hidden"])
        self.assertEqual(bili["biliBadge"]["text"], "后台正在更新…")
        back = r["back"]
        self.assertTrue(back["douyinOpen"])
        self.assertFalse(back["biliOpen"])
        self.assertTrue(back["biliBadge"]["hidden"])
        self.assertFalse(back["douyinBadge"]["hidden"])


class AccountPlatformFrontendTest(FrontendV2Test):
    """统一账号登录组件与平台版本提醒（抖音/B站同构）。"""

    def _updates(self, douyin=None, bili=None):
        base = {
            "douyin": {
                "installed": True, "version": "1.0.12", "latest": "1.0.12",
                "update_available": False, "compatible": True,
                "install_url": ("https://lf-aihub.douyinpic.com/obj/developer/"
                                "douyin-open-cli/douyin-open-cli-installation-guide.md"),
            },
            "bili": {
                "installed": True, "version": "1.0.4", "latest": "1.0.4",
                "update_available": False, "compatible": True,
                "install_url": "https://github.com/qwerprog/bili-tools/releases/latest",
            },
        }
        base["douyin"].update(douyin or {})
        base["bili"].update(bili or {})
        return {"checked_at": "2026-12-05T00:00:00Z", **base}

    def _bili_status(self, installed=True, logged_in=True, version="1.0.4",
                     account_id=None, compatible=True, hint=""):
        return {
            "installed": installed, "logged_in": logged_in,
            "cli_version": version, "account_id": account_id,
            "compatible": compatible, "update_available": False, "hint": hint,
        }

    def test_douyin_switch_runs_the_same_logout_then_qr_flow(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status", "responses": [
                {"installed": True, "logged_in": True, "cli_version": "1.0.12",
                 "account_id": "open-1", "compatible": True, "hint": ""},
                {"installed": True, "logged_in": True, "cli_version": "1.0.12",
                 "account_id": "open-2", "compatible": True, "hint": ""},
            ]},
            {"method": "GET", "url": "/api/douyin/official/works",
             "response": {"items": [], "has_more": False, "next_max_time": None}},
            {"method": "POST", "url": "/api/douyin/official/logout",
             "response": {"ok": True}},
            {"method": "POST", "url": "/api/douyin/official/login/begin",
             "response": {"state": "pending",
                          "qr_data_url": "data:image/png;base64,FFFF",
                          "expires_at": 4102444800,
                          "retry_after_seconds": 2}},
            {"method": "GET", "url": "/api/douyin/official/login/complete",
             "response": {"state": "logged_in", "detail": ""}},
        ])
        r = self.run_scenario("v2_douyin_switch_flow", cfg)
        self.assertTrue(r["confirm"]["open"])
        self.assertIn("退出将清除本机该平台登录态", r["confirm"]["message"])
        self.assertEqual(r["afterConfirm"]["logout"], 1)
        self.assertEqual(r["afterConfirm"]["begins"], 1)
        self.assertLess(r["afterConfirm"]["logoutIndex"],
                        r["afterConfirm"]["beginIndex"],
                        "抖音切换账号也必须先 logout 再 begin")
        self.assertTrue(r["afterConfirm"]["loginOpen"])
        self.assertTrue(str(r["afterConfirm"]["qr"]).startswith("data:image/"))
        self.assertFalse(r["done"]["loginOpen"])
        self.assertEqual(r["done"]["completes"], 1)
        self.assertIn("已授权账号（OpenID open-2）", r["done"]["status"])
        self.assertIn("已授权账号（OpenID open-2）", r["done"]["barText"])
        self.assertFalse(r["done"]["barHidden"])
        self.assertGreaterEqual(r["done"]["works"], 2,
                                "切换成功后必须重新加载作品列表")

    def test_bili_login_flow_shares_the_generic_qr_component(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/system/cli-updates",
             "response": self._updates(bili={"latest": "1.1.0",
                                             "update_available": True})},
            {"method": "GET", "url": "/api/bili/status", "responses": [
                self._bili_status(logged_in=False),
                self._bili_status(account_id="42"),
            ]},
            {"method": "POST", "url": "/api/bili/login/begin",
             "response": {"state": "pending",
                          "qr_data_url": "data:image/png;base64,BBBB",
                          "expires_at": 4102444800,
                          "retry_after_seconds": 2}},
            {"method": "GET", "url": "/api/bili/login/complete",
             "response": {"state": "logged_in", "detail": "",
                          "retry_after_seconds": 2}},
        ])
        r = self.run_scenario("v2_account_bili_login_flow", cfg)
        self.assertEqual(r["initial"]["badge"], "未登录")
        self.assertIn("v1.0.4", r["initial"]["meta"])
        self.assertEqual(r["initial"]["labels"], ["登录"])
        self.assertEqual(r["initial"]["update"], "新版 1.1.0 可用")
        self.assertFalse(r["initial"]["updateHidden"])
        self.assertTrue(r["initial"]["incompatHidden"])
        self.assertTrue(r["begun"]["open"], "点击登录应弹出通用扫码模态框")
        self.assertEqual(r["begun"]["title"], "扫码登录B站")
        self.assertIn("哔哩哔哩", r["begun"]["hint"])
        self.assertIn("扫一扫", r["begun"]["hint"])
        self.assertTrue(r["begun"]["src"].startswith("data:image/"))
        self.assertEqual(r["begun"]["begins"], 1)
        self.assertIn(2000, r["begun"]["timers"], "pending 必须按 retry_after 串行轮询")
        self.assertFalse(r["done"]["open"], "登录成功应关闭模态框")
        self.assertEqual(r["done"]["completes"], 1)
        self.assertEqual(r["done"]["statusCalls"], 2, "登录成功必须刷新账号状态")
        self.assertEqual(r["done"]["badge"], "已登录")
        self.assertIn("UID 42", r["done"]["meta"])
        self.assertEqual(r["done"]["labels"], ["切换账号", "退出"])
        self.assertNotIn(2000, r["done"]["timers"], "成功后必须停止轮询")

    def test_bili_switch_logs_out_before_requesting_a_new_qr(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/system/cli-updates",
             "response": self._updates()},
            {"method": "GET", "url": "/api/bili/status", "responses": [
                self._bili_status(account_id="42"),
                self._bili_status(account_id="77"),
            ]},
            {"method": "POST", "url": "/api/bili/logout", "response": {"ok": True}},
            {"method": "POST", "url": "/api/bili/login/begin",
             "response": {"state": "pending",
                          "qr_data_url": "data:image/png;base64,CCCC",
                          "expires_at": 4102444800,
                          "retry_after_seconds": 2}},
            {"method": "GET", "url": "/api/bili/login/complete",
             "response": {"state": "logged_in", "detail": "",
                          "retry_after_seconds": 2}},
        ])
        r = self.run_scenario("v2_account_bili_switch_flow", cfg)
        self.assertTrue(r["confirm"]["open"], "切换账号必须先弹确认框")
        self.assertIn("退出将清除本机该平台登录态", r["confirm"]["message"])
        self.assertIn("继续切换", r["confirm"]["okLabel"])
        self.assertEqual(r["afterConfirm"]["logout"], 1)
        self.assertEqual(r["afterConfirm"]["begins"], 1, "退出后必须重新获取二维码")
        self.assertLess(r["afterConfirm"]["logoutIndex"],
                        r["afterConfirm"]["beginIndex"],
                        "必须先 logout 再 begin")
        self.assertTrue(r["afterConfirm"]["loginOpen"])
        self.assertFalse(r["afterConfirm"]["confirmOpen"])
        self.assertIn(2000, r["afterConfirm"]["timers"])
        self.assertEqual(r["done"]["completes"], 1)
        self.assertFalse(r["done"]["loginOpen"])
        self.assertEqual(r["done"]["statusCalls"], 2)
        self.assertEqual(r["done"]["badge"], "已登录")
        self.assertIn("UID 77", r["done"]["meta"])

    def test_bili_logout_returns_row_to_login_state(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/system/cli-updates",
             "response": self._updates()},
            {"method": "GET", "url": "/api/bili/status",
             "response": self._bili_status(account_id="42")},
            {"method": "POST", "url": "/api/bili/logout", "response": {"ok": True}},
        ])
        r = self.run_scenario("v2_account_bili_logout_flow", cfg)
        self.assertTrue(r["confirm"]["open"])
        self.assertIn("退出将清除本机该平台登录态", r["confirm"]["message"])
        self.assertEqual(r["logout"], 1)
        self.assertEqual(r["begins"], 0, "单纯退出不得自动获取新二维码")
        self.assertFalse(r["confirmOpen"])
        self.assertEqual(r["badge"], "未登录")
        self.assertNotIn("UID 42", r["meta"])
        self.assertEqual(r["labels"], ["登录"])

    def test_cli_updates_fetch_once_at_startup_and_render_badges(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/system/cli-updates",
             "response": self._updates(
                 douyin={"latest": "1.2.0", "update_available": True},
                 bili={"latest": "1.1.0", "update_available": True})},
            {"method": "GET", "url": "/api/bili/status",
             "response": self._bili_status(account_id="42")},
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._bili_status(logged_in=False, version="1.0.12")},
        ])
        r = self.run_scenario("v2_cli_updates_reminder", cfg)
        self.assertEqual(r["cliCalls"], 1, "启动只拉一次版本检查，打开设置不得重复")
        self.assertEqual(r["douyin"]["text"], "新版 1.2.0 可用")
        self.assertFalse(r["douyin"]["hidden"])
        self.assertEqual(r["bili"]["text"], "新版 1.1.0 可用")
        self.assertFalse(r["bili"]["hidden"])

    def test_incompatible_cli_shows_red_notice_and_blocks_channel_actions(self):
        detail = ("CLI 大版本不兼容，请等待软件更新或安装 1.x 版本；"
                  "手动粘贴链接导入不受影响")
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/system/cli-updates",
             "response": self._updates(
                 douyin={"version": "2.0.0", "latest": "2.0.0",
                         "compatible": False},
                 bili={"version": "2.0.0", "latest": "2.0.0",
                       "compatible": False})},
            {"method": "GET", "url": "/api/bili/status", "status": 503,
             "detail": detail},
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": {"installed": True, "logged_in": True,
                          "cli_version": "2.0.0", "account_id": "open-1",
                          "compatible": False, "hint": ""}},
        ])
        r = self.run_scenario("v2_account_incompatible", cfg)
        self.assertFalse(r["bili"]["hidden"], "不兼容必须在平台账号卡片显示红色提示")
        self.assertIn("大版本不兼容", r["bili"]["text"])
        self.assertIn("account-incompat", r["bili"]["cls"])
        self.assertEqual(r["bili"]["badge"], "版本不兼容")
        self.assertEqual(r["bili"]["labels"], [], "不兼容时不得提供登录/切换入口")
        self.assertIn("大版本不兼容", r["douyin"]["status"])
        self.assertIn("error", r["douyin"]["statusClass"])
        self.assertTrue(r["douyin"]["actionsHidden"],
                        "不兼容时抖音作品/收藏不得显示")
        self.assertTrue(r["douyin"]["loginHidden"])
        self.assertEqual(r["douyin"]["works"], [],
                         "不兼容时不得继续请求作品列表")

    def test_one_click_install_posts_polls_and_refreshes_status(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/system/cli-updates", "responses": [
                self._updates(
                    douyin={"installed": False, "version": None,
                            "supported_version": "1.0.12",
                            "managed_version": None,
                            "install_in_progress": False}),
                self._updates(
                    douyin={"installed": True, "version": "1.0.12",
                            "supported_version": "1.0.12",
                            "managed_version": "1.0.12",
                            "install_in_progress": False}),
            ]},
            {"method": "GET", "url": "/api/douyin/official/status", "responses": [
                {"installed": False, "logged_in": False, "cli_version": None,
                 "compatible": True, "hint": ""},
                {"installed": True, "logged_in": False, "cli_version": "1.0.12",
                 "compatible": True, "hint": ""},
            ]},
            {"method": "POST", "url": "/api/douyin/official/install",
             "response": {"state": "installing", "version": "1.0.12"}},
            {"method": "GET", "url": "/api/douyin/official/install/progress",
             "responses": [
                 {"state": "downloading", "version": "1.0.12",
                  "downloaded_bytes": 50, "total_bytes": 100,
                  "error": None},
                 {"state": "installing", "version": "1.0.12",
                  "downloaded_bytes": 100, "total_bytes": 100,
                  "error": None},
                 {"state": "done", "version": "1.0.12",
                  "downloaded_bytes": 100, "total_bytes": 100,
                  "error": None},
             ]},
        ])
        r = self.run_scenario("v2_account_cli_install_flow", cfg)
        self.assertEqual(r["initial"]["labels"], ["一键安装", "安装指引"])
        self.assertIn("安装本软件支持版本 1.0.12", r["initial"]["note"])
        self.assertFalse(r["initial"]["noteHidden"])
        self.assertTrue(r["initial"]["progressHidden"])
        self.assertEqual(r["started"]["posts"], 1)
        self.assertTrue(r["started"]["disabled"], "安装进行中必须禁用按钮")
        self.assertFalse(r["started"]["progressHidden"], "安装进行中必须显示进度")
        self.assertIn("下载", r["started"]["text"])
        self.assertIn(500, r["started"]["timers"], "安装进度必须串行轮询")
        self.assertIn("下载", r["downloading"]["text"])
        self.assertFalse(r["downloading"]["progressHidden"])
        self.assertEqual(r["downloading"]["barValue"], "50",
                         "有总字节时必须显示真实下载百分比")
        self.assertFalse(r["downloading"]["barIndeterminate"])
        self.assertIn("安装", r["installing"]["text"])
        self.assertTrue(r["installing"]["disabled"])
        self.assertEqual(r["done"]["labels"], ["登录"],
                         "安装完成后必须回到登录入口")
        self.assertFalse(r["done"]["installButton"], "受控版本已等于支持版本时隐藏安装按钮")
        self.assertEqual(r["done"]["badge"], "未登录")
        self.assertIn("1.0.12", r["done"]["meta"])
        self.assertTrue(r["done"]["noteHidden"])
        self.assertTrue(r["done"]["progressHidden"])
        self.assertIn("安装完成", r["done"]["text"])
        self.assertEqual(r["done"]["statusCalls"], 2, "安装成功后必须刷新账号状态")
        self.assertEqual(r["done"]["cliCalls"], 2, "安装成功后必须刷新版本检查")
        self.assertNotIn(500, r["done"]["timers"],
                         "完成后不得残留安装轮询定时器")

    def test_one_click_install_failure_shows_error_and_allows_retry(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/system/cli-updates", "responses": [
                self._updates(
                    douyin={"installed": False, "version": None,
                            "supported_version": "1.0.12",
                            "managed_version": None,
                            "install_in_progress": False}),
                self._updates(
                    douyin={"installed": True, "version": "1.0.12",
                            "supported_version": "1.0.12",
                            "managed_version": "1.0.12",
                            "install_in_progress": False}),
            ]},
            {"method": "GET", "url": "/api/douyin/official/status", "responses": [
                {"installed": False, "logged_in": False, "cli_version": None,
                 "compatible": True, "hint": ""},
                {"installed": True, "logged_in": False, "cli_version": "1.0.12",
                 "compatible": True, "hint": ""},
            ]},
            {"method": "POST", "url": "/api/douyin/official/install",
             "responses": [
                 {"state": "installing", "version": "1.0.12"},
                 {"state": "installing", "version": "1.0.12"},
             ]},
            {"method": "GET", "url": "/api/douyin/official/install/progress",
             "responses": [
                 {"state": "error", "version": "1.0.12",
                  "downloaded_bytes": 10, "total_bytes": 100,
                  "error": "SHA256 校验失败"},
                 {"state": "downloading", "version": "1.0.12",
                  "downloaded_bytes": 40, "total_bytes": 100,
                  "error": None},
                 {"state": "done", "version": "1.0.12",
                  "downloaded_bytes": 100, "total_bytes": 100,
                  "error": None},
             ]},
        ])
        r = self.run_scenario("v2_account_cli_install_failure_retry", cfg)
        self.assertEqual(r["failed"]["posts"], 1)
        self.assertEqual(r["failed"]["label"], "重试安装",
                         "失败后主按钮必须变成可重试")
        self.assertTrue(r["failed"]["enabled"])
        self.assertIn("SHA256 校验失败", r["failed"]["text"])
        self.assertFalse(r["failed"]["progressHidden"])
        self.assertNotIn(500, r["failed"]["timers"], "失败后必须停止轮询")
        self.assertEqual(r["retryStarted"]["posts"], 2)
        self.assertTrue(r["retryStarted"]["disabled"])
        self.assertEqual(r["done"]["badge"], "未登录")
        self.assertIn("1.0.12", r["done"]["meta"])
        self.assertFalse(r["done"]["installButton"])
        self.assertTrue(r["done"]["progressHidden"])

    def test_external_install_offers_switch_to_supported_version(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/system/cli-updates",
             "response": self._updates(
                 douyin={"installed": True, "version": "1.0.10",
                         "latest": "1.0.10", "supported_version": "1.0.12",
                         "managed_version": None,
                         "install_in_progress": False})},
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": {"installed": True, "logged_in": True,
                          "cli_version": "1.0.10", "account_id": "open-1",
                          "compatible": True, "hint": ""}},
            {"method": "GET", "url": "/api/douyin/official/works",
             "response": {"items": [], "has_more": False,
                          "next_max_time": None}},
        ])
        r = self.run_scenario("v2_account_external_switch_hint", cfg)
        self.assertEqual(r["labels"],
                         ["一键切换到支持版本", "切换账号", "退出"],
                         "外部安装存在时必须提供一键切换到受控支持版本")
        self.assertIn("安装本软件支持版本 1.0.12", r["note"])
        self.assertFalse(r["noteHidden"])
        self.assertIn("1.0.10", r["meta"])
        self.assertEqual(r["badge"], "已登录")

    def test_external_install_already_supported_hides_switch_button(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/system/cli-updates",
             "response": self._updates(
                 douyin={"installed": True, "version": "1.0.12",
                         "latest": "1.0.12", "supported_version": "1.0.12",
                         "managed_version": None,
                         "install_in_progress": False})},
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": {"installed": True, "logged_in": True,
                          "cli_version": "1.0.12", "account_id": "open-1",
                          "compatible": True, "hint": ""}},
            {"method": "GET", "url": "/api/douyin/official/works",
             "response": {"items": [], "has_more": False,
                          "next_max_time": None}},
        ])
        r = self.run_scenario("v2_account_external_switch_hint", cfg)
        self.assertEqual(r["labels"], ["切换账号", "退出"],
                         "当前已是支持版本时不得再显示切换按钮")
        self.assertTrue(r["noteHidden"])

    def test_install_in_progress_disables_button_and_shows_progress(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/system/cli-updates",
             "response": self._updates(
                 douyin={"installed": False, "version": None,
                         "supported_version": "1.0.12",
                         "managed_version": None,
                         "install_in_progress": True})},
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": {"installed": False, "logged_in": False,
                          "cli_version": None, "compatible": True,
                          "hint": ""}},
        ])
        r = self.run_scenario("v2_account_cli_install_in_progress", cfg)
        self.assertEqual(r["labels"], ["一键安装", "安装指引"])
        self.assertTrue(r["disabled"], "后端报告安装进行中时按钮必须禁用")
        self.assertFalse(r["progressHidden"])
        self.assertIn("安装进行中", r["text"])
        self.assertEqual(r["posts"], 0, "仅渲染不得触发新的安装请求")

    def test_install_guidance_expands_official_links_and_winget_command(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/system/cli-updates",
             "response": self._updates(
                 douyin={"installed": False, "version": None},
                 bili={"installed": False, "version": None})},
            {"method": "GET", "url": "/api/bili/status",
             "response": self._bili_status(installed=False, logged_in=False,
                                            version=None)},
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._bili_status(installed=False, logged_in=False,
                                            version=None)},
        ])
        r = self.run_scenario("v2_account_install_guidance", cfg)
        self.assertEqual(r["labels"]["douyin"], ["一键安装", "安装指引"])
        self.assertEqual(r["labels"]["bili"], ["一键安装", "安装指引"])
        self.assertFalse(r["douyin"]["hidden"])
        self.assertIn("安装", r["douyin"]["text"])
        self.assertEqual(
            r["douyin"]["link"],
            "https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/"
            "douyin-open-cli-installation-guide.md")
        self.assertEqual(r["douyin"]["target"], "_blank")
        self.assertNotIn("winget install douyin-open-cli", r["douyin"]["text"],
                         "不得编造不存在的 winget 包名")
        self.assertFalse(r["bili"]["hidden"])
        self.assertIn("winget install QwerProg.bili-tools", r["bili"]["text"])
        self.assertEqual(r["bili"]["link"],
                         "https://github.com/qwerprog/bili-tools/releases/latest")
        self.assertIn("noopener", r["bili"]["rel"])
        self.assertTrue(r["collapsed"], "再次点击安装指引应收起")

    def test_bili_polling_is_cleared_on_cancel_task_switch_and_shutdown(self):
        pending = {"state": "pending",
                   "qr_data_url": "data:image/png;base64,DDDD",
                   "expires_at": 4102444800,
                   "retry_after_seconds": 7}
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/system/cli-updates",
             "response": self._updates()},
            {"method": "GET", "url": "/api/bili/status",
             "response": self._bili_status(logged_in=False)},
            {"method": "POST", "url": "/api/bili/login/begin",
             "response": pending},
        ])
        r = self.run_scenario("v2_account_bili_poll_cleanup", cfg)
        self.assertTrue(r["opened"]["open"])
        self.assertIn(7000, r["opened"]["timers"])
        self.assertFalse(r["cancelled"]["open"])
        self.assertNotIn(7000, r["cancelled"]["timers"])
        self.assertEqual(r["cancelled"]["completes"], 0,
                         "取消后不得再查询登录状态")
        self.assertTrue(r["reopened"]["open"])
        self.assertIn(7000, r["reopened"]["timers"])
        self.assertFalse(r["switched"]["open"], "切换任务必须收起扫码框")
        self.assertNotIn(7000, r["switched"]["timers"])
        self.assertEqual(r["switched"]["completes"], 0)
        self.assertIn(7000, r["beforeShutdown"]["timers"])
        self.assertNotIn(7000, r["afterShutdown"]["timers"])
        self.assertEqual(r["afterShutdown"]["completes"], 0)
        self.assertTrue(r["terminal"])

    def test_switch_confirm_is_cancelled_by_task_switch(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/system/cli-updates",
             "response": self._updates()},
            {"method": "GET", "url": "/api/bili/status",
             "response": self._bili_status(account_id="42")},
            {"method": "POST", "url": "/api/bili/logout", "response": {"ok": True}},
            {"method": "POST", "url": "/api/bili/login/begin",
             "response": {"state": "pending",
                          "qr_data_url": "data:image/png;base64,EEEE",
                          "expires_at": 4102444800,
                          "retry_after_seconds": 2}},
        ])
        r = self.run_scenario("v2_account_switch_confirm_cleanup", cfg)
        self.assertTrue(r["opened"]["open"])
        self.assertFalse(r["confirmOpen"], "切任务必须关闭待确认的切换框")
        self.assertEqual(r["logout"], 0, "已取消的切换不得继续 logout")
        self.assertEqual(r["begins"], 0)
        self.assertFalse(r.get("loginOpen"))
        self.assertNotIn(2000, r["timers"])

    def test_douyin_card_uses_display_account_with_full_id_in_title(self):
        display = "已授权账号（OpenID _000fyjV…j8EK）"
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": {"installed": True, "logged_in": True,
                          "cli_version": "1.0.12",
                          "account_id": "_000fyjVabcdefghij8EK",
                          "display_account": display,
                          "compatible": True, "hint": ""}},
            {"method": "GET", "url": "/api/douyin/official/works",
             "response": {"items": [], "has_more": False,
                          "next_max_time": None}},
        ])
        r = self.run_scenario("v2_douyin_account_entry", cfg)
        self.assertFalse(r["bar"]["hidden"], "已登录时抖音卡片应显示账号行")
        self.assertEqual(r["bar"]["text"], display,
                         "卡片必须优先使用后端 display_account")
        self.assertIn("_000fyjVabcdefghij8EK", r["bar"]["title"],
                      "完整 OpenID 必须放在悬停 title 中")
        self.assertTrue(r["bar"]["switchExists"])
        self.assertEqual(r["bar"]["switchLabel"], "切换账号")
        self.assertTrue(r["confirmOpen"], "抖音切换账号必须复用统一确认框")
        self.assertIn("退出将清除本机该平台登录态", r["confirmMessage"])
        self.assertEqual(r["logout"], 0, "确认前不得执行 logout")

    def test_douyin_card_and_settings_mask_ids_without_display_account_fallback(self):
        long_id = "1876543210987654321"
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": {"installed": True, "logged_in": True,
                          "cli_version": "1.0.12", "account_id": "openid-1",
                          "compatible": True, "hint": ""}},
            {"method": "GET", "url": "/api/bili/status",
             "response": self._bili_status(account_id=long_id)},
            {"method": "GET", "url": "/api/douyin/official/works",
             "response": {"items": [], "has_more": False,
                          "next_max_time": None}},
        ])
        r = self.run_scenario("v2_account_display_labels", cfg)
        self.assertIn("已授权账号（OpenID openid-1）", r["douyin"]["text"],
                      "缺少 display_account 时应回退到截断后的 OpenID 文案")
        self.assertIn("UID 18765432…4321", r["bili"]["text"],
                      "B站长 UID 必须截断显示")
        self.assertNotIn(long_id, r["bili"]["text"])
        self.assertIn(long_id, r["bili"]["title"],
                      "B站完整 UID 必须放在悬停 title 中")

    def test_douyin_tabs_are_prefetched_in_parallel_with_30_items(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status()},
            {"method": "GET",
             "url": "/api/douyin/official/works?source=own&count=30",
             "response": {"items": self._douyin_items(3), "has_more": False,
                          "next_max_time": None}},
            {"method": "GET",
             "url": "/api/douyin/official/works?source=favorites&count=30",
             "response": {"items": self._douyin_items(2, start=4),
                          "has_more": False, "next_max_time": None}},
        ])
        r = self.run_scenario("v2_douyin_parallel_prefetch", cfg)
        before = r["before"]
        self.assertEqual(before["rows"], 0, "并行请求未完成前仍应显示加载态")
        self.assertIn("正在读取", before["text"])
        self.assertEqual(len(before["started"]), 2,
                         "两个 tab 必须同时发起请求，而不是串行等待")
        self.assertIn("source=own&count=30", before["started"][0])
        self.assertIn("source=favorites&count=30", before["started"][1])
        self.assertEqual(r["after"]["rows"], 3, "默认 tab 应渲染作品结果")
        self.assertEqual(r["after"]["titles"], ["作品1", "作品2"])
        self.assertEqual(len(r["after"]["urls"]), 2)
        self.assertEqual(r["switched"]["rows"], 2, "切换收藏 tab 应直接复用预取结果")
        self.assertEqual(r["switched"]["titles"], ["作品4", "作品5"])
        self.assertEqual(r["switched"]["selected"], "true")
        self.assertEqual(len(r["switched"]["urls"]), 2,
                         "预取完成后再切 tab 不得重复请求")

    def test_douyin_browser_session_is_separate_from_cli_login(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": {"installed": True, "logged_in": True,
                          "cli_version": "1.0.12", "account_id": "open-1",
                          "compatible": True, "hint": ""}},
            {"method": "GET", "url": "/api/douyin/official/works",
             "response": {"items": [], "has_more": False,
                          "next_max_time": None}},
            {"method": "GET", "url": "/api/douyin/browser/status",
             "responses": [
                 {"profile_exists": True, "logged_in": False,
                  "cookie_count": 0,
                  "hint": "下载浏览器未登录，请完成一次登录"},
                 {"profile_exists": True, "logged_in": True,
                  "cookie_count": 2,
                  "hint": "下载浏览器已登录，登录一次长期有效"},
             ]},
            {"method": "POST", "url": "/api/douyin/browser/login",
             "response": {"opened": True,
                          "profile": "D:/data/browser_profile"}},
        ])
        r = self.run_scenario("v2_douyin_browser_status_login", cfg)
        self.assertIn("官方 CLI", r["initial"]["cliStatus"])
        self.assertEqual(r["initial"]["cardState"], "下载浏览器：未登录")
        self.assertEqual(r["initial"]["accountState"], "下载浏览器：未登录")
        self.assertFalse(r["initial"]["cardLoginHidden"],
                         "未登录时卡片应显示“登录浏览器”按钮")
        self.assertFalse(r["initial"]["accountLoginHidden"],
                         "未登录时账号卡应显示“登录浏览器”按钮")
        self.assertGreaterEqual(r["initial"]["statusCalls"], 1)
        self.assertEqual(r["opened"]["statusCalls"],
                         r["initial"]["statusCalls"],
                         "展开卡片不应清空或重复覆盖已有登录态")
        self.assertEqual(r["opened"]["cardState"], "下载浏览器：未登录")
        self.assertEqual(r["afterLogin"]["posts"], 1)
        self.assertIn("已在浏览器打开抖音", r["afterLogin"]["toast"])
        self.assertIn("登录态保存在本机，无需重复登录",
                      r["afterLogin"]["toast"])
        self.assertEqual(r["refreshed"]["cardState"], "下载浏览器：已登录")
        self.assertEqual(r["refreshed"]["accountState"], "下载浏览器：已登录")
        self.assertTrue(r["refreshed"]["cardLoginHidden"],
                        "已登录后应隐藏“登录浏览器”按钮")
        self.assertTrue(r["refreshed"]["accountLoginHidden"])
        self.assertEqual(r["refreshed"]["statusCalls"],
                         r["initial"]["statusCalls"] + 1,
                         "行尾刷新必须重新读取浏览器登录态")

    def test_douyin_browser_saved_notice_is_shown_once_after_login(self):
        saved_hint = ("下载浏览器已登录：已保存登录状态到本机浏览器配置，"
                      "后续下载自动生效；登录一次长期有效，与官方 CLI 授权是两套独立会话。")
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status()},
            {"method": "GET", "url": "/api/douyin/official/works",
             "response": {"items": [], "has_more": False,
                          "next_max_time": None}},
            {"method": "GET", "url": "/api/douyin/browser/status",
             "responses": [
                 {"profile_exists": True, "logged_in": False,
                  "cookie_count": 0, "via": "sqlite", "reason": "cookie_absent",
                  "hint": "下载浏览器未登录，请完成一次登录"},
                 {"profile_exists": True, "logged_in": True,
                  "cookie_count": 2, "via": "dom", "reason": "dom_logged_in",
                  "hint": saved_hint},
                 {"profile_exists": True, "logged_in": True,
                  "cookie_count": 2, "via": "sqlite", "reason": "cookie_found",
                  "hint": saved_hint},
             ]},
        ])
        r = self.run_scenario("v2_douyin_browser_saved_notice", cfg)
        self.assertEqual(r["initial"]["state"], "下载浏览器：未登录")
        saved = r["saved"]
        self.assertEqual(saved["state"], "下载浏览器：已登录")
        self.assertTrue(saved["cardLoginHidden"])
        self.assertIn("已保存登录状态到本机浏览器配置，后续下载自动生效",
                      saved["toast"], "检测到登录态后必须提示已保存登录状态")
        self.assertIn("已保存登录状态到本机浏览器配置，后续下载自动生效",
                      saved["cardTitle"],
                      "登录态文案必须通过状态行提示输出到前端")
        self.assertIn("已保存登录状态到本机浏览器配置，后续下载自动生效",
                      saved["accountTitle"])
        self.assertEqual(r["repeated"]["toast"], "",
                         "已登录后重复刷新不得反复弹出保存提示")
        self.assertEqual(r["repeated"]["state"], "下载浏览器：已登录")

    def test_douyin_items_render_original_links_and_images_badge(self):
        cfg = self.config(v2Routes=[
            {"method": "GET", "url": "/api/douyin/official/status",
             "response": self._douyin_status()},
            {"method": "GET",
             "url": "/api/douyin/official/works?source=own&count=30",
             "response": {"items": [
                 {"item_id": "7300000000000000001", "title": "视频标题A",
                  "url": "https://www.douyin.com/video/7300000000000000001",
                  "create_time": 1700000000, "kind": "video"},
                 {"item_id": "7300000000000000002", "title": "图文标题B",
                  "url": "https://www.douyin.com/note/7300000000000000002",
                  "create_time": 1700000001, "kind": "images"},
             ], "has_more": False, "next_max_time": None}},
            {"method": "GET",
             "url": "/api/douyin/official/works?source=favorites&count=30",
             "response": {"items": [], "has_more": False,
                          "next_max_time": None}},
        ])
        r = self.run_scenario("v2_douyin_original_links_and_images", cfg)
        rows = r["rows"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["tag"], "A",
                         "抖音条目标题必须渲染为可点击原始链接")
        self.assertEqual(rows[0]["href"],
                         "https://www.douyin.com/video/7300000000000000001")
        self.assertEqual(rows[0]["target"], "_blank")
        self.assertEqual(rows[0]["rel"], "noopener noreferrer")
        self.assertEqual(rows[0]["badge"], "", "视频条目不加图文徽标")
        self.assertEqual(rows[1]["tag"], "A")
        self.assertEqual(rows[1]["href"],
                         "https://www.douyin.com/note/7300000000000000002")
        self.assertEqual(rows[1]["badge"], "图文",
                         "图文条目必须带蓝色“图文”小徽标")
        self.assertEqual(rows[1]["title"], "图文标题B")


if __name__ == "__main__":
    unittest.main()
