# -*- coding: utf-8 -*-
"""外部 CLI 长调用作业层：异步作业 + 结果缓存 + 单飞去重。

两个适配器（抖音 ``douyin_official``、B站 ``bili_tools``）每次调用都要起一个
子进程并初始化 SDK，实测冷启动约 10 秒。同步端点会把这段等待原样压在前端请求
上，两个 tab 并发时还会重复起进程。这里不改 CLI 协议，只在上层加一层与翻译
作业同构的作业层：

- ``submit`` 立即返回 ``job_id``，真正的 CLI 调用在 daemon 线程里执行；
- 同键（平台/动作/来源/数量/游标）在途请求复用同一作业，避免重复起进程；
- 成功结果按平台 TTL 缓存（抖音 120 秒、B站 60 秒），登录/退出/切换时
  ``invalidate`` 清空缓存并把在途作业标记为过期，绝不把上一个账号的数据
  返回给新账号；
- 作业级墙钟超时由 watchdog 线程兜底；适配器自身的 ``--json`` 调用超时仍是
  30 秒，两层互不替代。

作业只读发现视频条目，不下载媒体、不创建任务；错误统一归一为
``not_installed`` / ``auth_required`` / ``incompatible`` / ``cli_error`` /
``timeout`` / ``stale``，并给出建议的 HTTP 状态码供端点或前端映射。
"""
import threading
import time
import uuid

import bili_tools
import douyin_official

PLATFORMS = ("douyin", "bili")
ACTIONS = ("works", "fav", "own")
# 平台 → 动作 → 允许的来源。抖音 ``works`` 读自有作品/收藏；B站
# ``works`` 保留观看历史与稍后再看，``own`` 读当前账号投稿（page 分页），
# ``fav`` 按收藏夹 media_id 分页读取内容。
ACTION_SOURCES = {
    "douyin": {"works": ("own", "favorites")},
    "bili": {"works": ("history", "later"), "fav": ("fav",),
             "own": ("own",)},
}
FAV_DEFAULT_PAGE_SIZE = 20
FAV_MIN_PAGE_SIZE = 1
FAV_MAX_PAGE_SIZE = 20
OWN_DEFAULT_PAGE_SIZE = 20
OWN_MIN_PAGE_SIZE = 1
OWN_MAX_PAGE_SIZE = 50
DEFAULT_SOURCE = {"douyin": "own", "bili": "history"}
DEFAULT_COUNT = {
    ("douyin", "own"): 10,
    ("douyin", "favorites"): 10,
    ("bili", "history"): 30,
}
COUNT_RANGE = {
    ("douyin", "own"): (1, 30),
    ("douyin", "favorites"): (1, 30),
    ("bili", "history"): (1, 100),
}

CACHE_TTL_SECONDS = {"douyin": 120.0, "bili": 60.0}
JOB_TIMEOUT_SECONDS = 60.0
JOB_TTL_SECONDS = 600.0
MAX_JOBS = 128
TERMINAL_STATES = ("done", "error")

_LOCK = threading.RLock()
_JOBS = {}
_RUNNING_BY_KEY = {}
_CACHE = {}
_GENERATION = {platform: 0 for platform in PLATFORMS}


class _Job(object):
    __slots__ = ("job_id", "platform", "action", "source", "count",
                 "max_time", "media_id", "uid", "page", "page_size", "key",
                 "state", "stage", "started_at", "finished_at", "result",
                 "error", "error_kind", "http_status", "done", "timer")

    def __init__(self, platform, action, source, count, max_time, key,
                 media_id=None, uid=None, page=None, page_size=None):
        self.job_id = uuid.uuid4().hex
        self.platform = platform
        self.action = action
        self.source = source
        self.count = count
        self.max_time = max_time
        self.media_id = media_id
        self.uid = uid
        self.page = page
        self.page_size = page_size
        self.key = key
        self.state = "running"
        self.stage = "queued"
        self.started_at = time.time()
        self.finished_at = None
        self.result = None
        self.error = None
        self.error_kind = None
        self.http_status = 200
        self.done = threading.Event()
        self.timer = None


def _safe_text(value, limit=300):
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    return text[:limit]


def _int_param(value, name, minimum=0, maximum=None):
    if isinstance(value, bool) or value is None:
        raise ValueError("%s 必须是非负整数" % name)
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError("%s 必须是非负整数" % name)
        value = int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text or not text.isdigit():
            raise ValueError("%s 必须是非负整数" % name)
        value = int(text)
    if not isinstance(value, int):
        raise ValueError("%s 必须是非负整数" % name)
    if value < minimum or (maximum is not None and value > maximum):
        if maximum is None:
            raise ValueError("%s 必须 ≥%d" % (name, minimum))
        raise ValueError("%s 必须在 %d-%d 之间" % (name, minimum, maximum))
    return value


