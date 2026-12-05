# -*- coding: utf-8 -*-
"""旧版本兼容迁移：旧 tools、旧设置、旧 B 站 source 与旧 DPAPI 密文。

全部使用临时数据库；付费模型、网络请求一律不调用。
"""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import db
import secretbox


class _MigrationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-migration-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        self.addCleanup(self._restore)
        db.init()

    def _restore(self):
        db.DB_PATH = self.old_db_path

    def _rows(self, table, vid):
        with db.conn() as c:
            return [dict(r) for r in c.execute(
                f"SELECT * FROM {table} WHERE video_id=? ORDER BY rowid", (vid,))]

    def _setting(self, key):
        with db.conn() as c:
            row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else None


class SummaryToolsMigrationTest(_MigrationTest):
    def test_legacy_tools_are_converted_into_entities_once_and_keep_all_data(self):
        vid = db.create_video("local://tools-migration", "local")
        db.update(vid, status="done", title="旧任务")
        db.append_segment(vid, {"start": 42.5, "end": 44.0,
                               "text": "这里用 FunASR 做字幕转写"}, 0)
        db.save_ocr(vid, [{"start": 45.0, "end": 46.0, "text": "FunASR", "score": 0.9}])
        db.save_summary(vid, {
            "status": "done", "model": "old", "provider": "test", "overview": "旧总结",
            "highlights": ["旧要点"], "chapters": [], "takeaways": [], "sources": [],
            "scoring": {"segments_total": 1},
            "entities": [{"type": "ai", "name": "Whisper", "context": "转写",
                          "evidence": "Whisper", "t": 0, "score": 82, "url": ""}],
            "tools": ["Whisper", "FunASR"],
        })

        db.init()                       # 迁移：旧 tools 补成 tool 角色
        summary = db.get_summary(vid)
        roles = {(e["type"], e["name"]) for e in summary["entities"]}
        self.assertIn(("tool", "Whisper"), roles)
        self.assertIn(("tool", "FunASR"), roles)
        self.assertEqual(summary["overview"], "旧总结")
        self.assertEqual(summary["highlights"], ["旧要点"])
        self.assertEqual(summary["tools"], ["Whisper", "FunASR"])
        funasr = next(e for e in summary["entities"] if e["name"] == "FunASR")
        self.assertEqual(funasr["t"], 42.5)
        self.assertEqual(funasr["evidence"], "这里用 FunASR 做字幕转写")

        # 任务 ID、字幕、OCR 与说话人数据都必须保留
        self.assertEqual(db.get(vid)["id"], vid)
        self.assertEqual(len(self._rows("segments", vid)), 1)
        self.assertEqual(len(self._rows("ocr_blocks", vid)), 1)
        db.save_speaker_alias(vid, "0", "主讲人", source="manual", signature="sig")
        self.assertEqual(db.get_speaker_aliases(vid)[0]["name"], "主讲人")

        before = json.loads(json.dumps(summary, ensure_ascii=False))
        db.init()                       # 幂等：再次迁移不改变结果
        self.assertEqual(db.get_summary(vid), before)

    def test_read_path_no_longer_merges_tools_written_after_migration(self):
        vid = db.create_video("local://new-tools", "local")
        db.save_summary(vid, {
            "status": "done", "model": "new", "provider": "test", "overview": "新总结",
            "highlights": [], "chapters": [], "takeaways": [], "sources": [],
            "entities": [], "tools": ["未迁移工具"],
        })

        summary = db.get_summary(vid)
        self.assertEqual(summary["entities"], [],
                         "读取路径不得再长期兼容旧 tools")
        self.assertEqual(db.get_timeline(vid)["llm_entities"], [])


