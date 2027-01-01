# -*- coding: utf-8 -*-
"""二代商业桌面版 HTTP API 集成测试：系统运维、合规、导出、Q&A、批量导入、缩略图。

全部使用临时数据库与临时目录；外部依赖（LLM/检索/环境探测/模型下载/授权）
全部 mock，不联网、不启动真实服务。
"""
import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import db
import env_check
import llm_summary
import main
import websearch


def _scope(method="GET", path="/api/x", headers=None, query_string=b""):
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


async def _asgi_call(method="GET", path="/api/x", headers=None, body=b"",
                     query_string=b""):
    messages = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        messages.append(message)

    await main.app(_scope(method=method, path=path, headers=headers,
                          query_string=query_string), receive, send)
    status = next(m["status"] for m in messages if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in messages
                    if m["type"] == "http.response.body")
    return status, body


class _ApiBase(unittest.TestCase):
    terms_counter = 0

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-commercial-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        self.old_base = main.BASE
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        main.BASE = self.temp.name
        self.addCleanup(self._restore)
        db.init()
        db.save_settings({"setup_completed": True, "privacy_accepted": True,
                          "copyright_accepted": True})
        self.terms_path = os.path.join(self.temp.name, "terms.txt")
        patcher = mock.patch.object(main, "_terms_path", return_value=self.terms_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        with main._DIARIZATION_LOCK:
            main._DIARIZATION_PROGRESS.update({
                "status": "idle", "percent": 0.0, "downloaded_bytes": 0,
                "total_bytes": 0, "file": "", "files": [], "error": "",
                "started_at": "", "finished_at": "",
            })

    def _restore(self):
        db.DB_PATH = self.old_db_path
        main.BASE = self.old_base
        with main._DIARIZATION_LOCK:
            main._DIARIZATION_PROGRESS.update({"status": "idle", "error": ""})

    def _video(self, status="done", title="测试视频", duration=0.0,
               source=None, platform="local"):
        vid = db.create_video(source or "local://commercial-" + self.id(), platform)
        db.update(vid, status=status, title=title, duration=duration)
        return vid


class LifespanAndSecurityTest(_ApiBase):
    def test_healthz_keeps_exact_contract_and_version_constant(self):
        self.assertEqual(main.healthz(),
                         {"service": "video-asr", "status": "ok"})
        self.assertEqual(main.APP_VERSION, "2.1.3")
        self.assertEqual(main.SERVICE_ID, "video-asr")

    def test_docs_are_disabled_by_default(self):
        self.assertEqual(main.ENABLE_DOCS,
                         os.environ.get("AIVIDEO_ENABLE_DOCS") == "1")
        if not main.ENABLE_DOCS:
            self.assertIsNone(main.app.docs_url)
            self.assertIsNone(main.app.openapi_url)

    def test_lifespan_calls_startup_and_worker_shutdown(self):
        with mock.patch.object(main, "_startup") as startup, \
                mock.patch.object(main.worker, "shutdown") as shutdown:
            async def run():
                async with main._lifespan(main.app):
                    pass
            asyncio.run(run())
        startup.assert_called_once_with()
        shutdown.assert_called_once_with()

    def test_startup_function_remains_directly_callable(self):
        with mock.patch.object(main.worker, "start") as start:
            main._startup()
        start.assert_called_once_with()

    def test_csp_is_strict_and_still_blocks_framing(self):
        async def collect():
            messages = []

            async def app(scope, receive, send):
                await send({"type": "http.response.start", "status": 200, "headers": []})
                await send({"type": "http.response.body", "body": b"ok"})

            async def send(message):
                messages.append(message)

            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}

            await main.SecurityHeadersMiddleware(app)(
                _scope(), receive, send)
            return messages

        messages = asyncio.run(collect())
        headers = {key.decode(): value.decode()
                   for key, value in messages[0]["headers"]}
        csp = headers["content-security-policy"]
        for fragment in ("default-src 'self'", "script-src 'self'",
                         "style-src 'self' 'unsafe-inline'",
                         "img-src 'self' data: blob:", "media-src 'self' blob:",
                         "connect-src 'self'", "frame-ancestors 'none'"):
            self.assertIn(fragment, csp)
        self.assertEqual(headers["x-app-version"], "2.1.3")

    def test_optional_app_token_protects_writes_and_sensitive_gets(self):
        with mock.patch.dict(os.environ, {"AIVIDEO_APP_TOKEN": "shell-token"}):
            status, _ = asyncio.run(_asgi_call(
                "GET", "/api/settings", [(b"host", b"127.0.0.1:8000")]))
            self.assertEqual(status, 403)
            status, _ = asyncio.run(_asgi_call(
                "POST", "/api/settings", [(b"host", b"127.0.0.1:8000")]))
            self.assertEqual(status, 403)
            status, _ = asyncio.run(_asgi_call(
                "GET", "/api/settings",
                [(b"host", b"127.0.0.1:8000"), (b"x-app-token", b"shell-token")]))
            self.assertEqual(status, 200)

    def test_page_config_script_exposes_app_token_without_inline_script(self):
        with mock.patch.dict(os.environ, {"AIVIDEO_APP_TOKEN": "shell-token"}):
            status, body = asyncio.run(_asgi_call(
                "GET", "/config.js", [(b"host", b"127.0.0.1:8000"),
                                      (b"sec-fetch-site", b"same-origin")]))
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertTrue(text.startswith("window.__AIVIDEO_CONFIG__="), text)
        payload = json.loads(text.split("=", 1)[1].rstrip(";"))
        self.assertEqual(payload["appToken"], "shell-token")
        self.assertTrue(payload["appTokenRequired"])

    def test_page_config_script_never_leaks_token_to_cross_site_inclusion(self):
        with mock.patch.dict(os.environ, {"AIVIDEO_APP_TOKEN": "shell-token"}):
            status, body = asyncio.run(_asgi_call(
                "GET", "/config.js", [(b"host", b"127.0.0.1:8000"),
                                      (b"sec-fetch-site", b"cross-site")]))
        self.assertEqual(status, 200)
        payload = json.loads(body.decode("utf-8").split("=", 1)[1].rstrip(";"))
        self.assertEqual(payload["appToken"], "")
        self.assertTrue(payload["appTokenRequired"])
        response = main.app_config_js(main.Request(_scope(
            path="/config.js", headers=[(b"host", b"127.0.0.1:8000")])))
        self.assertEqual(response.headers["cross-origin-resource-policy"], "same-origin")

    def test_page_config_script_stays_empty_without_env_token(self):
        env = {k: v for k, v in os.environ.items() if k != "AIVIDEO_APP_TOKEN"}
        with mock.patch.dict(os.environ, env, clear=True):
            status, body = asyncio.run(_asgi_call(
                "GET", "/config.js", [(b"host", b"127.0.0.1:8000")]))
        self.assertEqual(status, 200)
        payload = json.loads(body.decode("utf-8").split("=", 1)[1].rstrip(";"))
        self.assertEqual(payload["appToken"], "")
        self.assertFalse(payload["appTokenRequired"])

    def test_app_token_is_accepted_from_query_for_event_source(self):
        with mock.patch.dict(os.environ, {"AIVIDEO_APP_TOKEN": "shell-token"}):
            status, _ = asyncio.run(_asgi_call(
                "GET", "/api/settings", [(b"host", b"127.0.0.1:8000")],
                query_string=b"app_token=shell-token"))
        self.assertEqual(status, 200)

    def test_loopback_without_token_set_stays_backward_compatible(self):
        env = {k: v for k, v in os.environ.items()
               if k != "AIVIDEO_APP_TOKEN"}
        with mock.patch.dict(os.environ, env, clear=True):
            status, _ = asyncio.run(_asgi_call(
                "GET", "/api/settings", [(b"host", b"127.0.0.1:8000")]))
        self.assertEqual(status, 200)

    def _pair_request(self, origin):
        return mock.Mock(headers={"origin": origin})

    def test_pairing_always_issues_independent_access_token(self):
        origin = "chrome-extension://" + "d" * 32
        code = main.generate_extension_token()["token"]
        result = main.pair_extension(main.ExtensionPairReq(token=code),
                                     self._pair_request(origin))
        self.assertTrue(result["ok"])
        self.assertNotEqual(result["access_token"], code)
        self.assertEqual(db.get_setting("extension_token"), result["access_token"])
        self.assertTrue(result["upgraded"])

    def test_pairing_upgrade_issues_independent_access_token(self):
        origin = "chrome-extension://" + "e" * 32
        code = main.generate_extension_token()["token"]
        result = main.pair_extension(
            main.ExtensionPairReq(token=code, upgrade=True),
            self._pair_request(origin))
        self.assertTrue(result["ok"])
        self.assertTrue(result["upgraded"])
        self.assertNotEqual(result["access_token"], code)
        self.assertEqual(db.get_setting("extension_token"), result["access_token"])
        self.assertEqual(db.get_setting("extension_pair_code"), "")
        self.assertFalse(main._paired_extension(
            origin, main.Headers({"authorization": f"Bearer {code}"})))
        self.assertTrue(main._paired_extension(
            origin, main.Headers(
                {"authorization": f"Bearer {result['access_token']}"})))


