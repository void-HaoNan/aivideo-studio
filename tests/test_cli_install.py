# -*- coding: utf-8 -*-
"""受控 CLI 一键安装（app/cli_install.py）与安装端点的契约回归。

全部离线：zip 在内存构造，下载与校验和都注入内存 fetcher；HTTP 端点走进程内
ASGI 调用，不启动服务、不联网、不调用真实 CLI，也不读写生产目录。

覆盖的安全边界：
- 只装“本软件受控副本”（%LOCALAPPDATA%\\AIVideoStudio\\external-cli），
  外部 winget/官方安装绝不改写；
- 下载必须通过 SHA256 校验，缺校验和或校验不匹配一律失败关闭；
- 版本不符时启动自动更新，且旧副本在失败时保持可用。
"""
import asyncio
import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "app")):
    if path not in sys.path:
        sys.path.insert(0, path)

import bili_tools
import cli_install
import cli_versions
import db
import main


# ------------------------------------------------------------------ 内存 zip / fetcher
DOUYIN_ZIP = ("https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/"
              "douyin-open-cli-1.0.12-windows-amd64.zip")
DOUYIN_SUMS = ("https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/"
               "SHA256SUMS-1.0.12")
BILI_ZIP = ("https://github.com/qwerprog/bili-tools/releases/download/v1.0.4/"
            "bit-v1.0.4-windows-amd64.zip")
BILI_SIDECAR = BILI_ZIP + ".sha256"
BILI_SUMS = ("https://github.com/qwerprog/bili-tools/releases/download/v1.0.4/"
             "SHA256SUMS")
BILI_RELEASE_API = ("https://api.github.com/repos/qwerprog/bili-tools/releases/"
                    "tags/v1.0.4")

DOUYIN_EXE_MEMBER = ("douyin-open-cli-1.0.12-windows-amd64/"
                     "douyin-open-cli.exe")
BILI_EXE_MEMBER = "bit-v1.0.4-windows-amd64/bit.exe"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _zip(members):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def _douyin_archive(exe=b"MZ-douyin-new"):
    return _zip({
        DOUYIN_EXE_MEMBER: exe,
        "skills/douyin/SKILL.md": b"# douyin skill",
    })


def _bili_archive(exe=b"MZ-bit-new"):
    return _zip({BILI_EXE_MEMBER: exe, "LICENSE": b"MIT"})


class _StaticFetcher:
    """按 URL 返回 bytes/str；未登记的 URL 抛 OSError（模拟 404/断网）。"""

    def __init__(self, routes):
        self.routes = dict(routes)
        self.calls = []

    def __call__(self, url, timeout=None, on_progress=None):
        self.calls.append(url)
        value = self.routes.get(url)
        if value is None:
            raise OSError("no route: %s" % url)
        if isinstance(value, Exception):
            raise value
        if isinstance(value, str):
            value = value.encode("utf-8")
        if on_progress is not None:
            on_progress(len(value), len(value))
        return value


def _douyin_routes(archive, checksum=None):
    return {
        DOUYIN_ZIP: archive,
        DOUYIN_SUMS: checksum if checksum is not None else (
            "%s  douyin-open-cli-1.0.12-windows-amd64.zip\n" % _sha(archive)),
    }


def _bili_routes(archive, sidecar=True, release_body=None):
    routes = {BILI_ZIP: archive}
    if sidecar:
        routes[BILI_SIDECAR] = "%s  bit-v1.0.4-windows-amd64.zip\n" % _sha(archive)
    if release_body is not None:
        routes[BILI_RELEASE_API] = json.dumps({"tag_name": "v1.0.4",
                                               "body": release_body})
    return routes


def _write_managed(base, platform, version, exe_bytes=b"MZ-old"):
    os.makedirs(cli_install.managed_root(platform, base=base), exist_ok=True)
    with open(cli_install.managed_exe(platform, base=base), "wb") as file:
        file.write(exe_bytes)
    path = os.path.join(base, cli_install.MANIFEST_FILENAME)
    payload = {}
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as file:
            payload = json.load(file)
    payload[platform] = {"version": version}
    with open(path, "w", encoding="utf-8") as file:
        json.dump(payload, file)


class _Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="cli-install-")
        self.addCleanup(self.temp.cleanup)
        self.base = os.path.join(self.temp.name, "external-cli")
        cli_install.reset_state()
        self.addCleanup(cli_install.reset_state)


