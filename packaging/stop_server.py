# -*- coding: utf-8 -*-
"""安全停止「视频信息提取台」源码模式服务：只认 runtime.json 里的 PID。

安全契约（任何一条不满足都只清理陈旧文件，绝不终止进程）：

- 只读 ``DATA_DIR/runtime.json`` 的 ``pid``，不枚举、不扫描其他进程；
- 终止前读取该 PID 的进程命令行，必须指向**当前项目**的 ``run_server.py``，
  或冻结桌面版的同一个 ``AIVideoStudio.exe``（runtime.json 记录 executable），
  PID 被系统复用给无关进程时不会误杀；
- 命令行只写了相对路径 ``run_server.py`` 时，再要求该 PID 仍持有
  runtime.json 记录的监听端口，作为“确实是本项目实例”的补充证据；
- 身份确认后先读数据目录的 ``app_token``，请求
  ``POST /api/system/shutdown`` 优雅停机并轮询等待进程退出（约 8 秒上限）；
- 优雅停机请求失败或超时才回退 ``taskkill /T /F`` 终止整棵进程树
  （uvicorn 派生的 ffmpeg / yt-dlp / 浏览器子进程），单实例锁由操作系统在
  进程退出时自动释放；
- runtime.json 缺失、损坏、PID 已退出或已被复用：删除陈旧文件后按
  “未运行”处理；``--dry-run`` 全程只读，任何分支都不删除、不终止。
- 无法确认身份（命令行读不到、相对路径无端口证据、冻结版 executable 不匹配）
  时保留 runtime.json 并返回失败，绝不猜测。

退出码：0 = 已停止或本来没在运行；1 = 目标确认属于本项目但终止失败，
或无法安全确认目标身份（此时不做任何终止）。
"""
import argparse
import ctypes
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_HERE)

RUNTIME_NAME = "runtime.json"
APP_TOKEN_NAME = "app_token"
SERVER_SCRIPT = "run_server.py"
ENV_DATA_DIR = "AIVIDEO_DATA_DIR"
GRACEFUL_TIMEOUT_SECONDS = 8.0
SHUTDOWN_PATH = "/api/system/shutdown"

EXIT_OK = 0
EXIT_FAILED = 1

# 绝对路径：兼容 D:/x、D:\x 与 POSIX 根路径
_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_TOKEN_RE = re.compile(r'"[^"]*"|\S+')
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_CREATE_NO_WINDOW = 0x08000000
_DEFAULT_WAIT_SECONDS = 10.0


def _frozen_data_dir():
    """冻结包里复用 runtime_paths.DATA_DIR（%LOCALAPPDATA%\\AIVideoStudio）。"""
    if not getattr(sys, "frozen", False):
        return ""
    try:
        import runtime_paths
        return os.path.abspath(runtime_paths.DATA_DIR)
    except Exception:
        return ""


def default_runtime_path(project_root=None, env=None):
    """与 runtime_paths.data_path 一致：AIVIDEO_DATA_DIR 可覆盖，冻结包用 DATA_DIR。"""
    environ = os.environ if env is None else env
    override = (environ.get(ENV_DATA_DIR) or "").strip()
    if override:
        return os.path.join(os.path.abspath(os.path.expanduser(override)),
                            RUNTIME_NAME)
    if getattr(sys, "frozen", False):
        frozen_dir = _frozen_data_dir()
        if frozen_dir:
            return os.path.join(frozen_dir, RUNTIME_NAME)
    root = os.path.abspath(project_root or PROJECT_ROOT)
    return os.path.join(root, RUNTIME_NAME)


def default_data_dir(project_root=None, env=None):
    """访问令牌所在的数据目录，与 runtime_paths.data_path 的规则一致。"""
    environ = os.environ if env is None else env
    override = (environ.get(ENV_DATA_DIR) or "").strip()
    if override:
        return os.path.abspath(os.path.expanduser(override))
    if getattr(sys, "frozen", False):
        frozen_dir = _frozen_data_dir()
        if frozen_dir:
            return frozen_dir
    return os.path.abspath(project_root or PROJECT_ROOT)


def read_app_token(data_dir):
    """读取服务持久化的访问令牌；缺失/不可读时返回空串（不发请求）。"""
    try:
        with open(os.path.join(data_dir, APP_TOKEN_NAME),
                  encoding="utf-8") as file:
            return file.read(4096).strip()
    except OSError:
        return ""


