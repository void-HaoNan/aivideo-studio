# -*- coding: utf-8 -*-
"""受控外部 CLI 一键安装：只管理本软件自己安装的副本。

两个外部 CLI（抖音 ``douyin-open-cli``、B站 ``bit``）都有明确的受支持版本
（``PINNED_VERSIONS``）。用户点“一键安装”或应用升级需要对齐版本时，这里把
**锁定的支持版本**下载到独立目录 ``%LOCALAPPDATA%\\AIVideoStudio\\external-cli``，
与 winget / 官方安装渠道完全隔离：用户自装的副本绝不被静默改写。

安全边界：
- 下载后必须用 SHA256 校验和核对，校验和缺失或不匹配都**失败关闭**；
- 只替换受控目录，失败时旧副本保持原样；
- zip 在内存中解包到临时目录，再原子替换目标目录；解包忽略越界路径。

状态机：``idle → downloading → installing → done``，任何失败进入 ``error``（附
中文原因）。每个平台一把锁：安装进行中再次请求返回 409，进度通过
``progress()`` 只读查询。
"""
import hashlib
import hmac
import io
import json
import logging
import os
import posixpath
import re
import shutil
import tempfile
import threading
import time
import urllib.request
import uuid
import zipfile
from datetime import datetime, timezone

APP_NAME = "AIVideoStudio"
MANIFEST_FILENAME = "managed.json"
ENV_ROOT = "AIVIDEO_EXTERNAL_CLI_DIR"
FETCH_TIMEOUT = 60
# 启动自动升级前的小延迟：给 lifespan 收尾留出窗口，正常启动几乎无感。
STARTUP_DELAY_SECONDS = 0.2
PROGRESS_STATES = ("idle", "downloading", "installing", "done", "error")

# 应用更新时自动对齐到这些版本；不跟随上游 latest，避免未验证的新版本。
PINNED_VERSIONS = {"douyin": "1.0.12", "bili": "1.0.4"}
PLATFORMS = ("douyin", "bili")

_DOUYIN_BASE = "https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/"
_BILI_RELEASE = ("https://github.com/qwerprog/bili-tools/releases/download/"
                 "v1.0.4/")
_BILI_API = ("https://api.github.com/repos/qwerprog/bili-tools/releases/tags/"
             "v1.0.4")
# GitHub 直连在国内常被阻断；只对 bit 的 GitHub Release 资产加 ghproxy 回退，
# 抖音 CDN 直连不做代理。校验和仍强制，镜像下载不能绕过 SHA256。
GH_PROXY_PREFIX = "https://ghproxy.net/"

_log = logging.getLogger("aivideo.cli_install")


class InstallError(Exception):
    """安装失败基类；消息为中文，可直接展示给用户。"""

    category = "install_error"


class InstallBusyError(InstallError):
    category = "busy"


class ChecksumError(InstallError):
    category = "checksum"


class _Spec(object):
    __slots__ = ("platform", "directory", "exe_name", "zip_filename", "zip_url",
                 "checksum")

    def __init__(self, platform, directory, exe_name, zip_filename, zip_url,
                 checksum):
        self.platform = platform
        self.directory = directory
        self.exe_name = exe_name
        self.zip_filename = zip_filename
        self.zip_url = zip_url
        # (url, kind)：kind 为 "sums"（纯文本校验和）或 "release_body"
        #（GitHub Release JSON，从 body/assets.digest 内嵌信息里找）。
        self.checksum = tuple(checksum)


_SPECS = {
    "douyin": _Spec(
        "douyin", "douyin-open-cli", "douyin-open-cli.exe",
        "douyin-open-cli-1.0.12-windows-amd64.zip",
        _DOUYIN_BASE + "douyin-open-cli-1.0.12-windows-amd64.zip",
        [(_DOUYIN_BASE + "SHA256SUMS-1.0.12", "sums")]),
    "bili": _Spec(
        "bili", "bit", "bit.exe", "bit-v1.0.4-windows-amd64.zip",
        _BILI_RELEASE + "bit-v1.0.4-windows-amd64.zip",
        [(_BILI_RELEASE + "bit-v1.0.4-windows-amd64.zip.sha256", "sums"),
         (_BILI_RELEASE + "SHA256SUMS", "sums"),
         (_BILI_API, "release_body")]),
}


