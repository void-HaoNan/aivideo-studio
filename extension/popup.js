const $ = selector => document.querySelector(selector);
const MESSAGE_TIMEOUT_MS = 45000;
// 打开弹窗时的设置读取：本机服务繁忙（正在处理任务）时最多等 10 秒，随后显示“重试读取设置”，避免弹窗像卡死
const STARTUP_TIMEOUT_MS = 10000;
// 标签页探测只走本机浏览器进程，3 秒足够；超时按未注入处理，避免弹窗一直卡在加载态。
const TAB_TIMEOUT_MS = 3000;
const CONSOLE_BASE = "http://127.0.0.1:8000/";
const DEFAULT_SERVER = "http://127.0.0.1:8000";
const SERVER_STORAGE_KEY = "serverUrl";
const SERVER_FORMAT_HINT = "本机服务地址仅支持 http://127.0.0.1:<端口> 或 http://localhost:<端口>";
const RECENT_LIMIT = 5;          // 读取的最近任务上限
const RECENT_VISIBLE = 3;         // 列表不滚动时完整显示的条数
// 最近任务只是轻量状态，不能像提交任务那样占住弹窗 45 秒。
const RECENT_TIMEOUT_MS = 8000;
const RECENT_EMPTY_TEXT = "暂无最近任务";
const RECENT_UNAVAILABLE_TEXT = "最近任务暂不可用";
const CUSTOM_PRESET = "custom";
const PRESET_KEYS = ["asr", "asr_ocr", "ocr_vision", "interview", "full"];
const OPTION_KEYS = ["asr_enabled", "ocr_enabled", "vision_enabled", "diarization_enabled"];
const KEEPALIVE_PORT = "keepalive";
const STORAGE_KEYS = ["currentTaskId"];
const REPROCESS_STATUSES = new Set(["done", "failed", "interrupted", "awaiting_confirm"]);
const ACTIVE_STATUSES = new Set(["pending", "downloading", "processing"]);
const STATUS_TEXT = {
  pending: "排队中",
  downloading: "下载中",
  processing: "处理中",
  paused: "已暂停",
  done: "已完成",
  failed: "失败",
  interrupted: "已中断",
  awaiting_confirm: "等待确认",
};
const SUPPORTED_HOSTS = [
  "bilibili.com", "b23.tv", "bili2233.cn",
  "douyin.com", "iesdouyin.com",
  "youtube.com", "youtu.be", "youtube-nocookie.com",
  "x.com", "twitter.com",
];
const UNSUPPORTED_PAGE_TEXT = "当前页面不是支持的视频详情页（支持 B站 / 抖音 / YouTube / X）";
const VIDEO_LOADING_TEXT = "正在读取当前视频…";
const MISSING_SCRIPT_TEXT = "插件脚本未注入当前页面，请刷新页面后重试";
const VISION_CONSENT_REQUIRED = "请先勾选确认：画面语义转写会把视频抽帧上传到所配置的云端模型，并产生费用。本次处理方式将保存为全局默认设置。";
const SETTINGS_UNAVAILABLE_TEXT = "尚未读取全局处理设置，请重新配对或稍后重试";
const SETTINGS_LOADING_TEXT = "正在读取全局处理设置…";
const SETTINGS_EMPTY_TEXT = "本机服务未返回全局处理设置";
const CHANNEL_ERROR_PATTERN = /Could not establish connection|Receiving end does not exist|message port closed|Extension context invalidated/i;
const UNPAIRED_PATTERN = /未配对|配对已失效|配对码无效|配对码已被使用/;
// 设置了主程序令牌的服务端会先校验该令牌，未登记插件时返回这条 403 文案。
const APP_TOKEN_PATTERN = /缺少或无效的 X-App-Token/;
const PAIRING_REQUIRED_TEXT = "插件未配对或配对已失效，请重新配对";
// 只有幂等读取与按来源去重的创建允许自动重连重试；一次性码与有副作用的写入绝不重试。
const AUTO_RETRY_TYPES = new Set(["GET_SETTINGS", "SUBMIT_VIDEO"]);
let currentVideo = null;
let currentTaskId = "";
let settingsLoaded = false;
let settingsLoading = false;
let settingsGeneration = 0;
let pairing = false;
let pairingRequired = false;
let consoleBase = CONSOLE_BASE;
let refreshingRecent = false;
const pendingSubmissions = new Map();
const recoveredSubmissions = new WeakSet();

function presetTable() {
  return typeof VideoPresets === "object" && VideoPresets ? VideoPresets : {};
}

function presetKeys() {
  const table = presetTable();
  const known = PRESET_KEYS.filter(key => table[key] && table[key].options);
  if (known.length) return known;
  return Object.keys(table).filter(key => key !== CUSTOM_PRESET && table[key] && table[key].options);
}

function presetTitle(key) {
  if (key === CUSTOM_PRESET) return (presetTable()[CUSTOM_PRESET] || {}).title || "自定义";
  return (presetTable()[key] || {}).title || key;
}

