# -*- coding: utf-8 -*-
"""首次设置向导（五页版）离线回归：控制器、下载状态机、偏好写入与 Qt 视图。

不联网、不启动服务：HTTP 由假 transport 回放；Qt 用例在 PySide6 缺失时 skip，
控制器用例无条件运行。所有下载相关请求都由假 transport 应答，绝不发真实请求。
"""
import importlib.util
import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
from urllib.parse import urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_CSS = os.path.join(ROOT, "web", "app.css")
PACKAGING = os.path.join(ROOT, "packaging")
for _path in (ROOT, PACKAGING):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import setup_wizard

BASE = "http://127.0.0.1:8000"
TOKEN = "test-token"
SETUP_PATH = "/api/system/setup-wizard"
ENVIRONMENT_PATH = "/api/system/environment"
SETTINGS_PATH = "/api/settings"
DIARIZATION_PATH = "/api/models/diarization"
DIARIZATION_DOWNLOAD = "/api/models/diarization/download"
DIARIZATION_PROGRESS = "/api/models/diarization/progress"
DIARIZATION_CANCEL = "/api/models/diarization/cancel"
LOCAL_MODEL_DOWNLOAD = "/api/models/local/download"
LOCAL_MODEL_PROGRESS = "/api/models/local/progress"
LOCAL_MODEL_CANCEL = "/api/models/local/cancel"
CLI_UPDATES_PATH = "/api/system/cli-updates"
DOUYIN_INSTALL_PATH = "/api/douyin/official/install"
DOUYIN_INSTALL_PROGRESS_PATH = "/api/douyin/official/install/progress"
BILI_INSTALL_PATH = "/api/bili/install"
BILI_INSTALL_PROGRESS_PATH = "/api/bili/install/progress"

DOUYIN_INSTALL_URL = (
    "https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/"
    "douyin-open-cli-installation-guide.md")
BILI_INSTALL_URL = "https://github.com/qwerprog/bili-tools/releases/latest"


def cli_updates(douyin=None, bili=None):
    base = {
        "checked_at": "2026-12-05T00:00:00Z",
        "douyin": {
            "installed": True, "version": "1.0.12", "latest": "1.0.12",
            "update_available": False, "compatible": True,
            "install_url": DOUYIN_INSTALL_URL,
            "supported_version": "1.0.12", "managed_version": "1.0.12",
            "install_in_progress": False,
        },
        "bili": {
            "installed": True, "version": "1.0.4", "latest": "1.0.4",
            "update_available": False, "compatible": True,
            "install_url": BILI_INSTALL_URL,
            "supported_version": "1.0.4", "managed_version": "1.0.4",
            "install_in_progress": False,
        },
    }
    base["douyin"].update(douyin or {})
    base["bili"].update(bili or {})
    return base


class FakeHttp:
    """按 (方法, 路径) 回放预设响应；队列只剩一条时重复使用，便于测试重试。"""

    def __init__(self, responses=None, raise_error=None):
        self.calls = []
        self.responses = {key: list(value) for key, value in (responses or {}).items()}
        self.raise_error = raise_error

    def __call__(self, method, url, payload=None, headers=None, timeout=None):
        self.calls.append({
            "method": method,
            "url": url,
            "payload": payload,
            "headers": dict(headers or {}),
            "timeout": timeout,
        })
        if self.raise_error is not None:
            raise self.raise_error
        key = (method.upper(), urlsplit(url).path)
        queue = self.responses.get(key)
        if not queue:
            return setup_wizard.HttpResponse(404, {"detail": "未登记的路由"})
        status, body = queue.pop(0) if len(queue) > 1 else queue[0]
        return setup_wizard.HttpResponse(status, body)

    def methods(self):
        return [(call["method"], urlsplit(call["url"]).path) for call in self.calls]


ENV_READY = {
    "ffmpeg": {"ok": True, "path": "C:/bin/ffmpeg.exe", "version": "9.0.2"},
    "ffprobe": {"ok": True, "path": "C:/bin/ffprobe.exe"},
    "curl": {"ok": False, "path": ""},
    "yt_dlp": {"ok": False, "path": ""},
    "edge": {"ok": True, "path": "C:/Edge/msedge.exe"},
    "gpu": {"cuda_available": True, "device_name": "RTX 5060"},
    "whisper_models": [{
        "name": "models--mobiuslabsgmbh--faster-whisper-large-v3-turbo",
        "complete": True, "size_bytes": 1_620_000_000,
    }],
    "diarization_ready": False,
    "paths": {},
}

ENV_NO_MODELS = dict(ENV_READY, whisper_models=[])

DIA_MISSING = {
    "models": [
        {"key": "segmentation", "filename": "segmentation.onnx",
         "installed": False, "size_bytes": 5_993_000},
        {"key": "embedding", "filename": "embedding.onnx",
         "installed": False, "size_bytes": 28_300_000},
    ],
    "ready": False,
    "progress": {"status": "idle", "percent": 0.0,
                 "downloaded_bytes": 0, "total_bytes": 0, "file": ""},
}

DIA_READY = {
    "models": [
        {"key": "segmentation", "filename": "segmentation.onnx",
         "installed": True, "size_bytes": 5_993_000},
        {"key": "embedding", "filename": "embedding.onnx",
         "installed": True, "size_bytes": 28_300_000},
    ],
    "ready": True,
    "progress": {"status": "idle", "percent": 0.0},
}

SETTINGS = {
    "api_key_set": True, "asr_doubao_key_set": False,
    "vision_api_key_set": False, "search_api_key_set": True,
    "auto_summarize_enabled": True, "asr_enabled": True,
    "ocr_enabled": True, "vision_enabled": False,
    "diarization_enabled": False, "asr_backend": "local",
    "ui_theme": "light", "model": "deepseek-v4-pro",
    "vision_model": "qwen3.8-omni-flash",
    "asr_doubao_resource_id": "volc.seedasr.auc",
}


class LocalAppDataSandboxMixin:
    """把 LOCALAPPDATA 指到临时目录，避免测试读写真实用户扩展目录。"""

    def setUp(self):
        self._env_root = tempfile.mkdtemp(prefix="aivideo_localappdata_")
        self.addCleanup(shutil.rmtree, self._env_root, True)
        self._old_localappdata = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self._env_root
        self.addCleanup(self._restore_localappdata)

    def _restore_localappdata(self):
        if self._old_localappdata is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = self._old_localappdata