def _uid_param(value):
    """作品列表的 uid 可选：空值表示使用当前登录账号。"""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("uid 必须是数字或字符串")
    text = str(value).strip()
    return text or None


def _normalize(platform, action, source, count, max_time,
               media_id=None, uid=None, page=None, page_size=None):
    if platform not in PLATFORMS:
        raise ValueError("platform 只支持 douyin 或 bili")
    if action not in ACTIONS:
        raise ValueError("action 只支持 works、fav 或 own")
    platform_actions = ACTION_SOURCES.get(platform, {})
    if action not in platform_actions:
        raise ValueError("%s 不支持 %s 动作" % (platform, action))
    allowed = platform_actions[action]
    if action == "own":
        if source not in (None, "", "own"):
            raise ValueError("bili 的 own 只支持来源：own")
        if media_id not in (None, ""):
            raise ValueError("own 动作不接受 media_id")
        if max_time is not None:
            raise ValueError("max_time 只适用于抖音翻页游标")
        uid = _uid_param(uid)
        page = 1 if page in (None, "") else _int_param(page, "page", 1)
        if page_size in (None, ""):
            page_size = OWN_DEFAULT_PAGE_SIZE
        page_size = _int_param(page_size, "page_size", OWN_MIN_PAGE_SIZE,
                               OWN_MAX_PAGE_SIZE)
        return (platform, action, "own", None, None, None, uid, page,
                page_size)
    if action == "fav":
        if source not in (None, "", "fav"):
            raise ValueError("bili 的 fav 只支持来源：fav")
        if media_id is None or isinstance(media_id, bool):
            raise ValueError("media_id 不能为空")
        media_id = str(media_id).strip()
        if not media_id:
            raise ValueError("media_id 不能为空")
        if max_time is not None:
            raise ValueError("max_time 只适用于抖音翻页游标")
        page = 1 if page in (None, "") else _int_param(page, "page", 1)
        if page_size in (None, ""):
            page_size = FAV_DEFAULT_PAGE_SIZE
        page_size = _int_param(page_size, "page_size", FAV_MIN_PAGE_SIZE,
                               FAV_MAX_PAGE_SIZE)
        return (platform, action, "fav", None, None, media_id, None, page,
                page_size)

    source = DEFAULT_SOURCE[platform] if source in (None, "") else str(source)
    if source not in allowed:
        raise ValueError("%s 的 %s 只支持来源：%s" % (
            platform, action, "、".join(allowed)))
    if source == "later":
        count = None
    else:
        if count in (None, ""):
            count = DEFAULT_COUNT[(platform, source)]
        minimum, maximum = COUNT_RANGE[(platform, source)]
        count = _int_param(count, "count", minimum, maximum)
    if max_time is not None:
        if platform != "douyin":
            raise ValueError("max_time 只适用于抖音翻页游标")
        max_time = _int_param(max_time, "max_time", 0)
    return (platform, action, source, count, max_time, None, None, None,
            None)


def _timeout_value(timeout):
    if timeout is None:
        return JOB_TIMEOUT_SECONDS
    if isinstance(timeout, bool):
        raise ValueError("timeout 必须是正数")
    try:
        value = float(timeout)
    except (TypeError, ValueError):
        raise ValueError("timeout 必须是正数")
    if value <= 0:
        raise ValueError("timeout 必须是正数")
    return value


def _cache_get_locked(key, now):
    entry = _CACHE.get(key)
    if entry is None:
        return None
    expires_at, payload = entry
    if expires_at <= now:
        _CACHE.pop(key, None)
        return None
    return payload


def _cache_put_locked(key, payload, now, platform):
    ttl = float(CACHE_TTL_SECONDS.get(platform, 60.0))
    if ttl <= 0:
        return
    expired = [item for item, (expiry, _value) in _CACHE.items()
               if expiry <= now]
    for item in expired:
        _CACHE.pop(item, None)
    _CACHE[key] = (now + ttl, dict(payload))