# ------------------------------------------------------------------ 常量与路径
class ConstantsTests(unittest.TestCase):
    def test_pinned_versions_are_locked(self):
        self.assertEqual(cli_install.PINNED_VERSIONS,
                         {"douyin": "1.0.12", "bili": "1.0.4"})

    def test_download_urls(self):
        self.assertEqual(cli_install.zip_url("douyin"), DOUYIN_ZIP)
        self.assertEqual(tuple(cli_install.checksum_urls("douyin")),
                         (DOUYIN_SUMS,))
        self.assertEqual(cli_install.zip_url("bili"), BILI_ZIP)
        candidates = tuple(cli_install.checksum_urls("bili"))
        self.assertEqual(candidates[0], BILI_SIDECAR)
        self.assertIn(BILI_SUMS, candidates)
        self.assertIn(BILI_RELEASE_API, candidates)


class ManagedPathTests(_Base):
    def test_default_root_under_localappdata(self):
        root = cli_install.external_cli_root(env={"LOCALAPPDATA": self.temp.name})
        self.assertEqual(
            root, os.path.join(self.temp.name, "AIVideoStudio", "external-cli"))

    def test_env_root_override(self):
        root = cli_install.external_cli_root(env={
            "LOCALAPPDATA": self.temp.name,
            "AIVIDEO_EXTERNAL_CLI_DIR": self.base})
        self.assertEqual(root, os.path.abspath(self.base))

    def test_managed_layout(self):
        self.assertEqual(os.path.basename(
            cli_install.managed_root("douyin", base=self.base)),
            "douyin-open-cli")
        self.assertEqual(os.path.basename(
            cli_install.managed_exe("douyin", base=self.base)),
            "douyin-open-cli.exe")
        self.assertEqual(os.path.basename(
            cli_install.managed_root("bili", base=self.base)), "bit")
        self.assertEqual(os.path.basename(
            cli_install.managed_exe("bili", base=self.base)), "bit.exe")

    def test_no_managed_copy_means_no_version_and_no_path(self):
        self.assertIsNone(cli_install.managed_version("douyin", base=self.base))
        self.assertEqual(
            cli_install.managed_cli_path("douyin", base=self.base), "")

    def test_progress_defaults_to_idle(self):
        self.assertEqual(cli_install.progress("bili"), {
            "state": "idle", "version": "1.0.4", "downloaded_bytes": 0,
            "total_bytes": None, "error": None})
        self.assertFalse(cli_install.install_in_progress("bili"))


