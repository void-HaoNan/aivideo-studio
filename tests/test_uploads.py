# -*- coding: utf-8 -*-
"""本机上传落盘回归：白名单、安全文件名、大小上限、原子发布与异常清理。

全部离线：只使用临时目录与内存流，不启动 FastAPI、不读写生产数据。
"""
import io
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import runtime_paths
import uploads


class _FailingStream:
    def __init__(self, first=b"partial"):
        self.first = first
        self.calls = 0

    def read(self, size=-1):
        self.calls += 1
        if self.calls == 1:
            return self.first
        raise OSError("connection reset")


class _UploadBase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-upload-")
        self.addCleanup(self.temp.cleanup)
        self.data_dir = os.path.join(self.temp.name, "data")
        patcher = mock.patch.object(runtime_paths, "DATA_DIR", self.data_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = os.path.join(self.data_dir, "imports")

    def _assert_clean_root(self):
        if not os.path.isdir(self.root):
            return
        self.assertEqual(os.listdir(self.root), [],
                         "失败上传不得留下半成品目录或临时文件")


class SaveUploadTest(_UploadBase):
    def test_saves_under_uuid_dir_and_returns_absolute_path(self):
        payload = b"\x00video-bytes" * 100
        path = uploads.save_upload(io.BytesIO(payload), "clip.MP4")

        self.assertTrue(os.path.isabs(path))
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(os.path.basename(path), "clip.MP4")
        self.assertEqual(os.path.dirname(os.path.dirname(path)), self.root)
        self.assertRegex(os.path.basename(os.path.dirname(path)), r"^[0-9a-f]{32}$")
        with open(path, "rb") as file:
            self.assertEqual(file.read(), payload)
        self.assertEqual(os.listdir(os.path.dirname(path)), ["clip.MP4"])

    def test_same_name_in_different_uploads_never_collides(self):
        first = uploads.save_upload(io.BytesIO(b"one"), "same.mp4")
        second = uploads.save_upload(io.BytesIO(b"two"), "same.mp4")
        self.assertNotEqual(os.path.dirname(first), os.path.dirname(second))
        with open(first, "rb") as file:
            self.assertEqual(file.read(), b"one")
        with open(second, "rb") as file:
            self.assertEqual(file.read(), b"two")

    def test_path_segments_and_invalid_characters_are_neutralized(self):
        path = uploads.save_upload(
            io.BytesIO(b"x"),
            '..\\..\\tmp/we<ir>d:"|?*name.mp4')
        name = os.path.basename(path)
        self.assertEqual(name, "we_ir_d_____name.mp4")
        self.assertEqual(os.path.dirname(os.path.dirname(path)), self.root)
        self.assertNotIn("..", os.path.relpath(path, self.root))

    def test_windows_reserved_device_names_are_prefixed(self):
        path = uploads.save_upload(io.BytesIO(b"x"), "CON.mp4")
        self.assertEqual(os.path.basename(path), "_CON.mp4")

    def test_accepts_chunk_iterables(self):
        path = uploads.save_upload([b"ab", b"cd"], "audio.mp3")
        with open(path, "rb") as file:
            self.assertEqual(file.read(), b"abcd")

    def test_rejects_non_media_extensions_and_missing_names(self):
        for name in ("notes.txt", "payload", "archive.zip", "", None, b"x.mp4"):
            with self.subTest(name=name), self.assertRaises(
                    uploads.UnsupportedMediaType):
                uploads.save_upload(io.BytesIO(b"x"), name)
        self._assert_clean_root()

    def test_size_limit_aborts_streaming_and_removes_partial_file(self):
        with self.assertRaises(uploads.UploadTooLarge):
            uploads.save_upload(io.BytesIO(b"x" * 11), "clip.mp4", max_bytes=10)
        self._assert_clean_root()

    def test_read_error_removes_partial_file_and_directory(self):
        with self.assertRaises(OSError):
            uploads.save_upload(_FailingStream(), "clip.mkv")
        self._assert_clean_root()

    def test_empty_stream_is_rejected_and_cleaned(self):
        with self.assertRaises(uploads.UploadError):
            uploads.save_upload(io.BytesIO(b""), "clip.wav")
        self._assert_clean_root()

    def test_text_chunks_are_rejected(self):
        with self.assertRaises(uploads.UploadError):
            uploads.save_upload(["not-bytes"], "clip.wav")
        self._assert_clean_root()

    def test_no_half_written_temporary_files_after_success(self):
        path = uploads.save_upload(io.BytesIO(b"ok"), "clip.mp4")
        directory = os.path.dirname(path)
        self.assertEqual(os.listdir(directory), ["clip.mp4"])
        self.assertFalse(any(name.endswith(".part") for name in os.listdir(directory)))


class SaveUploadAsyncTest(_UploadBase, unittest.IsolatedAsyncioTestCase):
    async def test_async_stream_is_saved_atomically(self):
        async def chunks():
            yield b"first-"
            yield b"second"

        path = await uploads.save_upload_async(chunks(), "async.mp4")
        with open(path, "rb") as file:
            self.assertEqual(file.read(), b"first-second")
        self.assertEqual(os.listdir(os.path.dirname(path)), ["async.mp4"])

    async def test_async_size_limit_cleans_up(self):
        async def chunks():
            yield b"123456"

        with self.assertRaises(uploads.UploadTooLarge):
            await uploads.save_upload_async(chunks(), "async.mp4", max_bytes=3)
        self._assert_clean_root()


class SafeFilenameTest(unittest.TestCase):
    def test_extension_whitelist_is_case_insensitive(self):
        self.assertTrue(uploads.is_media_filename("A.MP4"))
        self.assertTrue(uploads.is_media_filename("B.Mp3"))
        self.assertFalse(uploads.is_media_filename("C.EXE"))
        self.assertFalse(uploads.is_media_filename(None))

    def test_long_names_are_truncated_but_extension_is_kept(self):
        name = uploads.safe_filename("长" * 300 + ".mp4")
        self.assertTrue(name.endswith(".mp4"))
        self.assertEqual(len(name), uploads.MAX_NAME_CHARS + 4)

    def test_dot_only_names_are_not_treated_as_media(self):
        for name in (".mp4", "...mp4"):
            with self.subTest(name=name), self.assertRaises(
                    uploads.UnsupportedMediaType):
                uploads.safe_filename(name)
        self.assertEqual(uploads.safe_filename("video...mp4"), "video.mp4")

    def test_removes_all_path_separators(self):
        name = uploads.safe_filename("../../etc/passwd.mp4")
        self.assertEqual(name, "passwd.mp4")
        self.assertFalse(re.search(r"[\\/]", name))


if __name__ == "__main__":
    unittest.main()