class ControllerTests(LocalAppDataSandboxMixin, unittest.TestCase):
    def make(self, http=None, token=TOKEN, **kwargs):
        # 默认不启动真实浏览器/教程页：只想验证复制逻辑的用例不需要副作用。
        kwargs.setdefault("launcher", mock.Mock(return_value={
            "attempted": False, "browser": "", "command": [], "profile": "",
            "confirmed": False, "error": "未找到 Edge 或 Chrome"}))
        kwargs.setdefault("tutorial_opener", mock.Mock(return_value=(False, "")))
        return setup_wizard.WizardController(
            BASE, token, http=http or FakeHttp(), **kwargs)

    # ---------------------------------------------------------------- 合规门槛
    def test_welcome_requires_both_acknowledgements(self):
        controller = self.make()
        self.assertFalse(controller.compliance_ready())
        self.assertFalse(controller.can_leave_step(setup_wizard.STEP_WELCOME))
        self.assertIsNone(controller.next_step(setup_wizard.STEP_WELCOME))

        controller.set_compliance(True, False)
        self.assertFalse(controller.can_leave_step(setup_wizard.STEP_WELCOME))
        self.assertIsNone(controller.next_step(setup_wizard.STEP_WELCOME))

        controller.set_compliance(False, True)
        self.assertFalse(controller.can_leave_step(setup_wizard.STEP_WELCOME))

        controller.set_compliance(True, True)
        self.assertTrue(controller.can_leave_step(setup_wizard.STEP_WELCOME))
        self.assertEqual(controller.next_step(setup_wizard.STEP_WELCOME),
                         setup_wizard.STEP_COMPONENTS)

    def test_all_later_steps_are_skippable(self):
        controller = self.make()
        controller.set_compliance(True, True)
        for step in (setup_wizard.STEP_COMPONENTS,
                     setup_wizard.STEP_PREFERENCES,
                     setup_wizard.STEP_CLOUD):
            self.assertTrue(controller.can_leave_step(step))
            self.assertEqual(controller.next_step(step), step + 1)
        self.assertIsNone(controller.next_step(setup_wizard.STEP_FINISH))

    # ---------------------------------------------------------------- 环境与组件
    def test_environment_failure_does_not_block(self):
        http = FakeHttp({("GET", ENVIRONMENT_PATH): [(500, {"detail": "boom"})]})
        controller = self.make(http)
        self.assertFalse(controller.load_environment())
        self.assertTrue(controller.environment_error)
        self.assertTrue(controller.can_leave_step(setup_wizard.STEP_COMPONENTS))
        self.assertEqual(controller.next_step(setup_wizard.STEP_COMPONENTS),
                         setup_wizard.STEP_PREFERENCES)

    def test_environment_transport_error_does_not_raise(self):
        controller = self.make(FakeHttp(raise_error=OSError("connection refused")))
        self.assertFalse(controller.load_environment())
        self.assertIn("connection refused", controller.environment_error)

    def test_load_components_reads_environment_and_diarization(self):
        http = FakeHttp({
            ("GET", ENVIRONMENT_PATH): [(200, ENV_READY)],
            ("GET", DIARIZATION_PATH): [(200, DIA_MISSING)],
        })
        controller = self.make(http)
        self.assertTrue(controller.load_components())
        self.assertEqual(http.calls[0]["url"], BASE + ENVIRONMENT_PATH)
        self.assertEqual(http.calls[1]["url"], BASE + DIARIZATION_PATH)
        self.assertEqual(http.calls[0]["timeout"], 5.0)
        self.assertEqual(http.calls[0]["headers"].get("X-App-Token"), TOKEN)

        rows = {row["key"]: row for row in controller.component_items()}
        self.assertEqual(set(rows), {"whisper", "diarization", "extension",
                                     "environment"})
        self.assertEqual(rows["whisper"]["badge"], "已就绪")
        self.assertFalse(rows["whisper"]["action_enabled"])
        self.assertIn("faster-whisper-large-v3-turbo", rows["whisper"]["detail"])

        self.assertEqual(rows["diarization"]["badge"], "未下载")
        self.assertEqual(rows["diarization"]["action"], "下载")
        self.assertTrue(rows["diarization"]["action_enabled"])
        self.assertIn("34 MB", rows["diarization"]["detail"])

        self.assertEqual(rows["environment"]["badge"], "已就绪")
        self.assertIn("FFmpeg", rows["environment"]["detail"])
        self.assertIn("Edge", rows["environment"]["detail"])

        self.assertEqual(rows["extension"]["badge"], "未安装")
        self.assertEqual(rows["extension"]["action"], "安装")
        self.assertTrue(rows["extension"]["action_enabled"])

    def _environment_item(self, environment):
        http = FakeHttp({("GET", ENVIRONMENT_PATH): [(200, environment)]})
        controller = self.make(http)
        self.assertTrue(controller.load_environment())
        return {row["key"]: row for row in controller.component_items()}["environment"]

    def test_environment_rows_use_three_state_colors(self):
        ready = self._environment_item(ENV_READY)
        self.assertEqual({row["label"] for row in ready["detail_rows"]},
                         {"FFmpeg", "Microsoft Edge", "GPU"})
        self.assertEqual({row["state"] for row in ready["detail_rows"]}, {"ok"})

        missing = self._environment_item(dict(
            ENV_READY,
            ffmpeg={"ok": False, "is_gpl": True,
                    "license_hint": "GPL 构建（分发需履行 GPL 义务）"},
            edge={"ok": False},
            gpu={"cuda_available": False, "recommended_compute": "int8"},
        ))
        states = {row["label"]: row["state"] for row in missing["detail_rows"]}
        self.assertEqual(states,
                         {"FFmpeg": "warn", "Microsoft Edge": "warn",
                          "GPU": "warn"},
                         "未安装/不可用必须是黄色警告，而不是红色错误")
        joined = missing["detail"] + "".join(
            row["text"] for row in missing["detail_rows"])
        for forbidden in ("GPL", "LGPL", "license_hint", "is_gpl"):
            self.assertNotIn(forbidden, joined,
                             "向导环境行不得展示 GPL/LGPL 许可建议")

    def test_environment_detection_failure_is_red(self):
        http = FakeHttp({("GET", ENVIRONMENT_PATH): [(500, {"detail": "boom"})]})
        controller = self.make(http)
        self.assertFalse(controller.load_environment())
        item = {row["key"]: row for row in controller.component_items()}["environment"]
        self.assertEqual(item["badge_kind"], "err")
        self.assertEqual(item["detail_kind"], "err")
        self.assertNotIn("detail_rows", item)

    def test_wizard_warning_color_matches_web_tokens(self):
        with open(WEB_CSS, encoding="utf-8") as file:
            css = file.read()
        self.assertIn("--warn-text:#8a6500", css)
        self.assertIn("--warn-text:#fbbf24", css)
        self.assertEqual(setup_wizard.LIGHT_THEME["warn_text"], "#8a6500")
        self.assertEqual(setup_wizard.DARK_THEME["warn_text"], "#fbbf24")
        source = inspect.getsource(setup_wizard)
        self.assertIn('"warn": p["warn_text"]', source,
                      "向导环境行必须使用与 web 相同的黄色令牌")
        self.assertIn('data.get("detail_rows")', source,
                      "向导组件行必须按行渲染环境状态色")
        block = inspect.getsource(
            setup_wizard.WizardController._environment_component_item)
        for forbidden in ("license_hint", "is_gpl", "GPL", "LGPL"):
            self.assertNotIn(forbidden, block,
                             "向导环境行不得读取许可建议字段：%s" % forbidden)

    def test_missing_local_model_offers_manual_download(self):
        http = FakeHttp({
            ("GET", ENVIRONMENT_PATH): [(200, ENV_NO_MODELS)],
            ("GET", DIARIZATION_PATH): [(200, DIA_MISSING)],
        })
        controller = self.make(http)
        controller.load_components()
        whisper = {row["key"]: row for row in controller.component_items()}["whisper"]
        self.assertEqual(whisper["badge"], "未下载")
        self.assertTrue(whisper["action_enabled"])
        self.assertEqual(whisper["action"], "下载")
        self.assertEqual(whisper["action_id"], "local_download")
        self.assertIn("可现在下载", whisper["detail"])
        self.assertIn("首次转写时自动下载", whisper["detail"])
        self.assertNotIn("首次转写时自动下载（需联网）", whisper["detail"])

    def test_component_items_survive_detection_failure(self):
        controller = self.make(FakeHttp({
            ("GET", ENVIRONMENT_PATH): [(500, {})],
            ("GET", DIARIZATION_PATH): [(500, {})],
        }))
        self.assertFalse(controller.load_components())
        rows = {row["key"]: row for row in controller.component_items()}
        self.assertEqual(rows["whisper"]["badge"], "检测失败")
        self.assertEqual(rows["diarization"]["badge"], "检测失败")
        self.assertTrue(controller.can_leave_step(setup_wizard.STEP_COMPONENTS))

    # ------------------------------------------------------------ 外部 CLI 行
    def _cli_item(self, payload, key):
        controller = self.make(FakeHttp({
            ("GET", CLI_UPDATES_PATH): [(200, payload)]}))
        controller.load_cli_updates()
        items = {row["key"]: row for row in controller.cli_component_items()}
        self.assertEqual(set(items), {"cli_douyin", "cli_bili"})
        return items[key]

    def test_load_cli_updates_reads_system_endpoint(self):
        payload = cli_updates()
        http = FakeHttp({("GET", CLI_UPDATES_PATH): [(200, payload)]})
        controller = self.make(http)
        self.assertTrue(controller.load_cli_updates())
        self.assertTrue(controller.cli_updates_loaded)
        self.assertEqual(controller.cli_updates["douyin"]["version"], "1.0.12")
        self.assertEqual(http.calls[0]["url"], BASE + CLI_UPDATES_PATH)
        self.assertEqual(http.calls[0]["headers"].get("X-App-Token"), TOKEN)

    def test_load_cli_updates_failure_does_not_raise(self):
        controller = self.make(FakeHttp({
            ("GET", CLI_UPDATES_PATH): [(500, {"detail": "boom"})]}))
        self.assertFalse(controller.load_cli_updates())
        self.assertTrue(controller.cli_updates_error)
        item = {row["key"]: row for row in controller.cli_component_items()}[
            "cli_douyin"]
        self.assertEqual(item["badge"], "检测失败")
        self.assertIn(DOUYIN_INSTALL_URL, item["detail"])

    def test_cli_rows_not_installed_show_official_link_and_install_command(self):
        item = self._cli_item(cli_updates(douyin={
            "installed": False, "version": "", "latest": "1.0.12",
            "update_available": False}), "cli_douyin")
        self.assertEqual(item["badge"], "未安装")
        self.assertEqual(item["badge_kind"], "warn")
        self.assertEqual(item["detail_kind"], "warn")
        self.assertIn(DOUYIN_INSTALL_URL, item["detail"])
        self.assertIn("安装", item["detail"])
        self.assertEqual(item["install_url"], DOUYIN_INSTALL_URL)
        self.assertEqual(item["action"], "刷新")
        self.assertTrue(item["action_enabled"])

        bili = self._cli_item(cli_updates(bili={
            "installed": False, "version": "", "latest": "1.0.4",
            "update_available": False}), "cli_bili")
        self.assertIn(BILI_INSTALL_URL, bili["detail"])
        self.assertIn("winget install QwerProg.bili-tools", bili["detail"])

    def test_cli_rows_update_available_is_yellow_warning(self):
        item = self._cli_item(cli_updates(bili={
            "version": "1.0.4", "latest": "1.1.0",
            "update_available": True}), "cli_bili")
        self.assertEqual(item["badge"], "新版可用")
        self.assertEqual(item["badge_kind"], "warn")
        self.assertEqual(item["detail_kind"], "warn")
        self.assertIn("建议更新", item["detail"])
        self.assertIn("1.0.4", item["detail"])
        self.assertIn("1.1.0", item["detail"])

    def test_cli_rows_incompatible_is_red_and_points_to_manual_import(self):
        item = self._cli_item(cli_updates(douyin={
            "version": "2.0.2", "latest": "2.0.0",
            "update_available": False, "compatible": False}), "cli_douyin")
        self.assertEqual(item["badge"], "版本不兼容")
        self.assertEqual(item["badge_kind"], "err")
        self.assertEqual(item["detail_kind"], "err")
        self.assertIn("1.x", item["detail"])
        self.assertIn("手动粘贴", item["detail"])
        self.assertIn("2.0.2", item["detail"])

    def test_cli_rows_installed_current_is_green(self):
        item = self._cli_item(cli_updates(), "cli_bili")
        self.assertEqual(item["badge"], "已安装")
        self.assertEqual(item["badge_kind"], "ok")
        self.assertIn("1.0.4", item["detail"])

    def test_start_cli_install_posts_and_polls_progress_to_done(self):
        responses = {
            ("GET", CLI_UPDATES_PATH): [
                (200, cli_updates(douyin={
                    "installed": False, "version": "", "managed_version": None})),
                (200, cli_updates()),
            ],
            ("POST", DOUYIN_INSTALL_PATH): [
                (200, {"state": "installing", "version": "1.0.12"})],
            ("GET", DOUYIN_INSTALL_PROGRESS_PATH): [
                (200, {"state": "downloading", "version": "1.0.12",
                       "downloaded_bytes": 50, "total_bytes": 100,
                       "error": None}),
                (200, {"state": "done", "version": "1.0.12",
                       "downloaded_bytes": 100, "total_bytes": 100,
                       "error": None}),
            ],
        }
        controller = self.make(FakeHttp(responses))
        controller.load_cli_updates()
        item = {row["key"]: row
                for row in controller.cli_component_items()}["cli_douyin"]
        self.assertEqual(item["install_action"], "一键安装")
        self.assertTrue(item["install_visible"])
        self.assertFalse(item["install_enabled"] is False)
        self.assertIn("安装本软件支持版本 1.0.12", item["install_tip"])

        self.assertTrue(controller.start_cli_install("douyin"))
        self.assertTrue(controller.cli_install_active("douyin"))
        item = {row["key"]: row
                for row in controller.cli_component_items()}["cli_douyin"]
        self.assertFalse(item["install_enabled"], "安装进行中必须禁用按钮")
        self.assertIsNotNone(item["progress"])
        self.assertIn("下载", item["progress_detail"])

        state = controller.poll_cli_install("douyin")
        self.assertEqual(state["state"], "downloading")
        self.assertEqual(state["downloaded_bytes"], 50)
        self.assertEqual(state["total_bytes"], 100)
        item = {row["key"]: row
                for row in controller.cli_component_items()}["cli_douyin"]
        self.assertEqual(item["progress"], 50.0)
        self.assertIn("下载", item["progress_detail"])

        state = controller.poll_cli_install("douyin")
        self.assertEqual(state["state"], "done")
        self.assertFalse(controller.cli_install_active("douyin"))
        item = {row["key"]: row
                for row in controller.cli_component_items()}["cli_douyin"]
        self.assertEqual(item["badge"], "已安装")
        self.assertIn("1.0.12", item["detail"])
        self.assertFalse(item["install_visible"],
                         "受控版本等于支持版本后必须隐藏安装按钮")
        self.assertIsNone(item["progress"])

    def test_cli_install_failure_exposes_error_and_retry(self):
        responses = {
            ("GET", CLI_UPDATES_PATH): [
                (200, cli_updates(bili={
                    "installed": False, "version": "",
                    "managed_version": None}))],
            ("POST", BILI_INSTALL_PATH): [
                (200, {"state": "installing", "version": "1.0.4"})],
            ("GET", BILI_INSTALL_PROGRESS_PATH): [
                (200, {"state": "error", "version": "1.0.4",
                       "downloaded_bytes": 8, "total_bytes": 100,
                       "error": "SHA256 校验失败"})],
        }
        controller = self.make(FakeHttp(responses))
        controller.load_cli_updates()
        self.assertTrue(controller.start_cli_install("bili"))
        state = controller.poll_cli_install("bili")
        self.assertEqual(state["state"], "error")
        self.assertIn("SHA256 校验失败", state["error"])
        self.assertFalse(controller.cli_install_active("bili"))
        item = {row["key"]: row
                for row in controller.cli_component_items()}["cli_bili"]
        self.assertEqual(item["install_action"], "重试安装")
        self.assertTrue(item["install_enabled"])
        self.assertIn("SHA256 校验失败", item["detail"])
        self.assertIsNone(item["progress"])

    def test_load_cli_updates_adopts_in_progress_install(self):
        responses = {
            ("GET", CLI_UPDATES_PATH): [
                (200, cli_updates(douyin={
                    "installed": False, "version": "",
                    "managed_version": None,
                    "install_in_progress": True}))],
            ("GET", DOUYIN_INSTALL_PROGRESS_PATH): [
                (200, {"state": "downloading", "version": "1.0.12",
                       "downloaded_bytes": 20, "total_bytes": 100,
                       "error": None})],
        }
        controller = self.make(FakeHttp(responses))
        controller.load_cli_updates()
        self.assertTrue(controller.any_cli_install_active(),
                        "cli-updates 报告安装中时必须接管轮询")
        item = {row["key"]: row
                for row in controller.cli_component_items()}["cli_douyin"]
        self.assertFalse(item["install_enabled"])
        self.assertIsNotNone(item["progress"])
        state = controller.poll_cli_install("douyin")
        self.assertEqual(state["state"], "downloading")
        self.assertEqual(controller.cli_install_state["douyin"]["downloaded_bytes"], 20)

    def test_external_install_offers_switch_to_supported_version(self):
        responses = {
            ("GET", CLI_UPDATES_PATH): [
                (200, cli_updates(douyin={
                    "installed": True, "version": "1.0.10",
                    "latest": "1.0.10", "managed_version": None}))],
        }
        controller = self.make(FakeHttp(responses))
        controller.load_cli_updates()
        item = {row["key"]: row
                for row in controller.cli_component_items()}["cli_douyin"]
        self.assertEqual(item["install_action"], "一键切换到支持版本")
        self.assertTrue(item["install_visible"])
        self.assertIn("安装本软件支持版本 1.0.12", item["install_tip"])

    def test_external_install_already_at_supported_version_hides_switch(self):
        responses = {
            ("GET", CLI_UPDATES_PATH): [
                (200, cli_updates(douyin={
                    "installed": True, "version": "1.0.12",
                    "latest": "1.0.12", "managed_version": None}))],
        }
        controller = self.make(FakeHttp(responses))
        controller.load_cli_updates()
        item = {row["key"]: row
                for row in controller.cli_component_items()}["cli_douyin"]
        self.assertEqual(item["install_action"], "")
        self.assertFalse(item["install_visible"],
                         "外部版本已经等于支持版本时不得再提供无意义切换")

    def test_skip_components_advances_without_requests(self):
        http = FakeHttp()
        controller = self.make(http)
        before = len(http.calls)
        controller.skip_components()
        self.assertTrue(controller.components_skipped)
        self.assertTrue(controller.can_leave_step(setup_wizard.STEP_COMPONENTS))
        self.assertEqual(len(http.calls), before)

    # ---------------------------------------------------------------- 浏览器插件
    def test_extension_source_dir_is_the_repo_extension(self):
        controller = self.make()
        self.assertEqual(os.path.abspath(controller.extension_source_dir()),
                         os.path.join(ROOT, "extension"))
        self.assertTrue(os.path.isfile(
            os.path.join(controller.extension_source_dir(), "manifest.json")))

    def test_extension_source_dir_uses_meipass_when_frozen(self):
        controller = self.make()
        with mock.patch.object(setup_wizard.sys, "frozen", True,
                               create=True), \
                mock.patch.object(setup_wizard.sys, "_MEIPASS",
                                  os.path.join(self._env_root, "_internal"),
                                  create=True):
            self.assertEqual(
                controller.extension_source_dir(),
                os.path.join(os.path.abspath(
                    os.path.join(self._env_root, "_internal")), "extension"))

    def test_open_extensions_page_prefers_edge_then_chrome(self):
        calls = []

        def fake_popen(argv, **_kwargs):
            calls.append(argv[0])
            if len(calls) == 1:
                raise OSError("edge failed")
            return mock.Mock()

        with mock.patch.object(
                setup_wizard, "_browser_candidates",
                return_value=[("edge", "edge.exe", "edge://extensions"),
                              ("chrome", "chrome.exe", "chrome://extensions")]), \
                mock.patch.object(setup_wizard.subprocess,
                                  "Popen", side_effect=fake_popen):
            self.assertEqual(setup_wizard.open_extensions_page(),
                             (True, "chrome", ""))
        self.assertEqual(calls, ["edge.exe", "chrome.exe"])

    def test_extension_target_defaults_to_localappdata(self):
        controller = self.make()
        self.assertEqual(
            controller.extension_target_dir(),
            os.path.join(self._env_root, "AIVideoStudio", "extension"))

    def test_extension_status_detects_target_manifest(self):
        controller = self.make()
        target = controller.extension_target_dir()
        self.assertFalse(controller.extension_installed())
        os.makedirs(target)
        with open(os.path.join(target, "manifest.json"), "w",
                  encoding="utf-8") as handle:
            handle.write('{"manifest_version": 3, "version": "2.0.2"}')
        self.assertTrue(controller.extension_installed())
        self.assertEqual(controller.extension_version(), "2.0.2")

    def test_install_extension_copies_full_tree_and_overwrites(self):
        opener = mock.Mock(return_value=(True, "edge", ""))
        controller = self.make(opener=opener)
        target = os.path.join(self._env_root, "install-target")

        result = controller.install_extension(target)
        self.assertTrue(result["installed"], result)
        self.assertEqual(result["path"], os.path.abspath(target))
        self.assertEqual(result["error"], "")
        self.assertTrue(result["opened"])
        self.assertEqual(result["browser"], "edge")
        opener.assert_called_once_with()
        for relative in ("manifest.json", "popup.html", "popup.js",
                         "service-worker.js", "content.js", "presets.js",
                         "sites.js", os.path.join("icons", "brand-16.png")):
            self.assertTrue(
                os.path.isfile(os.path.join(target, relative)), relative)

        # 已存在时覆盖更新：目标里的旧版本被随包 manifest 覆盖。
        with open(os.path.join(target, "manifest.json"), "w",
                  encoding="utf-8") as handle:
            handle.write('{"manifest_version": 3, "version": "0.0.1"}')
        self.assertEqual(controller.extension_version(), "0.0.1")
        result = controller.install_extension(target)
        self.assertTrue(result["installed"], result)
        source_version = setup_wizard._manifest_version(
            controller.extension_source_dir())
        with open(os.path.join(target, "manifest.json"),
                  encoding="utf-8") as handle:
            self.assertEqual(json.load(handle).get("version"), source_version)
        self.assertEqual(controller.extension_version(), source_version)

    def test_install_extension_without_source_reports_error(self):
        opener = mock.Mock(return_value=(True, "edge", ""))
        controller = self.make(opener=opener)
        controller.extension_source_dir = lambda: os.path.join(
            self._env_root, "missing-extension")
        target = os.path.join(self._env_root, "never-created")

        result = controller.install_extension(target)
        self.assertFalse(result["installed"])
        self.assertIn("未找到随包浏览器插件", result["error"])
        self.assertFalse(os.path.exists(target))
        opener.assert_not_called()
        rows = {row["key"]: row for row in controller.component_items()}
        self.assertEqual(rows["extension"]["badge"], "安装失败")
        self.assertIn("未找到随包浏览器插件", rows["extension"]["detail"])

    def test_install_extension_copy_failure_reports_error(self):
        controller = self.make()
        blocked = os.path.join(self._env_root, "blocked")
        with open(blocked, "w", encoding="utf-8") as handle:
            handle.write("not a directory")
        result = controller.install_extension(blocked)
        self.assertFalse(result["installed"])
        self.assertTrue(result["error"])
        self.assertFalse(result["opened"])

    def test_install_extension_uses_module_open_hook(self):
        target = os.path.join(self._env_root, "install-target")
        with mock.patch.object(
                setup_wizard, "open_extensions_page",
                return_value=(True, "edge", "")) as opener:
            controller = self.make()
            result = controller.install_extension(target)
            opener.assert_called_once_with()
        self.assertTrue(result["installed"], result)

    def test_install_extension_keeps_installed_when_browser_open_fails(self):
        opener = mock.Mock(return_value=(False, "", "未找到 Edge 或 Chrome"))
        controller = self.make(opener=opener)
        target = os.path.join(self._env_root, "install-target")
        result = controller.install_extension(target)
        self.assertTrue(result["installed"], result)
        self.assertFalse(result["opened"])
        self.assertIn("未找到", result["open_error"])

        hint = controller.extension_hint_text()
        self.assertIn("启用开发者模式", hint)
        self.assertIn("加载解压缩的扩展", hint)
        self.assertIn("上方", hint)
        self.assertIn("配对码", hint)
        self.assertIn("手动打开", hint)
        rows = {row["key"]: row for row in controller.component_items()}
        self.assertIn(os.path.abspath(target), rows["extension"]["detail"])

    def test_extension_hint_mentions_browser_and_pairing(self):
        opener = mock.Mock(return_value=(True, "chrome", ""))
        controller = self.make(opener=opener)
        target = os.path.join(self._env_root, "install-target")
        controller.install_extension(target)
        hint = controller.extension_hint_text()
        self.assertIn("已在浏览器打开扩展页（Chrome）", hint)
        self.assertIn("加载解压缩的扩展", hint)
        self.assertIn("上方", hint)
        self.assertIn("生成配对码完成配对", hint)
        rows = {row["key"]: row for row in controller.component_items()}
        self.assertIn(os.path.abspath(target), rows["extension"]["detail"])

    def test_extension_status_for_finish_summary(self):
        opener = mock.Mock(return_value=(True, "edge", ""))
        controller = self.make(opener=opener)
        self.assertEqual(controller.extension_status(), "missing")
        controller.skip_components()
        self.assertEqual(controller.extension_status(), "skipped")
        controller.install_extension()
        opener.assert_called_once_with()
        self.assertEqual(controller.extension_status(), "installed")

    def test_launch_browser_with_extension_passes_edge_load_flags(self):
        target = os.path.join(self._env_root, "ext-target")
        profile = os.path.join(self._env_root, "profile")
        with mock.patch.object(
                setup_wizard, "_browser_candidates",
                return_value=[("edge", "edge.exe", "edge://extensions"),
                              ("chrome", "chrome.exe", "chrome://extensions")]), \
                mock.patch.object(setup_wizard.subprocess, "Popen") as popen:
            result = setup_wizard.launch_browser_with_extension(target, profile)
        command = popen.call_args[0][0]
        self.assertEqual(command[0], "edge.exe")
        self.assertIn("--user-data-dir=%s" % os.path.abspath(profile), command)
        self.assertIn("--load-extension=%s" % os.path.abspath(target), command)
        self.assertEqual(command[-1], setup_wizard.DOUYIN_HOME_URL)
        self.assertTrue(result["attempted"])
        self.assertEqual(result["browser"], "edge")
        self.assertFalse(result["confirmed"],
                         "浏览器启动成功也无法确认插件真的加载，不能谎称已启用")
        self.assertEqual(result["command"], command)

    def test_launch_browser_with_extension_falls_back_to_chrome(self):
        calls = []

        def fake_popen(argv, **_kwargs):
            calls.append(argv[0])
            if len(calls) == 1:
                raise OSError("edge blocked")
            return mock.Mock()

        with mock.patch.object(
                setup_wizard, "_browser_candidates",
                return_value=[("edge", "edge.exe", "edge://extensions"),
                              ("chrome", "chrome.exe", "chrome://extensions")]), \
                mock.patch.object(setup_wizard.subprocess, "Popen",
                                  side_effect=fake_popen):
            result = setup_wizard.launch_browser_with_extension(
                os.path.join(self._env_root, "ext"),
                os.path.join(self._env_root, "profile"))
        self.assertEqual(calls, ["edge.exe", "chrome.exe"])
        self.assertEqual(result["browser"], "chrome")
        self.assertTrue(result["attempted"])

    def test_launch_browser_with_extension_reports_missing_browser(self):
        with mock.patch.object(setup_wizard, "_browser_candidates",
                               return_value=[]):
            result = setup_wizard.launch_browser_with_extension(
                os.path.join(self._env_root, "ext"),
                os.path.join(self._env_root, "profile"))
        self.assertFalse(result["attempted"])
        self.assertEqual(result["browser"], "")
        self.assertIn("未找到", result["error"])

    def test_extension_profile_dir_is_stable_under_localappdata(self):
        controller = self.make()
        self.assertEqual(
            controller.extension_profile_dir(),
            os.path.join(self._env_root, "AIVideoStudio", "browser_profile"))

    def test_tutorial_url_points_at_cloud_tutorial_extension_anchor(self):
        url = setup_wizard.extension_tutorial_url()
        self.assertTrue(url.startswith("file:///"), url)
        self.assertIn("docs/tutorials/cloud.html", url)
        self.assertTrue(url.endswith("#extension"), url)

    def test_install_extension_records_auto_load_attempt(self):
        target = os.path.join(self._env_root, "install-target")
        launcher = mock.Mock(return_value={
            "attempted": True, "browser": "edge",
            "command": ["edge.exe", "--load-extension=" + target],
            "profile": os.path.join(self._env_root, "AIVideoStudio",
                                    "browser_profile"),
            "confirmed": False, "error": ""})
        tutorial = mock.Mock(return_value=(True, ""))
        controller = self.make(launcher=launcher, tutorial_opener=tutorial,
                               opener=mock.Mock(return_value=(True, "edge", "")))
        result = controller.install_extension(target)
        self.assertTrue(result["installed"], result)
        launcher.assert_called_once()
        args = launcher.call_args[0]
        self.assertEqual(os.path.abspath(args[0]), os.path.abspath(target))
        self.assertEqual(os.path.abspath(args[1]),
                         os.path.abspath(controller.extension_profile_dir()))
        auto = result["auto"]
        self.assertTrue(auto["attempted"])
        self.assertEqual(auto["browser"], "edge")
        self.assertFalse(auto["confirmed"])
        hint = controller.extension_hint_text()
        self.assertIn("无法确认", hint)
        self.assertNotIn("已开启开发者模式", hint)
        self.assertIn("加载解压缩的扩展", hint)
        self.assertIn("生成配对码", hint)
        self.assertTrue(result["tutorial"]["opened"])

    def test_install_extension_falls_back_to_tutorial_when_auto_load_fails(self):
        target = os.path.join(self._env_root, "install-target")
        launcher = mock.Mock(return_value={
            "attempted": False, "browser": "", "command": [],
            "profile": "", "confirmed": False,
            "error": "未找到 Edge 或 Chrome"})
        tutorial = mock.Mock(return_value=(True, ""))
        controller = self.make(launcher=launcher, tutorial_opener=tutorial,
                               opener=mock.Mock(return_value=(False, "", "no browser")))
        result = controller.install_extension(target)
        self.assertTrue(result["installed"], result)
        tutorial.assert_called_once()
        args = tutorial.call_args
        url = args[0][0] if args[0] else args[1].get("url", "")
        self.assertIn("cloud.html", url)
        self.assertTrue(url.endswith("#extension"), url)
        self.assertTrue(result["tutorial"]["opened"])
        hint = controller.extension_hint_text()
        self.assertIn("手动打开", hint)
        self.assertIn("教程", hint)
        self.assertIn("启用开发者模式", hint)
        self.assertIn("生成配对码", hint)

    def test_install_extension_never_claims_developer_mode_enabled(self):
        target = os.path.join(self._env_root, "install-target")
        launcher = mock.Mock(return_value={
            "attempted": True, "browser": "edge", "command": ["edge.exe"],
            "profile": "p", "confirmed": False, "error": ""})
        controller = self.make(launcher=launcher,
                               opener=mock.Mock(return_value=(True, "edge", "")))
        controller.install_extension(target)
        hint = controller.extension_hint_text()
        self.assertIn("无法确认", hint)
        for forbidden in ("已自动开启开发者模式", "已为你开启开发者模式"):
            self.assertNotIn(forbidden, hint)
        rows = {row["key"]: row for row in controller.component_items()}
        self.assertIn("尝试", rows["extension"]["action_tip"])

    def test_install_extension_copy_failure_does_not_launch_browser(self):
        launcher = mock.Mock()
        tutorial = mock.Mock(return_value=(True, ""))
        controller = self.make(launcher=launcher, tutorial_opener=tutorial)
        blocked = os.path.join(self._env_root, "blocked")
        with open(blocked, "w", encoding="utf-8") as handle:
            handle.write("not a directory")
        result = controller.install_extension(blocked)
        self.assertFalse(result["installed"])
        launcher.assert_not_called()
        tutorial.assert_not_called()

    # ---------------------------------------------------------------- 下载状态机
    def test_diarization_download_state_machine(self):
        http = FakeHttp({
            ("GET", ENVIRONMENT_PATH): [(200, ENV_READY)],
            ("GET", DIARIZATION_PATH): [(200, DIA_MISSING), (200, DIA_READY)],
            ("POST", DIARIZATION_DOWNLOAD): [(200, {
                "ok": True, "started": True,
                "progress": {"status": "running", "percent": 0.0}})],
            ("GET", DIARIZATION_PROGRESS): [
                (200, {"status": "running", "percent": 45.0,
                       "downloaded_bytes": 15_000_000,
                       "total_bytes": 34_293_000,
                       "file": "embedding.onnx"}),
                (200, {"status": "done", "percent": 100.0}),
            ],
        })
        controller = self.make(http)
        controller.load_components()
        self.assertTrue(controller.start_diarization_download())
        self.assertTrue(controller.download_active())
        self.assertEqual(controller.download_state["status"], "running")
        post = http.calls[-1]
        self.assertEqual(post["method"], "POST")
        self.assertEqual(post["url"], BASE + DIARIZATION_DOWNLOAD)
        self.assertEqual(post["payload"], {"consent_accepted": True})

        state = controller.poll_download()
        self.assertEqual(state["status"], "running")
        self.assertEqual(state["percent"], 45.0)
        row = {row["key"]: row for row in controller.component_items()}["diarization"]
        self.assertEqual(row["badge"], "下载中 45%")
        self.assertEqual(row["action"], "取消")
        self.assertAlmostEqual(row["progress"], 45.0)

        state = controller.poll_download()
        self.assertEqual(state["status"], "done")
        self.assertFalse(controller.download_active())
        row = {row["key"]: row for row in controller.component_items()}["diarization"]
        self.assertEqual(row["badge"], "已就绪")
        self.assertEqual(row["action"], "已下载")
        self.assertTrue(controller.diarization_ready)

    def test_download_start_failure_is_retryable(self):
        http = FakeHttp({
            ("GET", ENVIRONMENT_PATH): [(200, ENV_READY)],
            ("GET", DIARIZATION_PATH): [(200, DIA_MISSING)],
            ("POST", DIARIZATION_DOWNLOAD): [
                (500, {"detail": "database is locked"}),
                (200, {"ok": True, "progress": {"status": "running"}}),
            ],
        })
        controller = self.make(http)
        controller.load_components()
        self.assertFalse(controller.start_diarization_download())
        self.assertEqual(controller.download_state["status"], "failed")
        self.assertIn("500", controller.download_state["error"])
        self.assertFalse(controller.download_active())
        self.assertTrue(controller.start_diarization_download())
        self.assertTrue(controller.download_active())

    def test_download_progress_error_keeps_last_state(self):
        http = FakeHttp({
            ("POST", DIARIZATION_DOWNLOAD): [(200, {
                "ok": True, "progress": {"status": "running"}})],
            ("GET", DIARIZATION_PROGRESS): [(500, {})],
        })
        controller = self.make(http)
        controller.start_diarization_download()
        state = controller.poll_download()
        self.assertEqual(state["status"], "running")
        self.assertIn("500", state["error"])
        self.assertTrue(controller.download_active())

    def test_cancel_download_marks_cancelling_then_cancelled(self):
        http = FakeHttp({
            ("POST", DIARIZATION_DOWNLOAD): [(200, {
                "ok": True, "progress": {"status": "running"}})],
            ("POST", DIARIZATION_CANCEL): [(200, {
                "ok": True, "cancelled": True,
                "progress": {"status": "running", "percent": 20.0}})],
            ("GET", DIARIZATION_PROGRESS): [(200, {
                "status": "failed", "cancelled": True,
                "percent": 20.0, "error": "已取消下载"})],
        })
        controller = self.make(http)
        controller.start_diarization_download()
        self.assertTrue(controller.cancel_download())
        self.assertEqual(controller.download_state["status"], "cancelling")
        self.assertEqual(http.calls[-1]["url"], BASE + DIARIZATION_CANCEL)
        state = controller.poll_download()
        self.assertEqual(state["status"], "cancelled")
        self.assertFalse(controller.download_active())

    def test_cancel_without_running_download_is_safe(self):
        http = FakeHttp()
        controller = self.make(http)
        self.assertFalse(controller.cancel_download())
        self.assertEqual(controller.download_state["status"], "idle")

    # ---------------------------------------------------------------- 本地转写模型
    def test_local_model_download_state_machine(self):
        http = FakeHttp({
            ("GET", ENVIRONMENT_PATH): [(200, ENV_NO_MODELS), (200, ENV_READY)],
            ("GET", DIARIZATION_PATH): [(200, DIA_MISSING)],
            ("POST", LOCAL_MODEL_DOWNLOAD): [(200, {
                "ok": True, "started": True,
                "progress": {"status": "running", "percent": 0.0}})],
            ("GET", LOCAL_MODEL_PROGRESS): [
                (200, {"status": "idle"}),
                (200, {"status": "running", "percent": 45.0,
                       "downloaded_bytes": 729_000_000,
                       "total_bytes": 1_620_000_000,
                       "file": "model.bin"}),
                (200, {"status": "done", "percent": 100.0, "ready": True}),
            ],
        })
        controller = self.make(http)
        controller.load_components()
        self.assertTrue(controller.start_local_download())
        self.assertTrue(controller.local_download_active())
        self.assertTrue(controller.any_download_active())
        post = http.calls[-1]
        self.assertEqual(post["method"], "POST")
        self.assertEqual(post["url"], BASE + LOCAL_MODEL_DOWNLOAD)
        self.assertEqual(post["payload"], {})

        state = controller.poll_local_download()
        self.assertEqual(state["status"], "running")
        whisper = {row["key"]: row for row in controller.component_items()}["whisper"]
        self.assertEqual(whisper["badge"], "下载中 45%")
        self.assertEqual(whisper["action"], "取消")
        self.assertEqual(whisper["action_id"], "local_cancel")
        self.assertAlmostEqual(whisper["progress"], 45.0)
        self.assertIn("/", whisper["progress_detail"])

        state = controller.poll_local_download()
        self.assertEqual(state["status"], "done")
        self.assertFalse(controller.local_download_active())
        whisper = {row["key"]: row for row in controller.component_items()}["whisper"]
        self.assertEqual(whisper["badge"], "已就绪")
        self.assertEqual(whisper["action"], "已下载")
        self.assertFalse(whisper["action_enabled"])

    def test_local_model_download_failure_is_retryable(self):
        http = FakeHttp({
            ("GET", ENVIRONMENT_PATH): [(200, ENV_NO_MODELS)],
            ("GET", DIARIZATION_PATH): [(200, DIA_MISSING)],
            ("POST", LOCAL_MODEL_DOWNLOAD): [
                (500, {"detail": "hf down"}),
                (200, {"ok": True, "progress": {"status": "running"}}),
            ],
        })
        controller = self.make(http)
        controller.load_components()
        self.assertFalse(controller.start_local_download())
        self.assertEqual(controller.local_download_state["status"], "failed")
        whisper = {row["key"]: row for row in controller.component_items()}["whisper"]
        self.assertEqual(whisper["badge"], "下载失败")
        self.assertEqual(whisper["action"], "重试")
        self.assertTrue(whisper["action_enabled"])
        self.assertIn("500", controller.local_download_state["error"])
        self.assertTrue(controller.start_local_download())
        self.assertTrue(controller.local_download_active())

    def test_cancel_local_download_marks_cancelling_then_cancelled(self):
        http = FakeHttp({
            ("POST", LOCAL_MODEL_DOWNLOAD): [(200, {
                "ok": True, "progress": {"status": "running"}})],
            ("POST", LOCAL_MODEL_CANCEL): [(200, {
                "ok": True, "cancelled": True,
                "progress": {"status": "running", "percent": 20.0}})],
            ("GET", LOCAL_MODEL_PROGRESS): [(200, {
                "status": "failed", "cancelled": True,
                "percent": 20.0, "error": "已取消下载"})],
        })
        controller = self.make(http)
        controller.start_local_download()
        self.assertTrue(controller.cancel_local_download())
        self.assertEqual(controller.local_download_state["status"], "cancelling")
        self.assertEqual(http.calls[-1]["url"], BASE + LOCAL_MODEL_CANCEL)
        state = controller.poll_local_download()
        self.assertEqual(state["status"], "cancelled")
        self.assertFalse(controller.local_download_active())
        whisper = {row["key"]: row for row in controller.component_items()}["whisper"]
        self.assertEqual(whisper["badge"], "已取消")
        self.assertEqual(whisper["action"], "下载")

    def test_local_progress_409_takes_over_running_download(self):
        http = FakeHttp({
            ("POST", LOCAL_MODEL_DOWNLOAD): [(409, {"detail": "正在下载中"})],
        })
        controller = self.make(http)
        self.assertTrue(controller.start_local_download())
        self.assertEqual(controller.local_download_state["status"], "running")
        self.assertTrue(controller.local_download_active())

    def test_load_components_adopts_running_local_download(self):
        http = FakeHttp({
            ("GET", ENVIRONMENT_PATH): [(200, ENV_NO_MODELS)],
            ("GET", DIARIZATION_PATH): [(200, DIA_MISSING)],
            ("GET", LOCAL_MODEL_PROGRESS): [(200, {
                "status": "running", "percent": 30.0,
                "downloaded_bytes": 486_000_000,
                "total_bytes": 1_620_000_000})],
        })
        controller = self.make(http)
        controller.load_components()
        self.assertTrue(controller.local_download_active())
        whisper = {row["key"]: row for row in controller.component_items()}["whisper"]
        self.assertEqual(whisper["badge"], "下载中 30%")
        self.assertEqual(whisper["action"], "取消")

    def test_diarization_and_local_download_track_separately(self):
        http = FakeHttp({
            ("POST", LOCAL_MODEL_DOWNLOAD): [(200, {
                "ok": True, "progress": {"status": "running"}})],
            ("POST", LOCAL_MODEL_CANCEL): [(200, {"ok": True, "cancelled": True})],
        })
        controller = self.make(http)
        controller.start_local_download()
        self.assertTrue(controller.local_download_active())
        self.assertFalse(controller.download_active())
        self.assertTrue(controller.any_download_active())
        self.assertTrue(controller.cancel_local_download())
        self.assertTrue(controller.local_download_active())   # 等待轮询收尾

    # ---------------------------------------------------------------- 偏好暂存
    def test_preferences_default_to_settings_and_skip_writes_nothing(self):
        http = FakeHttp({
            ("GET", SETTINGS_PATH): [(200, SETTINGS)],
            ("POST", SETUP_PATH): [(200, {"ok": True})],
        })
        controller = self.make(http)
        self.assertTrue(controller.load_settings())
        self.assertEqual(controller.preference_value("asr_backend"), "local")
        self.assertTrue(controller.preference_value("auto_summarize_enabled"))
        self.assertFalse(controller.preference_value("diarization_enabled"))
        self.assertTrue(controller.preference_value("ocr_enabled"))
        self.assertEqual(controller.preference_payload(), {})

        controller.skip_preferences()
        self.assertTrue(controller.preferences_skipped)
        self.assertTrue(controller.complete())
        self.assertEqual([call[0] for call in http.methods()],
                         ["GET", "POST"])
        self.assertEqual(http.methods()[-1], ("POST", SETUP_PATH))
        self.assertEqual(http.calls[-1]["payload"],
                         {"privacy_accepted": True, "copyright_accepted": True})

    def test_preference_changes_are_staged_until_complete(self):
        http = FakeHttp({
            ("GET", SETTINGS_PATH): [(200, SETTINGS)],
            ("PUT", SETTINGS_PATH): [(200, {"ok": True})],
            ("POST", SETUP_PATH): [(200, {"ok": True})],
        })
        controller = self.make(http)
        controller.load_settings()
        controller.set_preference("asr_backend", "doubao")
        controller.set_preference("auto_summarize_enabled", False)
        payload = {
            "asr_backend": "doubao",
            "auto_summarize_enabled": False,
        }
        self.assertEqual(controller.preference_payload(), payload)
        self.assertEqual([call[0] for call in http.methods()], ["GET"])

        self.assertTrue(controller.complete())
        self.assertEqual([call[0] for call in http.methods()],
                         ["GET", "PUT", "POST"])
        self.assertEqual(http.calls[1]["url"], BASE + SETTINGS_PATH)
        self.assertEqual(http.calls[1]["payload"], {"values": payload})
        self.assertEqual(http.calls[2]["payload"],
                         {"privacy_accepted": True, "copyright_accepted": True})

    def test_setting_a_value_back_to_current_clears_staged_change(self):
        controller = self.make(FakeHttp({
            ("GET", SETTINGS_PATH): [(200, SETTINGS)]}))
        controller.load_settings()
        controller.set_preference("ocr_enabled", False)
        self.assertEqual(controller.preference_payload(), {"ocr_enabled": False})
        controller.set_preference("ocr_enabled", True)
        self.assertEqual(controller.preference_payload(), {})
        self.assertFalse(controller.preferences_dirty)

    def test_unknown_preference_key_is_rejected(self):
        controller = self.make()
        with self.assertRaises(ValueError):
            controller.set_preference("api_key", "sk-x")
        with self.assertRaises(ValueError):
            controller.set_preference("auto_summarize_enabled", "yes")
        with self.assertRaises(ValueError):
            controller.set_preference("asr_backend", "whisper")

    def test_diarization_forces_asr_on_when_asr_disabled(self):
        settings = dict(SETTINGS, asr_enabled=False)
        controller = self.make(FakeHttp({
            ("GET", SETTINGS_PATH): [(200, settings)]}))
        controller.load_settings()
        controller.set_preference("diarization_enabled", True)
        payload = controller.preference_payload()
        self.assertTrue(payload["diarization_enabled"])
        self.assertTrue(payload["asr_enabled"])

    def test_disabling_every_channel_keeps_asr_on(self):
        settings = dict(SETTINGS, asr_enabled=False)
        controller = self.make(FakeHttp({
            ("GET", SETTINGS_PATH): [(200, settings)]}))
        controller.load_settings()
        controller.set_preference("ocr_enabled", False)
        self.assertTrue(controller.preference_payload()["asr_enabled"])

    def test_skip_preferences_discards_staged_changes(self):
        controller = self.make(FakeHttp({
            ("GET", SETTINGS_PATH): [(200, SETTINGS)]}))
        controller.load_settings()
        controller.set_preference("auto_summarize_enabled", False)
        controller.skip_preferences()
        self.assertFalse(controller.preferences_dirty)
        self.assertEqual(controller.preference_payload(), {})

    # ---------------------------------------------------------------- 云服务
    def test_cloud_step_shows_state_and_can_be_skipped(self):
        http = FakeHttp({("GET", SETTINGS_PATH): [(200, SETTINGS)]})
        controller = self.make(http)
        self.assertTrue(controller.load_settings())
        cloud = {item["label"]: item for item in controller.cloud_items()}
        summary = next(item for label, item in cloud.items() if "AI 总结" in label)
        asr = next(item for label, item in cloud.items() if "语音转写" in label)
        self.assertTrue(summary["configured"])
        self.assertFalse(asr["configured"])
        self.assertIn("deepseek", summary["detail"].lower())

        controller.skip_cloud()
        self.assertTrue(controller.cloud_skipped)
        self.assertTrue(controller.can_leave_step(setup_wizard.STEP_CLOUD))
        self.assertEqual(controller.next_step(setup_wizard.STEP_CLOUD),
                         setup_wizard.STEP_FINISH)

    def test_cloud_state_unknown_when_settings_unreadable(self):
        controller = self.make(FakeHttp({("GET", SETTINGS_PATH): [(500, {})]}))
        self.assertFalse(controller.load_settings())
        cloud = controller.cloud_items()
        self.assertEqual(len(cloud), len(setup_wizard.CLOUD_ROWS))
        self.assertTrue(all(item["configured"] is None for item in cloud))
        self.assertTrue(controller.can_leave_step(setup_wizard.STEP_CLOUD))

    # ---------------------------------------------------------------- 完成
    def test_complete_posts_acknowledgements(self):
        http = FakeHttp({("POST", SETUP_PATH): [(200, {"ok": True, "completed": True})]})
        controller = self.make(http)
        self.assertTrue(controller.complete())
        self.assertTrue(controller.completed)
        self.assertTrue(controller.result())
        self.assertEqual(controller.last_error, "")

        call = http.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], BASE + SETUP_PATH)
        self.assertEqual(call["payload"],
                         {"privacy_accepted": True, "copyright_accepted": True})
        self.assertEqual(call["headers"].get("X-App-Token"), TOKEN)
        self.assertEqual(call["timeout"], 5.0)

    def test_settings_failure_blocks_setup_post_and_can_retry(self):
        http = FakeHttp({
            ("GET", SETTINGS_PATH): [(200, SETTINGS)],
            ("PUT", SETTINGS_PATH): [(400, {"detail": "非法组合"}),
                                     (200, {"ok": True})],
            ("POST", SETUP_PATH): [(200, {"ok": True, "completed": True})],
        })
        controller = self.make(http)
        controller.load_settings()
        controller.set_preference("auto_summarize_enabled", False)

        self.assertFalse(controller.complete())
        self.assertFalse(controller.completed)
        self.assertIn("400", controller.last_error)
        self.assertEqual(http.methods()[-1][0], "PUT")

        self.assertTrue(controller.complete())
        self.assertTrue(controller.completed)
        self.assertEqual([call[0] for call in http.methods()],
                         ["GET", "PUT", "PUT", "POST"])

    def test_complete_failure_can_retry(self):
        http = FakeHttp({("POST", SETUP_PATH): [
            (500, {"detail": "database is locked"}),
            (200, {"ok": True, "completed": True}),
        ]})
        controller = self.make(http)
        self.assertFalse(controller.complete())
        self.assertFalse(controller.completed)
        self.assertIn("500", controller.last_error)
        self.assertTrue(controller.complete())
        self.assertTrue(controller.completed)
        self.assertEqual(len(http.calls), 2)

    def test_complete_rejects_explicit_error_payload(self):
        http = FakeHttp({("POST", SETUP_PATH): [(200, {"ok": False, "error": "保存失败"})]})
        controller = self.make(http)
        self.assertFalse(controller.complete())
        self.assertIn("保存失败", controller.last_error)

    def test_cancel_returns_false(self):
        controller = self.make()
        controller.set_compliance(True, True)
        controller.cancel()
        self.assertTrue(controller.cancelled)
        self.assertFalse(controller.completed)
        self.assertFalse(controller.result())

    def test_cancel_stops_download_polling_state(self):
        http = FakeHttp({
            ("POST", DIARIZATION_DOWNLOAD): [(200, {
                "ok": True, "progress": {"status": "running"}})],
            ("POST", DIARIZATION_CANCEL): [(200, {"ok": True, "cancelled": True})],
        })
        controller = self.make(http)
        controller.start_diarization_download()
        controller.cancel()
        self.assertFalse(controller.download_active())


