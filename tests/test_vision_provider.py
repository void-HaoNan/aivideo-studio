# -*- coding: utf-8 -*-
"""视觉模型筛选、GPU 回退原因与 provider 列表的离线回归。"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import env_check
import vision_understanding


class VisionModelHeuristicTests(unittest.TestCase):
    def test_common_visual_model_ids_are_detected(self):
        for model in ("qwen-vl-plus", "qwen-vl-max", "qwen2.5-vl-7b-instruct",
                      "qwen3-omni-flash", "gpt-4o", "gpt-4o-mini",
                      "gemini-1.5-pro", "claude-3-5-sonnet", "glm-4v",
                      "internvl2", "vision-pro"):
            self.assertTrue(vision_understanding.is_vision_model(model), model)

    def test_text_only_models_are_flagged(self):
        for model in ("deepseek-v4-pro", "qwen3-max", "text-embedding-3-large",
                      "gpt-4.1", "glm-4.6"):
            self.assertFalse(vision_understanding.is_vision_model(model), model)
            warning = vision_understanding.vision_model_warning(model)
            self.assertIn("该模型可能不支持视觉理解", warning)

    def test_supported_model_has_no_warning(self):
        self.assertEqual(
            vision_understanding.vision_model_warning("qwen-vl-plus"), "")

    def test_auto_pick_prefers_qwen_vl_plus_then_max_then_omni(self):
        models = ["qwen3-max", "qwen3-omni-flash", "qwen-vl-max",
                  "qwen-vl-plus", "gpt-4o"]
        self.assertEqual(
            vision_understanding.pick_vision_model(models), "qwen-vl-plus")
        self.assertEqual(
            vision_understanding.pick_vision_model(
                ["qwen3-max", "qwen3-omni-flash", "qwen-vl-max"]),
            "qwen-vl-max")
        self.assertEqual(
            vision_understanding.pick_vision_model(
                ["qwen3-max", "qwen3-omni-flash"]),
            "qwen3-omni-flash")

    def test_auto_pick_falls_back_to_first_visual_then_first_model(self):
        self.assertEqual(
            vision_understanding.pick_vision_model(
                ["qwen3-max", "gpt-4o", "gemini-2.0-flash"]),
            "gpt-4o")
        self.assertEqual(
            vision_understanding.pick_vision_model(["qwen3-max", "glm-4.6"]),
            "qwen3-max")
        self.assertEqual(vision_understanding.pick_vision_model([]), "")


class GpuReasonTests(unittest.TestCase):
    def _gpu(self, name="NVIDIA GeForce RTX 5060"):
        with mock.patch.object(env_check, "_asr_device_setting",
                               return_value="auto"), \
                mock.patch.object(env_check, "_cuda_device_count",
                                  return_value=1), \
                mock.patch.object(env_check, "_cuda_libraries_status",
                                  return_value=(False, ["cuBLAS"])), \
                mock.patch.object(env_check, "_gpu_device_name",
                                  return_value=name):
            return env_check._check_gpu()

    def test_blackwell_missing_cublas_reports_specific_reason(self):
        gpu = self._gpu()
        self.assertFalse(gpu["cuda_available"])
        self.assertEqual(gpu["effective_device"], "cpu")
        self.assertIn("Blackwell", gpu["fallback_reason"])
        self.assertIn("cuBLAS", gpu["fallback_reason"])
        self.assertIn("CPU", gpu["fallback_reason"])

    def test_older_gpu_missing_library_still_names_the_library(self):
        gpu = self._gpu("NVIDIA GeForce RTX 4090")
        self.assertIn("cuBLAS", gpu["fallback_reason"])
        self.assertNotIn("Blackwell", gpu["fallback_reason"])


class ProviderPayloadTests(unittest.TestCase):
    def test_provider_presets_stay_public_and_have_no_secret(self):
        import providers
        presets = providers.get_presets()
        self.assertTrue(presets)
        for item in presets:
            self.assertNotIn("api_key", item)
            self.assertIn("api_base", item)
            self.assertIn("default_model", item)

    def test_vision_notice_helper_is_explicit(self):
        import main
        self.assertIn("该模型可能不支持视觉理解",
                      main._vision_model_notice("qwen3-max"))
        self.assertEqual(main._vision_model_notice("qwen-vl-plus"), "")


if __name__ == "__main__":
    unittest.main()


class MainVisionWiringTests(unittest.TestCase):
    def test_vision_models_config_uses_vision_draft(self):
        import main
        base, key = main._models_config({
            "vision_api_base": "https://api.example.com/v1",
            "vision_api_key": "sk-vision-draft",
        })
        self.assertEqual(base, "https://api.example.com/v1")
        self.assertEqual(key, "sk-vision-draft")

    def test_test_vision_returns_explicit_warning(self):
        import main
        with mock.patch.object(main.vision_understanding, "test_connection",
                               return_value=("结构校验通过", "qwen3-max")):
            result = main.test_vision(main.SettingsReq(values={
                "vision_api_base": "https://api.example.com/v1",
                "vision_api_key": "sk-vision-test",
                "vision_model": "qwen3-max",
            }))
        self.assertTrue(result["ok"])
        self.assertFalse(result["vision_supported"])
        self.assertIn("该模型可能不支持视觉理解", result["warning"])
