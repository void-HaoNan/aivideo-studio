# -*- coding: utf-8 -*-
"""图片 + 视频混合内容清单的离线契约：不启动 Edge、不联网。"""
import asyncio
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import content_assets
import douyin_grab

TARGET = "https://www.douyin.com/video/741234567890"
TARGET_ID = "741234567890"
OTHER = "https://www.douyin.com/video/749999999999"
MODAL = "https://www.douyin.com/?modal_id=741234567890"

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 120
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 120
HTML_ERROR = b"<html><body>403 Forbidden</body></html>" + b" " * 80
MP4 = (b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2mp41"
       + b"\x00" * 2048)
LIVE = "https://v3.douyinvod.com/live-motion.mp4"
NOTE = "https://www.douyin.com/note/741234567890"


def _webp_chunk(fourcc, payload):
    chunk = fourcc + len(payload).to_bytes(4, "little") + payload
    return chunk + (b"\x00" if len(payload) % 2 else b"")


def static_webp():
    body = b"WEBPVP8 " + (4).to_bytes(4, "little") + b"\x00" * 4
    return b"RIFF" + len(body).to_bytes(4, "little") + body + b"\x00" * 80


def animated_webp(*durations_ms):
    body = b"WEBP" + b"VP8X" + (10).to_bytes(4, "little") \
        + bytes([0x02, 0x00, 0x00, 0x00]) + (9).to_bytes(3, "little") \
        + (9).to_bytes(3, "little")
    body += _webp_chunk(b"ANIM", b"\x00" * 6)
    for duration in durations_ms:
        frame = b"\x00" * 12 + int(duration).to_bytes(3, "little") + b"\x00"
        body += _webp_chunk(b"ANMF", frame)
    return b"RIFF" + len(body).to_bytes(4, "little") + body


def animated_gif(*delays_cs):
    out = (b"GIF89a" + (2).to_bytes(2, "little") + (2).to_bytes(2, "little")
           + b"\x00\x00\x00")
    for delay in delays_cs:
        out += b"\x21\xf9\x04\x04" + int(delay).to_bytes(2, "little") + b"\x00\x00"
        out += (b"\x2c" + b"\x00" * 4 + (1).to_bytes(2, "little")
                + (1).to_bytes(2, "little") + b"\x00")
        out += b"\x02\x02\x44\x01\x00"
    return out + b"\x3b" + b"\x00" * 20


def _png_chunk(ctype, payload):
    return len(payload).to_bytes(4, "big") + ctype + payload + b"\x00" * 4


def animated_apng(*delays):
    out = b"\x89PNG\r\n\x1a\n"
    out += _png_chunk(b"IHDR", (2).to_bytes(4, "big") + (2).to_bytes(4, "big")
                      + bytes([8, 6, 0, 0, 0]))
    out += _png_chunk(b"acTL", (len(delays)).to_bytes(4, "big")
                      + (0).to_bytes(4, "big"))
    for seq, (num, den) in enumerate(delays):
        out += _png_chunk(
            b"fcTL", seq.to_bytes(4, "big") + b"\x00" * 8
            + (2).to_bytes(4, "big") + (2).to_bytes(4, "big")
            + int(num).to_bytes(2, "big") + int(den).to_bytes(2, "big")
            + b"\x00\x00")
    out += _png_chunk(b"IDAT", b"\x00" * 32)
    out += _png_chunk(b"IEND", b"")
    return out


def probe(items, page_url=TARGET):
    return {"items": items, "page_url": page_url}


def image(url, width=1080, height=1440, **extra):
    item = {"kind": "image", "url": url, "width": width, "height": height}
    item.update(extra)
    return item


def video(url="https://v3.douyinvod.com/target-video.mp4", duration=15.2,
          has_audio=True, **extra):
    item = {"kind": "video", "url": url, "width": 1080, "height": 1920,
            "duration": duration, "has_audio": has_audio}
    item.update(extra)
    return item


class _FakeImageResponse:
    def __init__(self, body, ok=True, content_type="image/png"):
        self._body = body
        self.ok = ok
        self.headers = {"content-type": content_type} if content_type else {}

    async def body(self):
        return self._body


class _FakeRequest:
    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls = []

    async def get(self, url, headers=None, timeout=None):
        self.calls.append(url)
        return self.responses.get(url, _FakeImageResponse(b"", ok=False))


class _FakeContext:
    def __init__(self, responses=None):
        self.request = _FakeRequest(responses)


