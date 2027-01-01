# -*- coding: utf-8 -*-
"""商业桌面版改造回归：纯音频模式、抖音任务级输出/登录提示、模型下载进度、
OCR 去重设置透传、信息量加权选帧、自动总结成本护栏、B 站分P解析与启动器。

全部离线：外部命令、模型、网络一律使用假实现。
"""
import contextlib
import hashlib
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import control
import db
import events
import metadata
import pipeline
import run_server
import runtime_paths
import worker


def _completed(args=("fake",), returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args, returncode, stdout, stderr)


class _TempPipelineBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-desktop-")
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
        self.vids = []
        self.models_dir = os.path.join(self.temp.name, "models")
        os.makedirs(self.models_dir, exist_ok=True)

    def _restore(self):
        for vid in self.vids:
            control.forget(vid)
            events.forget(vid)
        db.DB_PATH = self.old_db
        pipeline.BASE = self.old_base

    def _task(self, ext=".mp4", status="processing"):
        vid = db.create_video("local://desktop-" + uuid.uuid4().hex, "local")
        workdir = os.path.join(self.temp.name, "work", vid)
        os.makedirs(workdir, exist_ok=True)
        video = os.path.join(workdir, "source" + ext)
        with open(video, "wb") as file:
            file.write(b"fake media")
        db.update(vid, status=status, workdir=workdir, video_path=video,
                  platform="local")
        self.vids.append(vid)
        return vid, video, workdir

    def _cfg(self, ocr=True, vision=True, diarization=False):
        return {
            "download": {},
            "paths": {"models": self.models_dir},
            "ocr": {"enabled": ocr, "fps": 0.2, "max_frames": 20, "max_width": 1280},
            "vision": {"enabled": vision},
            "diarization": {
                "enabled": diarization,
                "segmentation_model": "segmentation.onnx",
                "embedding_model": "embedding.onnx",
            },
        }

    def _set_raw_setting(self, key, value):
        with db.conn() as conn:
            conn.execute(
                "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                (key, json.dumps(value), db.now()))

    def _common_patches(self, cfg, segments=None, backend="local"):
        return [
            mock.patch.object(pipeline, "load_config", return_value=cfg),
            mock.patch.object(pipeline, "probe_streams",
                              return_value=[{"codec_type": "audio"}]),
            mock.patch.object(pipeline, "probe_duration", return_value=60.0),
            mock.patch.object(pipeline.metadata, "cover_from_video", return_value=None),
            mock.patch.object(pipeline, "extract_audio", return_value="audio.wav"),
            mock.patch.object(pipeline.asr_config, "resolve",
                              return_value={"backend": backend, "doubao": {}}),
            mock.patch.object(pipeline, "transcribe",
                              return_value={"backend": backend,
                                            "segments": segments or []}),
            mock.patch.object(pipeline, "_start_whisper_tracker", return_value=None),
            mock.patch.object(pipeline, "_auto_summary"),
        ]

    def _run(self, vid, patches):
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            pipeline.process(vid)


class PureAudioTest(_TempPipelineBase):
    def test_has_video_track_excludes_attached_cover(self):
        with mock.patch.object(pipeline, "probe_streams", return_value=[
                {"codec_type": "audio"},
                {"codec_type": "video", "attached_pic": 1}]):
            self.assertFalse(pipeline.has_video_track("x.m4a"))
        with mock.patch.object(pipeline, "probe_streams", return_value=[
                {"codec_type": "video"}]):
            self.assertTrue(pipeline.has_video_track("x.mp4"))

    def test_empty_streams_do_not_misclassify_video_as_pure_audio(self):
        with mock.patch.object(pipeline, "probe_streams", return_value=[]):
            self.assertFalse(pipeline._is_pure_audio_media("x.mp4"))
            self.assertTrue(pipeline._is_pure_audio_media("x.mp3"))
        with mock.patch.object(pipeline, "probe_streams",
                               return_value=[{"codec_type": "audio"}]):
            self.assertFalse(pipeline._is_pure_audio_media("x.mp4"))
            self.assertTrue(pipeline._is_pure_audio_media("x.mka"))

    def test_pure_audio_skips_visual_modules_and_still_transcribes(self):
        vid, _video, _workdir = self._task(ext=".mp3")
        db.update(vid, asr_enabled=1, ocr_enabled=1, vision_enabled=1,
                  diarization_enabled=0)
        frames = mock.Mock(side_effect=AssertionError("纯音频不得抽帧"))
        ocr = mock.Mock(side_effect=AssertionError("纯音频不得 OCR"))
        vision = mock.Mock(side_effect=AssertionError("纯音频不得画面语义"))
        transcribe = mock.Mock(return_value={
            "backend": "local",
            "segments": [{"start": 0.0, "end": 1.0, "text": "音频内容"}],
        })
        patches = self._common_patches(self._cfg()) + [
            mock.patch.object(pipeline, "transcribe", transcribe),
            mock.patch.object(pipeline.ocr_frames, "sample_frames", frames),
            mock.patch.object(pipeline.ocr_frames, "run_ocr", ocr),
            mock.patch.object(pipeline.vision_understanding, "run_vision", vision),
        ]
        self._run(vid, patches)

        row = db.get(vid)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["ocr_status"], "skipped")
        self.assertEqual(row["ocr_error"], pipeline.PURE_AUDIO_REASON)
        self.assertEqual(row["vision_status"], "skipped")
        self.assertEqual(row["vision_error"], pipeline.PURE_AUDIO_REASON)
        frames.assert_not_called()
        ocr.assert_not_called()
        vision.assert_not_called()
        transcribe.assert_called_once()
        stages = [event.get("stage") for event in events.recent(vid)
                  if event.get("type") == "stage"]
        self.assertIn("纯音频模式 · 字幕转写中", stages)

    def test_mp4_with_only_audio_stream_keeps_visual_pipeline(self):
        """兼容历史契约：.mp4 只探测到音轨时仍按视频处理，不误判为纯音频。"""
        vid, _video, _workdir = self._task(ext=".mp4")
        db.update(vid, asr_enabled=0, ocr_enabled=1, vision_enabled=0,
                  diarization_enabled=0)
        ocr = mock.Mock(return_value={"status": "ok", "blocks": [], "error": None})
        patches = self._common_patches(self._cfg(vision=False)) + [
            mock.patch.object(pipeline.ocr_frames, "sample_frames",
                              return_value=([(1, 0.0, "f_00001.jpg")], 5.0, 60.0)),
            mock.patch.object(pipeline.ocr_frames, "run_ocr", ocr),
        ]
        self._run(vid, patches)
        row = db.get(vid)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["ocr_status"], "ok")
        ocr.assert_called_once()


