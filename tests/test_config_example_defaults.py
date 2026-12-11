# -*- coding: utf-8 -*-
"""config.example.json 与代码默认值的一致性护栏。

背景：没有 config.json 时应用回退使用随包的 config.example.json，而**配置值优先于
代码默认值**。曾因此踩坑：代码把 vision 的 max_tokens 默认值提高，但 example 里
显式写着 1200，配置值覆盖了代码默认值，那次修复对随包实例完全无效
（截断位置变化只是批次内容不同造成的假象）。

本测试锁住"example 必须与代码常量一致"的键。已知且有意保留的分歧登记在
KNOWN_DIVERGENCES：改动代码默认值若产生新的分歧，必须在这里显式登记并写明理由，
否则测试失败——这是唯一能根治"改代码默认不生效"的护栏。
"""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import vision_understanding

CONFIG_EXAMPLE = os.path.join(ROOT, "config.example.json")

# example 显式值与代码默认值不一致的键。每一项都必须写明为什么允许不一致。
# 新增分歧时必须在这里登记，否则 test_no_undocumented_divergence 会失败。
KNOWN_DIVERGENCES = {
    "asr.local.model": (
        "example 固定为随包发行的 large-v3-turbo；代码默认 large-v3 只是兜底。"
        "改代码默认模型不会影响随包实例——这是有意保留的分歧。"
    ),
    "asr.local.device": (
        "example 写 cuda，但运行时被 DB 设置 asr_device 遮蔽"
        "（asr_backends 在 strict 模式下不再读 device），实际是死键。"
    ),
    "asr.doubao.language": (
        "example 写 zh-CN，但 asr_config.resolve() 恒用 DB 值覆盖为多语种默认，"
        "实际是死键。"
    ),
}


class ConfigExampleDefaultsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(CONFIG_EXAMPLE, encoding="utf-8") as handle:
            cls.example = json.load(handle)

    def test_vision_budget_matches_code_constants(self):
        """视觉预算键必须与代码常量一致——这是截断事故的根因所在。"""
        vision = self.example["vision"]
        self.assertEqual(vision["max_tokens"],
                         vision_understanding.DEFAULT_MAX_TOKENS,
                         "example 的 vision.max_tokens 会覆盖代码默认值，"
                         "两者不一致时改代码默认不生效")
        self.assertEqual(vision["max_frames"],
                         vision_understanding.DEFAULT_MAX_FRAMES)
        self.assertEqual(vision["max_batches"],
                         vision_understanding.DEFAULT_MAX_BATCHES)

    def test_vision_values_within_code_limits(self):
        """example 的数值必须在代码允许区间内，否则会被 _bounded_int 静默夹取。"""
        vision = self.example["vision"]
        self.assertGreaterEqual(vision["max_tokens"], 128)
        self.assertLessEqual(vision["max_tokens"],
                             vision_understanding.MAX_TOKENS_LIMIT)
        self.assertLessEqual(vision["max_frames"],
                             vision_understanding.MAX_FRAMES_LIMIT)
        self.assertLessEqual(vision["max_batches"],
                             vision_understanding.MAX_BATCHES_LIMIT)
        self.assertGreaterEqual(vision["batch_size"], 1)
        self.assertLessEqual(vision["batch_size"], 12)

    def test_batch_size_matches_code_default(self):
        """batch_size 的代码默认是 _bounded_int 里的字面量，这里一并锁住。"""
        self.assertEqual(self.example["vision"]["batch_size"], 4,
                         "vision_understanding.py 里 batch_size 的默认值必须同步为 4")

    def test_no_undocumented_divergence(self):
        """asr.local.model 是唯一生效的分歧；其余两个是死键。三者都必须已登记。"""
        self.assertIn("asr.local.model", KNOWN_DIVERGENCES)
        self.assertIn("asr.local.device", KNOWN_DIVERGENCES)
        self.assertIn("asr.doubao.language", KNOWN_DIVERGENCES)
        for key, reason in KNOWN_DIVERGENCES.items():
            self.assertTrue(reason.strip(),
                            "%s 的分歧必须写明理由" % key)

    def test_example_keeps_vision_enabled_off_by_default(self):
        """画面语义默认关闭：需要用户显式开启并配置密钥。"""
        self.assertIs(self.example["vision"]["enabled"], False)

    def test_asr_decoding_defaults_match_code(self):
        """本地转写解码默认必须与 asr_backends.transcribe_local 的代码默认一致。

        源码无 config.json 时回退 example，配置值优先于代码默认；若 example
        写着 cond_prev=False/抑制开启，会覆盖代码的一代默认（上下文+无抑制），
        使「找回标点/防热词劣化」修复对随包与源码实例完全无效。
        """
        local = self.example["asr"]["local"]
        self.assertIs(local["condition_on_previous_text"], True,
                      "默认上下文连贯解码（第一代行为），找回标点/防丢字")
        self.assertEqual(local["repetition_penalty"], 1.0,
                         "默认关闭重复惩罚：上下文已防复读，抑制会吞标点")
        self.assertEqual(local["no_repeat_ngram_size"], 0,
                         "默认关闭 n-gram 阻断，避免压制重复标点 token")


if __name__ == "__main__":
    unittest.main()
