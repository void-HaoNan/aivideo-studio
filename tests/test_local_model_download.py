# -*- coding: utf-8 -*-
"""本地字幕转写模型预下载：HF 缓存就绪判定、逐文件字节进度、协作取消与三端点。

全部使用临时目录、临时数据库与假的 ``hf_hub_download``；不联网、不下载
1.6 GB 模型、不启动真实服务。
"""
import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import db
import main
import model_manager

REPO_ID = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
DOWNLOAD_PATH = "/api/models/local/download"
PROGRESS_PATH = "/api/models/local/progress"
CANCEL_PATH = "/api/models/local/cancel"


def _scope(method="GET", path="/api/x", headers=None):
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": b"",
        "root_path": "",
        "headers": headers or [],
        "server": ("127.0.0.1", 8000),
        "client": ("127.0.0.1", 12345),
    }


async def _asgi_call(method="GET", path="/api/x", headers=None, body=b""):
    messages = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        messages.append(message)

    await main.app(_scope(method=method, path=path, headers=headers), receive, send)
    status = next(m["status"] for m in messages if m["type"] == "http.response.start")
    payload = b"".join(m.get("body", b"") for m in messages
                       if m["type"] == "http.response.body")
    return status, payload


class CatalogTests(unittest.TestCase):
    def test_catalog_points_at_large_v3_turbo_and_lists_files(self):
        spec = model_manager.LOCAL_ASR_MODEL
        self.assertEqual(spec["repo_id"], REPO_ID)
        self.assertGreaterEqual(int(spec["size_bytes"]), 1_600_000_000)
        names = [name for name, _size in spec["files"]]
        self.assertIn("model.bin", names)
        self.assertIn("config.json", names)
        total = sum(int(size) for _name, size in spec["files"])
        self.assertGreater(total, 1_600_000_000)
        self.assertEqual(total, int(spec["size_bytes"]))
        self.assertTrue(str(spec.get("revision") or ""))
        self.assertTrue(str(spec.get("license") or ""))


class CacheStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="local-model-cache-")
        self.addCleanup(self.temp.cleanup)
        self.models_dir = self.temp.name

    def _snapshot(self, name="0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf"):
        return os.path.join(self.models_dir, "models--mobiuslabsgmbh--"
                            "faster-whisper-large-v3-turbo", "snapshots", name)

    def test_missing_cache_is_not_ready(self):
        status = model_manager.local_transcription_model_status(self.models_dir)
        self.assertFalse(status["ready"])
        self.assertEqual(status["size_bytes"], 0)
        self.assertEqual(status["repo_id"], REPO_ID)

    def test_snapshot_with_model_bin_is_ready(self):
        snapshot = self._snapshot()
        os.makedirs(snapshot)
        with open(os.path.join(snapshot, "model.bin"), "wb") as handle:
            handle.write(b"x" * 128)
        status = model_manager.local_transcription_model_status(self.models_dir)
        self.assertTrue(status["ready"])
        self.assertEqual(status["size_bytes"], 128)
        self.assertEqual(os.path.abspath(status["path"]), os.path.abspath(snapshot))

    def test_partial_cache_without_model_bin_is_not_ready(self):
        snapshot = self._snapshot()
        os.makedirs(snapshot)
        with open(os.path.join(snapshot, "config.json"), "wb") as handle:
            handle.write(b"{}")
        self.assertFalse(
            model_manager.local_transcription_model_status(self.models_dir)["ready"])

    def test_alias_repo_cache_dir_is_recognized(self):
        """HF 仓库迁移后的 dropbox-dash 缓存目录同样算就绪。"""
        snapshot = os.path.join(
            self.models_dir, "models--dropbox-dash--faster-whisper-large-v3-turbo",
            "snapshots", "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf")
        os.makedirs(snapshot)
        with open(os.path.join(snapshot, "model.bin"), "wb") as handle:
            handle.write(b"x" * 64)
        status = model_manager.local_transcription_model_status(self.models_dir)
        self.assertTrue(status["ready"])
        self.assertEqual(status["repo_id"],
                         model_manager.LOCAL_ASR_REPO_ALIAS)
        self.assertEqual(os.path.abspath(status["path"]), os.path.abspath(snapshot))