class _DouyinBase(unittest.TestCase):
    TARGET = "https://www.douyin.com/video/741234567890"
    VIDEO = "https://v3.douyinvod.com/target-video"
    AUDIO = "https://v3.douyinvod.com/target-audio"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-douyin-desktop-")
        self.addCleanup(self.temp.cleanup)
        self.base = self.temp.name
        self.workdir = os.path.join(self.base, "work")
        os.makedirs(self.workdir, exist_ok=True)
        os.makedirs(os.path.join(self.base, "tmp"), exist_ok=True)
        with open(os.path.join(self.base, "douyin_grab.py"), "w",
                  encoding="utf-8") as file:
            file.write("# fake grabber\n")
        self.old_base = pipeline.BASE
        pipeline.BASE = self.base
        self.old_db = db.DB_PATH
        db.DB_PATH = os.path.join(self.base, "data", "app.db")
        self.addCleanup(self._restore)
        db.init()
        self.vids = []
        self.result_path = os.path.join(self.workdir, "media_urls.json")
        self.payload = {"hits": [
            {"url": self.VIDEO, "page_url": self.TARGET},
            {"url": self.AUDIO, "page_url": self.TARGET},
        ], "video_src": ""}
        self.stdout = ""
        self.live_stdout = ""
        self.live_stage = ""
        self.grab_cmd = []

    def _restore(self):
        for vid in getattr(self, "vids", []):
            control.forget(vid)
            events.forget(vid)
        pipeline.BASE = self.old_base
        db.DB_PATH = self.old_db

    def _fake_run(self, cmd, timeout, checkpoint=None, **kwargs):
        cmd = list(cmd)
        if cmd[0] == pipeline.PY and len(cmd) > 1 and str(cmd[1]).endswith(
                "douyin_grab.py"):
            self.grab_cmd = cmd
            if self.live_stdout and kwargs.get("on_stdout"):
                kwargs["on_stdout"](self.live_stdout)
                current = db.get(self.live_vid)
                self.live_stage = current["stage"] if current else ""
            os.makedirs(os.path.dirname(self.result_path), exist_ok=True)
            with open(self.result_path, "w", encoding="utf-8") as file:
                json.dump(self.payload, file, ensure_ascii=False)
            return _completed(args=cmd, stdout=self.stdout)
        if cmd[0] == "curl":
            dst = cmd[cmd.index("-o") + 1]
            url = cmd[-1]
            with open(dst, "wb") as file:
                file.write(b"x" * 20000)
            return _completed(args=cmd)
        if cmd[0] == "ffprobe":
            name = os.path.basename(cmd[-1])
            if "-show_streams" in cmd:
                streams = {"part0.mp4": [{"codec_type": "video"}],
                           "part1.mp4": [{"codec_type": "audio"}]}
                return _completed(args=cmd,
                                  stdout=json.dumps({"streams": streams.get(name, [])}))
            return _completed(args=cmd, stdout="60.0")
        if cmd[0] == "ffmpeg":
            with open(cmd[-1], "wb") as file:
                file.write(b"merged")
            return _completed(args=cmd)
        raise AssertionError(f"unexpected command: {cmd}")

    def _download(self, vid=None):
        with mock.patch.object(pipeline, "run", side_effect=self._fake_run):
            return pipeline.download_douyin(self.TARGET, self.workdir,
                                            {"download": {}}, vid=vid)


