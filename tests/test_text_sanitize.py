# -*- coding: utf-8 -*-
"""错误文本脱敏：API Key / Bearer / 查询参数在落库与写日志前必须被遮蔽。"""
import logging
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import text_sanitize


class TextSanitizeTest(unittest.TestCase):
    def test_bearer_token_is_redacted(self):
        text = "request failed: Authorization: Bearer sk-live-abcdef123456"
        cleaned = text_sanitize.sanitize(text)
        self.assertNotIn("sk-live-abcdef123456", cleaned)
        self.assertIn("Bearer ***", cleaned)

    def test_api_key_assignment_is_redacted(self):
        cases = (
            "api_key=sk-test-1234567890",
            '{"api_key": "sk-json-1234567890"}',
            "search_api_key: abcdef123456",
            "https://api.example.com/v1?key=secret123456&model=x",
        )
        for text in cases:
            with self.subTest(text=text):
                cleaned = text_sanitize.sanitize(text)
                self.assertNotIn("1234567890", cleaned)
                self.assertNotIn("secret123456", cleaned)

    def test_normal_text_is_not_over_redacted(self):
        text = "本次 Token：输入 100 · 输出 50；token 用量统计正常"
        self.assertEqual(text_sanitize.sanitize(text), text)

    def test_logging_filter_redacts_message_and_args(self):
        secret = "sk-live-abcdef123456"
        record = logging.LogRecord(
            "test", logging.ERROR, __file__, 1,
            "调用失败 api_key=%s", (secret,), None)
        text_sanitize.RedactFilter().filter(record)
        self.assertNotIn(secret, record.getMessage())


if __name__ == "__main__":
    unittest.main()
