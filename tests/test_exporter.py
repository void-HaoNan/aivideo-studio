# -*- coding: utf-8 -*-
"""多格式导出的离线契约：Markdown/SRT/VTT/TXT、转义与空数据边界。"""
import os
import sys
import unittest

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import exporter

SEGMENTS = [
    {"idx": 0, "start": 0, "end": 2.5, "text": "大家好", "speaker": "0"},
    {"idx": 1, "start": 61.25, "end": 63, "text": "<b>关键</b> & 内容",
     "speaker": "1"},
    {"idx": 2, "start": 3725, "end": 3726, "text": "最后一秒", "speaker": "0"},
    {"idx": 3, "start": 3727, "end": 3727, "text": "   ", "speaker": "1"},
]

SPEAKERS = [
    {"id": "0", "label": "说话人一", "name": ""},
    {"id": "1", "label": "张三", "name": "张三"},
]

TIMELINE = {
    "segments": SEGMENTS,
    "speakers": SPEAKERS,
    "ocr": [
        {"start": 1.0, "end": 2.0, "text": "画面文字 A", "score": 0.9},
        {"start": 62.0, "end": 63.0, "text": "", "score": 0.1},
    ],
    "visual": [
        {"start": 1.0, "end": 2.0, "text": "一个人在白板前讲解",
         "verbatim": "白板上写着公式", "frame": "0001.jpg", "model": "v"},
    ],
    "entities": [
        {"type": "tool", "value": "剪映", "start": 0},
    ],
}

SUMMARY = {
    "overview": "这是一段测试视频的概述。",
    "highlights": [
        {"text": "第一个要点", "t": 0, "score": 90},
        {"text": "第二个要点", "t": 61, "score": 80},
    ],
    "chapters": [
        {"title": "开场", "summary": "介绍主题", "t": 0, "score": 90},
    ],
    "entities": [
        {"type": "tool", "name": "剪映", "context": "剪辑工具",
         "evidence": "剪映", "t": 0, "score": 90,
         "url": "https://example.com/jianying"},
        {"type": "person", "name": "张三", "context": "主讲人",
         "evidence": "张三", "t": 61, "score": 80, "url": ""},
    ],
    "takeaways": ["记住第一个结论"],
    "sources": [
        {"title": "参考文章", "url": "https://example.com/ref",
         "snippet": "外部参考片段"},
    ],
}

VIDEO = {
    "title": 'AI 视频：入门 "指南"',
    "platform": "B站",
    "source": "https://example.com/video/1",
    "author": "测试作者",
    "duration": 3725,
    "created_at": "2026-12-02 10:00:00",
    "tags": '["AI", "教程"]',
}


