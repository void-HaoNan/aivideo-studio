# -*- coding: utf-8 -*-
"""说话人命名长视频加固：字幕预算采样与 AI 推断标记。"""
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
import speaker_names


class SegmentSelectionTest(unittest.TestCase):
    def test_budget_is_enforced_for_thousands_of_segments(self):
        segments = [
            {"idx": index, "start": float(index), "end": float(index + 1),
             "speaker": str(index % 4), "text": "普通对话内容" * 6}
            for index in range(4000)
        ]
        lines = speaker_names._select_segment_lines(segments)
        self.assertTrue(lines)
        self.assertLessEqual(sum(len(line) + 1 for line in lines),
                             speaker_names.MAX_PROMPT_CHARS)
        # 每位说话人至少有一段进入候选，避免某位说话人完全消失。
        text = "\n".join(lines)
        for speaker in range(4):
            self.assertIn(f"[说话人{speaker}]", text)

    def test_intro_and_first_segments_are_prioritized(self):
        segments = [
            {"idx": index, "start": float(index), "end": float(index + 1),
             "speaker": "0", "text": "普通内容" * 8}
            for index in range(500)
        ]
        segments[480]["text"] = "我是张三，今天介绍系统设计"
        segments[1]["text"] = "第二位发言者的开场"
        segments[1]["speaker"] = "1"
        lines = speaker_names._select_segment_lines(segments)
        text = "\n".join(lines)
        self.assertIn("[段480]", text)
        self.assertIn("我是张三", text)
        self.assertIn("[段1][说话人1]", text)
        self.assertIn("[段0][说话人0]", text)


class AiInferredMarkerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-speaker-ai-")
        self.addCleanup(self.temp.cleanup)
        self.old_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.temp.name, "app.db")
        self.addCleanup(setattr, db, "DB_PATH", self.old_path)
        db.init()
        self.vid = db.create_video("local://speaker-ai-" + self.id(), "local")

    def _segments(self, count=300):
        segments = []
        for index in range(count):
            segments.append({
                "idx": index, "start": float(index), "end": float(index + 1),
                "speaker": "0", "text": "普通内容" * 5,
            })
        segments[250]["text"] = "我是张三，负责整体架构"
        return segments

    def test_auto_names_carry_ai_inferred_and_source_auto(self):
        segments = self._segments()
        captured = {}

        def fake_llm(messages, timeout=None):
            captured["user"] = messages[-1]["content"]
            payload = json.dumps({"speakers": [
                {"speaker": "0", "name": "张三", "evidence_idx": 250,
                 "confidence": 96},
            ]}, ensure_ascii=False)
            return payload, "mock", "test"

        with mock.patch.object(speaker_names, "_call_llm", side_effect=fake_llm):
            result = speaker_names.resolve_names(self.vid, segments)

        self.assertLessEqual(len(captured["user"]),
                             speaker_names.MAX_PROMPT_CHARS)
        self.assertIn("[段250]", captured["user"])
        self.assertEqual(result["0"]["name"], "张三")
        self.assertIs(result["0"]["ai_inferred"], True)
        self.assertIs(result["ai_inferred"], True)
        aliases = db.get_speaker_aliases(self.vid)
        self.assertEqual(aliases[0]["source"], "auto")

    def test_empty_result_does_not_claim_ai_inference(self):
        segments = self._segments(300)
        payload = json.dumps({"speakers": [
            {"speaker": "0", "name": "李四", "evidence_idx": 0, "confidence": 99},
        ]}, ensure_ascii=False)
        with mock.patch.object(speaker_names, "_call_llm",
                               return_value=(payload, "mock", "test")):
            result = speaker_names.resolve_names(self.vid, segments)
        self.assertEqual(result, {})


if __name__ == "__main__":
    unittest.main()
