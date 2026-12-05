# -*- coding: utf-8 -*-
"""图文图片下载重试与错误记录：不再静默吞掉单张失败。"""
import asyncio
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import douyin_grab

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 56


class _Response:
    def __init__(self, ok=True, status=200, body=PNG):
        self.ok = ok
        self.status = status
        self._body = body
        self.headers = {"content-type": "image/png"}

    async def body(self):
        return self._body


class _Request:
    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    async def get(self, url, headers=None, timeout=None):
        self.calls += 1
        action = self.script.pop(0) if self.script else _Response()
        if isinstance(action, Exception):
            raise action
        return action


def _ctx(request):
    class _Ctx:
        pass
    ctx = _Ctx()
    ctx.request = request
    return ctx


def _asset(order=1):
    return {"kind": "image", "order": order,
            "source_url": "https://img.example/%d.png" % order}


class ImageRetryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="douyin-img-retry-")
        self.addCleanup(self.temp.cleanup)

    def _run(self, script, assets):
        request = _Request(script)
        saved = asyncio.run(douyin_grab.save_content_images(
            _ctx(request), assets, self.temp.name, workdir=self.temp.name))
        return saved, request

    def test_transient_failure_retries_and_succeeds(self):
        asset = _asset()
        saved, request = self._run(
            [TimeoutError("timed out"), _Response()], [asset])
        self.assertEqual(saved, 1)
        self.assertEqual(request.calls, 2)
        self.assertTrue(asset["saved"])
        self.assertNotIn("error", asset)

    def test_permanent_failure_records_error_and_continues(self):
        first, second = _asset(1), _asset(2)
        saved, _ = self._run(
            [TimeoutError("timed out"), TimeoutError("timed out"),
             TimeoutError("timed out"), _Response()], [first, second])
        self.assertEqual(saved, 1)
        self.assertFalse(first["saved"])
        self.assertIn("timed out", first["error"])
        self.assertTrue(second["saved"])

    def test_http_error_status_is_recorded(self):
        asset = _asset()
        saved, request = self._run(
            [_Response(ok=False, status=403),
             _Response(ok=False, status=403),
             _Response(ok=False, status=403)], [asset])
        self.assertEqual(saved, 0)
        self.assertEqual(request.calls, 3)
        self.assertEqual(asset["error"], "HTTP 403")

    def test_invalid_image_data_is_recorded(self):
        asset = _asset()
        saved, _ = self._run(
            [_Response(body=b"not an image"),
             _Response(body=b"not an image"),
             _Response(body=b"not an image")], [asset])
        self.assertEqual(saved, 0)
        self.assertIn("图片", asset["error"])


if __name__ == "__main__":
    unittest.main()