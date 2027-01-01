# -*- coding: utf-8 -*-
"""画面语义商业化加固回归：信息量选帧、usage 汇总、图片压缩、鉴权错误不重试。"""
import base64
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import db
import pipeline
import vision_understanding
from PIL import Image


def _frame_files(temp, count=8):
    frames = []
    for index in range(count):
        path = os.path.join(temp, f"f_{index + 1:05d}.jpg")
        color = (index * 20, 255 - index * 10, index * 15)
        Image.new("RGB", (32, 32), color).save(path, "JPEG")
        frames.append((index + 1, float(index * 5), path))
    return frames


class BudgetFramesTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-vision-budget2-")
        self.addCleanup(self.temp.cleanup)
        self.frames = _frame_files(self.temp.name, 8)

    def test_uniform_fallback_is_unchanged(self):
        kept = vision_understanding._budget_frames(self.frames, 3)
        self.assertEqual(len(kept), 3)
        self.assertEqual(kept[0], self.frames[0])
        self.assertEqual(kept[-1], self.frames[-1])

    def test_numeric_scores_prioritize_high_change_frame(self):
        scores = [0.0, 0.9, 0.0, 0.1, 0.0, 0.0, 0.0, 0.0]
        kept = vision_understanding._budget_frames(
            self.frames, 4, ocr_blocks=scores)
        indices = [frame[0] for frame in kept]
        self.assertEqual(indices[0], self.frames[0][0])
        self.assertEqual(indices[-1], self.frames[-1][0])
        self.assertIn(self.frames[1][0], indices)       # 分数最高
        self.assertEqual(indices, sorted(indices))      # 输出按时间排序

    def test_ocr_blocks_enable_pixel_and_text_weighting(self):
        blocks = [
            {"start": 0.0, "end": 4.9, "text": "开场画面"},
            {"start": 30.0, "end": 34.9, "text": "完全不同的新段落"},
        ]
        kept = vision_understanding._budget_frames(
            self.frames, 3, ocr_blocks=blocks)
        indices = [frame[0] for frame in kept]
        self.assertEqual(len(indices), 3)
        self.assertEqual(indices[0], self.frames[0][0])
        self.assertEqual(indices[-1], self.frames[-1][0])
        self.assertEqual(indices, sorted(indices))

    def test_limit_one_and_oversized_limit(self):
        self.assertEqual(vision_understanding._budget_frames(self.frames, 1),
                         [self.frames[0]])
        self.assertEqual(vision_understanding._budget_frames(self.frames, 99),
                         self.frames)


class UsageAggregationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-usage-")
        self.addCleanup(self.temp.cleanup)
        self.frames = _frame_files(self.temp.name, 4)
        self.conf = {"api_base": "https://vision.example.com/v1",
                     "api_key": "key", "model": "qwen3.8-omni-flash",
                     "batch_size": 2, "max_retries": 0}

    def test_usage_is_summed_across_batches(self):
        replies = [
            vision_understanding._VisionReply(
                json.dumps({"observations": []}),
                {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}),
            vision_understanding._VisionReply(
                json.dumps({"observations": []}),
                {"prompt_tokens": 3, "completion_tokens": 2}),
        ]
        with mock.patch.object(vision_understanding, "_post",
                               side_effect=replies) as post:
            result = vision_understanding.run_vision(
                (self.frames, 5.0, 20.0), self.conf)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(result["usage"],
                         {"prompt_tokens": 13, "completion_tokens": 7,
                          "total_tokens": 20})

    def test_missing_usage_defaults_to_zero(self):
        payload = json.dumps({"observations": []})
        with mock.patch.object(vision_understanding, "_post", return_value=payload):
            result = vision_understanding.run_vision(
                (self.frames[:1], 5.0, 5.0), self.conf)
        self.assertEqual(result["usage"],
                         {"prompt_tokens": 0, "completion_tokens": 0,
                          "total_tokens": 0})


