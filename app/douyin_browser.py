# -*- coding: utf-8 -*-
"""抖音下载浏览器登录态：独立于官方 CLI 的第二套会话。

下载管线（``app/pipeline.py``）用数据目录下的 ``browser_profile`` 启动本机
Edge 抓取媒体。官方 ``douyin-open-cli`` 的授权令牌**不能**转换成
``douyin.com`` 网页 Cookie，因此下载浏览器必须由用户自己完成一次登录，并把
登录态持久化在这个独立 profile 里。

本模块只做三件事：

- :func:`browser_session_state`：优先只读检测 profile 里是否存在 ``sessionid`` /
  ``sessionid_ss`` Cookie。查询前复制到临时目录，避免与正在运行的 Edge 争锁；
  只读取 host/name，绝不读取或返回 Cookie 值。Cookie 库锁库/缺失/损坏时用
  :func:`_dom_login_probe` 打开抖音页面做 DOM 备用检测（≤15 秒），结果附
  ``via``（sqlite|dom）与 ``reason``。
- :func:`open_browser_login`：用持久化 profile 可见窗口打开抖音首页，让用户
  完成一次性登录。子进程不等退出（非阻塞），测试可注入 ``spawner``。
- :func:`pin_login_window_topmost`：Windows 下用 Win32 ``SetWindowPos`` 把标题
  含“抖音 / B站登录”的登录窗口置顶；失败只返回结果，不阻断登录流程。
"""
import ctypes
import os
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time

import env_check

PROFILE_DIRNAME = "browser_profile"
TARGET_URL = "https://www.douyin.com/"
LOGIN_COOKIE_NAMES = ("sessionid", "sessionid_ss")

READY_HINT = (
    "下载浏览器已登录：已保存登录状态到本机浏览器配置，后续下载自动生效；"
    "登录一次长期有效，与官方 CLI 授权是两套独立会话。")
LOGIN_HINT = (
    "下载浏览器未登录：请点击“登录浏览器”完成一次抖音登录；登录态保存在本机，"
    "登录一次长期有效，与官方 CLI 授权是两套独立会话。")
PROFILE_HINT = (
    "下载浏览器尚未创建配置：首次下载或点击“登录浏览器”时会创建；登录一次后"
    "长期有效，与官方 CLI 授权相互独立。")

# ---------------------------------------------------------------- 登录窗口置顶
PLATFORM_WINDOWS = os.name == "nt"
LOGIN_WINDOW_TITLES = ("抖音", "B站登录", "哔哩哔哩")
_HWND_TOPMOST = -1
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_SHOWWINDOW = 0x0040

# ---------------------------------------------------------------- DOM 备用检测
DOM_PROBE_TIMEOUT = 15.0
DOM_PROBE_CACHE_TTL = 10.0
DOM_AVATAR_SELECTORS = (
    "[data-e2e='user-avatar']",
    "[data-e2e='avatar']",
    "header img[alt*='头像']",
    "img[alt*='头像']",
)
DOM_LOGGED_IN_PHRASES = ("发布作品", "我的主页", "退出登录", "私信", "消息")
DOM_LOGGED_OUT_PHRASES = (
    "扫码登录", "快速登录", "立即登录", "登录/注册", "密码登录", "验证码登录")

_dom_probe_cache = {}
_dom_probe_cache_lock = threading.Lock()


class BrowserLoginError(Exception):
    """下载浏览器错误基类；``category`` 供端点映射状态码。"""

    category = "browser_error"


class EdgeNotFoundError(BrowserLoginError):
    category = "edge_not_found"


class BrowserOpenError(BrowserLoginError):
    category = "browser_open_error"


def profile_path(data_dir):
    return os.path.join(os.path.abspath(os.fspath(data_dir)), PROFILE_DIRNAME)


