# -*- coding: utf-8 -*-
"""二代商业桌面版：总结模板、输入指纹、章节对齐、usage 计量与 Video Q&A 回归。

外部 LLM 全部 mock，不产生网络请求或费用。
"""
import inspect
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

import content_assets
import db
import llm_summary


class _Response:
    """最小 http 响应替身：_call_llm 只依赖上下文管理器与 read()。"""

    def __init__(self, payload):
        self._body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, *args):
        return self._body


def _final_payload(overview="完整概要", chapters=None, highlights=None):
    return json.dumps({
        "overview": overview,
        "highlights": highlights or [{"text": "要点", "t": 0, "score": 90}],
        "chapters": chapters if chapters is not None else [
            {"title": "开始", "summary": "开始内容", "t": 0, "score": 90}],
        "entities": [{"type": "term", "name": "真实实体", "evidence": "真实实体",
                      "t": 0, "score": 90}],
        "tools": [], "takeaways": ["行动项"],
    }, ensure_ascii=False)


class _SummaryDbTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-qa-templates-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        self.addCleanup(lambda: setattr(db, "DB_PATH", self.old_db_path))
        db.init()
        db.save_settings({"web_search": False})
        self.vid = db.create_video("local://qa-" + self.id(), "local")
        db.update(self.vid, status="done", title="问答与模板测试")

    def _segments(self, count=2, prefix="内容"):
        for idx in range(count):
            db.append_segment(self.vid, {
                "start": float(idx * 2), "end": float(idx * 2 + 1),
                "text": f"第{idx:03d}段 {prefix} 真实实体",
            }, idx)

    def _summary(self):
        db.save_summary(self.vid, {
            "status": "done", "model": "old", "provider": "test",
            "overview": "旧总结：视频讨论成本与选型",
            "highlights": [{"text": "成本是重点", "t": 252, "score": 90}],
            "chapters": [{"title": "成本", "summary": "讨论价格", "t": 252, "score": 80}],
            "entities": [], "tools": [], "takeaways": ["先算成本"],
            "sources": [], "scoring": {},
        })


class SummaryTemplateTest(_SummaryDbTest):
    def test_list_templates_exposes_four_builtins_in_order(self):
        templates = llm_summary.list_templates()
        self.assertEqual([t["key"] for t in templates],
                         ["general", "study", "interview", "review"])
        labels = {t["key"]: t["label"] for t in templates}
        self.assertEqual(labels["general"], "通用纪要")
        self.assertIn("学习", labels["study"])
        self.assertIn("访谈", labels["interview"])
        self.assertIn("评测", labels["review"])
        for item in templates:
            self.assertTrue(item["description"])
        self.assertEqual(db.DEFAULT_SETTINGS["summary_template"], "general")

    def test_general_template_keeps_original_system_prompt(self):
        self.assertEqual(llm_summary._system_prompt("general"), llm_summary.SYSTEM_PROMPT)
        self.assertEqual(llm_summary.normalize_template("unknown"), "general")
        self.assertEqual(llm_summary.normalize_template("STUDY"), "study")

    def test_each_template_adds_its_own_guidance(self):
        for key in ("study", "interview", "review"):
            with self.subTest(key=key):
                prompt = llm_summary._system_prompt(key)
                self.assertIn(llm_summary.SUMMARY_TEMPLATES[key]["label"], prompt)
                self.assertIn(llm_summary.SUMMARY_TEMPLATES[key]["guidance"], prompt)
                self.assertNotEqual(prompt, llm_summary.SYSTEM_PROMPT)

    def test_summarize_uses_selected_template_and_records_it(self):
        self._segments(2)
        seen = []

        def fake_llm(messages, timeout=180, json_mode=True):
            seen.append(messages[0]["content"])
            return _final_payload(), "mock", "test"

        with mock.patch.object(llm_summary, "_call_llm", side_effect=fake_llm):
            result = llm_summary.summarize(self.vid, save=False, template="study")

        self.assertEqual(len(seen), 1)
        self.assertIn("学习 / 教程笔记", seen[0])
        self.assertIn("前置概念", seen[0])
        self.assertEqual(result["scoring"]["template"], "study")
        self.assertEqual(db.get_setting("summary_template"), "general")

    def test_template_setting_is_read_when_argument_omitted(self):
        self._segments(1)
        db.save_settings({"summary_template": "review"})
        seen = []

        def fake_llm(messages, timeout=180, json_mode=True):
            seen.append(messages[0]["content"])
            return _final_payload(), "mock", "test"

        with mock.patch.object(llm_summary, "_call_llm", side_effect=fake_llm):
            result = llm_summary.summarize(self.vid, save=False)
        self.assertIn("游戏 / 评测清单", seen[0])
        self.assertEqual(result["scoring"]["template"], "review")

    def test_custom_prompt_is_injected_and_clamped_to_512_chars(self):
        self._segments(1)
        seen = []
        long_prompt = "甲" * 600

        def fake_llm(messages, timeout=180, json_mode=True):
            seen.append(messages[0]["content"])
            return _final_payload(), "mock", "test"

        with mock.patch.object(llm_summary, "_call_llm", side_effect=fake_llm):
            result = llm_summary.summarize(self.vid, save=False,
                                           custom_prompt=long_prompt)

        system = seen[0]
        self.assertIn("用户补充的总结要求", system)
        self.assertIn("甲" * 512, system)
        self.assertNotIn("甲" * 513, system)
        self.assertEqual(result["scoring"]["template"], "general")

    def test_custom_prompt_setting_is_read_when_argument_omitted(self):
        self._segments(1)
        db.save_settings({"summary_custom_prompt": "请突出价格与适用人群"})
        seen = []

        def fake_llm(messages, timeout=180, json_mode=True):
            seen.append(messages[0]["content"])
            return _final_payload(), "mock", "test"

        with mock.patch.object(llm_summary, "_call_llm", side_effect=fake_llm):
            llm_summary.summarize(self.vid, save=False)
        self.assertIn("请突出价格与适用人群", seen[0])