class DouyinContentManifestBuildTest(unittest.TestCase):
    """目标作品的内容清单：只收目标容器里的图片/播放器，且绑定作品 id。"""

    def test_pure_image_post_under_video_url_is_image_kind(self):
        assets = douyin_grab.build_content_assets(probe([
            image("https://p3.douyinpic.com/img/a.jpeg"),
            image("https://p3.douyinpic.com/img/b.jpeg"),
            image("https://p3.douyinpic.com/img/c.jpeg"),
        ]), TARGET, TARGET_ID)

        self.assertEqual(len(assets), 3)
        self.assertEqual([a["label"] for a in assets], ["图1", "图2", "图3"])
        self.assertEqual([a["order"] for a in assets], [1, 2, 3])
        for asset in assets:
            self.assertEqual(asset["kind"], "image")
            self.assertIsNone(asset["duration"])       # 图片不制造视频时间
            self.assertIs(asset["has_audio"], False)
            self.assertEqual(asset["page_video_id"], TARGET_ID)
            self.assertEqual(asset["content_type"], "image/jpeg")
            self.assertEqual(asset["motion"], "still")
            self.assertNotIn("motion_frames", asset)
            self.assertFalse({"start", "end", "start_time", "end_time"} & set(asset))
        manifest = douyin_grab.build_content_manifest(assets, TARGET_ID, TARGET)
        self.assertEqual(manifest["kind"], "image")
        self.assertEqual(manifest["main_video_path"], "")
        self.assertEqual(content_assets.normalize_manifest(manifest)["kind"], "image")

    def test_image_url_containing_video_segment_is_still_an_image(self):
        assets = douyin_grab.build_content_assets(probe([
            image("https://p3.douyinpic.com/video/cover.jpeg"),
        ]), TARGET, TARGET_ID)
        self.assertEqual([a["kind"] for a in assets], ["image"])

    def test_pure_video_post(self):
        assets = douyin_grab.build_content_assets(
            probe([video()]), TARGET, TARGET_ID)
        self.assertEqual(len(assets), 1)
        asset = assets[0]
        self.assertEqual(asset["label"], "视频1")
        self.assertEqual(asset["kind"], "video")
        self.assertAlmostEqual(asset["duration"], 15.2)
        self.assertIs(asset["has_audio"], True)
        self.assertEqual(asset["content_type"], "video/mp4")
        manifest = douyin_grab.build_content_manifest(assets, TARGET_ID)
        self.assertEqual(manifest["kind"], "video")
        self.assertEqual(content_assets.audio_items(manifest)[0]["id"], "video-1")

    def test_mixed_content_keeps_page_order_and_separate_labels(self):
        assets = douyin_grab.build_content_assets(probe([
            image("https://p3.douyinpic.com/img/a.jpeg"),
            video(),
            image("https://p3.douyinpic.com/img/b.jpeg"),
        ]), TARGET, TARGET_ID)
        self.assertEqual([a["order"] for a in assets], [1, 2, 3])
        self.assertEqual([a["label"] for a in assets], ["图1", "视频1", "图2"])
        manifest = douyin_grab.build_content_manifest(assets, TARGET_ID)
        self.assertEqual(manifest["kind"], "mixed")
        self.assertIsNone(manifest["items"][0]["duration"])
        self.assertIsNone(manifest["items"][2]["duration"])
        self.assertNotIn(manifest["items"][0], content_assets.audio_items(manifest))

    def test_modal_id_url_binds_assets_to_target(self):
        assets = douyin_grab.build_content_assets(
            probe([image("https://p3.douyinpic.com/img/a.jpeg")], MODAL),
            MODAL, "")
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0]["page_video_id"], TARGET_ID)

    def test_other_work_and_homepage_are_rejected_even_if_images_are_large(self):
        big = image("https://p3.douyinpic.com/img/huge.jpeg", 2160, 3840)
        self.assertEqual(douyin_grab.build_content_assets(
            probe([big], OTHER), OTHER, TARGET_ID), [])
        self.assertEqual(douyin_grab.build_content_assets(
            probe([big], "https://www.douyin.com/"), TARGET, TARGET_ID), [])

    def test_avatars_icons_ads_and_recommendations_are_filtered(self):
        assets = douyin_grab.build_content_assets(probe([
            image("https://p3.douyinpic.com/img/a.jpeg"),
            image("https://p3.douyinpic.com/aweme/avatar/100x100.jpeg"),
            image("https://p3.douyinpic.com/img/icon-play.png", 480, 480),
            image("https://p3.douyinpic.com/img/small.jpeg", 48, 48),
            image("https://p3.douyinpic.com/img/ad.jpeg", scope="ad"),
            image("https://p3.douyinpic.com/img/rec.jpeg", scope="recommend"),
            image("https://p3.douyinpic.com/img/role.jpeg", role="icon"),
        ]), TARGET, TARGET_ID)
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0]["source_url"], "https://p3.douyinpic.com/img/a.jpeg")

    def test_mp3_background_music_is_not_a_video_asset(self):
        assets = douyin_grab.build_content_assets(probe([
            image("https://p3.douyinpic.com/img/a.jpeg"),
            video("https://lf26-music-east.douyinstatic.com/obj/ies-music-hj/music.mp3?is_ssr=1",
                  width=None, height=None, duration=22.021225),
        ]), TARGET, TARGET_ID)
        self.assertEqual([asset["kind"] for asset in assets], ["image"])

    def test_comment_images_are_not_work_assets(self):
        assets = douyin_grab.build_content_assets(probe([
            image("https://p3.douyinpic.com/img/a.jpeg"),
            image("https://p26-sign.douyinpic.com/img/comment.jpg?biz_tag=aweme_comment"),
        ]), TARGET, TARGET_ID)
        self.assertEqual([asset["source_url"] for asset in assets],
                         ["https://p3.douyinpic.com/img/a.jpeg"])

    def test_duplicate_urls_collapse(self):
        assets = douyin_grab.build_content_assets(probe([
            image("https://p3.douyinpic.com/img/a.jpeg"),
            image("https://p3.douyinpic.com/img/a.jpeg"),
            video(),
            video(),
        ]), TARGET, TARGET_ID)
        self.assertEqual([a["kind"] for a in assets], ["image", "video"])

    def test_blob_current_src_falls_back_to_target_video_hit_only(self):
        blob = video("blob:https://www.douyin.com/abc")
        hits = [
            {"url": "https://v3.douyinvod.com/other.mp4", "content_type": "video/mp4",
             "page_url": OTHER},
            {"url": "https://v3.douyinvod.com/target.mp4", "content_type": "video/mp4",
             "page_url": TARGET},
        ]
        assets = douyin_grab.build_content_assets(
            probe([blob]), TARGET, TARGET_ID, media_hits=hits)
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0]["source_url"], "https://v3.douyinvod.com/target.mp4")
        self.assertEqual(assets[0]["content_type"], "video/mp4")
        # 只有 blob: 而没有目标作品直链时，不编造来源。
        self.assertEqual(douyin_grab.build_content_assets(
            probe([blob]), TARGET, TARGET_ID), [])

    def test_silent_video_has_no_audio_for_asr(self):
        assets = douyin_grab.build_content_assets(
            probe([video(has_audio=False)]), TARGET, TARGET_ID)
        self.assertIs(assets[0]["has_audio"], False)
        manifest = douyin_grab.build_content_manifest(assets, TARGET_ID)
        self.assertEqual(content_assets.audio_items(manifest), [])

    def test_image_only_content_readiness_requires_target(self):
        images = douyin_grab.build_content_assets(
            probe([image("https://p3.douyinpic.com/img/a.jpeg")]), TARGET, TARGET_ID)
        self.assertTrue(douyin_grab.image_content_ready(images, TARGET_ID))
        self.assertFalse(douyin_grab.image_content_ready(images, "749999999999"))
        mixed = douyin_grab.build_content_assets(
            probe([image("https://p3.douyinpic.com/img/a.jpeg"), video()]),
            TARGET, TARGET_ID)
        self.assertFalse(douyin_grab.image_content_ready(mixed, TARGET_ID))

    def test_probe_js_reads_current_src_without_evasion(self):
        self.assertIn("currentSrc", douyin_grab.CONTENT_PROBE_JS)
        self.assertIn("video_present", douyin_grab.CONTENT_PROBE_JS)
        source = douyin_grab.CONTENT_PROBE_JS
        self.assertNotIn("AutomationControlled", source)
        self.assertNotIn("--disable-blink-features", source)

    def test_probe_js_collects_description_and_play_addr_evidence(self):
        source = douyin_grab.CONTENT_PROBE_JS
        self.assertIn("og:description", source)
        self.assertIn("play_addr", source)
        self.assertIn("is_note", source)
        self.assertIn("live_pairs", source)


