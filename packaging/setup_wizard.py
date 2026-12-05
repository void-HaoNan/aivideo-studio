# -*- coding: utf-8 -*-
"""首次设置向导（PySide6）：合规确认、环境体检、云端可选、默认选项、完成。

设计约束：

- 模块顶层不 import PySide6：无 Qt 的打包环境与测试进程也能安全 import 本模块，
  Qt 只在 ``_build_dialog`` / ``run_wizard`` 内部懒加载，``wizard_available``
  只用 ``importlib.util.find_spec`` 探测。
- ``WizardController`` 持有全部状态机与 HTTP 逻辑，transport 可注入，离线测试
  不需要 Qt 也不联网；Qt 视图只做展示与转发，关闭窗口等于取消。
- 所有请求 5 秒超时，失败折叠成 ``HttpResponse.error``，向导不因服务异常崩溃。
- 本机回环请求走无代理 opener，避免系统代理把 127.0.0.1 的请求带偏。
"""
from __future__ import annotations

import importlib.util
import json
import logging
import os
import threading
import urllib.error
import urllib.request

LOGGER = logging.getLogger("aivideo.setup_wizard")

APP_TITLE = "视频信息提取台"
WINDOW_TITLE = "视频信息提取台 - 首次设置向导"
HTTP_TIMEOUT = 5.0
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
ICON_FILENAME = os.path.join("icons", "start.ico")

SETTINGS_PATH = "/api/settings"
ENVIRONMENT_PATH = "/api/system/environment"
SETUP_PATH = "/api/system/setup-wizard"

STEP_WELCOME = 0
STEP_ENVIRONMENT = 1
STEP_CLOUD = 2
STEP_DEFAULTS = 3
STEP_FINISH = 4
STEP_COUNT = 5

COMPLIANCE_TEXT = (
    "本软件默认纯本地运行：视频、字幕与总结保存在本机。只有在你主动配置云端 "
    "API（AI 总结、云端字幕转写、画面语义转写或官方搜索 API）时，相关文本或"
    "抽帧才会发送给对应服务商，并按其条款计费与处理。\n\n"
    "请仅导入你拥有或已获得授权的内容，不得用于侵权、隐私侵害或其他违法用途。"
)
PRIVACY_ACK = "我已阅读并知晓上述说明（本地优先，云端能力可选）"
COPYRIGHT_ACK = "我确认只导入自己拥有或已获得授权的内容"

# 颜色取自 web/app.css 的设计令牌，浅色为默认主题，深色跟随设置里的 ui_theme。
LIGHT_THEME = {
    "bg": "#eef1f6", "surface": "#ffffff", "surface_2": "#f4f6f9",
    "line": "#e3e7ee", "line_strong": "#d5dae3",
    "text": "#1b1f24", "text_2": "#5b6472", "text_3": "#8a93a0",
    "ok": "#146c43", "ok_bg": "#e8f5ee",
    "warn": "#b45309", "warn_bg": "#fff7ed",
    "err": "#b42318", "err_bg": "#fdecea",
    "accent": "#2563eb", "accent_deep": "#1d4ed8", "accent_fg": "#ffffff",
}
DARK_THEME = {
    "bg": "#0d1117", "surface": "#161b22", "surface_2": "#1c232d",
    "line": "#2a323e", "line_strong": "#3a4352",
    "text": "#e7eaee", "text_2": "#a7b0bc", "text_3": "#7b8492",
    "ok": "#4ade80", "ok_bg": "#16301f",
    "warn": "#fbbf24", "warn_bg": "#2e2414",
    "err": "#f87171", "err_bg": "#33201f",
    "accent": "#3b82f6", "accent_deep": "#60a5fa", "accent_fg": "#0b1220",
}

ENVIRONMENT_ROWS = (
    ("ffmpeg", "FFmpeg（音视频转码）", True),
    ("ffprobe", "FFprobe（媒体信息读取）", True),
    ("curl", "curl（HTTP 下载）", False),
    ("yt_dlp", "yt-dlp（链接视频下载）", False),
    ("edge", "Microsoft Edge（浏览器抓取）", False),
    ("gpu", "GPU / CUDA 加速", False),
    ("whisper_models", "本地语音识别模型", False),
    ("diarization_ready", "说话人分离模型", False),
)

