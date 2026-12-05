# -*- coding: utf-8 -*-
"""图片 + 视频混合内容回归：清单接入、静态图片 OCR/视觉、来源字段与引用。

全部离线：外部进程、OCR/视觉模型、ASR 与总结调用一律以 mock 替代；
不启动 ffmpeg、不联网、不写生产数据库。
"""
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import content_assets
import control
import db
import events
import llm_summary
import ocr_frames
import pipeline


class _PipelineBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-mixed-")
        self.addCleanup(self.temp.cleanup)
        self.old_db = db.DB_PATH
        self.old_base = pipeline.BASE
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        pipeline.BASE = self.temp.name
        with control._lock:
            control._flags.clear()
            control._prev_status.clear()
        self.addCleanup(self._restore)
        db.init()
        db.save_settings({"web_search": False, "asr_enabled": True,
                          "ocr_enabled": True, "vision_enabled": True,
                          "diarization_enabled": False,
                          "auto_summarize_enabled": False})
        self.cfg = {
            "download": {}, "paths": {"models": self.temp.name},
            "ocr": {"enabled": True}, "vision": {"enabled": True},
            "diarization": {"enabled": False},
        }

    def _restore(self):
        control.forget(getattr(self, "vid", ""))
        events.forget(getattr(self, "vid", ""))
        db.DB_PATH = self.old_db
        pipeline.BASE = self.old_base

    def _video(self, source):
        self.vid = db.create_video(source, "local")
        self.workdir = os.path.join(self.temp.name, "work", self.vid)
        os.makedirs(self.workdir, exist_ok=True)
        db.update(self.vid, workdir=self.workdir, title="混合素材测试")
        return self.vid

    def _write(self, name, payload=b"fake"):
        path = os.path.join(self.workdir, name)
        with open(path, "wb") as file:
            file.write(payload)
        return path

    def _manifest(self, items, kind):
        manifest = content_assets.write_manifest(
            self.workdir, {"kind": kind, "items": items}, kind=kind)
        path = content_assets.manifest_file(self.workdir)
        db.update(self.vid, manifest_path=path)
        return manifest, path

    def _raw_manifest(self, items, kind, description=None):
        """按 douyin_grab 的清单契约直接写 JSON：动态图片附属字段要原样落盘。"""
        payload = {"kind": kind, "main_video_path": "", "items": items}
        if description is not None:
            payload["description"] = description
        path = content_assets.manifest_file(self.workdir)
        with open(path, "w", encoding="utf-8") as file:
            json.dump(payload, file, ensure_ascii=False)
        db.update(self.vid, manifest_path=path)
        return path

    def _ensure_description_column(self):
        """db.update(description=...) 的列由存储层提供；旧夹具按契约补列。"""
        with db.conn() as conn:
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(videos)")}
            if "description" not in cols:
                conn.execute("ALTER TABLE videos ADD COLUMN description TEXT")

    def _common_patches(self):
        return [
            mock.patch.object(pipeline, "load_config", return_value=self.cfg),
            mock.patch.object(pipeline, "_auto_summary"),
            mock.patch.object(pipeline.metadata, "cover_from_video", return_value=None),
            mock.patch.object(pipeline.asr_config, "resolve",
                              return_value={"backend": "local", "doubao": {}}),
            mock.patch.object(pipeline, "speaker_names"),
        ]

    def _run(self, patches):
        mocks = {}
        for patch in patches:
            mocks[patch.attribute] = patch.start()
            self.addCleanup(patch.stop)
        pipeline.process(self.vid)
        return mocks


class MixedContentPipelineTest(_PipelineBase):
    def setUp(self):
        super().setUp()
        self._video("local://mixed-" + self.id())
        self.video_path = self._write("video.mp4", b"video")
        self.img1 = self._write("img1.jpg", b"image-one")
        self.img2 = self._write("img2.jpg", b"image-two")
        self._manifest([
            {"id": "video-1", "kind": "video", "path": "video.mp4",
             "order": 1, "duration": 60, "has_audio": True},
            {"id": "image-1", "kind": "image", "path": "img1.jpg", "order": 2},
            {"id": "image-2", "kind": "image", "path": "img2.jpg", "order": 3},
        ], "mixed")

    def _ocr_result(self, video_path, frames_dir, conf, should_stop=None,
                    sampled=None, **kwargs):
        name = os.path.basename(video_path)
        if name == "video.mp4":
            return {"status": "ok", "error": None, "blocks": [
                {"start": 12.0, "end": 17.0, "text": "视频画面文字",
                 "lines": [{"text": "视频画面文字", "score": 0.9}],
                 "frame_path": os.path.join(frames_dir, "f_00001.jpg")}]}
        text = {"img1.jpg": "第一张图片文字", "img2.jpg": "第二张图片文字"}[name]
        return {"status": "ok", "error": None, "blocks": [
            {"start": 0.0, "end": 0.0, "text": text,
             "lines": [{"text": text, "score": 0.9}],
             "frame_path": video_path}]}

    def _vision_result(self, sampled, conf, should_stop=None, **kwargs):
        path = sampled[0][0][2]
        name = os.path.basename(path)
        if name == "f_00001.jpg":
            return {"status": "ok", "error": None, "blocks": [
                {"start": 0.0, "end": 5.0, "text": "视频画面语义",
                 "verbatim": "视频画面文字", "frame": name, "model": "test"}]}
        text = {"img1.jpg": "第一张图片语义", "img2.jpg": "第二张图片语义"}[name]
        return {"status": "ok", "error": None, "blocks": [
            {"start": 0.0, "end": 0.0, "text": text, "verbatim": "",
             "frame": name, "model": "test"}]}

    def _transcribe(self, *args, on_segment=None, **kwargs):
        segment = {"start": 0.0, "end": 1.0, "text": "视频语音"}
        if on_segment:
            on_segment(dict(segment), 0)
        return {"backend": "local", "segments": [segment]}

    def _patches(self):
        frames = [(1, 0.0, os.path.join(self.workdir, "frames", "f_00001.jpg"))]
        return self._common_patches() + [
            mock.patch.object(pipeline, "download"),
            mock.patch.object(pipeline, "probe_duration", return_value=60.0),
            mock.patch.object(pipeline, "probe_streams",
                              return_value=[{"codec_type": "video"},
                                            {"codec_type": "audio"}]),
            mock.patch.object(pipeline, "extract_audio", return_value="audio.wav"),
            mock.patch.object(pipeline.ocr_frames, "sample_frames",
                              return_value=(frames, 5.0, 60.0)),
            mock.patch.object(pipeline, "transcribe", side_effect=self._transcribe),
            mock.patch.object(pipeline.ocr_frames, "run_ocr",
                              side_effect=self._ocr_result),
            mock.patch.object(pipeline.vision_understanding, "run_vision",
                              side_effect=self._vision_result),
        ]

    def test_mixed_manifest_merges_video_and_image_sources(self):
        db.update(self.vid, asr_enabled=1, ocr_enabled=1,
                  vision_enabled=1, diarization_enabled=0, options_customized=1)
        patches = self._patches()
        mocks = self._run(patches)

        mocks["download"].assert_not_called()
        row = db.get(self.vid)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["content_kind"], "mixed")
        self.assertEqual(row["video_path"], self.video_path)
        self.assertTrue(row["manifest_path"])
        self.assertEqual(row["ocr_status"], "ok")
        self.assertEqual(row["vision_status"], "ok")

        timeline = db.get_timeline(self.vid)
        self.assertEqual([s["text"] for s in timeline["segments"]], ["视频语音"])
        self.assertEqual(len(timeline["assets"]), 2)
        self.assertEqual([a["index"] for a in timeline["assets"]], [1, 2])
        self.assertEqual(timeline["assets"][0]["url"],
                         f"/api/videos/{self.vid}/assets/1")

        ocr = timeline["ocr"]
        video = [b for b in ocr if b["source_kind"] == "video"]
        images = [b for b in ocr if b["source_kind"] == "image"]
        self.assertEqual(len(video), 1)
        self.assertEqual(video[0]["source_label"], "视频1")
        self.assertEqual([(b["source_ref"], b["source_label"], b["display_order"])
                          for b in images],
                         [("image-1", "图1", 2), ("image-2", "图2", 3)])
        self.assertEqual([(b["start"], b["end"]) for b in images],
                         [(None, None), (None, None)],
                         "静态图片不得沿用抽帧间隔或伪造视频时间")
        self.assertEqual([b["image_index"] for b in images], [1, 2])
        self.assertEqual([b["text"] for b in images],
                         ["第一张图片文字", "第二张图片文字"])

        visual = timeline["visual"]
        self.assertEqual(sorted(b["source_label"] for b in visual),
                         ["图1", "图2", "视频1"])
        self.assertEqual([b["image_index"] for b in visual
                          if b["source_kind"] == "image"], [1, 2])
        db.save_summary(self.vid, {"status": "done", "overview": "混合总结",
                                   "entities": [], "tools": []})
        summary = db.get_summary(self.vid)
        self.assertEqual(summary["content_kind"], "mixed")
        self.assertEqual(summary["manifest_path"], row["manifest_path"])

    def test_summary_prompt_and_citations_use_image_labels(self):
        db.update(self.vid, asr_enabled=1, ocr_enabled=1,
                  vision_enabled=1, diarization_enabled=0, options_customized=1)
        self._run(self._patches())
        timeline = db.get_timeline(self.vid)

        prompt, _ = llm_summary._build_prompt(self.vid)
        self.assertIn("[图1]", prompt)
        self.assertIn("[图2]", prompt)
        self.assertIn("第一张图片文字", prompt)
        self.assertIn("视频画面文字", prompt)
        self.assertIn("[图N]", llm_summary.SYSTEM_PROMPT)
        self.assertIn("[图N]", llm_summary.QA_SYSTEM_PROMPT)

        citations = llm_summary.parse_video_citations(
            "图片见 [图2]，视频见 [00:12]。", timeline=timeline)
        self.assertEqual(citations[0], {
            "label": "图2", "kind": "image",
            "asset_id": "image-2", "source_ref": "image-2"})
        self.assertEqual(citations[1], {"label": "00:12", "t": 12})

        captured = []

        def fake_llm(messages, timeout=180, json_mode=True):
            captured.append(messages)
            return "图片见 [图1]，视频见 [00:12]", "mock", "test"

        with mock.patch.object(llm_summary, "_call_llm", side_effect=fake_llm):
            result = llm_summary.ask_video(self.vid, "图里是什么？")
        self.assertEqual(result["citations"][0]["source_ref"], "image-1")
        self.assertEqual(result["citations"][0]["kind"], "image")
        self.assertEqual(result["citations"][1], {"label": "00:12", "t": 12})
        context = captured[0][1]["content"]
        self.assertIn("[图1]", context)
        self.assertNotIn("[00:00] 画面文字：第一张", context)
        saved = db.list_qa_messages(self.vid)
        self.assertEqual(saved[-1]["citations"], result["citations"])

    def test_input_digest_tracks_image_source_fields(self):
        db.update(self.vid, asr_enabled=0, ocr_enabled=1,
                  vision_enabled=0, diarization_enabled=0, options_customized=1)
        self._run(self._patches())
        timeline = db.get_timeline(self.vid)
        base = llm_summary.input_digest(timeline)

        changed = json.loads(json.dumps(timeline, ensure_ascii=False))
        for block in changed["ocr"]:
            if block["source_kind"] == "image":
                block["source_label"] = "图9"
                break
        self.assertNotEqual(base, llm_summary.input_digest(changed))

        reordered = json.loads(json.dumps(timeline, ensure_ascii=False))
        for block in reordered["ocr"]:
            if block["source_kind"] == "image":
                block["display_order"] = 99
                break
        self.assertNotEqual(base, llm_summary.input_digest(reordered))


