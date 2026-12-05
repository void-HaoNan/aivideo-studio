# -*- coding: utf-8 -*-
"""安装向导 API：三端点、completed 兼容推断、原子写入与鉴权边界。

全部使用临时数据库与临时目录；不联网、不启动真实服务。
"""
import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import db
import main

WIZARD_FILE = "wizard-request"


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
    payload = b"".join(m.get("body", b"") for m in messages
                       if m["type"] == "http.response.body")
    return status, payload


class _WizardBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-wizard-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        self.old_base = main.BASE
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        main.BASE = self.temp.name
        self.addCleanup(self._restore)
        env = mock.patch.dict(os.environ, {"AIVIDEO_APP_TOKEN": ""})
        env.start()
        self.addCleanup(env.stop)
        db.init()

    def _restore(self):
        db.DB_PATH = self.old_db_path
        main.BASE = self.old_base


class SetupWizardStateTest(_WizardBase):
    def test_default_state_is_not_completed(self):
        state = main.setup_wizard_state()
        self.assertEqual(state, {"completed": False, "privacy_accepted": False,
                                 "copyright_accepted": False})

    def test_legacy_install_counts_as_completed_without_setup_key(self):
        db.save_settings({"privacy_accepted": True, "copyright_accepted": True})
        self.assertFalse(db.get_setting("setup_completed"))
        self.assertTrue(main.setup_wizard_state()["completed"])

    def test_partial_acceptance_is_not_completed(self):
        db.save_settings({"privacy_accepted": True, "copyright_accepted": False})
        state = main.setup_wizard_state()
        self.assertFalse(state["completed"])
        self.assertTrue(state["privacy_accepted"])
        self.assertFalse(state["copyright_accepted"])

    def test_setup_key_alone_marks_completed(self):
        db.save_settings({"setup_completed": True})
        state = main.setup_wizard_state()
        self.assertTrue(state["completed"])
        self.assertFalse(state["privacy_accepted"])

    def test_setup_keys_are_validated_as_booleans(self):
        main._validate_settings({"setup_completed": True,
                                 "privacy_accepted": True,
                                 "copyright_accepted": False})
        with self.assertRaises(main.HTTPException) as ctx:
            main._validate_settings({"setup_completed": "yes"})
        self.assertEqual(ctx.exception.status_code, 400)

    def test_get_endpoint_returns_state(self):
        status, payload = asyncio.run(_asgi_call(
            "GET", "/api/system/setup-wizard",
            [(b"host", b"127.0.0.1:8000")]))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload), {
            "completed": False, "privacy_accepted": False,
            "copyright_accepted": False})


