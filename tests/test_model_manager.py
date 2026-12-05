# -*- coding: utf-8 -*-
"""说话人分离模型按需下载与 Whisper 进度追踪的离线测试（不联网）。"""
import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import model_manager


class _Response:
    """可指定 Content-Length 的流式响应替身。"""

    def __init__(self, data, content_length=None):
        self._data = data
        self._pos = 0
        self.headers = {}
        if content_length is not False:
            self.headers["Content-Length"] = str(
                len(data) if content_length is None else content_length)

    def read(self, size=-1):
        if size is None or size < 0:
            chunk = self._data[self._pos:]
            self._pos = len(self._data)
            return chunk
        chunk = self._data[self._pos:self._pos + size]
        self._pos += len(chunk)
        return chunk

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _spec(filename, url, data, sha=None, size=None):
    return {
        "filename": filename,
        "url": url,
        "source": "测试来源 " + filename,
        "license": "MIT" if "seg" in filename else "Apache-2.0",
        "license_url": "https://licenses.example/" + filename,
        "attribution": "归属声明 " + filename,
        "sha256": hashlib.sha256(data).hexdigest() if sha is None else sha,
        "size_bytes": len(data) if size is None else size,
    }


class DiarizationCatalogTest(unittest.TestCase):
    def test_catalog_contains_two_models_with_license_and_source(self):
        self.assertEqual(set(model_manager.DIARIZATION_CATALOG),
                         {"segmentation", "embedding"})
        seg = model_manager.DIARIZATION_CATALOG["segmentation"]
        emb = model_manager.DIARIZATION_CATALOG["embedding"]
        self.assertEqual(seg["filename"], "segmentation.onnx")
        self.assertEqual(emb["filename"], "embedding.onnx")
        self.assertEqual(seg["license"], "MIT")
        self.assertEqual(emb["license"], "Apache-2.0")
        for spec in (seg, emb):
            self.assertTrue(spec["url"].startswith("https://"))
            self.assertTrue(spec["license_url"].startswith("https://"))
            self.assertTrue(spec["source"])
            self.assertTrue(spec["attribution"])
            self.assertIn("sha256", spec)
            self.assertGreater(spec["size_bytes"], 0)

    def test_catalog_pins_official_sha256_and_immutable_revision(self):
        seg = model_manager.DIARIZATION_CATALOG["segmentation"]
        emb = model_manager.DIARIZATION_CATALOG["embedding"]
        self.assertEqual(
            seg["sha256"],
            "220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079")
        self.assertEqual(
            emb["sha256"],
            "e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25")
        self.assertEqual(
            seg["revision"],
            "9403a6902bb58e3d5ae8c7e77c3422de279db2e0")
        self.assertIn("/resolve/" + seg["revision"] + "/", seg["url"])
        # GitHub Release 资产只能按可变 tag 下载（release 的 immutable=false），
        # embedding 改用 sherpa-onnx 维护者同步的 HF 仓库，并锁定真实 commit。
        self.assertEqual(emb["revision"],
                         "a8055d6daef723a6a4ecf4de233708575bf4994f")
        self.assertRegex(emb["revision"], r"^[0-9a-f]{40}$")
        self.assertNotEqual(emb["revision"], "speaker-recongition-models")
        self.assertIn("/resolve/" + emb["revision"] + "/", emb["url"])
        self.assertTrue(emb["url"].startswith(
            "https://huggingface.co/csukuangfj/speaker-embedding-models/"))


class VerifyModelFileTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-model-verify-")
        self.addCleanup(self.temp.cleanup)

    def _catalog(self, data, sha=None):
        return {"embedding": _spec("embedding.onnx", "https://models.example/emb.onnx",
                                   data, sha=sha)}

    def _write(self, data):
        path = os.path.join(self.temp.name, "embedding.onnx")
        with open(path, "wb") as handle:
            handle.write(data)
        return path

    def test_matching_hash_passes(self):
        data = b"verified-embedding"
        path = self._write(data)
        result = model_manager.verify_model_file(
            path, "embedding", catalog=self._catalog(data))
        self.assertEqual(result["file"], "embedding.onnx")
        self.assertEqual(result["sha256"], hashlib.sha256(data).hexdigest())

    def test_corrupt_file_is_rejected(self):
        path = self._write(b"corrupt")
        with self.assertRaises(model_manager.ChecksumMismatch):
            model_manager.verify_model_file(
                path, "embedding", catalog=self._catalog(b"expected"))

    def test_missing_file_is_rejected(self):
        with self.assertRaises(model_manager.ModelFileMissing):
            model_manager.verify_model_file(
                os.path.join(self.temp.name, "missing.onnx"), "embedding",
                catalog=self._catalog(b"expected"))

    def test_unpinned_hash_fails_closed(self):
        path = self._write(b"anything")
        with self.assertRaises(model_manager.ChecksumUnavailable):
            model_manager.verify_model_file(
                path, "embedding", catalog=self._catalog(b"anything", sha=""))


class DownloadDiarizationModelsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-model-manager-")
        self.addCleanup(self.temp.cleanup)
        self.models_dir = os.path.join(self.temp.name, "models")
        self.target = os.path.join(self.models_dir, "diarization")

    def _catalog(self, seg_data, emb_data, seg_sha=None, emb_sha=None):
        return {
            "segmentation": _spec("segmentation.onnx",
                                  "https://models.example/seg.onnx",
                                  seg_data, sha=seg_sha),
            "embedding": _spec("embedding.onnx",
                               "https://models.example/emb.onnx",
                               emb_data, sha=emb_sha),
        }

    def _fake_urlopen(self, mapping):
        def fake(request, timeout):
            data = mapping[request.full_url]
            return _Response(data)
        return mock.patch.object(model_manager.urllib.request, "urlopen",
                                 side_effect=fake)

    def test_requires_explicit_consent_and_touches_no_filesystem(self):
        with self.assertRaises(model_manager.ConsentRequired):
            model_manager.download_diarization_models(self.models_dir)
        self.assertFalse(os.path.exists(self.models_dir))

    def test_streams_to_part_then_atomically_replaces_and_writes_notice(self):
        seg_data = b"segmentation-bytes" * 64
        emb_data = b"embedding-bytes" * 64
        catalog = self._catalog(seg_data, emb_data)
        progress = []

        with self._fake_urlopen({
            "https://models.example/seg.onnx": seg_data,
            "https://models.example/emb.onnx": emb_data,
        }):
            results = model_manager.download_diarization_models(
                self.models_dir, on_progress=progress.append,
                consent_accepted=True, catalog=catalog)

        self.assertEqual(len(results), 2)
        self.assertFalse(any(item["skipped"] for item in results))
        for name, data in (("segmentation.onnx", seg_data),
                           ("embedding.onnx", emb_data)):
            path = os.path.join(self.target, name)
            with open(path, "rb") as handle:
                self.assertEqual(handle.read(), data)
            self.assertFalse(os.path.exists(path + ".part"))
        self.assertTrue(progress)
        for payload in progress:
            self.assertEqual(set(payload), {"file", "downloaded_bytes",
                                            "total_bytes", "percent"})
            self.assertLessEqual(payload["percent"], 100.0)
            self.assertIn(payload["file"], ("segmentation.onnx", "embedding.onnx"))

        notice_path = os.path.join(self.target, model_manager.LICENSE_NOTICE_NAME)
        with open(notice_path, encoding="utf-8") as handle:
            notice = handle.read()
        for text in ("测试来源 segmentation.onnx",
                     "测试来源 embedding.onnx",
                     "MIT", "Apache-2.0",
                     "https://models.example/seg.onnx",
                     "归属声明 segmentation.onnx"):
            self.assertIn(text, notice)
        self.assertFalse(os.path.exists(notice_path + ".tmp"))

    def test_checksum_mismatch_leaves_no_partial_or_final_file(self):
        data = b"corrupt-me"
        catalog = self._catalog(data, b"ok", seg_sha="0" * 64)
        with self._fake_urlopen({
            "https://models.example/seg.onnx": data,
            "https://models.example/emb.onnx": b"ok",
        }):
            with self.assertRaises(model_manager.ChecksumMismatch):
                model_manager.download_diarization_models(
                    self.models_dir, consent_accepted=True, catalog=catalog)
        self.assertFalse(os.path.exists(os.path.join(self.target, "segmentation.onnx")))
        self.assertFalse(os.path.exists(os.path.join(self.target,
                                                    "segmentation.onnx.part")))

    def test_incomplete_download_does_not_replace_final_file(self):
        data = b"short"
        catalog = self._catalog(data, b"ok")
        with mock.patch.object(
                model_manager.urllib.request, "urlopen",
                side_effect=lambda request, timeout: _Response(
                    data if "seg" in request.full_url else b"ok",
                    content_length=len(data) + 10)):
            with self.assertRaises(model_manager.IncompleteDownload):
                model_manager.download_diarization_models(
                    self.models_dir, consent_accepted=True, catalog=catalog)
        self.assertFalse(os.path.exists(os.path.join(self.target, "segmentation.onnx")))
        self.assertFalse(os.path.exists(os.path.join(self.target,
                                                    "segmentation.onnx.part")))

    def test_should_stop_cancels_and_cleans_part(self):
        data = b"x" * (2 * 1024 * 1024)
        catalog = self._catalog(data, b"ok")
        checks = {"n": 0}

        def should_stop():
            checks["n"] += 1
            return checks["n"] > 1   # 第一次放行，进入读取循环后立即取消

        with self._fake_urlopen({
            "https://models.example/seg.onnx": data,
            "https://models.example/emb.onnx": b"ok",
        }):
            with self.assertRaises(model_manager.DownloadCancelled):
                model_manager.download_diarization_models(
                    self.models_dir, consent_accepted=True, catalog=catalog,
                    should_stop=should_stop)
        self.assertFalse(os.path.exists(os.path.join(self.target, "segmentation.onnx")))
        self.assertFalse(os.path.exists(os.path.join(self.target,
                                                    "segmentation.onnx.part")))

    def test_missing_content_length_uses_recommended_size_only_for_progress(self):
        seg_data = b"no-length-seg"
        emb_data = b"no-length-emb"
        catalog = self._catalog(seg_data, emb_data)
        progress = []

        with mock.patch.object(model_manager.urllib.request, "urlopen",
                               side_effect=lambda request, timeout: _Response(
                                   seg_data if "seg" in request.full_url else emb_data,
                                   content_length=False)):
            results = model_manager.download_diarization_models(
                self.models_dir, on_progress=progress.append,
                consent_accepted=True, catalog=catalog)

        self.assertEqual(len(results), 2)
        self.assertTrue(all(not item["skipped"] for item in results))
        self.assertTrue(all(payload["total_bytes"] > 0 for payload in progress))

    def test_existing_valid_file_is_skipped_without_network(self):
        seg_data = b"already-there"
        emb_data = b"embedding-there"
        os.makedirs(self.target)
        for name, data in (("segmentation.onnx", seg_data),
                           ("embedding.onnx", emb_data)):
            with open(os.path.join(self.target, name), "wb") as handle:
                handle.write(data)
        catalog = self._catalog(seg_data, emb_data)
        with mock.patch.object(model_manager.urllib.request, "urlopen",
                               side_effect=AssertionError("不得发起下载")):
            results = model_manager.download_diarization_models(
                self.models_dir, consent_accepted=True, catalog=catalog)
        self.assertTrue(all(item["skipped"] for item in results))
        self.assertTrue(os.path.isfile(os.path.join(
            self.target, model_manager.LICENSE_NOTICE_NAME)))

    def test_empty_checksum_fails_closed_without_network(self):
        catalog = self._catalog(b"segmentation", b"embedding", seg_sha="",
                                emb_sha="")
        with mock.patch.object(model_manager.urllib.request, "urlopen",
                               side_effect=AssertionError("空哈希不得下载")):
            with self.assertRaises(model_manager.ChecksumUnavailable) as caught:
                model_manager.download_diarization_models(
                    self.models_dir, consent_accepted=True, catalog=catalog)
        self.assertIn("segmentation.onnx", str(caught.exception))
        self.assertFalse(os.path.exists(os.path.join(
            self.target, "segmentation.onnx")))

    def test_empty_checksum_refuses_existing_file(self):
        data = b"already-there"
        os.makedirs(self.target)
        with open(os.path.join(self.target, "segmentation.onnx"), "wb") as handle:
            handle.write(data)
        catalog = self._catalog(data, b"emb", seg_sha="")
        with mock.patch.object(model_manager.urllib.request, "urlopen",
                               side_effect=AssertionError("空哈希不得下载")):
            with self.assertRaises(model_manager.ChecksumUnavailable):
                model_manager.download_diarization_models(
                    self.models_dir, consent_accepted=True, catalog=catalog)

    def test_existing_corrupt_file_is_downloaded_again(self):
        good = b"good-bytes"
        bad = b"bad"
        os.makedirs(self.target)
        with open(os.path.join(self.target, "segmentation.onnx"), "wb") as handle:
            handle.write(bad)
        catalog = self._catalog(good, b"ok")
        with self._fake_urlopen({
            "https://models.example/seg.onnx": good,
            "https://models.example/emb.onnx": b"ok",
        }):
            results = model_manager.download_diarization_models(
                self.models_dir, consent_accepted=True, catalog=catalog)
        self.assertFalse(results[0]["skipped"])
        with open(os.path.join(self.target, "segmentation.onnx"), "rb") as handle:
            self.assertEqual(handle.read(), good)


class WhisperDownloadTrackerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-whisper-tracker-")
        self.addCleanup(self.temp.cleanup)
        self.root = self.temp.name

    def _write(self, relative, size):
        path = os.path.join(self.root, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(b"x" * size)
        return path

    def test_initial_snapshot_of_complete_cache_reports_nothing(self):
        # pipeline 每次本地 ASR 都会启动 tracker；模型早已缓存时必须保持安静，
        # 否则前端每次都会显示“本地模型下载完成”。
        self._write(os.path.join("models--Systran--faster-whisper-tiny",
                                 "blobs", "part1"), 1000)
        events = []
        tracker = model_manager.WhisperDownloadTracker(
            self.root, on_progress=events.append, expected_bytes=1000)

        first = tracker.poll(now=10.0)
        self.assertEqual(first["downloaded_bytes"], 1000)
        self.assertEqual(first["percent"], 100.0)
        self.assertEqual(events, [], "首次快照只建立基线，不触发回调")

        tracker.poll(now=11.0)
        self.assertEqual(events, [], "缓存不变时重复 poll 也不触发回调")

    def test_reports_progress_and_speed_from_models_cache_growth(self):
        self._write(os.path.join("models--Systran--faster-whisper-tiny",
                                 "blobs", "part1"), 100)
        self._write(os.path.join("other", "ignored.bin"), 9999)
        events = []
        tracker = model_manager.WhisperDownloadTracker(
            self.root, on_progress=events.append, expected_bytes=1000)

        baseline = tracker.poll(now=10.0)
        self.assertEqual(baseline["downloaded_bytes"], 100)
        self.assertEqual(baseline["expected_bytes"], 1000)
        self.assertEqual(baseline["percent"], 10.0)
        self.assertEqual(baseline["speed_bps"], 0.0)
        self.assertEqual(events, [])

        self._write(os.path.join("models--Systran--faster-whisper-tiny",
                                 "blobs", "part2"), 100)
        second = tracker.poll(now=12.0)
        self.assertEqual(second["downloaded_bytes"], 200)
        self.assertEqual(second["percent"], 20.0)
        self.assertEqual(second["speed_bps"], 50.0)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["downloaded_bytes"], 200)
        self.assertEqual(events[0]["percent"], 20.0)
        self.assertEqual(events[0]["speed_bps"], 50.0)

        third = tracker.poll(now=13.0)
        self.assertEqual(third["downloaded_bytes"], 200)
        self.assertEqual(third["speed_bps"], 0.0)
        self.assertEqual(len(events), 1, "字节未变化时不重复回调")

    def test_growth_to_full_size_still_reports_completion(self):
        path = self._write(os.path.join("models--Systran--faster-whisper-tiny",
                                        "blobs", "part1"), 400)
        events = []
        tracker = model_manager.WhisperDownloadTracker(
            self.root, on_progress=events.append, expected_bytes=1000)

        tracker.poll(now=0.0)               # 基线：400/1000，不上报
        self.assertEqual(events, [])

        with open(path, "wb") as handle:    # 真实增长到成品大小
            handle.write(b"x" * 1000)
        done = tracker.poll(now=2.0)
        self.assertEqual(done["percent"], 100.0)
        self.assertEqual(len(events), 1, "增长到 100% 必须上报完成")
        self.assertEqual(events[0]["downloaded_bytes"], 1000)
        self.assertEqual(events[0]["percent"], 100.0)
        self.assertEqual(events[0]["speed_bps"], 300.0)

        tracker.poll(now=3.0)
        self.assertEqual(len(events), 1, "完成后缓存不变不再重复上报")

    def test_download_from_empty_cache_reports_after_baseline(self):
        events = []
        tracker = model_manager.WhisperDownloadTracker(
            self.root, on_progress=events.append, expected_bytes=1000)

        empty = tracker.poll(now=0.0)
        self.assertEqual(empty["downloaded_bytes"], 0)
        self.assertEqual(events, [], "空缓存首次扫描同样只建立基线")

        rel = os.path.join("models--Systran--faster-whisper-tiny",
                           "blobs", "part1")
        self._write(rel, 250)
        quarter = tracker.poll(now=1.0)
        self.assertEqual(quarter["percent"], 25.0)
        self.assertEqual(len(events), 1)

        self._write(rel, 750)
        tracker.poll(now=2.0)
        self.assertEqual(events[-1]["percent"], 75.0)

        self._write(rel, 1000)
        tracker.poll(now=3.0)
        self.assertEqual(events[-1]["percent"], 100.0)
        self.assertEqual(len(events), 3)

    def test_cache_shrink_never_reports_backwards_progress(self):
        rel = os.path.join("models--Systran--faster-whisper-tiny",
                           "blobs", "part1")
        self._write(rel, 500)
        events = []
        tracker = model_manager.WhisperDownloadTracker(
            self.root, on_progress=events.append, expected_bytes=1000)

        tracker.poll(now=0.0)               # 基线 500
        self._write(rel, 300)               # 缓存回退（例如清理临时文件）
        shrunk = tracker.poll(now=1.0)
        self.assertEqual(shrunk["downloaded_bytes"], 300)
        self.assertEqual(shrunk["percent"], 30.0, "payload 仍反映真实字节数")
        self.assertEqual(events, [], "回退不上报倒退进度")

        self._write(rel, 400)               # 仍未超过已上报的 500
        tracker.poll(now=2.0)
        self.assertEqual(events, [])

        self._write(rel, 600)               # 超过历史最高值才继续上报
        tracker.poll(now=3.0)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["downloaded_bytes"], 600)

    def test_background_tracker_on_complete_cache_emits_nothing(self):
        self._write(os.path.join("models--Systran--faster-whisper-tiny",
                                 "blobs", "part1"), 1000)
        events = []
        tracker = model_manager.WhisperDownloadTracker(
            self.root, on_progress=events.append, expected_bytes=1000,
            interval=0.02)
        tracker.start()
        try:
            time.sleep(0.15)
        finally:
            tracker.stop()
        self.assertEqual(events, [])

    def test_infers_expected_size_from_repo_name_and_caps_percent(self):
        path = self._write(os.path.join("models--Systran--faster-whisper-tiny",
                                        "snapshot", "model.bin"), 1_000_000)
        tracker = model_manager.WhisperDownloadTracker(self.root)
        first = tracker.poll(now=1.0)
        self.assertEqual(first["expected_bytes"],
                         dict(model_manager.WHISPER_MODEL_SIZE_HINTS)["tiny"])
        self.assertGreater(first["percent"], 0)

        # 稀疏文件：直接扩到两倍推荐大小，避免在内存里分配几个 GB。
        os.truncate(path, dict(model_manager.WHISPER_MODEL_SIZE_HINTS)["tiny"] * 2)
        capped = tracker.poll(now=2.0)
        self.assertEqual(capped["percent"], 100.0)

    def test_missing_directory_reports_zero_without_raising(self):
        tracker = model_manager.WhisperDownloadTracker(
            os.path.join(self.root, "does-not-exist"), expected_bytes=100)
        payload = tracker.poll(now=1.0)
        self.assertEqual(payload["downloaded_bytes"], 0)
        self.assertEqual(payload["percent"], 0.0)

    def test_start_and_stop_are_idempotent(self):
        tracker = model_manager.WhisperDownloadTracker(self.root, interval=0.05)
        tracker.start()
        tracker.start()
        tracker.stop()
        tracker.stop()
        self.assertIsNone(tracker._thread)


if __name__ == "__main__":
    unittest.main()