# ------------------------------------------------------------------ 安装成功路径
class InstallSuccessTests(_Base):
    def test_douyin_success_places_executable_skills_and_manifest(self):
        archive = _douyin_archive()
        fetcher = _StaticFetcher(_douyin_routes(archive))
        result = cli_install.install("douyin", fetcher=fetcher, base=self.base)
        self.assertEqual(result, {"state": "installed", "version": "1.0.12"})

        exe = cli_install.managed_exe("douyin", base=self.base)
        self.assertTrue(os.path.isfile(exe))
        with open(exe, "rb") as file:
            self.assertEqual(file.read(), b"MZ-douyin-new")
        skill = os.path.join(cli_install.managed_root("douyin", base=self.base),
                             "skills", "douyin", "SKILL.md")
        self.assertTrue(os.path.isfile(skill))
        self.assertEqual(cli_install.managed_version("douyin", base=self.base),
                         "1.0.12")
        self.assertEqual(cli_install.managed_cli_path("douyin", base=self.base),
                         exe)
        with open(os.path.join(self.base, cli_install.MANIFEST_FILENAME),
                  encoding="utf-8") as file:
            manifest = json.load(file)
        self.assertEqual(manifest["douyin"]["version"], "1.0.12")
        self.assertEqual(manifest["douyin"]["sha256"], _sha(archive))

        state = cli_install.progress("douyin")
        self.assertEqual(state["state"], "done")
        self.assertEqual(state["downloaded_bytes"], len(archive))
        self.assertEqual(state["total_bytes"], len(archive))
        self.assertIsNone(state["error"])

    def test_bili_success_uses_sidecar_checksum(self):
        archive = _bili_archive()
        fetcher = _StaticFetcher(_bili_routes(archive))
        result = cli_install.install("bili", fetcher=fetcher, base=self.base)
        self.assertEqual(result, {"state": "installed", "version": "1.0.4"})
        exe = cli_install.managed_exe("bili", base=self.base)
        self.assertTrue(os.path.isfile(exe))
        self.assertEqual(cli_install.managed_version("bili", base=self.base),
                         "1.0.4")
        self.assertIn(BILI_SIDECAR, fetcher.calls)
        self.assertEqual(cli_install.progress("bili")["state"], "done")

    def test_bili_checksum_found_in_release_body(self):
        archive = _bili_archive()
        body = ("## SHA256\n\n- `%s`  bit-v1.0.4-windows-amd64.zip\n" %
                _sha(archive))
        fetcher = _StaticFetcher(_bili_routes(archive, sidecar=False,
                                              release_body=body))
        cli_install.install("bili", fetcher=fetcher, base=self.base)
        self.assertTrue(os.path.isfile(
            cli_install.managed_exe("bili", base=self.base)))
        self.assertIn(BILI_RELEASE_API, fetcher.calls)

    def test_checksum_lookup_matches_the_requested_filename(self):
        archive = _douyin_archive()
        decoy = "%s  another-build.zip\n" % ("0" * 64)
        fetcher = _StaticFetcher(
            _douyin_routes(archive, checksum=decoy + "%s  "
                           "douyin-open-cli-1.0.12-windows-amd64.zip\n" %
                           _sha(archive)))
        cli_install.install("douyin", fetcher=fetcher, base=self.base)
        self.assertEqual(cli_install.managed_version("douyin", base=self.base),
                         "1.0.12")

    def test_second_install_is_a_noop_when_pinned(self):
        archive = _douyin_archive()
        cli_install.install("douyin",
                            fetcher=_StaticFetcher(_douyin_routes(archive)),
                            base=self.base)
        boom = _StaticFetcher({})
        result = cli_install.install("douyin", fetcher=boom, base=self.base)
        self.assertEqual(result, {"state": "installed", "version": "1.0.12"})
        self.assertEqual(boom.calls, [])

    def test_staging_directory_is_cleaned_up(self):
        cli_install.install("douyin",
                            fetcher=_StaticFetcher(
                                _douyin_routes(_douyin_archive())),
                            base=self.base)
        leftovers = [name for name in os.listdir(self.base)
                     if name.startswith(".staging")]
        self.assertEqual(leftovers, [])


# ------------------------------------------------------------------ 失败关闭
class InstallFailureTests(_Base):
    def test_checksum_mismatch_fails_closed(self):
        archive = _douyin_archive()
        fetcher = _StaticFetcher(
            _douyin_routes(archive,
                           checksum="%s  douyin-open-cli-1.0.12-windows-amd64"
                                    ".zip\n" % ("1" * 64)))
        with self.assertRaises(cli_install.ChecksumError) as caught:
            cli_install.install("douyin", fetcher=fetcher, base=self.base)
        self.assertIn("校验", str(caught.exception))
        self.assertFalse(os.path.exists(
            cli_install.managed_exe("douyin", base=self.base)))
        self.assertIsNone(cli_install.managed_version("douyin", base=self.base))
        state = cli_install.progress("douyin")
        self.assertEqual(state["state"], "error")
        self.assertTrue(state["error"])

    def test_missing_checksum_fails_closed(self):
        archive = _bili_archive()
        fetcher = _StaticFetcher({BILI_ZIP: archive})
        with self.assertRaises(cli_install.ChecksumError) as caught:
            cli_install.install("bili", fetcher=fetcher, base=self.base)
        message = str(caught.exception)
        self.assertIn("校验和", message)
        self.assertFalse(os.path.exists(
            cli_install.managed_exe("bili", base=self.base)))

    def test_checksum_sums_without_matching_entry_fails_closed(self):
        archive = _bili_archive()
        fetcher = _StaticFetcher(_bili_routes(
            archive, sidecar=False,
            release_body="%s  unrelated.zip\n" % _sha(archive)))
        with self.assertRaises(cli_install.ChecksumError):
            cli_install.install("bili", fetcher=fetcher, base=self.base)

    def test_download_failure_is_reported(self):
        with self.assertRaises(cli_install.InstallError) as caught:
            cli_install.install("douyin", fetcher=_StaticFetcher({}),
                                base=self.base)
        self.assertIn("下载", str(caught.exception))
        self.assertEqual(cli_install.progress("douyin")["state"], "error")

    def test_archive_without_executable_fails(self):
        archive = _zip({"README.md": b"no binary here"})
        fetcher = _StaticFetcher(_douyin_routes(archive))
        with self.assertRaises(cli_install.InstallError) as caught:
            cli_install.install("douyin", fetcher=fetcher, base=self.base)
        self.assertIn("可执行文件", str(caught.exception))
        self.assertFalse(os.path.isdir(
            cli_install.managed_root("douyin", base=self.base)))

    def test_zip_slip_member_is_not_written_outside(self):
        archive = _zip({
            DOUYIN_EXE_MEMBER: b"MZ-douyin-new",
            "../../evil.txt": b"pwned",
        })
        fetcher = _StaticFetcher(_douyin_routes(archive))
        cli_install.install("douyin", fetcher=fetcher, base=self.base)
        self.assertFalse(os.path.exists(os.path.join(self.temp.name,
                                                     "evil.txt")))

    def test_failed_upgrade_keeps_previous_copy_usable(self):
        _write_managed(self.base, "douyin", "1.0.11", b"MZ-old")
        archive = _douyin_archive()
        fetcher = _StaticFetcher(
            _douyin_routes(archive,
                           checksum="%s  douyin-open-cli-1.0.12-windows-amd64"
                                    ".zip\n" % ("2" * 64)))
        with self.assertRaises(cli_install.ChecksumError):
            cli_install.install("douyin", fetcher=fetcher, base=self.base)
        with open(cli_install.managed_exe("douyin", base=self.base), "rb") as f:
            self.assertEqual(f.read(), b"MZ-old")
        self.assertEqual(cli_install.managed_version("douyin", base=self.base),
                         "1.0.11")