class UnboundManifestDownloadTest(_PipelineBase):
    """真实下载产物不能被未绑定清单（有素材声明、无本地文件）覆盖成空。"""

    def setUp(self):
        super().setUp()
        self._video("https://example.com/video/" + self.id())
        self.video_path = self._write("source.mp4", b"downloaded-video")
        self.img = self._write("img1.jpg", b"image")
        db.update(self.vid, platform="generic", asr_enabled=1, ocr_enabled=0,
                  vision_enabled=0, diarization_enabled=0, options_customized=1)

    def _write_unbound_manifest(self):
        path = content_assets.manifest_file(self.workdir)
        payload = {
            "kind": "mixed", "main_video_path": "",
            "items": [
                {"id": "image-1", "kind": "image", "path": "img1.jpg", "order": 1},
                {"id": "video-1", "kind": "video", "order": 2,
                 "source_url": "https://cdn.example.com/real.mp4", "has_audio": True},
            ],
        }
        with open(path, "w", encoding="utf-8") as file:
            json.dump(payload, file, ensure_ascii=False)
        return path

    def _transcribe(self, *args, on_segment=None, **kwargs):
        segment = {"start": 0.0, "end": 1.0, "text": "下载视频语音"}
        if on_segment:
            on_segment(dict(segment), 0)
        return {"backend": "local", "segments": [segment]}

    def _patches(self, download):
        return self._common_patches() + [
            mock.patch.object(pipeline, "download", side_effect=download),
            mock.patch.object(pipeline, "probe_duration", return_value=60.0),
            mock.patch.object(pipeline, "probe_streams",
                              return_value=[{"codec_type": "video"},
                                            {"codec_type": "audio"}]),
            mock.patch.object(pipeline, "extract_audio",
                              return_value=os.path.join(self.workdir, "audio.wav")),
            mock.patch.object(pipeline, "transcribe", side_effect=self._transcribe),
            mock.patch.object(pipeline, "_cover_from_image", return_value=None),
        ]

    def test_download_discovered_unbound_manifest_keeps_downloaded_video(self):
        def fake_download(url, workdir, cfg, checkpoint=None, vid=None):
            self._write_unbound_manifest()
            return self.video_path, "generic"

        mocks = self._run(self._patches(fake_download))

        row = db.get(self.vid)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["video_path"], self.video_path,
                         "清单没有有效主视频时，必须保留下载得到的真实视频")
        mocks["transcribe"].assert_called_once()

    def test_resume_keeps_existing_download_when_manifest_is_unbound(self):
        db.update(self.vid, video_path=self.video_path)
        self._write_unbound_manifest()

        mocks = self._run(self._patches(
            AssertionError("已有下载产物时不应重新下载")))

        row = db.get(self.vid)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["video_path"], self.video_path,
                         "恢复已有下载路径时不能被未绑定清单清空")
        mocks["transcribe"].assert_called_once()