class DouyinDownloadTest(_DouyinBase):
    def test_uses_task_level_out_and_profile(self):
        result = self._download()
        self.assertEqual(result, os.path.join(self.workdir, "source.mp4"))
        self.assertIn("--out", self.grab_cmd)
        self.assertEqual(self.grab_cmd[self.grab_cmd.index("--out") + 1],
                         os.path.join(self.workdir, "media_urls.json"))
        self.assertEqual(self.grab_cmd[self.grab_cmd.index("--profile") + 1],
                         os.path.join(self.base, "browser_profile"))

    def test_description_is_backfilled_from_douyin_manifest(self):
        vid = db.create_video("local://douyin-desc-" + uuid.uuid4().hex, "local")
        self.vids.append(vid)
        db.update(vid, status="processing", workdir=self.workdir)
        with db.conn() as conn:
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(videos)")}
            if "description" not in cols:
                conn.execute("ALTER TABLE videos ADD COLUMN description TEXT")
        self.payload = {
            "hits": [{"url": self.VIDEO, "page_url": self.TARGET},
                     {"url": self.AUDIO, "page_url": self.TARGET}],
            "video_src": "",
            "content_manifest": {"description": "作品简介", "items": [
                {"id": "video-1", "kind": "video", "source_url": self.VIDEO,
                 "order": 1},
            ]},
        }

        self._download(vid=vid)

        self.assertEqual(db.get(vid)["description"], "作品简介")

    def test_login_hint_updates_stage_and_error_message(self):
        vid = db.create_video("local://douyin-hint-" + uuid.uuid4().hex, "local")
        self.vids.append(vid)
        db.update(vid, status="processing", workdir=self.workdir)
        self.payload = {"hits": [], "video_src": None,
                        "hint": "LOGIN_REQUIRED: 请在弹出的 Edge 窗口中完成抖音登录后重试"}
        with self.assertRaises(RuntimeError) as caught:
            self._download(vid=vid)
        message = str(caught.exception)
        self.assertIn("抖音登录提示", message)
        self.assertIn("完成抖音登录", message)
        self.assertEqual(message.count("请在弹出的 Edge 窗口"), 1,
                         "操作指引只允许出现一次")
        row = db.get(vid)
        self.assertIn("LOGIN_REQUIRED", row["stage"])

    def test_stdout_hint_is_surfaced_when_json_has_no_hint(self):
        vid = db.create_video("local://douyin-stdout-" + uuid.uuid4().hex, "local")
        self.vids.append(vid)
        db.update(vid, status="processing", workdir=self.workdir)
        self.payload = {"hits": [], "video_src": None}
        self.stdout = "[3s] CAPTCHA_REQUIRED: 请在弹出的 Edge 窗口中完成验证码验证\n"
        with self.assertRaises(RuntimeError) as caught:
            self._download(vid=vid)
        self.assertIn("验证码", str(caught.exception))
        self.assertIn("CAPTCHA_REQUIRED", db.get(vid)["stage"])

    def test_login_hint_updates_stage_before_grabber_exits(self):
        vid = db.create_video("local://douyin-live-" + uuid.uuid4().hex, "local")
        self.vids.append(vid)
        db.update(vid, status="processing", workdir=self.workdir, stage="下载视频中")
        self.live_vid = vid
        self.live_stdout = "[3s] LOGIN_REQUIRED: 请在弹出的 Edge 窗口中完成抖音登录后重试\n"
        self._download(vid=vid)
        self.assertIn("LOGIN_REQUIRED", self.live_stage)
        self.assertIn("完成抖音登录", self.live_stage)


class DouyinManifestExtrasTest(unittest.TestCase):
    """下载阶段必须把简介与动态图片附属字段留在清单载荷里。"""

    def test_description_and_motion_fields_survive_manifest_write(self):
        with tempfile.TemporaryDirectory(prefix="video-asr-manifest-extras-") as workdir:
            with open(os.path.join(workdir, "img1.webp"), "wb") as file:
                file.write(b"image")
            data = {
                "description": "页面简介",
                "content_manifest": {"kind": "image", "items": [
                    {"id": "image-1", "kind": "image", "path": "img1.webp",
                     "order": 1, "motion": "live", "motion_frames": ["frame1.jpg"],
                     "live_video_path": "live1.mp4",
                     "live_video_url": "https://v3.douyinvod.com/live-1"},
                ]},
            }
            captured = {}

            def fake_write(target, payload, kind=None):
                captured["payload"] = payload
                return {}

            with mock.patch.object(pipeline.content_assets, "write_manifest",
                                   side_effect=fake_write):
                pipeline._write_douyin_manifest(workdir, data)

        payload = captured["payload"]
        self.assertEqual(payload["description"], "页面简介")
        item = payload["items"][0]
        self.assertEqual(item["motion"], "live")
        self.assertEqual(item["live_video_path"], "live1.mp4")
        self.assertEqual(item["live_video_url"], "https://v3.douyinvod.com/live-1")
        self.assertEqual(item["motion_frames"], ["frame1.jpg"])

    def test_top_level_description_is_used_when_manifest_omits_it(self):
        with tempfile.TemporaryDirectory(prefix="video-asr-manifest-extras-") as workdir:
            with open(os.path.join(workdir, "img1.webp"), "wb") as file:
                file.write(b"image")
            data = {"description": "顶层简介",
                    "content_manifest": {"kind": "image", "items": [
                        {"id": "image-1", "kind": "image", "path": "img1.webp",
                         "order": 1}]}}
            captured = {}
            with mock.patch.object(pipeline.content_assets, "write_manifest",
                                   side_effect=lambda target, payload, kind=None: (
                                       captured.update(payload=payload) or {})):
                pipeline._write_douyin_manifest(workdir, data)
        self.assertEqual(captured["payload"]["description"], "顶层简介")