def _post_shutdown(port, token, timeout=GRACEFUL_TIMEOUT_SECONDS):
    """POST /api/system/shutdown；只连本机回环，失败按不可优雅停机处理。"""
    if not token or not port:
        return False
    request = urllib.request.Request(
        "http://127.0.0.1:%d%s" % (int(port), SHUTDOWN_PATH),
        data=b'{"reason":"stop-script"}', method="POST",
        headers={"Content-Type": "application/json", "X-App-Token": token})
    try:
        with urllib.request.urlopen(request, timeout=max(float(timeout), 0.1)) as response:
            return 200 <= int(getattr(response, "status", 0) or 0) < 300
    except (OSError, ValueError, urllib.error.URLError):
        return False


def load_runtime(path):
    """返回 (payload, reason)；reason 为 missing / unreadable / invalid / 空。"""
    try:
        with open(path, encoding="utf-8") as file:
            payload = json.load(file)
    except FileNotFoundError:
        return None, "missing"
    except (OSError, UnicodeDecodeError):
        return None, "unreadable"
    except ValueError:
        return None, "invalid"
    if not isinstance(payload, dict):
        return None, "invalid"
    return payload, ""


def runtime_pid(payload):
    """runtime.json 里的有效 PID；缺失、非数字、非正数返回 None。"""
    if not isinstance(payload, dict):
        return None
    value = payload.get("pid")
    if isinstance(value, bool):
        return None
    try:
        pid = int(value)
    except (TypeError, ValueError):
        return None
    return pid if pid > 0 else None


def runtime_port(payload):
    if not isinstance(payload, dict):
        return None
    try:
        port = int(payload.get("port"))
    except (TypeError, ValueError):
        return None
    return port if 0 < port < 65536 else None


def process_alive(pid):
    """PID 是否仍存在；无权限查询时按“存在”处理，避免误判为陈旧。"""
    pid = int(pid)
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        return True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(
        _PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED：进程存在
    try:
        code = ctypes.c_ulong()
        if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return code.value == _STILL_ACTIVE
        return True
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def _console_encoding():
    """Windows 控制台输出编码（中文系统为 cp936）；其他平台按 UTF-8。"""
    if sys.platform != "win32":
        return "utf-8"
    try:
        code_page = int(ctypes.windll.kernel32.GetOEMCP())
    except (AttributeError, OSError, ValueError):
        return "mbcs"
    return "cp%d" % code_page if code_page > 0 else "mbcs"


def _decode_output(raw):
    """子进程输出解码：先按 UTF-8，再按系统控制台代码页，最后容错替换。"""
    for encoding in ("utf-8", _console_encoding(), "mbcs"):
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


def _run(args, timeout=15):
    """执行只读查询命令，隐藏控制台窗口；失败返回空字符串。"""
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = _CREATE_NO_WINDOW
    try:
        result = subprocess.run(args, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=timeout,
                                **kwargs)
    except (OSError, subprocess.SubprocessError):
        return ""
    return _decode_output(result.stdout or b"")


def read_command_line(pid):
    """读取 PID 的完整命令行；进程不存在或读不到时返回空字符串。"""
    pid = int(pid)
    if sys.platform != "win32":
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as file:
                return file.read().replace(b"\0", b" ").decode(
                    "utf-8", "replace").strip()
        except OSError:
            return ""
    script = ("(Get-CimInstance Win32_Process -Filter "
              f"'ProcessId = {pid}').CommandLine")
    text = _run(["powershell", "-NoProfile", "-NonInteractive",
                 "-Command", script]).strip()
    if text:
        return text
    # 老系统没有 PowerShell 时回退 wmic（Win11 已移除，仅作兜底）。
    text = _run(["wmic", "process", "where", f"processid={pid}",
                 "get", "commandline", "/value"]).strip()
    for line in text.splitlines():
        if line.lower().startswith("commandline="):
            return line.split("=", 1)[1].strip()
    return ""


def _tokens(command_line):
    tokens = []
    for raw in _TOKEN_RE.findall(command_line or ""):
        token = raw.strip()
        if len(token) >= 2 and token[0] == token[-1] == '"':
            token = token[1:-1]
        token = token.strip('"')
        if token:
            tokens.append(token)
    return tokens


def _slash(path):
    return path.replace("\\", "/")


def _is_absolute(path):
    return os.path.isabs(path) or bool(_DRIVE_RE.match(path))


def _same_path(left, right):
    return os.path.normcase(os.path.normpath(os.path.abspath(left))) == \
        os.path.normcase(os.path.normpath(os.path.abspath(right)))


def find_launcher_executable(command_line):
    """命令行第一个 token（argv[0]）作为可执行文件路径。"""
    tokens = _tokens(command_line)
    if not tokens:
        return ""
    first = tokens[0]
    if os.path.basename(_slash(first)).lower().endswith((".exe", ".com")):
        return first
    return ""


def launcher_location(command_line, payload, expected_executable):
    """冻结桌面版身份：命令行、runtime executable 与当前 exe 三者一致。"""
    if not expected_executable:
        return "unknown"
    recorded = os.fspath((payload or {}).get("executable") or "")
    expected = os.path.abspath(os.fspath(expected_executable))
    if not recorded or not _same_path(recorded, expected):
        return "unknown"
    command_exe = find_launcher_executable(command_line)
    if not command_exe:
        return "unknown"
    if _same_path(command_exe, expected):
        return "project"
    return "foreign"


def _cleanup(path, expected_pid=None, dry_run=False):
    """dry-run 下绝不写盘；只有真实停止流程才允许删除陈旧 runtime。"""
    if dry_run:
        return False
    return _remove_runtime(path, expected_pid)


def find_server_script(command_line):
    """命令行里指向 run_server.py 的参数；没有则返回空字符串。"""
    for token in _tokens(command_line):
        if token.startswith("-"):
            continue
        if os.path.basename(_slash(token)).lower() == SERVER_SCRIPT:
            return token
    return ""


def script_location(script, project_root=None):
    """project = 绝对路径就在项目根；relative = 只用相对文件名；foreign = 其他。"""
    if not script:
        return "foreign"
    if _is_absolute(script):
        root = os.path.abspath(project_root or PROJECT_ROOT)
        return "project" if _same_path(os.path.dirname(script), root) else "foreign"
    directory = os.path.dirname(_slash(script))
    if directory in ("", "."):
        return "relative"
    return "foreign"


def port_owned_by(pid, port):
    """PID 是否仍监听指定 TCP 端口（仅 Windows；失败按未持有处理）。"""
    if sys.platform != "win32" or not port:
        return False
    marker = ":%d" % int(port)
    output = _run(["netstat", "-ano", "-p", "TCP"])
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        if parts[1].endswith(marker) and parts[-1] == str(int(pid)):
            return True
    return False


def terminate_tree(pid, timeout=30):
    """终止 PID 及其子进程树；返回 (ok, 输出摘要)。"""
    pid = int(pid)
    if sys.platform == "win32":
        kwargs = {"creationflags": _CREATE_NO_WINDOW}
        try:
            result = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                timeout=timeout, **kwargs)
        except (OSError, subprocess.SubprocessError) as exc:
            return False, str(exc)
        return result.returncode == 0, _decode_output(
            result.stdout or b"").strip()
    try:
        os.kill(pid, 15)
    except OSError as exc:
        return False, str(exc)
    return True, ""


