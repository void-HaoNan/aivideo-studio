# -*- coding: utf-8 -*-
"""抖音抓取合规与状态提示回归：不反检测、登录/验证码结构化 hint、路径覆盖。"""
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import douyin_grab
import metadata
import pipeline


class ComplianceTest(unittest.TestCase):
    def test_source_has_no_automation_evasion_flag(self):
        with open(douyin_grab.__file__, encoding="utf-8") as file:
            source = file.read()
        self.assertNotIn("AutomationControlled", source)
        self.assertNotIn("--disable-blink-features", source)


class PageStateTest(unittest.TestCase):
    def test_captcha_title_and_keywords(self):
        for kwargs in (
            {"title": "安全验证"},
            {"body_text": "请完成验证后继续"},
            {"url": "https://www.douyin.com/captcha/verify"},
        ):
            with self.subTest(kwargs=kwargs):
                state = douyin_grab.detect_page_state(**kwargs)
                self.assertEqual(state, "captcha_required")
                self.assertEqual(douyin_grab.state_hint(state),
                                 douyin_grab.CAPTCHA_REQUIRED)
                self.assertTrue(douyin_grab.page_hint(**kwargs).startswith("CAPTCHA_REQUIRED:"))

    def test_login_expired_and_login_url(self):
        self.assertEqual(
            douyin_grab.detect_page_state(body_text="登录已过期，请重新登录"),
            "login_required")
        self.assertEqual(
            douyin_grab.detect_login_state(url="https://www.douyin.com/login"),
            "login_required")
        self.assertEqual(douyin_grab.page_hint(title="扫码登录"),
                         douyin_grab.LOGIN_REQUIRED)
        self.assertTrue(douyin_grab.LOGIN_REQUIRED.startswith("LOGIN_REQUIRED:"))

    def test_login_expired_variants_are_detected(self):
        for text in (
                "登录已失效，请重新登录",
                "登录状态已失效",
                "登陆失效，请重新登陆",
                "Session expired. Please sign in again.",
        ):
            with self.subTest(text=text):
                self.assertEqual(douyin_grab.detect_page_state(body_text=text),
                                 "login_required")

    def test_login_dialog_probe_does_not_truncate_away_expiry_message(self):
        source = getattr(douyin_grab, "PAGE_STATE_PROBE_JS", "")
        self.assertIn('[role="dialog"]', source)
        self.assertIn("login", source.lower())
        self.assertNotIn("innerText.slice(0, 4000)", source)

    def test_normal_page_has_no_hint(self):
        self.assertEqual(douyin_grab.detect_page_state(
            title="抖音 - 记录美好生活", body_text="推荐视频内容 登录"), "")
        self.assertIsNone(douyin_grab.page_hint(
            title="抖音 - 记录美好生活", body_text="推荐视频内容 登录"))

    def test_unknown_state_hint_is_empty(self):
        self.assertEqual(douyin_grab.state_hint("unknown"), "")

    def test_comment_area_text_alone_does_not_trigger_state(self):
        """正文/评论区出现“登录/验证码”不代表登录弹窗，不能因此挂起 600 秒。"""
        for body in ("热门评论：登录后才能评论", "评论区有人提到验证码",
                     "推荐视频内容 登录"):
            with self.subTest(body=body):
                self.assertEqual(douyin_grab.detect_page_state(
                    body_text={"body": body, "dialog": ""}), "")
                self.assertIsNone(douyin_grab.page_hint(
                    title="抖音 - 记录美好生活",
                    body_text={"body": body, "dialog": ""}))

    def test_visible_dialog_text_drives_state(self):
        self.assertEqual(douyin_grab.detect_page_state(
            body_text={"body": "评论区正常内容", "dialog": "扫码登录"}),
            "login_required")
        self.assertEqual(douyin_grab.detect_page_state(
            body_text={"body": "评论区正常内容", "dialog": "请完成滑块验证"}),
            "captcha_required")
        self.assertEqual(douyin_grab.detect_page_state(
            body_text={"body": "", "dialog": "登录已失效，请重新登录"}),
            "login_required")

    def test_probe_returns_body_and_dialog_separately(self):
        source = getattr(douyin_grab, "PAGE_STATE_PROBE_JS", "")
        self.assertIn("bodyText", source)
        self.assertIn("dialogText", source)
        self.assertIn("dialog: dialogText", source.replace("\n", " "))
        self.assertIn("body: bodyText", source.replace("\n", " "))

    def test_legacy_plain_text_argument_remains_supported(self):
        """旧调用方仍把探针文本当字符串传入；保持兼容但真实探针走结构化返回。"""
        self.assertEqual(
            douyin_grab.detect_page_state(body_text="登录已过期，请重新登录"),
            "login_required")