class DouyinLiveClipTest(_DouyinBase):
    """实况附属片段的直链不得被当成主视频下载/合并。"""

    LIVE = "https://v3.douyinvod.com/live-clip"

    def test_live_clip_url_is_not_downloaded_as_main_video(self):
        image = os.path.join(self.workdir, "img1.webp")
        with open(image, "wb") as file:
            file.write(b"image")
        self.payload = {
            "hits": [{"url": self.LIVE, "page_url": self.TARGET}],
            "video_src": "",
            "content_manifest": {"kind": "image", "items": [
                {"id": "image-1", "kind": "image", "path": "img1.webp",
                 "order": 1, "label": "动图1", "motion": "live",
                 "live_video_url": self.LIVE,
                 "live_video_path": "img1-live.mp4"},
            ]},
        }

        result = self._download()

        self.assertEqual(os.path.abspath(result), os.path.abspath(image))
        self.assertFalse(os.path.exists(os.path.join(self.workdir, "part0.mp4")),
                         "实况片段不得按主视频下载")
        self.assertFalse(os.path.exists(os.path.join(self.workdir, "source.mp4")),
                         "纯图片 + 实况不得产出主视频成品")
        manifest = pipeline.content_assets.load_manifest(self.workdir)
        self.assertEqual(manifest["kind"], "image")
        self.assertEqual(manifest["main_video_path"], "")
        item = manifest["items"][0]
        self.assertEqual((item["id"], item["order"], item["label"]),
                         ("image-1", 1, "动图1"),
                         "下载阶段不得改写 manifest 的 动图N 标签与位置")


class DouyinTitleTest(_TempPipelineBase):
    def test_real_page_title_overrides_noisy_share_text(self):
        vid, video, workdir = self._task()
        db.update(vid, platform="douyin", asr_enabled=0, ocr_enabled=0,
                  vision_enabled=0, diarization_enabled=0,
                  title="7.17 10/15 KwF:/ :6pm p 旧分享口令标题")
        pipeline.content_assets.write_manifest(workdir, {
            "title": "克里斯缇娜终于出现在我桌面 - 抖音",
            "items": [{"kind": "video", "path": video, "has_audio": True}],
        })
        self._run(vid, self._common_patches(self._cfg(ocr=False, vision=False)))
        self.assertEqual(db.get(vid)["title"], "克里斯缇娜终于出现在我桌面")


class ModelAndVisionTest(_TempPipelineBase):
    def test_whisper_tracker_publishes_model_download_and_stops(self):
        vid, _video, _workdir = self._task()
        db.update(vid, asr_enabled=1, ocr_enabled=0, vision_enabled=0,
                  diarization_enabled=0)
        created = []

        class FakeTracker:
            def __init__(self, models_dir, on_progress=None):
                self.models_dir = models_dir
                self.on_progress = on_progress
                self.started = False
                self.stopped = False
                created.append(self)

            def start(self):
                self.started = True
                self.on_progress({"downloaded_bytes": 1024, "expected_bytes": 4096,
                                  "percent": 25.0, "speed_bps": 512.0})
                return self

            def stop(self):
                self.stopped = True
                return self

        patches = [patch for patch in
                   self._common_patches(self._cfg(ocr=False, vision=False))
                   if patch.attribute != "_start_whisper_tracker"] + [
            mock.patch.object(pipeline.model_manager, "WhisperDownloadTracker",
                              FakeTracker),
        ]
        self._run(vid, patches)

        self.assertEqual(len(created), 1)
        tracker = created[0]
        self.assertEqual(tracker.models_dir, self.models_dir)
        self.assertTrue(tracker.started)
        self.assertTrue(tracker.stopped)
        events_list = [e for e in events.recent(vid)
                       if e.get("type") == "model_download"]
        self.assertEqual(len(events_list), 1)
        self.assertEqual(events_list[0]["downloaded_bytes"], 1024)
        self.assertEqual(events_list[0]["expected_bytes"], 4096)
        self.assertEqual(events_list[0]["percent"], 25.0)

    def test_transcribe_status_callback_reaches_events_and_log(self):
        vid, _video, _workdir = self._task()
        db.update(vid, asr_enabled=1, ocr_enabled=0, vision_enabled=0,
                  diarization_enabled=0)

        def fake_transcribe(audio, asr_cfg, models_dir, on_segment=None,
                            effective_backend=None, should_stop=None,
                            on_status=None):
            if on_status:
                on_status("未检测到可用的 CUDA 设备，已自动回退到 CPU（int8）")
            return {"backend": "local", "segments": []}

        log_info = mock.Mock()
        patches = self._common_patches(self._cfg(ocr=False, vision=False)) + [
            mock.patch.object(pipeline, "transcribe", new=fake_transcribe),
            mock.patch.object(pipeline.log, "info", log_info),
        ]
        self._run(vid, patches)
        stages = [e.get("stage") for e in events.recent(vid)
                  if e.get("type") == "stage"]
        self.assertIn("未检测到可用的 CUDA 设备，已自动回退到 CPU（int8）", stages)
        log_info.assert_any_call("未检测到可用的 CUDA 设备，已自动回退到 CPU（int8）")

    def test_vision_receives_completed_ocr_blocks(self):
        vid, _video, _workdir = self._task()
        db.update(vid, asr_enabled=0, ocr_enabled=1, vision_enabled=1,
                  diarization_enabled=0)
        blocks = [{"start": 0.0, "end": 5.0, "text": "画面文字",
                   "lines": [{"text": "画面文字", "score": 0.9}]}]
        observed = {}

        def fake_ocr(video, frames_dir, conf, should_stop=None, sampled=None,
                     on_progress=None):
            return {"status": "ok", "error": None, "blocks": blocks}

        def fake_vision(sampled, conf, should_stop=None, ocr_blocks=None):
            observed["blocks"] = ocr_blocks
            return {"status": "ok", "error": None, "blocks": []}

        cfg = self._cfg()
        cfg["vision"] = {"enabled": True, "wait_for_ocr": True}
        patches = self._common_patches(cfg) + [
            mock.patch.object(pipeline.ocr_frames, "sample_frames",
                              return_value=([(1, 0.0, "f_00001.jpg")], 5.0, 60.0)),
            mock.patch.object(pipeline.ocr_frames, "run_ocr", new=fake_ocr),
            mock.patch.object(pipeline.vision_understanding, "run_vision",
                              new=fake_vision),
        ]
        self._run(vid, patches)
        self.assertEqual(observed.get("blocks"), blocks)
        self.assertEqual(db.get(vid)["vision_status"], "ok")

    def test_vision_auto_does_not_block_on_slow_cpu_ocr(self):
        vid, _video, _workdir = self._task()
        db.update(vid, asr_enabled=0, ocr_enabled=1, vision_enabled=1,
                  diarization_enabled=0)
        vision_started = threading.Event()
        observed = {"saw_vision": False}

        def slow_cpu_ocr(video, frames_dir, conf, should_stop=None, sampled=None,
                         on_progress=None):
            # 只有视觉先行启动并置位事件后，慢速 CPU OCR 才返回；若视觉死等 OCR 则超时
            observed["saw_vision"] = vision_started.wait(timeout=1.0)
            return {"status": "ok", "error": None, "blocks": []}

        def fast_vision(sampled, conf, should_stop=None, ocr_blocks=None, video_id=None):
            vision_started.set()
            return {"status": "ok", "error": None, "blocks": []}

        cfg = self._cfg()
        cfg["vision"] = {"enabled": True, "wait_for_ocr": "auto"}
        patches = self._common_patches(cfg) + [
            mock.patch.object(pipeline.ocr_frames, "probe_ocr_device",
                              return_value={"device": "cpu", "available": False, "reason": ""}),
            mock.patch.object(pipeline.ocr_frames, "sample_frames",
                              return_value=([(1, 0.0, "f_00001.jpg")], 5.0, 60.0)),
            mock.patch.object(pipeline.ocr_frames, "run_ocr", new=slow_cpu_ocr),
            mock.patch.object(pipeline.vision_understanding, "run_vision",
                              new=fast_vision),
        ]
        self._run(vid, patches)
        self.assertTrue(observed["saw_vision"],
                        "CPU OCR 模式下 wait_for_ocr=auto 必须让视觉立即启动，不得死等 OCR")
        self.assertEqual(db.get(vid)["vision_status"], "ok")