class BilibiliSourceMigrationTest(_MigrationTest):
    BVID = "BV1xx411c7mD"
    LEGACY = ("https://www.bilibili.com/video/" + BVID +
              "?bvid=" + BVID + "&avid=123&id=456&v=789&list=PL1&p=2&vd_source=abc")
    CLEAN = "https://www.bilibili.com/video/" + BVID + "?p=2"

    def test_legacy_source_is_canonicalized_without_losing_results_or_task_id(self):
        vid = db.create_video(self.LEGACY, "bilibili")
        db.update(vid, status="done", title="旧 B 站任务")
        db.append_segment(vid, {"start": 0.0, "end": 1.0, "text": "旧字幕"}, 0,
                          speaker="0")
        db.save_ocr(vid, [{"start": 0.0, "end": 1.0, "text": "旧画面", "score": 0.9}])
        db.save_visual(vid, [{"start": 0.0, "end": 1.0, "text": "旧语义",
                              "verbatim": "旧语义", "frame": "f.jpg", "model": "m"}])
        db.save_entities(vid, [{"type": "term", "value": "旧实体", "start": 0.0}])
        db.save_speaker_alias(vid, "0", "主讲人", source="manual", signature="sig")
        db.save_summary(vid, {"status": "done", "overview": "旧总结",
                              "entities": [{"type": "term", "name": "旧实体"}],
                              "tools": []})

        db.init()

        row = db.get(vid)
        self.assertEqual(row["source"], self.CLEAN)
        self.assertEqual(row["platform"], "bilibili")
        self.assertEqual(row["title"], "旧 B 站任务")
        self.assertEqual(len(self._rows("segments", vid)), 1)
        self.assertEqual(len(self._rows("ocr_blocks", vid)), 1)
        self.assertEqual(len(self._rows("visual_blocks", vid)), 1)
        self.assertEqual(len(self._rows("entities", vid)), 1)
        self.assertEqual(db.get_speaker_aliases(vid)[0]["name"], "主讲人")
        self.assertEqual(db.get_summary(vid)["overview"], "旧总结")

        db.init()                       # 幂等
        self.assertEqual(db.get(vid)["source"], self.CLEAN)

    def test_canonical_source_occupied_by_another_task_is_left_untouched(self):
        clean_vid = db.create_video(self.CLEAN, "bilibili")
        legacy_vid = db.create_video(self.LEGACY, "bilibili")
        db.append_segment(clean_vid, {"start": 0.0, "end": 1.0, "text": "规范任务"}, 0)
        db.append_segment(legacy_vid, {"start": 0.0, "end": 1.0, "text": "旧任务"}, 0)

        db.init()

        self.assertEqual(db.get(clean_vid)["source"], self.CLEAN)
        self.assertEqual(db.get(legacy_vid)["source"], self.LEGACY,
                         "目标 source 已被占用时不得覆盖或删除任一任务")
        self.assertEqual(len(self._rows("segments", clean_vid)), 1)
        self.assertEqual(len(self._rows("segments", legacy_vid)), 1)


