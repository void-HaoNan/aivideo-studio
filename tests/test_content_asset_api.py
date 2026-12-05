# -*- coding: utf-8 -*-
"""图片 + 视频素材 API 与清单回写回归。"""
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

import content_assets
import db
import main
import pipeline


class ContentAssetApiTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-assets-api-")
        self.addCleanup(self.temp.cleanup)
        self.old_db = db.DB_PATH
        self.old_base = main.BASE
        self.addCleanup(self._restore)
        db.DB_PATH = os.path.join(self.temp.name, "app.db")
        main.BASE = self.temp.name
        db.init()
        self.workdir = os.path.join(self.temp.name, "work", "task")
        os.makedirs(os.path.join(self.workdir, "content_assets"))
        self.image = os.path.join(self.workdir, "content_assets", "image.png")
        # 1x1 PNG
        import base64
        with open(self.image, "wb") as file:
            file.write(base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aF0sAAAAASUVORK5CYII="))
        self.manifest = content_assets.write_manifest(self.workdir, {
            "kind": "mixed", "main_video_path": "",
            "items": [{"id": "image-1", "kind": "image", "order": 1,
                       "label": "图1", "path": "content_assets/image.png",
                       "source_url": "https://example.com/image.png"}],
        })
        self.vid = db.create_video("local://mixed-" + self.id(), "douyin")
        db.update(self.vid, status="done", workdir=self.workdir,
                  manifest_path=content_assets.manifest_file(self.workdir),
                  content_kind="mixed")

    def _restore(self):
        db.DB_PATH = self.old_db
        main.BASE = self.old_base

    def test_asset_list_returns_manifest_items(self):
        result = main.list_content_assets(self.vid)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["content_kind"], "mixed")
        self.assertEqual(result["items"][0]["label"], "图1")

    def test_image_asset_is_served_from_task_manifest(self):
        response = main.get_content_asset(self.vid, 1)
        self.assertEqual(response.path, os.path.realpath(self.image))
        self.assertEqual(response.media_type, "image/png")

    def test_missing_index_and_invalid_task_are_rejected(self):
        for vid, index in ((self.vid, 0), (self.vid, 2), ("bad", 1)):
            with self.subTest(vid=vid, index=index):
                with self.assertRaises(main.HTTPException) as caught:
                    main.get_content_asset(vid, index)
                self.assertEqual(caught.exception.status_code, 404)