class SubtitleExportTest(unittest.TestCase):
    def test_srt_uses_standard_timestamps_and_speaker_prefix(self):
        text = exporter.export_srt(SEGMENTS, SPEAKERS)
        self.assertTrue(text.startswith(
            "1\n00:00:00,000 --> 00:00:02,500\n说话人一: 大家好\n\n"))
        self.assertIn("2\n00:01:01,250 --> 00:01:03,000\n张三: <b>关键</b> & 内容", text)
        self.assertIn("3\n01:02:05,000 --> 01:02:06,000\n说话人一: 最后一秒", text)
        self.assertNotIn("4\n", text, "空文本分段不产生空字幕")
        self.assertTrue(text.endswith("\n"))
        self.assertEqual(text.count("\n\n"), 2, "三条字幕之间恰好两个空行分隔")

    def test_srt_clamps_negative_and_reversed_time(self):
        text = exporter.export_srt([
            {"start": 5, "end": 2, "text": "倒序"},
            {"start": -3, "end": -1, "text": "负数"},
        ])
        self.assertIn("00:00:05,000 --> 00:00:05,000", text)
        self.assertIn("00:00:00,000 --> 00:00:00,000", text)

    def test_vtt_header_timestamps_and_escaping(self):
        text = exporter.export_vtt(SEGMENTS, SPEAKERS)
        self.assertTrue(text.startswith("WEBVTT\n\n"))
        self.assertIn("00:00:00.000 --> 00:00:02.500", text)
        self.assertIn("张三: &lt;b&gt;关键&lt;/b&gt; &amp; 内容", text)
        self.assertNotIn("<b>", text)
        self.assertTrue(text.endswith("\n"))

    def test_txt_uses_mm_ss_and_keeps_speakers(self):
        text = exporter.export_txt(SEGMENTS, SPEAKERS)
        lines = text.splitlines()
        self.assertEqual(lines[0], "[00:00] 说话人一: 大家好")
        self.assertEqual(lines[1], "[01:01] 张三: <b>关键</b> & 内容")
        self.assertEqual(lines[2], "[62:05] 说话人一: 最后一秒")
        self.assertEqual(len(lines), 3)
        self.assertTrue(text.endswith("\n"))

    def test_speakers_without_mapping_get_default_labels(self):
        text = exporter.export_srt([{"start": 0, "end": 1, "text": "内容",
                                      "speaker": "0"}])
        self.assertIn("说话人一: 内容", text)
        text = exporter.export_srt([{"start": 0, "end": 1, "text": "内容",
                                      "speaker": 1}])
        self.assertIn("说话人二: 内容", text)

    def test_empty_inputs(self):
        self.assertEqual(exporter.export_srt([]), "")
        self.assertEqual(exporter.export_vtt([]), "WEBVTT\n")
        self.assertEqual(exporter.export_txt([]), "")
        self.assertEqual(exporter.export_srt([{"start": 0, "end": 1,
                                               "text": "   "}]), "")


class SafeFilenameTest(unittest.TestCase):
    def test_strips_windows_illegal_characters(self):
        name = exporter.safe_filename('a<b>:c"d/e\\f|g?h*i', "md")
        for char in '<>:"/\\|?*':
            self.assertNotIn(char, name)
        self.assertTrue(name.endswith(".md"))
        self.assertTrue(name.startswith("a_b_"))

    def test_reserved_names_empty_titles_and_extension_normalization(self):
        self.assertEqual(exporter.safe_filename("CON", "srt"), "CON_.srt")
        self.assertEqual(exporter.safe_filename("...", "md"), "未命名.md")
        self.assertEqual(exporter.safe_filename("  ", ".vtt"), "未命名.vtt")
        self.assertEqual(exporter.safe_filename("标题", "tar.gz"), "标题.gz")

    def test_truncates_without_trailing_dot_or_space(self):
        name = exporter.safe_filename("标" * 300 + ".", "md")
        self.assertLessEqual(len(name), 124)
        self.assertTrue(name.endswith(".md"))
        self.assertFalse(name[:-3].endswith((" ", ".")))


