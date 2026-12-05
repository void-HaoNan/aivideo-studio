# -*- coding: utf-8 -*-
"""商业桌面端统一启动器：本机 FastAPI + 可选 WebView2 窗口。

启动链路与 ``run_server.py`` 保持同一契约：

- 只绑定 ``127.0.0.1``，端口从 8000 起在 8000–8020 内顺延；
- 单实例锁（``runtime_paths.SingleInstanceLock``）防止双开写坏 SQLite；
- ``DATA_DIR/logs/app.log`` 5MB × 5 轮转日志；
- 冻结包内的 ``--internal-worker douyin_grab|diarize_cli`` 由 exe 自身转发；
- 窗口关闭 / Ctrl+C 时先标记进程关闭（全局 SSE 收到 ``app_shutdown``）并留
  0.3 秒广播窗口，再停 uvicorn、调用 ``worker.shutdown()`` 清理任务线程与其
  派生的 ffmpeg / yt-dlp / 浏览器子进程树，最后删除本进程的 runtime.json 并
  释放单实例锁；uvicorn 线程未在超时内退出时保留 runtime.json 与锁，避免旧服务
  仍占端口时被第二个实例顶开。

首次启动在服务就绪后读取同进程设置：``setup_completed`` 或两项合规声明未齐时
不自动打开主界面，改由 ``desktop_shell`` 在主线程运行打包向导；托盘期间还会
消费 ``DATA_DIR/wizard-request`` 请求重开向导。

窗口策略：正式形态使用系统默认浏览器（``auto``/``browser`` 在启动路径中都
落到浏览器）；只有显式 ``--window webview``（``--webview`` 为别名）才尝试
``pywebview``/WebView2，未安装时该显式模式直接报错，不静默降级。每个
``DesktopApp`` 服务生命周期最多自动打开一次界面；二次启动只提示已有地址，
用户主动重开走 ``open_existing_ui()``。``--no-browser`` 只起服务，便于
无人值守/排障。

WebView2 窗口通过 ``js_api`` 注入原生文件选择桥接，可直接返回本机音视频绝对
路径；系统浏览器没有该桥接（``window.pywebview`` 不存在），前端应改用
``UPLOAD_FALLBACK_ENDPOINT``（``/api/uploads``）上传字节流。
"""
import argparse
import importlib
import importlib.util
import json
import logging
import os
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser

_HERE = os.path.dirname(os.path.abspath(__file__))
if getattr(sys, "frozen", False):
    ROOT = os.path.abspath(getattr(sys, "_MEIPASS", "") or _HERE)
else:
    ROOT = os.path.dirname(_HERE)

for _path in (ROOT, os.path.join(ROOT, "app")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import runtime_paths

HOST = "127.0.0.1"                  # 安全边界：绝不监听通配地址
DEFAULT_PORT = 8000
LAST_PORT = 8020
APP_TARGET = "app.main:app"
VERSION = "2.0.0"
APP_TITLE = "视频信息提取台"
WINDOW_SIZE = (1440, 900)
WINDOW_MIN_SIZE = (960, 640)
HEALTH_PATH = "/healthz"
SERVICE_ID = "video-asr"
BUNDLED_TOOLS = ("ffmpeg", "ffprobe", "yt-dlp")
SELF_CHECK_MODULES = ("av", "faster_whisper", "onnxruntime",
                      "rapidocr_onnxruntime")
LOGGER = logging.getLogger("aivideo.launcher")
STOP_PATH_HINT = (
    "官方停止路径：开始菜单「视频信息提取台 停止服务」，"
    "或运行 AIVideoStudio.exe --stop。")
PROCESS_START = time.perf_counter()
LOCK_WAIT_SECONDS = 5.0             # 锁竞争时等待已有实例就绪的上限
LOCK_POLL_INTERVAL = 0.1            # 轮询 runtime.json / /healthz 的间隔
GRACEFUL_SHUTDOWN_SECONDS = 3       # SSE 长连接不得拖住 uvicorn 关闭
FORCE_EXIT_JOIN_SECONDS = 1.0       # should_exit 超时后 force_exit 的短暂等待
CLOSING_BROADCAST_SECONDS = 0.3     # 标记关闭后留给 SSE 广播的时间窗
WIZARD_REQUEST_FILENAME = "wizard-request"
APP_TOKEN_FILENAME = "app_token"
APP_TOKEN_ENV = "AIVIDEO_APP_TOKEN"

# WebView2 窗口内由启动器注入 window.pywebview.api；系统浏览器没有该桥接，
# 前端应回退到这个本机上传接口。
UPLOAD_FALLBACK_ENDPOINT = "/api/uploads"
VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".ts", ".m2ts", ".mts",
    ".wmv", ".m4v", ".3gp", ".mpg", ".mpeg", ".vob", ".rmvb", ".rm",
}
AUDIO_EXTENSIONS = {
    ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".amr",
    ".mka", ".ac3", ".wv",
}
MEDIA_EXTENSIONS = VIDEO_EXTENSIONS | AUDIO_EXTENSIONS
MEDIA_FILE_TYPES = (
    "音视频文件 (" + ";".join("*" + ext for ext in sorted(MEDIA_EXTENSIONS)) + ")",
    "所有文件 (*.*)",
)


def _is_media_path(path):
    try:
        return os.path.splitext(os.fspath(path))[1].lower() in MEDIA_EXTENSIONS
    except (TypeError, ValueError):
        return False