def _prune_locked(now):
    stale = []
    for job_id, job in _JOBS.items():
        if job.state in TERMINAL_STATES and job.finished_at is not None \
                and job.finished_at + JOB_TTL_SECONDS <= now:
            stale.append(job_id)
    for job_id in stale:
        _JOBS.pop(job_id, None)
    if len(_JOBS) > MAX_JOBS:
        finished = sorted(
            (job.finished_at or 0.0, job_id)
            for job_id, job in _JOBS.items()
            if job.state in TERMINAL_STATES)
        for _finished, job_id in finished[:len(_JOBS) - MAX_JOBS]:
            _JOBS.pop(job_id, None)


def _release_key_locked(job):
    if _RUNNING_BY_KEY.get(job.key) == job.job_id:
        _RUNNING_BY_KEY.pop(job.key, None)


def _finish_error(job, error, kind, http_status, now=None):
    moment = time.time() if now is None else now
    with _LOCK:
        if job.state != "running":
            return
        job.state = "error"
        job.stage = "error"
        job.error = _safe_text(error) or "外部 CLI 调用失败"
        job.error_kind = kind
        job.http_status = http_status
        job.finished_at = moment
        _release_key_locked(job)
        job.done.set()


def _error_kind(error):
    """把两个适配器的异常归一为稳定类别与建议 HTTP 状态码。"""
    for module in (douyin_official, bili_tools):
        if isinstance(error, module.IncompatibleCliError):
            return "incompatible", 503
        if isinstance(error, module.NotInstalledError):
            return "not_installed", 503
        if isinstance(error, module.AuthRequiredError):
            return "auth_required", 503
    for module in (douyin_official, bili_tools):
        if isinstance(error, getattr(module, "OfficialCliError", ())) \
                or isinstance(error, getattr(module, "BiliCliError", ())):
            return "cli_error", 502
    if isinstance(error, ValueError):
        return "invalid_request", 400
    return "cli_error", 502


def _normalize_result(platform, result, page=None):
    payload = dict(result) if isinstance(result, dict) else {}
    items = payload.get("items")
    payload["items"] = list(items) if isinstance(items, list) else []
    has_more = payload.get("has_more")
    if has_more is None:
        has_more = payload.get("hasMore")
    payload["has_more"] = bool(has_more)
    if page is not None:
        payload["page"] = page
        payload["next_page"] = page + 1 if payload["has_more"] else None
    elif "next_page" not in payload:
        payload["next_page"] = None
    if "next_max_time" not in payload and platform == "douyin":
        payload["next_max_time"] = None
    payload["from_cache"] = False
    return payload


def _call(platform, action, source, count, max_time, media_id, uid, page,
          page_size, runner, path):
    kwargs = {}
    if runner is not None:
        kwargs["runner"] = runner
    if path is not None:
        kwargs["path"] = path
    if platform == "douyin":
        return douyin_official.list_works(source, count, max_time=max_time,
                                          **kwargs)
    if action == "own":
        return bili_tools.own_videos(uid=uid, page=page, page_size=page_size,
                                     **kwargs)
    if action == "fav":
        return bili_tools.fav_contents(media_id, page=page,
                                       page_size=page_size, **kwargs)
    if source == "history":
        return bili_tools.history(count, **kwargs)
    return bili_tools.later(**kwargs)


def _execute(job, generation, runner, path):
    with _LOCK:
        if job.state != "running":
            return
        job.stage = "calling"
    try:
        result = _call(job.platform, job.action, job.source, job.count,
                       job.max_time, job.media_id, job.uid, job.page,
                       job.page_size, runner, path)
    except BaseException as error:  # 作业线程不能把异常抛给解释器
        kind, status = _error_kind(error)
        _finish_error(job, error, kind, status)
        return
    finally:
        timer = job.timer
        if timer is not None:
            timer.cancel()

    now = time.time()
    with _LOCK:
        if job.state != "running":
            return
        payload = _normalize_result(job.platform, result, job.page)
        job.state = "done"
        job.stage = "done"
        job.result = payload
        job.finished_at = now
        if generation == _GENERATION[job.platform]:
            _cache_put_locked(job.key, payload, now, job.platform)
        _release_key_locked(job)
        job.done.set()


def _expire(job_id, timeout):
    with _LOCK:
        job = _JOBS.get(job_id)
        if job is None or job.state != "running":
            return
        job.state = "error"
        job.stage = "error"
        job.error_kind = "timeout"
        job.http_status = 504
        job.error = ("外部 CLI 作业超时（%.1f 秒），请重试或检查网络/CLI 状态"
                     % timeout)
        job.finished_at = time.time()
        _release_key_locked(job)
        job.done.set()


