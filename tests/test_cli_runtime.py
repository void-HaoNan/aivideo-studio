# -*- coding: utf-8 -*-
"""外部 CLI 长调用作业层（app/cli_runtime.py）回归。

全部离线：两个适配器都被 mock 成假函数或注入 runner，HTTP 端点走进程内 ASGI
调用；不启动服务、不联网、不调用真实 CLI。作业线程按契约是 daemon 线程，
``wait=True`` / ``wait()`` 仅用于测试同步，不影响生产异步语义。
"""
import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import bili_tools
import cli_runtime
import db
import douyin_official
import main


DOUYIN_RESULT = {
    "items": [{"item_id": "1", "title": "作品A",
               "url": "https://www.douyin.com/video/1",
               "create_time": 1690000000}],
    "has_more": False,
    "next_max_time": None,
}

BILI_HISTORY_RESULT = {
    "items": [{"bvid": "BV1xx411c7mD", "title": "历史A",
               "url": "https://www.bilibili.com/video/BV1xx411c7mD",
               "author": "UP主A", "duration": 60, "cover": None,
               "pubdate": 1690000000}],
    "limit": 5,
    "has_more": False,
    "next_page": None,
}

BILI_LATER_RESULT = {
    "items": [{"bvid": "BV1ll411c7mL", "title": "稍后A",
               "url": "https://www.bilibili.com/video/BV1ll411c7mL",
               "author": "", "duration": 90, "cover": None,
               "pubdate": None}],
}

BILI_OWN_RESULT = {
    "uid": None,
    "page": 1,
    "page_size": 2,
    "items": [{"bvid": "BV1oo411c7mO", "title": "我的作品A",
               "url": "https://www.bilibili.com/video/BV1oo411c7mO",
               "author": "我自己", "duration": 310, "cover": None,
               "pubdate": 1690000400}],
    "has_more": True,
    "next_page": 2,
    "total": 5,
}

BILI_FAV_RESULT = {
    "media_id": "111111",
    "page": 1,
    "items": [{"bvid": "BV1ff411c7mF", "title": "收藏A",
               "url": "https://www.bilibili.com/video/BV1ff411c7mF",
               "author": "UP主F", "duration": 75, "cover": None,
               "pubdate": 1690000300}],
    "has_more": True,
    "next_page": 2,
}


class JobTestBase(unittest.TestCase):
    def setUp(self):
        cli_runtime.reset()
        self.addCleanup(cli_runtime.reset)


