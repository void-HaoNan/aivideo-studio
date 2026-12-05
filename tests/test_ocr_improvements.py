# -*- coding: utf-8 -*-
"""OCR 增强回归：dHash 感知去重与场景切换抽帧。"""
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import ocr_frames
from PIL import Image, ImageDraw


class _FakeProc:
    def __init__(self, returncode=0, stderr_text=""):
        self.returncode = returncode
        self.stderr_text = stderr_text
        self.stderr = types.SimpleNamespace(read=lambda: self.stderr_text)

    def terminate(self):
        pass

    def kill(self):
        pass

    def wait(self, timeout=None):
        return self.returncode

    def communicate(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired("fake", timeout)
        return "", self.stderr_text


def _fake_ocr_module(factory):
    module = types.ModuleType("rapidocr_onnxruntime")
    module.RapidOCR = factory
    return module


def _save_pattern(path, shift=0, color=(10, 20, 30), compress_level=1):
    image = Image.new("RGB", (64, 64), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    draw.rectangle((8 + shift, 8, 40 + shift, 40), fill=color)
    draw.line((0, 60, 63, 0), fill=(200, 0, 0), width=2)
    image.save(path, "PNG", compress_level=compress_level)
    return path


def _frame(index, ts, path):
    return (index, ts, path)


class DhashTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-dhash-")
        self.addCleanup(self.temp.cleanup)

    def test_identical_pixels_have_zero_distance(self):
        first = _save_pattern(os.path.join(self.temp.name, "a.png"), compress_level=1)
        second = _save_pattern(os.path.join(self.temp.name, "b.png"), compress_level=9)
        hash_a = ocr_frames.frame_dhash(first)
        hash_b = ocr_frames.frame_dhash(second)
        self.assertIsNotNone(hash_a)
        self.assertEqual(hash_a, hash_b)
        self.assertEqual(ocr_frames.hamming_distance(hash_a, hash_b), 0)
        self.assertNotEqual(os.path.getsize(first), os.path.getsize(second))

    def test_different_picture_has_larger_distance(self):
        first = _save_pattern(os.path.join(self.temp.name, "c.png"), color=(10, 20, 30))
        second = _save_pattern(os.path.join(self.temp.name, "d.png"), shift=24,
                               color=(240, 240, 10))
        distance = ocr_frames.hamming_distance(
            ocr_frames.frame_dhash(first), ocr_frames.frame_dhash(second))
        self.assertGreater(distance, 0)

    def test_unreadable_frame_returns_none_and_max_distance(self):
        path = os.path.join(self.temp.name, "bad.jpg")
        with open(path, "wb") as file:
            file.write(b"not an image")
        self.assertIsNone(ocr_frames.frame_dhash(path))
        self.assertEqual(ocr_frames.hamming_distance(None, 123), 64)


class PhashDedupTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-phash-")
        self.addCleanup(self.temp.cleanup)
        self.conf = {"max_workers": 1, "num_threads": 1, "min_confidence": 0.55,
                     "min_text_len": 2, "similarity": 0.95}

    def _frames(self):
        first = _save_pattern(os.path.join(self.temp.name, "frame_00001.png"),
                              compress_level=1)
        same = _save_pattern(os.path.join(self.temp.name, "frame_00002.png"),
                             compress_level=9)
        different = _save_pattern(os.path.join(self.temp.name, "frame_00003.png"),
                                  shift=24, color=(240, 240, 10))
        return [_frame(1, 0.0, first), _frame(2, 5.0, same), _frame(3, 10.0, different)]

    def _run(self, frames, **overrides):
        calls = []
        texts = {1: "甲甲甲画面", 2: "不应被识别", 3: "乙乙乙标题"}

        def factory(**kwargs):
            def engine(path):
                calls.append(os.path.basename(path))
                index = int(os.path.basename(path)[6:11])
                return [["", texts[index], 0.9]], None
            return engine

        conf = dict(self.conf, **overrides)
        with mock.patch.object(ocr_frames, "sample_frames",
                               return_value=(frames, 5.0, 15.0)), \
                mock.patch.dict(sys.modules,
                                {"rapidocr_onnxruntime": _fake_ocr_module(factory)}):
            result = ocr_frames.run_ocr("video.mp4", self.temp.name, conf)
        return result, calls

    def test_adjacent_static_frames_reuse_without_losing_timeline(self):
        frames = self._frames()
        self.assertEqual(ocr_frames.hamming_distance(
            ocr_frames.frame_dhash(frames[0][2]),
            ocr_frames.frame_dhash(frames[1][2])), 0)
        result, calls = self._run(frames, dedup_phash=True, phash_threshold=4)

        self.assertEqual(calls, ["frame_00001.png", "frame_00003.png"])
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["frames_total"], 3)
        self.assertEqual(result["frames_reused"], 1)
        # 复用帧仍保留自己的时间戳：前两帧同文合并覆盖 0-10s，第三帧 10-15s。
        self.assertEqual([(b["start"], b["end"]) for b in result["blocks"]],
                         [(0.0, 10.0), (10.0, 15.0)])

    def test_phash_dedup_is_off_by_default(self):
        frames = self._frames()
        result, calls = self._run(frames)
        self.assertEqual(len(calls), 3)
        self.assertEqual(result["frames_reused"], 0)

    def test_threshold_zero_still_allows_identical_dhash_reuse(self):
        frames = self._frames()
        result, calls = self._run(frames, dedup_phash=True, phash_threshold=0)
        self.assertEqual(result["frames_reused"], 1)


class SceneDetectTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-scene-")
        self.addCleanup(self.temp.cleanup)
        self.video = os.path.join(self.temp.name, "source.mp4")
        self.out_dir = os.path.join(self.temp.name, "frames")

    def test_scene_filter_combines_scene_and_interval(self):
        proc = _FakeProc()
        with mock.patch.object(ocr_frames, "_probe_duration", return_value=60.0), \
                mock.patch.object(ocr_frames.subprocess, "Popen",
                                  return_value=proc) as popen, \
                mock.patch.object(ocr_frames.os, "listdir", side_effect=[[], []]):
            ocr_frames.sample_frames(self.video, self.out_dir, scene_detect=True,
                                     scene_threshold=0.3)

        args = popen.call_args.args[0]
        vf = args[args.index("-vf") + 1]
        self.assertIn("select='gt(scene,0.3)", vf)
        self.assertIn("isnan(prev_selected_t)", vf)
        self.assertIn("gte(t-prev_selected_t,", vf)
        self.assertIn("showinfo", vf)
        self.assertEqual(args[args.index("-fps_mode") + 1], "vfr")
        self.assertNotIn("-vsync", args)
        self.assertEqual(args[args.index("-loglevel") + 1], "info")

    def test_scene_frames_use_real_showinfo_pts_time(self):
        names = ["f_00001.jpg", "f_00002.jpg", "f_00003.jpg"]
        stderr_text = "\n".join(
            f"[Parsed_showinfo_6 @ 000001] n:   {index} pts: 0 "
            f"pts_time:{stamp} duration:0.1"
            for index, stamp in enumerate((0.0, 2.0, 4.0)))
        proc = _FakeProc(stderr_text=stderr_text)
        with mock.patch.object(ocr_frames, "_probe_duration", return_value=6.0), \
                mock.patch.object(ocr_frames.subprocess, "Popen",
                                  return_value=proc), \
                mock.patch.object(ocr_frames.os, "listdir",
                                  side_effect=[[], names]):
            frames, interval, duration = ocr_frames.sample_frames(
                self.video, self.out_dir, scene_detect=True,
                scene_threshold=0.3, fps=0.2)

        self.assertEqual(duration, 6.0)
        self.assertAlmostEqual(interval, 5.0)
        self.assertEqual([f[1] for f in frames], [0.0, 2.0, 4.0])
        self.assertNotEqual([f[1] for f in frames], [0.0, 5.0, 10.0])

    def test_scene_frames_fall_back_per_missing_showinfo_line(self):
        names = ["f_00001.jpg", "f_00002.jpg"]
        proc = _FakeProc(stderr_text=(
            "[Parsed_showinfo_6 @ 000001] n:   0 pts: 0 pts_time:1.5 duration:0.1"))
        with mock.patch.object(ocr_frames, "_probe_duration", return_value=10.0), \
                mock.patch.object(ocr_frames.subprocess, "Popen",
                                  return_value=proc), \
                mock.patch.object(ocr_frames.os, "listdir",
                                  side_effect=[[], names]):
            frames, interval, _duration = ocr_frames.sample_frames(
                self.video, self.out_dir, scene_detect=True, fps=0.2)

        self.assertAlmostEqual(interval, 5.0)
        self.assertEqual([f[1] for f in frames], [1.5, 5.0])

    def test_default_sampling_still_uses_fps(self):
        proc = _FakeProc()
        with mock.patch.object(ocr_frames, "_probe_duration", return_value=60.0), \
                mock.patch.object(ocr_frames.subprocess, "Popen",
                                  return_value=proc) as popen, \
                mock.patch.object(ocr_frames.os, "listdir", side_effect=[[], []]):
            ocr_frames.sample_frames(self.video, self.out_dir)

        args = popen.call_args.args[0]
        vf = args[args.index("-vf") + 1]
        self.assertTrue(vf.startswith("fps=1/"))
        self.assertNotIn("select=", vf)
        self.assertNotIn("showinfo", vf)
        self.assertNotIn("-fps_mode", args)
        self.assertNotIn("-vsync", args)

    def test_old_ffmpeg_disables_scene_detection_without_vsync(self):
        proc = _FakeProc()
        with mock.patch.object(ocr_frames, "_ffmpeg_version", return_value=(5, 0, 0)), \
                mock.patch.object(ocr_frames, "_probe_duration", return_value=60.0), \
                mock.patch.object(ocr_frames.subprocess, "Popen",
                                  return_value=proc) as popen, \
                mock.patch.object(ocr_frames.os, "listdir", side_effect=[[], []]), \
                self.assertWarns(RuntimeWarning):
            frames, _interval, _duration = ocr_frames.sample_frames(
                self.video, self.out_dir, scene_detect=True, scene_threshold=0.3)

        args = popen.call_args.args[0]
        self.assertEqual(frames, [])
        self.assertNotIn("-fps_mode", args, "旧版 ffmpeg 不得再传 -fps_mode")
        self.assertNotIn("-vsync", args, "不得恢复旧的 -vsync")
        vf = args[args.index("-vf") + 1]
        self.assertTrue(vf.startswith("fps=1/"), "应退化为定时抽帧")
        self.assertNotIn("select=", vf)

    def test_run_ocr_reports_why_scene_detection_is_disabled(self):
        reason = "当前 FFmpeg 5.0 不支持 -fps_mode（需 ≥5.1），场景检测已禁用"
        with mock.patch.object(ocr_frames, "scene_detection_support",
                               return_value=(False, reason)), \
                mock.patch.object(ocr_frames, "sample_frames",
                                  return_value=([], 5.0, 60.0)) as sample, \
                mock.patch.dict(sys.modules, {"rapidocr_onnxruntime": _fake_ocr_module(
                    lambda **kwargs: (lambda path: ([], None)))}):
            result = ocr_frames.run_ocr(
                "video.mp4", self.out_dir, {"scene_detect": True})

        sample.assert_called_once()
        self.assertFalse(sample.call_args.kwargs["scene_detect"])
        self.assertEqual(result["scene_detect_disabled_reason"], reason)

    def test_scene_block_end_uses_real_next_frame_time(self):
        paths = []
        for index, name in enumerate(("a.jpg", "b.jpg", "c.jpg"), 1):
            path = os.path.join(self.temp.name, name)
            with open(path, "wb") as file:
                file.write(f"frame-{index}".encode("ascii"))
            paths.append(path)
        frames = [_frame(1, 1.5, paths[0]), _frame(2, 4.0, paths[1]),
                  _frame(3, 9.0, paths[2])]
        texts = {paths[0]: "连续字幕", paths[1]: "连续字幕", paths[2]: "另一段字幕"}

        def factory(**kwargs):
            def engine(path):
                return [["", texts[path], 0.9]], None
            return engine

        with mock.patch.object(ocr_frames, "sample_frames",
                               return_value=(frames, 5.0, 14.0)), \
                mock.patch.dict(sys.modules,
                                {"rapidocr_onnxruntime": _fake_ocr_module(factory)}):
            result = ocr_frames.run_ocr("video.mp4", self.temp.name,
                                        {"scene_detect": True})

        self.assertEqual([(b["start"], b["end"]) for b in result["blocks"]],
                         [(1.5, 9.0), (9.0, 14.0)],
                         "场景块的结束时间必须取下一真实帧 pts_time，而不是 start+平均间隔")

    def test_run_ocr_passes_scene_switch_to_sampler(self):
        frames = [_frame(1, 0.0, "frame_00001.jpg")]

        def factory(**kwargs):
            return lambda path: ([["", "文字", 0.9]], None)

        with mock.patch.object(ocr_frames, "sample_frames",
                               return_value=(frames, 5.0, 60.0)) as sample, \
                mock.patch.dict(sys.modules,
                                {"rapidocr_onnxruntime": _fake_ocr_module(factory)}):
            ocr_frames.run_ocr("video.mp4", "frames", {"scene_detect": True})
        self.assertTrue(sample.call_args.kwargs["scene_detect"])


class SceneFailureCleanupTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-scene-clean-")
        self.addCleanup(self.temp.cleanup)
        self.video = os.path.join(self.temp.name, "source.mp4")
        self.out_dir = os.path.join(self.temp.name, "frames")
        os.makedirs(self.out_dir)
        self.keep = os.path.join(self.out_dir, "notes.txt")
        with open(self.keep, "w", encoding="utf-8") as file:
            file.write("keep me")

    def test_ffmpeg_failure_removes_partial_output_frames(self):
        partial = os.path.join(self.out_dir, "f_00001.jpg")
        calls = []

        def fake_run(cmd, timeout, should_stop=None):
            calls.append(cmd)
            with open(partial, "wb") as file:
                file.write(b"half-written")
            return subprocess.CompletedProcess(cmd, 1, "", "模拟抽帧失败")

        with mock.patch.object(ocr_frames, "_probe_duration", return_value=60.0), \
                mock.patch.object(ocr_frames, "_run_process", side_effect=fake_run):
            with self.assertRaises(RuntimeError):
                ocr_frames.sample_frames(self.video, self.out_dir,
                                         scene_detect=True)

        self.assertEqual(len(calls), 1, "失败后不得回退旧版 -vsync 命令")
        self.assertIn("-fps_mode", calls[0])
        self.assertNotIn("-vsync", calls[0])
        self.assertFalse(os.path.exists(partial))
        self.assertTrue(os.path.exists(self.keep))

    def test_cancellation_removes_partial_output_frames(self):
        partial = os.path.join(self.out_dir, "f_00002.jpg")

        def fake_run(cmd, timeout, should_stop=None):
            with open(partial, "wb") as file:
                file.write(b"half-written")
            raise ocr_frames._Cancelled()

        with mock.patch.object(ocr_frames, "_probe_duration", return_value=60.0), \
                mock.patch.object(ocr_frames, "_run_process", side_effect=fake_run):
            with self.assertRaises(ocr_frames._Cancelled):
                ocr_frames.sample_frames(self.video, self.out_dir,
                                         should_stop=lambda: True)

        self.assertFalse(os.path.exists(partial))
        self.assertTrue(os.path.exists(self.keep))


class RealFfmpegSceneTest(unittest.TestCase):
    """本机 FFmpeg（当前 9.x）真实抽帧：场景帧必须记录真实 pts_time。"""

    def setUp(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("本机没有 ffmpeg/ffprobe")
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-ffmpeg-")
        self.addCleanup(self.temp.cleanup)
        self.video = os.path.join(self.temp.name, "scenes.mp4")
        self.out_dir = os.path.join(self.temp.name, "frames")

    def _make_video(self):
        command = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=160x120:r=10:d=2",
            "-f", "lavfi", "-i", "color=c=white:s=160x120:r=10:d=2",
            "-f", "lavfi", "-i", "color=c=red:s=160x120:r=10:d=2",
            "-filter_complex",
            "[0:v][1:v][2:v]concat=n=3:v=1:a=0,format=yuv420p",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", self.video,
        ]
        result = subprocess.run(command, capture_output=True, text=True,
                                encoding="utf-8", errors="ignore", timeout=60)
        if result.returncode != 0:
            self.skipTest("本机 ffmpeg 无法生成测试视频：" + result.stderr[-200:])

    def test_scene_frames_use_real_pts_time(self):
        self._make_video()
        frames, interval, duration = ocr_frames.sample_frames(
            self.video, self.out_dir, fps=0.2, max_frames=400,
            scene_detect=True, scene_threshold=0.3)

        self.assertGreaterEqual(duration, 5.5)
        self.assertAlmostEqual(interval, 5.0)
        self.assertGreaterEqual(len(frames), 2)
        stamps = [round(frame[1], 2) for frame in frames]
        self.assertEqual(stamps, sorted(stamps))
        self.assertAlmostEqual(stamps[0], 0.0, delta=0.15)
        self.assertLess(stamps[1], 3.0,
                        f"场景帧时间戳必须是真实 pts_time，实际 {stamps}")
        self.assertAlmostEqual(stamps[1], 2.0, delta=0.35)
        self.assertTrue(all(os.path.isfile(frame[2]) for frame in frames))


if __name__ == "__main__":
    unittest.main()
