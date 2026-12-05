"""字幕翻译：语种检测、逐批翻译解析与缓存。"""
import json
import os
import shutil
import sys
import tempfile
import unittest
import uuid
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))

import db
import runtime_paths
import transcript_translate


class DetectLanguageTest(unittest.TestCase):
    def test_scripts_map_to_languages(self):
        self.assertEqual(transcript_translate.detect_language(["今日はいい天気ですね"]), "ja")
        self.assertEqual(transcript_translate.detect_language(["안녕하세요 반갑습니다"]), "ko")
        self.assertEqual(transcript_translate.detect_language(["今天天气不错，我们去公园吧"]), "zh")
        self.assertEqual(transcript_translate.detect_language(["The quick brown fox jumps over the lazy dog"]), "en")
        self.assertEqual(transcript_translate.detect_language(["", "123"]), "")


class TranslateSegmentsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aivideo_tr_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patcher = mock.patch.object(runtime_paths, "paths",
                                    return_value={"data_dir": self.tmp})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.old_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.tmp, "data", "app.db")
        self.addCleanup(lambda: setattr(db, "DB_PATH", self.old_db_path))
        db.init()
        self.segments = [{"idx": i, "text": f"line {i}"} for i in range(45)]

    def _video_with(self, text):
        vid = db.create_video("local://tr-" + uuid.uuid4().hex, "local")
        db.append_segment(vid, {"start": 0.0, "end": 1.0, "text": text}, 0)
        return vid

    def _retranscribe(self, vid, text):
        db.clear_results(vid)
        db.append_segment(vid, {"start": 0.0, "end": 1.0, "text": text}, 0)

    def test_batches_keep_order_and_skip_failed_batch(self):
        def fake_call(messages, timeout=180, json_mode=True, config=None):
            lines = json.loads(messages[1]["content"])
            if lines and lines[0] == "line 40":       # 最后一批模拟模型返回无效内容
                return "not json", "m", "p"
            return json.dumps(["译:" + t for t in lines]), "m", "p"

        with mock.patch.object(transcript_translate.llm_summary, "_call_llm", side_effect=fake_call) as call:
            out = transcript_translate.translate_segments(self.segments, "zh", detected="en")
        self.assertEqual(call.call_count, 3, "45 段应分 3 批，每批失败重试一次")
        self.assertEqual(out[0], "译:line 0")
        self.assertEqual(out[39], "译:line 39")
        self.assertNotIn(40, out, "失败批次不应产生译文")
        self.assertEqual(len(out), 40)

    def test_translation_calls_are_metered_in_usage_totals(self):
        def fake_call(messages, timeout=180, json_mode=True, config=None):
            transcript_translate.llm_summary._LAST_USAGE.value = {
                "prompt_tokens": 6, "completion_tokens": 3, "total_tokens": 9}
            lines = json.loads(messages[1]["content"])
            return json.dumps(["译:" + t for t in lines]), "m", "p"

        with mock.patch.object(transcript_translate.llm_summary, "_call_llm",
                               side_effect=fake_call):
            transcript_translate.translate_segments(
                [{"idx": 0, "text": "a"}, {"idx": 1, "text": "b"}], "zh")

        totals = db.usage_totals()
        self.assertEqual(totals["calls"], 1)
        self.assertEqual(totals["prompt_tokens"], 6)
        self.assertEqual(totals["completion_tokens"], 3)
        self.assertEqual(totals["total_tokens"], 9)

    def test_cache_round_trip(self):
        transcript_translate.save_cached("v1", "zh", "en", {1: "你好"})
        cached = transcript_translate.load_cached("v1", "zh")
        self.assertEqual(cached["items"], {"1": "你好"})
        self.assertEqual(cached["detected"], "en")
        self.assertIsNone(transcript_translate.load_cached("v1", "ja"))
        path = transcript_translate._cache_path("../x", "zh")
        self.assertEqual(os.path.basename(path), "x-zh.json", "任务编号只保留安全字符")

    def test_cache_is_invalidated_after_retranscription(self):
        vid = self._video_with("旧字幕")
        payload = transcript_translate.save_cached(vid, "zh", "en", {0: "旧译文"})
        self.assertTrue(payload["source_digest"], "缓存必须带原文指纹")
        self.assertEqual(transcript_translate.load_cached(vid, "zh")["items"],
                         {"0": "旧译文"})

        self._retranscribe(vid, "重转写后的新字幕")

        self.assertIsNone(transcript_translate.load_cached(vid, "zh"),
                          "原文变了就不能再返回旧译文")

    def test_legacy_cache_without_digest_is_not_trusted(self):
        vid = self._video_with("已有字幕")
        path = transcript_translate._cache_path(vid, "zh")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"detected": "en", "target": "zh",
                       "items": {"0": "没有指纹的旧译文"}}, fh, ensure_ascii=False)

        self.assertIsNone(transcript_translate.load_cached(vid, "zh"),
                          "旧版无指纹缓存无法证明对应哪版原文，不能直接使用")

    def test_saved_cache_uses_digest_of_translated_text(self):
        vid = self._video_with("翻译时的字幕")

        def fake_call(messages, timeout=180, json_mode=True, config=None):
            lines = json.loads(messages[1]["content"])
            return json.dumps(["译:" + t for t in lines]), "m", "p"

        with mock.patch.object(transcript_translate.llm_summary, "_call_llm",
                               side_effect=fake_call):
            items = transcript_translate.translate_segments(
                [{"idx": 0, "text": "翻译时的字幕"}], "zh", detected="en")

        # 翻译请求在途时用户重转写：保存时必须记录被翻译原文的指纹，而不是写成新字幕的
        self._retranscribe(vid, "翻译期间的新字幕")
        payload = transcript_translate.save_cached(vid, "zh", "en", items)

        self.assertEqual(payload["source_digest"],
                         transcript_translate.source_digest(
                             [{"idx": 0, "text": "翻译时的字幕"}]))
        self.assertIsNone(transcript_translate.load_cached(vid, "zh"),
                          "旧译文不能贴到重转写后的新原文上")


if __name__ == "__main__":
    unittest.main()
