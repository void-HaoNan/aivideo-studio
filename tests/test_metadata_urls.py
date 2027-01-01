# -*- coding: utf-8 -*-
"""metadata 纯函数回归：平台识别、链接规范化、分享文案 URL 截断。

全部离线，不调用 yt-dlp、不联网、不读写生产数据库。
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import metadata


class DetectPlatformTest(unittest.TestCase):
    CASES = (
        ("douyin", "https://www.douyin.com/video/7345678901234567890"),
        ("douyin", "https://v.douyin.com/iRNBho6/"),
        ("douyin", "https://www.iesdouyin.com/share/video/7300000000000000000/"),
        ("douyin", "https://m.douyin.com/share/video/1"),
        ("bilibili", "https://www.bilibili.com/video/BV1xx411c7mD"),
        ("bilibili", "https://b23.tv/AbCdEf"),
        ("bilibili", "https://bili2233.cn/AbCdEf"),
        ("youtube", "https://youtu.be/AbCdEf"),
        ("youtube", "https://www.youtube-nocookie.com/embed/AbCdEf"),
        ("twitter", "https://x.com/user/status/1234567890"),
        ("twitter", "https://twitter.com/user/status/1234567890"),
        ("twitter", "https://mobile.twitter.com/user/status/1234567890"),
        ("generic", "https://x.com.evil.example/user/status/1"),
        ("generic", "https://notx.com/user/status/1"),
        ("generic", "https://example.com/?u=douyin.com"),
        ("generic", "https://example.com/?next=https%3A%2F%2Fb23.tv%2FAbCdEf"),
        ("generic", "https://example.com/#douyin.com"),
        ("generic", "https://douyin.com.evil.example/video/1"),
        ("generic", "https://notdouyin.com/video/1"),
        ("generic", "https://notb23.tv/AbCdEf"),
    )

    def test_platform_uses_hostname_only(self):
        for expected, url in self.CASES:
            with self.subTest(url=url):
                self.assertEqual(metadata.detect_platform(url), expected)

    def test_existing_local_file_is_local(self):
        self.assertEqual(metadata.detect_platform(__file__), "local")


class NormalizeUrlTest(unittest.TestCase):
    CASES = (
        (
            "douyin v short strips tracking",
            "https://v.douyin.com/iRNBho6/?utm_source=copy&share_source=copy_web",
            "https://v.douyin.com/iRNBho6",
        ),
        (
            "douyin v short keeps original host",
            "https://v.douyin.com/iRNBho6/",
            "https://v.douyin.com/iRNBho6",
        ),
        (
            "douyin modal_id regression",
            "https://www.douyin.com/jingxuan?modal_id=7345678901234567890&utm_source=copy",
            "https://www.douyin.com/video/7345678901234567890",
        ),
        (
            "douyin iesdouyin share regression",
            "https://www.iesdouyin.com/share/video/7300000000000000000/?region=CN",
            "https://www.douyin.com/video/7300000000000000000",
        ),
        (
            "bilibili BV keeps p and t only",
            "https://www.bilibili.com/video/BV1xx411c7mD?p=3&t=42&spm_id_from=333.999.0.0&vd_source=abc",
            "https://www.bilibili.com/video/BV1xx411c7mD?p=3&t=42",
        ),
        (
            "bilibili av keeps p and t only",
            "https://www.bilibili.com/video/av170001?p=3&t=42&share_source=copy_web",
            "https://www.bilibili.com/video/av170001?p=3&t=42",
        ),
        (
            "bilibili BV without params stays clean",
            "https://www.bilibili.com/video/BV1xx411c7mD?spm_id_from=333.999.0.0",
            "https://www.bilibili.com/video/BV1xx411c7mD",
        ),
        (
            "bilibili BV path drops duplicated identity params",
            "https://www.bilibili.com/video/BV1xx411c7mD?bvid=BV1xx411c7mD&avid=170001&id=7&v=xyz&p=2&t=9",
            "https://www.bilibili.com/video/BV1xx411c7mD?p=2&t=9",
        ),
        (
            "bilibili av path drops duplicated identity params",
            "https://www.bilibili.com/video/av170001?bvid=BV1xx411c7mD&avid=170001&id=7&v=xyz&p=2&t=9",
            "https://www.bilibili.com/video/av170001?p=2&t=9",
        ),
        (
            "bilibili blank playback params match the plugin",
            "https://www.bilibili.com/video/BV1xx411c7mD?p=&t=42&v=",
            "https://www.bilibili.com/video/BV1xx411c7mD?t=42",
        ),
        (
            "bilibili watchlater bvid collapses to the video source",
            "https://www.bilibili.com/list/watchlater?bvid=BV1xx411c7mD&p=3&spm_id_from=333.999",
            "https://www.bilibili.com/video/BV1xx411c7mD?p=3",
        ),
        (
            "b23 short keeps host and path",
            "https://b23.tv/AbCdEf?share_source=copy_web&spm_id_from=333.999",
            "https://b23.tv/AbCdEf",
        ),
        (
            "host suffix trap is not douyin",
            "https://douyin.com.evil.example/watch?modal_id=1",
            "https://douyin.com.evil.example/watch?modal_id=1",
        ),
        (
            "twitter status strips share tracking",
            "https://x.com/user/status/1234567890?s=20&t=abc&ref_src=twsrc%5Etfw",
            "https://x.com/user/status/1234567890",
        ),
        (
            "twitter.com collapses to x.com",
            "https://twitter.com/user/status/1234567890",
            "https://x.com/user/status/1234567890",
        ),
        (
            "twitter photo suffix keeps status identity",
            "https://x.com/user/status/1234567890/photo/1",
            "https://x.com/user/status/1234567890",
        ),
        (
            "twitter legacy statuses path",
            "https://mobile.twitter.com/user/statuses/1234567890",
            "https://x.com/user/status/1234567890",
        ),
        (
            "twitter i/web/status keeps anonymous form",
            "https://x.com/i/web/status/1234567890",
            "https://x.com/i/status/1234567890",
        ),
        (
            "twitter i/status keeps anonymous form",
            "https://twitter.com/i/status/1234567890",
            "https://x.com/i/status/1234567890",
        ),
    )

    def test_normalize_table(self):
        for label, raw, expected in self.CASES:
            with self.subTest(label):
                self.assertEqual(metadata.normalize_url(raw), expected)

    def test_bilibili_search_page_is_not_canonicalized_as_a_video(self):
        for raw in (
            "https://search.bilibili.com/all?keyword=BV1xx411c7mD&page=2",
            "https://www.bilibili.com/search?keyword=BV1xx411c7mD",
            "https://www.bilibili.com/search?bvid=BV1xx411c7mD",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(metadata.normalize_url(raw), "",
                                 "搜索页不是视频，必须与插件一样返回空串")
                self.assertIsNone(metadata.bilibili_identity(raw))

    def test_bilibili_search_page_parse_has_no_source(self):
        result = metadata.parse("https://search.bilibili.com/all?keyword=BV1xx411c7mD")
        self.assertEqual(result["source"], "")

    def test_twitter_non_status_page_is_not_canonicalized_as_a_video(self):
        for raw in (
            "https://x.com/user",
            "https://x.com/search?q=test",
            "https://twitter.com/home",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(metadata.normalize_url(raw), "",
                                 "主页/搜索页不是推文视频，必须与插件一样返回空串")


class BilibiliIdentityTest(unittest.TestCase):
    """历史 source 兼容的精确身份：只取视频 ID 与分 P，忽略旧版身份/追踪参数。"""

    LEGACY = ("https://www.bilibili.com/video/BV1xx411c7mD"
              "?bvid=BV1xx411c7mD&avid=123&id=456&v=789&list=PL1&p=1&vd_source=abc")
    CLEAN = "https://www.bilibili.com/video/BV1xx411c7mD?p=1"

    def test_legacy_identity_params_do_not_change_identity(self):
        self.assertEqual(metadata.bilibili_identity(self.LEGACY),
                         metadata.bilibili_identity(self.CLEAN))

    def test_missing_part_defaults_to_first(self):
        self.assertEqual(
            metadata.bilibili_identity("https://www.bilibili.com/video/BV1xx411c7mD"),
            ("BV1xx411c7mD", "1"))

    def test_identity_includes_part(self):
        self.assertNotEqual(
            metadata.bilibili_identity(self.CLEAN),
            metadata.bilibili_identity(
                "https://www.bilibili.com/video/BV1xx411c7mD?p=2"))

    def test_identity_is_exact_for_different_video(self):
        self.assertNotEqual(
            metadata.bilibili_identity(self.CLEAN),
            metadata.bilibili_identity(
                "https://www.bilibili.com/video/BV1xx411c7mE?p=1"))

    def test_non_bilibili_url_has_no_identity(self):
        self.assertIsNone(metadata.bilibili_identity(
            "https://www.youtube.com/watch?v=BV1xx411c7mD"))


class CleanTitleTest(unittest.TestCase):
    def test_title_keeps_copy_link_phrase(self):
        self.assertEqual(
            metadata.clean_title("手机如何复制链接到剪贴板"),
            "手机如何复制链接到剪贴板",
        )

    def test_douyin_share_metric_prefix_is_removed(self):
        for separator in ("·", ":"):
            with self.subTest(separator=separator):
                title = metadata.clean_title(
                    f"4.64 P 03/13 {separator}2pm Bgo:/ 一个视频讲清AI产品经理的本质 "
                    "我会用自己的亲身经验分析这个职位")
                self.assertEqual(title, "一个视频讲清AI产品经理的本质 我会用自己的亲身经验分析这个职位")

    def test_normal_date_title_is_not_removed(self):
        self.assertEqual(metadata.clean_title("2024/05 年度总结"), "2024/05 年度总结")

    def test_share_title_keeps_copy_link_phrase(self):
        share = metadata.clean_share_text(
            "手机如何复制链接到剪贴板 https://example.com/watch?v=1"
        )
        self.assertEqual(share["title"], "手机如何复制链接到剪贴板")


class CleanShareTextTest(unittest.TestCase):
    def test_url_stops_at_first_cjk_character(self):
        cases = (
            ("https://v.douyin.com/iRNBho6/复制此链接", "https://v.douyin.com/iRNBho6/"),
            ("分享 https://example.com/watch?v=1标题在此", "https://example.com/watch?v=1"),
            ("https://b23.tv/AbCdEf复制此链接，打开抖音", "https://b23.tv/AbCdEf"),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(metadata.clean_share_text(raw)["url"], expected)

    def test_title_after_glued_url_is_extracted(self):
        share = metadata.clean_share_text("https://example.com/watch?v=1标题在此")
        self.assertEqual(share["url"], "https://example.com/watch?v=1")
        self.assertEqual(share["title"], "标题在此")

    def test_share_noise_tail_not_in_title(self):
        share = metadata.clean_share_text(
            "看看这个视频 https://v.douyin.com/iRNBho6/复制此链接，打开抖音"
        )
        self.assertEqual(share["url"], "https://v.douyin.com/iRNBho6/")
        self.assertEqual(share["title"], "看看这个视频")

    def test_douyin_copy_link_context_selects_video_not_github_repository(self):
        share = metadata.clean_share_text(
            "GitHub 上的项目，改一改就能卖钱？（附免费下载器） "
            "读取仓库：https://github.com/Lyee0011/leetools，然后按项目说明安装。"
            " # GitHub # 开源协议 # 视频下载器 "
            " https://v.douyin.com/zP0_ZDPhaTw/ 复制此链接，打开Dou音搜索，直接观看视频！"
        )
        self.assertEqual(share["url"], "https://v.douyin.com/zP0_ZDPhaTw/")

    def test_other_platforms_use_their_own_share_context(self):
        cases = (
            (
                "先读文档 https://example.com/docs，再看 https://b23.tv/AbCdEf 来自哔哩哔哩",
                "https://b23.tv/AbCdEf",
            ),
            (
                "资料 https://example.com/guide 与 https://youtu.be/AbCdEf Watch on YouTube",
                "https://youtu.be/AbCdEf",
            ),
        )
        for raw, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(metadata.clean_share_text(raw)["url"], expected)

    def test_context_words_inside_unrelated_prose_do_not_capture_link(self):
        raw = "https://example.com/a 这是复制此链接教程 https://example.com/b"
        self.assertEqual(metadata.clean_share_text(raw)["url"], "https://example.com/a")


class DescriptionTest(unittest.TestCase):
    """作品简介：保留换行与 #话题，去掉 HTML/零宽字符和多余空行。"""

    def test_clean_description_keeps_hashtags_and_newlines(self):
        raw = ("<p>第一段 &amp; 说明</p><br/>\n\n\n"
               "第二段\u200b有零宽\ufeff字符 #AI #视频\n"
               "<script>alert(1)</script>结尾")
        cleaned = metadata.clean_description(raw)
        self.assertEqual(
            cleaned,
            "第一段 & 说明\n\n第二段有零宽字符 #AI #视频\n结尾")

    def test_clean_description_caps_at_2000_chars(self):
        cleaned = metadata.clean_description("字" * 2500)
        self.assertEqual(len(cleaned), 2000)

    def test_clean_description_empty_and_missing(self):
        self.assertEqual(metadata.clean_description(None), "")
        self.assertEqual(metadata.clean_description(" \n\n\t "), "")

    def test_parse_info_uses_cleaned_info_description(self):
        info = {"title": "标题", "description": "正文<b>重点</b>\n\n\n#话题"}
        parsed = metadata._parse_info(info, metadata.clean_share_text(""),
                                      "https://www.douyin.com/video/1")
        self.assertEqual(parsed["description"], "正文重点\n\n#话题")

    def test_parse_returns_description_from_yt_dlp(self):
        payload = json.dumps({"title": "标题", "description": "简介 #话题"})
        proc = subprocess.CompletedProcess(["yt-dlp"], 0, payload, "")
        with mock.patch.object(metadata, "yt_dlp_exe", return_value="yt-dlp"), \
                mock.patch.object(metadata.subprocess, "run", return_value=proc):
            result = metadata.parse("https://www.douyin.com/video/741234567890")
        self.assertEqual(result["description"], "简介 #话题")

    def test_parse_without_yt_dlp_has_empty_description(self):
        with mock.patch.object(metadata, "yt_dlp_exe", return_value=None):
            result = metadata.parse("https://www.douyin.com/video/741234567890")
        self.assertEqual(result["description"], "")


