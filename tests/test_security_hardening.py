# -*- coding: utf-8 -*-
"""安全加固回归：默认 API 令牌、错误体脱敏、设置原子性、上传配额、批量进度、
封面 DNS rebinding 与 GET 副作用。

全部离线：临时 SQLite/目录 + mock 网络，不启动真实服务、不读写生产数据。
"""
import asyncio
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import db
import main
import metadata
import runtime_paths
import uploads
import websearch
from starlette.datastructures import Headers

ENV_KEYS = ("AIVIDEO_APP_TOKEN", "DEEPSEEK_API_KEY", "DOUBAO_API_KEY",
            "VISION_API_KEY", "SEARCH_API_KEY")


def _scope(method="GET", path="/api/videos", headers=None, query_string=b""):
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": query_string,
        "root_path": "",
        "headers": headers or [],
        "server": ("127.0.0.1", 8000),
        "client": ("127.0.0.1", 12345),
    }


async def _call(app, scope):
    messages = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    status = next((m["status"] for m in messages
                   if m["type"] == "http.response.start"), None)
    body = b"".join(m.get("body", b"") for m in messages
                    if m["type"] == "http.response.body")
    return status, body, messages


class _CaptureApp:
    def __init__(self, status=200, body=b"ok", content_type="application/json",
                 chunks=None):
        self.status = status
        self.body = body
        self.content_type = content_type
        self.chunks = chunks
        self.called = False

    async def __call__(self, scope, receive, send):
        self.called = True
        await send({"type": "http.response.start", "status": self.status,
                    "headers": [(b"content-type", self.content_type.encode()),
                                (b"content-length", str(len(self.body)).encode())]})
        parts = self.chunks if self.chunks is not None else [self.body]
        for index, chunk in enumerate(parts):
            await send({"type": "http.response.body", "body": chunk,
                        "more_body": index + 1 < len(parts)})


