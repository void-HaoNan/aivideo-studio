# -*- coding: utf-8 -*-
"""首次设置向导（PySide6，五页可操作版）：合规、组件下载、处理偏好、云端、完成。

设计约束：

- 模块顶层不 import PySide6：无 Qt 的打包环境与测试进程也能安全 import 本模块，
  Qt 只在 ``_build_dialog`` / ``run_wizard`` 内部懒加载，``wizard_available``
  只用 ``importlib.util.find_spec`` 探测。
- ``WizardController`` 持有全部状态机与 HTTP 逻辑，transport 可注入，离线测试
  不需要 Qt 也不联网；Qt 视图只做展示与转发，关闭窗口等于取消。
- 所有请求 5 秒超时，失败折叠成 ``HttpResponse.error``，向导不因服务异常崩溃。
- 本机回环请求走无代理 opener，避免系统代理把 127.0.0.1 的请求带偏。

五页结构与可跳过语义（与已确认的预览稿一致）：

1. 欢迎与合规：沿用原有合规文本与双勾选门槛，未勾选不能离开本页。
2. 组件与下载：真实检测本地转写模型缓存与说话人分离模型；本地转写模型走
   POST /api/models/local/download + progress 轮询 + cancel（约 1.6 GB，
   也可跳过、首次转写时自动下载）；说话人模型走
   POST /api/models/diarization/download + progress 轮询 + cancel；
   浏览器插件把随包 extension/ 复制到 %LOCALAPPDATA%\\AIVideoStudio\\extension，
   再用独立配置目录尝试 ``msedge --load-extension=...``（回退 Chrome）自动加载，
   同时打开扩展页与 docs/tutorials/cloud.html#extension 教程兜底；另有两行外部
   CLI（douyin-open-cli / bit）只读版本检查与官方链接引导，不代装、不代登录；
   全部可跳过。
3. 处理偏好：引擎、自动总结、说话人分离、OCR、画面语义五项暂存在控制器，
   完成时统一 PUT /api/settings；点“跳过，使用默认设置”则不写任何键。
4. 云服务：四组可写配置（AI 总结 DeepSeek、豆包云端转写、千问画面语义、
   DeepSeek 官方搜索），密钥只写不读；画面语义支持 OpenAI 兼容 base_url、模型下拉、
   获取模型列表与视觉模型启发式提醒；每组教程按钮打开本地教程对应锚点。
5. 完成：摘要 + 先 PUT 设置（若有改动）再 POST setup-wizard，两者成功才算完成。

字形：预览阶段发现 U+2713（对勾）在 Microsoft YaHei 中缺字形，会渲染成方框，
界面文本统一改用 U+221A（√）与 U+00D7（×），并在测试里守住这条约束。
"""
from __future__ import annotations

import html
import importlib.util
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

LOGGER = logging.getLogger("aivideo.setup_wizard")

APP_TITLE = "视频信息提取台"
WINDOW_TITLE = "视频信息提取台 - 首次设置向导"
HTTP_TIMEOUT = 5.0
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
ICON_FILENAME = os.path.join("icons", "start.ico")

SETTINGS_PATH = "/api/settings"
ENVIRONMENT_PATH = "/api/system/environment"
SETUP_PATH = "/api/system/setup-wizard"
DIARIZATION_PATH = "/api/models/diarization"
DIARIZATION_DOWNLOAD_PATH = "/api/models/diarization/download"
DIARIZATION_PROGRESS_PATH = "/api/models/diarization/progress"
DIARIZATION_CANCEL_PATH = "/api/models/diarization/cancel"
LOCAL_MODEL_DOWNLOAD_PATH = "/api/models/local/download"
LOCAL_MODEL_PROGRESS_PATH = "/api/models/local/progress"
LOCAL_MODEL_CANCEL_PATH = "/api/models/local/cancel"
MODELS_PATH = "/api/settings/models"
CLI_UPDATES_PATH = "/api/system/cli-updates"
DOUYIN_INSTALL_PATH = "/api/douyin/official/install"
DOUYIN_INSTALL_PROGRESS_PATH = "/api/douyin/official/install/progress"
BILI_INSTALL_PATH = "/api/bili/install"
BILI_INSTALL_PROGRESS_PATH = "/api/bili/install/progress"
# 与 app/model_manager.py 的 LOCAL_ASR_MODEL["size_bytes"] 同口径，仅用于
# 未下载时的体量提示（向导独立打包，不 import app 模块）。
LOCAL_WHISPER_SIZE_BYTES = 1_620_000_000

# 外部 CLI 由官方/社区维护；向导只负责展示版本，并可一键安装/切换到本软件
# 锁定的受控副本（%LOCALAPPDATA%\AIVideoStudio\external-cli\{douyin-open-cli|bit}）。
# 用户经 winget/官方渠道自装的副本不会被静默改写。
EXTERNAL_CLIS = (
    {
        "key": "douyin",
        "title": "抖音官方 CLI（douyin-open-cli）",
        "install_url": (
            "https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/"
            "douyin-open-cli-installation-guide.md"),
        "install_command": (
            "按官方安装指南运行安装程序（Windows 默认安装到 "
            "%LOCALAPPDATA%\\douyin-open-cli\\bin）"),
        "update_hint": "按官方安装指南覆盖安装",
        "supported_version": "1.0.12",
        "install_path": DOUYIN_INSTALL_PATH,
        "install_progress_path": DOUYIN_INSTALL_PROGRESS_PATH,
    },
    {
        "key": "bili",
        "title": "B站外部 CLI（bit / bili-tools）",
        "install_url": "https://github.com/qwerprog/bili-tools/releases/latest",
        "install_command": "winget install QwerProg.bili-tools",
        "update_hint": "winget upgrade QwerProg.bili-tools",
        "supported_version": "1.0.4",
        "install_path": BILI_INSTALL_PATH,
        "install_progress_path": BILI_INSTALL_PROGRESS_PATH,
    },
)
COMPATIBLE_HINT = (
    "CLI 大版本不兼容，请等待软件更新或安装 1.x 版本；"
    "手动粘贴链接导入不受影响")

STEP_WELCOME = 0
STEP_COMPONENTS = 1
STEP_PREFERENCES = 2
STEP_CLOUD = 3
STEP_FINISH = 4
STEP_COUNT = 5

STEP_TITLES = (
    ("欢迎与合规", "本地优先与版权确认"),
    ("组件与下载", "模型与环境检查"),
    ("处理偏好", "转写、总结与识别"),
    ("云服务", "可选，可跳过"),
    ("完成", "确认本次选择"),
)

# 旧名兼容：组件页接管了原“环境检测”，偏好页接管了原“默认选项”。
STEP_ENVIRONMENT = STEP_COMPONENTS
STEP_DEFAULTS = STEP_PREFERENCES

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
    "warn": "#b45309", "warn_bg": "#fff7ed", "warn_text": "#8a6500",
    "err": "#b42318", "err_bg": "#fdecea",
    "accent": "#2563eb", "accent_deep": "#1d4ed8", "accent_fg": "#ffffff",
    "accent_weak": "#eff6ff", "accent_ink": "#1e40af",
}
DARK_THEME = {
    "bg": "#0d1117", "surface": "#161b22", "surface_2": "#1c232d",
    "line": "#2a323e", "line_strong": "#3a4352",
    "text": "#e7eaee", "text_2": "#a7b0bc", "text_3": "#7b8492",
    "ok": "#4ade80", "ok_bg": "#16301f",
    "warn": "#fbbf24", "warn_bg": "#2e2414", "warn_text": "#fbbf24",
    "err": "#f87171", "err_bg": "#33201f",
    "accent": "#3b82f6", "accent_deep": "#60a5fa", "accent_fg": "#0b1220",
    "accent_weak": "#14233b", "accent_ink": "#93c5fd",
}

# 七套强调色与 web/app.css 的 [data-accent] 令牌一一对应：向导跟随 ui_accent，
# 与主面板/插件保持同一套配色，不再恒为蓝色。元组顺序：
# accent / accent_deep / accent_fg / accent_weak / accent_ink。
_ACCENT_TOKENS = {
    "light": {
        "mint": ("#2563eb", "#1d4ed8", "#ffffff", "#eff6ff", "#1e40af"),
        "orange": ("#ff9f43", "#f08a1d", "#2b1400", "#fff2e3", "#8a4a00"),
        "sky": ("#6ec6f0", "#47b3e6", "#062231", "#e8f6fd", "#12506b"),
        "cream": ("#f7d06b", "#e9bd45", "#2a2100", "#fdf6e2", "#6b5300"),
        "lavender": ("#b39ddb", "#9a7fc9", "#1d1230", "#f2edfb", "#57408f"),
        "sakura": ("#ff9eb5", "#f57a99", "#2e0b15", "#ffeff3", "#9c2c48"),
        "rose": ("#ff6b81", "#f04a64", "#2b0710", "#ffecef", "#a1122a"),
    },
    "dark": {
        "mint": ("#3b82f6", "#60a5fa", "#0b1220", "#14233b", "#93c5fd"),
        "orange": ("#ff9f43", "#f08a1d", "#2b1400", "#40260f", "#ffbe7a"),
        "sky": ("#6ec6f0", "#47b3e6", "#062231", "#102f42", "#a5e0fb"),
        "cream": ("#f7d06b", "#e9bd45", "#2a2100", "#3a2f10", "#ffe49a"),
        "lavender": ("#b39ddb", "#9a7fc9", "#1d1230", "#2b2340", "#d3c4f2"),
        "sakura": ("#ff9eb5", "#f57a99", "#2e0b15", "#3d1a24", "#ffc0d0"),
        "rose": ("#ff6b81", "#f04a64", "#2b0710", "#3f1420", "#ff9aaa"),
    },
}
ACCENT_PALETTES = {
    mode: {name: dict(zip(("accent", "accent_deep", "accent_fg",
                           "accent_weak", "accent_ink"), tokens))
           for name, tokens in table.items()}
    for mode, table in _ACCENT_TOKENS.items()
}

CLOUD_ROWS = (
    ("api_key_set", "AI 总结（DeepSeek 等）"),
    ("asr_doubao_key_set", "云端语音转写（豆包）"),
    ("vision_api_key_set", "画面语义理解"),
    ("search_api_key_set", "官方搜索 API"),
)
CLOUD_TITLES = {
    "api_key_set": "AI 总结",
    "asr_doubao_key_set": "云端语音转写",
    "vision_api_key_set": "画面语义理解",
    "search_api_key_set": "官方搜索 API",
}

# 云服务页四组可写配置：AI 总结（DeepSeek 等）、豆包云端转写、千问画面语义、
# DeepSeek 官方搜索。密钥输入框只写不读，保存时不打印任何明文。
CLOUD_GROUPS = ("summary", "asr", "vision", "search")
CLOUD_GROUP_TITLES = {
    "summary": "AI 总结 · DeepSeek（默认）",
    "asr": "云端转写 · 豆包",
    "vision": "画面语义 · 视觉模型",
    "search": "搜索 · DeepSeek 官方 API",
}
CLOUD_KEY_SETTINGS = {
    "summary": "api_key",
    "asr": "asr_doubao_key",
    "vision": "vision_api_key",
    "search": "search_api_key",
}
CLOUD_TUTORIAL_ANCHORS = {
    "summary": "deepseek",
    "asr": "doubao",
    "vision": "qwen",
    "search": "search",
    "extension": "extension",
}
CLOUD_DEFAULT_SUMMARY_PROVIDER = "deepseek"
CLOUD_DEFAULT_VISION_BASE = (
    "https://dashscope.aliyuncs.com/compatible-mode/v1")
CLOUD_DEFAULT_VISION_MODEL = "qwen3.8-omni-flash"
VISION_MODEL_PRIORITY = ("qwen3.8-omni-flash", "qwen-vl-plus", "qwen-vl-max", "qwen3-omni-flash")
CLOUD_SUMMARY_PROVIDERS = (
    {"key": "deepseek", "label": "DeepSeek（默认）",
     "api_base": "https://api.deepseek.com/v1",
     "model": "deepseek-v4-pro"},
    {"key": "kimi", "label": "Kimi（Moonshot）",
     "api_base": "https://api.moonshot.cn/v1",
     "model": "kimi-k3.1-pro"},
    {"key": "zhipu", "label": "智谱 GLM",
     "api_base": "https://open.bigmodel.cn/api/paas/v4",
     "model": "glm-4.6"},
    {"key": "bailian", "label": "阿里云百炼（千问）",
     "api_base": "https://dashscope.aliyuncs.com/compatible-mode/v1",
     "model": "qwen3-max"},
    {"key": "siliconflow", "label": "硅基流动",
     "api_base": "https://api.siliconflow.cn/v1",
     "model": "deepseek-ai/DeepSeek-V3"},
    {"key": "minimax", "label": "MiniMax",
     "api_base": "https://api.minimax.chat/v1",
     "model": "MiniMax-M2"},
    {"key": "volcengine", "label": "火山方舟",
     "api_base": "https://ark.cn-beijing.volces.com/api/v3",
     "model": "doubao-seed-1-6"},
    {"key": "qianfan", "label": "百度千帆",
     "api_base": "https://qianfan.baidubce.com/v2",
     "model": "ernie-4.5-8k-preview"},
    {"key": "stepfun", "label": "阶跃星辰",
     "api_base": "https://api.stepfun.com/v1",
     "model": "step-2-16k"},
    {"key": "spark", "label": "讯飞星火",
     "api_base": "https://spark-api-open.xf-yun.com/v1",
     "model": "generalv3.5"},
    {"key": "openai", "label": "OpenAI 兼容（自定义）", "api_base": "", "model": ""},
)
CLOUD_VISION_PROVIDERS = (
    {"key": "qwen", "label": "千问（DashScope）",
     "api_base": CLOUD_DEFAULT_VISION_BASE,
     "model": CLOUD_DEFAULT_VISION_MODEL},
    {"key": "openai", "label": "OpenAI 兼容（自定义 base_url）",
     "api_base": "", "model": ""},
)


def vision_model_supported(model_id):
    """与 app/vision_understanding.py 同口径的视觉模型启发式。"""
    text = str(model_id or "").strip().lower()
    if not text:
        return False
    if "gpt-4o" in text or "internvl" in text:
        return True
    tokens = {token for token in text.replace("_", "-").split("-") if token}
    if tokens & {"vl", "vision", "omni", "gemini", "claude"}:
        return True
    return any(token.endswith("v") and token[:-1].isdigit()
               for token in tokens)


def vision_model_warning(model_id):
    if vision_model_supported(model_id):
        return ""
    return ("该模型可能不支持视觉理解，请确认它支持图片输入；仍可保存并稍后更换")


def pick_vision_model(models):
    """优先 qwen-vl-plus → qwen-vl-max → qwen3-omni-flash，再首个视觉模型。"""
    ordered = []
    for value in models or []:
        model = str(value or "").strip()
        if model and model not in ordered:
            ordered.append(model)
    if not ordered:
        return ""
    by_lower = {model.lower(): model for model in ordered}
    for preferred in VISION_MODEL_PRIORITY:
        if preferred in by_lower:
            return by_lower[preferred]
    for model in ordered:
        if vision_model_supported(model):
            return model
    return ordered[0]


def tutorial_path():
    """教程页路径：冻结态从 ``_MEIPASS/docs`` 读取，源码态从仓库根读取。"""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            return os.path.join(os.path.abspath(meipass), "docs", "tutorials",
                                "cloud.html")
    return os.path.join(_REPO_ROOT, "docs", "tutorials", "cloud.html")


def tutorial_url(anchor):
    anchor = CLOUD_TUTORIAL_ANCHORS.get(anchor, str(anchor or "deepseek"))
    return Path(tutorial_path()).as_uri() + "#" + anchor


def open_tutorial(anchor="deepseek"):
    """用系统浏览器打开本地教程页对应章节；返回 ``(opened, url, error)``。"""
    path = tutorial_path()
    if not os.path.isfile(path):
        return False, "", "未找到教程页：%s" % path
    url = tutorial_url(anchor)
    try:
        opened = webbrowser.open(url)
    except Exception as exc:
        return False, url, "打开系统浏览器失败：%s" % exc
    if not opened:
        return False, url, "未能打开系统浏览器，请手动打开 %s" % url
    return True, url, ""


# 向导可写的四项偏好；asr_enabled 不在界面暴露，只在组合非法时兜底打开。
PREFERENCE_KEYS = ("asr_backend", "auto_summarize_enabled",
                   "diarization_enabled", "ocr_enabled", "vision_enabled")
PREFERENCE_DEFAULTS = {
    "asr_backend": "local",
    "auto_summarize_enabled": True,
    "diarization_enabled": False,
    "ocr_enabled": True,
    "vision_enabled": False,
}
ASR_BACKENDS = ("local", "doubao")

# 底部说明统一间距（与预览稿一致）：左 24、与按钮 ≥16、文字链 ≥12、行距 1.5。
HINT_LEFT = 24
HINT_BOTTOM = 12
HINT_GAP_BUTTONS = 16
HINT_LINE_HEIGHT = 150
LINK_GAP = 12

# 设置类页面统一规格：同类按钮成组排一行、统一 36px 高；操作组右对齐，
# 卡片上方与右侧留白共用同一变量（与 web 设置页 --ctrl-h/--action-* 对齐）。
CONTROL_HEIGHT = 36
ACTION_GAP = 8
CARD_PAD = 12

IDLE_DOWNLOAD = {
    "status": "idle", "percent": 0.0, "downloaded_bytes": 0,
    "total_bytes": 0, "file": "", "error": "",
}

