# -*- coding: utf-8 -*-
"""扩展可靠性与站点一致性行为测试。

全部离线：Node 脚本用 vm + mock fetch/chrome 驱动 extension 的真实代码，
不启动 Chrome、不访问网络；Python 只调用 metadata 的纯函数。
"""
import json
import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import metadata


def run_node(script, env=None, timeout=30):
    merged = os.environ.copy()
    merged.update(env or {})
    proc = subprocess.run(
        ["node", "-e", script], cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=merged, timeout=timeout,
    )
    if proc.returncode != 0:
        raise AssertionError(
            "Node 行为测试失败（exit %s）\nstdout:\n%s\nstderr:\n%s"
            % (proc.returncode, proc.stdout, proc.stderr)
        )
    return proc.stdout.strip()


SW_HELPER = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const plain = value => JSON.parse(JSON.stringify(value));

function loadWorker(options = {}) {
  const storage = options.storage || {};
  const badgeTexts = [];
  const badgeColors = [];
  let listener = null;
  let connectListener = null;
  const context = {
    chrome: {
      storage: {local: {
        get: async key => ({[key]: storage[key]}),
        set: async values => Object.assign(storage, values),
      }},
      runtime: {
        onMessage: {addListener: fn => { listener = fn; }},
        onConnect: {addListener: fn => { connectListener = fn; }},
      },
      action: {
        setBadgeText: ({text}) => {
          badgeTexts.push(text);
          return options.badge ? options.badge(text) : undefined;
        },
        setBadgeBackgroundColor: ({color}) => { badgeColors.push(color); },
      },
    },
    fetch: options.fetchImpl,
    AbortController,
    setTimeout: (fn, ms) => setTimeout(fn, Math.min(ms, 25)),
    clearTimeout,
    console,
    URL,
    module: {exports: {}},
    exports: {},
  };
  context.globalThis = context;
  vm.runInNewContext(
    fs.readFileSync('extension/service-worker.js', 'utf8'),
    context,
    {filename: 'service-worker.js'},
  );
  return {api: context.module.exports, storage, badgeTexts, badgeColors, listener, connectListener};
}

function send(worker, message) {
  return new Promise(resolve => {
    const returned = worker.listener(message, {}, resolve);
    assert.equal(returned, true, 'listener must keep the message channel open');
  });
}
"""

POPUP_HELPER = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const OPTION_KEYS = ['asr_enabled', 'ocr_enabled', 'vision_enabled', 'diarization_enabled'];
const plain = value => JSON.parse(JSON.stringify(value));
const EXTENSION_ID = 'a'.repeat(32);
const EXTENSION_ORIGIN = 'chrome-extension://' + EXTENSION_ID;
const DEFAULT_SETTINGS = {
  task_preset: 'asr',
  asr_enabled: true, ocr_enabled: false, vision_enabled: false, diarization_enabled: false,
  extension_origin: EXTENSION_ORIGIN, extension_token_set: true,
};
const CANONICAL_PRESETS = {
  asr: {title: '字幕转写', options: {asr_enabled: true, ocr_enabled: false, vision_enabled: false, diarization_enabled: false}},
  asr_ocr: {title: '字幕图文', options: {asr_enabled: true, ocr_enabled: true, vision_enabled: false, diarization_enabled: false}},
  ocr_vision: {title: '画面理解', options: {asr_enabled: false, ocr_enabled: true, vision_enabled: true, diarization_enabled: false}},
  interview: {title: '访谈对话', options: {asr_enabled: true, ocr_enabled: true, vision_enabled: false, diarization_enabled: true}},
  full: {title: '全量分析', options: {asr_enabled: true, ocr_enabled: true, vision_enabled: true, diarization_enabled: true}},
  custom: {title: '自定义', options: {asr_enabled: true, ocr_enabled: false, vision_enabled: false, diarization_enabled: false}},
};

function element() {
  const classes = new Set();
  return {
    value: '', checked: false, hidden: false, disabled: false,
    textContent: '', innerHTML: '', dataset: {},
    classList: {
      add(...names) { names.forEach(name => classes.add(name)); },
      remove(...names) { names.forEach(name => classes.delete(name)); },
      contains(name) { return classes.has(name); },
      toggle(name, force) {
        const on = force === undefined ? !classes.has(name) : Boolean(force);
        if (on) classes.add(name); else classes.delete(name);
        return on;
      },
    },
    listeners: {},
    addEventListener(type, handler) {
      (this.listeners[type] = this.listeners[type] || []).push(handler);
    },
    async fire(type, event) {
      let result;
      for (const handler of this.listeners[type] || []) result = await handler(event || {});
      return result;
    },
  };
}

function loadPopupHelpers() {
  const context = {console, URL, Promise, module: {exports: {}}, exports: {}};
  context.globalThis = context;
  vm.runInNewContext(
    fs.readFileSync('extension/popup.js', 'utf8'),
    context,
    {filename: 'popup.js'},
  );
  return context.module.exports;
}

function guard(ms = 2000) {
  const timer = setTimeout(() => {
    console.error('测试在 ' + ms + 'ms 内未完成，判定为无限等待');
    process.exit(1);
  }, ms);
  return () => clearTimeout(timer);
}

function loadPopup(options = {}) {
  const selectors = ['#preset', '#asr', '#ocr', '#vision', '#diarization', '#summary',
    '#custom', '#cloud', '#visionConsent', '#process', '#reprocess', '#retrySettings',
    '#status', '#pairToken', '#video', '#pair', '#openConsole', '#openConsolePair',
    '#pairing', '#pairStatus', '#recent', '#recentList', '#recentEmpty',
    '#refreshRecent', '#serverUrl', '#saveServer', '#detectServer', '#serverHint'];
  const elements = new Map(selectors.map(selector => [selector, element()]));
  elements.get('#asr').checked = true;
  elements.get('#pairStatus').hidden = true;
  elements.get('#pairing').open = false;
  const storage = options.storage || {};
  const writes = [];
  const messages = [];
  const settingsWrites = [];
  const created = [];
  const ports = [];
  const chrome = {
    storage: {local: {
      get: async key => {
        if (Array.isArray(key)) {
          return Object.fromEntries(key.map(name => [name, storage[name]]));
        }
        if (key && typeof key === 'object') {
          return Object.fromEntries(Object.entries(key).map(
            ([name, fallback]) => [name, storage[name] === undefined ? fallback : storage[name]]));
        }
        return {[key]: storage[key]};
      },
      set: async values => {
        Object.assign(storage, values);
        writes.push({...values});
      },
    }},
    action: {setBadgeText: async () => {}},
    runtime: {
      id: EXTENSION_ID,
      sendMessage: async message => {
        messages.push(message);
        if (options.onMessage) {
          const handled = options.onMessage(message, messages.length);
          if (handled !== undefined) return handled;
        }
        if (message.type === 'GET_SETTINGS') {
          if (options.settingsError) return {ok: false, error: options.settingsError};
          return {ok: true, result: {...DEFAULT_SETTINGS, ...(options.settings || {})}};
        }
        if (message.type === 'PUT_SETTINGS') {
          settingsWrites.push({...(message.values || {})});
          if (options.putSettingsError) return {ok: false, error: options.putSettingsError};
          return {ok: true, result: {}};
        }
        if (message.type === 'GET_RECENT_TASKS') {
          if (options.recentError) return {ok: false, error: options.recentError};
          return {ok: true, result: {items: options.recentItems || []}};
        }
        if (message.type === 'CHECK_PAGE_STATUS') {
          return {ok: true, result: {processed: false}};
        }
        if (!options.sendMessage) return {ok: true, result: {id: 'vid-1'}};
        return options.sendMessage(message);
      },
      connect: info => {
        const port = {
          name: info && info.name,
          disconnected: false,
          listeners: [],
          onDisconnect: {addListener(fn) { port.listeners.push(fn); }},
          disconnect() { this.disconnected = true; },
          drop() {
            chrome.runtime.lastError = {message: 'The message port closed before a response was received.'};
            try {
              for (const fn of [...port.listeners]) fn(port);
            } finally {
              chrome.runtime.lastError = undefined;
            }
          },
        };
        ports.push(port);
        return port;
      },
    },
    tabs: {
      query: async () => {
        if (options.tabsQuery) return options.tabsQuery();
        return [options.tab || {
          id: 1,
          url: 'https://www.bilibili.com/video/BV1xx411c7mD',
        }];
      },
      sendMessage: async (tabId, message) => {
        if (options.tabsSendMessage) return options.tabsSendMessage(tabId, message);
        if (options.videoError) throw options.videoError;
        return options.videoInfo || {
          url: 'https://www.bilibili.com/video/BV1xx411c7mD',
          title: '测试视频',
          platform: 'www.bilibili.com',
        };
      },
      create: async createOptions => { created.push(createOptions); },
    },
  };
  const document = {querySelector: selector => {
    if (!elements.has(selector)) elements.set(selector, element());
    return elements.get(selector);
  }};
  const context = {
    chrome, document, console,
    setTimeout: (fn, ms) => setTimeout(fn, Math.min(ms, 25)),
    clearTimeout, URL, Promise,
    module: {exports: {}}, exports: {},
  };
  context.globalThis = context;
  const source = fs.readFileSync('extension/presets.js', 'utf8')
    + '\nObject.assign(VideoPresets, ' + JSON.stringify(CANONICAL_PRESETS) + ');'
    + '\n' + fs.readFileSync('extension/popup.js', 'utf8');
  vm.runInNewContext(source, context, {filename: 'popup.js'});
  return {
    api: context.module.exports,
    el: selector => elements.get(selector),
    messages, writes, settingsWrites, ports, created, storage,
    ready: context.module.exports.ready || Promise.resolve(),
  };
}
"""


class SiteConsistencyTest(unittest.TestCase):
    URLS = (
        "https://www.bilibili.com/video/BV1xx411c7mD?p=3&t=42&spm_id_from=333.999&vd_source=abc",
        "https://www.bilibili.com/video/av170001?p=3&t=42&share_source=copy_web",
        "https://www.bilibili.com/video/av170001",
        "https://www.bilibili.com/video/AV170001?p=1",
        "https://www.bilibili.com/list/watchlater?bvid=BV1xx411c7mD&p=3",
        "https://b23.tv/AbCdEf?share_source=copy_web&spm_id_from=333.999",
        "https://bili2233.cn/AbCdEf?foo=bar",
        "https://www.douyin.com/video/7345678901234567890?previous_page=app_code_link",
        "https://www.douyin.com/note/7345678901234567890?foo=bar",
        "https://www.douyin.com/jingxuan?modal_id=7345678901234567890&utm_source=copy",
        "https://www.douyin.com/video/1111111111?modal_id=7345678901234567890",
        "https://v.douyin.com/iRNBho6/?utm_source=copy&share_source=copy_web",
        "https://www.iesdouyin.com/share/video/7300000000000000000/?region=CN",
        "https://www.youtube.com/watch?v=AbCdEf&t=10&utm_source=share",
        "https://www.youtube.com/shorts/AbCdEf?feature=share",
        "https://youtu.be/AbCdEf?t=10",
        "https://www.youtube.com/embed/AbCdEf",
        "https://www.youtube.com/live/AbCdEf?si=tracking",
        "https://www.youtube-nocookie.com/embed/AbCdEf",
        "https://x.com/user/status/1234567890?s=20&t=abc",
        "https://twitter.com/user/status/1234567890/photo/1",
        "https://mobile.twitter.com/user/statuses/1234567890",
        "https://x.com/i/web/status/1234567890",
        "https://x.com/i/status/1234567890",
        # X 主页/搜索页不是视频：Python 与插件都必须返回空，由 create 明确拒绝。
        "https://x.com/user",
        "https://x.com/search?q=test",
        # B站搜索页不是视频：Python 与插件都必须返回空，由 create 明确拒绝。
        "https://search.bilibili.com/all?keyword=BV1xx411c7mD&page=2",
        "https://www.bilibili.com/search?keyword=BV1xx411c7mD",
        "https://www.bilibili.com/search?bvid=BV1xx411c7mD",
    )

    def test_canonicalize_matches_python_normalize_url(self):
        script = r"""
const sites = require('./extension/sites.js');
const urls = JSON.parse(process.env.CANONICAL_URLS);
process.stdout.write(JSON.stringify(urls.map(sites.canonicalize)));
"""
        actual = json.loads(run_node(script, {"CANONICAL_URLS": json.dumps(self.URLS)}))
        for url, js_value in zip(self.URLS, actual):
            with self.subTest(url=url):
                self.assertEqual(js_value, metadata.normalize_url(url))

    def test_bilibili_identity_and_blank_params_stay_in_sync(self):
        urls = (
            "https://www.bilibili.com/video/BV1xx411c7mD?bvid=BV1xx411c7mD&avid=170001&id=7&v=xyz&p=2&t=9",
            "https://www.bilibili.com/video/av170001?bvid=BV1xx411c7mD&avid=170001&id=7&v=xyz&p=2&t=9",
            "https://www.bilibili.com/video/BV1xx411c7mD?p=&t=42&v=",
            "https://www.bilibili.com/list/watchlater?bvid=BV1xx411c7mD&p=3&spm_id_from=333.999",
        )
        script = r"""
const sites = require('./extension/sites.js');
const urls = JSON.parse(process.env.CANONICAL_URLS);
process.stdout.write(JSON.stringify(urls.map(sites.canonicalize)));
"""
        actual = json.loads(run_node(script, {"CANONICAL_URLS": json.dumps(urls)}))
        for url, js_value in zip(urls, actual):
            with self.subTest(url=url):
                self.assertEqual(js_value, metadata.normalize_url(url))

    def test_content_script_registers_only_in_the_top_frame(self):
        script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function load(topIsSelf) {
  let listener = null;
  const window = {top: null};
  window.top = topIsSelf ? window : {};
  const context = {
    window,
    location: {href: 'https://www.bilibili.com/video/BV1xx411c7mD'},
    document: {title: '视频标题'},
    VideoSites: {canonicalize: () => 'https://www.bilibili.com/video/BV1xx411c7mD'},
    chrome: {runtime: {onMessage: {addListener: fn => { listener = fn; }}}},
    module: {exports: {}}, exports: {}, console,
  };
  context.globalThis = context;
  vm.runInNewContext(fs.readFileSync('extension/content.js', 'utf8'), context,
                     {filename: 'content.js'});
  return listener;
}