class PureImagePipelineTest(_PipelineBase):
    def setUp(self):
        super().setUp()
        self._video("local://images-" + self.id())
        self.img1 = self._write("img1.jpg", b"image-one")
        self.img2 = self._write("img2.jpg", b"image-two")
        self._manifest([
            {"id": "image-1", "kind": "image", "path": "img1.jpg", "order": 1},
            {"id": "image-2", "kind": "image", "path": "img2.jpg", "order": 2},
        ], "image")

    def test_pure_images_skip_asr_and_frames_and_mark_image_mode(self):
        db.update(self.vid, asr_enabled=1, ocr_enabled=1,
                  vision_enabled=1, diarization_enabled=0, options_customized=1)

        def run_ocr(path, frames_dir, conf, should_stop=None, sampled=None, **kw):
            name = os.path.basename(path)
            text = {"img1.jpg": "图片一文字", "img2.jpg": "图片二文字"}[name]
            return {"status": "ok", "error": None, "blocks": [
                {"start": 0.0, "end": 0.0, "text": text,
                 "lines": [{"text": text, "score": 0.9}],
                 "frame_path": path}]}

        def run_vision(sampled, conf, should_stop=None, **kw):
            name = os.path.basename(sampled[0][0][2])
            text = {"img1.jpg": "图片一语义", "img2.jpg": "图片二语义"}[name]
            return {"status": "ok", "error": None, "blocks": [
                {"start": 0.0, "end": 0.0, "text": text, "verbatim": "",
                 "frame": name, "model": "test"}]}

        patches = self._common_patches() + [
            mock.patch.object(pipeline, "download"),
            mock.patch.object(pipeline, "probe_duration"),
            mock.patch.object(pipeline, "extract_audio"),
            mock.patch.object(pipeline.ocr_frames, "sample_frames"),
            mock.patch.object(pipeline, "transcribe"),
            mock.patch.object(pipeline.ocr_frames, "run_ocr", side_effect=run_ocr),
            mock.patch.object(pipeline.vision_understanding, "run_vision",
                              side_effect=run_vision),
        ]
        mocks = self._run(patches)

        mocks["download"].assert_not_called()
        mocks["probe_duration"].assert_not_called()
        mocks["extract_audio"].assert_not_called()
        mocks["sample_frames"].assert_not_called()
        mocks["transcribe"].assert_not_called()

        row = db.get(self.vid)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["content_kind"], "image")
        self.assertIsNone(row["video_path"])
        self.assertTrue(row["cover_path"])
        self.assertTrue(os.path.isfile(os.path.join(self.temp.name, row["cover_path"])))
        self.assertEqual(row["ocr_status"], "ok")
        self.assertEqual(row["vision_status"], "ok")

        timeline = db.get_timeline(self.vid)
        self.assertEqual(timeline["segments"], [])
        self.assertEqual(timeline["content_kind"], "image")
        self.assertIsNone(timeline["main_video_path"])
        self.assertEqual(len(timeline["assets"]), 2)
        self.assertEqual([(b["source_label"], b["text"]) for b in timeline["ocr"]],
                         [("图1", "图片一文字"), ("图2", "图片二文字")])
        self.assertEqual([(b["source_label"], b["text"]) for b in timeline["visual"]],
                         [("图1", "图片一语义"), ("图2", "图片二语义")])
        self.assertTrue(all(b["start"] is None and b["end"] is None
                            for b in timeline["ocr"] + timeline["visual"]))

        timings = json.loads(row["stage_timings"])
        for absent in ("frames", "extract_audio", "asr"):
            self.assertNotIn(absent, timings)