class AvailabilityTests(unittest.TestCase):
    def test_import_does_not_load_qt(self):
        code = (
            "import sys\n"
            "sys.path.insert(0, " + repr(PACKAGING) + ")\n"
            "import setup_wizard\n"
            "print('qt-loaded=' + str(any(m.split('.')[0] == 'PySide6' for m in sys.modules)))\n"
        )
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        completed = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                                   capture_output=True, text=True, encoding="utf-8",
                                   env=env, timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("qt-loaded=False", completed.stdout)
        self.assertTrue(setup_wizard.WINDOW_TITLE.endswith("首次设置向导"))

    def test_wizard_unavailable_without_pyside(self):
        with mock.patch.object(importlib.util, "find_spec", return_value=None):
            self.assertFalse(setup_wizard.wizard_available())

    def test_wizard_available_follows_find_spec(self):
        expected = importlib.util.find_spec("PySide6") is not None
        self.assertEqual(setup_wizard.wizard_available(), expected)

    def test_run_wizard_returns_false_without_qt(self):
        with mock.patch.object(setup_wizard, "wizard_available", return_value=False):
            self.assertFalse(setup_wizard.run_wizard(BASE, TOKEN))

    def test_run_wizard_skips_off_main_thread(self):
        result = {}

        def worker():
            result["value"] = setup_wizard.run_wizard(BASE, TOKEN)

        with mock.patch.object(setup_wizard, "wizard_available", return_value=True):
            thread = threading.Thread(target=worker)
            thread.start()
            thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertIs(result.get("value"), False)

    def test_import_in_qt_blocked_process(self):
        code = (
            "import sys\n"
            "class Blocker:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name.split('.')[0] == 'PySide6':\n"
            "            raise ImportError('PySide6 blocked')\n"
            "        return None\n"
            "sys.meta_path.insert(0, Blocker())\n"
            "sys.path.insert(0, " + repr(PACKAGING) + ")\n"
            "import setup_wizard\n"
            "print(setup_wizard.WINDOW_TITLE)\n"
            "print('qt-loaded=' + str('PySide6' in sys.modules))\n"
        )
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        completed = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                                   capture_output=True, text=True, encoding="utf-8",
                                   env=env, timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("首次设置向导", completed.stdout)
        self.assertIn("qt-loaded=False", completed.stdout)