def _remove_runtime(path, expected_pid=None):
    """删除 runtime.json；给了 expected_pid 时只在 PID 仍匹配时删除。"""
    payload, reason = load_runtime(path)
    if reason == "unreadable":
        return False
    if expected_pid is not None and runtime_pid(payload) not in (
            None, expected_pid):
        return False
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def stop(runtime_path=None, project_root=None, dry_run=False, alive=None,
         command_line=None, port_owner=None, terminate=None,
         wait_seconds=_DEFAULT_WAIT_SECONDS, emit=None,
         expected_executable=None, http_post=None, data_dir=None,
         graceful_timeout=GRACEFUL_TIMEOUT_SECONDS):
    """执行一次安全停止，返回进程退出码；dry_run 全程只读。

    确认身份后先读数据目录的 app_token，请求 ``/api/system/shutdown`` 优雅停机；
    进程未在窗口内退出或请求失败时，才回退 ``terminate_tree`` 强制终止。
    """
    emit = print if emit is None else emit
    alive = process_alive if alive is None else alive
    command_line = read_command_line if command_line is None else command_line
    port_owner = port_owned_by if port_owner is None else port_owner
    terminate = terminate_tree if terminate is None else terminate
    http_post = _post_shutdown if http_post is None else http_post
    root = os.path.abspath(project_root or PROJECT_ROOT)
    path = runtime_path or default_runtime_path(root)

    def cleanup(expected_pid=None):
        removed = _cleanup(path, expected_pid, dry_run=dry_run)
        if dry_run:
            return "；--dry-run 保留 runtime.json"
        return "；已清理" if removed else ""

    payload, reason = load_runtime(path)
    if payload is None:
        if reason == "missing":
            emit("服务未运行：未找到 runtime.json。")
        else:
            emit("runtime.json %s，已按未运行处理%s。"
                 % ("无法读取" if reason == "unreadable" else "内容损坏",
                    cleanup()))
        return EXIT_OK

    pid = runtime_pid(payload)
    if pid is None:
        emit("runtime.json 缺少有效 pid，已按未运行处理%s。" % cleanup())
        return EXIT_OK

    if pid <= 4 or pid == os.getpid():
        emit("PID %d 属于系统进程或当前脚本，拒绝终止%s。"
             % (pid, cleanup(pid)))
        return EXIT_OK

    if not alive(pid):
        emit("服务未运行：PID %d 已退出%s。"
             % (pid, cleanup(pid)))
        return EXIT_OK

    command = command_line(pid)
    if not command.strip():
        emit("无法读取 PID %d 的命令行，不能确认进程身份，拒绝终止；"
             "runtime.json 保持不动。" % pid)
        return EXIT_FAILED

    mode = str(payload.get("mode") or "").lower()
    script = find_server_script(command)
    is_desktop = mode == "desktop" or (
        not mode and payload.get("executable") and not script)
    if is_desktop:
        expected = expected_executable
        if not expected and getattr(sys, "frozen", False):
            expected = sys.executable
        location = launcher_location(command, payload, expected)
        if location == "unknown":
            emit("PID %d 的 runtime.json 未记录可信的桌面版 exe，"
                 "不能确认进程身份，拒绝终止；runtime.json 保持不动。" % pid)
            return EXIT_FAILED
        if location == "foreign":
            emit("PID %d 已被其他进程复用（命令行不是 runtime.json 记录的"
                 " AIVideoStudio.exe），拒绝终止%s。" % (pid, cleanup(pid)))
            return EXIT_OK
    else:
        location = script_location(script, root)
        if location == "foreign":
            emit("PID %d 已被其他进程复用（命令行不是本项目的 %s），"
                 "拒绝终止%s。"
                 % (pid, SERVER_SCRIPT, cleanup(pid)))
            return EXIT_OK

        if location == "relative" and sys.platform == "win32" and \
                not port_owner(pid, runtime_port(payload)):
            emit("PID %d 的命令行只有相对路径 %s，且未持有 runtime.json 记录的"
                 "端口，无法确认属于本项目，拒绝终止；runtime.json 保持不动。"
                 % (pid, SERVER_SCRIPT))
            return EXIT_FAILED

    if dry_run:
        target = (os.path.normpath(script) if script else "AIVideoStudio.exe")
        emit("校验通过：PID %d 是本项目的 %s，--dry-run 不终止、不修改。"
             % (pid, target))
        return EXIT_OK

    port = runtime_port(payload)
    directory = os.path.abspath(data_dir) if data_dir else default_data_dir(root)
    token = read_app_token(directory)
    if port and token:
        emit("正在请求优雅停机（PID %d，端口 %d）..." % (pid, port))
        try:
            requested = bool(http_post(port, token, graceful_timeout))
        except Exception:
            requested = False
        if requested:
            deadline = time.monotonic() + max(float(graceful_timeout), 0)
            while alive(pid) and time.monotonic() < deadline:
                time.sleep(0.1)
            if not alive(pid):
                removed = _remove_runtime(path, pid)
                emit("已停止视频信息提取台（PID %d，优雅停机）%s。"
                     % (pid, "，已清理 runtime.json" if removed else ""))
                return EXIT_OK
            emit("优雅停机超时，回退强制终止。")
        else:
            emit("优雅停机请求失败，回退强制终止。")

    ok, detail = terminate(pid)
    if not ok and alive(pid):
        emit("终止 PID %d 失败：%s" % (pid, detail or "taskkill 返回非零"))
        return EXIT_FAILED

    deadline = time.monotonic() + max(float(wait_seconds), 0)
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    if alive(pid):
        emit("已向 PID %d 发送终止信号，但进程仍未退出，请稍后重试。"
             % pid)
        return EXIT_FAILED

    removed = _remove_runtime(path, pid)
    emit("已停止视频信息提取台（PID %d）%s。"
         % (pid, "，已清理 runtime.json" if removed else ""))
    return EXIT_OK


def build_parser():
    parser = argparse.ArgumentParser(
        description="安全停止本机「视频信息提取台」服务")
    parser.add_argument("--dry-run", action="store_true",
                        help="只校验目标进程身份，不终止")
    parser.add_argument("--runtime", default=None,
                        help="runtime.json 路径（默认 DATA_DIR/runtime.json）")
    parser.add_argument("--wait-seconds", type=float,
                        default=_DEFAULT_WAIT_SECONDS,
                        help="等待进程退出的秒数（默认 10）")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    return stop(runtime_path=args.runtime, dry_run=args.dry_run,
                wait_seconds=args.wait_seconds)


if __name__ == "__main__":
    sys.exit(main())