class _TempDbTest(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-hardening-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        self.old_base = main.BASE
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        main.BASE = self.temp.name
        data_dir = os.path.join(self.temp.name, "data")
        self.runtime_patch = mock.patch.object(runtime_paths, "DATA_DIR", data_dir)
        self.runtime_patch.start()
        self.addCleanup(self.runtime_patch.stop)
        self.env_patch = mock.patch.dict(os.environ, {key: "" for key in ENV_KEYS})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        db.init()
        db.save_settings({"setup_completed": True, "privacy_accepted": True,
                          "copyright_accepted": True})
        self.addCleanup(self._restore)

    def _restore(self):
        db.DB_PATH = self.old_db_path
        main.BASE = self.old_base


# ------------------------------------------------------------------ 默认 API 令牌
class AppTokenProtectionTest(_TempDbTest):
    def test_all_api_paths_require_token_except_pair_and_health(self):
        for path in ("/api", "/api/videos", "/api/videos/abc/cover",
                     "/api/videos/abc/events", "/api/settings", "/api/system/info",
                     "/api/models/diarization", "/api/summaries"):
            with self.subTest(path=path):
                self.assertTrue(main._app_token_required("GET", path))
                self.assertTrue(main._app_token_required("POST", path))
        for path in ("/healthz", "/config.js", "/app.js", "/app.css",
                     "/", "/brand.svg", "/api/extension/pair"):
            with self.subTest(path=path):
                self.assertFalse(main._app_token_required("GET", path))
                self.assertFalse(main._app_token_required("POST", path))
        self.assertFalse(main._app_token_required("OPTIONS", "/api/videos"))

    def test_persisted_token_is_generated_once_with_restricted_mode(self):
        first = main._ensure_app_token()
        second = main._ensure_app_token()
        self.assertTrue(first)
        self.assertEqual(first, second)
        path = main._app_token_path()
        self.assertTrue(os.path.isfile(path))
        with open(path, encoding="utf-8") as file:
            self.assertEqual(file.read().strip(), first)
        if os.name == "posix":
            self.assertEqual(os.stat(path).st_mode & 0o077, 0)

    def test_env_token_wins_and_is_not_persisted(self):
        with mock.patch.dict(os.environ, {main.APP_TOKEN_ENV: "env-token"}):
            self.assertEqual(main._ensure_app_token(), "env-token")
            self.assertEqual(main._app_token_value(), "env-token")
        self.assertFalse(os.path.exists(main._app_token_path()))

    def test_middleware_default_protects_every_api_route(self):
        with mock.patch.dict(os.environ, {main.APP_TOKEN_ENV: "shell-token"}):
            cases = (
                ("GET", "/api/videos", None, 403),
                ("GET", "/api/videos", b"shell-token", 200),
                ("POST", "/api/videos", None, 403),
                ("POST", "/api/videos", b"shell-token", 200),
                ("GET", "/healthz", None, 200),
                ("GET", "/app.js", None, 200),
                ("GET", "/config.js", None, 200),
            )
            for method, path, token, expected in cases:
                with self.subTest(method=method, path=path, token=token):
                    headers = []
                    if token:
                        headers.append((b"x-app-token", token))
                    app = _CaptureApp()
                    status, _, _ = asyncio.run(_call(
                        main.LocalOriginMiddleware(app),
                        _scope(method=method, path=path, headers=headers)))
                    self.assertEqual(status, expected)
                    self.assertEqual(app.called, expected == 200)

    def test_query_token_is_accepted_for_get_sse_but_not_writes(self):
        with mock.patch.dict(os.environ, {main.APP_TOKEN_ENV: "shell-token"}):
            app = _CaptureApp()
            status, _, _ = asyncio.run(_call(
                main.LocalOriginMiddleware(app),
                _scope(path="/api/videos/abc/events",
                       query_string=b"app_token=shell-token")))
            self.assertEqual(status, 200)
            self.assertTrue(app.called)

            app = _CaptureApp()
            status, _, _ = asyncio.run(_call(
                main.LocalOriginMiddleware(app),
                _scope(method="POST", path="/api/videos",
                       query_string=b"app_token=shell-token")))
            self.assertEqual(status, 403)
            self.assertFalse(app.called)

    def test_paired_extension_can_read_with_bearer_under_token_protection(self):
        origin = "chrome-extension://" + "a" * 32
        db.save_settings({"extension_origin": origin, "extension_token": "paired"})
        with mock.patch.dict(os.environ, {main.APP_TOKEN_ENV: "shell-token"}):
            app = _CaptureApp()
            status, _, _ = asyncio.run(_call(
                main.LocalOriginMiddleware(app),
                _scope(headers=[(b"origin", origin.encode()),
                                (b"authorization", b"Bearer paired")])))
            self.assertEqual(status, 200)
            self.assertTrue(app.called)

            app = _CaptureApp()
            status, _, _ = asyncio.run(_call(
                main.LocalOriginMiddleware(app),
                _scope(headers=[(b"origin", origin.encode())])))
            self.assertEqual(status, 403)
            self.assertFalse(app.called)

    def test_paired_bearer_can_read_even_without_origin_header(self):
        db.save_settings({"extension_origin": "chrome-extension://" + "a" * 32,
                          "extension_token": "paired-token"})
        with mock.patch.dict(os.environ, {main.APP_TOKEN_ENV: "shell-token"}):
            app = _CaptureApp()
            status, _, _ = asyncio.run(_call(
                main.LocalOriginMiddleware(app),
                _scope(headers=[(b"authorization", b"Bearer paired-token")])))
        self.assertEqual(status, 200)
        self.assertTrue(app.called)

    def test_startup_generates_token_and_config_exposes_it_same_origin(self):
        with mock.patch.object(main.worker, "start"):
            main._startup()
        token = main._app_token_value()
        self.assertTrue(token)
        self.assertTrue(os.path.isfile(main._app_token_path()))

        request = main.Request(_scope(
            path="/config.js", headers=[(b"sec-fetch-site", b"same-origin")]))
        response = main.app_config_js(request)
        payload = json.loads(response.body.decode("utf-8").split("=", 1)[1].rstrip(";"))
        self.assertEqual(payload["appToken"], token)
        self.assertTrue(payload["appTokenRequired"])

    def test_same_origin_config_sets_cookie_for_media_get_only(self):
        with mock.patch.dict(os.environ, {main.APP_TOKEN_ENV: "shell-token"}):
            request = main.Request(_scope(
                path="/config.js", headers=[(b"sec-fetch-site", b"same-origin")]))
            response = main.app_config_js(request)
            cookie = response.headers.get("set-cookie") or ""
            self.assertIn(main.APP_TOKEN_COOKIE + "=shell-token", cookie)
            self.assertIn("HttpOnly", cookie)
            self.assertIn("SameSite=strict", cookie)

            for method, expected in (("GET", 200), ("POST", 403)):
                with self.subTest(method=method):
                    app = _CaptureApp()
                    status, _, _ = asyncio.run(_call(
                        main.LocalOriginMiddleware(app),
                        _scope(method=method, path="/api/videos/abc/cover",
                               headers=[(b"cookie",
                                         (main.APP_TOKEN_COOKIE +
                                          "=shell-token").encode())])))
                    self.assertEqual(status, expected)
                    self.assertEqual(app.called, expected == 200)

    def test_config_never_exposes_token_without_same_origin_proof(self):
        with mock.patch.dict(os.environ, {main.APP_TOKEN_ENV: "shell-token"}):
            for headers in (
                    [],
                    [(b"sec-fetch-site", b"none")],
                    [(b"sec-fetch-site", b"same-origin"),
                     (b"sec-fetch-dest", b"empty")]):
                with self.subTest(headers=headers):
                    request = main.Request(_scope(path="/config.js",
                                                  headers=headers))
                    response = main.app_config_js(request)
                    payload = json.loads(
                        response.body.decode("utf-8").split("=", 1)[1].rstrip(";"))
                    self.assertEqual(payload["appToken"], "")
                    self.assertIsNone(response.headers.get("set-cookie"))

    def test_config_never_exposes_token_to_cross_site_include(self):
        with mock.patch.dict(os.environ, {main.APP_TOKEN_ENV: "shell-token"}):
            request = main.Request(_scope(
                path="/config.js", headers=[(b"sec-fetch-site", b"cross-site")]))
            response = main.app_config_js(request)
        payload = json.loads(response.body.decode("utf-8").split("=", 1)[1].rstrip(";"))
        self.assertEqual(payload["appToken"], "")
        self.assertTrue(payload["appTokenRequired"])
        self.assertIsNone(response.headers.get("set-cookie"))


# ------------------------------------------------------------------ 错误体脱敏
class RedactionMiddlewareTest(_TempDbTest):
    def _redacted(self, app, path="/api/x"):
        status, body, messages = asyncio.run(_call(
            main.SecretRedactionMiddleware(app), _scope(path=path)))
        return status, body, messages

    def test_json_error_body_redacts_saved_secret(self):
        secret = "sk-very-secret-12345"
        db.save_settings({"api_key": secret})
        app = _CaptureApp(body=json.dumps(
            {"ok": False, "error": "upstream echoed " + secret}).encode("utf-8"))
        _, body, _ = self._redacted(app)
        text = body.decode("utf-8")
        self.assertNotIn(secret, text)
        self.assertIn("***", text)
        self.assertIn("upstream echoed", text)

    def test_json_error_body_redacts_environment_secret(self):
        secret = "env-secret-987654321"
        app = _CaptureApp(body=json.dumps({"detail": secret}).encode("utf-8"))
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": secret}):
            _, body, _ = self._redacted(app)
        self.assertNotIn(secret, body.decode("utf-8"))

    def test_content_length_is_updated_after_redaction(self):
        secret = "sk-length-secret-1234"
        db.save_settings({"api_key": secret})
        app = _CaptureApp(body=json.dumps({"error": secret}).encode("utf-8"))
        _, body, messages = self._redacted(app)
        start = next(m for m in messages if m["type"] == "http.response.start")
        headers = {key.decode().lower(): value.decode()
                   for key, value in start["headers"]}
        self.assertEqual(int(headers["content-length"]), len(body))

    def test_sse_error_chunk_is_redacted(self):
        secret = "sk-sse-secret-123456"
        db.save_settings({"api_key": secret})
        chunk = ("data: " + json.dumps({"type": "error", "message": secret}) +
                 "\n\n").encode("utf-8")
        app = _CaptureApp(body=chunk, content_type="text/event-stream",
                          chunks=[chunk])
        _, body, _ = self._redacted(app, path="/api/videos/x/events")
        self.assertNotIn(secret, body.decode("utf-8"))
        self.assertIn("***", body.decode("utf-8"))

    def test_config_javascript_is_never_redacted(self):
        token = "shell-token-must-survive"
        app = _CaptureApp(
            body=("window.__AIVIDEO_CONFIG__={\"appToken\":\"" + token + "\"};").encode(),
            content_type="application/javascript")
        with mock.patch.dict(os.environ, {main.APP_TOKEN_ENV: token}):
            _, body, _ = self._redacted(app, path="/config.js")
        self.assertIn(token, body.decode("utf-8"))

    def test_direct_test_endpoint_redacts_draft_key(self):
        secret = "sk-draft-secret-12345"
        with mock.patch.object(main.llm_summary, "_call_llm",
                               side_effect=RuntimeError("bad key " + secret)):
            result = main.test_settings(main.SettingsReq(values={
                "api_key": secret}))
        self.assertFalse(result["ok"])
        self.assertNotIn(secret, json.dumps(result, ensure_ascii=False))

    def test_middleware_is_registered(self):
        self.assertTrue(any(entry.cls is main.SecretRedactionMiddleware
                            for entry in main.app.user_middleware))


# ------------------------------------------------------------------ 设置原子性
class SettingsAtomicClearTest(_TempDbTest):
    def test_clear_and_save_roll_back_together(self):
        db.save_settings({"api_key": "sk-old", "model": "old-model"})
        with mock.patch.object(
                main.secretbox, "seal",
                side_effect=RuntimeError("安全存储写入失败")):
            with self.assertRaises(RuntimeError):
                main.put_settings(main.SettingsReq(values={
                    "api_key": "__CLEAR__",
                    "model": "new-model",
                    "asr_doubao_key": "dk-new",
                }))
        self.assertEqual(db.get_setting("api_key"), "sk-old")
        self.assertEqual(db.get_setting("model"), "old-model")
        self.assertFalse(db.has_setting("asr_doubao_key"))

    def test_clear_and_save_commit_together(self):
        db.save_settings({"api_key": "sk-old", "model": "old-model"})
        result = main.put_settings(main.SettingsReq(values={
            "api_key": "__CLEAR__", "model": "new-model"}))
        self.assertEqual(result["model"], "new-model")
        self.assertFalse(db.has_setting("api_key"))


# ------------------------------------------------------------------ 总结锁清理
class SummaryLockCleanupTest(_TempDbTest):
    def _video(self, status="done"):
        vid = db.create_video("local://lock-" + self.id(), "local")
        db.update(vid, status=status)
        return vid

    def test_reprocess_forgets_stale_summary_lock(self):
        vid = self._video()
        with mock.patch.object(main.llm_summary, "forget_lock") as forget, \
                mock.patch.object(main, "_prepare_staging"), \
                mock.patch.object(main.worker, "submit"), \
                mock.patch.object(main.events, "publish"):
            main.reprocess(vid, main.ReprocessReq())
        forget.assert_called_once_with(vid)

    def test_retry_after_interruption_forgets_stale_summary_lock(self):
        vid = self._video("interrupted")
        with mock.patch.object(main.llm_summary, "forget_lock") as forget, \
                mock.patch.object(main, "_prepare_staging"), \
                mock.patch.object(main.worker, "submit"), \
                mock.patch.object(main.events, "clear"):
            main.proceed(vid)
        forget.assert_called_once_with(vid)


# ------------------------------------------------------------------ 上传配额
class UploadLimitsTest(_TempDbTest):
    def test_content_length_parser_rejects_garbage_and_negative(self):
        self.assertIsNone(uploads.parse_content_length(None))
        self.assertIsNone(uploads.parse_content_length(""))
        self.assertEqual(uploads.parse_content_length("12"), 12)
        for bad in ("abc", "-1", "1.5", " 12x"):
            with self.subTest(bad=bad), self.assertRaises(uploads.UploadError):
                uploads.parse_content_length(bad)

    def test_declared_size_over_limit_is_rejected_before_reading(self):
        with self.assertRaises(uploads.UploadTooLarge):
            uploads.check_upload_size(1025, max_bytes=1024)
        uploads.check_upload_size(1024, max_bytes=1024)
        uploads.check_upload_size(None, max_bytes=1024)

    def test_disk_space_check_rejects_when_below_reserve(self):
        usage = mock.Mock(free=100)
        with mock.patch.object(uploads.shutil, "disk_usage", return_value=usage):
            with self.assertRaises(uploads.UploadStorageFull):
                uploads.ensure_disk_space(self.temp.name, 50, reserve_bytes=200)

    def test_rate_limiter_rejects_after_limit_and_reports_retry_after(self):
        clock = [100.0]
        limiter = uploads.UploadRateLimiter(
            max_events=2, window_seconds=10, clock=lambda: clock[0])
        limiter.acquire()
        limiter.acquire()
        with self.assertRaises(uploads.UploadRateLimited) as caught:
            limiter.acquire()
        self.assertGreater(caught.exception.retry_after, 0)
        clock[0] += 11
        limiter.acquire()

    def test_enospc_is_mapped_to_storage_full(self):
        class _Full:
            def read(self, _size=None):
                raise OSError(28, "No space left on device")

        with self.assertRaises(uploads.UploadStorageFull):
            uploads.save_upload(_Full(), "clip.mp4")

    def _request(self, headers, chunks=(b"data",)):
        class _Request:
            def __init__(self):
                self.headers = Headers(raw=headers)
                self.iterated = False

            async def stream(self):
                self.iterated = True
                for chunk in chunks:
                    yield chunk

        return _Request()

    def test_route_rejects_oversized_content_length_without_reading_body(self):
        request = self._request([(b"content-length", b"999999999999")])
        with self.assertRaises(main.HTTPException) as caught:
            asyncio.run(main.upload_local_media(request, "clip.mp4"))
        self.assertEqual(caught.exception.status_code, 413)
        self.assertFalse(request.iterated)

    def test_route_rejects_invalid_content_length(self):
        request = self._request([(b"content-length", b"nope")])
        with self.assertRaises(main.HTTPException) as caught:
            asyncio.run(main.upload_local_media(request, "clip.mp4"))
        self.assertEqual(caught.exception.status_code, 400)

    def test_route_maps_storage_full_to_507(self):
        request = self._request([(b"content-length", b"4")])
        with mock.patch.object(uploads, "ensure_disk_space",
                               side_effect=uploads.UploadStorageFull("磁盘空间不足")):
            with self.assertRaises(main.HTTPException) as caught:
                asyncio.run(main.upload_local_media(request, "clip.mp4"))
        self.assertEqual(caught.exception.status_code, 507)

    def test_route_rejects_when_rate_limited(self):
        limiter = uploads.UploadRateLimiter(max_events=1, window_seconds=60)
        request = self._request([(b"content-length", b"4")])
        with mock.patch.object(main, "_UPLOAD_LIMITER", limiter), \
                mock.patch.object(uploads, "save_upload_async",
                                  return_value=os.path.join(self.temp.name, "a.mp4")):
            asyncio.run(main.upload_local_media(request, "clip.mp4"))
            with self.assertRaises(main.HTTPException) as caught:
                asyncio.run(main.upload_local_media(request, "clip.mp4"))
        self.assertEqual(caught.exception.status_code, 429)
        self.assertTrue(caught.exception.headers.get("Retry-After"))


# ------------------------------------------------------------------ 批量导入
class BatchImportBoundsTest(_TempDbTest):
    def test_overlong_url_is_rejected(self):
        with self.assertRaises(main.HTTPException) as caught:
            main.batch_create(main.BatchCreateReq(
                urls=["https://example.com/" + "x" * main.BATCH_URL_MAX_CHARS]))
        self.assertEqual(caught.exception.status_code, 400)

    def test_too_many_urls_are_rejected(self):
        with self.assertRaises(main.HTTPException) as caught:
            main.batch_create(main.BatchCreateReq(
                urls=["local://%d" % i for i in range(main.BATCH_IMPORT_MAX + 1)]))
        self.assertEqual(caught.exception.status_code, 400)

    def test_background_job_reports_progress_until_done(self):
        started, release = threading.Event(), threading.Event()

        def fake_create(request):
            started.set()
            release.wait(5)
            return {"id": "a" * 12, "platform": "local", "title": request.url,
                    "tags": []}

        with mock.patch.object(main, "create", side_effect=fake_create):
            created = main.batch_create(main.BatchCreateReq(
                urls=["local://a", "local://b"], background=True))
            job_id = created["job_id"]
            self.assertEqual(created["status"], "running")
            self.assertEqual(created["total"], 2)
            self.assertTrue(started.wait(5))
            running = main.batch_status(job_id)
            self.assertEqual(running["status"], "running")
            self.assertEqual(running["processed"], 0)
            release.set()
            deadline = time.time() + 5
            while time.time() < deadline:
                snapshot = main.batch_status(job_id)
                if snapshot["status"] == "done":
                    break
                time.sleep(0.02)
        self.assertEqual(snapshot["status"], "done")
        self.assertEqual(snapshot["processed"], 2)
        self.assertEqual(snapshot["created"], 2)
        self.assertEqual(snapshot["errors"], [])

    def test_unknown_background_job_is_404(self):
        with self.assertRaises(main.HTTPException) as caught:
            main.batch_status("not-a-job")
        self.assertEqual(caught.exception.status_code, 404)

    def test_sync_response_shape_is_unchanged(self):
        with mock.patch.object(main, "create", return_value={
                "id": "b" * 12, "platform": "local", "title": "x", "tags": []}):
            result = main.batch_create(main.BatchCreateReq(urls=["local://x"]))
        self.assertEqual(result["created"], 1)
        self.assertEqual(result["reused"], 0)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["items"][0]["id"], "b" * 12)