class HintMessageDedupTest(unittest.TestCase):
    def test_login_hint_contains_guidance_once(self):
        message = pipeline._douyin_hint_message(douyin_grab.LOGIN_REQUIRED)
        self.assertEqual(message.count("请在弹出的 Edge 窗口"), 1)
        self.assertNotIn("LOGIN_REQUIRED", message)
        self.assertIn("登录", message)

    def test_captcha_hint_contains_guidance_once(self):
        message = pipeline._douyin_hint_message(douyin_grab.CAPTCHA_REQUIRED)
        self.assertEqual(message.count("请在弹出的 Edge 窗口"), 1)
        self.assertNotIn("CAPTCHA_REQUIRED", message)
        self.assertIn("验证", message)

    def test_fallback_hint_keeps_single_guidance(self):
        message = pipeline._douyin_hint_message("页面提示需要人机验证")
        self.assertEqual(message.count("请在弹出的 Edge 窗口"), 1)


class NonWorkLinkTest(unittest.TestCase):
    def test_douyin_non_work_links_are_detected(self):
        for url in (
                "https://www.douyin.com/",
                "https://www.douyin.com/user/MS4wLjABAAAA",
                "https://www.douyin.com/search/%E7%8C%AB",
                "https://www.iesdouyin.com/share/user/123",
                "https://www.douyin.com/hot"):
            with self.subTest(url=url):
                self.assertTrue(metadata.is_douyin_non_work_url(url))

    def test_douyin_work_links_are_allowed(self):
        for url in (
                "https://www.douyin.com/video/7412345678901234567",
                "https://www.douyin.com/note/7412345678901234567",
                "https://www.iesdouyin.com/share/video/7412345678901234567/",
                "https://www.douyin.com/discover?modal_id=7412345678901234567",
                "https://www.douyin.com/?modal_id=7412345678901234567",
                "https://v.douyin.com/iAbCdEf/"):
            with self.subTest(url=url):
                self.assertFalse(metadata.is_douyin_non_work_url(url))

    def test_non_douyin_links_are_not_flagged(self):
        for url in ("https://www.bilibili.com/video/BV1xx411c7mD",
                    "https://example.com/user/123"):
            with self.subTest(url=url):
                self.assertFalse(metadata.is_douyin_non_work_url(url))


class PathOverrideTest(unittest.TestCase):
    def test_cli_path_wins_for_out_and_profile(self):
        self.assertEqual(douyin_grab.resolve_out_path("/tmp/out.json"), "/tmp/out.json")
        self.assertEqual(douyin_grab.resolve_profile_path("/tmp/profile"), "/tmp/profile")

    def test_environment_paths_are_used(self):
        with mock.patch.dict(os.environ, {
                "DOUYIN_OUT_JSON": "/env/out.json",
                "DOUYIN_PROFILE": "/env/profile"}, clear=True):
            self.assertEqual(douyin_grab.resolve_out_path(), "/env/out.json")
            self.assertEqual(douyin_grab.resolve_profile_path(), "/env/profile")

    def test_data_dir_moves_default_paths(self):
        with tempfile.TemporaryDirectory(prefix="video-asr-data-") as temp, \
                mock.patch.dict(os.environ, {"DATA_DIR": temp}, clear=True):
            out = douyin_grab.resolve_out_path()
            profile = douyin_grab.resolve_profile_path()
            cookie = douyin_grab.resolve_cookie_path()
        self.assertEqual(out, os.path.join(temp, "tmp", "media_urls.json"))
        self.assertEqual(profile, os.path.join(temp, "browser_profile"))
        self.assertEqual(cookie, os.path.join(temp, "cookies", "douyin.json"))

    def test_module_defaults_remain_inside_project(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(douyin_grab.resolve_out_path(), douyin_grab.OUT)
            self.assertEqual(douyin_grab.resolve_profile_path(), douyin_grab.PROFILE)
            self.assertTrue(douyin_grab.resolve_cookie_path().startswith(douyin_grab.BASE))


if __name__ == "__main__":
    unittest.main()