CLOUD_ROWS = (
    ("api_key_set", "AI 总结（DeepSeek 等）"),
    ("asr_doubao_key_set", "云端语音转写（豆包）"),
    ("vision_api_key_set", "画面语义理解"),
    ("search_api_key_set", "官方搜索 API"),
)

DEFAULT_ROWS = (
    ("auto_summarize_enabled", "新任务完成后自动 AI 总结"),
    ("asr_enabled", "语音转文字"),
    ("ocr_enabled", "画面文字识别"),
    ("vision_enabled", "画面语义理解"),
    ("diarization_enabled", "说话人分离"),
)


def wizard_available():
    """PySide6 可导入才为 True；只用 find_spec 探测，不实际 import Qt。"""
    try:
        return importlib.util.find_spec("PySide6") is not None
    except (ImportError, ValueError):
        return False


class HttpResponse:
    """一次 HTTP 调用的归一化结果：失败不抛异常，只带 error 说明。"""

    __slots__ = ("status", "data", "error")

    def __init__(self, status=0, data=None, error=""):
        self.status = int(status or 0)
        self.data = {} if data is None else data
        self.error = error

    @property
    def ok(self):
        return 200 <= self.status < 300


def _direct_opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _decode_body(raw):
    if not raw:
        return {}
    try:
        payload = json.loads(raw.decode("utf-8", "replace"))
    except (UnicodeDecodeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def http_json(method, url, payload=None, headers=None, timeout=HTTP_TIMEOUT):
    """默认 transport：返回 HttpResponse，任何异常都折叠成失败结果。"""
    body = None
    if payload is not None:
        try:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError) as exc:
            return HttpResponse(0, {}, "请求内容无法序列化：%s" % (exc,))
    request = urllib.request.Request(url, data=body, method=method.upper())
    request.add_header("Accept", "application/json")
    if body is not None:
        request.add_header("Content-Type", "application/json; charset=utf-8")
    for key, value in (headers or {}).items():
        if value:
            request.add_header(key, value)
    try:
        with _direct_opener().open(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES)
            status = getattr(response, "status", 200)
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(MAX_RESPONSE_BYTES)
        except (OSError, ValueError):
            raw = b""
        return HttpResponse(exc.code, _decode_body(raw),
                            "服务返回 HTTP %d" % int(exc.code or 0))
    except (OSError, ValueError) as exc:
        return HttpResponse(0, {}, "无法连接本机服务：%s" % (exc,))
    return HttpResponse(status, _decode_body(raw))


def _status_error(result, fallback):
    if result.error:
        return result.error
    if result.status:
        return "服务返回 HTTP %d" % result.status
    return fallback


def _on_off(value):
    if isinstance(value, bool):
        return "开启" if value else "关闭"
    return "未知"


def _row(value):
    return value if isinstance(value, dict) else {}


def _environment_item(key, label, required, data):
    if key == "whisper_models":
        rows = data.get(key)
        rows = rows if isinstance(rows, list) else []
        ready = [str(_row(item).get("name") or "")
                 for item in rows if _row(item).get("complete")]
        ready = [name for name in ready if name]
        if ready:
            detail = "已就绪：" + "、".join(ready)
        else:
            detail = "尚未下载；首次转写时会按需下载（需要联网）"
        return {"key": key, "label": label, "ok": bool(ready),
                "required": required, "detail": detail}
    if key == "diarization_ready":
        ok = bool(data.get(key))
        detail = "模型已就绪" if ok else "未下载（可选，启用说话人分离时按需下载）"
        return {"key": key, "label": label, "ok": ok,
                "required": required, "detail": detail}
    if key == "gpu":
        row = _row(data.get(key))
        ok = bool(row.get("cuda_available"))
        detail = (str(row.get("device_name") or "") if ok
                  else str(row.get("fallback_reason") or ""))
        detail = detail or ("已检测到可用 GPU" if ok else "未检测到 GPU，使用 CPU 推理")
        return {"key": key, "label": label, "ok": ok,
                "required": required, "detail": detail}
    row = _row(data.get(key))
    ok = bool(row.get("ok"))
    if key == "ffmpeg":
        version = str(row.get("version") or "").strip()
        if ok:
            detail = ("已检测到 " + version) if version else "已检测到"
        else:
            detail = str(row.get("license_hint")
                         or "未找到 ffmpeg，本地音视频处理不可用")
    else:
        path = str(row.get("path") or "").strip()
        detail = path if ok else "未找到，相关功能不可用"
    return {"key": key, "label": label, "ok": ok,
            "required": required, "detail": detail}


