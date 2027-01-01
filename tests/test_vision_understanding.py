# -*- coding: utf-8 -*-
import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import db
import ocr_frames
import vision_understanding


class VisionUnderstandingTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-vision-")
        self.addCleanup(self.temp.cleanup)
        self.frames = []
        for idx, ts in enumerate((0.0, 5.0, 80.0), 1):
            path = os.path.join(self.temp.name, f"f_{idx:05d}.jpg")
            with open(path, "wb") as file:
                file.write(b"jpeg" + bytes([idx]))
            self.frames.append((idx, ts, path))
        self.sampled = (self.frames, 5.0, 90.0)
        self.conf = {"api_base": "https://vision.example.com/v1", "api_key": "test-key",
                     "model": "qwen3.8-omni-flash", "batch_size": 2,
                     "max_retries": 1, "timeout_sec": 30}

    def test_visual_observations_use_local_frame_timestamps(self):
        payload = json.dumps({"observations": [
            {"frame": "f_00001.jpg", "text": "架构图包含客户端与服务端", "verbatim": "客户端"},
            {"frame": "f_00002.jpg", "text": "点击运行后显示结果", "verbatim": "运行"},
            {"frame": "f_00003.jpg", "text": "结尾给出性能对比", "verbatim": "性能"},
        ]}, ensure_ascii=False)
        with mock.patch.object(vision_understanding, "_post", return_value=payload) as post:
            result = vision_understanding.run_vision(self.sampled, self.conf)
        self.assertEqual(result["status"], "ok")
        self.assertEqual([b["start"] for b in result["blocks"]], [0.0, 5.0, 80.0])
        self.assertEqual([b["frame"] for b in result["blocks"]],
                         ["f_00001.jpg", "f_00002.jpg", "f_00003.jpg"])
        self.assertTrue(all(b["model"] == "qwen3.8-omni-flash" for b in result["blocks"]))
        self.assertEqual(post.call_count, 2)

    def test_visual_failure_retries_once_and_returns_failed(self):
        with mock.patch.object(vision_understanding, "_post",
                               side_effect=TimeoutError("timeout")) as post:
            result = vision_understanding.run_vision(
                (self.frames[:1], 5.0, 10.0), self.conf)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["blocks"], [])
        self.assertIn("timeout", result["error"])

    def test_partial_batch_failure_preserves_other_visual_evidence(self):
        payload = json.dumps({"observations": [
            {"frame": "f_00003.jpg", "text": "结尾结论", "verbatim": "结论"}
        ]}, ensure_ascii=False)

        def fake_post(conf, batch, **kwargs):
            names = {os.path.basename(p) for _, _, p in batch}
            if "f_00003.jpg" in names:
                return payload
            raise TimeoutError("timeout")

        with mock.patch.object(vision_understanding, "_post", side_effect=fake_post):
            result = vision_understanding.run_vision(self.sampled, self.conf)
        self.assertEqual(result["status"], "partial")
        self.assertEqual([b["start"] for b in result["blocks"]], [80.0])

    def test_cancel_before_visual_call_returns_cancelled(self):
        with mock.patch.object(vision_understanding, "_post") as post:
            result = vision_understanding.run_vision(
                self.sampled, self.conf, should_stop=lambda: True)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["blocks"], [])
        post.assert_not_called()