# ------------------------------------------------------------------ 封面网络
class ThumbnailPinningTest(unittest.TestCase):
    def test_connection_uses_validated_ip_not_hostname(self):
        calls = []

        def fake_connect(address, timeout=None, *args, **kwargs):
            calls.append(address)
            raise OSError("refused")

        with mock.patch.object(metadata, "_host_is_public", return_value=True), \
                mock.patch.object(metadata, "_resolve_public_ips",
                                  return_value=("203.0.113.7",)) as resolve, \
                mock.patch.object(metadata.socket, "create_connection",
                                  side_effect=fake_connect):
            with self.assertRaises(OSError):
                metadata._open_thumbnail("http://cdn.example.com/a.jpg")

        resolve.assert_called_once_with("cdn.example.com", 80)
        self.assertEqual(calls, [("203.0.113.7", 80)])

    def test_private_resolution_is_refused_before_connect(self):
        with mock.patch.object(metadata, "_host_is_public", return_value=True), \
                mock.patch.object(metadata, "_resolve_public_ips",
                                  side_effect=ValueError("封面地址不在允许范围")), \
                mock.patch.object(metadata.socket, "create_connection") as connect:
            with self.assertRaises(ValueError):
                metadata._open_thumbnail("http://cdn.example.com/a.jpg")
        connect.assert_not_called()

    def test_resolution_rejects_mixed_public_and_private_answers(self):
        infos = [
            (2, 1, 6, "", ("203.0.113.9", 0)),
            (2, 1, 6, "", ("127.0.0.1", 0)),
        ]
        with mock.patch.object(metadata.socket, "getaddrinfo", return_value=infos):
            with self.assertRaises(ValueError):
                metadata._resolve_public_ips("cdn.example.com", 80)

    def test_download_resolves_once_for_a_single_hop(self):
        payload = b"\xff\xd8fake-jpeg"
        hits = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                hits.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]

        with mock.patch.object(metadata, "_thumbnail_url_shape_allowed",
                               return_value=True), \
                mock.patch.object(metadata, "_host_is_public", return_value=True), \
                mock.patch.object(metadata, "_resolve_public_ips",
                                  return_value=("127.0.0.1",)) as resolve:
            response = metadata._open_thumbnail(
                f"http://cdn.example.com:{port}/a.jpg")
            try:
                self.assertEqual(response.read(), payload)
            finally:
                response.close()

        self.assertEqual(hits, ["/a.jpg"])
        self.assertEqual(resolve.call_count, 1)

    def test_each_redirect_hop_is_revalidated_and_reresolved(self):
        payload = b"final"

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/start.jpg":
                    self.send_response(302)
                    self.send_header("Location", "/final.jpg")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]

        with mock.patch.object(metadata, "_thumbnail_url_shape_allowed",
                               return_value=True), \
                mock.patch.object(metadata, "_host_is_public", return_value=True), \
                mock.patch.object(metadata, "_resolve_public_ips",
                                  return_value=("127.0.0.1",)) as resolve:
            response = metadata._open_thumbnail(
                f"http://cdn.example.com:{port}/start.jpg")
            try:
                self.assertEqual(response.read(), payload)
            finally:
                response.close()
        self.assertEqual(resolve.call_count, 2)