# ------------------------------------------------------------------ 异步与并发
class InstallConcurrencyTests(_Base):
    def test_request_install_reports_installing_then_done(self):
        archive = _douyin_archive()
        started = threading.Event()
        release = threading.Event()

        def slow_fetcher(url, timeout=None, on_progress=None):
            if url == DOUYIN_ZIP:
                started.set()
                self.assertTrue(release.wait(10))
                return archive
            return ("%s  douyin-open-cli-1.0.12-windows-amd64.zip\n" %
                    _sha(archive)).encode("utf-8")

        result = cli_install.request_install("douyin", fetcher=slow_fetcher,
                                             base=self.base)
        self.assertEqual(result, {"state": "installing", "version": "1.0.12"})
        self.assertTrue(started.wait(10))
        self.assertTrue(cli_install.install_in_progress("douyin"))
        self.assertEqual(cli_install.progress("douyin")["state"],
                         "downloading")
        release.set()
        deadline = time.time() + 10
        while time.time() < deadline:
            state = cli_install.progress("douyin")["state"]
            if state in ("done", "error"):
                break
            time.sleep(0.01)
        self.assertEqual(cli_install.progress("douyin")["state"], "done")
        self.assertTrue(os.path.isfile(
            cli_install.managed_exe("douyin", base=self.base)))

        again = cli_install.request_install("douyin",
                                            fetcher=_StaticFetcher({}),
                                            base=self.base)
        self.assertEqual(again, {"state": "installed", "version": "1.0.12"})
        # 已对齐的短路分支同样必须释放平台锁，否则后续安装会永久卡住。
        self.assertFalse(cli_install.install_in_progress("douyin"))

    def test_concurrent_install_raises_busy(self):
        archive = _douyin_archive()
        started = threading.Event()
        release = threading.Event()
        errors = []

        def slow_fetcher(url, timeout=None, on_progress=None):
            if url == DOUYIN_ZIP:
                started.set()
                self.assertTrue(release.wait(10))
                return archive
            return ("%s  douyin-open-cli-1.0.12-windows-amd64.zip\n" %
                    _sha(archive)).encode("utf-8")

        def run():
            try:
                cli_install.install("douyin", fetcher=slow_fetcher,
                                    base=self.base)
            except Exception as exc:  # pragma: no cover - 失败时给断言用
                errors.append(exc)

        worker = threading.Thread(target=run)
        worker.start()
        try:
            self.assertTrue(started.wait(10))
            with self.assertRaises(cli_install.InstallBusyError):
                cli_install.request_install("douyin",
                                            fetcher=slow_fetcher,
                                            base=self.base)
        finally:
            release.set()
            worker.join(10)
        self.assertEqual(errors, [])
        self.assertTrue(os.path.isfile(
            cli_install.managed_exe("douyin", base=self.base)))