class MarkdownExportTest(unittest.TestCase):
    @staticmethod
    def _frontmatter(text):
        self_text = text
        assert self_text.startswith("---\n")
        _, raw, body = self_text.split("---", 2)
        return yaml.safe_load(raw), body

    def test_frontmatter_is_valid_yaml_for_obsidian_and_notion(self):
        text = exporter.export_markdown(VIDEO, TIMELINE, SUMMARY)
        data, body = self._frontmatter(text)
        self.assertEqual(data["title"], 'AI 视频：入门 "指南"')
        self.assertEqual(data["platform"], "B站")
        self.assertEqual(data["source"], "https://example.com/video/1")
        self.assertEqual(data["author"], "测试作者")
        self.assertEqual(data["duration"], "01:02:05")
        self.assertEqual(data["duration_seconds"], 3725.0)
        self.assertEqual(data["created_at"], "2026-12-02 10:00:00")
        self.assertEqual(data["tags"], ["AI", "教程"])
        self.assertIsInstance(data["entities"], list)
        self.assertEqual(len(data["entities"]), 2)
        self.assertEqual(data["entities"][0]["type"], "tool")
        self.assertEqual(data["entities"][0]["name"], "剪映")
        self.assertEqual(data["entities"][0]["url"],
                         "https://example.com/jianying")
        self.assertEqual(data["entities"][1]["name"], "张三")
        self.assertNotIn("url", data["entities"][1])
        self.assertIn("\n# ", body)

    def test_body_contains_summary_transcript_ocr_and_visual(self):
        text = exporter.export_markdown(VIDEO, TIMELINE, SUMMARY)
        self.assertIn("## AI 总结", text)
        self.assertIn("### 概述", text)
        self.assertIn("这是一段测试视频的概述。", text)
        self.assertIn("- [00:00] 第一个要点", text)
        self.assertIn("- [01:01] 第二个要点", text)
        self.assertIn("### 章节", text)
        self.assertIn("[00:00] **开场**：介绍主题", text)
        self.assertIn("### 关键实体", text)
        self.assertIn("**剪映**（tool）：剪辑工具", text)
        self.assertIn("[链接](https://example.com/jianying)", text)
        self.assertIn("### 结论", text)
        self.assertIn("记住第一个结论", text)
        self.assertIn("### 来源", text)
        self.assertIn("[参考文章](https://example.com/ref)", text)
        self.assertIn("## 字幕转写", text)
        self.assertIn("**说话人一**：大家好", text)
        self.assertIn("**张三**：<b>关键</b> & 内容", text)
        self.assertIn("## 画面文字", text)
        self.assertIn("[00:01] 画面文字 A", text)
        self.assertIn("## 画面语义时间轴", text)
        self.assertIn("[00:01] 一个人在白板前讲解", text)
        self.assertIn("原文：白板上写着公式", text)
        self.assertIn("帧：0001.jpg", text)

    def test_yaml_escaping_handles_quotes_backslashes_and_colons(self):
        video = dict(VIDEO, title='标题: "引号" \\ 反斜杠', tags=[])
        text = exporter.export_markdown(video, {}, {})
        data, _ = self._frontmatter(text)
        self.assertEqual(data["title"], '标题: "引号" \\ 反斜杠')
        self.assertEqual(data["tags"], [])

    def test_entities_fall_back_to_timeline_and_are_deduplicated(self):
        timeline = {"llm_entities": [
            {"type": "term", "name": "同名词", "t": 1},
            {"type": "term", "name": "同名词", "t": 2},
        ]}
        text = exporter.export_markdown(VIDEO, timeline, {})
        data, _ = self._frontmatter(text)
        self.assertEqual([(e["type"], e["name"]) for e in data["entities"]],
                         [("term", "同名词")])
        self.assertIn("_暂无 AI 总结。_", text)
        self.assertIn("_（无字幕转写）_", text)
        self.assertIn("_（无画面文字）_", text)
        self.assertIn("_（无画面语义）_", text)

    def test_empty_data_is_still_valid_markdown(self):
        text = exporter.export_markdown({}, {}, {})
        data, body = self._frontmatter(text)
        self.assertEqual(data["title"], "未命名视频")
        self.assertEqual(data["platform"], "")
        self.assertEqual(data["duration"], "00:00:00")
        self.assertEqual(data["duration_seconds"], 0)
        self.assertEqual(data["tags"], [])
        self.assertEqual(data["entities"], [])
        self.assertIn("# 未命名视频", text)
        self.assertIn("## AI 总结", text)
        self.assertIn("## 字幕转写", text)
        self.assertTrue(text.endswith("\n"))
        self.assertFalse(text.endswith("\n\n"))

    def test_markdown_preserves_multiline_ocr_and_keeps_single_line_unchanged(self):
        timeline = {
            "ocr": [
                {"start": 1.0, "end": 5.0, "text": "单行画面文字", "score": 0.9},
                {"start": 5.0, "end": 10.0, "text": "顶部标题\n左栏 | 右栏\n底部说明", "score": 0.95},
            ],
        }
        text = exporter.export_markdown(VIDEO, timeline, {})
        self.assertIn("- [00:01] 单行画面文字\n", text)
        self.assertIn("- [00:05] 顶部标题\n  左栏 | 右栏\n  底部说明\n", text)


if __name__ == "__main__":
    unittest.main()