def _selected_media_paths(selected):
    """把 pywebview 对话框返回值规范成去重后的音视频绝对路径列表。"""
    if selected is None:
        return []
    if isinstance(selected, (str, os.PathLike)):
        selected = [selected]
    try:
        items = list(selected)
    except TypeError:
        return []
    paths = []
    seen = set()
    for item in items:
        try:
            path = os.path.abspath(os.fspath(item))
        except (TypeError, ValueError):
            continue
        if not isinstance(path, str) or path in seen:
            continue
        if os.path.isfile(path) and _is_media_path(path):
            seen.add(path)
            paths.append(path)
    return paths


class NativeFileBridge:
    """pywebview ``js_api``：用系统原生窗口选择本机音视频文件。

    浏览器无法把拖入文件暴露为真实路径，WebView2 内由本桥接返回绝对路径；
    ``pick_media_files`` 失败或对话框不可用时返回空列表，前端据此改用
    ``/api/uploads``（``capabilities()`` 也会显式给出回退地址）。
    """

    fallback_endpoint = UPLOAD_FALLBACK_ENDPOINT

    def __init__(self):
        self._window = None
        self._webview = None

    def attach(self, window, webview):
        self._window = window
        self._webview = webview
        return self

    def _dialog(self):
        window = self._window
        handler = getattr(window, "create_file_dialog", None)
        if callable(handler):
            return handler
        handler = getattr(self._webview, "create_file_dialog", None)
        return handler if callable(handler) else None

    def available(self):
        return self._dialog() is not None

    def capabilities(self):
        return {"native_file_dialog": bool(self.available()),
                "fallback_endpoint": UPLOAD_FALLBACK_ENDPOINT}

    def pick_media_files(self):
        dialog = self._dialog()
        if dialog is None:
            return []
        kwargs = {"allow_multiple": True, "file_types": MEDIA_FILE_TYPES}
        dialog_type = getattr(self._webview, "OPEN_DIALOG", None)
        if dialog_type is not None:
            kwargs["dialog_type"] = dialog_type
        try:
            selected = dialog(**kwargs)
        except Exception:
            return []
        return _selected_media_paths(selected)

    def pick_files(self):
        """``pick_media_files`` 的短别名，兼容常见 js_api 调用名。"""
        return self.pick_media_files()


def _import_server():
    """延迟导入 run_server：CLI 帮助/参数解析不需要先加载 uvicorn。"""
    import run_server
    return run_server


def _import_webview():
    """可选依赖：返回 pywebview 模块；未安装/导入失败时返回 None。"""
    try:
        import webview
        return webview
    except Exception:
        return None


def configure_bundled_tools(paths=None):
    """把随包工具目录放到 PATH 最前，子进程可直接调用 ffmpeg/ffprobe/yt-dlp。"""
    if paths is None:
        paths = []
        if getattr(sys, "frozen", False):
            paths.append(os.path.dirname(os.path.abspath(sys.executable)))
            meipass = getattr(sys, "_MEIPASS", "")
            if meipass:
                paths.append(os.path.abspath(meipass))
    current = os.environ.get("PATH", "")
    existing = current.split(os.pathsep) if current else []
    normalized = []
    seen = {os.path.normcase(os.path.abspath(item))
            for item in existing if item}
    for path in paths or []:
        absolute = os.path.abspath(os.fspath(path))
        key = os.path.normcase(absolute)
        if key in seen:
            continue
        seen.add(key)
        normalized.append(absolute)
    value = os.pathsep.join(normalized + existing) if normalized else current
    os.environ["PATH"] = value
    return value


def _stop_api():
    """停止实现放在 stop_server.py；冻结包通过 hiddenimport 一起打入。"""
    import stop_server
    return stop_server


def _log_path():
    """当前实例的滚动日志路径；取不到时返回空字符串，不阻断开窗提示。"""
    try:
        return os.path.abspath(os.path.join(runtime_paths.logs_dir(), "app.log"))
    except Exception:
        return ""


def _app_module(name):
    """取同进程运行中的 app 子模块。

    ``app/*.py`` 在 sys.path 上以顶层模块名导入（``import events``），
    冻结包 AI 分析也只收集顶层 ``events`` / ``db``；这里优先复用已加载的
    顶层模块，避免 ``app.events`` 二次导入出两份独立订阅表。
    """
    module = sys.modules.get(name)
    if module is not None:
        return module
    try:
        return importlib.import_module(name)
    except Exception:
        pass
    try:
        return importlib.import_module("app." + name)
    except Exception:
        return None


def _app_main():
    """取同进程运行中的 ``app.main``；uvicorn 已按 APP_TARGET 导入时直接复用。"""
    for name in ("app.main", "main"):
        module = sys.modules.get(name)
        if module is not None:
            return module
    return None


def _register_shutdown_handler(handler):
    """把 ``POST /api/system/shutdown`` 接到桌面壳的优雅停机入口。

    app.main 尚未导入或缺少注册入口时返回 False，由调用方决定告警；
    端点本身会退回开发态（标记关闭后直接退出）。
    """
    setter = getattr(_app_main(), "set_shutdown_handler", None)
    if not callable(setter):
        return False
    try:
        setter(handler)
        return True
    except Exception:
        return False


def _app_events():
    """同进程内的事件总线；导入失败返回 None，绝不阻塞启动或退出。"""
    return _app_module("events")


def _app_db():
    return _app_module("db")


def _notify_app_closing(reason="shutdown"):
    """在停服务前标记进程关闭，让全局 SSE 推送 app_shutdown。"""
    try:
        events = _app_events()
        marker = getattr(events, "mark_app_closing", None)
        if not callable(marker):
            return False
        marker(reason)
        return True
    except Exception:
        return False


