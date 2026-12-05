# -*- coding: utf-8 -*-
"""播放器悬浮字幕外观设置：默认值、范围/类型校验与持久化；溢出键已废止。

预览字号（subs_font_size）与全屏字号（subs_font_size_fullscreen）各自独立。
使用临时数据库，不启动服务、不联网。
"""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import db
import main


class _SettingsBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-subs-settings-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        self.addCleanup(self._restore)
        db.init()

    def _restore(self):
        db.DB_PATH = self.old_db_path

    def _stored(self, key):
        with db.conn() as c:
            row = c.execute("SELECT value FROM settings WHERE key=?",
                            (key,)).fetchone()
        return None if row is None else db.json.loads(row["value"])


class SubsSettingsDefaultsTest(_SettingsBase):
    def test_defaults_present_and_correct(self):
        self.assertEqual(db.DEFAULT_SETTINGS["subs_font_size"], 15)
        self.assertEqual(db.DEFAULT_SETTINGS["subs_bg_opacity"], 62)
        settings = db.get_settings()
        self.assertEqual(settings["subs_font_size"], 15)
        self.assertEqual(settings["subs_bg_opacity"], 62)

    def test_overflow_setting_is_removed(self):
        # 溢出处理固定为平滑滚动，不再作为可写设置项
        self.assertNotIn("subs_overflow", db.DEFAULT_SETTINGS)
        self.assertIn("subs_overflow", db.RETIRED_SETTING_KEYS)
        self.assertNotIn("subs_overflow", db.get_settings())


class SubsSettingsWriteTest(_SettingsBase):
    def test_valid_values_persist(self):
        saved = main.put_settings(main.SettingsReq(values={
            "subs_font_size": 22,
            "subs_bg_opacity": 40,
        }))
        self.assertEqual(saved["subs_font_size"], 22)
        self.assertEqual(saved["subs_bg_opacity"], 40)
        self.assertEqual(db.get_setting("subs_font_size"), 22)
        self.assertEqual(db.get_setting("subs_bg_opacity"), 40)

    def test_range_boundaries_accepted(self):
        cases = (
            ({"subs_font_size": 12}, "subs_font_size", 12),
            ({"subs_font_size": 28}, "subs_font_size", 28),
            ({"subs_bg_opacity": 0}, "subs_bg_opacity", 0),
            ({"subs_bg_opacity": 100}, "subs_bg_opacity", 100),
        )
        for values, key, expected in cases:
            with self.subTest(values=values):
                main.put_settings(main.SettingsReq(values=values))
                self.assertEqual(db.get_setting(key), expected)

    def test_out_of_range_rejected_and_not_persisted(self):
        for values in ({"subs_font_size": 11}, {"subs_font_size": 29},
                       {"subs_bg_opacity": -1}, {"subs_bg_opacity": 101}):
            with self.subTest(values=values):
                with self.assertRaises(main.HTTPException) as ctx:
                    main._validate_settings(values)
                self.assertEqual(ctx.exception.status_code, 400)
                with self.assertRaises(main.HTTPException):
                    main.put_settings(main.SettingsReq(values=values))
                key = next(iter(values))
                self.assertIsNone(self._stored(key))
                self.assertEqual(db.get_setting(key),
                                 db.DEFAULT_SETTINGS[key])

    def test_wrong_types_rejected(self):
        bad_values = (
            {"subs_font_size": "15"},
            {"subs_font_size": 15.0},
            {"subs_font_size": True},
            {"subs_font_size": None},
            {"subs_bg_opacity": "62"},
            {"subs_bg_opacity": 62.0},
            {"subs_bg_opacity": False},
        )
        for values in bad_values:
            with self.subTest(values=values):
                with self.assertRaises(main.HTTPException) as ctx:
                    main._validate_settings(values)
                self.assertEqual(ctx.exception.status_code, 400)
                with self.assertRaises(main.HTTPException):
                    main.put_settings(main.SettingsReq(values=values))
                key = next(iter(values))
                self.assertIsNone(self._stored(key))

    def test_removed_overflow_key_is_rejected(self):
        # 契约：PUT 携带 subs_overflow → 400 未知设置项，且不落库、不回传
        for value in ("scroll", "fit", "ellipsis", "fade", "", None, 1):
            with self.subTest(value=value):
                with self.assertRaises(main.HTTPException) as ctx:
                    main._validate_settings({"subs_overflow": value})
                self.assertEqual(ctx.exception.status_code, 400)
                with self.assertRaises(main.HTTPException) as ctx:
                    main.put_settings(main.SettingsReq(
                        values={"subs_overflow": value}))
                self.assertEqual(ctx.exception.status_code, 400)
                self.assertIsNone(self._stored("subs_overflow"))
                self.assertNotIn("subs_overflow", db.get_settings())

    def test_legacy_overflow_row_is_ignored(self):
        # 旧库残留的 subs_overflow 行不影响读取，迁移时清除
        with db.conn() as c:
            c.execute("INSERT INTO settings(key,value,updated_at) VALUES(?,?,?)",
                      ("subs_overflow", db.json.dumps("fit"), db.now()))
        self.assertNotIn("subs_overflow", db.get_settings())
        self.assertIsNone(db.get_setting("subs_overflow"))
        db.init()
        self.assertIsNone(self._stored("subs_overflow"))