class LegacySettingsAndSecretMigrationTest(_MigrationTest):
    def _seed(self, key, value):
        with db.conn() as c:
            c.execute("INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) "
                      "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      (key, json.dumps(value), db.now()))

    def test_retired_settings_are_deleted_but_valid_settings_and_tasks_survive(self):
        vid = db.create_video("local://settings", "local")
        db.append_segment(vid, {"start": 0.0, "end": 1.0, "text": "保留字幕"}, 0)
        for key in db.RETIRED_SETTING_KEYS:
            self._seed(key, False)
        self._seed("asr_backend", "doubao")

        for _ in range(2):
            db.init()
            with db.conn() as c:
                keys = {r["key"] for r in c.execute("SELECT key FROM settings")}
            self.assertFalse(keys & set(db.RETIRED_SETTING_KEYS))
            self.assertEqual(self._setting("asr_backend"), "doubao")
            self.assertEqual(len(self._rows("segments", vid)), 1)
        settings = db.get_settings()
        for key in db.RETIRED_SETTING_KEYS:
            self.assertNotIn(key, settings)

    def test_legacy_dpapi_rewraps_when_readable_and_keeps_data(self):
        vid = db.create_video("local://secret-rewrap", "local")
        self._seed("api_key", "dpapi:v0:OLD-CIPHERTEXT")

        with mock.patch.object(secretbox, "rewrap",
                               return_value=("dpapi:v1:NEW-CIPHERTEXT", "rewrapped")):
            db.init()

        self.assertEqual(self._setting("api_key"), "dpapi:v1:NEW-CIPHERTEXT")
        self.assertEqual(db.get(vid)["id"], vid)
        self.assertEqual(db.get_settings()["secret_reentry_required"], [])

    def test_unreadable_legacy_dpapi_requires_reentry_and_is_never_cleared(self):
        self._seed("api_key", "dpapi:OLD-CIPHERTEXT")
        self._seed("asr_doubao_key", "dpapi:v0:OLD-DOUBAO")

        def unreadable(stored):
            return stored, "unreadable"

        with mock.patch.object(secretbox, "rewrap", side_effect=unreadable):
            db.init()
            db.init()                   # 幂等：重复迁移仍保留原密文

        self.assertEqual(self._setting("api_key"), "dpapi:OLD-CIPHERTEXT")
        self.assertEqual(self._setting("asr_doubao_key"), "dpapi:v0:OLD-DOUBAO")
        settings = db.get_settings()
        self.assertEqual(sorted(settings["secret_reentry_required"]),
                         ["api_key", "asr_doubao_key"])
        self.assertIsInstance(settings.get("secret_reentry_required"), list)

        # 用户重新填写后解除重填标记
        with mock.patch.object(secretbox, "seal", return_value="dpapi:v1:FRESH"):
            db.save_settings({"api_key": "sk-fresh"})
        self.assertEqual(db.get_settings()["secret_reentry_required"], ["asr_doubao_key"])


class DescriptionSchemaMigrationTest(unittest.TestCase):
    """旧库补 description 列：不重建表、不丢任务行。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-description-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        self.addCleanup(lambda: setattr(db, "DB_PATH", self.old_db_path))

    def test_old_videos_table_gains_description_without_losing_rows(self):
        os.makedirs(os.path.dirname(db.DB_PATH), exist_ok=True)
        conn = sqlite3.connect(db.DB_PATH)
        try:
            conn.execute(
                "CREATE TABLE videos (id TEXT PRIMARY KEY, source TEXT, platform TEXT, "
                "status TEXT, created_at TEXT, updated_at TEXT)")
            conn.execute(
                "INSERT INTO videos VALUES ('old1','local://old','local','done','','')")
            conn.commit()
        finally:
            conn.close()

        db.init()
        db.init()

        with db.conn() as c:
            cols = {row["name"] for row in c.execute("PRAGMA table_info(videos)")}
        self.assertIn("description", cols)
        row = db.get("old1")
        self.assertEqual(row["source"], "local://old")
        self.assertIsNone(row.get("description"))

        db.update("old1", description="旧任务简介")
        self.assertEqual(db.get("old1")["description"], "旧任务简介")
        db.init()
        self.assertEqual(db.get("old1")["description"], "旧任务简介")


class SecretboxLegacyFormatTest(unittest.TestCase):
    def test_legacy_formats_are_detected_but_current_is_not(self):
        self.assertTrue(secretbox.is_legacy_ciphertext("dpapi:v0:abc"))
        self.assertTrue(secretbox.is_legacy_ciphertext("dpapi:abc"))
        self.assertTrue(secretbox.is_legacy_ciphertext(
            secretbox.LEGACY_DPAPI_RAW_PREFIX + "abc"))
        self.assertFalse(secretbox.is_legacy_ciphertext("dpapi:v1:abc"))
        self.assertFalse(secretbox.is_legacy_ciphertext("keychain:v1:abc"))
        self.assertFalse(secretbox.is_legacy_ciphertext("sk-plain"))

    def test_unreadable_legacy_ciphertext_is_preserved_for_retry(self):
        stored = "dpapi:v0:not-a-real-blob"
        with mock.patch.object(secretbox, "_dpapi_ready", return_value=True), \
                mock.patch.object(secretbox, "_dpapi_unseal", return_value=""):
            self.assertEqual(secretbox.rewrap(stored), (stored, "unreadable"))

    def test_readable_legacy_ciphertext_is_resealed(self):
        with mock.patch.object(secretbox, "_dpapi_ready", return_value=True), \
                mock.patch.object(secretbox, "_dpapi_unseal", return_value="sk-old"), \
                mock.patch.object(secretbox, "seal", return_value="dpapi:v1:new"):
            self.assertEqual(secretbox.rewrap("dpapi:old"),
                             ("dpapi:v1:new", "rewrapped"))


if __name__ == "__main__":
    unittest.main()