def _spec(platform):
    try:
        return _SPECS[platform]
    except KeyError:
        raise ValueError("不支持的平台：%s" % platform)


_LABELS = {"douyin": "抖音官方 CLI", "bili": "B站 CLI"}


def _label(platform):
    return _LABELS.get(platform, platform)


def zip_url(platform):
    """锁定版本的安装包地址（只读，供文档/测试核对）。"""
    return _spec(platform).zip_url


def checksum_urls(platform):
    """按尝试顺序返回校验和来源；全部找不到时安装失败关闭。"""
    return tuple(url for url, _kind in _spec(platform).checksum)


def download_urls(platform):
    """安装包下载顺序：bit 为 GitHub 直连 → ghproxy 镜像；抖音 CDN 不变。"""
    spec = _spec(platform)
    urls = [spec.zip_url]
    if spec.platform == "bili" and spec.zip_url.startswith("https://github.com/"):
        urls.append(GH_PROXY_PREFIX + spec.zip_url)
    return tuple(urls)


def _checksum_attempts(platform):
    """校验和来源顺序；GitHub Release 资产在直连失败后走 ghproxy。"""
    spec = _spec(platform)
    for url, kind in spec.checksum:
        yield url, kind
        if (spec.platform == "bili"
                and url.startswith("https://github.com/")):
            yield GH_PROXY_PREFIX + url, kind


# ------------------------------------------------------------------ 受控目录
def external_cli_root(env=None, base=None):
    """受控 CLI 根目录；显式 ``base`` 优先，其次环境变量，最后 LOCALAPPDATA。"""
    if base:
        return os.path.abspath(base)
    env = os.environ if env is None else env
    override = str(env.get(ENV_ROOT) or "").strip()
    if override:
        return os.path.abspath(os.path.expanduser(override))
    local = str(env.get("LOCALAPPDATA") or "").strip()
    if not local:
        home = str(env.get("USERPROFILE") or "").strip() or os.path.expanduser("~")
        local = os.path.join(home, "AppData", "Local")
    return os.path.abspath(os.path.join(local, APP_NAME, "external-cli"))


def managed_root(platform, env=None, base=None):
    return os.path.join(external_cli_root(env=env, base=base),
                        _spec(platform).directory)


def _exe_filename(spec):
    return spec.exe_name


def managed_exe(platform, env=None, base=None):
    """受控可执行文件路径（不保证存在）。"""
    return os.path.join(managed_root(platform, env=env, base=base),
                        _exe_filename(_spec(platform)))


def managed_cli_path(platform, env=None, base=None):
    """受控副本可执行路径；没有受控副本时返回空字符串（适配器用它做优先级）。"""
    exe = managed_exe(platform, env=env, base=base)
    return exe if os.path.isfile(exe) else ""


_MANIFEST_LOCK = threading.RLock()


def _manifest_path(env=None, base=None):
    return os.path.join(external_cli_root(env=env, base=base),
                        MANIFEST_FILENAME)


def _read_manifest(env=None, base=None):
    try:
        with open(_manifest_path(env=env, base=base), encoding="utf-8") as file:
            payload = json.load(file)
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def managed_version(platform, env=None, base=None):
    """受控副本已记录的版本；没有可执行文件或没有记录时返回 None。"""
    _spec(platform)
    if not os.path.isfile(managed_exe(platform, env=env, base=base)):
        return None
    entry = _read_manifest(env=env, base=base).get(platform)
    if not isinstance(entry, dict):
        return None
    version = str(entry.get("version") or "").strip()
    return version or None


