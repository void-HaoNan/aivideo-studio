# -*- coding: utf-8 -*-
"""线程内事件总线。

worker 线程在转写过程中广播事件，SSE 端点（async 生成器）跨线程消费。
每个订阅者持有独立 asyncio 队列，慢消费者只丢弃自己的旧事件，绝不阻塞流水线。

SSE 用 subscribe_async 拿 asyncio.Queue，publish 在任意线程通过
loop.call_soon_threadsafe 投递，事件循环不需要 to_thread 轮询阻塞队列。

另有进程级退出标记（mark_app_closing/reset_app_closing/is_app_closing），
供全局 /api/app/events 在停机前推送 app_shutdown。
"""
import asyncio
import collections
import threading
import time
import uuid

# 进程级事件流标识：服务重启后 seq 从 0 重新计数，客户端据 stream_id 变化
# 重置旧游标（同一进程内 seq 仍保持单调）。
STREAM_ID = uuid.uuid4().hex

_lock = threading.RLock()
_async_subs = {}           # vid -> {asyncio.Queue: _AsyncSubscription}
_recent = {}               # vid -> deque of event（含 seq/ts）
_seq = {}                  # vid -> 累计序号
MAX_RECENT = 500
MAX_QUEUE = 128

# 进程级退出标记：桌面壳在停服务前置位，全局 SSE /api/app/events 据此推送
# app_shutdown 并结束流；启动流程开始时复位，兼容同进程反复启停的测试。
_closing_lock = threading.Lock()
_closing_reason = ""


def mark_app_closing(reason="shutdown"):
    """标记进程正在退出；reason 供前端区分正常关停与升级重启。"""
    global _closing_reason
    with _closing_lock:
        _closing_reason = str(reason or "shutdown")


def reset_app_closing():
    global _closing_reason
    with _closing_lock:
        _closing_reason = ""


def is_app_closing():
    with _closing_lock:
        return bool(_closing_reason)


def app_closing_reason():
    with _closing_lock:
        return _closing_reason


class _AsyncSubscription:
    __slots__ = ("loop", "queue", "active")

    def __init__(self, loop):
        self.loop = loop
        self.queue = asyncio.Queue(maxsize=MAX_QUEUE)
        self.active = True


def _deliver_async(entry, item):
    """在事件循环线程里投递；队列满时丢最旧、保最新。"""
    if not entry.active:
        return
    q = entry.queue
    try:
        q.put_nowait(item)
    except asyncio.QueueFull:
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            pass
        try:
            q.put_nowait(item)
        except asyncio.QueueFull:
            pass


def subscribe_async(vid, loop=None):
    """异步订阅：返回 asyncio.Queue，须在事件循环内调用。

    publish 可从任意线程投递，队列满时丢旧保新。
    """
    if loop is None:
        loop = asyncio.get_running_loop()
    entry = _AsyncSubscription(loop)
    with _lock:
        _async_subs.setdefault(vid, {})[entry.queue] = entry
    return entry.queue


def unsubscribe(vid, q):
    with _lock:
        entries = _async_subs.get(vid)
        if entries is not None:
            entry = entries.pop(q, None)
            if entry is not None:
                entry.active = False
            if not entries:
                _async_subs.pop(vid, None)


def publish(vid, event):
    """广播事件。可从任意线程调用，不等待消费者。

    失败是任务终态：立刻释放本轮累积的阶段/段落事件，只保留失败事件供
    SSE 重连读取。成功轮次由自动总结结束时统一 clear。
    """
    with _lock:
        seq = _seq.get(vid, 0) + 1
        _seq[vid] = seq
        item = dict(event)
        item["seq"] = seq
        item["ts"] = round(time.time(), 3)
        if item.get("type") == "status" and item.get("status") == "failed":
            _recent[vid] = collections.deque([item], maxlen=MAX_RECENT)
        else:
            _recent.setdefault(vid, collections.deque(maxlen=MAX_RECENT)).append(item)
        async_targets = tuple(_async_subs.get(vid, {}).values())
    for entry in async_targets:
        if not entry.active:
            continue
        try:
            entry.loop.call_soon_threadsafe(_deliver_async, entry, item)
        except RuntimeError:
            # 事件循环已关闭（连接已断开）：投递失败不影响发布方，
            # 订阅项由 SSE 的 finally 调用 unsubscribe 清理。
            pass


def recent(vid, after_seq=0):
    """取指定序号之后的缓冲事件，供 SSE 重连补发。"""
    with _lock:
        return [e for e in _recent.get(vid, ()) if e.get("seq", 0) > after_seq]


def current_seq(vid):
    """当前已发布事件序号；快照据此让客户端丢弃更旧的重放事件。"""
    with _lock:
        return _seq.get(vid, 0)


def clear(vid, keep_last=0):
    """任务结束/删除后释放缓冲（保留订阅者，连接关闭时自行退订）。

    ``keep_last`` 可保留最后 N 条事件：终态清理时保留失败/跳过通知，既释放
    整轮阶段事件，又不丢掉用户需要看到的最终状态。返回释放的事件数。

    刻意不清 _seq：seq 必须对同一视频单调递增，否则客户端带
    after=<旧游标> 重连时会把清理后的事件全部误判为已收到。
    """
    with _lock:
        buffer = _recent.get(vid)
        if not buffer:
            _recent.pop(vid, None)
            return 0
        if keep_last <= 0 or len(buffer) <= keep_last:
            released = len(buffer) if keep_last <= 0 else 0
            if keep_last <= 0:
                _recent.pop(vid, None)
            return released
        kept = list(buffer)[-keep_last:]
        released = len(buffer) - len(kept)
        _recent[vid] = collections.deque(kept, maxlen=MAX_RECENT)
        return released


def forget(vid):
    """任务删除后彻底清空缓冲与序号：_recent 与 _seq 一并移除。

    与 clear 的区别：clear 用于正常轮次，保留 seq 保证重连游标单调；
    forget 用于任务被删除，避免删除后残留的 seq 影响后续事件判定。
    """
    with _lock:
        _recent.pop(vid, None)
        _seq.pop(vid, None)