class ThemePaletteTests(unittest.TestCase):
    def test_light_theme_uses_blue_accent_palette(self):
        self.assertEqual(setup_wizard.LIGHT_THEME["accent"], "#2563eb")
        self.assertEqual(setup_wizard.LIGHT_THEME["accent_deep"], "#1d4ed8")
        self.assertEqual(setup_wizard.LIGHT_THEME["accent_fg"], "#ffffff")
        self.assertEqual(setup_wizard.LIGHT_THEME["accent_weak"], "#eff6ff")
        self.assertEqual(setup_wizard.LIGHT_THEME["accent_ink"], "#1e40af")

    def test_dark_theme_uses_blue_accent_palette(self):
        self.assertEqual(setup_wizard.DARK_THEME["accent"], "#3b82f6")
        self.assertEqual(setup_wizard.DARK_THEME["accent_deep"], "#60a5fa")
        self.assertEqual(setup_wizard.DARK_THEME["accent_fg"], "#0b1220")

    def test_legacy_teal_colors_are_gone(self):
        with open(setup_wizard.__file__, encoding="utf-8") as handle:
            source = handle.read().lower()
        for legacy in ("#39c5bb", "#2aa89f", "#0c6b64", "#e6f8f6"):
            self.assertNotIn(legacy, source)

    def test_wizard_texts_use_glyphs_available_in_yahei(self):
        """预览发现 U+2713 在雅黑里缺字形（渲染成方框），生产文本不得再用。"""
        for value in (setup_wizard.COMPLIANCE_TEXT, setup_wizard.PRIVACY_ACK,
                      setup_wizard.COPYRIGHT_ACK):
            self.assertNotIn("\u2713", value)
        with open(setup_wizard.__file__, encoding="utf-8") as handle:
            self.assertNotIn("\u2713", handle.read())