function optionsForPreset(key) {
  if (key === CUSTOM_PRESET) return null;
  const preset = presetTable()[key];
  if (!preset || !preset.options) return null;
  const value = {};
  for (const option of OPTION_KEYS) value[option] = Boolean(preset.options[option]);
  return value;
}

function checkboxOptions() {
  const value = {};
  value.asr_enabled = $("#asr").checked;
  value.ocr_enabled = $("#ocr").checked;
  value.vision_enabled = $("#vision").checked;
  value.diarization_enabled = $("#diarization").checked;
  return value;
}

function options() {
  return optionsForPreset($("#preset").value) || checkboxOptions();
}

function sameOptions(left, right) {
  return OPTION_KEYS.every(key => Boolean(left[key]) === Boolean(right[key]));
}

function matchingPreset(value) {
  for (const key of presetKeys()) {
    const preset = optionsForPreset(key);
    if (preset && sameOptions(preset, value)) return key;
  }
  return CUSTOM_PRESET;
}

function setCheckboxes(value) {
  $("#asr").checked = Boolean(value.asr_enabled);
  $("#ocr").checked = Boolean(value.ocr_enabled);
  $("#vision").checked = Boolean(value.vision_enabled);
  $("#diarization").checked = Boolean(value.diarization_enabled);
}

function syncOptionsFromPreset() {
  const value = optionsForPreset($("#preset").value);
  if (value) setCheckboxes(value);
  updateSummary();
}

function syncPresetFromOptions() {
  $("#preset").value = matchingPreset(checkboxOptions());
  updateSummary();
}

function applyGlobalSettings(settings) {
  const source = settings || {};
  const value = {};
  for (const option of OPTION_KEYS) value[option] = Boolean(source[option]);
  setCheckboxes(value);
  const requested = String(source.task_preset || "");
  const requestedOptions = optionsForPreset(requested);
  if (requested === CUSTOM_PRESET) {
    $("#preset").value = CUSTOM_PRESET;
  } else if (requestedOptions && sameOptions(requestedOptions, value)) {
    $("#preset").value = requested;
  } else {
    $("#preset").value = matchingPreset(value);
  }
}

function consoleUrl(id) {
  return id ? `${consoleBase}?vid=${encodeURIComponent(id)}` : consoleBase;
}

// 与本机服务地址保持一致：只接受回环地址与显式端口，公网地址与路径一律拒绝。
function localServer(raw) {
  const text = String(raw === undefined || raw === null ? "" : raw).trim().replace(/\/+$/, "");
  const match = /^http:\/\/(127\.0\.0\.1|localhost):(\d{1,5})$/.exec(text);
  if (!match) return "";
  const port = Number(match[2]);
  return port >= 1 && port <= 65535 ? `http://${match[1]}:${port}` : "";
}

