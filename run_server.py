# -*- coding: utf-8 -*-
"""商业桌面版启动入口：python run_server.py → http://127.0.0.1:8000

- 默认只绑定本机回环地址，绝不监听通配地址；
- 8000 被占用时在 8000–8020 内顺延，并把实际端口写入 DATA_DIR/runtime.json；
- 支持 PyInstaller 冻结包的 ``--internal-worker douyin_grab|diarize_cli``
  内部子进程分发；
- 单实例锁防止双开并发写 SQLite，可用 ``--allow-multi`` 或环境变量
  ``AIVIDEO_ALLOW_MULTI`` 跳过。
"""
import argparse
import json
import logging
import os
import socket
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
for _p in (ROOT, os.path.join(ROOT, "app")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import uvicorn

import runtime_paths

HOST = "127.0.0.1"                  # 安全边界：只允许本机访问
DEFAULT_PORT = 8000
LAST_PORT = 8020
APP_TARGET = "app.main:app"
VERSION = "2.0.3"
ENV_ALLOW_MULTI = "AIVIDEO_ALLOW_MULTI"
LOGGER = logging.getLogger("aivideo.run_server")


def _report_failure(message):
    """源码模式启动失败：同时写 app.log 和 stderr，便于控制台及事后排查。"""
    try:
        LOGGER.error(message)
    except Exception:
        pass
    print(message, file=sys.stderr)


def _running_under_test():
    """测试进程跳过真实单实例锁/端口探测/日志文件副作用。"""
    return "unittest" in sys.modules or "pytest" in sys.modules


def _env_allow_multi():
    value = os.environ.get(ENV_ALLOW_MULTI, "").strip().lower()
    return value in ("1", "true", "yes", "on")


def _split_internal_worker(argv):
    """返回 (worker 名, 其余参数)；不是内部 worker 调用时返回 (None, argv)。"""
    flag = runtime_paths.INTERNAL_WORKER_FLAG
    if flag not in argv:
        return None, argv
    index = argv.index(flag)
    if index + 1 >= len(argv):
        return "", []
    name = argv[index + 1]
    return name, argv[:index] + argv[index + 2:]


def _run_internal_worker(name, args):
    """冻结包内没有 .py 脚本可执行，由 exe 自身映射到打包模块。"""
    if name == "diarize_cli":
        import diarize_cli
        return int(diarize_cli.main(["diarize_cli.py", *args]) or 0)
    if name == "douyin_grab":
        import douyin_grab
        old_argv = sys.argv
        try:
            sys.argv = ["douyin_grab.py", *args]
            douyin_grab.asyncio.run(douyin_grab.main())
            return 0
        except SystemExit as exc:
            return int(exc.code or 0)
        finally:
            sys.argv = old_argv
    print(f"未知内部子进程：{name}", file=sys.stderr)
    return 2


def _port_available(port, host=HOST):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, int(port)))
            return True
        except OSError:
            return False


def _select_port(preferred=DEFAULT_PORT, last=LAST_PORT):
    """从 preferred 起在端口区间内找空闲端口；全部被占用时抛 RuntimeError。"""
    first = int(preferred or DEFAULT_PORT)
    end = max(int(last), first)
    for port in range(first, end + 1):
        if _port_available(port):
            return port
    raise RuntimeError(f"端口 {first}-{end} 均被占用，无法启动服务")


def _runtime_payload(port):
    return {
        "port": int(port),
        "pid": os.getpid(),
        "url": f"http://{HOST}:{port}",
        "version": VERSION,
        "mode": "desktop" if getattr(sys, "frozen", False) else "source",
        "executable": os.path.abspath(sys.executable),
    }


def _runtime_path():
    return runtime_paths.data_path("runtime.json")


def _write_runtime(port):
    path = _runtime_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    payload = _runtime_payload(port)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return payload


def _remove_runtime():
    """只删除本进程写下的 runtime.json，避免误删其他实例的发现信息。"""
    path = _runtime_path()
    try:
        with open(path, encoding="utf-8") as file:
            payload = json.load(file)
        if not isinstance(payload, dict):
            return False
        if int(payload.get("pid") or 0) != os.getpid():
            return False
        os.remove(path)
        return True
    except (OSError, ValueError, TypeError):
        return False


def _stop_worker():
    try:
        import worker
        worker.shutdown()
    except Exception:
        pass


def _acquire_lock(allow_multi):
    if allow_multi or _env_allow_multi() or _running_under_test():
        return None
    lock = runtime_paths.SingleInstanceLock()
    if lock.acquire():
        return lock
    message = (f"已有「视频信息提取台」实例在运行（{_runtime_path()}），"
               "如需强制多开请使用 --allow-multi。")
    _report_failure(message)
    return False


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    worker_name, worker_args = _split_internal_worker(argv)
    if worker_name is not None:
        if not worker_name:
            print("缺少 --internal-worker 的子进程名", file=sys.stderr)
            return 2
        return _run_internal_worker(worker_name, worker_args)

    parser = argparse.ArgumentParser(description="视频信息提取台")
    parser.add_argument("--allow-multi", action="store_true",
                        help="跳过单实例锁（多开调试用）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help=f"首选端口（默认 {DEFAULT_PORT}，被占用时自动顺延）")
    parser.add_argument("--version", action="store_true", help="显示版本号后退出")
    args, _unknown = parser.parse_known_args(argv)

    runtime_paths.setup_logging()
    if args.version:
        print(VERSION)
        return 0

    test_mode = _running_under_test()
    lock = _acquire_lock(args.allow_multi)
    if lock is False:
        return 1

    # 测试进程直接使用期望端口，避免占用真实端口/写运行时文件（uvicorn.run 被 mock）。
    if test_mode:
        port = int(args.port or DEFAULT_PORT)
    else:
        try:
            port = _select_port(args.port or DEFAULT_PORT)
        except RuntimeError as exc:
            if lock is not None:
                lock.release()
            _report_failure(str(exc))
            return 1
        _write_runtime(port)

    try:
        # log_config=None 保住 runtime_paths.setup_logging 的轮转日志配置；
        # access_log=False 避免每个请求写一行，掩盖真正的启动信息。
        uvicorn.run(APP_TARGET, host=HOST, port=port, log_level="info",
                    log_config=None, access_log=False)
    except Exception as exc:
        _report_failure(f"本机服务异常退出：{type(exc).__name__}: {exc}")
        raise
    finally:
        if not test_mode:
            _remove_runtime()
            _stop_worker()
        if lock is not None:
            lock.release()
    return 0


if __name__ == "__main__":
    _code = main()
    if _code:
        sys.exit(_code)