class LiveImagePipelineTest(_PipelineBase):
    """实况图片：附属片段只用于画面抽样与自身音频转写，绝不成为主视频或主时长。"""

    def setUp(self):
        super().setUp()
        self._video("local://live-images-" + self.id())
        self.img1 = self._write("img1.jpg", b"image-one")
        self.img2 = self._write("img2.jpg", b"image-two")
        self.clip = self._write("live1.mp4", b"live-clip")
        self._raw_manifest([
            {"id": "image-1", "kind": "image", "path": "img1.jpg", "order": 1,
             "label": "动图1",
             "motion": "live", "duration": 2.4, "has_audio": True,
             "live_video_path": "live1.mp4",
             "live_video_url": "https://v3.douyinvod.com/live-1"},
            {"id": "image-2", "kind": "image", "path": "img2.jpg", "order": 2,
             "label": "图2", "motion": "still"},
        ], "image")
        db.update(self.vid, asr_enabled=1, ocr_enabled=1, vision_enabled=1,
                  diarization_enabled=0, options_customized=1)

    def _patches(self):
        self.sampled_calls = []
        frames = [(1, 0.0, os.path.join(self.workdir, "frames", "m_00001.jpg")),
                  (2, 1.0, os.path.join(self.workdir, "frames", "m_00002.jpg")),
                  (3, 2.0, os.path.join(self.workdir, "frames", "m_00003.jpg"))]

        def sample_frames(path, out_dir, **kwargs):
            self.sampled_calls.append((path, kwargs))
            return frames, 0.5, 2.4

        def run_ocr(path, frames_dir, conf, should_stop=None, sampled=None, **kw):
            text = {"img1.jpg": "实况文字", "img2.jpg": "第二张图片文字"}[
                os.path.basename(path)]
            return {"status": "ok", "error": None, "blocks": [
                {"start": 0.0, "end": 0.0, "text": text,
                 "lines": [{"text": text, "score": 0.9}],
                 "frame_path": path}]}

        self.vision_sampled = []

        def run_vision(sampled, conf, should_stop=None, **kw):
            self.vision_sampled.append(sampled[0])
            text = "实况语义" if len(self.vision_sampled) == 1 else "第二张图片语义"
            return {"status": "ok", "error": None, "blocks": [
                {"start": 0.0, "end": 1.0, "text": text, "verbatim": "",
                 "frame": os.path.basename(sampled[0][0][2]), "model": "test"}]}

        return self._common_patches() + [
            mock.patch.object(pipeline, "download"),
            mock.patch.object(pipeline, "probe_duration"),
            mock.patch.object(pipeline, "extract_audio"),
            mock.patch.object(pipeline, "transcribe"),
            mock.patch.object(pipeline.ocr_frames, "sample_frames",
                              side_effect=sample_frames),
            mock.patch.object(pipeline.ocr_frames, "run_ocr", side_effect=run_ocr),
            mock.patch.object(pipeline.vision_understanding, "run_vision",
                              side_effect=run_vision),
        ]

    def test_live_clip_is_sampled_for_visuals_but_never_becomes_main_video(self):
        mocks = self._run(self._patches())

        mocks["download"].assert_not_called()
        mocks["probe_duration"].assert_not_called()
        mocks["extract_audio"].assert_called_once()
        self.assertEqual(os.path.abspath(mocks["extract_audio"].call_args.args[0]),
                         os.path.abspath(self.clip),
                         "有音轨实况提取的是附属片段自身的音频，而不是主视频")
        mocks["transcribe"].assert_called_once()
        self.assertEqual(mocks["transcribe"].call_args.args[0],
                         mocks["extract_audio"].return_value)

        self.assertEqual(len(self.sampled_calls), 1,
                         "只有实况图片有附属片段，静态图片不得抽帧")
        sampled_path, kwargs = self.sampled_calls[0]
        self.assertEqual(os.path.abspath(sampled_path), os.path.abspath(self.clip))
        self.assertLessEqual(kwargs.get("max_frames", 99), 4,
                             "实况抽样只要少量代表帧，不能按长视频扩帧")
        self.assertTrue(callable(kwargs.get("should_stop")))

        row = db.get(self.vid)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["content_kind"], "image")
        self.assertIsNone(row["video_path"])
        self.assertEqual(row["duration"], 0)
        self.assertEqual(row["ocr_status"], "ok")
        self.assertEqual(row["vision_status"], "ok")

        timeline = db.get_timeline(self.vid)
        self.assertEqual(timeline["segments"], [])
        self.assertEqual(len(timeline["assets"]), 2,
                         "实况片段不是独立素材，素材表仍只有两张图片")
        self.assertEqual([b["source_label"] for b in timeline["ocr"]],
                         ["动图1", "图1"],
                         "动图/实况的 source_label 必须沿用 manifest 的 动图N")
        self.assertEqual([b["source_ref"] for b in timeline["ocr"]],
                         ["image-1", "image-2"])
        self.assertEqual([b["display_order"] for b in timeline["ocr"]], [1, 2])
        self.assertEqual([b["text"] for b in timeline["ocr"]],
                         ["实况文字", "第二张图片文字"])
        self.assertEqual([b["source_label"] for b in timeline["visual"]],
                         ["动图1", "图1"])
        self.assertEqual([b["display_order"] for b in timeline["visual"]], [1, 2])
        self.assertFalse([b for b in timeline["ocr"] + timeline["visual"]
                          if "·实况" in b["source_label"]],
                         "不再生成「图N·实况」这类拼接标签")
        self.assertTrue(all(b["start"] is None and b["end"] is None
                            for b in timeline["ocr"] + timeline["visual"]),
                        "实况片段的时间戳不得冒充图片时间轴")
        self.assertEqual([len(sampled) for sampled in self.vision_sampled], [3, 1],
                         "实况图片用多帧，静态图片仍用首帧")

    def test_live_image_without_clip_falls_back_to_still_frame(self):
        self._raw_manifest([
            {"id": "image-1", "kind": "image", "path": "img1.jpg", "order": 1,
             "label": "动图1", "motion": "live", "duration": 2.4, "has_audio": True,
             "live_video_path": "missing-live.mp4"},
            {"id": "image-2", "kind": "image", "path": "img2.jpg", "order": 2,
             "label": "图2", "motion": "still"},
        ], "image")
        mocks = self._run(self._patches())

        mocks["extract_audio"].assert_not_called()
        mocks["transcribe"].assert_not_called()
        self.assertEqual(self.sampled_calls, [],
                         "实况片段未落盘时不得为静态图伪造抽帧")
        row = db.get(self.vid)
        self.assertEqual(row["status"], "done")
        timeline = db.get_timeline(self.vid)
        self.assertEqual([b["source_label"] for b in timeline["ocr"]],
                         ["动图1", "图1"],
                         "抽样回退不改写 manifest 的动态图片标签")
        self.assertEqual([len(sampled) for sampled in self.vision_sampled], [1, 1])

    def test_mixed_video_keeps_main_duration_and_asr(self):
        video = self._write("video.mp4", b"video")
        self._raw_manifest([
            {"id": "video-1", "kind": "video", "path": "video.mp4", "order": 1,
             "duration": 60, "has_audio": True},
            {"id": "image-1", "kind": "image", "path": "img1.jpg", "order": 2,
             "label": "动图1", "motion": "live", "duration": 2.4, "has_audio": True,
             "live_video_path": "live1.mp4"},
        ], "mixed")
        frames = [(1, 0.0, "f_00001.jpg"), (2, 5.0, "f_00002.jpg")]

        def sample_frames(path, out_dir, **kwargs):
            self.sampled_calls = getattr(self, "sampled_calls", [])
            self.sampled_calls.append(path)
            return frames, 5.0, 60.0 if os.path.basename(path) == "video.mp4" else 2.4

        def run_ocr(path, frames_dir, conf, should_stop=None, sampled=None, **kw):
            name = os.path.basename(path)
            text = "视频文字" if name == "video.mp4" else "实况文字"
            return {"status": "ok", "error": None, "blocks": [
                {"start": 0.0, "end": 0.0, "text": text,
                 "lines": [{"text": text, "score": 0.9}]}]}

        def run_vision(sampled, conf, should_stop=None, **kw):
            sampled_frames = sampled[0]
            text = "视频语义" if len(sampled_frames) == 2 else "实况语义"
            return {"status": "ok", "error": None, "blocks": [
                {"start": 0.0, "end": 0.0, "text": text, "verbatim": "",
                 "frame": os.path.basename(sampled_frames[0][2]), "model": "test"}]}

        patches = self._common_patches() + [
            mock.patch.object(pipeline, "download"),
            mock.patch.object(pipeline, "probe_duration", return_value=60.0),
            mock.patch.object(pipeline, "probe_streams",
                              return_value=[{"codec_type": "video"},
                                            {"codec_type": "audio"}]),
            mock.patch.object(pipeline, "extract_audio", return_value="audio.wav"),
            mock.patch.object(pipeline, "transcribe", side_effect=self._transcribe),
            mock.patch.object(pipeline.ocr_frames, "sample_frames",
                              side_effect=sample_frames),
            mock.patch.object(pipeline.ocr_frames, "run_ocr", side_effect=run_ocr),
            mock.patch.object(pipeline.vision_understanding, "run_vision",
                              side_effect=run_vision),
        ]
        calls = []
        real_append = db.append_segment

        def append(vid, seg, idx, **kwargs):
            calls.append({"idx": idx, "kwargs": dict(kwargs)})
            return real_append(vid, seg, idx)

        patches.append(mock.patch.object(pipeline.db, "append_segment",
                                         side_effect=append))
        mocks = self._run(patches)
        self.assertEqual(len(mocks["extract_audio"].call_args_list), 2,
                         "主视频与有音轨实况各抽一次音频")
        self.assertEqual(os.path.abspath(mocks["extract_audio"].call_args_list[0].args[0]),
                         os.path.abspath(video))
        self.assertEqual(os.path.abspath(mocks["extract_audio"].call_args_list[1].args[0]),
                         os.path.abspath(os.path.join(self.workdir, "live1.mp4")))
        self.assertEqual([(call["idx"], call["kwargs"]) for call in calls],
                         [(0, {}),
                          (1, {"source_kind": "image", "source_ref": "image-1",
                               "source_label": "动图1", "display_order": 2})],
                         "主视频字幕来源为空，实况字幕 idx 全局顺延")

        row = db.get(self.vid)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["content_kind"], "mixed")
        self.assertEqual(row["video_path"], video)
        self.assertEqual(row["duration"], 60.0,
                         "实况片段时长不得覆盖主视频时长")
        timeline = db.get_timeline(self.vid)
        self.assertEqual([s["text"] for s in timeline["segments"]],
                         ["视频语音", "视频语音"])
        self.assertEqual([(s["source_kind"], s["source_ref"], s["source_label"],
                           s["display_order"]) for s in timeline["segments"]],
                         [(None, None, None, None),
                          ("image", "image-1", "动图1", 2)],
                         "主视频字幕来源为空，动态字幕归属动图素材")
        by_kind = {b["source_kind"]: b for b in timeline["ocr"]}
        self.assertEqual(by_kind["video"]["source_label"], "视频1")
        self.assertEqual(by_kind["image"]["source_label"], "动图1")
        self.assertIsNone(by_kind["image"]["start"])

    def _transcribe(self, *args, on_segment=None, **kwargs):
        segment = {"start": 0.0, "end": 1.0, "text": "视频语音"}
        if on_segment:
            on_segment(dict(segment), 0)
        return {"backend": "local", "segments": [segment]}


class AnimationImagePipelineTest(_PipelineBase):
    """动画图片：抽少量代表帧做 OCR/视觉，来源是 manifest 的 动图N，无视频时间轴。"""

    def setUp(self):
        super().setUp()
        self._video("local://animation-" + self.id())
        self.gif = self._write("anim.webp", b"animation")
        self._raw_manifest([
            {"id": "image-1", "kind": "image", "path": "anim.webp", "order": 1,
             "label": "动图1", "motion": "animation"},
        ], "image")
        db.update(self.vid, asr_enabled=1, ocr_enabled=1, vision_enabled=1,
                  diarization_enabled=0, options_customized=1)

    def test_animation_image_uses_several_representative_frames(self):
        calls = []
        frames = [(1, 0.0, os.path.join(self.workdir, "frames", "a_00001.jpg")),
                  (2, 0.5, os.path.join(self.workdir, "frames", "a_00002.jpg"))]

        def sample_frames(path, out_dir, **kwargs):
            calls.append((path, kwargs))
            return frames, 0.5, 1.0

        def run_ocr(path, frames_dir, conf, should_stop=None, sampled=None, **kw):
            self.assertEqual(sampled[0], frames)
            return {"status": "ok", "error": None, "blocks": [
                {"start": 0.0, "end": 0.0, "text": "动图文字",
                 "lines": [{"text": "动图文字", "score": 0.9}]}]}

        def run_vision(sampled, conf, should_stop=None, **kw):
            self.assertEqual(sampled[0], frames)
            return {"status": "ok", "error": None, "blocks": [
                {"start": 0.0, "end": 1.0, "text": "动图语义", "verbatim": "",
                 "frame": os.path.basename(sampled[0][0][2]), "model": "test"}]}

        patches = self._common_patches() + [
            mock.patch.object(pipeline, "download"),
            mock.patch.object(pipeline, "probe_duration"),
            mock.patch.object(pipeline, "extract_audio"),
            mock.patch.object(pipeline, "transcribe"),
            mock.patch.object(pipeline.ocr_frames, "sample_frames",
                              side_effect=sample_frames),
            mock.patch.object(pipeline.ocr_frames, "run_ocr", side_effect=run_ocr),
            mock.patch.object(pipeline.vision_understanding, "run_vision",
                              side_effect=run_vision),
        ]
        mocks = self._run(patches)
        mocks["transcribe"].assert_not_called()
        mocks["extract_audio"].assert_not_called()

        self.assertEqual(len(calls), 1)
        self.assertEqual(os.path.abspath(calls[0][0]), os.path.abspath(self.gif))
        self.assertLessEqual(calls[0][1].get("max_frames", 99), 4)

        row = db.get(self.vid)
        self.assertEqual(row["content_kind"], "image")
        self.assertIsNone(row["video_path"])
        timeline = db.get_timeline(self.vid)
        self.assertEqual([(b["source_label"], b["text"]) for b in timeline["ocr"]],
                         [("动图1", "动图文字")])
        self.assertEqual([(b["source_label"], b["text"]) for b in timeline["visual"]],
                         [("动图1", "动图语义")])
        self.assertTrue(all(b["start"] is None and b["end"] is None
                            for b in timeline["ocr"] + timeline["visual"]))