class WebpAndMotionAssetTest(unittest.TestCase):
    """WebP 图片 MIME 与实况（live photo）播放入口。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-assets-motion-")
        self.addCleanup(self.temp.cleanup)
        self.old_db = db.DB_PATH
        self.old_base = main.BASE
        self.addCleanup(self._restore)
        db.DB_PATH = os.path.join(self.temp.name, "app.db")
        main.BASE = self.temp.name
        db.init()
        self.workdir = os.path.join(self.temp.name, "work", "task")
        os.makedirs(os.path.join(self.workdir, "content_assets"))
        self.vid = db.create_video("local://webp-" + self.id(), "douyin")
        db.update(self.vid, status="done", workdir=self.workdir,
                  manifest_path=content_assets.manifest_file(self.workdir),
                  content_kind="mixed")

    def _restore(self):
        db.DB_PATH = self.old_db
        main.BASE = self.old_base

    def _write(self, name, payload=b"fake"):
        path = os.path.join(self.workdir, name)
        os.makedirs(os.path.dirname(path) or self.workdir, exist_ok=True)
        with open(path, "wb") as file:
            file.write(payload)
        return path

    def _write_manifest(self, items, kind="image", main_video_path=""):
        payload = {"kind": kind, "main_video_path": main_video_path, "items": items}
        with open(content_assets.manifest_file(self.workdir), "w",
                  encoding="utf-8") as file:
            json.dump(payload, file, ensure_ascii=False)

    @staticmethod
    def _image_item(path, **extra):
        item = {"id": "image-1", "kind": "image", "order": 1, "label": "图1",
                "path": path, "source_url": "https://example.com/image.webp",
                "content_type": "image/webp"}
        item.update(extra)
        return item

    def test_webp_asset_keeps_manifest_content_type(self):
        """清单里的 image/webp 必须传到响应，不能靠 Windows mimetypes 猜。"""
        webp = self._write("content_assets/asset_01.webp", b"RIFF0000WEBPVP8 ")
        self._write_manifest([self._image_item("content_assets/asset_01.webp")])

        with mock.patch.object(main.mimetypes, "guess_type",
                               return_value=(None, None)):
            response = main.get_content_asset(self.vid, 1)
        self.assertEqual(response.path, os.path.realpath(webp))
        self.assertEqual(response.media_type, "image/webp")

    def test_image_mime_falls_back_to_reliable_extension_map(self):
        """没有 content_type 时，.webp 扩展名必须命中可靠映射而不是 404。"""
        webp = self._write("content_assets/asset_02.webp", b"RIFF0000WEBPVP8 ")
        self._write_manifest([{
            "id": "image-1", "kind": "image", "order": 1, "label": "图1",
            "path": "content_assets/asset_02.webp",
        }])

        with mock.patch.object(main.mimetypes, "guess_type",
                               return_value=(None, None)):
            response = main.get_content_asset(self.vid, 1)
        self.assertEqual(response.path, os.path.realpath(webp))
        self.assertEqual(response.media_type, "image/webp")

    def test_asset_list_exposes_motion_fields_and_url(self):
        self._write("content_assets/asset_01.webp", b"RIFF0000WEBPVP8 ")
        self._write("content_assets/live_01.mp4", b"live-video")
        self._write_manifest([self._image_item(
            "content_assets/asset_01.webp", motion="live",
            live_video_path="content_assets/live_01.mp4",
            live_video_url="https://example.com/live.mp4",
            motion_frames=["content_assets/frame_01.webp"],
            duration=3.2, has_audio=True)])

        result = main.list_content_assets(self.vid)
        item = result["items"][0]
        self.assertEqual(item["kind"], "image")
        self.assertEqual(item["content_type"], "image/webp")
        self.assertEqual(item["motion"], "live")
        self.assertEqual(item["motion_frames"], ["content_assets/frame_01.webp"])
        self.assertEqual(item["duration"], 3.2)
        self.assertTrue(item["has_audio"])
        self.assertEqual(item["live_video_path"], "content_assets/live_01.mp4")
        self.assertEqual(item["live_video_url"], "https://example.com/live.mp4")
        self.assertEqual(item["motion_url"],
                         f"/api/videos/{self.vid}/assets/1/motion")

    def test_static_image_is_still_without_motion_url(self):
        self._write("content_assets/asset_01.webp", b"RIFF0000WEBPVP8 ")
        self._write_manifest([self._image_item("content_assets/asset_01.webp")])
        item = main.list_content_assets(self.vid)["items"][0]
        self.assertEqual(item["motion"], "still")
        self.assertEqual(item["motion_url"], "")
        self.assertIsNone(item["duration"])
        self.assertFalse(item["has_audio"])

    def test_motion_asset_streams_live_video_from_task_dir(self):
        self._write("content_assets/asset_01.webp", b"RIFF0000WEBPVP8 ")
        live = self._write("content_assets/live_01.mp4", b"live-video")
        self._write_manifest([self._image_item(
            "content_assets/asset_01.webp", motion="live",
            live_video_path="content_assets/live_01.mp4")])

        response = main.get_content_asset_motion(self.vid, 1)
        self.assertEqual(response.path, os.path.realpath(live))
        self.assertEqual(response.media_type, "video/mp4")

    def test_motion_asset_accepts_absolute_path_inside_task_dir(self):
        """抓取端若写绝对路径，只要落在任务目录内就转换成相对路径播放。"""
        self._write("content_assets/asset_01.webp", b"RIFF0000WEBPVP8 ")
        live = self._write("content_assets/live_01.mp4", b"live-video")
        self._write_manifest([self._image_item(
            "content_assets/asset_01.webp", motion="live", live_video_path=live)])

        item = main.list_content_assets(self.vid)["items"][0]
        self.assertEqual(item["live_video_path"], "content_assets/live_01.mp4")
        response = main.get_content_asset_motion(self.vid, 1)
        self.assertEqual(response.path, os.path.realpath(live))
        self.assertEqual(response.media_type, "video/mp4")

    def test_motion_asset_rejects_paths_outside_task_dir(self):
        self._write("content_assets/asset_01.webp", b"RIFF0000WEBPVP8 ")
        outside = os.path.join(self.temp.name, "outside.mp4")
        with open(outside, "wb") as file:
            file.write(b"outside")
        for live_path in ("../outside.mp4", outside):
            with self.subTest(live_path=live_path):
                self._write_manifest([self._image_item(
                    "content_assets/asset_01.webp", motion="live",
                    live_video_path=live_path)])
                with self.assertRaises(main.HTTPException) as caught:
                    main.get_content_asset_motion(self.vid, 1)
                self.assertEqual(caught.exception.status_code, 404)

    def test_manifest_description_surfaces_on_timeline(self):
        """简介可以随清单落盘：videos 为空时 timeline 仍能透出。"""
        self._write("content_assets/asset_01.webp", b"RIFF0000WEBPVP8 ")
        payload = {"kind": "image", "description": "清单里的作品简介",
                   "items": [self._image_item("content_assets/asset_01.webp")]}
        with open(content_assets.manifest_file(self.workdir), "w",
                  encoding="utf-8") as file:
            json.dump(payload, file, ensure_ascii=False)

        self.assertEqual(db.get_timeline(self.vid)["description"], "清单里的作品简介")
        self.assertIsNone(main.timeline(self.vid)["video"]["description"])
        db.update(self.vid, description="任务表里的简介")
        self.assertEqual(db.get_timeline(self.vid)["description"], "任务表里的简介")
        self.assertEqual(main.timeline(self.vid)["video"]["description"], "任务表里的简介")

    def test_motion_asset_requires_live_resource_and_valid_index(self):
        self._write("content_assets/asset_01.webp", b"RIFF0000WEBPVP8 ")
        self._write_manifest([self._image_item("content_assets/asset_01.webp")])
        for index in (0, 1, 2):
            with self.subTest(index=index):
                with self.assertRaises(main.HTTPException) as caught:
                    main.get_content_asset_motion(self.vid, index)
                self.assertEqual(caught.exception.status_code, 404)


class DouyinManifestWriteTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-manifest-write-")
        self.addCleanup(self.temp.cleanup)
        self.workdir = self.temp.name

    def test_downloaded_video_path_and_audio_are_bound_to_manifest(self):
        merged = os.path.join(self.workdir, "source.mp4")
        with open(merged, "wb") as file:
            file.write(b"video")
        data = {"content_manifest": {
            "kind": "mixed", "items": [
                {"kind": "image", "path": "content_assets/image.png",
                 "source_url": "https://example.com/image.png"},
                {"kind": "video", "source_url": "https://example.com/video.mp4"},
            ]}}
        video = {"path": merged, "url": "https://example.com/video.mp4",
                 "kinds": {"video", "audio"}}
        pipeline._write_douyin_manifest(self.workdir, data, video=video,
                                        audio={"path": "audio.m4a"})
        loaded = content_assets.load_manifest(self.workdir)
        self.assertEqual(loaded["kind"], "mixed")
        self.assertEqual(loaded["main_video_path"], "source.mp4")
        video_item = next(item for item in loaded["items"] if item["kind"] == "video")
        self.assertEqual(video_item["path"], "source.mp4")
        self.assertTrue(video_item["has_audio"])

    def test_image_only_download_returns_real_saved_image(self):
        target = "https://www.douyin.com/user/self?modal_id=7693883347701783409"
        image = os.path.join(self.workdir, "image.jpg")
        with open(image, "wb") as file:
            file.write(b"image")
        data = {"input": target, "final_url": target,
                "target_video_id": "7693883347701783409", "hits": [],
                "content_manifest": {"kind": "image", "items": [
                    {"kind": "image", "path": "image.jpg",
                     "page_video_id": "7693883347701783409",
                     "source_url": "https://example.com/image.jpg"},
                ]}}
        with open(os.path.join(self.workdir, "media_urls.json"), "w",
                  encoding="utf-8") as file:
            json.dump(data, file)
        def fake_run(*_args, **_kwargs):
            with open(os.path.join(self.workdir, "media_urls.json"), "w",
                      encoding="utf-8") as file:
                json.dump(data, file)
            return subprocess.CompletedProcess([], 0, "", "")

        with mock.patch.object(pipeline, "run", side_effect=fake_run):
            result = pipeline.download_douyin(target, self.workdir, {"download": {}})
        self.assertEqual(result, os.path.realpath(image))
        loaded = content_assets.load_manifest(self.workdir)
        self.assertEqual(loaded["kind"], "image")
        self.assertEqual(loaded["main_video_path"], "")


if __name__ == "__main__":
    unittest.main()