class SubmitLifecycleTests(JobTestBase):
    def test_submit_returns_running_job_and_finishes_with_result(self):
        release = threading.Event()
        entered = threading.Event()
        calls = []

        def fake_list_works(source, count, max_time=None, **kwargs):
            calls.append((source, count, max_time, kwargs))
            entered.set()
            self.assertTrue(release.wait(5), "作业未及时释放")
            return dict(DOUYIN_RESULT)

        with mock.patch.object(douyin_official, "list_works",
                               side_effect=fake_list_works):
            job = cli_runtime.submit("douyin", source="own", count=5,
                                     runner=object(), path="cli")
            self.assertEqual(job["state"], "running")
            self.assertEqual(job["stage"], "calling")
            self.assertTrue(job["elapsed_seconds"] >= 0)
            self.assertEqual(job["result"], None)
            self.assertTrue(entered.wait(5), "CLI 调用未开始")
            self.assertEqual(job["platform"], "douyin")
            self.assertEqual(job["source"], "own")
            release.set()
            final = cli_runtime.wait(job["job_id"], timeout=5)

        self.assertIsNotNone(final)
        self.assertEqual(final["state"], "done")
        self.assertEqual(final["stage"], "done")
        self.assertIsNone(final["error"])
        self.assertEqual(final["http_status"], 200)
        self.assertEqual(final["result"]["items"], DOUYIN_RESULT["items"])
        self.assertFalse(final["result"]["from_cache"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "own")
        self.assertEqual(calls[0][1], 5)

    def test_wait_true_returns_terminal_snapshot(self):
        with mock.patch.object(douyin_official, "list_works",
                               return_value=dict(DOUYIN_RESULT)):
            final = cli_runtime.submit("douyin", source="favorites", count=3,
                                       runner=object(), path="cli", wait=True)
        self.assertEqual(final["state"], "done")
        self.assertEqual(final["result"]["items"], DOUYIN_RESULT["items"])

    def test_bili_history_dispatch_passes_limit(self):
        seen = {}

        def fake_history(limit=30, **kwargs):
            seen["limit"] = limit
            return dict(BILI_HISTORY_RESULT)

        with mock.patch.object(bili_tools, "history",
                               side_effect=fake_history):
            final = cli_runtime.submit("bili", action="works", source="history",
                                       count=5, runner=object(), path="bit",
                                       wait=True)
        self.assertEqual(final["state"], "done")
        self.assertEqual(seen["limit"], 5)
        self.assertEqual(final["result"]["items"],
                         BILI_HISTORY_RESULT["items"])
        self.assertFalse(final["result"]["has_more"])

    def test_bili_later_dispatch(self):
        with mock.patch.object(bili_tools, "later",
                               return_value=dict(BILI_LATER_RESULT)) as called:
            final = cli_runtime.submit("bili", source="later", runner=object(),
                                       path="bit", wait=True)
        self.assertEqual(final["state"], "done")
        called.assert_called_once()
        self.assertEqual(final["result"]["items"],
                         BILI_LATER_RESULT["items"])
        self.assertFalse(final["result"]["has_more"])

    def test_defaults(self):
        with mock.patch.object(douyin_official, "list_works",
                               return_value=dict(DOUYIN_RESULT)) as work, \
                mock.patch.object(bili_tools, "history",
                                  return_value=dict(BILI_HISTORY_RESULT)) as hist:
            douyin_job = cli_runtime.submit("douyin", runner=object(),
                                            path="cli", wait=True)
            bili_job = cli_runtime.submit("bili", runner=object(), path="bit",
                                          wait=True)
        self.assertEqual(douyin_job["source"], "own")
        self.assertEqual(bili_job["source"], "history")
        self.assertEqual(work.call_args.args[:2], ("own", 10))
        self.assertEqual(hist.call_args.args[0], 30)


class SingleFlightTests(JobTestBase):
    def test_same_key_reuses_running_job(self):
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def slow(*args, **kwargs):
            calls.append(args)
            entered.set()
            self.assertTrue(release.wait(5), "单飞作业未释放")
            return dict(DOUYIN_RESULT)

        with mock.patch.object(douyin_official, "list_works", side_effect=slow):
            first = cli_runtime.submit("douyin", source="own", count=10,
                                       runner=object(), path="cli")
            self.assertTrue(entered.wait(5))
            second = cli_runtime.submit("douyin", source="own", count=10,
                                        runner=object(), path="cli")
            release.set()
            final = cli_runtime.wait(first["job_id"], timeout=5)

        self.assertEqual(second["job_id"], first["job_id"],
                         "同键并发必须复用同一作业")
        self.assertEqual(len(calls), 1)
        self.assertEqual(final["state"], "done")

    def test_different_keys_run_independently(self):
        release = threading.Event()

        def slow(source, count, max_time=None, **kwargs):
            release.wait(5)
            return dict(DOUYIN_RESULT)

        with mock.patch.object(douyin_official, "list_works", side_effect=slow):
            first = cli_runtime.submit("douyin", source="own", count=10,
                                       runner=object(), path="cli")
            second = cli_runtime.submit("douyin", source="favorites", count=10,
                                        runner=object(), path="cli")
            release.set()
            cli_runtime.wait(first["job_id"], timeout=5)
            cli_runtime.wait(second["job_id"], timeout=5)
        self.assertNotEqual(first["job_id"], second["job_id"])


class CacheTests(JobTestBase):
    def test_cache_hit_returns_done_without_cli_call(self):
        with mock.patch.object(douyin_official, "list_works",
                               return_value=dict(DOUYIN_RESULT)) as called:
            first = cli_runtime.submit("douyin", source="own", count=10,
                                       runner=object(), path="cli", wait=True)
            second = cli_runtime.submit("douyin", source="own", count=10,
                                        runner=object(), path="cli", wait=True)
        self.assertEqual(first["result"]["from_cache"], False)
        self.assertEqual(second["state"], "done")
        self.assertEqual(second["result"]["from_cache"], True)
        self.assertEqual(second["result"]["items"], DOUYIN_RESULT["items"])
        called.assert_called_once()

    def test_bili_uses_shorter_ttl(self):
        with mock.patch.dict(cli_runtime.CACHE_TTL_SECONDS,
                             {"bili": 0.01}), \
                mock.patch.object(bili_tools, "later",
                                  return_value=dict(BILI_LATER_RESULT)) \
                as called:
            cli_runtime.submit("bili", source="later", runner=object(),
                               path="bit", wait=True)
            time.sleep(0.03)
            later = cli_runtime.submit("bili", source="later", runner=object(),
                                       path="bit", wait=True)
        self.assertFalse(later["result"]["from_cache"])
        self.assertEqual(called.call_count, 2)

    def test_errors_are_not_cached(self):
        error = douyin_official.CliCallError("官方 CLI 执行失败")
        with mock.patch.object(douyin_official, "list_works",
                               side_effect=error) as called:
            first = cli_runtime.submit("douyin", runner=object(), path="cli",
                                       wait=True)
            second = cli_runtime.submit("douyin", runner=object(), path="cli",
                                        wait=True)
        self.assertEqual(first["state"], "error")
        self.assertEqual(second["state"], "error")
        self.assertEqual(called.call_count, 2)

    def test_invalidate_clears_cache_and_marks_inflight_stale(self):
        entered = threading.Event()
        release = threading.Event()

        def slow(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(5), "在途作业未释放")
            return dict(DOUYIN_RESULT)

        with mock.patch.object(douyin_official, "list_works", side_effect=slow):
            job = cli_runtime.submit("douyin", source="own", count=10,
                                     runner=object(), path="cli")
            self.assertTrue(entered.wait(5))
            cli_runtime.invalidate("douyin")
            release.set()
            final = cli_runtime.wait(job["job_id"], timeout=5)
        self.assertEqual(final["state"], "error")
        self.assertEqual(final["error_kind"], "stale")

        with mock.patch.object(douyin_official, "list_works",
                               return_value=dict(DOUYIN_RESULT)) as called:
            fresh = cli_runtime.submit("douyin", source="own", count=10,
                                       runner=object(), path="cli", wait=True)
        self.assertFalse(fresh["result"]["from_cache"],
                         "登录变化后不得复用旧账号缓存")
        called.assert_called_once()

    def test_invalidate_one_platform_keeps_other_cache(self):
        with mock.patch.object(douyin_official, "list_works",
                               return_value=dict(DOUYIN_RESULT)), \
                mock.patch.object(bili_tools, "later",
                                  return_value=dict(BILI_LATER_RESULT)):
            cli_runtime.submit("douyin", runner=object(), path="cli",
                               wait=True)
            cli_runtime.submit("bili", source="later", runner=object(),
                               path="bit", wait=True)
            cli_runtime.invalidate("douyin")
            bili = cli_runtime.submit("bili", source="later", runner=object(),
                                      path="bit", wait=True)
        self.assertTrue(bili["result"]["from_cache"])


class OwnJobTests(JobTestBase):
    def test_own_dispatch_passes_uid_page_and_page_size(self):
        seen = {}

        def fake_own(uid=None, page=1, page_size=20, **kwargs):
            seen.update(uid=uid, page=page, page_size=page_size,
                        kwargs=kwargs)
            return dict(BILI_OWN_RESULT)

        with mock.patch.object(bili_tools, "own_videos",
                               side_effect=fake_own):
            final = cli_runtime.submit(
                "bili", action="own", source="own", uid="123456", page=2,
                page_size=2, runner=object(), path="bit", wait=True)
        self.assertEqual(final["state"], "done")
        self.assertEqual(final["action"], "own")
        self.assertEqual(final["source"], "own")
        self.assertEqual(final["uid"], "123456")
        self.assertEqual(final["page"], 2)
        self.assertEqual(final["page_size"], 2)
        self.assertEqual(final["result"]["items"], BILI_OWN_RESULT["items"])
        self.assertTrue(final["result"]["has_more"])
        self.assertEqual(final["result"]["next_page"], 3)
        self.assertEqual(seen["uid"], "123456")
        self.assertEqual(seen["page"], 2)
        self.assertEqual(seen["page_size"], 2)
        self.assertEqual(seen["kwargs"], {"runner": mock.ANY, "path": "bit"})

    def test_own_defaults_uid_page_and_page_size(self):
        seen = {}

        def fake_own(uid=None, page=1, page_size=20, **kwargs):
            seen.update(uid=uid, page=page, page_size=page_size)
            return dict(BILI_OWN_RESULT)

        with mock.patch.object(bili_tools, "own_videos",
                               side_effect=fake_own):
            final = cli_runtime.submit(
                "bili", action="own", runner=object(), path="bit", wait=True)
        self.assertEqual(final["state"], "done")
        self.assertEqual(final["source"], "own")
        self.assertIsNone(final["uid"])
        self.assertEqual(seen, {"uid": None, "page": 1, "page_size": 20})

    def test_own_cache_key_includes_uid_page_and_page_size(self):
        calls = []

        def fake_own(uid=None, page=1, page_size=20, **kwargs):
            calls.append((uid, page, page_size))
            return {"items": [], "has_more": page < 2, "next_page": None,
                    "total": None}

        with mock.patch.object(bili_tools, "own_videos",
                               side_effect=fake_own):
            first = cli_runtime.submit(
                "bili", action="own", uid="1", page=1, page_size=20,
                runner=object(), path="bit", wait=True)
            cached = cli_runtime.submit(
                "bili", action="own", uid="1", page=1, page_size=20,
                runner=object(), path="bit", wait=True)
            next_page = cli_runtime.submit(
                "bili", action="own", uid="1", page=2, page_size=20,
                runner=object(), path="bit", wait=True)
            other_size = cli_runtime.submit(
                "bili", action="own", uid="1", page=1, page_size=10,
                runner=object(), path="bit", wait=True)
            other_uid = cli_runtime.submit(
                "bili", action="own", uid="2", page=1, page_size=20,
                runner=object(), path="bit", wait=True)
        self.assertFalse(first["result"]["from_cache"])
        self.assertTrue(cached["result"]["from_cache"])
        self.assertFalse(next_page["result"]["from_cache"])
        self.assertFalse(other_size["result"]["from_cache"])
        self.assertFalse(other_uid["result"]["from_cache"])
        self.assertEqual(calls, [("1", 1, 20), ("1", 2, 20),
                                 ("1", 1, 10), ("2", 1, 20)])

    def test_own_invalidate_clears_cache_and_marks_inflight_stale(self):
        entered = threading.Event()
        release = threading.Event()

        def slow(uid=None, page=1, page_size=20, **kwargs):
            entered.set()
            self.assertTrue(release.wait(5), "在途作品作业未释放")
            return dict(BILI_OWN_RESULT)

        with mock.patch.object(bili_tools, "own_videos", side_effect=slow):
            job = cli_runtime.submit(
                "bili", action="own", page=1, page_size=20,
                runner=object(), path="bit")
            self.assertTrue(entered.wait(5))
            cli_runtime.invalidate("bili")
            release.set()
            final = cli_runtime.wait(job["job_id"], timeout=5)
        self.assertEqual(final["state"], "error")
        self.assertEqual(final["error_kind"], "stale")

        with mock.patch.object(bili_tools, "own_videos",
                               return_value=dict(BILI_OWN_RESULT)) as called:
            fresh = cli_runtime.submit(
                "bili", action="own", page=1, page_size=20,
                runner=object(), path="bit", wait=True)
        self.assertFalse(fresh["result"]["from_cache"],
                         "登录变化后不得复用旧账号作品缓存")
        called.assert_called_once()

    def test_own_validation(self):
        for kwargs in (
                {"page": 0}, {"page": -1}, {"page": "abc"},
                {"page": 1.5}, {"page": True},
                {"page_size": 0}, {"page_size": 51}, {"page_size": "abc"},
                {"page_size": 1.5}, {"page_size": True},
                {"source": "history"}, {"source": "fav"},
                {"media_id": "1"}, {"max_time": 1}, {"uid": True}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    cli_runtime.submit("bili", action="own", **kwargs)
        with self.assertRaises(ValueError):
            cli_runtime.submit("douyin", action="own")


class FavJobTests(JobTestBase):
    def test_fav_dispatch_passes_media_page_and_page_size(self):
        seen = {}

        def fake_fav(media_id, page=1, page_size=20, **kwargs):
            seen.update(media_id=media_id, page=page, page_size=page_size,
                        kwargs=kwargs)
            return dict(BILI_FAV_RESULT)

        with mock.patch.object(bili_tools, "fav_contents",
                               side_effect=fake_fav):
            final = cli_runtime.submit(
                "bili", action="fav", media_id="111111", page=1,
                page_size=20, runner=object(), path="bit", wait=True)
        self.assertEqual(final["state"], "done")
        self.assertEqual(final["action"], "fav")
        self.assertEqual(final["media_id"], "111111")
        self.assertEqual(final["page"], 1)
        self.assertEqual(final["page_size"], 20)
        self.assertEqual(final["result"]["items"], BILI_FAV_RESULT["items"])
        self.assertTrue(final["result"]["has_more"])
        self.assertEqual(final["result"]["next_page"], 2)
        self.assertEqual(seen["media_id"], "111111")
        self.assertEqual(seen["page"], 1)
        self.assertEqual(seen["page_size"], 20)
        self.assertEqual(seen["kwargs"], {"runner": mock.ANY, "path": "bit"})

    def test_fav_next_page_is_null_when_no_more(self):
        with mock.patch.object(
                bili_tools, "fav_contents",
                return_value={"media_id": "1", "page": 2, "items": [],
                              "has_more": False}):
            final = cli_runtime.submit(
                "bili", action="fav", media_id="1", page=2,
                page_size=20, runner=object(), path="bit", wait=True)
        self.assertEqual(final["state"], "done")
        self.assertFalse(final["result"]["has_more"])
        self.assertIsNone(final["result"]["next_page"])

    def test_fav_defaults_page_and_page_size(self):
        seen = {}

        def fake_fav(media_id, page=1, page_size=20, **kwargs):
            seen.update(media_id=media_id, page=page, page_size=page_size)
            return dict(BILI_FAV_RESULT)

        with mock.patch.object(bili_tools, "fav_contents",
                               side_effect=fake_fav):
            final = cli_runtime.submit(
                "bili", action="fav", media_id="111111", runner=object(),
                path="bit", wait=True)
        self.assertEqual(final["state"], "done")
        self.assertEqual(seen, {"media_id": "111111", "page": 1,
                                "page_size": 20})

    def test_fav_cache_key_includes_media_page_and_page_size(self):
        calls = []

        def fake_fav(media_id, page=1, page_size=20, **kwargs):
            calls.append((media_id, page, page_size))
            return {"items": [], "has_more": page < 2, "next_page": None}

        with mock.patch.object(bili_tools, "fav_contents",
                               side_effect=fake_fav):
            first = cli_runtime.submit(
                "bili", action="fav", media_id="1", page=1, page_size=20,
                runner=object(), path="bit", wait=True)
            cached = cli_runtime.submit(
                "bili", action="fav", media_id="1", page=1, page_size=20,
                runner=object(), path="bit", wait=True)
            next_page = cli_runtime.submit(
                "bili", action="fav", media_id="1", page=2, page_size=20,
                runner=object(), path="bit", wait=True)
            other_size = cli_runtime.submit(
                "bili", action="fav", media_id="1", page=1, page_size=10,
                runner=object(), path="bit", wait=True)
            other_folder = cli_runtime.submit(
                "bili", action="fav", media_id="2", page=1, page_size=20,
                runner=object(), path="bit", wait=True)
        self.assertFalse(first["result"]["from_cache"])
        self.assertTrue(cached["result"]["from_cache"])
        self.assertFalse(next_page["result"]["from_cache"])
        self.assertFalse(other_size["result"]["from_cache"])
        self.assertFalse(other_folder["result"]["from_cache"])
        self.assertEqual(calls, [("1", 1, 20), ("1", 2, 20),
                                 ("1", 1, 10), ("2", 1, 20)])

    def test_fav_invalidate_clears_cache_and_marks_inflight_stale(self):
        entered = threading.Event()
        release = threading.Event()

        def slow(media_id, page=1, page_size=20, **kwargs):
            entered.set()
            self.assertTrue(release.wait(5), "在途收藏夹作业未释放")
            return dict(BILI_FAV_RESULT)

        with mock.patch.object(bili_tools, "fav_contents", side_effect=slow):
            job = cli_runtime.submit(
                "bili", action="fav", media_id="1", page=1, page_size=20,
                runner=object(), path="bit")
            self.assertTrue(entered.wait(5))
            cli_runtime.invalidate("bili")
            release.set()
            final = cli_runtime.wait(job["job_id"], timeout=5)
        self.assertEqual(final["state"], "error")
        self.assertEqual(final["error_kind"], "stale")

        with mock.patch.object(bili_tools, "fav_contents",
                               return_value=dict(BILI_FAV_RESULT)) as called:
            fresh = cli_runtime.submit(
                "bili", action="fav", media_id="1", page=1, page_size=20,
                runner=object(), path="bit", wait=True)
        self.assertFalse(fresh["result"]["from_cache"],
                         "登录变化后不得复用旧账号收藏夹缓存")
        called.assert_called_once()

    def test_fav_validation(self):
        cases = (
            {"media_id": None},
            {"media_id": "   "},
            {"media_id": "1", "page": 0},
            {"media_id": "1", "page": -1},
            {"media_id": "1", "page": "abc"},
            {"media_id": "1", "page": 1.5},
            {"media_id": "1", "page": True},
            {"media_id": "1", "page_size": 0},
            {"media_id": "1", "page_size": 21},
            {"media_id": "1", "page_size": "abc"},
            {"media_id": "1", "page_size": 1.5},
            {"media_id": "1", "page_size": True},
        )
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    cli_runtime.submit("bili", action="fav", **kwargs)
        with self.assertRaises(ValueError):
            cli_runtime.submit("douyin", action="fav", media_id="1")
        with self.assertRaises(ValueError):
            cli_runtime.submit("bili", action="fav", media_id="1",
                               source="history")
        with self.assertRaises(ValueError):
            cli_runtime.submit("bili", action="fav", media_id="1",
                               max_time=1)


class TimeoutTests(JobTestBase):
    def test_wall_timeout_marks_job_error(self):
        release = threading.Event()

        def slow(*args, **kwargs):
            release.wait(5)
            return dict(DOUYIN_RESULT)

        with mock.patch.object(douyin_official, "list_works", side_effect=slow):
            final = cli_runtime.submit("douyin", runner=object(), path="cli",
                                       timeout=0.05, wait=True)
            release.set()
        self.assertEqual(final["state"], "error")
        self.assertEqual(final["error_kind"], "timeout")
        self.assertIn("超时", final["error"])
        self.assertLess(final["elapsed_seconds"], 1.0)


class ErrorNormalizationTests(JobTestBase):
    def _error_job(self, error):
        with mock.patch.object(douyin_official, "list_works",
                               side_effect=error):
            return cli_runtime.submit("douyin", runner=object(), path="cli",
                                      wait=True)

    def test_not_installed(self):
        final = self._error_job(douyin_official.NotInstalledError("请先安装"))
        self.assertEqual(final["state"], "error")
        self.assertEqual(final["error_kind"], "not_installed")
        self.assertEqual(final["http_status"], 503)
        self.assertIn("安装", final["error"])
        self.assertIsNone(final["result"])

    def test_auth_required(self):
        final = self._error_job(douyin_official.AuthRequiredError("请登录"))
        self.assertEqual(final["error_kind"], "auth_required")
        self.assertEqual(final["http_status"], 503)

    def test_incompatible(self):
        final = self._error_job(
            douyin_official.IncompatibleCliError("大版本不兼容"))
        self.assertEqual(final["error_kind"], "incompatible")
        self.assertEqual(final["http_status"], 503)

    def test_cli_error(self):
        final = self._error_job(douyin_official.CliCallError("执行失败"))
        self.assertEqual(final["error_kind"], "cli_error")
        self.assertEqual(final["http_status"], 502)

    def test_bili_errors_are_mapped_too(self):
        with mock.patch.object(bili_tools, "later",
                               side_effect=bili_tools.AuthRequiredError(
                                   "请登录")):
            final = cli_runtime.submit("bili", source="later", runner=object(),
                                       path="bit", wait=True)
        self.assertEqual(final["error_kind"], "auth_required")
        self.assertEqual(final["http_status"], 503)

    def test_unexpected_exception_is_normalized(self):
        final = self._error_job(RuntimeError("boom"))
        self.assertEqual(final["state"], "error")
        self.assertEqual(final["error_kind"], "cli_error")
        self.assertIn("boom", final["error"])


class ValidationTests(JobTestBase):
    def test_invalid_platform(self):
        with self.assertRaises(ValueError):
            cli_runtime.submit("youtube")

    def test_invalid_action(self):
        with self.assertRaises(ValueError):
            cli_runtime.submit("douyin", action="delete")

    def test_invalid_source_per_platform(self):
        for platform, source in (("douyin", "history"),
                                 ("bili", "own"),
                                 ("douyin", "likes")):
            with self.subTest(platform=platform, source=source):
                with self.assertRaises(ValueError):
                    cli_runtime.submit(platform, source=source)

    def test_invalid_count(self):
        for value in (0, 31, -1, "abc", 1.5, True):
            with self.subTest(count=value):
                with self.assertRaises(ValueError):
                    cli_runtime.submit("douyin", count=value)

    def test_bili_history_count_bounds(self):
        with self.assertRaises(ValueError):
            cli_runtime.submit("bili", source="history", count=101)
        with self.assertRaises(ValueError):
            cli_runtime.submit("bili", source="history", count=0)

    def test_max_time_is_douyin_only(self):
        with self.assertRaises(ValueError):
            cli_runtime.submit("bili", source="later", max_time=1)
        with self.assertRaises(ValueError):
            cli_runtime.submit("douyin", max_time=-1)
        with self.assertRaises(ValueError):
            cli_runtime.submit("douyin", max_time="abc")

    def test_invalid_timeout(self):
        with self.assertRaises(ValueError):
            cli_runtime.submit("douyin", timeout=0)


class SnapshotTests(JobTestBase):
    def test_unknown_job_returns_none(self):
        self.assertIsNone(cli_runtime.snapshot("missing-job"))
        self.assertIsNone(cli_runtime.wait("missing-job", timeout=0.05))

    def test_reset_clears_registry_and_cache(self):
        with mock.patch.object(douyin_official, "list_works",
                               return_value=dict(DOUYIN_RESULT)):
            job = cli_runtime.submit("douyin", runner=object(), path="cli",
                                     wait=True)
        cli_runtime.reset()
        self.assertIsNone(cli_runtime.snapshot(job["job_id"]))


# ------------------------------------------------------------------ HTTP 端点
def _scope(method="GET", path="/api/x", headers=None, query_string=b""):
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": query_string,
        "root_path": "",
        "headers": headers or [],
        "server": ("127.0.0.1", 8000),
        "client": ("127.0.0.1", 12345),
    }


async def _asgi_call(method="GET", path="/api/x", headers=None,
                     query_string=b"", body=b""):
    messages = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        messages.append(message)

    await main.app(_scope(method=method, path=path, headers=headers,
                          query_string=query_string), receive, send)
    status = next(m["status"] for m in messages
                  if m["type"] == "http.response.start")
    payload = b"".join(m.get("body", b"") for m in messages
                       if m["type"] == "http.response.body")
    return status, payload


class _ApiBase(unittest.TestCase):
    def setUp(self):
        cli_runtime.reset()
        self.addCleanup(cli_runtime.reset)
        self.temp = tempfile.TemporaryDirectory(prefix="cli-jobs-api-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        self.old_base = main.BASE
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        main.BASE = self.temp.name
        self.addCleanup(self._restore)
        db.init()
        self.env = mock.patch.dict(os.environ,
                                   {main.APP_TOKEN_ENV: "test-token"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.token_headers = [
            (b"host", b"127.0.0.1:8000"),
            (b"x-app-token", b"test-token"),
        ]

    def _restore(self):
        db.DB_PATH = self.old_db_path
        main.BASE = self.old_base

    def _request(self, method, path, query_string=b"", authorized=True,
                 payload=None):
        headers = list(self.token_headers) if authorized else [
            (b"host", b"127.0.0.1:8000")]
        body = b""
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers.append((b"content-type", b"application/json"))
        status, raw = asyncio.run(_asgi_call(
            method=method, path=path, headers=headers,
            query_string=query_string, body=body))
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except ValueError:
            decoded = raw.decode("utf-8", "replace")
        return status, decoded

    def _post_job(self, payload, authorized=True):
        return self._request("POST", "/api/cli-jobs", authorized=authorized,
                             payload=payload)

    def _get_job(self, job_id, authorized=True):
        return self._request("GET", "/api/cli-jobs/" + job_id,
                             authorized=authorized)

    def _poll(self, job_id, timeout=2.0):
        deadline = time.time() + timeout
        payload = None
        while time.time() < deadline:
            status, payload = self._get_job(job_id)
            self.assertEqual(status, 200)
            if payload["state"] != "running":
                return payload
            time.sleep(0.01)
        self.fail("作业未在 %.1f 秒内结束：%r" % (timeout, payload))


class CliJobEndpointTests(_ApiBase):
    def test_requires_app_token(self):
        status, _ = self._post_job({"platform": "douyin"}, authorized=False)
        self.assertEqual(status, 403)
        status, _ = self._request(
            "GET", "/api/cli-jobs/abc", authorized=False)
        self.assertEqual(status, 403)

    def test_create_and_poll_douyin_works(self):
        with mock.patch.object(douyin_official, "list_works",
                               return_value=dict(DOUYIN_RESULT)) as called:
            status, created = self._post_job({
                "platform": "douyin", "action": "works",
                "source": "own", "count": 5})
            self.assertEqual(status, 202)
            self.assertTrue(created["job_id"])
            final = self._poll(created["job_id"])
        self.assertEqual(final["state"], "done")
        self.assertEqual(final["platform"], "douyin")
        self.assertEqual(final["result"]["items"], DOUYIN_RESULT["items"])
        self.assertFalse(final["result"]["from_cache"])
        called.assert_called_once()

    def test_create_and_poll_bili_history(self):
        with mock.patch.object(bili_tools, "history",
                               return_value=dict(BILI_HISTORY_RESULT)):
            status, created = self._post_job({
                "platform": "bili", "action": "works",
                "source": "history", "count": 5})
            self.assertEqual(status, 202)
            final = self._poll(created["job_id"])
        self.assertEqual(final["state"], "done")
        self.assertEqual(final["result"]["items"],
                         BILI_HISTORY_RESULT["items"])

    def test_create_and_poll_bili_own(self):
        with mock.patch.object(bili_tools, "own_videos",
                               return_value=dict(BILI_OWN_RESULT)) as called:
            status, created = self._post_job({
                "platform": "bili", "action": "own", "uid": "123456",
                "page": 2, "page_size": 2})
            self.assertEqual(status, 202)
            final = self._poll(created["job_id"])
        self.assertEqual(final["state"], "done")
        self.assertEqual(final["action"], "own")
        self.assertEqual(final["uid"], "123456")
        self.assertEqual(final["result"]["items"], BILI_OWN_RESULT["items"])
        called.assert_called_once()
        _args, kwargs = called.call_args
        self.assertEqual(kwargs.get("uid"), "123456")
        self.assertEqual(kwargs.get("page"), 2)
        self.assertEqual(kwargs.get("page_size"), 2)

    def test_own_invalid_parameters_are_400_without_job(self):
        for payload in (
                {"platform": "bili", "action": "own", "page": 0},
                {"platform": "bili", "action": "own", "page_size": 0},
                {"platform": "bili", "action": "own", "page_size": 51},
                {"platform": "bili", "action": "own", "source": "history"},
                {"platform": "bili", "action": "own", "media_id": "1"},
                {"platform": "douyin", "action": "own"}):
            with self.subTest(payload=payload):
                with mock.patch.object(bili_tools, "own_videos") as called:
                    status, body = self._post_job(payload)
                self.assertEqual(status, 400)
                self.assertIn("detail", body)
                called.assert_not_called()

    def test_create_and_poll_bili_fav(self):
        with mock.patch.object(bili_tools, "fav_contents",
                               return_value=dict(BILI_FAV_RESULT)) as called:
            status, created = self._post_job({
                "platform": "bili", "action": "fav", "media_id": "111111",
                "page": 1, "page_size": 20})
            self.assertEqual(status, 202)
            final = self._poll(created["job_id"])
        self.assertEqual(final["state"], "done")
        self.assertEqual(final["action"], "fav")
        self.assertEqual(final["result"]["items"], BILI_FAV_RESULT["items"])
        self.assertTrue(final["result"]["has_more"])
        self.assertEqual(final["result"]["next_page"], 2)
        called.assert_called_once()
        args, kwargs = called.call_args
        self.assertEqual(args[:1], ("111111",))
        self.assertEqual(kwargs.get("page"), 1)
        self.assertEqual(kwargs.get("page_size"), 20)

    def test_fav_invalid_parameters_are_400_without_job(self):
        cases = (
            {"platform": "bili", "action": "fav"},
            {"platform": "bili", "action": "fav", "media_id": "  "},
            {"platform": "bili", "action": "fav", "media_id": "1", "page": 0},
            {"platform": "bili", "action": "fav", "media_id": "1",
             "page": -1},
            {"platform": "bili", "action": "fav", "media_id": "1",
             "page": "abc"},
            {"platform": "bili", "action": "fav", "media_id": "1",
             "page_size": 0},
            {"platform": "bili", "action": "fav", "media_id": "1",
             "page_size": 21},
            {"platform": "bili", "action": "fav", "media_id": "1",
             "source": "history"},
            {"platform": "douyin", "action": "fav", "media_id": "1"},
        )
        for payload in cases:
            with self.subTest(payload=payload):
                with mock.patch.object(bili_tools, "fav_contents") as called:
                    status, body = self._post_job(payload)
                self.assertEqual(status, 400)
                self.assertIn("detail", body)
                called.assert_not_called()

    def test_cache_hit_is_reported(self):
        with mock.patch.object(douyin_official, "list_works",
                               return_value=dict(DOUYIN_RESULT)):
            _, first = self._post_job({"platform": "douyin"})
            self._poll(first["job_id"])
            _, second = self._post_job({"platform": "douyin"})
        self.assertEqual(second["state"], "done")
        self.assertTrue(second["result"]["from_cache"])

    def test_invalid_body_is_400_without_job(self):
        cases = (
            {"platform": "youtube"},
            {"platform": "douyin", "action": "delete"},
            {"platform": "douyin", "source": "history"},
            {"platform": "douyin", "count": 31},
            {"platform": "douyin", "max_time": -1},
            {"platform": "bili", "source": "later", "max_time": 1},
        )
        for payload in cases:
            with self.subTest(payload=payload):
                with mock.patch.object(douyin_official, "list_works") as work, \
                        mock.patch.object(bili_tools, "later") as later:
                    status, body = self._post_job(payload)
                self.assertEqual(status, 400)
                self.assertIn("detail", body)
                work.assert_not_called()
                later.assert_not_called()

    def test_unknown_job_is_404(self):
        status, payload = self._get_job("nope")
        self.assertEqual(status, 404)
        self.assertIn("不存在", payload["detail"])

    def test_failed_job_exposes_error_and_http_status(self):
        with mock.patch.object(
                douyin_official, "list_works",
                side_effect=douyin_official.NotInstalledError("请先安装")):
            status, created = self._post_job({"platform": "douyin"})
            self.assertEqual(status, 202)
            final = self._poll(created["job_id"])
        self.assertEqual(final["state"], "error")
        self.assertEqual(final["error_kind"], "not_installed")
        self.assertEqual(final["http_status"], 503)
        self.assertIn("安装", final["error"])


class MainCacheInvalidationTests(_ApiBase):
    def test_bili_logout_invalidates_fav_cache(self):
        with mock.patch.object(bili_tools, "fav_contents",
                               return_value=dict(BILI_FAV_RESULT)):
            _, created = self._post_job({
                "platform": "bili", "action": "fav", "media_id": "111111",
                "page": 1, "page_size": 20})
            self._poll(created["job_id"])
        with mock.patch.object(bili_tools, "logout",
                               return_value={"ok": True}):
            status, _ = self._request("POST", "/api/bili/logout")
        self.assertEqual(status, 200)
        with mock.patch.object(bili_tools, "fav_contents",
                               return_value=dict(BILI_FAV_RESULT)) as called:
            _, created = self._post_job({
                "platform": "bili", "action": "fav", "media_id": "111111",
                "page": 1, "page_size": 20})
            final = self._poll(created["job_id"])
        self.assertFalse(final["result"]["from_cache"])
        called.assert_called_once()

    def test_logout_invalidates_job_cache(self):
        payload = {"items": [], "has_more": False}
        with mock.patch.object(douyin_official, "list_works",
                               return_value=payload):
            _, created = self._post_job({"platform": "douyin"})
            self._poll(created["job_id"])
        with mock.patch.object(douyin_official, "logout",
                               return_value={"ok": True}):
            status, _ = self._request("POST", "/api/douyin/official/logout")
        self.assertEqual(status, 200)
        with mock.patch.object(douyin_official, "list_works",
                               return_value=payload) as called:
            _, created = self._post_job({"platform": "douyin"})
            final = self._poll(created["job_id"])
        self.assertFalse(final["result"]["from_cache"])
        called.assert_called_once()


if __name__ == "__main__":
    unittest.main()