class ImageSavingTest(unittest.TestCase):
    """图片落盘：只接受真实图片字节，文件名不参与路径拼接。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-assets-")
        self.addCleanup(self.temp.cleanup)
        self.workdir = self.temp.name

    def test_save_image_bytes_writes_verified_png(self):
        path = douyin_grab.save_image_bytes(
            os.path.join(self.workdir, "content_assets"),
            {"source_url": "https://p3.douyinpic.com/img/../../a.jpeg", "order": 2},
            PNG, "image/png")
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(os.path.dirname(path),
                         os.path.join(self.workdir, "content_assets"))
        self.assertNotIn("..", os.path.basename(path))
        with open(path, "rb") as file:
            self.assertEqual(file.read(), PNG)

    def test_save_image_bytes_rejects_html_error_body(self):
        with self.assertRaises(ValueError):
            douyin_grab.save_image_bytes(
                os.path.join(self.workdir, "content_assets"),
                {"source_url": "https://p3.douyinpic.com/img/a.jpeg"},
                HTML_ERROR, "image/jpeg")

    def test_save_content_images_uses_mocked_browser_request(self):
        url = "https://p3.douyinpic.com/img/a.jpeg"
        ctx = _FakeContext({url: _FakeImageResponse(PNG)})
        assets = [{"kind": "image", "order": 1, "id": "image-1", "label": "图1",
                   "source_url": url, "content_type": "image/jpeg"}]
        saved = asyncio.run(douyin_grab.save_content_images(
            ctx, assets, os.path.join(self.workdir, "content_assets"), self.workdir))
        self.assertEqual(saved, 1)
        self.assertEqual(ctx.request.calls, [url])
        relative = assets[0]["path"].replace("\\", "/")
        self.assertTrue(relative.startswith("content_assets/asset_01_"))
        self.assertTrue(relative.endswith(".png"))
        self.assertEqual(assets[0]["content_type"], "image/png")
        self.assertTrue(assets[0]["saved"])
        self.assertTrue(os.path.isfile(os.path.join(self.workdir, relative)))

    def test_failed_image_response_is_skipped(self):
        url = "https://p3.douyinpic.com/img/a.jpeg"
        ctx = _FakeContext({url: _FakeImageResponse(b"", ok=False)})
        assets = [{"kind": "image", "order": 1, "source_url": url}]
        saved = asyncio.run(douyin_grab.save_content_images(
            ctx, assets, os.path.join(self.workdir, "content_assets"), self.workdir))
        self.assertEqual(saved, 0)
        self.assertNotIn("path", assets[0])

    def test_image_dir_outside_workdir_is_refused(self):
        url = "https://p3.douyinpic.com/img/a.jpeg"
        outside = tempfile.TemporaryDirectory(prefix="video-asr-assets-outside-")
        self.addCleanup(outside.cleanup)
        dest = os.path.join(outside.name, "content_assets")
        ctx = _FakeContext({url: _FakeImageResponse(PNG)})
        assets = [{"kind": "image", "order": 1, "source_url": url}]
        saved = asyncio.run(douyin_grab.save_content_images(
            ctx, assets, dest, self.workdir))
        self.assertEqual(saved, 0)
        self.assertEqual(ctx.request.calls, [])
        self.assertFalse(os.path.exists(dest))


class ContentManifestTest(unittest.TestCase):
    """manifest 的规范化、往返与安全边界。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-manifest-")
        self.addCleanup(self.temp.cleanup)
        self.workdir = self.temp.name
        self.outside = tempfile.TemporaryDirectory(prefix="video-asr-outside-")
        self.addCleanup(self.outside.cleanup)

    def _assets(self):
        return [
            {"kind": "image", "order": 1, "label": "图1",
             "source_url": "https://p3.douyinpic.com/img/a.jpeg",
             "width": 1080, "height": 1440, "duration": 99, "has_audio": True,
             "page_video_id": TARGET_ID, "content_type": "image/jpeg",
             "path": "content_assets/asset_01_a.png"},
            {"kind": "video", "order": 2, "label": "视频1",
             "source_url": "https://v3.douyinvod.com/v.mp4", "duration": 15.2,
             "has_audio": False, "page_video_id": TARGET_ID, "path": "source.mp4"},
        ]

    def test_roundtrip_preserves_items_and_metadata(self):
        written = content_assets.write_manifest(self.workdir, self._assets())
        self.assertTrue(os.path.isfile(
            os.path.join(self.workdir, content_assets.MANIFEST_FILENAME)))
        loaded = content_assets.load_manifest(self.workdir)
        self.assertEqual(loaded["kind"], "mixed")
        self.assertEqual(loaded["main_video_path"], "source.mp4")
        self.assertEqual([i["label"] for i in loaded["items"]], ["图1", "视频1"])
        self.assertEqual([i["path"] for i in loaded["items"]],
                         ["content_assets/asset_01_a.png", "source.mp4"])
        self.assertTrue(loaded["created_at"])
        self.assertEqual(loaded["created_at"], written["created_at"])
        # 图片的时长/音轨在往返后被强制归零，不携带伪造的视频时间。
        self.assertIsNone(loaded["items"][0]["duration"])
        self.assertIs(loaded["items"][0]["has_audio"], False)

    def test_showcase_manifest_kind(self):
        written = content_assets.write_manifest(self.workdir, self._assets())
        self.assertEqual(written["kind"], "mixed")

    def test_empty_manifest_keeps_explicit_kind(self):
        written = content_assets.write_manifest(self.workdir, [], kind="image")
        self.assertEqual(written["kind"], "image")
        self.assertEqual(content_assets.load_manifest(self.workdir)["kind"], "image")

    def test_normalize_accepts_douyin_result_json_and_assigns_labels(self):
        manifest = content_assets.normalize_manifest({
            "content_manifest": {
                "items": [
                    {"kind": "image", "url": "https://p3.douyinpic.com/a.jpeg"},
                    {"kind": "image", "url": "https://p3.douyinpic.com/b.jpeg"},
                    {"kind": "video", "url": "https://v3.douyinvod.com/v.mp4"},
                ]}})
        self.assertEqual([i["label"] for i in manifest["items"]],
                         ["图1", "图2", "视频1"])
        self.assertEqual([i["id"] for i in manifest["items"]],
                         ["image-1", "image-2", "video-1"])
        self.assertIsNone(manifest["items"][0]["duration"])

    def test_normalize_dedupes_and_merges_missing_metadata(self):
        manifest = content_assets.normalize_manifest([
            {"kind": "image", "url": "https://p3.douyinpic.com/a.jpeg"},
            {"kind": "image", "url": "https://p3.douyinpic.com/a.jpeg",
             "width": 1080, "height": 1440},
        ])
        self.assertEqual(len(manifest["items"]), 1)
        self.assertEqual(manifest["items"][0]["width"], 1080)

    def test_normalize_absolute_path_inside_workdir_becomes_relative(self):
        path = os.path.join(self.workdir, "content_assets", "a.jpg")
        manifest = content_assets.normalize_manifest(
            [{"kind": "image", "path": path}], workdir=self.workdir)
        self.assertEqual(manifest["items"][0]["path"], "content_assets/a.jpg")

    def test_write_rejects_escaping_paths(self):
        with self.assertRaises(content_assets.ManifestPathError):
            content_assets.write_manifest(
                self.workdir, [{"kind": "image", "path": "../escape.jpg"}])
        with self.assertRaises(content_assets.ManifestPathError):
            content_assets.write_manifest(
                self.workdir, [{"kind": "image",
                                "path": os.path.join(self.outside.name, "a.jpg")}])

    def test_load_rejects_traversal_and_malformed_json(self):
        with open(os.path.join(self.workdir, content_assets.MANIFEST_FILENAME),
                  "w", encoding="utf-8") as file:
            json.dump({"items": [{"kind": "image", "path": "../a.jpg"}]}, file)
        with self.assertRaises(content_assets.ManifestPathError):
            content_assets.load_manifest(self.workdir)

        with open(os.path.join(self.workdir, content_assets.MANIFEST_FILENAME),
                  "w", encoding="utf-8") as file:
            file.write("{not json")
        with self.assertRaises(ValueError):
            content_assets.load_manifest(self.workdir)

    def test_missing_manifest_is_empty(self):
        manifest = content_assets.load_manifest(self.workdir)
        self.assertEqual(manifest["items"], [])
        self.assertEqual(manifest["kind"], "")

    def test_visual_samples_never_fabricate_image_time(self):
        manifest = content_assets.write_manifest(self.workdir, self._assets())
        samples = content_assets.visual_samples(
            manifest, [{"path": "frames/0001.jpg", "time": 5.0}])
        self.assertEqual([s["kind"] for s in samples], ["image", "video"])
        self.assertIsNone(samples[0]["timestamp"])
        self.assertIsNone(samples[0]["duration"])
        self.assertEqual(samples[1]["timestamp"], 5.0)
        self.assertEqual(samples[1]["asset_id"], "video-1")
        # 没有任何视频抽帧时，图片依然不带时间。
        for sample in content_assets.visual_samples(manifest):
            self.assertIsNone(sample["timestamp"])

    def test_asset_lookup_by_path_and_frame(self):
        manifest = content_assets.write_manifest(self.workdir, self._assets())
        self.assertEqual(
            content_assets.asset_for_path(manifest, "source.mp4")["id"], "video-1")
        self.assertEqual(
            content_assets.asset_for_path(
                manifest, os.path.join(self.workdir, "source.mp4"),
                workdir=self.workdir)["id"], "video-1")
        self.assertIsNone(content_assets.asset_for_path(
            manifest, os.path.join(self.outside.name, "source.mp4"),
            workdir=self.workdir))
        frame = os.path.join(self.workdir, "frames", "0001.jpg")
        self.assertEqual(
            content_assets.asset_for_frame(manifest, frame,
                                           workdir=self.workdir)["id"], "video-1")
        self.assertIsNone(content_assets.asset_for_frame(
            manifest, "content_assets/asset_01_a.png"))

    def test_frames_list_disambiguates_multiple_videos(self):
        manifest = content_assets.write_manifest(self.workdir, [
            {"kind": "video", "path": "a.mp4", "has_audio": True,
             "frames": ["frames/a/0001.jpg"]},
            {"kind": "video", "path": "b.mp4", "has_audio": True,
             "frames": ["frames/b/0001.jpg"]},
        ])
        self.assertEqual(content_assets.asset_for_frame(
            manifest, "frames/a/0001.jpg")["path"], "a.mp4")
        self.assertIsNone(content_assets.asset_for_frame(
            manifest, "frames/c/0001.jpg"))

    def test_audio_items_exclude_images_and_silent_video(self):
        manifest = content_assets.write_manifest(self.workdir, self._assets())
        self.assertEqual(content_assets.audio_items(manifest), [])
        self.assertEqual(content_assets.items_of_kind(manifest, "image")[0]["label"],
                         "图1")