# ------------------------------------------------------------------ 状态机与进度
_STATE_LOCK = threading.RLock()
_PROGRESS = {}
_PLATFORM_LOCKS = {platform: threading.Lock() for platform in PLATFORMS}


def _fresh_progress(platform):
    return {"state": "idle", "version": PINNED_VERSIONS[platform],
            "downloaded_bytes": 0, "total_bytes": None, "error": None}


for _platform in PLATFORMS:
    _PROGRESS[_platform] = _fresh_progress(_platform)


def reset_state(platform=None):
    """把进度重置为 idle（测试与失败重试用；不会结束正在进行的安装）。"""
    targets = PLATFORMS if platform is None else (_spec(platform).platform,)
    with _STATE_LOCK:
        for item in targets:
            _PROGRESS[item] = _fresh_progress(item)


def progress(platform):
    """只读进度快照；字段与前端契约一致。"""
    _spec(platform)
    with _STATE_LOCK:
        return dict(_PROGRESS[platform])


def install_in_progress(platform):
    _spec(platform)
    return _PLATFORM_LOCKS[platform].locked()


def _update_progress(platform, **fields):
    with _STATE_LOCK:
        current = _PROGRESS[platform]
        current.update(fields)
        return dict(current)


def _fail(platform, message):
    _update_progress(platform, state="error", error=_safe_text(message))


def _safe_text(value, limit=300):
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    return text[:limit]