def _reset_app_closing():
    try:
        events = _app_events()
        resetter = getattr(events, "reset_app_closing", None)
        if not callable(resetter):
            return False
        resetter()
        return True
    except Exception:
        return False


def read_settings():
    """读取同进程设置；无法读取时返回 None（调用方按已完成处理）。"""
    try:
        db = _app_db()
        getter = getattr(db, "get_settings", None)
        if not callable(getter):
            return None
        values = getter()
    except Exception:
        return None
    return values if isinstance(values, dict) else None


def is_setup_complete(settings=None):
    """首次启动门禁：setup_completed 或老装机的两项合规声明都已接受。"""
    if settings is None:
        try:
            settings = read_settings()
        except Exception:
            return False
    if not isinstance(settings, dict):
        return False
    try:
        if settings.get("setup_completed"):
            return True
        return bool(settings.get("privacy_accepted")) and bool(
            settings.get("copyright_accepted"))
    except Exception:
        return False


def load_setup_wizard():
    """加载打包向导模块；没有 Qt 组件或未打包时返回 None。"""
    try:
        from packaging import setup_wizard
        return setup_wizard
    except Exception:
        pass
    try:
        import setup_wizard
        return setup_wizard
    except Exception:
        pass
    path = os.path.join(_HERE, "setup_wizard.py")
    if not os.path.isfile(path):
        return None
    try:
        spec = importlib.util.spec_from_file_location(
            "aivideo_setup_wizard", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules["aivideo_setup_wizard"] = module
        spec.loader.exec_module(module)
        return module
    except Exception:
        return None


def wizard_request_path():
    return os.path.join(os.path.abspath(runtime_paths.DATA_DIR),
                        WIZARD_REQUEST_FILENAME)


def request_setup_wizard(requested_at=None):
    """写「重开设置向导」请求文件；HTTP 端点与托盘共用同一份落盘契约。"""
    path = wizard_request_path()
    payload = {"requested_at": time.time() if requested_at is None
               else requested_at}
    tmp = path + ".tmp"
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as file:
            json.dump(payload, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp, path)
        return True
    except (OSError, TypeError, ValueError):
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def consume_wizard_request():
    """消费向导重开请求：文件存在即删除，返回是否确实消费到。"""
    try:
        os.remove(wizard_request_path())
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def read_app_token():
    """读取本机访问令牌供向导使用；读不到返回 None，绝不写日志。"""
    token = (os.environ.get(APP_TOKEN_ENV) or "").strip()
    if token:
        return token
    try:
        db = _app_db()
        base = os.path.dirname(os.path.abspath(db.DB_PATH))
    except Exception:
        base = runtime_paths.DATA_DIR
    try:
        with open(os.path.join(base, APP_TOKEN_FILENAME),
                  encoding="utf-8") as file:
            token = file.read(4096).strip()
    except (OSError, TypeError):
        return None
    return token or None


def _show_startup_error(title, text):
    """窗口版没有控制台，用系统消息框保证启动失败对用户可见。"""
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, str(text), str(title), 0x10)
            return True
        except Exception:
            pass
    try:
        print(f"{title}：{text}", file=sys.stderr)
    except (OSError, AttributeError, ValueError):
        pass
    return False


def report_startup_failure(message, exc=None, logger=None, log_path=None,
                           dialog=None):
    """把启动失败写入轮转日志，并在窗口版弹出可见错误对话框。"""
    logger = logger or LOGGER
    target = log_path if log_path is not None else _log_path()
    detail = str(message)
    if exc is not None:
        detail = f"{detail}: {type(exc).__name__}: {exc}"
    if target:
        detail = f"{detail}\n\n日志：{target}"
    detail = f"{detail}\n\n{STOP_PATH_HINT}"
    try:
        runtime_paths.setup_logging()
    except Exception:
        pass
    try:
        logger.error(detail)
    except Exception:
        pass
    (dialog or _show_startup_error)("视频信息提取台启动失败", detail)
    return detail


class StartupTimeline:
    """用 perf_counter 记录启动阶段耗时，并向 UI 上报进度。

    ``mark`` 用于写日志：每个阶段只记录一次，输出该阶段用时与累计时间；
    ``notify`` 用于 UI：每个阶段只上报一次，进度回调异常不影响启动。
    """

    def __init__(self, clock=None, logger=None, progress=None, started=None):
        self.clock = clock or time.perf_counter
        self.logger = logger or LOGGER
        self.progress = progress
        if started is not None:
            self.started = float(started)
        elif clock is None:
            self.started = PROCESS_START
        else:
            self.started = self.clock()
        self._last = self.started
        self.marks = {}
        self.stages = []

    def elapsed(self):
        return max(0.0, self.clock() - self.started)

    def mark(self, stage, detail=""):
        """记录阶段完成时间；重复调用同一阶段时保持首次记录。"""
        if stage in self.marks:
            return self.marks[stage]
        total = self.elapsed()
        delta = max(0.0, total - self._last)
        self._last = total
        self.marks[stage] = total
        message = "启动阶段 %s 用时 %.3fs（累计 %.3fs）"
        args = [stage, delta, total]
        if detail:
            message += "：%s"
            args.append(detail)
        try:
            self.logger.info(message, *args)
        except Exception:
            pass
        return total

    def notify(self, stage, **fields):
        """向 UI 上报启动阶段；同一阶段在本实例只上报一次。"""
        if stage in self.stages:
            return False
        self.stages.append(stage)
        if self.progress is None:
            return True
        payload = {"stage": stage, "elapsed": round(self.elapsed(), 3)}
        payload.update(fields)
        try:
            self.progress(payload)
        except Exception:
            try:
                self.logger.warning("启动进度回调失败：%s", stage,
                                    exc_info=True)
            except Exception:
                pass
        return True


