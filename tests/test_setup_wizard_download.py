# -*- coding: utf-8 -*-
"""说话人模型下载取消端点（向导需要）：后台线程协作取消 + 进度终态。

全部使用临时数据库、临时目录与假下载函数；不联网、不启动真实服务。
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

CANCEL_PATH = "/api/models/diarization/cancel"
DOWNLOAD_PATH = "/api/models/diarization/download"
PROGRESS_PATH = "/api/models/diarization/progress"


def _scope(method="GET", path="/api/x", headers=None):
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": b"",
        "root_path": "",
        "headers": headers or [],
        "server": ("127.0.0.1", 8000),
        "client": ("127.0.0.1", 12345),
    }


async def _asgi_call(method="GET", path="/api/x", headers=None, body=b""):
    messages = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        messages.append(message)

    await main.app(_scope(method=method, path=path, headers=headers), receive, send)
    status = next(m["status"] for m in messages if m["type"] == "http.response.start")
    payload = b"".join(m.get("body", b"") for m in messages
                       if m["type"] == "http.response.body")
    return status, payload


class _DownloadsBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-download-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        self.old_base = main.BASE
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        main.BASE = self.temp.name
        self.addCleanup(self._restore)
        env = mock.patch.dict(os.environ, {"AIVIDEO_APP_TOKEN": ""})
        env.start()
        self.addCleanup(env.stop)
        # 模块级进度/取消标志在每个用例前复位，避免用例之间串状态。
        with main._DIARIZATION_LOCK:
            main._DIARIZATION_PROGRESS.update(
                status="idle", percent=0.0, downloaded_bytes=0, total_bytes=0,
                file="", files=[], error="", cancelled=False,
                started_at="", finished_at="")
        main._DIARIZATION_CANCEL.clear()
        db.init()

    def _restore(self):
        db.DB_PATH = self.old_db_path
        main.BASE = self.old_base
        main._DIARIZATION_CANCEL.clear()

    def _wait_terminal(self, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            progress = main.diarization_download_progress()
            if progress["status"] != "running":
                return progress
            time.sleep(0.01)
        return main.diarization_download_progress()

    def test_cancel_when_idle_is_a_noop(self):
        status, payload = asyncio.run(_asgi_call(
            "POST", CANCEL_PATH, [(b"host", b"127.0.0.1:8000")]))
        self.assertEqual(status, 200)
        data = json.loads(payload)
        self.assertTrue(data["ok"])
        self.assertFalse(data["cancelled"])
        self.assertFalse(main._DIARIZATION_CANCEL.is_set())

    def test_cancel_running_download_marks_cancelled(self):
        def fake_download(models_dir, on_progress=None, should_stop=None,
                          consent_accepted=False, catalog=None, timeout=60):
            on_progress({"file": "embedding.onnx", "downloaded_bytes": 17_000_000,
                         "total_bytes": 34_293_000, "percent": 50.0})
            deadline = time.time() + 5
            while time.time() < deadline:
                if callable(should_stop) and should_stop():
                    raise main.model_manager.DownloadCancelled("已取消")
                time.sleep(0.005)
            raise AssertionError("取消标志未在 5 秒内生效")

        with mock.patch.object(main, "_models_root", return_value=self.temp.name), \
                mock.patch.object(main.model_manager, "download_diarization_models",
                                  side_effect=fake_download):
            started = main.download_diarization_models(
                main.DiarizationDownloadReq(consent_accepted=True))
            self.assertTrue(started["started"])
            status, payload = asyncio.run(_asgi_call(
                "POST", CANCEL_PATH, [(b"host", b"127.0.0.1:8000")]))
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(payload)["cancelled"])
            self.assertTrue(main._DIARIZATION_CANCEL.is_set())
            progress = self._wait_terminal()

        # 兼容现有前端：终态仍是 failed，但带 cancelled 标记与可读原因。
        self.assertEqual(progress["status"], "failed")
        self.assertTrue(progress["cancelled"])
        self.assertEqual(progress["percent"], 50.0)
        self.assertIn("已取消", progress["error"])

    def test_new_download_clears_previous_cancel_flag(self):
        main._DIARIZATION_CANCEL.set()

        def fake_download(models_dir, on_progress=None, should_stop=None,
                          consent_accepted=False, catalog=None, timeout=60):
            on_progress({"file": "segmentation.onnx", "downloaded_bytes": 1,
                         "total_bytes": 1, "percent": 100.0})
            return [{"file": "segmentation.onnx", "path": "x", "skipped": False}]

        with mock.patch.object(main, "_models_root", return_value=self.temp.name), \
                mock.patch.object(main.model_manager, "download_diarization_models",
                                  side_effect=fake_download):
            main.download_diarization_models(
                main.DiarizationDownloadReq(consent_accepted=True))
            progress = self._wait_terminal()
        self.assertFalse(main._DIARIZATION_CANCEL.is_set())
        self.assertEqual(progress["status"], "done")

    def test_cancel_endpoint_requires_token_when_configured(self):
        with mock.patch.dict(os.environ, {"AIVIDEO_APP_TOKEN": "shell-token"}):
            status, _ = asyncio.run(_asgi_call(
                "POST", CANCEL_PATH, [(b"host", b"127.0.0.1:8000")]))
            self.assertEqual(status, 403)
            status, _ = asyncio.run(_asgi_call(
                "POST", CANCEL_PATH,
                [(b"host", b"127.0.0.1:8000"), (b"x-app-token", b"shell-token")]))
            self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