def _cookie_file(profile):
    """Chromium 新版把 Cookie 放在 Default/Network；旧 profile 回退 Default。"""
    candidates = (
        os.path.join(profile, "Default", "Network", "Cookies"),
        os.path.join(profile, "Default", "Cookies"),
    )
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    return ""


def _count_login_cookies(cookie_path):
    """复制到临时文件后只读查询，返回命中的登录 Cookie 名称数（0-2）。"""
    temp_dir = tempfile.mkdtemp(prefix="aivideo-douyin-cookies-")
    try:
        copy_path = os.path.join(temp_dir, "Cookies")
        shutil.copyfile(cookie_path, copy_path)
        # SQLite WAL 模式下的最近写入可能还在 sidecar 里，一并复制后再查。
        for suffix in ("-wal", "-shm"):
            sidecar = cookie_path + suffix
            if os.path.isfile(sidecar):
                shutil.copyfile(sidecar, copy_path + suffix)
        connection = sqlite3.connect(copy_path)
        try:
            rows = connection.execute(
                "SELECT DISTINCT name FROM cookies "
                "WHERE name IN (?, ?) "
                "AND lower(host_key) LIKE ?",
                LOGIN_COOKIE_NAMES + ("%douyin.com%",)).fetchall()
        finally:
            connection.close()
        return len({row[0] for row in rows if row and row[0]})
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def classify_login_dom(text, has_indicator=False):
    """按登录指示元素或页面关键词判定登录态；无法判断时返回 ``None``。"""
    if has_indicator:
        return True
    content = str(text or "")
    if not content.strip():
        return None
    if any(phrase in content for phrase in DOM_LOGGED_IN_PHRASES):
        return True
    if any(phrase in content for phrase in DOM_LOGGED_OUT_PHRASES):
        return False
    if "登录" in content:
        return False
    if "我的" in content:
        return True
    return None


def _dom_login_probe(data_dir, timeout=DOM_PROBE_TIMEOUT):
    """用 playwright 持久化上下文打开抖音页判定登录；不可用时返回 ``None``。

    只读取页面结构/可见文字，不读取、不返回任何 Cookie 值；整体受调用方
    :func:`_run_dom_probe` 的超时约束，异常一律降级为“无法判定”。
    """
    profile = profile_path(data_dir)
    if not os.path.isdir(profile):
        return None
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return None
    budget_ms = int(max(1.0, min(float(timeout), DOM_PROBE_TIMEOUT)) * 1000)
    try:
        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                profile,
                headless=True,
                timeout=budget_ms,
                args=["--no-first-run", "--no-default-browser-check",
                      "--disable-blink-features=AutomationControlled"],
            )
            try:
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(TARGET_URL, wait_until="domcontentloaded",
                          timeout=budget_ms)
                indicator = False
                for selector in DOM_AVATAR_SELECTORS:
                    try:
                        if page.query_selector(selector) is not None:
                            indicator = True
                            break
                    except Exception:
                        continue
                try:
                    text = page.inner_text("body") or ""
                except Exception:
                    text = ""
                return classify_login_dom(text, indicator)
            finally:
                try:
                    context.close()
                except Exception:
                    pass
    except Exception:
        return None


def _run_dom_probe(probe, data_dir, timeout):
    """在守护线程里跑探测并硬性限时，返回 (verdict, reason)。"""
    budget = max(0.0, min(float(timeout), DOM_PROBE_TIMEOUT))
    box = []

    def worker():
        try:
            try:
                box.append(probe(data_dir, timeout=budget))
            except TypeError:
                box.append(probe(data_dir))
        except Exception:
            box.append(None)

    thread = threading.Thread(
        target=worker, name="aivideo-douyin-dom-probe", daemon=True)
    thread.start()
    thread.join(budget)
    if thread.is_alive():
        return None, "dom_timeout"
    if not box:
        return None, "dom_unavailable"
    return box[0], ""