class OcrSettingsTest(_TempPipelineBase):
    def test_dedup_and_scene_settings_are_forwarded_only_when_enabled(self):
        vid, _video, _workdir = self._task()
        db.update(vid, asr_enabled=0, ocr_enabled=1, vision_enabled=0,
                  diarization_enabled=0)
        self._set_raw_setting("ocr_dedup_phash", True)
        self._set_raw_setting("ocr_scene_detect", True)
        observed = {}

        def fake_frames(video, out_dir, **kwargs):
            observed["frames"] = kwargs
            return [(1, 0.0, "f_00001.jpg")], 5.0, 60.0

        def fake_ocr(video, frames_dir, conf, **kwargs):
            observed["conf"] = conf
            return {"status": "ok", "blocks": [], "error": None}

        patches = self._common_patches(self._cfg(vision=False)) + [
            mock.patch.object(pipeline.ocr_frames, "sample_frames",
                              new=fake_frames),
            mock.patch.object(pipeline.ocr_frames, "run_ocr", new=fake_ocr),
        ]
        self._run(vid, patches)
        self.assertTrue(observed["frames"].get("scene_detect"))
        self.assertTrue(observed["conf"].get("dedup_phash"))
        self.assertTrue(observed["conf"].get("scene_detect"))

    def test_settings_remain_off_by_default(self):
        cfg = {"ocr": {"enabled": True, "fps": 0.2}}
        merged = pipeline._ocr_runtime_config(cfg)
        self.assertNotIn("dedup_phash", merged)
        self.assertNotIn("scene_detect", merged)


class AutoSummaryGuardTest(_TempPipelineBase):
    def _quiet_patches(self):
        cfg = self._cfg(ocr=False, vision=False)
        cfg["ocr"]["enabled"] = False
        return [
            mock.patch.object(pipeline, "load_config", return_value=cfg),
            mock.patch.object(pipeline, "probe_streams",
                              return_value=[{"codec_type": "audio"}]),
            mock.patch.object(pipeline, "probe_duration", return_value=60.0),
            mock.patch.object(pipeline.metadata, "cover_from_video", return_value=None),
            mock.patch.object(pipeline, "extract_audio", return_value="audio.wav"),
            mock.patch.object(pipeline.asr_config, "resolve",
                              return_value={"backend": "local", "doubao": {}}),
            mock.patch.object(pipeline, "transcribe",
                              return_value={"backend": "local", "segments": []}),
            mock.patch.object(pipeline, "_start_whisper_tracker", return_value=None),
        ]

    def test_default_true_starts_auto_summary(self):
        vid, _video, _workdir = self._task()
        db.update(vid, asr_enabled=0, ocr_enabled=0, vision_enabled=0,
                  diarization_enabled=0)
        called = threading.Event()
        with mock.patch.object(pipeline, "_auto_summary",
                               side_effect=lambda task_id: called.set()):
            self._run(vid, self._quiet_patches())
        self.assertTrue(called.wait(3), "默认必须启动自动总结")

    def test_explicit_false_skips_and_broadcasts_skipped(self):
        vid, _video, _workdir = self._task()
        db.update(vid, asr_enabled=0, ocr_enabled=0, vision_enabled=0,
                  diarization_enabled=0)
        self._set_raw_setting("auto_summarize_enabled", False)
        called = threading.Event()
        with mock.patch.object(pipeline, "_auto_summary",
                               side_effect=lambda task_id: called.set()):
            self._run(vid, self._quiet_patches())
        self.assertFalse(called.wait(0.3), "显式关闭后不得启动自动总结")
        summary = [e for e in events.recent(vid)
                   if e.get("type") == "summary" and e.get("status") == "skipped"]
        self.assertTrue(summary)
        self.assertIn("已关闭自动总结", summary[0]["error"])