class ExistingInstanceError(RuntimeError):
    """单实例锁发现已有实例；url 为空表示无法确认可复用的地址。"""

    def __init__(self, url="", waited=None):
        message = "已有「视频信息提取台」实例在运行"
        if waited is not None:
            message += "（已等待 %.1f 秒仍未就绪）" % float(waited)
        super().__init__(message)
        self.url = url or ""
        self.waited = waited


class StartupCancelled(RuntimeError):
    """启动过程中收到 request_shutdown()：按正常退出处理，不弹失败对话框。"""


def _direct_opener():
    """本机回环探测专用的无代理 opener。

    即使系统配置了 ``HTTP_PROXY``/``ALL_PROXY``，127.0.0.1 的健康检查也必须
    直连；否则代理不可达时会把已就绪的本机服务误判为未启动。
    """
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def probe_service(port, timeout=0.6):
    """只读探测端口上的 /healthz，确认 service=video-asr。"""
    url = "http://%s:%d%s" % (HOST, int(port), HEALTH_PATH)
    try:
        with _direct_opener().open(url, timeout=timeout) as response:
            raw = response.read(64 * 1024)
        payload = json.loads(raw.decode("utf-8", "replace"))
    except (OSError, ValueError, urllib.error.URLError):
        return False
    return isinstance(payload, dict) and payload.get("service") == SERVICE_ID


def _port_from_url(url):
    """从 http://host:port 中取端口；无法解析时返回 0。"""
    try:
        port = int(str(url).rstrip("/").rsplit(":", 1)[1])
    except (IndexError, ValueError):
        return 0
    return port if 0 < port < 65536 else 0


def _runtime_url(server_module=None):
    """读取 runtime.json 的 URL；文件不存在/损坏时返回空字符串。"""
    try:
        api = server_module or _import_server()
        path = api._runtime_path()
        with open(path, encoding="utf-8") as file:
            payload = json.load(file)
    except Exception:
        return ""
    if not isinstance(payload, dict):
        return ""
    url = str(payload.get("url") or "").strip()
    if url.startswith("http://127.0.0.1:") or url.startswith(
            "http://localhost:"):
        return url.rstrip("/")
    try:
        port = int(payload.get("port"))
    except (TypeError, ValueError):
        return ""
    if 0 < port < 65536:
        return "http://%s:%d" % (HOST, port)
    return ""


def discover_running_url(server_module=None, probe=None, ports=None):
    """探测已有服务；默认只认 runtime.json，不盲扫 8000–8020。

    没有 runtime.json 时直接返回空字符串，首次启动因此不会串行请求 21 个端口。
    只有调用方显式给出 ``ports``（诊断/测试）时才逐个探测这些端口。
    """
    probe = probe or probe_service
    candidate = _runtime_url(server_module)
    candidate_port = _port_from_url(candidate) if candidate else 0
    if candidate_port and probe(candidate_port):
        return candidate
    for port in ports or ():
        port = int(port)
        if port == candidate_port:
            continue
        if probe(port):
            return "http://%s:%d" % (HOST, port)
    return ""


find_running_instance = discover_running_url


def wait_for_existing_instance(server_module=None, timeout=LOCK_WAIT_SECONDS,
                               interval=LOCK_POLL_INTERVAL, probe=None,
                               sleep=None, clock=None):
    """锁竞争时短时轮询已有的 runtime.json 与 /healthz。

    已有实例可能刚拿到锁、还没写完 runtime.json，或正在启动 uvicorn；
    这段时间内不要误报“无法确认地址”。返回可复用 URL，超时返回空字符串。
    """
    probe = probe or probe_service
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    deadline = clock() + max(0.0, float(timeout))
    while True:
        candidate = _runtime_url(server_module)
        port = _port_from_url(candidate) if candidate else 0
        if port and probe(port):
            return candidate
        if clock() >= deadline:
            return ""
        sleep(interval)


def _module_version(module):
    return str(getattr(module, "__version__", "") or "")


def check_rapidocr_assets(module_loader=None):
    """确认 RapidOCR 的 config.yaml 与至少一个 ONNX 模型随包存在。"""
    loader = module_loader or importlib.import_module
    try:
        module = loader("rapidocr_onnxruntime")
    except Exception as exc:
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    root = os.path.dirname(os.path.abspath(getattr(module, "__file__", "")))
    config = os.path.join(root, "config.yaml")
    models_dir = os.path.join(root, "models")
    models = []
    if os.path.isdir(models_dir):
        models = sorted(name for name in os.listdir(models_dir)
                        if name.lower().endswith(".onnx"))
    return {"ok": os.path.isfile(config) and bool(models),
            "config": config,
            "models": len(models),
            "model_files": models}