def _cached_dom_probe(data_dir):
    """同一 profile 的 DOM 结果缓存 10 秒，避免状态轮询反复启动浏览器。"""
    key = os.path.abspath(os.fspath(data_dir))
    now = time.monotonic()
    with _dom_probe_cache_lock:
        hit = _dom_probe_cache.get(key)
        if hit and now - hit[0] < DOM_PROBE_CACHE_TTL:
            return hit[1]
    result = _run_dom_probe(_dom_login_probe, key, DOM_PROBE_TIMEOUT)
    with _dom_probe_cache_lock:
        _dom_probe_cache[key] = (now, result)
    return result


def browser_session_state(data_dir, dom_probe=None,
                          probe_timeout=DOM_PROBE_TIMEOUT):
    """返回 profile、登录态与检测链路（``via`` sqlite|dom，``reason``）。

    顺序：profile 不存在直接判定未创建；Cookie 库可读时以 sqlite 为准；读不到
    （锁库/缺失/损坏）才用 DOM 备用检测，绝不“简单报未登录”。任何失败都降级
    为未登录并保留原因，不抛异常。
    """
    profile = profile_path(data_dir)
    profile_exists = os.path.isdir(profile)
    cookie_count = 0
    decided = False
    via = "sqlite"
    reason = "profile_missing"
    if profile_exists:
        cookie_path = _cookie_file(profile)
        if cookie_path:
            try:
                cookie_count = _count_login_cookies(cookie_path)
                decided = True
            except (OSError, sqlite3.Error):
                reason = "cookie_unreadable"
        else:
            reason = "cookie_file_missing"
    if decided:
        reason = "cookie_found" if cookie_count > 0 else "cookie_absent"
    elif profile_exists:
        via = "dom"
        if dom_probe is None:
            verdict, probe_reason = _cached_dom_probe(data_dir)
        else:
            verdict, probe_reason = _run_dom_probe(
                dom_probe, data_dir, probe_timeout)
        if isinstance(verdict, dict):
            logged_in = bool(verdict.get("logged_in"))
            reason = str(verdict.get("reason") or (
                "dom_logged_in" if logged_in else "dom_logged_out"))
        elif verdict is True:
            logged_in = True
            reason = "dom_logged_in"
        elif verdict is False:
            logged_in = False
            reason = "dom_logged_out"
        else:
            logged_in = False
            reason = probe_reason or "dom_unavailable"
    else:
        logged_in = False
    if decided:
        logged_in = cookie_count > 0
    if logged_in:
        hint = READY_HINT
    elif profile_exists:
        hint = LOGIN_HINT
    else:
        hint = PROFILE_HINT
    return {
        "profile_exists": bool(profile_exists),
        "logged_in": bool(logged_in),
        "cookie_count": int(cookie_count),
        "hint": hint,
        "via": via,
        "reason": reason,
    }


def _title_matches_login_window(title, keywords=LOGIN_WINDOW_TITLES):
    """窗口标题含“抖音 / B站登录 / 哔哩哔哩”即视为登录窗口。"""
    value = str(title or "")
    return any(keyword in value for keyword in keywords)