class SetupWizardCompleteTest(_WizardBase):
    def test_post_requires_both_acceptances(self):
        for req in (main.SetupWizardReq(privacy_accepted=True, copyright_accepted=False),
                    main.SetupWizardReq(privacy_accepted=False, copyright_accepted=True),
                    main.SetupWizardReq()):
            with self.subTest(req=req):
                with self.assertRaises(main.HTTPException) as ctx:
                    main.complete_setup_wizard(req)
                self.assertEqual(ctx.exception.status_code, 400)
        self.assertFalse(db.get_setting("setup_completed"))
        self.assertFalse(db.get_setting("privacy_accepted"))
        self.assertFalse(db.get_setting("copyright_accepted"))

    def test_post_writes_three_keys_in_one_atomic_call(self):
        with mock.patch.object(main, "_save_settings_atomic",
                               wraps=main._save_settings_atomic) as save:
            result = main.complete_setup_wizard(
                main.SetupWizardReq(privacy_accepted=True, copyright_accepted=True))
        save.assert_called_once()
        self.assertEqual(save.call_args.args[0], {
            "setup_completed": True, "privacy_accepted": True,
            "copyright_accepted": True})
        self.assertEqual(result, {"completed": True, "privacy_accepted": True,
                                  "copyright_accepted": True})
        settings = db.get_settings()
        self.assertTrue(settings["setup_completed"])
        self.assertTrue(settings["privacy_accepted"])
        self.assertTrue(settings["copyright_accepted"])

    def test_failed_write_leaves_no_partial_settings(self):
        with mock.patch.object(main, "_save_settings_atomic",
                               side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                main.complete_setup_wizard(
                    main.SetupWizardReq(privacy_accepted=True, copyright_accepted=True))
        settings = db.get_settings()
        self.assertFalse(settings["setup_completed"])
        self.assertFalse(settings["privacy_accepted"])
        self.assertFalse(settings["copyright_accepted"])

    def test_post_endpoint_accepts_body(self):
        status, payload = asyncio.run(_asgi_call(
            "POST", "/api/system/setup-wizard",
            [(b"host", b"127.0.0.1:8000"), (b"content-type", b"application/json")],
            body=json.dumps({"privacy_accepted": True,
                             "copyright_accepted": True}).encode("utf-8")))
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(payload)["completed"])

    def test_post_endpoint_rejects_missing_acceptance(self):
        status, _ = asyncio.run(_asgi_call(
            "POST", "/api/system/setup-wizard",
            [(b"host", b"127.0.0.1:8000"), (b"content-type", b"application/json")],
            body=json.dumps({"privacy_accepted": True,
                             "copyright_accepted": False}).encode("utf-8")))
        self.assertEqual(status, 400)


class SetupWizardReopenTest(_WizardBase):
    def test_reopen_writes_request_file(self):
        before = time.time()
        result = main.reopen_setup_wizard()
        after = time.time()
        self.assertEqual(result, {"ok": True})
        path = os.path.join(main._data_dir(), WIZARD_FILE)
        self.assertTrue(os.path.isfile(path))
        with open(path, encoding="utf-8") as file:
            payload = json.load(file)
        self.assertIsInstance(payload["requested_at"], float)
        self.assertGreaterEqual(payload["requested_at"], before)
        self.assertLessEqual(payload["requested_at"], after)
        leftovers = [name for name in os.listdir(main._data_dir())
                     if name.startswith(WIZARD_FILE) and name != WIZARD_FILE]
        self.assertEqual(leftovers, [])

    def test_reopen_endpoint_returns_ok(self):
        status, payload = asyncio.run(_asgi_call(
            "POST", "/api/system/setup-wizard/reopen",
            [(b"host", b"127.0.0.1:8000"), (b"content-length", b"0")]))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload), {"ok": True})


class SetupWizardAuthTest(_WizardBase):
    def test_endpoints_require_app_token(self):
        with mock.patch.dict(os.environ, {"AIVIDEO_APP_TOKEN": "shell-token"}):
            status, _ = asyncio.run(_asgi_call(
                "GET", "/api/system/setup-wizard",
                [(b"host", b"127.0.0.1:8000")]))
            self.assertEqual(status, 403)
            status, _ = asyncio.run(_asgi_call(
                "POST", "/api/system/setup-wizard",
                [(b"host", b"127.0.0.1:8000"), (b"content-type", b"application/json")],
                body=json.dumps({"privacy_accepted": True,
                                 "copyright_accepted": True}).encode("utf-8")))
            self.assertEqual(status, 403)
            status, _ = asyncio.run(_asgi_call(
                "POST", "/api/system/setup-wizard/reopen",
                [(b"host", b"127.0.0.1:8000")]))
            self.assertEqual(status, 403)
            status, payload = asyncio.run(_asgi_call(
                "GET", "/api/system/setup-wizard",
                [(b"host", b"127.0.0.1:8000"), (b"x-app-token", b"shell-token")]))
            self.assertEqual(status, 200)
            self.assertIn("completed", json.loads(payload))
            status, _ = asyncio.run(_asgi_call(
                "GET", "/api/system/setup-wizard",
                [(b"host", b"127.0.0.1:8000")],
                query_string=b"app_token=shell-token"))
            self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
