# -*- coding: utf-8 -*-
"""本机上传与流式 HTTP 端点回归。"""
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
import runtime_paths


def _response_text(response):
    async def collect():
        return "".join([chunk async for chunk in response.body_iterator])
    return asyncio.run(collect())


def _scope(method="GET", path="/api/x", headers=None, body=b"", query_string=b""):
    return {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "scheme": "http", "path": path,
        "raw_path": path.encode(), "query_string": query_string,
        "root_path": "", "headers": headers or [],
        "server": ("127.0.0.1", 8000), "client": ("127.0.0.1", 12345),
    }


async def _call(method, path, body=b"", headers=None, query_string=b""):
    messages = []
    sent = False

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        messages.append(message)

    await main.app(_scope(method, path, headers, body, query_string), receive, send)
    status = next(m["status"] for m in messages if m["type"] == "http.response.start")
    response_body = b"".join(m.get("body", b"") for m in messages
                             if m["type"] == "http.response.body")
    return status, response_body


class _Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-stream-api-")
        self.addCleanup(self.temp.cleanup)
        self.old_db = db.DB_PATH
        self.old_base = main.BASE
        self.old_paths = runtime_paths.paths()
        self.addCleanup(self._restore)
        db.DB_PATH = os.path.join(self.temp.name, "app.db")
        main.BASE = self.temp.name
        runtime_paths.configure(data_dir=self.temp.name, cache_dir=os.path.join(self.temp.name, "cache"))
        db.init()
        db.save_settings({"setup_completed": True, "privacy_accepted": True,
                          "copyright_accepted": True})

    def _restore(self):
        db.DB_PATH = self.old_db
        main.BASE = self.old_base
        runtime_paths.configure(
            program_dir=self.old_paths["program_dir"], data_dir=self.old_paths["data_dir"],
            cache_dir=self.old_paths["cache_dir"], models_dir=self.old_paths["models_dir"])

    def _video(self):
        vid = db.create_video("local://stream-" + self.id(), "local")
        db.update(vid, status="done")
        db.append_segment(vid, {"start": 0.0, "end": 2.0, "text": "测试内容"}, 0)
        return vid


class UploadRouteTest(_Base):
    def test_octet_stream_upload_returns_real_local_path(self):
        status, body = asyncio.run(_call(
            "POST", "/api/uploads", b"fake-video",
            headers=[(b"host", b"127.0.0.1:8000"),
                     (b"content-type", b"application/octet-stream")],
            query_string=b"filename=demo.mp4"))
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertTrue(payload["ok"])
        self.assertTrue(os.path.isfile(payload["path"]))
        self.assertTrue(os.path.isabs(payload["path"]))
        self.assertTrue(payload["path"].startswith(os.path.join(self.temp.name, "imports")))

    def test_upload_rejects_non_media(self):
        status, body = asyncio.run(_call(
            "POST", "/api/uploads", b"plain text",
            headers=[(b"host", b"127.0.0.1:8000")], query_string=b"filename=note.txt"))
        self.assertEqual(status, 400)


class StreamingRouteTest(_Base):
    def test_qa_stream_emits_sse_delta_and_done(self):
        vid = self._video()

        def fake_stream(_vid, _question, history=None):
            yield {"type": "status", "phase": "connecting"}
            yield {"type": "delta", "text": "回答"}
            yield {"type": "done", "answer": "回答[00:01]", "citations": [],
                   "model": "m", "provider": "deepseek", "usage": {}}

        with mock.patch.object(main.llm_summary, "ask_video_stream", side_effect=fake_stream):
            response = main.ask_qa_stream(vid, main.QaReq(question="问题"))
            text = _response_text(response)
        self.assertIn("data: ", text)
        self.assertIn('"type":"delta"', text)
        self.assertIn('"type":"done"', text)

    def test_summary_stream_emits_real_stage_and_final_summary(self):
        vid = self._video()
        result = {"overview": "完整总结", "status": "done", "entities": [],
                  "highlights": [], "chapters": [], "takeaways": [], "sources": [],
                  "scoring": {}}

        def fake_summary(_vid, template=None, custom_prompt=None, on_event=None):
            on_event({"type": "status", "phase": "reduce"})
            return result

        with mock.patch.object(main.llm_summary, "summarize_stream", side_effect=fake_summary):
            response = main.summarize_stream(vid, force=True)
            text = _response_text(response)
        self.assertIn('"phase":"reduce"', text)
        self.assertIn('"type":"done"', text)
        self.assertIn('"overview":"完整总结"', text)

    def test_summary_stream_error_is_an_event_not_faked_success(self):
        vid = self._video()
        with mock.patch.object(main.llm_summary, "summarize_stream",
                               side_effect=main.llm_summary.SummarizeError("上游失败")):
            response = main.summarize_stream(vid, force=True)
            text = _response_text(response)
        self.assertIn('"type":"error"', text)
        self.assertNotIn('"type":"done"', text)


if __name__ == "__main__":
    unittest.main()