class CoverSideEffectTest(_TempDbTest):
    def _video(self, **fields):
        vid = db.create_video("local://cover-hardening-" + self.id(), "local")
        if fields:
            db.update(vid, **fields)
        return vid

    def test_get_cover_does_not_fetch_remote_inline(self):
        vid = self._video(thumbnail_url="https://cdn.example.com/a.jpg")
        with mock.patch.object(metadata, "download_thumbnail") as download, \
                mock.patch.object(main, "_schedule_cover_refresh",
                                  return_value=True) as schedule:
            response = main.cover(vid)
        self.assertNotIsInstance(response, main.FileResponse)
        schedule.assert_called_once_with(vid)
        download.assert_not_called()

    def test_refresh_downloads_caches_and_notifies(self):
        vid = self._video(thumbnail_url="https://cdn.example.com/a.jpg")
        workdir = os.path.join(self.temp.name, "work", vid)
        os.makedirs(workdir, exist_ok=True)
        cover = os.path.join(workdir, "cover.jpg")
        with open(cover, "wb") as file:
            file.write(b"jpg")
        rel = os.path.relpath(cover, main.BASE).replace("\\", "/")
        with mock.patch.object(metadata, "download_thumbnail",
                               return_value=rel), \
                mock.patch.object(db, "update", wraps=db.update) as update, \
                mock.patch.object(main.events, "publish") as publish:
            self.assertEqual(main._refresh_cover(vid, force=True), rel)
        self.assertEqual(db.get(vid)["cover_path"], rel)
        update.assert_called()
        publish.assert_called_once()

    def test_refresh_failure_sets_negative_cache(self):
        vid = self._video(thumbnail_url="https://cdn.example.com/a.jpg")
        with mock.patch.object(metadata, "download_thumbnail", return_value=""):
            self.assertEqual(main._refresh_cover(vid, force=True), "")
        self.assertTrue(db.get(vid)["cover_failed_at"])
        with mock.patch.object(metadata, "download_thumbnail") as download:
            self.assertNotIsInstance(main.cover(vid), main.FileResponse)
        download.assert_not_called()


# ------------------------------------------------------------------ 检索错误脱敏
class SearchErrorRedactionTest(unittest.TestCase):
    def setUp(self):
        self.env_patch = mock.patch.dict(os.environ, {key: "" for key in ENV_KEYS})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.db_patch = mock.patch.object(
            websearch.db, "get_setting",
            side_effect=lambda name, default=None: default)
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)

    def test_upstream_error_detail_redacts_key(self):
        secret = "sk-search-secret-12345"
        error = urllib.error.HTTPError(
            websearch.SEARCH_ENDPOINT, 401, "Unauthorized", {},
            io.BytesIO(('{"error":"invalid key ' + secret + '"}').encode()))
        with mock.patch.object(websearch.http_redirect, "open_same_origin",
                               side_effect=error):
            with self.assertRaises(websearch.SearchError) as caught:
                websearch.search("测试", provider="deepseek", api_key=secret,
                                 raise_errors=True)
        message = str(caught.exception)
        self.assertNotIn(secret, message)
        self.assertIn("invalid key", message)
        self.assertIn("401", message)


if __name__ == "__main__":
    unittest.main()
