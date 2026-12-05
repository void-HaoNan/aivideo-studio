# -*- coding: utf-8 -*-
"""统一脱敏回归：响应、落库错误字段与日志都不能泄露“已配置”的密钥。

密钥来源覆盖设置表（加密存储）与环境变量；全部使用临时数据库，不联网、
不读写真实配置。
"""
import io
import json
import logging
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import db
import main
import text_sanitize

ENV_KEYS = ("DEEPSEEK_API_KEY", "DOUBAO_API_KEY", "VISION_API_KEY",
            main.APP_TOKEN_ENV)


class _RedactionBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-redact-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        self.old_base = main.BASE
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        main.BASE = self.temp.name
        self.addCleanup(self._restore)
        self.env_patch = mock.patch.dict(os.environ, {key: "" for key in ENV_KEYS})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        db.init()
        text_sanitize.reset_cache()

    def _restore(self):
        db.DB_PATH = self.old_db_path
        main.BASE = self.old_base
        text_sanitize.reset_cache()

    def _video(self, source="https://www.bilibili.com/video/BV1xx411c7mD"):
        return db.create_video(source, "bilibili")


class RedactTextTest(_RedactionBase):
    def test_saved_secret_is_redacted_even_without_key_assignment_syntax(self):
        secret = "configured-secret-9f8e7d"
        db.save_settings({"api_key": secret})
        text = text_sanitize.redact_text("上游回显了 " + secret + " 这段内容")
        self.assertNotIn(secret, text)
        self.assertIn("***", text)
        self.assertIn("上游回显了", text)

    def test_environment_secret_is_redacted(self):
        secret = "env-secret-1234567890"
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": secret}):
            text = text_sanitize.redact_text("failed: " + secret)
        self.assertNotIn(secret, text)

    def test_draft_secret_is_redacted_via_extra(self):
        draft = "draft-secret-abcdef"
        text = text_sanitize.redact_text("连接失败 " + draft, extra=(draft,))
        self.assertNotIn(draft, text)

    def test_urlencoded_and_json_escaped_variants_are_redacted(self):
        secret = "sk-live-0123456789abcdef"
        from urllib.parse import quote
        encoded = quote(secret, safe="")
        escaped = json.dumps(secret, ensure_ascii=False)[1:-1]
        db.save_settings({"api_key": secret})
        text = text_sanitize.redact_text(
            "a=%s b=%s c=%s" % (secret, encoded, escaped))
        self.assertNotIn(secret, text)
        self.assertNotIn(encoded, text)

    def test_redact_bytes_removes_configured_secret(self):
        secret = "byte-secret-123456"
        db.save_settings({"api_key": secret})
        body = json.dumps({"error": "echo " + secret}).encode("utf-8")
        cleaned = text_sanitize.redact_bytes(body)
        self.assertNotIn(secret.encode(), cleaned)
        self.assertIn(b"***", cleaned)

    def test_normal_text_is_unchanged(self):
        text = "本次 Token：输入 100 · 输出 50；token 用量统计正常"
        self.assertEqual(text_sanitize.redact_text(text), text)


class DbPersistenceRedactionTest(_RedactionBase):
    def test_video_error_is_redacted_before_write(self):
        secret = "persist-secret-123456"
        db.save_settings({"api_key": secret})
        vid = self._video()
        db.update(vid, status="failed", error="下载失败：" + secret)
        self.assertNotIn(secret, db.get(vid)["error"])
        self.assertIn("***", db.get(vid)["error"])

    def test_ocr_and_vision_errors_are_redacted_before_write(self):
        secret = "aux-secret-123456"
        db.save_settings({"vision_api_key": secret})
        vid = self._video()
        db.update(vid, ocr_error="OCR " + secret, vision_error="VISION " + secret)
        row = db.get(vid)
        self.assertNotIn(secret, row["ocr_error"])
        self.assertNotIn(secret, row["vision_error"])

    def test_summary_error_is_redacted_before_write(self):
        secret = "summary-secret-123456"
        db.save_settings({"api_key": secret})
        vid = self._video()
        db.save_summary(vid, {"status": "failed", "error": "生成失败：" + secret})
        saved = db.get_summary(vid)
        self.assertEqual(saved["status"], "failed")
        self.assertNotIn(secret, saved["error"])
        self.assertIn("***", saved["error"])


class MainResponseRedactionTest(_RedactionBase):
    def test_video_list_error_is_redacted(self):
        secret = "list-secret-123456"
        db.save_settings({"api_key": secret})
        vid = self._video()
        db.update(vid, status="failed", error="失败 " + secret)
        items = main.list_videos()["items"]
        row = next(item for item in items if item["id"] == vid)
        self.assertNotIn(secret, row["error"])

    def test_summary_endpoint_error_is_redacted(self):
        secret = "summary-api-secret-123456"
        db.save_settings({"api_key": secret})
        vid = self._video()
        db.save_summary(vid, {"status": "failed", "error": "失败 " + secret})
        payload = main.get_summary(vid)
        self.assertNotIn(secret, payload["error"])

    def test_timeline_and_event_snapshot_errors_are_redacted(self):
        secret = "snapshot-secret-123456"
        db.save_settings({"api_key": secret})
        vid = self._video()
        db.update(vid, status="failed", error="失败 " + secret)
        db.save_summary(vid, {"status": "failed", "error": "总结失败 " + secret})
        timeline_video = main.timeline(vid)["video"]
        self.assertNotIn(secret, timeline_video["error"])
        snapshot = main._event_snapshot(vid)
        self.assertNotIn(secret, snapshot["error"])
        self.assertNotIn(secret, snapshot["summary"]["error"])


class LogRedactionTest(_RedactionBase):
    def _logger(self):
        logger = logging.getLogger("aivideo-redaction-test-%s" % id(self))
        logger.propagate = False
        logger.setLevel(logging.DEBUG)
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        self.addCleanup(handler.close)
        return logger, stream

    def test_log_message_with_configured_secret_is_redacted(self):
        secret = "log-secret-123456789"
        db.save_settings({"api_key": secret})
        logger, stream = self._logger()
        text_sanitize.install_log_redaction(logger)
        logger.error("上游异常：%s", secret)
        output = stream.getvalue()
        self.assertNotIn(secret, output)
        self.assertIn("***", output)

    def test_install_is_idempotent(self):
        secret = "idempotent-secret-123456"
        db.save_settings({"api_key": secret})
        logger, stream = self._logger()
        text_sanitize.install_log_redaction(logger)
        text_sanitize.install_log_redaction(logger)
        logger.error("boom %s", secret)
        self.assertEqual(stream.getvalue().count("***"), 1)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
