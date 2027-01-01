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

for _premod in ("numpy", "onnxruntime"):
    try:
        __import__(_premod)
    except Exception:
        pass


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

    def test_scene_filter_includes_min_scene_interval_cooldown(self):
        proc = _FakeProc()
        with mock.patch.object(ocr_frames, "_probe_duration", return_value=60.0), \
                mock.patch.object(ocr_frames.subprocess, "Popen",
                                  return_value=proc) as popen, \
                mock.patch.object(ocr_frames.os, "listdir", side_effect=[[], []]):
            ocr_frames.sample_frames(self.video, self.out_dir, scene_detect=True,
                                     scene_threshold=0.15, min_scene_interval=1.0)

        args = popen.call_args.args[0]
        vf = args[args.index("-vf") + 1]
        self.assertIn("select='gt(scene,0.15)*gte(t-prev_selected_t,1.000000)", vf)
        self.assertIn("isnan(prev_selected_t)", vf)

    def test_scene_frames_capped_to_max_frames_preserving_endpoints(self):
        os.makedirs(self.out_dir, exist_ok=True)
        names = [f"f_{i:05d}.jpg" for i in range(1, 11)]
        for name in names:
            with open(os.path.join(self.out_dir, name), "wb") as fh:
                fh.write(b"jpg")
        stderr_text = "\n".join(
            f"[Parsed_showinfo_6 @ 000001] n:   {index} pts: 0 "
            f"pts_time:{index * 2.0} duration:0.1"
            for index in range(10))
        proc = _FakeProc(stderr_text=stderr_text)
        with mock.patch.object(ocr_frames, "_probe_duration", return_value=20.0), \
                mock.patch.object(ocr_frames, "_cleanup_frames"), \
                mock.patch.object(ocr_frames.subprocess, "Popen", return_value=proc):
            frames, _interval, _duration = ocr_frames.sample_frames(
                self.video, self.out_dir, scene_detect=True, max_frames=4)

        self.assertEqual(len(frames), 4)
        self.assertEqual(frames[0][1], 0.0)
        self.assertEqual(frames[-1][1], 18.0)
        remaining = [f for f in os.listdir(self.out_dir) if f.endswith(".jpg")]
        self.assertEqual(len(remaining), 4)

    def test_hwaccel_failure_falls_back_to_software_decode(self):
        calls = []

        def fake_run(cmd, timeout, should_stop=None):
            calls.append(list(cmd))
            if "-hwaccel" in cmd:
                return subprocess.CompletedProcess(cmd, 1, "", "hwaccel init failed")
            os.makedirs(self.out_dir, exist_ok=True)
            with open(os.path.join(self.out_dir, "f_00001.jpg"), "wb") as fh:
                fh.write(b"jpg")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(ocr_frames, "_probe_duration", return_value=10.0), \
                mock.patch.object(ocr_frames, "_resolve_hwaccel", return_value="d3d11va"), \
                mock.patch.object(ocr_frames, "_run_process", side_effect=fake_run):
            frames, _interval, _duration = ocr_frames.sample_frames(
                self.video, self.out_dir, hwaccel="d3d11va")

        self.assertEqual(len(calls), 2)
        self.assertIn("-hwaccel", calls[0])
        self.assertNotIn("-hwaccel", calls[1])
        self.assertEqual(len(frames), 1)

    def test_hwaccel_cancelled_does_not_retry_software(self):
        calls = []

        def fake_run(cmd, timeout, should_stop=None):
            calls.append(list(cmd))
            raise ocr_frames._Cancelled()

        with mock.patch.object(ocr_frames, "_probe_duration", return_value=10.0), \
                mock.patch.object(ocr_frames, "_resolve_hwaccel", return_value="d3d11va"), \
                mock.patch.object(ocr_frames, "_run_process", side_effect=fake_run):
            with self.assertRaises(ocr_frames._Cancelled):
                ocr_frames.sample_frames(self.video, self.out_dir, hwaccel="d3d11va")

        self.assertEqual(len(calls), 1)


class OcrQualityEnhancementTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-ocr-quality-")
        self.addCleanup(self.temp.cleanup)

    def _draw_quadrant_image(self, path, alter_bottom_right=False):
        image = Image.new("RGB", (128, 128), (245, 245, 245))
        draw = ImageDraw.Draw(image)
        # 三个象限保持完全一致的静态内容
        draw.rectangle((6, 6, 56, 56), fill=(30, 60, 120))
        draw.rectangle((70, 6, 120, 56), fill=(120, 40, 40))
        draw.rectangle((6, 70, 56, 120), fill=(40, 110, 60))
        if alter_bottom_right:
            draw.rectangle((70, 70, 122, 92), fill=(15, 15, 15))
            draw.line((70, 120, 122, 70), fill=(220, 30, 30), width=5)
            draw.rectangle((95, 95, 122, 122), fill=(20, 20, 20))
        else:
            draw.rectangle((70, 70, 122, 122), fill=(245, 245, 245))
        image.save(path, "PNG")
        return path

    def test_grid_dhash_detects_local_quadrant_change_on_static_background(self):
        first = self._draw_quadrant_image(os.path.join(self.temp.name, "q1.png"), False)
        second = self._draw_quadrant_image(os.path.join(self.temp.name, "q2.png"), True)
        h1 = ocr_frames.frame_grid_dhash(first)
        h2 = ocr_frames.frame_grid_dhash(second)
        self.assertIsNotNone(h1)
        self.assertIsNotNone(h2)
        self.assertEqual(len(h1), 4)
        self.assertFalse(ocr_frames.grid_dhash_close(h1, h2, threshold=4))

    def test_grid_dhash_unreadable_frame_never_crashes_and_not_reused(self):
        good = self._draw_quadrant_image(os.path.join(self.temp.name, "good.png"), False)
        bad = os.path.join(self.temp.name, "bad.jpg")
        with open(bad, "wb") as fh:
            fh.write(b"corrupt-jpeg-bytes")
        self.assertIsNone(ocr_frames.frame_grid_dhash(bad))
        self.assertFalse(ocr_frames.grid_dhash_close(None, ocr_frames.frame_grid_dhash(good), 4))

        calls = []
        frames = [_frame(1, 0.0, good), _frame(2, 5.0, bad)]

        def factory(**kwargs):
            def engine(path):
                calls.append(path)
                return [["", "画面文字" + os.path.basename(path), 0.9]], None
            return engine

        with mock.patch.object(ocr_frames, "sample_frames", return_value=(frames, 5.0, 10.0)), \
                mock.patch.dict(sys.modules, {"rapidocr_onnxruntime": _fake_ocr_module(factory)}):
            res = ocr_frames.run_ocr("v.mp4", self.temp.name,
                                     {"device": "cpu", "max_workers": 1, "dedup_phash": True})
        self.assertEqual(res["status"], "ok")
        self.assertEqual(len(calls), 2, "损坏帧不得崩溃也不得被静默复用")

    def test_layout_sorting_groups_same_row_and_orders_top_to_bottom(self):
        p1 = os.path.join(self.temp.name, "layout.png")
        Image.new("RGB", (1000, 500), "white").save(p1, "PNG")
        # 故意打乱返回顺序：第二行在第一行之前，右栏在左栏之前
        raw_items = [
            [[[600, 100], [820, 100], [820, 130], [600, 130]], "右栏内容", 0.95],
            [[[50, 20], [300, 20], [300, 50], [50, 50]], "顶部标题", 0.98],
            [[[50, 102], [220, 102], [220, 132], [50, 132]], "左栏内容", 0.96],
        ]
        frames = [_frame(1, 0.0, p1)]
        with mock.patch.object(ocr_frames, "sample_frames", return_value=(frames, 5.0, 5.0)), \
                mock.patch.dict(sys.modules, {
                    "rapidocr_onnxruntime": _fake_ocr_module(
                        lambda **kw: (lambda path: (raw_items, None)))}):
            res = ocr_frames.run_ocr("v.mp4", self.temp.name, {"device": "cpu", "max_workers": 1})
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["blocks"][0]["text"], "顶部标题\n左栏内容 | 右栏内容")

    def test_watermark_filter_removes_stable_edge_watermark_with_ocr_jitter(self):
        frames = []
        frame_items = {}
        wm_variants = ["Bilibili@卡普迪姆", "Bilibili@卡普通姆", "Bilibili@卡普道"]
        for i in range(1, 13):
            p = os.path.join(self.temp.name, f"wm_{i:02d}.png")
            Image.new("RGB", (1000, 500), (i * 15, i * 10, 50)).save(p, "PNG")
            frames.append(_frame(i, (i - 1) * 5.0, p))
            items = [
                [[[860, 15], [985, 15], [985, 42], [860, 42]], wm_variants[i % 3], 0.95],
                [[[200, 220], [700, 220], [700, 260], [200, 260]], f"正文内容第{i}页", 0.96],
            ]
            frame_items[p] = items

        with mock.patch.object(ocr_frames, "sample_frames", return_value=(frames, 5.0, 60.0)), \
                mock.patch.dict(sys.modules, {
                    "rapidocr_onnxruntime": _fake_ocr_module(
                        lambda **kw: (lambda path: (frame_items[path], None)))}):
            res = ocr_frames.run_ocr("v.mp4", self.temp.name,
                                     {"device": "cpu", "max_workers": 1, "filter_watermarks": True})
        self.assertEqual(res["status"], "ok")
        self.assertTrue(res.get("filtered_watermarks"))
        for b in res["blocks"]:
            self.assertNotIn("卡普", b["text"])
            self.assertIn("正文内容第", b["text"])

    def test_watermark_filter_skipped_under_10_frames(self):
        frames = []
        frame_items = {}
        for i in range(1, 7):
            p = os.path.join(self.temp.name, f"short_{i:02d}.png")
            Image.new("RGB", (1000, 500), (i * 20, 40, 80)).save(p, "PNG")
            frames.append(_frame(i, (i - 1) * 5.0, p))
            frame_items[p] = [
                [[[860, 15], [985, 15], [985, 42], [860, 42]], "固定顶栏标题", 0.95],
                [[[200, 220], [700, 220], [700, 260], [200, 260]], f"短片内容{i}", 0.96],
            ]
        with mock.patch.object(ocr_frames, "sample_frames", return_value=(frames, 5.0, 30.0)), \
                mock.patch.dict(sys.modules, {
                    "rapidocr_onnxruntime": _fake_ocr_module(
                        lambda **kw: (lambda path: (frame_items[path], None)))}):
            res = ocr_frames.run_ocr("v.mp4", self.temp.name,
                                     {"device": "cpu", "max_workers": 1, "filter_watermarks": True})
        self.assertEqual(res.get("filtered_watermarks"), [])
        self.assertTrue(all("固定顶栏标题" in b["text"] for b in res["blocks"]))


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