class VisionRedirectSafetyTest(unittest.TestCase):
    """画面语义请求只允许同源重定向，绝不把 Authorization 带到其他主机/端口。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-vision-redirect-")
        self.addCleanup(self.temp.cleanup)
        self.frame = os.path.join(self.temp.name, "f_00001.jpg")
        with open(self.frame, "wb") as file:
            file.write(b"jpeg")

    def _serve(self, handler):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1], server

    @staticmethod
    def _read_body(handler):
        length = int(handler.headers.get("Content-Length") or 0)
        if length:
            handler.rfile.read(length)

    @staticmethod
    def _reply(handler, body):
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    def test_cross_origin_redirect_is_refused_without_leaking_authorization(self):
        second_hits = []

        class SecondHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                second_hits.append({key.lower(): value
                                    for key, value in self.headers.items()})
                VisionRedirectSafetyTest._reply(self, json.dumps({
                    "choices": [{"message": {"content": "{\"observations\": []}"}}]
                }).encode("utf-8"))

        second_port, _ = self._serve(SecondHandler)
        first_headers = []

        class FirstHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                VisionRedirectSafetyTest._read_body(self)
                first_headers.append({key.lower(): value
                                      for key, value in self.headers.items()})
                self.send_response(302)
                self.send_header(
                    "Location", f"http://127.0.0.1:{second_port}/moved")
                self.send_header("Content-Length", "0")
                self.end_headers()

        first_port, _ = self._serve(FirstHandler)
        conf = {"api_base": f"http://127.0.0.1:{first_port}/v1",
                "api_key": "test-key", "model": "qwen3.8-omni-flash",
                "timeout_sec": 5}

        with self.assertRaises(Exception) as caught:
            vision_understanding._post(conf, [(1, 0.0, self.frame)])

        self.assertEqual(caught.exception.__class__.__name__, "RedirectRefused")
        self.assertEqual(second_hits, [])
        self.assertEqual(first_headers[0].get("authorization"), "Bearer test-key")

    def test_same_origin_redirect_succeeds_and_keeps_authorization(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                VisionRedirectSafetyTest._read_body(self)
                self.send_response(302)
                self.send_header("Location", "/moved")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                seen.append({key.lower(): value
                             for key, value in self.headers.items()})
                VisionRedirectSafetyTest._reply(self, json.dumps({
                    "choices": [{"message": {"content": "{\"observations\": []}"}}]
                }).encode("utf-8"))

        port, _ = self._serve(Handler)
        conf = {"api_base": f"http://127.0.0.1:{port}/v1",
                "api_key": "test-key", "model": "qwen3.8-omni-flash",
                "timeout_sec": 5}

        content = vision_understanding._post(conf, [(1, 0.0, self.frame)])

        self.assertEqual(json.loads(content), {"observations": []})
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].get("authorization"), "Bearer test-key")


class SharedFramesTest(unittest.TestCase):
    def test_compat_sampler_keeps_every_sampled_frame(self):
        frames = [(i, float(i), f"f_{i}.jpg") for i in range(5)]
        with mock.patch.object(ocr_frames, "sample_frames",
                               return_value=(frames, 1.0, 5.0)) as sample:
            kept, interval, duration = ocr_frames.sample_frames(
                "source.mp4", "frames")
        sample.assert_called_once()
        self.assertEqual(kept, frames)
        self.assertEqual((interval, duration), (1.0, 5.0))

    def test_ocr_accepts_shared_sample_without_extracting_again(self):
        frames = [(1, 0.0, "f_00001.jpg")]
        engine = mock.MagicMock()
        engine.return_value = ([], None)
        module = type(sys)("rapidocr_onnxruntime")
        module.RapidOCR = lambda **kwargs: engine
        with mock.patch.dict(sys.modules, {"rapidocr_onnxruntime": module}), \
                mock.patch.object(ocr_frames, "sample_frames") as sample:
            result = ocr_frames.run_ocr(
                "source.mp4", "frames", {"max_workers": 1},
                sampled=(frames, 5.0, 10.0))
        self.assertEqual(result["status"], "ok")
        sample.assert_not_called()


class VisualStorageTest(unittest.TestCase):
    def test_visual_blocks_round_trip_in_timeline(self):
        with tempfile.TemporaryDirectory(prefix="video-asr-visual-db-") as temp:
            old_path = db.DB_PATH
            self.addCleanup(setattr, db, "DB_PATH", old_path)
            db.DB_PATH = os.path.join(temp, "app.db")
            db.init()
            vid = db.create_video("local://visual", "local")
            db.save_visual(vid, [{"start": 80.0, "end": 85.0, "text": "结尾结论",
                                  "verbatim": "结论", "frame": "f_00003.jpg", "model": "test"}])
            visual = db.get_timeline(vid)["visual"]
            self.assertEqual(visual[0]["text"], "结尾结论")
            self.assertEqual(visual[0]["start"], 80.0)
            self.assertIn("visual_blocks", db.RESULT_TABLES)


class VisionReplyToleranceTest(unittest.TestCase):
    """模型返回体偏离契约时的容错：顶层数组、说明文字包裹 JSON、修复式重试。"""

    def test_observations_accepts_top_level_array(self):
        values = vision_understanding._observations(
            '[{"frame": "f.jpg", "text": "画面", "verbatim": ""}]')
        self.assertEqual(len(values), 1)
        self.assertEqual(values[0]["frame"], "f.jpg")

    def test_observations_extracts_json_from_prose(self):
        content = ('好的，以下是提取结果：\n'
                   '{"observations": [{"frame": "f.jpg", "text": "画面"}]}\n'
                   '希望对你有帮助。')
        values = vision_understanding._observations(content)
        self.assertEqual(len(values), 1)

    def test_observations_still_rejects_missing_array(self):
        with self.assertRaises(ValueError):
            vision_understanding._observations('{"result": "ok"}')

    def test_observations_rejects_non_json(self):
        with self.assertRaises(ValueError):
            vision_understanding._observations("完全不是 JSON 的回复")


class VisionRepairRetryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-vision-repair-")
        self.addCleanup(self.temp.cleanup)
        path = os.path.join(self.temp.name, "f_00001.jpg")
        with open(path, "wb") as file:
            file.write(b"jpeg")
        self.sampled = ([(1, 0.0, path)], 5.0, 10.0)
        self.conf = {"api_base": "https://vision.example.com/v1",
                     "api_key": "test-key", "model": "qwen3.8-omni-flash",
                     "batch_size": 2, "max_retries": 1, "timeout_sec": 30}

    def test_schema_failure_retries_with_repair_hint(self):
        good = json.dumps({"observations": [
            {"frame": "f_00001.jpg", "text": "画面语义", "verbatim": ""}]})
        hints = []

        def fake_post(conf, batch, stream=None, on_status=None, repair_hint=None):
            hints.append(repair_hint)
            return "抱歉，我无法处理这些图片" if len(hints) == 1 else good

        with mock.patch.object(vision_understanding, "_post",
                               side_effect=fake_post):
            result = vision_understanding.run_vision(self.sampled, self.conf)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(result["blocks"]), 1)
        self.assertIsNone(hints[0])
        self.assertIsNotNone(hints[1])
        self.assertIn("observations", hints[1])

    def test_deterministic_truncation_skips_retry(self):
        calls = []

        def fake_post(conf, batch, stream=None, on_status=None, repair_hint=None):
            calls.append(repair_hint)
            raise ValueError(vision_understanding.TRUNCATION_MESSAGE)

        with mock.patch.object(vision_understanding, "_post",
                               side_effect=fake_post):
            result = vision_understanding.run_vision(self.sampled, self.conf)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["status"], "failed")
        # 批次已是单帧、无从再拆：文案必须如实，不能声称"已自动降低批次"。
        self.assertEqual(result["error"],
                         vision_understanding.TRUNCATION_SINGLE_MESSAGE)

    def test_truncated_json_retries_with_repair_hint(self):
        good = json.dumps({"observations": [
            {"frame": "f_00001.jpg", "text": "画面语义", "verbatim": ""}]})
        hints = []

        def fake_post(conf, batch, stream=None, on_status=None, repair_hint=None):
            hints.append(repair_hint)
            return '{"observations": [{"frame": "f_00001.jpg", "text": "被截' \
                if len(hints) == 1 else good

        with mock.patch.object(vision_understanding, "_post",
                               side_effect=fake_post):
            result = vision_understanding.run_vision(self.sampled, self.conf)
        self.assertEqual(result["status"], "ok")
        self.assertIsNotNone(hints[1])


class VisionBatchSplitTest(unittest.TestCase):
    """确定性截断的自动拆批降级：对半拆分、部分成功保留、用户向文案。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-vision-split-")
        self.addCleanup(self.temp.cleanup)
        frames = []
        for idx in range(1, 5):
            path = os.path.join(self.temp.name, f"f_{idx:05d}.jpg")
            with open(path, "wb") as file:
                file.write(b"jpeg" + bytes([idx]))
            frames.append((idx, float(idx - 1) * 5, path))
        self.sampled = (frames, 5.0, 20.0)
        self.conf = {"api_base": "https://vision.example.com/v1",
                     "api_key": "test-key", "model": "qwen3.8-omni-flash",
                     "batch_size": 4, "max_retries": 1, "timeout_sec": 30}

    @staticmethod
    def _reply(batch):
        return json.dumps({"observations": [
            {"frame": os.path.basename(path), "text": "语义 %s" % path,
             "verbatim": ""} for _, _, path in batch]}, ensure_ascii=False)

    def test_truncated_batch_splits_and_recovers(self):
        calls = []
        events = []

        def fake_post(conf, batch, stream=None, on_status=None, repair_hint=None):
            calls.append(len(batch))
            if len(batch) > 2:
                raise ValueError(vision_understanding.TRUNCATION_MESSAGE)
            return self._reply(batch)

        with mock.patch.object(vision_understanding, "_post",
                               side_effect=fake_post):
            result = vision_understanding.run_vision(
                self.sampled, self.conf, on_status=events.append)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(result["blocks"]), 4)
        self.assertEqual(calls, [4, 2, 2])
        self.assertTrue(any(e.get("phase") == "batch_split" for e in events))

    def test_split_partial_failure_keeps_good_half(self):
        def fake_post(conf, batch, stream=None, on_status=None, repair_hint=None):
            names = {os.path.basename(path) for _, _, path in batch}
            if len(batch) > 2 or "f_00004.jpg" in names:
                raise ValueError(vision_understanding.TRUNCATION_MESSAGE)
            return self._reply(batch)

        with mock.patch.object(vision_understanding, "_post",
                               side_effect=fake_post):
            result = vision_understanding.run_vision(self.sampled, self.conf)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(len(result["blocks"]), 3)
        # 失败发生在单帧子批（f_00004），无从再拆：文案必须如实。
        self.assertEqual(result["error"],
                         vision_understanding.TRUNCATION_SINGLE_MESSAGE)

    def test_split_budget_exhaustion_stops_and_reports(self):
        """拆批子调用有全局预算：耗尽即停，如实上报，不无限放大计费。"""
        frames = []
        for idx in range(5, 13):
            path = os.path.join(self.temp.name, f"f_{idx:05d}.jpg")
            with open(path, "wb") as file:
                file.write(b"jpeg" + bytes([idx]))
            frames.append((idx, float(idx - 1) * 5, path))
        sampled = (self.sampled[0] + frames, 5.0, 60.0)
        events = []
        calls = []

        def fake_post(conf, batch, stream=None, on_status=None, repair_hint=None):
            calls.append(len(batch))
            raise ValueError(vision_understanding.TRUNCATION_MESSAGE)

        with mock.patch.object(vision_understanding, "_post",
                               side_effect=fake_post):
            result = vision_understanding.run_vision(
                sampled, self.conf, on_status=events.append)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(any(e.get("error") ==
                            vision_understanding.TRUNCATION_BUDGET_MESSAGE
                            for e in events))
        # 预算 = max(帧数 12, 2*4-1=7) = 12 次子调用 + 3 次整批 = 15 次封顶。
        self.assertLessEqual(len(calls), 15)

    def test_split_down_to_single_frame(self):
        calls = []

        def fake_post(conf, batch, stream=None, on_status=None, repair_hint=None):
            calls.append(len(batch))
            if len(batch) > 1:
                raise ValueError(vision_understanding.TRUNCATION_MESSAGE)
            return self._reply(batch)

        with mock.patch.object(vision_understanding, "_post",
                               side_effect=fake_post):
            result = vision_understanding.run_vision(self.sampled, self.conf)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(result["blocks"]), 4)
        self.assertEqual(calls, [4, 2, 1, 1, 2, 1, 1])


if __name__ == "__main__":
    unittest.main()