class MotionLabelContractTest(_PipelineBase):
    """动图/实况按自身顺序叫 动图N：静态仍是 图N，id/index/order 保持原位。"""

    def setUp(self):
        super().setUp()
        self._video("local://motion-labels-" + self.id())
        for name in ("img1.jpg", "img2.jpg", "img3.jpg", "anim2.webp"):
            self._write(name, b"image")
        self._write("live1.mp4", b"live-clip")
        self._raw_manifest([
            {"id": "image-1", "kind": "image", "path": "img1.jpg", "order": 1,
             "label": "图1", "motion": "still"},
            {"id": "image-2", "kind": "image", "path": "img2.jpg", "order": 2,
             "label": "动图1", "motion": "live", "duration": 2.0, "has_audio": True,
             "live_video_path": "live1.mp4"},
            {"id": "image-3", "kind": "image", "path": "img3.jpg", "order": 3,
             "label": "图2", "motion": "still"},
            {"id": "image-4", "kind": "image", "path": "anim2.webp", "order": 4,
             "label": "动图2", "motion": "animation"},
        ], "image")
        db.update(self.vid, asr_enabled=0, ocr_enabled=1, vision_enabled=1,
                  diarization_enabled=0, options_customized=1)

    def _patches(self):
        frames = [(1, 0.0, os.path.join(self.workdir, "frames", "m_00001.jpg")),
                  (2, 1.0, os.path.join(self.workdir, "frames", "m_00002.jpg"))]

        def sample_frames(path, out_dir, **kwargs):
            return frames, 0.0, 2.0

        texts = {"img1.jpg": "静态一", "img2.jpg": "动图一",
                 "img3.jpg": "静态二", "anim2.webp": "动图二"}
        vision_texts = ["静态一语义", "动图一语义", "静态二语义", "动图二语义"]

        def run_ocr(path, frames_dir, conf, should_stop=None, sampled=None, **kw):
            text = texts[os.path.basename(path)]
            return {"status": "ok", "error": None, "blocks": [
                {"start": 0.0, "end": 0.0, "text": text,
                 "lines": [{"text": text, "score": 0.9}]}]}

        def run_vision(sampled, conf, should_stop=None, **kw):
            return {"status": "ok", "error": None, "blocks": [
                {"start": 0.0, "end": 1.0, "text": vision_texts.pop(0),
                 "verbatim": "", "frame": os.path.basename(sampled[0][0][2]),
                 "model": "test"}]}

        return self._common_patches() + [
            mock.patch.object(pipeline, "download"),
            mock.patch.object(pipeline, "probe_duration"),
            mock.patch.object(pipeline, "extract_audio"),
            mock.patch.object(pipeline, "transcribe"),
            mock.patch.object(pipeline.ocr_frames, "sample_frames",
                              side_effect=sample_frames),
            mock.patch.object(pipeline.ocr_frames, "run_ocr", side_effect=run_ocr),
            mock.patch.object(pipeline.vision_understanding, "run_vision",
                              side_effect=run_vision),
        ]

    def test_dynamic_labels_use_own_order_and_keep_asset_refs(self):
        """image-2 是第二张图但第一张动图：标签为 动图1，id/order 不挪位。"""
        self._run(self._patches())

        row = db.get(self.vid)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["content_kind"], "image")
        timeline = db.get_timeline(self.vid)
        expected = [("图1", "image-1", 1), ("动图1", "image-2", 2),
                    ("图2", "image-3", 3), ("动图2", "image-4", 4)]
        self.assertEqual([(b["source_label"], b["source_ref"], b["display_order"])
                          for b in timeline["ocr"]], expected)
        self.assertEqual([(b["source_label"], b["source_ref"], b["display_order"])
                          for b in timeline["visual"]], expected)
        self.assertEqual([b["text"] for b in timeline["ocr"]],
                         ["静态一", "动图一", "静态二", "动图二"])
        self.assertEqual([b["image_index"] for b in timeline["ocr"]], [1, 2, 3, 4])
        self.assertTrue(all(b["start"] is None and b["end"] is None
                            for b in timeline["ocr"] + timeline["visual"]),
                        "图片时间戳仍为空，不伪造时间轴")
        self.assertFalse([b for b in timeline["ocr"] + timeline["visual"]
                          if "·实况" in b["source_label"]])
        assets = timeline["assets"]
        self.assertEqual([(a["index"], a["id"], a["label"]) for a in assets],
                         [(1, "image-1", "图1"), (2, "image-2", "动图1"),
                          (3, "image-3", "图2"), (4, "image-4", "动图2")],
                         "资产 index 与 id 保持原位置，旧引用可映射")


class ManifestDescriptionPipelineTest(_PipelineBase):
    """简介回填：清单带简介就落到任务，空简介不得清掉已有非空简介。"""

    def setUp(self):
        super().setUp()
        self._video("local://description-" + self.id())
        self.img = self._write("img1.jpg", b"image")
        self._ensure_description_column()
        db.update(self.vid, asr_enabled=0, ocr_enabled=0, vision_enabled=0,
                  diarization_enabled=0, options_customized=1)

    def _items(self):
        return [{"id": "image-1", "kind": "image", "path": "img1.jpg", "order": 1}]

    def _patches(self):
        return self._common_patches() + [
            mock.patch.object(pipeline, "download"),
            mock.patch.object(pipeline, "probe_duration"),
            mock.patch.object(pipeline, "extract_audio"),
            mock.patch.object(pipeline.ocr_frames, "sample_frames"),
            mock.patch.object(pipeline, "transcribe"),
        ]

    def test_manifest_description_is_backfilled_to_task(self):
        self._raw_manifest(self._items(), "image", description="抖音图文简介")
        self._run(self._patches())
        row = db.get(self.vid)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["description"], "抖音图文简介")

    def test_empty_manifest_description_keeps_existing_text(self):
        db.update(self.vid, description="已有简介")
        self._raw_manifest(self._items(), "image")
        self._run(self._patches())
        self.assertEqual(db.get(self.vid)["description"], "已有简介")

    def test_reprocessing_without_description_keeps_existing_text(self):
        self._raw_manifest(self._items(), "image", description="第一轮简介")
        self._run(self._patches())
        self.assertEqual(db.get(self.vid)["description"], "第一轮简介")
        db.update(self.vid, status="processing")
        self._raw_manifest(self._items(), "image")
        self._run(self._patches())
        row = db.get(self.vid)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["description"], "第一轮简介")