class ImageMotionDetectionTest(unittest.TestCase):
    """按字节识别静态/动画图片，普通图片不得伪造时长。"""

    def test_animated_webp_reports_frames_and_real_duration(self):
        info = douyin_grab.image_motion(animated_webp(120, 80))
        self.assertEqual(info["motion"], "animation")
        self.assertEqual(info["motion_frames"], 2)
        self.assertAlmostEqual(info["duration"], 0.2)
        self.assertIs(info["has_audio"], False)

    def test_static_webp_is_still_without_duration(self):
        info = douyin_grab.image_motion(static_webp())
        self.assertEqual(info["motion"], "still")
        self.assertIsNone(info["duration"])
        self.assertIs(info["has_audio"], False)
        self.assertIsNone(info.get("motion_frames"))

    def test_gif_animation_is_detected(self):
        info = douyin_grab.image_motion(animated_gif(10, 20, 30))
        self.assertEqual(info["motion"], "animation")
        self.assertEqual(info["motion_frames"], 3)
        self.assertAlmostEqual(info["duration"], 0.6)

    def test_apng_animation_is_detected(self):
        info = douyin_grab.image_motion(animated_apng((1, 10), (2, 10)))
        self.assertEqual(info["motion"], "animation")
        self.assertEqual(info["motion_frames"], 2)
        self.assertAlmostEqual(info["duration"], 0.3)

    def test_jpeg_is_still(self):
        info = douyin_grab.image_motion(JPEG)
        self.assertEqual(info["motion"], "still")
        self.assertIsNone(info["duration"])
        self.assertIs(info["has_audio"], False)


class ImageSavingMotionTest(unittest.TestCase):
    """保存后把字节级动态检测结果写进图片资产。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-motion-")
        self.addCleanup(self.temp.cleanup)
        self.workdir = self.temp.name
        self.dest = os.path.join(self.workdir, "content_assets")

    def _save(self, url, body, content_type):
        ctx = _FakeContext({url: _FakeImageResponse(body, content_type=content_type)})
        assets = [{"kind": "image", "order": 1, "id": "image-1", "label": "图1",
                   "source_url": url, "motion": "unknown"}]
        saved = asyncio.run(douyin_grab.save_content_images(
            ctx, assets, self.dest, self.workdir))
        self.assertEqual(saved, 1)
        return assets[0]

    def test_animated_webp_saved_as_animation(self):
        asset = self._save("https://p3.douyinpic.com/img/a.webp",
                           animated_webp(300, 200), "image/webp")
        self.assertEqual(asset["motion"], "animation")
        self.assertEqual(asset["motion_frames"], 2)
        self.assertAlmostEqual(asset["duration"], 0.5)
        self.assertIs(asset["has_audio"], False)
        self.assertTrue(asset["saved"])

    def test_static_png_saved_as_still(self):
        asset = self._save("https://p3.douyinpic.com/img/a.png", PNG, "image/png")
        self.assertEqual(asset["motion"], "still")
        self.assertIsNone(asset["duration"])
        self.assertIs(asset["has_audio"], False)
        self.assertNotIn("motion_frames", asset)


class LivePhotoEvidenceTest(unittest.TestCase):
    """实况照片只认同容器配套视频或明确 play_addr，不认位置/CDN 桶。"""

    def _asset(self, raw, page=NOTE):
        return douyin_grab.build_content_assets(
            probe([raw], page), page, TARGET_ID)[0]

    def test_container_video_attached_to_same_image_is_live_evidence(self):
        asset = self._asset(image(
            "https://p3.douyinpic.com/img/a.webp",
            live_video_url=LIVE, live_evidence="container-video"))
        self.assertEqual(asset["kind"], "image")
        self.assertEqual(asset["live_video_url"], LIVE)
        self.assertEqual(asset["motion"], "unknown")   # 未落盘前不冒充 live
        self.assertIsNone(asset["duration"])
        self.assertIs(asset["has_audio"], False)

    def test_live_url_without_evidence_is_not_trusted(self):
        asset = self._asset(image("https://p3.douyinpic.com/img/a.webp",
                                  live_video_url=LIVE))
        self.assertNotIn("live_video_url", asset)
        self.assertNotEqual(asset.get("motion"), "live")

    def test_cdn_host_or_fourth_position_is_not_evidence(self):
        assets = douyin_grab.build_content_assets(probe([
            image("https://p3.douyinpic.com/img/1.webp"),
            image("https://p3.douyinpic.com/img/2.webp"),
            image("https://p3.douyinpic.com/img/3.webp"),
            image("https://v26-dy-o.zjcdn.com/live/4.webp"),
        ], NOTE), NOTE, TARGET_ID)
        self.assertEqual(len(assets), 4)
        for asset in assets:
            self.assertNotIn("live_video_url", asset)
            self.assertNotEqual(asset.get("motion"), "live")

    def test_explicit_play_addr_matches_image_url(self):
        url = "https://p3.douyinpic.com/img/a.webp"
        page = probe([image(url)], NOTE)
        page["live_pairs"] = [{
            "image_urls": [url], "uri": "", "video_url": LIVE, "duration": 3.2}]
        assets = douyin_grab.build_content_assets(page, NOTE, TARGET_ID)
        self.assertEqual(assets[0]["live_video_url"], LIVE)
        self.assertEqual(assets[0]["motion"], "unknown")

    def test_play_addr_pair_for_other_image_is_not_matched_by_position(self):
        page = probe([
            image("https://p3.douyinpic.com/img/1.webp"),
            image("https://p3.douyinpic.com/img/2.webp"),
        ], NOTE)
        page["live_pairs"] = [{
            "image_urls": ["https://p3.douyinpic.com/img/other.webp"],
            "uri": "", "video_url": LIVE, "duration": 3.2}]
        assets = douyin_grab.build_content_assets(page, NOTE, TARGET_ID)
        self.assertEqual([a.get("live_video_url") for a in assets],
                         [None, None])

    def test_live_video_is_not_a_standalone_video_asset(self):
        page = probe([
            image("https://p3.douyinpic.com/img/a.webp",
                  live_video_url=LIVE, live_evidence="container-video"),
            video(LIVE),
        ], NOTE)
        page["is_note"] = True
        assets = douyin_grab.build_content_assets(page, NOTE, TARGET_ID)
        self.assertEqual([a["kind"] for a in assets], ["image"])
        self.assertEqual(assets[0]["live_video_url"], LIVE)

    def test_live_evidence_without_downloadable_url_stays_unknown(self):
        asset = self._asset(image(
            "https://p3.douyinpic.com/img/a.webp",
            live_evidence="container-video"))
        self.assertEqual(asset["motion"], "unknown")
        self.assertNotIn("live_video_url", asset)

    def test_target_media_urls_excludes_live_video(self):
        live = LIVE
        main = "https://v3.douyinvod.com/main.mp4"
        data = {
            "input": TARGET, "final_url": TARGET, "target_video_id": TARGET_ID,
            "hits": [{"url": live, "page_url": TARGET},
                     {"url": main, "page_url": TARGET}],
            "assets": [{"kind": "image", "live_video_url": live}],
            "content_manifest": {
                "kind": "mixed",
                "items": [{"kind": "image", "live_video_url": live},
                          {"kind": "video", "source_url": main}],
            },
        }
        self.assertEqual(douyin_grab.target_media_urls(data), [main])

    def test_pure_image_manifest_has_no_main_media_url(self):
        data = {
            "input": TARGET, "final_url": TARGET, "target_video_id": TARGET_ID,
            "hits": [{"url": LIVE, "page_url": TARGET}],
            "content_manifest": {"kind": "image", "items": [
                {"kind": "image", "source_url": "https://p3.douyinpic.com/a.webp"}]},
        }
        self.assertEqual(douyin_grab.target_media_urls(data), [])


class LiveVideoSavingTest(unittest.TestCase):
    """实况视频落到 content_assets，图片 kind 不变，时长/音轨来自真实文件。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-live-")
        self.addCleanup(self.temp.cleanup)
        self.workdir = self.temp.name
        self.dest = os.path.join(self.workdir, "content_assets")

    def _assets(self):
        return [{"kind": "image", "order": 1, "id": "image-1", "label": "图1",
                 "source_url": "https://p3.douyinpic.com/img/a.webp",
                 "motion": "unknown", "live_video_url": LIVE,
                 "live_evidence": "container-video"}]

    def test_live_video_saved_and_probed(self):
        from unittest import mock
        ctx = _FakeContext({LIVE: _FakeImageResponse(MP4, content_type="video/mp4")})
        assets = self._assets()
        with mock.patch.object(douyin_grab, "probe_media_file",
                               return_value={"duration": 3.4, "has_audio": True}):
            saved = asyncio.run(douyin_grab.save_live_videos(
                ctx, assets, self.dest, self.workdir))
        self.assertEqual(saved, 1)
        asset = assets[0]
        self.assertEqual(asset["kind"], "image")
        self.assertEqual(asset["motion"], "live")
        self.assertAlmostEqual(asset["duration"], 3.4)
        self.assertIs(asset["has_audio"], True)
        relative = asset["live_video_path"].replace("\\", "/")
        self.assertTrue(relative.startswith("content_assets/live_01_"))
        self.assertTrue(relative.endswith(".mp4"))
        self.assertTrue(os.path.isfile(os.path.join(self.workdir, relative)))
        manifest = douyin_grab.build_content_manifest(assets, TARGET_ID)
        self.assertEqual(manifest["kind"], "image")
        self.assertEqual(manifest["main_video_path"], "")
        self.assertEqual(manifest["items"][0]["label"], "动图1")
        audios = content_assets.audio_items(manifest)
        self.assertEqual([item["id"] for item in audios], ["image-1"])
        self.assertEqual(audios[0]["path"], relative,
                         "实况清单里参与 ASR 的是附属视频，不是图片首帧")

    def test_failed_live_download_marks_motion_unknown_not_still(self):
        ctx = _FakeContext({LIVE: _FakeImageResponse(b"", ok=False)})
        assets = self._assets()
        saved = asyncio.run(douyin_grab.save_live_videos(
            ctx, assets, self.dest, self.workdir))
        self.assertEqual(saved, 0)
        self.assertEqual(assets[0]["motion"], "unknown")
        self.assertNotIn("live_video_path", assets[0])

    def test_live_video_outside_workdir_is_refused(self):
        outside = tempfile.TemporaryDirectory(prefix="video-asr-live-outside-")
        self.addCleanup(outside.cleanup)
        ctx = _FakeContext({LIVE: _FakeImageResponse(MP4, content_type="video/mp4")})
        assets = self._assets()
        saved = asyncio.run(douyin_grab.save_live_videos(
            ctx, assets, os.path.join(outside.name, "content_assets"), self.workdir))
        self.assertEqual(saved, 0)
        self.assertEqual(ctx.request.calls, [])


