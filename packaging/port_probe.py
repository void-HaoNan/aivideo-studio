# -*- coding: utf-8 -*-
"""一键启动端口探测：优先复用 runtime.json，否则选首个空闲端口。

没有 runtime.json 时不盲扫 8000–8020（21 次 HTTP 探测），直接选空闲端口；
runtime.json 存在时只探测它记录的地址，确认 ``/healthz`` 属于本服务。

只读本机回环地址；不启动/终止任何进程。输出供批处理解析：

- ``existing http://127.0.0.1:8017``：已有本服务，直接打开；
- ``port 8003``：选择该空闲端口启动；
- 无输出且退出码 1：区间内没有可用端口/已有服务。
"""
import argparse
import json
import os
import socket
import sys
import urllib.error
import urllib.request

HOST = "127.0.0.1"
DEFAULT_PORT = 8000
LAST_PORT = 8020
SERVICE_ID = "video-asr"
MAX_RESPONSE_BYTES = 64 * 1024
RUNTIME_NAME = "runtime.json"
ENV_DATA_DIR = "AIVIDEO_DATA_DIR"
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def default_ports():
    return list(range(DEFAULT_PORT, LAST_PORT + 1))


def default_runtime_path(project_root=None, env=None):
    """与 runtime_paths.data_path 一致：AIVIDEO_DATA_DIR 可覆盖。"""
    environ = os.environ if env is None else env
    override = (environ.get(ENV_DATA_DIR) or "").strip()
    if override:
        return os.path.join(os.path.abspath(os.path.expanduser(override)),
                            RUNTIME_NAME)
    return os.path.join(os.path.abspath(project_root or PROJECT_ROOT),
                        RUNTIME_NAME)


def url_port(url):
    """从 http://host:port 中取端口；无法解析时返回 0。"""
    try:
        port = int(str(url).rstrip("/").rsplit(":", 1)[1])
    except (IndexError, ValueError):
        return 0
    return port if 0 < port < 65536 else 0


def read_runtime_url(path=None, env=None):
    """读取 runtime.json 记录的本机服务 URL；缺失/损坏/非回环时返回空串。"""
    target = path or default_runtime_path(env=env)
    try:
        with open(target, encoding="utf-8") as file:
            payload = json.load(file)
    except (OSError, ValueError):
        return ""
    if not isinstance(payload, dict):
        return ""
    url = str(payload.get("url") or "").strip().rstrip("/")
    loopback = ("http://%s:" % HOST, "http://localhost:")
    if url.startswith(loopback) and url_port(url):
        return url
    try:
        port = int(payload.get("port"))
    except (TypeError, ValueError):
        return ""
    if 0 < port < 65536:
        return "http://%s:%d" % (HOST, port)
    return ""


def probe_service(port, timeout=0.6):
    """端口上是否是本服务（``/healthz`` 返回 service=video-asr）。"""
    url = "http://%s:%d/healthz" % (HOST, int(port))
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES)
        payload = json.loads(raw.decode("utf-8", "replace"))
    except (OSError, ValueError, urllib.error.URLError):
        return False
    return isinstance(payload, dict) and payload.get("service") == SERVICE_ID


def port_available(port, host=HOST):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, int(port)))
            return True
        except OSError:
            return False


def find_existing_url(ports, probe=probe_service):
    """只在调用方显式给出的端口上探测；没有列表就不探测，避免盲扫。"""
    for port in ports:
        if probe(port):
            return "http://%s:%d" % (HOST, int(port))
    return None


def select_free_port(ports=None, available=port_available):
    for port in ports or default_ports():
        if available(port):
            return int(port)
    return None


def choose_launch_target(ports=None, probe=probe_service,
                         available=port_available, runtime_url=None):
    """返回 ("existing", url) 或 ("port", port) 或 (None, None)。

    只在 ``runtime_url`` 存在时探测该地址；为空时直接选择空闲端口，
    不会再串行请求 8000–8020。
    """
    ports = list(ports or default_ports())
    candidate = str(runtime_url or "").strip().rstrip("/")
    if candidate:
        port = url_port(candidate)
        if port and probe(port):
            return "existing", candidate
    port = select_free_port(ports=ports, available=available)
    if port is None:
        return None, None
    return "port", port


def main(argv=None, runtime_path=None, probe=None, available=None):
    parser = argparse.ArgumentParser(description="探测视频信息提取台端口")
    parser.add_argument("--find", action="store_true",
                        help="输出 existing <url> 或 port <端口>")
    parser.add_argument("--first", type=int, default=DEFAULT_PORT)
    parser.add_argument("--last", type=int, default=LAST_PORT)
    args = parser.parse_args(argv)
    ports = list(range(args.first, max(args.first, args.last) + 1))
    if not args.find:
        parser.error("当前只支持 --find")
    kind, value = choose_launch_target(
        ports=ports, probe=probe or probe_service,
        available=available or port_available,
        runtime_url=read_runtime_url(path=runtime_path))
    if kind == "existing":
        print("existing %s" % value)
        return 0
    if kind == "port":
        print("port %d" % value)
        return 0
    print("no-port", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
