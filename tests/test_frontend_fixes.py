# -*- coding: utf-8 -*-
"""本轮前端修复契约：顶层提示浮层、引擎切换说明、素材来源隔离。

所有行为场景复用 test_frontend_v2 的 Node vm 夹具；不联网、不访问真实数据。
"""
import json
import os
import subprocess
import tempfile
import unittest

from tests.test_frontend_v2 import (
    APP_JS, BASE_SETTINGS, FIXTURE_ITEMS, NODE, ROOT, V2_HARNESS,
)

with open(APP_JS, encoding="utf-8") as _file:
    JS = _file.read()
with open(os.path.join(ROOT, "web", "app.css"), encoding="utf-8") as _file:
    CSS = _file.read()
with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as _file:
    HTML = _file.read()

LANGUAGE_CODES = [
    "zh-CN", "en-US", "ja-JP", "id-ID", "es-MX", "pt-BR", "de-DE", "fr-FR",
    "ko-KR", "fil-PH", "ms-MY", "th-TH", "ar-SA", "it-IT", "bn-BD", "el-GR",
    "nl-NL", "ru-RU", "tr-TR", "vi-VN", "pl-PL", "ro-RO", "ne-NP", "uk-UA",
    "yue-CN",
]


class FrontendFixContractTest(unittest.TestCase):
    def test_hint_tips_use_a_top_level_fixed_layer(self):
        self.assertIn('id="hintTooltip"', HTML)
        self.assertIn('popover="manual"', HTML)
        self.assertRegex(CSS, r"\.hint-tooltip\{[^}]*position:fixed")
        self.assertRegex(CSS, r"\.hint-tooltip\{[^}]*z-index:")
        self.assertNotIn("attr(data-tip)", CSS)
        self.assertNotRegex(CSS, r"\.hint-icon[^,{]*::after")
        for token in ("showPopover", "innerWidth", "innerHeight",
                      "getBoundingClientRect", "data-placement"):
            self.assertIn(token, JS)

    def test_engine_notice_and_language_options_match_official_contract(self):
        self.assertIn('id="engineNoticeDialog"', HTML)
        self.assertIn('id="engineNoticeTitle"', HTML)
        self.assertIn('id="engineNoticeBody"', HTML)
        self.assertIn('id="setAsrLanguage"', HTML)
        self.assertIn('id="asrLanguageField"', HTML)
        for code in LANGUAGE_CODES:
            self.assertIn('value="%s"' % code, HTML)
        self.assertIn('value="auto"', HTML)
        for text in ("上海话", "闽南语", "四川", "陕西", "粤语",
                     "其他语种", "自动识别", "无需选择语言"):
            self.assertIn(text, HTML + JS)
        self.assertIn("说话人分离仅", HTML + JS)
        self.assertNotIn("只支持中文", HTML + JS)
        self.assertNotIn("仅支持中文", HTML + JS)
        start = HTML.index('id="reprocessDialog"')
        block = HTML[start:HTML.index("</dialog>", start)]
        self.assertNotIn('id="setAsrLanguage"', block)
        self.assertNotIn('name="asr_doubao_language"', block)
        self.assertNotIn('id="reprocessLanguage"', HTML)

    def test_asset_scope_helpers_use_source_fields_and_text_fallback(self):
        for token in ("source_ref", "source_label", "asset_index",
                      "evidence", "context", "carouselScope",
                      "segmentInCurrentScope", "entityMatchesCurrentScope"):
            self.assertIn(token, JS)
        self.assertIn("当前素材", JS)


class FrontendFixBehaviorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.harness = os.path.join(cls.tmp.name, "harness_fixes.js")
        with open(cls.harness, "w", encoding="utf-8") as file:
            file.write(V2_HARNESS)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_scenario(self, name, config=None):
        cmd = [NODE, self.harness, APP_JS, name]
        if config is not None:
            cmd.append(json.dumps(config, ensure_ascii=False))
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120, cwd=ROOT)
        lines = [line for line in (proc.stdout or "").splitlines() if line.strip()]
        if not lines:
            self.fail("harness 无输出：rc=%s stderr=%s" % (proc.returncode,
                                                          proc.stderr))
        try:
            payload = json.loads(lines[-1])
        except ValueError:
            self.fail("harness 输出不是 JSON：%r stderr=%s" % (lines[-1],
                                                              proc.stderr))
        if not payload.get("ok"):
            self.fail("场景 %s 执行失败：%s" % (name, payload.get("error")))
        return payload["result"]

    def config(self, **overrides):
        cfg = {
            "data": {},
            "items": FIXTURE_ITEMS,
            "settings": dict(BASE_SETTINGS),
            "summary": {"status": "none"},
        }
        cfg.update(overrides)
        return cfg

    def test_hint_tooltip_flips_clamps_and_keeps_interaction_consistent(self):
        result = self.run_scenario("v3_hint_tooltip_viewport", self.config())
        self.assertFalse(result.get("missing"), "缺少 #hintTooltip 浮层")
        pinned = result["pinned"]
        self.assertFalse(pinned["hidden"])
        self.assertIn("留空", pinned["text"])
        self.assertTrue(pinned["bodyChild"], "提示必须是 body 级浮层")
        self.assertFalse(pinned["inSettings"],
                         "提示不能留在会被 overflow 裁剪的设置面板内")
        self.assertEqual(pinned["placement"], "above",
                         "下方空间不足必须向上翻转")
        self.assertLessEqual(int(str(pinned["left"]).replace("px", "")), 572,
                             "右边界必须按视口宽度 clamp")
        self.assertLess(int(str(pinned["top"]).replace("px", "")), 520)
        self.assertFalse(result["afterPinnedLeave"]["hidden"],
                         "点击固定的提示不能因鼠标离开而消失")
        self.assertTrue(result["afterEsc"]["hidden"])
        self.assertTrue(result["afterEsc"]["dismissed"])
        self.assertFalse(result["afterEsc"]["tipOpen"])
        hover = result["hover"]
        self.assertFalse(hover["hidden"])
        self.assertEqual(hover["placement"], "below",
                         "上方空间不足时应翻转到下方")
        self.assertLessEqual(int(str(hover["left"]).replace("px", "")), 572)
        self.assertNotEqual(result["scrolled"]["top"], hover["top"],
                            "滚动后必须按 trigger 新位置重新定位")
        self.assertEqual(result["scrolled"]["placement"], "below")
        self.assertTrue(result["afterHoverLeave"]["hidden"])
        self.assertFalse(result["focused"]["hidden"],
                         "键盘 focus 也必须显示提示")

    def test_engine_switch_notice_only_for_user_changes_and_language_scope(self):
        result = self.run_scenario("v2_engine_switch_notice", self.config())
        self.assertFalse(result.get("missing"), "缺少引擎切换说明对话框")
        self.assertFalse(result["initial"]["open"],
                         "读取设置（程序化赋值）不得弹出说明")
        cloud = result["cloud"]
        self.assertTrue(cloud["open"], "用户切到云端必须弹出说明")
        for text in ("中文", "英文", "上海话", "闽南语", "四川", "陕西",
                     "粤语", "其他语种", "自动识别"):
            self.assertIn(text, cloud["body"])
        self.assertFalse(cloud["cloudHidden"])
        self.assertTrue(cloud["languageVisible"],
                        "云端设置必须显示语言下拉")
        local = result["local"]
        self.assertTrue(local["open"], "用户切回本地必须弹出说明")
        self.assertIn("无需选择语言", local["body"])
        self.assertNotIn("其他语种", local["body"])
        self.assertTrue(local["cloudHidden"])
        self.assertFalse(local["languageVisible"],
                         "本地设置必须隐藏语言下拉")
        self.assertFalse(result["silent"]["open"],
                         "仅程序化改值不得再次弹窗")
        values = result["languageValues"]
        self.assertEqual(len(values), 27,
                         "语言下拉应包含默认、自动与 25 个语种")
        for code in ["", "auto"] + LANGUAGE_CODES:
            self.assertIn(code, values)
        reprocess = result["reprocessNotice"]
        self.assertTrue(reprocess["open"],
                        "重处理里用户切换引擎也应提示")
        self.assertTrue(reprocess["reprocessOpen"])
        self.assertIn("云端", reprocess["title"])
        self.assertFalse(reprocess["languageInReprocess"],
                         "重处理不得新增任务级语言选择")

    def test_language_setting_roundtrips_when_backend_exposes_key(self):
        settings = dict(BASE_SETTINGS)
        settings.update({"asr_backend": "doubao",
                         "asr_doubao_language": "ja-JP"})
        result = self.run_scenario("v2_language_setting_roundtrip",
                                   self.config(settings=settings))
        initial = result["initial"]
        self.assertEqual(initial["value"], "ja-JP")
        self.assertFalse(initial["cloudHidden"])
        self.assertFalse(initial["fieldHidden"])
        self.assertFalse(initial["selectHidden"])
        self.assertIn("未保存修改", result["dirty"])
        body = result["body"]
        self.assertIsNotNone(body, "保存设置必须发出 PUT")
        values = body.get("values") or {}
        self.assertEqual(values.get("asr_doubao_language"), "yue-CN",
                         "后端暴露语言设置后必须随设置一起保存")
        self.assertEqual(result["stored"], "yue-CN",
                         "语言偏好应同时保存在本机")

    def test_multi_asset_scope_isolates_center_but_summary_keeps_all(self):
        result = self.run_scenario("v3_asset_scope_isolation", self.config())

        def joined(snapshot, key):
            return " ".join(snapshot[key])

        still1 = result["still1"]
        self.assertEqual(still1["transcript"], [],
                         "静态图不得显示任何动图字幕")
        self.assertIn("静图一", joined(still1, "visual"))
        self.assertNotIn("动图一", joined(still1, "visual"))
        self.assertNotIn("静图二", joined(still1, "visual"))
        self.assertIn("静图一实体", joined(still1, "entity"))
        self.assertNotIn("动图一实体", joined(still1, "entity"))
        self.assertNotIn("静图二实体", joined(still1, "entity"))
        self.assertNotIn("无法归属实体", joined(still1, "entity"))
        self.assertTrue(still1["speakerHidden"],
                        "静态图没有字幕时不得显示其他素材的说话人")

        motion1 = result["motion1"]
        self.assertIn("动图一独有字幕", joined(motion1, "transcript"))
        self.assertNotIn("动图二独有字幕", joined(motion1, "transcript"))
        self.assertIn("动图一", joined(motion1, "visual"))
        self.assertNotIn("静图一", joined(motion1, "visual"))
        self.assertIn("动图一实体", joined(motion1, "entity"))
        self.assertNotIn("静图一实体", joined(motion1, "entity"))
        self.assertFalse(motion1["speakerHidden"])

        still2 = result["still2"]
        self.assertEqual(still2["transcript"], [])
        self.assertIn("静图二", joined(still2, "visual"))
        self.assertNotIn("动图二", joined(still2, "visual"))
        self.assertIn("静图二实体", joined(still2, "entity"))
        self.assertNotIn("动图二实体", joined(still2, "entity"))

        motion2 = result["motion2"]
        self.assertIn("动图二独有字幕", joined(motion2, "transcript"))
        self.assertIn("动图二", joined(motion2, "visual"))
        self.assertIn("动图二实体", joined(motion2, "entity"))
        self.assertNotIn("无法归属实体", joined(motion2, "entity"))

        summary = " ".join(result["summaryEntities"])
        for name in ("静图一实体", "动图一实体", "静图二实体",
                     "动图二实体", "无法归属实体"):
            self.assertIn(name, summary,
                          "右侧 AI 总结必须保留全部素材的实体")
        self.assertEqual(result["dataEntities"], 5,
                         "中间面板过滤不得改写总结/Q&A 数据")

    def test_mixed_main_video_scope_does_not_mix_image_rows(self):
        result = self.run_scenario("v3_mixed_main_video_scope", self.config())
        main = result["main"]
        self.assertIn("主视频字幕", " ".join(main["transcript"]))
        self.assertNotIn("动图一独有字幕", " ".join(main["transcript"]))
        self.assertIn("主视频", " ".join(main["visual"]))
        self.assertNotIn("图一独有文字", " ".join(main["visual"]))
        self.assertNotIn("动图一独有文字", " ".join(main["visual"]))
        self.assertIn("视频实体", " ".join(main["entity"]))
        self.assertNotIn("图一实体", " ".join(main["entity"]))
        self.assertNotIn("动图一实体", " ".join(main["entity"]))

        still = result["still"]
        self.assertEqual(still["transcript"], [],
                         "主视频字幕不得出现在静态图页")
        self.assertIn("图一独有文字", " ".join(still["visual"]))
        self.assertNotIn("主视频独有文字", " ".join(still["visual"]))
        self.assertIn("图一实体", " ".join(still["entity"]))
        self.assertNotIn("视频实体", " ".join(still["entity"]))

        live = result["live"]
        self.assertIn("动图一独有字幕", " ".join(live["transcript"]))
        self.assertNotIn("主视频字幕", " ".join(live["transcript"]))
        self.assertIn("动图一独有文字", " ".join(live["visual"]))
        self.assertNotIn("主视频独有文字", " ".join(live["visual"]))
        self.assertIn("动图一实体", " ".join(live["entity"]))
        self.assertNotIn("视频实体", " ".join(live["entity"]))


if __name__ == "__main__":
    unittest.main()