class ManifestMotionRoundTripTest(unittest.TestCase):
    """motion/live 字段与简介经 manifest 往返后完整且路径安全。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-motion-manifest-")
        self.addCleanup(self.temp.cleanup)
        self.workdir = self.temp.name
        self.outside = tempfile.TemporaryDirectory(prefix="video-asr-motion-outside-")
        self.addCleanup(self.outside.cleanup)

    def test_roundtrip_preserves_motion_and_live_fields(self):
        content_assets.write_manifest(self.workdir, [
            {"kind": "image", "path": "content_assets/a.webp",
             "motion": "animation", "motion_frames": 3, "duration": 0.4,
             "has_audio": False},
            {"kind": "image", "path": "content_assets/b.webp",
             "motion": "live", "duration": 3.2, "has_audio": True,
             "live_video_url": LIVE,
             "live_video_path": "content_assets/live_01_x.mp4"},
            {"kind": "image", "path": "content_assets/c.webp",
             "duration": 99, "has_audio": True},
        ])
        loaded = content_assets.load_manifest(self.workdir)
        self.assertEqual(loaded["kind"], "image")
        self.assertEqual(loaded["main_video_path"], "")
        animated, live, still = loaded["items"]
        self.assertEqual(animated["motion"], "animation")
        self.assertEqual(animated["motion_frames"], 3)
        self.assertAlmostEqual(animated["duration"], 0.4)
        self.assertIs(animated["has_audio"], False)
        self.assertEqual(live["motion"], "live")
        self.assertAlmostEqual(live["duration"], 3.2)
        self.assertIs(live["has_audio"], True)
        self.assertEqual(live["live_video_url"], LIVE)
        self.assertEqual(live["live_video_path"], "content_assets/live_01_x.mp4")
        self.assertEqual(still["motion"], "still")
        self.assertIsNone(still["duration"])
        self.assertIs(still["has_audio"], False)

    def test_motion_frame_paths_roundtrip_and_stay_inside_workdir(self):
        content_assets.write_manifest(self.workdir, [
            {"kind": "image", "path": "content_assets/a.webp",
             "motion": "live",
             "motion_frames": ["content_assets/frames/001.webp",
                               "content_assets/frames/002.webp"]},
        ])
        loaded = content_assets.load_manifest(self.workdir)
        self.assertEqual(loaded["items"][0]["motion_frames"],
                         ["content_assets/frames/001.webp",
                          "content_assets/frames/002.webp"])
        with self.assertRaises(content_assets.ManifestPathError):
            content_assets.write_manifest(self.workdir, [
                {"kind": "image", "path": "content_assets/a.webp",
                 "motion": "live",
                 "motion_frames": ["../outside.webp"]}])

    def test_live_video_path_traversal_is_rejected(self):
        with self.assertRaises(content_assets.ManifestPathError):
            content_assets.write_manifest(self.workdir, [
                {"kind": "image", "path": "content_assets/a.webp",
                 "motion": "live", "live_video_path": "../escape.mp4"}])
        with self.assertRaises(content_assets.ManifestPathError):
            content_assets.write_manifest(self.workdir, [
                {"kind": "image", "path": "content_assets/a.webp",
                 "motion": "live",
                 "live_video_path": os.path.join(self.outside.name, "x.mp4")}])

    def test_description_roundtrip_and_sanitizing(self):
        content_assets.write_manifest(self.workdir, {
            "kind": "image",
            "description": "第一行\n\n\n\n第二行 #话题\u200b",
            "items": [{"kind": "image", "path": "content_assets/a.webp"}],
        })
        loaded = content_assets.load_manifest(self.workdir)
        self.assertEqual(loaded["description"], "第一行\n\n第二行 #话题")
        self.assertEqual(len(content_assets.normalize_manifest(
            {"description": "字" * 2500})["description"]), 2000)

    def test_empty_description_is_absent_for_old_fingerprints(self):
        manifest = douyin_grab.build_content_manifest([], TARGET_ID, TARGET, "标题")
        self.assertNotIn("description", manifest)
        self.assertNotIn("description",
                         content_assets.normalize_manifest(manifest))

    def test_build_manifest_carries_description(self):
        manifest = douyin_grab.build_content_manifest(
            [], TARGET_ID, TARGET, "标题", "简介 #话题")
        self.assertEqual(manifest["description"], "简介 #话题")
        self.assertEqual(
            content_assets.normalize_manifest(manifest)["description"],
            "简介 #话题")


class DynamicImageLabelTest(unittest.TestCase):
    """动图/实况与静态图分别编号：图1…、动图1…；id/index/order 留在原位置。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-dynamic-label-")
        self.addCleanup(self.temp.cleanup)
        self.workdir = self.temp.name

    def _items(self):
        return [
            {"kind": "image", "label": "图1", "order": 1,
             "path": "content_assets/a.webp", "motion": "still"},
            {"kind": "image", "label": "图2", "order": 2,
             "path": "content_assets/b.webp", "motion": "animation",
             "motion_frames": 3, "duration": 0.4},
            {"kind": "image", "label": "图3", "order": 3,
             "path": "content_assets/c.webp", "motion": "still"},
            {"kind": "image", "label": "图4", "order": 4,
             "path": "content_assets/d.webp", "motion": "live",
             "duration": 3.2, "has_audio": True,
             "live_video_path": "content_assets/live_04_x.mp4"},
        ]

    def test_normalize_renumbers_static_and_motion_images(self):
        manifest = content_assets.normalize_manifest(self._items())
        self.assertEqual([i["label"] for i in manifest["items"]],
                         ["图1", "动图1", "图2", "动图2"])
        self.assertEqual([i["id"] for i in manifest["items"]],
                         ["image-1", "image-2", "image-3", "image-4"])
        self.assertEqual([i["order"] for i in manifest["items"]], [1, 2, 3, 4])
        self.assertEqual(manifest["kind"], "image")
        self.assertEqual(manifest["main_video_path"], "")

    def test_unconfirmed_live_evidence_keeps_static_label(self):
        manifest = content_assets.normalize_manifest([
            {"kind": "image", "path": "content_assets/a.webp",
             "motion": "unknown", "live_evidence": "container-video"}])
        self.assertEqual(manifest["items"][0]["label"], "图1")
        self.assertEqual(manifest["items"][0]["motion"], "unknown")

    def test_motion_labels_survive_manifest_roundtrip(self):
        content_assets.write_manifest(self.workdir, self._items())
        loaded = content_assets.load_manifest(self.workdir)
        self.assertEqual([i["label"] for i in loaded["items"]],
                         ["图1", "动图1", "图2", "动图2"])
        self.assertEqual([i["id"] for i in loaded["items"]],
                         ["image-1", "image-2", "image-3", "image-4"])
        self.assertEqual([i["path"] for i in loaded["items"]],
                         ["content_assets/a.webp", "content_assets/b.webp",
                          "content_assets/c.webp", "content_assets/d.webp"])

    def test_visual_samples_use_motion_labels(self):
        manifest = content_assets.normalize_manifest(self._items())
        self.assertEqual([s["label"] for s in content_assets.visual_samples(manifest)],
                         ["图1", "动图1", "图2", "动图2"])

    def test_video_and_image_counters_are_independent(self):
        manifest = content_assets.normalize_manifest([
            {"kind": "image", "path": "content_assets/a.webp", "motion": "still"},
            {"kind": "image", "path": "content_assets/b.webp", "motion": "animation"},
            {"kind": "video", "path": "source.mp4", "has_audio": True},
        ])
        self.assertEqual([i["label"] for i in manifest["items"]],
                         ["图1", "动图1", "视频1"])
        self.assertEqual(manifest["kind"], "mixed")

    def test_animated_image_without_label_gets_motion_label(self):
        manifest = content_assets.normalize_manifest([
            {"kind": "image", "path": "content_assets/a.webp", "motion": "animation"}])
        self.assertEqual(manifest["items"][0]["label"], "动图1")
        self.assertEqual(manifest["items"][0]["id"], "image-1")