class SettingsCommercialTest(_ApiBase):
    def test_bool_and_int_setting_validation(self):
        main._validate_settings({
            "auto_summarize_enabled": True, "privacy_accepted": False,
            "copyright_accepted": True, "ocr_dedup_phash": True,
            "ocr_scene_detect": False, "token_budget_per_task": 0,
        })
        main._validate_settings({"token_budget_per_task": 10_000_000})
        for bad in ({"auto_summarize_enabled": "yes"},
                    {"privacy_accepted": 1},
                    {"token_budget_per_task": -1},
                    {"token_budget_per_task": True},
                    {"token_budget_per_task": "100"},
                    {"token_budget_per_task": 10_000_001}):
            with self.subTest(bad=bad):
                with self.assertRaises(main.HTTPException):
                    main._validate_settings(bad)

    def test_translation_settings_persist_and_validate(self):
        saved = main.put_settings(main.SettingsReq(values={
            "translate_target_language": "ja",
            "translate_default_on": True,
            "subs_default_on": True,
        }))
        self.assertEqual(saved["translate_target_language"], "ja")
        self.assertTrue(saved["translate_default_on"])
        self.assertTrue(saved["subs_default_on"])
        self.assertEqual(db.get_setting("translate_target_language"), "ja")
        with self.assertRaises(main.HTTPException):
            main._validate_settings({"translate_target_language": "fr"})
        with self.assertRaises(main.HTTPException):
            main._validate_settings({"translate_default_on": "yes"})

    def test_premium_unlocked_is_no_longer_a_writable_setting(self):
        self.assertNotIn("premium_unlocked", db.DEFAULT_SETTINGS)
        self.assertNotIn("premium_unlocked", main.BOOL_SETTING_KEYS)
        with self.assertRaises(main.HTTPException) as ctx:
            main._validate_settings({"premium_unlocked": True})
        self.assertEqual(ctx.exception.status_code, 400)
        with self.assertRaises(main.HTTPException):
            main.put_settings(main.SettingsReq(values={"premium_unlocked": True}))
        # 存储层兜底同样忽略未知键，历史库里的旧值不会被新写入放大
        db.save_settings({"premium_unlocked": True})
        with db.conn() as c:
            self.assertIsNone(c.execute(
                "SELECT 1 FROM settings WHERE key='premium_unlocked'").fetchone())

    def test_template_and_search_provider_whitelists(self):
        for template in llm_summary.SUMMARY_TEMPLATES:
            main._validate_settings({"summary_template": template})
        with self.assertRaises(main.HTTPException):
            main._validate_settings({"summary_template": "unknown"})
        for provider in ("", "deepseek"):
            main._validate_settings({"search_provider": provider})
        with self.assertRaises(main.HTTPException):
            main._validate_settings({"search_provider": "google"})

    def test_test_search_uses_draft_without_writing_settings(self):
        with mock.patch.object(websearch, "test_connection",
                               return_value=True) as probe:
            result = main.test_search(main.SettingsReq(values={
                "search_provider": "deepseek", "search_api_key": "draft-key"}))
        self.assertTrue(result["ok"])
        probe.assert_called_once_with("deepseek", "draft-key")
        self.assertEqual(db.get_setting("search_provider"), "")

    def test_test_search_masked_key_falls_back_to_saved_secret(self):
        db.save_settings({"search_provider": "deepseek", "search_api_key": "saved-key"})
        with mock.patch.object(websearch, "test_connection",
                               return_value=True) as probe:
            result = main.test_search(main.SettingsReq(values={
                "search_api_key": "sav***key"}))
        self.assertTrue(result["ok"])
        probe.assert_called_once_with("deepseek", "saved-key")

    def test_test_search_clear_never_reuses_saved_secret(self):
        db.save_settings({"search_provider": "deepseek", "search_api_key": "saved-key"})
        with mock.patch.dict(os.environ, {"BOCHA_API_KEY": "", "SEARCH_API_KEY": ""}), \
                mock.patch.object(websearch, "test_connection") as probe:
            result = main.test_search(main.SettingsReq(values={
                "search_provider": "bocha", "search_api_key": "__CLEAR__"}))
        self.assertFalse(result["ok"])
        probe.assert_not_called()
        self.assertEqual(db.get_setting("search_api_key"), "saved-key")

    def test_search_providers_and_summary_templates_endpoints(self):
        self.assertEqual(main.list_search_providers(),
                         {"providers": websearch.list_providers()})
        self.assertEqual(main.list_summary_templates(),
                         {"templates": llm_summary.list_templates()})


