# -*- coding: utf-8 -*-
"""商业桌面基础模块的离线回归：运行路径、离线授权、环境体检与磁盘清理。

全部使用临时目录与 mock，不触碰生产目录、不联网、不启动真实 ffmpeg。
"""
import contextlib
import hashlib
import importlib.util
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import env_check
import runtime_paths


def _touch(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    return path


def _write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class _Proc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class RuntimePathsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aivideo_paths_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._saved = (runtime_paths.PROGRAM_DIR, runtime_paths.DATA_DIR,
                       runtime_paths.CACHE_DIR, runtime_paths.MODELS_DIR)
        self.addCleanup(self._restore)

    def _restore(self):
        (runtime_paths.PROGRAM_DIR, runtime_paths.DATA_DIR,
         runtime_paths.CACHE_DIR, runtime_paths.MODELS_DIR) = self._saved

    @staticmethod
    def _close_handlers(logger):
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()

    def _clear_env(self):
        return mock.patch.dict(os.environ, {
            runtime_paths.ENV_DATA_DIR: "",
            runtime_paths.ENV_CACHE_DIR: "",
            runtime_paths.ENV_MODELS_DIR: "",
        })

    def test_development_defaults_point_to_repository_root(self):
        with self._clear_env():
            paths = runtime_paths.refresh()
        self.assertEqual(paths["program_dir"], ROOT)
        self.assertEqual(paths["data_dir"], ROOT)
        self.assertEqual(paths["cache_dir"], ROOT)
        self.assertEqual(paths["models_dir"], os.path.join(ROOT, "models"))
        self.assertEqual(runtime_paths.work_dir(), os.path.join(ROOT, "work"))
        self.assertEqual(runtime_paths.logs_dir(), os.path.join(ROOT, "logs"))
        self.assertEqual(runtime_paths.terms_path(), os.path.join(ROOT, "terms.txt"))

    def test_environment_overrides(self):
        data = os.path.join(self.tmp, "data")
        cache = os.path.join(self.tmp, "cache")
        models = os.path.join(self.tmp, "weights")
        with mock.patch.dict(os.environ, {
            runtime_paths.ENV_DATA_DIR: data,
            runtime_paths.ENV_CACHE_DIR: cache,
            runtime_paths.ENV_MODELS_DIR: models,
        }):
            paths = runtime_paths.refresh()
        self.assertEqual(paths["data_dir"], data)
        self.assertEqual(paths["cache_dir"], cache)
        self.assertEqual(paths["models_dir"], models)
        self.assertEqual(runtime_paths.data_path("data", "app.db"),
                         os.path.join(data, "data", "app.db"))
        self.assertEqual(runtime_paths.program_path("web", "index.html"),
                         os.path.join(ROOT, "web", "index.html"))
        self.assertEqual(runtime_paths.work_dir("abc123"), os.path.join(data, "work", "abc123"))

    def test_frozen_windows_defaults_to_localappdata(self):
        local = os.path.join(self.tmp, "LocalAppData")
        env = {
            runtime_paths.ENV_DATA_DIR: "",
            runtime_paths.ENV_CACHE_DIR: "",
            runtime_paths.ENV_MODELS_DIR: "",
            "LOCALAPPDATA": local,
        }
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "_MEIPASS", self.tmp, create=True):
            paths = runtime_paths.refresh()
        app_dir = os.path.join(local, "AIVideoStudio")
        self.assertEqual(paths["program_dir"], os.path.abspath(self.tmp))
        self.assertEqual(paths["data_dir"], app_dir)
        self.assertEqual(paths["cache_dir"], os.path.join(app_dir, "cache"))
        self.assertEqual(paths["models_dir"], os.path.join(app_dir, "cache", "models"))

    def test_frozen_non_windows_uses_xdg_data_home(self):
        env = {
            runtime_paths.ENV_DATA_DIR: "",
            runtime_paths.ENV_CACHE_DIR: "",
            runtime_paths.ENV_MODELS_DIR: "",
        }
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "_MEIPASS", self.tmp, create=True), \
                mock.patch.object(sys, "platform", "linux"), \
                mock.patch("os.path.expanduser", side_effect=lambda p: self.tmp):
            paths = runtime_paths.refresh()
        expected = os.path.join(self.tmp, ".local", "share", "ai-video-studio")
        self.assertEqual(paths["data_dir"], expected)
        self.assertEqual(paths["models_dir"], os.path.join(expected, "cache", "models"))

    def test_environment_overrides_win_even_when_frozen(self):
        data = os.path.join(self.tmp, "env-data")
        cache = os.path.join(self.tmp, "env-cache")
        env = {runtime_paths.ENV_DATA_DIR: data,
               runtime_paths.ENV_CACHE_DIR: cache,
               runtime_paths.ENV_MODELS_DIR: ""}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "_MEIPASS", self.tmp, create=True):
            paths = runtime_paths.refresh()
        self.assertEqual(paths["data_dir"], data)
        self.assertEqual(paths["cache_dir"], cache)
        self.assertEqual(paths["models_dir"], os.path.join(cache, "models"))

    def test_ensure_dirs_creates_tree(self):
        data = os.path.join(self.tmp, "data")
        runtime_paths.configure(data_dir=data, models_dir=os.path.join(data, "models"))
        paths = runtime_paths.ensure_dirs()
        for key in ("data_dir", "cache_dir", "models_dir", "work_dir", "logs_dir"):
            self.assertTrue(os.path.isdir(paths[key]), key)
        self.assertTrue(os.path.isdir(os.path.join(data, "data")))

    def test_python_command_in_development_mode(self):
        script = os.path.join(ROOT, "app", "diarize_cli.py")
        self.assertEqual(runtime_paths.python_command(script, "--input", "a.wav"),
                         [sys.executable, script, "--input", "a.wav"])

    def test_python_command_in_frozen_mode_uses_internal_worker(self):
        with mock.patch.object(sys, "frozen", True, create=True):
            command = runtime_paths.python_command(
                os.path.join(ROOT, "app", "diarize_cli.py"), "--input", "a.wav")
        self.assertEqual(command[0], sys.executable)
        self.assertEqual(command[1:], ["--internal-worker", "diarize_cli",
                                       "--input", "a.wav"])
        self.assertEqual(runtime_paths.worker_command("diarize_cli", "x"),
                         ["--internal-worker", "diarize_cli", "x"])

    def test_is_frozen_reflects_runtime_flag(self):
        self.assertFalse(getattr(sys, "frozen", False))
        with mock.patch.object(sys, "frozen", True, create=True):
            self.assertTrue(runtime_paths.is_frozen())
        self.assertFalse(runtime_paths.is_frozen())

    def test_single_instance_lock_rejects_second_holder(self):
        path = os.path.join(self.tmp, ".instance.lock")
        first = runtime_paths.SingleInstanceLock(path)
        second = runtime_paths.SingleInstanceLock(path)
        self.assertTrue(first.acquire())
        self.assertTrue(first.acquire(), "重复 acquire 应幂等")
        try:
            self.assertFalse(second.acquire())
        finally:
            first.release()
        self.assertFalse(first.acquired)
        self.assertTrue(second.acquire())
        second.release()
        self.assertTrue(os.path.isfile(path))

    def test_single_instance_lock_context_manager(self):
        path = os.path.join(self.tmp, ".instance.lock")
        with runtime_paths.SingleInstanceLock(path) as acquired:
            self.assertTrue(acquired)
            self.assertFalse(runtime_paths.SingleInstanceLock(path).acquire())
        with runtime_paths.SingleInstanceLock(path) as acquired:
            self.assertTrue(acquired, "退出上下文后必须释放锁")

    def test_setup_logging_is_idempotent_and_rotating(self):
        runtime_paths.configure(data_dir=self.tmp)
        logger = logging.getLogger("aivideo.test.logging")
        logger.handlers.clear()
        self.addCleanup(self._close_handlers, logger)
        runtime_paths.setup_logging(logger=logger)
        runtime_paths.setup_logging(logger=logger)
        handlers = [h for h in logger.handlers
                    if isinstance(h, logging.handlers.RotatingFileHandler)]
        self.assertEqual(len(handlers), 1, "重复调用不得叠加文件 handler")
        handler = handlers[0]
        self.assertEqual(os.path.abspath(handler.baseFilename),
                         os.path.join(self.tmp, "logs", "app.log"))
        self.assertEqual(handler.maxBytes, 5 * 1024 * 1024)
        self.assertEqual(handler.backupCount, 5)
        logger.info("hello")
        handler.flush()
        with open(handler.baseFilename, "r", encoding="utf-8") as fh:
            self.assertIn("hello", fh.read())


class EnvCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aivideo_env_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data = os.path.join(self.tmp, "data")
        self.models = os.path.join(self.data, "models")
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.models, exist_ok=True)
        self._saved_paths = (runtime_paths.PROGRAM_DIR, runtime_paths.DATA_DIR,
                             runtime_paths.CACHE_DIR, runtime_paths.MODELS_DIR)
        self.addCleanup(self._restore_paths)
        runtime_paths.configure(data_dir=self.data, models_dir=self.models)

        self.ffmpeg_rc = 0
        self.ffmpeg_stdout = ("ffmpeg version 6.1.1 Copyright (c) 2000-2023\n"
                              "configuration: --enable-gpl --enable-version3\n")
        self.gpu_count = 0
        self.gpu_exc = None
        self.gpu_name = ""
        self.run_calls = []
        self.find_map = {name: _touch(os.path.join(self.bin, name))
                         for name in ("ffmpeg", "ffprobe", "curl", "yt-dlp",
                                      "msedge", "nvidia-smi")}
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(
            env_check, "_find_executable",
            side_effect=lambda name: self.find_map.get(name, "")))
        stack.enter_context(mock.patch.object(env_check, "_run",
                                              side_effect=self._fake_run))
        stack.enter_context(mock.patch.object(env_check, "_cuda_device_count",
                                              side_effect=self._fake_count))
        stack.enter_context(mock.patch.object(env_check, "_gpu_device_name",
                                              side_effect=lambda: self.gpu_name))

        whisper = os.path.join(self.models, "large-v3")
        _touch(os.path.join(whisper, "model.bin"), b"12345678")
        _touch(os.path.join(whisper, "config.json"), b"{}")
        diar = os.path.join(self.models, "diarization")
        _touch(os.path.join(diar, "segmentation.onnx"), b"seg-data")
        _touch(os.path.join(diar, "embedding.onnx"), b"emb-data")

    def _restore_paths(self):
        (runtime_paths.PROGRAM_DIR, runtime_paths.DATA_DIR,
         runtime_paths.CACHE_DIR, runtime_paths.MODELS_DIR) = self._saved_paths

    def _fake_run(self, args, timeout=8):
        self.run_calls.append(list(args))
        if args and os.path.basename(args[0]).startswith("ffmpeg"):
            return _Proc(self.ffmpeg_rc, self.ffmpeg_stdout, "")
        return _Proc(0, "", "")

    def _fake_count(self):
        if self.gpu_exc is not None:
            raise self.gpu_exc
        return self.gpu_count

    def test_diarization_specs_pin_expected_sha256_and_revision(self):
        specs = {row["role"]: row for row in env_check.DIARIZATION_MODEL_SPECS}
        self.assertEqual(
            specs["segmentation"]["sha256"],
            "220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079")
        self.assertEqual(
            specs["embedding"]["sha256"],
            "e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25")
        self.assertEqual(
            specs["segmentation"]["revision"],
            "9403a6902bb58e3d5ae8c7e77c3422de279db2e0")
        self.assertEqual(specs["embedding"]["revision"],
                         "a8055d6daef723a6a4ecf4de233708575bf4994f")

    def test_full_report_structure_and_values(self):
        self.gpu_count = 1
        self.gpu_name = "NVIDIA GeForce RTX 4090"
        report = env_check.check_environment()

        self.assertTrue(report["ffmpeg"]["ok"])
        self.assertEqual(report["ffmpeg"]["version"], "6.1.1")
        self.assertTrue(report["ffmpeg"]["is_gpl"])
        self.assertIn("GPL", report["ffmpeg"]["license_hint"])
        for key in ("ffprobe", "curl", "yt_dlp", "edge"):
            self.assertTrue(report[key]["ok"], key)
            self.assertTrue(os.path.isfile(report[key]["path"]), key)

        self.assertTrue(report["gpu"]["cuda_available"])
        self.assertEqual(report["gpu"]["device_count"], 1)
        self.assertEqual(report["gpu"]["device_name"], "NVIDIA GeForce RTX 4090")
        self.assertEqual(report["gpu"]["recommended_device"], "cuda")
        self.assertEqual(report["gpu"]["recommended_compute"], "float16")
        self.assertEqual(report["gpu"]["fallback_reason"], "")

        names = [row["name"] for row in report["whisper_models"]]
        self.assertIn("large-v3", names)
        whisper = report["whisper_models"][0]
        self.assertGreater(whisper["size_bytes"], 0)
        self.assertTrue(whisper["complete"])

        roles = {row["role"]: row for row in report["diarization_models"]}
        self.assertFalse(report["diarization_ready"],
                         "模型存在但 SHA-256 不匹配时环境不得标记为就绪")
        for role in ("segmentation", "embedding"):
            row = roles[role]
            self.assertTrue(row["exists"])
            self.assertGreater(row["size_bytes"], 0)
            self.assertEqual(len(row["sha256"]), 64)
            self.assertFalse(row["sha256_ok"],
                             "测试用的假模型字节不应通过官方校验")
            self.assertTrue(row["source"].startswith(("https://huggingface.co/",
                                                      "https://github.com/modelscope/")))
            self.assertTrue(row["license"])
            self.assertIn("note", row)

        self.assertEqual(report["paths"]["data_dir"], self.data)
        self.assertEqual(report["paths"]["models_dir"], self.models)
        self.assertEqual(report["paths"]["work_dir"],
                         os.path.join(self.data, "work"))
        self.assertEqual(report["paths"]["logs_dir"],
                         os.path.join(self.data, "logs"))

    def test_diarization_ready_requires_matching_sha256(self):
        expected = {row["filename"]: row["sha256"]
                    for row in env_check.DIARIZATION_MODEL_SPECS}

        def matching(path):
            return expected.get(os.path.basename(path), "0" * 64)

        with mock.patch.object(env_check, "_sha256_file", side_effect=matching):
            report = env_check.check_environment()
        self.assertTrue(report["diarization_ready"])
        for row in report["diarization_models"]:
            self.assertTrue(row["sha256_ok"])

        def corrupt_embedding(path):
            if os.path.basename(path) == "embedding.onnx":
                return "0" * 64
            return expected.get(os.path.basename(path), "0" * 64)

        with mock.patch.object(env_check, "_sha256_file",
                               side_effect=corrupt_embedding):
            report = env_check.check_environment()
        self.assertFalse(report["diarization_ready"],
                         "任一模型校验失败时环境不得就绪")
        roles = {row["role"]: row for row in report["diarization_models"]}
        self.assertFalse(roles["embedding"]["sha256_ok"])
        self.assertTrue(roles["segmentation"]["sha256_ok"])

    def test_missing_ffmpeg_is_reported_without_calling_version(self):
        self.find_map.pop("ffmpeg")
        report = env_check.check_environment()
        self.assertFalse(report["ffmpeg"]["ok"])
        self.assertEqual(report["ffmpeg"]["path"], "")
        self.assertIn("未找到", report["ffmpeg"]["license_hint"])
        self.assertFalse(any(os.path.basename(call[0]).startswith("ffmpeg")
                             for call in self.run_calls if call))

    def test_ffmpeg_lgpl_and_unreadable_variants(self):
        self.ffmpeg_stdout = "ffmpeg version 7.0-static\nconfiguration: --disable-gpl\n"
        report = env_check.check_environment()
        self.assertFalse(report["ffmpeg"]["is_gpl"])
        self.assertIn("LGPL", report["ffmpeg"]["license_hint"])
        self.ffmpeg_stdout = ""
        self.ffmpeg_rc = 1
        report = env_check.check_environment()
        self.assertFalse(report["ffmpeg"]["ok"])
        self.assertIn("无法确认", report["ffmpeg"]["license_hint"])

    def test_gpu_fallbacks_are_explicit(self):
        report = env_check.check_environment()
        self.assertEqual(report["gpu"]["recommended_device"], "cpu")
        self.assertEqual(report["gpu"]["recommended_compute"], "int8")
        self.assertIn("未检测到", report["gpu"]["fallback_reason"])

        self.gpu_exc = ImportError("no ctranslate2")
        report = env_check.check_environment()
        self.assertFalse(report["gpu"]["cuda_available"])
        self.assertIn("ctranslate2", report["gpu"]["fallback_reason"])

        self.gpu_exc = RuntimeError("boom")
        report = env_check.check_environment()
        self.assertEqual(report["gpu"]["device_count"], 0)
        self.assertIn("检测失败", report["gpu"]["fallback_reason"])

    def test_whisper_and_diarization_models_missing(self):
        empty = os.path.join(self.tmp, "empty-models")
        os.makedirs(empty)
        runtime_paths.configure(models_dir=empty)
        report = env_check.check_environment()
        self.assertEqual(report["whisper_models"], [])
        self.assertFalse(report["diarization_ready"])
        for row in report["diarization_models"]:
            self.assertFalse(row["exists"])
            self.assertEqual(row["size_bytes"], 0)
            self.assertEqual(row["sha256"], "")
            self.assertFalse(row["sha256_ok"],
                             "缺失模型不得被当成校验通过")

    def test_edge_falls_back_to_standard_install_location(self):
        local = os.path.join(self.tmp, "localappdata")
        exe = _touch(os.path.join(local, "Microsoft", "Edge", "Application",
                                  "msedge.exe"))
        self.find_map.pop("msedge")
        env = {"LOCALAPPDATA": local, "PROGRAMFILES(X86)": "",
               "PROGRAMFILES": "", "PROGRAMW6432": ""}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(env_check._find_edge(), exe)

    def test_cfg_relative_and_absolute_models_paths(self):
        report = env_check.check_environment({"paths": {"models": "models"}})
        self.assertEqual(report["paths"]["models_dir"], self.models)
        absolute = os.path.join(self.tmp, "abs-models")
        os.makedirs(absolute)
        report = env_check.check_environment({"paths": {"models": absolute}})
        self.assertEqual(report["whisper_models"], [])
        self.assertEqual(report["diarization_models"][0]["path"],
                         os.path.join(absolute, "diarization", "segmentation.onnx"))

    def test_diarization_cfg_override_is_used(self):
        custom = _touch(os.path.join(self.tmp, "custom", "seg.onnx"), b"custom")
        report = env_check.check_environment({
            "diarization": {"segmentation_model": custom}})
        row = [r for r in report["diarization_models"] if r["role"] == "segmentation"][0]
        self.assertEqual(row["path"], custom)
        self.assertTrue(row["exists"])


class StorageAndCleanupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aivideo_storage_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.work = os.path.join(self.tmp, "work")
        self.db = os.path.join(self.tmp, "app.db")
        self.models = os.path.join(self.tmp, "models")
        os.makedirs(self.work, exist_ok=True)
        os.makedirs(self.models, exist_ok=True)

    def _task(self, vid, files):
        root = os.path.join(self.work, vid)
        for rel, data in files.items():
            _touch(os.path.join(root, rel), data)
        return root

    def _database(self, rows):
        conn = sqlite3.connect(self.db)
        try:
            conn.execute("CREATE TABLE videos(id TEXT, platform TEXT, source TEXT, "
                         "video_path TEXT, status TEXT)")
            conn.executemany("INSERT INTO videos VALUES(?,?,?,?,?)", rows)
            conn.commit()
        finally:
            conn.close()

    def test_storage_stats_categorizes_files_and_completed_tasks(self):
        self._task("done00000001", {
            "source.mp4": b"v" * 100,
            "audio.16k.wav": b"a" * 50,
            "frames/0001.jpg": b"f" * 30,
            "cover.jpg": b"c" * 20,
            "notes.txt": b"n" * 5,
        })
        self._task("run000000001", {"source.mp4": b"v" * 10})
        _touch(os.path.join(self.models, "large-v3", "model.bin"), b"m" * 40)
        self._database([
            ("done00000001", "youtube", "https://example.com/1", "", "done"),
            ("run000000001", "youtube", "https://example.com/2", "", "processing"),
        ])

        stats = env_check.storage_stats(self.work, self.db, self.models)
        self.assertEqual(stats["videos_bytes"], 110)
        self.assertEqual(stats["audio_bytes"], 50)
        self.assertEqual(stats["frames_bytes"], 30)
        self.assertEqual(stats["cover_bytes"], 20)
        self.assertEqual(stats["other_bytes"], 5)
        self.assertEqual(stats["work_bytes"], 215)
        self.assertEqual(stats["task_count"], 2)
        self.assertEqual(stats["models_bytes"], 40)
        self.assertGreater(stats["db_bytes"], 0)
        self.assertEqual(stats["total_bytes"],
                         stats["work_bytes"] + stats["db_bytes"] + stats["models_bytes"])
        self.assertEqual(stats["completed_tasks"], 1)
        self.assertEqual(stats["reclaimable_bytes"], 180)

    def test_storage_stats_handles_missing_paths(self):
        stats = env_check.storage_stats(os.path.join(self.tmp, "none"),
                                        os.path.join(self.tmp, "none.db"),
                                        os.path.join(self.tmp, "no-models"))
        self.assertEqual(stats["work_bytes"], 0)
        self.assertEqual(stats["db_bytes"], 0)
        self.assertEqual(stats["models_bytes"], 0)
        self.assertEqual(stats["completed_tasks"], 0)
        self.assertEqual(stats["reclaimable_bytes"], 0)

    def test_storage_stats_without_videos_table(self):
        sqlite3.connect(self.db).close()
        self._task("done00000001", {"source.mp4": b"v" * 10})
        stats = env_check.storage_stats(self.work, self.db, self.models)
        self.assertEqual(stats["videos_bytes"], 10)
        self.assertEqual(stats["completed_tasks"], 0)

    def test_cleanup_removes_media_keeps_cover_and_local_source(self):
        done = self._task("abc123abc123", {
            "source.mp4": b"v" * 100,
            "audio.16k.wav": b"a" * 50,
            "frames/a.jpg": b"f" * 30,
            "frames/sub/b.jpg": b"g" * 5,
            "cover.jpg": b"c" * 20,
            "transcript.txt": b"t" * 7,
        })
        local = self._task("local1234567", {"source.mp4": b"l" * 20})
        other = self._task("other0000001", {"source.mp4": b"o" * 9})
        external = _touch(os.path.join(self.tmp, "external", "original.mp4"), b"E" * 12)

        result = env_check.cleanup_completed_media(self.work, [
            {"id": "abc123abc123", "platform": "youtube"},
            {"id": "local1234567", "platform": "local",
             "source": external, "video_path": external},
        ])

        self.assertEqual(result["cleaned_tasks"], 2)
        self.assertEqual(result["freed_bytes"], 185 + 20)
        self.assertEqual(result["errors"], [])
        self.assertEqual(sorted(result["cleaned_ids"]), ["abc123abc123", "local1234567"])

        self.assertFalse(os.path.exists(os.path.join(done, "source.mp4")))
        self.assertFalse(os.path.exists(os.path.join(done, "audio.16k.wav")))
        self.assertFalse(os.path.exists(os.path.join(done, "frames")))
        self.assertTrue(os.path.isfile(os.path.join(done, "cover.jpg")))
        self.assertTrue(os.path.isfile(os.path.join(done, "transcript.txt")))
        self.assertFalse(os.path.exists(os.path.join(local, "source.mp4")))
        self.assertTrue(os.path.isfile(external), "本地任务的外部源文件绝不能删除")
        with open(external, "rb") as fh:
            self.assertEqual(fh.read(), b"E" * 12)
        self.assertTrue(os.path.isfile(os.path.join(other, "source.mp4")),
                        "未传入的已完成列表任务必须保留")

    def test_cleanup_respects_flags(self):
        task = self._task("abc123abc123", {
            "source.mp4": b"v" * 100,
            "audio.16k.wav": b"a" * 50,
            "frames/a.jpg": b"f" * 30,
        })
        result = env_check.cleanup_completed_media(
            self.work, [{"id": "abc123abc123"}],
            remove_video=False, remove_audio=False, remove_frames=True)
        self.assertEqual(result["freed_bytes"], 30)
        self.assertTrue(os.path.isfile(os.path.join(task, "source.mp4")))
        self.assertTrue(os.path.isfile(os.path.join(task, "audio.16k.wav")))
        self.assertFalse(os.path.exists(os.path.join(task, "frames")))

    def test_cleanup_reports_errors_without_aborting(self):
        self._task("abc123abc123", {"source.mp4": b"v" * 10,
                                    "frames/a.jpg": b"f" * 5})
        with mock.patch.object(env_check.os, "remove", side_effect=OSError("locked")):
            result = env_check.cleanup_completed_media(
                self.work, [{"id": "abc123abc123"}])
        self.assertEqual(result["cleaned_tasks"], 0)
        self.assertEqual(result["freed_bytes"], 0)
        self.assertEqual(len(result["errors"]), 2)

    def test_cleanup_rejects_path_traversal_and_missing_root(self):
        outside = _touch(os.path.join(self.tmp, "outside.mp4"), b"o")
        result = env_check.cleanup_completed_media(
            self.work, ["../outside", {"id": ""}, "bad/id"])
        self.assertEqual(result["cleaned_tasks"], 0)
        self.assertEqual(len(result["errors"]), 3)
        self.assertTrue(os.path.isfile(outside))
        missing = env_check.cleanup_completed_media(
            os.path.join(self.tmp, "missing"), [{"id": "abc123abc123"}])
        self.assertEqual(missing, {"cleaned_tasks": 0, "freed_bytes": 0,
                                   "errors": [], "cleaned_ids": []})


if __name__ == "__main__":
    unittest.main()