class ManifestFallbackTest(_PipelineBase):
    def test_manifest_images_are_used_for_audio_and_images_without_video(self):
        self._video("local://audio-images-" + self.id())
        self.audio = self._write("audio.m4a", b"audio")
        self.img = self._write("img1.jpg", b"image")
        self._manifest([
            {"id": "audio-1", "kind": "audio", "path": "audio.m4a",
             "order": 1, "duration": 30, "has_audio": True},
            {"id": "image-1", "kind": "image", "path": "img1.jpg", "order": 2},
        ], "mixed")
        db.update(self.vid, asr_enabled=1, ocr_enabled=1,
                  vision_enabled=1, diarization_enabled=0, options_customized=1)

        def transcribe(*args, on_segment=None, **kwargs):
            segment = {"start": 0.0, "end": 1.0, "text": "音频内容"}
            if on_segment:
                on_segment(dict(segment), 0)
            return {"backend": "local", "segments": [segment]}

        patches = self._common_patches() + [
            mock.patch.object(pipeline, "download"),
            mock.patch.object(pipeline, "probe_duration", return_value=30.0),
            mock.patch.object(pipeline, "probe_streams",
                              return_value=[{"codec_type": "audio"}]),
            mock.patch.object(pipeline, "extract_audio", return_value="audio.wav"),
            mock.patch.object(pipeline.ocr_frames, "sample_frames"),
            mock.patch.object(pipeline, "transcribe", side_effect=transcribe),
            mock.patch.object(pipeline.ocr_frames, "run_ocr", return_value={
                "status": "ok", "error": None, "blocks": [
                    {"start": 0.0, "end": 0.0, "text": "图片文字",
                     "lines": [{"text": "图片文字", "score": 0.9}]}]}),
            mock.patch.object(pipeline.vision_understanding, "run_vision",
                              return_value={"status": "ok", "error": None, "blocks": [
                                  {"start": 0.0, "end": 0.0, "text": "图片语义",
                                   "verbatim": "", "frame": "img1.jpg",
                                   "model": "test"}]}),
        ]
        mocks = self._run(patches)
        mocks["download"].assert_not_called()
        mocks["sample_frames"].assert_not_called()

        row = db.get(self.vid)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["content_kind"], "mixed")
        self.assertEqual(row["video_path"], os.path.abspath(self.audio))
        timeline = db.get_timeline(self.vid)
        self.assertEqual([s["text"] for s in timeline["segments"]], ["音频内容"])
        self.assertEqual([b["source_kind"] for b in timeline["ocr"]], ["image"])
        self.assertEqual(timeline["ocr"][0]["source_label"], "图1")