class SummaryDigestTest(_SummaryDbTest):
    def test_default_digest_is_backward_compatible(self):
        self._segments(2)
        tl = db.get_timeline(self.vid)
        base = llm_summary.input_digest(tl)
        self.assertEqual(base, llm_summary.input_digest(tl, template="general"))
        self.assertEqual(base, llm_summary.input_digest(
            tl, template="general", custom_prompt=""))

    def test_template_and_custom_prompt_change_digest(self):
        self._segments(2)
        tl = db.get_timeline(self.vid)
        base = llm_summary.input_digest(tl)
        self.assertNotEqual(base, llm_summary.input_digest(tl, template="study"))
        self.assertNotEqual(base, llm_summary.input_digest(tl, template="review"))
        self.assertNotEqual(base, llm_summary.input_digest(
            tl, custom_prompt="请突出价格"))
        self.assertEqual(
            llm_summary.input_digest(tl, custom_prompt="x"),
            llm_summary.input_digest(tl, custom_prompt="  x  "),
            "补充要求先 strip，空白差异不应造成缓存抖动")

    def test_summarize_stamps_template_aware_digest(self):
        self._segments(2)

        def fake_llm(messages, timeout=180, json_mode=True):
            return _final_payload(), "mock", "test"

        with mock.patch.object(llm_summary, "_call_llm", side_effect=fake_llm):
            result = llm_summary.summarize(self.vid, save=True, template="study")
        saved = db.get_summary(self.vid)
        expected = llm_summary.input_digest(
            db.get_timeline(self.vid), template="study")
        self.assertEqual(result["scoring"]["input_digest"], expected)
        self.assertEqual(saved["scoring"]["input_digest"], expected)
        self.assertNotEqual(expected, llm_summary.input_digest(db.get_timeline(self.vid)),
                            "切模板后旧缓存指纹必须失效")


class DescriptionInputTest(_SummaryDbTest):
    """简介（description）：空值不影响旧缓存，非空必须进入 prompt、证据与问答上下文。"""

    def test_empty_description_keeps_digest_backward_compatible(self):
        self._segments(2)
        timeline = db.get_timeline(self.vid)
        base = llm_summary.input_digest(timeline)
        self.assertEqual(base, llm_summary.input_digest(dict(timeline, description="")))
        self.assertEqual(base, llm_summary.input_digest(
            dict(timeline, description="   ")))

    def test_non_empty_description_changes_digest(self):
        self._segments(2)
        timeline = db.get_timeline(self.vid)
        base = llm_summary.input_digest(timeline)
        self.assertNotEqual(base, llm_summary.input_digest(
            dict(timeline, description="本期介绍 DeepSeek Harness")))

    def test_description_enters_summary_prompt(self):
        self._segments(1)
        db.update(self.vid, description="这是一段视频简介")
        prompt, _ = llm_summary._build_prompt(self.vid)
        self.assertIn("简介", prompt)
        self.assertIn("这是一段视频简介", prompt)
        self.assertEqual(db.get_timeline(self.vid)["description"], "这是一段视频简介")

    def test_description_is_an_evidence_source_for_entities(self):
        """只在简介里出现的专名也必须能通过原文证据校验。"""
        db.append_segment(self.vid, {"start": 0.0, "end": 1.0,
                                     "text": "开场白，没有提到工具名"}, 0)
        db.update(self.vid, description="本期演示 DeepSeek Harness 的用法")
        payload = json.dumps({
            "overview": "完整概要",
            "highlights": [{"text": "要点", "t": 0, "score": 90}],
            "chapters": [], "takeaways": ["行动项"],
            "entities": [{"type": "tool", "name": "DeepSeek Harness",
                          "evidence": "DeepSeek Harness", "t": 0, "score": 90}],
        }, ensure_ascii=False)
        with mock.patch.object(llm_summary, "_call_llm",
                               return_value=(payload, "mock", "test")):
            result = llm_summary.summarize(self.vid, save=False)
        self.assertIn("DeepSeek Harness", [e["name"] for e in result["entities"]])

    def test_manifest_description_enters_prompt_when_video_has_none(self):
        """清单携带的简介与 videos.description 等价：prompt 与指纹都使用同一来源。"""
        self._segments(1)
        workdir = os.path.join(self.temp.name, "work", self.vid)
        os.makedirs(os.path.join(workdir, "content_assets"))
        with open(os.path.join(workdir, "content_assets", "image.webp"), "wb") as file:
            file.write(b"RIFF0000WEBPVP8 ")
        content_assets.write_manifest(workdir, {
            "kind": "mixed", "description": "清单里写明的简介",
            "items": [{"id": "image-1", "kind": "image", "order": 1,
                       "path": "content_assets/image.webp",
                       "content_type": "image/webp"}],
        })
        db.update(self.vid, workdir=workdir, content_kind="mixed",
                  manifest_path=content_assets.manifest_file(workdir))

        prompt, _ = llm_summary._build_prompt(self.vid)
        self.assertIn("清单里写明的简介", prompt)
        timeline = db.get_timeline(self.vid)
        self.assertEqual(timeline["description"], "清单里写明的简介")
        self.assertNotEqual(llm_summary.input_digest(timeline),
                            llm_summary.input_digest(dict(timeline, description="")))

    def test_description_enters_qa_context(self):
        self._segments(1)
        db.update(self.vid, description="简介里说明这期讲成本控制")
        captured = []

        def fake_llm(messages, timeout=180, json_mode=True):
            captured.append(messages)
            return "提到了 [00:00]", "m", "p"

        with mock.patch.object(llm_summary, "_call_llm", side_effect=fake_llm):
            llm_summary.ask_video(self.vid, "讲了什么？")
        context = captured[0][1]["content"]
        self.assertIn("简介", context)
        self.assertIn("这期讲成本控制", context)


