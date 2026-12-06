# -*- coding: utf-8 -*-
"""aivideo-cli 离线回归：服务发现、令牌、HTTP/SSE 与命令输出。

全部请求只发往测试进程内起的 127.0.0.1 假服务；不接触真实应用服务。
"""
import argparse
import importlib.util
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import parse_qs, urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGING = os.path.join(ROOT, "packaging")
if PACKAGING not in sys.path:
    sys.path.insert(0, PACKAGING)


def _load_module(name, filename):
    path = os.path.join(PACKAGING, filename)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cli_client = _load_module("cli_client", "cli_client.py")
cli = _load_module("aivideo_cli_under_test", "aivideo_cli.py")


def _json_bytes(payload):
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


class _FakeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _handle(self):
        parsed = urlsplit(self.path)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        body = self.rfile.read(length) if length else b""
        self.server.requests.append({
            "method": self.command,
            "path": parsed.path,
            "query": parse_qs(parsed.query),
            "headers": {key.lower(): value for key, value in self.headers.items()},
            "body": body,
        })
        result = self.server.responder(
            self.command, parsed.path, parse_qs(parsed.query),
            {key.lower(): value for key, value in self.headers.items()}, body)
        if result is None:
            return
        status, headers, payload = result
        headers = dict(headers or {})
        streaming = headers.pop("X-Test-Stream", None)
        self.send_response(int(status))
        for key, value in headers.items():
            self.send_header(key, value)
        if streaming:
            self.send_header("Connection", "close")
        else:
            if isinstance(payload, str):
                payload = payload.encode("utf-8")
            self.send_header("Content-Length", str(len(payload or b"")))
        self.end_headers()
        if streaming:
            for chunk in payload or ():
                if isinstance(chunk, str):
                    chunk = chunk.encode("utf-8")
                self.wfile.write(chunk)
                self.wfile.flush()
        elif payload:
            self.wfile.write(payload)
        self.close_connection = True

    do_GET = do_POST = do_PUT = do_DELETE = _handle

    def log_message(self, *_args):
        pass


class ServerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aivideo_cli_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.requests = []
        self.responder = lambda *_args: (200, {"Content-Type": "application/json"}, b"{}")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeHandler)
        self.server.requests = self.requests
        self.server.responder = self._respond
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _respond(self, *args):
        return self.responder(*args)

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)

    @property
    def base_url(self):
        return "http://127.0.0.1:%d" % self.server.server_address[1]

    def json_response(self, payload, status=200):
        return (status, {"Content-Type": "application/json"}, _json_bytes(payload))

    def sse_response(self, chunks):
        return (200, {"Content-Type": "text/event-stream", "X-Test-Stream": "1"}, chunks)

    def env(self, **extra):
        env = {"AIVIDEO_DATA_DIR": self.tmp}
        env.update(extra)
        return env

    def run_cli(self, argv, env=None, use_base=True):
        if use_base and not any(item == "--base-url" or
                                item.startswith("--base-url=") for item in argv):
            argv = ["--base-url", self.base_url, *argv]
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(argv, env=self.env() if env is None else env,
                        stdout=out, stderr=err)
        return code, out.getvalue(), err.getvalue()

    def last_request(self):
        self.assertTrue(self.requests, "没有收到请求")
        return self.requests[-1]


class DataDirTests(unittest.TestCase):
    def test_env_override_wins(self):
        env = {"AIVIDEO_DATA_DIR": os.path.join(self.tmp_root(), "custom")}
        self.assertEqual(
            cli_client.default_data_dir(env=env, frozen=False, repo_root="C:/repo"),
            os.path.abspath(env["AIVIDEO_DATA_DIR"]))

    def test_source_mode_uses_repo_root(self):
        repo = os.path.join(self.tmp_root(), "repo")
        os.makedirs(repo)
        self.assertEqual(
            cli_client.default_data_dir(env={}, frozen=False, repo_root=repo),
            os.path.abspath(repo))

    def test_frozen_mode_uses_localappdata(self):
        base = os.path.join(self.tmp_root(), "localappdata")
        env = {"LOCALAPPDATA": base}
        self.assertEqual(
            cli_client.default_data_dir(env=env, frozen=True, platform="win32"),
            os.path.join(os.path.abspath(base), cli_client.APP_NAME))

    def test_frozen_mode_falls_back_to_home(self):
        home = os.path.join(self.tmp_root(), "home")
        env = {"HOME": home, "USERPROFILE": home}
        path = cli_client.default_data_dir(env=env, frozen=True, platform="win32")
        self.assertTrue(path.endswith(cli_client.APP_NAME))
        self.assertIn("AppData", path.replace("/", "\\"))

    def tmp_root(self):
        directory = tempfile.mkdtemp(prefix="aivideo_dd_")
        self.addCleanup(shutil.rmtree, directory, True)
        return directory


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aivideo_disc_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = {"AIVIDEO_DATA_DIR": self.tmp}

    def write_runtime(self, payload):
        with open(os.path.join(self.tmp, "runtime.json"), "w", encoding="utf-8") as file:
            json.dump(payload, file)

    def test_reads_runtime_url(self):
        self.write_runtime({"port": 8123, "url": "http://127.0.0.1:8123",
                            "pid": 7, "version": "2.0.0", "mode": "source",
                            "executable": "python.exe"})
        self.assertEqual(cli_client.discover_base_url(env=self.env),
                         "http://127.0.0.1:8123")

    def test_builds_url_from_port_when_missing(self):
        self.write_runtime({"port": 8124})
        self.assertEqual(cli_client.discover_base_url(env=self.env),
                         "http://127.0.0.1:8124")

    def test_missing_runtime_raises(self):
        with self.assertRaises(cli_client.DiscoveryError):
            cli_client.discover_base_url(env=self.env)

    def test_broken_runtime_raises(self):
        with open(os.path.join(self.tmp, "runtime.json"), "w", encoding="utf-8") as file:
            file.write("{not json")
        with self.assertRaises(cli_client.DiscoveryError):
            cli_client.discover_base_url(env=self.env)

    def test_non_loopback_runtime_rejected(self):
        self.write_runtime({"url": "http://example.com:8000"})
        with self.assertRaises(cli_client.DiscoveryError):
            cli_client.discover_base_url(env=self.env)

    def test_explicit_override_without_scheme(self):
        self.assertEqual(
            cli_client.discover_base_url("127.0.0.1:9001", env={}),
            "http://127.0.0.1:9001")

    def test_env_base_url_is_used(self):
        self.assertEqual(
            cli_client.discover_base_url(env={"AIVIDEO_BASE_URL": "http://localhost:9002/"}),
            "http://localhost:9002")


class TokenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aivideo_token_")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_env_token_wins_over_file(self):
        path = os.path.join(self.tmp, "data", "app_token")
        os.makedirs(os.path.dirname(path))
        with open(path, "w", encoding="utf-8") as file:
            file.write("from-file")
        self.assertEqual(
            cli_client.read_token(env={"AIVIDEO_APP_TOKEN": "from-env"},
                                  data_dir=self.tmp),
            "from-env")

    def test_token_file_next_to_database(self):
        path = os.path.join(self.tmp, "data", "app_token")
        os.makedirs(os.path.dirname(path))
        with open(path, "w", encoding="utf-8") as file:
            file.write("  db-token \n")
        self.assertEqual(cli_client.read_token(env={}, data_dir=self.tmp), "db-token")

    def test_token_file_at_data_dir_root(self):
        path = os.path.join(self.tmp, "app_token")
        with open(path, "w", encoding="utf-8") as file:
            file.write("root-token")
        self.assertEqual(cli_client.read_token(env={}, data_dir=self.tmp), "root-token")

    def test_missing_token_is_empty(self):
        self.assertEqual(cli_client.read_token(env={}, data_dir=self.tmp), "")

    def test_token_is_read_fresh_each_time(self):
        path = os.path.join(self.tmp, "data", "app_token")
        os.makedirs(os.path.dirname(path))
        with open(path, "w", encoding="utf-8") as file:
            file.write("first")
        self.assertEqual(cli_client.read_token(env={}, data_dir=self.tmp), "first")
        with open(path, "w", encoding="utf-8") as file:
            file.write("second")
        self.assertEqual(cli_client.read_token(env={}, data_dir=self.tmp), "second")


class ClientTests(ServerCase):
    def test_sends_token_header_and_query(self):
        self.responder = lambda *_args: self.json_response({"items": []})
        client = cli_client.Client(self.base_url, token="tok-123")
        payload = client.json("GET", "/api/search",
                              params={"q": "中文 空格", "src": "all"})
        self.assertEqual(payload, {"items": []})
        request = self.last_request()
        self.assertEqual(request["headers"].get("x-app-token"), "tok-123")
        self.assertEqual(request["query"], {"q": ["中文 空格"], "src": ["all"]})

    def test_sends_json_body_on_post(self):
        self.responder = lambda *_args: self.json_response({"ok": True})
        client = cli_client.Client(self.base_url, token="tok")
        client.json("POST", "/api/videos", body={"url": "https://example.com/v"})
        request = self.last_request()
        self.assertEqual(request["method"], "POST")
        self.assertEqual(json.loads(request["body"].decode("utf-8")),
                         {"url": "https://example.com/v"})
        self.assertIn("application/json", request["headers"]["content-type"])

    def test_http_error_exposes_detail(self):
        self.responder = lambda *_args: self.json_response(
            {"detail": "任务不存在"}, status=404)
        client = cli_client.Client(self.base_url)
        with self.assertRaises(cli_client.ApiError) as raised:
            client.json("GET", "/api/videos/nope")
        self.assertEqual(raised.exception.status, 404)
        self.assertEqual(raised.exception.detail, "任务不存在")

    def test_transport_error(self):
        def opener(*_args, **_kwargs):
            raise urllib.error.URLError("refused")

        client = cli_client.Client("http://127.0.0.1:9", opener=opener)
        with self.assertRaises(cli_client.TransportError):
            client.json("GET", "/healthz")

    def test_sse_events_are_parsed(self):
        self.responder = lambda *_args: self.sse_response([
            'event: app_shutdown\ndata: {"reason": "shutdown"}\n\n',
            'data: {"type": "snapshot", "status": "done"}\n\n',
        ])
        client = cli_client.Client(self.base_url, token="tok")
        events = list(client.iter_sse("/api/app/events"))
        self.assertEqual(events[0]["event"], "app_shutdown")
        self.assertEqual(events[0]["data"], {"reason": "shutdown"})
        self.assertEqual(events[1]["event"], "message")
        self.assertEqual(events[1]["data"]["type"], "snapshot")

    def test_download_writes_bytes(self):
        self.responder = lambda *_args: (
            200, {"Content-Type": "video/mp4"}, b"\x00\x01binary")
        target = os.path.join(self.tmp, "cover.bin")
        client = cli_client.Client(self.base_url)
        result = client.download("/api/videos/abcdef123456/stream", target)
        with open(target, "rb") as file:
            self.assertEqual(file.read(), b"\x00\x01binary")
        self.assertEqual(result["bytes"], 8)

    def test_upload_streams_file_and_filename(self):
        self.responder = lambda *_args: self.json_response(
            {"ok": True, "path": "C:/work/imports/a.bin"})
        source = os.path.join(self.tmp, "a.bin")
        with open(source, "wb") as file:
            file.write(b"x" * 4096)
        client = cli_client.Client(self.base_url, token="tok")
        original_execute = client._execute
        outgoing_headers = []

        def inspect_request(request, *args):
            outgoing_headers.append({key.lower() for key, _value in request.header_items()})
            return original_execute(request, *args)

        with mock.patch.object(client, "_execute", side_effect=inspect_request):
            payload = client.upload("/api/uploads", source)
        self.assertTrue(payload["ok"])
        self.assertNotIn("content-length", outgoing_headers[0],
                         "上传不得手工预设 Content-Length，应交给 urllib 计算")
        request = self.last_request()
        self.assertEqual(request["query"], {"filename": ["a.bin"]})
        self.assertEqual(len(request["body"]), 4096)
        self.assertEqual(request["headers"].get("content-length"), "4096",
                         "urllib 仍应在实际请求中自动写入正确的长度")

    def test_verbose_log_never_contains_token(self):
        self.responder = lambda *_args: self.json_response(
            {"detail": "boom tok-secret"}, status=500)
        log = io.StringIO()
        client = cli_client.Client(self.base_url, token="tok-secret",
                                   verbose=True, log=log)
        with self.assertRaises(cli_client.ApiError):
            client.json("GET", "/api/videos")
        self.assertNotIn("tok-secret", log.getvalue())