def build_self_check_report(importer=None, tool_finder=None,
                            rapidocr_checker=None, progress=None):
    """不启动服务，仅验证关键运行期导入、OCR 资源与随包工具。"""
    importer = importer or importlib.import_module
    tool_finder = tool_finder or shutil.which
    rapidocr_checker = rapidocr_checker or check_rapidocr_assets
    imports, tools = {}, {}
    for name in SELF_CHECK_MODULES:
        if progress is not None:
            progress({"stage": "import", "module": name})
        try:
            module = importer(name)
        except Exception as exc:
            imports[name] = {"ok": False,
                             "error": "%s: %s" % (type(exc).__name__, exc)}
        else:
            imports[name] = {"ok": True, "version": _module_version(module)}
    for name in BUNDLED_TOOLS:
        if progress is not None:
            progress({"stage": "tool", "name": name})
        try:
            found = tool_finder(name) or ""
        except Exception:
            found = ""
        path = os.path.abspath(found) if found else ""
        tools[name] = {"ok": bool(path), "path": path}
    if progress is not None:
        progress({"stage": "rapidocr"})
    rapidocr = rapidocr_checker()
    ok = (all(item["ok"] for item in imports.values())
          and bool(rapidocr.get("ok"))
          and all(item["ok"] for item in tools.values()))
    return {
        "ok": bool(ok),
        "frozen": bool(getattr(sys, "frozen", False)),
        "executable": os.path.abspath(sys.executable),
        "imports": imports,
        "tools": tools,
        "rapidocr": rapidocr,
    }