class ChapterAlignmentTest(_SummaryDbTest):
    def test_map_merges_duplicate_titles_and_sorts_by_time(self):
        chunks = [(f"段{i}", "", float(i)) for i in range(3)]
        per_chunk = {
            0: [{"title": "主题", "summary": "短", "t": 60, "score": 70},
                {"title": "介绍", "summary": "开场", "t": 100, "score": 80}],
            1: [{"title": "主题", "summary": "更完整的主题描述", "t": 70, "score": 90},
                {"title": "结论", "summary": "收尾", "t": 200, "score": 85}],
            2: [{"title": "介绍", "summary": "真正的开场", "t": 0, "score": 95},
                {"title": "主题", "summary": "后段主题", "t": 150, "score": 60}],
        }

        def fake_llm(messages, timeout=180, json_mode=True):
            content = messages[1]["content"]
            index = next(i for i in range(3) if f"段{i}" in content)
            return json.dumps({"digest": "本段摘要", "highlights": [],
                               "chapters": per_chunk[index], "entities": [],
                               "tools": []}, ensure_ascii=False), "mock", "test"

        usage = llm_summary._empty_usage()
        with mock.patch.object(llm_summary, "_call_llm", side_effect=fake_llm):
            text, merged, ok = llm_summary._map_chunks(chunks, usage=usage)

        self.assertEqual(ok, 3)
        self.assertEqual(usage["calls"], 3)
        times = [c["t"] for c in merged["chapters"]]
        self.assertEqual(times, sorted(times), "章节必须按 t 严格升序")
        titles = [(c["title"], c["t"]) for c in merged["chapters"]]
        self.assertEqual(titles, [("介绍", 0.0), ("主题", 60.0), ("介绍", 100.0),
                                  ("主题", 150.0), ("结论", 200.0)],
                         "30 秒内的同名章节合并，间隔较远的同名章节保留")
        theme = next(c for c in merged["chapters"] if c["title"] == "主题")
        self.assertEqual(theme["score"], 90, "合并时保留更高分")
        self.assertEqual(theme["summary"], "更完整的主题描述")

        chapter_lines = [line for line in text.splitlines() if "章节候选" not in line]
        positions = [next(i for i, line in enumerate(chapter_lines)
                          if line.startswith(f"[{int(t)}s]")) for t in times]
        self.assertEqual(positions, sorted(positions), "交给 Reduce 的章节文本也必须升序")

    def test_map_chapters_ignore_illegal_time_values(self):
        def fake_llm(messages, timeout=180, json_mode=True):
            return json.dumps({"chapters": [
                {"title": "后", "t": "不是数字", "score": 60},
                {"title": "前", "t": -5, "score": 60},
            ]}, ensure_ascii=False), "mock", "test"

        with mock.patch.object(llm_summary, "_call_llm", side_effect=fake_llm):
            _, merged, ok = llm_summary._map_chunks([("段", "", 0.0)])
        self.assertEqual(ok, 1)
        self.assertEqual([c["t"] for c in merged["chapters"]], [0.0, 0.0])
        self.assertEqual([c["title"] for c in merged["chapters"]], ["后", "前"])

    def test_final_chapters_are_sorted_and_deduplicated(self):
        self._segments(1)
        payload = _final_payload(chapters=[
            {"title": "结论", "summary": "后段", "t": 300, "score": 80},
            {"title": "开场", "summary": "先讲", "t": 0, "score": 90},
            {"title": "开场", "summary": "同一段的重复", "t": 10, "score": 95},
            {"title": "中段", "summary": "中间", "t": 120, "score": 70},
        ])

        with mock.patch.object(llm_summary, "_call_llm",
                               return_value=(payload, "mock", "test")):
            result = llm_summary.summarize(self.vid, save=False)

        self.assertEqual([(c["title"], c["t"]) for c in result["chapters"]],
                         [("开场", 0.0), ("中段", 120.0), ("结论", 300.0)])
        self.assertEqual(result["chapters"][0]["score"], 95)