class VisionUsageLedgerTest(unittest.TestCase):
    """端到端：真实回环 HTTP 上游 → run_vision → db.usage_totals。

    成功与失败都只按上游返回的真实 usage 入账；上游没给 usage 时不写任何行，
    也不伪造 token。成功视觉调用与 summaries.scoring.usage 相加而不重复。
    """

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-vision-usage-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        self.addCleanup(lambda: setattr(db, "DB_PATH", self.old_db_path))
        db.init()
        self.vid = db.create_video("local://vision-usage-" + self.id(), "local")
        db.update(self.vid, status="done")
        self.frames = _frame_files(self.temp.name, 2)
        self.responses = []
        self.requests = 0
        handler = self._handler()
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.conf = {
            "api_base": f"http://127.0.0.1:{self.server.server_address[1]}/v1",
            "api_key": "test-key", "model": "vision-test-model",
            "batch_size": 6, "max_retries": 0, "timeout_sec": 5,
        }

    def _handler(self):
        test = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                test.requests += 1
                status, payload = test.responses.pop(0)
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return Handler

    def _success_payload(self, content, prompt=0, completion=0, total=None):
        payload = {"choices": [{"message": {"content": content}}]}
        if prompt or completion or total:
            usage = {"prompt_tokens": prompt, "completion_tokens": completion}
            if total is not None:
                usage["total_tokens"] = total
            payload["usage"] = usage
        return payload

    def _events(self):
        with db.conn() as c:
            return [dict(row) for row in c.execute(
                "SELECT * FROM usage_events ORDER BY id")]

    def test_successful_vision_call_records_real_usage_without_double_count(self):
        db.save_summary(self.vid, {
            "status": "done", "overview": "已有总结",
            "scoring": {"usage": {"prompt_tokens": 60, "completion_tokens": 40,
                                  "total_tokens": 100, "calls": 1}},
        })
        self.responses.append((200, self._success_payload(
            json.dumps({"observations": []}), prompt=10, completion=5, total=15)))

        result = vision_understanding.run_vision(
            (self.frames, 5.0, 10.0), self.conf, video_id=self.vid)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["usage"],
                         {"prompt_tokens": 10, "completion_tokens": 5,
                          "total_tokens": 15})
        totals = db.usage_totals()
        self.assertEqual(totals["prompt_tokens"], 70)
        self.assertEqual(totals["completion_tokens"], 45)
        self.assertEqual(totals["total_tokens"], 115)
        self.assertEqual(totals["calls"], 2)
        self.assertEqual(totals["tasks"], 1)
        events = self._events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "vision")
        self.assertEqual(events[0]["total_tokens"], 15)
        self.assertEqual(events[0]["calls"], 1)
        self.assertEqual(events[0]["ok"], 1)

    def test_failed_batch_with_real_usage_is_recorded(self):
        self.responses.append((200, self._success_payload(
            json.dumps({"observations": "not-a-list"}),
            prompt=7, completion=3, total=10)))

        result = vision_understanding.run_vision(
            (self.frames, 5.0, 10.0), self.conf, video_id=self.vid)

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["usage"],
                         {"prompt_tokens": 7, "completion_tokens": 3,
                          "total_tokens": 10})
        totals = db.usage_totals()
        self.assertEqual(totals["total_tokens"], 10)
        self.assertEqual(totals["calls"], 1)
        events = self._events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "vision")
        self.assertEqual(events[0]["ok"], 0)
        self.assertEqual(events[0]["total_tokens"], 10)

    def test_failure_without_upstream_usage_is_not_fabricated(self):
        self.responses.append((500, {"error": "upstream failed"}))

        result = vision_understanding.run_vision(
            (self.frames, 5.0, 10.0), self.conf, video_id=self.vid)

        self.assertEqual(result["status"], "failed")
        self.assertEqual(self._events(), [])
        totals = db.usage_totals()
        self.assertEqual(totals["total_tokens"], 0)
        self.assertEqual(totals["calls"], 0)

    def test_success_without_upstream_usage_is_not_fabricated(self):
        self.responses.append((200, self._success_payload(
            json.dumps({"observations": []}))))

        result = vision_understanding.run_vision(
            (self.frames, 5.0, 10.0), self.conf, video_id=self.vid)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["usage"],
                         {"prompt_tokens": 0, "completion_tokens": 0,
                          "total_tokens": 0})
        self.assertEqual(self._events(), [])


