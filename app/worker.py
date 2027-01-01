# -*- coding: utf-8 -*-
"""单进程后台队列：串行处理、同 vid 去重、状态守卫与异常隔离，避免并发抢 CPU"""
import queue
import threading
import traceback

import control
import db
import events
import pipeline

_q = queue.Queue()
_thread = None                  # 当前 worker 线程，start() 用它判断是否还活着
_start_lock = threading.Lock()
_queued = set()                 # 队列中待处理的 vid（submit 去重）
_queued_lock = threading.Lock()
_running = set()                # 已出队、正在执行的 vid；执行中可能被“继续”重新入队
_running_lock = threading.Lock()
_shutdown = threading.Event()   # 服务退出：停止新任务派发并唤醒阻塞的 worker
_STOP = object()                # 唤醒 sentinel（不是视频 id，_handle 不得收到）


def _take():
    """取出一个 vid 并立即解除去重占位，之后允许再次 submit（重跑/继续）。"""
    vid = _q.get()
    with _queued_lock:
        _queued.discard(vid)
    return vid


def _discard_queued():
    """退出时丢弃尚未开始的排队任务，避免它们在 shutdown 后继续启动。

    ``queue.Queue.get_nowait`` 并发安全；如果队列替身没有该接口（测试/外部
    实现），直接放弃清空，由 ``_loop`` 的 shutdown 检查兜底。
    """
    get_nowait = getattr(_q, "get_nowait", None)
    if not callable(get_nowait):
        return []
    dropped = []
    while True:
        try:
            item = get_nowait()
        except Exception:
            break
        try:
            _q.task_done()
        except Exception:
            pass
        if item is _STOP:
            continue
        dropped.append(item)
    with _queued_lock:
        _queued.clear()
    return dropped


def _loop():
    while True:
        vid = _take()
        try:
            if vid is _STOP:
                return              # 服务退出：不再消费后续队列
            if _shutdown.is_set():
                return              # 已取出的排队任务同样不得在退出期间启动
            _handle(vid)
        except BaseException:
            # 兜底：任何清理步骤再次失败（含 _Paused 等 BaseException 异常逃逸）
            # 都只记录，绝不让 worker 线程退出
            traceback.print_exc()
        finally:
            _q.task_done()


def _rollback_staging(vid, epoch):
    """只回滚本任务开始处理时那一轮的备份。

    旧任务运行期间用户可能已“重处理/重建”，新一轮会先写备份并推进
    ``result_epoch``；此时旧轮失败不得把新轮备份恢复/消费掉。任务已删除时
    只清理孤儿备份，不恢复任何结果。
    """
    try:
        current = db.result_epoch(vid)
    except Exception:
        traceback.print_exc()
        return False
    if current is not None and int(current) != int(epoch):
        return False
    try:
        if current is not None and not db.has_staging(vid):
            return False
        return bool(db.rollback_staging(vid))
    except Exception:
        traceback.print_exc()
        return False


def _handle(vid):
    v = db.get(vid)
    if not v:                           # 任务在排队期间被删除
        return
    # 不可运行状态：排队期间被暂停/完成/失败，取出后直接跳过
    if v["status"] not in db.RUNNABLE_STATUSES:
        return
    with _running_lock:
        _running.add(vid)
    epoch = int(v.get("result_epoch") or 0)
    try:
        try:
            pipeline.process(vid)
            # 暂停与入口/完成竞争：pipeline 已返回但状态是 paused，同样按让出处理，
            # 保留 staging 供 resume 后继续（不能在这里回滚，否则备份被提前消费）
            try:
                v2 = db.get(vid)
            except Exception:
                # pipeline 已正常返回，后续查询抖不能把成功任务改写成 failed。
                traceback.print_exc()
                return
            if v2 and v2["status"] == "paused":
                raise pipeline._Paused()
            # 步骤5：重跑成功（done）提交备份；其它终态统一回滚，绝不丢旧结果。
            # done 已经落库，提交/查询备份失败只记录：不回滚新结果，也不把
            # done 改写成 failed，备份残留保持原样。
            if v2 and v2["status"] == "done":
                try:
                    if db.has_staging(vid):
                        db.commit_staging(vid, epoch)
                except Exception:
                    traceback.print_exc()
            else:
                _rollback_staging(vid, epoch)
        except pipeline._Canceled:
            pass                        # 任务被删除，正常退出
        except pipeline._Paused:
            # 让出 worker：暂停期间不阻塞后续任务；resume 会无条件重新入队
            pass
    except Exception as e:
        _fail(vid, e, epoch)
    finally:
        # 执行结束（含异常逃逸）先解除运行标记，队列视图才不会永久少这一项
        with _running_lock:
            _running.discard(vid)
        _clear_finished_pause(vid)


def _clear_finished_pause(vid):
    """任务已离开 paused 状态（完成/失败/删除）时清掉残留的暂停标志。"""
    try:
        v = db.get(vid)
        if not v or v["status"] != "paused":
            control.clear_pause(vid)
    except Exception:
        pass


