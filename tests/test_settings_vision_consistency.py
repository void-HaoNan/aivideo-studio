# -*- coding: utf-8 -*-
import os
import unittest


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(relative):
    with open(os.path.join(ROOT, relative), encoding="utf-8") as file:
        return file.read()


class SettingsVisionConsistencyTests(unittest.TestCase):
    def test_user_facing_files_do_not_use_relay_wording(self):
        files = [
            "README.md", "web/app.js", "packaging/setup_wizard.py",
            "docs/tutorials/cloud.html",
            "skill/aivideo-studio/references/commands.md",
        ]
        for relative in files:
            with self.subTest(relative=relative):
                self.assertNotIn("中转站", _read(relative))

    def test_main_vision_controls_match_summary_provider_model_workflow(self):
        html = _read("web/index.html")
        js = _read("web/app.js")
        for element_id in ("setVisionProvider", "setVisionModel", "setVisionBase",
                           "setVisionModelFetch", "setVisionModelHint",
                           "setVisionKey", "setVisionTest"):
            self.assertIn('id="%s"' % element_id, html)
        for function_name in ("setVisionModelOptions", "pickVisionModel",
                              "visionModelSupported"):
            self.assertIn("function %s(" % function_name, js)
        self.assertIn('"#setVisionProvider"', js)
        self.assertIn("vision_provider", js)
        self.assertIn('"qwen"', _read("app/db.py"))

    def test_progress_and_range_controls_use_shared_native_contracts(self):
        html = _read("web/index.html")
        css = _read("web/app.css")
        js = _read("web/app.js")
        self.assertIn('<progress class="dl-bar" id="accountInstallBar-douyin"', html)
        self.assertIn('<progress class="dl-bar" id="accountInstallBar-bili"', html)
        self.assertIn('<progress class="dl-bar" id="diaProgressBar"', html)
        self.assertIn(".dl-bar::-webkit-progress-value", css)
        self.assertIn(".dl-bar::-moz-progress-bar", css)
        self.assertIn('input[type="range"]::-webkit-slider-runnable-track', css)
        self.assertIn('input[type="range"]::-moz-range-track', css)
        self.assertIn("function syncRangeControl(", js)


if __name__ == "__main__":
    unittest.main()