@unittest.skipUnless(setup_wizard.wizard_available(), "未安装 PySide6")
class QtViewTests(LocalAppDataSandboxMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6 import QtCore, QtGui, QtWidgets
        cls.QtWidgets = QtWidgets
        cls.QtCore = QtCore
        cls.QtGui = QtGui
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def make(self, responses=None, load_settings=True, **kwargs):
        kwargs.setdefault("launcher", mock.Mock(return_value={
            "attempted": False, "browser": "", "command": [], "profile": "",
            "confirmed": False, "error": "未找到 Edge 或 Chrome"}))
        kwargs.setdefault("tutorial_opener", mock.Mock(return_value=(False, "")))
        controller = setup_wizard.WizardController(
            BASE, TOKEN, http=FakeHttp(responses), **kwargs)
        if load_settings:
            controller.load_settings()
        dialog = setup_wizard._build_dialog(controller)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        return controller, dialog

    def base_responses(self, extra=None):
        responses = {
            ("GET", SETTINGS_PATH): [(200, SETTINGS)],
            ("GET", ENVIRONMENT_PATH): [(200, ENV_READY)],
            ("GET", DIARIZATION_PATH): [(200, DIA_MISSING)],
            ("GET", CLI_UPDATES_PATH): [(200, cli_updates())],
        }
        responses.update(extra or {})
        return responses

    @staticmethod
    def accept_first_page(dialog):
        page = dialog.page(setup_wizard.STEP_WELCOME)
        page.privacy_box.setChecked(True)
        page.copyright_box.setChecked(True)

    def test_window_has_five_pages_in_new_order(self):
        controller, dialog = self.make(self.base_responses())
        self.assertEqual(dialog.windowTitle(), setup_wizard.WINDOW_TITLE)
        self.assertEqual(len(dialog.pageIds()), setup_wizard.STEP_COUNT)
        self.assertEqual(dialog.page_title(setup_wizard.STEP_WELCOME), "欢迎使用视频信息提取台")
        self.assertEqual(dialog.page_title(setup_wizard.STEP_COMPONENTS), "组件与下载")
        self.assertEqual(dialog.page_title(setup_wizard.STEP_PREFERENCES), "处理偏好")
        self.assertEqual(dialog.page_title(setup_wizard.STEP_CLOUD), "云服务（可选）")
        self.assertEqual(dialog.page_title(setup_wizard.STEP_FINISH), "完成")

    def test_dark_theme_style_uses_blue_accent(self):
        controller, dialog = self.make({
            ("GET", SETTINGS_PATH): [(200, dict(SETTINGS, ui_theme="dark"))]})
        self.assertEqual(controller.theme, "dark")
        sheet = dialog.styleSheet()
        self.assertIn(setup_wizard.DARK_THEME["bg"], sheet)
        self.assertIn("#3b82f6", sheet)
        self.assertIn("color: #0b1220", sheet)

    def test_light_theme_style_uses_blue_accent(self):
        controller, dialog = self.make(self.base_responses(), load_settings=False)
        self.assertEqual(controller.theme, "light")
        sheet = dialog.styleSheet()
        self.assertIn("#2563eb", sheet)
        self.assertIn("#1d4ed8", sheet)
        self.assertNotIn("#39c5bb", sheet)

    def test_wizard_follows_ui_accent(self):
        """向导必须跟随 ui_accent（与主面板/插件同一套七色），不能恒为蓝色。"""
        controller, dialog = self.make({
            ("GET", SETTINGS_PATH): [(200, dict(SETTINGS, ui_theme="light",
                                                ui_accent="rose"))]})
        self.assertEqual(getattr(controller, "accent", None), "rose")
        sheet = dialog.styleSheet()
        self.assertIn("#ff6b81", sheet)
        self.assertIn("#f04a64", sheet)

    def test_wizard_dark_follows_ui_accent(self):
        controller, dialog = self.make({
            ("GET", SETTINGS_PATH): [(200, dict(SETTINGS, ui_theme="dark",
                                                ui_accent="sky"))]})
        self.assertEqual(getattr(controller, "accent", None), "sky")
        sheet = dialog.styleSheet()
        self.assertIn("#a5e0fb", sheet)

    def _with_system_palette(self, window, base, text):
        original = self.app.palette()
        palette = self.QtGui.QPalette(original)
        for role, value in (
                (self.QtGui.QPalette.ColorRole.Window, window),
                (self.QtGui.QPalette.ColorRole.Base, base),
                (self.QtGui.QPalette.ColorRole.WindowText, text),
                (self.QtGui.QPalette.ColorRole.Text, text)):
            palette.setColor(role, self.QtGui.QColor(value))
        self.app.setPalette(palette)
        self.addCleanup(self.app.setPalette, original)
        return palette

    def test_light_dialog_palette_overrides_dark_system_palette(self):
        # 模拟系统深色调色板：向导必须整页使用 web 令牌浅色底，而不是黑底。
        self._with_system_palette("#000000", "#101010", "#ffffff")
        controller, dialog = self.make(self.base_responses(), load_settings=False)
        palette = dialog.palette()
        self.assertEqual(
            palette.color(self.QtGui.QPalette.ColorRole.Window).name(),
            setup_wizard.LIGHT_THEME["bg"])
        self.assertEqual(
            palette.color(self.QtGui.QPalette.ColorRole.Base).name(),
            setup_wizard.LIGHT_THEME["surface"])
        self.assertEqual(
            palette.color(self.QtGui.QPalette.ColorRole.Text).name(),
            setup_wizard.LIGHT_THEME["text"])
        for page in dialog.pages:
            self.assertEqual(
                page.palette().color(self.QtGui.QPalette.ColorRole.Window).name(),
                setup_wizard.LIGHT_THEME["bg"], page.title)
        sheet = dialog.styleSheet()
        self.assertIn("QStackedWidget#wizardStack", sheet)
        self.assertIn("QWidget#wizardPage", sheet)
        self.assertIn("background: transparent", sheet)

    def test_dark_dialog_palette_uses_web_tokens(self):
        controller, dialog = self.make({
            ("GET", SETTINGS_PATH): [(200, dict(SETTINGS, ui_theme="dark"))]})
        palette = dialog.palette()
        self.assertEqual(
            palette.color(self.QtGui.QPalette.ColorRole.Window).name(),
            setup_wizard.DARK_THEME["bg"])
        self.assertEqual(
            palette.color(self.QtGui.QPalette.ColorRole.Base).name(),
            setup_wizard.DARK_THEME["surface"])
        self.assertEqual(
            palette.color(self.QtGui.QPalette.ColorRole.Text).name(),
            setup_wizard.DARK_THEME["text"])
        for page in dialog.pages:
            self.assertEqual(
                page.palette().color(self.QtGui.QPalette.ColorRole.Window).name(),
                setup_wizard.DARK_THEME["bg"], page.title)

    def test_light_dialog_renders_light_background_with_dark_system_palette(self):
        self._with_system_palette("#000000", "#101010", "#ffffff")
        controller, dialog = self.make(self.base_responses(), load_settings=False)
        for index in range(setup_wizard.STEP_COUNT):
            dialog.go_to(index)
            image = dialog.grab().toImage()
            for x, y in ((3, 300), (870, 300), (440, 5)):
                color = image.pixelColor(x, y)
                self.assertGreater(
                    color.red() + color.green() + color.blue(), 360,
                    "第 %d 页 (%d,%d) 出现深色底：%s"
                    % (index + 1, x, y, color.name()))

    def test_component_scroll_viewport_uses_surface_not_system_base(self):
        self._with_system_palette("#000000", "#101010", "#ffffff")
        controller, dialog = self.make(self.base_responses())
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        viewport = page.scroll.viewport()
        self.assertFalse(viewport.autoFillBackground())
        self.assertEqual(
            viewport.palette().color(self.QtGui.QPalette.ColorRole.Base).name(),
            setup_wizard.LIGHT_THEME["surface"])

    def test_welcome_page_gates_primary_button(self):
        controller, dialog = self.make(self.base_responses())
        page = dialog.page(setup_wizard.STEP_WELCOME)
        self.assertFalse(page.is_complete())
        self.assertFalse(dialog.primary_button.isEnabled())
        page.privacy_box.setChecked(True)
        self.assertFalse(page.is_complete())
        self.assertFalse(dialog.primary_button.isEnabled())
        page.copyright_box.setChecked(True)
        self.assertTrue(page.is_complete())
        self.assertTrue(dialog.primary_button.isEnabled())
        self.assertTrue(controller.compliance_ready())

    def test_next_moves_through_five_steps(self):
        controller, dialog = self.make(self.base_responses())
        self.accept_first_page(dialog)
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_WELCOME)
        dialog.next()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_COMPONENTS)
        dialog.next()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_PREFERENCES)
        dialog.next()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_CLOUD)
        dialog.next()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_FINISH)

    def test_components_page_shows_four_rows(self):
        controller, dialog = self.make(self.base_responses())
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_COMPONENTS)
        self.assertEqual(page.row_count(), 4)
        badges = [row.badge_text() for row in page.rows]
        self.assertEqual(badges[0], "已就绪")
        self.assertEqual(badges[1], "未下载")
        self.assertEqual(badges[2], "未安装")
        self.assertEqual(badges[3], "已就绪")

    def test_components_page_shows_two_external_cli_rows(self):
        controller, dialog = self.make(self.base_responses())
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        self.assertEqual(page.row_count(), 4)
        self.assertEqual(page.cli_row_count(), 2)
        rows = {row.data["key"]: row for row in page.cli_rows}
        self.assertEqual(set(rows), {"cli_douyin", "cli_bili"})
        self.assertIn("douyin-open-cli", rows["cli_douyin"].title_label.text())
        self.assertIn("bit", rows["cli_bili"].title_label.text())
        for row in page.cli_rows:
            self.assertEqual((row.action_button.width(),
                              row.action_button.height()), (96, 32))
            self.assertEqual(row.action_button.text(), "刷新")
            self.assertEqual(row.badge_text(), "已安装")

    def test_cli_row_link_is_selectable_and_refresh_requeries(self):
        first = cli_updates(douyin={
            "installed": False, "version": "", "latest": "1.0.12",
            "update_available": False})
        second = cli_updates(douyin={
            "version": "1.0.12", "latest": "1.0.13",
            "update_available": True})
        responses = self.base_responses({
            ("GET", CLI_UPDATES_PATH): [(200, first), (200, second)]})
        controller, dialog = self.make(responses)
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        row = {item.data["key"]: item for item in page.cli_rows}["cli_douyin"]
        self.assertEqual(row.badge_text(), "未安装")
        self.assertIn(DOUYIN_INSTALL_URL, row.meta_label.text())
        flags = row.meta_label.textInteractionFlags()
        self.assertTrue(flags & self.QtCore.Qt.TextInteractionFlag
                        .TextSelectableByMouse,
                        "外部 CLI 链接必须可选文本以便复制")

        row.action_button.click()
        self.assertEqual(row.badge_text(), "新版可用")
        self.assertIn("建议更新", row.meta_label.text())
        cli_calls = [call for call in controller._http.calls
                     if urlsplit(call["url"]).path == CLI_UPDATES_PATH]
        self.assertEqual(len(cli_calls), 2, "刷新按钮必须重新请求版本检查")

    def test_cli_row_incompatible_is_red(self):
        payload = cli_updates(bili={
            "version": "2.0.2", "latest": "2.0.0",
            "update_available": False, "compatible": False})
        responses = self.base_responses({
            ("GET", CLI_UPDATES_PATH): [(200, payload)]})
        controller, dialog = self.make(responses)
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        row = {item.data["key"]: item for item in page.cli_rows}["cli_bili"]
        self.assertEqual(row.badge_text(), "版本不兼容")
        self.assertEqual(row.data["badge_kind"], "err")
        self.assertEqual(row.data["detail_kind"], "err")
        self.assertIn("手动粘贴", row.meta_label.text())

    def test_cli_row_one_click_install_shows_progress_and_updates_version(self):
        first = cli_updates(douyin={
            "installed": False, "version": "", "managed_version": None})
        responses = self.base_responses({
            ("GET", CLI_UPDATES_PATH): [(200, first), (200, cli_updates())],
            ("POST", DOUYIN_INSTALL_PATH): [
                (200, {"state": "installing", "version": "1.0.12"})],
            ("GET", DOUYIN_INSTALL_PROGRESS_PATH): [
                (200, {"state": "downloading", "version": "1.0.12",
                       "downloaded_bytes": 50, "total_bytes": 100,
                       "error": None}),
                (200, {"state": "done", "version": "1.0.12",
                       "downloaded_bytes": 100, "total_bytes": 100,
                       "error": None}),
            ],
        })
        controller, dialog = self.make(responses)
        self.accept_first_page(dialog)
        dialog.next()
        self.app.processEvents()
        page = dialog.currentPage()
        row = {item.data["key"]: item for item in page.cli_rows}["cli_douyin"]
        self.assertTrue(row.install_button.isVisible(),
                        "未安装时必须显示一键安装按钮")
        self.assertEqual((row.install_button.width(),
                          row.install_button.height()), (96, 32))
        self.assertEqual(row.install_button.text(), "一键安装")
        self.assertIn("安装本软件支持版本 1.0.12",
                      row.install_button.toolTip())
        self.assertEqual(page.cli_row_count(), 2)
        self.assertEqual(page.row_count(), 4)

        row.install_button.click()
        posts = [call for call in controller._http.calls
                 if call["method"] == "POST"
                 and urlsplit(call["url"]).path == DOUYIN_INSTALL_PATH]
        self.assertEqual(len(posts), 1)
        self.assertFalse(row.install_button.isEnabled(),
                         "安装进行中必须禁用一键安装按钮")

        dialog._poll_download()
        self.app.processEvents()
        self.assertTrue(row.progress.isVisible(), "下载中必须显示进度条")
        self.assertIn("下载", row.progress_detail.text())

        dialog._poll_download()
        self.app.processEvents()
        self.assertEqual(row.badge_text(), "已安装")
        self.assertIn("1.0.12", row.meta_label.text())
        self.assertFalse(row.install_button.isVisible(),
                         "受控版本等于支持版本后必须隐藏安装按钮")
        self.assertFalse(row.progress.isVisible())
        self.assertEqual(page.cli_row_count(), 2, "其他 CLI 行必须保留")
        self.assertTrue(page.scroll.widgetResizable(),
                        "滚动区行为不得改变")

    def test_component_rows_and_footer_button_sizes(self):
        controller, dialog = self.make(self.base_responses())
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        for row in page.rows:
            self.assertEqual((row.action_button.width(),
                              row.action_button.height()), (96, 32))
        for button in (dialog.back_button, dialog.primary_button):
            self.assertEqual(button.height(), 36)
        dialog.next()
        self.assertEqual(dialog.skip_button.height(), 36)

    def test_extension_row_installs_and_shows_guidance(self):
        target = os.path.join(self._env_root, "wizard-extension")
        opener = mock.Mock(return_value=(True, "edge", ""))
        controller, dialog = self.make(
            self.base_responses(), opener=opener, extension_dir=target)
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        row = {row.data["key"]: row for row in page.rows}["extension"]
        self.assertEqual((row.action_button.width(),
                          row.action_button.height()), (96, 32))
        self.assertEqual(row.action_button.text(), "安装")
        self.assertEqual(row.badge_text(), "未安装")

        row.action_button.click()
        self.assertTrue(os.path.isfile(os.path.join(target, "manifest.json")))
        opener.assert_called_once_with()
        self.assertEqual(row.badge_text(), "已安装")
        self.assertTrue(row.action_button.isEnabled())
        self.assertIn("加载解压缩的扩展", page.note_label.text())
        self.assertIn("上方", page.note_label.text())
        self.assertIn("配对码", page.note_label.text())
        self.assertIn(os.path.abspath(target), row.data["detail"])
        self.assertIn("已安装", " ".join(
            label.text() for label in page.findChildren(self.QtWidgets.QLabel)))

    def test_extension_row_failure_is_shown_without_crash(self):
        controller, dialog = self.make(self.base_responses())
        controller.extension_source_dir = lambda: os.path.join(
            self._env_root, "missing-extension")
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        row = {row.data["key"]: row for row in page.rows}["extension"]
        row.action_button.click()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(row.badge_text(), "安装失败")
        self.assertIn("未找到随包浏览器插件", page.note_label.text())

    def test_components_skip_link_advances(self):
        controller, dialog = self.make(self.base_responses())
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        page.skip_all_button.click()
        self.assertTrue(controller.components_skipped)
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_PREFERENCES)

    def test_preferences_page_controls_update_controller(self):
        controller, dialog = self.make(self.base_responses())
        self.accept_first_page(dialog)
        dialog.next()
        dialog.next()
        page = dialog.currentPage()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_PREFERENCES)
        self.assertEqual(page.engine_combo.currentData(), "local")
        self.assertTrue(page.summary_switch.isOn())
        self.assertFalse(page.diarization_switch.isOn())
        self.assertTrue(page.ocr_switch.isOn())

        page.summary_switch.setOn(False)
        page.diarization_switch.setOn(True)
        page.engine_combo.setCurrentIndex(1)
        self.assertFalse(controller.preference_value("auto_summarize_enabled"))
        self.assertTrue(controller.preference_value("diarization_enabled"))
        self.assertEqual(controller.preference_value("asr_backend"), "doubao")

    def test_skip_buttons_exist_on_components_preferences_cloud(self):
        controller, dialog = self.make(self.base_responses())
        self.accept_first_page(dialog)
        dialog.next()
        self.assertFalse(dialog.skip_button.isVisible())
        self.assertTrue(dialog.currentPage().skip_all_button.isVisible())

        dialog.next()
        self.assertTrue(dialog.skip_button.isVisible())
        self.assertEqual(dialog.skip_button.text(), "跳过，使用默认设置")

        dialog.next()
        self.assertTrue(dialog.skip_button.isVisible())
        self.assertEqual(dialog.skip_button.text(), "跳过")

    def test_preferences_skip_advances_without_staged_changes(self):
        controller, dialog = self.make(self.base_responses())
        self.accept_first_page(dialog)
        dialog.next()
        dialog.next()
        page = dialog.currentPage()
        page.summary_switch.setOn(False)
        dialog.skip_button.click()
        self.assertTrue(controller.preferences_skipped)
        self.assertFalse(controller.preferences_dirty)
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_CLOUD)

    def test_cloud_page_lists_four_keys(self):
        controller, dialog = self.make(self.base_responses())
        self.accept_first_page(dialog)
        for _ in range(3):
            dialog.next()
        page = dialog.currentPage()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_CLOUD)
        self.assertEqual(page.card_count(), 4)
        dialog.skip_button.click()
        self.assertTrue(controller.cloud_skipped)
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_FINISH)

    def test_finish_page_writes_preferences_before_setup(self):
        http = FakeHttp(self.base_responses({
            ("PUT", SETTINGS_PATH): [(200, {"ok": True})],
            ("POST", SETUP_PATH): [(200, {"ok": True})],
        }))
        controller = setup_wizard.WizardController(BASE, TOKEN, http=http)
        controller.load_settings()
        dialog = setup_wizard._build_dialog(controller)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        self.accept_first_page(dialog)
        dialog.next()  # 组件
        dialog.next()  # 偏好
        dialog.currentPage().summary_switch.setOn(False)
        dialog.next()  # 云服务
        dialog.next()  # 完成
        page = dialog.currentPage()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_FINISH)
        dialog.primary_button.click()
        self.assertTrue(controller.completed)
        self.assertEqual([call[0] for call in http.methods()][-2:], ["PUT", "POST"])
        self.assertIn("设置完成", page.status_label.text())

    def test_finish_failure_can_retry(self):
        http = FakeHttp(self.base_responses({
            ("POST", SETUP_PATH): [(500, {"detail": "db locked"}),
                                   (200, {"ok": True, "completed": True})],
        }))
        controller = setup_wizard.WizardController(BASE, TOKEN, http=http)
        controller.load_settings()
        dialog = setup_wizard._build_dialog(controller)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        self.accept_first_page(dialog)
        for _ in range(4):
            dialog.next()
        page = dialog.currentPage()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_FINISH)
        dialog.primary_button.click()
        self.assertFalse(controller.completed)
        self.assertIn("500", page.status_label.text())
        self.assertTrue(page.retry_button.isVisible())
        page.retry_button.click()
        self.assertTrue(controller.completed)
        self.assertIn("设置完成", page.status_label.text())

    def test_full_flow_with_download_and_preferences(self):
        http = FakeHttp(self.base_responses({
            ("POST", DIARIZATION_DOWNLOAD): [(200, {
                "ok": True, "progress": {"status": "running"}})],
            ("GET", DIARIZATION_PROGRESS): [
                (200, {"status": "running", "percent": 45.0,
                       "downloaded_bytes": 15_000_000, "total_bytes": 34_293_000}),
                (200, {"status": "done", "percent": 100.0}),
            ],
            ("GET", DIARIZATION_PATH): [(200, DIA_MISSING), (200, DIA_READY)],
            ("PUT", SETTINGS_PATH): [(200, {"ok": True})],
            ("POST", SETUP_PATH): [(200, {"ok": True})],
        }))
        controller = setup_wizard.WizardController(BASE, TOKEN, http=http)
        controller.load_settings()
        dialog = setup_wizard._build_dialog(controller)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        self.accept_first_page(dialog)

        dialog.next()  # 组件
        page = dialog.currentPage()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_COMPONENTS)
        page.rows[1].action_button.click()
        self.assertTrue(controller.download_active())
        dialog._poll_download()
        self.assertEqual(page.rows[1].badge_text(), "下载中 45%")
        dialog._poll_download()
        self.assertEqual(page.rows[1].badge_text(), "已就绪")
        self.assertFalse(controller.download_active())

        dialog.next()  # 偏好
        dialog.currentPage().summary_switch.setOn(False)
        dialog.next()  # 云服务
        dialog.next()  # 完成
        page = dialog.currentPage()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_FINISH)
        summary = " ".join(
            label.text() for label in page.findChildren(self.QtWidgets.QLabel))
        self.assertIn("已下载 2 / 跳过 0", summary)
        dialog.primary_button.click()
        self.assertTrue(controller.completed)
        self.assertEqual([call[0] for call in http.methods()][-2:], ["PUT", "POST"])
        self.assertIn("设置完成", page.status_label.text())

    def test_finish_summary_marks_skipped_extension(self):
        controller, dialog = self.make(self.base_responses())
        self.accept_first_page(dialog)
        dialog.next()
        dialog.currentPage().skip_all_button.click()
        dialog.next()
        dialog.next()
        page = dialog.currentPage()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_FINISH)
        summary = " ".join(
            label.text() for label in page.findChildren(self.QtWidgets.QLabel))
        self.assertIn("浏览器插件", summary)
        self.assertIn("已跳过", summary)

    def test_finish_summary_marks_installed_extension(self):
        target = os.path.join(self._env_root, "wizard-extension")
        opener = mock.Mock(return_value=(True, "edge", ""))
        controller, dialog = self.make(
            self.base_responses(), opener=opener, extension_dir=target)
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        row = {row.data["key"]: row for row in page.rows}["extension"]
        row.action_button.click()
        page.skip_all_button.click()
        dialog.next()
        dialog.next()
        page = dialog.currentPage()
        summary = " ".join(
            label.text() for label in page.findChildren(self.QtWidgets.QLabel))
        self.assertIn("浏览器插件", summary)
        self.assertIn("已安装", summary)

    def test_local_model_row_downloads_with_progress_and_cancels(self):
        http = FakeHttp(self.base_responses({
            ("GET", ENVIRONMENT_PATH): [(200, ENV_NO_MODELS), (200, ENV_READY)],
            ("POST", LOCAL_MODEL_DOWNLOAD): [(200, {
                "ok": True, "progress": {"status": "running"}})],
            ("POST", LOCAL_MODEL_CANCEL): [(200, {"ok": True, "cancelled": True})],
            ("GET", LOCAL_MODEL_PROGRESS): [
                (200, {"status": "idle"}),
                (200, {"status": "failed", "cancelled": True, "percent": 20.0,
                       "error": "已取消下载"}),
            ],
        }))
        controller = setup_wizard.WizardController(BASE, TOKEN, http=http)
        controller.load_settings()
        dialog = setup_wizard._build_dialog(controller)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        row = page.rows[0]
        self.assertEqual(row.data["key"], "whisper")
        self.assertEqual(row.badge_text(), "未下载")
        self.assertEqual(row.action_button.text(), "下载")
        self.assertTrue(row.action_button.isEnabled())
        self.assertEqual((row.action_button.width(),
                          row.action_button.height()), (96, 32))

        row.action_button.click()
        self.assertTrue(controller.local_download_active())
        self.app.processEvents()
        self.assertEqual(row.badge_text(), "下载中 0%")
        self.assertEqual(row.action_button.text(), "取消")
        self.assertTrue(row.progress.isVisible())

        dialog._poll_download()
        self.assertEqual(row.badge_text(), "已取消")
        self.assertEqual(row.action_button.text(), "下载")
        self.assertFalse(controller.local_download_active())

    def test_local_model_row_shows_ready_after_download(self):
        http = FakeHttp(self.base_responses({
            ("GET", ENVIRONMENT_PATH): [(200, ENV_NO_MODELS), (200, ENV_READY)],
            ("POST", LOCAL_MODEL_DOWNLOAD): [(200, {
                "ok": True, "progress": {"status": "running"}})],
            ("GET", LOCAL_MODEL_PROGRESS): [
                (200, {"status": "idle"}),
                (200, {"status": "running", "percent": 45.0,
                       "downloaded_bytes": 729_000_000,
                       "total_bytes": 1_620_000_000}),
                (200, {"status": "done", "percent": 100.0, "ready": True}),
            ],
        }))
        controller = setup_wizard.WizardController(BASE, TOKEN, http=http)
        controller.load_settings()
        dialog = setup_wizard._build_dialog(controller)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        row = page.rows[0]
        row.action_button.click()
        dialog._poll_download()
        self.assertEqual(row.badge_text(), "下载中 45%")
        self.assertAlmostEqual(row.progress._percent, 45.0, places=1)
        dialog._poll_download()
        self.assertEqual(row.badge_text(), "已就绪")
        self.assertEqual(row.action_button.text(), "已下载")
        self.assertFalse(row.action_button.isEnabled())
        self.assertFalse(row.progress.isVisible())

    def test_progress_bar_distinguishes_indeterminate_and_determinate_states(self):
        controller = setup_wizard.WizardController(BASE, TOKEN, http=FakeHttp(
            self.base_responses()))
        controller.load_settings()
        dialog = setup_wizard._build_dialog(controller)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        self.accept_first_page(dialog)
        dialog.next()
        progress = dialog.currentPage().rows[0].progress

        progress.setValue(-1)
        self.assertIsNone(progress._percent)
        self.assertIn("未知", progress.accessibleDescription())
        progress.setValue(45)
        self.assertAlmostEqual(progress._percent, 45.0)
        self.assertIn("45", progress.accessibleDescription())

    def test_finish_summary_counts_local_model_download(self):
        http = FakeHttp(self.base_responses({
            ("GET", ENVIRONMENT_PATH): [(200, ENV_NO_MODELS), (200, ENV_READY)],
            ("POST", LOCAL_MODEL_DOWNLOAD): [(200, {
                "ok": True, "progress": {"status": "running"}})],
            ("GET", LOCAL_MODEL_PROGRESS): [
                (200, {"status": "idle"}),
                (200, {"status": "done", "percent": 100.0, "ready": True}),
            ],
            ("PUT", SETTINGS_PATH): [(200, {"ok": True})],
            ("POST", SETUP_PATH): [(200, {"ok": True})],
        }))
        controller = setup_wizard.WizardController(BASE, TOKEN, http=http)
        controller.load_settings()
        dialog = setup_wizard._build_dialog(controller)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        page.rows[0].action_button.click()
        dialog._poll_download()
        dialog.next()
        dialog.next()
        dialog.next()
        page = dialog.currentPage()
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_FINISH)
        summary = " ".join(
            label.text() for label in page.findChildren(self.QtWidgets.QLabel))
        self.assertIn("已下载 1 / 跳过 1", summary)
        self.assertIn("本地转写模型", summary)

    def test_cancel_download_updates_row_to_cancelled(self):
        http = FakeHttp(self.base_responses({
            ("POST", DIARIZATION_DOWNLOAD): [(200, {
                "ok": True, "progress": {"status": "running"}})],
            ("POST", DIARIZATION_CANCEL): [(200, {"ok": True, "cancelled": True})],
            ("GET", DIARIZATION_PROGRESS): [(200, {
                "status": "failed", "cancelled": True, "percent": 20.0,
                "error": "已取消下载"})],
        }))
        controller = setup_wizard.WizardController(BASE, TOKEN, http=http)
        controller.load_settings()
        dialog = setup_wizard._build_dialog(controller)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        row = page.rows[1]
        row.action_button.click()          # 开始下载
        self.assertEqual(row.badge_text(), "下载中 0%")
        row.action_button.click()          # 取消
        dialog._poll_download()
        self.assertEqual(row.badge_text(), "已取消")
        self.assertEqual(row.action_button.text(), "下载")
        self.assertFalse(controller.download_active())

    def test_closing_dialog_cancels(self):
        controller, dialog = self.make(self.base_responses())
        dialog.reject()
        self.assertTrue(controller.cancelled)
        self.assertFalse(controller.result())

    def test_closing_dialog_cancels_running_download(self):
        http = FakeHttp(self.base_responses({
            ("POST", DIARIZATION_DOWNLOAD): [(200, {
                "ok": True, "progress": {"status": "running"}})],
            ("POST", DIARIZATION_CANCEL): [(200, {"ok": True, "cancelled": True})],
        }))
        controller = setup_wizard.WizardController(BASE, TOKEN, http=http)
        controller.load_settings()
        dialog = setup_wizard._build_dialog(controller)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        self.accept_first_page(dialog)
        dialog.next()
        page = dialog.currentPage()
        page.rows[1].action_button.click()
        self.assertTrue(controller.download_active())
        dialog.reject()
        self.assertTrue(controller.cancelled)
        self.assertIn(("POST", DIARIZATION_CANCEL), http.methods())