class LiveImageAudioItemsTest(unittest.TestCase):
    """动图/实况的 ASR 来源：只有真实带音轨的实况附属片段参与。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-live-audio-")
        self.addCleanup(self.temp.cleanup)
        self.workdir = self.temp.name

    def _manifest(self):
        return content_assets.normalize_manifest([
            {"kind": "image", "order": 1, "path": "content_assets/a.webp",
             "motion": "still"},
            {"kind": "image", "order": 2, "path": "content_assets/b.webp",
             "motion": "animation", "duration": 0.4, "has_audio": False,
             "motion_frames": 3},
            {"kind": "image", "order": 3, "path": "content_assets/c.webp",
             "motion": "live", "duration": 2.4, "has_audio": False,
             "live_video_path": "content_assets/live_03_silent.mp4"},
            {"kind": "image", "order": 4, "path": "content_assets/d.webp",
             "motion": "live", "duration": 3.2, "has_audio": True,
             "live_video_path": "content_assets/live_04_sound.mp4"},
            {"kind": "image", "order": 5, "path": "content_assets/e.webp",
             "motion": "live", "duration": 1.0, "has_audio": True},
            {"kind": "image", "order": 6, "path": "content_assets/f.webp",
             "motion": "live", "duration": 1.0},
            {"kind": "video", "order": 7, "path": "source.mp4", "has_audio": True},
            {"kind": "video", "order": 8, "path": "mute.mp4", "has_audio": False},
            {"kind": "audio", "order": 9, "path": "music.m4a", "has_audio": True},
        ])

    def test_only_live_image_with_real_audio_and_clip_is_an_audio_source(self):
        manifest = self._manifest()
        sources = content_assets.audio_items(manifest)
        self.assertEqual([s["id"] for s in sources],
                         ["image-4", "video-1", "audio-1"],
                         "静态图/动画图/无音轨或未确认的实况都必须排除")
        live = sources[0]
        self.assertEqual(live["kind"], "image", "实况素材的 kind 仍是 image")
        self.assertEqual(live["motion"], "live")
        self.assertEqual(live["label"], "动图3",
                         "动态编号必须保持原有分组顺序，不因参与 ASR 改动")
        self.assertEqual(live["order"], 4)
        self.assertIs(live["has_audio"], True)
        self.assertEqual(live["path"], "content_assets/live_04_sound.mp4",
                         "ASR 必须直接读取附属视频 live_video_path")
        self.assertEqual(live["live_video_path"], live["path"])
        image = manifest["items"][3]
        self.assertEqual(image["path"], "content_assets/d.webp",
                         "转写来源不能改写清单里图片自己的 path")
        self.assertIsNot(live, image)

    def test_live_image_without_confirmed_audio_is_not_transcribed(self):
        manifest = content_assets.normalize_manifest([
            {"kind": "image", "path": "content_assets/a.webp", "motion": "live",
             "duration": 2.0, "has_audio": None,
             "live_video_path": "content_assets/live_01.mp4"},
            {"kind": "image", "path": "content_assets/b.webp", "motion": "live",
             "duration": 2.0, "has_audio": False,
             "live_video_path": "content_assets/live_02.mp4"},
        ])
        self.assertEqual(content_assets.audio_items(manifest), [])

    def test_live_path_uses_manifest_relative_path(self):
        absolute = os.path.join(self.workdir, "content_assets", "live_04.mp4")
        manifest = content_assets.normalize_manifest([
            {"kind": "image", "path": "content_assets/d.webp", "motion": "live",
             "duration": 3.2, "has_audio": True, "live_video_path": absolute},
        ], workdir=self.workdir)
        self.assertEqual(content_assets.audio_items(manifest)[0]["path"],
                         "content_assets/live_04.mp4")


class _FakeHttpResponse:
    def __init__(self, url, content_type="", status=200):
        self.url = url
        self.status = status
        self.headers = {"content-type": content_type} if content_type else {}


class _FakePage:
    def __init__(self, probe_payload):
        self.url = "https://www.douyin.com/"
        self._probe = probe_payload
        self._handlers = {}
        self.responses = {
            "https://www.douyin.com/": [
                {"url": "https://v3.douyinvod.com/home-feed.mp4",
                 "content_type": "video/mp4", "status": 200},
            ],
            TARGET: [
                {"url": "https://v3.douyinvod.com/target-video.mp4",
                 "content_type": "video/mp4", "status": 200},
                {"url": "https://p3.douyinpic.com/img/a.jpeg",
                 "content_type": "image/jpeg", "status": 200},
            ],
        }

    def on(self, event, handler):
        self._handlers[event] = handler

    async def goto(self, url, **kwargs):
        self.url = url
        for row in self.responses.get(url, []):
            self._handlers.get("response", lambda _: None)(_FakeHttpResponse(**row))

    async def wait_for_timeout(self, ms):
        return None

    async def title(self):
        return "抖音 - 目标作品"

    async def evaluate(self, script, *args):
        if script == douyin_grab.CONTENT_PROBE_JS:
            calls = getattr(self, "content_probe_calls", 0) + 1
            self.content_probe_calls = calls
            sequence = getattr(self, "content_probe_sequence", None)
            if sequence:
                self._probe = sequence[min(calls, len(sequence)) - 1]
            return dict(self._probe, page_url=self.url)
        if script == getattr(douyin_grab, "PAGE_STATE_PROBE_JS", None):
            calls = getattr(self, "state_probe_calls", 0) + 1
            self.state_probe_calls = calls
            if calls == 1 and getattr(self, "login_probe_text", ""):
                return self.login_probe_text
            after = getattr(self, "probe_after_login", None)
            if after is not None:
                self._probe = after
            return ""
        if "document.body" in script:
            return ""
        if "currentSrc" in script:
            for item in self._probe.get("items", []):
                if item.get("kind") == "video":
                    return item.get("url")
            return None
        return None

    async def close(self):
        return None


class _FakeChromium:
    def __init__(self, page):
        self.page = page

    async def launch_persistent_context(self, **kwargs):
        return _FakeBrowserContext(self.page)


class _FakeBrowserContext:
    def __init__(self, page):
        self.pages = [page]
        responses = {"https://p3.douyinpic.com/img/a.jpeg": _FakeImageResponse(PNG)}
        responses.update(getattr(page, "asset_responses", {}))
        self.request = _FakeRequest(responses)

    async def add_cookies(self, cookies):
        return None

    async def close(self):
        return None


class _FakePlaywright:
    def __init__(self, page):
        self.chromium = _FakeChromium(page)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class MainFlowOfflineTest(unittest.TestCase):
    """main() 全流程离线跑通：mock 浏览器 + mock 图片请求，不启动 Edge。"""

    def test_main_writes_mixed_manifest_and_saves_images(self):
        import contextlib
        import io
        import types
        from unittest import mock

        temp = tempfile.TemporaryDirectory(prefix="video-asr-douyin-flow-")
        self.addCleanup(temp.cleanup)
        out_path = os.path.join(temp.name, "media_urls.json")
        page = _FakePage({"items": [
            image("https://p3.douyinpic.com/img/a.jpeg"),
            video("https://v3.douyinvod.com/target-video.mp4", duration=12.3),
        ]})
        api = types.ModuleType("playwright.async_api")
        api.async_playwright = lambda: _FakePlaywright(page)
        module = types.ModuleType("playwright")
        module.async_api = api

        with mock.patch.dict(sys.modules, {"playwright": module,
                                           "playwright.async_api": api}), \
                mock.patch.object(sys, "argv", [
                    "douyin_grab.py", TARGET, "--timeout", "6"]), \
                mock.patch.dict(os.environ, {"DOUYIN_OUT_JSON": out_path}, clear=True), \
                contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(douyin_grab.main())

        with open(out_path, encoding="utf-8") as file:
            result = json.load(file)
        self.assertEqual([a["label"] for a in result["assets"]], ["图1", "视频1"])
        self.assertEqual(result["content_manifest"]["kind"], "mixed")
        self.assertEqual(result["content_manifest"].get("title"), "抖音 - 目标作品")
        self.assertEqual([h["url"] for h in result["hits"]],
                         ["https://v3.douyinvod.com/target-video.mp4"])
        image_asset = result["assets"][0]
        self.assertIsNone(image_asset["duration"])
        self.assertIs(image_asset["has_audio"], False)
        self.assertEqual(image_asset["page_video_id"], TARGET_ID)
        self.assertTrue(image_asset["saved"])
        self.assertTrue(os.path.isfile(os.path.join(temp.name, image_asset["path"])))
        self.assertIsNone(result["content_manifest"]["items"][0]["duration"])
        self.assertNotIn("description", result["content_manifest"])
        self.assertEqual(len(page.responses), 2)

    def test_main_writes_cleaned_description_to_result_and_manifest(self):
        import contextlib
        import io
        import types
        from unittest import mock

        temp = tempfile.TemporaryDirectory(prefix="video-asr-douyin-desc-")
        self.addCleanup(temp.cleanup)
        out_path = os.path.join(temp.name, "media_urls.json")
        page = _FakePage({
            "items": [image("https://p3.douyinpic.com/img/a.jpeg")],
            "description": "<p>实况 &amp; 图文</p>\u200b #话题",
            "is_note": True,
        })
        page.responses[TARGET] = [
            {"url": "https://p3.douyinpic.com/img/a.jpeg",
             "content_type": "image/jpeg", "status": 200},
        ]
        api = types.ModuleType("playwright.async_api")
        api.async_playwright = lambda: _FakePlaywright(page)
        module = types.ModuleType("playwright")
        module.async_api = api

        with mock.patch.dict(sys.modules, {"playwright": module,
                                           "playwright.async_api": api}), \
                mock.patch.object(sys, "argv", [
                    "douyin_grab.py", TARGET, "--timeout", "6"]), \
                mock.patch.dict(os.environ, {"DOUYIN_OUT_JSON": out_path}, clear=True), \
                contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(douyin_grab.main())

        with open(out_path, encoding="utf-8") as file:
            result = json.load(file)
        self.assertEqual(result["description"], "实况 & 图文\n#话题")
        self.assertEqual(result["content_manifest"]["description"],
                         "实况 & 图文\n#话题")

    def test_main_saves_live_photo_motion_without_becoming_main_video(self):
        import contextlib
        import io
        import types
        from unittest import mock

        temp = tempfile.TemporaryDirectory(prefix="video-asr-douyin-live-")
        self.addCleanup(temp.cleanup)
        out_path = os.path.join(temp.name, "media_urls.json")
        url = "https://p3.douyinpic.com/img/a.jpeg"
        page = _FakePage({
            "items": [image(url, live_video_url=LIVE,
                            live_evidence="container-video")],
            "is_note": True,
            "description": "实况图文 #话题",
        })
        page.responses[TARGET] = [
            {"url": LIVE, "content_type": "video/mp4", "status": 200},
        ]
        page.asset_responses = {
            url: _FakeImageResponse(JPEG, content_type="image/jpeg"),
            LIVE: _FakeImageResponse(MP4, content_type="video/mp4"),
        }
        api = types.ModuleType("playwright.async_api")
        api.async_playwright = lambda: _FakePlaywright(page)
        module = types.ModuleType("playwright")
        module.async_api = api

        with mock.patch.dict(sys.modules, {"playwright": module,
                                           "playwright.async_api": api}), \
                mock.patch.object(sys, "argv", [
                    "douyin_grab.py", TARGET, "--timeout", "6"]), \
                mock.patch.object(douyin_grab, "probe_media_file",
                                  return_value={"duration": 3.4,
                                                "has_audio": True}), \
                mock.patch.dict(os.environ, {"DOUYIN_OUT_JSON": out_path}, clear=True), \
                contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(douyin_grab.main())

        with open(out_path, encoding="utf-8") as file:
            result = json.load(file)
        asset = result["assets"][0]
        self.assertEqual(asset["kind"], "image")
        self.assertEqual(asset["label"], "动图1")
        self.assertEqual(asset["id"], "image-1")
        self.assertEqual(asset["motion"], "live")
        self.assertAlmostEqual(asset["duration"], 3.4)
        self.assertIs(asset["has_audio"], True)
        self.assertTrue(asset["live_video_path"].startswith("content_assets/live_01_"))
        self.assertTrue(os.path.isfile(os.path.join(temp.name, asset["live_video_path"])))
        self.assertIsNone(result["video_src"])
        self.assertEqual(result["description"], "实况图文 #话题")
        self.assertEqual(result["content_manifest"]["kind"], "image")
        self.assertEqual(result["content_manifest"]["main_video_path"], "")
        self.assertEqual(result["content_manifest"]["items"][0]["label"], "动图1")
        self.assertEqual(result["content_manifest"]["description"], "实况图文 #话题")
        # 实况附属视频即使被捕获，也不能成为作品主视频。
        self.assertEqual(douyin_grab.target_media_urls(result), [])

    def test_main_waits_for_late_live_motion_on_note(self):
        """实况视频比图片晚就绪：不能图片一就绪就收工，必须等到实况证据。"""
        import contextlib
        import io
        import types
        from unittest import mock

        temp = tempfile.TemporaryDirectory(prefix="video-asr-douyin-late-live-")
        self.addCleanup(temp.cleanup)
        out_path = os.path.join(temp.name, "media_urls.json")
        url = "https://p3.douyinpic.com/img/a.jpeg"
        base = {"items": [image(url)], "is_note": True}
        late = {"items": [image(url, live_video_url=LIVE,
                                 live_evidence="container-video")],
                "is_note": True}
        page = _FakePage(dict(base))
        page.content_probe_sequence = [dict(base), dict(base), dict(late)]
        page.responses[TARGET] = []
        page.asset_responses = {
            url: _FakeImageResponse(JPEG, content_type="image/jpeg"),
            LIVE: _FakeImageResponse(MP4, content_type="video/mp4"),
        }
        api = types.ModuleType("playwright.async_api")
        api.async_playwright = lambda: _FakePlaywright(page)
        module = types.ModuleType("playwright")
        module.async_api = api

        with mock.patch.dict(sys.modules, {"playwright": module,
                                           "playwright.async_api": api}), \
                mock.patch.object(sys, "argv", [
                    "douyin_grab.py", TARGET, "--timeout", "30"]), \
                mock.patch.object(douyin_grab, "probe_media_file",
                                  return_value={"duration": 30.0,
                                                "has_audio": True}), \
                mock.patch.dict(os.environ, {"DOUYIN_OUT_JSON": out_path}, clear=True), \
                contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(douyin_grab.main())

        with open(out_path, encoding="utf-8") as file:
            result = json.load(file)
        asset = result["assets"][0]
        self.assertEqual(asset["kind"], "image")
        self.assertEqual(asset["motion"], "live")
        self.assertAlmostEqual(asset["duration"], 30.0)
        self.assertIs(asset["has_audio"], True)
        self.assertTrue(asset["live_video_path"].startswith("content_assets/live_01_"))
        self.assertEqual(result["content_manifest"]["kind"], "image")
        self.assertEqual(douyin_grab.target_media_urls(result), [])
        self.assertGreaterEqual(page.content_probe_calls, 3,
                                "图片就绪后必须继续探测晚到的实况视频")

    def test_main_treats_images_with_mp3_music_as_image_content(self):
        import contextlib
        import io
        import types
        from unittest import mock

        temp = tempfile.TemporaryDirectory(prefix="video-asr-douyin-music-")
        self.addCleanup(temp.cleanup)
        out_path = os.path.join(temp.name, "media_urls.json")
        music = "https://lf26-music-east.douyinstatic.com/obj/ies-music-hj/music.mp3?is_ssr=1"
        page = _FakePage({"items": [
            image("https://p3.douyinpic.com/img/a.jpeg"),
            video(music, width=None, height=None, duration=22.021225),
        ], "video_present": True})
        page.responses[TARGET] = [
            {"url": "https://p3.douyinpic.com/img/a.jpeg",
             "content_type": "image/jpeg", "status": 200},
        ]
        api = types.ModuleType("playwright.async_api")
        api.async_playwright = lambda: _FakePlaywright(page)
        module = types.ModuleType("playwright")
        module.async_api = api

        with mock.patch.dict(sys.modules, {"playwright": module,
                                           "playwright.async_api": api}), \
                mock.patch.object(sys, "argv", [
                    "douyin_grab.py", TARGET, "--timeout", "6"]), \
                mock.patch.dict(os.environ, {"DOUYIN_OUT_JSON": out_path}, clear=True), \
                contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(douyin_grab.main())

        with open(out_path, encoding="utf-8") as file:
            result = json.load(file)
        self.assertEqual([asset["kind"] for asset in result["assets"]], ["image"])
        self.assertEqual(result["content_manifest"]["kind"], "image")
        self.assertIsNone(result["video_src"])
        self.assertEqual(result["hits"], [])

    def test_login_window_waits_for_manual_login_then_resumes(self):
        import contextlib
        import io
        import types
        from unittest import mock

        temp = tempfile.TemporaryDirectory(prefix="video-asr-douyin-login-")
        self.addCleanup(temp.cleanup)
        out_path = os.path.join(temp.name, "media_urls.json")
        page = _FakePage({"items": [], "video_present": False})
        page.responses[TARGET] = []
        page.login_probe_text = "登录已失效，请重新登录"
        page.probe_after_login = {
            "items": [image("https://p3.douyinpic.com/img/a.jpeg")],
            "video_present": False,
        }
        api = types.ModuleType("playwright.async_api")
        api.async_playwright = lambda: _FakePlaywright(page)
        module = types.ModuleType("playwright")
        module.async_api = api

        stdout = io.StringIO()
        with mock.patch.dict(sys.modules, {"playwright": module,
                                           "playwright.async_api": api}), \
                mock.patch.object(sys, "argv", [
                    "douyin_grab.py", TARGET, "--timeout", "3"]), \
                mock.patch.dict(os.environ, {"DOUYIN_OUT_JSON": out_path}, clear=True), \
                contextlib.redirect_stdout(stdout):
            asyncio.run(douyin_grab.main())

        with open(out_path, encoding="utf-8") as file:
            result = json.load(file)
        self.assertIn("LOGIN_REQUIRED", stdout.getvalue())
        self.assertGreaterEqual(page.state_probe_calls, 2)
        self.assertEqual([asset["kind"] for asset in result["assets"]], ["image"])
        self.assertIsNone(result["hint"])


if __name__ == "__main__":
    unittest.main()