# 浏览器插件：随包目录 → 稳定用户目录，复制后用独立配置目录尝试自动加载。
EXTENSION_DIRNAME = "extension"
EXTENSION_MANIFEST = "manifest.json"
EXTENSION_APP_DIR = "AIVideoStudio"
EXTENSION_PROFILE_DIRNAME = "browser_profile"
EXTENSION_TUTORIAL_ANCHOR = "extension"
DOUYIN_HOME_URL = "https://www.douyin.com/"
EDGE_EXTENSIONS_URL = "edge://extensions"
CHROME_EXTENSIONS_URL = "chrome://extensions"
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def extension_source_dir():
    """随包插件目录：冻结态 ``_MEIPASS/extension``，源码态仓库根。"""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            return os.path.join(os.path.abspath(meipass), EXTENSION_DIRNAME)
    return os.path.join(_REPO_ROOT, EXTENSION_DIRNAME)


def extension_target_dir():
    """稳定用户目录：``%LOCALAPPDATA%\\AIVideoStudio\\extension``。"""
    base = os.environ.get("LOCALAPPDATA", "").strip()
    if not base:
        base = os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.abspath(os.path.join(base, EXTENSION_APP_DIR,
                                        EXTENSION_DIRNAME))


def _manifest_version(directory):
    try:
        with open(os.path.join(directory, EXTENSION_MANIFEST),
                  encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return ""
    if not isinstance(payload, dict):
        return ""
    return str(payload.get("version") or "")


def refresh_extension_copy(source_dir=None, target_dir=None):
    """升级刷新：随包插件版本与用户目录副本不一致时覆盖复制。

    重装/升级不会重跑首次向导，用户目录的旧插件副本会一直滞留；这里只做
    文件同步，不打开浏览器、不动配对设置。目标目录不存在时交给首次向导。
    返回 ``{"refreshed", "from", "to", "error"}``，失败只记录不抛异常。
    """
    source = os.path.abspath(source_dir or extension_source_dir())
    target = os.path.abspath(target_dir or extension_target_dir())
    result = {"refreshed": False, "from": "", "to": "", "error": ""}
    try:
        if not os.path.isfile(os.path.join(target, EXTENSION_MANIFEST)):
            return result
        old = _manifest_version(target)
        new = _manifest_version(source)
        result["from"], result["to"] = old, new
        if not new or new == old:
            return result
        # 原子替换：直接 copytree(dirs_exist_ok=True) 中途失败会留下半新半旧的
        # 插件目录，扩展会静默损坏而用户只看到一条日志。先整体拷到同级临时目录，
        # 再用 rename 换上；换不上就把旧目录挪回来。
        staging = target + ".new"
        backup = target + ".old"
        if os.path.isdir(staging):
            shutil.rmtree(staging, ignore_errors=True)
        shutil.copytree(source, staging)
        if os.path.isdir(backup):
            shutil.rmtree(backup, ignore_errors=True)
        os.replace(target, backup)
        try:
            os.replace(staging, target)
        except OSError:
            os.replace(backup, target)
            shutil.rmtree(staging, ignore_errors=True)
            raise
        shutil.rmtree(backup, ignore_errors=True)
        result["refreshed"] = True
    except OSError as exc:
        result["error"] = str(exc)[:200]
    return result


def _browser_candidates():
    """按 Edge 优先、Chrome 兜底的顺序返回可执行文件与扩展页 URL。"""
    roots = [os.environ.get("PROGRAMFILES"),
             os.environ.get("PROGRAMFILES(X86)"),
             os.environ.get("LOCALAPPDATA")]
    specs = (
        ("edge", ("msedge", "msedge.exe"),
         os.path.join("Microsoft", "Edge", "Application", "msedge.exe"),
         EDGE_EXTENSIONS_URL),
        ("chrome", ("chrome", "chrome.exe"),
         os.path.join("Google", "Chrome", "Application", "chrome.exe"),
         CHROME_EXTENSIONS_URL),
    )
    candidates = []
    for browser, names, relative, url in specs:
        found = ""
        for name in names:
            found = shutil.which(name) or ""
            if found:
                break
        if not found:
            for root in roots:
                if not root:
                    continue
                path = os.path.join(root, relative)
                if os.path.isfile(path):
                    found = path
                    break
        if found:
            candidates.append((browser, found, url))
    return candidates


def open_extensions_page():
    """打开 Edge（优先）或 Chrome 的扩展页；返回 ``(opened, browser, error)``。"""
    errors = []
    for browser, executable, url in _browser_candidates():
        try:
            creationflags = 0
            if sys.platform == "win32":
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.Popen(
                [executable, url], stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=creationflags)
        except OSError as exc:
            errors.append(str(exc))
            continue
        return True, browser, ""
    return False, "", errors[-1] if errors else "未找到 Edge 或 Chrome"


def _popen_flags():
    if sys.platform == "win32":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return 0


def launch_browser_with_extension(extension_dir, profile_dir,
                                  browsers=None, popen=None):
    """用独立用户目录启动 Edge/Chrome 并带 ``--load-extension`` 尝试自动加载。

    浏览器安全策略不会向调用方回报扩展是否真正启用，因此 ``confirmed`` 恒为
    False：调用方只能展示“已尝试、无法确认”，不能宣称已开启开发者模式。
    返回 ``{attempted, browser, command, profile, confirmed, error}``。
    """
    extension_dir = os.path.abspath(extension_dir)
    profile_dir = os.path.abspath(profile_dir)
    result = {
        "attempted": False, "browser": "", "command": [], "profile": profile_dir,
        "confirmed": False, "error": "",
    }
    try:
        os.makedirs(profile_dir, exist_ok=True)
    except OSError as exc:
        result["error"] = "创建浏览器配置目录失败：%s" % exc
        return result

    errors = []
    for browser, executable, _url in (browsers
                                      if browsers is not None
                                      else _browser_candidates()):
        command = [
            executable,
            "--user-data-dir=%s" % profile_dir,
            "--load-extension=%s" % extension_dir,
            DOUYIN_HOME_URL,
        ]
        try:
            (popen or subprocess.Popen)(
                command, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=_popen_flags())
        except OSError as exc:
            errors.append("%s: %s" % (browser, exc))
            continue
        result.update(attempted=True, browser=browser, command=command)
        return result
    result["error"] = errors[-1] if errors else "未找到 Edge 或 Chrome"
    return result


def extension_tutorial_path():
    """教程页路径（与云服务教程共用 docs/tutorials/cloud.html）。"""
    return tutorial_path()


def extension_tutorial_url(anchor=EXTENSION_TUTORIAL_ANCHOR):
    """教程页的 file:// 地址 + 浏览器插件章节锚点。"""
    return tutorial_url(anchor)


def open_extension_tutorial(url=None):
    """用系统默认浏览器打开插件教程章节；返回 ``(opened, error)``。"""
    opened, _url, error = open_tutorial(EXTENSION_TUTORIAL_ANCHOR)
    return bool(opened), str(error or "")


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


def _row(value):
    return value if isinstance(value, dict) else {}


def _human_bytes(value):
    try:
        size = float(value or 0)
    except (TypeError, ValueError):
        return ""
    if size <= 0:
        return ""
    if size >= 1e9:
        return "%.1f GB" % (size / 1e9)
    return "%.0f MB" % (size / 1e6)


def _friendly_repo(name):
    """HF 缓存目录名转可读模型名：models--org--repo → org/repo。"""
    text = str(name or "")
    if text.startswith("models--"):
        parts = text[len("models--"):].split("--")
        if len(parts) == 2 and all(parts):
            return "%s/%s" % (parts[0], parts[1])
    return text


class WizardController:
    """向导状态机：合规门槛、组件检测/下载、偏好暂存、完成提交。

    ``http`` 形如 ``http(method, url, payload=None, headers=None, timeout=5.0)``，
    返回 :class:`HttpResponse`；抛异常同样按失败处理。
    """

    def __init__(self, base_url, token=None, http=None, timeout=HTTP_TIMEOUT,
                 opener=None, extension_dir=None, launcher=None,
                 tutorial_opener=None):
        self.base_url = (base_url or "").strip().rstrip("/")
        self.token = (token or "").strip() or None
        self.timeout = float(timeout)
        self._http = http or http_json
        self._opener = opener
        self._launcher = launcher
        self._tutorial_opener = tutorial_opener
        self._extension_dir = (os.path.abspath(extension_dir)
                               if extension_dir else None)
        self.extension_install = {}
        self.privacy_accepted = False
        self.copyright_accepted = False
        self.components_skipped = False
        self.preferences_skipped = False
        self.cloud_skipped = False
        self.completed = False
        self.cancelled = False

        self.environment = {}
        self.environment_loaded = False
        self.environment_error = ""
        self.diarization = {}
        self.diarization_loaded = False
        self.diarization_error = ""
        self.download_state = dict(IDLE_DOWNLOAD)
        self.local_download_state = dict(IDLE_DOWNLOAD)
        self.cli_updates = {}
        self.cli_updates_loaded = False
        self.cli_updates_error = ""
        self.cli_install_state = {meta["key"]: self._idle_cli_install()
                                  for meta in EXTERNAL_CLIS}

        self.settings = {}
        self.settings_loaded = False
        self.settings_error = ""
        self.theme = "light"
        self.accent = "mint"
        self.preferences = {}
        self.cloud_drafts = {}
        self.cloud_models = {group: [] for group in CLOUD_GROUPS}
        self.cloud_errors = {group: "" for group in CLOUD_GROUPS}
        self.cloud_touched = set()
        self._reset_cloud_drafts()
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

    def skip_components(self):
        self.components_skipped = True

    def skip_preferences(self):
        """跳过偏好：丢弃暂存改动，完成时不写这些键。"""
        self.preferences = {}
        self.preferences_skipped = True

    def skip_cloud(self):
        self.cloud_skipped = True
        self.cloud_touched.clear()

    def tutorial_url(self, anchor):
        return tutorial_url(anchor)

    def open_tutorial(self, anchor):
        """打开云服务教程的对应章节；返回 ``(opened, url, error)``。"""
        opener = self._tutorial_opener
        if opener is not None:
            try:
                result = opener(anchor)
                if isinstance(result, tuple) and len(result) == 2:
                    opened, error = result
                    return bool(opened), tutorial_url(anchor), str(error or "")
            except Exception as exc:
                return False, tutorial_url(anchor), "打开教程页失败：%s" % exc
        return open_tutorial(anchor)

    # -------------------------------------------------------------- 浏览器插件
    def extension_source_dir(self):
        """随包插件目录：冻结态 ``_MEIPASS/extension``，源码态仓库根。"""
        return extension_source_dir()

    def extension_target_dir(self):
        """稳定用户目录：``%LOCALAPPDATA%\\AIVideoStudio\\extension``。"""
        if self._extension_dir:
            return self._extension_dir
        return extension_target_dir()

    def extension_profile_dir(self):
        """自动加载插件用的独立浏览器配置目录（不污染日常浏览数据）。"""
        base = os.environ.get("LOCALAPPDATA", "").strip()
        if not base:
            base = os.path.join(os.path.expanduser("~"), "AppData", "Local")
        return os.path.abspath(os.path.join(
            base, EXTENSION_APP_DIR, EXTENSION_PROFILE_DIRNAME))

    def extension_installed(self):
        return os.path.isfile(os.path.join(self.extension_target_dir(),
                                           EXTENSION_MANIFEST))

    @staticmethod
    def _manifest_version(directory):
        return _manifest_version(directory)

    def extension_version(self):
        directory = (self.extension_target_dir() if self.extension_installed()
                     else self.extension_source_dir())
        return self._manifest_version(directory)

    def install_extension(self, target_dir=None):
        """复制随包插件到用户目录，尝试自动加载并打开扩展页/教程。

        返回 ``{installed, path, error, opened, browser, open_error, auto,
        tutorial}``。复制失败不打开浏览器；自动加载只是尽力而为，浏览器不会
        回报扩展是否真正启用（``auto.confirmed`` 恒为 False），因此同时给出
        手动步骤与 ``docs/tutorials/cloud.html#extension`` 教程兜底。
        """
        target = os.path.abspath(target_dir or self.extension_target_dir())
        source = self.extension_source_dir()
        empty_auto = {"attempted": False, "browser": "", "command": [],
                      "profile": "", "confirmed": False, "error": ""}
        result = {
            "installed": False, "path": target, "error": "",
            "opened": False, "browser": "", "open_error": "",
            "auto": dict(empty_auto),
            "tutorial": {"opened": False, "url": "", "error": ""},
        }
        if not os.path.isfile(os.path.join(source, EXTENSION_MANIFEST)):
            result["error"] = "未找到随包浏览器插件：%s" % source
            self.extension_install = dict(result)
            return result
        try:
            shutil.copytree(source, target, dirs_exist_ok=True)
        except OSError as exc:
            result["error"] = "复制浏览器插件失败：%s" % exc
            self.extension_install = dict(result)
            return result
        if not os.path.isfile(os.path.join(target, EXTENSION_MANIFEST)):
            result["error"] = "复制后缺少 manifest.json，请重试"
            self.extension_install = dict(result)
            return result

        result["installed"] = True
        # 显式目标安装后，后续状态检测/指引都以该目录为准。
        self._extension_dir = target

        try:
            launcher = self._launcher or launch_browser_with_extension
            auto = launcher(target, self.extension_profile_dir())
        except Exception as exc:
            LOGGER.debug("自动加载浏览器插件失败", exc_info=True)
            auto = dict(empty_auto, error="自动加载失败：%s" % exc)
        if not isinstance(auto, dict):
            auto = dict(empty_auto, error="自动加载返回了未知结果")
        auto = dict(empty_auto, **auto)
        auto["confirmed"] = False
        result["auto"] = dict(auto)

        try:
            opener = self._opener or open_extensions_page
            opened, browser, open_error = opener()
        except Exception as exc:
            LOGGER.debug("打开浏览器扩展页失败", exc_info=True)
            opened, browser, open_error = False, "", "打开扩展页失败：%s" % exc
        result.update(opened=bool(opened), browser=str(browser or ""),
                      open_error=str(open_error or ""))

        # 浏览器无法回报扩展是否真正加载：始终打开教程页作为可执行的兜底。
        url = extension_tutorial_url()
        tutorial = {"opened": False, "url": url, "error": ""}
        try:
            tutorial_opener = self._tutorial_opener or open_extension_tutorial
            opened_tutorial, tutorial_error = tutorial_opener(url)
        except Exception as exc:
            LOGGER.debug("打开插件教程页失败", exc_info=True)
            opened_tutorial, tutorial_error = False, "打开教程页失败：%s" % exc
        tutorial.update(opened=bool(opened_tutorial),
                        error=str(tutorial_error or ""))
        result["tutorial"] = tutorial

        self.extension_install = dict(result)
        return result

    def extension_hint_text(self):
        state = self.extension_install
        opened = bool(state.get("opened"))
        browser = str(state.get("browser") or "")
        auto = _row(state.get("auto"))
        tutorial = _row(state.get("tutorial"))
        if auto.get("attempted") and auto.get("browser"):
            name = {"edge": "Edge", "chrome": "Chrome"}.get(
                str(auto.get("browser")), "浏览器")
            text = ("已用 %s 的独立配置目录尝试自动加载插件；受浏览器安全策略"
                    "限制无法确认是否真正启用，请到扩展页核对。" % name)
        elif opened:
            name = {"edge": "Edge", "chrome": "Chrome"}.get(browser, "浏览器")
            text = ("已在浏览器打开扩展页（%s）：启用开发者模式 → 加载解压缩的"
                    "扩展 → 选择上方「已复制到」的目录；随后在本软件"
                    "「设置 → 赞助与插件」生成配对码完成配对。" % name)
        else:
            text = ("未能自动打开扩展页：请手动打开 edge://extensions 或 "
                    "chrome://extensions，再启用开发者模式 → 加载解压缩的扩展 → "
                    "选择上方目录，最后在「设置 → 赞助与插件」生成配对码。")
        if auto.get("attempted"):
            text += (" 手动核对：打开扩展页 → 启用开发者模式 → 加载解压缩的扩展"
                     " → 选择上方目录 → 生成配对码。")
        if tutorial.get("opened"):
            text += " 已打开图文教程的浏览器插件章节。"
        elif tutorial.get("error"):
            text += " 教程页未打开，可稍后重新安装再试或按上述手动步骤操作。"
        return text

    def extension_status(self):
        """完成页摘要状态：installed / skipped / missing。"""
        if self.extension_installed():
            return "installed"
        return "skipped" if self.components_skipped else "missing"

    # -------------------------------------------------------------- 环境 / 组件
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

    def load_diarization(self):
        result = self._request("GET", DIARIZATION_PATH)
        self.diarization_loaded = True
        if not result.ok or not isinstance(result.data, dict):
            self.diarization = {}
            self.diarization_error = _status_error(result, "读取说话人模型状态失败")
            return False
        self.diarization = result.data
        self.diarization_error = ""
        progress = _row(result.data.get("progress"))
        if progress and self.download_state["status"] != "cancelling":
            incoming = self._normalize_progress(progress)
            local = self.download_state["status"]
            # 终态（done/failed/cancelled）不被后续 idle 快照覆盖，避免摘要闪回；
            # 但如果服务端已开始新一轮下载（running），仍然接管过来。
            if incoming["status"] == "running" or local not in (
                    "done", "failed", "cancelled"):
                self.download_state = incoming
        return True

    def load_components(self):
        """检测组件：环境（含本地转写模型缓存）与说话人模型状态。"""
        environment_ok = self.load_environment()
        diarization_ok = self.load_diarization()
        self.load_local_progress()
        return bool(environment_ok and diarization_ok)

    def load_cli_updates(self):
        """读取外部 CLI 安装/版本/兼容性；失败只降级为提示，不阻塞向导。"""
        result = self._request("GET", CLI_UPDATES_PATH)
        self.cli_updates_loaded = True
        if not result.ok or not isinstance(result.data, dict) or not result.data:
            self.cli_updates = {}
            self.cli_updates_error = _status_error(
                result, "读取外部 CLI 版本信息失败")
            return False
        self.cli_updates = result.data
        self.cli_updates_error = ""
        self.cli_install_adopt()
        return True

    def cli_install_adopt(self):
        """启动自动更新或其它标签页已开始的安装：接管进度轮询。"""
        for meta in EXTERNAL_CLIS:
            entry = _row(self.cli_updates.get(meta["key"]))
            if entry.get("install_in_progress") is not True:
                continue
            state = self.cli_install_state.get(meta["key"])
            if state and state.get("state") == "idle":
                state = dict(state)
                state["state"] = "downloading"
                self.cli_install_state[meta["key"]] = state

    # ------------------------------------------------------------ 受控 CLI 安装
    @staticmethod
    def _idle_cli_install():
        return {"state": "idle", "version": "", "downloaded_bytes": 0,
                "total_bytes": None, "error": ""}

    @classmethod
    def _normalize_cli_install(cls, payload):
        payload = _row(payload)
        state = cls._idle_cli_install()
        status = str(payload.get("state") or "idle")
        if status not in ("idle", "downloading", "installing", "done", "error"):
            status = "idle"
        state["state"] = status
        version = payload.get("version")
        if isinstance(version, str):
            state["version"] = version.strip()
        downloaded = payload.get("downloaded_bytes")
        if isinstance(downloaded, (int, float)) and not isinstance(downloaded, bool):
            state["downloaded_bytes"] = max(0, int(downloaded))
        total = payload.get("total_bytes")
        if isinstance(total, (int, float)) and not isinstance(total, bool):
            state["total_bytes"] = max(0, int(total))
        error = payload.get("error")
        if isinstance(error, str):
            state["error"] = error
        return state

    @staticmethod
    def _cli_install_percent(state):
        if state.get("state") in ("installing", "done"):
            return 100.0
        total = state.get("total_bytes")
        if total:
            return max(0.0, min(100.0,
                                state.get("downloaded_bytes", 0) * 100.0 / total))
        return -1.0

    @staticmethod
    def _cli_install_bytes(value):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return ""
        if number >= 1024 * 1024:
            return "%.1f MB" % (number / 1024 / 1024)
        if number >= 1024:
            return "%.0f KB" % (number / 1024)
        return "%d B" % int(number)

    @classmethod
    def _cli_install_detail(cls, state, supported):
        version = state.get("version") or supported or ""
        label = ("v" + version) if version else "受支持版本"
        if state.get("state") == "installing":
            return "正在校验并安装 %s…" % label
        downloaded = cls._cli_install_bytes(state.get("downloaded_bytes"))
        total = cls._cli_install_bytes(state.get("total_bytes"))
        if total:
            return "正在下载 %s… %s / %s" % (label, downloaded, total)
        if downloaded:
            return "正在下载 %s… 已下载 %s" % (label, downloaded)
        return "正在下载 %s…" % label

    def cli_install_active(self, platform):
        state = self.cli_install_state.get(platform) or {}
        return state.get("state") in ("downloading", "installing")

    def any_cli_install_active(self):
        return any(self.cli_install_active(meta["key"])
                   for meta in EXTERNAL_CLIS)

    @staticmethod
    def _cli_meta(platform):
        for meta in EXTERNAL_CLIS:
            if meta["key"] == platform:
                return meta
        return None

    def start_cli_install(self, platform):
        """POST 一键安装；409 视为已有任务并接管轮询。"""
        meta = self._cli_meta(platform)
        if not meta:
            return False
        result = self._request("POST", meta["install_path"])
        if not result.ok:
            if result.status == 409:
                state = self._idle_cli_install()
                state["state"] = "downloading"
                self.cli_install_state[platform] = state
                return True
            state = self._idle_cli_install()
            state.update(state="error", error=_status_error(
                result, "启动安装失败，请重试"))
            self.cli_install_state[platform] = state
            return False
        payload = _row(result.data)
        if str(payload.get("state") or "") == "installed":
            state = self._normalize_cli_install(payload)
            state["state"] = "done"
            self.cli_install_state[platform] = state
            self.load_cli_updates()
            return True
        state = self._normalize_cli_install(payload)
        state["state"] = "downloading"
        self.cli_install_state[platform] = state
        return True

    def poll_cli_install(self, platform):
        """GET 安装进度；done 后自动刷新 cli-updates 以更新版本与按钮。"""
        meta = self._cli_meta(platform)
        if not meta or not self.cli_install_active(platform):
            return self.cli_install_state.get(platform) or self._idle_cli_install()
        result = self._request("GET", meta["install_progress_path"])
        if not result.ok:
            state = self.cli_install_state.get(platform) or self._idle_cli_install()
            state.update(state="error", error=_status_error(
                result, "读取安装进度失败，请重试"))
            self.cli_install_state[platform] = state
            return state
        state = self._normalize_cli_install(result.data)
        if state["state"] == "idle":
            state["state"] = "downloading"
        self.cli_install_state[platform] = state
        if state["state"] == "done":
            self.load_cli_updates()
        return state

    def load_local_progress(self):
        """读取服务端已有的本地转写模型下载（例如 CLI 先启动），失败不影响页面。"""
        result = self._request("GET", LOCAL_MODEL_PROGRESS_PATH)
        if not result.ok or not isinstance(result.data, dict):
            return False
        incoming = self._normalize_progress(result.data)
        local = self.local_download_state.get("status")
        # 终态不被后续 idle 快照覆盖；服务端 running 时重新接管。
        if incoming["status"] == "running" or local not in (
                "done", "failed", "cancelled"):
            if local == "cancelling" and incoming["status"] == "running":
                incoming["status"] = "cancelling"
            self.local_download_state = incoming
        return True

    @property
    def diarization_ready(self):
        return bool(self.diarization.get("ready")) if self.diarization else False

    def _diarization_meta(self):
        models = self.diarization.get("models")
        models = models if isinstance(models, list) else []
        total = 0
        for item in models:
            value = _row(item).get("size_bytes")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                total += int(value)
        specs = self.diarization.get("specs")
        specs = specs if isinstance(specs, list) else []
        names = [str(_row(spec).get("name") or "") for spec in specs]
        names = [name for name in names if name]
        if not names:
            names = ["pyannote segmentation-3.0", "3D-Speaker CAM++"]
        detail = " + ".join(names)
        size = _human_bytes(total)
        if size:
            detail += " · 约 %s" % size
        return detail, total

    def _whisper_item(self):
        environment = self.environment if isinstance(self.environment, dict) else {}
        item = {
            "key": "whisper", "title": "本地转写模型",
            "badge": "检测中", "badge_kind": "muted",
            "detail": "正在检测本地模型…",
            "action": "下载", "action_id": "local_download",
            "action_kind": "primary", "action_enabled": True,
            "action_tip": "下载到本机后即可离线转写",
            "progress": None, "progress_detail": "",
        }
        if not self.environment_loaded:
            item.update(action_enabled=False)
            return item

        state = self.local_download_state
        status = str(state.get("status") or "idle")
        if status in ("running", "cancelling"):
            percent = float(state.get("percent") or 0.0)
            if status == "cancelling":
                item.update(badge="正在取消…", badge_kind="muted",
                            action="取消", action_id="local_cancel",
                            action_kind="ghost", action_enabled=False)
            else:
                item.update(badge="下载中 %d%%" % round(percent),
                            badge_kind="info",
                            action="取消", action_id="local_cancel",
                            action_kind="ghost", action_enabled=True)
            downloaded = _human_bytes(state.get("downloaded_bytes"))
            total_text = _human_bytes(state.get("total_bytes")
                                      or LOCAL_WHISPER_SIZE_BYTES)
            progress_detail = " / ".join(
                part for part in (downloaded, total_text) if part)
            item.update(progress=percent, progress_detail=progress_detail,
                        detail="faster-whisper large-v3-turbo · 下载后可离线转写")
            return item

        if status == "failed":
            item.update(badge="下载失败", badge_kind="warn", action="重试",
                        action_id="local_download", action_kind="primary",
                        action_enabled=True)
            error = str(state.get("error") or "")
            if error:
                item["detail"] = error
            return item

        if status == "cancelled":
            item.update(badge="已取消", badge_kind="muted", action="下载",
                        action_id="local_download", action_kind="primary",
                        action_enabled=True,
                        detail="已取消下载；可现在下载，或首次转写时自动下载")
            return item

        if self.environment_error:
            item.update(badge="检测失败", badge_kind="warn",
                        detail=self.environment_error, action_enabled=False)
            return item

        rows = environment.get("whisper_models")
        rows = rows if isinstance(rows, list) else []
        ready = [_row(entry) for entry in rows if _row(entry).get("complete")]
        if ready or (status == "done" and state.get("ready")):
            entry = ready[0] if ready else {}
            detail = _friendly_repo(entry.get("name")) or "faster-whisper large-v3-turbo"
            size = _human_bytes(entry.get("size_bytes"))
            if size:
                detail += " · " + size
            item.update(badge="已就绪", badge_kind="ok", detail=detail,
                        action="已下载", action_id="", action_kind="ghost",
                        action_enabled=False,
                        action_tip="模型已缓存在本机，可离线转写")
            return item

        size_text = _human_bytes(LOCAL_WHISPER_SIZE_BYTES) or "1.6 GB"
        item.update(
            badge="未下载", badge_kind="warn",
            detail=("faster-whisper large-v3-turbo · 约 %s · "
                    "可现在下载，或首次转写时自动下载" % size_text),
            action="下载", action_id="local_download",
            action_kind="primary", action_enabled=True,
            action_tip="下载约 %s 的本地模型，之后可断网转写" % size_text)
        return item

    def _diarization_item(self):
        item = {
            "key": "diarization", "title": "说话人分离模型",
            "badge": "检测中", "badge_kind": "muted", "detail": "正在读取模型状态…",
            "action": "下载", "action_id": "download", "action_kind": "primary",
            "action_enabled": True, "progress": None, "progress_detail": "",
        }
        if not self.diarization_loaded:
            item.update(badge="检测中", action_enabled=False)
            return item
        detail, total = self._diarization_meta()
        item["detail"] = detail
        if self.diarization_error:
            item.update(badge="检测失败", badge_kind="warn",
                        detail=self.diarization_error,
                        action="重试", action_id="download", action_enabled=True)
            return item

        state = self.download_state
        status = str(state.get("status") or "idle")
        if status in ("running", "cancelling"):
            percent = float(state.get("percent") or 0.0)
            if status == "cancelling":
                item.update(badge="正在取消…", badge_kind="muted",
                            action="取消", action_enabled=False)
            else:
                item.update(badge="下载中 %d%%" % round(percent),
                            badge_kind="info",
                            action="取消", action_id="cancel",
                            action_kind="ghost", action_enabled=True)
            downloaded = _human_bytes(state.get("downloaded_bytes"))
            total_text = _human_bytes(state.get("total_bytes") or total)
            progress_detail = " / ".join(part for part in (downloaded, total_text) if part)
            item.update(progress=percent, progress_detail=progress_detail)
            return item

        if self.diarization_ready:
            item.update(badge="已就绪", badge_kind="ok",
                        action="已下载", action_id="", action_kind="ghost",
                        action_enabled=False)
            return item

        if status == "failed":
            item.update(badge="下载失败", badge_kind="warn", action="重试",
                        action_id="download", action_kind="primary",
                        action_enabled=True)
            error = str(state.get("error") or "")
            if error:
                item["detail"] = error
            return item

        if status == "cancelled":
            item.update(badge="已取消", badge_kind="muted", action="下载",
                        action_id="download", action_kind="primary",
                        action_enabled=True)
            return item

        item.update(badge="未下载", badge_kind="warn", action="下载",
                    action_id="download", action_kind="primary",
                    action_enabled=True)
        return item

    def _environment_component_item(self):
        environment = self.environment if isinstance(self.environment, dict) else {}
        item = {
            "key": "environment", "title": "运行环境检查",
            "badge": "检测中", "badge_kind": "muted", "detail": "正在检测本机环境…",
            "action": "重新检测", "action_id": "recheck", "action_kind": "ghost",
            "action_enabled": True, "progress": None, "progress_detail": "",
        }
        if not self.environment_loaded:
            return item
        if self.environment_error:
            item.update(badge="检测失败", badge_kind="err",
                        detail=self.environment_error, detail_kind="err")
            return item

        parts = []
        detail_rows = []
        ffmpeg = _row(environment.get("ffmpeg"))
        if ffmpeg.get("ok"):
            version = str(ffmpeg.get("version") or "").strip()
            text = "√ FFmpeg" + ((" " + version) if version else "")
            state = "ok"
        else:
            text = "× FFmpeg 未找到"
            state = "warn"
        parts.append(text)
        detail_rows.append({"label": "FFmpeg", "text": text, "state": state})
        edge = _row(environment.get("edge"))
        text = "√ Microsoft Edge" if edge.get("ok") else "× Microsoft Edge 未找到"
        parts.append(text)
        detail_rows.append({"label": "Microsoft Edge", "text": text,
                            "state": "ok" if edge.get("ok") else "warn"})
        gpu = _row(environment.get("gpu"))
        if gpu.get("cuda_available"):
            name = str(gpu.get("device_name") or "").strip()
            ocr_tag = " · 画面文字 GPU (1280px)" if gpu.get("ocr_gpu_available") else " · 画面文字 CPU (960px)"
            text = "√ GPU" + ((" " + name) if name else "") + ocr_tag
            state = "ok"
        else:
            reason = str(gpu.get("fallback_reason") or "").strip()
            text = "× GPU 未启用" + (("：" + reason) if reason else "")
            state = "warn"
        parts.append(text)
        detail_rows.append({"label": "GPU", "text": text, "state": state})
        all_ok = all(row["state"] == "ok" for row in detail_rows)
        item.update(detail="   ".join(parts), detail_rows=detail_rows,
                    badge="已就绪" if all_ok else "需处理",
                    badge_kind="ok" if all_ok else "warn")
        return item

    def _extension_item(self):
        installed = self.extension_installed()
        path = self.extension_target_dir()
        error = str(self.extension_install.get("error") or "")
        item = {
            "key": "extension", "title": "浏览器插件（Edge/Chrome）",
            "badge": "未安装", "badge_kind": "warn",
            "detail": "随安装包提供；复制到本机后会尝试用独立浏览器配置自动加载。",
            "action": "安装", "action_id": "install", "action_kind": "primary",
            "action_enabled": True,
            "action_tip": "复制扩展，尝试用 Edge/Chrome 自动加载并打开扩展页",
            "progress": None, "progress_detail": "",
        }
        if installed:
            detail = "已复制到 %s" % path
            version = self.extension_version()
            if version:
                detail += " · v%s" % version
            auto = _row(self.extension_install.get("auto"))
            if auto.get("attempted"):
                detail += " · 已尝试自动加载（无法确认）"
            item.update(badge="已安装", badge_kind="ok", detail=detail,
                        action="重新安装", action_kind="ghost",
                        action_tip="重新复制扩展，尝试自动加载并打开扩展页")
        elif error:
            item.update(badge="安装失败", badge_kind="err", detail=error,
                        action="重试",
                        action_tip="重新复制扩展，尝试自动加载并打开扩展页")
        return item

    @staticmethod
    def _cli_version_text(value):
        text = str(value or "").strip()
        if not text:
            return "版本未知"
        return text if text.lower().startswith("v") else "v" + text

    def _cli_item(self, meta):
        state = self.cli_install_state.get(meta["key"]) or self._idle_cli_install()
        active = state.get("state") in ("downloading", "installing")
        supported = str(meta.get("supported_version") or "").strip()
        item = {
            "key": "cli_" + meta["key"],
            "title": meta["title"],
            "badge": "检测中", "badge_kind": "muted",
            "detail": "正在读取外部 CLI 版本信息…",
            "action": "刷新", "action_id": "cli_refresh",
            "action_kind": "ghost", "action_enabled": False,
            "action_tip": "重新读取外部 CLI 版本与兼容性",
            "install_url": meta["install_url"],
            "install_command": meta["install_command"],
            "install_action": "", "install_visible": False,
            "install_enabled": True,
            "install_tip": (("安装本软件支持版本 %s" % supported)
                            if supported else "安装本软件支持版本"),
            "install_platform": meta["key"],
            "progress": None, "progress_detail": "",
        }
        if not self.cli_updates_loaded:
            return item

        entry = _row(self.cli_updates.get(meta["key"]))
        active = active or entry.get("install_in_progress") is True
        url = str(entry.get("install_url") or meta["install_url"])
        command = str(entry.get("install_command") or meta["install_command"])
        item.update(install_url=url, install_command=command,
                    action_enabled=True)
        link_text = "\n官方链接：%s" % url

        installed = entry.get("installed") is True
        compatible = entry.get("compatible")
        entry_supported = str(entry.get("supported_version") or "").strip()
        if entry_supported:
            supported = entry_supported
            item["install_tip"] = "安装本软件支持版本 %s" % supported
        managed_present = "managed_version" in entry
        managed_raw = entry.get("managed_version")
        if managed_raw is None or str(managed_raw).strip() == "":
            managed = None
        else:
            managed = str(managed_raw).strip()
            if managed.lower().startswith("v"):
                managed = managed[1:]
        install_label = ""
        if not installed:
            install_label = "一键安装"
        elif managed_present:
            if managed is None:
                current_version = str(entry.get("version") or "").strip().lstrip("vV")
                if not supported or current_version != supported:
                    install_label = "一键切换到支持版本"
            elif supported and managed != supported:
                install_label = "一键安装"
        if state.get("state") == "error" and install_label:
            install_label = "重试安装"
        if state.get("state") == "done":
            install_label = ""

        def finish(row):
            row["install_action"] = install_label
            row["install_visible"] = bool(install_label)
            row["install_enabled"] = not active
            row["install_platform"] = meta["key"]
            if supported:
                row["install_tip"] = "安装本软件支持版本 %s" % supported
            if active:
                row["progress"] = self._cli_install_percent(state)
                row["progress_detail"] = self._cli_install_detail(
                    state, supported)
            elif state.get("state") == "error":
                row["progress"] = None
                row["progress_detail"] = ""
                error = state.get("error") or "安装失败，请重试"
                row["detail"] = "%s\n安装失败：%s，可点击「重试安装」。" % (
                    row.get("detail") or "", error)
                row["detail_kind"] = "err"
            return row

        if self.cli_updates_error:
            item.update(
                badge="检测失败", badge_kind="warn", detail_kind="warn",
                detail=("%s\n请稍后点「刷新」重试；也可按官方渠道自行安装。%s"
                        % (self.cli_updates_error, link_text)))
            return finish(item)

        version = self._cli_version_text(entry.get("version"))
        latest_raw = str(entry.get("latest") or "").strip()
        latest = self._cli_version_text(latest_raw)
        update_available = entry.get("update_available") is True

        if not installed:
            item.update(
                badge="未安装", badge_kind="warn", detail_kind="warn",
                detail=("未安装。可点击「一键安装」安装本软件支持版本 %s"
                        "（仅写入受控目录，不改动外部安装）。"
                        "%s\n官方安装命令：%s"
                        % (self._cli_version_text(supported) if supported
                           else "受支持版本", link_text, command)))
            return finish(item)

        if compatible is False:
            item.update(
                badge="版本不兼容", badge_kind="err", detail_kind="err",
                detail=("已安装 %s，%s。%s"
                        % (version, COMPATIBLE_HINT, link_text)))
            return finish(item)

        if update_available:
            item.update(
                badge="新版可用", badge_kind="warn", detail_kind="warn",
                detail=("已安装 %s，最新 %s，建议更新。\n更新：%s%s"
                        % (version, latest, meta["update_hint"], link_text)))
            return finish(item)

        if not latest_raw:
            detail = "已安装 %s（最新版本暂不可用）%s" % (version, link_text)
        elif latest != version:
            detail = "已安装 %s（检测到最新 %s）%s" % (version, latest, link_text)
        else:
            detail = "已安装 %s（已是最新）%s" % (version, link_text)
        item.update(badge="已安装", badge_kind="ok", detail=detail)
        return finish(item)

    def cli_component_items(self):
        """组件页外部 CLI 两行；版本检测 + 受控副本一键安装。"""
        return [self._cli_item(meta) for meta in EXTERNAL_CLIS]

    def component_items(self):
        """组件页四行本地组件；视图只负责渲染，不自行判断状态。"""
        return [self._whisper_item(), self._diarization_item(),
                self._extension_item(), self._environment_component_item()]

    # -------------------------------------------------------------- 下载状态机
    @staticmethod
    def _normalize_progress(payload):
        payload = _row(payload)
        state = dict(IDLE_DOWNLOAD)
        status = str(payload.get("status") or "idle")
        if status not in ("idle", "running", "done", "failed", "cancelled"):
            status = "idle"
        # 服务端为了兼容只认 done/failed 的前端，把取消记为 failed + cancelled；
        # 向导按其真实语义显示为“已取消”。
        if status == "failed" and payload.get("cancelled"):
            status = "cancelled"
            state["error"] = ""
        state["status"] = status
        for key in ("percent", "downloaded_bytes", "total_bytes"):
            value = payload.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                state[key] = float(value) if key == "percent" else int(value)
        for key in ("file", "error"):
            value = payload.get(key)
            if isinstance(value, str):
                state[key] = value
        state["ready"] = payload.get("ready") is True
        if state["status"] == "cancelled":
            state["error"] = ""
        return state

    def download_active(self):
        return self.download_state.get("status") in ("running", "cancelling")

    def local_download_active(self):
        return self.local_download_state.get("status") in ("running", "cancelling")

    def any_download_active(self):
        return (self.download_active() or self.local_download_active()
                or self.any_cli_install_active())

    def start_diarization_download(self, consent_accepted=True):
        if not consent_accepted:
            self.download_state = dict(
                IDLE_DOWNLOAD, status="failed",
                error="请先阅读并同意说话人分离模型许可（MIT / Apache-2.0）")
            return False
        result = self._request("POST", DIARIZATION_DOWNLOAD_PATH,
                               {"consent_accepted": True})
        if not result.ok:
            if result.status == 409:
                # 服务端已有下载在跑：直接接管轮询，不视为失败。
                self.download_state = dict(IDLE_DOWNLOAD, status="running")
                return True
            self.download_state = dict(
                IDLE_DOWNLOAD, status="failed",
                error=_status_error(result, "启动下载失败，请重试"))
            return False
        progress = _row(result.data.get("progress"))
        state = self._normalize_progress(progress)
        if state["status"] == "idle":
            state["status"] = "running"
        self.download_state = state
        return True

    def poll_download(self):
        if not self.download_active():
            return self.download_state
        local_cancelling = self.download_state.get("status") == "cancelling"
        result = self._request("GET", DIARIZATION_PROGRESS_PATH)
        if not result.ok:
            self.download_state["error"] = _status_error(
                result, "读取下载进度失败")
            return self.download_state
        state = self._normalize_progress(result.data)
        if local_cancelling and state["status"] == "running":
            state["status"] = "cancelling"
        self.download_state = state
        if state["status"] in ("done", "failed", "cancelled"):
            self.load_diarization()
        return self.download_state

    def cancel_download(self):
        if not self.download_active():
            return False
        result = self._request("POST", DIARIZATION_CANCEL_PATH, {})
        if not result.ok:
            self.download_state["error"] = _status_error(
                result, "取消下载失败")
            return False
        if self.download_state.get("status") == "running":
            self.download_state["status"] = "cancelling"
        return True

    # ---------------------------------------------------------- 本地转写模型下载
    def start_local_download(self):
        result = self._request("POST", LOCAL_MODEL_DOWNLOAD_PATH, {})
        if not result.ok:
            if result.status == 409:
                # 服务端已有下载在跑：接管轮询，不视为失败。
                self.local_download_state = dict(
                    IDLE_DOWNLOAD, status="running", ready=False)
                return True
            self.local_download_state = dict(
                IDLE_DOWNLOAD, status="failed", ready=False,
                error=_status_error(result, "启动下载失败，请重试"))
            return False
        state = self._normalize_progress(
            _row(result.data.get("progress")))
        if state["status"] == "idle":
            state["status"] = "running"
        self.local_download_state = state
        return True

    def poll_local_download(self):
        if not self.local_download_active():
            return self.local_download_state
        local_cancelling = self.local_download_state.get("status") == "cancelling"
        result = self._request("GET", LOCAL_MODEL_PROGRESS_PATH)
        if not result.ok:
            self.local_download_state["error"] = _status_error(
                result, "读取下载进度失败")
            return self.local_download_state
        state = self._normalize_progress(result.data)
        if local_cancelling and state["status"] == "running":
            state["status"] = "cancelling"
        self.local_download_state = state
        if state["status"] in ("done", "failed", "cancelled"):
            # 下载终态后刷新环境检测，让“已就绪”与缓存字节数同步。
            self.load_environment()
        return self.local_download_state

    def cancel_local_download(self):
        if not self.local_download_active():
            return False
        result = self._request("POST", LOCAL_MODEL_CANCEL_PATH, {})
        if not result.ok:
            self.local_download_state["error"] = _status_error(
                result, "取消下载失败")
            return False
        if self.local_download_state.get("status") == "running":
            self.local_download_state["status"] = "cancelling"
        return True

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
        self.accent = str(self.settings.get("ui_accent") or "mint").strip().lower() or "mint"
        self._reset_cloud_drafts()
        return True

    # -------------------------------------------------------------- 处理偏好
    def _setting(self, key, fallback=None):
        if key in self.settings:
            return self.settings.get(key)
        return PREFERENCE_DEFAULTS.get(key, fallback)

    def _base_preference_value(self, key):
        """已保存的当前值（忽略暂存），用于判断一次改动是否真的改变了设置。"""
        if key == "asr_backend":
            value = str(self._setting("asr_backend", "local") or "local").lower()
            return value if value in ASR_BACKENDS else "local"
        return bool(self._setting(key, PREFERENCE_DEFAULTS.get(key)))

    def preference_value(self, key):
        if key in self.preferences:
            return self.preferences[key]
        return self._base_preference_value(key)

    def set_preference(self, key, value):
        if key not in PREFERENCE_KEYS:
            raise ValueError("不支持的偏好项：%s" % key)
        if key == "asr_backend":
            if value not in ASR_BACKENDS:
                raise ValueError("不支持的转写引擎：%s" % (value,))
            normalized = str(value)
        else:
            if not isinstance(value, bool):
                raise ValueError("偏好项 %s 必须是布尔值" % key)
            normalized = value
        if normalized == self._base_preference_value(key):
            self.preferences.pop(key, None)
        else:
            self.preferences[key] = normalized
        return normalized

    @property
    def preferences_dirty(self):
        return bool(self.preferences)

    def preference_payload(self):
        """只返回被改动的键；组合非法时兜底打开字幕转写，与服务器校验一致。"""
        values = dict(self.preferences)
        if not values:
            return {}
        asr_on = bool(values.get("asr_enabled",
                                 self._setting("asr_enabled", True)))
        ocr_on = bool(values.get("ocr_enabled",
                                 self._setting("ocr_enabled", True)))
        vision_on = bool(values.get(
            "vision_enabled", self._setting("vision_enabled", False)))
        diar_on = bool(values.get("diarization_enabled",
                                  self._setting("diarization_enabled", False)))
        if diar_on and not asr_on:
            values["asr_enabled"] = True
        elif not asr_on and not ocr_on and not vision_on:
            values["asr_enabled"] = True
        return values

    def preference_items(self):
        backend = self.preference_value("asr_backend")
        engine = ("本地 · faster-whisper" if backend == "local"
                  else "云端 · 豆包（失败回退本地）")
        summary_on = bool(self.preference_value("auto_summarize_enabled"))
        return [
            {"label": "转写引擎", "value": engine},
            {"label": "自动 AI 总结",
             "value": "开（可能产生费用）" if summary_on else "关"},
            {"label": "说话人分离",
             "value": "开" if self.preference_value("diarization_enabled") else "关"},
            {"label": "画面文字识别",
             "value": "开" if self.preference_value("ocr_enabled") else "关"},
            {"label": "画面语义",
             "value": "开（视觉模型可能计费）"
                      if self.preference_value("vision_enabled") else "关"},
        ]

    # -------------------------------------------------------------- 云服务配置
    @staticmethod
    def _provider_meta(providers, key):
        for item in providers:
            if item["key"] == key:
                return dict(item)
        return {"key": key, "label": key, "api_base": "", "model": ""}

    def _summary_provider_options(self):
        options = [dict(item) for item in CLOUD_SUMMARY_PROVIDERS]
        current = self.cloud_drafts.get("summary", {}).get("provider") or ""
        if current and current not in {item["key"] for item in options}:
            options.append({"key": current, "label": "当前：%s" % current,
                            "api_base": "", "model": ""})
        return options

    def _vision_provider_options(self):
        return [dict(item) for item in CLOUD_VISION_PROVIDERS]

    def cloud_provider_options(self, group):
        if group == "summary":
            return self._summary_provider_options()
        if group == "vision":
            return self._vision_provider_options()
        return []

    def _reset_cloud_drafts(self):
        settings = self.settings if isinstance(self.settings, dict) else {}
        summary_provider = str(settings.get("provider")
                               or CLOUD_DEFAULT_SUMMARY_PROVIDER).strip().lower()
        if summary_provider == "custom":
            summary_provider = "openai"
        summary_meta = self._provider_meta(CLOUD_SUMMARY_PROVIDERS,
                                           summary_provider)
        summary_base = str(settings.get("api_base")
                           or summary_meta.get("api_base") or "").strip()
        summary_model = str(settings.get("model")
                            or summary_meta.get("model") or "").strip()

        vision_base = str(settings.get("vision_api_base")
                          or CLOUD_DEFAULT_VISION_BASE).strip()
        vision_provider = str(settings.get("vision_provider") or "").strip().lower()
        if vision_provider == "relay":
            vision_provider = "openai"
        if vision_provider not in ("qwen", "openai"):
            vision_provider = ("qwen" if "dashscope.aliyuncs.com" in vision_base
                               else "openai")
        vision_model = str(settings.get("vision_model")
                           or CLOUD_DEFAULT_VISION_MODEL).strip()

        self.cloud_drafts = {
            "summary": {
                "provider": summary_provider,
                "api_base": summary_base,
                "model": summary_model,
                "api_key": "",
            },
            "asr": {
                "api_key": "",
                "resource_id": str(settings.get("asr_doubao_resource_id")
                                   or "volc.seedasr.auc"),
            },
            "vision": {
                "provider": vision_provider,
                "api_base": vision_base,
                "model": vision_model,
                "api_key": "",
            },
            "search": {
                "provider": "deepseek",
                "api_key": "",
            },
        }
        self.cloud_models = {group: [] for group in CLOUD_GROUPS}
        self.cloud_errors = {group: "" for group in CLOUD_GROUPS}
        self.cloud_touched.clear()

    def cloud_draft(self, group):
        if group not in CLOUD_GROUPS:
            raise ValueError("不支持的云服务分组：%s" % group)
        return dict(self.cloud_drafts.get(group) or {})

    @staticmethod
    def cloud_model_supports_vision(model):
        return vision_model_supported(model)

    def cloud_model_options(self, group):
        return list(self.cloud_models.get(group) or [])

    def cloud_model_error(self, group):
        return str(self.cloud_errors.get(group) or "")

    def cloud_warning(self, group):
        if group != "vision":
            return ""
        return vision_model_warning(self.cloud_draft("vision").get("model"))

    def _redact_cloud_error(self, text):
        value = str(text or "")
        for draft in self.cloud_drafts.values():
            key = str(draft.get("api_key") or "")
            if key:
                value = value.replace(key, "***")
        return value

    def set_cloud_key(self, group, key):
        if group not in CLOUD_GROUPS:
            raise ValueError("不支持的云服务分组：%s" % group)
        key = str(key or "").strip()
        if not key or "***" in key:
            return False
        self.cloud_drafts[group]["api_key"] = key
        self.cloud_touched.add(group)
        return True

    def set_cloud_field(self, group, field, value):
        if group not in CLOUD_GROUPS:
            raise ValueError("不支持的云服务分组：%s" % group)
        if group == "asr" and field == "resource_id":
            self.cloud_drafts[group]["resource_id"] = str(value or "").strip()
            self.cloud_touched.add(group)
            return self.cloud_drafts[group]["resource_id"]
        if group not in ("summary", "vision") or field not in (
                "provider", "api_base", "model"):
            raise ValueError("不支持的云服务字段：%s.%s" % (group, field))
        text = str(value or "").strip()
        draft = self.cloud_drafts[group]
        if field == "provider":
            options = (CLOUD_SUMMARY_PROVIDERS if group == "summary"
                       else CLOUD_VISION_PROVIDERS)
            meta = self._provider_meta(options, text)
            draft["provider"] = text
            if meta.get("api_base"):
                draft["api_base"] = meta["api_base"]
            elif group == "vision":
                draft["api_base"] = ""
            if group == "summary" and meta.get("model"):
                draft["model"] = meta["model"]
        else:
            draft[field] = text
        self.cloud_touched.add(group)
        if group == "vision":
            self.cloud_errors[group] = ""
        return draft.get(field, "")

    def select_cloud_model(self, group, model):
        if group not in ("summary", "vision"):
            raise ValueError("该服务不支持模型选择：%s" % group)
        model = str(model or "").strip()
        self.cloud_drafts[group]["model"] = model
        self.cloud_touched.add(group)
        return model

    def apply_cloud_models(self, group, models):
        if group not in ("summary", "vision"):
            return ""
        cleaned = []
        for item in models or []:
            value = item.get("id") if isinstance(item, dict) else item
            text = str(value or "").strip()
            if text and text not in cleaned:
                cleaned.append(text)
        self.cloud_models[group] = cleaned
        if not cleaned:
            return ""
        if group == "vision":
            selected = pick_vision_model(cleaned)
        else:
            current = self.cloud_drafts[group].get("model")
            selected = current if current in cleaned else cleaned[0]
        self.cloud_drafts[group]["model"] = selected
        self.cloud_touched.add(group)
        return selected

    def fetch_cloud_models(self, group):
        """获取模型列表；视觉组提交 vision_* 草稿并自动选中视觉模型。"""
        if group not in ("summary", "vision"):
            self.cloud_errors[group] = "该服务不支持获取模型列表"
            return False
        draft = self.cloud_drafts[group]
        if group == "vision":
            values = {"vision_api_base": draft.get("api_base", "")}
            key = str(draft.get("api_key") or "")
            if key:
                values["vision_api_key"] = key
        else:
            values = {"api_base": draft.get("api_base", "")}
            key = str(draft.get("api_key") or "")
            if key:
                values["api_key"] = key
        result = self._request("POST", MODELS_PATH, {"values": values})
        self.cloud_errors[group] = ""
        if not result.ok:
            self.cloud_errors[group] = self._redact_cloud_error(
                _status_error(result, "获取模型列表失败"))
            return False
        data = result.data if isinstance(result.data, dict) else {}
        if data.get("ok") is False:
            self.cloud_errors[group] = self._redact_cloud_error(
                data.get("error") or "获取模型列表失败")
            return False
        models = data.get("models")
        if not isinstance(models, list):
            self.cloud_errors[group] = "模型列表返回格式异常"
            return False
        if not models:
            self.cloud_errors[group] = "模型列表为空，请检查 API 地址与密钥"
            return False
        self.apply_cloud_models(group, models)
        return True

    def cloud_payload(self):
        """只写用户实际改过/填过密钥的分组；密钥为空时不覆盖已保存值。"""
        values = {}
        summary = self.cloud_drafts.get("summary") or {}
        if "summary" in self.cloud_touched:
            values["provider"] = summary.get("provider") or \
                CLOUD_DEFAULT_SUMMARY_PROVIDER
            if summary.get("api_base"):
                values["api_base"] = summary["api_base"]
            if summary.get("model"):
                values["model"] = summary["model"]
            if summary.get("api_key"):
                values["api_key"] = summary["api_key"]
        asr = self.cloud_drafts.get("asr") or {}
        if "asr" in self.cloud_touched:
            if asr.get("api_key"):
                values["asr_doubao_key"] = asr["api_key"]
            if asr.get("resource_id"):
                values["asr_doubao_resource_id"] = asr["resource_id"]
        vision = self.cloud_drafts.get("vision") or {}
        if "vision" in self.cloud_touched:
            values["vision_provider"] = ("openai" if vision.get("provider") == "openai"
                                         else "qwen")
            if vision.get("api_base"):
                values["vision_api_base"] = vision["api_base"]
            if vision.get("model"):
                values["vision_model"] = vision["model"]
            if vision.get("api_key"):
                values["vision_api_key"] = vision["api_key"]
        search = self.cloud_drafts.get("search") or {}
        if "search" in self.cloud_touched:
            values["search_provider"] = "deepseek"
            if search.get("api_key"):
                values["search_api_key"] = search["api_key"]
        return values

    # -------------------------------------------------------------- 云端状态
    def cloud_items(self):
        items = []
        for key, label in CLOUD_ROWS:
            group = {
                "api_key_set": "summary",
                "asr_doubao_key_set": "asr",
                "vision_api_key_set": "vision",
                "search_api_key_set": "search",
            }[key]
            if self.settings_loaded and not self.settings_error:
                configured = (bool(self.settings.get(key))
                              or bool(self.cloud_drafts.get(group, {}).get("api_key")))
            else:
                configured = None
            items.append({
                "key": key, "label": label,
                "title": CLOUD_TITLES.get(key, label),
                "configured": configured,
                "detail": self._cloud_detail(key, configured),
                "state_text": self._cloud_state(configured),
            })
        return items

    def _cloud_detail(self, key, configured):
        if configured is None:
            return "状态未知；可在设置页查看"
        if key == "api_key_set":
            model = str(self.settings.get("model") or "deepseek-v4-pro")
            return "DeepSeek · %s" % model
        if key == "asr_doubao_key_set":
            resource = str(self.settings.get("asr_doubao_resource_id")
                           or "volc.seedasr.auc")
            return "豆包 · %s" % resource
        if key == "vision_api_key_set":
            model = str(self.settings.get("vision_model") or "qwen3.8-omni-flash")
            return "视觉模型 · %s" % model
        enabled = bool(self.settings.get("web_search"))
        return "DeepSeek 搜索 · 联网检索%s" % ("已开启" if enabled else "已关闭")

    @staticmethod
    def _cloud_state(configured):
        if configured is None:
            return "状态未知，可在设置页查看"
        return "密钥已保存，可随时测试连接" if configured else "需要 API Key"

    def cloud_configured_count(self):
        return sum(1 for item in self.cloud_items() if item["configured"])

    # -------------------------------------------------------------- 完成 / 取消
    def complete(self):
        self.last_error = ""
        payload = self.preference_payload()
        payload.update(self.cloud_payload())
        if payload:
            result = self._request("PUT", SETTINGS_PATH, {"values": payload})
            data = result.data if isinstance(result.data, dict) else {}
            if not result.ok:
                self.last_error = _status_error(result, "保存处理偏好失败，请重试")
                return False
            if data.get("ok") is False:
                self.last_error = str(data.get("error")
                                      or "保存处理偏好失败，请重试")
                return False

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
        if self.download_active():
            self.cancel_download()
            self.download_state["status"] = "cancelled"
        if self.local_download_active():
            self.cancel_local_download()
            self.local_download_state["status"] = "cancelled"
        self.cancelled = True

    def result(self):
        return bool(self.completed and not self.cancelled)


def _theme(name, accent="mint"):
    dark = str(name).lower() == "dark"
    base = dict(DARK_THEME if dark else LIGHT_THEME)
    palette = ACCENT_PALETTES["dark" if dark else "light"].get(
        str(accent or "mint").strip().lower())
    if palette:
        base.update(palette)
    return base


def _stylesheet(p):
    """全局样式：设计令牌来自 web/app.css，控件规格与预览稿一致。"""
    return """
QDialog#setupDialog { background: %(bg)s; }
QWidget#wizardBody { background: %(bg)s; }
QWidget#cardBody, QWidget#wizardFooter { background: %(surface)s; }
QStackedWidget#wizardStack, QWidget#wizardPage { background: transparent; }
QScrollArea#pageScroll, QScrollArea#pageScroll > QWidget > QWidget {
    background: transparent; border: 0; }
QLabel { color: %(text)s; background: transparent; }
QFrame#card { background: %(surface)s; border: 1px solid %(line)s;
    border-radius: 16px; }
QFrame#soft { background: %(surface_2)s; border: 1px solid %(line)s;
    border-radius: 10px; }
QFrame#footerLine { background: %(line)s; border: 0; }
QPushButton#primary { background: %(accent)s; color: %(accent_fg)s;
    border: 1px solid %(accent_deep)s; border-radius: 10px; padding: 0 18px; }
QPushButton#primary:hover { background: %(accent_deep)s; }
QPushButton#primary:disabled { background: %(accent_weak)s;
    border: 1px solid %(line_strong)s; color: %(text_3)s; }
QPushButton#ghost { background: %(surface)s; color: %(text)s;
    border: 1px solid %(line_strong)s; border-radius: 10px; padding: 0 16px; }
QPushButton#ghost:hover { background: %(accent_weak)s; color: %(accent_ink)s;
    border: 1px solid %(accent)s; }
QPushButton#ghost:disabled { background: %(surface)s; color: %(text_3)s;
    border: 1px solid %(line)s; }
QPushButton#link { background: transparent; border: 0; color: %(accent_ink)s;
    padding: 0 2px; text-align: left; }
QComboBox { background: %(surface)s; color: %(text)s;
    border: 1px solid %(line_strong)s; border-radius: 10px;
    padding: 0 30px 0 12px; }
QComboBox:hover { border: 1px solid %(accent)s; }
QComboBox::drop-down { border: 0; width: 28px; }
QComboBox::down-arrow { image: none; width: 0; height: 0; }
QComboBox QAbstractItemView { background: %(surface)s; color: %(text)s;
    border: 1px solid %(line)s; border-radius: 10px; padding: 4px; outline: 0;
    selection-background-color: %(accent_weak)s;
    selection-color: %(accent_ink)s; }
QLineEdit { background: %(surface)s; color: %(text)s;
    border: 1px solid %(line_strong)s; border-radius: 10px;
    padding: 0 10px; selection-background-color: %(accent_weak)s;
    selection-color: %(accent_ink)s; }
QLineEdit:focus { border: 1px solid %(accent)s; }
QToolTip { background: %(surface)s; color: %(text)s;
    border: 1px solid %(line)s; }
""" % p


def _palette(p):
    """显式调色板：系统深色模式下也不能把向导拖回黑底。"""
    from PySide6 import QtGui

    palette = QtGui.QPalette()
    roles = {
        QtGui.QPalette.ColorRole.Window: p["bg"],
        QtGui.QPalette.ColorRole.WindowText: p["text"],
        QtGui.QPalette.ColorRole.Base: p["surface"],
        QtGui.QPalette.ColorRole.AlternateBase: p["surface_2"],
        QtGui.QPalette.ColorRole.Text: p["text"],
        QtGui.QPalette.ColorRole.Button: p["surface"],
        QtGui.QPalette.ColorRole.ButtonText: p["text"],
        QtGui.QPalette.ColorRole.BrightText: p["err"],
        QtGui.QPalette.ColorRole.Highlight: p["accent"],
        QtGui.QPalette.ColorRole.HighlightedText: p["accent_fg"],
        QtGui.QPalette.ColorRole.ToolTipBase: p["surface"],
        QtGui.QPalette.ColorRole.ToolTipText: p["text"],
        QtGui.QPalette.ColorRole.PlaceholderText: p["text_3"],
        QtGui.QPalette.ColorRole.Light: p["surface"],
        QtGui.QPalette.ColorRole.Midlight: p["line"],
        QtGui.QPalette.ColorRole.Mid: p["line_strong"],
        QtGui.QPalette.ColorRole.Dark: p["text_3"],
        QtGui.QPalette.ColorRole.Shadow: p["line"],
    }
    for role, color in roles.items():
        palette.setColor(role, QtGui.QColor(color))
    for role in (QtGui.QPalette.ColorRole.WindowText,
                 QtGui.QPalette.ColorRole.Text,
                 QtGui.QPalette.ColorRole.ButtonText):
        palette.setColor(QtGui.QPalette.ColorGroup.Disabled, role,
                         QtGui.QColor(p["text_3"]))
    return palette


def _icon_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), ICON_FILENAME)


