# -*- coding: utf-8 -*-
"""字幕翻译作业：后台执行、进度快照、失败隔离与可重试。

全部使用临时数据库/临时目录，大模型调用一律 mock，不联网、不启动服务。
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import uuid
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import db
import main
import runtime_paths
import transcript_translate
from fastapi import HTTPException


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aivideo-trjob-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patcher = mock.patch.object(runtime_paths, "paths",
                                    return_value={"data_dir": self.tmp})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.old_db_path = db.DB_PATH
        self.old_base = main.BASE
        db.DB_PATH = os.path.join(self.tmp, "data", "app.db")
        main.BASE = self.tmp
        self.releases = []
        db.init()
        main.reset_translation_jobs()
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        for gate in self.releases:
            gate.set()
        self._wait_jobs_idle()
        main.reset_translation_jobs()
        db.DB_PATH = self.old_db_path
        main.BASE = self.old_base

    def _wait_jobs_idle(self, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            with main._TRANSLATE_JOBS_LOCK:
                if not any(job.get("running") for job in main._TRANSLATE_JOBS.values()):
                    return True
            time.sleep(0.01)
        self.fail("后台翻译作业未在超时内结束")

    def _video(self, text="line", count=45):
        vid = db.create_video("local://trjob-" + uuid.uuid4().hex, "local")
        for i in range(count):
            db.append_segment(vid, {"start": float(i), "end": float(i) + 1.0,
                                    "text": f"{text} {i}"}, i)
        return vid

    def _items(self, segments, limit=None):
        rows = segments if limit is None else segments[:limit]
        return transcript_translate.TranslationItems(
            {int(s["idx"]): "译:" + s["text"] for s in rows},
            source_digest=transcript_translate.source_digest(segments))

    def _gate(self):
        gate = threading.Event()
        self.releases.append(gate)
        return gate

    def _wait_for(self, predicate, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(0.01)
        self.fail("等待翻译进度超时")


class TranslateSegmentsProgressTest(_Base):
    def test_callback_reports_cumulative_progress_per_batch(self):
        segments = [{"idx": i, "text": f"line {i}"} for i in range(45)]
        seen = []

        def fake_call(messages, timeout=180, json_mode=True, config=None):
            lines = json.loads(messages[1]["content"])
            return json.dumps(["译:" + t for t in lines]), "m", "p"

        with mock.patch.object(transcript_translate.llm_summary, "_call_llm",
                               side_effect=fake_call):
            out = transcript_translate.translate_segments(
                segments, "zh", detected="en",
                on_batch=lambda done, total, items: seen.append(
                    (done, total, len(items))))

        self.assertEqual([(done, total) for done, total, _ in seen],
                         [(40, 45), (45, 45)], "每批完成后回调累计 done/总段数")
        self.assertEqual(seen[0][2], 40, "第一批回调时只应包含已完成批次的译文")
        self.assertEqual(seen[1][2], 45)
        self.assertEqual(out[44], "译:line 44")

    def test_failed_batch_still_advances_progress(self):
        segments = [{"idx": i, "text": f"line {i}"} for i in range(45)]
        seen = []

        def fake_call(messages, timeout=180, json_mode=True, config=None):
            lines = json.loads(messages[1]["content"])
            if lines and lines[0] == "line 40":
                return "not json", "m", "p"
            return json.dumps(["译:" + t for t in lines]), "m", "p"

        with mock.patch.object(transcript_translate.llm_summary, "_call_llm",
                               side_effect=fake_call):
            out = transcript_translate.translate_segments(
                segments, "zh", detected="en",
                on_batch=lambda done, total, items: seen.append((done, total)))

        self.assertEqual(seen, [(40, 45), (45, 45)],
                         "失败批次也要推进进度，否则进度会卡住")
        self.assertEqual(len(out), 40)
        self.assertNotIn(40, out)

    def test_callback_is_optional(self):
        segments = [{"idx": 0, "text": "hello"}]

        def fake_call(messages, timeout=180, json_mode=True, config=None):
            return json.dumps(["你好"]), "m", "p"

        with mock.patch.object(transcript_translate.llm_summary, "_call_llm",
                               side_effect=fake_call):
            out = transcript_translate.translate_segments(segments, "zh", detected="en")

        self.assertEqual(out, {0: "你好"}, "不传回调时行为与旧版一致")


class TranslationJobApiTest(_Base):
    def test_get_without_job_reports_idle_fields(self):
        vid = self._video()
        payload = main.get_translation(vid, "zh")
        self.assertTrue(payload["needed"])
        self.assertFalse(payload["translating"])
        self.assertIsNone(payload["progress"])
        self.assertIsNone(payload["error"])
        self.assertEqual(payload["items"], {})

    def test_post_starts_background_job_and_returns_immediately(self):
        vid = self._video()
        gate = self._gate()

        def fake(segments, target, detected="", config=None, on_batch=None):
            gate.wait(10)
            return transcript_translate.TranslationItems({}, source_digest="")

        with mock.patch.object(transcript_translate, "translate_segments",
                               side_effect=fake) as call:
            started = time.time()
            payload = main.post_translation(vid, main.TranslateReq(target="zh"))
            elapsed = time.time() - started

        self.assertLess(elapsed, 2.0, "长视频翻译不能阻塞 POST 请求")
        self.assertTrue(payload["translating"])
        self.assertEqual(payload["progress"], {"done": 0, "total": 45})
        self.assertIsNone(payload["error"])
        self.assertEqual(call.call_count, 1)

    def test_get_reports_partial_progress_and_items(self):
        vid = self._video()
        segments = db.get_timeline(vid)["segments"]
        gate = self._gate()
        partial = {0: "译:" + segments[0]["text"]}

        def fake(segments, target, detected="", config=None, on_batch=None):
            on_batch(40, 45, partial)
            gate.wait(10)
            return transcript_translate.TranslationItems({}, source_digest="")

        with mock.patch.object(transcript_translate, "translate_segments",
                               side_effect=fake):
            main.post_translation(vid, main.TranslateReq(target="zh"))
            payload = self._wait_for(
                lambda: (main.get_translation(vid, "zh")["progress"] or {}
                         ).get("done") == 40 and main.get_translation(vid, "zh"))

        self.assertTrue(payload["translating"])
        self.assertEqual(payload["progress"], {"done": 40, "total": 45})
        self.assertEqual(payload["items"], {"0": "译:line 0"},
                         "运行中要能看到已完成批次的译文")

    def test_completed_job_saves_cache_and_reports_done(self):
        vid = self._video()
        segments = db.get_timeline(vid)["segments"]
        items = self._items(segments)

        def fake(segments, target, detected="", config=None, on_batch=None):
            if on_batch:
                on_batch(45, 45, items)
            return items

        with mock.patch.object(transcript_translate, "translate_segments",
                               side_effect=fake):
            main.post_translation(vid, main.TranslateReq(target="zh"))
            self._wait_jobs_idle()

        payload = main.get_translation(vid, "zh")
        self.assertFalse(payload["translating"])
        self.assertIsNone(payload["error"])
        self.assertEqual(payload["progress"], {"done": 45, "total": 45})
        self.assertEqual(payload["items"]["0"], "译:line 0")
        cached = transcript_translate.load_cached(vid, "zh", segments)
        self.assertIsNotNone(cached, "完成时必须按原指纹落缓存")
        self.assertEqual(cached["items"]["44"], "译:line 44")

    def test_failed_job_reports_error_and_keeps_partial_items(self):
        vid = self._video()
        segments = db.get_timeline(vid)["segments"]
        partial = {0: "译:" + segments[0]["text"]}

        def fake(segments, target, detected="", config=None, on_batch=None):
            on_batch(40, 45, partial)
            raise RuntimeError("模型服务无响应")

        with mock.patch.object(transcript_translate, "translate_segments",
                               side_effect=fake):
            main.post_translation(vid, main.TranslateReq(target="zh"))
            self._wait_jobs_idle()

        payload = main.get_translation(vid, "zh")
        self.assertFalse(payload["translating"])
        self.assertIn("模型服务无响应", payload["error"])
        self.assertEqual(payload["progress"], {"done": 40, "total": 45})
        self.assertEqual(payload["items"], {"0": "译:line 0"},
                         "失败时保留已完成批次的译文")
        self.assertIsNone(transcript_translate.load_cached(vid, "zh", segments),
                          "失败不能写缓存")

    def test_empty_model_output_reports_error(self):
        vid = self._video()

        def fake(segments, target, detected="", config=None, on_batch=None):
            return transcript_translate.TranslationItems({}, source_digest="")

        with mock.patch.object(transcript_translate, "translate_segments",
                               side_effect=fake):
            main.post_translation(vid, main.TranslateReq(target="zh"))
            self._wait_jobs_idle()

        payload = main.get_translation(vid, "zh")
        self.assertFalse(payload["translating"])
        self.assertIn("模型没有返回有效译文", payload["error"])

    def test_running_job_is_not_started_twice(self):
        vid = self._video()
        gate = self._gate()

        def fake(segments, target, detected="", config=None, on_batch=None):
            gate.wait(10)
            return transcript_translate.TranslationItems({}, source_digest="")

        with mock.patch.object(transcript_translate, "translate_segments",
                               side_effect=fake) as call:
            first = main.post_translation(vid, main.TranslateReq(target="zh"))
            second = main.post_translation(vid, main.TranslateReq(target="zh", force=True))

        self.assertEqual(call.call_count, 1, "同一视频同一目标语言只跑一个作业")
        self.assertTrue(first["translating"])
        self.assertTrue(second["translating"])

    def test_cached_items_are_not_retranslated_unless_forced(self):
        vid = self._video()
        segments = db.get_timeline(vid)["segments"]
        items = self._items(segments)

        def fake(segments, target, detected="", config=None, on_batch=None):
            return items

        with mock.patch.object(transcript_translate, "translate_segments",
                               side_effect=fake) as call:
            main.post_translation(vid, main.TranslateReq(target="zh"))
            self._wait_jobs_idle()
            cached = main.post_translation(vid, main.TranslateReq(target="zh"))
            self.assertEqual(call.call_count, 1,
                             "已有缓存且未 force 时不应重新翻译")
            self.assertFalse(cached["translating"])
            self.assertEqual(cached["items"]["0"], "译:line 0")

            gate = self._gate()

            def gated(segments, target, detected="", config=None, on_batch=None):
                gate.wait(10)
                return items

            call.side_effect = gated
            forced = main.post_translation(vid, main.TranslateReq(target="zh", force=True))
            self.assertTrue(forced["translating"], "force=true 必须重开作业")
            self.assertEqual(call.call_count, 2)

    def test_different_targets_run_independently(self):
        vid = self._video()
        gate = self._gate()

        def fake(segments, target, detected="", config=None, on_batch=None):
            gate.wait(10)
            return transcript_translate.TranslationItems({}, source_digest="")

        with mock.patch.object(transcript_translate, "translate_segments",
                               side_effect=fake) as call:
            main.post_translation(vid, main.TranslateReq(target="zh"))
            main.post_translation(vid, main.TranslateReq(target="ja"))
            self.assertEqual(call.call_count, 2)
            targets = sorted(c.kwargs.get("target") or c.args[1]
                             for c in call.call_args_list)
            self.assertEqual(targets, ["ja", "zh"])
            self.assertTrue(main.get_translation(vid, "zh")["translating"])
            self.assertTrue(main.get_translation(vid, "ja")["translating"])

    def test_no_segments_is_rejected(self):
        vid = db.create_video("local://trjob-empty-" + uuid.uuid4().hex, "local")
        with self.assertRaises(HTTPException) as ctx:
            main.post_translation(vid, main.TranslateReq(target="zh"))
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("还没有字幕", str(ctx.exception.detail))

    def test_not_needed_does_not_start_job(self):
        vid = self._video(text="今天天气不错我们出去玩")
        with mock.patch.object(transcript_translate, "translate_segments") as call:
            payload = main.post_translation(vid, main.TranslateReq(target="zh"))
        call.assert_not_called()
        self.assertFalse(payload["needed"])
        self.assertFalse(payload["translating"])
        self.assertIsNone(payload["progress"])

    def test_start_translation_does_not_deadlock_when_running(self):
        vid = self._video()
        segments = db.get_timeline(vid)["segments"]
        gate = self._gate()

        def fake(segments, target, detected="", config=None, on_batch=None):
            gate.wait(10)
            return transcript_translate.TranslationItems({}, source_digest="")

        with mock.patch.object(transcript_translate, "translate_segments",
                               side_effect=fake):
            main._start_translation(vid, "zh", segments, "en")
            result = []
            caller = threading.Thread(
                target=lambda: result.append(
                    main._start_translation(vid, "zh", segments, "en")))
            caller.daemon = True
            caller.start()
            caller.join(2)
            self.assertFalse(caller.is_alive(), "运行中重复启动不能死锁在作业锁上")
            self.assertTrue(result[0]["translating"])

    def test_finished_jobs_expire(self):
        now = time.time()
        with main._TRANSLATE_JOBS_LOCK:
            main._TRANSLATE_JOBS[("old", "zh")] = {
                "running": False, "finished_at": now - 7200, "started_at": now - 7200}
            main._TRANSLATE_JOBS[("new", "zh")] = {
                "running": False, "finished_at": now, "started_at": now}
            main._prune_translation_jobs()
            self.assertNotIn(("old", "zh"), main._TRANSLATE_JOBS)
            self.assertIn(("new", "zh"), main._TRANSLATE_JOBS)

    def test_reset_clears_registry(self):
        vid = self._video()
        gate = self._gate()

        def fake(segments, target, detected="", config=None, on_batch=None):
            gate.wait(10)
            return transcript_translate.TranslationItems({}, source_digest="")

        with mock.patch.object(transcript_translate, "translate_segments",
                               side_effect=fake):
            main.post_translation(vid, main.TranslateReq(target="zh"))
            self.assertTrue(main.get_translation(vid, "zh")["translating"])
            main.reset_translation_jobs()
            payload = main.get_translation(vid, "zh")

        self.assertFalse(payload["translating"])
        self.assertIsNone(payload["progress"])


if __name__ == "__main__":
    unittest.main()
