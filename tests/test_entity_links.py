"""实体联网匹配：查询构造、打分、疑难交大模型与缓存。"""
import os
import shutil
import sys
import tempfile
import unittest
import uuid
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))

import db
import entity_links
import runtime_paths


class QueryAndScoreTest(unittest.TestCase):
    def test_query_by_type_and_platform(self):
        home, platform = entity_links.platform_of("https://www.bilibili.com/video/BV1xx")
        self.assertEqual(home, "space.bilibili.com")
        self.assertEqual(platform, "bilibili")
        self.assertIn("bilibili UP主", entity_links.build_query({"type": "person", "name": "绫波丽"}, platform))
        self.assertEqual(entity_links.build_query({"type": "tool", "name": "Obsidian"}, ""), "Obsidian 官网")
        self.assertEqual(entity_links.platform_of("https://example.unknown/x"), ("", ""))

    def test_twitter_source_maps_to_x_home(self):
        for source in ("https://x.com/user/status/1234567890",
                       "https://twitter.com/user/status/1234567890"):
            home, platform = entity_links.platform_of(source)
            self.assertEqual(home, "x.com/")
            self.assertEqual(platform, "twitter")
        self.assertIn("X/Twitter", entity_links.build_query(
            {"type": "person", "name": "某人"}, "twitter"))
        # 域名边界：netflix.com 不得被 x.com 后缀误判为来源平台。
        self.assertEqual(entity_links.platform_of("https://netflix.com/watch/1"), ("", ""))

    def test_uploader_homepage_beats_generic_page(self):
        entity = {"type": "person", "name": "绫波丽", "context": "视频作者"}
        home = {"title": "绫波丽的个人空间-哔哩哔哩", "url": "https://space.bilibili.com/12345", "snippet": ""}
        news = {"title": "绫波丽最新的视频", "url": "https://www.some-news-site.com/a/b/c/123", "snippet": ""}
        s_home, why = entity_links.score_candidate(entity, home, "space.bilibili.com")
        s_news, _ = entity_links.score_candidate(entity, news, "space.bilibili.com")
        self.assertGreater(s_home, s_news)
        self.assertIn("来源平台的个人主页", why)
        self.assertEqual(entity_links.score_candidate(entity, {"title": "x", "url": "javascript:alert(1)"}, "")[0], 0)

    def test_ambiguous_candidates_go_to_llm(self):
        a = {"title": "Laravel 官网", "url": "https://laravel.com/docs/11", "snippet": "The PHP framework"}
        b = {"title": "Laravel - GitHub", "url": "https://github.com/laravel/laravel", "snippet": "framework"}
        entity = {"type": "tool", "name": "Laravel"}
        def fake_search(query, limit=5, timeout=8):
            return [a, b]
        with mock.patch.object(entity_links, "score_candidate", return_value=(1.6, "")):
            picked = []
            def adjudicate(e, cands):
                picked.append([c["url"] for c in cands])
                return 1
            hit = entity_links.resolve_one(entity, "", "", search=fake_search, adjudicate=adjudicate)
        self.assertEqual(hit["source"], "llm")
        self.assertEqual(hit["url"], b["url"])
        self.assertEqual(len(picked), 1, "前两名接近时才调用一次大模型")

    def test_clear_winner_skips_llm_and_low_score_drops(self):
        entity = {"type": "tool", "name": "Obsidian"}
        good = {"title": "Obsidian", "url": "https://obsidian.md", "snippet": ""}
        self.assertEqual(entity_links.resolve_one(entity, "", "", search=lambda *a, **k: [good],
                                                adjudicate=mock.Mock(side_effect=AssertionError("不应调用大模型")))["url"], good["url"])
        self.assertIsNone(entity_links.resolve_one(entity, "", "", search=lambda *a, **k: [], adjudicate=mock.Mock()))
        self.assertIsNone(entity_links.resolve_one({"type": "term", "name": ""}, "", "", search=lambda *a, **k: [], adjudicate=mock.Mock()))


class ResolveVideoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aivideo_el_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patcher = mock.patch.object(runtime_paths, "paths", return_value={"data_dir": self.tmp})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.old_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.tmp, "data", "app.db")
        self.addCleanup(lambda: setattr(db, "DB_PATH", self.old_db_path))
        db.init()

    def _video_with_entities(self, entities):
        vid = db.create_video("local://el-" + uuid.uuid4().hex, "local")
        db.update(vid, status="done")
        db.save_summary(vid, {"status": "done", "overview": "已有总结",
                              "entities": entities})
        return vid

    def test_only_entities_without_url_are_looked_up_and_misses_are_cached(self):
        entities = [{"type": "tool", "name": "A"}, {"type": "tool", "name": "B", "url": "https://a.com"},
                    {"type": "person", "name": "C"}]
        calls = []
        def fake_one(entity, home, platform):
            calls.append(entity["name"])
            return {"url": f"https://x/{entity['name']}", "title": "t", "source": "search"} if entity["name"] == "A" else None
        with mock.patch.object(entity_links, "resolve_one", side_effect=fake_one):
            cache = entity_links.resolve_video("v1", entities, "https://www.bilibili.com/video/BV1")
        self.assertEqual(calls, ["A", "C"], "已有官网链接的实体不重复搜索")
        self.assertEqual(cache["status"], "done")
        self.assertEqual(cache["links"]["tool|A"]["url"], "https://x/A")
        self.assertIsNone(cache["links"]["person|C"], "没有找到的也要记录，避免下次重复搜索")
        again = entity_links.load_cache("v1", entities)
        self.assertNotIn("tool|B", again["links"])

    def test_cache_follows_entity_set_and_drops_stale_links(self):
        vid = self._video_with_entities([
            {"type": "tool", "name": "A"}, {"type": "tool", "name": "B"}])
        found = {"A": "https://a.example", "B": "https://b.example"}

        def fake_one(entity, home, platform):
            return {"url": found[entity["name"]], "title": entity["name"],
                    "source": "search"}

        with mock.patch.object(entity_links, "resolve_one", side_effect=fake_one):
            entity_links.resolve_video(vid, [
                {"type": "tool", "name": "A"}, {"type": "tool", "name": "B"}])
        self.assertEqual(entity_links.status_of(vid), "done")
        self.assertEqual(sorted(entity_links.load_cache(vid)["links"]),
                         ["tool|A", "tool|B"])

        # 重处理后总结实体只剩 A：旧缓存整体失效，不能把 B 的旧链接算作已匹配
        db.save_summary(vid, {"status": "done", "overview": "重处理后的总结",
                              "entities": [{"type": "tool", "name": "A"}]})
        self.assertIsNone(entity_links.load_cache(vid))
        self.assertEqual(entity_links.status_of(vid), "none")
        self.assertFalse(entity_links.load_cache(vid, [{"type": "tool", "name": "A"}]))

    def test_entity_set_change_rebuilds_links_only_for_current_entities(self):
        vid = self._video_with_entities([{"type": "tool", "name": "A"}])

        def fake_one(entity, home, platform):
            return {"url": f"https://{entity['name']}.example", "title": entity["name"],
                    "source": "search"}

        with mock.patch.object(entity_links, "resolve_one", side_effect=fake_one):
            entity_links.resolve_video(vid, [{"type": "tool", "name": "A"}])
            # 重处理后总结实体变成 C（真实流程：先写总结，再重新触发匹配）
            db.save_summary(vid, {"status": "done", "overview": "重处理后的总结",
                                  "entities": [{"type": "tool", "name": "C"}]})
            cache = entity_links.resolve_video(
                vid, [{"type": "tool", "name": "C"}])

        self.assertEqual(sorted(cache["links"]), ["tool|C"],
                         "实体集合变化后不得复用已消失实体的旧链接")
        self.assertEqual(sorted(entity_links.load_cache(vid)["links"]), ["tool|C"])

    def test_cache_signature_matches_merged_summary_entities(self):
        """签名必须按接口层的 merge_entities 口径算：空名/重复/空白不改变命中。"""
        vid = db.create_video("local://el-" + uuid.uuid4().hex, "local")
        db.update(vid, status="done")
        db.save_summary(vid, {"status": "done", "overview": "有重复实体的总结",
                              "entities": [{"type": "tool", "name": " A "},
                                           {"type": "tool", "name": "A"},
                                           {"type": "tool", "name": ""},
                                           {"type": "tool", "name": "B"}]})
        with mock.patch.object(entity_links, "resolve_one",
                               return_value={"url": "https://a.example",
                                             "title": "A", "source": "search"}):
            entity_links.resolve_video(vid, [{"type": "tool", "name": "A"},
                                             {"type": "tool", "name": "B"}])

        cache = entity_links.load_cache(vid)

        self.assertIsNotNone(cache, "实体集合未变化时缓存必须继续有效")
        self.assertEqual(sorted(cache["links"]), ["tool|A", "tool|B"])

    def test_links_outside_current_entity_set_are_pruned(self):
        vid = self._video_with_entities([{"type": "tool", "name": "A"}])
        entity_links._save_cache(vid, {
            "status": "done", "entities": ["tool|A"],
            "links": {"tool|A": {"url": "https://a.example"},
                      "tool|B": {"url": "https://b.example"}},
        })

        cache = entity_links.load_cache(vid)

        self.assertEqual(sorted(cache["links"]), ["tool|A"])
        matched = sum(1 for hit in cache["links"].values() if hit)
        self.assertLessEqual(matched, 1, "matched 不能超过当前实体总数")

    def test_llm_adjudication_usage_is_recorded(self):
        candidates = [{"title": "A 官网", "url": "https://a.example", "snippet": ""},
                      {"title": "A - GitHub", "url": "https://github.com/a", "snippet": ""}]

        def fake_call(messages, timeout=60, json_mode=True):
            entity_links.llm_summary._LAST_USAGE.value = {
                "prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10}
            return '{"index": 0}', "m", "p"

        with mock.patch.object(entity_links.llm_summary, "_call_llm",
                               side_effect=fake_call):
            picked = entity_links._ask_llm({"type": "tool", "name": "A"}, candidates)

        self.assertEqual(picked, 0)
        totals = db.usage_totals()
        self.assertEqual(totals["calls"], 1)
        self.assertEqual(totals["total_tokens"], 10)

    def test_clear_cache_removes_file(self):
        vid = self._video_with_entities([{"type": "tool", "name": "A"}])
        with mock.patch.object(entity_links, "resolve_one",
                               return_value=None):
            entity_links.resolve_video(vid, [{"type": "tool", "name": "A"}])
        self.assertIsNotNone(entity_links.load_cache(vid))

        self.assertTrue(entity_links.clear_cache(vid))

        self.assertIsNone(entity_links.load_cache(vid))
        self.assertFalse(entity_links.clear_cache(vid), "重复清理不应报错")


if __name__ == "__main__":
    unittest.main()