class ThumbnailSecurityTest(unittest.TestCase):
    def test_private_loopback_and_odd_ports_are_rejected(self):
        cases = (
            "http://127.0.0.1/cover.jpg",
            "http://[::1]/cover.jpg",
            "http://localhost/cover.jpg",
            "http://169.254.1.1/cover.jpg",
            "https://example.com:8443/cover.jpg",
            "file:///C:/secret.jpg",
            "https://user:pass@example.com/cover.jpg",
        )
        for url in cases:
            with self.subTest(url=url):
                self.assertFalse(metadata._thumbnail_url_allowed(url))

    def test_public_https_url_is_allowed(self):
        with mock.patch.object(metadata, "_host_is_public", return_value=True):
            self.assertTrue(metadata._thumbnail_url_allowed("https://cdn.example.com/a.jpg"))

    def test_non_image_content_is_not_written(self):
        class _Response:
            headers = {"Content-Type": "text/html"}
            def read(self, _n=-1): return b"<html>not an image</html>"
            def close(self): pass
            def geturl(self): return "https://cdn.example.com/a.jpg"

        with tempfile.TemporaryDirectory() as temp, \
                mock.patch.object(metadata, "_open_thumbnail", return_value=_Response()):
            self.assertEqual(metadata.download_thumbnail("https://cdn.example.com/a.jpg", temp), "")
            self.assertFalse(os.path.exists(os.path.join(temp, "cover.jpg")))

    def test_image_is_reencoded_to_jpeg(self):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (32, 32), "red").save(buf, "PNG")

        class _Response:
            headers = {"Content-Type": "image/png"}
            def read(self, _n=-1): return buf.getvalue()
            def close(self): pass
            def geturl(self): return "https://cdn.example.com/a.png"

        with tempfile.TemporaryDirectory() as temp, \
                mock.patch.object(metadata, "_open_thumbnail", return_value=_Response()), \
                mock.patch.object(metadata, "BASE", temp):
            rel = metadata.download_thumbnail("https://cdn.example.com/a.png", temp)
            self.assertTrue(rel.endswith("cover.jpg"))
            with open(os.path.join(temp, "cover.jpg"), "rb") as file:
                self.assertEqual(file.read(2), b"\xff\xd8")