class ManagedCliInstallDocsTest(unittest.TestCase):
    """文档必须与受控安装策略、端点和新增字段保持一致。"""

    @classmethod
    def setUpClass(cls):
        def read(*parts):
            with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
                return f.read()
        cls.external = read("skill", "aivideo-studio", "references",
                            "external-clis.md")
        cls.api = read("skill", "aivideo-studio", "references", "api.md")
        cls.commands = read("skill", "aivideo-studio", "references",
                            "commands.md")
        cls.readme = read("README.md")
        cls.skill = read("skill", "aivideo-studio", "SKILL.md")

    def test_external_clis_documents_managed_copy_policy(self):
        for token in ("1.0.12", "1.0.4", "%LOCALAPPDATA%",
                      "external-cli", "SHA256", "受控", "外部安装",
                      "失败关闭"):
            self.assertIn(token, self.external,
                          "external-clis.md 缺少受控安装策略：%s" % token)
        self.assertIn("douyin-open-cli\\", self.external)
        self.assertIn("bit", self.external)

    def test_api_and_commands_document_install_endpoints_and_fields(self):
        for doc in (self.api, self.commands):
            for token in ("/api/douyin/official/install",
                          "/api/douyin/official/install/progress",
                          "/api/bili/install",
                          "/api/bili/install/progress",
                          "supported_version", "managed_version",
                          "install_in_progress"):
                self.assertIn(token, doc,
                              "接口文档缺少受控安装契约：%s" % token)

    def test_readme_and_skill_mention_one_click_install(self):
        for doc in (self.readme, self.skill):
            self.assertIn("一键安装", doc)
            self.assertIn("受控", doc)
            self.assertIn("支持版本", doc)


