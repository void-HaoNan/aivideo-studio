# -*- coding: utf-8 -*-
"""画面搜索回归：/api/search 的画面范围必须同时覆盖 OCR 与视觉事实。

要求：返回结果用 src 区分来源（ocr / visual），并携带 video_id 与 start，
前端才能按视频与时间跳转。只用临时数据库，不启动服务、不联网。
"""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import content_assets
import db
import main


class VisualSearchTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-visual-search-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        self.addCleanup(setattr, db, "DB_PATH", self.old_db_path)
        db.init()
        self.vid = db.create_video("local://visual-search-" + self.id(), "local")
        self.other = db.create_video("local://visual-search-other-" + self.id(), "local")
        db.append_segment(self.vid, {"start": 2.0, "end": 3.0, "text": "口播提到优惠券"}, 0)
        db.save_ocr(self.vid, [{"start": 5.0, "end": 6.0, "text": "优惠券二维码", "score": 0.9}])
        db.save_visual(self.vid, [{"start": 12.0, "end": 15.0, "text": "画面展示优惠券领取页面",
                                   "verbatim": "COUPON50", "frame": "f_00012.jpg", "model": "test"}])
        db.save_visual(self.other, [{"start": 3.0, "end": 4.0, "text": "另一个视频的优惠券"},
                                    {"start": 7.0, "end": 8.0, "text": "无关画面",
                                     "verbatim": "OTHER", "frame": "f_00007.jpg", "model": "test"}])

    def _items(self, **kwargs):
        return main.search(**kwargs)["items"]

    def test_ocr_scope_searches_visual_blocks_too(self):
        items = self._items(q="优惠券", vid=self.vid, src="ocr")
        self.assertEqual({it["src"] for it in items}, {"ocr", "visual"})
        texts = {it["text"]: it for it in items}
        self.assertIn("优惠券二维码", texts)
        self.assertEqual(texts["画面展示优惠券领取页面"]["start"], 12.0)

    def test_every_item_carries_source_and_jump_target(self):
        items = self._items(q="优惠券", vid=self.vid, src="ocr")
        self.assertTrue(items)
        for it in items:
            self.assertEqual(it["video_id"], self.vid)
            self.assertIsInstance(it["start"], float)
            self.assertIn(it["src"], ("ocr", "visual"))
        self.assertEqual([it["start"] for it in items],
                         sorted(it["start"] for it in items))

    def test_visual_verbatim_is_searchable_and_shown(self):
        items = self._items(q="COUPON50", vid=self.vid, src="ocr")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["src"], "visual")
        self.assertEqual(items[0]["start"], 12.0)
        self.assertIn("COUPON50", items[0]["text"])

    def test_visual_scope_only_returns_visual_blocks(self):
        items = self._items(q="优惠券", vid=self.vid, src="visual")
        self.assertEqual([it["src"] for it in items], ["visual"])
        self.assertEqual(items[0]["start"], 12.0)

    def test_vid_filter_keeps_other_videos_out(self):
        items = self._items(q="优惠券", vid=self.other, src="ocr")
        self.assertEqual({it["video_id"] for it in items}, {self.other})
        self.assertEqual([it["src"] for it in items], ["visual"])
        self.assertEqual([it["start"] for it in items], [3.0])

    def test_asr_scope_stays_transcript_only(self):
        items = self._items(q="优惠券", vid=self.vid, src="asr")
        self.assertEqual([it["src"] for it in items], ["asr"])
        self.assertEqual([it["start"] for it in items], [2.0])

    def test_all_scope_covers_all_three_channels(self):
        items = self._items(q="优惠券", vid=self.vid, src="all")
        self.assertEqual({it["src"] for it in items}, {"asr", "ocr", "visual"})

    def _image_task_with_live_fourth_asset(self):
        workdir = os.path.join(self.temp.name, "work", self.vid)
        os.makedirs(os.path.join(workdir, "content_assets"))
        for index in range(1, 5):
            with open(os.path.join(workdir, "content_assets", f"{index}.webp"), "wb") as file:
                file.write(b"RIFF0000WEBPVP8 ")
        with open(os.path.join(workdir, "content_assets", "live4.mp4"), "wb") as file:
            file.write(b"live")
        items = [{"id": f"image-{index}", "kind": "image", "order": index,
                  "label": f"图{index}", "path": f"content_assets/{index}.webp",
                  "content_type": "image/webp"} for index in range(1, 5)]
        items[-1].update({"motion": "live", "live_video_path": "content_assets/live4.mp4",
                          "duration": 3.0, "has_audio": True})
        content_assets.write_manifest(workdir, {"kind": "image", "items": items})
        db.update(self.vid, workdir=workdir, content_kind="image",
                  manifest_path=content_assets.manifest_file(workdir))

    def test_global_asr_search_returns_dynamic_source_and_asset(self):
        """动态字幕命中必须带来源字段与素材映射，前端据此切素材而不是 seek 主视频。"""
        self._image_task_with_live_fourth_asset()
        db.append_segment(self.vid, {
            "start": 1.5, "end": 2.0, "text": "动图里提到优惠券",
            "source_kind": "image", "source_ref": "image-4",
            "source_label": "动图1", "display_order": 4,
        }, 1)

        items = self._items(q="优惠券", src="asr")
        dynamic = next(it for it in items if it["text"] == "动图里提到优惠券")
        self.assertEqual(dynamic["source_kind"], "image")
        self.assertEqual(dynamic["source_ref"], "image-4")
        self.assertEqual(dynamic["source_label"], "动图1")
        self.assertEqual(dynamic["display_order"], 4)
        self.assertEqual(dynamic["asset_index"], 4)
        self.assertEqual(dynamic["asset"]["index"], 4)
        self.assertEqual(dynamic["asset"]["id"], "image-4")
        self.assertEqual(dynamic["asset"]["kind"], "image")
        self.assertEqual(dynamic["asset"]["motion"], "live")
        self.assertEqual(dynamic["asset"]["motion_url"],
                         f"/api/videos/{self.vid}/assets/4/motion")

        main_hit = next(it for it in items if it["text"] == "口播提到优惠券")
        for key in ("source_kind", "source_ref", "source_label", "display_order"):
            self.assertIn(key, main_hit)
            self.assertIsNone(main_hit[key])
        self.assertNotIn("asset", main_hit)
        self.assertNotIn("asset_index", main_hit)

    def test_scoped_asr_search_keeps_dynamic_source_fields(self):
        self._image_task_with_live_fourth_asset()
        db.append_segment(self.vid, {
            "start": 3.0, "end": 3.5, "text": "局部搜索的动图优惠券",
            "source_kind": "image", "source_ref": "image-4",
            "source_label": "动图1", "display_order": 4,
        }, 2)
        items = self._items(q="优惠券", vid=self.vid, src="asr")
        hit = next(it for it in items if it["text"] == "局部搜索的动图优惠券")
        self.assertEqual(hit["source_kind"], "image")
        self.assertEqual(hit["asset"]["index"], 4)

        # all 范围的 ASR 行同样要带来源与素材映射
        combined = self._items(q="优惠券", vid=self.vid, src="all")
        hit = next(it for it in combined if it["text"] == "局部搜索的动图优惠券")
        self.assertEqual(hit["source_ref"], "image-4")
        self.assertEqual(hit["asset_index"], 4)

    def test_image_blocks_with_null_start_sort_safely_and_map_assets(self):
        """图片块的 start 为 None：排序不能崩，且结果要能定位到 图N/动图N。"""
        self._image_task_with_live_fourth_asset()
        db.save_ocr(self.vid, [{
            "start": None, "end": None, "text": "图片二的优惠券",
            "source_kind": "image", "source_ref": "image-2",
            "source_label": "图2", "display_order": 2,
        }])
        db.save_visual(self.vid, [{
            "start": None, "end": None, "text": "动图四里的优惠券",
            "source_kind": "image", "source_ref": "image-4",
            "source_label": "动图1", "display_order": 4,
        }])

        items = self._items(q="优惠券", vid=self.vid, src="ocr")
        self.assertTrue(items)
        image_hits = [it for it in items if it.get("source_kind") == "image"]
        self.assertEqual(len(image_hits), 2)
        for hit in image_hits:
            self.assertIsNone(hit["start"])
            self.assertIn(hit["asset_index"], (2, 4))
            self.assertEqual(hit["asset"]["index"], hit["asset_index"])
            self.assertEqual(hit["asset"]["source_ref"], hit["source_ref"])
        # None 时间只能排在最后，不能与数字比较抛 TypeError
        self.assertEqual(items[-2:], image_hits)

    def test_entity_search_image_entity_has_no_fake_zero_start(self):
        """LLM 实体只有图片来源时，搜索结果的 start 必须是 None 且能定位素材。"""
        self._image_task_with_live_fourth_asset()
        db.save_summary(self.vid, {
            "status": "done", "overview": "图片总结",
            "entities": [
                {"type": "tool", "name": "优惠券工具", "context": "图1里介绍",
                 "evidence": "图1里介绍", "t": None, "score": 90,
                 "source_kind": "image", "source_ref": "image-1",
                 "source_label": "图1"},
                {"type": "tool", "name": "优惠券工具二", "context": "口播里介绍",
                 "evidence": "口播里介绍", "t": 5.0, "score": 80},
            ],
            "highlights": [], "chapters": [], "takeaways": [], "sources": [],
        })

        items = self._items(q="优惠券工具", vid=self.vid, src="ent")

        self.assertEqual([it["start"] for it in items], [5.0, None])
        image_hit = next(it for it in items if it["start"] is None)
        self.assertEqual(image_hit["asset_index"], 1)
        self.assertEqual(image_hit["asset"]["label"], "图1")

    def test_image_block_with_only_position_label_still_maps_to_asset(self):
        """旧数据只带“图N”标签、没有 source_ref 时也要能定位到素材。"""
        self._image_task_with_live_fourth_asset()
        db.save_ocr(self.vid, [{
            "start": None, "end": None, "text": "只有标签的优惠券",
            "source_kind": "image", "source_ref": None,
            "source_label": "图2", "display_order": 2,
        }])
        items = self._items(q="只有标签", vid=self.vid, src="ocr")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["asset_index"], 2)
        self.assertEqual(items[0]["asset"]["label"], "图2")

    def test_all_scope_mixes_null_image_blocks_with_timed_rows(self):
        """默认 src=all 时，一条图片块加任意带时间字幕也不能触发排序异常。"""
        self._image_task_with_live_fourth_asset()
        db.save_ocr(self.vid, [{
            "start": None, "end": None, "text": "图片一优惠券",
            "source_kind": "image", "source_ref": "image-1",
            "source_label": "图1", "display_order": 1,
        }])
        items = self._items(q="优惠券", src="all")
        self.assertTrue(items)
        self.assertIsNone(items[-1]["start"])
        self.assertEqual(items[-1]["asset_index"], 1)
        self.assertTrue(all(it["start"] is not None for it in items[:-1]))

    def test_unknown_scope_and_blank_query_return_nothing(self):
        self.assertEqual(self._items(q="优惠券", src="bogus"), [])
        self.assertEqual(self._items(q="   ", src="ocr"), [])

    def test_like_wildcards_are_matched_literally(self):
        """% / _ / 反斜杠必须按字面值匹配，不能当 LIKE 通配符。"""
        db.append_segment(self.vid, {"start": 20.0, "end": 21.0, "text": "折扣 100% 命中"}, 1)
        db.append_segment(self.vid, {"start": 21.0, "end": 22.0, "text": "1000 次播放"}, 2)
        db.append_segment(self.vid, {"start": 30.0, "end": 31.0, "text": "snake_case 命名"}, 3)
        db.append_segment(self.vid, {"start": 31.0, "end": 32.0, "text": "snakeXcase 命名"}, 4)
        db.append_segment(self.vid, {"start": 40.0, "end": 41.0, "text": "反斜杠 \\ 路径"}, 5)

        def starts(query):
            return [it["start"] for it in self._items(q=query, vid=self.vid, src="asr")]

        self.assertEqual(starts("100%"), [20.0])
        self.assertEqual(starts("%"), [20.0])
        self.assertEqual(starts("_"), [30.0])
        self.assertEqual(starts("snake_case"), [30.0])
        self.assertEqual(starts("\\"), [40.0])

    def test_like_escaping_applies_to_ocr_visual_and_all_scopes(self):
        db.save_ocr(self.vid, [{"start": 50.0, "end": 51.0, "text": "公式 a_b", "score": 0.7}])
        db.save_visual(self.other, [{"start": 52.0, "end": 53.0, "text": "画面 50% 折扣"}])

        self.assertEqual([it["text"] for it in self._items(q="a_b", src="ocr")], ["公式 a_b"])
        self.assertEqual([it["start"] for it in self._items(q="%", src="visual")], [52.0])
        self.assertEqual([it["start"] for it in self._items(q="%", src="all")], [52.0])


if __name__ == "__main__":
    unittest.main()
