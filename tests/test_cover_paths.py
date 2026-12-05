# -*- coding: utf-8 -*-
"""封面路径回归：冻结版程序目录与 DATA_DIR 不在同一目录（甚至不同盘）时，
metadata 返回的封面路径必须换算成相对 DATA_DIR 的入库路径。

全部离线：封面图片由 Pillow 在内存生成，网络入口被 mock，不访问真实站点。
"""
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import db
import main
import metadata

THUMB_URL = "https://p3-sign.douyinpic.com/obj/cover.jpeg"


def _jpeg_bytes():
    from PIL import Image
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 40, 40)).save(buffer, format="JPEG")
    return buffer.getvalue()


class _FakeThumbResponse:
    def __init__(self, data):
        self.headers = {"Content-Type": "image/jpeg"}
        self.status = 200
        self._data = data
        self.closed = False

    def read(self, _size=None):
        return self._data

    def close(self):
        self.closed = True


def _other_drive_dir(reference):
    """返回一个与 reference 不同盘符的临时目录；没有第二个盘时返回空串。"""
    project_drive = os.path.splitdrive(os.path.abspath(reference))[0].upper()
    for letter in ("C:", "D:", "E:", "F:"):
        if letter == project_drive or not os.path.isdir(letter + os.sep):
            continue
        try:
            return tempfile.mkdtemp(prefix="video-asr-other-drive-",
                                    dir=letter + os.sep)
        except OSError:
            continue
    return ""


class _CoverTestBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-asr-cover-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        self.old_main_base = main.BASE
        self.old_metadata_base = metadata.BASE
        self.addCleanup(self._restore)
        self.data_dir = os.path.join(self.temp.name, "data")
        # 冻结版形态：程序目录（_MEIPASS）与用户数据目录是两棵独立的树。
        self.program_dir = os.path.join(self.temp.name, "program", "deep", "nested")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.program_dir, exist_ok=True)
        db.DB_PATH = os.path.join(self.data_dir, "app.db")
        db.init()
        main.BASE = self.data_dir
        metadata.BASE = self.program_dir
        self.env_patch = mock.patch.dict(
            os.environ, {"DEEPSEEK_API_KEY": "", "DOUBAO_API_KEY": "",
                         "VISION_API_KEY": "", main.APP_TOKEN_ENV: ""})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    def _restore(self):
        db.DB_PATH = self.old_db_path
        main.BASE = self.old_main_base
        metadata.BASE = self.old_metadata_base

    def _make_cover_task(self):
        path = os.path.join(self.temp.name, "clip.mp4")
        with open(path, "wb") as file:
            file.write(b"fake video")
        vid = db.create_video(path, "local")
        db.update(vid, status="done", thumbnail_url=THUMB_URL)
        workdir = os.path.join(self.data_dir, "work", vid)
        os.makedirs(workdir, exist_ok=True)
        return vid, workdir

    def _expected_rel(self, vid):
        return "work/%s/cover.jpg" % vid


class RefreshCoverBaseTest(_CoverTestBase):
    def test_cover_relative_to_program_dir_is_rewritten_to_data_dir(self):
        vid, workdir = self._make_cover_task()
        cover_file = os.path.join(workdir, "cover.jpg")
        with open(cover_file, "wb") as file:
            file.write(_jpeg_bytes())
        saved = os.path.relpath(cover_file, metadata.BASE).replace("\\", "/")
        # 前提：直接按 DATA_DIR 拼接这个相对路径解析不到真实文件（旧实现的错误）。
        self.assertFalse(os.path.isfile(os.path.join(self.data_dir, saved)))

        with mock.patch.object(main.metadata, "download_thumbnail",
                               return_value=saved):
            rel = main._refresh_cover(vid)

        expected = self._expected_rel(vid)
        self.assertEqual(rel, expected)
        self.assertEqual(db.get(vid)["cover_path"], expected)
        self.assertIsInstance(main.cover(vid), main.FileResponse)

    def test_cover_saved_outside_workdir_is_rejected(self):
        vid, _workdir = self._make_cover_task()
        outside = os.path.join(self.temp.name, "outside.jpg")
        with open(outside, "wb") as file:
            file.write(_jpeg_bytes())
        with mock.patch.object(main.metadata, "download_thumbnail",
                               return_value=outside):
            self.assertEqual(main._refresh_cover(vid), "")
        self.assertTrue(db.get(vid)["cover_failed_at"])
        self.assertFalse(db.get(vid)["cover_path"])


class MetadataCrossDriveTest(_CoverTestBase):
    def setUp(self):
        super().setUp()
        self.other_drive = _other_drive_dir(self.data_dir)
        if not self.other_drive:
            self.skipTest("本机只有一个盘符，无法构造跨盘场景")
        self.addCleanup(lambda: self._rmtree(self.other_drive))
        metadata.BASE = self.other_drive

    @staticmethod
    def _rmtree(path):
        import shutil
        shutil.rmtree(path, ignore_errors=True)

    def test_download_thumbnail_returns_absolute_path_across_drives(self):
        vid, workdir = self._make_cover_task()
        response = _FakeThumbResponse(_jpeg_bytes())
        with mock.patch.object(metadata, "_open_thumbnail", return_value=response):
            saved = metadata.download_thumbnail(THUMB_URL, workdir)

        expected = os.path.join(workdir, "cover.jpg")
        self.assertTrue(os.path.isfile(expected))
        self.assertTrue(os.path.isabs(saved), "跨盘时不能退回相对程序目录的路径")
        self.assertEqual(os.path.normcase(os.path.abspath(saved)),
                         os.path.normcase(os.path.abspath(expected)))

        with mock.patch.object(main.metadata, "download_thumbnail",
                               return_value=saved):
            rel = main._refresh_cover(vid)
        self.assertEqual(rel, self._expected_rel(vid))
        self.assertEqual(db.get(vid)["cover_path"], self._expected_rel(vid))
        self.assertIsInstance(main.cover(vid), main.FileResponse)

    def test_cover_from_video_returns_absolute_path_across_drives(self):
        vid, workdir = self._make_cover_task()
        expected = os.path.join(workdir, "cover.jpg")

        class _Proc:
            returncode = 0

        def _fake_run(*_args, **_kwargs):
            with open(expected, "wb") as file:
                file.write(b"x" * 4096)
            return _Proc()

        with mock.patch.object(metadata.subprocess, "run", side_effect=_fake_run):
            saved = metadata.cover_from_video("clip.mp4", workdir, 10)

        self.assertTrue(os.path.isabs(saved))
        self.assertEqual(os.path.normcase(os.path.abspath(saved)),
                         os.path.normcase(os.path.abspath(expected)))


class SameDriveMetadataPathTest(_CoverTestBase):
    def test_download_thumbnail_still_returns_relative_path_on_same_drive(self):
        vid, workdir = self._make_cover_task()
        metadata.BASE = self.data_dir
        response = _FakeThumbResponse(_jpeg_bytes())
        with mock.patch.object(metadata, "_open_thumbnail", return_value=response):
            saved = metadata.download_thumbnail(THUMB_URL, workdir)
        self.assertFalse(os.path.isabs(saved))
        self.assertEqual(saved, "work/%s/cover.jpg" % vid)
        self.assertTrue(os.path.isfile(os.path.join(workdir, "cover.jpg")))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