def _build_dialog(controller, parent=None):
    """构建向导；Qt 在此函数内才加载，供无 Qt 的调用方安全 import。"""
    from PySide6 import QtCore, QtGui, QtWidgets

    p = _theme(controller.theme, getattr(controller, "accent", "mint"))
    dark = str(controller.theme).lower() == "dark"

    def ui_font(size, weight=None):
        item = QtGui.QFont()
        item.setFamilies(["Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI"])
        item.setPixelSize(int(size))
        if weight is not None:
            item.setWeight(weight)
        return item

    def make_label(value, size=12, color=None, weight=None, wrap=False):
        label = QtWidgets.QLabel(value)
        label.setFont(ui_font(size, weight))
        label.setStyleSheet("color:%s;background:transparent;"
                            % (color or p["text"]))
        label.setWordWrap(wrap)
        label.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        label.setAlignment(QtCore.Qt.AlignmentFlag.AlignLeft
                           | QtCore.Qt.AlignmentFlag.AlignVCenter)
        return label

    def apply_spaced_text(label, value):
        """把说明文字写入标签并按 1.5 行距排版（标签在切页时会被复用）。"""
        label.setTextFormat(QtCore.Qt.TextFormat.RichText)
        label.setText('<div style="line-height:%d%%">%s</div>'
                      % (HINT_LINE_HEIGHT, html.escape(value or "")))

    def spaced_label(value, size=11, color=None, weight=None):
        """说明文字：富文本 1.5 行距；单行不变形，多行不再挤在一起。"""
        escaped = html.escape(value).replace(chr(10), "<br/>")
        label = make_label('<div style="line-height:%d%%">%s</div>'
                           % (HINT_LINE_HEIGHT, escaped),
                           size, color, weight, wrap=True)
        label.setTextFormat(QtCore.Qt.TextFormat.RichText)
        return label

    def hline():
        line = QtWidgets.QFrame()
        line.setObjectName("footerLine")
        line.setFixedHeight(1)
        return line

    def soft_card():
        frame = QtWidgets.QFrame()
        frame.setObjectName("soft")
        return frame

    def make_button(kind, text, height=CONTROL_HEIGHT, width=None):
        button = QtWidgets.QPushButton(text)
        button.setObjectName(kind)
        button.setFont(ui_font(12, QtGui.QFont.Weight.Medium))
        button.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        button.setFixedHeight(height)
        if width:
            button.setFixedWidth(width)
        return button

    badge_colors = {
        "ok": (p["ok"], p["ok_bg"]),
        "warn": (p["warn"], p["warn_bg"]),
        "info": (p["accent_ink"], p["accent_weak"]),
        "muted": (p["text_2"], p["surface_2"]),
        "err": (p["err"], p["err_bg"]),
    }
    detail_colors = {"ok": p["ok"], "warn": p["warn_text"], "err": p["err"]}

    def apply_badge(label, text, kind):
        fg, bg = badge_colors.get(kind, badge_colors["muted"])
        label.setText(text)
        label.setStyleSheet(
            "color:%s;background:%s;border-radius:9px;padding:2px 9px;"
            % (fg, bg))

    def make_badge(text="", kind="muted"):
        label = QtWidgets.QLabel()
        label.setFont(ui_font(11, QtGui.QFont.Weight.Medium))
        label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        label.setFixedHeight(22)
        apply_badge(label, text, kind)
        return label

    def clear_layout(layout):
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
            else:
                child = item.layout()
                if child is not None:
                    clear_layout(child)

    class AckCheck(QtWidgets.QCheckBox):
        """自绘 16px 勾选框，视觉与 web 原生 checkbox 一致。"""

        def __init__(self, text, checked=False):
            super().__init__(text)
            self.setChecked(bool(checked))
            self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            self.setFixedHeight(26)
            self._font = ui_font(13)
            self.setFont(self._font)
            self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding,
                               QtWidgets.QSizePolicy.Policy.Fixed)

        def sizeHint(self):
            metrics = QtGui.QFontMetrics(self._font)
            return QtCore.QSize(metrics.horizontalAdvance(self.text()) + 28, 26)

        def paintEvent(self, _event):
            painter = QtGui.QPainter(self)
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            height = self.height()
            box = QtCore.QRectF(0.5, (height - 16) / 2, 16, 16)
            if self.isChecked():
                painter.setPen(QtCore.Qt.PenStyle.NoPen)
                painter.setBrush(QtGui.QColor(p["accent"]))
                painter.drawRoundedRect(box, 4, 4)
                pen = QtGui.QPen(QtGui.QColor("#ffffff"))
                pen.setWidthF(2.0)
                pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                path = QtGui.QPainterPath(QtCore.QPointF(4.0, height / 2 + 0.2))
                path.lineTo(7.2, height / 2 + 3.4)
                path.lineTo(12.6, height / 2 - 3.2)
                painter.drawPath(path)
            else:
                pen = QtGui.QPen(QtGui.QColor(p["line_strong"]))
                pen.setWidthF(1.2)
                painter.setPen(pen)
                painter.setBrush(QtGui.QColor(p["surface"]))
                painter.drawRoundedRect(box, 4, 4)
            painter.setPen(QtGui.QColor(p["text"]))
            painter.setFont(self._font)
            painter.drawText(
                QtCore.QRectF(26, 0, self.width() - 26, height),
                QtCore.Qt.AlignmentFlag.AlignLeft
                | QtCore.Qt.AlignmentFlag.AlignVCenter, self.text())

    class ToggleSwitch(QtWidgets.QWidget):
        """web .switch 规格：34×19 轨道、15px 滑块、选中右移 15px。"""

        toggled = QtCore.Signal(bool)

        def __init__(self, checked=False):
            super().__init__()
            self._on = bool(checked)
            self.setFixedSize(36, 21)
            self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)

        def isOn(self):
            return self._on

        def setOn(self, value, emit=True):
            value = bool(value)
            if value == self._on:
                self.update()
                return
            self._on = value
            self.update()
            if emit:
                self.toggled.emit(self._on)

        def mousePressEvent(self, event):
            if event.button() == QtCore.Qt.MouseButton.LeftButton:
                self.setOn(not self._on)

        def keyPressEvent(self, event):
            if event.key() in (QtCore.Qt.Key.Key_Space, QtCore.Qt.Key.Key_Return,
                               QtCore.Qt.Key.Key_Enter):
                self.setOn(not self._on)
                return
            super().keyPressEvent(event)

        def paintEvent(self, _event):
            painter = QtGui.QPainter(self)
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(p["accent"] if self._on
                                          else p["line_strong"]))
            painter.drawRoundedRect(QtCore.QRectF(1, 2, 34, 19), 9.5, 9.5)
            painter.setBrush(QtGui.QColor(p["surface"]))
            knob_x = 18.0 if self._on else 3.0
            painter.drawEllipse(QtCore.QRectF(knob_x, 4, 15, 15))

    class ProgressBar(QtWidgets.QWidget):
        def __init__(self):
            super().__init__()
            self._percent = 0.0
            self._frame = 0
            self.setFixedHeight(6)
            self.setAccessibleName("下载进度")
            self.setAccessibleDescription("已完成 0%")
            self._timer = QtCore.QTimer(self)
            self._timer.setInterval(40)
            self._timer.timeout.connect(self._advance)

        def _advance(self):
            self._frame = (self._frame + 1) % 120
            self.update()

        def setValue(self, value):
            try:
                percent = float(value)
            except (TypeError, ValueError):
                percent = -1.0
            if percent < 0:
                self._percent = None
                self.setAccessibleDescription("总大小未知，正在下载")
                if self.isVisible():
                    self._timer.start()
            else:
                self._timer.stop()
                self._percent = max(0.0, min(100.0, percent))
                self.setAccessibleDescription("已完成 %.0f%%" % self._percent)
            self.update()

        def showEvent(self, event):
            if self._percent is None:
                self._timer.start()
            super().showEvent(event)

        def hideEvent(self, event):
            self._timer.stop()
            super().hideEvent(event)

        def paintEvent(self, _event):
            painter = QtGui.QPainter(self)
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            rect = self.rect().adjusted(0, 0, 0, -1)
            painter.setPen(QtGui.QPen(QtGui.QColor(p["line"]), 1))
            painter.setBrush(QtGui.QColor(p["surface"]))
            painter.drawRoundedRect(QtCore.QRectF(rect), 3, 3)
            inner = QtCore.QRectF(rect).adjusted(1, 1, -1, -1)
            indeterminate = self._percent is None
            fill_width = inner.width() * (0.3 if indeterminate else self._percent / 100.0)
            if fill_width > 0:
                left = inner.left()
                if indeterminate:
                    cycle = (self._frame % 120) / 60.0
                    position = cycle if cycle <= 1.0 else 2.0 - cycle
                    left += position * (inner.width() + fill_width) - fill_width
                painter.setPen(QtCore.Qt.PenStyle.NoPen)
                painter.setBrush(QtGui.QColor(p["accent"]))
                painter.drawRoundedRect(
                    QtCore.QRectF(left, inner.top(), fill_width,
                                  inner.height()), 2, 2)

    class Select(QtWidgets.QComboBox):
        def __init__(self, items, width=300):
            super().__init__()
            for text, value in items:
                self.addItem(text, value)
            self.setFixedSize(width, 36)
            self.setFont(ui_font(12))
            self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)

        def paintEvent(self, event):
            super().paintEvent(event)
            painter = QtGui.QPainter(self)
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            pen = QtGui.QPen(QtGui.QColor(p["text_2"]))
            pen.setWidthF(1.6)
            pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            cx, cy = self.width() - 19, self.height() / 2 - 1
            path = QtGui.QPainterPath(QtCore.QPointF(cx - 5, cy - 2))
            path.lineTo(cx, cy + 3)
            path.lineTo(cx + 5, cy - 2)
            painter.drawPath(path)

    class StepItem(QtWidgets.QWidget):
        def __init__(self, index, title, subtitle, state):
            super().__init__()
            self.index = index
            self.title = title
            self.subtitle = subtitle
            self.state = state
            self.setFixedHeight(50)

        def set_state(self, state):
            self.state = state
            self.update()

        def paintEvent(self, _event):
            painter = QtGui.QPainter(self)
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            if self.state == "active":
                painter.setPen(QtCore.Qt.PenStyle.NoPen)
                painter.setBrush(QtGui.QColor(p["accent_weak"]))
                painter.drawRoundedRect(QtCore.QRectF(self.rect()), 10, 10)
                painter.setBrush(QtGui.QColor(p["accent"]))
                painter.drawRoundedRect(QtCore.QRectF(0, 14, 3, 22), 1.5, 1.5)

            center_y = self.height() / 2
            circle = QtCore.QRectF(14, center_y - 10, 20, 20)
            if self.state == "active":
                painter.setPen(QtCore.Qt.PenStyle.NoPen)
                painter.setBrush(QtGui.QColor(p["accent"]))
                painter.drawEllipse(circle)
                painter.setPen(QtGui.QColor(p["accent_fg"]))
                painter.setFont(ui_font(11, QtGui.QFont.Weight.DemiBold))
                painter.drawText(circle, QtCore.Qt.AlignmentFlag.AlignCenter,
                                 str(self.index))
            elif self.state == "done":
                painter.setPen(QtCore.Qt.PenStyle.NoPen)
                painter.setBrush(QtGui.QColor(p["ok_bg"]))
                painter.drawEllipse(circle)
                pen = QtGui.QPen(QtGui.QColor(p["ok"]))
                pen.setWidthF(1.6)
                pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                path = QtGui.QPainterPath(
                    QtCore.QPointF(circle.center().x() - 4, center_y))
                path.lineTo(circle.center().x() - 1, center_y + 3)
                path.lineTo(circle.center().x() + 4, center_y - 3)
                painter.drawPath(path)
            else:
                painter.setPen(QtGui.QPen(QtGui.QColor(p["line_strong"]), 1))
                painter.setBrush(QtGui.QColor(p["surface"]))
                painter.drawEllipse(circle)
                painter.setPen(QtGui.QColor(p["text_3"]))
                painter.setFont(ui_font(11, QtGui.QFont.Weight.Medium))
                painter.drawText(circle, QtCore.Qt.AlignmentFlag.AlignCenter,
                                 str(self.index))

            title_color = (p["accent_ink"] if self.state == "active"
                           else (p["text"] if self.state == "done" else p["text_2"]))
            painter.setPen(QtGui.QColor(title_color))
            painter.setFont(ui_font(
                13, QtGui.QFont.Weight.DemiBold if self.state == "active"
                else QtGui.QFont.Weight.Medium))
            painter.drawText(
                QtCore.QRectF(42, 9, self.width() - 50, 20),
                QtCore.Qt.AlignmentFlag.AlignLeft
                | QtCore.Qt.AlignmentFlag.AlignVCenter, self.title)
            painter.setPen(QtGui.QColor(p["text_3"]))
            painter.setFont(ui_font(11))
            painter.drawText(
                QtCore.QRectF(42, 28, self.width() - 50, 16),
                QtCore.Qt.AlignmentFlag.AlignLeft
                | QtCore.Qt.AlignmentFlag.AlignVCenter, self.subtitle)

    class StepNav(QtWidgets.QWidget):
        def __init__(self):
            super().__init__()
            self.setFixedWidth(196)
            layout = QtWidgets.QVBoxLayout(self)
            layout.setContentsMargins(8, 12, 8, 14)
            layout.setSpacing(2)
            self.items = []
            for index, (title, subtitle) in enumerate(STEP_TITLES):
                item = StepItem(index + 1, title, subtitle, "todo")
                self.items.append(item)
                layout.addWidget(item)
            layout.addStretch(1)
            self.hint_label = spaced_label(
                "全部步骤均可跳过" + chr(10) + "随时可在设置页修改",
                11, p["text_3"])
            self.hint_label.setAlignment(
                QtCore.Qt.AlignmentFlag.AlignLeft
                | QtCore.Qt.AlignmentFlag.AlignTop)
            self.hint_label.setContentsMargins(6, 0, 0, 0)
            layout.addWidget(self.hint_label)

        def set_step(self, current):
            for index, item in enumerate(self.items):
                if index < current:
                    item.set_state("done")
                elif index == current:
                    item.set_state("active")
                else:
                    item.set_state("todo")

        def paintEvent(self, _event):
            painter = QtGui.QPainter(self)
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            rect = QtCore.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            painter.setPen(QtGui.QPen(QtGui.QColor(p["line"]), 1))
            painter.setBrush(QtGui.QColor(p["surface"]))
            painter.drawRoundedRect(rect, 16, 16)

    class TopBar(QtWidgets.QWidget):
        def __init__(self):
            super().__init__()
            self.setFixedHeight(58)
            layout = QtWidgets.QHBoxLayout(self)
            layout.setContentsMargins(20, 0, 20, 0)
            layout.setSpacing(10)
            mark = QtWidgets.QLabel()
            pixmap = QtGui.QIcon(_icon_path()).pixmap(28, 28)
            if pixmap.isNull():
                pixmap = QtGui.QPixmap(28, 28)
                pixmap.fill(QtCore.Qt.GlobalColor.transparent)
                painter = QtGui.QPainter(pixmap)
                painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
                painter.setPen(QtCore.Qt.PenStyle.NoPen)
                painter.setBrush(QtGui.QColor(p["accent"]))
                painter.drawRoundedRect(QtCore.QRectF(0, 0, 28, 28), 7, 7)
                painter.end()
            mark.setPixmap(pixmap)
            mark.setFixedSize(28, 28)
            layout.addWidget(mark)
            layout.addWidget(make_label(APP_TITLE, 17, p["text"],
                                        QtGui.QFont.Weight.DemiBold))
            pill = make_label("首次设置向导", 11, p["accent_ink"],
                              QtGui.QFont.Weight.Medium)
            pill.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            pill.setFixedHeight(22)
            pill.setStyleSheet(
                "color:%s;background:%s;border-radius:9px;padding:2px 9px;"
                % (p["accent_ink"], p["accent_weak"]))
            layout.addWidget(pill)
            layout.addStretch(1)
            self.counter = make_label("", 12, p["text_3"])
            layout.addWidget(self.counter)

        def set_step(self, index):
            self.counter.setText("第 %d 步 / 共 %d 步" % (index + 1, STEP_COUNT))

        def paintEvent(self, _event):
            painter = QtGui.QPainter(self)
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            color = QtGui.QColor(p["surface"])
            color.setAlpha(235)
            painter.fillRect(self.rect(), color)
            painter.setPen(QtGui.QPen(QtGui.QColor(p["line"]), 1))
            painter.drawLine(0, self.height() - 1, self.width(), self.height() - 1)

    class ComponentRow(QtWidgets.QFrame):
        """组件行：状态徽标 + 96×32 行内按钮 + 可选进度条。"""

        def __init__(self, data, on_action):
            super().__init__()
            self.setObjectName("soft")
            self.data = dict(data)
            self._on_action = on_action
            layout = QtWidgets.QVBoxLayout(self)
            layout.setContentsMargins(14, 8, 14, 8)
            layout.setSpacing(7)

            top = QtWidgets.QHBoxLayout()
            top.setSpacing(10)
            info = QtWidgets.QVBoxLayout()
            info.setSpacing(2)
            self.title_label = make_label(data.get("title", ""), 13, p["text"],
                                          QtGui.QFont.Weight.DemiBold)
            self.meta_label = make_label(data.get("detail", ""), 11,
                                         p["text_3"], wrap=True)
            self.meta_label.setMinimumHeight(26)
            self.meta_label.setTextInteractionFlags(
                QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
            self.detail_box = QtWidgets.QWidget()
            self.detail_layout = QtWidgets.QVBoxLayout(self.detail_box)
            self.detail_layout.setContentsMargins(0, 0, 0, 0)
            self.detail_layout.setSpacing(1)
            info.addWidget(self.title_label)
            info.addWidget(self.meta_label)
            info.addWidget(self.detail_box)
            top.addLayout(info, 1)

            self.badge = make_badge()
            top.addWidget(self.badge, 0,
                          QtCore.Qt.AlignmentFlag.AlignVCenter)
            self.install_button = make_button("primary", "", height=32, width=96)
            self.install_button.setProperty("rowButton", True)
            self.install_button.clicked.connect(self._install_clicked)
            top.addWidget(self.install_button, 0,
                          QtCore.Qt.AlignmentFlag.AlignVCenter)
            self.action_button = make_button(
                data.get("action_kind", "ghost"), data.get("action", ""),
                height=32, width=96)
            self.action_button.setProperty("rowButton", True)
            self.action_button.clicked.connect(self._clicked)
            top.addWidget(self.action_button, 0,
                          QtCore.Qt.AlignmentFlag.AlignVCenter)
            layout.addLayout(top)

            self.progress = ProgressBar()
            self.progress.setVisible(False)
            self.progress_detail = make_label("", 11, p["text_3"])
            self.progress_detail.setVisible(False)
            layout.addWidget(self.progress)
            layout.addWidget(self.progress_detail)
            self.update_data(data)

        def _clicked(self):
            self._on_action(dict(self.data))

        def _install_clicked(self):
            self._on_action(dict(self.data, action_id="cli_install"))

        def update_data(self, data):
            self.data = dict(data)
            self.title_label.setText(data.get("title", ""))
            detail_rows = data.get("detail_rows")
            detail_rows = detail_rows if isinstance(detail_rows, list) else []
            clear_layout(self.detail_layout)
            if detail_rows:
                self.meta_label.setVisible(False)
                self.detail_box.setVisible(True)
                for row in detail_rows:
                    row = row if isinstance(row, dict) else {}
                    self.detail_layout.addWidget(make_label(
                        row.get("text", ""), 11,
                        detail_colors.get(row.get("state"), p["text_3"]),
                        wrap=True))
            else:
                self.meta_label.setText(data.get("detail", ""))
                self.meta_label.setStyleSheet(
                    "color:%s;background:transparent;"
                    % detail_colors.get(data.get("detail_kind"), p["text_3"]))
                self.meta_label.setVisible(bool(data.get("detail")))
                self.detail_box.setVisible(False)
            apply_badge(self.badge, data.get("badge", ""),
                        data.get("badge_kind", "muted"))
            action = data.get("action", "")
            self.action_button.setText(action)
            kind = data.get("action_kind", "ghost")
            if self.action_button.objectName() != kind:
                self.action_button.setObjectName(kind)
                style = self.action_button.style()
                style.unpolish(self.action_button)
                style.polish(self.action_button)
            self.action_button.setVisible(bool(action))
            self.action_button.setEnabled(bool(data.get("action_enabled", True)))
            self.action_button.setToolTip(data.get("action_tip", ""))
            install_action = str(data.get("install_action") or "")
            self.install_button.setText(install_action)
            self.install_button.setVisible(bool(install_action))
            self.install_button.setEnabled(
                bool(data.get("install_enabled", True)))
            self.install_button.setToolTip(data.get("install_tip", ""))
            progress = data.get("progress")
            if progress is None:
                self.progress.setVisible(False)
                self.progress_detail.setVisible(False)
            else:
                self.progress.setVisible(True)
                self.progress.setValue(progress)
                text = data.get("progress_detail", "")
                self.progress_detail.setText(text)
                self.progress_detail.setVisible(bool(text))

        def badge_text(self):
            return self.badge.text()

    # ------------------------------------------------------------------ 页面
    class WelcomePage(QtWidgets.QWidget):
        title = "欢迎使用视频信息提取台"
        subtitle = ("在本机完成视频下载、字幕转写、画面文字识别与 AI 总结"
                    "——本地优先，云端能力可选。")
        hint = "本地功能不需要任何账号或密钥。"

        def __init__(self, dialog):
            super().__init__()
            self.dialog = dialog
            layout = QtWidgets.QVBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(14)

            note = soft_card()
            note_layout = QtWidgets.QVBoxLayout(note)
            note_layout.setContentsMargins(16, 14, 16, 14)
            note_layout.setSpacing(10)
            note_layout.addWidget(make_label("隐私与版权说明", 12, p["text"],
                                             QtGui.QFont.Weight.DemiBold))
            note_layout.addWidget(make_label(COMPLIANCE_TEXT, 12, p["text_2"],
                                             wrap=True))
            layout.addWidget(note)

            layout.addSpacing(2)
            self.privacy_box = AckCheck(PRIVACY_ACK)
            self.copyright_box = AckCheck(COPYRIGHT_ACK)
            for box in (self.privacy_box, self.copyright_box):
                box.toggled.connect(self._sync)
                layout.addWidget(box)
            self.hint_label = make_label(
                "两项都勾选后才能继续；确认记录会写入本机设置，不会上传。",
                11, p["text_3"])
            layout.addWidget(self.hint_label)

            flow = soft_card()
            flow_layout = QtWidgets.QHBoxLayout(flow)
            flow_layout.setContentsMargins(16, 12, 16, 12)
            flow_layout.setSpacing(10)
            flow_layout.addWidget(self._flow_item(
                1, "导入视频", "链接 / 文件 / 抖音"), 1)
            flow_layout.addWidget(make_label("→", 12, p["text_3"]))
            flow_layout.addWidget(self._flow_item(
                2, "本机处理", "转写、OCR、说话人分离"), 1)
            flow_layout.addWidget(make_label("→", 12, p["text_3"]))
            flow_layout.addWidget(self._flow_item(
                3, "总结与导出", "可选 AI 总结与导出"), 1)
            layout.addWidget(flow)
            layout.addStretch(1)

        def _flow_item(self, index, name, detail):
            holder = QtWidgets.QWidget()
            row = QtWidgets.QHBoxLayout(holder)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(9)
            number = make_label(str(index), 11, p["accent_ink"],
                                QtGui.QFont.Weight.DemiBold)
            number.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            number.setFixedSize(20, 20)
            number.setStyleSheet(
                "color:%s;background:%s;border-radius:10px;"
                % (p["accent_ink"], p["accent_weak"]))
            row.addWidget(number, 0, QtCore.Qt.AlignmentFlag.AlignTop)
            box = QtWidgets.QVBoxLayout()
            box.setSpacing(1)
            box.addWidget(make_label(name, 12, p["text"],
                                     QtGui.QFont.Weight.DemiBold))
            box.addWidget(make_label(detail, 11, p["text_3"]))
            row.addLayout(box, 1)
            return holder

        def _sync(self, *_):
            self.dialog.controller.set_compliance(
                self.privacy_box.isChecked(), self.copyright_box.isChecked())
            self.dialog.update_primary_enabled()

        def is_complete(self):
            return self.dialog.controller.compliance_ready()

        def on_enter(self):
            controller = self.dialog.controller
            for box, value in ((self.privacy_box, controller.privacy_accepted),
                               (self.copyright_box, controller.copyright_accepted)):
                blocked = box.blockSignals(True)
                box.setChecked(bool(value))
                box.blockSignals(blocked)

    class ComponentsPage(QtWidgets.QWidget):
        title = "组件与下载"
        subtitle = ("本地模型按需下载，浏览器插件可复制到本机加载；"
                    "外部 CLI 可一键安装本软件支持版本，每项都可跳过。")
        hint = ("模型下载需要联网；插件随安装包提供；外部 CLI 由官方/社区维护，"
                "一键安装只写入受控目录、不改动你自行安装的副本，"
                "跳过不影响其它本地功能。")

        def __init__(self, dialog):
            super().__init__()
            self.dialog = dialog
            self.rows = []
            self.cli_rows = []
            layout = QtWidgets.QVBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(0)

            content = QtWidgets.QWidget()
            content.setAutoFillBackground(False)
            inner = QtWidgets.QVBoxLayout(content)
            inner.setContentsMargins(0, 0, 0, 0)
            inner.setSpacing(10)
            self.rows_layout = QtWidgets.QVBoxLayout()
            self.rows_layout.setSpacing(6)
            inner.addLayout(self.rows_layout)
            inner.addSpacing(2)

            self.skip_all_button = make_button(
                "link", "全部跳过，需要时再下载", height=28)
            self.skip_all_button.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Maximum,
                QtWidgets.QSizePolicy.Policy.Fixed)
            self.skip_all_button.clicked.connect(self._skip_all)
            inner.addWidget(self.skip_all_button, 0,
                            QtCore.Qt.AlignmentFlag.AlignLeft)
            inner.addSpacing(2)
            self.default_note = (
                "模型不随安装包分发；可现在下载，或首次转写时自动下载；"
                "下载后可断网使用。")
            self.note_label = spaced_label(
                self.default_note, 11, p["text_3"])
            inner.addWidget(self.note_label)
            inner.addSpacing(4)

            self.cli_header = make_label(
                "外部 CLI（官方/社区维护；可一键安装本软件支持版本）",
                12, p["text_2"], QtGui.QFont.Weight.DemiBold)
            inner.addWidget(self.cli_header)
            self.cli_rows_layout = QtWidgets.QVBoxLayout()
            self.cli_rows_layout.setSpacing(6)
            inner.addLayout(self.cli_rows_layout)
            inner.addStretch(1)
            self._content = content
            self._inner_layout = inner
            # 行加入布局后要等一次事件循环才能拿到真实换行高度。
            self._height_timer = QtCore.QTimer(self)
            self._height_timer.setSingleShot(True)
            self._height_timer.timeout.connect(self._sync_content_height)

            self.scroll = QtWidgets.QScrollArea()
            self.scroll.setObjectName("pageScroll")
            self.scroll.setWidgetResizable(True)
            self.scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
            self.scroll.setHorizontalScrollBarPolicy(
                QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.scroll.setStyleSheet(
                "QScrollArea{background:transparent;border:0;}")
            self.scroll.setAutoFillBackground(False)
            self.scroll.viewport().setAutoFillBackground(False)
            self.scroll.setWidget(content)
            layout.addWidget(self.scroll)

        def on_enter(self):
            self._set_note(self.default_note, p["text_3"])
            self.refresh()
            if self.dialog.controller.any_download_active():
                self.dialog.start_polling()

        def _set_note(self, text, color):
            apply_spaced_text(self.note_label, text)
            self.note_label.setStyleSheet(
                "color:%s;background:transparent;" % color)

        def refresh(self):
            self.dialog.controller.load_components()
            self.dialog.controller.load_cli_updates()
            self.render()
            if self.dialog.controller.any_download_active():
                self.dialog.start_polling()

        def render(self):
            clear_layout(self.rows_layout)
            self.rows = []
            for item in self.dialog.controller.component_items():
                row = ComponentRow(item, self._on_action)
                self.rows.append(row)
                self.rows_layout.addWidget(row)
            clear_layout(self.cli_rows_layout)
            self.cli_rows = []
            for item in self.dialog.controller.cli_component_items():
                row = ComponentRow(item, self._on_action)
                self.cli_rows.append(row)
                self.cli_rows_layout.addWidget(row)
            self._height_timer.start(0)

        def update_rows(self):
            items = self.dialog.controller.component_items()
            for row, item in zip(self.rows, items):
                row.update_data(item)
            cli_items = self.dialog.controller.cli_component_items()
            for row, item in zip(self.cli_rows, cli_items):
                row.update_data(item)
            self._height_timer.start(0)

        def _sync_content_height(self):
            """让内容最小高度匹配行高，6 行超出卡片时由滚动区承接。"""
            self._content.setMinimumHeight(0)
            self._inner_layout.activate()
            self._content.setMinimumHeight(
                self._inner_layout.sizeHint().height())

        def row_count(self):
            return len(self.rows)

        def cli_row_count(self):
            return len(self.cli_rows)

        def _on_action(self, data):
            action = data.get("action_id")
            if action == "download":
                self.dialog.controller.start_diarization_download()
                self.update_rows()
                if self.dialog.controller.download_active():
                    self.dialog.start_polling()
            elif action == "cancel":
                self.dialog.controller.cancel_download()
                self.update_rows()
            elif action == "local_download":
                self.dialog.controller.start_local_download()
                self.update_rows()
                if self.dialog.controller.local_download_active():
                    self.dialog.start_polling()
            elif action == "local_cancel":
                self.dialog.controller.cancel_local_download()
                self.update_rows()
            elif action == "recheck":
                self.refresh()
            elif action == "cli_refresh":
                self.dialog.controller.load_cli_updates()
                self.update_rows()
            elif action == "cli_install":
                platform = str(data.get("install_platform") or "")
                if platform:
                    self.dialog.controller.start_cli_install(platform)
                    self.update_rows()
                    if self.dialog.controller.any_cli_install_active():
                        self.dialog.start_polling()
            elif action == "install":
                result = self.dialog.controller.install_extension()
                self.update_rows()
                if result.get("installed"):
                    auto = result.get("auto") or {}
                    color = (p["accent_ink"]
                             if result.get("opened") and auto.get("attempted")
                             else p["warn"])
                    self._set_note(
                        self.dialog.controller.extension_hint_text(), color)
                else:
                    self._set_note(
                        result.get("error") or "安装浏览器插件失败，请重试。",
                        p["err"])

        def _skip_all(self):
            self.dialog.controller.skip_components()
            self.dialog.next()

    class PreferencesPage(QtWidgets.QWidget):
        title = "处理偏好"
        subtitle = "四项默认开关决定新任务做什么，随时可在设置页修改。"
        hint = "自动总结与画面语义会调用云端模型；其余开关在本机完成。"

        def __init__(self, dialog):
            super().__init__()
            self.dialog = dialog
            layout = QtWidgets.QVBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(12)

            card = soft_card()
            self.card = card
            card_layout = QtWidgets.QVBoxLayout(card)
            card_layout.setContentsMargins(CARD_PAD, CARD_PAD, CARD_PAD, CARD_PAD)
            card_layout.setSpacing(0)

            engine_row = QtWidgets.QWidget()
            engine_layout = QtWidgets.QHBoxLayout(engine_row)
            engine_layout.setContentsMargins(0, 4, 0, 10)
            engine_layout.setSpacing(12)
            engine_info = QtWidgets.QVBoxLayout()
            engine_info.setSpacing(2)
            engine_info.addWidget(make_label("转写引擎", 13, p["text"],
                                             QtGui.QFont.Weight.DemiBold))
            engine_info.addWidget(make_label(
                "本地逐段上屏；云端失败自动回退本地。", 11, p["text_3"]))
            engine_layout.addLayout(engine_info, 1)
            self.engine_combo = Select(
                [("本地字幕转写 · large-v3-turbo", "local"),
                 ("云端字幕转写 · 豆包", "doubao")], width=324)
            self.engine_combo.currentIndexChanged.connect(self._engine_changed)
            engine_layout.addWidget(self.engine_combo, 0,
                                    QtCore.Qt.AlignmentFlag.AlignVCenter)
            card_layout.addWidget(engine_row)
            card_layout.addWidget(hline())

            self.summary_switch = self._add_switch(
                card_layout, "任务完成后自动 AI 总结",
                "使用云端大模型，可能产生费用。", p["warn"],
                "auto_summarize_enabled")
            card_layout.addWidget(hline())
            self.diarization_switch = self._add_switch(
                card_layout, "说话人分离",
                "需要说话人分离模型；分离在本机完成。", p["text_3"],
                "diarization_enabled")
            card_layout.addWidget(hline())
            self.ocr_switch = self._add_switch(
                card_layout, "画面文字识别（OCR）",
                "本地 RapidOCR 模型，无需联网。", p["text_3"],
                "ocr_enabled")
            card_layout.addWidget(hline())
            self.vision_switch = self._add_switch(
                card_layout, "画面语义理解",
                "按抽帧调用云端视觉模型，可能产生费用；需在云服务页配置视觉模型密钥。",
                p["warn"], "vision_enabled")
            card_layout.addWidget(hline())

            summary_row = QtWidgets.QWidget()
            summary_layout = QtWidgets.QHBoxLayout(summary_row)
            summary_layout.setContentsMargins(0, 10, 0, 2)
            summary_layout.setSpacing(8)
            self.chips_layout = summary_layout
            summary_layout.addWidget(make_label("导入时默认执行", 12, p["text_2"]))
            summary_layout.addStretch(1)
            card_layout.addWidget(summary_row)
            layout.addWidget(card)
            layout.addSpacing(2)
            layout.addWidget(spaced_label(
                "这里设置的是新任务的默认值；导入时仍可逐项调整。",
                11, p["text_3"]))
            layout.addStretch(1)

        def _add_switch(self, parent_layout, title, note, note_color, key):
            holder = QtWidgets.QWidget()
            row = QtWidgets.QHBoxLayout(holder)
            row.setContentsMargins(0, 8, 0, 8)
            row.setSpacing(12)
            info = QtWidgets.QVBoxLayout()
            info.setSpacing(2)
            info.addWidget(make_label(title, 13, p["text"]))
            info.addWidget(make_label(note, 11, note_color, wrap=True))
            row.addLayout(info, 1)
            switch = ToggleSwitch()
            switch.toggled.connect(
                lambda value, name=key: self._changed(name, value))
            row.addWidget(switch, 0, QtCore.Qt.AlignmentFlag.AlignVCenter)
            parent_layout.addWidget(holder)
            return switch

        def _engine_changed(self, _index):
            self.dialog.controller.set_preference(
                "asr_backend", self.engine_combo.currentData())
            self._render_chips()

        def _changed(self, key, value):
            self.dialog.controller.set_preference(key, bool(value))
            self._render_chips()

        def _render_chips(self):
            controller = self.dialog.controller
            while self.chips_layout.count() > 2:
                item = self.chips_layout.takeAt(2)
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()
            labels = ["字幕转写"]
            if controller.preference_value("ocr_enabled"):
                labels.append("画面文字识别")
            if controller.preference_value("vision_enabled"):
                labels.append("画面语义")
            if controller.preference_value("diarization_enabled"):
                labels.append("说话人分离")
            for text in labels:
                self.chips_layout.addWidget(make_badge(text, "info"))

        def on_enter(self):
            controller = self.dialog.controller
            self.engine_combo.blockSignals(True)
            self.engine_combo.setCurrentIndex(
                1 if controller.preference_value("asr_backend") == "doubao" else 0)
            self.engine_combo.blockSignals(False)
            for switch, key in ((self.summary_switch, "auto_summarize_enabled"),
                                (self.diarization_switch, "diarization_enabled"),
                                (self.ocr_switch, "ocr_enabled"),
                                (self.vision_switch, "vision_enabled")):
                switch.setOn(bool(controller.preference_value(key)), emit=False)
            self._render_chips()

    class CloudPage(QtWidgets.QWidget):
        title = "云服务（可选）"
        subtitle = "四项云端能力都是可选的付费能力，不配置也能完整使用本地功能。"
        hint = "密钥只保存在本机；填写后点「下一步」即保存，留空表示不修改。"

        def __init__(self, dialog):
            super().__init__()
            self.dialog = dialog
            self.cards = []
            self.group_widgets = {}
            layout = QtWidgets.QVBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(8)
            self.scroll = QtWidgets.QScrollArea()
            self.scroll.setObjectName("pageScroll")
            self.scroll.setWidgetResizable(True)
            inner = QtWidgets.QWidget()
            body = QtWidgets.QVBoxLayout(inner)
            body.setContentsMargins(0, 0, 4, 0)
            body.setSpacing(10)
            for group in CLOUD_GROUPS:
                card = self._build_group(group)
                self.cards.append(card)
                body.addWidget(card)
            body.addStretch(1)
            self.scroll.setWidget(inner)
            layout.addWidget(self.scroll, 1)

            self.note_label = spaced_label(
                "获取模型列表与测试连接都会访问对应服务商，可能产生少量费用。"
                "教程按钮用系统浏览器打开本地图文步骤。", 11, p["text_3"])
            layout.addWidget(self.note_label)

        @staticmethod
        def _input(placeholder, password=False):
            edit = QtWidgets.QLineEdit()
            edit.setFont(ui_font(12))
            edit.setFixedHeight(34)
            edit.setPlaceholderText(placeholder)
            if password:
                edit.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
            return edit

        @staticmethod
        def _model_combo():
            combo = Select([], width=460)
            combo.setEditable(True)
            combo.setFixedHeight(34)
            combo.setFont(ui_font(12))
            return combo

        def _card_header(self, group):
            top = QtWidgets.QHBoxLayout()
            top.setSpacing(ACTION_GAP)
            top.addWidget(make_label(CLOUD_GROUP_TITLES[group], 13, p["text"],
                                     QtGui.QFont.Weight.DemiBold), 1)
            actions = QtWidgets.QHBoxLayout()
            actions.setSpacing(ACTION_GAP)
            badge = make_badge("未配置", "muted")
            tutorial = make_button("link", "教程", height=CONTROL_HEIGHT)
            actions.addWidget(badge, 0,
                              QtCore.Qt.AlignmentFlag.AlignVCenter)
            actions.addWidget(tutorial, 0,
                              QtCore.Qt.AlignmentFlag.AlignVCenter)
            top.addLayout(actions, 0)
            tutorial.clicked.connect(
                lambda _checked=False, name=group:
                self._open_tutorial(name))
            return top, badge, tutorial

        @staticmethod
        def _action_row(layout, button):
            """操作按钮组：右对齐、同组行内排列，间距与卡片上下留白一致。"""
            row = QtWidgets.QHBoxLayout()
            row.setSpacing(ACTION_GAP)
            row.addStretch(1)
            row.addWidget(button, 0,
                          QtCore.Qt.AlignmentFlag.AlignVCenter)
            layout.addLayout(row)
            return row

        def _add_field(self, layout, label, widget):
            row = QtWidgets.QHBoxLayout()
            row.setSpacing(8)
            text = make_label(label, 11, p["text_2"])
            text.setFixedWidth(76)
            row.addWidget(text, 0)
            row.addWidget(widget, 1)
            layout.addLayout(row)

        def _build_group(self, group):
            card = soft_card()
            layout = QtWidgets.QVBoxLayout(card)
            layout.setContentsMargins(CARD_PAD, CARD_PAD, CARD_PAD, CARD_PAD)
            layout.setSpacing(ACTION_GAP)
            top, badge, tutorial = self._card_header(group)
            layout.addLayout(top)
            widgets = {"badge": badge, "tutorial": tutorial}

            key = self._input("已保存的密钥不会回显；留空表示不修改", password=True)
            widgets["key"] = key
            if key.text() == "":
                key.editingFinished.connect(
                    lambda name=group, field=key:
                    self._key_changed(name, field))

            if group == "summary":
                provider = Select(
                    [(item["label"], item["key"])
                     for item in self.dialog.controller.cloud_provider_options(
                         group)], width=460)
                provider.currentIndexChanged.connect(
                    lambda _index, name=group, field=provider:
                    self._provider_changed(name, field))
                self._add_field(layout, "服务商", provider)
                base = self._input("https://api.deepseek.com/v1")
                base.editingFinished.connect(
                    lambda name=group, field=base:
                    self._field_changed(name, "api_base", field))
                self._add_field(layout, "API 地址", base)
                model = self._model_combo()
                model.currentTextChanged.connect(
                    lambda value, name=group:
                    self.dialog.controller.select_cloud_model(name, value))
                self._add_field(layout, "模型", model)
                fetch = make_button("ghost", "获取模型列表",
                                    height=CONTROL_HEIGHT)
                fetch.clicked.connect(
                    lambda _checked=False, name=group:
                    self._fetch_models(name))
                widgets.update(provider=provider, api_base=base, model=model,
                               fetch=fetch,
                               fetch_row=self._action_row(layout, fetch))
            elif group == "asr":
                resource = self._input("volc.seedasr.auc")
                resource.editingFinished.connect(
                    lambda name=group, field=resource:
                    self._asr_resource_changed(name, field))
                self._add_field(layout, "资源 ID", resource)
                widgets["resource"] = resource
            elif group == "vision":
                provider = Select(
                    [(item["label"], item["key"])
                     for item in self.dialog.controller.cloud_provider_options(
                         group)], width=460)
                provider.currentIndexChanged.connect(
                    lambda _index, name=group, field=provider:
                    self._provider_changed(name, field))
                self._add_field(layout, "服务商", provider)
                base = self._input("https://dashscope.aliyuncs.com/compatible-mode/v1")
                base.editingFinished.connect(
                    lambda name=group, field=base:
                    self._field_changed(name, "api_base", field))
                self._add_field(layout, "API 地址", base)
                model = self._model_combo()
                model.currentTextChanged.connect(
                    lambda value, name=group:
                    self.dialog.controller.select_cloud_model(name, value))
                self._add_field(layout, "视觉模型", model)
                fetch = make_button("ghost", "获取模型列表",
                                    height=CONTROL_HEIGHT)
                fetch.clicked.connect(
                    lambda _checked=False, name=group:
                    self._fetch_models(name))
                widgets.update(provider=provider, api_base=base, model=model,
                               fetch=fetch,
                               fetch_row=self._action_row(layout, fetch))

            self._add_field(layout, "API Key", key)
            warning = make_label("", 11, p["warn"], wrap=True)
            warning.setVisible(False)
            layout.addWidget(warning)
            widgets["warning"] = warning
            self.group_widgets[group] = widgets
            return card

        def _provider_changed(self, group, combo):
            controller = self.dialog.controller
            controller.set_cloud_field(group, "provider", combo.currentData())
            self._refresh_group(group)

        def _field_changed(self, group, field, edit):
            self.dialog.controller.set_cloud_field(group, field, edit.text())
            self._refresh_group(group)

        def _key_changed(self, group, edit):
            if self.dialog.controller.set_cloud_key(group, edit.text()):
                edit.clear()
            self._refresh_group(group)

        def _asr_resource_changed(self, group, edit):
            self.dialog.controller.set_cloud_field(
                group, "resource_id", edit.text())
            self._refresh_group(group)

        def _fetch_models(self, group):
            controller = self.dialog.controller
            ok = controller.fetch_cloud_models(group)
            self._refresh_group(group)
            if ok:
                selected = controller.cloud_draft(group).get("model", "")
                self.note_label.setText(
                    "已获取模型列表并选中 %s；不匹配视觉标记的模型仍可选，但会提示确认。"
                    % (selected or "首个模型"))
            else:
                self.note_label.setText(
                    "获取模型列表失败：%s" % controller.cloud_model_error(group))

        def _open_tutorial(self, group):
            opened, url, error = self.dialog.controller.open_tutorial(group)
            self.note_label.setText(
                "已用系统浏览器打开教程 %s" % url if opened
                else (error or "未能打开教程页"))

        def on_enter(self):
            self.render()

        def render(self):
            for group in CLOUD_GROUPS:
                self._refresh_group(group)

        def _refresh_group(self, group):
            controller = self.dialog.controller
            widgets = self.group_widgets.get(group) or {}
            draft = controller.cloud_draft(group)

            provider = widgets.get("provider")
            if provider is not None:
                provider.blockSignals(True)
                current = draft.get("provider")
                index = provider.findData(current)
                if index < 0 and current:
                    provider.addItem("当前：%s" % current, current)
                    index = provider.findData(current)
                provider.setCurrentIndex(index if index >= 0 else 0)
                provider.blockSignals(False)

            base = widgets.get("api_base")
            if base is not None and not base.hasFocus():
                base.setText(draft.get("api_base", ""))

            model = widgets.get("model")
            options = controller.cloud_model_options(group)
            if model is not None and (options or not model.hasFocus()):
                model.blockSignals(True)
                model.clear()
                current_model = draft.get("model", "")
                if current_model and current_model not in options:
                    options = [current_model] + options
                model.addItems(options)
                if current_model:
                    model.setCurrentText(current_model)
                model.blockSignals(False)

            key = widgets.get("key")
            if key is not None and not key.hasFocus():
                key.clear()

            resource = widgets.get("resource")
            if resource is not None and not resource.hasFocus():
                resource.setText(draft.get("resource_id", ""))

            warning = widgets.get("warning")
            if warning is not None:
                text = controller.cloud_warning(group)
                if group == "vision" and not text:
                    text = controller.cloud_model_error(group)
                elif group in ("summary", "vision"):
                    text = text or controller.cloud_model_error(group)
                warning.setText(text)
                warning.setVisible(bool(text))

            badge = widgets.get("badge")
            if badge is not None:
                configured = None
                for item in controller.cloud_items():
                    if item["key"] == CLOUD_KEY_SETTINGS[group] + "_set":
                        configured = item["configured"]
                        break
                text = ("未知" if configured is None
                        else ("已配置" if configured else "未配置"))
                apply_badge(badge, text,
                            "muted" if configured is None
                            else ("ok" if configured else "warn"))

        def card_count(self):
            return len(self.cards)

    class FinishPage(QtWidgets.QWidget):
        title = "完成"
        subtitle = "确认本次选择，完成设置后即可打开主界面导入第一个视频。"
        hint = "所有选项都能在设置页重新调整。"

        def __init__(self, dialog):
            super().__init__()
            self.dialog = dialog
            layout = QtWidgets.QVBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(8)
            self.body_layout = QtWidgets.QVBoxLayout()
            self.body_layout.setSpacing(6)
            layout.addLayout(self.body_layout)
            layout.addSpacing(4)
            self.status_label = make_label("", 12, p["text_2"], wrap=True)
            self.status_label.setTextFormat(
                QtCore.Qt.TextFormat.RichText)
            layout.addWidget(self.status_label)
            layout.addSpacing(4)
            self.retry_button = make_button("ghost", "重试", height=32, width=88)
            self.retry_button.setVisible(False)
            self.retry_button.clicked.connect(self.dialog.finish)
            layout.addWidget(self.retry_button, 0,
                             QtCore.Qt.AlignmentFlag.AlignLeft)
            layout.addStretch(1)

        def on_enter(self):
            self.set_status("", "body")
            self.retry_button.setVisible(False)
            self.render_summary()
            self.hint = ("云服务已配置 %d / 4（可选）· 随时可在设置页修改。"
                         % self.dialog.controller.cloud_configured_count())

        def _section(self, text):
            holder = QtWidgets.QWidget()
            row = QtWidgets.QHBoxLayout(holder)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            bar = QtWidgets.QWidget()
            bar.setFixedSize(3, 12)
            bar.setStyleSheet("background:%s;border-radius:2px;" % p["accent"])
            row.addWidget(bar, 0, QtCore.Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(make_label(text, 12, p["text_2"],
                                     QtGui.QFont.Weight.DemiBold))
            row.addStretch(1)
            return holder

        def _card(self):
            card = soft_card()
            layout = QtWidgets.QVBoxLayout(card)
            layout.setContentsMargins(14, 6, 14, 6)
            layout.setSpacing(0)
            return card

        def _row(self, layout, name, value=None, chip=None, chip_kind="ok",
                 last=False):
            holder = QtWidgets.QWidget()
            row = QtWidgets.QHBoxLayout(holder)
            row.setContentsMargins(0, 6, 0, 6)
            row.setSpacing(8)
            row.addWidget(make_label(name, 12, p["text_2"]), 1)
            if chip:
                row.addWidget(make_badge(chip, chip_kind))
            if value:
                row.addWidget(make_label(value, 12, p["text"],
                                         QtGui.QFont.Weight.Medium))
            layout.addWidget(holder)
            if not last:
                layout.addWidget(hline())

        def render_summary(self):
            clear_layout(self.body_layout)
            controller = self.dialog.controller

            components = controller.component_items()
            by_key = {item["key"]: item for item in components}
            whisper_ready = by_key["whisper"]["badge"] == "已就绪"
            diar_ready = by_key["diarization"]["badge"] == "已就绪"
            downloaded = int(whisper_ready) + int(diar_ready)
            component_badges = (by_key["whisper"]["badge"],
                                by_key["diarization"]["badge"])
            downloading = sum(
                1 for badge in component_badges
                if badge.startswith("下载中") or badge.startswith("正在取消"))
            skipped = max(0, 2 - downloaded - downloading)
            section = "组件 · 已下载 %d / 跳过 %d" % (downloaded, skipped)
            if downloading:
                section += " / 下载中 %d" % downloading
            self.body_layout.addWidget(self._section(section))
            card = self._card()
            layout = card.layout()
            self._row(layout, "本地转写模型", chip=by_key["whisper"]["badge"],
                      chip_kind=by_key["whisper"]["badge_kind"])
            self._row(layout, "说话人分离模型",
                      chip=by_key["diarization"]["badge"],
                      chip_kind=by_key["diarization"]["badge_kind"])
            plugin_state = controller.extension_status()
            plugin_chip, plugin_kind = {
                "installed": ("已安装", "ok"),
                "skipped": ("已跳过", "muted"),
                "missing": ("未安装", "warn"),
            }[plugin_state]
            self._row(layout, "浏览器插件", chip=plugin_chip,
                      chip_kind=plugin_kind)
            self._row(layout, "运行环境", chip=by_key["environment"]["badge"],
                      chip_kind=by_key["environment"]["badge_kind"], last=True)
            self.body_layout.addWidget(card)

            self.body_layout.addSpacing(4)
            section = "处理偏好" + (" · 已跳过" if controller.preferences_skipped else "")
            self.body_layout.addWidget(self._section(section))
            prefs = self._card()
            pref_layout = prefs.layout()
            rows = controller.preference_items()
            for index, item in enumerate(rows):
                self._row(pref_layout, item["label"], value=item["value"],
                          last=index == len(rows) - 1)
            self.body_layout.addWidget(prefs)

        def set_status(self, text, role="body"):
            colors = {"body": p["text_2"], "ok": p["ok"], "err": p["err"],
                      "warn": p["warn"]}
            self.status_label.setStyleSheet(
                "color:%s;background:transparent;" % colors.get(role, p["text_2"]))
            apply_spaced_text(self.status_label, text)

    # ------------------------------------------------------------------ 对话框
    class SetupDialog(QtWidgets.QDialog):
        def __init__(self):
            qt_parent = parent if isinstance(parent, QtWidgets.QWidget) else None
            super().__init__(qt_parent)
            self.controller = controller
            self.setObjectName("setupDialog")
            self.setWindowTitle(WINDOW_TITLE)
            if qt_parent is not None:
                self.setWindowModality(
                    QtCore.Qt.WindowModality.WindowModal)
            elif parent is not None:
                # 启动窗是 Win32 句柄而非 QWidget：无法挂父子，退化为应用级模态。
                self.setWindowModality(
                    QtCore.Qt.WindowModality.ApplicationModal)
            self.setWindowFlag(
                QtCore.Qt.WindowType.WindowContextHelpButtonHint, False)
            icon = _icon_path()
            if os.path.isfile(icon):
                self.setWindowIcon(QtGui.QIcon(icon))
            self.setFixedSize(880, 620)
            self.setStyleSheet(_stylesheet(p))
            self.setPalette(_palette(p))
            self.setFont(ui_font(12))

            root = QtWidgets.QVBoxLayout(self)
            root.setContentsMargins(0, 0, 0, 0)
            root.setSpacing(0)
            self.top_bar = TopBar()
            root.addWidget(self.top_bar)

            body = QtWidgets.QWidget()
            body.setObjectName("wizardBody")
            body_row = QtWidgets.QHBoxLayout(body)
            body_row.setContentsMargins(16, 16, 16, 16)
            body_row.setSpacing(16)
            self.nav = StepNav()
            body_row.addWidget(self.nav)
            body_row.addWidget(self._build_card(), 1)
            root.addWidget(body, 1)

            self._poll_timer = QtCore.QTimer(self)
            self._poll_timer.setInterval(600)
            self._poll_timer.timeout.connect(self._poll_download)

            self.pages = [WelcomePage(self), ComponentsPage(self),
                          PreferencesPage(self), CloudPage(self), FinishPage(self)]
            self.stack.setObjectName("wizardStack")
            for page in self.pages:
                page.setObjectName("wizardPage")
                page.setAutoFillBackground(False)
                self.stack.addWidget(page)
            self._apply_palette()
            self.go_to(STEP_WELCOME)

        def _apply_palette(self):
            """把令牌调色板下发到每个子控件。

            QWidget 的调色板从应用默认值解析，不会自动跟随父窗口的 setPalette；
            系统深色模式下 QScrollArea 视口等控件仍会用黑色 Base，因此显式覆盖。
            所有颜色仍由样式表按令牌绘制，这里只保证原生/未覆盖部分一致。
            """
            palette = _palette(p)
            self.setPalette(palette)
            for child in self.findChildren(QtWidgets.QWidget):
                child.setPalette(palette)

        def showEvent(self, event):
            # show()/exec() 会按应用调色板重新抛光子控件，把显式调色板冲掉；
            # 显示后再下发一次，保证系统深色模式下也不会出现黑底。
            super().showEvent(event)
            self._apply_palette()

        # ---------------------------------------------------------- 卡片骨架
        def _build_card(self):
            card = QtWidgets.QFrame()
            card.setObjectName("card")
            layout = QtWidgets.QVBoxLayout(card)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(0)

            head = QtWidgets.QWidget()
            head_layout = QtWidgets.QVBoxLayout(head)
            head_layout.setContentsMargins(24, 20, 24, 0)
            head_layout.setSpacing(5)
            self.title_label = make_label("", 18, p["text"],
                                          QtGui.QFont.Weight.DemiBold)
            self.subtitle_label = make_label("", 12, p["text_2"], wrap=True)
            head_layout.addWidget(self.title_label)
            head_layout.addWidget(self.subtitle_label)
            layout.addWidget(head)

            body = QtWidgets.QWidget()
            body.setObjectName("cardBody")
            body_layout = QtWidgets.QVBoxLayout(body)
            body_layout.setContentsMargins(24, 16, 24, 16)
            self.stack = QtWidgets.QStackedWidget()
            body_layout.addWidget(self.stack)
            layout.addWidget(body, 1)

            layout.addWidget(hline())

            foot = QtWidgets.QWidget()
            foot.setObjectName("wizardFooter")
            foot.setFixedHeight(64)
            foot_layout = QtWidgets.QHBoxLayout(foot)
            foot_layout.setContentsMargins(24, 0, 24, 0)
            foot_layout.setSpacing(8)
            self.footer_hint = spaced_label("", 11, p["text_3"])
            foot_layout.addWidget(self.footer_hint, 1)
            foot_layout.addSpacing(HINT_GAP_BUTTONS)
            self.back_button = make_button("ghost", "上一步")
            self.skip_button = make_button("ghost", "跳过")
            self.primary_button = make_button("primary", "下一步")
            for button in (self.back_button, self.skip_button,
                           self.primary_button):
                foot_layout.addWidget(button)
            layout.addWidget(foot)

            self.back_button.clicked.connect(self._back_clicked)
            self.skip_button.clicked.connect(self._skip_clicked)
            self.primary_button.clicked.connect(self._primary_clicked)
            return card

        # ---------------------------------------------------------- 导航
        def pageIds(self):
            return list(range(STEP_COUNT))

        def page(self, index):
            return self.pages[index]

        def currentId(self):
            return self.stack.currentIndex()

        def currentPage(self):
            return self.pages[self.stack.currentIndex()]

        def page_title(self, index):
            return self.pages[index].title

        def go_to(self, index):
            if index < 0 or index >= STEP_COUNT:
                return
            if index == self.currentId():
                self._apply_page(index)
                return
            current = self.currentPage()
            leave = getattr(current, "on_leave", None)
            if callable(leave):
                leave()
            self.stack.setCurrentIndex(index)
            self._apply_page(index)

        def _apply_page(self, index):
            page = self.pages[index]
            self.nav.set_step(index)
            self.top_bar.set_step(index)
            # 先渲染文案与页脚，再执行 on_enter 里的阻塞检测：
            # 检测期间界面至少是正确页面的骨架，不会顶着上一页的标题。
            self._render_page_texts(page)
            self._configure_footer(index)
            self.update_primary_enabled()
            enter = getattr(page, "on_enter", None)
            if callable(enter):
                enter()
            # on_enter 可能改写文案：完成页会把云服务计数写进页脚提示。
            self._render_page_texts(page)
            self.update_primary_enabled()

        def _render_page_texts(self, page):
            self.title_label.setText(page.title)
            self.subtitle_label.setText(page.subtitle)
            apply_spaced_text(self.footer_hint, page.hint)

        def _configure_footer(self, index):
            if index == STEP_WELCOME:
                back_text, skip_text, primary_text = "退出向导", None, "同意并继续"
            elif index == STEP_COMPONENTS:
                back_text, skip_text, primary_text = "上一步", None, "下一步"
            elif index == STEP_PREFERENCES:
                back_text = "上一步"
                skip_text = "跳过，使用默认设置"
                primary_text = "下一步"
            elif index == STEP_CLOUD:
                back_text, skip_text, primary_text = "上一步", "跳过", "下一步"
            else:
                back_text, skip_text, primary_text = "上一步", None, "完成设置，打开主界面"
            self.back_button.setText(back_text)
            self.back_button.setVisible(True)
            self.skip_button.setVisible(skip_text is not None)
            if skip_text is not None:
                self.skip_button.setText(skip_text)
            self.primary_button.setText(primary_text)

        def update_primary_enabled(self):
            if self.currentId() == STEP_WELCOME:
                self.primary_button.setEnabled(
                    self.controller.compliance_ready())
            else:
                self.primary_button.setEnabled(True)

        def next(self):
            step = self.currentId()
            if step == STEP_FINISH:
                self.finish()
                return
            if not self.controller.can_leave_step(step):
                return
            self.go_to(step + 1)

        def _back_clicked(self):
            step = self.currentId()
            if step == STEP_WELCOME:
                self.reject()
                return
            self.go_to(step - 1)

        def _skip_clicked(self):
            step = self.currentId()
            if step == STEP_PREFERENCES:
                self.controller.skip_preferences()
                self.go_to(step + 1)
            elif step == STEP_CLOUD:
                self.controller.skip_cloud()
                self.go_to(step + 1)

        def _primary_clicked(self):
            if self.currentId() == STEP_FINISH:
                self.finish()
            else:
                self.next()

        # ---------------------------------------------------------- 下载轮询
        def start_polling(self):
            if not self._poll_timer.isActive():
                self._poll_timer.start()

        def _stop_polling(self):
            self._poll_timer.stop()

        def _poll_download(self):
            if not self.controller.any_download_active():
                self._poll_timer.stop()
                return
            if self.controller.download_active():
                self.controller.poll_download()
            if self.controller.local_download_active():
                self.controller.poll_local_download()
            for meta in EXTERNAL_CLIS:
                if self.controller.cli_install_active(meta["key"]):
                    self.controller.poll_cli_install(meta["key"])
            page = self.pages[STEP_COMPONENTS]
            page.update_rows()
            if not self.controller.any_download_active():
                self._poll_timer.stop()

        # ---------------------------------------------------------- 完成 / 关闭
        def finish(self):
            page = self.pages[STEP_FINISH]
            page.set_status("正在保存设置…", "body")
            self.primary_button.setEnabled(False)
            app = QtWidgets.QApplication.instance()
            if app is not None:
                app.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
            try:
                ok = self.controller.complete()
            finally:
                if app is not None:
                    app.restoreOverrideCursor()
                self.primary_button.setEnabled(True)
            if ok:
                page.set_status("设置完成，即将打开主界面。", "ok")
                page.retry_button.setVisible(False)
                self.accept()
            else:
                page.set_status(
                    "设置未能保存：%s" % (self.controller.last_error or "未知错误"),
                    "err")
                page.retry_button.setVisible(True)

        def accept(self):
            if not self.controller.completed:
                return
            self._stop_polling()
            super().accept()

        def reject(self):
            self._stop_polling()
            self.controller.cancel()
            super().reject()

        def closeEvent(self, event):
            self.reject()
            event.accept()

        def paintEvent(self, _event):
            """窗底：设计令牌底色 + 两处低透明光斑（与 web 背景同一套色）。"""
            painter = QtGui.QPainter(self)
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            painter.fillRect(self.rect(), QtGui.QColor(p["bg"]))
            alpha_a, alpha_b = (34, 26) if dark else (48, 38)
            blob = QtGui.QRadialGradient(QtCore.QPointF(110, 40), 460)
            blob.setColorAt(0.0, QtGui.QColor(96, 140, 255, alpha_a))
            blob.setColorAt(1.0, QtGui.QColor(96, 140, 255, 0))
            painter.fillRect(self.rect(), blob)
            blob2 = QtGui.QRadialGradient(QtCore.QPointF(830, 600), 430)
            blob2.setColorAt(0.0, QtGui.QColor(255, 150, 190, alpha_b))
            blob2.setColorAt(1.0, QtGui.QColor(255, 150, 190, 0))
            painter.fillRect(self.rect(), blob2)

    return SetupDialog()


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