class CoverPathTest(_TempPipelineBase):
    def test_cover_from_metadata_is_stored_relative_to_data_dir(self):
        vid, _video, workdir = self._task()
        cover = os.path.join(workdir, "cover.jpg")
        with open(cover, "wb") as file:
            file.write(b"cover")
        with tempfile.TemporaryDirectory(prefix="video-asr-metadata-base-") as meta_base:
            rel = os.path.relpath(cover, meta_base)
            patches = self._common_patches(self._cfg(ocr=False, vision=False)) + [
                mock.patch.object(pipeline.metadata, "BASE", meta_base),
                mock.patch.object(pipeline.metadata, "cover_from_video",
                                  return_value=rel),
            ]
            self._run(vid, patches)

        expected = os.path.relpath(cover, self.temp.name).replace("\\", "/")
        self.assertEqual(db.get(vid)["cover_path"], expected,
                         "冻结版 metadata 以程序目录为基准，入库前必须统一到 DATA_DIR")


class RuntimePathsTest(_TempPipelineBase):
    def test_base_patch_keeps_work_and_script_paths(self):
        self.assertEqual(pipeline._work_dir("abc"),
                         os.path.join(self.temp.name, "work", "abc"))
        self.assertEqual(pipeline._repo_path("douyin_grab.py"),
                         os.path.join(self.temp.name, "douyin_grab.py"))

    def test_runtime_data_dir_drives_work_when_base_is_default(self):
        with tempfile.TemporaryDirectory(prefix="video-asr-runtime-") as data:
            with mock.patch.object(pipeline, "BASE", pipeline._DEFAULT_BASE), \
                    mock.patch.object(runtime_paths, "DATA_DIR", data), \
                    mock.patch.object(runtime_paths, "MODELS_DIR",
                                      os.path.join(data, "models")):
                self.assertEqual(pipeline._data_dir(), data)
                self.assertEqual(pipeline._work_dir("x"),
                                 os.path.join(data, "work", "x"))
                self.assertEqual(pipeline._models_dir(
                    {"paths": {"models": "models"}}),
                    os.path.join(data, "models"))
                cfg = {"paths": {"models": "models"}}
                self.assertEqual(
                    pipeline._resolve_model_path(
                        "models/diarization/segmentation.onnx", cfg),
                    os.path.join(data, "models", "diarization",
                                 "segmentation.onnx"))
                self.assertEqual(
                    pipeline._resolve_model_path(
                        "models\\diarization\\embedding.onnx", cfg),
                    os.path.join(data, "models", "diarization",
                                 "embedding.onnx"))