function escapeHtml(value) {
  const text = String(value === undefined || value === null ? "" : value);
  return text.replace(/[&<>"']/g, ch => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

function recentItems(value) {
  if (Array.isArray(value)) return value;
  if (value && Array.isArray(value.items)) return value.items;
  return [];
}

function renderRecent(value) {
  const items = recentItems(value).filter(item => item && item.id).slice(0, RECENT_LIMIT);
  const list = $("#recentList");
  if (!list) return items;
  list.innerHTML = items.map(item => {
    const state = String(item.status || "");
    const progress = Math.max(0, Math.min(100, Math.round(Number(item.progress) || 0)));
    const title = escapeHtml(item.title || item.source || item.id);
    return `<li><button type="button" class="recent-item" data-id="${escapeHtml(item.id)}" title="${title}">`
      + `<span class="recent-name">${title}</span>`
      + `<span class="recent-meta"><span class="recent-chip" data-status="${escapeHtml(state)}">`
      + `${escapeHtml(statusText(state))}</span>`
      + `<span class="recent-progress">${progress}%</span></span></button></li>`;
  }).join("");
  // 列表最多完整显示 3 条，其余在列表内滚动；有更多时给出提示
  const more = $("#recentMore");
  if (more) {
    const rest = items.length - RECENT_VISIBLE;
    more.hidden = rest <= 0;
    more.textContent = rest > 0 ? `还有 ${rest} 条，向下滚动查看` : "";
  }
  const empty = $("#recentEmpty");
  if (empty) {
    empty.hidden = items.length > 0;
    empty.textContent = items.length ? "" : RECENT_EMPTY_TEXT;
  }
  return items;
}

function setServerHint(text, tone = "info") {
  const node = $("#serverHint");
  if (!node) return;
  node.textContent = text || "";
  node.dataset.tone = tone;
}

function applyServer(server) {
  consoleBase = `${server}/`;
  const input = $("#serverUrl");
  if (input) input.value = server;
}

async function refreshRecent(report) {
  if (refreshingRecent) return false;
  refreshingRecent = true;
  const button = $("#refreshRecent");
  if (button) button.disabled = true;
  try {
    const result = await call({type: "GET_RECENT_TASKS"}, RECENT_TIMEOUT_MS);
    renderRecent(result);
    return true;
  } catch (error) {
    const empty = $("#recentEmpty");
    if (empty) {
      empty.hidden = false;
      empty.textContent = RECENT_UNAVAILABLE_TEXT;
    }
    if (report) setStatus(friendlyError(error), "error");
    return false;
  } finally {
    refreshingRecent = false;
    if (button) button.disabled = false;
  }
}

async function refreshRecentAndStatus() {
  const ok = await refreshRecent(false);
  if (currentVideo) {
    try {
      await call({type: "CHECK_PAGE_STATUS", url: currentVideo.url}, RECENT_TIMEOUT_MS);
    } catch {
      // 徽标状态只是辅助提示，失败不打断最近任务刷新。
    }
  }
  return ok;
}

async function saveServerUrl() {
  const candidate = localServer($("#serverUrl").value);
  if (!candidate) {
    setStatus(SERVER_FORMAT_HINT, "error");
    return false;
  }
  $("#saveServer").disabled = true;
  try {
    const result = await call({type: "SET_SERVER_URL", serverUrl: candidate});
    const saved = localServer(result && result.serverUrl) || candidate;
    applyServer(saved);
    const version = result && result.version ? `（服务版本 ${result.version}）` : "";
    setServerHint(`已保存本机服务地址 ${saved}${version}`, "ok");
    await loadGlobalSettings({force: true});
    return true;
  } catch (error) {
    setStatus(friendlyError(error), "error");
    return false;
  } finally {
    $("#saveServer").disabled = false;
  }
}

async function detectServer() {
  $("#detectServer").disabled = true;
  setServerHint("正在检测本机服务…");
  try {
    const result = await call({type: "GET_HEALTH", probe: true});
    const server = localServer(result && result.server);
    if (!server) throw new Error("未检测到本机视频信息提取台服务，请确认视频信息提取台已启动");
    await call({type: "SET_SERVER_URL", serverUrl: server});
    applyServer(server);
    const version = result.version ? `（服务版本 ${result.version}）` : "";
    setServerHint(`已切换到本机服务 ${server}${version}`, "ok");
    await loadGlobalSettings({force: true});
    return true;
  } catch (error) {
    setServerHint(friendlyError(error), "error");
    return false;
  } finally {
    $("#detectServer").disabled = false;
  }
}

async function restoreServerUrl() {
  let stored = {};
  try {
    stored = await chrome.storage.local.get(SERVER_STORAGE_KEY) || {};
  } catch {
    stored = {};
  }
  const server = localServer(stored && stored.serverUrl) || DEFAULT_SERVER;
  applyServer(server);
}

function canReprocess(status) {
  return REPROCESS_STATUSES.has(String(status || ""));
}

function statusText(status) {
  return STATUS_TEXT[status] || (status ? String(status) : "未知");
}

function isChannelError(error) {
  if (!error) return false;
  if (error.channel === true) return true;
  return CHANNEL_ERROR_PATTERN.test(String(error.message || error));
}

function friendlyError(error) {
  const message = String((error && error.message) || "");
  if (isChannelError(error)) {
    return "插件后台未响应，请重新打开插件后重试";
  }
  return message || "插件请求失败，请重试";
}

function extensionOrigin() {
  try {
    if (typeof chrome !== "undefined" && chrome.runtime) {
      if (typeof chrome.runtime.getURL === "function") {
        const origin = new URL(chrome.runtime.getURL("")).origin;
        if (origin && origin !== "null") return origin;
      }
      const id = chrome.runtime.id || "";
      return id ? `chrome-extension://${id}` : "";
    }
    return "";
  } catch {
    return "";
  }
}

// GET 成功只说明本机服务可达；真实配对必须由服务端登记的插件 Origin 与令牌共同证明。
function settingsPaired(settings) {
  const expected = extensionOrigin();
  if (!expected || !settings) return false;
  return String(settings.extension_origin || "") === expected
    && settings.extension_token_set === true;
}

function isUnpairedError(error) {
  if (!error) return false;
  // 只有真实的未配对/鉴权错误才进入配对态：普通跨站 403（如“跨站请求被拒绝”）
  // 必须按普通失败展示，不能误判成配对失效。
  const message = String(error.message || error);
  if (error.status === 401) return true;
  if (UNPAIRED_PATTERN.test(message)) return true;
  // 旧服务端或时序下，未配对的插件可能先撞上主程序令牌校验，同样要给出配对恢复入口。
  return error.status === 403 && APP_TOKEN_PATTERN.test(message);
}

function pairingHint(message) {
  const base = String(message || "")
    .replace(/[，,。]?请重新配对。?$/, "")
    .replace(/[。.]$/, "");
  const text = base || "插件未配对或配对已失效";
  // 主程序令牌文案本身不含“未配对”，补上前缀，让配对区直接说明当前状态。
  const lead = base && APP_TOKEN_PATTERN.test(base) && !UNPAIRED_PATTERN.test(base)
    ? "插件未配对：" : "";
  return `${lead}${text}。请在下方输入新配对码并点击“配对”。`;
}

function requirePairing(message) {
  pairingRequired = true;
  const details = $("#pairing");
  if (details) details.open = true;
  const note = $("#pairStatus");
  if (note) {
    note.hidden = false;
    note.textContent = pairingHint(message);
  }
  setStatus(message || "插件未配对或配对已失效，请重新配对", "error");
  updateSummary();
}

function clearPairingRequirement() {
  pairingRequired = false;
  const details = $("#pairing");
  if (details) details.open = false;
  const note = $("#pairStatus");
  if (note) {
    note.hidden = true;
    note.textContent = "";
  }
}

function channelFailure(message) {
  const error = new Error(message);
  error.channel = true;
  return error;
}

function timeoutFailure(message) {
  const error = new Error(message);
  error.timeout = true;
  return error;
}

function normalizeFailure(error) {
  const wrapped = new Error(friendlyError(error));
  if (isChannelError(error)) wrapped.channel = true;
  if (error && error.timeout) wrapped.timeout = true;
  if (error && error.status) wrapped.status = error.status;
  return wrapped;
}

function withTimeout(promise, timeoutMs, message) {
  let timer = null;
  const guard = new Promise((_, reject) => {
    timer = setTimeout(() => reject(timeoutFailure(message)), timeoutMs);
  });
  return Promise.race([Promise.resolve(promise), guard]).finally(() => {
    if (timer) clearTimeout(timer);
  });
}

// 状态提示：成功/进度短暂显示后自动淡出；错误必须一直留在界面上，直到用户看到并处理。
// 文字与 tone 始终保留（逻辑判断读取 textContent），淡出只影响视觉。计时器不阻塞进程退出。
const STATUS_AUTOHIDE_MS = 5000;
let statusTimer = 0;

function setStatus(text, tone = "info") {
  const node = $("#status");
  node.textContent = text;
  node.dataset.tone = tone;
  if (statusTimer) {
    clearTimeout(statusTimer);
    statusTimer = 0;
  }
  if (node.classList) node.classList.toggle("show", Boolean(text));
  const persistent = tone === "error";
  if (text && !persistent && typeof setTimeout === "function") {
    statusTimer = setTimeout(() => {
      statusTimer = 0;
      if (node.classList) node.classList.remove("show");
    }, STATUS_AUTOHIDE_MS);
    if (statusTimer && typeof statusTimer.unref === "function") statusTimer.unref();
  }
  return text;
}

// 主题跟随主程序：每次打开弹窗读取一次主程序保存的主题（随设置一起返回），并缓存到本地存储，
// 下次打开先用缓存避免闪烁，再以服务端结果为准。
const THEME_ACCENTS = ["mint", "orange", "sky", "cream", "lavender", "sakura", "rose"];
const THEME_CACHE_KEY = "consoleTheme";
let appliedTheme = "";

function applyConsoleTheme(theme, accent) {
  const t = theme === "dark" ? "dark" : "light";
  const a = THEME_ACCENTS.includes(accent) ? accent : "mint";
  const key = t + "/" + a;
  if (key === appliedTheme) return;
  appliedTheme = key;
  const root = document.documentElement;
  if (!root || !root.dataset) return;
  root.dataset.theme = t;
  root.dataset.accent = a;
  try {
    if (typeof chrome !== "undefined" && chrome.storage && chrome.storage.local) {
      chrome.storage.local.set({[THEME_CACHE_KEY]: key});
    }
  } catch (error) { /* 缓存不可用时忽略 */ }
}

function restoreCachedTheme() {
  try {
    if (typeof chrome === "undefined" || !chrome.storage || !chrome.storage.local
        || typeof chrome.storage.local.get !== "function") return;
    chrome.storage.local.get(THEME_CACHE_KEY, items => {
      const cached = items && items[THEME_CACHE_KEY];
      if (typeof cached !== "string" || !cached.includes("/")) return;
      const [theme, accent] = cached.split("/");
      applyConsoleTheme(theme, accent);
    });
  } catch (error) { /* 缓存不可用时保持默认主题 */ }
}

// 处理中服务端响应慢时，弹窗不能整面板禁用干等：先用上次缓存的非敏感设置
// 立即恢复可点击状态，再后台拉取新鲜数据覆盖（绝不缓存 recent_tasks 或任何密钥）。
const SETTINGS_CACHE_KEY = "consoleSettingsCache";
function pickCacheableSettings(settings) {
  if (!settings || typeof settings !== "object") return null;
  return {
    task_preset: settings.task_preset,
    asr_enabled: Boolean(settings.asr_enabled),
    ocr_enabled: Boolean(settings.ocr_enabled),
    vision_enabled: Boolean(settings.vision_enabled),
    diarization_enabled: Boolean(settings.diarization_enabled),
    ui_theme: settings.ui_theme || "",
    ui_accent: settings.ui_accent || "",
    extension_origin: settings.extension_origin || "",
    extension_token_set: settings.extension_token_set === true,
  };
}
async function restoreCachedSettings() {
  try {
    if (settingsLoaded) return;
    const stored = await chrome.storage.local.get(SETTINGS_CACHE_KEY);
    const cached = stored && stored[SETTINGS_CACHE_KEY];
    if (!cached || typeof cached !== "object" || settingsLoaded) return;
    applyGlobalSettings(cached);
    applyConsoleTheme(cached.ui_theme, cached.ui_accent);
    settingsLoaded = true;
    if (settingsPaired(cached)) clearPairingRequirement();
    updateSummary();
  } catch (error) { /* 缓存不可用时退回正常加载流程 */ }
}

function needsVisionConsent(value) {
  return Boolean(value.vision_enabled) && !$("#visionConsent").checked;
}

function resetVisionConsent() {
  $("#visionConsent").checked = false;
}

function supportedUrl(raw) {
  let host;
  try {
    host = new URL(raw).hostname.toLowerCase();
  } catch {
    return false;
  }
  return SUPPORTED_HOSTS.some(suffix => host === suffix || host.endsWith("." + suffix));
}

function updateSummary() {
  const value = options();
  const enabled = [value.asr_enabled && "字幕转写", value.ocr_enabled && "画面文字转写",
    value.vision_enabled && "画面语义转写", value.diarization_enabled && "说话人分离"].filter(Boolean);
  const cost = value.vision_enabled ? "高" : value.ocr_enabled || value.diarization_enabled ? "中" : "低";
  $("#summary").textContent = `${enabled.join(" · ") || "未选择处理项"}｜成本 ${cost}`;
  $("#custom").hidden = $("#preset").value !== CUSTOM_PRESET;
  $("#cloud").hidden = !value.vision_enabled;
  $("#preset").disabled = !settingsLoaded;
  $("#asr").disabled = !settingsLoaded;
  $("#ocr").disabled = !settingsLoaded;
  $("#vision").disabled = !settingsLoaded;
  $("#diarization").disabled = !settingsLoaded || !value.asr_enabled;
  const invalid = !settingsLoaded || !currentVideo || !enabled.length || pairingRequired
    || (value.diarization_enabled && !value.asr_enabled)
    || needsVisionConsent(value);
  $("#process").disabled = invalid;
  $("#reprocess").disabled = invalid;
}

function clearBadge() {
  try {
    if (chrome.action && typeof chrome.action.setBadgeText === "function") {
      const pending = chrome.action.setBadgeText({text: ""});
      if (pending && typeof pending.catch === "function") pending.catch(() => {});
    }
  } catch {
    // 徽标只是辅助提示，失败不影响弹窗。
  }
}

function openKeepAlivePort() {
  try {
    if (chrome.runtime && typeof chrome.runtime.connect === "function") {
      return chrome.runtime.connect({name: KEEPALIVE_PORT});
    }
  } catch {
    // 无法建立保活端口时仍然尝试发送消息。
  }
  return null;
}

function sendOnce(message, timeoutMs) {
  const port = openKeepAlivePort();
  let timer = null;
  return new Promise((resolve, reject) => {
    let settled = false;
    const finish = (settle, value) => {
      if (settled) return;
      settled = true;
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
      settle(value);
    };
    const fail = error => finish(reject, error);
    if (port && port.onDisconnect && typeof port.onDisconnect.addListener === "function") {
      try {
        port.onDisconnect.addListener(() => {
          let detail = "";
          try {
            const lastError = chrome.runtime && chrome.runtime.lastError;
            detail = String((lastError && lastError.message) || "");
          } catch {
            detail = "";
          }
          fail(channelFailure(
            `插件后台连接已断开（${detail || "message port closed"}）`));
        });
      } catch {
        // 端口已关闭时不再注册。
      }
    }
    timer = setTimeout(() => fail(timeoutFailure(
      `插件后台响应超时（${Math.round(timeoutMs / 1000)} 秒）：请确认视频信息提取台已启动后重试`)), timeoutMs);
    let request = null;
    try {
      request = chrome.runtime.sendMessage(message);
    } catch (error) {
      fail(error);
      return;
    }
    Promise.resolve(request).then(value => finish(resolve, value), fail);
  }).finally(() => {
    if (port) {
      try {
        port.disconnect();
      } catch {
        // 端口已随弹窗关闭时无需再次处理。
      }
    }
  });
}

async function callOnce(message, timeoutMs) {
  try {
    const response = await sendOnce(message, timeoutMs);
    if (!response) throw new Error("插件后台未响应，请重新打开插件后重试");
    if (!response.ok) {
      const error = new Error(response.error || "本机服务请求失败");
      if (response.status) error.status = response.status;
      throw error;
    }
    return response.result;
  } catch (error) {
    throw normalizeFailure(error);
  }
}

function autoRetryable(message) {
  return Boolean(message) && AUTO_RETRY_TYPES.has(message.type);
}

async function callWithRetry(message, timeoutMs) {
  try {
    return await callOnce(message, timeoutMs);
  } catch (error) {
    if (!autoRetryable(message) || !isChannelError(error)) throw error;
    const recovered = await callOnce(message, timeoutMs);
    if (message.type === "SUBMIT_VIDEO" && recovered && typeof recovered === "object") {
      recoveredSubmissions.add(recovered);
    }
    return recovered;
  }
}

function submissionSource(message) {
  return String((message && (message.url || message.source)) || "");
}

async function call(message, timeoutMs = MESSAGE_TIMEOUT_MS) {
  if (!message || message.type !== "SUBMIT_VIDEO") {
    return callWithRetry(message, timeoutMs);
  }
  const source = submissionSource(message);
  const pending = pendingSubmissions.get(source);
  if (pending) return pending;
  const task = callWithRetry(message, timeoutMs);
  pendingSubmissions.set(source, task);
  try {
    return await task;
  } finally {
    pendingSubmissions.delete(source);
  }
}

function globalSettings() {
  const value = options();
  const preset = $("#preset").value === CUSTOM_PRESET ? CUSTOM_PRESET : matchingPreset(value);
  return {task_preset: preset, ...value};
}

function clearLoadingStatus() {
  if ($("#status").textContent === SETTINGS_LOADING_TEXT) setStatus("");
}

async function loadGlobalSettings(options) {
  const force = Boolean(options && options.force);
  // 配对成功必须发起一次新读取；在途读取以代次区分，旧响应不得回写新状态。
  if (settingsLoading && !force) return settingsLoaded;
  const generation = ++settingsGeneration;
  settingsLoading = true;
  setStatus(SETTINGS_LOADING_TEXT);
  $("#retrySettings").hidden = true;
  try {
    const settings = await call({type: "GET_SETTINGS", withRecent: true}, STARTUP_TIMEOUT_MS);
    if (generation !== settingsGeneration) return settingsLoaded;
    if (!settings || typeof settings !== "object") throw new Error(SETTINGS_EMPTY_TEXT);
    applyGlobalSettings(settings);
    applyConsoleTheme(settings.ui_theme, settings.ui_accent);
    renderRecent(Array.isArray(settings.recent_tasks) ? settings.recent_tasks : []);
    settingsLoaded = true;
    const safeCache = pickCacheableSettings(settings);
    if (safeCache) {
      try { chrome.storage.local.set({[SETTINGS_CACHE_KEY]: safeCache}).catch(() => {}); }
      catch (error) { /* 缓存写入失败不影响本次加载 */ }
    }
    if (settingsPaired(settings)) clearPairingRequirement();
    else requirePairing(PAIRING_REQUIRED_TEXT);
    clearLoadingStatus();
  } catch (error) {
    if (generation !== settingsGeneration) return settingsLoaded;
    const message = friendlyError(error);
    // 有缓存设置时保持弹窗可点击，仅提示错误；未配对才作废缓存态要求重新配对。
    if (isUnpairedError(error)) { settingsLoaded = false; requirePairing(message); }
    else setStatus(message, "error");
  } finally {
    if (generation === settingsGeneration) {
      settingsLoading = false;
      $("#retrySettings").hidden = settingsLoaded;
      updateSummary();
    }
  }
  return settingsLoaded;
}

async function rememberTask(id) {
  if (!id) return;
  currentTaskId = String(id);
  $("#openConsole").dataset.id = currentTaskId;
  try {
    await chrome.storage.local.set({currentTaskId});
  } catch {
    // 存储失败不阻断当前操作。
  }
}

async function showReused(result) {
  await rememberTask(result.id);
  const status = String(result.status || "");
  const recovered = recoveredSubmissions.delete(result);
  if (canReprocess(status)) {
    // 自动重连回来也可能命中已结束的旧任务，此时不能当成本次提交成功。
    setStatus("该视频已存在，未重复处理；可按新配置重新处理。");
    $("#reprocess").hidden = false;
    $("#reprocess").dataset.id = result.id;
    return;
  }
  if (recovered && ACTIVE_STATUSES.has(status)) {
    setStatus(`已提交任务 ${result.id}（状态：${statusText(status)}），可关闭插件，本机继续处理。`, "ok");
  } else {
    setStatus(`该视频已在任务列表中（状态：${statusText(status)}），不会重复处理；请打开视频信息提取台查看进度。`);
  }
  $("#reprocess").hidden = true;
  $("#reprocess").dataset.id = "";
}

function populatePresets() {
  const keys = presetKeys();
  const optionsHtml = keys.map(key => `<option value="${key}">${presetTitle(key)}</option>`);
  optionsHtml.push(`<option value="${CUSTOM_PRESET}">${presetTitle(CUSTOM_PRESET)}</option>`);
  $("#preset").innerHTML = optionsHtml.join("");
  $("#preset").value = keys[0] || CUSTOM_PRESET;
}

function bindEvents() {
  $("#preset").addEventListener("change", syncOptionsFromPreset);
  $("#asr").addEventListener("change", () => {
    if (!$("#asr").checked) $("#diarization").checked = false;
    syncPresetFromOptions();
  });
  for (const selector of ["#ocr", "#vision", "#diarization"]) {
    $(selector).addEventListener("change", syncPresetFromOptions);
  }
  $("#visionConsent").addEventListener("change", updateSummary);

  $("#process").addEventListener("click", async () => {
    const selected = options();
    if (!settingsLoaded) {
      setStatus(SETTINGS_UNAVAILABLE_TEXT, "error");
      return;
    }
    if (!currentVideo) {
      setStatus(UNSUPPORTED_PAGE_TEXT, "error");
      return;
    }
    if (needsVisionConsent(selected)) {
      setStatus(VISION_CONSENT_REQUIRED, "error");
      return;
    }
    $("#process").disabled = true;
    $("#reprocess").hidden = true;
    setStatus("正在提交…");
    try {
      await call({type: "PUT_SETTINGS", values: globalSettings()});
      const result = await call({type: "SUBMIT_VIDEO", url: currentVideo.url});
      resetVisionConsent();
      if (result.reused) {
        await showReused(result);
      } else {
        await rememberTask(result.id);
        setStatus(`已提交任务 ${result.id}，可关闭插件，本机继续处理。`, "ok");
        $("#reprocess").hidden = true;
        $("#reprocess").dataset.id = "";
      }
      refreshRecent(false);
      notifyPageStatus();
    } catch (error) {
      const message = friendlyError(error);
      if (isUnpairedError(error)) requirePairing(message);
      else setStatus(message, "error");
    } finally {
      updateSummary();
    }
  });

  $("#reprocess").addEventListener("click", async () => {
    const selected = options();
    if (!settingsLoaded) {
      setStatus(SETTINGS_UNAVAILABLE_TEXT, "error");
      return;
    }
    if (needsVisionConsent(selected)) {
      setStatus(VISION_CONSENT_REQUIRED, "error");
      return;
    }
    $("#reprocess").disabled = true;
    try {
      const id = $("#reprocess").dataset.id;
      const result = await call({type: "REPROCESS_VIDEO", id, options: selected});
      const next = result.id || id;
      resetVisionConsent();
      await rememberTask(next);
      setStatus(`已开始重新处理任务 ${next}`, "ok");
      $("#reprocess").hidden = true;
      refreshRecent(false);
      notifyPageStatus();
    } catch (error) {
      const message = friendlyError(error);
      if (isUnpairedError(error)) requirePairing(message);
      else setStatus(message, "error");
    } finally {
      updateSummary();
    }
  });

  $("#retrySettings").addEventListener("click", async () => {
    await loadGlobalSettings();
  });

  $("#refreshRecent").addEventListener("click", refreshRecentAndStatus);
  $("#recentList").addEventListener("click", event => {
    const target = event && event.target;
    const trigger = target && typeof target.closest === "function"
      ? target.closest("button[data-id]")
      : null;
    const id = trigger && trigger.dataset ? trigger.dataset.id : "";
    if (id) chrome.tabs.create({url: consoleUrl(id)});
  });
  $("#saveServer").addEventListener("click", saveServerUrl);
  $("#detectServer").addEventListener("click", detectServer);

  $("#openConsole").addEventListener("click", () => {
    chrome.tabs.create({url: consoleUrl(currentTaskId)});
  });
  $("#openConsolePair").addEventListener("click", () => {
    chrome.tabs.create({url: consoleUrl("")});
  });

  const statusEl = $("#status");
  if (statusEl) {
    statusEl.addEventListener("click", () => {
      if (statusEl.dataset.tone === "error") setStatus("");
    });
  }

  $("#pair").addEventListener("click", async () => {
    if (pairing) return;
    const token = $("#pairToken").value.trim();
    if (!token) {
      setStatus("请先粘贴从视频信息提取台生成的配对码", "error");
      $("#pairToken").focus();
      return;
    }
    pairing = true;
    $("#pair").disabled = true;
    try {
      await call({type: "PAIR", token});
      clearPairingRequirement();
      $("#pairToken").value = "";
      await loadGlobalSettings({force: true});
      if (settingsLoaded) setStatus("插件配对成功", "ok");
    } catch (error) {
      const message = friendlyError(error);
      if (isUnpairedError(error)) requirePairing(message);
      else setStatus(message, "error");
    } finally {
      pairing = false;
      $("#pair").disabled = false;
    }
  });
}

// 页面已处理时在图标上给出轻量徽标提示；不占用保活端口，也不阻塞弹窗初始化。
function notifyPageStatus() {
  if (!currentVideo || !chrome.runtime || typeof chrome.runtime.sendMessage !== "function") return;
  try {
    const pending = chrome.runtime.sendMessage({type: "CHECK_PAGE_STATUS", url: currentVideo.url});
    if (pending && typeof pending.catch === "function") pending.catch(() => {});
  } catch {
    // 徽标只是辅助提示，失败不影响弹窗其余状态。
  }
}

async function loadCurrentVideo() {
  currentVideo = null;
  $("#video").textContent = VIDEO_LOADING_TEXT;
  let tab = null;
  try {
    const tabs = await withTimeout(
      chrome.tabs.query({active: true, currentWindow: true}),
      TAB_TIMEOUT_MS,
      "读取当前标签页超时",
    );
    tab = tabs && tabs[0] ? tabs[0] : null;
  } catch {
    $("#video").textContent = MISSING_SCRIPT_TEXT;
    updateSummary();
    return;
  }
  if (tab && tab.url && !supportedUrl(tab.url)) {
    $("#video").textContent = UNSUPPORTED_PAGE_TEXT;
    updateSummary();
    return;
  }
  // 优先通过 activeTab 返回的 tab.url / tab.title 本地规范化，无需向第三方页面注入内容脚本。
  if (tab && tab.url && typeof VideoSites === "object" && VideoSites
      && typeof VideoSites.canonicalize === "function") {
    const canonical = VideoSites.canonicalize(tab.url);
    if (!canonical) {
      currentVideo = null;
      $("#video").textContent = UNSUPPORTED_PAGE_TEXT;
      updateSummary();
      return;
    }
    let host = "";
    try { host = new URL(tab.url).hostname; } catch {}
    currentVideo = {url: canonical, title: tab.title || canonical, platform: host};
    $("#video").textContent = currentVideo.title;
    notifyPageStatus();
    updateSummary();
    return;
  }
  // 兼容旧测试替身：当模拟环境未提供 tab.url 时回退消息通道
  try {
    const info = await withTimeout(
      chrome.tabs.sendMessage(tab.id, {type: "GET_VIDEO_INFO"}),
      TAB_TIMEOUT_MS,
      "读取页面视频信息超时",
    );
    if (!info || !info.url) {
      currentVideo = null;
      $("#video").textContent = UNSUPPORTED_PAGE_TEXT;
      return;
    }
    currentVideo = info;
    $("#video").textContent = info.title;
    notifyPageStatus();
  } catch (error) {
    currentVideo = null;
    const missing = Boolean(error && error.timeout) || isChannelError(error);
    $("#video").textContent = missing ? MISSING_SCRIPT_TEXT : UNSUPPORTED_PAGE_TEXT;
  } finally {
    updateSummary();
  }
}

async function restoreTaskId() {
  let stored = {};
  try {
    stored = await chrome.storage.local.get(STORAGE_KEYS) || {};
  } catch {
    stored = {};
  }
  if (stored && stored.currentTaskId) currentTaskId = String(stored.currentTaskId);
  $("#openConsole").dataset.id = currentTaskId;
}

function reportInitFailure(error) {
  try {
    setStatus(friendlyError(error), "error");
    $("#retrySettings").hidden = false;
  } catch {
    // 初始化失败时同样不得留下未处理异常。
  }
  return null;
}

async function init() {
  restoreCachedTheme();
  bindEvents();
  clearBadge();
  populatePresets();
  $("#retrySettings").hidden = true;
  $("#pairStatus").hidden = true;
  $("#pairing").open = false;
  updateSummary();
  const settingsReady = loadGlobalSettings();
  await restoreCachedSettings();
  await Promise.all([settingsReady, loadCurrentVideo(), restoreTaskId(), restoreServerUrl()]);
  updateSummary();
}

const ready = typeof document !== "undefined" ? init().catch(reportInitFailure) : Promise.resolve();
if (typeof module !== "undefined") {
  module.exports = {
    MESSAGE_TIMEOUT_MS, TAB_TIMEOUT_MS, CONSOLE_BASE, DEFAULT_SERVER, SERVER_STORAGE_KEY,
    RECENT_LIMIT, RECENT_EMPTY_TEXT, CUSTOM_PRESET, PRESET_KEYS, OPTION_KEYS,
    SETTINGS_LOADING_TEXT, AUTO_RETRY_TYPES,
    call, canReprocess, consoleUrl, statusText, friendlyError, isChannelError, setStatus,
    options, updateSummary, applyGlobalSettings, matchingPreset, syncOptionsFromPreset,
    syncPresetFromOptions, loadGlobalSettings, loadCurrentVideo, withTimeout, ready,
    needsVisionConsent, resetVisionConsent, supportedUrl, localServer, escapeHtml,
    extensionOrigin, settingsPaired,
    recentItems, renderRecent, refreshRecent, refreshRecentAndStatus, saveServerUrl,
    detectServer, restoreServerUrl,
  };
}