if __name__ == "__main__":
    unittest.main()


TUTORIAL_FILE = os.path.join(ROOT, "docs", "tutorials", "cloud.html")
MODELS_PATH = "/api/settings/models"


class CloudConfigTests(LocalAppDataSandboxMixin, unittest.TestCase):
    def make(self, http=None):
        return setup_wizard.WizardController(
            BASE, TOKEN, http=http or FakeHttp())

    def test_vision_preference_is_staged_and_saved(self):
        controller = self.make(FakeHttp({
            ("GET", SETTINGS_PATH): [(200, SETTINGS)]}))
        controller.load_settings()
        self.assertFalse(controller.preference_value("vision_enabled"))
        controller.set_preference("vision_enabled", True)
        self.assertEqual(controller.preference_payload(),
                         {"vision_enabled": True})

    def test_cloud_defaults_summary_provider_to_deepseek(self):
        controller = self.make(FakeHttp({
            ("GET", SETTINGS_PATH): [(200, SETTINGS)]}))
        controller.load_settings()
        summary = controller.cloud_draft("summary")
        self.assertEqual(summary["provider"], "deepseek")
        self.assertIn("deepseek.com", summary["api_base"])
        vision = controller.cloud_draft("vision")
        self.assertIn(vision["provider"], ("qwen", "openai"))
        self.assertEqual(vision["model"], "qwen3.8-omni-flash")
        self.assertTrue(controller.cloud_model_supports_vision(
            vision["model"]))

    def test_cloud_payload_writes_four_keys_and_complete_persists(self):
        http = FakeHttp({
            ("GET", SETTINGS_PATH): [(200, SETTINGS)],
            ("PUT", SETTINGS_PATH): [(200, {"ok": True})],
            ("POST", SETUP_PATH): [(200, {"ok": True})],
        })
        controller = self.make(http)
        controller.load_settings()
        controller.set_cloud_key("summary", "sk-summary-secret")
        controller.set_cloud_key("asr", "sk-doubao-secret")
        controller.set_cloud_key("vision", "sk-vision-secret")
        controller.set_cloud_key("search", "sk-search-secret")
        payload = controller.cloud_payload()
        self.assertEqual(payload["api_key"], "sk-summary-secret")
        self.assertEqual(payload["asr_doubao_key"], "sk-doubao-secret")
        self.assertEqual(payload["vision_api_key"], "sk-vision-secret")
        self.assertEqual(payload["search_api_key"], "sk-search-secret")
        self.assertEqual(payload["provider"], "deepseek")
        self.assertTrue(payload["vision_model"])

        # 设置状态展示不得回显明文密钥。
        rendered = json.dumps(controller.cloud_items(), ensure_ascii=False)
        for secret in ("sk-summary-secret", "sk-doubao-secret",
                       "sk-vision-secret", "sk-search-secret"):
            self.assertNotIn(secret, rendered)

        self.assertTrue(controller.complete())
        put = next(call for call in http.calls
                   if call["method"] == "PUT")
        self.assertEqual(put["payload"]["values"]["api_key"],
                         "sk-summary-secret")
        self.assertEqual(put["payload"]["values"]["vision_api_key"],
                         "sk-vision-secret")

    def test_vision_openai_provider_round_trip_and_payload_stay_synced(self):
        settings = dict(SETTINGS, vision_provider="openai",
                        vision_api_base="https://vision.example/v1",
                        vision_model="gpt-4o")
        controller = self.make(FakeHttp({
            ("GET", SETTINGS_PATH): [(200, settings)]}))
        controller.load_settings()
        self.assertEqual(controller.cloud_draft("vision")["provider"], "openai")

        controller.set_cloud_field("vision", "provider", "qwen")
        draft = controller.cloud_draft("vision")
        self.assertEqual(draft["api_base"], setup_wizard.CLOUD_DEFAULT_VISION_BASE)
        self.assertEqual(draft["model"], "gpt-4o",
                         "切换服务商不得覆盖用户已选模型")
        controller.set_cloud_field("vision", "provider", "openai")
        controller.set_cloud_field("vision", "api_base",
                                   "https://vision.example/v1")
        payload = controller.cloud_payload()
        self.assertEqual(payload["vision_provider"], "openai")
        self.assertEqual(payload["vision_model"], "gpt-4o")

        controller.load_settings()
        self.assertEqual(controller.cloud_draft("vision")["provider"], "openai")

    def test_cloud_keys_are_not_written_to_qtextedit(self):
        controller = self.make(FakeHttp({
            ("GET", SETTINGS_PATH): [(200, SETTINGS)]}))
        controller.load_settings()
        controller.set_cloud_key("summary", "sk-very-secret")
        self.assertNotIn("sk-very-secret", controller.last_error)
        self.assertNotIn("sk-very-secret", str(controller.settings))

    def test_fetch_cloud_models_uses_vision_draft_and_autoselects(self):
        http = FakeHttp({
            ("GET", SETTINGS_PATH): [(200, SETTINGS)],
            (("POST"), MODELS_PATH): [(200, {
                "ok": True,
                "models": ["qwen3-max", "qwen-vl-max", "qwen-vl-plus",
                           "gpt-4o"],
            })],
        })
        controller = self.make(http)
        controller.load_settings()
        controller.set_cloud_field("vision", "api_base",
                                   "https://relay.example.com/v1")
        controller.set_cloud_key("vision", "sk-vision")
        self.assertTrue(controller.fetch_cloud_models("vision"))
        call = http.calls[-1]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], BASE + MODELS_PATH)
        self.assertEqual(call["payload"]["values"]["vision_api_base"],
                         "https://relay.example.com/v1")
        self.assertEqual(controller.cloud_draft("vision")["model"],
                         "qwen-vl-plus")
        self.assertEqual(controller.cloud_warning("vision"), "")
        self.assertIn("qwen3-max", controller.cloud_model_options("vision"))

    def test_unsupported_vision_model_is_selectable_but_warned(self):
        controller = self.make(FakeHttp({
            ("GET", SETTINGS_PATH): [(200, SETTINGS)]}))
        controller.load_settings()
        controller.apply_cloud_models("vision", ["qwen3-max", "qwen-vl-plus"])
        controller.select_cloud_model("vision", "qwen3-max")
        self.assertEqual(controller.cloud_draft("vision")["model"], "qwen3-max")
        self.assertIn("该模型可能不支持视觉理解",
                      controller.cloud_warning("vision"))

    def test_fetch_cloud_models_reports_error_without_leaking_key(self):
        http = FakeHttp({
            ("GET", SETTINGS_PATH): [(200, SETTINGS)],
            ("POST", MODELS_PATH): [(401, {"detail": "unauthorized"})],
        })
        controller = self.make(http)
        controller.load_settings()
        controller.set_cloud_key("vision", "sk-secret-never-log")
        self.assertFalse(controller.fetch_cloud_models("vision"))
        self.assertNotIn("sk-secret-never-log",
                         controller.cloud_model_error("vision"))

    def test_tutorial_anchors_exist_in_static_page(self):
        with open(TUTORIAL_FILE, encoding="utf-8") as handle:
            page = handle.read()
        for anchor in ("deepseek", "doubao", "qwen", "search", "extension"):
            self.assertIn('id="%s"' % anchor, page)
        controller = self.make()
        self.assertTrue(controller.tutorial_url("summary").endswith("#deepseek"))
        self.assertTrue(controller.tutorial_url("asr").endswith("#doubao"))
        self.assertTrue(controller.tutorial_url("vision").endswith("#qwen"))
        self.assertTrue(controller.tutorial_url("search").endswith("#search"))
        self.assertTrue(controller.tutorial_url("extension").endswith("#extension"))

    def test_tutorial_opens_system_browser_file_url(self):
        with mock.patch("setup_wizard.webbrowser.open",
                        return_value=True) as opener:
            opened, url, error = setup_wizard.open_tutorial("vision")
        self.assertTrue(opened)
        self.assertEqual(error, "")
        self.assertTrue(url.startswith("file:///"))
        self.assertTrue(url.endswith("#qwen"))
        opener.assert_called_once_with(url)