class VisionPipelineWiringTest(unittest.TestCase):
    """pipeline 必须把 vid 传给 run_vision，视觉用量才能关联到任务。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-vision-wiring-")
        self.addCleanup(self.temp.cleanup)
        self.frames = _frame_files(self.temp.name, 1)

    def test_image_assets_pass_video_id_to_vision(self):
        captured = {}

        def fake_run_vision(sampled, conf, should_stop=None, ocr_blocks=None,
                            on_status=None, video_id=None):
            captured["video_id"] = video_id
            return {"status": "ok", "blocks": [], "error": None, "frames": 1,
                    "duration": 0.0, "usage": {"total_tokens": 0}}

        images = [{"path": self.frames[0][2], "motion": "still"}]
        timings = {}
        with mock.patch.object(pipeline.vision_understanding, "run_vision",
                               new=fake_run_vision):
            pipeline._run_image_assets(
                "vid-wiring", images, False, True, self.temp.name,
                {}, {}, lambda: False, pipeline._CpuGate(), timings)

        self.assertEqual(captured["video_id"], "vid-wiring")


class ImageCompressionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-image-")
        self.addCleanup(self.temp.cleanup)
        self.path = os.path.join(self.temp.name, "large.bmp")
        pixels = os.urandom(1200 * 1200 * 3)
        Image.frombytes("RGB", (1200, 1200), pixels).save(self.path, "BMP")
        self.assertGreater(os.path.getsize(self.path), 2 * 1024 * 1024)

    def test_encode_image_respects_limit(self):
        raw = vision_understanding._encode_image(self.path, 200_000)
        self.assertLessEqual(len(raw), 200_000)
        self.assertLess(len(raw), os.path.getsize(self.path))

    def test_post_encodes_compressed_image(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = json.dumps({
            "choices": [{"message": {"content": json.dumps({"observations": []})}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }).encode("utf-8")
        conf = {"api_base": "https://vision.example.com/v1", "api_key": "key",
                "max_image_bytes": 200_000, "timeout_sec": 5}
        with mock.patch.object(vision_understanding.urllib.request, "urlopen",
                               return_value=response) as urlopen:
            reply = vision_understanding._post(conf, [(1, 0.0, self.path)])

        self.assertEqual(reply.usage["total_tokens"], 2)
        request = urlopen.call_args.args[0]
        payload = json.loads(request.data.decode("utf-8"))
        image_url = payload["messages"][0]["content"][2]["image_url"]["url"]
        encoded = image_url.split("base64,", 1)[1]
        self.assertLessEqual(len(base64.b64decode(encoded)), 200_000)


class AuthErrorTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-auth-")
        self.addCleanup(self.temp.cleanup)
        self.frames = _frame_files(self.temp.name, 2)
        self.conf = {"api_base": "https://vision.example.com/v1",
                     "api_key": "key", "model": "qwen3.8-omni-flash",
                     "max_retries": 2, "batch_size": 2}

    @staticmethod
    def _http_error(code):
        return urllib.error.HTTPError(
            "https://vision.example.com/v1/chat/completions", code, "error",
            {}, io.BytesIO(b'{"error":"denied"}'))

    def test_401_403_400_are_not_retried(self):
        for code in (400, 401, 403):
            with self.subTest(code=code):
                with mock.patch.object(vision_understanding, "_post",
                                       side_effect=self._http_error(code)) as post:
                    result = vision_understanding.run_vision(
                        (self.frames, 5.0, 10.0), self.conf)
                self.assertEqual(post.call_count, 1)
                self.assertEqual(result["status"], "skipped")
                self.assertIn(str(code), result["error"])

    def test_post_wraps_auth_http_error_as_config_error(self):
        conf = {"api_base": "https://vision.example.com/v1", "api_key": "key",
                "timeout_sec": 5}
        with mock.patch.object(vision_understanding.http_redirect,
                               "open_same_origin",
                               side_effect=self._http_error(401)):
            with self.assertRaises(vision_understanding.VisionConfigError) as caught:
                vision_understanding._post(conf, [(1, 0.0, self.frames[0][2])])
        self.assertEqual(caught.exception.status, 401)

    def test_server_error_is_still_retried(self):
        with mock.patch.object(vision_understanding, "_post",
                               side_effect=self._http_error(500)) as post:
            result = vision_understanding.run_vision(
                (self.frames, 5.0, 10.0), self.conf)
        self.assertEqual(post.call_count, 3)     # max_retries=2 => 3 次
        self.assertEqual(result["status"], "failed")


class VisionClusteringFusionAndConcurrencyTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-vis-q-")
        self.addCleanup(self.temp.cleanup)

    def _save_scene(self, name, variant):
        from PIL import ImageDraw
        path = os.path.join(self.temp.name, name)
        if variant == "A":
            img = Image.new("RGB", (128, 128), (240, 240, 240))
            d = ImageDraw.Draw(img)
            d.rectangle((10, 10, 118, 45), fill=(30, 80, 160))
            d.rectangle((15, 60, 110, 110), fill=(210, 220, 235))
        else:
            img = Image.new("RGB", (128, 128), (25, 25, 30))
            d = ImageDraw.Draw(img)
            d.ellipse((20, 20, 108, 108), fill=(220, 110, 40))
        img.save(path, "JPEG", quality=92)
        return path

    def test_scene_clustering_merges_consecutive_similar_frames_preserving_cluster_span(self):
        # A1,A2,A3 (0,5,10s) -> B1,B2 (15,20s) -> A4 (25s) 保留 A->B->A
        paths = [
            self._save_scene("f_00001.jpg", "A"),
            self._save_scene("f_00002.jpg", "A"),
            self._save_scene("f_00003.jpg", "A"),
            self._save_scene("f_00004.jpg", "B"),
            self._save_scene("f_00005.jpg", "B"),
            self._save_scene("f_00006.jpg", "A"),
        ]
        frames = [(i + 1, float(i * 5), p) for i, p in enumerate(paths)]
        ocr_blocks = [
            {"start": 0.0, "end": 4.9, "text": "短"},
            {"start": 5.0, "end": 9.9, "text": "这一帧的架构图文字最完整最清晰"},
            {"start": 10.0, "end": 14.9, "text": "短"},
            {"start": 15.0, "end": 24.9, "text": "界面演示页面"},
        ]
        sent = []

        def fake_post(conf, batch, **kwargs):
            obs = []
            for _, _, p in batch:
                name = os.path.basename(p)
                sent.append(name)
                obs.append({"frame": name, "text": f"画面描述-{name}", "verbatim": ""})
            return vision_understanding._VisionReply(json.dumps({"observations": obs}), {})

        conf = {"api_base": "https://vision.example.com/v1", "api_key": "key",
                "model": "qwen3.8-omni-flash", "batch_size": 4, "max_retries": 0,
                "scene_cluster": True}
        with mock.patch.object(vision_understanding, "_post", side_effect=fake_post):
            res = vision_understanding.run_vision((frames, 5.0, 30.0), conf,
                                                  ocr_blocks=ocr_blocks)

        self.assertEqual(res["status"], "ok")
        self.assertEqual(len(sent), 3, f"期望 3 个独特连续场景簇，实际 {sent}")
        self.assertEqual(sent[0], "f_00002.jpg", "A 簇应挑 OCR 文字最丰富的第 2 帧")
        self.assertEqual(sent[2], "f_00006.jpg", "A->B->A 切回画面必须保留")
        self.assertEqual(res["blocks"][0]["start"], 0.0, "块起始时间必须取簇首帧 0s 而非 5s")
        self.assertEqual(res["blocks"][0]["end"], 15.0, "块结束时间必须衔接下一簇首帧 15s")

    def test_scene_clustering_handles_unreadable_frame_without_dropping(self):
        p1 = self._save_scene("f_00001.jpg", "A")
        bad = os.path.join(self.temp.name, "f_00002.jpg")
        with open(bad, "wb") as fh:
            fh.write(b"corrupt-bytes")
        p3 = self._save_scene("f_00003.jpg", "A")
        frames = [(1, 0.0, p1), (2, 5.0, bad), (3, 10.0, p3)]
        sent = []

        def fake_post(conf, batch, **kwargs):
            obs = []
            for _, _, p in batch:
                n = os.path.basename(p)
                sent.append(n)
                obs.append({"frame": n, "text": f"ok-{n}", "verbatim": ""})
            return vision_understanding._VisionReply(json.dumps({"observations": obs}), {})

        conf = {"api_base": "https://vision.example.com/v1", "api_key": "key",
                "model": "qwen3.8-omni-flash", "batch_size": 4, "max_retries": 0,
                "scene_cluster": True}
        with mock.patch.object(vision_understanding, "_post", side_effect=fake_post):
            res = vision_understanding.run_vision((frames, 5.0, 15.0), conf)
        self.assertEqual(res["status"], "ok")
        self.assertIn("f_00002.jpg", sent, "损坏帧不得导致崩溃也不得被静默丢弃")

    def test_ocr_context_injected_into_vision_payload(self):
        p1 = self._save_scene("f_00001.jpg", "A")
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = json.dumps({
            "choices": [{"message": {"content": json.dumps({"observations": []})}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }).encode("utf-8")
        conf = {"api_base": "https://vision.example.com/v1", "api_key": "key",
                "timeout_sec": 5}
        long_ocr = "架构图步骤" * 120
        with mock.patch.object(vision_understanding.http_redirect, "open_same_origin",
                               return_value=response) as opener:
            vision_understanding._post(conf, [(1, 0.0, p1)],
                                       ocr_context={"f_00001.jpg": long_ocr})
        req = opener.call_args.args[0]
        payload = json.loads(req.data.decode("utf-8"))
        texts = [item["text"] for item in payload["messages"][0]["content"]
                 if item.get("type") == "text"]
        ocr_hints = [t for t in texts if t.startswith("OCR参考文字：")]
        self.assertEqual(len(ocr_hints), 1)
        self.assertLessEqual(len(ocr_hints[0]), 410)

    def test_concurrent_batches_abort_on_401_and_interrupt_429_backoff(self):
        frames = [(i + 1, float(i * 5), self._save_scene(f"f_{i+1:05d}.jpg", "A" if i % 2 == 0 else "B"))
                  for i in range(4)]

        def fake_post(conf, batch, **kwargs):
            first_name = os.path.basename(batch[0][2])
            if first_name == "f_00001.jpg":
                raise urllib.error.HTTPError(
                    "https://vision.example.com/v1/chat/completions",
                    429, "Too Many Requests", {"Retry-After": "30"},
                    io.BytesIO(b"rate limited"))
            raise vision_understanding.VisionHTTPError(401, "鉴权失败 HTTP 401")

        conf = {"api_base": "https://vision.example.com/v1", "api_key": "key",
                "model": "qwen3.8-omni-flash", "batch_size": 1, "max_retries": 2,
                "concurrency": 4, "scene_cluster": False}
        started = time.monotonic()
        with mock.patch.object(vision_understanding, "_post", side_effect=fake_post):
            res = vision_understanding.run_vision((frames, 5.0, 20.0), conf)
        elapsed = time.monotonic() - started
        self.assertEqual(res["status"], "skipped")
        self.assertLess(elapsed, 1.5, f"401 鉴权失败必须立即打断 429 的 30s 退避睡眠，实际耗时 {elapsed:.2f}s")

    def test_stream_429_triggers_backoff_before_retry(self):
        import llm_stream
        p1 = self._save_scene("f_00001.jpg", "A")
        frames = [(1, 0.0, p1)]
        sleeps = []
        calls = {"n": 0}

        def fake_post(conf, batch, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise llm_stream.StreamHTTPError("rate limited", status=429)
            return vision_understanding._VisionReply(
                json.dumps({"observations": [{"frame": "f_00001.jpg", "text": "ok", "verbatim": ""}]}), {})

        conf = {"api_base": "https://vision.example.com/v1", "api_key": "key",
                "model": "qwen3.8-omni-flash", "stream": True, "batch_size": 1,
                "max_retries": 1, "scene_cluster": False}
        with mock.patch.object(vision_understanding, "_post", side_effect=fake_post), \
                mock.patch.object(vision_understanding, "_sleep_cancelable",
                                  side_effect=lambda s, _fn: sleeps.append(s) or True):
            res = vision_understanding.run_vision((frames, 5.0, 5.0), conf)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(len(sleeps), 1)
        self.assertGreater(sleeps[0], 0.0)

    def test_fatal_401_on_later_batch_preserves_completed_batch_blocks(self):
        frames = [
            (1, 0.0, self._save_scene("f_00001.jpg", "A")),
            (2, 5.0, self._save_scene("f_00002.jpg", "B")),
        ]

        def fake_post(conf, batch, **kwargs):
            name = os.path.basename(batch[0][2])
            if name == "f_00001.jpg":
                return vision_understanding._VisionReply(
                    json.dumps({"observations": [{"frame": name, "text": "首批结果", "verbatim": ""}]}), {})
            raise vision_understanding.VisionHTTPError(401, "mid-run revoked")

        conf = {"api_base": "https://vision.example.com/v1", "api_key": "key",
                "model": "qwen3.8-omni-flash", "batch_size": 1, "max_retries": 0,
                "concurrency": 1, "scene_cluster": False}
        with mock.patch.object(vision_understanding, "_post", side_effect=fake_post):
            res = vision_understanding.run_vision((frames, 5.0, 10.0), conf)
        self.assertEqual(res["status"], "skipped")
        self.assertEqual(len(res["blocks"]), 1)
        self.assertEqual(res["blocks"][0]["text"], "首批结果")


if __name__ == "__main__":
    unittest.main()
