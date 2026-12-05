# -*- coding: utf-8 -*-
"""配对凭据交付回归：配对码与签发令牌必须原样送达，Edge Origin 必须可配对。

历史缺陷：SecretRedactionMiddleware 的通用键名脱敏把 extension-token/pair
响应里的 token/access_token 抹成 ***，设置页拿到假码、插件拿到假 Bearer，
配对必然报“配对码无效”；_is_extension_origin 只认 chrome-extension://，
Edge 的 extension:// Origin 被当作跨站写入拒绝。
"""
import asyncio
import json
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

TOKEN = "pairing-delivery-test-token"
CHROME_ORIGIN = "chrome-extension://" + "b" * 32
EDGE_ORIGIN = "extension://" + "c" * 32


def _scope(method, path, headers):
    return {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "path": path, "raw_path": path.encode("utf-8"),
        "query_string": b"", "root_path": "",
        "headers": headers or [], "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8000), "scheme": "http",
    }


async def _asgi_call(method, path, body, headers):
    messages = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        messages.append(message)

    await main.app(_scope(method, path, headers), receive, send)
    status = next(m["status"] for m in messages
                  if m["type"] == "http.response.start")
    payload = b"".join(m.get("body", b"") for m in messages
                       if m["type"] == "http.response.body")
    return status, payload


class PairingDeliveryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-pair-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        self.old_base = main.BASE
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        main.BASE = self.temp.name
        self.addCleanup(setattr, db, "DB_PATH", self.old_db_path)
        self.addCleanup(setattr, main, "BASE", self.old_base)
        env = mock.patch.dict(os.environ, {"AIVIDEO_APP_TOKEN": TOKEN})
        env.start()
        self.addCleanup(env.stop)
        db.init()

    def call(self, method, path, payload=None, headers=None, token=True):
        raw = json.dumps(payload).encode("utf-8") if payload is not None else b""
        request_headers = [(b"host", b"127.0.0.1")]
        if token:
            request_headers.append((b"x-app-token", TOKEN.encode("utf-8")))
        if raw:
            request_headers.append((b"content-type", b"application/json"))
        request_headers.extend(headers or [])
        return asyncio.run(_asgi_call(method, path, raw, request_headers))

    def generate(self):
        status, body = self.call("POST", "/api/settings/extension-token")
        self.assertEqual(status, 200)
        return json.loads(body)["token"]

    def pair(self, code, origin):
        return self.call(
            "POST", "/api/extension/pair",
            {"token": code, "upgrade": True},
            headers=[(b"origin", origin.encode("utf-8"))], token=False)

    def test_generated_pair_code_is_delivered_unmasked(self):
        code = self.generate()
        self.assertNotIn("***", code)
        self.assertGreaterEqual(len(code), 40)

    def test_chrome_pairing_delivers_usable_bearer(self):
        code = self.generate()
        status, body = self.pair(code, CHROME_ORIGIN)
        self.assertEqual(status, 200, body)
        issued = json.loads(body)["access_token"]
        self.assertNotIn("***", issued)
        self.assertGreaterEqual(len(issued), 40)
        status, _ = self.call(
            "GET", "/api/settings", token=False,
            headers=[(b"origin", CHROME_ORIGIN.encode("utf-8")),
                     (b"authorization", ("Bearer " + issued).encode("utf-8"))])
        self.assertEqual(status, 200, "签发的 Bearer 必须能直接读设置")

    def test_edge_extension_origin_can_pair(self):
        code = self.generate()
        status, body = self.pair(code, EDGE_ORIGIN)
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["origin"], EDGE_ORIGIN)

    def test_pair_code_is_single_use(self):
        code = self.generate()
        status, _ = self.pair(code, CHROME_ORIGIN)
        self.assertEqual(status, 200)
        status, body = self.pair(code, CHROME_ORIGIN)
        self.assertEqual(status, 403)
        self.assertIn("配对码无效", json.loads(body)["detail"])

    def test_other_responses_still_redact_secrets(self):
        db.save_settings({"api_key": "sk-" + "d" * 40})
        status, body = self.call("GET", "/api/settings")
        self.assertEqual(status, 200)
        self.assertIn("***", json.loads(body)["api_key"],
                      "豁免仅限配对交付端点，其余响应脱敏不得失效")


if __name__ == "__main__":
    unittest.main()