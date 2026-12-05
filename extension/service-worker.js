const SERVER = "http://127.0.0.1:8000";
const SERVER_STORAGE_KEY = "serverUrl";
const SERVER_FORMAT_ERROR = "本机服务地址仅支持 http://127.0.0.1:<端口> 或 http://localhost:<端口>";
const NOT_OUR_SERVICE_ERROR = "该地址不是视频信息提取台服务，请检查本机服务端口";
const NO_SERVICE_ERROR = "未检测到本机视频信息提取台服务，请确认视频信息提取台已启动";
const PROBE_PORTS = Array.from({length: 21}, (_, index) => 8000 + index)
  .concat([8080, 8081, 8888, 9000]);
const PROBE_TIMEOUT_MS = 1500;
const HEALTH_TIMEOUT_MS = 5000;
const RECENT_LIMIT = 5;
// 弹窗打开时会同时读取最近任务和当前页面状态；短缓存让两者共用同一次任务列表请求。
const RECENT_CACHE_MS = 3000;
// 元数据解析（yt-dlp）后端超时约 25 秒，取 40 秒留出排队与网络余量。
const TIMEOUT_MS = 40000;
const UPGRADE_SERVER_TEXT = "本机服务版本过旧，缺少独立配对令牌接口，请升级视频信息提取台后重试";
const ERROR_TEXT = {
  timeout: "本机服务响应超时（40 秒），已取消本次等待；服务可能正在解析视频，请稍后重试",
  canceled: "请求已取消，本次等待已终止，请重新发起操作",
  network: "无法连接本机服务（127.0.0.1:8000），请确认视频信息提取台已启动",
  unpaired: "插件未配对或配对已失效，请重新配对",
  unknown: "本机服务请求失败，请稍后重试",
};

function detailText(detail) {
  if (detail === undefined || detail === null || detail === "") return "";
  if (Array.isArray(detail)) {
    return detail.map(item => {
      if (item && typeof item === "object") {
        const loc = Array.isArray(item.loc)
          ? item.loc.filter(part => part !== "body").join(".")
          : "";
        const message = item.msg || item.message || JSON.stringify(item);
        return loc ? `${loc}：${message}` : String(message);
      }
      return String(item);
    }).filter(Boolean).join("；");
  }
  if (typeof detail === "object") {
    return detail.msg || detail.message || JSON.stringify(detail);
  }
  return String(detail);
}

/**
 * 只接受本机回环地址：Bearer 令牌绝不能发往公网或局域网主机。
 * 端口单独配置，便于 8000 被占用时回退到其他本机端口。
 */
function normalizeServerUrl(raw) {
  const text = String(raw === undefined || raw === null ? "" : raw).trim();
  const match = /^http:\/\/(127\.0\.0\.1|localhost):(\d{1,5})\/?$/.exec(text);
  if (!match) throw new Error(SERVER_FORMAT_ERROR);
  const port = Number(match[2]);
  if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error(SERVER_FORMAT_ERROR);
  return `http://${match[1]}:${port}`;
}

function isLocalServer(base) {
  try {
    return normalizeServerUrl(base) === base;
  } catch {
    return false;
  }
}

function serverLabel(base) {
  return String(base || SERVER).replace(/^http:\/\//, "").replace(/\/+$/, "");
}

async function serverBase() {
  try {
    const stored = await chrome.storage.local.get(SERVER_STORAGE_KEY);
    const value = stored && stored[SERVER_STORAGE_KEY];
    if (value) return normalizeServerUrl(value);
  } catch {
    // 存储不可用或保存值非法时退回默认地址。
  }
  return SERVER;
}

function networkText(base) {
  return `无法连接本机服务（${serverLabel(base)}），请确认视频信息提取台已启动`;
}

function httpError(status, detail) {
  const text = detailText(detail);
  if (text) return text;
  if (status === 401 || status === 403) return ERROR_TEXT.unpaired;
  return `本机服务返回错误（HTTP ${status}）`;
}

function mapError(error, base = SERVER) {
  if (!error) return ERROR_TEXT.unknown;
  if (error.name === "AbortError" || error.name === "TimeoutError") return ERROR_TEXT.timeout;
  const message = String(error.message || "");
  if (error.name === "TypeError" || /Failed to fetch|NetworkError|fetch failed|Load failed/i.test(message)) {
    return networkText(base);
  }
  if (/abort/i.test(message)) return ERROR_TEXT.timeout;
  return message || ERROR_TEXT.unknown;
}

function responseHeader(headers, name) {
  if (!headers) return "";
  try {
    if (typeof headers.get === "function") {
      const value = headers.get(name);
      return value === undefined || value === null ? "" : String(value);
    }
  } catch {
    // 非标准 Headers 实现时退回普通对象读取。
  }
  const target = String(name || "").toLowerCase();
  for (const key of Object.keys(headers)) {
    if (key.toLowerCase() !== target) continue;
    const value = headers[key];
    return value === undefined || value === null ? "" : String(value);
  }
  return "";
}

async function request(path, method, body, authenticate = true, timeoutMs = TIMEOUT_MS,
                       baseOverride = null, includeResponse = false) {
  const base = baseOverride ? normalizeServerUrl(baseOverride) : await serverBase();
  if (!isLocalServer(base)) throw new Error(SERVER_FORMAT_ERROR);
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => { timedOut = true; controller.abort(); }, timeoutMs);
  try {
    const stored = authenticate ? await chrome.storage.local.get("pairToken") : {};
    const hasBody = method !== "GET" && method !== "HEAD";
    // Accept 是 CORS 安全列表头；GET 不发送 Content-Type，避免触发额外预检。
    const requestHeaders = {Accept: "application/json"};
    if (hasBody) requestHeaders["Content-Type"] = "application/json";
    if (authenticate) requestHeaders.Authorization = `Bearer ${(stored && stored.pairToken) || ""}`;
    const requestInit = {method, headers: requestHeaders, signal: controller.signal, redirect: "error"};
    if (hasBody) {
      requestInit.body = JSON.stringify(body || {});
    }
    const response = await fetch(base + path, requestInit);
    const result = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(httpError(response.status, result.detail));
      error.status = response.status;
      throw error;
    }
    return includeResponse ? {data: result, headers: response.headers} : result;
  } catch (error) {
    if (error && error.name === "AbortError") {
      throw new Error(timedOut ? ERROR_TEXT.timeout : ERROR_TEXT.canceled);
    }
    const mapped = new Error(mapError(error, base));
    if (error && error.status) mapped.status = error.status;
    throw mapped;
  } finally {
    clearTimeout(timer);
  }
}