class LiveAudioTranscriptionTest(_PipelineBase):
    """有音轨实况：独立抽音频转写，字幕挂到对应动图，时间用片段内真实时刻。

    无音轨实况/纯动画图片不调用 ASR；单个实况失败不得丢静态图片结果；
    字幕 idx 全局唯一，主视频字幕的来源字段保持为空。
    """

    def setUp(self):
        super().setUp()
        self._video("local://live-audio-" + self.id())
        self._write("img1.jpg", b"image-one")
        self._write("anim2.webp", b"animation")
        self._write("img3.webp", b"image-three")
        self._write("img5.webp", b"image-five")
        self.live1 = self._write("live3.mp4", b"live-clip-1")
        self.live2 = self._write("live4.mp4", b"live-clip-2")
        db.update(self.vid, asr_enabled=1, ocr_enabled=1, vision_enabled=0,
                  diarization_enabled=0, options_customized=1)

    def _append_recorder(self):
        """记录 append_segment 的来源字段；仍落库真实文本与时间供时间轴断言。"""
        calls = []
        real = db.append_segment

        def append(vid, seg, idx, **kwargs):
            calls.append({"idx": idx, "segment": dict(seg), "kwargs": dict(kwargs)})
            return real(vid, seg, idx)

        return calls, mock.patch.object(pipeline.db, "append_segment", side_effect=append)

    def _patches(self, extract_audio, transcribe, duration=0.0):
        frames = [(1, 0.0, os.path.join(self.workdir, "frames", "m_00001.jpg")),
                  (2, 1.0, os.path.join(self.workdir, "frames", "m_00002.jpg"))]

        def sample_frames(path, out_dir, **kwargs):
            return frames, 0.0, 2.0

        texts = {"img1.jpg": "图一文字", "img3.webp": "动图一文字",
                 "img5.webp": "动图二文字"}

        def run_ocr(path, frames_dir, conf, should_stop=None, sampled=None, **kw):
            text = texts[os.path.basename(path)]
            return {"status": "ok", "error": None, "blocks": [
                {"start": 0.0, "end": 0.0, "text": text,
                 "lines": [{"text": text, "score": 0.9}]}]}

        return self._common_patches() + [
            mock.patch.object(pipeline, "download"),
            mock.patch.object(pipeline, "probe_duration", return_value=duration),
            mock.patch.object(pipeline, "probe_streams",
                              return_value=[{"codec_type": "video"},
                                            {"codec_type": "audio"}]),
            mock.patch.object(pipeline, "extract_audio", side_effect=extract_audio),
            mock.patch.object(pipeline, "transcribe", side_effect=transcribe),
            mock.patch.object(pipeline.ocr_frames, "sample_frames",
                              side_effect=sample_frames),
            mock.patch.object(pipeline.ocr_frames, "run_ocr", side_effect=run_ocr),
        ]

    def test_live_audio_is_transcribed_with_image_source_fields(self):
        self._raw_manifest([
            {"id": "image-1", "kind": "image", "path": "img1.jpg", "order": 1,
             "label": "图1", "motion": "still"},
            {"id": "image-2", "kind": "image", "path": "img3.webp", "order": 2,
             "label": "动图1", "motion": "live", "duration": 2.4,
             "has_audio": True, "live_video_path": "live3.mp4"},
        ], "image")
        extracted, transcribed = [], []

        def extract_audio(clip, out_dir, checkpoint=None):
            extracted.append((os.path.abspath(clip), out_dir))
            return os.path.join(out_dir, "audio.16k.wav")

        def transcribe(audio_path, conf, models_dir, on_segment=None,
                       effective_backend=None, should_stop=None, **kwargs):
            transcribed.append(audio_path)
            segment = {"start": 0.42, "end": 1.28, "text": "实况语音"}
            if on_segment:
                on_segment(dict(segment), 0)
            return {"backend": "local", "segments": [segment]}

        calls, append_patch = self._append_recorder()
        self._run(self._patches(extract_audio, transcribe) + [append_patch])

        self.assertEqual([path for path, _ in extracted],
                         [os.path.abspath(self.live1)],
                         "只抽取实况片段自身的音频，不碰主视频")
        self.assertTrue(os.path.isdir(extracted[0][1]),
                        "实况音频必须落在独立目录，不能覆盖 audio.16k.wav")
        self.assertEqual(transcribed, [os.path.join(extracted[0][1], "audio.16k.wav")])

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["idx"], 0, "没有主视频时实况字幕从全局 0 开始")
        self.assertEqual(calls[0]["kwargs"], {
            "source_kind": "image", "source_ref": "image-2",
            "source_label": "动图1", "display_order": 2})
        self.assertEqual((calls[0]["segment"]["start"], calls[0]["segment"]["end"]),
                         (0.42, 1.28), "字幕时间必须取片段内真实 ASR 时刻，不得改写")

        row = db.get(self.vid)
        self.assertEqual(row["status"], "done")
        self.assertIsNone(row["video_path"])
        self.assertEqual(row["duration"], 0, "实况片段时长不得变成任务时长")
        timeline = db.get_timeline(self.vid)
        self.assertEqual([(s["start"], s["end"], s["text"])
                          for s in timeline["segments"]],
                         [(0.42, 1.28, "实况语音")])
        self.assertEqual([(s["source_kind"], s["source_ref"], s["source_label"],
                           s["display_order"]) for s in timeline["segments"]],
                         [("image", "image-2", "动图1", 2)],
                         "动态字幕必须挂到对应动图素材")
        self.assertEqual([b["text"] for b in timeline["ocr"]],
                         ["图一文字", "动图一文字"], "静态图片结果仍完整")
        timings = json.loads(row["stage_timings"])
        self.assertIn("live_extract_audio", timings)
        self.assertIn("live_asr", timings)

    def test_animation_and_silent_live_are_not_transcribed(self):
        self._raw_manifest([
            {"id": "image-2", "kind": "image", "path": "anim2.webp", "order": 2,
             "label": "动图1", "motion": "animation"},
            {"id": "image-3", "kind": "image", "path": "img3.webp", "order": 3,
             "label": "动图2", "motion": "live", "has_audio": False,
             "live_video_path": "live3.mp4"},
            {"id": "image-5", "kind": "image", "path": "img5.webp", "order": 5,
             "label": "动图3", "motion": "live", "live_video_path": "live4.mp4"},
        ], "image")
        mocks = self._run(self._patches(mock.Mock(), mock.Mock()))

        mocks["extract_audio"].assert_not_called()
        mocks["transcribe"].assert_not_called()
        row = db.get(self.vid)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["content_kind"], "image")
        self.assertEqual(db.get_timeline(self.vid)["segments"], [])
        timings = json.loads(row["stage_timings"])
        for absent in ("live_extract_audio", "live_asr"):
            self.assertNotIn(absent, timings)

    def test_asr_disabled_skips_live_audio(self):
        self._raw_manifest([
            {"id": "image-2", "kind": "image", "path": "img3.webp", "order": 1,
             "label": "动图1", "motion": "live", "has_audio": True,
             "live_video_path": "live3.mp4"},
        ], "image")
        db.update(self.vid, asr_enabled=0, options_customized=1)
        mocks = self._run(self._patches(mock.Mock(), mock.Mock()))

        mocks["extract_audio"].assert_not_called()
        mocks["transcribe"].assert_not_called()
        row = db.get(self.vid)
        self.assertEqual(row["status"], "done")
        self.assertEqual(db.get_timeline(self.vid)["segments"], [])

    def test_failed_live_clip_keeps_static_image_results(self):
        self._raw_manifest([
            {"id": "image-1", "kind": "image", "path": "img1.jpg", "order": 1,
             "label": "图1", "motion": "still"},
            {"id": "image-3", "kind": "image", "path": "img3.webp", "order": 3,
             "label": "动图1", "motion": "live", "has_audio": True,
             "live_video_path": "live3.mp4"},
            {"id": "image-5", "kind": "image", "path": "img5.webp", "order": 5,
             "label": "动图2", "motion": "live", "has_audio": True,
             "live_video_path": "live4.mp4"},
        ], "image")
        extracted = {}

        def extract_audio(clip, out_dir, checkpoint=None):
            if os.path.basename(clip) == "live3.mp4":
                raise RuntimeError("ffmpeg 抽音频失败")
            audio_path = os.path.join(out_dir, "audio.16k.wav")
            extracted[os.path.basename(clip)] = audio_path
            return audio_path

        def transcribe(audio_path, conf, models_dir, on_segment=None,
                       effective_backend=None, should_stop=None, **kwargs):
            self.assertEqual(audio_path, extracted["live4.mp4"],
                             "失败片段不得影响后续实况")
            segment = {"start": 0.0, "end": 0.9, "text": "第二段实况"}
            if on_segment:
                on_segment(dict(segment), 0)
            return {"backend": "local", "segments": [segment]}

        calls, append_patch = self._append_recorder()
        self._run(self._patches(extract_audio, transcribe) + [append_patch])

        row = db.get(self.vid)
        self.assertEqual(row["status"], "done", "单段实况失败不得让整轮失败")
        self.assertIn("实况字幕转写失败", row["error"] or "")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["kwargs"]["source_ref"], "image-5")
        timeline = db.get_timeline(self.vid)
        self.assertEqual([s["text"] for s in timeline["segments"]], ["第二段实况"])
        self.assertEqual([b["text"] for b in timeline["ocr"]],
                         ["图一文字", "动图一文字", "动图二文字"])

    def test_main_video_segments_keep_empty_source_and_live_indices_follow(self):
        video = self._write("video.mp4", b"video")
        self._raw_manifest([
            {"id": "video-1", "kind": "video", "path": "video.mp4", "order": 1,
             "duration": 60, "has_audio": True},
            {"id": "image-2", "kind": "image", "path": "img3.webp", "order": 2,
             "label": "动图1", "motion": "live", "has_audio": True,
             "live_video_path": "live3.mp4"},
        ], "mixed")

        def extract_audio(path, out_dir, checkpoint=None):
            return os.path.join(out_dir, "audio.16k.wav")

        def transcribe(audio_path, conf, models_dir, on_segment=None,
                       effective_backend=None, should_stop=None, **kwargs):
            main = os.path.abspath(os.path.dirname(audio_path)) == os.path.abspath(
                self.workdir)
            segment = {"start": 0.0, "end": 1.0,
                       "text": "主视频语音" if main else "实况语音"}
            if on_segment:
                on_segment(dict(segment), 0)
            return {"backend": "local", "segments": [segment]}

        calls, append_patch = self._append_recorder()
        self._run(self._patches(extract_audio, transcribe, duration=60.0)
                  + [append_patch])

        self.assertEqual([(c["idx"], c["segment"]["text"], c["kwargs"]) for c in calls],
                         [(0, "主视频语音", {}),
                          (1, "实况语音", {"source_kind": "image",
                                           "source_ref": "image-2",
                                           "source_label": "动图1",
                                           "display_order": 2})],
                         "主视频字幕来源为空，实况字幕 idx 全局顺延")
        row = db.get(self.vid)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["duration"], 60.0)
        self.assertEqual(os.path.abspath(row["video_path"]), os.path.abspath(video))
        timeline = db.get_timeline(self.vid)
        self.assertEqual([(s["idx"], s["text"]) for s in timeline["segments"]],
                         [(0, "主视频语音"), (1, "实况语音")])
        self.assertEqual([(s["source_kind"], s["source_ref"], s["source_label"],
                           s["display_order"]) for s in timeline["segments"]],
                         [(None, None, None, None),
                          ("image", "image-2", "动图1", 2)],
                         "主视频字幕来源为空，动态字幕归属动图素材")

    def test_pause_during_live_transcription_yields_paused(self):
        self._raw_manifest([
            {"id": "image-3", "kind": "image", "path": "img3.webp", "order": 3,
             "label": "动图1", "motion": "live", "has_audio": True,
             "live_video_path": "live3.mp4"},
        ], "image")

        def extract_audio(path, out_dir, checkpoint=None):
            return os.path.join(out_dir, "audio.16k.wav")

        def transcribe(audio_path, conf, models_dir, on_segment=None,
                       effective_backend=None, should_stop=None, **kwargs):
            self.assertTrue(control.pause(self.vid))
            if on_segment:
                on_segment({"start": 0.0, "end": 1.0, "text": "实况语音"}, 0)
            return {"backend": "local", "segments": []}

        with self.assertRaises(pipeline._Paused):
            self._run(self._patches(extract_audio, transcribe))
        row = db.get(self.vid)
        self.assertEqual(row["status"], "paused")
        self.assertEqual(db.get_timeline(self.vid)["segments"], [])

    def test_delete_during_live_transcription_raises_canceled(self):
        self._raw_manifest([
            {"id": "image-3", "kind": "image", "path": "img3.webp", "order": 3,
             "label": "动图1", "motion": "live", "has_audio": True,
             "live_video_path": "live3.mp4"},
        ], "image")

        def extract_audio(path, out_dir, checkpoint=None):
            return os.path.join(out_dir, "audio.16k.wav")

        def transcribe(audio_path, conf, models_dir, on_segment=None,
                       effective_backend=None, should_stop=None, **kwargs):
            with db.conn() as conn:
                conn.execute("DELETE FROM videos WHERE id=?", (self.vid,))
            if on_segment:
                on_segment({"start": 0.0, "end": 1.0, "text": "实况语音"}, 0)
            return {"backend": "local", "segments": []}

        with self.assertRaises(pipeline._Canceled):
            self._run(self._patches(extract_audio, transcribe))
        self.assertIsNone(db.get(self.vid))


class DbSchemaTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-mixed-db-")
        self.addCleanup(self.temp.cleanup)
        self.old_db = db.DB_PATH
        db.DB_PATH = os.path.join(self.temp.name, "app.db")
        self.addCleanup(lambda: setattr(db, "DB_PATH", self.old_db))

    def test_old_tables_gain_source_columns_without_losing_rows(self):
        conn = sqlite3.connect(db.DB_PATH)
        try:
            conn.execute("CREATE TABLE videos (id TEXT PRIMARY KEY, source TEXT, "
                         "platform TEXT, status TEXT, created_at TEXT, updated_at TEXT)")
            conn.execute("CREATE TABLE ocr_blocks (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                         "video_id TEXT, start REAL, end REAL, text TEXT, score REAL)")
            conn.execute("CREATE TABLE visual_blocks (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                         "video_id TEXT, start REAL, end REAL, text TEXT, verbatim TEXT, "
                         "frame TEXT, model TEXT)")
            conn.execute("INSERT INTO videos VALUES ('old1','local://old','local','done','', '')")
            conn.execute("INSERT INTO ocr_blocks(video_id,start,end,text,score) "
                         "VALUES ('old1',1,2,'旧画面',0.9)")
            conn.execute("INSERT INTO visual_blocks(video_id,start,end,text,verbatim,frame,model) "
                         "VALUES ('old1',1,2,'旧语义','原文','f.jpg','m')")
            conn.commit()
        finally:
            conn.close()

        db.init()
        db.init()

        with db.conn() as conn:
            video_cols = {r["name"] for r in conn.execute("PRAGMA table_info(videos)")}
            ocr_cols = {r["name"] for r in conn.execute("PRAGMA table_info(ocr_blocks)")}
            visual_cols = {r["name"] for r in conn.execute("PRAGMA table_info(visual_blocks)")}
            ocr = dict(conn.execute("SELECT * FROM ocr_blocks WHERE video_id='old1'").fetchone())
            visual = dict(conn.execute("SELECT * FROM visual_blocks WHERE video_id='old1'").fetchone())
        for column in ("content_kind", "manifest_path"):
            self.assertIn(column, video_cols)
        for column in ("source_kind", "source_ref", "source_label", "display_order"):
            self.assertIn(column, ocr_cols)
            self.assertIn(column, visual_cols)
        self.assertEqual(ocr["text"], "旧画面")
        self.assertEqual(ocr["source_kind"], "video")
        self.assertEqual(visual["text"], "旧语义")
        self.assertEqual(visual["source_kind"], "video")

    def test_save_ocr_and_visual_round_trip_source_fields(self):
        db.init()
        vid = db.create_video("local://round-trip", "local")
        db.save_ocr(vid, [{"start": 0.0, "end": 0.0, "text": "图文字", "score": 0.9,
                           "source_kind": "image", "source_ref": "image-1",
                           "source_label": "图1", "display_order": 2}])
        db.save_visual(vid, [{"start": 0.0, "end": 0.0, "text": "图语义",
                              "verbatim": "", "frame": "img.jpg", "model": "m",
                              "source_kind": "image", "source_ref": "image-1",
                              "source_label": "图1", "display_order": 2}])
        timeline = db.get_timeline(vid)
        self.assertEqual(timeline["ocr"][0]["source_ref"], "image-1")
        self.assertEqual(timeline["ocr"][0]["display_order"], 2)
        self.assertEqual(timeline["visual"][0]["source_label"], "图1")
        self.assertEqual(timeline["visual"][0]["display_order"], 2)


class OcrFramePathTest(unittest.TestCase):
    def test_ocr_blocks_carry_real_frame_path(self):
        temp = tempfile.TemporaryDirectory(prefix="video-asr-frame-path-")
        self.addCleanup(temp.cleanup)
        frames = [(1, 0.0, os.path.join(temp.name, "f_00001.jpg")),
                  (2, 5.0, os.path.join(temp.name, "f_00002.jpg"))]

        def factory(**kwargs):
            return lambda path: ([["", "文字" + os.path.basename(path)[-9:-4], 0.9]], None)

        module = types.ModuleType("rapidocr_onnxruntime")
        module.RapidOCR = factory
        with mock.patch.object(ocr_frames, "sample_frames",
                               return_value=(frames, 5.0, 60.0)), \
                mock.patch.dict(sys.modules, {"rapidocr_onnxruntime": module}):
            result = ocr_frames.run_ocr("video.mp4", temp.name,
                                        {"max_workers": 1, "similarity": 0.95})
        self.assertEqual(result["status"], "ok")
        self.assertEqual([b["frame_path"] for b in result["blocks"]],
                         [frames[0][2], frames[1][2]])


class ImageEntityTimeTest(unittest.TestCase):
    def test_image_derived_entity_keeps_none_start_and_source(self):
        blocks = [{"start": None, "end": None, "text": "官网 https://example.com",
                   "source_kind": "image", "source_ref": "image-2",
                   "source_label": "动图1", "display_order": 2}]
        entities = pipeline.extract_entities([], blocks)

        link = next(e for e in entities if e["value"] == "https://example.com")
        self.assertIsNone(link["start"], "图片没有时间轴，派生实体不得伪造 0 秒")
        self.assertEqual(link["meta"]["source"], "ocr")
        self.assertEqual(link["meta"]["source_kind"], "image")
        self.assertEqual(link["meta"]["source_ref"], "image-2")
        self.assertEqual(link["meta"]["source_label"], "动图1")
        self.assertEqual(link["meta"]["display_order"], 2)

    def test_video_and_image_entities_sort_without_type_error(self):
        blocks = [
            {"start": 7.0, "end": 8.0, "text": "视频 https://video.example.com"},
            {"start": None, "end": None, "text": "图片 https://image.example.com",
             "source_kind": "image", "source_ref": "image-1"},
        ]
        entities = pipeline.extract_entities([], blocks)
        self.assertEqual(len(entities), 2)
        by_value = {e["value"]: e for e in entities}
        self.assertEqual(by_value["https://video.example.com"]["start"], 7.0)
        self.assertIsNone(by_value["https://image.example.com"]["start"])


class ImageOcrEngineReuseTest(unittest.TestCase):
    def test_all_images_share_one_ocr_engine(self):
        import contextlib

        class _Gate:
            @contextlib.contextmanager
            def hold(self, _stop):
                yield True

        images = [
            {"id": "image-1", "kind": "image", "order": 1, "label": "图1",
             "ref": "image-1", "path": os.path.abspath("a.jpg")},
            {"id": "image-2", "kind": "image", "order": 2, "label": "图2",
             "ref": "image-2", "path": os.path.abspath("b.jpg")},
        ]
        engine = mock.Mock()
        calls = []

        def run_ocr(path, frames_dir, conf, **kwargs):
            calls.append(kwargs.get("engine"))
            return {"status": "ok", "blocks": [], "error": None}

        with tempfile.TemporaryDirectory(prefix="video-asr-image-engine-") as workdir, \
                mock.patch.object(pipeline, "_image_sampled",
                                  return_value=([(1, 0.0, "frame.jpg")], 0.0, 0.0)), \
                mock.patch.object(ocr_frames, "create_engine",
                                  return_value=engine) as create, \
                mock.patch.object(ocr_frames, "run_ocr", side_effect=run_ocr):
            pipeline._run_image_assets(
                "abcdef123456", images, True, False, workdir, {}, {},
                lambda: False, _Gate(), {})

        create.assert_called_once()
        self.assertEqual(calls, [engine, engine],
                         "同一图片任务的所有图片必须复用同一个 OCR 引擎")


if __name__ == "__main__":
    unittest.main()