def _find_window_by_title(keywords=None):
    """先按精确标题 FindWindowW，再 EnumWindows 模糊匹配；失败返回 0。"""
    if not PLATFORM_WINDOWS:
        return 0
    try:
        words = tuple(keywords or LOGIN_WINDOW_TITLES)
        user32 = ctypes.windll.user32
        user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        user32.FindWindowW.restype = ctypes.c_void_p
        user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
        user32.IsWindowVisible.restype = ctypes.c_bool
        user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [
            ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int

        # 精确标题优先：Edge 的窗口标题通常是“抖音 - Microsoft Edge”。
        for keyword in words:
            for exact in (keyword, keyword + " - Microsoft Edge",
                          keyword + " - 个人"):
                hwnd = user32.FindWindowW(None, exact)
                if hwnd and user32.IsWindowVisible(hwnd):
                    return int(hwnd)

        found = []
        enum_proc = ctypes.WINFUNCTYPE(
            ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)

        def callback(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return 1
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return 1
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            if _title_matches_login_window(buffer.value, words):
                found.append(int(hwnd))
                return 0
            return 1

        user32.EnumWindows.argtypes = [
            enum_proc, ctypes.c_void_p]
        user32.EnumWindows.restype = ctypes.c_bool
        user32.EnumWindows(enum_proc(callback), 0)
        return found[0] if found else 0
    except (OSError, AttributeError, ValueError):
        return 0


def _set_window_topmost(hwnd):
    """Win32 SetWindowPos(HWND_TOPMOST)；失败返回 False，不抛异常。"""
    if not PLATFORM_WINDOWS or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        user32.SetWindowPos.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_uint]
        user32.SetWindowPos.restype = ctypes.c_bool
        return bool(user32.SetWindowPos(
            ctypes.c_void_p(int(hwnd)),
            ctypes.c_void_p(_HWND_TOPMOST),
            0, 0, 0, 0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_SHOWWINDOW,
        ))
    except (OSError, AttributeError, ValueError):
        return False


def pin_login_window_topmost(attempts=10, interval=0.25,
                             finder=None, setter=None):
    """把标题匹配的登录窗口置顶；窗口尚未出现时短暂重试。

    返回 ``{"pinned", "hwnd", "reason"}``，所有异常在内部消化，调用方无需
    担心置顶失败影响登录。非 Windows 静默跳过（reason=not_windows）。
    """
    if not PLATFORM_WINDOWS:
        return {"pinned": False, "hwnd": 0, "reason": "not_windows"}
    find = _find_window_by_title if finder is None else finder
    apply = _set_window_topmost if setter is None else setter
    tries = max(1, int(attempts))
    for attempt in range(tries):
        try:
            hwnd = find()
        except Exception:
            hwnd = 0
        if hwnd:
            try:
                pinned = bool(apply(hwnd))
            except Exception:
                pinned = False
            if pinned:
                return {"pinned": True, "hwnd": int(hwnd),
                        "reason": "topmost_set"}
        if attempt + 1 < tries:
            try:
                time.sleep(max(0.0, float(interval)))
            except Exception:
                pass
    return {"pinned": False, "hwnd": 0, "reason": "window_not_found"}


def _default_spawner(argv):
    """启动可见浏览器窗口但不等待退出；返回值只用于测试/诊断。"""
    return subprocess.Popen(list(argv), close_fds=True)


def open_browser_login(data_dir, spawner=None):
    """用持久化 profile 打开抖音首页，供用户完成一次登录。

    ``spawner`` 只接收 argv，默认走 :func:`subprocess.Popen`，因此调用立即返回，
    不会阻塞 HTTP 请求。已登录时也允许打开，方便用户换号。窗口出现后尝试
    置顶（仅 Windows，失败不阻断）。
    """
    edge = env_check._find_edge()
    if not edge:
        raise EdgeNotFoundError(
            "未检测到 Microsoft Edge，无法打开下载浏览器登录页。请先安装 Edge，"
            "或继续手动粘贴作品链接导入。")
    profile = profile_path(data_dir)
    try:
        os.makedirs(profile, exist_ok=True)
    except OSError as exc:
        raise BrowserOpenError("无法创建下载浏览器配置目录：%s" % exc)
    argv = [
        edge,
        "--user-data-dir=" + profile,
        "--no-first-run",
        "--no-default-browser-check",
        TARGET_URL,
    ]
    spawn = _default_spawner if spawner is None else spawner
    try:
        spawn(argv)
    except (OSError, subprocess.SubprocessError) as exc:
        raise BrowserOpenError("无法启动下载浏览器：%s" % exc)
    try:
        pin_login_window_topmost()
    except Exception:
        pass
    return {"opened": True, "profile": profile}