def _fail(vid, exc, epoch):
    """异常终止：回滚、落库、广播三步各自独立，任一步失败不影响其余步骤。

    任务已让出为 paused 时直接返回：保留 paused 与 staging，等 resume 重跑，
    不在此处标 failed（普通状态写也不能覆盖 paused）。

    pipeline 已落 done（或本轮结果已完整）后异常同样直接返回：完成结果不能被
    改写成 failed，残留的完整轮次备份也不能在这里被消费。
    """
    try:
        v = db.get(vid)
    except Exception:
        v = None
    if v and (v["status"] == "paused" or v["status"] == "done"
              or int(v.get("result_complete") or 0)):
        return
    raw_msg = str(exc or "").strip()
    if raw_msg and any("\u4e00" <= ch <= "\u9fff" for ch in raw_msg):
        msg = raw_msg
    else:
        msg = f"处理异常退出｜详情：{type(exc).__name__}: {raw_msg}" if raw_msg else f"处理异常退出（{type(exc).__name__}）"
    _rollback_staging(vid, epoch)       # 异常也要恢复旧结果，但只恢复本轮备份
    try:
        db.update(vid, status="failed", stage="异常终止", error=msg[:800],
                  finished_at=db.now())
    except Exception:
        traceback.print_exc()
    try:
        events.publish(vid, {"type": "status", "status": "failed",
                             "error": msg[:300]})
    except Exception:
        traceback.print_exc()


def start():
    """启动 worker；若已有线程存活则不重复启动，线程已死则拉起新线程。"""
    global _thread
    with _start_lock:
        if _thread is not None and _thread.is_alive():
            return False
        t = threading.Thread(target=_loop, daemon=True, name="worker")
        _thread = t
        t.start()
    return True


def submit(vid):
    """入队；同一 vid 已在队列中时不再重复入队。返回是否真正入队。"""
    if _shutdown.is_set():
        return False                    # 服务退出中：拒绝新任务，避免留下半截子进程
    with _queued_lock:
        if vid in _queued:
            return False
        _queued.add(vid)
    start()                             # worker 线程死亡时拉起，保证入队后真正可达
    _q.put(vid)
    return True


def pause(vid):
    """暂停：设置协作标志。任务在下一次检查点让出 worker。"""
    ok = control.pause(vid)
    return ok


def resume(vid):
    """继续：清标志；只要回到可运行状态就无条件重新入队（submit 内部去重）。

    执行中“继续”会先把 vid 重新入队，worker 在下个检查点让出后接着跑；
    运行集合只服务于队列视图与计数，不改变这里重新入队的行为。
    """
    with _running_lock:
        busy_elsewhere = any(other != vid for other in _running)
    ok = control.resume(vid, queued=busy_elsewhere)
    if ok:
        v = db.get(vid)
        if v and v["status"] in db.RUNNABLE_STATUSES:
            submit(vid)
    return ok


def pending_ids():
    """等待中的任务快照（FIFO）：只保留还会执行、且不重复的 vid。

    这里只统计等待队列，不含正在执行的视频；需要“排队 + 执行中”的总数时
    使用 ``active_count()``。

    列表接口用同一份快照同时算队列计数和 queue_position，两者必须同源。
    已删除、暂停/终态的任务不会再执行；正在执行的 vid 可能因“继续”被重新
    入队，但此刻它不在等待，同样不能计入。
    """
    with _q.mutex:
        raw = list(_q.queue)
    with _running_lock:
        running = set(_running)
    out, seen = [], set()
    for vid in raw:
        if vid in seen or vid in running:
            continue
        seen.add(vid)
        row = db.get(vid)
        if row and row["status"] in db.RUNNABLE_STATUSES:
            out.append(vid)
    # 快照之后才被取走的任务可能刚好开始执行：以最新运行集合再收一次口
    with _running_lock:
        return [vid for vid in out if vid not in _running]


def pending():
    return len(pending_ids())


def running_count():
    """正在执行的任务数；与 pending() 分开，供退出前活动任务确认。"""
    with _running_lock:
        return len(_running)


def active_count():
    """退出确认用的活动任务总数：等待队列 + 正在执行。

    ``pending()`` 只统计队列；运行中的任务即使因“继续”重新入队，也不会
    被重复计入。两个快照分别加锁，避免与 worker 线程的出入队竞争。
    """
    return pending() + running_count()


def shutdown(timeout=5.0):
    """服务优雅退出：停止派发、尝试暂停当前任务并唤醒 worker。

    - 置位 shutdown 后 ``submit`` 一律返回 False；
    - 对正在执行的任务调用 ``control.pause``，让流水线在下一个检查点
      终止外部子进程（ffmpeg/yt-dlp/浏览器）并让出；
    - 丢弃尚未开始的排队任务，再向队列投递唤醒 sentinel，``_loop`` 收到后
      立即返回，退出期间绝不启动新任务；
    - 最多等待 ``timeout`` 秒，任务仍未停住时返回 ``stopped=False``，由调用方决定。
    """
    _shutdown.set()
    _discard_queued()
    with _running_lock:
        running = list(_running)
    paused, failed = [], []
    for vid in running:
        try:
            (paused if control.pause(vid) else failed).append(vid)
        except Exception:
            failed.append(vid)
    try:
        _q.put(_STOP)
    except Exception:
        traceback.print_exc()

    thread = _thread
    current = threading.current_thread()
    if thread is not None and thread is not current:
        is_alive = getattr(thread, "is_alive", None)
        join = getattr(thread, "join", None)
        if callable(is_alive) and is_alive() and callable(join):
            try:
                join(timeout)
            except Exception:
                traceback.print_exc()
    alive = False
    if thread is not None and thread is not current:
        is_alive = getattr(thread, "is_alive", None)
        alive = bool(callable(is_alive) and is_alive())
    return {"stopped": not alive, "paused": paused, "failed": failed}