class SystemOpsTest(_ApiBase):
    def test_system_info_exposes_version_paths_and_usage(self):
        payload = main.system_info()
        self.assertEqual(payload["service"], main.SERVICE_ID)
        self.assertEqual(payload["version"], main.APP_VERSION)
        self.assertIn("paths", payload)
        self.assertIn("usage", payload)
        self.assertNotIn("license", payload, "已移除授权功能，系统信息不再返回授权状态")

    def test_environment_endpoint_passes_config_to_checker(self):
        cfg = {"asr": {"backend": "local"}}
        report = {"ffmpeg": {"ok": True}, "gpu": {"available": False}}
        with mock.patch.object(main.pipeline, "load_config", return_value=cfg), \
                mock.patch.object(env_check, "check_environment",
                                  return_value=report) as check:
            self.assertEqual(main.system_environment(), report)
        check.assert_called_once_with(cfg)

    def test_storage_endpoint_uses_work_db_and_models_paths(self):
        report = {"total_bytes": 1}
        with mock.patch.object(main, "_models_root", return_value="M"), \
                mock.patch.object(env_check, "storage_stats",
                                  return_value=report) as stats:
            self.assertEqual(main.system_storage(), report)
        stats.assert_called_once_with(main._work_root(), db.DB_PATH, "M")

    def test_cleanup_removes_media_but_keeps_text_results(self):
        vid = self._video(title="保留标题")
        db.append_segment(vid, {"start": 0.0, "end": 1.0, "text": "字幕仍在"}, 0)
        db.save_summary(vid, {"status": "done", "overview": "总结仍在",
                              "highlights": [], "chapters": [], "entities": [],
                              "tools": [], "takeaways": [], "sources": [], "scoring": {}})
        work = os.path.join(main.BASE, "work", vid)
        os.makedirs(os.path.join(work, "frames"))
        for rel in ("source.mp4", "audio.16k.wav", os.path.join("frames", "f_00001.jpg")):
            with open(os.path.join(work, rel), "wb") as file:
                file.write(b"x" * 12)
        result = main.system_storage_cleanup(main.StorageCleanupReq())
        self.assertTrue(result["ok"])
        self.assertEqual(result["cleaned_tasks"], 1)
        self.assertFalse(os.path.exists(os.path.join(work, "source.mp4")))
        self.assertFalse(os.path.exists(os.path.join(work, "audio.16k.wav")))
        self.assertFalse(os.path.exists(os.path.join(work, "frames")))
        self.assertEqual([s["text"] for s in db.get_timeline(vid)["segments"]],
                         ["字幕仍在"])
        self.assertEqual(db.get_summary(vid)["overview"], "总结仍在")

    def test_diarization_list_reports_installed_models(self):
        models_root = os.path.join(self.temp.name, "models")
        target = os.path.join(models_root, main.model_manager.DIARIZATION_SUBDIR)
        os.makedirs(target)
        with open(os.path.join(target, "segmentation.onnx"), "wb") as file:
            file.write(b"model")
        with mock.patch.object(main, "_models_root", return_value=models_root):
            payload = main.list_diarization_models()
        by_key = {row["key"]: row for row in payload["models"]}
        self.assertTrue(by_key["segmentation"]["installed"])
        self.assertFalse(by_key["embedding"]["installed"])
        self.assertEqual(payload["progress"]["status"], "idle")

    def test_diarization_download_requires_consent(self):
        with self.assertRaises(main.HTTPException) as caught:
            main.download_diarization_models(main.DiarizationDownloadReq())
        self.assertEqual(caught.exception.status_code, 400)

    def test_diarization_download_runs_in_background_and_reports_progress(self):
        def fake_download(models_dir, on_progress=None, should_stop=None,
                          consent_accepted=False, catalog=None, timeout=60):
            on_progress({"file": "segmentation.onnx", "downloaded_bytes": 5,
                         "total_bytes": 10, "percent": 50.0})
            return [{"file": "segmentation.onnx", "path": "x", "skipped": False}]

        with mock.patch.object(main, "_models_root", return_value=self.temp.name), \
                mock.patch.object(main.model_manager, "download_diarization_models",
                                  side_effect=fake_download):
            result = main.download_diarization_models(
                main.DiarizationDownloadReq(consent_accepted=True))
            self.assertTrue(result["started"])
            deadline = time.time() + 3
            while time.time() < deadline:
                progress = main.diarization_download_progress()
                if progress["status"] != "running":
                    break
                time.sleep(0.01)
        progress = main.diarization_download_progress()
        self.assertEqual(progress["status"], "done")
        self.assertEqual(progress["percent"], 100.0)
        self.assertEqual(progress["error"], "")
        self.assertEqual(progress["files"][0]["file"], "segmentation.onnx")

    def test_diarization_download_failure_is_reported(self):
        def fake_download(*args, **kwargs):
            raise RuntimeError("网络中断")

        with mock.patch.object(main, "_models_root", return_value=self.temp.name), \
                mock.patch.object(main.model_manager, "download_diarization_models",
                                  side_effect=fake_download):
            main.download_diarization_models(
                main.DiarizationDownloadReq(consent_accepted=True))
            deadline = time.time() + 3
            while time.time() < deadline:
                if main.diarization_download_progress()["status"] != "running":
                    break
                time.sleep(0.01)
        progress = main.diarization_download_progress()
        self.assertEqual(progress["status"], "failed")
        self.assertIn("网络中断", progress["error"])


