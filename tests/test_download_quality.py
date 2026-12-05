# -*- coding: utf-8 -*-
"""B站画质设置与 bit 登录态下载：质量映射、自动回退、管线选择全部离线。

``bit`` 与 yt-dlp 都用假 runner/假函数替代，不真实下载、不联网、不启动服务；
临时数据库与临时工作目录在 tearDown 清理。
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from fastapi import HTTPException

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import bili_tools
import db
import main
import pipeline

BILI_URL = "https://www.bilibili.com/video/BV1xx411c7mD"


def _ok_envelope(data):
    return {"returncode": 0,
            "stdout": json.dumps({"ok": True, "data": data},
                                 ensure_ascii=False),
            "stderr": ""}


def _fail_envelope(message, code="QUALITY_UNSUPPORTED"):
    return {"returncode": 0,
            "stdout": json.dumps({"ok": False,
                                  "error": {"code": code, "message": message}},
                                 ensure_ascii=False),
            "stderr": ""}


def _write_media(path, content=b"fake-media"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as file:
        file.write(content)
    return path


class DownloadRunner:
    """按顺序返回预设响应；成功响应可以附带写文件动作。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, argv, timeout=30):
        self.calls.append({"argv": list(argv), "timeout": timeout})
        if not self.responses:
            raise AssertionError("runner 收到超出预期的调用：%r" % (argv,))
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        if callable(response):
            return response(argv, timeout)
        return response

    def quality_ids(self):
        ids = []
        for call in self.calls:
            argv = call["argv"]
            ids.append(argv[argv.index("-Q") + 1])
        return ids


class QualityMappingTests(unittest.TestCase):
    def test_quality_id_mapping_matches_contract(self):
        self.assertEqual(bili_tools.QUALITY_IDS, {
            "360p": 16,
            "480p": 32,
            "720p": 64,
            "1080p": 80,
            "1080p60": 116,
            "4k": 120,
        })
        self.assertEqual(bili_tools.DEFAULT_QUALITY, "720p")

    def test_unknown_quality_is_rejected_before_cli(self):
        runner = DownloadRunner([])
        with self.assertRaises(ValueError):
            bili_tools.download_video(BILI_URL, "8k", "source", runner=runner)
        self.assertEqual(runner.calls, [])


class DownloadVideoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="bili-quality-")
        self.addCleanup(self.temp.cleanup)
        self.template = os.path.join(self.temp.name, "source")
        self.path_patcher = mock.patch.object(
            bili_tools, "cli_path", return_value=r"C:\tools\bit.exe")
        self.path_patcher.start()
        self.addCleanup(self.path_patcher.stop)

    def _download(self, quality, responses):
        runner = DownloadRunner(responses)
        result = bili_tools.download_video(
            BILI_URL, quality, self.template, runner=runner)
        return result, runner

    def test_runs_bit_video_download_with_mapped_quality_and_timeout(self):
        target = _write_media(os.path.join(self.temp.name, "source.mp4"))
        result, runner = self._download("1080p", [_ok_envelope(
            {"path": target, "quality": 80})])

        self.assertEqual(result, {"ok": True, "path": target,
                                  "quality": "1080p", "fallback": ""})
        self.assertEqual(runner.calls[0]["argv"], [
            r"C:\tools\bit.exe", "video", "download", BILI_URL,
            "-Q", "80", "-e", "avc", "--json", "-o", self.template,
        ])
        self.assertEqual(runner.calls[0]["timeout"], 600)
        self.assertEqual(runner.quality_ids(), ["80"])

    def test_relative_json_path_is_resolved_against_output_dir(self):
        _write_media(os.path.join(self.temp.name, "source.mp4"))
        result, _ = self._download("720p", [_ok_envelope(
            {"file": "source.mp4"})])
        self.assertEqual(result["path"],
                         os.path.join(self.temp.name, "source.mp4"))

    def test_missing_path_in_envelope_falls_back_to_output_scan(self):
        target = _write_media(os.path.join(self.temp.name, "source.webm"))
        result, _ = self._download("480p", [_ok_envelope({})])
        self.assertEqual(result["path"], target)
        self.assertEqual(result["quality"], "480p")

    def test_high_quality_unsupported_retries_with_720p(self):
        target = _write_media(os.path.join(self.temp.name, "source.mp4"))

        def second(argv, timeout):
            return _ok_envelope({"path": target})

        result, runner = self._download("1080p", [
            _fail_envelope("请求清晰度 80 失败：该视频不支持此清晰度"),
            second,
        ])

        self.assertEqual(result["quality"], "720p")
        self.assertEqual(result["fallback"], "1080p→720p")
        self.assertEqual(result["path"], target)
        self.assertEqual(runner.quality_ids(), ["80", "64"])

    def test_4k_unsupported_falls_back_down_the_ladder(self):
        target = _write_media(os.path.join(self.temp.name, "source.mp4"))
        result, runner = self._download("4k", [
            _fail_envelope("quality 120 is not supported for this video"),
            _fail_envelope("quality 116 is not supported for this video"),
            lambda argv, timeout: _ok_envelope({"path": target}),
        ])
        self.assertEqual(result["fallback"], "4k→1080p")
        self.assertEqual(runner.quality_ids(), ["120", "116", "80"])

    def test_720p_unsupported_falls_back_to_480p(self):
        target = _write_media(os.path.join(self.temp.name, "source.mp4"))
        result, runner = self._download("720p", [
            _fail_envelope("该视频不支持 720P 清晰度"),
            lambda argv, timeout: _ok_envelope({"path": target}),
        ])
        self.assertEqual(result["fallback"], "720p→480p")
        self.assertEqual(runner.quality_ids(), ["64", "32"])

    def test_all_ladder_failures_raise_for_pipeline_fallback(self):
        runner = DownloadRunner([
            _fail_envelope("不支持 1080P 清晰度"),
            _fail_envelope("不支持 720P 清晰度"),
            _fail_envelope("不支持 480P 清晰度"),
            _fail_envelope("network unreachable", code="NETWORK"),
        ])
        with self.assertRaises(bili_tools.CliCallError) as caught:
            bili_tools.download_video(BILI_URL, "1080p", self.template,
                                      runner=runner)
        self.assertIn("network unreachable", str(caught.exception))
        self.assertEqual(runner.quality_ids(), ["80", "64", "32", "16"])

    def test_non_quality_error_is_not_retried(self):
        runner = DownloadRunner([_fail_envelope("network unreachable",
                                                code="NETWORK")])
        with self.assertRaises(bili_tools.CliCallError):
            bili_tools.download_video(BILI_URL, "1080p", self.template,
                                      runner=runner)
        self.assertEqual(runner.quality_ids(), ["80"])

    def test_spawner_can_launch_the_download_process(self):
        target = _write_media(os.path.join(self.temp.name, "source.mp4"))
        process = mock.Mock()
        process.returncode = 0
        process.communicate.return_value = (
            _ok_envelope({"path": target})["stdout"], "")
        spawner = mock.Mock(return_value=process)

        result = bili_tools.download_video(
            BILI_URL, "1080p", self.template, spawner=spawner)

        self.assertEqual(result["path"], target)
        argv = spawner.call_args.args[0]
        self.assertEqual(argv[0], r"C:\tools\bit.exe")
        self.assertIn("video", argv)
        process.communicate.assert_called_once_with(timeout=600)

    def test_success_without_media_file_is_an_error(self):
        with self.assertRaises(bili_tools.CliCallError) as caught:
            self._download("720p", [_ok_envelope({})])
        self.assertIn("未找到", str(caught.exception))


class DownloadQualitySettingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="quality-setting-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        self.addCleanup(self._restore)
        db.init()

    def _restore(self):
        db.DB_PATH = self.old_db_path

    def test_default_is_720p(self):
        self.assertEqual(db.DEFAULT_SETTINGS["download_quality"], "720p")
        self.assertEqual(db.get_settings()["download_quality"], "720p")

    def test_each_supported_quality_persists(self):
        for quality in ("480p", "720p", "1080p", "1080p60", "4k"):
            with self.subTest(quality=quality):
                main.put_settings(main.SettingsReq(
                    values={"download_quality": quality}))
                self.assertEqual(db.get_setting("download_quality"), quality)

    def test_invalid_quality_returns_400_and_is_not_persisted(self):
        with self.assertRaises(HTTPException) as caught:
            main.put_settings(main.SettingsReq(
                values={"download_quality": "8k"}))
        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn("download_quality", str(caught.exception.detail))
        self.assertEqual(db.get_setting("download_quality"), "720p")

    def test_non_string_quality_returns_400(self):
        with self.assertRaises(HTTPException) as caught:
            main.put_settings(main.SettingsReq(
                values={"download_quality": 1080}))
        self.assertEqual(caught.exception.status_code, 400)


class PipelineBiliDownloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="pipeline-bili-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        self.old_base = pipeline.BASE
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        pipeline.BASE = self.temp.name
        self.addCleanup(self._restore)
        db.init()
        self.vid = db.create_video(BILI_URL, "bilibili")
        self.workdir = os.path.join(self.temp.name, "work", self.vid)
        os.makedirs(self.workdir, exist_ok=True)
        self.video = _write_media(os.path.join(self.workdir, "source.mp4"))
        self.cfg = {"download": {}}

    def _restore(self):
        db.DB_PATH = self.old_db_path
        pipeline.BASE = self.old_base

    def test_uses_bit_when_installed_and_logged_in(self):
        calls = {}

        def fake_download(url, quality, template, runner=None, spawner=None):
            calls["args"] = (url, quality, template)
            return {"ok": True, "path": self.video, "quality": "1080p",
                    "fallback": ""}

        with mock.patch.object(pipeline.bili_tools, "status",
                               return_value={"installed": True,
                                             "logged_in": True}), \
                mock.patch.object(pipeline.bili_tools, "download_video",
                                  side_effect=fake_download), \
                mock.patch.object(pipeline, "download_generic") as generic:
            path, platform = pipeline.download(
                BILI_URL, self.workdir, self.cfg, vid=self.vid)

        self.assertEqual(path, self.video)
        self.assertEqual(platform, "bilibili")
        self.assertEqual(calls["args"][0], BILI_URL)
        self.assertEqual(calls["args"][1], "720p")
        self.assertEqual(calls["args"][2],
                         os.path.join(self.workdir, "source"))
        generic.assert_not_called()
        stage = db.get(self.vid)["stage"]
        self.assertIn("1080p", stage)

    def test_uses_configured_quality(self):
        db.save_settings({"download_quality": "1080p"})
        seen = {}

        def fake_download(url, quality, template, runner=None, spawner=None):
            seen["quality"] = quality
            return {"ok": True, "path": self.video, "quality": "1080p",
                    "fallback": ""}

        with mock.patch.object(pipeline.bili_tools, "status",
                               return_value={"installed": True,
                                             "logged_in": True}), \
                mock.patch.object(pipeline.bili_tools, "download_video",
                                  side_effect=fake_download), \
                mock.patch.object(pipeline, "download_generic"):
            pipeline.download(BILI_URL, self.workdir, self.cfg, vid=self.vid)

        self.assertEqual(seen["quality"], "1080p")

    def test_stage_records_fallback_description(self):
        with mock.patch.object(pipeline.bili_tools, "status",
                               return_value={"installed": True,
                                             "logged_in": True}), \
                mock.patch.object(pipeline.bili_tools, "download_video",
                                  return_value={"ok": True,
                                                "path": self.video,
                                                "quality": "720p",
                                                "fallback": "1080p→720p"}), \
                mock.patch.object(pipeline, "download_generic"):
            pipeline.download(BILI_URL, self.workdir, self.cfg, vid=self.vid)

        stage = db.get(self.vid)["stage"]
        self.assertIn("720p", stage)
        self.assertIn("1080p→720p", stage)

    def test_falls_back_to_ytdlp_when_bit_not_logged_in(self):
        with mock.patch.object(pipeline.bili_tools, "status",
                               return_value={"installed": True,
                                             "logged_in": False}), \
                mock.patch.object(pipeline.bili_tools, "download_video") as bit, \
                mock.patch.object(pipeline, "download_generic",
                                  return_value=self.video) as generic:
            path, platform = pipeline.download(
                BILI_URL, self.workdir, self.cfg, vid=self.vid)

        self.assertEqual((path, platform), (self.video, "bilibili"))
        bit.assert_not_called()
        generic.assert_called_once()

    def test_falls_back_to_ytdlp_when_bit_download_fails(self):
        with mock.patch.object(pipeline.bili_tools, "status",
                               return_value={"installed": True,
                                             "logged_in": True}), \
                mock.patch.object(
                    pipeline.bili_tools, "download_video",
                    side_effect=bili_tools.CliCallError("清晰度不可用")), \
                mock.patch.object(pipeline, "download_generic",
                                  return_value=self.video) as generic:
            path, platform = pipeline.download(
                BILI_URL, self.workdir, self.cfg, vid=self.vid)

        self.assertEqual((path, platform), (self.video, "bilibili"))
        generic.assert_called_once()
        stage = db.get(self.vid)["stage"]
        self.assertIn("yt-dlp", stage.lower())

    def test_invalid_stored_quality_falls_back_to_default(self):
        db.save_settings({"download_quality": "1080p"})
        with db.conn() as conn:
            conn.execute("UPDATE settings SET value=? WHERE key=?",
                         (json.dumps("8k"), "download_quality"))
        seen = {}

        def fake_download(url, quality, template, runner=None, spawner=None):
            seen["quality"] = quality
            return {"ok": True, "path": self.video, "quality": quality,
                    "fallback": ""}

        with mock.patch.object(pipeline.bili_tools, "status",
                               return_value={"installed": True,
                                             "logged_in": True}), \
                mock.patch.object(pipeline.bili_tools, "download_video",
                                  side_effect=fake_download), \
                mock.patch.object(pipeline, "download_generic"):
            pipeline.download(BILI_URL, self.workdir, self.cfg, vid=self.vid)

        self.assertEqual(seen["quality"], "720p")

    def test_status_failure_is_treated_as_unavailable(self):
        with mock.patch.object(pipeline.bili_tools, "status",
                               side_effect=RuntimeError("boom")), \
                mock.patch.object(pipeline.bili_tools, "download_video") as bit, \
                mock.patch.object(pipeline, "download_generic",
                                  return_value=self.video) as generic:
            path, platform = pipeline.download(
                BILI_URL, self.workdir, self.cfg, vid=self.vid)

        self.assertEqual((path, platform), (self.video, "bilibili"))
        bit.assert_not_called()
        generic.assert_called_once()


if __name__ == "__main__":
    unittest.main()