class WizardController:
    """向导状态机：合规门槛、环境/设置读取与完成提交，全部可在无 Qt 环境测试。

    ``http`` 形如 ``http(method, url, payload=None, headers=None, timeout=5.0)``，
    返回 :class:`HttpResponse`；抛异常同样按失败处理。
    """

    def __init__(self, base_url, token=None, http=None, timeout=HTTP_TIMEOUT):
        self.base_url = (base_url or "").strip().rstrip("/")
        self.token = (token or "").strip() or None
        self.timeout = float(timeout)
        self._http = http or http_json
        self.privacy_accepted = False
        self.copyright_accepted = False
        self.cloud_skipped = False
        self.completed = False
        self.cancelled = False
        self.environment = {}
        self.environment_loaded = False
        self.environment_error = ""
        self.settings = {}
        self.settings_loaded = False
        self.settings_error = ""
        self.theme = "light"
        self.last_error = ""

    # -------------------------------------------------------------- HTTP 底座
    def _request(self, method, path, payload=None):
        headers = {}
        if self.token:
            headers["X-App-Token"] = self.token
        try:
            result = self._http(method, self.base_url + path, payload=payload,
                               headers=headers, timeout=self.timeout)
        except Exception as exc:
            LOGGER.debug("向导请求失败：%s %s", method, path, exc_info=True)
            return HttpResponse(0, {}, "请求失败：%s" % (exc,))
        if not isinstance(result, HttpResponse):
            return HttpResponse(0, {}, "HTTP 传输返回了未知结果")
        return result

    # -------------------------------------------------------------- 步骤门槛
    def compliance_ready(self):
        return self.privacy_accepted and self.copyright_accepted

    def set_compliance(self, privacy_accepted, copyright_accepted):
        self.privacy_accepted = bool(privacy_accepted)
        self.copyright_accepted = bool(copyright_accepted)

    def can_leave_step(self, step):
        if step == STEP_WELCOME:
            return self.compliance_ready()
        return True

    def next_step(self, step):
        if step is None or step < 0 or step >= STEP_COUNT - 1:
            return None
        if not self.can_leave_step(step):
            return None
        return step + 1

    # -------------------------------------------------------------- 环境检测
    def load_environment(self):
        result = self._request("GET", ENVIRONMENT_PATH)
        self.environment_loaded = True
        if not result.ok:
            self.environment = {}
            self.environment_error = _status_error(result, "环境检测失败")
            return False
        if not isinstance(result.data, dict) or not result.data:
            self.environment = {}
            self.environment_error = "环境检测返回内容无法解析"
            return False
        self.environment = result.data
        self.environment_error = ""
        return True

    def environment_items(self):
        data = self.environment if isinstance(self.environment, dict) else {}
        if not data:
            detail = self.environment_error or "尚未执行环境检测"
            return [{"key": key, "label": label, "ok": False,
                     "required": required, "detail": detail}
                    for key, label, required in ENVIRONMENT_ROWS]
        return [_environment_item(key, label, required, data)
                for key, label, required in ENVIRONMENT_ROWS]

    # -------------------------------------------------------------- 设置读取
    def load_settings(self):
        result = self._request("GET", SETTINGS_PATH)
        self.settings_loaded = True
        if not result.ok or not isinstance(result.data, dict) or not result.data:
            self.settings = {}
            self.settings_error = _status_error(result, "读取设置失败")
            return False
        self.settings = result.data
        self.settings_error = ""
        theme = str(self.settings.get("ui_theme") or "").strip().lower()
        self.theme = "dark" if theme == "dark" else "light"
        return True

    def cloud_items(self):
        if not self.settings_loaded or self.settings_error:
            detail = self.settings_error or "尚未读取云端配置状态"
            return [{"key": key, "label": label, "configured": None,
                     "detail": detail} for key, label in CLOUD_ROWS]
        return [{"key": key, "label": label,
                 "configured": bool(self.settings.get(key)),
                 "detail": "已配置" if self.settings.get(key) else "未配置"}
                for key, label in CLOUD_ROWS]

    def default_items(self):
        if not self.settings_loaded or self.settings_error:
            return [{"key": key, "label": label,
                     "value": "未知（可稍后在设置页查看）"}
                    for key, label in DEFAULT_ROWS] + [
                {"key": "asr_backend", "label": "语音识别引擎",
                 "value": "未知（可稍后在设置页查看）"}]
        items = [{"key": key, "label": label,
                  "value": _on_off(self.settings.get(key))}
                 for key, label in DEFAULT_ROWS]
        backend = str(self.settings.get("asr_backend") or "").strip().lower()
        if backend == "doubao":
            text = "豆包云端（失败自动回退本地）"
        elif backend == "local":
            text = "本地（faster-whisper）"
        else:
            text = backend or "本地（faster-whisper）"
        items.append({"key": "asr_backend", "label": "语音识别引擎",
                      "value": text})
        return items

    def skip_cloud(self):
        self.cloud_skipped = True

    # -------------------------------------------------------------- 完成 / 取消
    def complete(self):
        self.last_error = ""
        result = self._request("POST", SETUP_PATH, {
            "privacy_accepted": True,
            "copyright_accepted": True,
        })
        if not result.ok:
            self.last_error = _status_error(result, "保存设置失败，请重试")
            return False
        data = result.data if isinstance(result.data, dict) else {}
        if data.get("ok") is False:
            self.last_error = str(data.get("error") or "保存设置失败，请重试")
            return False
        self.completed = True
        return True

    def cancel(self):
        self.cancelled = True

    def result(self):
        return bool(self.completed and not self.cancelled)