# ------------------------------------------------------------------ 下载与校验
def default_fetcher(url, timeout=FETCH_TIMEOUT, on_progress=None):
    """真实 HTTP 下载 bytes；``on_progress(已下载, 总大小或 None)`` 可观测。"""
    request = urllib.request.Request(
        url, headers={"User-Agent": "AIVideoStudio/2.0 (+cli-install)"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        try:
            total = int(response.headers.get("Content-Length") or 0) or None
        except (TypeError, ValueError):
            total = None
        chunks = []
        downloaded = 0
        while True:
            chunk = response.read(64 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
            downloaded += len(chunk)
            if on_progress is not None:
                on_progress(downloaded, total)
        return b"".join(chunks)


def _fetch(fetcher, url, on_progress=None):
    fetcher = default_fetcher if fetcher is None else fetcher
    try:
        data = fetcher(url, FETCH_TIMEOUT, on_progress)
    except TypeError:
        # 兼容只接受 (url, timeout) 的注入 fetcher；进度退化为一次性汇报。
        data = fetcher(url, FETCH_TIMEOUT)
        if on_progress is not None and data:
            on_progress(len(data), len(data))
    if isinstance(data, str):
        data = data.encode("utf-8")
    return bytes(data or b"")


def _download_zip(platform, fetcher):
    spec = _spec(platform)

    def report(downloaded, total):
        _update_progress(platform, downloaded_bytes=int(downloaded or 0),
                         total_bytes=None if total is None else int(total))

    errors = []
    for index, url in enumerate(download_urls(platform)):
        if index:
            # 回退到镜像时进度重新计数，避免两段下载叠加成超过 100%。
            _update_progress(platform, downloaded_bytes=0, total_bytes=None)
        try:
            data = _fetch(fetcher, url, report)
        except Exception as exc:
            errors.append(_safe_text(exc))
            continue
        if not data:
            errors.append("空文件")
            continue
        if not zipfile.is_zipfile(io.BytesIO(data)):
            errors.append("返回内容不是有效 ZIP（可能是网络错误页）")
            continue
        _update_progress(platform, downloaded_bytes=len(data),
                         total_bytes=len(data))
        return data
    detail = "；".join(error for error in errors if error) or "无可用下载地址"
    raise InstallError("下载 %s 失败：%s" % (spec.zip_filename, detail))



_SUM_LINE = re.compile(r"^([0-9a-fA-F]{64})[ \t]+\*?(\S.*)$")
_BARE_HASH = re.compile(r"^([0-9a-fA-F]{64})$")
_BSD_SUM = re.compile(r"^SHA256\s*\((.+)\)\s*=\s*([0-9a-fA-F]{64})$", re.I)


def _checksums_from_text(text):
    """解析校验和文本，返回 ``(文件名→sha256, 裸 sha256 列表)``。

    支持 ``<sha256>  <文件名>``（GNU）、``<sha256> *<文件名>``、
    ``SHA256 (文件) = <sha256>``、单个裸哈希，以及 Release body 里常见的
    Markdown 列表/表格写法。
    """
    named, bare = {}, []
    for raw in str(text or "").replace("\r", "\n").split("\n"):
        line = raw.strip().replace("`", "").replace("\u00a0", " ")
        if not line:
            continue
        if line.startswith("|"):
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            cells = [cell for cell in cells if cell]
            hashes = [cell for cell in cells if _BARE_HASH.match(cell)]
            if hashes:
                others = [cell for cell in cells if cell not in hashes]
                name = others[-1] if others else ""
                if name:
                    named[os.path.basename(name).lower()] = hashes[0].lower()
                else:
                    bare.append(hashes[0].lower())
                continue
        line = line.lstrip("-*+ ").strip()
        match = _BSD_SUM.match(line)
        if match:
            named[os.path.basename(match.group(1)).strip().lower()] = \
                match.group(2).lower()
            continue
        match = _SUM_LINE.match(line)
        if match:
            name = match.group(2).strip().lstrip("*").strip()
            if name:
                named[os.path.basename(name).lower()] = match.group(1).lower()
            else:
                bare.append(match.group(1).lower())
            continue
        match = _BARE_HASH.match(line)
        if match:
            bare.append(match.group(1).lower())
    return named, bare


def _digest_for(text, filename):
    named, bare = _checksums_from_text(text)
    digest = named.get(os.path.basename(filename).lower())
    if digest:
        return digest
    if len(bare) == 1:
        return bare[0]
    return None


def _digest_from_release(payload, filename):
    """从 GitHub Release JSON 的 assets.digest 或 body 文本里找校验和。"""
    if not isinstance(payload, dict):
        return None
    assets = payload.get("assets")
    if isinstance(assets, list):
        wanted = os.path.basename(filename).lower()
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            if os.path.basename(str(asset.get("name") or "")).lower() != wanted:
                continue
            digest = str(asset.get("digest") or "").strip()
            if digest.lower().startswith("sha256:"):
                return digest.split(":", 1)[1].strip().lower()
    return _digest_for(payload.get("body") or "", filename)


def _expected_digest(platform, fetcher):
    """按候选顺序找锁定安装包的 SHA256；全部找不到则失败关闭。"""
    spec = _spec(platform)
    attempted = 0
    for url, kind in _checksum_attempts(platform):
        attempted += 1
        try:
            raw = _fetch(fetcher, url, None)
        except Exception:
            continue
        text = raw.decode("utf-8", "replace")
        digest = None
        if kind == "release_body":
            try:
                digest = _digest_from_release(json.loads(text),
                                              spec.zip_filename)
            except ValueError:
                digest = None
        if digest is None:
            digest = _digest_for(text, spec.zip_filename)
        if digest:
            return digest
    raise ChecksumError(
        "未找到 %s 的 SHA256 校验和（已尝试 %d 个来源），安装已中止" % (
            spec.zip_filename, attempted))


# ------------------------------------------------------------------ 解包与原子替换
def _safe_member_path(name):
    """归一 zip 成员路径；绝对路径、盘符与 ``..`` 越界成员返回空字符串。"""
    text = str(name or "").replace("\\", "/").strip()
    if not text or text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        return ""
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return ""
    return "/".join(parts)


def _find_executable(archive, spec):
    wanted = {spec.exe_name.lower()}
    if spec.exe_name.lower().endswith(".exe"):
        wanted.add(spec.exe_name[:-4].lower())
    for info in archive.infolist():
        if info.is_dir():
            continue
        path = _safe_member_path(info.filename)
        if path and posixpath.basename(path).lower() in wanted:
            return info, path
    return None, ""


def _extract(platform, data, target):
    spec = _spec(platform)
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise InstallError("安装包不是有效的 zip：%s" % _safe_text(exc))
    with archive:
        exe_info, exe_path = _find_executable(archive, spec)
        if exe_info is None:
            raise InstallError("安装包中未找到可执行文件 %s，安装已中止" %
                               spec.exe_name)
        parent = posixpath.dirname(exe_path)
        members = [(exe_info, _exe_filename(spec))]
        for info in archive.infolist():
            if info.is_dir():
                continue
            path = _safe_member_path(info.filename)
            if not path or path == exe_path:
                continue
            if parent and path.startswith(parent + "/"):
                relative = path[len(parent) + 1:]
            elif path.startswith("skills/"):
                relative = path
            else:
                continue
            if relative:
                members.append((info, relative))
        for info, relative in members:
            destination = os.path.join(target, *relative.split("/"))
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            with archive.open(info) as source, open(destination, "wb") as output:
                shutil.copyfileobj(source, output)


def _replace_managed_dir(staged, target):
    backup = None
    if os.path.isdir(target):
        backup = "%s.old-%s" % (target, uuid.uuid4().hex[:8])
        try:
            os.replace(target, backup)
        except OSError as exc:
            raise InstallError(
                "无法替换受控 CLI 目录（可能仍在运行）：%s" % _safe_text(exc))
    try:
        os.replace(staged, target)
    except OSError as exc:
        if backup is not None:
            try:
                os.replace(backup, target)
            except OSError:
                pass
        raise InstallError("写入受控 CLI 目录失败：%s" % _safe_text(exc))
    if backup is not None:
        shutil.rmtree(backup, ignore_errors=True)


def _apply_archive(platform, data, env, base):
    root = external_cli_root(env=env, base=base)
    os.makedirs(root, exist_ok=True)
    staged = tempfile.mkdtemp(
        prefix=".staging-%s-" % _spec(platform).directory, dir=root)
    try:
        _extract(platform, data, staged)
        _replace_managed_dir(staged, managed_root(platform, env=env, base=base))
    except BaseException:
        shutil.rmtree(staged, ignore_errors=True)
        raise


def _record_managed(platform, env, base, digest):
    root = external_cli_root(env=env, base=base)
    exe = managed_exe(platform, env=env, base=base)
    record = {
        "version": PINNED_VERSIONS[platform],
        "exe": os.path.relpath(exe, root).replace(os.sep, "/"),
        "sha256": digest,
        "installed_at": datetime.now(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"),
    }
    with _MANIFEST_LOCK:
        payload = _read_manifest(env=env, base=base)
        payload[platform] = record
        path = _manifest_path(env=env, base=base)
        temp = "%s.%d.tmp" % (path, threading.get_ident())
        try:
            with open(temp, "w", encoding="utf-8") as file:
                json.dump(payload, file, ensure_ascii=False, indent=2)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temp, path)
        finally:
            try:
                os.remove(temp)
            except OSError:
                pass


# ------------------------------------------------------------------ 安装入口
def _install_sync(platform, fetcher, env, base):
    spec = _spec(platform)
    pin = PINNED_VERSIONS[platform]
    _update_progress(platform, state="downloading", version=pin,
                     downloaded_bytes=0, total_bytes=None, error=None)
    data = _download_zip(platform, fetcher)
    expected = _expected_digest(platform, fetcher)
    actual = hashlib.sha256(data).hexdigest()
    if not hmac.compare_digest(actual.lower(), expected.lower()):
        raise ChecksumError(
            "%s SHA256 校验失败（期望 %s，实际 %s），安装已中止" % (
                spec.zip_filename, expected, actual))
    _update_progress(platform, state="installing")
    _apply_archive(platform, data, env, base)
    _record_managed(platform, env, base, actual)
    _update_progress(platform, state="done", downloaded_bytes=len(data),
                     total_bytes=len(data), error=None)
    return {"state": "installed", "version": pin}


def _run_install(platform, fetcher, env, base):
    try:
        return _install_sync(platform, fetcher, env, base)
    except InstallError as exc:
        _fail(platform, str(exc))
        raise
    except Exception as exc:
        message = "安装失败：%s" % _safe_text(exc)
        _log.warning("%s CLI 安装失败：%s", platform, message)
        _fail(platform, message)
        raise InstallError(message)


def _is_current(platform, env, base):
    exe = managed_exe(platform, env=env, base=base)
    return (os.path.isfile(exe)
            and managed_version(platform, env=env, base=base)
            == PINNED_VERSIONS[platform])


def install(platform, fetcher=None, env=None, base=None):
    """同步安装到锁定版本；已对齐时直接返回 installed。

    失败抛 ``InstallError`` 子类，进度进入 ``error``；旧副本保持可用。
    """
    spec = _spec(platform)
    with _PLATFORM_LOCKS[spec.platform]:
        if _is_current(spec.platform, env, base):
            _update_progress(spec.platform, state="done", error=None)
            return {"state": "installed",
                    "version": PINNED_VERSIONS[spec.platform]}
        return _run_install(spec.platform, fetcher, env, base)


def request_install(platform, fetcher=None, env=None, base=None, wait=False):
    """HTTP 端点入口：后台安装并立即返回 ``installing``。

    进行中再次请求抛 ``InstallBusyError``（端点映射 409）；已对齐版本直接返回
    ``installed``。``wait=True`` 时同步执行（测试与脚本用）。
    """
    spec = _spec(platform)
    if wait:
        return install(spec.platform, fetcher=fetcher, env=env, base=base)
    lock = _PLATFORM_LOCKS[spec.platform]
    if not lock.acquire(blocking=False):
        raise InstallBusyError("%s 正在安装中，请稍候再试" % _label(spec.platform))
    released = False
    try:
        if _is_current(spec.platform, env, base):
            _update_progress(spec.platform, state="done", error=None)
            lock.release()
            released = True
            return {"state": "installed",
                    "version": PINNED_VERSIONS[spec.platform]}
        _update_progress(spec.platform, state="downloading", downloaded_bytes=0,
                         total_bytes=None, error=None)
        thread = threading.Thread(
            target=_locked_worker,
            args=(lock, spec.platform, fetcher, env, base),
            daemon=True, name="cli-install-%s" % spec.platform)
        thread.start()
        return {"state": "installing",
                "version": PINNED_VERSIONS[spec.platform]}
    except BaseException:
        if not released:
            lock.release()
        raise


def _locked_worker(lock, platform, fetcher, env, base):
    try:
        _run_install(platform, fetcher, env, base)
    except InstallError:
        pass
    finally:
        lock.release()


def ensure_supported(data_dir=None, fetcher=None, env=None, base=None,
                     delay=None):
    """启动入口：仅当受控副本版本 ≠ 锁定的支持版本时后台重装。

    没有受控副本（用户未点过一键安装）或只有外部安装时什么都不做，返回空列表。
    返回已启动的后台线程，便于测试 join；``data_dir`` 仅为对齐启动签名。
    """
    if delay is None:
        delay = STARTUP_DELAY_SECONDS
    try:
        pending = [platform for platform in PLATFORMS
                   if _needs_update(platform, env, base)]
    except Exception:
        return []
    threads = []
    for platform in pending:
        thread = threading.Thread(
            target=_ensure_worker, args=(platform, fetcher, env, base, delay),
            daemon=True, name="cli-install-startup-%s" % platform)
        thread.start()
        threads.append(thread)
    return threads


def _needs_update(platform, env, base):
    if not os.path.isfile(managed_exe(platform, env=env, base=base)):
        return False
    return (managed_version(platform, env=env, base=base)
            != PINNED_VERSIONS[platform])


def _ensure_worker(platform, fetcher, env, base, delay):
    if delay:
        time.sleep(delay)
    try:
        install(platform, fetcher=fetcher, env=env, base=base)
    except Exception:
        pass