class SubsFullscreenFontSizeTest(_SettingsBase):
    """全屏字幕字号独立于预览窗口字号：默认 25，范围 12–48。"""

    def test_default_and_range_registered(self):
        self.assertEqual(db.DEFAULT_SETTINGS["subs_font_size_fullscreen"], 25)
        self.assertEqual(db.get_settings()["subs_font_size_fullscreen"], 25)
        self.assertEqual(db.get_setting("subs_font_size_fullscreen"), 25)
        self.assertEqual(main.RANGED_INT_SETTING_KEYS["subs_font_size_fullscreen"],
                         (12, 48))
        # 预览窗口键保持原范围与默认值
        self.assertEqual(main.RANGED_INT_SETTING_KEYS["subs_font_size"], (12, 28))
        self.assertEqual(db.DEFAULT_SETTINGS["subs_font_size"], 15)

    def test_valid_values_persist_without_touching_preview_size(self):
        saved = main.put_settings(main.SettingsReq(values={
            "subs_font_size_fullscreen": 32,
        }))
        self.assertEqual(saved["subs_font_size_fullscreen"], 32)
        self.assertEqual(db.get_setting("subs_font_size_fullscreen"), 32)
        self.assertEqual(db.get_setting("subs_font_size"), 15)

    def test_range_boundaries_accepted(self):
        for value in (12, 48):
            with self.subTest(value=value):
                main.put_settings(main.SettingsReq(values={
                    "subs_font_size_fullscreen": value,
                }))
                self.assertEqual(db.get_setting("subs_font_size_fullscreen"), value)

    def test_out_of_range_rejected_and_not_persisted(self):
        for value in (11, 49, 0, -1, 100):
            with self.subTest(value=value):
                with self.assertRaises(main.HTTPException) as ctx:
                    main._validate_settings(
                        {"subs_font_size_fullscreen": value})
                self.assertEqual(ctx.exception.status_code, 400)
                with self.assertRaises(main.HTTPException):
                    main.put_settings(main.SettingsReq(
                        values={"subs_font_size_fullscreen": value}))
                self.assertIsNone(self._stored("subs_font_size_fullscreen"))
                self.assertEqual(db.get_setting("subs_font_size_fullscreen"), 25)

    def test_wrong_types_rejected(self):
        for value in ("25", 25.0, True, False, None, [25], {"px": 25}):
            with self.subTest(value=value):
                with self.assertRaises(main.HTTPException) as ctx:
                    main._validate_settings(
                        {"subs_font_size_fullscreen": value})
                self.assertEqual(ctx.exception.status_code, 400)
                with self.assertRaises(main.HTTPException):
                    main.put_settings(main.SettingsReq(
                        values={"subs_font_size_fullscreen": value}))
                self.assertIsNone(self._stored("subs_font_size_fullscreen"))

    def test_preview_and_fullscreen_ranges_are_independent(self):
        # 29 超出预览范围但仍在全屏范围内
        main.put_settings(main.SettingsReq(values={
            "subs_font_size_fullscreen": 29,
        }))
        self.assertEqual(db.get_setting("subs_font_size_fullscreen"), 29)
        with self.assertRaises(main.HTTPException):
            main.put_settings(main.SettingsReq(values={"subs_font_size": 29}))
        self.assertEqual(db.get_setting("subs_font_size"), 15)
        # 反向：写预览字号不影响全屏字号
        main.put_settings(main.SettingsReq(values={"subs_font_size": 18}))
        self.assertEqual(db.get_setting("subs_font_size"), 18)
        self.assertEqual(db.get_setting("subs_font_size_fullscreen"), 29)


class SubsSettingsIsolationTest(_SettingsBase):
    def test_independent_of_existing_settings(self):
        main.put_settings(main.SettingsReq(values={
            "translate_target_language": "ja",
            "translate_default_on": True,
            "subs_default_on": True,
            "token_budget_per_task": 500,
        }))
        main.put_settings(main.SettingsReq(values={
            "subs_font_size": 20,
            "subs_bg_opacity": 80,
        }))
        self.assertEqual(db.get_setting("translate_target_language"), "ja")
        self.assertTrue(db.get_setting("translate_default_on"))
        self.assertTrue(db.get_setting("subs_default_on"))
        self.assertEqual(db.get_setting("token_budget_per_task"), 500)
        self.assertEqual(db.get_setting("subs_font_size"), 20)
        self.assertEqual(db.get_setting("subs_bg_opacity"), 80)

    def test_existing_settings_write_keeps_subs_values(self):
        main.put_settings(main.SettingsReq(values={
            "subs_font_size": 18,
            "subs_bg_opacity": 55,
        }))
        main.put_settings(main.SettingsReq(values={
            "translate_target_language": "en",
            "token_budget_per_task": 1,
        }))
        self.assertEqual(db.get_setting("subs_font_size"), 18)
        self.assertEqual(db.get_setting("subs_bg_opacity"), 55)


if __name__ == "__main__":
    unittest.main()