def _theme(name):
    return dict(DARK_THEME if str(name).lower() == "dark" else LIGHT_THEME)


def _stylesheet(palette):
    return """
QWidget#setupWizard, QWizardPage { background: %(bg)s; }
QLabel { color: %(text)s; font-size: 10pt; }
QLabel[role="hint"] { color: %(text_3)s; font-size: 9pt; }
QLabel[role="ok"] { color: %(ok)s; }
QLabel[role="warn"] { color: %(warn)s; }
QLabel[role="err"] { color: %(err)s; }
QLabel[role="badge-ok"] { color: %(ok)s; background: %(ok_bg)s;
    border-radius: 8px; padding: 1px 8px; font-size: 9pt; }
QLabel[role="badge-bad"] { color: %(warn)s; background: %(warn_bg)s;
    border-radius: 8px; padding: 1px 8px; font-size: 9pt; }
QPushButton { color: %(text)s; background: %(surface)s;
    border: 1px solid %(line)s; border-radius: 10px; padding: 6px 14px; }
QPushButton:hover { background: %(surface_2)s; }
QPushButton:disabled { color: %(text_3)s; }
QPushButton[primary="true"] { color: %(accent_fg)s; background: %(accent)s;
    border: 1px solid %(accent_deep)s; }
QCheckBox { color: %(text)s; font-size: 10pt; spacing: 8px; }
QCheckBox::indicator { width: 16px; height: 16px; border-radius: 4px;
    border: 1px solid %(line_strong)s; background: %(surface)s; }
QCheckBox::indicator:checked { background: %(accent)s; border-color: %(accent_deep)s; }
""" % palette


def _icon_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), ICON_FILENAME)