class DiarizerProcessTest(unittest.TestCase):
    def test_timeout_kills_and_waits_for_child(self):
        proc = mock.MagicMock()
        proc.poll.return_value = None
        proc.stderr = None
        proc.returncode = -9
        diarizer = pipeline.Diarizer("seg.onnx", "emb.onnx")
        with mock.patch.object(pipeline, "_verify_diarization_models"), \
                mock.patch.object(pipeline.subprocess, "Popen", return_value=proc):
            with self.assertRaises(RuntimeError) as caught:
                diarizer.run("audio.wav", timeout=-1)
        self.assertIn("说话人分离超时", str(caught.exception))
        proc.kill.assert_called_once()
        proc.wait.assert_called_once_with(timeout=10)

    def _models(self, seg_data, emb_data):
        root = tempfile.mkdtemp(prefix="video-asr-diar-models-")
        self.addCleanup(shutil.rmtree, root, True)
        seg = os.path.join(root, "segmentation.onnx")
        emb = os.path.join(root, "embedding.onnx")
        with open(seg, "wb") as handle:
            handle.write(seg_data)
        if emb_data is not None:
            with open(emb, "wb") as handle:
                handle.write(emb_data)
        return seg, emb

    def test_corrupt_model_is_refused_before_subprocess_starts(self):
        seg, emb = self._models(b"corrupt-seg", b"corrupt-emb")
        with mock.patch.object(pipeline.subprocess, "Popen") as popen:
            with self.assertRaises(RuntimeError) as caught:
                pipeline.Diarizer(seg, emb).run("audio.wav")
        self.assertIn("SHA-256", str(caught.exception))
        popen.assert_not_called()

    def test_missing_model_is_refused_before_subprocess_starts(self):
        seg_data = b"seg-bytes"
        seg, emb = self._models(seg_data, None)
        catalog = {
            "segmentation": {
                "filename": "segmentation.onnx",
                "sha256": hashlib.sha256(seg_data).hexdigest(),
                "revision": "0" * 40,
            },
            "embedding": {
                "filename": "embedding.onnx",
                "sha256": hashlib.sha256(b"expected-emb").hexdigest(),
                "revision": "1" * 40,
            },
        }
        with mock.patch.object(pipeline.model_manager, "DIARIZATION_CATALOG",
                               catalog), \
                mock.patch.object(pipeline.subprocess, "Popen") as popen:
            with self.assertRaises(RuntimeError) as caught:
                pipeline.Diarizer(seg, emb).run("audio.wav")
        message = str(caught.exception)
        self.assertIn("embedding.onnx", message)
        self.assertIn("不存在", message)
        popen.assert_not_called()

    def test_corrupt_embedding_blocks_even_when_segmentation_matches(self):
        seg_data = b"seg-bytes"
        emb_data = b"corrupt-emb"
        seg, emb = self._models(seg_data, emb_data)
        catalog = {
            "segmentation": {
                "filename": "segmentation.onnx",
                "sha256": hashlib.sha256(seg_data).hexdigest(),
                "revision": "0" * 40,
            },
            "embedding": {
                "filename": "embedding.onnx",
                "sha256": hashlib.sha256(b"expected-emb").hexdigest(),
                "revision": "1" * 40,
            },
        }
        with mock.patch.object(pipeline.model_manager, "DIARIZATION_CATALOG",
                               catalog), \
                mock.patch.object(pipeline.subprocess, "Popen") as popen:
            with self.assertRaises(RuntimeError) as caught:
                pipeline.Diarizer(seg, emb).run("audio.wav")
        message = str(caught.exception)
        self.assertIn("embedding", message)
        self.assertIn("SHA-256", message)
        popen.assert_not_called()


class WorkerShutdownTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-shutdown-")
        self.addCleanup(self.temp.cleanup)
        self.old_db = db.DB_PATH
        self.old_q = worker._q
        self.old_thread = worker._thread
        self.old_running = set(worker._running)
        self.old_shutdown = worker._shutdown.is_set()
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        db.init()
        worker._q = queue.Queue()
        worker._thread = None
        with worker._running_lock:
            worker._running.clear()
        worker._shutdown.clear()
        self.addCleanup(self._restore)
        self.vid = db.create_video("local://shutdown-" + uuid.uuid4().hex, "local")
        db.update(self.vid, status="processing")

    def _restore(self):
        control.forget(self.vid)
        events.forget(self.vid)
        db.DB_PATH = self.old_db
        worker._q = self.old_q
        worker._thread = self.old_thread
        with worker._running_lock:
            worker._running.clear()
            worker._running.update(self.old_running)
        if self.old_shutdown:
            worker._shutdown.set()
        else:
            worker._shutdown.clear()

    def test_shutdown_pauses_running_task_and_wakes_loop(self):
        with worker._running_lock:
            worker._running.add(self.vid)
        result = worker.shutdown(timeout=0.5)
        self.assertTrue(result["stopped"])
        self.assertIn(self.vid, result["paused"])
        self.assertEqual(db.get(self.vid)["status"], "paused")
        self.assertFalse(worker.submit(self.vid), "退出后不得再派发任务")

        sentinel = worker._q.get_nowait()
        self.assertIs(sentinel, worker._STOP)
        worker._q.put(worker._STOP)
        worker._loop()                  # 收到 sentinel 立即返回，不处理视频
        self.assertFalse(worker._q.unfinished_tasks > 1)

    def test_shutdown_discards_queued_tasks_without_starting_them(self):
        worker._q.put(self.vid)
        with mock.patch.object(worker.pipeline, "process") as process:
            worker.shutdown(timeout=0)
            worker._loop()              # 队列里只能剩下唤醒 sentinel
        process.assert_not_called()
        self.assertTrue(worker._q.empty(), "退出后排队任务必须被丢弃")
        self.assertEqual(db.get(self.vid)["status"], "processing",
                         "未启动的排队任务不得被改写状态")