def run_self_check(out_path=None, importer=None, tool_finder=None,
                   rapidocr_checker=None, emit=None):
    """输出 JSON 自检结果；窗口版无 stdout 时可只写文件。"""
    progress = None
    if out_path:
        def progress(state):
            with open(out_path + ".progress", "w", encoding="utf-8") as file:
                json.dump(state, file, ensure_ascii=False)
                file.flush()
    report = build_self_check_report(
        importer=importer, tool_finder=tool_finder,
        rapidocr_checker=rapidocr_checker, progress=progress)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if out_path:
        parent = os.path.dirname(os.path.abspath(out_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as file:
            file.write(text)
    if emit is not None:
        emit(text)
    else:
        try:
            print(text)
        except (OSError, AttributeError, ValueError):
            pass
    return 0 if report["ok"] else 1


def stop_running_instance(dry_run=False, wait_seconds=10.0, stopper=None):
    """调用 stop_server 的安全停止契约，返回其退出码。"""
    api = stopper or _stop_api()
    return int(api.stop(dry_run=bool(dry_run),
                        wait_seconds=float(wait_seconds)) or 0)


def split_internal_worker(argv):
    """拆出 ``--internal-worker <name>``，返回 (name, 其余参数)。

    与 run_server 的解析规则一致：不是内部 worker 调用时返回 (None, argv)；
    标志后缺少名字时返回 ("", [])，由 main 给出可读错误。
    """
    argv = list(argv)
    flag = runtime_paths.INTERNAL_WORKER_FLAG
    if flag not in argv:
        return None, argv
    index = argv.index(flag)
    if index + 1 >= len(argv):
        return "", []
    name = argv[index + 1]
    return name, argv[:index] + argv[index + 2:]


def run_internal_worker(name, args, server_module=None):
    """冻结包内把 worker 名映射到打包模块，完全复用 run_server 的实现。"""
    module = server_module or _import_server()
    return int(module._run_internal_worker(name, list(args)) or 0)


def select_port(preferred=DEFAULT_PORT, server_module=None):
    """复用 run_server 的端口区间探测，供启动器与单测调用。"""
    module = server_module or _import_server()
    return int(module._select_port(int(preferred or DEFAULT_PORT), LAST_PORT))


def build_parser():
    parser = argparse.ArgumentParser(
        prog="AIVideoStudio",
        description="视频信息提取台（商业桌面版）",
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help=f"首选端口（默认 {DEFAULT_PORT}，被占用时在 "
                             f"{DEFAULT_PORT}–{LAST_PORT} 内顺延）")
    parser.add_argument("--no-browser", action="store_true",
                        help="只启动本机服务，不打开窗口或浏览器")
    parser.add_argument("--window", choices=("auto", "webview", "browser"),
                        default="browser",
                        help="窗口后端：auto/browser=系统浏览器（正式形态），"
                             "webview=可选 WebView2")
    parser.add_argument("--webview", dest="window", action="store_const",
                        const="webview",
                        help="等同 --window webview（显式启用 WebView2）")
    parser.add_argument("--allow-multi", action="store_true",
                        help="跳过单实例锁（多开调试用）")
    parser.add_argument("--startup-timeout", type=float, default=30.0,
                        help="等待服务就绪的秒数（默认 30）")
    parser.add_argument("--stop", action="store_true",
                        help="安全停止本机正在运行的实例后退出")
    parser.add_argument("--dry-run", action="store_true",
                        help="与 --stop 搭配：只校验进程身份，不终止、不删除")
    parser.add_argument("--wait-seconds", type=float, default=10.0,
                        help="停止后等待进程退出的秒数（默认 10）")
    parser.add_argument("--self-check", action="store_true",
                        help="导入 av/faster_whisper/RapidOCR 并检查随包工具后退出")
    parser.add_argument("--self-check-out", default=None,
                        help="把自检 JSON 写到指定文件（窗口版无 stdout 时使用）")
    parser.add_argument("--version", action="store_true", help="显示版本号后退出")
    parser.epilog = STOP_PATH_HINT
    return parser


class DesktopApp:
    """管理 uvicorn 线程、窗口生命周期与子进程清理。"""

    def __init__(self, port=DEFAULT_PORT, no_browser=False, allow_multi=False,
                 window_mode="auto", startup_timeout=30.0, host=HOST,
                 server_module=None, worker_module=None, webview_loader=None,
                 file_bridge=None, progress=None, timeline=None, clock=None,
                 logger=None, lock_wait=LOCK_WAIT_SECONDS, probe=None):
        self.requested_port = int(port or DEFAULT_PORT)
        self.port = self.requested_port
        self.host = host
        self.no_browser = bool(no_browser)
        self.allow_multi = bool(allow_multi)
        self.window_mode = window_mode
        self.startup_timeout = max(1.0, float(startup_timeout or 30.0))
        self.lock_wait = max(0.0, float(lock_wait))
        self._server_module = server_module
        self._worker_module = worker_module
        # 只有调用方显式注入 loader 时，auto 才保留自动选择 WebView2 的能力；
        # 正式启动路径不注入，因此 auto 与 browser 一样使用系统浏览器。
        self._webview_loader_injected = webview_loader is not None
        self._webview_loader = webview_loader or _import_webview
        self._file_bridge = (NativeFileBridge() if file_bridge is None
                             else file_bridge)
        self._probe = probe or probe_service
        self._logger = logger or LOGGER
        self._timeline = timeline or StartupTimeline(
            clock=clock, logger=self._logger, progress=progress)
        self.url = ""
        self._lock = None
        self._server = None
        self._thread = None
        self._window = None
        self._stop_event = threading.Event()
        self._shutdown_lock = threading.Lock()
        self._shutdown_done = False
        self._closing_lock = threading.Lock()
        self._closing_announced = False
        self._runtime_written = False
        self._ui_lock = threading.Lock()
        self._ui_backend = None

    def _server_api(self):
        return self._server_module or _import_server()

    def _worker_api(self):
        if self._worker_module is not None:
            return self._worker_module
        try:
            import worker
            return worker
        except Exception:
            return None

    def _check_cancelled(self):
        if self._stop_event.is_set():
            raise StartupCancelled("启动已取消")

    def start(self):
        """启动单实例保护下的 uvicorn 线程，并等待真正可连接。"""
        _reset_app_closing()
        api = self._server_api()
        timeline = self._timeline
        try:
            self._check_cancelled()
            timeline.notify("check_instance")
            lock = api._acquire_lock(self.allow_multi)
            if lock is False:
                timeline.mark("lock", "锁被已有实例占用，等待 runtime/健康")
                existing = wait_for_existing_instance(
                    server_module=api, timeout=self.lock_wait,
                    probe=self._probe)
                self._check_cancelled()
                if existing:
                    raise ExistingInstanceError(existing)
                raise ExistingInstanceError("", waited=self.lock_wait)
            self._lock = lock
            timeline.mark("lock", "跳过" if lock is None else "")
            self._check_cancelled()

            timeline.notify("select_port")
            self.port = select_port(self.requested_port, server_module=api)
            timeline.mark("port")
            self.url = f"http://{self.host}:{self.port}"

            timeline.notify("prepare_runtime")
            api._write_runtime(self.port)
            self._runtime_written = True
            timeline.mark("runtime")
            self._check_cancelled()

            timeline.notify("load_server")
            import uvicorn
            config = uvicorn.Config(
                APP_TARGET, host=self.host, port=self.port,
                log_level="info", log_config=None, access_log=False,
                timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS)
            server = uvicorn.Server(config)
            self._server = server
            self._thread = threading.Thread(target=server.run, name="uvicorn",
                                            daemon=True)
            self._thread.start()
            self._check_cancelled()

            timeline.notify("wait_health")
            self._wait_ready(server, self._thread)
            if not _register_shutdown_handler(self.request_shutdown):
                self._logger.warning(
                    "停止端点未注册停机处理器，POST /api/system/shutdown "
                    "将按开发态回退（不清理 worker）")
            timeline.mark("listen")
            return self
        except Exception:
            self.shutdown()
            raise

    def _wait_ready(self, server, thread):
        """等待 uvicorn 监听并通过 /healthz 校验本服务身份。"""
        deadline = time.monotonic() + self.startup_timeout
        while time.monotonic() < deadline:
            self._check_cancelled()
            if getattr(server, "started", False) and self._probe(self.port):
                return
            self._check_cancelled()
            if not thread.is_alive():
                raise RuntimeError(
                    f"本机服务启动失败，请查看日志：{_log_path() or 'logs/app.log'}")
            time.sleep(0.05)
        raise RuntimeError(
            f"等待本机服务就绪超时（{self.startup_timeout:.0f} 秒），"
            f"请查看日志：{_log_path() or 'logs/app.log'}")

    def _on_window_closed(self, *_args):
        self.shutdown()

    def _open_webview(self, webview):
        kwargs = {"width": WINDOW_SIZE[0], "height": WINDOW_SIZE[1],
                  "min_size": WINDOW_MIN_SIZE}
        bridge = self._file_bridge
        if bridge is not None:
            kwargs["js_api"] = bridge
        self._window = webview.create_window(APP_TITLE, self.url, **kwargs)
        if bridge is not None and hasattr(bridge, "attach"):
            try:
                bridge.attach(self._window, webview)
            except Exception:
                pass
        try:
            self._window.events.closed += self._on_window_closed
        except Exception:
            pass
        self._timeline.mark("browser", "webview")
        webview.start()
        return "webview"

    def _open_browser(self):
        with self._ui_lock:
            if self._stop_event.is_set():
                self._ui_backend = "none"
                return "none"
        try:
            opened = webbrowser.open(self.url, new=2)
        except Exception as exc:
            self._ui_backend = None
            raise RuntimeError(f"无法自动打开浏览器，请手动访问 {self.url}") from exc
        if not opened:
            self._ui_backend = None
            raise RuntimeError(f"无法自动打开浏览器，请手动访问 {self.url}")
        self._timeline.mark("browser", "browser")
        return "browser"

    def open_window(self):
        """打开应用窗口；返回实际使用的后端名（none/webview/browser）。

        同一 DesktopApp 生命周期内幂等：重复调用不会重复开窗/开标签。
        ``auto`` 在正式启动路径使用系统浏览器；只有显式 ``webview`` 模式或
        调用方注入 ``webview_loader`` 时才尝试 WebView2。注入模式下初始化
        失败回退系统浏览器，显式 ``webview`` 模式则报错。
        """
        with self._ui_lock:
            if self._ui_backend is not None:
                return self._ui_backend
            if self.no_browser or self._stop_event.is_set():
                self._ui_backend = "none"
                return "none"
            webview = None
            use_webview = (self.window_mode == "webview"
                           or (self.window_mode == "auto"
                               and self._webview_loader_injected))
            if use_webview:
                webview = self._webview_loader()
                if webview is None and self.window_mode == "webview":
                    raise RuntimeError("未安装 pywebview，无法使用 WebView2 窗口")
            self._ui_backend = "webview" if webview is not None else "browser"
            self._timeline.notify("open_ui")
        if webview is None:
            return self._open_browser()
        try:
            return self._open_webview(webview)
        except Exception:
            self._logger.warning("WebView2 初始化失败，回退系统浏览器",
                                 exc_info=True)
            with self._ui_lock:
                self._ui_backend = (None if self.window_mode == "webview"
                                    else "browser")
            if self.window_mode == "webview":
                raise
            return self._open_browser()

    def _announce_closing(self, reason="shutdown"):
        """通知前端即将关闭；只广播一次并留出短暂窗口，绝不阻塞退出。"""
        with self._closing_lock:
            if self._closing_announced:
                return False
            self._closing_announced = True
        if not _notify_app_closing(reason):
            return False
        if self._server is not None:
            try:
                time.sleep(CLOSING_BROADCAST_SECONDS)
            except Exception:
                pass
        return True

    def request_shutdown(self, reason="shutdown"):
        """从 UI/托盘/停止端点请求退出：只发信号，清理仍由 shutdown() 统一执行。"""
        self._stop_event.set()
        self._announce_closing(reason)
        server = self._server
        if server is not None:
            try:
                server.should_exit = True
            except Exception:
                pass
        return True

    def wait_for_exit(self):
        """系统浏览器/无窗口模式：服务线程退出或 Ctrl+C 时返回。"""
        try:
            while not self._stop_event.is_set():
                thread = self._thread
                if thread is not None and not thread.is_alive():
                    break
                self._stop_event.wait(0.5)
        except KeyboardInterrupt:
            self._stop_event.set()

    def service_alive(self):
        if self._stop_event.is_set():
            return False
        return self._thread is not None and self._thread.is_alive()

    def has_active_tasks(self):
        """退出确认：排队 + 正在执行的任务是否非空；无法确认时 fail closed。"""
        worker = self._worker_api()
        if worker is None:
            self._logger.warning("无法加载 worker，退出前将要求确认")
            return True
        counter = getattr(worker, "active_count", None)
        if not callable(counter):
            self._logger.warning("worker 缺少 active_count，退出前将要求确认")
            return True
        try:
            return bool(counter() > 0)
        except Exception:
            self._logger.warning("无法确认活动任务，退出前将要求确认", exc_info=True)
            return True

    def run(self):
        try:
            self.start()
            if self._stop_event.is_set():
                return
            backend = self.open_window()
            if backend == "browser":
                print(f"应用已启动：{self.url}（关闭本窗口或按 Ctrl+C 退出）")
                print(STOP_PATH_HINT)
                self.wait_for_exit()
            elif backend == "none":
                print(f"服务已启动：{self.url}（按 Ctrl+C 退出）")
                print(STOP_PATH_HINT)
                self.wait_for_exit()
            # webview.start() 在窗口关闭后才返回，随后统一收尾。
        finally:
            self.shutdown()

    def shutdown(self, timeout=10.0):
        """幂等收尾：标记关闭 → 停服务 → 停 worker/子进程树 → 删 runtime → 释放锁。

        先广播 app_shutdown（给 SSE 客户端 0.3 秒收尾），再置 ``should_exit``
        并立即 ``worker.shutdown()``，最后等待 uvicorn；``timeout`` 内未退出时
        置 ``force_exit`` 并短暂再 join。只有服务线程确认退出后才删除
        runtime.json 与单实例锁，避免第二个实例在旧服务仍监听端口时启动；
        进程退出时操作系统释放锁。
        """
        with self._shutdown_lock:
            if self._shutdown_done:
                return
            self._shutdown_done = True
        self._stop_event.set()
        self._announce_closing()

        server, thread = self._server, self._thread
        if server is not None:
            try:
                server.should_exit = True
            except Exception:
                pass

        # 先停 worker（暂停任务、结束 ffmpeg/浏览器子进程），再等待 uvicorn；
        # 否则 SSE 长连接会让服务端优雅关闭占满整个 join 超时。
        if server is not None:
            worker = self._worker_api()
            if worker is not None:
                try:
                    worker.shutdown()
                except Exception:
                    pass

        stopped = True
        if thread is not None and thread.is_alive():
            if thread is threading.current_thread():
                stopped = False
            else:
                try:
                    thread.join(timeout)
                except Exception:
                    stopped = False
                else:
                    stopped = not thread.is_alive()
                if not stopped and server is not None:
                    try:
                        server.force_exit = True
                    except Exception:
                        pass
                    try:
                        thread.join(FORCE_EXIT_JOIN_SECONDS)
                    except Exception:
                        pass
                    try:
                        stopped = not thread.is_alive()
                    except Exception:
                        stopped = False

        if not stopped:
            self._logger.warning(
                "本机服务线程未在 %.1f 秒内退出，保留 runtime.json 与单实例锁；"
                "请使用 --stop 结束进程", float(timeout))
            return

        if self._runtime_written:
            try:
                self._server_api()._remove_runtime()
            except Exception:
                pass
        if self._lock is not None:
            try:
                self._lock.release()
            except Exception:
                pass
            self._lock = None


def open_existing_ui(url, opener=None):
    """显式打开已有实例的界面（托盘菜单/用户主动操作）。"""
    opener = opener or webbrowser.open
    try:
        opened = opener(url, new=2)
    except Exception:
        LOGGER.exception("打开已有实例界面失败")
        print(f"无法打开已有实例的界面，请手动访问 {url}", file=sys.stderr)
        return 1
    if not opened:
        print(f"无法打开已有实例的界面，请手动访问 {url}", file=sys.stderr)
        return 1
    return 0


def _open_existing(url, no_browser=False, force=False, opener=None):
    """二次启动只复用已有服务，不再创建第二个 SQLite 写入实例。

    默认只打印地址，不自动打开界面：避免快速连点产生多个浏览器标签。
    显式重新打开走 open_existing_ui()（托盘/用户主动操作）。
    """
    if no_browser:
        print(f"已有实例在运行：{url}")
        return 0
    if not force:
        print(f"已有实例在运行：{url}（如需打开界面，请使用托盘菜单）")
        return 0
    return open_existing_ui(url, opener=opener)


def _present_existing(url, no_browser=False):
    if no_browser:
        return _open_existing(url, no_browser=True)
    from desktop_shell import DesktopShell
    return DesktopShell(log_path=_log_path()).show_existing(url)


def _configure_frozen_stdio():
    """为无控制台冻结程序补齐标准流，并统一使用 UTF-8 容错输出。"""
    if not getattr(sys, "frozen", False):
        return
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))