class CloudWizardViewTests(LocalAppDataSandboxMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6 import QtCore, QtWidgets
        cls.QtWidgets = QtWidgets
        cls.QtCore = QtCore
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def make(self, responses=None):
        controller = setup_wizard.WizardController(
            BASE, TOKEN, http=FakeHttp(responses))
        controller.load_settings()
        dialog = setup_wizard._build_dialog(controller)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        return controller, dialog

    def base_responses(self):
        return {
            ("GET", SETTINGS_PATH): [(200, SETTINGS)],
            ("GET", ENVIRONMENT_PATH): [(200, ENV_READY)],
            ("GET", DIARIZATION_PATH): [(200, DIA_MISSING)],
            ("GET", CLI_UPDATES_PATH): [(200, cli_updates())],
        }

    def go_cloud(self, dialog):
        page = dialog.page(setup_wizard.STEP_WELCOME)
        page.privacy_box.setChecked(True)
        page.copyright_box.setChecked(True)
        for _ in range(3):
            dialog.next()
        return dialog.currentPage()

    def test_preferences_page_has_vision_switch(self):
        controller, dialog = self.make(self.base_responses())
        page = dialog.page(setup_wizard.STEP_PREFERENCES)
        page.vision_switch.setOn(True)
        self.assertTrue(controller.preference_value("vision_enabled"))

    def test_cloud_page_has_four_interactive_groups(self):
        controller, dialog = self.make(self.base_responses())
        page = self.go_cloud(dialog)
        self.assertEqual(dialog.currentId(), setup_wizard.STEP_CLOUD)
        self.assertEqual(page.card_count(), 4)
        self.assertEqual(set(page.group_widgets),
                         {"summary", "asr", "vision", "search"})
        for group in page.group_widgets.values():
            self.assertIn("key", group)
            self.assertIn("tutorial", group)
        self.assertIn("provider", page.group_widgets["summary"])
        self.assertIn("model", page.group_widgets["summary"])
        self.assertIn("fetch", page.group_widgets["summary"])
        self.assertIn("model", page.group_widgets["vision"])
        self.assertIn("fetch", page.group_widgets["vision"])

    def test_cloud_provider_is_left_aligned_with_api_fields(self):
        controller, dialog = self.make(self.base_responses())
        page = self.go_cloud(dialog)
        for group in ("summary", "vision"):
            widgets = page.group_widgets[group]
            self.assertEqual(widgets["provider"].x(), widgets["api_base"].x(),
                             "%s 服务商必须与 API 输入框左对齐" % group)

    def test_cloud_model_combo_reuses_visible_arrow_select_control(self):
        controller, dialog = self.make(self.base_responses())
        page = self.go_cloud(dialog)
        model = page.group_widgets["vision"]["model"]
        self.assertEqual(type(model).__name__, "Select",
                         "模型下拉必须复用带可见箭头的 Select，而非被全局样式隐藏箭头的原生 QComboBox")
        self.assertTrue(model.isEditable(), "模型仍需允许用户自行输入")

    def test_cloud_model_fetch_populates_combo_even_when_it_has_focus(self):
        responses = self.base_responses()
        responses[("POST", MODELS_PATH)] = [(200, {
            "ok": True, "models": ["qwen3-max", "qwen-vl-max", "gpt-4o"]})]
        controller, dialog = self.make(responses)
        page = self.go_cloud(dialog)
        model = page.group_widgets["vision"]["model"]
        dialog.activateWindow()
        page.scroll.ensureWidgetVisible(model)
        page.setFocus()
        model.setFocus()
        self.app.processEvents()
        self.assertTrue(model.hasFocus(), "用例必须覆盖组合框持有焦点的真实点击路径")
        page._fetch_models("vision")
        self.assertGreaterEqual(model.count(), 2)
        self.assertIn("qwen-vl-max", [model.itemText(i) for i in range(model.count())])
        self.assertIn("gpt-4o", [model.itemText(i) for i in range(model.count())])

    def test_cloud_page_tutorial_button_opens_matching_anchor(self):
        controller, dialog = self.make(self.base_responses())
        page = self.go_cloud(dialog)
        with mock.patch("setup_wizard.webbrowser.open",
                        return_value=True) as opener:
            page.group_widgets["vision"]["tutorial"].click()
        url = opener.call_args[0][0]
        self.assertTrue(url.endswith("#qwen"))

    def test_cloud_page_gpu_row_shows_specific_reason(self):
        environment = dict(
            ENV_READY,
            gpu={"cuda_available": False,
                 "fallback_reason": "Blackwell 架构过新，当前 CUDA 运行库不兼容"
                                    "（缺少 cuBLAS），已使用 CPU/int8"})
        responses = self.base_responses()
        responses[("GET", ENVIRONMENT_PATH)] = [(200, environment)]
        controller, dialog = self.make(responses)
        page = dialog.page(setup_wizard.STEP_COMPONENTS)
        page.on_enter()
        row = {item["label"]: item for item in
               page.rows[3].data["detail_rows"]}["GPU"]
        self.assertIn("Blackwell", row["text"])
        self.assertIn("cuBLAS", row["text"])

    def test_plugin_autoload_builds_edge_command(self):
        target = os.path.join(self._env_root, "ext-target")
        os.makedirs(target, exist_ok=True)
        profile = os.path.join(self._env_root, "edge-profile")
        popen = mock.Mock()
        result = setup_wizard.launch_browser_with_extension(
            target, profile,
            browsers=[("edge", "msedge.exe", setup_wizard.EDGE_EXTENSIONS_URL)],
            popen=popen)
        self.assertTrue(result["attempted"])
        self.assertEqual(result["browser"], "edge")
        self.assertFalse(result["confirmed"])
        command = popen.call_args[0][0]
        self.assertIn("--load-extension=%s" % target, command)
        self.assertTrue(any(part.startswith("--user-data-dir=")
                            for part in command))
        self.assertTrue(os.path.isdir(profile))

    def test_plugin_failure_opens_extension_tutorial(self):
        target = os.path.join(self._env_root, "ext-target")
        launcher = mock.Mock(return_value={
            "attempted": False, "browser": "", "command": [],
            "profile": "", "confirmed": False, "error": "no edge"})
        opener = mock.Mock(return_value=(False, "", "no edge"))
        tutorial = mock.Mock(return_value=(True, ""))
        controller = setup_wizard.WizardController(
            BASE, TOKEN, http=FakeHttp({}), opener=opener,
            extension_dir=target, launcher=launcher,
            tutorial_opener=tutorial)
        result = controller.install_extension()
        self.assertTrue(result["installed"])
        tutorial.assert_called_once()
        self.assertTrue(tutorial.call_args[0][0].endswith("#extension"))
        self.assertTrue(result["tutorial"]["opened"])
        self.assertIn("教程", controller.extension_hint_text())


class SettingsActionLayoutTests(LocalAppDataSandboxMixin, unittest.TestCase):
    """向导设置页与主程序设置页共用按钮规格：36px 高、成组右对齐、留白一致。"""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6 import QtCore, QtWidgets
        cls.QtWidgets = QtWidgets
        cls.QtCore = QtCore
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def make(self, responses=None):
        controller = setup_wizard.WizardController(
            BASE, TOKEN, http=FakeHttp(responses))
        controller.load_settings()
        dialog = setup_wizard._build_dialog(controller)
        dialog.show()
        self.addCleanup(dialog.deleteLater)
        return controller, dialog

    def base_responses(self):
        return {
            ("GET", SETTINGS_PATH): [(200, SETTINGS)],
            ("GET", ENVIRONMENT_PATH): [(200, ENV_READY)],
            ("GET", DIARIZATION_PATH): [(200, DIA_MISSING)],
            ("GET", CLI_UPDATES_PATH): [(200, cli_updates())],
        }

    def go_cloud(self, dialog):
        page = dialog.page(setup_wizard.STEP_WELCOME)
        page.privacy_box.setChecked(True)
        page.copyright_box.setChecked(True)
        for _ in range(3):
            dialog.next()
        return dialog.currentPage()

    def test_layout_tokens_match_main_settings_page(self):
        self.assertEqual(setup_wizard.CONTROL_HEIGHT, 36)
        self.assertEqual(setup_wizard.ACTION_GAP, 8)
        self.assertEqual(setup_wizard.CARD_PAD, 12)

    def test_cloud_action_buttons_share_36px_height(self):
        controller, dialog = self.make(self.base_responses())
        page = self.go_cloud(dialog)
        self.app.processEvents()
        for group in ("summary", "vision"):
            fetch = page.group_widgets[group]["fetch"]
            self.assertEqual(fetch.minimumHeight(),
                             setup_wizard.CONTROL_HEIGHT,
                             "获取模型列表按钮必须统一 36px 高")
            self.assertEqual(fetch.maximumHeight(),
                             setup_wizard.CONTROL_HEIGHT)
        for group in ("summary", "asr", "vision", "search"):
            tutorial = page.group_widgets[group]["tutorial"]
            self.assertEqual(tutorial.minimumHeight(),
                             setup_wizard.CONTROL_HEIGHT,
                             "卡片头部的教程按钮必须与同类按钮同高")
        for button in (dialog.back_button, dialog.skip_button,
                       dialog.primary_button):
            self.assertEqual(button.height(), setup_wizard.CONTROL_HEIGHT)

    def test_cloud_action_group_is_right_aligned_with_shared_gap(self):
        controller, dialog = self.make(self.base_responses())
        page = self.go_cloud(dialog)
        self.app.processEvents()
        for group in ("summary", "vision"):
            fetch = page.group_widgets[group]["fetch"]
            row = page.group_widgets[group]["fetch_row"]
            self.assertIsNotNone(row, "操作按钮必须放在独立操作组里")
            self.assertEqual(row.spacing(), setup_wizard.ACTION_GAP)
            self.assertIsNotNone(row.itemAt(0).spacerItem(),
                                 "操作组必须用弹性空白把按钮推到右侧")
            self.assertIs(row.itemAt(row.count() - 1).widget(), fetch)

    def test_card_padding_top_equals_right_and_layout_gap_is_shared(self):
        controller, dialog = self.make(self.base_responses())
        page = self.go_cloud(dialog)
        self.app.processEvents()
        for card in page.cards:
            layout = card.layout()
            margins = layout.contentsMargins()
            self.assertEqual(margins.top(), setup_wizard.CARD_PAD)
            self.assertEqual(margins.right(), setup_wizard.CARD_PAD)
            self.assertEqual(margins.bottom(), setup_wizard.CARD_PAD)
            self.assertEqual(layout.spacing(), setup_wizard.ACTION_GAP)

        preferences = dialog.page(setup_wizard.STEP_PREFERENCES)
        self.app.processEvents()
        card = getattr(preferences, "card", None)
        self.assertIsNotNone(card, "处理偏好页缺少卡片引用，无法校验留白")
        margins = card.layout().contentsMargins()
        self.assertEqual(margins.top(), setup_wizard.CARD_PAD)
        self.assertEqual(margins.right(), setup_wizard.CARD_PAD)


class ExtensionRefreshTests(unittest.TestCase):
    """升级刷新：随包插件版本变化时同步用户目录副本，不重跑向导。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="video-wizard-ext-refresh-")
        self.addCleanup(self.temp.cleanup)
        self.source = os.path.join(self.temp.name, "source")
        self.target = os.path.join(self.temp.name, "target")
        os.makedirs(self.source)
        os.makedirs(self.target)
        self._write_manifest(self.source, "2.0.3")
        self._write_manifest(self.target, "2.0.2")
        with open(os.path.join(self.source, "content.js"), "w",
                  encoding="utf-8") as handle:
            handle.write("// new")

    @staticmethod
    def _write_manifest(directory, version):
        with open(os.path.join(directory, "manifest.json"), "w",
                  encoding="utf-8") as handle:
            json.dump({"manifest_version": 3, "version": version}, handle)

    def test_version_mismatch_refreshes_copy(self):
        outcome = setup_wizard.refresh_extension_copy(self.source, self.target)
        self.assertTrue(outcome["refreshed"])
        self.assertEqual(outcome["from"], "2.0.2")
        self.assertEqual(outcome["to"], "2.0.3")
        self.assertEqual(
            setup_wizard._manifest_version(self.target), "2.0.3")
        self.assertTrue(os.path.isfile(os.path.join(self.target, "content.js")))

    def test_same_version_is_noop(self):
        self._write_manifest(self.target, "2.0.3")
        outcome = setup_wizard.refresh_extension_copy(self.source, self.target)
        self.assertFalse(outcome["refreshed"])
        self.assertEqual(outcome["error"], "")

    def test_missing_target_left_to_wizard(self):
        shutil.rmtree(self.target)
        outcome = setup_wizard.refresh_extension_copy(self.source, self.target)
        self.assertFalse(outcome["refreshed"])
        self.assertFalse(os.path.exists(self.target))

    def test_missing_source_manifest_is_noop(self):
        os.remove(os.path.join(self.source, "manifest.json"))
        outcome = setup_wizard.refresh_extension_copy(self.source, self.target)
        self.assertFalse(outcome["refreshed"])
        self.assertEqual(outcome["to"], "")