assert.equal(typeof load(true), 'function', '顶层文档必须响应弹窗消息');
assert.equal(load(false), null, 'iframe 内不得注册内容脚本监听器');
"""
        run_node(script)


class ServiceWorkerBehaviorTest(unittest.TestCase):
    def test_settings_read_uses_authenticated_get_without_body(self):
        script = SW_HELPER + r"""
(async () => {
  const calls = [];
  const worker = loadWorker({
    storage: {pairToken: 'pair-token'},
    fetchImpl: async (url, options) => {
      calls.push({url, options});
      return {ok: true, status: 200, json: async () => ({
        task_preset: 'ocr_vision', asr_enabled: false, ocr_enabled: true,
        vision_enabled: true, diarization_enabled: false,
      })};
    },
  });
  const reply = await send(worker, {type: 'GET_SETTINGS'});
  assert.equal(reply.ok, true);
  assert.equal(reply.result.task_preset, 'ocr_vision');
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, 'http://127.0.0.1:8000/api/settings');
  assert.equal(calls[0].options.method, 'GET');
  assert.equal(calls[0].options.headers.Authorization, 'Bearer pair-token');
  assert.equal(calls[0].options.body, undefined, 'GET must not send a body');
  assert.ok(calls[0].options.signal, 'fetch must receive an AbortSignal');
  assert.deepEqual(worker.badgeTexts, [], '读取设置成功不得留下常驻英文徽标');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_settings_write_puts_values_and_requires_pairing(self):
        script = SW_HELPER + r"""
(async () => {
  const calls = [];
  const worker = loadWorker({
    storage: {pairToken: 'pair-token'},
    fetchImpl: async (url, options) => {
      calls.push({url, options});
      return {ok: true, status: 200, json: async () => ({task_preset: 'custom'})};
    },
  });
  const reply = await send(worker, {
    type: 'PUT_SETTINGS',
    values: {task_preset: 'custom', asr_enabled: true, ocr_enabled: true,
             vision_enabled: false, diarization_enabled: false},
  });
  assert.equal(reply.ok, true);
  assert.equal(calls[0].url, 'http://127.0.0.1:8000/api/settings');
  assert.equal(calls[0].options.method, 'PUT');
  assert.equal(calls[0].options.headers.Authorization, 'Bearer pair-token');
  assert.deepEqual(JSON.parse(calls[0].options.body), {values: {
    task_preset: 'custom', asr_enabled: true, ocr_enabled: true,
    vision_enabled: false, diarization_enabled: false,
  }});
  assert.ok(calls[0].options.signal);

  const unpaired = loadWorker({
    fetchImpl: async () => ({ok: false, status: 401, json: async () => ({})}),
  });
  const rejected = await send(unpaired, {type: 'PUT_SETTINGS', values: {task_preset: 'asr'}});
  assert.equal(rejected.ok, false);
  assert.match(rejected.error, /未配对|失效/);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_submit_uses_pair_token_and_abort_signal(self):
        script = SW_HELPER + r"""
(async () => {
  const calls = [];
  const worker = loadWorker({
    storage: {pairToken: 'pair-token'},
    fetchImpl: async (url, options) => {
      calls.push({url, options});
      return {ok: true, status: 200, json: async () => ({id: 'vid-1', reused: true, status: 'done'})};
    },
  });
  const reply = await send(worker, {
    type: 'SUBMIT_VIDEO',
    url: 'https://www.bilibili.com/video/BV1xx411c7mD',
    options: {asr_enabled: true, ocr_enabled: false},
  });
  assert.equal(reply.ok, true);
  assert.equal(reply.result.id, 'vid-1');
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, 'http://127.0.0.1:8000/api/videos');
  assert.equal(calls[0].options.method, 'POST');
  assert.equal(calls[0].options.headers.Authorization, 'Bearer pair-token');
  assert.ok(calls[0].options.signal, 'fetch must receive an AbortSignal');
  assert.deepEqual(JSON.parse(calls[0].options.body), {
    url: 'https://www.bilibili.com/video/BV1xx411c7mD',
    asr_enabled: true,
    ocr_enabled: false,
  });
  assert.deepEqual(worker.badgeTexts, [], '提交成功不得留下常驻英文徽标');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_timeout_aborts_and_maps_to_chinese(self):
        script = SW_HELPER + r"""
(async () => {
  let aborted = false;
  const worker = loadWorker({
    storage: {pairToken: 'pair-token'},
    fetchImpl: (url, options) => new Promise((resolve, reject) => {
      assert.ok(options.signal, 'fetch must receive an AbortSignal');
      options.signal.addEventListener('abort', () => {
        aborted = true;
        const error = new Error('The operation was aborted.');
        error.name = 'AbortError';
        reject(error);
      });
    }),
  });
  const reply = await send(worker, {
    type: 'SUBMIT_VIDEO',
    url: 'https://www.bilibili.com/video/BV1xx411c7mD',
    options: {asr_enabled: true},
  });
  assert.equal(reply.ok, false);
  assert.match(reply.error, /本机服务响应超时/);
  assert.match(reply.error, /40\s*秒/);
  assert.equal(aborted, true);
  assert.equal(worker.badgeTexts.includes('ERR'), false, '失败不得留下常驻英文徽标');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_cancellation_maps_to_chinese(self):
        script = SW_HELPER + r"""
(async () => {
  const worker = loadWorker({
    fetchImpl: async () => {
      const error = new Error('The operation was aborted.');
      error.name = 'AbortError';
      throw error;
    },
  });
  const reply = await send(worker, {
    type: 'SUBMIT_VIDEO',
    url: 'https://www.bilibili.com/video/BV1xx411c7mD',
    options: {asr_enabled: true},
  });
  assert.equal(reply.ok, false);
  assert.match(reply.error, /已取消|取消/);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_network_failure_maps_to_chinese(self):
        script = SW_HELPER + r"""
(async () => {
  const worker = loadWorker({
    fetchImpl: async () => { throw new TypeError('fetch failed'); },
  });
  const reply = await send(worker, {
    type: 'SUBMIT_VIDEO',
    url: 'https://www.bilibili.com/video/BV1xx411c7mD',
    options: {asr_enabled: true},
  });
  assert.equal(reply.ok, false);
  assert.match(reply.error, /无法连接本机服务/);
  assert.match(reply.error, /视频信息提取台/);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_http_errors_keep_backend_detail_or_map_to_chinese(self):
        script = SW_HELPER + r"""
(async () => {
  const detailWorker = loadWorker({
    fetchImpl: async () => ({
      ok: false, status: 400,
      json: async () => ({detail: '字幕转写、画面文字转写和画面语义转写不能同时关闭'}),
    }),
  });
  let reply = await send(detailWorker, {type: 'SUBMIT_VIDEO', url: 'x', options: {}});
  assert.equal(reply.ok, false);
  assert.equal(reply.error, '字幕转写、画面文字转写和画面语义转写不能同时关闭');

  const unpairedWorker = loadWorker({
    fetchImpl: async () => ({ok: false, status: 401, json: async () => ({})}),
  });
  reply = await send(unpairedWorker, {type: 'SUBMIT_VIDEO', url: 'x', options: {}});
  assert.equal(reply.ok, false);
  assert.match(reply.error, /未配对|失效/);

  const brokenWorker = loadWorker({
    fetchImpl: async () => ({
      ok: false, status: 500,
      json: async () => { throw new Error('not json'); },
    }),
  });
  reply = await send(brokenWorker, {type: 'REPROCESS_VIDEO', id: 'vid-1', options: {}});
  assert.equal(reply.ok, false);
  assert.match(reply.error, /本机服务返回错误/);
  assert.match(reply.error, /500/);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_http_403_reply_keeps_the_status_for_pairing_recovery(self):
        script = SW_HELPER + r"""
(async () => {
  const worker = loadWorker({
    fetchImpl: async () => ({ok: false, status: 403, json: async () => ({detail: '插件未配对'})}),
  });
  const reply = await send(worker, {type: 'SUBMIT_VIDEO', url: 'x', options: {}});
  assert.equal(reply.ok, false);
  assert.equal(reply.status, 403, '弹窗需要状态码才能展开配对区');
  assert.match(reply.error, /未配对/);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_pair_posts_token_without_auth_and_persists_only_on_success(self):
        script = SW_HELPER + r"""
(async () => {
  const calls = [];
  const storage = {pairToken: 'old-token'};
  const worker = loadWorker({
    storage,
    fetchImpl: async (url, options) => {
      calls.push({url, options});
      return {ok: true, status: 200, json: async () => ({
        ok: true, access_token: 'install-token', origin: 'chrome-extension://aaaa',
      })};
    },
  });
  const reply = await send(worker, {type: 'PAIR', token: 'new-token'});
  assert.equal(reply.ok, true);
  assert.equal(calls[0].url, 'http://127.0.0.1:8000/api/extension/pair');
  assert.equal(calls[0].options.headers.Authorization, undefined);
  const posted = JSON.parse(calls[0].options.body);
  assert.equal(posted.token, 'new-token');
  assert.equal(posted.upgrade, true, '配对必须显式要求换发独立令牌');
  assert.equal(storage.pairToken, 'install-token');

  const missingStorage = {pairToken: 'old-token'};
  const missing = loadWorker({
    storage: missingStorage,
    fetchImpl: async () => ({
      ok: true, status: 200, json: async () => ({ok: true, upgraded: false}),
    }),
  });
  const missingReply = await send(missing, {type: 'PAIR', token: 'new-token'});
  assert.equal(missingReply.ok, false, '缺少独立令牌时不得回退保存配对码');
  assert.equal(missingStorage.pairToken, 'old-token');

  const rejectedStorage = {pairToken: 'old-token'};
  const rejected = loadWorker({
    storage: rejectedStorage,
    fetchImpl: async () => ({
      ok: false, status: 403, json: async () => ({detail: '配对码无效'}),
    }),
  });
  const rejectedReply = await send(rejected, {type: 'PAIR', token: 'wrong'});
  assert.equal(rejectedReply.ok, false);
  assert.equal(rejectedReply.error, '配对码无效');
  assert.equal(rejectedStorage.pairToken, 'old-token');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_badge_updates_never_block_the_reply(self):
        script = SW_HELPER + r"""
(async () => {
  const hanging = loadWorker({
    fetchImpl: async () => ({ok: true, status: 200, json: async () => ({id: 'vid-1'})}),
    badge: () => new Promise(() => {}),
  });
  const reply = await send(hanging, {type: 'SUBMIT_VIDEO', url: 'x', options: {}});
  assert.equal(reply.ok, true);
  assert.equal(reply.result.id, 'vid-1');

  const broken = loadWorker({
    fetchImpl: async () => ({ok: true, status: 200, json: async () => ({id: 'vid-2'})}),
    badge: () => { throw new Error('badge unavailable'); },
  });
  const second = await send(broken, {type: 'SUBMIT_VIDEO', url: 'x', options: {}});
  assert.equal(second.ok, true);
  assert.equal(second.result.id, 'vid-2');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_keepalive_port_is_registered_without_changing_message_protocol(self):
        script = SW_HELPER + r"""
(async () => {
  const worker = loadWorker({
    fetchImpl: async () => ({ok: true, status: 200, json: async () => ({id: 'vid-1'})}),
  });
  assert.equal(typeof worker.connectListener, 'function', 'must register onConnect');
  let disconnectHandler = null;
  worker.connectListener({
    name: 'keepalive',
    onDisconnect: {addListener: fn => { disconnectHandler = fn; }},
  });
  assert.equal(typeof disconnectHandler, 'function', 'keepalive port must keep its disconnect listener');
  worker.connectListener({name: 'other'});
  const reply = await send(worker, {type: 'SUBMIT_VIDEO', url: 'x', options: {}});
  assert.equal(reply.ok, true);
  assert.equal(reply.result.id, 'vid-1');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_validation_detail_arrays_do_not_render_object_object(self):
        script = SW_HELPER + r"""
(async () => {
  const worker = loadWorker({
    fetchImpl: async () => ({
      ok: false, status: 422,
      json: async () => ({detail: [
        {loc: ['body', 'url'], msg: '请输入有效的视频链接', type: 'value_error'},
        {loc: ['body', 'asr_enabled'], msg: '必须为布尔值', type: 'type_error'},
      ]}),
    }),
  });
  const reply = await send(worker, {type: 'SUBMIT_VIDEO', url: 'x', options: {}});
  assert.equal(reply.ok, false);
  assert.match(reply.error, /请输入有效的视频链接/);
  assert.match(reply.error, /url/);
  assert.match(reply.error, /必须为布尔值/);
  assert.doesNotMatch(reply.error, /\[object Object\]/);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)


    def test_health_checks_service_identity_and_returns_version(self):
        script = SW_HELPER + r"""
(async () => {
  const calls = [];
  const worker = loadWorker({
    storage: {pairToken: 'pair-token'},
    fetchImpl: async (url, options) => {
      calls.push({url, options});
      return {ok: true, status: 200, json: async () => ({
        service: 'video-asr', status: 'ok', version: '2.0.0',
      })};
    },
  });
  const reply = await send(worker, {type: 'GET_HEALTH'});
  assert.equal(reply.ok, true);
  assert.deepEqual(plain(reply.result), {
    service: 'video-asr', status: 'ok', version: '2.0.0',
    server: 'http://127.0.0.1:8000',
  });
  assert.equal(calls[0].url, 'http://127.0.0.1:8000/healthz');
  assert.equal(calls[0].options.method, 'GET');
  assert.equal(calls[0].options.headers.Authorization, undefined,
               '健康检查不得携带 Bearer');
  assert.equal(calls[0].options.body, undefined);
  assert.ok(calls[0].options.signal);
  assert.deepEqual(worker.badgeTexts, [], '健康检查成功不得留下常驻英文徽标');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_health_rejects_a_foreign_service_and_probes_fallback_ports(self):
        script = SW_HELPER + r"""
(async () => {
  const wrong = loadWorker({
    fetchImpl: async () => ({ok: true, status: 200, json: async () => ({
      service: 'some-other-app', status: 'ok',
    })}),
  });
  const rejected = await send(wrong, {type: 'GET_HEALTH'});
  assert.equal(rejected.ok, false);
  assert.match(rejected.error, /不是视频信息提取台服务/);

  const probed = [];
  const fallback = loadWorker({
    fetchImpl: async url => {
      probed.push(url);
      if (url === 'http://127.0.0.1:8010/healthz') {
        return {ok: true, status: 200, json: async () => ({
          service: 'video-asr', status: 'ok', version: '2.0.0',
        })};
      }
      return {ok: false, status: 404, json: async () => ({})};
    },
  });
  const found = await send(fallback, {type: 'GET_HEALTH', probe: true});
  assert.equal(found.ok, true);
  assert.equal(found.result.server, 'http://127.0.0.1:8010');
  assert.equal(found.result.version, '2.0.0');
  assert.ok(probed.length >= 4, '应逐个端口探测到 8010');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_detect_probes_8000_through_8020_and_keeps_extra_ports(self):
        script = SW_HELPER + r"""
(async () => {
  const probed = [];
  const worker = loadWorker({
    fetchImpl: async url => {
      probed.push(url);
      return {ok: false, status: 404, json: async () => ({})};
    },
  });
  const reply = await send(worker, {type: 'GET_HEALTH', probe: true});
  assert.equal(reply.ok, false);
  assert.match(reply.error, /未检测到本机视频信息提取台服务/);
  const ports = new Set(probed.map(url => {
    const match = /^http:\/\/127\.0\.0\.1:(\d+)\/healthz$/.exec(url);
    return match ? Number(match[1]) : 0;
  }).filter(Boolean));
  for (let port = 8000; port <= 8020; port += 1) {
    assert.ok(ports.has(port), '自动检测必须覆盖端口 ' + port);
  }
  for (const port of [8080, 8081, 8888, 9000]) {
    assert.ok(ports.has(port), '额外备用端口 ' + port + ' 不得丢失');
  }
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_manual_server_save_checks_health_identity_before_storing(self):
        script = SW_HELPER + r"""
(async () => {
  const calls = [];
  const storage = {};
  const worker = loadWorker({
    storage,
    fetchImpl: async (url, options) => {
      calls.push({url, options});
      return {ok: true, status: 200, headers: {'X-App-Version': '2.5.0'},
        json: async () => ({service: 'video-asr', status: 'ok'})};
    },
  });
  const saved = await send(worker, {
    type: 'SET_SERVER_URL', serverUrl: 'http://localhost:8123/',
  });
  assert.equal(saved.ok, true);
  assert.equal(saved.result.serverUrl, 'http://localhost:8123');
  assert.equal(saved.result.version, '2.5.0');
  assert.equal(storage.serverUrl, 'http://localhost:8123');
  assert.equal(calls.length, 1, '保存前必须且只做一次健康检查');
  assert.equal(calls[0].url, 'http://localhost:8123/healthz');
  assert.equal(calls[0].options.method, 'GET');
  assert.equal(calls[0].options.headers.Authorization, undefined,
               '健康检查不得携带 Bearer');

  const foreignStorage = {};
  const foreign = loadWorker({
    storage: foreignStorage,
    fetchImpl: async () => ({ok: true, status: 200, json: async () => ({
      service: 'some-other-app', status: 'ok',
    })}),
  });
  const rejected = await send(foreign, {
    type: 'SET_SERVER_URL', serverUrl: 'http://127.0.0.1:8123',
  });
  assert.equal(rejected.ok, false);
  assert.match(rejected.error, /不是视频信息提取台服务/);
  assert.equal(foreignStorage.serverUrl, undefined, '身份不匹配时不得落库');

  const offlineStorage = {serverUrl: 'http://127.0.0.1:8000'};
  const offline = loadWorker({
    storage: offlineStorage,
    fetchImpl: async () => { throw new TypeError('fetch failed'); },
  });
  const failed = await send(offline, {
    type: 'SET_SERVER_URL', serverUrl: 'http://127.0.0.1:8123',
  });
  assert.equal(failed.ok, false);
  assert.match(failed.error, /无法连接本机服务/);
  assert.equal(offlineStorage.serverUrl, 'http://127.0.0.1:8000',
               '验证失败时不得覆盖已保存地址');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_health_reads_version_from_the_response_header(self):
        script = SW_HELPER + r"""
(async () => {
  const worker = loadWorker({
    fetchImpl: async () => ({
      ok: true, status: 200, headers: {'X-App-Version': '2.4.1'},
      json: async () => ({service: 'video-asr', status: 'ok'}),
    }),
  });
  const reply = await send(worker, {type: 'GET_HEALTH'});
  assert.equal(reply.ok, true);
  assert.equal(reply.result.version, '2.4.1', '健康检查必须能读取 X-App-Version 响应头');

  const headersLike = loadWorker({
    fetchImpl: async () => ({
      ok: true, status: 200, headers: new Headers({'X-App-Version': '3.0.0'}),
      json: async () => ({service: 'video-asr', status: 'ok'}),
    }),
  });
  const second = await send(headersLike, {type: 'GET_HEALTH'});
  assert.equal(second.ok, true);
  assert.equal(second.result.version, '3.0.0', 'Headers.get 读取也必须兼容');

  const body = loadWorker({
    fetchImpl: async () => ({
      ok: true, status: 200,
      json: async () => ({service: 'video-asr', status: 'ok', version: '9.9.9'}),
    }),
  });
  const third = await send(body, {type: 'GET_HEALTH'});
  assert.equal(third.result.version, '9.9.9', '响应体版本优先于响应头');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_recent_tasks_returns_five_clamped_summaries(self):
        script = SW_HELPER + r"""
(async () => {
  const calls = [];
  const items = Array.from({length: 7}, (_, index) => ({
    id: 'vid-' + index,
    title: '视频' + index,
    status: index % 2 ? 'processing' : 'done',
    progress: index === 0 ? 42.6 : index === 1 ? 140 : index === 2 ? -3 : 55,
    source: 'https://example.com/' + index,
    internal: 'not exposed',
  }));
  const worker = loadWorker({
    storage: {pairToken: 'pair-token'},
    fetchImpl: async (url, options) => {
      calls.push({url, options});
      return {ok: true, status: 200, json: async () => ({items})};
    },
  });
  const reply = await send(worker, {type: 'GET_RECENT_TASKS'});
  assert.equal(reply.ok, true);
  assert.equal(reply.result.items.length, 5);
  assert.deepEqual(plain(reply.result.items[0]), {
    id: 'vid-0', title: '视频0', status: 'done', progress: 43,
    source: 'https://example.com/0',
  });
  assert.equal(reply.result.items[1].progress, 100);
  assert.equal(reply.result.items[2].progress, 0);
  assert.ok(reply.result.items.every(item => !('internal' in item)));
  assert.equal(calls[0].url, 'http://127.0.0.1:8000/api/videos');
  assert.equal(calls[0].options.method, 'GET');
  assert.equal(calls[0].options.headers.Authorization, 'Bearer pair-token');
  assert.equal(calls[0].options.body, undefined);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_page_status_marks_the_badge_only_when_already_processed(self):
        script = SW_HELPER + r"""
(async () => {
  const url = 'https://www.bilibili.com/video/BV1xx411c7mD';
  const worker = loadWorker({
    storage: {pairToken: 'pair-token'},
    fetchImpl: async () => ({ok: true, status: 200, json: async () => ({items: [{
      id: 'vid-1', title: '已处理', status: 'processing', progress: 42, source: url,
    }]})}),
  });
  const reply = await send(worker, {type: 'CHECK_PAGE_STATUS', url});
  assert.equal(reply.ok, true);
  assert.equal(reply.result.processed, true);
  assert.equal(reply.result.id, 'vid-1');
  assert.equal(reply.result.status, 'processing');
  assert.equal(reply.result.progress, 42);
  assert.deepEqual(worker.badgeTexts, ['✓'], '已处理页面必须显示徽标提示');

  const fresh = loadWorker({
    storage: {pairToken: 'pair-token'},
    fetchImpl: async () => ({ok: true, status: 200, json: async () => ({items: [{
      id: 'vid-2', title: '别的视频', status: 'done', progress: 100,
      source: 'https://www.bilibili.com/video/BV1other',
    }]})}),
  });
  const missing = await send(fresh, {type: 'CHECK_PAGE_STATUS', url});
  assert.equal(missing.result.processed, false);
  assert.deepEqual(fresh.badgeTexts, [''], '未处理页面应清空徽标');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_badge_only_marks_processed_pages_and_never_shows_ok_or_err(self):
        script = SW_HELPER + r"""
(async () => {
  const url = 'https://www.bilibili.com/video/BV1xx411c7mD';
  const okWorker = () => loadWorker({
    storage: {pairToken: 'pair-token'},
    fetchImpl: async requestUrl => {
      if (requestUrl.endsWith('/healthz')) {
        return {ok: true, status: 200, json: async () => ({service: 'video-asr', status: 'ok'})};
      }
      if (requestUrl.endsWith('/api/videos')) {
        return {ok: true, status: 200, json: async () => ({items: [{id: 'vid-1', status: 'done', source: url}]})};
      }
      return {ok: true, status: 200, json: async () => ({id: 'vid-1', task_preset: 'asr'})};
    },
  });

  const successes = [
    {type: 'GET_SETTINGS'},
    {type: 'PUT_SETTINGS', values: {task_preset: 'asr'}},
    {type: 'GET_RECENT_TASKS'},
    {type: 'GET_HEALTH'},
    {type: 'SUBMIT_VIDEO', url, options: {}},
    {type: 'REPROCESS_VIDEO', id: 'vid-1', options: {}},
  ];
  for (const message of successes) {
    const worker = okWorker();
    const reply = await send(worker, message);
    assert.equal(reply.ok, true, message.type + ' 应成功');
    assert.deepEqual(worker.badgeTexts, [], message.type + ' 成功不得写徽标');
  }
  for (const type of ['OK', 'ERR']) {
    assert.equal(okWorker().badgeTexts.includes(type), false);
  }

  const failures = [
    {message: {type: 'SUBMIT_VIDEO', url: 'x', options: {}},
     fetchImpl: async () => ({ok: false, status: 403, json: async () => ({detail: '插件未配对'})})},
    {message: {type: 'GET_SETTINGS'},
     fetchImpl: async () => { throw new TypeError('fetch failed'); }},
    {message: {type: 'SUBMIT_VIDEO', url: 'x', options: {}},
     fetchImpl: async () => ({ok: false, status: 500, json: async () => ({})})},
  ];
  for (const item of failures) {
    const worker = loadWorker({fetchImpl: item.fetchImpl});
    const reply = await send(worker, item.message);
    assert.equal(reply.ok, false);
    assert.equal(worker.badgeTexts.includes('ERR'), false,
                 item.message.type + ' 失败不得留下常驻英文徽标');
    assert.equal(worker.badgeTexts.includes('OK'), false);
  }

  const processed = okWorker();
  await send(processed, {type: 'CHECK_PAGE_STATUS', url});
  assert.deepEqual(processed.badgeTexts, ['✓']);
  assert.deepEqual(processed.badgeColors, ['#1d4ed8'], '已处理徽标必须是蓝色 ✓');

  const unpaired = loadWorker({
    storage: {pairToken: 'pair-token'},
    fetchImpl: async () => ({ok: false, status: 403, json: async () => ({detail: '插件未配对'})}),
  });
  const failedCheck = await send(unpaired, {type: 'CHECK_PAGE_STATUS', url});
  assert.equal(failedCheck.ok, false);
  assert.deepEqual(unpaired.badgeTexts, [''], '检查失败应清空徽标而不是留下 ERR');
  assert.deepEqual(unpaired.badgeColors, []);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_server_url_validation_keeps_bearer_on_loopback_only(self):
        script = SW_HELPER + r"""
(async () => {
  const storage = {};
  const worker = loadWorker({
    storage,
    fetchImpl: async url => {
      assert.equal(url, 'http://localhost:8123/healthz');
      return {ok: true, status: 200, json: async () => ({
        service: 'video-asr', status: 'ok',
      })};
    },
  });
  const saved = await send(worker, {
    type: 'SET_SERVER_URL', serverUrl: 'http://localhost:8123/',
  });
  assert.equal(saved.ok, true);
  assert.equal(saved.result.serverUrl, 'http://localhost:8123');
  assert.equal(storage.serverUrl, 'http://localhost:8123');

  const rejected = [
    'https://127.0.0.1:8000',
    'http://127.0.0.1',
    'http://127.0.0.1:0',
    'http://127.0.0.1:70000',
    'http://127.0.0.1:8000/api',
    'http://192.168.1.5:8000',
    'http://evil.example.com:8000',
    'ftp://127.0.0.1:8000',
  ];
  for (const bad of rejected) {
    const reply = await send(worker, {type: 'SET_SERVER_URL', serverUrl: bad});
    assert.equal(reply.ok, false, bad + ' 必须被拒绝');
    assert.match(reply.error, /仅支持/, bad);
  }
  assert.equal(storage.serverUrl, 'http://localhost:8123', '非法地址不得覆盖已保存值');

  const calls = [];
  const moved = loadWorker({
    storage: {pairToken: 'pair-token', serverUrl: 'http://127.0.0.1:8123'},
    fetchImpl: async (url, options) => {
      calls.push({url, options});
      return {ok: true, status: 200, json: async () => ({task_preset: 'asr'})};
    },
  });
  await send(moved, {type: 'GET_SETTINGS'});
  assert.equal(calls[0].url, 'http://127.0.0.1:8123/api/settings');
  assert.equal(calls[0].options.headers.Authorization, 'Bearer pair-token');

  const publicStorage = [];
  const unsafe = loadWorker({
    storage: {pairToken: 'secret', serverUrl: 'https://evil.example.com:8443'},
    fetchImpl: async (url, options) => {
      publicStorage.push({url, options});
      return {ok: true, status: 200, json: async () => ({task_preset: 'asr'})};
    },
  });
  await send(unsafe, {type: 'GET_SETTINGS'});
  assert.equal(publicStorage[0].url, 'http://127.0.0.1:8000/api/settings',
               '非法保存值必须退回默认回环地址');
  assert.equal(publicStorage[0].options.headers.Authorization, 'Bearer secret');
  assert.doesNotMatch(publicStorage[0].url, /evil\.example\.com/);

  let fetched = 0;
  const direct = loadWorker({fetchImpl: async () => {
    fetched += 1;
    return {ok: true, status: 200, json: async () => ({})};
  }});
  let error = null;
  try {
    await direct.api.request('/api/settings', 'GET', null, true, 1000,
                              'http://evil.example.com:8000');
  } catch (caught) { error = caught; }
  assert.ok(error, '显式公网地址必须被拒绝');
  assert.match(error.message, /仅支持/);
  assert.equal(fetched, 0, '拒绝必须发生在 fetch 之前');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_pair_stores_the_issued_install_token(self):
        script = SW_HELPER + r"""
(async () => {
  const calls = [];
  const storage = {pairToken: 'old-token'};
  const worker = loadWorker({
    storage,
    fetchImpl: async (url, options) => {
      calls.push({url, options});
      return {ok: true, status: 200, json: async () => ({
        ok: true, access_token: 'install-token', origin: 'chrome-extension://aaaa',
      })};
    },
  });
  const reply = await send(worker, {type: 'PAIR', token: 'short-code'});
  assert.equal(reply.ok, true);
  const posted = JSON.parse(calls[0].options.body);
  assert.equal(posted.token, 'short-code');
  assert.equal(posted.upgrade, true, '短码只换令牌，不能直接当 Bearer');
  assert.equal(calls[0].url, 'http://127.0.0.1:8000/api/extension/pair');
  assert.equal(storage.pairToken, 'install-token',
               '颁发独立令牌时必须保存 access_token 而不是短码');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_settings_round_trip_can_carry_recent_tasks_but_stays_available_on_failure(self):
        script = SW_HELPER + r"""
(async () => {
  const calls = [];
  const worker = loadWorker({
    storage: {pairToken: 'pair-token'},
    fetchImpl: async (url, options) => {
      calls.push({url, options});
      if (url.endsWith('/api/settings')) {
        return {ok: true, status: 200, json: async () => ({
          task_preset: 'ocr_vision', asr_enabled: false, ocr_enabled: true,
          vision_enabled: true, diarization_enabled: false,
        })};
      }
      return {ok: true, status: 200, json: async () => ({items: [
        {id: 'vid-1', title: '最近', status: 'done', progress: 100,
         source: 'https://www.bilibili.com/video/BV1xx411c7mD'},
      ]})};
    },
  });
  const reply = await send(worker, {type: 'GET_SETTINGS', withRecent: true});
  assert.equal(reply.ok, true);
  assert.equal(reply.result.task_preset, 'ocr_vision');
  assert.equal(reply.result.recent_tasks.length, 1);
  assert.equal(reply.result.recent_tasks[0].id, 'vid-1');
  assert.equal(calls.length, 2, '设置与最近任务各读取一次');

  const partial = loadWorker({
    storage: {pairToken: 'pair-token'},
    fetchImpl: async url => {
      if (url.endsWith('/api/settings')) {
        return {ok: true, status: 200, json: async () => ({task_preset: 'asr'})};
      }
      throw new TypeError('fetch failed');
    },
  });
  const fallback = await send(partial, {type: 'GET_SETTINGS', withRecent: true});
  assert.equal(fallback.ok, true, '最近任务失败不得拖垮全局设置');
  assert.equal(fallback.result.task_preset, 'asr');
  assert.deepEqual(plain(fallback.result.recent_tasks), []);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_get_requests_omit_content_type_but_keep_the_paired_bearer(self):
        script = SW_HELPER + r"""
(async () => {
  const calls = [];
  const worker = loadWorker({
    storage: {pairToken: 'pair-token'},
    fetchImpl: async (url, options) => {
      calls.push({url, options});
      if (url.endsWith('/healthz')) {
        return {ok: true, status: 200, json: async () => ({
          service: 'video-asr', status: 'ok',
        })};
      }
      if (options.method === 'PUT') {
        return {ok: true, status: 200, json: async () => ({task_preset: 'asr'})};
      }
      return {ok: true, status: 200, json: async () => ({task_preset: 'asr'})};
    },
  });
  await send(worker, {type: 'GET_SETTINGS'});
  await send(worker, {type: 'GET_HEALTH'});
  await send(worker, {type: 'PUT_SETTINGS', values: {task_preset: 'asr'}});

  const settingsGet = calls[0];
  assert.equal(settingsGet.options.method, 'GET');
  assert.equal(settingsGet.options.headers.Authorization, 'Bearer pair-token',
               'GET 仍需携带已配对 Bearer，配合服务端默认全 API 保护');
  assert.equal(settingsGet.options.headers['Content-Type'], undefined,
               'GET 不得强制 Content-Type，否则会引入额外预检');
  assert.equal(settingsGet.options.headers['content-type'], undefined);
  assert.equal(settingsGet.options.headers.Accept, 'application/json');
  assert.equal(settingsGet.options.body, undefined);

  const health = calls[1];
  assert.equal(health.options.headers.Authorization, undefined,
               '健康检查不得携带 Bearer');
  assert.equal(health.options.headers['Content-Type'], undefined,
               '健康检查 GET 不得强制 Content-Type');

  const put = calls[2];
  assert.equal(put.options.headers['Content-Type'], 'application/json',
               '写请求仍必须声明 JSON');
  assert.ok(put.options.body);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_recent_list_and_page_status_share_one_task_list_fetch(self):
        script = SW_HELPER + r"""
(async () => {
  let videoGets = 0;
  let videoPosts = 0;
  const row = {
    id: 'vid-1', title: '已处理', status: 'done', progress: 100,
    source: 'https://www.bilibili.com/video/BV1xx411c7mD',
  };
  const worker = loadWorker({
    storage: {pairToken: 'pair-token'},
    fetchImpl: async (url, options) => {
      if (url.endsWith('/api/settings')) {
        return {ok: true, status: 200, json: async () => ({task_preset: 'asr'})};
      }
      if (url.endsWith('/api/videos') && options.method === 'GET') {
        videoGets += 1;
        return {ok: true, status: 200, json: async () => ({items: [row]})};
      }
      if (url.endsWith('/api/videos') && options.method === 'POST') {
        videoPosts += 1;
        return {ok: true, status: 200, json: async () => ({id: 'vid-2', reused: false})};
      }
      throw new Error('unexpected ' + options.method + ' ' + url);
    },
  });

  const settings = await send(worker, {type: 'GET_SETTINGS', withRecent: true});
  assert.equal(settings.ok, true);
  assert.equal(settings.result.recent_tasks.length, 1);

  const status = await send(worker, {
    type: 'CHECK_PAGE_STATUS', url: 'https://www.bilibili.com/video/BV1xx411c7mD',
  });
  assert.equal(status.ok, true);
  assert.equal(status.result.processed, true);
  assert.equal(videoGets, 1,
               '弹窗打开时的最近任务与页面状态必须共用同一次任务列表请求');

  await send(worker, {
    type: 'SUBMIT_VIDEO', url: 'https://www.bilibili.com/video/BV1xx411c7mD',
    options: {asr_enabled: true},
  });
  assert.equal(videoPosts, 1);
  await send(worker, {type: 'GET_RECENT_TASKS'});
  assert.equal(videoGets, 2, '提交新任务后必须让任务列表缓存失效');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_old_service_pairing_failure_asks_the_user_to_upgrade(self):
        script = SW_HELPER + r"""
(async () => {
  for (const status of [404, 405]) {
    const storage = {pairToken: 'old-token'};
    const worker = loadWorker({
      storage,
      fetchImpl: async () => ({
        ok: false, status, json: async () => ({detail: 'Not Found'}),
      }),
    });
    const reply = await send(worker, {type: 'PAIR', token: 'pair-code'});
    assert.equal(reply.ok, false);
    assert.match(reply.error, /升级视频信息提取台/,
                 '旧版本服务缺少配对接口时必须给出明确升级提示，而不是 HTTP ' + status);
    assert.equal(storage.pairToken, 'old-token', '升级提示不得清掉已有令牌');
  }

  const legacy = loadWorker({
    fetchImpl: async () => ({
      ok: true, status: 200, json: async () => ({ok: true, upgraded: false}),
    }),
  });
  const legacyReply = await send(legacy, {type: 'PAIR', token: 'pair-code'});
  assert.equal(legacyReply.ok, false);
  assert.match(legacyReply.error, /升级视频信息提取台/,
               '旧版本只回配对码、不签发独立令牌时也必须提示升级');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)


class PopupBehaviorTest(unittest.TestCase):
    def test_helpers_gate_reprocess_statuses_and_build_deep_link(self):
        script = POPUP_HELPER + r"""
const popup = loadPopupHelpers();
for (const status of ['done', 'failed', 'interrupted', 'awaiting_confirm']) {
  assert.equal(popup.canReprocess(status), true, status);
}
for (const status of ['pending', 'downloading', 'processing', 'paused', '', null, undefined]) {
  assert.equal(popup.canReprocess(status), false, String(status));
}
assert.equal(popup.consoleUrl('vid-1'), 'http://127.0.0.1:8000/?vid=vid-1');
assert.equal(popup.consoleUrl('a b'), 'http://127.0.0.1:8000/?vid=a%20b');
assert.equal(popup.consoleUrl(''), 'http://127.0.0.1:8000/');
"""
        run_node(script)

    def test_reused_done_shows_reprocess_and_console_deep_link(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({
    sendMessage: async () => ({ok: true, result: {reused: true, id: 'vid-done', status: 'done'}}),
  });
  await popup.ready;
  await popup.el('#process').fire('click');
  assert.equal(popup.el('#reprocess').hidden, false);
  assert.equal(popup.el('#reprocess').dataset.id, 'vid-done');
  assert.equal(popup.el('#openConsole').dataset.id, 'vid-done');
  assert.match(popup.el('#status').textContent, /已存在/);
  assert.match(popup.el('#status').textContent, /可按新配置重新处理/);
  assert.equal(popup.el('#process').disabled, false);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_reused_processing_hides_reprocess(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({
    sendMessage: async () => ({ok: true, result: {reused: true, id: 'vid-running', status: 'processing'}}),
  });
  await popup.ready;
  await popup.el('#process').fire('click');
  assert.equal(popup.el('#reprocess').hidden, true);
  assert.equal(popup.el('#openConsole').dataset.id, 'vid-running');
  assert.match(popup.el('#status').textContent, /不会重复处理/);
  assert.match(popup.el('#status').textContent, /处理中/);
  assert.match(popup.el('#status').textContent, /打开视频信息提取台查看进度/);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_popup_stays_interactive_from_cache_when_server_slow(self):
        """处理中服务端响应慢：弹窗必须用缓存设置立即可点击，不能整面板禁用干等。"""
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({
    storage: {consoleSettingsCache: {...DEFAULT_SETTINGS, ui_theme: 'dark', ui_accent: 'rose'}},
    onMessage: message => {
      if (message.type === 'GET_SETTINGS') return new Promise(() => {});
      return undefined;
    },
  });
  await new Promise(resolve => setTimeout(resolve, 60));
  assert.equal(popup.el('#preset').disabled, false, '缓存设置应立即启用预设选择');
  assert.equal(popup.el('#asr').disabled, false, '缓存设置应立即启用处理项');
  assert.equal(popup.el('#process').disabled, false, '服务端慢时弹窗仍须可点击处理');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_recovered_lost_first_success_is_presented_as_submitted(self):
        script = POPUP_HELPER + r"""
(async () => {
  for (const status of ['pending', 'downloading', 'processing']) {
    let submits = 0;
    const popup = loadPopup({onMessage: message => {
      if (message.type !== 'SUBMIT_VIDEO') return undefined;
      submits += 1;
      if (submits === 1) throw new Error('The message port closed before a response was received.');
      return {ok: true, result: {reused: true, id: 'vid-live-' + status, status}};
    }});
    await popup.ready;
    await popup.el('#process').fire('click');
    assert.equal(submits, 2, status + '：通道失败后应自动重连一次');
    assert.match(popup.el('#status').textContent, /已提交任务 vid-live-/, status);
    assert.match(popup.el('#status').textContent, /本机继续处理/, status);
    assert.equal(popup.el('#status').dataset.tone, 'ok', status);
    assert.equal(popup.el('#reprocess').hidden, true, status);
    assert.equal(popup.el('#reprocess').dataset.id, '', status);
    assert.equal(popup.el('#process').disabled, false, status);
  }

  let pausedSubmits = 0;
  const paused = loadPopup({onMessage: message => {
    if (message.type !== 'SUBMIT_VIDEO') return undefined;
    pausedSubmits += 1;
    if (pausedSubmits === 1) throw new Error('The message port closed before a response was received.');
    return {ok: true, result: {reused: true, id: 'vid-paused', status: 'paused'}};
  }});
  await paused.ready;
  await paused.el('#process').fire('click');
  assert.equal(pausedSubmits, 2);
  assert.doesNotMatch(paused.el('#status').textContent, /已提交任务|本机继续处理/,
                      '暂停任务不得声称正在运行');
  assert.match(paused.el('#status').textContent, /已暂停/);
  assert.equal(paused.el('#reprocess').hidden, true);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_recovered_reused_finished_task_keeps_reprocess_entry(self):
        script = POPUP_HELPER + r"""
(async () => {
  for (const status of ['done', 'failed', 'interrupted', 'awaiting_confirm']) {
    let submits = 0;
    const popup = loadPopup({onMessage: message => {
      if (message.type !== 'SUBMIT_VIDEO') return undefined;
      submits += 1;
      if (submits === 1) throw new Error('The message port closed before a response was received.');
      return {ok: true, result: {reused: true, id: 'vid-old-' + status, status}};
    }});
    await popup.ready;
    await popup.el('#process').fire('click');
    assert.equal(submits, 2, status + '：通道失败后应自动重连一次');
    assert.equal(popup.el('#status').dataset.tone, 'info', status);
    assert.doesNotMatch(popup.el('#status').textContent,
                        /已提交任务|本机继续处理|正在处理|正在运行/, status);
    assert.match(popup.el('#status').textContent, /已存在/, status);
    assert.match(popup.el('#status').textContent, /可按新配置重新处理/, status);
    assert.equal(popup.el('#reprocess').hidden, false, status);
    assert.equal(popup.el('#reprocess').dataset.id, 'vid-old-' + status, status);
    assert.equal(popup.el('#openConsole').dataset.id, 'vid-old-' + status, status);
    assert.equal(popup.el('#process').disabled, false, status);
  }
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_unpaired_write_opens_pairing_and_blocks_repeated_failure(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({onMessage: message => {
    if (message.type !== 'PUT_SETTINGS') return undefined;
    return {ok: false, error: '插件未配对或配对已失效，请重新配对', status: 403};
  }});
  await popup.ready;
  await popup.el('#process').fire('click');
  assert.equal(popup.el('#status').textContent, '插件未配对或配对已失效，请重新配对');
  assert.equal(popup.el('#status').dataset.tone, 'error');
  assert.equal(popup.el('#pairing').open, true, '403 必须展开配对区');
  assert.equal(popup.el('#pairStatus').hidden, false, '配对区必须显示明确状态');
  assert.match(popup.el('#pairStatus').textContent, /未配对|失效/);
  assert.equal(popup.el('#process').disabled, true, '未重新配对前不得再次提交');
  assert.equal(popup.messages.filter(message => message.type === 'SUBMIT_VIDEO').length, 0);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_pairing_again_clears_the_unpaired_state_and_reenables_submit(self):
        script = POPUP_HELPER + r"""
(async () => {
  let paired = false;
  const popup = loadPopup({onMessage: message => {
    if (message.type !== 'PUT_SETTINGS' || paired) return undefined;
    return {ok: false, error: '插件未配对或配对已失效，请重新配对', status: 403};
  }});
  await popup.ready;
  await popup.el('#process').fire('click');
  assert.equal(popup.el('#pairing').open, true);
  assert.equal(popup.el('#process').disabled, true);

  paired = true;
  popup.el('#pairToken').value = 'new-pair-code';
  await popup.el('#pair').fire('click');
  assert.equal(popup.el('#status').textContent, '插件配对成功');
  assert.equal(popup.el('#status').dataset.tone, 'ok');
  assert.equal(popup.el('#pairing').open, false, '配对成功后应收起配对区');
  assert.equal(popup.el('#pairStatus').hidden, true);
  assert.equal(popup.el('#pairToken').value, '');
  assert.equal(popup.el('#process').disabled, false, '恢复配对后应能再次提交');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_invalid_pair_code_keeps_pairing_open_with_recovery_hint(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({sendMessage: async message => {
    if (message.type === 'PAIR') {
      return {ok: false, error: '配对码无效或已被使用', status: 403};
    }
    return {ok: true, result: {id: 'vid-1'}};
  }});
  await popup.ready;
  popup.el('#pairToken').value = 'expired-code';
  await popup.el('#pair').fire('click');
  assert.equal(popup.el('#status').textContent, '配对码无效或已被使用');
  assert.equal(popup.el('#status').dataset.tone, 'error');
  assert.equal(popup.el('#pairing').open, true);
  assert.equal(popup.el('#pairStatus').hidden, false);
  assert.match(popup.el('#pairStatus').textContent, /配对码无效或已被使用/);
  assert.equal(popup.el('#pairToken').value, 'expired-code', '失败时应保留输入便于修正');
  assert.equal(popup.el('#pair').disabled, false);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_unpaired_settings_read_expands_pairing_but_offline_does_not(self):
        script = POPUP_HELPER + r"""
(async () => {
  const unpairedOptions = {settingsError: '插件未配对或配对已失效，请重新配对'};
  const unpaired = loadPopup(unpairedOptions);
  await unpaired.ready;
  assert.equal(unpaired.el('#pairing').open, true);
  assert.equal(unpaired.el('#pairStatus').hidden, false);
  assert.match(unpaired.el('#pairStatus').textContent, /未配对|失效/);
  assert.equal(unpaired.el('#retrySettings').hidden, false);

  delete unpairedOptions.settingsError;
  await unpaired.el('#retrySettings').fire('click');
  assert.equal(unpaired.el('#pairing').open, false, '成功读取设置即证明配对有效，必须清除配对要求');
  assert.equal(unpaired.el('#pairStatus').hidden, true);
  assert.equal(unpaired.el('#process').disabled, false, '成功读取后应重新启用提交');

  const offline = loadPopup({
    settingsError: '无法连接本机服务（127.0.0.1:8000），请确认视频信息提取台已启动',
  });
  await offline.ready;
  assert.equal(offline.el('#pairing').open, false, '断网不得误报成配对失效');
  assert.equal(offline.el('#pairStatus').hidden, true);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_unpaired_403_then_settings_retry_clears_pairing_and_reenables_process(self):
        script = POPUP_HELPER + r"""
(async () => {
  let unpaired = true;
  const popup = loadPopup({onMessage: message => {
    if (message.type !== 'GET_SETTINGS' || !unpaired) return undefined;
    return {ok: false, error: '插件未配对', status: 403};
  }});
  await popup.ready;
  assert.equal(popup.el('#pairing').open, true);
  assert.equal(popup.el('#pairStatus').hidden, false);
  assert.equal(popup.el('#process').disabled, true);

  unpaired = false;
  await popup.el('#retrySettings').fire('click');
  assert.equal(popup.el('#status').textContent, '', '成功读取后不得残留未配对错误');
  assert.equal(popup.el('#pairing').open, false, '成功读取设置后必须清除配对要求');
  assert.equal(popup.el('#pairStatus').hidden, true);
  assert.equal(popup.el('#retrySettings').hidden, true);
  assert.equal(popup.el('#process').disabled, false, '成功读取后应重新启用提交');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_stale_settings_failure_during_pairing_cannot_undo_success(self):
        script = POPUP_HELPER + r"""
function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return {promise, resolve, reject};
}

(async () => {
  const pending = [];
  let settingsCalls = 0;
  const popup = loadPopup({onMessage: message => {
    if (message.type === 'PAIR') return {ok: true, result: {ok: true}};
    if (message.type !== 'GET_SETTINGS') return undefined;
    settingsCalls += 1;
    if (settingsCalls === 1) {
      const first = deferred();
      pending.push(first);
      return first.promise;
    }
    return {ok: true, result: {...DEFAULT_SETTINGS}};
  }});
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(pending.length, 1, '初始化必须发出设置读取');

  popup.el('#pairToken').value = 'new-code';
  const pairing = popup.el('#pair').fire('click');
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(settingsCalls, 2, '配对成功后必须发起新的设置读取，而不是被在途读取挡住');
  assert.equal(popup.el('#pairing').open, false, '配对成功后应收起配对区');
  assert.equal(popup.el('#status').textContent, '插件配对成功');
  assert.equal(popup.el('#process').disabled, false, '配对成功后应重新启用提交');

  pending[0].resolve({ok: false, error: '插件未配对', status: 403});
  await pairing;
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(popup.el('#pairing').open, false, '旧读取的失败响应不得把配对重新标为失效');
  assert.equal(popup.el('#pairStatus').hidden, true);
  assert.equal(popup.el('#status').textContent, '插件配对成功', '旧响应不得覆盖配对成功提示');
  assert.equal(popup.el('#process').disabled, false, '旧响应不得重新禁用提交');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_stale_settings_success_during_pairing_cannot_overwrite_new_settings(self):
        script = POPUP_HELPER + r"""
function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return {promise, resolve, reject};
}

(async () => {
  const pending = [];
  let settingsCalls = 0;
  const fresh = {task_preset: 'interview', asr_enabled: true, ocr_enabled: true,
    vision_enabled: false, diarization_enabled: true,
    extension_origin: EXTENSION_ORIGIN, extension_token_set: true};
  const popup = loadPopup({onMessage: message => {
    if (message.type === 'PAIR') return {ok: true, result: {ok: true}};
    if (message.type !== 'GET_SETTINGS') return undefined;
    settingsCalls += 1;
    if (settingsCalls === 1) {
      const first = deferred();
      pending.push(first);
      return first.promise;
    }
    return {ok: true, result: {...fresh}};
  }});
  await new Promise(resolve => setTimeout(resolve, 0));
  popup.el('#pairToken').value = 'new-code';
  const pairing = popup.el('#pair').fire('click');
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(popup.el('#preset').value, 'interview', '配对成功后的新设置必须立即生效');
  assert.equal(popup.el('#diarization').checked, true);

  pending[0].resolve({ok: true, result: {...DEFAULT_SETTINGS, task_preset: 'asr'}});
  await pairing;
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(popup.el('#preset').value, 'interview', '旧读取响应不得覆盖配对后的新设置');
  assert.equal(popup.el('#diarization').checked, true);
  assert.equal(popup.el('#status').textContent, '插件配对成功');
  assert.equal(popup.el('#process').disabled, false);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_app_token_403_from_unregistered_origin_opens_pairing(self):
        script = POPUP_HELPER + r"""
(async () => {
  const appToken = {ok: false, error: '缺少或无效的 X-App-Token', status: 403};
  const settings = loadPopup({onMessage: message => {
    if (message.type !== 'GET_SETTINGS') return undefined;
    return appToken;
  }});
  await settings.ready;
  assert.equal(settings.el('#pairing').open, true, 'APP_TOKEN 下的 403 必须展开配对区');
  assert.equal(settings.el('#pairStatus').hidden, false);
  assert.match(settings.el('#pairStatus').textContent, /未配对|失效/);
  assert.equal(settings.el('#status').dataset.tone, 'error');
  assert.equal(settings.el('#process').disabled, true, '未配对时不得允许提交');

  const submit = loadPopup({onMessage: message => {
    if (message.type !== 'PUT_SETTINGS') return undefined;
    return appToken;
  }});
  await submit.ready;
  await submit.el('#process').fire('click');
  assert.equal(submit.el('#pairing').open, true, '提交时遇到 APP_TOKEN 403 也要配对');
  assert.equal(submit.el('#pairStatus').hidden, false);
  assert.equal(submit.el('#process').disabled, true);
  assert.equal(submit.messages.filter(message => message.type === 'SUBMIT_VIDEO').length, 0);

  const paired = loadPopup({});
  await paired.ready;
  assert.equal(paired.el('#pairing').open, false, '正常设置读取不得展开配对区');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_worker_keeps_app_token_403_detail_and_status_for_the_popup(self):
        script = SW_HELPER + r"""
(async () => {
  const worker = loadWorker({
    fetchImpl: async () => ({
      ok: false, status: 403,
      json: async () => ({detail: '缺少或无效的 X-App-Token，请先在主程序生成配对码'}),
    }),
  });
  const reply = await send(worker, {type: 'GET_SETTINGS'});
  assert.equal(reply.ok, false);
  assert.equal(reply.status, 403);
  assert.match(reply.error, /X-App-Token/);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_cross_site_403_is_not_treated_as_unpaired(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({onMessage: message => {
    if (message.type !== 'PUT_SETTINGS') return undefined;
    return {ok: false, error: '跨站请求被拒绝', status: 403};
  }});
  await popup.ready;
  await popup.el('#process').fire('click');
  assert.equal(popup.el('#status').textContent, '跨站请求被拒绝');
  assert.equal(popup.el('#status').dataset.tone, 'error');
  assert.equal(popup.el('#pairing').open, false, '普通跨站 403 不得误判为未配对');
  assert.equal(popup.el('#pairStatus').hidden, true);
  assert.equal(popup.messages.filter(message => message.type === 'SUBMIT_VIDEO').length, 0);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_all_reprocessable_statuses_show_reprocess(self):
        script = POPUP_HELPER + r"""
(async () => {
  for (const status of ['done', 'failed', 'interrupted', 'awaiting_confirm']) {
    const popup = loadPopup({
      sendMessage: async () => ({ok: true, result: {reused: true, id: 'vid-' + status, status}}),
    });
    await popup.ready;
    await popup.el('#process').fire('click');
    assert.equal(popup.el('#reprocess').hidden, false, status);
    assert.equal(popup.el('#reprocess').dataset.id, 'vid-' + status, status);
  }
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_timeout_restores_actionable_state(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({sendMessage: () => new Promise(() => {})});
  await popup.ready;
  await popup.el('#process').fire('click');
  assert.match(popup.el('#status').textContent, /插件后台响应超时/);
  assert.match(popup.el('#status').textContent, /45\s*秒/);
  assert.equal(popup.el('#process').disabled, false);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_timeout_does_not_enable_invalid_config(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({sendMessage: () => new Promise(() => {})});
  await popup.ready;
  const pending = popup.el('#process').fire('click');
  await new Promise(resolve => setTimeout(resolve, 1));
  popup.el('#preset').value = 'custom';
  popup.el('#asr').checked = false;
  popup.el('#diarization').checked = true;
  popup.el('#diarization').disabled = false;
  await pending;
  assert.match(popup.el('#status').textContent, /超时/);
  assert.equal(popup.el('#process').disabled, true, '非法配置不得因超时恢复而被启用');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_reprocess_timeout_restores_button(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({
    sendMessage: async message => {
      if (message.type === 'SUBMIT_VIDEO') {
        return {ok: true, result: {reused: true, id: 'vid-1', status: 'done'}};
      }
      return new Promise(() => {});
    },
  });
  await popup.ready;
  await popup.el('#process').fire('click');
  assert.equal(popup.el('#reprocess').hidden, false);
  await popup.el('#reprocess').fire('click');
  assert.match(popup.el('#status').textContent, /超时/);
  assert.equal(popup.el('#reprocess').disabled, false);
  assert.equal(popup.el('#process').disabled, false);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_open_console_buttons_use_base_and_vid_deep_link(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({
    sendMessage: async () => ({ok: true, result: {reused: true, id: 'vid-42', status: 'failed'}}),
  });
  await popup.ready;
  await popup.el('#openConsolePair').fire('click');
  assert.equal(popup.created[0].url, 'http://127.0.0.1:8000/');
  await popup.el('#process').fire('click');
  await popup.el('#openConsole').fire('click');
  assert.equal(popup.created[1].url, 'http://127.0.0.1:8000/?vid=vid-42');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_pair_button_sends_token_and_clears_input(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({
    sendMessage: async message => {
      assert.equal(message.type, 'PAIR');
      assert.equal(message.token, 'pair-code');
      return {ok: true, result: {ok: true}};
    },
  });
  await popup.ready;
  popup.el('#pairToken').value = 'pair-code';
  await popup.el('#pair').fire('click');
  assert.equal(popup.el('#pairToken').value, '');
  assert.equal(popup.el('#status').textContent, '插件配对成功');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_summary_uses_normalized_module_names_and_empty_selection(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({sendMessage: async () => ({ok: true, result: {id: 'vid-1'}})});
  await popup.ready;
  popup.el('#preset').value = 'custom';
  popup.el('#asr').checked = true;
  popup.el('#ocr').checked = true;
  popup.el('#vision').checked = true;
  popup.el('#diarization').checked = true;
  popup.api.updateSummary();
  const summary = popup.el('#summary').textContent;
  assert.match(summary, /字幕转写/);
  assert.match(summary, /画面文字转写/);
  assert.match(summary, /画面语义转写/);
  assert.match(summary, /说话人分离/);
  assert.doesNotMatch(summary, /全量/);
  assert.doesNotMatch(summary, /视觉增强/);
  popup.el('#asr').checked = false;
  popup.el('#ocr').checked = false;
  popup.el('#vision').checked = false;
  popup.el('#diarization').checked = false;
  popup.api.updateSummary();
  assert.match(popup.el('#summary').textContent, /未选择处理项/);
  assert.equal(popup.el('#process').disabled, true);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_reprocess_success_reports_reprocessing(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({
    sendMessage: async message => {
      if (message.type === 'SUBMIT_VIDEO') {
        return {ok: true, result: {reused: true, id: 'vid-1', status: 'done'}};
      }
      assert.equal(message.type, 'REPROCESS_VIDEO');
      return {ok: true, result: {id: 'vid-2'}};
    },
  });
  await popup.ready;
  await popup.el('#process').fire('click');
  await popup.el('#reprocess').fire('click');
  assert.match(popup.el('#status').textContent, /已开始重新处理任务 vid-2/);
  assert.equal(popup.el('#status').dataset.tone, 'ok');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_status_tone_marks_error_success_and_neutral_states(self):
        script = POPUP_HELPER + r"""
(async () => {
  const failed = loadPopup({sendMessage: () => new Promise(() => {})});
  await failed.ready;
  await failed.el('#process').fire('click');
  assert.match(failed.el('#status').textContent, /超时/);
  assert.equal(failed.el('#status').dataset.tone, 'error');

  const submitted = loadPopup({
    sendMessage: async () => ({ok: true, result: {id: 'vid-9', reused: false}}),
  });
  await submitted.ready;
  await submitted.el('#process').fire('click');
  assert.match(submitted.el('#status').textContent, /已提交任务 vid-9/);
  assert.match(submitted.el('#status').textContent, /本机继续处理/);
  assert.equal(submitted.el('#status').dataset.tone, 'ok');

  const reused = loadPopup({
    sendMessage: async () => ({ok: true, result: {reused: true, id: 'vid-7', status: 'processing'}}),
  });
  await reused.ready;
  await reused.el('#process').fire('click');
  assert.match(reused.el('#status').textContent, /不会重复处理/);
  assert.equal(reused.el('#status').dataset.tone, 'info');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_error_status_stays_visible_while_success_still_fades(self):
        script = POPUP_HELPER + r"""
(async () => {
  const failed = loadPopup({sendMessage: () => new Promise(() => {})});
  await failed.ready;
  await failed.el('#process').fire('click');
  assert.match(failed.el('#status').textContent, /超时/);
  assert.equal(failed.el('#status').dataset.tone, 'error');
  await new Promise(resolve => setTimeout(resolve, 80));
  assert.equal(failed.el('#status').classList.contains('show'), true,
               '错误提示不得自动消失，用户需要时间读完并处理');

  const submitted = loadPopup({
    sendMessage: async () => ({ok: true, result: {id: 'vid-9', reused: false}}),
  });
  await submitted.ready;
  await submitted.el('#process').fire('click');
  assert.match(submitted.el('#status').textContent, /已提交任务 vid-9/);
  assert.equal(submitted.el('#status').dataset.tone, 'ok');
  await new Promise(resolve => setTimeout(resolve, 80));
  assert.equal(submitted.el('#status').classList.contains('show'), false,
               '成功提示仍应短暂显示后自动淡出');
  assert.match(submitted.el('#status').textContent, /已提交任务 vid-9/,
               '淡出只影响显示，逻辑读取的文字必须保留');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_long_error_message_is_kept_intact_for_wrapping(self):
        script = POPUP_HELPER + r"""
(async () => {
  const long = '本机服务返回错误：' + '参数校验失败，请检查字幕转写与画面文字转写配置。'.repeat(20);
  const popup = loadPopup({sendMessage: async () => ({ok: false, error: long})});
  await popup.ready;
  await popup.el('#process').fire('click');
  assert.equal(popup.el('#status').textContent, long);
  assert.equal(popup.el('#status').dataset.tone, 'error');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_vision_submission_requires_inline_consent(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({sendMessage: async () => ({ok: true, result: {id: 'vid-1'}})});
  await popup.ready;
  popup.el('#preset').value = 'custom';
  popup.el('#vision').checked = true;
  popup.api.updateSummary();
  assert.equal(popup.el('#process').disabled, true, '未勾选同意时不得提交画面语义任务');
  await popup.el('#process').fire('click');
  assert.equal(popup.messages.filter(message => message.type === 'SUBMIT_VIDEO').length, 0,
               '未勾选同意时不得发送提交请求');
  assert.equal(popup.messages.filter(message => message.type === 'PUT_SETTINGS').length, 0);
  assert.match(popup.el('#status').textContent, /勾选|确认/);
  assert.equal(popup.el('#status').dataset.tone, 'error');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_vision_consent_resets_after_each_success_without_storage_exemption(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({
    sendMessage: async () => ({ok: true, result: {id: 'vid-9', reused: false}}),
  });
  await popup.ready;
  popup.el('#preset').value = 'custom';
  popup.el('#vision').checked = true;
  popup.api.updateSummary();
  popup.el('#visionConsent').checked = true;
  popup.api.updateSummary();
  assert.equal(popup.el('#process').disabled, false);
  await popup.el('#process').fire('click');
  const submits = popup.messages.filter(message => message.type === 'SUBMIT_VIDEO');
  assert.equal(submits.length, 1);
  assert.equal(submits[0].options, undefined, '新建任务不得携带局部选项');
  assert.equal(popup.settingsWrites.length, 1);
  assert.equal(popup.settingsWrites[0].task_preset, 'custom');
  assert.equal(popup.settingsWrites[0].vision_enabled, true);
  assert.equal(popup.el('#visionConsent').checked, false, '成功提交后必须复位');
  assert.equal(popup.el('#process').disabled, true, '复位后不得再次提交画面语义任务');
  assert.equal(Object.prototype.hasOwnProperty.call(popup.storage, 'visionConfirmed'), false);
  assert.equal(popup.writes.some(values => 'visionConfirmed' in values), false);
  assert.match(popup.el('#status').textContent, /已提交任务 vid-9/);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_reprocess_of_vision_task_requires_fresh_consent(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({
    sendMessage: async message => {
      if (message.type === 'SUBMIT_VIDEO') {
        return {ok: true, result: {reused: true, id: 'vid-1', status: 'done'}};
      }
      return {ok: true, result: {id: 'vid-2'}};
    },
  });
  await popup.ready;
  await popup.el('#process').fire('click');
  popup.el('#preset').value = 'custom';
  popup.el('#vision').checked = true;
  popup.api.updateSummary();
  assert.equal(popup.el('#reprocess').disabled, true);
  await popup.el('#reprocess').fire('click');
  const submits = popup.messages.filter(message => message.type === 'SUBMIT_VIDEO');
  assert.equal(submits.length, 1, '只允许最初的无画面语义提交');
  assert.match(popup.el('#status').textContent, /勾选|确认/);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_settings_restore_from_paired_service_and_ignore_local_preset(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({
    storage: {preset: 'slides', currentTaskId: 'vid-restore'},
    settings: {task_preset: 'ocr_vision', asr_enabled: false, ocr_enabled: true,
               vision_enabled: true, diarization_enabled: false},
  });
  await popup.ready;
  assert.equal(popup.el('#preset').value, 'ocr_vision');
  assert.equal(popup.el('#asr').checked, false);
  assert.equal(popup.el('#ocr').checked, true);
  assert.equal(popup.el('#vision').checked, true);
  assert.equal(popup.el('#diarization').checked, false);
  assert.equal(popup.storage.preset, 'slides', '不得改写 localStorage preset');
  assert.equal(popup.writes.some(values => 'preset' in values), false);
  assert.equal(popup.el('#openConsole').dataset.id, 'vid-restore');
  await popup.el('#openConsole').fire('click');
  assert.equal(popup.created[0].url, 'http://127.0.0.1:8000/?vid=vid-restore');

  const empty = loadPopup({sendMessage: async () => ({ok: true, result: {id: 'vid-1'}})});
  await empty.ready;
  assert.equal(empty.el('#preset').value, 'asr');
  assert.ok(!empty.el('#openConsole').dataset.id);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_successful_submit_persists_task_id_and_puts_global_settings(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({
    sendMessage: async () => ({ok: true, result: {id: 'vid-9', reused: false}}),
  });
  await popup.ready;
  await popup.el('#process').fire('click');
  assert.equal(popup.storage.currentTaskId, 'vid-9');
  assert.deepEqual(plain(popup.settingsWrites[0]), {
    task_preset: 'asr', asr_enabled: true, ocr_enabled: false,
    vision_enabled: false, diarization_enabled: false,
  });
  popup.el('#preset').value = 'asr_ocr';
  await popup.el('#preset').fire('change');
  assert.equal(popup.storage.preset, undefined);
  assert.equal(popup.writes.some(values => 'preset' in values), false);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_preset_and_checkboxes_match_in_both_directions(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({sendMessage: async () => ({ok: true, result: {id: 'vid-1'}})});
  await popup.ready;
  assert.equal(popup.el('#custom').hidden, true);

  popup.el('#preset').value = 'full';
  await popup.el('#preset').fire('change');
  assert.equal(popup.el('#asr').checked, true);
  assert.equal(popup.el('#ocr').checked, true);
  assert.equal(popup.el('#vision').checked, true);
  assert.equal(popup.el('#diarization').checked, true);

  popup.el('#vision').checked = false;
  popup.el('#diarization').checked = false;
  await popup.el('#vision').fire('change');
  assert.equal(popup.el('#preset').value, 'asr_ocr');

  popup.el('#asr').checked = false;
  await popup.el('#asr').fire('change');
  assert.equal(popup.el('#preset').value, 'custom');
  assert.equal(popup.el('#custom').hidden, false);

  popup.el('#asr').checked = true;
  popup.el('#ocr').checked = true;
  popup.el('#vision').checked = false;
  popup.el('#diarization').checked = true;
  await popup.el('#diarization').fire('change');
  assert.equal(popup.el('#preset').value, 'interview');

  popup.el('#asr').checked = false;
  popup.el('#ocr').checked = true;
  popup.el('#vision').checked = true;
  popup.el('#diarization').checked = false;
  await popup.el('#vision').fire('change');
  assert.equal(popup.el('#preset').value, 'ocr_vision');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_unpaired_or_offline_settings_show_error_and_disable_submit(self):
        script = POPUP_HELPER + r"""
(async () => {
  for (const settingsError of [
    '插件未配对或配对已失效，请重新配对',
    '无法连接本机服务（127.0.0.1:8000），请确认视频信息提取台已启动',
  ]) {
    const popup = loadPopup({settingsError});
    await popup.ready;
    assert.equal(popup.el('#status').textContent, settingsError);
    assert.equal(popup.el('#status').dataset.tone, 'error');
    assert.equal(popup.el('#process').disabled, true);
    assert.equal(popup.el('#reprocess').disabled, true);
    assert.equal(popup.el('#preset').disabled, true, '未读取全局设置时不得呈现可选状态');
    assert.equal(popup.messages.filter(message => message.type === 'PUT_SETTINGS').length, 0);
  }
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_process_writes_global_settings_before_creating(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({
    sendMessage: async () => ({ok: true, result: {id: 'vid-9', reused: false}}),
  });
  await popup.ready;
  popup.el('#preset').value = 'asr_ocr';
  await popup.el('#preset').fire('change');
  await popup.el('#process').fire('click');
  const writes = popup.messages.filter(message => message.type === 'PUT_SETTINGS');
  const submits = popup.messages.filter(message => message.type === 'SUBMIT_VIDEO');
  assert.equal(writes.length, 1);
  assert.deepEqual(plain(writes[0].values), {
    task_preset: 'asr_ocr', asr_enabled: true, ocr_enabled: true,
    vision_enabled: false, diarization_enabled: false,
  });
  assert.equal(submits.length, 1);
  assert.equal(submits[0].url, 'https://www.bilibili.com/video/BV1xx411c7mD');
  assert.equal(submits[0].options, undefined);
  assert.ok(popup.messages.indexOf(writes[0]) < popup.messages.indexOf(submits[0]));
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_failed_global_write_never_creates_a_task(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({
    putSettingsError: '插件未配对或配对已失效，请重新配对',
    sendMessage: async () => ({ok: true, result: {id: 'vid-9', reused: false}}),
  });
  await popup.ready;
  await popup.el('#process').fire('click');
  assert.match(popup.el('#status').textContent, /未配对|失效/);
  assert.equal(popup.el('#status').dataset.tone, 'error');
  assert.equal(popup.messages.filter(message => message.type === 'SUBMIT_VIDEO').length, 0);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_reprocess_sends_current_selection_as_local_override_only(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({
    sendMessage: async message => {
      if (message.type === 'SUBMIT_VIDEO') {
        return {ok: true, result: {reused: true, id: 'vid-1', status: 'done'}};
      }
      return {ok: true, result: {id: 'vid-2'}};
    },
  });
  await popup.ready;
  await popup.el('#process').fire('click');
  popup.el('#preset').value = 'interview';
  await popup.el('#preset').fire('change');
  const before = popup.settingsWrites.length;
  await popup.el('#reprocess').fire('click');
  assert.equal(popup.settingsWrites.length, before, '重新处理不得改写全局设置');
  const reprocess = popup.messages.filter(message => message.type === 'REPROCESS_VIDEO');
  assert.equal(reprocess.length, 1);
  assert.deepEqual(plain(reprocess[0].options), {
    asr_enabled: true, ocr_enabled: true, vision_enabled: false, diarization_enabled: true,
  });
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_call_holds_a_keepalive_port_until_the_request_settles(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({sendMessage: async () => ({ok: true, result: {id: 'vid-1'}})});
  await popup.ready;
  await popup.el('#process').fire('click');
  assert.equal(popup.ports.length, 4, '读取设置、保存全局设置、创建任务与刷新最近任务各持有一个保活端口');
  assert.ok(popup.ports.every(port => port.name === 'keepalive'));
  assert.ok(popup.ports.every(port => port.disconnected === true));

  const timingOut = loadPopup({sendMessage: () => new Promise(() => {})});
  await timingOut.ready;
  await timingOut.el('#process').fire('click');
  assert.equal(timingOut.ports.length, 3);
  assert.ok(timingOut.ports.every(port => port.disconnected === true), '超时后也必须断开保活端口');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_missing_content_script_asks_user_to_refresh(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({
    videoError: new Error('Could not establish connection. Receiving end does not exist.'),
  });
  await popup.ready;
  assert.match(popup.el('#video').textContent, /刷新页面/);

  const unsupported = loadPopup({
    tab: {id: 1, url: 'https://example.com/watch?v=abc'},
    videoError: new Error('Could not establish connection. Receiving end does not exist.'),
  });
  await unsupported.ready;
  assert.match(unsupported.el('#video').textContent, /不是支持的视频详情页/);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_pair_button_is_disabled_while_request_is_pending(self):
        script = POPUP_HELPER + r"""
(async () => {
  let release;
  let pairCalls = 0;
  const pending = new Promise(resolve => {
    release = () => resolve({ok: true, result: {ok: true}});
  });
  const popup = loadPopup({
    sendMessage: async message => {
      if (message.type !== 'PAIR') return {ok: true, result: {id: 'vid-1'}};
      pairCalls += 1;
      return pending;
    },
  });
  await popup.ready;
  popup.el('#pairToken').value = 'pair-code';
  const first = popup.el('#pair').fire('click');
  assert.equal(popup.el('#pair').disabled, true);
  await popup.el('#pair').fire('click');
  assert.equal(pairCalls, 1, '请求期间不得重复配对');
  release();
  await first;
  assert.equal(pairCalls, 1);
  assert.equal(popup.el('#pair').disabled, false);
  assert.equal(popup.el('#pairToken').value, '');
  assert.equal(popup.el('#status').textContent, '插件配对成功');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_current_video_probe_is_bounded_and_runs_beside_settings(self):
        script = POPUP_HELPER + r"""
(async () => {
  const done = guard();
  const popup = loadPopup({tabsSendMessage: () => new Promise(() => {})});
  assert.equal(popup.el('#status').textContent, '正在读取全局处理设置…',
               '初始化必须立即给出可解释的加载态');
  assert.equal(popup.el('#retrySettings').hidden, true);
  assert.equal(popup.el('#preset').disabled, true);
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(popup.el('#preset').disabled, false, '全局设置不得等待页面探测');
  assert.equal(popup.el('#video').textContent, '正在读取当前视频…',
               '页面探测超时前仍处于读取态');
  await popup.ready;
  assert.match(popup.el('#video').textContent, /插件脚本未注入当前页面/);
  assert.equal(popup.el('#status').textContent, '', '设置读取成功后清空加载提示');
  assert.equal(popup.el('#retrySettings').hidden, true);
  assert.ok(popup.ports.every(port => port.disconnected === true), '超时后不得遗留端口');
  done();
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_tab_query_timeout_also_shows_refresh_hint(self):
        script = POPUP_HELPER + r"""
(async () => {
  const done = guard();
  const popup = loadPopup({tabsQuery: () => new Promise(() => {})});
  await popup.ready;
  assert.match(popup.el('#video').textContent, /插件脚本未注入当前页面/);
  assert.equal(popup.el('#preset').disabled, false, '标签页探测超时不得阻塞全局设置');
  assert.equal(popup.el('#retrySettings').hidden, true);
  assert.ok(popup.ports.every(port => port.disconnected === true));
  done();
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_settings_failure_shows_retry_button_and_recovers(self):
        script = POPUP_HELPER + r"""
(async () => {
  const options = {settingsError: '无法连接本机服务（127.0.0.1:8000），请确认视频信息提取台已启动'};
  const popup = loadPopup(options);
  await popup.ready;
  assert.equal(popup.el('#status').textContent, options.settingsError);
  assert.equal(popup.el('#status').dataset.tone, 'error');
  assert.equal(popup.el('#retrySettings').hidden, false, '读取失败必须给出重试入口');
  assert.equal(popup.el('#retrySettings').disabled, false);
  assert.equal(popup.el('#preset').disabled, true);

  delete options.settingsError;
  await popup.el('#retrySettings').fire('click');
  assert.equal(popup.el('#status').textContent, '', '重试成功后必须清空错误提示');
  assert.equal(popup.el('#retrySettings').hidden, true, '成功后重试入口必须隐藏');
  assert.equal(popup.el('#preset').disabled, false);
  assert.equal(popup.el('#process').disabled, false);
  assert.ok(popup.ports.every(port => port.disconnected === true));
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_settings_retry_is_idempotent_while_pending(self):
        script = POPUP_HELPER + r"""
(async () => {
  const options = {settingsError: '插件未配对或配对已失效，请重新配对'};
  const popup = loadPopup(options);
  await popup.ready;
  assert.equal(popup.messages.filter(message => message.type === 'GET_SETTINGS').length, 1);
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  options.onMessage = message => message.type === 'GET_SETTINGS' ? pending : undefined;
  delete options.settingsError;
  const first = popup.el('#retrySettings').fire('click');
  await Promise.resolve();
  const second = popup.el('#retrySettings').fire('click');
  assert.equal(popup.messages.filter(message => message.type === 'GET_SETTINGS').length, 2,
               '重复点击重试不得叠加请求');
  release({ok: true, result: {...DEFAULT_SETTINGS}});
  await Promise.all([first, second]);
  assert.equal(popup.el('#retrySettings').hidden, true);
  assert.equal(popup.el('#preset').disabled, false);
  assert.ok(popup.ports.every(port => port.disconnected === true));
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_channel_failure_retries_settings_once_on_cold_start(self):
        script = POPUP_HELPER + r"""
(async () => {
  let attempts = 0;
  const popup = loadPopup({onMessage: message => {
    if (message.type !== 'GET_SETTINGS') return undefined;
    attempts += 1;
    if (attempts === 1) throw new Error('Could not establish connection. Receiving end does not exist.');
    return {ok: true, result: {task_preset: 'ocr_vision', asr_enabled: false, ocr_enabled: true,
      vision_enabled: true, diarization_enabled: false,
      extension_origin: EXTENSION_ORIGIN, extension_token_set: true}};
  }});
  await popup.ready;
  assert.equal(attempts, 2, '冷启动首次通道失败后应重连重试一次');
  assert.equal(popup.el('#preset').value, 'ocr_vision');
  assert.equal(popup.el('#status').textContent, '', '重试成功后不得留下错误提示');
  assert.equal(popup.el('#retrySettings').hidden, true);
  assert.equal(popup.ports.length, 2, '每次尝试各持一个保活端口');
  assert.ok(popup.ports.every(port => port.disconnected === true), '重试后不得遗留端口');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_side_effecting_messages_are_never_retried(self):
        script = POPUP_HELPER + r"""
(async () => {
  const messages = {
    PAIR: {type: 'PAIR', token: 'one-time'},
    PUT_SETTINGS: {type: 'PUT_SETTINGS', values: {task_preset: 'asr'}},
    REPROCESS_VIDEO: {type: 'REPROCESS_VIDEO', id: 'vid-1', options: {asr_enabled: true}},
  };
  for (const type of Object.keys(messages)) {
    let attempts = 0;
    const popup = loadPopup({onMessage: message => {
      if (message.type !== type) return undefined;
      attempts += 1;
      throw new Error('Extension context invalidated.');
    }});
    await popup.ready;
    const before = popup.messages.length;
    let error = null;
    try { await popup.api.call(messages[type]); } catch (caught) { error = caught; }
    assert.ok(error, type);
    assert.match(error.message, /后台未响应/, type);
    assert.doesNotMatch(error.message, /超时/, type);
    assert.equal(attempts, 1, type + ' 不得自动重试');
    assert.equal(popup.messages.length - before, 1, type + ' 只允许一次请求');
    assert.ok(popup.ports.every(port => port.disconnected === true), type);
  }
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_port_disconnect_fails_immediately_without_waiting_for_timeout(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({
    onMessage: message => message.type === 'PAIR' ? new Promise(() => {}) : undefined,
  });
  await popup.ready;
  const pending = popup.api.call({type: 'PAIR', token: 'one-time'});
  const port = popup.ports[popup.ports.length - 1];
  assert.equal(port.name, 'keepalive');
  port.drop();
  let error = null;
  try { await pending; } catch (caught) { error = caught; }
  assert.ok(error, '端口断开必须立即失败');
  assert.match(error.message, /后台未响应/);
  assert.doesNotMatch(error.message, /超时/, '不得等到 45 秒超时');
  assert.equal(popup.messages.filter(message => message.type === 'PAIR').length, 1,
               '一次性配对码不得重试');
  assert.equal(port.disconnected, true, '断开后仍要释放端口');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_submit_retries_once_on_channel_failure_and_dedupes_by_source(self):
        script = POPUP_HELPER + r"""
(async () => {
  let submits = 0;
  const popup = loadPopup({onMessage: message => {
    if (message.type !== 'SUBMIT_VIDEO') return undefined;
    submits += 1;
    if (submits === 1) throw new Error('The message port closed before a response was received.');
    return {ok: true, result: {id: 'vid-1', reused: false}};
  }});
  await popup.ready;
  await popup.el('#process').fire('click');
  assert.equal(submits, 2, '通道错误后应重连重试一次');
  assert.match(popup.el('#status').textContent, /已提交任务 vid-1/);
  assert.ok(popup.ports.every(port => port.disconnected === true));

  const dedupe = loadPopup({onMessage: message => {
    if (message.type !== 'SUBMIT_VIDEO') return undefined;
    return new Promise(resolve => setTimeout(
      () => resolve({ok: true, result: {id: 'vid-2'}}), 5));
  }});
  await dedupe.ready;
  const source = 'https://www.bilibili.com/video/BV1same';
  const first = dedupe.api.call({type: 'SUBMIT_VIDEO', url: source});
  const second = dedupe.api.call({type: 'SUBMIT_VIDEO', url: source});
  const [left, right] = await Promise.all([first, second]);
  assert.equal(left.id, 'vid-2');
  assert.equal(right.id, 'vid-2');
  assert.equal(dedupe.messages.filter(message => message.type === 'SUBMIT_VIDEO').length, 1,
               '同一来源的并发创建只允许发出一次请求');
  assert.ok(dedupe.ports.every(port => port.disconnected === true));
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)


    def test_popup_restores_local_server_for_console_links(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({
    storage: {serverUrl: 'http://127.0.0.1:8123', currentTaskId: 'vid-restore'},
    sendMessage: async () => ({ok: true, result: {id: 'vid-1'}}),
  });
  await popup.ready;
  assert.equal(popup.el('#serverUrl').value, 'http://127.0.0.1:8123');
  await popup.el('#openConsole').fire('click');
  assert.equal(popup.created[0].url, 'http://127.0.0.1:8123/?vid=vid-restore');

  const fallback = loadPopup({
    storage: {serverUrl: 'https://evil.example.com:8443'},
    sendMessage: async () => ({ok: true, result: {id: 'vid-1'}}),
  });
  await fallback.ready;
  assert.equal(fallback.el('#serverUrl').value, 'http://127.0.0.1:8000',
               '公网地址必须退回默认回环地址');
  await fallback.el('#openConsolePair').fire('click');
  assert.equal(fallback.created[0].url, 'http://127.0.0.1:8000/');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_popup_renders_recent_tasks_with_status_progress_and_escaped_titles(self):
        script = POPUP_HELPER + r"""
(async () => {
  const items = [
    {id: 'vid-1', title: '<b>粗体</b>', status: 'done', progress: 100, source: 's1'},
    {id: 'vid-2', title: '第二个', status: 'processing', progress: 42, source: 's2'},
    {id: 'vid-3', title: '第三个', status: 'failed', progress: 0, source: 's3'},
    {id: 'vid-4', title: '第四个', status: 'pending', progress: 0, source: 's4'},
    {id: 'vid-5', title: '第五个', status: 'paused', progress: 0, source: 's5'},
    {id: 'vid-6', title: '第六个', status: 'done', progress: 100, source: 's6'},
  ];
  const popup = loadPopup({settings: {recent_tasks: items}});
  await popup.ready;
  const html = popup.el('#recentList').innerHTML;
  assert.equal((html.match(/class="recent-item"/g) || []).length, 5,
               '最多展示最近 5 条任务');
  assert.doesNotMatch(html, /vid-6/);
  assert.match(html, /data-id="vid-1"/);
  assert.match(html, /data-status="processing"/);
  assert.match(html, />处理中</);
  assert.match(html, /42%/);
  assert.match(html, /&lt;b&gt;粗体&lt;\/b&gt;/);
  assert.doesNotMatch(html, /<b>粗体<\/b>/);
  assert.equal(popup.el('#recentEmpty').hidden, true);

  const empty = loadPopup({sendMessage: async () => ({ok: true, result: {id: 'vid-1'}})});
  await empty.ready;
  assert.equal(empty.el('#recentEmpty').hidden, false);
  assert.equal(empty.el('#recentEmpty').textContent, '暂无最近任务');
  assert.equal(empty.el('#recentList').innerHTML, '');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_popup_recent_task_click_opens_the_console_deep_link(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({
    settings: {recent_tasks: [{id: 'vid-3', title: '第三个', status: 'done', progress: 100}]},
  });
  await popup.ready;
  await popup.el('#recentList').fire('click', {
    target: {closest: () => ({dataset: {id: 'vid-3'}})},
  });
  assert.equal(popup.created[0].url, 'http://127.0.0.1:8000/?vid=vid-3');
  await popup.el('#recentList').fire('click', {target: {closest: () => null}});
  assert.equal(popup.created.length, 1, '点击空白处不得打开新标签页');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_popup_checks_page_status_on_open_without_holding_a_port(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({sendMessage: async () => ({ok: true, result: {id: 'vid-1'}})});
  await popup.ready;
  const checks = popup.messages.filter(message => message.type === 'CHECK_PAGE_STATUS');
  assert.equal(checks.length, 1);
  assert.equal(checks[0].url, 'https://www.bilibili.com/video/BV1xx411c7mD');
  assert.equal(popup.ports.length, 1, '页面状态检查不得额外占用保活端口');
  assert.ok(popup.ports.every(port => port.disconnected === true));

  const missing = loadPopup({
    videoError: new Error('Could not establish connection. Receiving end does not exist.'),
  });
  await missing.ready;
  assert.equal(missing.messages.filter(message => message.type === 'CHECK_PAGE_STATUS').length, 0,
               '读不到规范链接时不得发起页面状态检查');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_popup_refresh_reloads_recent_tasks_and_checks_the_current_page(self):
        script = POPUP_HELPER + r"""
(async () => {
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  let checkedUrl = '';
  const popup = loadPopup({onMessage: message => {
    if (message.type === 'GET_RECENT_TASKS') return pending;
    if (message.type === 'CHECK_PAGE_STATUS') {
      checkedUrl = message.url;
      return {ok: true, result: {processed: true, id: 'vid-9'}};
    }
    return undefined;
  }});
  await popup.ready;
  const refreshing = popup.el('#refreshRecent').fire('click');
  assert.equal(popup.el('#refreshRecent').disabled, true, '刷新期间不得重复请求');
  release({ok: true, result: {items: [
    {id: 'vid-9', title: '刷新后', status: 'done', progress: 100, source: 'x'},
  ]}});
  await refreshing;
  assert.equal(popup.el('#refreshRecent').disabled, false);
  assert.match(popup.el('#recentList').innerHTML, /vid-9/);
  assert.equal(checkedUrl, 'https://www.bilibili.com/video/BV1xx411c7mD',
               '刷新时顺带核对当前页面是否已处理');

  const failed = loadPopup({recentError: '无法连接本机服务（127.0.0.1:8000）'});
  await failed.ready;
  await failed.el('#refreshRecent').fire('click');
  assert.equal(failed.el('#recentEmpty').hidden, false);
  assert.equal(failed.el('#recentEmpty').textContent, '最近任务暂不可用');
  assert.equal(failed.el('#refreshRecent').disabled, false);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_popup_saves_a_validated_local_server_and_reloads_settings(self):
        script = POPUP_HELPER + r"""
(async () => {
  let saved = '';
  const popup = loadPopup({onMessage: message => {
    if (message.type === 'SET_SERVER_URL') {
      saved = message.serverUrl;
      return {ok: true, result: {serverUrl: message.serverUrl}};
    }
    return undefined;
  }});
  await popup.ready;
  popup.el('#serverUrl').value = 'http://127.0.0.1:8123/';
  await popup.el('#saveServer').fire('click');
  assert.equal(saved, 'http://127.0.0.1:8123');
  assert.equal(popup.el('#serverUrl').value, 'http://127.0.0.1:8123');
  assert.equal(popup.el('#serverHint').dataset.tone, 'ok');
  assert.match(popup.el('#serverHint').textContent, /8123/);
  assert.equal(popup.messages.filter(message => message.type === 'GET_SETTINGS').length, 2,
               '保存地址后必须重新读取全局设置');
  await popup.el('#openConsolePair').fire('click');
  assert.equal(popup.created[0].url, 'http://127.0.0.1:8123/');

  popup.el('#serverUrl').value = 'https://evil.example.com:8443';
  await popup.el('#saveServer').fire('click');
  assert.equal(popup.messages.filter(message => message.type === 'SET_SERVER_URL').length, 1,
               '非法地址不得发出保存请求');
  assert.match(popup.el('#status').textContent, /仅支持/);
  assert.equal(popup.el('#status').dataset.tone, 'error');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_popup_detects_and_switches_to_the_working_local_port(self):
        script = POPUP_HELPER + r"""
(async () => {
  let saved = '';
  let probed = false;
  const popup = loadPopup({onMessage: message => {
    if (message.type === 'GET_HEALTH') {
      probed = message.probe === true;
      return {ok: true, result: {
        service: 'video-asr', status: 'ok', version: '2.0.0',
        server: 'http://127.0.0.1:8010',
      }};
    }
    if (message.type === 'SET_SERVER_URL') {
      saved = message.serverUrl;
      return {ok: true, result: {serverUrl: message.serverUrl}};
    }
    return undefined;
  }});
  await popup.ready;
  await popup.el('#detectServer').fire('click');
  assert.equal(probed, true, '自动检测必须请求端口探测');
  assert.equal(saved, 'http://127.0.0.1:8010');
  assert.equal(popup.el('#serverUrl').value, 'http://127.0.0.1:8010');
  assert.equal(popup.el('#serverHint').dataset.tone, 'ok');
  assert.match(popup.el('#serverHint').textContent, /8010/);
  assert.match(popup.el('#serverHint').textContent, /2\.0\.0/);

  let saves = 0;
  const failed = loadPopup({onMessage: message => {
    if (message.type === 'GET_HEALTH') {
      return {ok: false, error: '未检测到本机视频信息提取台服务，请确认视频信息提取台已启动'};
    }
    if (message.type === 'SET_SERVER_URL') saves += 1;
    return undefined;
  }});
  await failed.ready;
  await failed.el('#detectServer').fire('click');
  assert.equal(saves, 0, '检测失败不得保存地址');
  assert.equal(failed.el('#serverHint').dataset.tone, 'error');
  assert.match(failed.el('#serverHint').textContent, /未检测到本机视频信息提取台服务/);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_popup_requires_matching_runtime_origin_and_token_set_for_pairing(self):
        script = POPUP_HELPER + r"""
(async () => {
  const paired = loadPopup({settings: {
    extension_origin: EXTENSION_ORIGIN, extension_token_set: true,
  }});
  await paired.ready;
  assert.equal(paired.el('#pairing').open, false);
  assert.equal(paired.el('#pairStatus').hidden, true);
  assert.equal(paired.el('#process').disabled, false);

  const wrongOrigin = loadPopup({settings: {
    extension_origin: 'chrome-extension://' + 'b'.repeat(32), extension_token_set: true,
  }});
  await wrongOrigin.ready;
  assert.equal(wrongOrigin.el('#pairing').open, true,
               '服务端登记的是别的扩展 ID 时不得视为已配对');
  assert.equal(wrongOrigin.el('#pairStatus').hidden, false);
  assert.match(wrongOrigin.el('#pairStatus').textContent, /未配对|失效/);
  assert.equal(wrongOrigin.el('#process').disabled, true, '未真正配对时不得提交');
  assert.equal(wrongOrigin.el('#reprocess').disabled, true);

  const noToken = loadPopup({settings: {
    extension_origin: EXTENSION_ORIGIN, extension_token_set: false,
  }});
  await noToken.ready;
  assert.equal(noToken.el('#pairing').open, true, '服务端没有配对令牌时不得视为已配对');
  assert.equal(noToken.el('#process').disabled, true);

  const missingFields = loadPopup({onMessage: message => {
    if (message.type === 'GET_SETTINGS') {
      return {ok: true, result: {task_preset: 'asr'}};
    }
    return undefined;
  }});
  await missingFields.ready;
  assert.equal(missingFields.el('#pairing').open, true, 'GET 成功不等于已配对');
  assert.equal(missingFields.el('#process').disabled, true);
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)

    def test_popup_does_not_apply_a_server_address_rejected_by_health_check(self):
        script = POPUP_HELPER + r"""
(async () => {
  const popup = loadPopup({onMessage: message => {
    if (message.type === 'SET_SERVER_URL') {
      return {ok: false, error: '该地址不是视频信息提取台服务，请检查本机服务端口'};
    }
    return undefined;
  }});
  await popup.ready;
  assert.equal(popup.el('#serverUrl').value, 'http://127.0.0.1:8000');
  popup.el('#serverUrl').value = 'http://127.0.0.1:8123';
  await popup.el('#saveServer').fire('click');
  assert.match(popup.el('#status').textContent, /不是视频信息提取台服务/);
  assert.equal(popup.el('#status').dataset.tone, 'error');
  assert.equal(popup.messages.filter(message => message.type === 'GET_SETTINGS').length, 1,
               '验证失败时不得按新地址重新读取设置');
  assert.equal(popup.el('#serverHint').dataset.tone, undefined,
               '验证失败时不得显示保存成功提示');
  await popup.el('#openConsolePair').fire('click');
  assert.equal(popup.created[0].url, 'http://127.0.0.1:8000/',
               '验证失败时打开控制台仍应使用已生效的旧地址');
})().catch(error => { console.error(error); process.exit(1); });
"""
        run_node(script)


if __name__ == "__main__":
    unittest.main()