class UsageMeteringTest(_SummaryDbTest):
    def test_call_llm_keeps_three_tuple_and_exposes_usage(self):
        payload = {"choices": [{"message": {"content": "hello"}}],
                   "usage": {"prompt_tokens": 11, "completion_tokens": 7,
                             "total_tokens": 18}}
        with mock.patch.object(llm_summary, "_resolve_config",
                               return_value=("https://api.example.com/v1", "k",
                                             "test-model", "openai")), \
                mock.patch.object(llm_summary.http_redirect, "open_same_origin",
                                  return_value=_Response(payload)):
            legacy = llm_summary._call_llm([{"role": "user", "content": "hi"}],
                                           json_mode=False)
            metered = llm_summary._call_llm_with_usage(
                [{"role": "user", "content": "hi"}], json_mode=False)

        self.assertEqual(legacy, ("hello", "test-model", "openai"),
                         "_call_llm 必须保持 3 元组旧签名")
        self.assertEqual(metered[:3], legacy)
        self.assertEqual(metered[3], {"prompt_tokens": 11, "completion_tokens": 7,
                                      "total_tokens": 18, "calls": 1})

    def test_missing_usage_defaults_to_zero(self):
        payload = {"choices": [{"message": {"content": "ok"}}]}
        with mock.patch.object(llm_summary, "_resolve_config",
                               return_value=("https://api.example.com/v1", "k",
                                             "m", "openai")), \
                mock.patch.object(llm_summary.http_redirect, "open_same_origin",
                                  return_value=_Response(payload)):
            _, _, _, usage = llm_summary._call_llm_with_usage(
                [{"role": "user", "content": "hi"}], json_mode=False)
        self.assertEqual(usage, {"prompt_tokens": 0, "completion_tokens": 0,
                                 "total_tokens": 0, "calls": 1})

    def test_summarize_accumulates_usage_from_mocked_calls(self):
        self._segments(2)

        def fake_llm(messages, timeout=180, json_mode=True):
            llm_summary._LAST_USAGE.value = {
                "prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}
            return _final_payload(), "mock", "test"

        with mock.patch.object(llm_summary, "_call_llm", side_effect=fake_llm):
            result = llm_summary.summarize(self.vid, save=True)

        self.assertEqual(result["scoring"]["usage"],
                         {"prompt_tokens": 100, "completion_tokens": 50,
                          "total_tokens": 150, "calls": 1})
        self.assertEqual(db.get_summary(self.vid)["scoring"]["usage"],
                         result["scoring"]["usage"])
        self.assertEqual(db.usage_totals()["total_tokens"], 150)
        self.assertEqual(db.usage_totals()["tasks"], 1)

    def test_retry_calls_are_counted_individually(self):
        self._segments(1)
        calls = {"n": 0}

        def fake_llm(messages, timeout=180, json_mode=True):
            calls["n"] += 1
            llm_summary._LAST_USAGE.value = {
                "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
            if calls["n"] == 1:
                return "{}", "mock", "test"
            return _final_payload(), "mock", "test"

        with mock.patch.object(llm_summary, "_call_llm", side_effect=fake_llm):
            result = llm_summary.summarize(self.vid, save=False)

        self.assertEqual(result["scoring"]["parse_retries"], 1)
        self.assertEqual(result["scoring"]["usage"],
                         {"prompt_tokens": 20, "completion_tokens": 10,
                          "total_tokens": 30, "calls": 2})

    def test_map_usage_is_included_and_budget_stops_extra_chunks(self):
        chunks = [(f"段{i}", "", float(i)) for i in range(6)]

        def fake_llm(messages, timeout=180, json_mode=True):
            llm_summary._LAST_USAGE.value = {
                "prompt_tokens": 30, "completion_tokens": 10, "total_tokens": 40}
            return json.dumps({"digest": "摘要", "highlights": [], "chapters": [],
                               "entities": [], "tools": []},
                              ensure_ascii=False), "mock", "test"

        usage = llm_summary._empty_usage()
        with mock.patch.object(llm_summary, "_call_llm", side_effect=fake_llm) as call:
            text, merged, ok = llm_summary._map_chunks(chunks, usage=usage, budget=10)

        self.assertGreater(ok, 0)
        self.assertLess(call.call_count, len(chunks), "达到预算后不得继续发起分片调用")
        self.assertEqual(usage["calls"], call.call_count)
        self.assertEqual(usage["total_tokens"], 40 * call.call_count)

    def test_token_budget_setting_and_flag(self):
        self._segments(1)
        self.assertEqual(db.DEFAULT_SETTINGS["token_budget_per_task"], 0)
        db.save_settings({"token_budget_per_task": 100})
        self.assertEqual(llm_summary.token_budget_per_task(), 100)

        def fake_llm(messages, timeout=180, json_mode=True):
            llm_summary._LAST_USAGE.value = {
                "prompt_tokens": 80, "completion_tokens": 40, "total_tokens": 120}
            return _final_payload(), "mock", "test"

        with mock.patch.object(llm_summary, "_call_llm", side_effect=fake_llm):
            result = llm_summary.summarize(self.vid, save=False)
        self.assertEqual(result["scoring"]["token_budget"], 100)
        self.assertTrue(result["scoring"]["budget_exceeded"])

    def test_usage_totals_include_qa_and_recorded_non_summary_calls(self):
        db.append_qa_message(self.vid, "assistant", "回答", citations=[],
                             usage={"prompt_tokens": 10, "completion_tokens": 5,
                                    "total_tokens": 15, "calls": 1})
        db.record_usage(self.vid, "vision",
                        {"prompt_tokens": 20, "completion_tokens": 10,
                         "total_tokens": 30, "calls": 2},
                        model="vision-model", provider="vision-provider")
        db.record_usage(self.vid, "asr", {"total_tokens": 7, "calls": 1})

        totals = db.usage_totals()

        self.assertEqual(totals["prompt_tokens"], 30)
        self.assertEqual(totals["completion_tokens"], 15)
        self.assertEqual(totals["total_tokens"], 52)
        self.assertEqual(totals["calls"], 4)

    def test_failed_summary_records_real_usage_without_fabricating_tokens(self):
        self._segments(1)
        payload = {"choices": [], "usage": {"prompt_tokens": 11,
                                            "completion_tokens": 7,
                                            "total_tokens": 18}}
        with mock.patch.object(llm_summary, "_resolve_config",
                               return_value=("https://api.example.com/v1", "k",
                                             "m", "openai")), \
                mock.patch.object(llm_summary.http_redirect, "open_same_origin",
                                  return_value=_Response(payload)):
            with self.assertRaises(llm_summary.SummarizeError):
                llm_summary.summarize(self.vid, save=False)

        totals = db.usage_totals()
        self.assertEqual(totals["prompt_tokens"], 11)
        self.assertEqual(totals["completion_tokens"], 7)
        self.assertEqual(totals["total_tokens"], 18)
        self.assertEqual(totals["calls"], 1)
        self.assertIsNone(db.get_summary(self.vid))

    def test_failed_summary_without_upstream_usage_keeps_tokens_at_zero(self):
        self._segments(1)
        payload = {"choices": []}
        with mock.patch.object(llm_summary, "_resolve_config",
                               return_value=("https://api.example.com/v1", "k",
                                             "m", "openai")), \
                mock.patch.object(llm_summary.http_redirect, "open_same_origin",
                                  return_value=_Response(payload)):
            with self.assertRaises(llm_summary.SummarizeError):
                llm_summary.summarize(self.vid, save=False)

        totals = db.usage_totals()
        self.assertEqual(totals["prompt_tokens"], 0)
        self.assertEqual(totals["completion_tokens"], 0)
        self.assertEqual(totals["total_tokens"], 0)


class VideoQaTest(_SummaryDbTest):
    def test_answer_and_timestamp_citations_are_persisted(self):
        db.append_segment(self.vid, {"start": 252.0, "end": 260.0,
                                     "text": "这里重点讨论了成本控制"}, 0)
        db.append_segment(self.vid, {"start": 3723.0, "end": 3730.0,
                                     "text": "最后给出长期数据"}, 1)
        self._summary()
        answer = "成本控制是重点 [04:12]，长期数据在 [1:02:03]，另有 [04:12] 重复引用。"
        captured = []

        def fake_llm(messages, timeout=180, json_mode=True):
            captured.append(messages)
            llm_summary._LAST_USAGE.value = {
                "prompt_tokens": 200, "completion_tokens": 60, "total_tokens": 260}
            return answer, "mock-model", "test-provider"

        with mock.patch.object(llm_summary, "_call_llm", side_effect=fake_llm):
            result = llm_summary.ask_video(self.vid, "成本是多少？", history=[
                {"role": "user", "content": "上一个问题"},
                {"role": "assistant", "content": "上一个回答"},
                {"role": "system", "content": "非法历史应被丢弃"},
            ])

        self.assertEqual(result["answer"], answer)
        self.assertEqual(result["citations"],
                         [{"label": "04:12", "t": 252},
                          {"label": "1:02:03", "t": 3723}])
        self.assertEqual(result["model"], "mock-model")
        self.assertEqual(result["provider"], "test-provider")
        self.assertEqual(result["usage"],
                         {"prompt_tokens": 200, "completion_tokens": 60,
                          "total_tokens": 260, "calls": 1})

        messages = captured[0]
        self.assertIn("严格", messages[0]["content"])
        self.assertIn("[MM:SS]", messages[0]["content"])
        context = messages[1]["content"]
        self.assertIn("【已有总结", context)
        self.assertIn("这里重点讨论了成本控制", context)
        self.assertIn("上一个问题", [m["content"] for m in messages])
        self.assertEqual(messages[-1]["content"], "问题：成本是多少？")
        roles = [m["role"] for m in messages]
        self.assertNotIn("system", roles[1:], "历史里的 system 消息不得注入")

        rows = db.list_qa_messages(self.vid)
        self.assertEqual([r["role"] for r in rows], ["user", "assistant"])
        self.assertEqual(rows[0]["content"], "成本是多少？")
        self.assertEqual(rows[1]["content"], answer)
        self.assertEqual(rows[1]["citations"], result["citations"])
        self.assertEqual(rows[1]["usage"], result["usage"])

    def test_failed_qa_records_real_usage(self):
        db.append_segment(self.vid, {"start": 0.0, "end": 1.0,
                                     "text": "开场内容"}, 0)
        payload = {"choices": [], "usage": {"prompt_tokens": 4,
                                            "completion_tokens": 2,
                                            "total_tokens": 6}}
        with mock.patch.object(llm_summary, "_resolve_config",
                               return_value=("https://api.example.com/v1", "k",
                                             "m", "openai")), \
                mock.patch.object(llm_summary.http_redirect, "open_same_origin",
                                  return_value=_Response(payload)):
            with self.assertRaises(llm_summary.SummarizeError):
                llm_summary.ask_video(self.vid, "讲了什么？")

        totals = db.usage_totals()
        self.assertEqual(totals["prompt_tokens"], 4)
        self.assertEqual(totals["completion_tokens"], 2)
        self.assertEqual(totals["total_tokens"], 6)
        self.assertEqual(totals["calls"], 1)
        self.assertEqual(db.list_qa_messages(self.vid), [])

    def test_answer_without_timestamps_has_no_citations(self):
        db.append_segment(self.vid, {"start": 0.0, "end": 1.0, "text": "开场"}, 0)
        with mock.patch.object(llm_summary, "_call_llm",
                               return_value=("视频没有提到定价。", "m", "p")):
            result = llm_summary.ask_video(self.vid, "定价是多少？")
        self.assertEqual(result["citations"], [])
        self.assertEqual(len(db.list_qa_messages(self.vid)), 2)

    def test_illegal_timestamps_are_ignored(self):
        self.assertEqual(llm_summary.parse_video_citations("[99:99] [00:75] [12:34]"),
                         [{"label": "12:34", "t": 754}])
        self.assertEqual(llm_summary.parse_video_citations("[2:03:04]"),
                         [{"label": "2:03:04", "t": 7384}])

    def test_history_is_bounded_and_question_required(self):
        self._segments(1)
        history = [{"role": "user", "content": "问" * 2000} for _ in range(10)]
        captured = []

        def fake_llm(messages, timeout=180, json_mode=True):
            captured.append(messages)
            return "好的 [00:00]", "m", "p"

        with mock.patch.object(llm_summary, "_call_llm", side_effect=fake_llm):
            llm_summary.ask_video(self.vid, "总结一下", history=history)

        history_messages = captured[0][2:-1]
        self.assertLessEqual(len(history_messages), llm_summary.QA_HISTORY_MAX_MESSAGES)
        self.assertLessEqual(sum(len(m["content"]) for m in history_messages),
                             llm_summary.QA_HISTORY_CHAR_BUDGET)
        with self.assertRaises(llm_summary.SummarizeError):
            llm_summary.ask_video(self.vid, "   ")

    def test_qa_context_is_bounded_for_long_transcripts(self):
        for i in range(2000):
            db.append_segment(self.vid, {
                "start": float(i), "end": float(i + 1),
                "text": f"第{i:04d}段 " + "长内容" * 20,
            }, i)
        captured = []

        def fake_llm(messages, timeout=180, json_mode=True):
            captured.append(messages)
            return "结论 [00:00]", "m", "p"

        with mock.patch.object(llm_summary, "_call_llm", side_effect=fake_llm):
            llm_summary.ask_video(self.vid, "第1500段讲了什么？")

        context = captured[0][1]["content"]
        self.assertLessEqual(len(context), llm_summary.QA_CONTEXT_CHAR_BUDGET)
        self.assertIn("第1500段", context, "关键词命中的原文片段必须优先进入上下文")
        self.assertIn("第0000段", context)
        self.assertIn("第1999段", context)

    def test_failed_answer_is_not_persisted(self):
        self._segments(1)
        with mock.patch.object(llm_summary, "_call_llm",
                               side_effect=llm_summary.SummarizeError("boom")):
            with self.assertRaises(llm_summary.SummarizeError):
                llm_summary.ask_video(self.vid, "问题")
        self.assertEqual(db.list_qa_messages(self.vid), [])

    def test_deleted_video_cannot_be_asked(self):
        with db.conn() as c:
            c.execute("DELETE FROM videos WHERE id=?", (self.vid,))
        with self.assertRaises(llm_summary.SummarizeError):
            llm_summary.ask_video(self.vid, "还能问吗")


class MotionAssetReferenceTest(_SummaryDbTest):
    """动态图片/实况：标签独立编号（动图N），index/id 保持原位置，旧引用仍可映射。"""

    def _write_motion_manifest(self):
        workdir = os.path.join(self.temp.name, "work", self.vid)
        assets_dir = os.path.join(workdir, "content_assets")
        os.makedirs(assets_dir)
        for name in ("a.webp", "b.webp", "c.webp", "d.webp", "e.webp"):
            with open(os.path.join(assets_dir, name), "wb") as file:
                file.write(b"RIFF0000WEBPVP8 ")
        items = [
            {"id": "image-1", "kind": "image", "order": 1, "label": "图1",
             "path": "content_assets/a.webp", "content_type": "image/webp",
             "motion": "still"},
            {"id": "image-2", "kind": "image", "order": 2, "label": "图2",
             "path": "content_assets/b.webp", "content_type": "image/webp",
             "motion": "still"},
            {"id": "image-3", "kind": "image", "order": 3, "label": "图3",
             "path": "content_assets/c.webp", "content_type": "image/webp",
             "motion": "still"},
            {"id": "image-4", "kind": "image", "order": 4, "label": "动图1",
             "path": "content_assets/d.webp", "content_type": "image/webp",
             "motion": "animation", "motion_frames": 2},
            {"id": "image-5", "kind": "image", "order": 5, "label": "动图2",
             "path": "content_assets/e.webp", "content_type": "image/webp",
             "motion": "live", "live_video_path": "content_assets/live.mp4",
             "has_audio": True},
        ]
        content_assets.write_manifest(workdir, {"kind": "image", "items": items})
        db.update(self.vid, workdir=workdir, content_kind="image",
                  manifest_path=content_assets.manifest_file(workdir))
        return workdir

    def test_motion_assets_keep_original_index_and_id(self):
        self._write_motion_manifest()
        timeline = db.get_timeline(self.vid)
        self.assertEqual([a["index"] for a in timeline["assets"]], [1, 2, 3, 4, 5])
        self.assertEqual([a["id"] for a in timeline["assets"]],
                         ["image-1", "image-2", "image-3", "image-4", "image-5"])
        self.assertEqual([a["label"] for a in timeline["assets"]],
                         ["图1", "图2", "图3", "动图1", "动图2"])

    def test_legacy_ocr_label_maps_to_motion_asset_by_ref_order_and_index(self):
        self._write_motion_manifest()
        db.save_ocr(self.vid, [
            {"start": 0.0, "end": 0.0, "text": "来源引用", "score": 0.9,
             "source_kind": "image", "source_ref": "image-4",
             "source_label": "图4", "display_order": 4},
            {"start": 0.0, "end": 0.0, "text": "顺序引用", "score": 0.9,
             "source_kind": "image", "source_label": "图4", "display_order": 4},
            {"start": 0.0, "end": 0.0, "text": "仅标签引用", "score": 0.9,
             "source_kind": "image", "source_label": "图4"},
        ])
        timeline = db.get_timeline(self.vid)
        by_text = {block["text"]: block for block in timeline["ocr"]}
        for text in ("来源引用", "顺序引用", "仅标签引用"):
            self.assertEqual(by_text[text]["asset_index"], 4, text)
            self.assertEqual(by_text[text]["asset_id"], "image-4", text)

    def test_parse_citations_accept_motion_labels_and_legacy_indexes(self):
        self._write_motion_manifest()
        timeline = db.get_timeline(self.vid)
        citations = llm_summary.parse_video_citations(
            "先看 [动图1]，再按旧引用 [图4]；最后是 [动图2]。", timeline=timeline)
        self.assertEqual(citations, [
            {"label": "动图1", "kind": "image", "asset_id": "image-4",
             "source_ref": "image-4", "index": 4, "asset_index": 4},
            {"label": "动图2", "kind": "image", "asset_id": "image-5",
             "source_ref": "image-5", "index": 5, "asset_index": 5},
        ], "旧 [图4] 与 [动图1] 指向同一素材时必须合并，并保留实际动图标签")
        self.assertEqual(
            llm_summary.parse_video_citations("[图5]", timeline=timeline),
            [{"label": "动图2", "kind": "image", "asset_id": "image-5",
              "source_ref": "image-5", "index": 5, "asset_index": 5}],
            "只写旧位置索引时也必须返回实际动图标签与 asset_index")

    def test_static_image_citations_keep_legacy_shape(self):
        self._write_motion_manifest()
        timeline = db.get_timeline(self.vid)
        self.assertEqual(
            llm_summary.parse_video_citations("[图2] 与 [00:07]", timeline=timeline),
            [{"label": "图2", "kind": "image", "asset_id": "image-2",
              "source_ref": "image-2"},
             {"label": "00:07", "t": 7}],
            "静态 [图N] 与时间戳的旧引用结构不能改变")

    def test_ask_video_persists_motion_citation(self):
        self._write_motion_manifest()
        db.save_ocr(self.vid, [{
            "start": 0.0, "end": 0.0, "text": "动图里的文字", "score": 0.9,
            "source_kind": "image", "source_ref": "image-4",
            "source_label": "动图1", "display_order": 4}])
        with mock.patch.object(llm_summary, "_call_llm",
                               return_value=("看 [动图1]", "m", "p")):
            result = llm_summary.ask_video(self.vid, "动图里写了什么？")
        self.assertEqual(result["citations"], [
            {"label": "动图1", "kind": "image", "asset_id": "image-4",
             "source_ref": "image-4", "index": 4, "asset_index": 4}])
        rows = db.list_qa_messages(self.vid)
        self.assertEqual(rows[-1]["citations"], result["citations"])

    def test_dynamic_subtitle_keeps_label_and_clip_local_time_in_qa_context(self):
        self._write_motion_manifest()
        db.append_segment(self.vid, {
            "start": 2.0, "end": 3.5, "text": "动图音频里提到成本",
            "source_kind": "image", "source_ref": "image-4",
            "source_label": "动图1", "display_order": 4,
        }, 0)
        captured = []

        def fake_llm(messages, timeout=180, json_mode=True):
            captured.append(messages)
            return "动图里提到了成本 [动图1]", "m", "p"

        with mock.patch.object(llm_summary, "_call_llm", side_effect=fake_llm):
            result = llm_summary.ask_video(self.vid, "动图1 讲了什么？")

        context = captured[0][1]["content"]
        self.assertIn("[动图1@2s] 动图音频里提到成本", context)
        self.assertIn("片段内", context)
        self.assertNotIn("[00:02] 动图音频里提到成本", context)
        self.assertEqual(result["citations"], [
            {"label": "动图1", "kind": "image", "asset_id": "image-4",
             "source_ref": "image-4", "index": 4, "asset_index": 4}])
        self.assertIn("片段内", llm_summary.QA_SYSTEM_PROMPT)

    def test_prompts_no_longer_call_all_assets_static_images(self):
        self._write_motion_manifest()
        db.save_ocr(self.vid, [{
            "start": 0.0, "end": 0.0, "text": "动图里的文字", "score": 0.9,
            "source_kind": "image", "source_ref": "image-4",
            "source_label": "动图1", "display_order": 4}])
        for prompt in (llm_summary.SYSTEM_PROMPT, llm_summary.CHUNK_SYSTEM_PROMPT,
                       llm_summary.QA_SYSTEM_PROMPT):
            self.assertIn("[动图N]", prompt)
            self.assertIn("[图N]", prompt)
        prompt, _ = llm_summary._build_prompt(self.vid)
        self.assertIn("[动图N]", prompt)
        context = llm_summary._qa_context(self.vid, "动图1 里写了什么")
        self.assertIn("[动图N]", context)
        self.assertIn("[图N]", context)
        self.assertNotIn("【静态图片素材】", context)


class QaStorageAndCleanupTest(_SummaryDbTest):
    def test_qa_table_is_part_of_task_cleanup(self):
        self.assertIn("qa_messages", db.TASK_TABLES)
        self.assertNotIn("qa_messages", db.ALL_RESULT_TABLES)
        db.append_qa_message(self.vid, "user", "问题")
        db.append_qa_message(self.vid, "assistant", "回答",
                             citations=[{"label": "00:01", "t": 1}],
                             usage={"total_tokens": 3})
        self.assertEqual(len(db.list_qa_messages(self.vid)), 2)
        self.assertEqual(db.clear_qa_messages(self.vid), 2)
        self.assertEqual(db.list_qa_messages(self.vid), [])

    def test_list_qa_messages_returns_latest_n_in_chronological_order(self):
        for i in range(5):
            db.append_qa_message(self.vid, "user", f"问题{i}")
            db.append_qa_message(self.vid, "assistant", f"回答{i}")

        rows = db.list_qa_messages(self.vid, limit=4)
        self.assertEqual([r["content"] for r in rows],
                         ["问题3", "回答3", "问题4", "回答4"],
                         "追问上下文/页面刷新必须取最新 N 条，且保持时间正序")
        self.assertEqual([r["content"] for r in db.list_qa_messages(self.vid, limit=1)],
                         ["回答4"])
        self.assertEqual(len(db.list_qa_messages(self.vid)), 10)

    def test_append_after_video_deleted_is_rejected(self):
        with db.conn() as c:
            c.execute("DELETE FROM videos WHERE id=?", (self.vid,))
        self.assertIsNone(db.append_qa_message(self.vid, "user", "孤儿问题"))
        self.assertEqual(db.list_qa_messages(self.vid), [])

    def test_list_completed_videos_only_returns_done(self):
        done_b = db.create_video("local://done-b", "local")
        pending = db.create_video("local://pending", "local")
        db.update(self.vid, status="done")
        db.update(done_b, status="done")
        db.update(pending, status="processing")
        ids = {row["id"] for row in db.list_completed_videos()}
        self.assertEqual(ids, {self.vid, done_b})

    def test_list_videos_keeps_default_limit_and_accepts_larger(self):
        default = inspect.signature(db.list_videos).parameters["limit"].default
        self.assertEqual(default, 50)
        for i in range(3):
            vid = db.create_video(f"local://page-{i}", "local")
            db.update(vid, status="done")
        self.assertEqual(len(db.list_videos()), 4)
        self.assertEqual(len(db.list_videos(2)), 2)
        self.assertEqual(len(db.list_videos(200)), 4)


if __name__ == "__main__":
    unittest.main()