class TermsTest(_ApiBase):
    def test_put_and_get_terms_dedupes_and_writes_utf8(self):
        payload = main.put_terms(main.TermsReq(terms=["AI", "ai", "Claude", " "]))
        self.assertEqual(payload["terms"], ["AI", "Claude"])
        self.assertEqual(main.get_terms(),
                         {"terms": ["AI", "Claude"], "count": 2})
        with open(self.terms_path, encoding="utf-8") as file:
            self.assertEqual(file.read(), "AI\nClaude\n")

    def test_add_terms_from_video_entities_dedupes_existing(self):
        vid = self._video()
        db.save_entities(vid, [
            {"type": "term", "value": "实体甲", "start": 1.0, "meta": {}},
            {"type": "link", "value": "实体乙", "start": 2.0, "meta": {}},
        ])
        main.put_terms(main.TermsReq(terms=["实体甲"]))
        payload = main.add_terms(main.TermsAddReq(vid=vid))
        self.assertEqual(payload["added"], ["实体乙"])
        self.assertEqual(payload["terms"], ["实体甲", "实体乙"])
        with self.assertRaises(main.HTTPException) as caught:
            main.add_terms(main.TermsAddReq(vid="missing"))
        self.assertEqual(caught.exception.status_code, 404)

    def test_terms_validation_limits(self):
        with self.assertRaises(main.HTTPException):
            main.put_terms(main.TermsReq(terms=["x" * (main.TERM_MAX_LEN + 1)]))
        with self.assertRaises(main.HTTPException):
            main.add_terms(main.TermsAddReq())

    def test_terms_filter_dirty_urls_and_licenses_on_save_and_add(self):
        payload = main.put_terms(main.TermsReq(terms=[
            "DeepSeek",
            "https://firecrawl.dev",
            "http://127.0.0.1.7801",
            "CC BY-NC-SA 4.0",
            "BY-NC-SA",
            "Cano => Kano",
        ]))
        self.assertEqual(payload["terms"], ["DeepSeek", "Cano => Kano"])
        self.assertEqual(payload["skipped_count"], 4)

        vid = self._video()
        db.save_entities(vid, [
            {"type": "link", "value": "https://space.bilibili.com/386992101", "start": 1.0, "meta": {}},
            {"type": "term", "value": "ComfyUI", "start": 2.0, "meta": {}},
        ])
        added = main.add_terms(main.TermsAddReq(vid=vid))
        self.assertEqual(added["added"], ["ComfyUI"])
        self.assertNotIn("https://space.bilibili.com/386992101", added["terms"])