class LocalSnapshotResolutionTests(unittest.TestCase):
    """本地缓存直连加载：缺 refs/main、仓库别名与离线都不应再触发联网解析。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="local-model-snap-")
        self.addCleanup(self.temp.cleanup)
        self.models_dir = self.temp.name
        self.revision = model_manager.LOCAL_ASR_MODEL["revision"]
        self.snapshot = os.path.join(
            self.models_dir, "models--mobiuslabsgmbh--faster-whisper-large-v3-turbo",
            "snapshots", self.revision)
        os.makedirs(self.snapshot)
        with open(os.path.join(self.snapshot, "model.bin"), "wb") as handle:
            handle.write(b"x" * 64)

    def test_resolve_returns_snapshot_dir_without_refs_main(self):
        path = model_manager.resolve_local_transcription_model(
            self.models_dir, "large-v3-turbo")
        self.assertEqual(os.path.abspath(path), os.path.abspath(self.snapshot))

    def test_ensure_refs_main_writes_commit_and_is_idempotent(self):
        ref_path = os.path.join(
            self.models_dir, "models--mobiuslabsgmbh--faster-whisper-large-v3-turbo",
            "refs", "main")
        self.assertFalse(os.path.exists(ref_path))
        written = model_manager.ensure_local_transcription_refs(self.models_dir)
        self.assertEqual(written, [ref_path])
        with open(ref_path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), self.revision)
        self.assertEqual(
            model_manager.ensure_local_transcription_refs(self.models_dir), [])

    def test_transcribe_passes_local_snapshot_path(self):
        audit_wav = os.path.join(self.models_dir, "a.wav")
        with open(audit_wav, "wb") as handle:
            handle.write(b"RIFF" + b"\x00" * 64)
        captured = []

        class _Model:
            def transcribe(self, audio, **kwargs):
                class _Seg:
                    start, end, text = 0.0, 1.0, "第一段"
                class _Info:
                    duration = 1.0
                    language = "zh"
                return iter([_Seg()]), _Info()

        def factory(name, device, compute_type, download_root):
            captured.append(name)
            return _Model()

        fake = types.ModuleType("faster_whisper")
        fake.WhisperModel = factory
        import asr_backends
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"), \
                mock.patch.object(asr_backends, "probe_cuda", return_value={
                    "available": False, "reason": "无 GPU",
                    "device": "cpu", "compute": "int8"}):
            result = asr_backends.transcribe_local(
                audit_wav, {"model": "large-v3-turbo", "asr_device": "auto"},
                self.models_dir)
        self.assertEqual(captured, [os.path.abspath(self.snapshot)])
        self.assertEqual(result["segments"][0]["text"], "第一段")
        self.assertTrue(os.path.isfile(os.path.join(
            os.path.dirname(os.path.dirname(self.snapshot)), "refs", "main")))

    def test_hub_access_error_is_not_reported_as_cuda_failure(self):
        audit_wav = os.path.join(self.models_dir, "b.wav")
        with open(audit_wav, "wb") as handle:
            handle.write(b"RIFF" + b"\x00" * 64)
        calls = []

        class _LocalEntryNotFoundError(Exception):
            pass
        _LocalEntryNotFoundError.__module__ = "huggingface_hub.errors"

        def factory(name, device, compute_type, download_root):
            calls.append((name, device))
            raise _LocalEntryNotFoundError(
                "Cannot find an appropriate cached snapshot folder")

        fake = types.ModuleType("faster_whisper")
        fake.WhisperModel = factory
        import asr_backends
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(asr_backends, "_MODEL_CACHE", {}), \
                mock.patch.object(asr_backends, "_setup_cuda_dlls"), \
                mock.patch.object(asr_backends, "_resolve_local_model_source",
                                  return_value="large-v3-turbo"), \
                mock.patch.object(asr_backends, "probe_cuda", return_value={
                    "available": True, "reason": "",
                    "device": "cuda", "compute": "float16"}):
            with self.assertRaises(asr_backends.ASRRequestError) as ctx:
                asr_backends.transcribe_local(
                    audit_wav,
                    {"model": "large-v3-turbo", "asr_device": "auto"},
                    self.models_dir)
        self.assertEqual(len(calls), 1, "模型访问失败不应再回退 CPU 重试")
        self.assertEqual(calls[0][1], "cuda")
        message = str(ctx.exception)
        self.assertIn("本地转写模型", message)
        self.assertNotIn("CUDA 初始化失败", message)


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="local-model-dl-")
        self.addCleanup(self.temp.cleanup)
        self.models_dir = self.temp.name

    def _cache_dir(self):
        return os.path.join(self.models_dir,
                            "models--mobiuslabsgmbh--faster-whisper-large-v3-turbo")

    def _fake_hf(self, sizes, residue=False, fail_on=None, hook=None):
        calls = []

        def fake(repo_id, filename, **kwargs):
            calls.append({"repo_id": repo_id, "filename": filename,
                          "kwargs": kwargs})
            if fail_on == filename:
                raise OSError("network down")
            if residue:
                blobs = os.path.join(kwargs["cache_dir"], "blobs")
                os.makedirs(blobs, exist_ok=True)
                with open(os.path.join(blobs, "deadbeef.incomplete"), "wb") as handle:
                    handle.write(b"partial")
            size = sizes[filename]
            if hook is not None:
                hook(filename)
            tqdm_class = kwargs.get("tqdm_class")
            if tqdm_class is not None:
                bar = tqdm_class(total=size, disable=True)
                bar.update(size // 2)
                bar.update(size - size // 2)
                bar.close()
            return os.path.join(kwargs["cache_dir"], "snapshots",
                                model_manager.LOCAL_ASR_MODEL["revision"], filename)

        return calls, fake

    def _sizes(self):
        return {name: int(size) for name, size in model_manager.LOCAL_ASR_MODEL["files"]}

    def test_download_reports_cumulative_byte_progress(self):
        sizes = self._sizes()
        total = sum(sizes.values())
        calls, fake = self._fake_hf(sizes)
        events = []
        with mock.patch("huggingface_hub.hf_hub_download", side_effect=fake):
            result = model_manager.download_local_transcription_model(
                self.models_dir, on_progress=events.append)
        self.assertEqual([call["filename"] for call in calls],
                         [name for name, _size in model_manager.LOCAL_ASR_MODEL["files"]])
        for call in calls:
            self.assertEqual(call["repo_id"], REPO_ID)
            self.assertEqual(call["kwargs"]["cache_dir"], self.models_dir)
            self.assertEqual(call["kwargs"]["revision"],
                             model_manager.LOCAL_ASR_MODEL["revision"])
        self.assertGreaterEqual(len(events), 2)
        downloaded = [item["downloaded_bytes"] for item in events]
        self.assertEqual(downloaded, sorted(downloaded))
        self.assertTrue(all(item["total_bytes"] == total for item in events))
        self.assertEqual(events[-1]["downloaded_bytes"], total)
        self.assertEqual(events[-1]["percent"], 100.0)
        self.assertTrue(any(0 < item["percent"] < 100 for item in events))
        self.assertEqual(result["size_bytes"], total)
        self.assertEqual(len(result["files"]), len(sizes))

    def test_download_cancel_raises_and_cleans_incomplete(self):
        sizes = self._sizes()
        _calls, fake = self._fake_hf(sizes, residue=True)
        stop = threading.Event()

        def on_progress(payload):
            if payload["percent"] >= 30:
                stop.set()

        with mock.patch("huggingface_hub.hf_hub_download", side_effect=fake):
            with self.assertRaises(model_manager.DownloadCancelled):
                model_manager.download_local_transcription_model(
                    self.models_dir, on_progress=on_progress,
                    should_stop=stop.is_set)
        leftovers = []
        for dirpath, _dirs, files in os.walk(self._cache_dir()):
            leftovers.extend(name for name in files if name.endswith(".incomplete"))
        self.assertEqual(leftovers, [])

    def test_download_failure_propagates_and_cleans_incomplete(self):
        sizes = self._sizes()
        _calls, fake = self._fake_hf(sizes, residue=True, fail_on="model.bin")
        with mock.patch("huggingface_hub.hf_hub_download", side_effect=fake):
            with self.assertRaises(OSError):
                model_manager.download_local_transcription_model(self.models_dir)
        leftovers = []
        for dirpath, _dirs, files in os.walk(self._cache_dir()):
            leftovers.extend(name for name in files if name.endswith(".incomplete"))
        self.assertEqual(leftovers, [])

    def test_download_stops_before_first_file_when_cancelled(self):
        called = []
        with mock.patch("huggingface_hub.hf_hub_download",
                        side_effect=lambda *a, **k: called.append(k)):
            with self.assertRaises(model_manager.DownloadCancelled):
                model_manager.download_local_transcription_model(
                    self.models_dir, should_stop=lambda: True)
        self.assertEqual(called, [])

    def test_download_reuses_ready_alias_cache_without_network(self):
        snapshot = os.path.join(
            self.models_dir, "models--dropbox-dash--faster-whisper-large-v3-turbo",
            "snapshots", model_manager.LOCAL_ASR_MODEL["revision"])
        os.makedirs(snapshot)
        for name, _size in model_manager.LOCAL_ASR_MODEL["files"]:
            with open(os.path.join(snapshot, name), "wb") as handle:
                handle.write(b"x")
        called = []
        with mock.patch("huggingface_hub.hf_hub_download",
                        side_effect=lambda *a, **k: called.append(k)):
            result = model_manager.download_local_transcription_model(
                self.models_dir)
        self.assertEqual(called, [])
        self.assertTrue(result.get("skipped"))
        self.assertEqual(result["repo_id"], model_manager.LOCAL_ASR_REPO_ALIAS)
        ref = os.path.join(
            self.models_dir, "models--dropbox-dash--faster-whisper-large-v3-turbo",
            "refs", "main")
        self.assertTrue(os.path.isfile(ref))

    def test_download_writes_refs_main_after_success(self):
        sizes = self._sizes()
        created = []

        def fake(repo_id, filename, **kwargs):
            folder = "models--" + repo_id.replace("/", "--")
            snap = os.path.join(kwargs["cache_dir"], folder, "snapshots",
                                model_manager.LOCAL_ASR_MODEL["revision"])
            os.makedirs(snap, exist_ok=True)
            path = os.path.join(snap, filename)
            with open(path, "wb") as handle:
                handle.write(b"x" * min(64, sizes[filename]))
            created.append(path)
            return path

        with mock.patch("huggingface_hub.hf_hub_download", side_effect=fake):
            model_manager.download_local_transcription_model(self.models_dir)
        ref = os.path.join(self._cache_dir(), "refs", "main")
        with open(ref, encoding="utf-8") as handle:
            self.assertEqual(handle.read(),
                             model_manager.LOCAL_ASR_MODEL["revision"])


class LocalModelApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="local-model-api-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        self.old_base = main.BASE
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        main.BASE = self.temp.name
        self.addCleanup(self._restore)
        env = mock.patch.dict(os.environ, {"AIVIDEO_APP_TOKEN": ""})
        env.start()
        self.addCleanup(env.stop)
        with main._LOCAL_MODEL_LOCK:
            main._LOCAL_MODEL_PROGRESS.update(
                status="idle", percent=0.0, downloaded_bytes=0, total_bytes=0,
                file="", files=[], error="", cancelled=False, ready=False,
                started_at="", finished_at="")
        main._LOCAL_MODEL_CANCEL.clear()
        db.init()

    def _restore(self):
        db.DB_PATH = self.old_db_path
        main.BASE = self.old_base
        main._LOCAL_MODEL_CANCEL.clear()

    def _models_dir(self):
        return os.path.join(self.temp.name, "models")

    def _wait_terminal(self, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            progress = main.local_model_download_progress()
            if progress["status"] != "running":
                return progress
            time.sleep(0.01)
        return main.local_model_download_progress()

    def test_download_runs_in_background_and_progress_reaches_done(self):
        def fake_download(models_dir, on_progress=None, should_stop=None, **kwargs):
            on_progress({"file": "model.bin", "downloaded_bytes": 800,
                         "total_bytes": 1600, "percent": 50.0})
            snapshot = os.path.join(
                models_dir, "models--mobiuslabsgmbh--faster-whisper-large-v3-turbo",
                "snapshots", "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf")
            os.makedirs(snapshot, exist_ok=True)
            with open(os.path.join(snapshot, "model.bin"), "wb") as handle:
                handle.write(b"x" * 64)
            return {"repo_id": REPO_ID, "size_bytes": 1600,
                    "files": [{"file": "model.bin", "path": "x", "bytes": 64}]}

        with mock.patch.object(main, "_models_root", return_value=self._models_dir()), \
                mock.patch.object(main.model_manager,
                                  "download_local_transcription_model",
                                  side_effect=fake_download):
            status, payload = asyncio.run(_asgi_call(
                "POST", DOWNLOAD_PATH, [(b"host", b"127.0.0.1:8000")]))
            self.assertEqual(status, 200)
            data = json.loads(payload)
            self.assertTrue(data["started"])
            progress = self._wait_terminal()
        self.assertEqual(progress["status"], "done")
        self.assertEqual(progress["percent"], 100.0)
        self.assertFalse(progress["cancelled"])
        self.assertTrue(progress["ready"])
        self.assertEqual(len(progress["files"]), 1)

        status, payload = asyncio.run(_asgi_call(
            "GET", PROGRESS_PATH, [(b"host", b"127.0.0.1:8000")]))
        self.assertEqual(status, 200)
        data = json.loads(payload)
        self.assertEqual(data["status"], "done")
        for key in ("downloaded_bytes", "total_bytes", "error", "cancelled"):
            self.assertIn(key, data)

    def test_second_download_while_running_is_409(self):
        entered = threading.Event()
        release = threading.Event()

        def fake_download(models_dir, on_progress=None, should_stop=None, **kwargs):
            entered.set()
            release.wait(5)
            return {"files": [], "size_bytes": 0}

        with mock.patch.object(main, "_models_root", return_value=self._models_dir()), \
                mock.patch.object(main.model_manager,
                                  "download_local_transcription_model",
                                  side_effect=fake_download):
            self.assertTrue(main.download_local_model()["started"])
            self.assertTrue(entered.wait(5))
            status, payload = asyncio.run(_asgi_call(
                "POST", DOWNLOAD_PATH, [(b"host", b"127.0.0.1:8000")]))
            self.assertEqual(status, 409)
            self.assertIn("正在下载", json.loads(payload)["detail"])
            release.set()
            progress = self._wait_terminal()
        self.assertEqual(progress["status"], "done")

    def test_cancel_running_download_marks_failed_cancelled(self):
        def fake_download(models_dir, on_progress=None, should_stop=None, **kwargs):
            on_progress({"file": "model.bin", "downloaded_bytes": 1600,
                         "total_bytes": 3200, "percent": 50.0})
            deadline = time.time() + 5
            while time.time() < deadline:
                if callable(should_stop) and should_stop():
                    raise main.model_manager.DownloadCancelled("已取消")
                time.sleep(0.005)
            raise AssertionError("取消标志未在 5 秒内生效")

        with mock.patch.object(main, "_models_root", return_value=self._models_dir()), \
                mock.patch.object(main.model_manager,
                                  "download_local_transcription_model",
                                  side_effect=fake_download):
            main.download_local_model()
            status, payload = asyncio.run(_asgi_call(
                "POST", CANCEL_PATH, [(b"host", b"127.0.0.1:8000")]))
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(payload)["cancelled"])
            self.assertTrue(main._LOCAL_MODEL_CANCEL.is_set())
            progress = self._wait_terminal()
        self.assertEqual(progress["status"], "failed")
        self.assertTrue(progress["cancelled"])
        self.assertEqual(progress["percent"], 50.0)
        self.assertIn("已取消", progress["error"])

    def test_cancel_when_idle_is_a_noop(self):
        status, payload = asyncio.run(_asgi_call(
            "POST", CANCEL_PATH, [(b"host", b"127.0.0.1:8000")]))
        self.assertEqual(status, 200)
        data = json.loads(payload)
        self.assertFalse(data["cancelled"])
        self.assertFalse(main._LOCAL_MODEL_CANCEL.is_set())

    def test_download_failure_is_reported_in_progress(self):
        with mock.patch.object(main, "_models_root", return_value=self._models_dir()), \
                mock.patch.object(main.model_manager,
                                  "download_local_transcription_model",
                                  side_effect=OSError("network down")):
            main.download_local_model()
            progress = self._wait_terminal()
        self.assertEqual(progress["status"], "failed")
        self.assertFalse(progress["cancelled"])
        self.assertIn("network down", progress["error"])

    def test_endpoints_require_token_when_configured(self):
        with mock.patch.dict(os.environ, {"AIVIDEO_APP_TOKEN": "shell-token"}):
            status, _ = asyncio.run(_asgi_call(
                "POST", DOWNLOAD_PATH, [(b"host", b"127.0.0.1:8000")]))
            self.assertEqual(status, 403)
            status, _ = asyncio.run(_asgi_call(
                "GET", PROGRESS_PATH, [(b"host", b"127.0.0.1:8000")]))
            self.assertEqual(status, 403)
            status, _ = asyncio.run(_asgi_call(
                "POST", CANCEL_PATH, [(b"host", b"127.0.0.1:8000")]))
            self.assertEqual(status, 403)


if __name__ == "__main__":
    unittest.main()