function summarizeTask(row) {
  const raw = Number(row && row.progress);
  const progress = Number.isFinite(raw) ? Math.max(0, Math.min(100, Math.round(raw))) : 0;
  return {
    id: String((row && row.id) || ""),
    title: String((row && row.title) || ""),
    status: String((row && row.status) || ""),
    progress,
    source: String((row && row.source) || ""),
  };
}

let recentCache = {base: "", at: 0, rows: null};
let recentInFlight = null;
let recentGeneration = 0;

function invalidateRecentCache() {
  recentGeneration += 1;
  recentCache = {base: "", at: 0, rows: null};
  recentInFlight = null;
}

async function recentRows() {
  const base = await serverBase();
  if (recentCache.rows && recentCache.base === base
      && Date.now() - recentCache.at < RECENT_CACHE_MS) {
    return recentCache.rows;
  }
  if (recentInFlight && recentInFlight.base === base) return recentInFlight.promise;
  const generation = recentGeneration;
  const promise = (async () => {
    const data = await request("/api/videos", "GET", null, true, TIMEOUT_MS, base);
    const rows = Array.isArray(data && data.items)
      ? data.items.filter(row => row && row.id)
      : [];
    if (generation === recentGeneration) recentCache = {base, at: Date.now(), rows};
    return rows;
  })();
  recentInFlight = {base, promise};
  try {
    return await promise;
  } finally {
    if (recentInFlight && recentInFlight.promise === promise) recentInFlight = null;
  }
}

async function recentTasks(limit = RECENT_LIMIT) {
  const rows = await recentRows();
  return rows.slice(0, limit).map(summarizeTask);
}

async function health(base = null, timeoutMs = HEALTH_TIMEOUT_MS) {
  const target = base ? normalizeServerUrl(base) : await serverBase();
  const response = await request("/healthz", "GET", null, false, timeoutMs, target, true);
  const data = response && response.data ? response.data : {};
  if (!data || data.service !== "video-asr") throw new Error(NOT_OUR_SERVICE_ERROR);
  return {
    service: data.service,
    status: String(data.status || "ok"),
    version: String(data.version || data.app_version || data.server_version
      || responseHeader(response && response.headers, "x-app-version") || ""),
    server: target,
  };
}

async function detectServer() {
  const configured = await serverBase();
  const candidates = [configured, ...PROBE_PORTS.map(port => `http://127.0.0.1:${port}`)];
  for (const base of new Set(candidates)) {
    try {
      return await health(base, PROBE_TIMEOUT_MS);
    } catch {
      // 逐个端口探测：被其他程序占用或未启动都直接换下一个。
    }
  }
  throw new Error(NO_SERVICE_ERROR);
}

function sameSource(left, right) {
  const normalize = value => String(value || "").trim().replace(/\/+$/, "");
  return Boolean(normalize(left)) && normalize(left) === normalize(right);
}

async function pageStatus(url) {
  const target = String(url || "").trim();
  if (!target) return {processed: false, id: "", status: "", progress: 0, title: ""};
  const rows = await recentRows();
  const found = rows.find(row => row && sameSource(row.source, target));
  if (!found) return {processed: false, id: "", status: "", progress: 0, title: ""};
  const summary = summarizeTask(found);
  return {processed: true, ...summary};
}