class ExportQaBatchTest(_ApiBase):
    def _export_video(self):
        vid = self._video(title="导出 / 测试", duration=125.0)
        db.append_segment(vid, {"start": 1.0, "end": 2.5, "text": "第一句"},
                          0, speaker="0")
        db.append_segment(vid, {"start": 65.0, "end": 66.0, "text": "第二句"},
                          1, speaker="1")
        db.save_summary(vid, {
            "status": "done", "model": "m", "provider": "p", "overview": "概要内容",
            "highlights": [{"text": "要点", "t": 1, "score": 90}],
            "chapters": [], "entities": [], "tools": [], "takeaways": [], "sources": [],
            "scoring": {},
        })
        return vid

    def test_export_all_formats_with_rfc5987_filename(self):
        vid = self._export_video()
        expectations = {
            "md": ("text/markdown", "# "),
            "srt": ("application/x-subrip", "00:00:01,000 --> 00:00:02,500"),
            "vtt": ("text/vtt", "WEBVTT"),
            "txt": ("text/plain", "# "),
        }
        for fmt, (media_type, marker) in expectations.items():
            with self.subTest(fmt=fmt):
                response = main.export_video(vid, fmt)
                body = response.body.decode("utf-8")
                self.assertEqual(response.media_type, media_type)
                self.assertIn(marker, body)
                disposition = response.headers["content-disposition"]
                self.assertTrue(disposition.startswith("attachment;"))
                self.assertIn("filename*=UTF-8''", disposition)
                self.assertIn("%", disposition)

    def test_export_rejects_unknown_format_and_missing_video(self):
        vid = self._video()
        with self.assertRaises(main.HTTPException) as caught:
            main.export_video(vid, "pdf")
        self.assertEqual(caught.exception.status_code, 400)
        with self.assertRaises(main.HTTPException) as caught:
            main.export_video("0" * 12, "md")
        self.assertEqual(caught.exception.status_code, 404)

    def test_export_video_file_downloads_original_video(self):
        vid = self._export_video()
        video = os.path.join(self.temp.name, "clip.mp4")
        with open(video, "wb") as f:
            f.write(b"\x00" * 16)
        with mock.patch.object(main, "_allowed_stream_path", return_value=video):
            response = main.export_video_file(vid)
        self.assertEqual(response.path, video)
        self.assertIn("attachment", response.headers["content-disposition"])
        self.assertIn(".mp4", response.headers["content-disposition"])

    def test_export_video_file_missing_video_404(self):
        vid = self._video()
        with mock.patch.object(main, "_allowed_stream_path", return_value=None):
            with self.assertRaises(main.HTTPException) as caught:
                main.export_video_file(vid)
        self.assertEqual(caught.exception.status_code, 404)

    def test_reveal_opens_video_folder(self):
        vid = self._export_video()
        video = os.path.join(self.temp.name, "clip.mp4")
        with open(video, "wb") as f:
            f.write(b"x")
        db.update(vid, video_path=video)
        opened = []

        def fake_startfile(path):
            opened.append(path)

        with mock.patch.object(main.os, "startfile", fake_startfile):
            result = main.reveal_in_folder(vid)
        self.assertTrue(result["ok"])
        self.assertEqual(opened, [self.temp.name])

    def test_delete_all_removes_all_videos(self):
        a = self._video(title="甲", source="local://commercial-a")
        b = self._video(title="乙", source="local://commercial-b")
        with mock.patch.object(main, "_safe_remove_workdir", return_value=(True, "")):
            result = main.remove_all()
        self.assertTrue(result["ok"])
        self.assertEqual(result["deleted"], 2)
        self.assertIsNone(db.get(a))
        self.assertIsNone(db.get(b))

    def test_qa_endpoints_roundtrip_and_clear(self):
        vid = self._video()
        db.append_segment(vid, {"start": 0.0, "end": 1.0, "text": "成本讨论"}, 0)

        def fake_ask(vid_arg, question, history=None):
            self.assertEqual(vid_arg, vid)
            self.assertEqual(question, "成本是多少？")
            self.assertEqual(history, [])
            db.append_qa_message(vid_arg, "user", question)
            db.append_qa_message(vid_arg, "assistant", "成本是 10 元 [00:01]",
                                 citations=[{"label": "00:01", "t": 1}])
            return {"answer": "成本是 10 元 [00:01]",
                    "citations": [{"label": "00:01", "t": 1}],
                    "model": "m", "provider": "p", "usage": {}}

        with mock.patch.object(llm_summary, "ask_video", side_effect=fake_ask):
            result = main.ask_qa(vid, main.QaReq(question="成本是多少？"))
        self.assertEqual(result["citations"][0]["t"], 1)
        messages = main.list_qa(vid)["messages"]
        self.assertEqual([row["role"] for row in messages], ["user", "assistant"])
        self.assertEqual(main.clear_qa(vid), {"ok": True, "deleted": 2})
        self.assertEqual(main.list_qa(vid)["messages"], [])

    def test_qa_rejects_blank_question_and_unknown_video(self):
        vid = self._video()
        with self.assertRaises(main.HTTPException) as caught:
            main.ask_qa(vid, main.QaReq(question="   "))
        self.assertEqual(caught.exception.status_code, 400)
        with self.assertRaises(main.HTTPException) as caught:
            main.list_qa("0" * 12)
        self.assertEqual(caught.exception.status_code, 404)

    def test_batch_import_isolates_per_item_failures(self):
        def fake_create(req):
            if "reused" in req.url:
                return {"id": "a" * 12, "platform": "local", "title": "已有",
                        "tags": [], "reused": True}
            if "http-409" in req.url:
                raise main.HTTPException(409, "该视频正在处理中")
            if "boom" in req.url:
                raise RuntimeError("解析失败")
            return {"id": "b" * 12, "platform": "local", "title": "新建", "tags": []}

        urls = ["local://reused", "local://http-409", "local://boom",
                "local://fresh"]
        with mock.patch.object(main, "create", side_effect=fake_create):
            payload = main.batch_create(main.BatchCreateReq(urls=urls))
        self.assertEqual(payload["created"], 1)
        self.assertEqual(payload["reused"], 1)
        self.assertEqual(len(payload["errors"]), 2)
        self.assertEqual([item["ok"] for item in payload["items"]],
                         [True, False, False, True])
        self.assertEqual(payload["items"][1]["status"], 409)

    def test_batch_import_limits(self):
        with self.assertRaises(main.HTTPException):
            main.batch_create(main.BatchCreateReq(urls=[]))
        with self.assertRaises(main.HTTPException):
            main.batch_create(main.BatchCreateReq(
                urls=[f"local://{i}" for i in range(main.BATCH_IMPORT_MAX + 1)]))

    def test_parse_playlist_returns_collection_items(self):
        parsed = {"is_collection": True, "title": "合集",
                  "items": [{"index": 1, "title": "P1", "url": "https://b23.tv/x",
                             "duration": 1.0}]}
        with mock.patch.object(main.metadata, "parse_bilibili_playlist",
                               return_value=parsed) as parse:
            self.assertEqual(main.parse_playlist(main.PlaylistReq(url="https://b23.tv/x")),
                             parsed)
        parse.assert_called_once_with("https://b23.tv/x")
        with self.assertRaises(main.HTTPException):
            main.parse_playlist(main.PlaylistReq(url=" "))

    def test_frame_listing_and_serving_with_strict_paths(self):
        vid = self._video(duration=10.0)
        frame_dir = os.path.join(main.BASE, "work", vid, "frames")
        os.makedirs(frame_dir)
        for name in ("f_00001.jpg", "f_00003.jpg", "junk.jpg"):
            with open(os.path.join(frame_dir, name), "wb") as file:
                file.write(b"jpg")
        listing = main.list_frames(vid)
        self.assertEqual([item["name"] for item in listing["items"]],
                         ["f_00001.jpg", "f_00003.jpg"])
        self.assertEqual(listing["items"][0]["t"], 0.0)
        self.assertEqual(listing["items"][1]["t"], 10.0)
        response = main.get_frame(vid, "f_00001.jpg")
        self.assertEqual(os.path.realpath(response.path),
                         os.path.realpath(os.path.join(frame_dir, "f_00001.jpg")))
        self.assertEqual(response.media_type, "image/jpeg")
        for bad in ("f_1.jpg", "f_00001.png", "../f_00001.jpg", "f_00001.jpg/.."):
            with self.subTest(bad=bad):
                with self.assertRaises(main.HTTPException) as caught:
                    main.get_frame(vid, bad)
                self.assertEqual(caught.exception.status_code, 404)

    def test_frame_listing_unknown_video(self):
        with self.assertRaises(main.HTTPException):
            main.list_frames("0" * 12)
        with self.assertRaises(main.HTTPException):
            main.get_frame("0" * 12, "f_00001.jpg")

    def test_new_routes_are_registered_and_parse_http_parameters(self):
        vid = self._export_video()
        host = [(b"host", b"127.0.0.1:8000")]
        json_headers = host + [(b"content-type", b"application/json")]

        def get(path, query_string=b""):
            return asyncio.run(_asgi_call("GET", path, host, query_string=query_string))

        def send(method, path, payload=None):
            body = json.dumps(payload or {}).encode("utf-8")
            return asyncio.run(_asgi_call(method, path, json_headers, body=body))

            status, body = get("/api/system/info")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["version"], "2.1.3")
        with mock.patch.object(main.pipeline, "load_config", return_value={}), \
                mock.patch.object(env_check, "check_environment", return_value={}):
            self.assertEqual(get("/api/system/environment")[0], 200)
        with mock.patch.object(main, "_models_root", return_value=self.temp.name), \
                mock.patch.object(env_check, "storage_stats", return_value={}):
            self.assertEqual(get("/api/system/storage")[0], 200)
            self.assertEqual(get("/api/models/diarization")[0], 200)
        self.assertEqual(get("/api/search-providers")[0], 200)
        self.assertEqual(get("/api/summary-templates")[0], 200)
        self.assertEqual(get("/api/terms")[0], 200)
        self.assertEqual(send("PUT", "/api/terms", {"terms": ["ASR"]})[0], 200)
        with mock.patch.object(websearch, "test_connection", return_value=True):
            self.assertEqual(send("POST", "/api/settings/test-search", {
                "values": {"search_provider": "bocha",
                           "search_api_key": "draft"}})[0], 200)
        self.assertEqual(get(f"/api/videos/{vid}/qa")[0], 200)
        self.assertEqual(get(f"/api/videos/{vid}/frames")[0], 200)
        status, body = get(f"/api/videos/{vid}/export", b"fmt=txt")
        self.assertEqual(status, 200)
        self.assertIn(b"#", body, "txt 导出必须与 md 相同内容（Markdown），不再是逐字稿")
        with mock.patch.object(main, "create", return_value={
                "id": "c" * 12, "platform": "local", "title": "x", "tags": []}):
            self.assertEqual(send("POST", "/api/videos/batch", {
                "urls": ["local://x"]})[0], 200)
        with mock.patch.object(main.metadata, "parse_bilibili_playlist",
                               return_value={"is_collection": False, "items": []}):
            self.assertEqual(send("POST", "/api/parse/playlist", {
                "url": "https://b23.tv/x"})[0], 200)

    def test_delete_speaker_alias_publishes_speakers_event(self):
        vid = self._video()
        db.append_segment(vid, {"start": 0.0, "end": 1.0, "text": "你好"},
                          0, speaker="0")
        db.save_speaker_alias(vid, "0", "张三", 0, "manual", "sig", True)
        with mock.patch.object(main.events, "publish") as publish:
            result = main.delete_speaker_alias(vid, "0")
        self.assertTrue(result["ok"])
        self.assertEqual(result["removed"], 1)
        self.assertEqual(db.get_speaker_aliases(vid), [])
        publish.assert_called_once()
        self.assertEqual(publish.call_args.args[1]["type"], "speakers")
        self.assertEqual(main.delete_speaker_alias(vid, "0")["removed"], 0)