def _report_cli_error(code):
    """冻结版没有控制台：把 argparse 错误写进日志，并保证用户可见。"""
    code = int(code)
    detail = (f"命令行参数无效（退出码 {code}），"
              "请使用 --help 查看可用参数。")
    try:
        runtime_paths.setup_logging()
    except Exception:
        pass
    try:
        LOGGER.error(detail)
    except Exception:
        pass
    if getattr(sys, "frozen", False):
        _show_startup_error("视频信息提取台启动失败", detail)
    return code


def main(argv=None, progress=None, timeline=None, clock=None, logger=None):
    _configure_frozen_stdio()
    argv = list(sys.argv[1:] if argv is None else argv)
    worker_name, worker_args = split_internal_worker(argv)
    if worker_name is not None:
        if not worker_name:
            print("缺少 --internal-worker 的子进程名", file=sys.stderr)
            return 2
        return run_internal_worker(worker_name, worker_args)

    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        code = int(exc.code or 0)
        if code:
            _report_cli_error(code)
        return code
    if args.version:
        print(VERSION)
        return 0

    configure_bundled_tools()
    if args.self_check:
        return run_self_check(out_path=args.self_check_out)
    if args.stop:
        return stop_running_instance(dry_run=args.dry_run,
                                     wait_seconds=args.wait_seconds)

    runtime_paths.setup_logging()
    timeline = timeline or StartupTimeline(
        clock=clock, logger=logger, progress=progress)
    timeline.mark("process_start")
    if not args.allow_multi:
        try:
            existing = discover_running_url()
        except Exception:
            LOGGER.exception("读取已有实例信息失败，按首次启动继续")
            existing = ""
        timeline.mark("precheck", "复用" if existing else "无运行中的实例")
        if existing:
            return _present_existing(existing, no_browser=args.no_browser)

    use_shell = not args.no_browser and args.window != "webview"
    app = None
    try:
        if not use_shell:
            app = DesktopApp(port=args.port, no_browser=args.no_browser,
                             allow_multi=args.allow_multi,
                             window_mode=args.window,
                             startup_timeout=args.startup_timeout,
                             progress=progress, timeline=timeline,
                             clock=clock, logger=logger)
            app.run()
            return 0

        from desktop_shell import DesktopShell, RETRY
        shell = DesktopShell(log_path=_log_path())
        while True:
            timeline.progress = shell.progress
            app = DesktopApp(port=args.port, no_browser=args.no_browser,
                             allow_multi=args.allow_multi,
                             window_mode=("browser" if args.window == "auto"
                                          else args.window),
                             startup_timeout=args.startup_timeout,
                             progress=shell.progress, timeline=timeline,
                             clock=clock, logger=logger)
            result = shell.run(app)
            if result != RETRY:
                return result
            timeline = StartupTimeline(clock=clock, logger=logger,
                                       progress=shell.progress)
            timeline.mark("process_start")
    except ExistingInstanceError as exc:
        if exc.url:
            return _present_existing(exc.url, no_browser=args.no_browser)
        report_startup_failure("已有实例在运行，但无法确认其地址", exc)
        return 1
    except StartupCancelled:
        if app is not None:
            app.shutdown()
        return 0
    except RuntimeError as exc:
        report_startup_failure("应用启动失败", exc)
        return 1
    except Exception as exc:
        report_startup_failure("应用启动失败", exc)
        return 1
    except KeyboardInterrupt:
        if app is not None:
            app.shutdown()
    return 0


if __name__ == "__main__":
    _code = main()
    if _code:
        sys.exit(_code)