# ------------------------------------------------------------------ 启动自动更新
class EnsureSupportedTests(_Base):
    def test_upgrades_outdated_managed_copy(self):
        _write_managed(self.base, "bili", "1.0.3", b"MZ-old-bit")
        archive = _bili_archive()
        fetcher = _StaticFetcher(_bili_routes(archive))
        threads = cli_install.ensure_supported(None, fetcher=fetcher,
                                               base=self.base, delay=0)
        self.assertEqual(len(threads), 1)
        for thread in threads:
            thread.join(10)
        self.assertEqual(cli_install.managed_version("bili", base=self.base),
                         "1.0.4")
        with open(cli_install.managed_exe("bili", base=self.base), "rb") as file:
            self.assertEqual(file.read(), b"MZ-bit-new")
        self.assertEqual(cli_install.progress("bili")["state"], "done")

    def test_skips_when_managed_copy_is_pinned(self):
        _write_managed(self.base, "bili", "1.0.4", b"MZ-pinned")
        boom = _StaticFetcher({})
        threads = cli_install.ensure_supported(None, fetcher=boom,
                                               base=self.base, delay=0)
        self.assertEqual(threads, [])
        self.assertEqual(boom.calls, [])

    def test_never_touches_external_install(self):
        external = os.path.join(self.temp.name, "Microsoft", "WinGet", "Links",
                                "bit.exe")
        os.makedirs(os.path.dirname(external))
        with open(external, "wb") as file:
            file.write(b"external-bit")
        env = {"LOCALAPPDATA": self.temp.name, "USERPROFILE": self.temp.name}
        boom = _StaticFetcher({})
        threads = cli_install.ensure_supported(None, fetcher=boom, env=env,
                                               delay=0)
        self.assertEqual(threads, [])
        self.assertEqual(boom.calls, [])
        self.assertFalse(os.path.exists(
            os.path.join(self.temp.name, "AIVideoStudio", "external-cli")))
        with open(external, "rb") as file:
            self.assertEqual(file.read(), b"external-bit")
        self.assertEqual(
            bili_tools.cli_path(env=env, which=lambda name: external),
            external)

    def test_no_managed_copy_means_no_background_work(self):
        threads = cli_install.ensure_supported(
            None, fetcher=_StaticFetcher({}), base=self.base, delay=0)
        self.assertEqual(threads, [])
        self.assertFalse(os.path.exists(self.base))


# ------------------------------------------------------------------ HTTP 端点
def _scope(method="GET", path="/api/x", headers=None, query_string=b""):
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": query_string,
        "root_path": "",
        "headers": headers or [],
        "server": ("127.0.0.1", 8000),
        "client": ("127.0.0.1", 12345),
    }


async def _asgi_call(method="GET", path="/api/x", headers=None,
                     query_string=b""):
    messages = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    await main.app(_scope(method=method, path=path, headers=headers,
                          query_string=query_string), receive, send)
    status = next(m["status"] for m in messages
                  if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in messages
                    if m["type"] == "http.response.body")
    return status, body


