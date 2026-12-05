# -*- coding: utf-8 -*-
"""抖音下载浏览器登录态：独立于官方 CLI 的第二套会话。

下载管线（``app/pipeline.py``）用数据目录下的 ``browser_profile`` 启动本机
Edge 抓取媒体。官方 ``douyin-open-cli`` 的授权令牌**不能**转换成
``douyin.com`` 网页 Cookie，因此下载浏览器必须由用户自己完成一次登录，并把
登录态持久化在这个独立 profile 里。

本模块只做两件事：

- :func:`browser_session_state`：只读检测 profile 里是否存在 ``sessionid`` /
  ``sessionid_ss`` Cookie。查询前复制到临时目录，避免与正在运行的 Edge 争锁；
  只读取 host/name，绝不读取或返回 Cookie 值。
- :func:`open_browser_login`：用持久化 profile 可见窗口打开抖音首页，让用户
  完成一次性登录。子进程不等退出（非阻塞），测试可注入 ``spawner``。
"""
import os
import shutil
import sqlite3
import subprocess
import tempfile

import env_check

PROFILE_DIRNAME = "browser_profile"
TARGET_URL = "https://www.douyin.com/"
LOGIN_COOKIE_NAMES = ("sessionid", "sessionid_ss")

READY_HINT = (
    "下载浏览器已登录：登录态保存在本机独立浏览器配置（browser_profile），"
    "登录一次长期有效；与官方 CLI 授权是两套独立会话。")
LOGIN_HINT = (
    "下载浏览器未登录：请点击“登录浏览器”完成一次抖音登录；登录态保存在本机，"
    "登录一次长期有效，与官方 CLI 授权是两套独立会话。")
PROFILE_HINT = (
    "下载浏览器尚未创建配置：首次下载或点击“登录浏览器”时会创建；登录一次后"
    "长期有效，与官方 CLI 授权相互独立。")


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


def browser_session_state(data_dir):
    """返回下载浏览器 profile 与登录态；任何读取失败都降级为未登录。"""
    profile = profile_path(data_dir)
    profile_exists = os.path.isdir(profile)
    cookie_count = 0
    cookie_path = _cookie_file(profile) if profile_exists else ""
    if cookie_path:
        try:
            cookie_count = _count_login_cookies(cookie_path)
        except (OSError, sqlite3.Error):
            cookie_count = 0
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
    }


def _default_spawner(argv):
    """启动可见浏览器窗口但不等待退出；返回值只用于测试/诊断。"""
    return subprocess.Popen(list(argv), close_fds=True)


def open_browser_login(data_dir, spawner=None):
    """用持久化 profile 打开抖音首页，供用户完成一次登录。

    ``spawner`` 只接收 argv，默认走 :func:`subprocess.Popen`，因此调用立即返回，
    不会阻塞 HTTP 请求。已登录时也允许打开，方便用户换号。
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
    return {"opened": True, "profile": profile}