def _build_dialog(controller, parent=None):
    """构建 QWizard；Qt 在此函数内才加载，供无 Qt 的调用方安全 import。"""
    from PySide6 import QtCore, QtGui, QtWidgets

    palette = _theme(controller.theme)

    def make_label(text, role="body", wrap=True):
        item = QtWidgets.QLabel(text)
        item.setProperty("role", role)
        item.setWordWrap(wrap)
        item.setTextInteractionFlags(
            QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        return item

    def repolish(widget):
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)

    def clear_layout(layout):
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    class WelcomePage(QtWidgets.QWizardPage):
        def __init__(self):
            super().__init__()
            self.setTitle("欢迎使用视频信息提取台")
            self.setSubTitle("本地运行的视频信息提取工具：导入或下载视频，"
                             "提取字幕与画面文字，按需生成 AI 总结。")
            layout = QtWidgets.QVBoxLayout(self)
            layout.setSpacing(12)
            intro = make_label(
                "视频信息提取台在本机完成下载、转写、抽帧与存储，"
                "无需注册即可使用本地功能。", "body")
            layout.addWidget(intro)
            layout.addWidget(make_label(COMPLIANCE_TEXT, "body"))
            self.privacy_box = QtWidgets.QCheckBox(PRIVACY_ACK)
            self.copyright_box = QtWidgets.QCheckBox(COPYRIGHT_ACK)
            for box in (self.privacy_box, self.copyright_box):
                box.toggled.connect(self._sync)
                layout.addWidget(box)
            layout.addWidget(make_label(
                "两项都勾选后才能继续；随时可在主界面的设置页重新查看说明。", "hint"))
            layout.addStretch(1)

        def initializePage(self):
            self.privacy_box.setChecked(controller.privacy_accepted)
            self.copyright_box.setChecked(controller.copyright_accepted)

        def _sync(self, *_):
            controller.set_compliance(self.privacy_box.isChecked(),
                                      self.copyright_box.isChecked())
            self.completeChanged.emit()

        def isComplete(self):
            return controller.can_leave_step(STEP_WELCOME)

        def validatePage(self):
            return controller.can_leave_step(STEP_WELCOME)

    class EnvironmentPage(QtWidgets.QWizardPage):
        def __init__(self):
            super().__init__()
            self.setTitle("环境检测")
            self.setSubTitle("检测本机可用的离线能力；缺失项只影响对应功能，"
                             "不影响继续。")
            layout = QtWidgets.QVBoxLayout(self)
            layout.setSpacing(10)
            self.status = make_label("")
            layout.addWidget(self.status)
            self.rows_box = QtWidgets.QWidget()
            self.rows_layout = QtWidgets.QVBoxLayout(self.rows_box)
            self.rows_layout.setContentsMargins(0, 0, 0, 0)
            self.rows_layout.setSpacing(6)
            layout.addWidget(self.rows_box)
            self.retry = QtWidgets.QPushButton("重新检测")
            self.retry.clicked.connect(self.refresh)
            layout.addWidget(self.retry, 0,
                             QtCore.Qt.AlignmentFlag.AlignLeft)
            layout.addStretch(1)

        def initializePage(self):
            self.refresh()

        def refresh(self):
            self.status.setText("正在检测本机环境…")
            self.status.setProperty("role", "body")
            repolish(self.status)
            self.retry.setEnabled(False)
            QtWidgets.QApplication.setOverrideCursor(
                QtCore.Qt.CursorShape.BusyCursor)
            try:
                controller.load_environment()
            finally:
                QtWidgets.QApplication.restoreOverrideCursor()
                self.retry.setEnabled(True)
            if controller.environment_error:
                self.status.setText(
                    "环境检测未完成：%s\n可继续使用，稍后点此页的「重新检测」"
                    "或到设置页查看。" % controller.environment_error)
                self.status.setProperty("role", "warn")
            else:
                self.status.setText("检测完成；缺失项不会阻止继续。")
                self.status.setProperty("role", "ok")
            repolish(self.status)
            self._render()

        def _render(self):
            clear_layout(self.rows_layout)
            for row in controller.environment_items():
                self.rows_layout.addWidget(self._row_widget(row))

        def _row_widget(self, row):
            holder = QtWidgets.QWidget()
            line = QtWidgets.QHBoxLayout(holder)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(8)
            badge = make_label("可用" if row["ok"] else "缺失",
                               "badge-ok" if row["ok"] else "badge-bad",
                               wrap=False)
            badge.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            line.addWidget(badge, 0, QtCore.Qt.AlignmentFlag.AlignTop)
            text = row["label"] + ("：" + row["detail"] if row["detail"] else "")
            label = make_label(text, "body")
            line.addWidget(label, 1)
            return holder

    class CloudPage(QtWidgets.QWizardPage):
        def __init__(self):
            super().__init__()
            self.setTitle("云端配置（可选）")
            self.setSubTitle("云端语音转写与 AI 摘要为可选付费能力，"
                             "不配置也能完整使用本地功能。")
            layout = QtWidgets.QVBoxLayout(self)
            layout.setSpacing(10)
            layout.addWidget(make_label(
                "本地转写、画面文字识别与本地模型全部免费且离线完成；"
                "只有云端能力会按服务商条款计费。", "body"))
            self.rows_box = QtWidgets.QWidget()
            self.rows_layout = QtWidgets.QVBoxLayout(self.rows_box)
            self.rows_layout.setContentsMargins(0, 0, 0, 0)
            self.rows_layout.setSpacing(6)
            layout.addWidget(self.rows_box)
            layout.addWidget(make_label(
                "密钥与接口地址可在主界面的设置页配置，本向导不写入任何密钥。",
                "hint"))
            self.skip_button = QtWidgets.QPushButton("跳过，仅用本地功能")
            self.skip_button.setProperty("primary", "true")
            self.skip_button.clicked.connect(self._skip)
            layout.addWidget(self.skip_button, 0,
                             QtCore.Qt.AlignmentFlag.AlignLeft)
            layout.addStretch(1)

        def initializePage(self):
            if not controller.settings_loaded:
                controller.load_settings()
            clear_layout(self.rows_layout)
            for row in controller.cloud_items():
                self.rows_layout.addWidget(make_label(
                    "%s：%s" % (row["label"], row["detail"]), "body"))
            self.skip_button.setEnabled(not controller.cloud_skipped)

        def _skip(self):
            controller.skip_cloud()
            self.skip_button.setEnabled(False)
            self.wizard().next()

    class DefaultsPage(QtWidgets.QWizardPage):
        def __init__(self):
            super().__init__()
            self.setTitle("默认处理选项")
            self.setSubTitle("以下是当前保存的默认值，本向导只展示、不修改。")
            layout = QtWidgets.QVBoxLayout(self)
            layout.setSpacing(10)
            self.rows_box = QtWidgets.QWidget()
            self.rows_layout = QtWidgets.QVBoxLayout(self.rows_box)
            self.rows_layout.setContentsMargins(0, 0, 0, 0)
            self.rows_layout.setSpacing(6)
            layout.addWidget(self.rows_box)
            layout.addWidget(make_label(
                "任务级别的开关可以在导入时单独调整；这些默认值随时可在"
                "设置页修改。", "hint"))
            layout.addStretch(1)

        def initializePage(self):
            if not controller.settings_loaded:
                controller.load_settings()
            clear_layout(self.rows_layout)
            for row in controller.default_items():
                self.rows_layout.addWidget(make_label(
                    "%s：%s" % (row["label"], row["value"]), "body"))

    class FinishPage(QtWidgets.QWizardPage):
        def __init__(self):
            super().__init__()
            self.setTitle("完成")
            self.setFinalPage(True)
            layout = QtWidgets.QVBoxLayout(self)
            layout.setSpacing(10)
            self.status = make_label("正在保存设置…")
            layout.addWidget(self.status)
            layout.addWidget(make_label(
                "保存后即可打开主界面；隐私与版权确认也会记录在设置中。",
                "hint"))
            self.retry = QtWidgets.QPushButton("重试")
            self.retry.clicked.connect(self.submit)
            self.retry.hide()
            layout.addWidget(self.retry, 0, QtCore.Qt.AlignmentFlag.AlignLeft)
            layout.addStretch(1)

        def initializePage(self):
            if controller.completed:
                self._show_success()
            else:
                self.submit()

        def submit(self):
            self.status.setText("正在保存设置…")
            self.status.setProperty("role", "body")
            repolish(self.status)
            self.retry.hide()
            QtWidgets.QApplication.setOverrideCursor(
                QtCore.Qt.CursorShape.BusyCursor)
            try:
                ok = controller.complete()
            finally:
                QtWidgets.QApplication.restoreOverrideCursor()
            if ok:
                self._show_success()
            else:
                self.status.setText("设置未能保存：%s" %
                                    (controller.last_error or "未知错误"))
                self.status.setProperty("role", "err")
                repolish(self.status)
                self.retry.show()
            self.completeChanged.emit()

        def _show_success(self):
            self.status.setText("设置完成，即将打开主界面。")
            self.status.setProperty("role", "ok")
            repolish(self.status)
            self.retry.hide()
            self.completeChanged.emit()

        def isComplete(self):
            return controller.completed

    class SetupWizard(QtWidgets.QWizard):
        def __init__(self):
            qt_parent = parent if isinstance(parent, QtWidgets.QWidget) else None
            super().__init__(qt_parent)
            self.controller = controller
            self.setObjectName("setupWizard")
            self.setWindowTitle(WINDOW_TITLE)
            if qt_parent is not None:
                self.setWindowModality(QtCore.Qt.WindowModality.WindowModal)
            elif parent is not None:
                # 启动窗是 Win32 句柄而非 QWidget：无法挂父子，退化为应用级模态。
                self.setWindowModality(QtCore.Qt.WindowModality.ApplicationModal)
            self.setWindowFlag(QtCore.Qt.WindowType.WindowContextHelpButtonHint,
                               False)
            icon = _icon_path()
            if os.path.isfile(icon):
                self.setWindowIcon(QtGui.QIcon(icon))
            self.setWizardStyle(QtWidgets.QWizard.WizardStyle.ModernStyle)
            self.setOption(QtWidgets.QWizard.WizardOption.NoBackButtonOnStartPage,
                           True)
            self.setOption(QtWidgets.QWizard.WizardOption.HaveHelpButton, False)
            self.setButtonText(QtWidgets.QWizard.WizardButton.NextButton, "下一步")
            self.setButtonText(QtWidgets.QWizard.WizardButton.BackButton, "上一步")
            self.setButtonText(QtWidgets.QWizard.WizardButton.FinishButton, "完成")
            self.setButtonText(QtWidgets.QWizard.WizardButton.CancelButton, "取消")
            self.setMinimumSize(760, 560)
            self.setStyleSheet(_stylesheet(palette))
            self.addPage(WelcomePage())
            self.addPage(EnvironmentPage())
            self.addPage(CloudPage())
            self.addPage(DefaultsPage())
            self.addPage(FinishPage())

        def accept(self):
            if not controller.completed and not controller.complete():
                return
            super().accept()

        def reject(self):
            controller.cancel()
            super().reject()

    return SetupWizard()