class SearchMetaAndSummaryOptionsTest(_ApiBase):
    def test_global_search_adds_video_title_and_platform(self):
        vid = db.create_video("local://search-meta", "local")
        db.update(vid, title="标题甲")
        db.append_segment(vid, {"start": 1.0, "end": 2.0, "text": "命中词"}, 0)
        items = main.search(q="命中词", src="asr")["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["video_title"], "标题甲")
        self.assertEqual(items[0]["platform"], "local")
        scoped = main.search(q="命中词", vid=vid, src="asr")["items"]
        self.assertNotIn("video_title", scoped[0])

    def test_summarize_forwards_template_and_custom_prompt(self):
        vid = self._video()
        db.append_segment(vid, {"start": 0.0, "end": 1.0, "text": "内容"}, 0)
        calls = []

        def fake(vid_arg, template=None, custom_prompt=None):
            calls.append((vid_arg, template, custom_prompt))
            return {"status": "done", "overview": "新总结"}

        with mock.patch.object(llm_summary, "summarize", side_effect=fake):
            result = main.summarize(vid, template="study",
                                    custom_prompt="突出价格")
        self.assertEqual(result["overview"], "新总结")
        self.assertEqual(calls, [(vid, "study", "突出价格")])

    def test_summarize_cache_is_sensitive_to_template_and_prompt(self):
        vid = self._video()
        db.append_segment(vid, {"start": 0.0, "end": 1.0, "text": "内容"}, 0)
        timeline = db.get_timeline(vid)
        digest = llm_summary.input_digest(timeline)

        def save(digest_value):
            db.save_summary(vid, {
                "status": "done", "overview": "缓存总结", "model": "old",
                "provider": "test", "highlights": [], "chapters": [], "entities": [],
                "tools": [], "takeaways": [], "sources": [],
                "scoring": {"segments_total": 1, "ocr_total": 0, "visual_total": 0,
                            "input_digest": digest_value},
            })

        save(digest)
        with mock.patch.object(llm_summary, "summarize") as generate:
            self.assertEqual(main.summarize(vid)["overview"], "缓存总结")
        generate.assert_not_called()

        with mock.patch.object(llm_summary, "summarize",
                               return_value={"status": "done", "overview": "模板总结"}) as generate:
            main.summarize(vid, template="study")
        generate.assert_called_once_with(vid, template="study", custom_prompt="")

        save(llm_summary.input_digest(timeline, template="study",
                                      custom_prompt="突出价格"))
        with mock.patch.object(llm_summary, "summarize") as generate:
            result = main.summarize(vid, template="study",
                                    custom_prompt="突出价格")
        generate.assert_not_called()
        self.assertEqual(result["overview"], "缓存总结")

    def test_summarize_rejects_unknown_template_and_long_prompt(self):
        vid = self._video()
        with self.assertRaises(main.HTTPException):
            main.summarize(vid, template="unknown")
        with self.assertRaises(main.HTTPException):
            main.summarize(
                vid, custom_prompt="x" * (llm_summary.CUSTOM_PROMPT_MAX_CHARS + 1))

    def test_summarize_without_explicit_options_keeps_legacy_call_signature(self):
        vid = self._video()
        with mock.patch.object(llm_summary, "summarize",
                               return_value={"status": "done"}) as generate:
            main.summarize(vid)
        generate.assert_called_once_with(vid)


if __name__ == "__main__":
    unittest.main()