class MetadataPlaylistTest(unittest.TestCase):
    BV = "BV1xx411c7mD"
    URL = "https://www.bilibili.com/video/" + BV

    def test_ytdlp_flat_playlist_returns_collection_items(self):
        info = {
            "title": "合集标题",
            "entries": [
                {"title": "第一集", "url": self.URL + "?p=1", "duration": 10},
                {"title": "第二集", "url": self.URL + "?p=2", "duration": 20},
            ],
        }
        with mock.patch.object(metadata, "yt_dlp_exe", return_value="yt-dlp.exe"), \
                mock.patch.object(metadata.subprocess, "run",
                                  return_value=_completed(
                                      stdout=json.dumps(info, ensure_ascii=False))):
            result = metadata.parse_bilibili_playlist(self.URL)
        self.assertTrue(result["is_collection"])
        self.assertEqual(result["title"], "合集标题")
        self.assertEqual([item["index"] for item in result["items"]], [1, 2])
        self.assertEqual(result["items"][1]["duration"], 20.0)

    def test_pagelist_fallback_when_ytdlp_missing(self):
        payload = {
            "code": 0,
            "data": [
                {"page": 1, "part": "上集", "duration": 30},
                {"page": 2, "part": "下集", "duration": 40},
            ],
        }

        class _Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps(payload, ensure_ascii=False).encode("utf-8")

        with mock.patch.object(metadata, "yt_dlp_exe", return_value=None), \
                mock.patch.object(metadata.urllib.request, "urlopen",
                                  return_value=_Response()):
            result = metadata.parse_bilibili_playlist(self.URL)
        self.assertTrue(result["is_collection"])
        self.assertEqual([item["title"] for item in result["items"]],
                         ["上集", "下集"])
        self.assertTrue(result["items"][0]["url"].endswith("?p=1"))

    def test_failure_degrades_to_single_item(self):
        with mock.patch.object(metadata, "yt_dlp_exe", return_value=None), \
                mock.patch.object(metadata.urllib.request, "urlopen",
                                  side_effect=OSError("offline")):
            result = metadata.parse_bilibili_playlist(self.URL)
        self.assertFalse(result["is_collection"])
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["url"], self.URL)

    def test_windows_subprocesses_use_create_no_window(self):
        flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if not flag:
            self.skipTest("当前平台没有 CREATE_NO_WINDOW")
        captured = {}

        def fake_run(cmd, **kwargs):
            captured[cmd[0]] = kwargs
            if cmd[0] == "ffmpeg":
                with open(cmd[-1], "wb") as file:
                    file.write(b"x" * 2048)
            return _completed(args=cmd, stdout="{}")

        with tempfile.TemporaryDirectory() as temp:
            video = os.path.join(temp, "source.mp4")
            with open(video, "wb") as file:
                file.write(b"fake")
            with mock.patch.object(metadata.os, "name", "nt"), \
                    mock.patch.object(metadata, "yt_dlp_exe",
                                      return_value="yt-dlp.exe"), \
                    mock.patch.object(metadata.subprocess, "run",
                                      side_effect=fake_run):
                metadata.parse(self.URL)
                metadata.cover_from_video(video, temp, 60.0)
        self.assertEqual(captured["yt-dlp.exe"].get("creationflags"), flag)
        self.assertEqual(captured["ffmpeg"].get("creationflags"), flag)


class RunServerTest(unittest.TestCase):
    def test_split_internal_worker(self):
        name, rest = run_server._split_internal_worker(
            ["--internal-worker", "diarize_cli", "a.wav", "0.5"])
        self.assertEqual(name, "diarize_cli")
        self.assertEqual(rest, ["a.wav", "0.5"])
        self.assertEqual(run_server._split_internal_worker(["x"]), (None, ["x"]))

    def test_internal_worker_dispatch_does_not_start_uvicorn(self):
        with mock.patch.object(run_server, "_run_internal_worker",
                               return_value=0) as dispatch, \
                mock.patch.object(run_server.uvicorn, "run") as uvicorn_run:
            code = run_server.main(["--internal-worker", "douyin_grab", "url"])
        self.assertEqual(code, 0)
        dispatch.assert_called_once_with("douyin_grab", ["url"])
        uvicorn_run.assert_not_called()

    def test_port_fallback_scans_next_ports(self):
        with mock.patch.object(run_server, "_port_available",
                               side_effect=[False, False, True]):
            self.assertEqual(run_server._select_port(8000, 8020), 8002)

    def test_runtime_json_roundtrip(self):
        with tempfile.TemporaryDirectory() as temp, \
                mock.patch.object(run_server.runtime_paths, "DATA_DIR", temp):
            payload = run_server._write_runtime(8123)
            self.assertEqual(payload["port"], 8123)
            self.assertEqual(payload["url"], "http://127.0.0.1:8123")
            self.assertIn("version", payload)
            path = os.path.join(temp, "runtime.json")
            self.assertTrue(os.path.isfile(path))
            self.assertTrue(run_server._remove_runtime())
            self.assertFalse(os.path.exists(path))

    def test_main_uses_loopback_and_writes_actual_port(self):
        with mock.patch.object(run_server, "_running_under_test",
                               return_value=False), \
                mock.patch.object(run_server.runtime_paths, "setup_logging"), \
                mock.patch.object(run_server, "_select_port",
                                  return_value=8017), \
                mock.patch.object(run_server, "_write_runtime") as write_runtime, \
                mock.patch.object(run_server, "_remove_runtime"), \
                mock.patch.object(run_server, "_stop_worker"), \
                mock.patch.object(run_server.uvicorn, "run") as uvicorn_run:
            code = run_server.main(["--allow-multi"])
        self.assertEqual(code, 0)
        write_runtime.assert_called_once_with(8017)
        args, kwargs = uvicorn_run.call_args
        self.assertEqual(args[0], "app.main:app")
        self.assertEqual(kwargs["host"], "127.0.0.1")
        self.assertEqual(kwargs["port"], 8017)

    def test_lock_failure_stops_startup(self):
        class _Lock:
            def acquire(self):
                return False

            def release(self):
                pass

        with mock.patch.object(run_server, "_running_under_test",
                               return_value=False), \
                mock.patch.object(run_server, "_env_allow_multi",
                                  return_value=False), \
                mock.patch.object(run_server.runtime_paths, "setup_logging"), \
                mock.patch.object(run_server.runtime_paths, "SingleInstanceLock",
                                  return_value=_Lock()), \
                mock.patch.object(run_server.uvicorn, "run") as uvicorn_run:
            code = run_server.main([])
        self.assertEqual(code, 1)
        uvicorn_run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