def run_wizard(base_url, token=None, parent=None):
    """阻塞运行首次设置向导：完成返回 True，用户取消或无 Qt 返回 False。

    Qt 界面只能在主线程创建；非主线程调用直接返回 False，避免进程被 Qt 终止。
    """
    if not wizard_available():
        return False
    if threading.current_thread() is not threading.main_thread():
        LOGGER.warning("首次设置向导必须在主线程运行，已跳过")
        return False
    try:
        from PySide6 import QtWidgets
        app = QtWidgets.QApplication.instance()
        if app is None:
            app = QtWidgets.QApplication([])
    except Exception:
        LOGGER.warning("PySide6 初始化失败，跳过首次设置向导", exc_info=True)
        return False
    controller = WizardController(base_url, token)
    try:
        controller.load_settings()
    except Exception:
        LOGGER.debug("读取界面主题失败，使用浅色主题", exc_info=True)
    try:
        dialog = _build_dialog(controller, parent)
    except Exception:
        LOGGER.warning("首次设置向导构建失败", exc_info=True)
        return False
    try:
        accepted = bool(dialog.exec())
    except Exception:
        LOGGER.warning("首次设置向导运行失败", exc_info=True)
        return False
    finally:
        try:
            dialog.deleteLater()
        except Exception:
            pass
    return bool(accepted and controller.completed)
