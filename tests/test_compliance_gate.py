# -*- coding: utf-8 -*-
"""合规门禁与插件配对边界回归。

全部离线：直接调用 ASGI 应用与端点函数，使用临时 SQLite，不启动服务、不联网。
覆盖：
- completed=false 时创建任务/批量/上传返回 409，预览 /api/parse 豁免；
- setup-wizard 完成（或老装机两项接受）后解除门禁；
- accepted 三键只能由专用端点写，通用 PUT /api/settings 拒写；
- 未登记/未配对扩展 Origin 在令牌校验前收到 403“插件未配对”；
- 已配对插件的 Bearer 流程保持可用。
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
import metadata

TOKEN = "compliance-gate-test-token"
EXTENSION_ORIGIN = "chrome-extension://" + "b" * 32


def _scope(method, path, headers, query_string=b""):
    return {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "path": path, "raw_path": path.encode("utf-8"),
        "query_string": query_string, "root_path": "",
        "headers": headers or [], "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8000), "scheme": "http",
    }


async def _asgi_call(method, path, body=b"", headers=None, query_string=b""):
    messages = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        messages.append(message)

    await main.app(_scope(method, path, headers or [], query_string), receive, send)
    status = next(m["status"] for m in messages
                  if m["type"] == "http.response.start")
    payload = b"".join(m.get("body", b"") for m in messages
                       if m["type"] == "http.response.body")
    response_headers = {}
    for message in messages:
        if message.get("type") == "http.response.start":
            for key, value in message.get("headers", []):
                response_headers.setdefault(
                    key.decode("latin-1").lower(), value.decode("latin-1"))
    return status, payload, response_headers


def _json_body(payload):
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _json(body):
    return json.loads(body.decode("utf-8"))


class _GateBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-gate-")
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

    def call(self, method, path, payload=None, body=None, headers=None,
             query_string=b"", token=True):
        raw = body if body is not None else (
            _json_body(payload) if payload is not None else b"")
        request_headers = [(b"host", b"127.0.0.1")]
        if token:
            request_headers.append((b"x-app-token", TOKEN.encode("utf-8")))
        if raw:
            request_headers.append((b"content-type", b"application/json"))
        request_headers.extend(headers or [])
        return asyncio.run(_asgi_call(method, path, raw, request_headers,
                                      query_string))

    def accept_setup(self):
        db.save_settings({"setup_completed": True, "privacy_accepted": True,
                          "copyright_accepted": True})


class SetupGateTest(_GateBase):
    def test_create_task_is_rejected_until_terms_accepted(self):
        status, body, _ = self.call(
            "POST", "/api/videos", {"url": "https://example.com/video/1"})
        self.assertEqual(status, 409)
        self.assertIn("请先完成隐私与版权确认", _json(body)["detail"])
        self.assertEqual(db.list_videos(10), [],
                         "门禁拒绝不能留下 pending 任务")

    def test_batch_create_is_rejected_until_terms_accepted(self):
        status, body, _ = self.call(
            "POST", "/api/videos/batch",
            {"urls": ["https://example.com/video/1"]})
        self.assertEqual(status, 409)
        self.assertIn("请先完成隐私与版权确认", _json(body)["detail"])

    def test_upload_is_rejected_until_terms_accepted(self):
        status, body, _ = self.call(
            "POST", "/api/uploads", body=b"fake-video",
            headers=[(b"content-type", b"application/octet-stream")],
            query_string=b"filename=demo.mp4")
        self.assertEqual(status, 409)
        self.assertIn("请先完成隐私与版权确认", _json(body)["detail"])

    def test_parse_preview_is_exempt_from_gate(self):
        status, body, _ = self.call("POST", "/api/parse", {"url": ""})
        self.assertEqual(status, 400, "预览端点只做输入校验，不应被合规门禁拦截")
        self.assertNotIn("请先完成隐私与版权确认", _json(body)["detail"])

    def test_setup_wizard_completion_unblocks_create(self):
        status, _, _ = self.call(
            "POST", "/api/system/setup-wizard",
            {"privacy_accepted": True, "copyright_accepted": True})
        self.assertEqual(status, 200)
        status, body, _ = self.call("POST", "/api/videos", {"url": ""})
        self.assertEqual(status, 400)
        self.assertNotIn("请先完成隐私与版权确认", _json(body)["detail"])

    def test_legacy_two_acceptances_unblock_create(self):
        db.save_settings({"privacy_accepted": True, "copyright_accepted": True})
        status, body, _ = self.call("POST", "/api/videos", {"url": ""})
        self.assertEqual(status, 400)
        self.assertNotIn("请先完成隐私与版权确认", _json(body)["detail"])

    def test_partial_acceptance_keeps_gate_closed(self):
        db.save_settings({"privacy_accepted": True, "copyright_accepted": False})
        status, _, _ = self.call(
            "POST", "/api/videos", {"url": "https://example.com/video/1"})
        self.assertEqual(status, 409)

    def test_generic_settings_put_rejects_accepted_keys(self):
        for key in ("privacy_accepted", "copyright_accepted", "setup_completed"):
            with self.subTest(key=key):
                status, body, _ = self.call(
                    "PUT", "/api/settings", {"values": {key: True}})
                self.assertEqual(status, 400)
                self.assertIn("安装向导", _json(body)["detail"])
                self.assertFalse(db.get_setting(key), key)

    def test_generic_settings_put_still_writes_other_booleans(self):
        status, body, _ = self.call(
            "PUT", "/api/settings", {"values": {"web_search": True}})
        self.assertEqual(status, 200)
        self.assertTrue(_json(body)["web_search"])

    def test_douyin_non_work_link_is_rejected_by_preview(self):
        status, body, _ = self.call(
            "POST", "/api/parse",
            {"url": "https://www.douyin.com/user/MS4wLjABAAAA"})
        self.assertEqual(status, 400)
        self.assertIn("请粘贴作品链接", _json(body)["detail"])

    def test_douyin_non_work_link_is_rejected_before_task_creation(self):
        self.accept_setup()
        status, body, _ = self.call(
            "POST", "/api/videos",
            {"url": "https://www.douyin.com/search/%E7%8C%AB"})
        self.assertEqual(status, 400)
        self.assertIn("请粘贴作品链接", _json(body)["detail"])
        self.assertEqual(db.list_videos(10), [])

    def test_douyin_short_link_is_not_rejected_as_non_work(self):
        self.assertTrue(metadata.is_douyin_non_work_url(
            "https://www.douyin.com/user/abc"))
        self.assertFalse(metadata.is_douyin_non_work_url(
            "https://v.douyin.com/iAbCdEf/"))


class ExtensionPairingGateTest(_GateBase):
    def setUp(self):
        super().setUp()

    def test_unregistered_extension_write_gets_unpaired_before_token_check(self):
        status, body, headers = self.call(
            "POST", "/api/system/setup-wizard",
            {"privacy_accepted": True, "copyright_accepted": True},
            headers=[(b"origin", EXTENSION_ORIGIN.encode("utf-8")),
                     (b"sec-fetch-site", b"cross-site")], token=False)
        self.assertEqual(status, 403)
        self.assertEqual(_json(body)["detail"], "插件未配对")
        self.assertEqual(headers.get("access-control-allow-origin"),
                         EXTENSION_ORIGIN)

    def test_registered_but_unpaired_extension_gets_unpaired_before_token(self):
        db.save_settings({"extension_origin": EXTENSION_ORIGIN})
        status, body, _ = self.call(
            "POST", "/api/system/setup-wizard",
            {"privacy_accepted": True, "copyright_accepted": True},
            headers=[(b"origin", EXTENSION_ORIGIN.encode("utf-8")),
                     (b"sec-fetch-site", b"cross-site")], token=False)
        self.assertEqual(status, 403)
        self.assertEqual(_json(body)["detail"], "插件未配对")

    def test_paired_bearer_flow_still_reaches_endpoint(self):
        db.save_settings({"extension_origin": EXTENSION_ORIGIN,
                          "extension_token": "paired-token"})
        status, body, headers = self.call(
            "POST", "/api/system/setup-wizard",
            {"privacy_accepted": True, "copyright_accepted": True},
            headers=[(b"origin", EXTENSION_ORIGIN.encode("utf-8")),
                     (b"sec-fetch-site", b"cross-site"),
                     (b"authorization", b"Bearer paired-token")], token=False)
        self.assertEqual(status, 200, body)
        self.assertTrue(_json(body)["completed"])
        self.assertEqual(headers.get("access-control-allow-origin"),
                         EXTENSION_ORIGIN)
        self.assertTrue(db.get_setting("setup_completed"))

    def test_pair_route_is_still_reachable_without_token(self):
        status, body, _ = self.call(
            "POST", "/api/extension/pair", {"token": "wrong"},
            headers=[(b"origin", EXTENSION_ORIGIN.encode("utf-8")),
                     (b"sec-fetch-site", b"cross-site")], token=False)
        self.assertEqual(status, 403)
        self.assertEqual(_json(body)["detail"], "配对码无效或已被使用")

    def test_non_extension_origin_still_gets_token_error(self):
        status, body, _ = self.call(
            "POST", "/api/system/setup-wizard",
            {"privacy_accepted": True, "copyright_accepted": True},
            headers=[(b"origin", b"http://127.0.0.1:8000")], token=False)
        self.assertEqual(status, 403)
        self.assertEqual(_json(body)["detail"], "缺少或无效的 X-App-Token")


if __name__ == "__main__":
    unittest.main()