class CliTests(ServerCase):
    def route(self, mapping):
        def responder(method, path, query, headers, body):
            key = (method, path)
            if key in mapping:
                value = mapping[key]
                return value(query, headers, body) if callable(value) else value
            return self.json_response({"detail": "not found"}, status=404)
        self.responder = responder

    def requests_for(self, method, path):
        return [item for item in self.requests
                if item["method"] == method and item["path"] == path]

    def assert_blocked(self, argv, flag):
        code, out, err = self.run_cli(argv)
        self.assertEqual(code, 5, err)
        self.assertEqual(out, "", "被安全门拦截时不应写 stdout")
        self.assertEqual(self.requests, [], "缺确认旗标时不得发出任何请求")
        payload = json.loads(err)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["exit_code"], 5)
        self.assertIn(flag, payload["error"])
        return payload

    def run_json(self, argv, env=None, use_base=True):
        code, out, err = self.run_cli(argv, env=env, use_base=use_base)
        self.assertEqual(code, 0, err)
        self.assertTrue(out.strip(), "stdout 为空")
        return json.loads(out), out, err

    def test_status_reports_health_and_runtime(self):
        self.route({
            ("GET", "/healthz"): self.json_response(
                {"service": "video-asr", "status": "ok"}),
            ("GET", "/api/system/info"): self.json_response(
                {"service": "video-asr", "version": "2.0.0"}),
        })
        with open(os.path.join(self.tmp, "runtime.json"), "w", encoding="utf-8") as file:
            json.dump({"url": self.base_url, "pid": 9, "version": "2.0.0",
                       "mode": "source"}, file)
        payload, out, _ = self.run_json(
            ["status"], env=self.env(AIVIDEO_APP_TOKEN="tok"), use_base=False)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["data"]["health"]["service"], "video-asr")
        self.assertEqual(payload["data"]["runtime"]["pid"], 9)
        self.assertNotIn("tok", out)

    def test_health_and_info_use_token(self):
        self.route({
            ("GET", "/healthz"): self.json_response({"service": "video-asr"}),
            ("GET", "/api/system/info"): self.json_response({"version": "2.0.0"}),
        })
        payload, _, _ = self.run_json(
            ["health"], env=self.env(AIVIDEO_APP_TOKEN="tok"))
        self.assertEqual(payload["data"]["service"], "video-asr")
        payload, _, _ = self.run_json(
            ["info"], env=self.env(AIVIDEO_APP_TOKEN="tok"))
        self.assertEqual(payload["data"]["version"], "2.0.0")
        self.assertEqual(self.requests[-1]["headers"].get("x-app-token"), "tok")

    def test_douyin_status_uses_official_status_endpoint(self):
        self.route({("GET", "/api/douyin/official/status"): self.json_response(
            {"installed": True, "logged_in": True, "cli_version": "1.0.12",
             "hint": "官方通道可用；媒体获取仍走本机 Edge 抓取管线。"})})
        payload, _, _ = self.run_json(["douyin", "status"])
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["data"]["logged_in"])
        self.assertEqual(payload["data"]["cli_version"], "1.0.12")
        self.assertEqual(self.last_request()["path"],
                         "/api/douyin/official/status")

    def test_douyin_works_defaults_to_own_and_ten(self):
        self.route({("GET", "/api/douyin/official/works"): self.json_response(
            {"items": [{"item_id": "1", "title": "标题",
                        "url": "https://www.douyin.com/video/1",
                        "create_time": 1690000000}],
             "has_more": False})})
        payload, _, _ = self.run_json(["douyin", "works"])
        self.assertEqual(payload["data"]["items"][0]["item_id"], "1")
        self.assertEqual(self.last_request()["query"],
                         {"source": ["own"], "count": ["10"]})

    def test_douyin_works_passes_source_and_count(self):
        self.route({("GET", "/api/douyin/official/works"): self.json_response(
            {"items": [], "has_more": True})})
        payload, _, _ = self.run_json(
            ["douyin", "works", "--source", "favorites", "--count", "5"])
        self.assertTrue(payload["data"]["has_more"])
        self.assertEqual(self.last_request()["query"],
                         {"source": ["favorites"], "count": ["5"]})

    def test_douyin_works_reports_503_hint(self):
        self.route({("GET", "/api/douyin/official/works"): self.json_response(
            {"detail": "未检测到 douyin-open-cli，请先安装"}, status=503)})
        code, out, err = self.run_cli(["douyin", "works"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["status"], 503)
        self.assertIn("安装", payload["error"])

    def test_douyin_works_passes_max_time_cursor(self):
        self.route({("GET", "/api/douyin/official/works"): self.json_response(
            {"items": [], "has_more": True,
             "next_max_time": 1700000000123})})
        payload, _, _ = self.run_json(
            ["douyin", "works", "--source", "own", "--count", "10",
             "--max-time", "1700000000123"])
        self.assertEqual(payload["data"]["next_max_time"], 1700000000123)
        self.assertEqual(self.last_request()["query"], {
            "source": ["own"], "count": ["10"],
            "max_time": ["1700000000123"]})

    def test_douyin_login_begin_posts_and_returns_qr(self):
        self.route({
            ("POST", "/api/douyin/official/login/begin"): self.json_response(
                {"state": "pending",
                 "qr_data_url": "data:image/png;base64,AAAA",
                 "qr_image_path": "C:\\qr\\code.png",
                 "expires_at": "2026-12-05T12:00:00Z",
                 "retry_after_seconds": 3}),
        })
        payload, _, _ = self.run_json(["douyin", "login-begin"])
        self.assertEqual(payload["data"]["state"], "pending")
        self.assertEqual(payload["data"]["qr_image_path"],
                         "C:\\qr\\code.png")
        request = self.last_request()
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["path"],
                         "/api/douyin/official/login/begin")
        self.assertEqual(request["query"], {})

    def test_douyin_login_begin_logged_in(self):
        self.route({
            ("POST", "/api/douyin/official/login/begin"): self.json_response(
                {"state": "logged_in"}),
        })
        payload, _, _ = self.run_json(["douyin", "login-begin"])
        self.assertEqual(payload["data"], {"state": "logged_in"})

    def test_douyin_login_complete_reports_state(self):
        self.route({
            ("GET", "/api/douyin/official/login/complete"): self.json_response(
                {"state": "pending", "detail": "等待扫码",
                 "retry_after_seconds": 3}),
        })
        payload, _, _ = self.run_json(["douyin", "login-complete"])
        self.assertEqual(payload["data"]["state"], "pending")
        self.assertEqual(payload["data"]["retry_after_seconds"], 3)
        self.assertEqual(self.last_request()["path"],
                         "/api/douyin/official/login/complete")

    def test_douyin_login_begin_reports_503_hint(self):
        self.route({
            ("POST", "/api/douyin/official/login/begin"): self.json_response(
                {"detail": "未检测到 douyin-open-cli，请先安装"}, status=503),
        })
        code, out, err = self.run_cli(["douyin", "login-begin"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(json.loads(err)["status"], 503)

    def test_bili_status_uses_bili_status_endpoint(self):
        self.route({("GET", "/api/bili/status"): self.json_response(
            {"installed": True, "logged_in": True, "cli_version": "0.4.2",
             "uid": "12345678",
             "hint": "B站通道已就绪：仅用于只读发现。"})})
        payload, _, _ = self.run_json(["bili", "status"])
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["data"]["logged_in"])
        self.assertEqual(payload["data"]["uid"], "12345678")
        self.assertEqual(self.last_request()["path"], "/api/bili/status")

    def test_bili_folders_uses_folders_endpoint(self):
        self.route({("GET", "/api/bili/folders"): self.json_response(
            {"items": [{"media_id": "111111", "title": "默认收藏夹",
                        "count": 3}]})})
        payload, _, _ = self.run_json(["bili", "folders"])
        self.assertEqual(payload["data"]["items"][0]["media_id"], "111111")
        self.assertEqual(self.last_request()["path"], "/api/bili/folders")

    def test_bili_fav_forwards_media_id_and_page(self):
        self.route({("GET", "/api/bili/fav"): self.json_response(
            {"media_id": "111111", "page": 2, "items": [],
             "has_more": False, "next_page": None})})
        payload, _, _ = self.run_json(
            ["bili", "fav", "--media-id", "111111", "--page", "2"])
        self.assertEqual(payload["data"]["page"], 2)
        self.assertEqual(self.last_request()["query"], {
            "media_id": ["111111"], "page": ["2"]})

    def test_bili_fav_defaults_to_page_one(self):
        self.route({("GET", "/api/bili/fav"): self.json_response(
            {"media_id": "111111", "page": 1, "items": [],
             "has_more": False, "next_page": None})})
        self.run_json(["bili", "fav", "--media-id", "111111"])
        self.assertEqual(self.last_request()["query"], {
            "media_id": ["111111"], "page": ["1"]})

    def test_bili_fav_requires_media_id_without_request(self):
        code, out, err = self.run_cli(["bili", "fav"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertEqual(self.requests, [])
        self.assertIn("media-id", json.loads(err)["error"])

    def test_bili_history_defaults_to_thirty(self):
        self.route({("GET", "/api/bili/history"): self.json_response(
            {"items": [], "limit": 30, "has_more": False})})
        payload, _, _ = self.run_json(["bili", "history"])
        self.assertEqual(payload["data"]["limit"], 30)
        self.assertEqual(self.last_request()["query"], {"limit": ["30"]})

    def test_bili_history_forwards_limit(self):
        self.route({("GET", "/api/bili/history"): self.json_response(
            {"items": [], "limit": 5, "has_more": False})})
        self.run_json(["bili", "history", "--limit", "5"])
        self.assertEqual(self.last_request()["query"], {"limit": ["5"]})

    def test_bili_later_uses_later_endpoint(self):
        self.route({("GET", "/api/bili/later"): self.json_response(
            {"items": [{"bvid": "BV1ll411c7mL", "title": "稍后A",
                        "url": "https://www.bilibili.com/video/BV1ll411c7mL",
                        "author": "", "duration": 90}]})})
        payload, _, _ = self.run_json(["bili", "later"])
        self.assertEqual(payload["data"]["items"][0]["bvid"], "BV1ll411c7mL")
        self.assertEqual(self.last_request()["path"], "/api/bili/later")

    def test_bili_resolve_forwards_text(self):
        self.route({("GET", "/api/bili/resolve"): self.json_response(
            {"item": {"bvid": "BV1xx411c7mD", "title": "解析标题",
                      "url": "https://www.bilibili.com/video/BV1xx411c7mD",
                      "author": "UP主", "duration": 300}})})
        payload, _, _ = self.run_json(
            ["bili", "resolve", "https://b23.tv/abc"])
        self.assertEqual(payload["data"]["item"]["bvid"], "BV1xx411c7mD")
        self.assertEqual(self.last_request()["query"],
                         {"text": ["https://b23.tv/abc"]})

    def test_bili_reports_503_hint(self):
        self.route({("GET", "/api/bili/folders"): self.json_response(
            {"detail": "未检测到 bit，请运行 winget install "
                       "QwerProg.bili-tools"}, status=503)})
        code, out, err = self.run_cli(["bili", "folders"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["status"], 503)
        self.assertIn("winget install QwerProg.bili-tools", payload["error"])

    def test_douyin_logout_requires_yes_without_request(self):
        payload = self.assert_blocked(["douyin", "logout"], "--yes")
        self.assertIn("凭据", payload["error"])

    def test_douyin_logout_posts_official_endpoint(self):
        self.route({
            ("POST", "/api/douyin/official/logout"): self.json_response(
                {"ok": True}),
        })
        payload, _, _ = self.run_json(["douyin", "logout", "--yes"])
        self.assertTrue(payload["data"]["ok"])
        request = self.last_request()
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["path"], "/api/douyin/official/logout")

    def test_bili_logout_requires_yes_without_request(self):
        payload = self.assert_blocked(["bili", "logout"], "--yes")
        self.assertIn("凭据", payload["error"])

    def test_bili_logout_posts_bili_endpoint(self):
        self.route({
            ("POST", "/api/bili/logout"): self.json_response({"ok": True}),
        })
        payload, _, _ = self.run_json(["bili", "logout", "--yes"])
        self.assertTrue(payload["data"]["ok"])
        request = self.last_request()
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["path"], "/api/bili/logout")

    def test_system_cli_updates_reads_cached_versions(self):
        payload = {
            "checked_at": "2026-12-05T00:00:00Z",
            "douyin": {"installed": True, "version": "1.0.12",
                       "latest": "1.0.13", "update_available": True,
                       "compatible": True,
                       "install_url": "https://example.test/douyin"},
            "bili": {"installed": True, "version": "1.0.4",
                     "latest": "1.0.4", "update_available": False,
                     "compatible": True,
                     "install_url": "https://example.test/bili"},
        }
        self.route({("GET", "/api/system/cli-updates"):
                    self.json_response(payload)})
        data, _, _ = self.run_json(["system", "cli-updates"])
        self.assertTrue(data["ok"])
        self.assertEqual(data["data"]["douyin"]["latest"], "1.0.13")
        self.assertTrue(data["data"]["douyin"]["update_available"])
        self.assertEqual(self.last_request()["path"],
                         "/api/system/cli-updates")

    def test_system_cli_updates_never_sends_write_method(self):
        self.route({("GET", "/api/system/cli-updates"):
                    self.json_response({"checked_at": "", "douyin": {},
                                        "bili": {}})})
        self.run_json(["system", "cli-updates"])
        self.assertEqual([request["method"] for request in self.requests],
                         ["GET"])

    def test_videos_list(self):
        self.route({("GET", "/api/videos"): self.json_response(
            {"items": [{"id": "abcdef123456"}], "queue": 0})})
        payload, _, _ = self.run_json(["videos", "list"])
        self.assertEqual(payload["data"]["items"][0]["id"], "abcdef123456")

    def test_videos_add_sends_options(self):
        self.route({("POST", "/api/videos"): self.json_response(
            {"id": "abcdef123456", "title": "t"})})
        payload, _, _ = self.run_json([
            "videos", "add", "https://example.com/v", "--force",
            "--no-ocr", "--asr", "--vision", "--yes"])
        self.assertEqual(payload["data"]["id"], "abcdef123456")
        posts = self.requests_for("POST", "/api/videos")
        self.assertEqual(len(posts), 1)
        body = json.loads(posts[0]["body"].decode("utf-8"))
        self.assertEqual(body["url"], "https://example.com/v")
        self.assertTrue(body["force"])
        self.assertTrue(body["asr_enabled"])
        self.assertFalse(body["ocr_enabled"])
        self.assertTrue(body["vision_enabled"])
        self.assertNotIn("diarization_enabled", body)

    def test_videos_get_uses_timeline(self):
        self.route({("GET", "/api/videos/abcdef123456/timeline"):
                    self.json_response({"segments": [], "video": {"id": "abcdef123456"}})})
        payload, _, _ = self.run_json(["videos", "get", "abcdef123456"])
        self.assertEqual(payload["data"]["video"]["id"], "abcdef123456")

    def test_videos_delete(self):
        self.route({("DELETE", "/api/videos/abcdef123456"):
                    self.json_response({"ok": True})})
        payload, _, _ = self.run_json(["videos", "delete", "abcdef123456", "--yes"])
        self.assertTrue(payload["data"]["ok"])

    def test_videos_ocr_flag(self):
        self.route({("POST", "/api/videos/abcdef123456/ocr"):
                    self.json_response({"ok": True})})
        self.run_json(["videos", "ocr", "abcdef123456", "--disabled"])
        body = json.loads(self.last_request()["body"].decode("utf-8"))
        self.assertEqual(body, {"enabled": False})

    def test_videos_batch_reads_file(self):
        self.route({("POST", "/api/videos/batch"): self.json_response(
            {"items": [], "created": 0, "reused": 0, "errors": []})})
        urls = os.path.join(self.tmp, "urls.txt")
        with open(urls, "w", encoding="utf-8") as file:
            file.write("https://example.com/a\n\n# comment\nhttps://example.com/b\n")
        payload, _, _ = self.run_json([
            "videos", "batch", "--file", urls, "--background", "--yes"])
        self.assertTrue(payload["ok"])
        body = json.loads(self.last_request()["body"].decode("utf-8"))
        self.assertEqual(body["urls"], ["https://example.com/a", "https://example.com/b"])
        self.assertTrue(body["background"])

    def test_search_query(self):
        self.route({("GET", "/api/search"): self.json_response({"items": []})})
        self.run_json(["search", "关键 词", "--vid", "abcdef123456", "--src", "ocr"])
        request = self.last_request()
        self.assertEqual(request["query"]["q"], ["关键 词"])
        self.assertEqual(request["query"]["vid"], ["abcdef123456"])
        self.assertEqual(request["query"]["src"], ["ocr"])

    def test_settings_set_types(self):
        self.route({("PUT", "/api/settings"): self.json_response({"ui_theme": "dark"})})
        self.run_json([
            "settings", "set",
            "--set", "ui_theme=dark",
            "--set", "token_budget_per_task=100",
            "--set", "summary_custom_prompt=hello",
            "--set", "web_search=true",
            "--yes",
        ])
        body = json.loads(self.last_request()["body"].decode("utf-8"))
        self.assertEqual(body["values"], {
            "ui_theme": "dark",
            "token_budget_per_task": 100,
            "summary_custom_prompt": "hello",
            "web_search": True,
        })

    def test_settings_set_json_file(self):
        self.route({("PUT", "/api/settings"): self.json_response({"ok": True})})
        values = os.path.join(self.tmp, "values.json")
        with open(values, "w", encoding="utf-8") as file:
            json.dump({"ui_accent": "sky"}, file)
        self.run_json(["settings", "set", "--json", "@" + values, "--yes"])
        body = json.loads(self.last_request()["body"].decode("utf-8"))
        self.assertEqual(body["values"], {"ui_accent": "sky"})

    def test_settings_set_requires_values(self):
        code, out, err = self.run_cli(["settings", "set"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["exit_code"], 2)

    def test_export_to_file(self):
        self.route({("GET", "/api/videos/abcdef123456/export"): (
            200, {"Content-Type": "application/x-subrip"}, "1\n00:00:00,000 --> 00:00:01,000\n你好\n")})
        target = os.path.join(self.tmp, "out.srt")
        payload, _, _ = self.run_json([
            "videos", "export", "abcdef123456", "--format", "srt", "-o", target])
        self.assertEqual(payload["data"]["bytes"], len("1\n00:00:00,000 --> 00:00:01,000\n你好\n".encode("utf-8")))
        with open(target, encoding="utf-8") as file:
            self.assertIn("你好", file.read())
        self.assertEqual(self.last_request()["query"]["fmt"], ["srt"])

    def test_export_without_output_returns_content(self):
        self.route({("GET", "/api/videos/abcdef123456/export"): (
            200, {"Content-Type": "text/plain"}, "hello")})
        payload, _, _ = self.run_json([
            "videos", "export", "abcdef123456", "--format", "txt"])
        self.assertEqual(payload["data"]["content"], "hello")

    def test_watch_streams_ndjson(self):
        self.route({("GET", "/api/videos/abcdef123456/events"): self.sse_response([
            'data: {"type": "snapshot", "status": "processing"}\n\n',
            'data: {"type": "segment", "idx": 1}\n\n',
            'data: {"type": "summary", "status": "done"}\n\n',
        ])})
        code, out, err = self.run_cli([
            "videos", "watch", "abcdef123456", "--max-events", "2"])
        self.assertEqual(code, 0, err)
        lines = [json.loads(line) for line in out.splitlines() if line.strip()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["event"], "message")
        self.assertEqual(lines[0]["data"]["type"], "snapshot")
        self.assertEqual(lines[1]["data"]["idx"], 1)

    def test_watch_since_is_passed_through_verbatim(self):
        self.route({("GET", "/api/videos/abcdef123456/events"):
                    self.sse_response([
                        'data: {"type": "snapshot", "status": "processing"}\n\n'])})
        code, out, err = self.run_cli([
            "videos", "watch", "abcdef123456", "--since", "13",
            "--max-events", "1"])
        self.assertEqual(code, 0, err)
        self.assertEqual(self.last_request()["query"]["since"], ["13"])

    def test_app_events_stream(self):
        self.route({("GET", "/api/app/events"): self.sse_response([
            'event: app_shutdown\ndata: {"reason": "shutdown"}\n\n',
        ])})
        code, out, _ = self.run_cli(["events", "--max-events", "1"])
        self.assertEqual(code, 0)
        event = json.loads(out.strip())
        self.assertEqual(event["event"], "app_shutdown")
        self.assertEqual(event["data"]["reason"], "shutdown")

    def test_summarize_stream(self):
        self.route({("POST", "/api/videos/abcdef123456/summarize/stream"):
                    self.sse_response([
                        'data: {"type": "delta", "text": "你好"}\n\n',
                        'data: {"type": "done", "summary": {}}\n\n',
                    ])})
        code, out, _ = self.run_cli([
            "videos", "summarize", "abcdef123456", "--stream", "--max-events", "2",
            "--yes-cost"])
        self.assertEqual(code, 0)
        lines = [json.loads(line) for line in out.splitlines() if line.strip()]
        self.assertEqual(lines[0]["data"]["type"], "delta")
        self.assertEqual(lines[1]["data"]["type"], "done")

    def test_summarize_stream_cached_json(self):
        self.route({("POST", "/api/videos/abcdef123456/summarize/stream"):
                    self.json_response({"status": "done", "overview": "cached"})})
        code, out, _ = self.run_cli([
            "videos", "summarize", "abcdef123456", "--stream", "--yes-cost"])
        self.assertEqual(code, 0)
        event = json.loads(out.strip())
        self.assertEqual(event["event"], "result")
        self.assertEqual(event["data"]["overview"], "cached")

    def test_upload_command(self):
        self.route({("POST", "/api/uploads"): self.json_response(
            {"ok": True, "path": "C:/work/imports/a.bin"})})
        source = os.path.join(self.tmp, "a.bin")
        with open(source, "wb") as file:
            file.write(b"payload")
        payload, _, _ = self.run_json(["upload", source, "--yes"])
        self.assertTrue(payload["data"]["ok"])
        self.assertEqual(self.last_request()["query"]["filename"], ["a.bin"])

    def test_api_generic_get(self):
        self.route({("GET", "/api/system/storage"): self.json_response({"ok": True})})
        payload, _, _ = self.run_json(["api", "GET", "/api/system/storage"])
        self.assertTrue(payload["data"]["ok"])

    def test_api_generic_post_body(self):
        self.route({("POST", "/api/parse"): self.json_response({"title": "t"})})
        self.run_json(["api", "POST", "/api/parse", "--json", '{"url": "https://e.com"}'])
        self.assertEqual(json.loads(self.last_request()["body"].decode("utf-8")),
                         {"url": "https://e.com"})

    def test_setup_wizard_accept(self):
        self.route({("POST", "/api/system/setup-wizard"):
                    self.json_response({"ok": True})})
        self.run_json(["setup-wizard", "accept"])
        body = json.loads(self.last_request()["body"].decode("utf-8"))
        self.assertEqual(body, {"privacy_accepted": True, "copyright_accepted": True})

    def test_http_error_maps_to_exit_one(self):
        self.route({("GET", "/api/videos/nope/timeline"): self.json_response(
            {"detail": "任务不存在"}, status=404)})
        code, out, err = self.run_cli(["videos", "get", "nope"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["status"], 404)
        self.assertIn("任务不存在", payload["error"])

    def test_missing_service_maps_to_exit_three(self):
        env = {"AIVIDEO_DATA_DIR": os.path.join(self.tmp, "empty")}
        os.makedirs(env["AIVIDEO_DATA_DIR"])
        code, out, err = self.run_cli(["videos", "list"], env=env,
                                      use_base=False)
        self.assertEqual(code, 3)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["exit_code"], 3)
        self.assertIn("runtime.json", payload["error"])

    def test_error_redacts_token(self):
        self.route({("GET", "/api/videos"): self.json_response(
            {"detail": "boom tok-secret"}, status=500)})
        code, out, err = self.run_cli(
            ["videos", "list"], env=self.env(AIVIDEO_APP_TOKEN="tok-secret"))
        self.assertEqual(code, 1)
        self.assertNotIn("tok-secret", out)
        self.assertNotIn("tok-secret", err)

    def test_verbose_output_redacts_token(self):
        self.route({("GET", "/healthz"): self.json_response(
            {"service": "video-asr"})})
        code, out, err = self.run_cli(
            ["--verbose", "health"], env=self.env(AIVIDEO_APP_TOKEN="tok-secret"))
        self.assertEqual(code, 0)
        self.assertNotIn("tok-secret", err)
        self.assertIn("GET /healthz", err)

    def test_token_from_data_dir_file(self):
        self.route({("GET", "/api/videos"): self.json_response({"items": []})})
        token_dir = os.path.join(self.tmp, "data")
        os.makedirs(token_dir)
        with open(os.path.join(token_dir, "app_token"), "w", encoding="utf-8") as file:
            file.write("file-token")
        payload, _, _ = self.run_json(["videos", "list"], env=self.env())
        self.assertTrue(payload["ok"])
        self.assertEqual(self.last_request()["headers"].get("x-app-token"), "file-token")

    def test_base_url_after_subcommand(self):
        self.route({("GET", "/api/videos"): self.json_response({"items": []})})
        payload, _, _ = self.run_json(
            ["videos", "list", "--base-url", self.base_url], env=self.env())
        self.assertTrue(payload["ok"])

    def test_models_download_requires_consent(self):
        code, out, err = self.run_cli(["models", "download", "--yes"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("consent", json.loads(err)["error"])

    def test_storage_cleanup_flags(self):
        self.route({("POST", "/api/system/storage/cleanup"):
                    self.json_response({"ok": True})})
        self.run_json(["storage", "cleanup", "--no-video", "--no-audio", "--yes"])
        body = json.loads(self.last_request()["body"].decode("utf-8"))
        self.assertEqual(body, {"remove_video": False, "remove_frames": True,
                                "remove_audio": False})

    def test_pretty_output(self):
        self.route({("GET", "/api/videos"): self.json_response({"items": []})})
        code, out, _ = self.run_cli(["--pretty", "videos", "list"])
        self.assertEqual(code, 0)
        self.assertIn("\n  ", out)

    def test_environment_and_storage_show(self):
        self.route({
            ("GET", "/api/system/environment"): self.json_response({"ok": True}),
            ("GET", "/api/system/storage"): self.json_response({"work": 1}),
        })
        payload, _, _ = self.run_json(["environment"])
        self.assertTrue(payload["data"]["ok"])
        payload, _, _ = self.run_json(["storage", "show"])
        self.assertEqual(payload["data"]["work"], 1)

    def test_parse_and_playlist(self):
        self.route({
            ("POST", "/api/parse"): self.json_response({"title": "t"}),
            ("POST", "/api/parse/playlist"): self.json_response({"items": []}),
        })
        self.run_json(["parse", "https://example.com/v"])
        self.assertEqual(json.loads(self.last_request()["body"].decode("utf-8")),
                         {"url": "https://example.com/v"})
        self.run_json(["playlist", "https://example.com/list"])
        self.assertEqual(json.loads(self.last_request()["body"].decode("utf-8")),
                         {"url": "https://example.com/list"})

    def test_continue_pause_resume(self):
        self.route({
            ("POST", "/api/videos/abcdef123456/continue"): self.json_response({"ok": True}),
            ("POST", "/api/videos/abcdef123456/pause"): self.json_response({"ok": True}),
            ("POST", "/api/videos/abcdef123456/resume"): self.json_response({"ok": True}),
        })
        payload, _, _ = self.run_json(
            ["videos", "continue", "abcdef123456", "--yes"])
        self.assertTrue(payload["data"]["ok"])
        for action in ("pause", "resume"):
            payload, _, _ = self.run_json(["videos", action, "abcdef123456"])
            self.assertTrue(payload["data"]["ok"])

    def test_reprocess_options(self):
        self.route({("POST", "/api/videos/abcdef123456/reprocess"):
                    self.json_response({"ok": True})})
        self.run_json([
            "videos", "reprocess", "abcdef123456",
            "--backend", "doubao", "--asr", "--no-ocr", "--yes"])
        body = json.loads(self.last_request()["body"].decode("utf-8"))
        self.assertEqual(body, {"backend": "doubao", "asr_enabled": True,
                                "ocr_enabled": False})

    def test_batch_status(self):
        self.route({("GET", "/api/batch-imports/job1"): self.json_response(
            {"status": "running", "processed": 1})})
        payload, _, _ = self.run_json(["videos", "batch-status", "job1"])
        self.assertEqual(payload["data"]["processed"], 1)

    def test_binary_downloads(self):
        self.route({
            ("GET", "/api/videos/abcdef123456/stream"): (
                200, {"Content-Type": "video/mp4"}, b"video"),
            ("GET", "/api/videos/abcdef123456/cover"): (
                200, {"Content-Type": "image/jpeg"}, b"cover"),
            ("GET", "/api/videos/abcdef123456/frames/f_00001.jpg"): (
                200, {"Content-Type": "image/jpeg"}, b"frame"),
            ("GET", "/api/videos/abcdef123456/assets/2"): (
                200, {"Content-Type": "image/webp"}, b"asset"),
            ("GET", "/api/videos/abcdef123456/assets/2/motion"): (
                200, {"Content-Type": "video/mp4"}, b"motion"),
        })
        cases = (
            (["videos", "stream", "abcdef123456"], "stream.bin", b"video"),
            (["videos", "cover", "abcdef123456"], "cover.bin", b"cover"),
            (["videos", "frame", "abcdef123456", "f_00001.jpg"], "frame.bin", b"frame"),
            (["videos", "asset", "abcdef123456", "2"], "asset.bin", b"asset"),
            (["videos", "motion", "abcdef123456", "2"], "motion.bin", b"motion"),
        )
        for argv, name, expected in cases:
            target = os.path.join(self.tmp, name)
            payload, _, _ = self.run_json(argv + ["-o", target])
            self.assertEqual(payload["data"]["bytes"], len(expected))
            with open(target, "rb") as file:
                self.assertEqual(file.read(), expected)

    def test_frames_and_assets_lists(self):
        self.route({
            ("GET", "/api/videos/abcdef123456/frames"): self.json_response(
                {"items": [], "count": 0}),
            ("GET", "/api/videos/abcdef123456/assets"): self.json_response(
                {"items": [], "count": 0}),
        })
        payload, _, _ = self.run_json(["videos", "frames", "abcdef123456"])
        self.assertEqual(payload["data"]["count"], 0)
        payload, _, _ = self.run_json(["videos", "assets", "abcdef123456"])
        self.assertEqual(payload["data"]["count"], 0)

    def test_qa_list_ask_clear(self):
        self.route({
            ("GET", "/api/videos/abcdef123456/qa"): self.json_response(
                {"messages": []}),
            ("POST", "/api/videos/abcdef123456/qa"): self.json_response(
                {"answer": "a", "citations": []}),
            ("DELETE", "/api/videos/abcdef123456/qa"): self.json_response(
                {"ok": True, "deleted": 2}),
        })
        payload, _, _ = self.run_json(["videos", "qa", "list", "abcdef123456"])
        self.assertEqual(payload["data"]["messages"], [])
        payload, _, _ = self.run_json(
            ["videos", "qa", "ask", "abcdef123456", "问题", "--yes-cost"])
        self.assertEqual(payload["data"]["answer"], "a")
        self.assertEqual(json.loads(self.last_request()["body"].decode("utf-8")),
                         {"question": "问题"})
        payload, _, _ = self.run_json(
            ["videos", "qa", "clear", "abcdef123456", "--yes"])
        self.assertEqual(payload["data"]["deleted"], 2)

    def test_qa_stream(self):
        self.route({("POST", "/api/videos/abcdef123456/qa/stream"):
                    self.sse_response([
                        'data: {"type": "delta", "text": "a"}\n\n',
                        'data: {"type": "done"}\n\n',
                    ])})
        code, out, _ = self.run_cli([
            "videos", "qa", "ask", "abcdef123456", "问题", "--stream",
            "--max-events", "2", "--yes-cost"])
        self.assertEqual(code, 0)
        lines = [json.loads(line) for line in out.splitlines() if line.strip()]
        self.assertEqual(lines[1]["data"]["type"], "done")

    def test_videos_ask_and_clear_aliases(self):
        self.route({
            ("POST", "/api/videos/abcdef123456/qa"): self.json_response(
                {"answer": "a"}),
            ("DELETE", "/api/videos/abcdef123456/qa"): self.json_response(
                {"ok": True, "deleted": 1}),
        })
        payload, _, _ = self.run_json([
            "videos", "ask", "abcdef123456", "问题", "--yes-cost"])
        self.assertEqual(payload["data"]["answer"], "a")
        self.assertEqual(json.loads(self.last_request()["body"].decode("utf-8")),
                         {"question": "问题"})
        payload, _, _ = self.run_json([
            "videos", "clear", "abcdef123456", "--yes"])
        self.assertEqual(payload["data"]["deleted"], 1)

    def test_translate_get_and_run(self):
        self.route({
            ("GET", "/api/videos/abcdef123456/translate"): self.json_response(
                {"target": "en", "items": {}}),
            ("POST", "/api/videos/abcdef123456/translate"): self.json_response(
                {"target": "en", "items": {"1": "hi"}}),
        })
        payload, _, _ = self.run_json([
            "videos", "translate", "get", "abcdef123456", "--target", "en"])
        self.assertEqual(payload["data"]["target"], "en")
        self.assertEqual(self.last_request()["query"]["target"], ["en"])
        payload, _, _ = self.run_json([
            "videos", "translate", "run", "abcdef123456", "--target", "en",
            "--force", "--yes-cost"])
        self.assertEqual(payload["data"]["items"], {"1": "hi"})
        self.assertEqual(json.loads(self.last_request()["body"].decode("utf-8")),
                         {"target": "en", "force": True})

    def test_entity_links_and_overview(self):
        self.route({
            ("GET", "/api/videos/abcdef123456/entity-links"): self.json_response(
                {"status": "done"}),
            ("POST", "/api/videos/abcdef123456/entity-links"): self.json_response(
                {"status": "running"}),
            ("GET", "/api/entity-overview"): self.json_response({"types": {}}),
        })
        payload, _, _ = self.run_json(
            ["videos", "entity-links", "get", "abcdef123456"])
        self.assertEqual(payload["data"]["status"], "done")
        payload, _, _ = self.run_json(
            ["videos", "entity-links", "refresh", "abcdef123456", "--yes-cost"])
        self.assertEqual(payload["data"]["status"], "running")
        payload, _, _ = self.run_json(["entity-overview"])
        self.assertEqual(payload["data"]["types"], {})

    def test_speaker_rename_and_clear(self):
        self.route({
            ("PUT", "/api/videos/abcdef123456/speakers/S1"):
                self.json_response({"ok": True}),
            ("DELETE", "/api/videos/abcdef123456/speakers/S1"):
                self.json_response({"ok": True, "removed": 1}),
        })
        self.run_json(["videos", "speaker", "rename", "abcdef123456", "S1",
                       "张三"])
        self.assertEqual(json.loads(self.last_request()["body"].decode("utf-8")),
                         {"name": "张三"})
        payload, _, _ = self.run_json(
            ["videos", "speaker", "clear", "abcdef123456", "S1", "--yes"])
        self.assertEqual(payload["data"]["removed"], 1)

    def test_terms_get_set_add(self):
        self.route({
            ("GET", "/api/terms"): self.json_response({"terms": [], "count": 0}),
            ("PUT", "/api/terms"): self.json_response({"ok": True}),
            ("POST", "/api/terms/add"): self.json_response({"ok": True}),
        })
        self.run_json(["terms", "get"])
        self.run_json(["terms", "set", "--term", "A", "--term", "B", "--yes"])
        self.assertEqual(json.loads(self.last_request()["body"].decode("utf-8")),
                         {"terms": ["A", "B"]})
        self.run_json(["terms", "add", "--term", "C", "--vid", "abcdef123456",
                       "--yes"])
        self.assertEqual(json.loads(self.last_request()["body"].decode("utf-8")),
                         {"terms": ["C"], "vid": "abcdef123456"})

    def test_models_status_progress_and_download(self):
        self.route({
            ("GET", "/api/models/diarization"): self.json_response({"ready": True}),
            ("GET", "/api/models/diarization/progress"): self.json_response(
                {"status": "done"}),
            ("POST", "/api/models/diarization/download"): self.json_response(
                {"ok": True, "started": True}),
        })
        self.run_json(["models", "status"])
        self.run_json(["models", "progress"])
        payload, _, _ = self.run_json(
            ["models", "download", "--consent", "--yes"])
        self.assertTrue(payload["data"]["started"])
        self.assertEqual(json.loads(self.last_request()["body"].decode("utf-8")),
                         {"consent_accepted": True})

    def test_models_local_download_progress_and_cancel(self):
        self.route({
            ("GET", "/api/models/local/progress"): self.json_response(
                {"status": "running", "percent": 45.0,
                 "downloaded_bytes": 729_000_000,
                 "total_bytes": 1_620_000_000}),
            ("POST", "/api/models/local/download"): self.json_response(
                {"ok": True, "started": True}),
            ("POST", "/api/models/local/cancel"): self.json_response(
                {"ok": True, "cancelled": True}),
        })
        payload, _, _ = self.run_json(["models", "local-progress"])
        self.assertEqual(payload["data"]["percent"], 45.0)
        payload, _, _ = self.run_json(["models", "local-cancel"])
        self.assertTrue(payload["data"]["cancelled"])

        self.requests.clear()
        code, out, err = self.run_cli(["models", "local-download"])
        self.assertEqual(code, 5, err)
        self.assertEqual(out, "")
        self.assertEqual(self.requests, [], "缺 --yes 时不得发出任何请求")
        self.assertIn("--yes", json.loads(err)["error"])

        payload, _, _ = self.run_json(["models", "local-download", "--yes"])
        self.assertTrue(payload["data"]["started"])
        request = self.last_request()
        self.assertEqual((request["method"], request["path"]),
                         ("POST", "/api/models/local/download"))

    def test_wizard_status_and_reopen(self):
        self.route({
            ("GET", "/api/system/setup-wizard"): self.json_response(
                {"completed": False}),
            ("POST", "/api/system/setup-wizard/reopen"): self.json_response(
                {"ok": True}),
        })
        payload, _, _ = self.run_json(["setup-wizard", "status"])
        self.assertFalse(payload["data"]["completed"])
        payload, _, _ = self.run_json(["setup-wizard", "reopen"])
        self.assertTrue(payload["data"]["ok"])

    def test_settings_helpers(self):
        self.route({
            ("GET", "/api/providers"): self.json_response({"providers": []}),
            ("GET", "/api/search-providers"): self.json_response({"providers": []}),
            ("GET", "/api/summary-templates"): self.json_response({"templates": []}),
            ("POST", "/api/settings/extension-token"): self.json_response(
                {"token": "pair-code"}),
        })
        self.run_json(["settings", "providers"])
        self.run_json(["settings", "search-providers"])
        self.run_json(["settings", "templates"])
        payload, _, _ = self.run_json(["settings", "extension-token"])
        self.assertEqual(payload["data"]["token"], "pair-code")

    def test_settings_test_commands(self):
        paths = (
            "/api/settings/test", "/api/settings/test-search",
            "/api/settings/test-asr", "/api/settings/test-vision",
            "/api/settings/models",
        )
        self.route({("POST", path): self.json_response({"ok": True})
                    for path in paths})
        self.run_json(["settings", "test", "--yes-cost"])
        self.assertEqual(json.loads(self.last_request()["body"].decode("utf-8")),
                         {"values": {}})
        self.run_json(["settings", "test-search", "--json",
                       '{"search_provider": "deepseek"}', "--yes-cost"])
        self.assertEqual(json.loads(self.last_request()["body"].decode("utf-8")),
                         {"values": {"search_provider": "deepseek"}})
        for name in ("test-asr", "test-vision"):
            payload, _, _ = self.run_json(["settings", name, "--yes-cost"])
            self.assertTrue(payload["data"]["ok"])
        payload, _, _ = self.run_json(["settings", "models"])
        self.assertTrue(payload["data"]["ok"])

    def test_api_output_and_header(self):
        self.route({("POST", "/api/parse"): (
            200, {"Content-Type": "application/json"}, b'{"ok": true}')})
        target = os.path.join(self.tmp, "api.out")
        payload, _, _ = self.run_json([
            "api", "POST", "/api/parse", "--json", '{"url": "https://e.com"}',
            "--header", "Origin: chrome-extension://abc", "-o", target])
        self.assertEqual(payload["data"]["bytes"], 12)
        with open(target, "rb") as file:
            self.assertEqual(file.read(), b'{"ok": true}')
        self.assertEqual(self.last_request()["headers"].get("origin"),
                         "chrome-extension://abc")

    def test_success_output_redacts_token(self):
        self.route({("GET", "/api/leak"): self.json_response(
            {"token": "tok-secret", "nested": ["tok-secret"]})})
        payload, out, _ = self.run_json(
            ["api", "GET", "/api/leak"],
            env=self.env(AIVIDEO_APP_TOKEN="tok-secret"))
        self.assertNotIn("tok-secret", out)
        self.assertEqual(payload["data"]["token"], "***")

    def test_version(self):
        code, out, _ = self.run_cli(["--version"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["data"]["name"], "aivideo-cli")

    def test_unknown_command_is_usage_error(self):
        code, out, err = self.run_cli(["does-not-exist"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertFalse(json.loads(err)["ok"])

    def test_terms_file_input(self):
        self.route({("PUT", "/api/terms"): self.json_response({"ok": True})})
        path = os.path.join(self.tmp, "terms.txt")
        with open(path, "w", encoding="utf-8") as file:
            file.write("甲\n\n乙\n")
        self.run_json(["terms", "set", "--file", path, "--yes"])
        self.assertEqual(json.loads(self.last_request()["body"].decode("utf-8")),
                         {"terms": ["甲", "乙"]})

    def test_upload_missing_file_is_clean_error(self):
        code, out, err = self.run_cli([
            "upload", os.path.join(self.tmp, "missing.bin")])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertIn("上传文件", payload["error"])
        self.assertNotIn("内部错误", payload["error"])

    def test_explicit_base_url_trailing_slash(self):
        self.route({("GET", "/api/videos"): self.json_response({"items": []})})
        code, out, err = self.run_cli(
            ["--base-url", self.base_url + "/", "videos", "list"],
            env=self.env())
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["ok"])

    def test_destructive_commands_require_yes(self):
        cases = (
            ["videos", "delete", "abcdef123456"],
            ["videos", "reprocess", "abcdef123456"],
            ["videos", "continue", "abcdef123456"],
            ["videos", "qa", "clear", "abcdef123456"],
            ["videos", "clear", "abcdef123456"],
            ["videos", "speaker", "clear", "abcdef123456", "S1"],
            ["storage", "cleanup"],
            ["settings", "set", "--set", "ui_theme=dark"],
            ["terms", "set", "--term", "A"],
            ["terms", "add", "--term", "A"],
            ["models", "download"],
            ["models", "download", "--consent"],
            ["stop"],
            ["stop", "--reason", "maintenance"],
        )
        for argv in cases:
            with self.subTest(argv=argv):
                self.requests.clear()
                self.assert_blocked(argv, "--yes")

    def test_paid_commands_require_yes_cost(self):
        cases = (
            ["videos", "summarize", "abcdef123456"],
            ["videos", "summarize", "abcdef123456", "--stream"],
            ["videos", "qa", "ask", "abcdef123456", "问题"],
            ["videos", "qa", "ask", "abcdef123456", "问题", "--stream"],
            ["videos", "ask", "abcdef123456", "问题"],
            ["videos", "ask", "abcdef123456", "问题", "--stream"],
            ["videos", "translate", "run", "abcdef123456"],
            ["videos", "entity-links", "refresh", "abcdef123456"],
            ["settings", "test"],
            ["settings", "test-search"],
            ["settings", "test-asr"],
            ["settings", "test-vision"],
        )
        for argv in cases:
            with self.subTest(argv=argv):
                self.requests.clear()
                self.assert_blocked(argv, "--yes-cost")

    def test_models_download_requires_yes_after_consent(self):
        self.assert_blocked(["models", "download", "--consent"], "--yes")

    def test_videos_add_dry_run_uses_parse_preview(self):
        self.route({("POST", "/api/parse"): self.json_response(
            {"title": "预览标题", "source": "https://example.com/v"})})
        payload, _, _ = self.run_json(
            ["videos", "add", "https://example.com/v"])
        data = payload["data"]
        self.assertTrue(data["dry_run"])
        self.assertTrue(data["requires_yes"])
        self.assertIn("--yes", data["warning"])
        self.assertIn("auto_summarize_enabled", data["warning"])
        self.assertEqual(len(self.requests_for("POST", "/api/parse")), 1)
        self.assertEqual(self.requests_for("POST", "/api/videos"), [])

    def test_videos_add_with_yes_submits_and_checks_pending(self):
        self.route({
            ("POST", "/api/videos"): self.json_response(
                {"id": "abcdef123456", "title": "t"}),
            ("GET", "/api/videos/abcdef123456/timeline"):
                self.json_response({"video": {"status": "pending"}}),
        })
        payload, _, _ = self.run_json(
            ["videos", "add", "https://example.com/v", "--yes"])
        self.assertEqual(payload["data"]["id"], "abcdef123456")
        self.assertEqual(len(self.requests_for("POST", "/api/videos")), 1)
        self.assertEqual(
            len(self.requests_for("GET", "/api/videos/abcdef123456/timeline")), 1)

    def test_videos_add_timeline_lookup_failure_is_ignored(self):
        self.route({("POST", "/api/videos"): self.json_response(
            {"id": "abcdef123456", "title": "t"})})
        payload, _, _ = self.run_json(
            ["videos", "add", "https://example.com/v", "--yes"])
        self.assertEqual(payload["data"]["id"], "abcdef123456")

    def test_videos_batch_dry_run_parses_each_url(self):
        def parse_preview(_query, _headers, body):
            url = json.loads(body.decode("utf-8"))["url"]
            return self.json_response({"title": "预览：" + url,
                                       "source": url})
        self.route({("POST", "/api/parse"): parse_preview})
        urls = os.path.join(self.tmp, "dry-run-urls.txt")
        with open(urls, "w", encoding="utf-8") as file:
            file.write("https://example.com/a\nhttps://example.com/b\n")
        payload, _, _ = self.run_json([
            "videos", "batch", "--file", urls])
        data = payload["data"]
        self.assertTrue(data["dry_run"])
        self.assertEqual(data["count"], 2)
        self.assertIn("auto_summarize_enabled", data["warning"])
        self.assertEqual(len(self.requests_for("POST", "/api/parse")), 2)
        self.assertEqual(self.requests_for("POST", "/api/videos/batch"), [])

    def test_upload_dry_run_makes_no_request(self):
        source = os.path.join(self.tmp, "dry.bin")
        with open(source, "wb") as file:
            file.write(b"x" * 128)
        payload, _, _ = self.run_json(["upload", source])
        data = payload["data"]
        self.assertTrue(data["dry_run"])
        self.assertTrue(data["requires_yes"])
        self.assertEqual(data["bytes"], 128)
        self.assertEqual(self.requests, [])

    def test_upload_with_yes_uploads(self):
        self.route({("POST", "/api/uploads"): self.json_response(
            {"ok": True, "path": "C:/work/imports/dry.bin"})})
        source = os.path.join(self.tmp, "dry.bin")
        with open(source, "wb") as file:
            file.write(b"payload")
        payload, _, _ = self.run_json(["upload", source, "--yes"])
        self.assertTrue(payload["data"]["ok"])
        self.assertEqual(len(self.requests_for("POST", "/api/uploads")), 1)

    def test_awaiting_confirm_from_add_response(self):
        self.route({("POST", "/api/videos"): self.json_response(
            {"id": "abcdef123456", "title": "t",
             "status": "awaiting_confirm"})})
        code, out, err = self.run_cli(
            ["videos", "add", "https://example.com/v", "--yes"])
        self.assertEqual(code, 4)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["exit_code"], 4)
        self.assertIn("视频超长", payload["error"])
        self.assertIn("videos continue abcdef123456 --yes", payload["error"])
        self.assertEqual(self.requests_for("GET", "/api/videos/abcdef123456/timeline"), [])

    def test_awaiting_confirm_from_timeline_lookup(self):
        self.route({
            ("POST", "/api/videos"): self.json_response(
                {"id": "abcdef123456", "title": "t"}),
            ("GET", "/api/videos/abcdef123456/timeline"):
                self.json_response({"video": {"status": "awaiting_confirm"}}),
        })
        code, _, err = self.run_cli(
            ["videos", "add", "https://example.com/v", "--yes"])
        self.assertEqual(code, 4)
        self.assertIn("videos continue abcdef123456 --yes", err)

    def test_awaiting_confirm_from_continue_response(self):
        self.route({("POST", "/api/videos/abcdef123456/continue"):
                    self.json_response({"ok": True,
                                        "status": "awaiting_confirm"})})
        code, out, err = self.run_cli(
            ["videos", "continue", "abcdef123456", "--yes"])
        self.assertEqual(code, 4)
        self.assertEqual(out, "")
        self.assertIn("videos continue abcdef123456 --yes", err)

    def test_awaiting_confirm_from_batch_response(self):
        self.route({("POST", "/api/videos/batch"): self.json_response({
            "items": [{"id": "abcdef123456", "ok": True,
                       "status": "awaiting_confirm"}],
            "created": 1, "reused": 0, "errors": []})})
        code, out, err = self.run_cli([
            "videos", "batch", "https://example.com/v", "--yes"])
        self.assertEqual(code, 4)
        self.assertEqual(out, "")
        self.assertIn("videos continue abcdef123456 --yes", err)

    def test_awaiting_confirm_from_batch_list_lookup(self):
        self.route({
            ("POST", "/api/videos/batch"): self.json_response({
                "items": [{"id": "abcdef123456", "ok": True}],
                "created": 1, "reused": 0, "errors": []}),
            ("GET", "/api/videos"): self.json_response({
                "items": [{"id": "abcdef123456", "status": "awaiting_confirm"}],
                "queue": 0}),
        })
        code, _, err = self.run_cli([
            "videos", "batch", "https://example.com/v", "--yes"])
        self.assertEqual(code, 4)
        self.assertIn("videos continue abcdef123456 --yes", err)
        self.assertEqual(len(self.requests_for("GET", "/api/videos")), 1)

    def test_batch_pending_does_not_trigger_awaiting_exit(self):
        self.route({
            ("POST", "/api/videos/batch"): self.json_response({
                "items": [{"id": "abcdef123456", "ok": True}],
                "created": 1, "reused": 0, "errors": []}),
            ("GET", "/api/videos"): self.json_response({
                "items": [{"id": "abcdef123456", "status": "pending"}],
                "queue": 1}),
        })
        payload, _, _ = self.run_json([
            "videos", "batch", "https://example.com/v", "--yes"])
        self.assertEqual(payload["data"]["created"], 1)

    def test_help_documents_confirmation_flags(self):
        text = cli.build_parser().format_help()
        self.assertIn("--yes", text)
        self.assertIn("--yes-cost", text)
        self.assertIn("dry-run", text.lower())
        self.assertIn("退出码 4", text)

    def test_settings_models_has_no_cost_gate(self):
        self.route({("POST", "/api/settings/models"): self.json_response(
            {"ok": True, "models": []})})
        payload, _, _ = self.run_json(["settings", "models"])
        self.assertTrue(payload["data"]["ok"])

    def test_stop_with_yes_posts_shutdown(self):
        self.route({("POST", "/api/system/shutdown"): self.json_response(
            {"ok": True})})
        payload, _, _ = self.run_json(["stop", "--yes"])
        self.assertEqual(payload, {"ok": True, "data": {"ok": True}})
        request = self.last_request()
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["path"], "/api/system/shutdown")
        self.assertEqual(json.loads(request["body"].decode("utf-8")),
                         {"reason": "cli"})

    def test_stop_forwards_custom_reason(self):
        self.route({("POST", "/api/system/shutdown"): self.json_response(
            {"ok": True})})
        payload, _, _ = self.run_json(
            ["stop", "--yes", "--reason", "agent-request"])
        self.assertTrue(payload["ok"])
        self.assertEqual(json.loads(self.last_request()["body"].decode("utf-8")),
                         {"reason": "agent-request"})

    def test_stop_http_error_maps_to_exit_one(self):
        self.route({("POST", "/api/system/shutdown"): self.json_response(
            {"detail": "服务拒绝停机"}, status=500)})
        code, out, err = self.run_cli(["stop", "--yes"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(json.loads(err)["status"], 500)

    def test_stop_help_mentions_whole_service(self):
        help_text = cli.build_parser().format_help()
        self.assertIn("停止整个服务", help_text)

    def _skill_source(self, files=None):
        root = os.path.join(self.tmp, "pkg", "skill", "aivideo-studio")
        os.makedirs(os.path.join(root, "references"), exist_ok=True)
        for name, text in (files or {"SKILL.md": "# skill",
                                     "references/commands.md": "# commands"}).items():
            path = os.path.join(root, *name.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as file:
                file.write(text)
        return root

    def _skill_env(self):
        return self.env(USERPROFILE=os.path.join(self.tmp, "home"),
                        HOME=os.path.join(self.tmp, "home"))

    def _install_skill(self, source, argv, env=None):
        with mock.patch.object(cli_client, "skill_source_dirs",
                               return_value=[source]):
            return self.run_cli(argv, env=env or self._skill_env())

    def test_skill_install_copies_tree_to_dest(self):
        source = self._skill_source()
        dest = os.path.join(self.tmp, "agents", "aivideo-studio")
        code, out, err = self._install_skill(
            source, ["skill-install", "--dest", dest])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["data"], {"installed": os.path.abspath(dest),
                                           "files": 2})
        with open(os.path.join(dest, "references", "commands.md"),
                  encoding="utf-8") as file:
            self.assertEqual(file.read(), "# commands")
        self.assertEqual(self.requests, [], "安装技能是本地操作，不应访问服务")

    def test_skill_install_is_idempotent_when_contents_match(self):
        source = self._skill_source()
        dest = os.path.join(self.tmp, "agents", "aivideo-studio")
        first = self._install_skill(source, ["skill-install", "--dest", dest])
        self.assertEqual(first[0], 0, first[2])
        second = self._install_skill(source, ["skill-install", "--dest", dest])
        self.assertEqual(second[0], 0, second[2])
        self.assertEqual(json.loads(second[1])["data"]["files"], 2)

    def test_skill_install_requires_yes_when_target_differs(self):
        source = self._skill_source()
        dest = os.path.join(self.tmp, "agents", "aivideo-studio")
        self.assertEqual(
            self._install_skill(source, ["skill-install", "--dest", dest])[0], 0)
        self._skill_source({"SKILL.md": "# skill v2",
                            "references/commands.md": "# commands v2",
                            "references/api.md": "# api"})
        code, out, err = self._install_skill(
            source, ["skill-install", "--dest", dest])
        self.assertEqual(code, 5, err)
        self.assertEqual(out, "")
        self.assertIn("--yes", json.loads(err)["error"])
        with open(os.path.join(dest, "SKILL.md"), encoding="utf-8") as file:
            self.assertEqual(file.read(), "# skill", "未确认时不得覆盖")

        code, out, err = self._install_skill(
            source, ["skill-install", "--dest", dest, "--yes"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["data"]["files"], 3)
        with open(os.path.join(dest, "SKILL.md"), encoding="utf-8") as file:
            self.assertEqual(file.read(), "# skill v2")

    def test_skill_install_overwrite_removes_stale_files(self):
        source = self._skill_source()
        dest = os.path.join(self.tmp, "agents", "aivideo-studio")
        self.assertEqual(
            self._install_skill(source, ["skill-install", "--dest", dest])[0], 0)
        os.remove(os.path.join(source, "references", "commands.md"))
        with open(os.path.join(source, "SKILL.md"), "w", encoding="utf-8") as file:
            file.write("# skill v2")
        code, _, err = self._install_skill(
            source, ["skill-install", "--dest", dest, "--yes"])
        self.assertEqual(code, 0, err)
        self.assertFalse(os.path.exists(
            os.path.join(dest, "references", "commands.md")))

    def test_skill_install_defaults_to_user_skill_dir(self):
        source = self._skill_source()
        env = self._skill_env()
        code, out, err = self._install_skill(source, ["skill-install"], env=env)
        self.assertEqual(code, 0, err)
        expected = os.path.join(self.tmp, "home", ".agents", "skills",
                                "aivideo-studio")
        self.assertEqual(json.loads(out)["data"]["installed"],
                         os.path.abspath(expected))
        self.assertTrue(os.path.isfile(os.path.join(expected, "SKILL.md")))

    def test_skill_install_into_empty_target_needs_no_confirmation(self):
        source = self._skill_source()
        dest = os.path.join(self.tmp, "agents", "aivideo-studio")
        os.makedirs(dest)
        code, out, err = self._install_skill(
            source, ["skill-install", "--dest", dest])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["data"]["files"], 2)

    def test_skill_install_missing_source_is_clean_error(self):
        with mock.patch.object(cli_client, "skill_source_dirs",
                               return_value=[os.path.join(self.tmp, "missing")]):
            code, out, err = self.run_cli(
                ["skill-install", "--dest", os.path.join(self.tmp, "dest")],
                env=self._skill_env())
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertFalse(payload["ok"])
        self.assertNotIn("内部错误", payload["error"])

    def test_skill_install_rejects_file_target(self):
        source = self._skill_source()
        target = os.path.join(self.tmp, "not-a-dir")
        with open(target, "w", encoding="utf-8") as file:
            file.write("x")
        code, _, err = self._install_skill(
            source, ["skill-install", "--dest", target, "--yes"])
        self.assertEqual(code, 1)
        self.assertNotIn("内部错误", json.loads(err)["error"])


class TranslateRunPollingTests(ServerCase):
    """translate run 适配后端异步作业：POST 快照 + GET 轮询直到终态。"""

    VID = "abcdef123456"
    ARGV = ["videos", "translate", "run", VID, "--target", "zh",
            "--yes-cost"]

    def setUp(self):
        super().setUp()
        self.posts = 0
        self.gets = 0

    def snapshot(self, translating=False, done=0, total=3, items=None,
                 error=None, progress=True):
        return {
            "detected": "en", "target": "zh", "needed": True,
            "target_name": "中文", "items": items or {},
            "translating": translating,
            "progress": ({"done": done, "total": total}
                         if progress else None),
            "error": error,
        }

    def route_translate(self, post_payload, get_payloads):
        payloads = list(get_payloads)
        path = "/api/videos/%s/translate" % self.VID

        def responder(method, request_path, query, headers, body):
            if request_path != path:
                return self.json_response({"detail": "not found"}, status=404)
            if method == "POST":
                self.posts += 1
                return self.json_response(post_payload)
            if method == "GET":
                self.gets += 1
                index = min(self.gets - 1, len(payloads) - 1)
                payload = payloads[index]
                return self.json_response(
                    payload() if callable(payload) else payload)
            return self.json_response({"detail": "not found"}, status=404)

        self.responder = responder

    @contextmanager
    def fake_clock(self):
        state = {"now": 0.0}

        def monotonic():
            return state["now"]

        def sleep(seconds):
            state["now"] += float(seconds)

        with mock.patch.object(cli, "_monotonic", monotonic), \
                mock.patch.object(cli, "_sleep", sleep):
            yield state

    def last_error(self, err):
        lines = [line for line in err.splitlines() if line.strip()]
        self.assertTrue(lines, "stderr 为空")
        return json.loads(lines[-1])

    def test_immediate_terminal_snapshot_skips_polling(self):
        self.route_translate(self.snapshot(items={"0": "你好"}), [])
        code, out, err = self.run_cli(self.ARGV)
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["data"]["items"], {"0": "你好"})
        self.assertEqual(self.gets, 0, "终态快照不应再发 GET")
        self.assertNotIn("翻译中", err)

    def test_polls_until_terminal_and_writes_progress_to_stderr(self):
        self.route_translate(
            self.snapshot(translating=True, done=0, total=3),
            [self.snapshot(translating=True, done=1, total=3),
             self.snapshot(translating=True, done=2, total=3),
             self.snapshot(translating=False, done=3, total=3,
                           items={"0": "一", "1": "二"})])
        with self.fake_clock():
            code, out, err = self.run_cli(self.ARGV)
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["data"]["items"], {"0": "一", "1": "二"})
        self.assertEqual(self.gets, 3)
        lines = [line for line in err.splitlines() if line.strip()]
        self.assertEqual(lines, ["翻译中 0/3 段", "翻译中 1/3 段",
                                 "翻译中 2/3 段", "翻译中 3/3 段"])
        for request in self.requests_for_translate():
            if request["method"] == "GET":
                self.assertEqual(request["query"].get("target"), ["zh"])
        self.assertEqual(
            json.loads(self.requests[0]["body"].decode("utf-8")),
            {"target": "zh", "force": False})

    def requests_for_translate(self):
        path = "/api/videos/%s/translate" % self.VID
        return [item for item in self.requests if item["path"] == path]

    def test_terminal_error_exits_one_with_message(self):
        self.route_translate(
            self.snapshot(translating=True, done=0, total=2),
            [self.snapshot(translating=False, done=1, total=2,
                           error="翻译过程中出错：配额不足")])
        with self.fake_clock():
            code, out, err = self.run_cli(self.ARGV)
        self.assertEqual(code, 1)
        self.assertEqual(out, "", "失败时不应写 stdout")
        payload = self.last_error(err)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"], "翻译过程中出错：配额不足")
        self.assertEqual(payload["exit_code"], 1)

    def test_post_terminal_error_fails_without_polling(self):
        self.route_translate(
            self.snapshot(error="模型没有返回有效译文"), [])
        code, out, err = self.run_cli(self.ARGV)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(self.gets, 0)
        self.assertEqual(self.last_error(err)["error"], "模型没有返回有效译文")

    def test_timeout_exits_one_and_mentions_background_job(self):
        self.route_translate(
            self.snapshot(translating=True, done=0, total=5),
            [self.snapshot(translating=True, done=0, total=5)])
        with mock.patch.object(cli, "TRANSLATE_WAIT_TIMEOUT", 10.0), \
                self.fake_clock():
            code, out, err = self.run_cli(self.ARGV)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        payload = self.last_error(err)
        self.assertIn("超时", payload["error"])
        self.assertIn("后台", payload["error"])
        self.assertIn("videos translate get", payload["error"])
        self.assertEqual(payload["exit_code"], 1)
        self.assertGreaterEqual(self.gets, 1)

    def test_explicit_timeout_flag_caps_total_wait(self):
        self.route_translate(
            self.snapshot(translating=True, done=0, total=5),
            [self.snapshot(translating=True, done=0, total=5)])
        with self.fake_clock():
            code, out, err = self.run_cli([*self.ARGV, "--timeout", "5"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        payload = self.last_error(err)
        self.assertIn("5 秒", payload["error"])
        self.assertLess(self.gets, 5)

    def test_zero_timeout_waits_until_terminal(self):
        self.route_translate(
            self.snapshot(translating=True, done=0, total=2),
            [self.snapshot(translating=True, done=1, total=2),
             self.snapshot(translating=False, done=2, total=2,
                           items={"0": "完成"})])
        with self.fake_clock():
            code, out, err = self.run_cli([*self.ARGV, "--timeout", "0"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["data"]["items"], {"0": "完成"})
        self.assertEqual(self.gets, 2)

    def test_interrupt_during_polling_exits_130(self):
        self.route_translate(
            self.snapshot(translating=True, done=0, total=2), [])
        with mock.patch.object(cli, "_sleep",
                               side_effect=KeyboardInterrupt):
            code, out, err = self.run_cli(self.ARGV)
        self.assertEqual(code, 130)
        self.assertEqual(out, "")
        self.assertEqual(self.gets, 0)
        self.assertEqual(self.last_error(err)["exit_code"], 130)

    def test_requires_yes_cost_before_any_request(self):
        code, out, err = self.run_cli(
            ["videos", "translate", "run", self.VID])
        self.assertEqual(code, 5)
        self.assertEqual(out, "")
        self.assertEqual(self.requests, [])
        self.assertIn("--yes-cost", json.loads(err)["error"])


class SkillDiscoveryTests(unittest.TestCase):
    def tmp_root(self):
        directory = tempfile.mkdtemp(prefix="aivideo_skill_")
        self.addCleanup(shutil.rmtree, directory, True)
        return directory

    def test_source_mode_uses_repo_skill_dir(self):
        repo = self.tmp_root()
        self.assertEqual(
            cli_client.skill_source_dirs(frozen=False, repo_root=repo),
            [os.path.join(os.path.abspath(repo), "skill", "aivideo-studio")])

    def test_frozen_mode_uses_directory_next_to_exe(self):
        exe_dir = self.tmp_root()
        exe = os.path.join(exe_dir, "AIVideoStudio.exe")
        candidates = cli_client.skill_source_dirs(
            frozen=True, executable=exe)
        self.assertEqual(candidates[0],
                         os.path.join(os.path.abspath(exe_dir), "skill",
                                      "aivideo-studio"))

    def test_default_skill_dir_follows_userprofile(self):
        home = self.tmp_root()
        self.assertEqual(
            cli_client.default_skill_dir(env={"USERPROFILE": home}),
            os.path.join(os.path.abspath(home), ".agents", "skills",
                         "aivideo-studio"))

    def test_real_repo_skill_is_discoverable_in_source_mode(self):
        found = [path for path in cli_client.skill_source_dirs(frozen=False)
                 if os.path.isfile(os.path.join(path, "SKILL.md"))]
        self.assertEqual(len(found), 1)


DOC_DIR = os.path.join(ROOT, "skill", "aivideo-studio")
DOC_FILES = ("SKILL.md", "references/commands.md", "references/api.md")
DOC_EXTERNAL = "references/external-clis.md"


def _doc_text(rel):
    with open(os.path.join(DOC_DIR, *rel.split("/")), encoding="utf-8") as file:
        return file.read()


def _subparsers(parser):
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action.choices
    return {}


def _resolve_parser(parser, words):
    node = parser
    chain = [parser]
    for word in words:
        choices = _subparsers(node)
        if word not in choices:
            raise KeyError(word)
        node = choices[word]
        chain.append(node)
    return node, chain


def _action(parser, flag):
    for action in parser._actions:
        if flag in action.option_strings:
            return action
    raise AssertionError("未找到参数 %s" % flag)


def _chain_options(chain):
    options = set()
    for parser in chain:
        for action in parser._actions:
            options.update(action.option_strings)
    return options


def _flag_value_map(parser):
    mapping = {}
    stack = [parser]
    seen = set()
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        for action in node._actions:
            if isinstance(action, argparse._SubParsersAction):
                stack.extend(action.choices.values())
                continue
            for option in action.option_strings:
                mapping.setdefault(option, action.nargs != 0)
    return mapping


def _doc_commands(text):
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("aivideo-cli "):
            continue
        tokens = line.split()[1:]
        if "#" in tokens:
            tokens = tokens[:tokens.index("#")]
        yield tokens


def _doc_command_flags(parser, tokens):
    takes = _flag_value_map(parser)
    node = parser
    chain = [parser]
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.startswith("-") and token != "-":
            base = token.split("=", 1)[0]
            has_value = takes.get(base, False) and "=" not in token
            index += 2 if has_value else 1
            continue
        choices = _subparsers(node)
        if token in choices:
            node = choices[token]
            chain.append(node)
            index += 1
            continue
        break
    flags = [token for token in tokens
             if token.startswith("--") or re.match(r"^-[A-Za-z]$", token)]
    return chain, flags


class HelpTextTests(ServerCase):
    def test_yes_help_says_dry_run_exit_zero(self):
        parser = cli.build_parser()
        for path in (("upload",), ("videos", "add"), ("videos", "batch")):
            with self.subTest(path=path):
                leaf, _ = _resolve_parser(parser, path)
                help_text = _action(leaf, "--yes").help
                self.assertIn("dry-run", help_text)
                self.assertIn("退出码 0", help_text)
                self.assertNotIn("缺少时退出码 5", help_text)

    def test_ocr_help_says_global_switching(self):
        leaf, _ = _resolve_parser(cli.build_parser(), ("videos", "ocr"))
        help_text = leaf.format_help()
        self.assertIn("全局", help_text)
        self.assertIn("画面文字（OCR）", help_text)
        self.assertNotIn("任务字幕", help_text)

    def test_watch_since_help_matches_server_inclusive_semantics(self):
        leaf, _ = _resolve_parser(cli.build_parser(), ("videos", "watch"))
        help_text = _action(leaf, "--since").help
        self.assertIn("idx+1", help_text)
        self.assertIn("idx>=", help_text)

    def test_douyin_help_states_readonly_edge_boundary(self):
        parser = cli.build_parser()
        group, _ = _resolve_parser(parser, ("douyin",))
        group_help = group.format_help()
        self.assertIn("只读", group_help)
        self.assertIn("Edge", group_help)
        works, _ = _resolve_parser(parser, ("douyin", "works"))
        self.assertIn("只读", works.format_help())
        self.assertIn("不创建任务", works.format_help())

    def test_douyin_login_help_documents_qr_and_polling(self):
        parser = cli.build_parser()
        begin, _ = _resolve_parser(parser, ("douyin", "login-begin"))
        begin_help = begin.format_help()
        self.assertIn("qr_image_path", begin_help)
        self.assertIn("扫码", begin_help)
        complete, _ = _resolve_parser(parser, ("douyin", "login-complete"))
        complete_help = complete.format_help()
        self.assertIn("retry_after_seconds", complete_help)
        self.assertIn("pending", complete_help)

    def test_douyin_works_help_documents_max_time_units(self):
        works, _ = _resolve_parser(cli.build_parser(), ("douyin", "works"))
        help_text = _action(works, "--max-time").help
        self.assertIn("next_max_time", help_text)
        self.assertIn("毫秒", help_text)
        self.assertIn("微秒", help_text)

    def test_bili_help_states_external_tool_readonly_boundary(self):
        parser = cli.build_parser()
        group, _ = _resolve_parser(parser, ("bili",))
        group_help = group.format_help()
        for token in ("只读", "外部", "winget", "QwerProg.bili-tools",
                      "bit auth login"):
            with self.subTest(token=token):
                self.assertIn(token, group_help)
        fav = _resolve_parser(parser, ("bili", "fav"))[0]
        self.assertIn("--media-id", fav.format_help())
        self.assertIn("--page", fav.format_help())
        history = _resolve_parser(parser, ("bili", "history"))[0]
        self.assertIn("1-100", _action(history, "--limit").help)
        resolve = _resolve_parser(parser, ("bili", "resolve"))[0]
        self.assertIn("b23.tv", resolve.format_help())

    def test_bili_exposes_only_readonly_actions_and_logout(self):
        parser = cli.build_parser()
        group, _ = _resolve_parser(parser, ("bili",))
        self.assertEqual(set(_subparsers(group)),
                         {"status", "folders", "fav", "history", "later",
                          "resolve", "logout"})
        for forbidden in ("add", "remove", "like", "coin", "upload",
                          "login", "delete"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, _subparsers(group))

    def test_logout_help_states_account_switch_boundary(self):
        parser = cli.build_parser()
        douyin, _ = _resolve_parser(parser, ("douyin", "logout"))
        douyin_help = douyin.format_help()
        self.assertIn("--yes", douyin_help)
        self.assertIn("凭据", douyin_help)
        self.assertIn("扫码", douyin_help)
        bili, _ = _resolve_parser(parser, ("bili", "logout"))
        bili_help = bili.format_help()
        self.assertIn("--yes", bili_help)
        self.assertIn("凭据", bili_help)
        self.assertIn("外部", bili_help)

    def test_system_cli_updates_help_is_readonly(self):
        parser = cli.build_parser()
        group, _ = _resolve_parser(parser, ("system",))
        self.assertIn("只读", group.format_help())
        leaf, _ = _resolve_parser(parser, ("system", "cli-updates"))
        help_text = leaf.format_help()
        self.assertIn("GET /api/system/cli-updates", help_text)
        self.assertIn("只读", help_text)
        self.assertNotIn("--yes", help_text)
        for forbidden in ("install", "upgrade", "logout"):
            self.assertNotIn(forbidden, _subparsers(group))

    def test_root_help_describes_remote_base_url_without_token(self):
        help_text = cli.build_parser().format_help()
        self.assertIn("默认访问本机", help_text)
        self.assertIn("不向非回环地址发送令牌", help_text)
        self.assertNotIn("只访问本机服务", help_text)

    def test_root_help_documents_interrupt_exit_code(self):
        self.assertEqual(cli.EXIT_INTERRUPTED, 130)
        self.assertIn("130", cli.build_parser().format_help())

    def test_keyboard_interrupt_returns_130_and_payload_130(self):
        with mock.patch.object(cli, "cmd_health", side_effect=KeyboardInterrupt):
            code, out, err = self.run_cli(["health"])
        self.assertEqual(code, 130)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["exit_code"], 130)
        self.assertIn("已中断", payload["error"])

    def test_version_only_supported_at_top_level(self):
        code, out, err = self.run_cli(["videos", "list", "--version"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertFalse(json.loads(err)["ok"])

    def test_version_uses_ok_data_envelope(self):
        code, out, _ = self.run_cli(["--version"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {
            "ok": True,
            "data": {"name": "aivideo-cli", "version": cli.VERSION},
        })


class DocConsistencyTests(unittest.TestCase):
    def test_doc_commands_and_flags_match_argparse(self):
        parser = cli.build_parser()
        for rel in DOC_FILES:
            for tokens in _doc_commands(_doc_text(rel)):
                chain, flags = _doc_command_flags(parser, tokens)
                allowed = _chain_options(chain)
                for flag in flags:
                    with self.subTest(doc=rel, command=tokens, flag=flag):
                        self.assertIn(flag, allowed)

    def test_json_examples_are_parseable(self):
        blocks = 0
        for rel in DOC_FILES:
            text = _doc_text(rel)
            for match in re.finditer(r"```json\n(.*?)```", text, re.S):
                blocks += 1
                with self.subTest(doc=rel, offset=match.start()):
                    json.loads(match.group(1))
        self.assertGreaterEqual(blocks, 20)

    def test_text_block_json_lines_are_parseable(self):
        lines = 0
        for rel in DOC_FILES:
            text = _doc_text(rel)
            for block in re.findall(r"```text\n(.*?)```", text, re.S):
                for line in block.splitlines():
                    line = line.strip()
                    if not line.startswith("{"):
                        continue
                    lines += 1
                    with self.subTest(doc=rel, line=line[:80]):
                        json.loads(line)
        self.assertGreaterEqual(lines, 5)

    def test_docs_do_not_hardcode_workspace_path(self):
        for rel in DOC_FILES:
            self.assertNotIn("D:\\AI-video", _doc_text(rel), rel)

    def test_docs_use_repo_placeholder_and_paths_exist(self):
        skill = _doc_text("SKILL.md")
        self.assertIn("<仓库根>", skill)
        self.assertIn("<仓库根>", _doc_text("references/commands.md"))
        for rel in ("packaging/aivideo_cli.py", "packaging/cli_client.py",
                    "run_server.py"):
            self.assertTrue(os.path.isfile(
                os.path.join(ROOT, *rel.split("/"))), rel)
        self.assertTrue(os.path.isdir(DOC_DIR))
        self.assertTrue(os.path.isfile(os.path.join(DOC_DIR, "SKILL.md")))
        for rel in DOC_FILES:
            self.assertTrue(os.path.isfile(
                os.path.join(DOC_DIR, *rel.split("/"))), rel)
        for target in re.findall(r"\]\(([^)]+)\)", skill):
            self.assertTrue(os.path.isfile(
                os.path.join(DOC_DIR, *target.split("/"))), target)

    def test_docs_explain_version_envelope_and_top_level_only(self):
        text = _doc_text("references/commands.md")
        self.assertIn('{"ok": true, "data"', text)
        self.assertIn("仅顶层", text)
        self.assertIn("aivideo-cli --version", text)

    def test_docs_since_means_last_idx_plus_one(self):
        for rel in DOC_FILES:
            text = _doc_text(rel)
            if "--since" in text:
                with self.subTest(doc=rel):
                    self.assertIn("idx+1", text)
                    self.assertNotIn("从下一段补发", text)

    def test_skill_search_all_includes_visual_semantics(self):
        self.assertIn("`all`（默认，字幕+画面文字+画面语义）",
                      _doc_text("SKILL.md"))

    def test_docs_describe_remote_base_url_without_token(self):
        for rel in DOC_FILES:
            text = _doc_text(rel)
            with self.subTest(doc=rel):
                self.assertNotIn("只访问本机", text)
        for rel in ("SKILL.md", "references/commands.md"):
            text = _doc_text(rel)
            with self.subTest(doc=rel):
                self.assertIn("默认访问本机", text)
                self.assertIn("非回环地址发送令牌", text)

    def test_docs_document_settings_ranges_and_setup_keys(self):
        text = _doc_text("references/commands.md")
        for expected in ("subs_font_size", "12–28", "15",
                         "subs_bg_opacity", "0–100", "62",
                         "subs_overflow", "已废止", "平滑滚动",
                         "setup_completed", "拒写"):
            self.assertIn(expected, text)

    def test_docs_describe_watch_reconnect_with_since(self):
        skill = _doc_text("SKILL.md")
        self.assertIn("自行重连", skill)
        self.assertIn("--since", skill)
        self.assertIn("自行重连", _doc_text("references/commands.md"))

    def test_docs_note_setup_wizard_writes_startup_gate(self):
        text = _doc_text("references/commands.md")
        self.assertIn("setup_completed", text)
        self.assertIn("启动门禁", text)

    def test_docs_limit_zero_request_claim_to_destructive_gates(self):
        text = _doc_text("references/commands.md")
        self.assertIn("零请求只适用于", text)
        self.assertIn("POST /api/parse", text)
        self.assertIn("dry-run 只在本地校验", text)

    def test_docs_list_interrupt_exit_code_130(self):
        self.assertIn("| 130 |", _doc_text("SKILL.md"))
        commands = _doc_text("references/commands.md")
        self.assertIn("130", commands)
        self.assertIn("Ctrl+C", commands)

    def test_docs_skill_install_mentions_install_root_and_internal(self):
        text = _doc_text("references/commands.md")
        self.assertIn("安装根", text)
        self.assertIn("_internal", text)

    def test_skill_points_to_external_cli_reference(self):
        skill = _doc_text("SKILL.md")
        self.assertIn("references/external-clis.md", skill)
        self.assertIn("logout --yes", skill)
        self.assertIn("system cli-updates", skill)

    def test_external_cli_reference_covers_owners_switch_update_and_boundary(self):
        text = _doc_text(DOC_EXTERNAL)
        for expected in (
                "douyin-open-cli", "bili-tools", "维护方",
                "https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/",
                "https://github.com/qwerprog/bili-tools/releases/latest",
                "winget install QwerProg.bili-tools",
                "切换账号", "logout --yes", "login-begin", "login-complete",
                "system cli-updates", "1.x", "手动粘贴",
                "不得代登录", "不读取"):
            with self.subTest(expected=expected):
                self.assertIn(expected, text)

    def test_external_cli_reference_commands_match_argparse(self):
        parser = cli.build_parser()
        text = _doc_text(DOC_EXTERNAL)
        commands = list(_doc_commands(text))
        self.assertTrue(commands)
        for tokens in commands:
            chain, flags = _doc_command_flags(parser, tokens)
            allowed = _chain_options(chain)
            for flag in flags:
                with self.subTest(command=tokens, flag=flag):
                    self.assertIn(flag, allowed)

    def test_readme_documents_account_switch_startup_check_and_compatibility(self):
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as file:
            text = file.read()
        self.assertIn("平台账号与外部 CLI 更新", text)
        for expected in ("统一切换流程", "启动检查", "cli-versions.json",
                         "1.x", "手动粘贴", "一键安装", "不代登录"):
            with self.subTest(expected=expected):
                self.assertIn(expected, text)

    def test_docs_document_account_switch_and_version_updates(self):
        commands = _doc_text("references/commands.md")
        for line in ("aivideo-cli douyin logout --yes",
                     "aivideo-cli bili logout --yes",
                     "aivideo-cli system cli-updates"):
            with self.subTest(line=line):
                self.assertIn(line, commands)
        self.assertIn("POST /api/douyin/official/logout", commands)
        self.assertIn("POST /api/bili/logout", commands)
        self.assertIn("GET /api/system/cli-updates", commands)
        api = _doc_text("references/api.md")
        for route in ("/api/douyin/official/logout",
                      "/api/bili/logout",
                      "/api/bili/login/begin",
                      "/api/bili/login/complete",
                      "/api/system/cli-updates"):
            with self.subTest(route=route):
                self.assertIn("`%s`" % route, api)


if __name__ == "__main__":
    unittest.main()