class BilibiliMetaFallbackTest(unittest.TestCase):
    def test_parse_falls_back_to_bilibili_web_api_when_ytdlp_fails(self):
        fake_proc = mock.Mock(returncode=1, stdout="", stderr="HTTP Error 412")
        fake_payload = {
            "code": 0,
            "data": {
                "title": "深度拆解 AI 视频工作流",
                "owner": {"name": "演示UP主"},
                "desc": "完整简介内容",
                "pic": "//i0.hdslb.com/bfs/archive/demo.jpg",
                "duration": 442,
            },
        }
        fake_resp = mock.MagicMock()
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.read.return_value = json.dumps(fake_payload, ensure_ascii=False).encode("utf-8")

        with mock.patch.object(metadata, "yt_dlp_exe", return_value="yt-dlp.exe"), \
                mock.patch.object(metadata.subprocess, "run", return_value=fake_proc), \
                mock.patch.object(metadata.urllib.request, "urlopen", return_value=fake_resp):
            info = metadata.parse("https://www.bilibili.com/video/BV1Vt2Kz3EgX")
        self.assertEqual(info["platform"], "bilibili")
        self.assertEqual(info["title"], "深度拆解 AI 视频工作流")
        self.assertEqual(info["author"], "演示UP主")
        self.assertEqual(info["description"], "完整简介内容")
        self.assertEqual(info["thumbnail_url"], "https://i0.hdslb.com/bfs/archive/demo.jpg")
        self.assertEqual(info["duration"], 442.0)

    def test_is_bare_bilibili_id_matches_bv_and_av(self):
        self.assertTrue(metadata.is_bare_bilibili_id("BV1Vt2Kz3EgX"))
        self.assertTrue(metadata.is_bare_bilibili_id("BV1Vt2Kz3EgX?p=2"))
        self.assertTrue(metadata.is_bare_bilibili_id("av170001"))
        self.assertFalse(metadata.is_bare_bilibili_id("深度拆解 AI 视频工作流"))


if __name__ == "__main__":
    unittest.main()