def _snapshot(job, now=None):
    moment = time.time() if now is None else now
    end = job.finished_at if job.finished_at is not None else moment
    result = None
    if job.result is not None:
        result = dict(job.result)
    return {
        "job_id": job.job_id,
        "platform": job.platform,
        "action": job.action,
        "source": job.source,
        "media_id": job.media_id,
        "uid": job.uid,
        "page": job.page,
        "page_size": job.page_size,
        "state": job.state,
        "stage": job.stage,
        "started_at": round(job.started_at, 3),
        "elapsed_seconds": round(max(0.0, end - job.started_at), 2),
        "result": result,
        "error": job.error,
        "error_kind": job.error_kind,
        "http_status": job.http_status if job.state != "running" else 200,
    }


def snapshot(job_id):
    """返回作业快照；未知或已过期返回 ``None``。"""
    with _LOCK:
        job = _JOBS.get(str(job_id or ""))
        if job is None:
            return None
        return _snapshot(job)


def _wait_job(job_id, timeout=5.0):
    with _LOCK:
        job = _JOBS.get(str(job_id or ""))
        if job is None:
            return None
    job.done.wait(max(0.0, float(timeout)))
    return snapshot(job_id)


def wait(job_id, timeout=5.0):
    """等待作业进入终态并返回快照；未知作业返回 ``None``。"""
    return _wait_job(job_id, timeout=timeout)


def submit(platform, action="works", source=None, count=None, max_time=None,
           media_id=None, uid=None, page=None, page_size=None, runner=None,
           path=None, timeout=None, wait=False):
    """提交只读发现作业并立即返回快照；``wait=True`` 仅供测试/脚本同步。"""
    (platform, action, source, count, max_time, media_id, uid, page,
     page_size) = _normalize(platform, action, source, count, max_time,
                             media_id, uid, page, page_size)
    timeout_value = _timeout_value(timeout)
    key = (platform, action, source, count, max_time, media_id, uid, page,
           page_size)
    now = time.time()

    with _LOCK:
        _prune_locked(now)
        cached = _cache_get_locked(key, now)
        if cached is not None:
            job = _Job(platform, action, source, count, max_time, key,
                       media_id, uid, page, page_size)
            job.state = "done"
            job.stage = "done"
            job.result = dict(cached, from_cache=True)
            job.finished_at = now
            job.done.set()
            _JOBS[job.job_id] = job
            return _snapshot(job, now)

        running_id = _RUNNING_BY_KEY.get(key)
        if running_id:
            running = _JOBS.get(running_id)
            if running is not None and running.state == "running":
                return _snapshot(running, now)

        job = _Job(platform, action, source, count, max_time, key,
                   media_id, uid, page, page_size)
        _JOBS[job.job_id] = job
        _RUNNING_BY_KEY[key] = job.job_id
        generation = _GENERATION[platform]

    timer = threading.Timer(timeout_value, _expire,
                            args=(job.job_id, timeout_value))
    timer.daemon = True
    job.timer = timer
    thread = threading.Thread(
        target=_execute, args=(job, generation, runner, path),
        daemon=True, name="cli-job-%s" % job.job_id)
    thread.start()
    timer.start()

    if wait:
        return _wait_job(job.job_id, timeout=max(5.0, timeout_value + 1.0))
    return snapshot(job.job_id)


def invalidate(platform=None):
    """登录/退出/切换账号后清空缓存，并让在途作业失效。"""
    if platform is None:
        platforms = PLATFORMS
    else:
        if platform not in PLATFORMS:
            raise ValueError("platform 只支持 douyin 或 bili")
        platforms = (platform,)
    now = time.time()
    with _LOCK:
        for item in platforms:
            _GENERATION[item] += 1
        stale_keys = [key for key in _CACHE if key[0] in platforms]
        for key in stale_keys:
            _CACHE.pop(key, None)
        for job in _JOBS.values():
            if job.platform in platforms and job.state == "running":
                job.state = "error"
                job.stage = "error"
                job.error_kind = "stale"
                job.http_status = 409
                job.error = "登录状态已变化，作业结果已作废，请重新读取"
                job.finished_at = now
                _release_key_locked(job)
                job.done.set()
                timer = job.timer
                if timer is not None:
                    timer.cancel()


def reset():
    """测试与进程重启用：清空作业表、缓存与代数（不会强杀在途线程）。"""
    with _LOCK:
        for job in _JOBS.values():
            timer = job.timer
            if timer is not None:
                timer.cancel()
        _JOBS.clear()
        _RUNNING_BY_KEY.clear()
        _CACHE.clear()
        for platform in PLATFORMS:
            _GENERATION[platform] += 1