async function handle(message) {
  if (message.type === "PAIR") {
    // 配对码只用于配对，必须换回独立 Bearer；配对码本身绝不作为凭据保存。
    let result;
    try {
      result = await request("/api/extension/pair", "POST",
        {token: message.token, upgrade: true}, false);
    } catch (error) {
      const status = Number(error && error.status) || 0;
      if (status === 404 || status === 405 || status === 422) {
        throw new Error(UPGRADE_SERVER_TEXT);
      }
      throw error;
    }
    const issued = result && (result.access_token || result.accessToken);
    if (!issued) throw new Error(UPGRADE_SERVER_TEXT);
    await chrome.storage.local.set({pairToken: String(issued)});
    return result;
  }
  if (message.type === "GET_SETTINGS") {
    const settings = await request("/api/settings", "GET");
    if (!message.withRecent) return settings;
    let recent = [];
    try {
      recent = await recentTasks();
    } catch {
      // 最近任务只是辅助信息，读取失败不得影响全局设置。
    }
    return {...settings, recent_tasks: recent};
  }
  if (message.type === "PUT_SETTINGS") {
    return await request("/api/settings", "PUT", {values: message.values || {}});
  }
  if (message.type === "SUBMIT_VIDEO") {
    const result = await request("/api/videos", "POST", {url: message.url, ...message.options});
    invalidateRecentCache();
    return result;
  }
  if (message.type === "REPROCESS_VIDEO") {
    const result = await request(`/api/videos/${encodeURIComponent(message.id)}/reprocess`, "POST", message.options);
    invalidateRecentCache();
    return result;
  }
  if (message.type === "GET_HEALTH") {
    return message.probe ? await detectServer() : await health();
  }
  if (message.type === "GET_RECENT_TASKS") {
    return {items: await recentTasks()};
  }
  if (message.type === "CHECK_PAGE_STATUS") {
    return await pageStatus(message.url);
  }
  if (message.type === "SET_SERVER_URL") {
    const serverUrl = normalizeServerUrl(message.serverUrl || message.url || message.value);
    // 先向 /healthz 确认服务身份，避免把 Bearer 发到占用同一端口的其他程序。
    const info = await health(serverUrl);
    await chrome.storage.local.set({serverUrl});
    invalidateRecentCache();
    return {serverUrl, defaultServer: SERVER, service: info.service, version: info.version};
  }
  throw new Error("未知操作");
}

function setBadge(text, color) {
  try {
    const action = chrome.action;
    if (!action) return;
    if (typeof action.setBadgeText === "function") {
      const pending = action.setBadgeText({text: text || ""});
      if (pending && typeof pending.catch === "function") pending.catch(() => {});
    }
    if (color && typeof action.setBadgeBackgroundColor === "function") {
      const painted = action.setBadgeBackgroundColor({color});
      if (painted && typeof painted.catch === "function") painted.catch(() => {});
    }
  } catch {
    // 徽标只是辅助提示，失败不得影响消息回复。
  }
}

function registerKeepAlive() {
  if (typeof chrome === "undefined" || !chrome.runtime || !chrome.runtime.onConnect) return;
  chrome.runtime.onConnect.addListener(port => {
    if (!port || port.name !== "keepalive") return;
    if (port.onDisconnect && typeof port.onDisconnect.addListener === "function") {
      port.onDisconnect.addListener(() => {});
    }
  });
}

if (typeof module !== "undefined") {
  module.exports = {
    SERVER, SERVER_STORAGE_KEY, TIMEOUT_MS, HEALTH_TIMEOUT_MS, PROBE_TIMEOUT_MS, RECENT_LIMIT,
    RECENT_CACHE_MS, UPGRADE_SERVER_TEXT, PROBE_PORTS, ERROR_TEXT, detailText, httpError,
    mapError, request, handle, setBadge, registerKeepAlive, responseHeader, normalizeServerUrl,
    isLocalServer, serverBase, serverLabel, networkText, summarizeTask, recentRows,
    invalidateRecentCache, recentTasks, health, detectServer, sameSource, pageStatus,
  };
}

if (typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.onMessage) {
  // 徽标只表达“当前页面已处理”：其它成功/失败已由弹窗状态条说明，常驻 OK/ERR 会在不支持的页面
  // 或未配对时留下无意义英文标记；后台随时可能休眠，短时提示同样不可靠，因此只在状态检查时写徽标。
  chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    (async () => {
      const statusCheck = Boolean(message) && message.type === "CHECK_PAGE_STATUS";
      try {
        const result = await handle(message);
        if (statusCheck) {
          const processed = Boolean(result && result.processed);
          setBadge(processed ? "✓" : "", processed ? "#1d4ed8" : null);
        }
        sendResponse({ok: true, result});
      } catch (error) {
        if (statusCheck) setBadge("");
        const reply = {ok: false, error: mapError(error)};
        if (error && error.status) reply.status = error.status;
        sendResponse(reply);
      }
    })();
    return true;
  });
  registerKeepAlive();
}
