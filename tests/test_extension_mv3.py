# -*- coding: utf-8 -*-
"""真实 MV3 浏览器验收：加载解压扩展，用临时浏览器配置驱动真实 Chrome/Edge。

这些测试不读取也不修改用户真实浏览器配置：每次启动都使用独立临时 user-data-dir。
本机服务用回环 HTTP 替身，故意不返回任何 CORS 头，以验证扩展特权请求与真实响应头行为。
"""
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXT = os.path.join(ROOT, "extension")
PAIR_TOKEN = "mv3-test-token"

BILIBILI_TOP = b"""<!doctype html><html><head><title>Top Video</title></head><body>
<iframe id="frame" src="https://www.bilibili.com/video/BV1xx411c7mD?p=2"
        width="320" height="180"></iframe>
</body></html>"""
BILIBILI_FRAME = b"""<!doctype html><html><head><title>Frame Video</title></head><body>frame</body></html>"""


class _State:
    def __init__(self):
        self.extension_id = ""
        self.requests = []

    def clear(self):
        self.requests.clear()


class _Handler(BaseHTTPRequestHandler):
    server_version = "MV3Probe/1.0"

    def log_message(self, *args):
        pass

    @property
    def state(self):
        return self.server.state

    def _record(self):
        self.state.requests.append({
            "method": self.command,
            "path": self.path,
            "headers": {key.lower(): value for key, value in self.headers.items()},
        })

    def _json(self, status, payload, extra_headers=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        return self.headers.get("Authorization", "") == "Bearer " + PAIR_TOKEN

    def do_OPTIONS(self):
        self._record()
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        self._record()
        if self.path == "/healthz":
            self._json(200, {"service": "video-asr", "status": "ok"},
                       {"X-App-Version": "2.0.0"})
            return
        if not self._authorized():
            self._json(403, {"detail": "插件未配对"})
            return
        if self.path == "/api/settings":
            self._json(200, {
                "task_preset": "asr",
                "asr_enabled": True, "ocr_enabled": False,
                "vision_enabled": False, "diarization_enabled": False,
                "extension_origin": "chrome-extension://" + self.state.extension_id,
                "extension_token_set": True,
            })
            return
        if self.path == "/api/videos":
            self._json(200, {"items": [{
                "id": "vid-1", "title": "已处理视频", "status": "done", "progress": 100,
                "source": "https://www.bilibili.com/video/BV1xx411c7mD",
            }]})
            return
        self._json(404, {"detail": "Not Found"})

    def do_POST(self):
        self._record()
        if not self._authorized():
            self._json(403, {"detail": "插件未配对"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        if self.path == "/api/videos":
            self._json(200, {"id": "vid-9", "reused": False,
                             "status": "pending", "progress": 0})
            return
        self._json(404, {"detail": "Not Found"})


class _Probe:
    def __init__(self):
        self.state = _State()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.daemon_threads = True
        self.httpd.state = self.state
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()

    @property
    def base(self):
        return "http://127.0.0.1:%d" % self.httpd.server_address[1]

    @property
    def requests(self):
        return self.state.requests

    def clear(self):
        self.state.clear()

    def by_path(self, path, method=None):
        return [item for item in self.requests
                if item["path"] == path and (method is None or item["method"] == method)]


class ExtensionMV3Test(unittest.TestCase):
    def _launch(self):
        try:
            from playwright.sync_api import Error as PlaywrightError
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("未安装 Playwright，无法执行真实 MV3 验收")

        self._tmp = tempfile.TemporaryDirectory(prefix="aivideo-mv3-")
        self.addCleanup(self._tmp.cleanup)
        self._playwright = sync_playwright().start()
        self.addCleanup(self._playwright.stop)

        args = [
            "--disable-extensions-except=" + EXT,
            "--load-extension=" + EXT,
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-sync",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        last_error = None
        for channel in ("msedge", "chrome"):
            try:
                context = self._playwright.chromium.launch_persistent_context(
                    self._tmp.name, channel=channel, headless=True, args=args)
            except Exception as exc:  # 浏览器未安装或当前平台不支持
                last_error = exc
                continue
            self.addCleanup(lambda ctx=context: self._safe_close(ctx))
            return context, channel
        self.skipTest("未找到可加载 MV3 扩展的 Chromium 浏览器：%s" % (last_error,))

    @staticmethod
    def _safe_close(context):
        try:
            context.close()
        except Exception:
            pass

    def _extension_worker(self, context):
        for worker in context.service_workers:
            if worker.url.startswith("chrome-extension://"):
                return worker
        worker = context.wait_for_event("serviceworker", timeout=15000)
        return worker

    def _open_popup(self, context, worker, probe):
        extension_id = worker.url.split("/")[2]
        probe.state.extension_id = extension_id
        worker.evaluate(
            "settings => chrome.storage.local.set(settings)",
            {"serverUrl": probe.base, "pairToken": PAIR_TOKEN},
        )
        page = context.new_page()
        page.goto("chrome-extension://%s/popup.html" % extension_id)
        page.wait_for_timeout(500)
        return page

    def _message(self, page, message):
        return page.evaluate(
            "message => chrome.runtime.sendMessage(message)", message)

    def test_health_get_has_no_preflight_and_the_version_header_is_readable(self):
        with _Probe() as probe:
            context, _ = self._launch()
            worker = self._extension_worker(context)
            page = self._open_popup(context, worker, probe)
            probe.clear()

            reply = self._message(page, {"type": "GET_HEALTH"})
            self.assertTrue(reply["ok"], reply)
            self.assertEqual(reply["result"]["service"], "video-asr")
            self.assertEqual(reply["result"]["version"], "2.0.0",
                             "真实 MV3 必须能读到 X-App-Version 响应头")

            health = probe.by_path("/healthz", "GET")
            self.assertEqual(len(health), 1, probe.requests)
            self.assertNotIn("content-type", health[0]["headers"],
                             "GET 不得强制 Content-Type")
            self.assertEqual(probe.by_path("/healthz", "OPTIONS"), [],
                             "GET 不得触发额外的 CORS 预检")

    def test_popup_open_does_not_refetch_the_task_list_for_page_status(self):
        with _Probe() as probe:
            context, _ = self._launch()
            worker = self._extension_worker(context)
            page = self._open_popup(context, worker, probe)

            reply = self._message(page, {
                "type": "SUBMIT_VIDEO",
                "url": "https://www.bilibili.com/video/BV1xx411c7mD",
                "options": {"asr_enabled": True},
            })
            self.assertTrue(reply["ok"], reply)
            probe.clear()

            settings = self._message(page, {"type": "GET_SETTINGS", "withRecent": True})
            self.assertTrue(settings["ok"], settings)
            self.assertEqual(settings["result"]["recent_tasks"][0]["id"], "vid-1")

            status = self._message(page, {
                "type": "CHECK_PAGE_STATUS",
                "url": "https://www.bilibili.com/video/BV1xx411c7mD",
            })
            self.assertTrue(status["ok"], status)
            self.assertTrue(status["result"]["processed"])
            self.assertEqual(len(probe.by_path("/api/videos", "GET")), 1,
                             "最近任务与页面状态必须共用同一次任务列表请求")

    def test_content_script_is_injected_only_into_the_top_frame(self):
        with _Probe() as probe:
            context, _ = self._launch()
            self._extension_worker(context)

            def route(r):
                url = r.request.url
                if "p=2" in url:
                    body = BILIBILI_FRAME
                else:
                    body = BILIBILI_TOP
                r.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)

            context.route("https://www.bilibili.com/**", route)
            page = context.new_page()
            cdp = context.new_cdp_session(page)
            contexts = []
            cdp.on("Runtime.executionContextCreated",
                   lambda event: contexts.append(event["context"]))
            cdp.send("Runtime.enable")
            page.goto("https://www.bilibili.com/video/BV1xx411c7mD")

            deadline = time.time() + 8
            while time.time() < deadline:
                extension_contexts = [
                    item for item in contexts
                    if str(item.get("origin") or "").startswith("chrome-extension://")
                ]
                if extension_contexts:
                    break
                page.wait_for_timeout(100)
            page.wait_for_timeout(500)

            extension_contexts = [
                item for item in contexts
                if str(item.get("origin") or "").startswith("chrome-extension://")
            ]
            self.assertEqual(len(extension_contexts), 1,
                             "内容脚本只应出现在顶层 frame：%r" % (extension_contexts,))
            frame_tree = cdp.send("Page.getFrameTree")
            top_frame_id = frame_tree["frameTree"]["frame"]["id"]
            self.assertEqual(extension_contexts[0]["auxData"]["frameId"], top_frame_id)


if __name__ == "__main__":
    unittest.main()