class _ApiBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="cli-install-api-")
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        self.old_base = main.BASE
        db.DB_PATH = os.path.join(self.temp.name, "data", "app.db")
        main.BASE = self.temp.name
        self.addCleanup(self._restore)
        db.init()
        self.env = mock.patch.dict(os.environ, {
            main.APP_TOKEN_ENV: "test-token",
            "AIVIDEO_EXTERNAL_CLI_DIR": os.path.join(self.temp.name,
                                                     "external-cli"),
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        cli_install.reset_state()
        self.addCleanup(cli_install.reset_state)
        self.token_headers = [
            (b"host", b"127.0.0.1:8000"),
            (b"x-app-token", b"test-token"),
        ]

    def _restore(self):
        db.DB_PATH = self.old_db_path
        main.BASE = self.old_base

    def _request(self, method, path, authorized=True):
        headers = list(self.token_headers) if authorized else [
            (b"host", b"127.0.0.1:8000")]
        status, body = asyncio.run(_asgi_call(
            method=method, path=path, headers=headers))
        try:
            payload = json.loads(body.decode("utf-8"))
        except ValueError:
            payload = body.decode("utf-8", "replace")
        return status, payload

    def _get(self, path, authorized=True):
        return self._request("GET", path, authorized=authorized)

    def _post(self, path, authorized=True):
        return self._request("POST", path, authorized=authorized)


INSTALL_ENDPOINTS = (
    ("douyin", "/api/douyin/official/install",
     "/api/douyin/official/install/progress"),
    ("bili", "/api/bili/install", "/api/bili/install/progress"),
)


class InstallEndpointTests(_ApiBase):
    def test_install_and_progress_require_app_token(self):
        for _platform, install_path, progress_path in INSTALL_ENDPOINTS:
            with self.subTest(path=install_path):
                status, _ = self._post(install_path, authorized=False)
                self.assertEqual(status, 403)
            with self.subTest(path=progress_path):
                status, _ = self._get(progress_path, authorized=False)
                self.assertEqual(status, 403)

    def test_install_returns_installing(self):
        for platform, install_path, _progress in INSTALL_ENDPOINTS:
            with self.subTest(platform=platform):
                expected = {"state": "installing",
                            "version": cli_install.PINNED_VERSIONS[platform]}
                with mock.patch.object(cli_install, "request_install",
                                       return_value=expected) as called:
                    status, payload = self._post(install_path)
                self.assertEqual(status, 200)
                self.assertEqual(payload, expected)
                called.assert_called_once_with(platform)

    def test_install_returns_installed_when_pinned(self):
        expected = {"state": "installed", "version": "1.0.4"}
        with mock.patch.object(cli_install, "request_install",
                               return_value=expected):
            status, payload = self._post("/api/bili/install")
        self.assertEqual(status, 200)
        self.assertEqual(payload, expected)

    def test_install_endpoint_completes_with_injected_fetcher(self):
        archive = _douyin_archive()
        fetcher = _StaticFetcher(_douyin_routes(archive))
        with mock.patch.object(cli_install, "default_fetcher", fetcher):
            status, payload = self._post("/api/douyin/official/install")
            self.assertEqual(status, 200)
            self.assertEqual(payload, {"state": "installing",
                                       "version": "1.0.12"})
            deadline = time.time() + 10
            while time.time() < deadline:
                if cli_install.progress("douyin")["state"] in ("done",
                                                               "error"):
                    break
                time.sleep(0.01)
        self.assertEqual(cli_install.progress("douyin")["state"], "done")
        self.assertTrue(os.path.isfile(
            cli_install.managed_exe("douyin")))

        status, updates = self._get("/api/system/cli-updates")
        self.assertEqual(status, 200)
        self.assertEqual(updates["douyin"]["supported_version"], "1.0.12")
        self.assertEqual(updates["douyin"]["managed_version"], "1.0.12")
        self.assertFalse(updates["douyin"]["install_in_progress"])

    def test_busy_install_is_409(self):
        with mock.patch.object(
                cli_install, "request_install",
                side_effect=cli_install.InstallBusyError("正在安装中，请稍候")):
            status, payload = self._post("/api/douyin/official/install")
        self.assertEqual(status, 409)
        self.assertIn("安装中", payload["detail"])

    def test_install_failure_is_502(self):
        with mock.patch.object(
                cli_install, "request_install",
                side_effect=cli_install.ChecksumError("SHA256 校验失败，安装已中止")):
            status, payload = self._post("/api/bili/install")
        self.assertEqual(status, 502)
        self.assertIn("校验", payload["detail"])

    def test_progress_payload_is_forwarded(self):
        expected = {"state": "downloading", "version": "1.0.12",
                    "downloaded_bytes": 10, "total_bytes": 100,
                    "error": None}
        for platform, _install_path, progress_path in INSTALL_ENDPOINTS:
            with self.subTest(platform=platform):
                with mock.patch.object(cli_install, "progress",
                                       return_value=expected) as called:
                    status, payload = self._get(progress_path)
                self.assertEqual(status, 200)
                self.assertEqual(payload, expected)
                called.assert_called_once_with(platform)


class CliUpdatesPayloadTests(_ApiBase):
    def test_payload_includes_supported_managed_and_progress_fields(self):
        cache = cli_versions.build_payload(
            {"douyin": "1.0.12", "bili": None},
            {"douyin": "1.0.13", "bili": "1.0.4"}, now=1700000000)
        managed = {"douyin": "1.0.12", "bili": None}
        in_progress = {"douyin": False, "bili": True}
        with mock.patch.object(cli_versions, "current", return_value=cache), \
                mock.patch.object(cli_install, "managed_version",
                                  side_effect=lambda platform: managed[platform]), \
                mock.patch.object(cli_install, "install_in_progress",
                                  side_effect=lambda platform:
                                  in_progress[platform]):
            status, payload = self._get("/api/system/cli-updates")

        self.assertEqual(status, 200)
        self.assertEqual(payload["douyin"]["supported_version"], "1.0.12")
        self.assertEqual(payload["bili"]["supported_version"], "1.0.4")
        self.assertEqual(payload["douyin"]["managed_version"], "1.0.12")
        self.assertIsNone(payload["bili"]["managed_version"])
        self.assertFalse(payload["douyin"]["install_in_progress"])
        self.assertTrue(payload["bili"]["install_in_progress"])
        # update_available 仍是对“最新版”的语义，不受安装字段影响。
        self.assertTrue(payload["douyin"]["update_available"])
        self.assertFalse(payload["bili"]["update_available"])
        self.assertEqual(payload["checked_at"], "2023-11-14T22:13:20Z")
        # 缓存结构不被扩展字段污染。
        self.assertNotIn("supported_version", cache["douyin"])
        self.assertNotIn("managed_version", cache["bili"])

    def test_payload_without_cache_entry_still_has_install_fields(self):
        with mock.patch.object(cli_versions, "current",
                               return_value={"checked_at": None}):
            status, payload = self._get("/api/system/cli-updates")
        self.assertEqual(status, 200)
        self.assertEqual(payload["bili"]["supported_version"], "1.0.4")
        self.assertIsNone(payload["bili"]["managed_version"])
        self.assertFalse(payload["bili"]["install_in_progress"])


class LifespanEnsureSupportedTests(_ApiBase):
    def test_lifespan_starts_managed_cli_check(self):
        handle = object()
        with mock.patch.object(main, "_startup"), \
                mock.patch.object(main.worker, "shutdown"), \
                mock.patch.object(cli_versions, "start_check",
                                  return_value=handle), \
                mock.patch.object(cli_versions, "stop_check"), \
                mock.patch.object(cli_install, "ensure_supported") as ensure:
            async def run():
                async with main._lifespan(main.app):
                    pass
            asyncio.run(run())
        ensure.assert_called_once_with(main._data_dir())


if __name__ == "__main__":
    unittest.main()


class DownloadMirrorFallbackTests(unittest.TestCase):
    """国内镜像：bit 包 direct→ghproxy，HF 模型走 hf-mirror（env 可覆盖）。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="cli-mirror-")
        self.addCleanup(self.temp.cleanup)

    def test_bili_uses_working_ghproxy_net_mirror(self):
        self.assertEqual(cli_install.GH_PROXY_PREFIX, "https://ghproxy.net/")

    def test_bili_html_error_page_falls_back_to_mirror_instead_of_checksum_failure(self):
        archive = _bili_archive()
        proxied = cli_install.GH_PROXY_PREFIX + BILI_ZIP
        fetcher = _StaticFetcher({
            BILI_ZIP: b"<html><body>network blocked</body></html>",
            proxied: archive,
            BILI_SIDECAR: "%s  bit-v1.0.4-windows-amd64.zip\n" % _sha(archive),
        })

        result = cli_install.install("bili", fetcher=fetcher, base=self.temp.name)

        self.assertEqual(result["state"], "installed")
        self.assertEqual(fetcher.calls[:2], [BILI_ZIP, proxied])
        self.assertTrue(os.path.isfile(
            cli_install.managed_exe("bili", base=self.temp.name)))

    def test_bili_direct_failure_falls_back_to_ghproxy(self):
        archive = _bili_archive()
        proxied = cli_install.GH_PROXY_PREFIX + BILI_ZIP
        fetcher = _StaticFetcher({
            BILI_ZIP: OSError("connection reset"),
            proxied: archive,
            BILI_SIDECAR: "%s  bit-v1.0.4-windows-amd64.zip\n" % _sha(archive),
        })
        result = cli_install.install("bili", fetcher=fetcher,
                                     base=self.temp.name)
        self.assertEqual(result["state"], "installed")
        self.assertEqual(fetcher.calls[:2], [BILI_ZIP, proxied])
        self.assertTrue(os.path.isfile(
            cli_install.managed_exe("bili", base=self.temp.name)))

    def test_bili_checksum_lookup_also_falls_back_to_ghproxy(self):
        archive = _bili_archive()
        proxied_sum = cli_install.GH_PROXY_PREFIX + BILI_SIDECAR
        fetcher = _StaticFetcher({
            BILI_ZIP: archive,
            BILI_SIDECAR: OSError("dns blocked"),
            proxied_sum: "%s  bit-v1.0.4-windows-amd64.zip\n" % _sha(archive),
        })
        result = cli_install.install("bili", fetcher=fetcher,
                                     base=self.temp.name)
        self.assertEqual(result["state"], "installed")
        self.assertIn(proxied_sum, fetcher.calls)

    def test_ghproxy_checksum_still_fails_closed_on_mismatch(self):
        archive = _bili_archive()
        proxied = cli_install.GH_PROXY_PREFIX + BILI_ZIP
        fetcher = _StaticFetcher({
            BILI_ZIP: OSError("connection reset"),
            proxied: archive,
            BILI_SIDECAR: "%s  bit-v1.0.4-windows-amd64.zip\n" % ("0" * 64),
        })
        with self.assertRaises(cli_install.ChecksumError):
            cli_install.install("bili", fetcher=fetcher, base=self.temp.name)
        self.assertFalse(os.path.isfile(
            cli_install.managed_exe("bili", base=self.temp.name)))

    def test_douyin_has_no_ghproxy_fallback(self):
        self.assertEqual(cli_install.download_urls("douyin"), (DOUYIN_ZIP,))
        self.assertEqual(cli_install.download_urls("bili"),
                         (BILI_ZIP, cli_install.GH_PROXY_PREFIX + BILI_ZIP))


class _FakeModelResponse:
    def __init__(self, data):
        self.data = data
        self.headers = {"Content-Length": str(len(data))}

    def read(self, size=-1):
        if size is None or size < 0:
            chunk, self.data = self.data, b""
            return chunk
        chunk, self.data = self.data[:size], self.data[size:]
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class HfMirrorTests(unittest.TestCase):
    def setUp(self):
        import model_manager
        self.model_manager = model_manager
        self.temp = tempfile.TemporaryDirectory(prefix="hf-mirror-")
        self.addCleanup(self.temp.cleanup)

    def _catalog(self, data):
        return {"segmentation": {
            "filename": "segmentation.onnx",
            "url": ("https://huggingface.co/example/repo/resolve/rev/"
                    "segmentation.onnx"),
            "sha256": _sha(data),
            "size_bytes": len(data),
        }}

    def _run(self, env):
        calls = []

        def fake_urlopen(request, timeout=None):
            calls.append(request.full_url)
            return _FakeModelResponse(self.payload)

        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            result = self.model_manager.download_diarization_models(
                self.temp.name, consent_accepted=True,
                catalog=self._catalog(self.payload))
        return calls, result

    def test_diarization_download_defaults_to_hf_mirror(self):
        self.payload = b"mirror-model"
        calls, result = self._run({})
        self.assertTrue(calls[0].startswith(
            "https://hf-mirror.com/example/repo/resolve/"))
        self.assertEqual(result[0]["sha256"], _sha(self.payload))

    def test_hf_endpoint_environment_overrides_default_mirror(self):
        self.payload = b"custom-model"
        calls, _result = self._run({"HF_ENDPOINT": "https://mirror.example.com/"})
        self.assertTrue(calls[0].startswith(
            "https://mirror.example.com/example/repo/resolve/"))

    def test_local_transcription_passes_endpoint_to_hf_hub(self):
        with mock.patch.dict(os.environ, {"HF_ENDPOINT": ""}, clear=True), \
                mock.patch("huggingface_hub.hf_hub_download",
                           return_value=os.path.join(self.temp.name,
                                                     "missing.bin")) as hf:
            self.model_manager.download_local_transcription_model(self.temp.name)
        self.assertEqual(hf.call_args.kwargs["endpoint"],
                         "https://hf-mirror.com")
