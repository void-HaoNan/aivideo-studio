# -*- coding: utf-8 -*-
"""商业桌面打包资产离线回归：启动器、spec 合规过滤、许可收集、隐私与安装器。

不触发 PyInstaller、Inno Setup、真实网络或真实服务启动；只做语法、参数解析、
文件内容与临时目录中的纯函数验证。
"""
import contextlib
import datetime
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGING = os.path.join(ROOT, "packaging")
for _path in (ROOT, os.path.join(ROOT, "app"), PACKAGING):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as file:
        return file.read()


def _read_packaging(name):
    with open(os.path.join(PACKAGING, name), encoding="utf-8") as file:
        return file.read()


def _load_packaging_module(module_name, filename):
    path = os.path.join(PACKAGING, filename)
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


# collect_notices 内部 import compliance_filters，因此先以本名注册到 sys.modules。
cf = _load_packaging_module("compliance_filters", "compliance_filters.py")
collect_notices = _load_packaging_module(
    "aivideo_collect_notices", "collect_notices.py")
desktop_launcher = _load_packaging_module(
    "aivideo_desktop_launcher", "desktop_launcher.py")
vendor_tools = _load_packaging_module(
    "aivideo_vendor_tools", "vendor_tools.py")
port_probe = _load_packaging_module(
    "aivideo_port_probe", "port_probe.py")
build_checks = _load_packaging_module(
    "aivideo_build_checks", "build_checks.py")


def _load_source_offer():
    path = os.path.join(PACKAGING, "source_offer.py")
    if not os.path.isfile(path):
        raise AssertionError("缺少 packaging/source_offer.py")
    return _load_packaging_module("aivideo_source_offer", "source_offer.py")


def _write(path, data=b"x", mode="wb"):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if mode == "wb":
        with open(path, "wb") as file:
            file.write(data)
    else:
        with open(path, "w", encoding="utf-8") as file:
            file.write(data)
    return path


class PackagingFilesTest(unittest.TestCase):
    def test_required_assets_exist_and_are_non_empty(self):
        for parts in (
            ("packaging", "desktop_launcher.py"),
            ("packaging", "aivideo_cli.py"),
            ("packaging", "cli_client.py"),
            ("packaging", "setup_wizard.py"),
            ("packaging", "ai_video_studio.spec"),
            ("packaging", "build_checks.py"),
            ("packaging", "release_gate.py"),
            ("packaging", "version_info.txt"),
            ("packaging", "installer.iss"),
            ("packaging", "Languages", "ChineseSimplified.isl"),
            ("packaging", "icons", "start.ico"),
            ("packaging", "icons", "stop.ico"),
            ("packaging", "collect_notices.py"),
            ("packaging", "source_offer.py"),
            ("packaging", "make_source_offer.py"),
            ("packaging", "licenses", "GPL-3.0-or-later.txt"),
            ("packaging", "licenses", "GPL-2.0.txt"),
            ("packaging", "licenses", "LGPL-2.1.txt"),
            ("packaging", "licenses", "LGPL-3.0.txt"),
            ("packaging", "compliance_filters.py"),
            ("packaging", "vendor_tools.py"),
            ("packaging", "vendor_binaries.json"),
            ("packaging", "port_probe.py"),
            ("packaging", "LICENSE_NOTICE.txt"),
            ("packaging", "PRIVACY_NOTICE.txt"),
            ("packaging", "THIRD_PARTY_NOTICE.txt"),
            ("PRIVACY.md",),
            ("requirements.clean.txt",),
            ("extension", "PRIVACY_POLICY.md"),
            ("LICENSE",),
            ("THIRD_PARTY_NOTICES.md",),
        ):
            with self.subTest(path=parts):
                path = os.path.join(ROOT, *parts)
                self.assertTrue(os.path.isfile(path), path)
                self.assertGreater(os.path.getsize(path), 200, path)

    def test_license_is_gpl3_and_notices_reference_third_party_components(self):
        license_text = _read("LICENSE")
        self.assertIn("GNU GENERAL PUBLIC LICENSE", license_text)
        self.assertIn("Version 3", license_text)
        self.assertIn("GNU GENERAL PUBLIC LICENSE", license_text)
        self.assertIn("END OF TERMS AND CONDITIONS", license_text, "GPLv3 全文必须完整保留")
        notices = _read("THIRD_PARTY_NOTICES.md")
        self.assertIn("第三方", notices)
        self.assertIn("MIT", notices)

    def test_installer_uses_plain_text_user_notices_everywhere(self):
        installer = _read_packaging("installer.iss")
        for token in (
            r"InfoBeforeFile=..\packaging\PRIVACY_NOTICE.txt",
            r"InfoAfterFile=..\packaging\THIRD_PARTY_NOTICE.txt",
            r'Source: "PRIVACY_NOTICE.txt"; DestDir: "{app}\docs"',
            r'Source: "THIRD_PARTY_NOTICE.txt"; DestDir: "{app}\docs"',
            r'隐私政策"; Filename: "{app}\docs\PRIVACY_NOTICE.txt"',
            r'第三方许可"; Filename: "{app}\docs\THIRD_PARTY_NOTICE.txt"',
            r'Filename: "{app}\docs\PRIVACY_NOTICE.txt"; Description: "查看隐私政策"',
            r'Filename: "{app}\docs\THIRD_PARTY_NOTICE.txt"; Description: "查看第三方许可"',
        ):
            with self.subTest(token=token):
                self.assertIn(token, installer)
        self.assertNotIn(r"InfoBeforeFile=..\PRIVACY.md", installer)
        self.assertNotIn(r"InfoAfterFile=..\THIRD_PARTY_NOTICES.md", installer)

    def test_user_notices_have_no_markdown_or_development_details(self):
        forbidden = (
            "```", "**", "\n# ", "](", "D:\\AI-video", ".venv",
            "requirements.lock.txt", "importlib.metadata", "PyInstaller",
            "Inno Setup", "commit/tag", "干净 Windows", "验收状态",
        )
        for name in ("LICENSE_NOTICE.txt", "PRIVACY_NOTICE.txt", "THIRD_PARTY_NOTICE.txt"):
            with self.subTest(notice=name):
                path = os.path.join(PACKAGING, name)
                self.assertTrue(os.path.isfile(path), path)
                text = _read_packaging(name)
                self.assertFalse(text.startswith("# "))
                for token in forbidden:
                    self.assertNotIn(token, text, (name, token))

    def test_custom_compliance_page_uses_readable_install_locations(self):
        installer = _read_packaging("installer.iss")
        custom_page = installer.split("procedure InitializeWizard;", 1)[1].split(
            "procedure CurUninstallStepChanged", 1)[0]
        for token in (
            r"安装目录\docs\THIRD_PARTY_NOTICE.txt",
            r"安装目录\THIRD_PARTY_BUNDLE",
            r"安装目录\docs\SOURCE_OFFER.md",
        ):
            with self.subTest(token=token):
                self.assertIn(token, custom_page)
        self.assertNotIn("{app}", custom_page)
        self.assertNotIn("可选的第三方 API 客户端", custom_page)

    def test_license_references_resolve_and_page_sequence_is_generic(self):
        installer = _read_packaging("installer.iss")
        license_notice = _read_packaging("LICENSE_NOTICE.txt")
        self.assertIn(r"LicenseFile=..\packaging\LICENSE_NOTICE.txt", installer)
        self.assertIn(r"docs\TRADEMARK.md", license_notice)
        self.assertNotIn("安装目录 TRADEMARK.md", license_notice)
        self.assertIn("后续页面", license_notice)
        self.assertNotIn("范围见下一页", license_notice)
        self.assertIn('Description: "创建快速启动栏快捷方式"', installer)
        self.assertIn(r"安装目录\docs\THIRD_PARTY_NOTICE.txt", installer)

    def test_internal_compliance_report_is_not_distributed(self):
        installer = _read_packaging("installer.iss")
        spec = _read_packaging("ai_video_studio.spec")
        self.assertIn('Excludes: "compliance_report.json"', installer)
        self.assertIn('path.name != "compliance_report.json"', spec)

    def test_user_notices_keep_privacy_and_license_essentials(self):
        privacy_path = os.path.join(PACKAGING, "PRIVACY_NOTICE.txt")
        third_party_path = os.path.join(PACKAGING, "THIRD_PARTY_NOTICE.txt")
        self.assertTrue(os.path.isfile(privacy_path), privacy_path)
        self.assertTrue(os.path.isfile(third_party_path), third_party_path)
        privacy = _read_packaging("PRIVACY_NOTICE.txt")
        third_party = _read_packaging("THIRD_PARTY_NOTICE.txt")
        for token in ("本机", "遥测", "第三方", "API", "%LOCALAPPDATA%\\AIVideoStudio", "卸载"):
            self.assertIn(token, privacy)
        for token in ("GPL", "LGPL", "FFmpeg", "Apache-2.0", "MIT", "SOURCE_OFFER", "THIRD_PARTY_BUNDLE"):
            self.assertIn(token, third_party)

    def test_spec_includes_native_desktop_shell_modules_and_icon(self):
        spec = _read_packaging("ai_video_studio.spec")
        for token in ("desktop_shell", "startup_ui", "desktop_tray", "start.ico"):
            with self.subTest(token=token):
                self.assertIn(token, spec)

    def test_release_version_is_consistent_across_assets(self):
        import run_server
        self.assertEqual(run_server.VERSION, build_checks.APP_VERSION)
        self.assertEqual(desktop_launcher.VERSION, build_checks.APP_VERSION)
        version_text = _read_packaging("version_info.txt")
        self.assertIn("filevers=(%s)" % ", ".join(
            build_checks.APP_VERSION.split(".") + ["0"]), version_text)
        self.assertIn('FileVersion\', \'%s\'' % build_checks.APP_VERSION,
                      version_text)
        installer = _read_packaging("installer.iss")
        self.assertIn('#define MyAppVersion "%s"' % build_checks.APP_VERSION,
                      installer)


class DesktopLauncherTest(unittest.TestCase):
    def tmpdir(self):
        path = tempfile.mkdtemp(prefix="aivideo_launcher_")
        self.addCleanup(shutil.rmtree, path, True)
        return path

    def test_launcher_compiles_and_has_expected_cli(self):
        source = _read_packaging("desktop_launcher.py")
        compile(source, os.path.join(PACKAGING, "desktop_launcher.py"), "exec")
        args = desktop_launcher.build_parser().parse_args(
            ["--port", "8123", "--no-browser"])
        self.assertEqual(args.port, 8123)
        self.assertTrue(args.no_browser)
        defaults = desktop_launcher.build_parser().parse_args([])
        self.assertEqual(defaults.port, 8000)
        self.assertFalse(defaults.no_browser)
        self.assertFalse(defaults.stop)
        self.assertFalse(defaults.self_check)
        self.assertEqual(desktop_launcher.HOST, "127.0.0.1")
        self.assertEqual((desktop_launcher.DEFAULT_PORT,
                          desktop_launcher.LAST_PORT), (8000, 8020))

    def test_launcher_source_contains_graceful_shutdown_and_worker_forwarding(self):
        source = _read_packaging("desktop_launcher.py")
        for token in ("worker.shutdown()", "pywebview", "WebView2",
                      "--no-browser", "--port", "--internal-worker",
                      "_acquire_lock", "_select_port", "setup_logging",
                      "_remove_runtime", "SingleInstanceLock", "--stop",
                      "--self-check", "configure_bundled_tools", "stop_server"):
            with self.subTest(token=token):
                self.assertIn(token, source)

    def test_stop_cli_delegates_to_safe_stop_server(self):
        class _Stopper:
            def __init__(self):
                self.calls = []

            def stop(self, **kwargs):
                self.calls.append(kwargs)
                return 7

        stopper = _Stopper()
        with mock.patch.object(desktop_launcher, "_stop_api",
                              return_value=stopper):
            code = desktop_launcher.main(
                ["--stop", "--dry-run", "--wait-seconds", "0.25"])
        self.assertEqual(code, 7)
        self.assertEqual(stopper.calls[0]["dry_run"], True)
        self.assertEqual(stopper.calls[0]["wait_seconds"], 0.25)

    def test_frozen_main_replaces_missing_standard_streams(self):
        stopper = mock.Mock()
        stopper.stop.return_value = 0
        streams = []
        try:
            with mock.patch.object(desktop_launcher.sys, "frozen", True, create=True), \
                    mock.patch.object(desktop_launcher.sys, "stdout", None), \
                    mock.patch.object(desktop_launcher.sys, "stderr", None), \
                    mock.patch.object(desktop_launcher, "_stop_api",
                                      return_value=stopper):
                code = desktop_launcher.main(["--stop", "--dry-run"])
                streams = [sys.stdout, sys.stderr]
                self.assertEqual(code, 0)
                for stream in streams:
                    self.assertIsNotNone(stream)
                    self.assertIsInstance(stream.isatty(), bool)
                    self.assertEqual(stream.encoding.lower().replace("-", ""), "utf8")
        finally:
            for stream in streams:
                stream.close()

    def test_frozen_main_supports_chinese_on_non_utf8_console(self):
        output = io.BytesIO()
        stream = io.TextIOWrapper(output, encoding="cp1252")
        stopper = mock.Mock()
        stopper.stop.side_effect = lambda **_kwargs: print("服务未运行") or 0
        with mock.patch.object(desktop_launcher.sys, "frozen", True, create=True), \
                mock.patch.object(desktop_launcher.sys, "stdout", stream), \
                mock.patch.object(desktop_launcher, "_stop_api",
                                  return_value=stopper):
            code = desktop_launcher.main(["--stop"])
            stream.flush()
        self.assertEqual(code, 0)
        self.assertIn("服务未运行", output.getvalue().decode("utf-8"))
        stream.close()

    def test_second_launch_reuses_url_without_duplicate_browser(self):
        url = "http://127.0.0.1:8017"
        output = io.StringIO()
        with mock.patch.object(desktop_launcher, "discover_running_url",
                               return_value=url), \
                mock.patch.object(desktop_launcher.DesktopApp, "run",
                                  side_effect=AssertionError("不得二次启动")), \
                mock.patch.object(desktop_launcher.runtime_paths,
                                  "setup_logging"), \
                mock.patch.object(desktop_launcher, "_present_existing",
                                  side_effect=lambda url, no_browser=False: desktop_launcher._open_existing(url, no_browser=no_browser)), \
                mock.patch.object(desktop_launcher.webbrowser, "open") as opened, \
                contextlib.redirect_stdout(output):
            code = desktop_launcher.main([])
        self.assertEqual(code, 0)
        opened.assert_not_called()
        self.assertIn(url, output.getvalue())

    def test_bundled_tools_are_prepended_to_path(self):
        first = os.path.join(self.tmpdir(), "bundle")
        second = os.path.join(self.tmpdir(), "bundle_internal")
        old = os.environ.get("PATH", "")
        path = desktop_launcher.configure_bundled_tools([first, second])
        parts = path.split(os.pathsep)
        self.assertEqual(parts[:2], [first, second])
        self.assertEqual(os.pathsep.join(parts[2:]), old)

    def test_self_check_writes_machine_readable_report(self):
        report_path = os.path.join(self.tmpdir(), "self-check.json")

        def _import(name):
            return mock.Mock(__version__="1.2.3")

        code = desktop_launcher.run_self_check(
            out_path=report_path,
            importer=_import,
            tool_finder=lambda name: "C:\\tools\\%s.exe" % name,
            rapidocr_checker=lambda: {"ok": True, "config": "config.yaml",
                                      "models": 3},
        )
        self.assertEqual(code, 0)
        with open(report_path, encoding="utf-8") as file:
            payload = json.load(file)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["imports"]["av"]["version"], "1.2.3")
        self.assertEqual(payload["rapidocr"]["models"], 3)
        self.assertIn("faster_whisper", payload["imports"])

    def test_internal_worker_split_matches_run_server_contract(self):
        self.assertEqual(
            desktop_launcher.split_internal_worker(
                ["--internal-worker", "douyin_grab", "--url", "u"]),
            ("douyin_grab", ["--url", "u"]))
        self.assertEqual(
            desktop_launcher.split_internal_worker(
                ["--internal-worker", "diarize_cli", "--input", "a.wav"]),
            ("diarize_cli", ["--input", "a.wav"]))
        same = ["--port", "9000"]
        self.assertEqual(desktop_launcher.split_internal_worker(same), (None, same))
        self.assertEqual(
            desktop_launcher.split_internal_worker(["--internal-worker"]), ("", []))

    def test_internal_worker_forwarding_uses_run_server(self):
        class _ServerStub:
            def __init__(self):
                self.called = None

            def _run_internal_worker(self, name, args):
                self.called = (name, list(args))
                return 0

        stub = _ServerStub()
        code = desktop_launcher.run_internal_worker(
            "diarize_cli", ["--input", "a.wav"], server_module=stub)
        self.assertEqual(code, 0)
        self.assertEqual(stub.called, ("diarize_cli", ["--input", "a.wav"]))

    def test_port_selector_delegates_to_run_server_8000_8020(self):
        class _ServerStub:
            def __init__(self):
                self.args = None

            def _select_port(self, preferred, last):
                self.args = (preferred, last)
                return preferred + 1

        stub = _ServerStub()
        self.assertEqual(
            desktop_launcher.select_port(8005, server_module=stub), 8006)
        self.assertEqual(stub.args, (8005, 8020))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(desktop_launcher.main(["--version"]), 0)

    def test_shutdown_is_idempotent_and_stops_worker_and_lock(self):
        class _ServerApi:
            def __init__(self):
                self.removed = 0

            def _remove_runtime(self):
                self.removed += 1

        class _Server:
            def __init__(self):
                self.should_exit = False

        class _Worker:
            def __init__(self):
                self.calls = 0

            def shutdown(self):
                self.calls += 1

        class _Lock:
            def __init__(self):
                self.released = 0

            def release(self):
                self.released += 1

        api, server, worker, lock = _ServerApi(), _Server(), _Worker(), _Lock()
        app = desktop_launcher.DesktopApp(
            no_browser=True, server_module=api, worker_module=worker,
            webview_loader=lambda: None)
        app._server, app._lock = server, lock
        app._runtime_written = True
        app.shutdown()
        app.shutdown()
        self.assertTrue(server.should_exit)
        self.assertEqual(worker.calls, 1, "worker.shutdown 必须只调用一次")
        self.assertEqual(lock.released, 1)
        self.assertEqual(api.removed, 1)

    def test_internal_worker_without_name_returns_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(desktop_launcher.main(["--internal-worker"]), 2)

    def test_startup_failure_is_logged_and_visible(self):
        class _Logger:
            def __init__(self):
                self.errors = []

            def error(self, message, *args, **kwargs):
                self.errors.append((message, args, kwargs))

        logger = _Logger()
        dialogs = []
        log_path = os.path.join(self.tmpdir(), "logs", "app.log")

        with mock.patch.object(desktop_launcher.runtime_paths,
                               "setup_logging"):
            desktop_launcher.report_startup_failure(
                "服务启动失败", RuntimeError("port busy"),
                logger=logger, log_path=log_path,
                dialog=lambda title, text: dialogs.append((title, text)))

        self.assertEqual(len(logger.errors), 1)
        self.assertIn("port busy", logger.errors[0][0])
        self.assertEqual(len(dialogs), 1)
        self.assertIn(log_path, dialogs[0][1])
        self.assertIn("--stop", dialogs[0][1])

    def test_main_reports_startup_failure_instead_of_only_stderr(self):
        with mock.patch.object(desktop_launcher, "discover_running_url",
                               return_value=""), \
                mock.patch.object(desktop_launcher.DesktopApp, "run",
                                  side_effect=RuntimeError("boom")), \
                mock.patch.object(desktop_launcher.runtime_paths,
                                  "setup_logging"), \
                mock.patch.object(desktop_launcher,
                                  "report_startup_failure") as report:
            code = desktop_launcher.main(["--no-browser"])
        self.assertEqual(code, 1)
        report.assert_called_once()
        self.assertIn("boom", str(report.call_args))

    def test_official_stop_path_is_explicit_without_pywebview(self):
        source = _read_packaging("desktop_launcher.py")
        self.assertIn("STOP_PATH_HINT", source)
        args = desktop_launcher.build_parser().parse_args(["--stop"])
        self.assertTrue(args.stop)
        self.assertNotIn("pywebview", _read("requirements.lock.txt").lower())
        self.assertNotIn("pywebview", _read("requirements.clean.txt").lower())


class ComplianceFilterTest(unittest.TestCase):
    def test_cpu_only_flag_is_default_and_reads_environment(self):
        with mock.patch.dict(os.environ, {cf.ENV_CPU_ONLY: ""}):
            self.assertTrue(cf.cpu_only_enabled(),
                            "商业包默认必须是 CPU-only，避免误带 2GB NVIDIA 轮子")
        for value in ("0", "false", "NO", "off"):
            with self.subTest(value=value), \
                    mock.patch.dict(os.environ, {cf.ENV_CPU_ONLY: value}):
                self.assertFalse(cf.cpu_only_enabled())
        for value in ("1", "true", "YES", "on"):
            with self.subTest(value=value), \
                    mock.patch.dict(os.environ, {cf.ENV_CPU_ONLY: value}):
                self.assertTrue(cf.cpu_only_enabled())
        self.assertFalse(cf.cpu_only_enabled(False))
        self.assertTrue(cf.cpu_only_enabled(True))

    def test_excludes_cover_zero_reference_packages_and_optional_nvidia(self):
        base = cf.compliance_excludes(cpu_only=False)
        for name in ("browser_cookie3", "imagehash", "scipy", "pywin32",
                     "wmi", "shadowcopy", "comtypes", "uiautomation",
                     "windows_capture", "windows-capture"):
            with self.subTest(name=name):
                self.assertIn(name, base)
        self.assertNotIn("nvidia", base)
        cpu = cf.compliance_excludes(cpu_only=True)
        for name in ("nvidia", "nvidia.cudnn", "nvidia.cublas",
                     "nvidia-cublas-cu12", "nvidia-cudnn-cu12",
                     "nvidia-cusparse-cu12", "nvidia-cusolver-cu12",
                     "nvidia-nccl-cu12"):
            with self.subTest(name=name):
                self.assertIn(name, cpu)

    def test_gpl_encoders_are_preserved_for_pyav(self):
        entries = [
            ("av.libs/libx264-165-abc.dll", "av.libs", "BINARY"),
            ("av.libs/libx265-deadbeef.dll", "av.libs", "BINARY"),
            ("av.libs/libdav1d-7.dll", "av.libs", "BINARY"),
            "web/index.html",
        ]
        self.assertTrue(cf.is_gpl_encoder_artifact(entries[0]))
        self.assertFalse(cf.should_exclude_artifact(entries[0]))
        self.assertFalse(cf.should_exclude_artifact(entries[1]))
        self.assertEqual(cf.filter_binaries(entries, cpu_only=True), entries)

    def test_nvidia_cpu_only_binary_filters_cover_root_dlls(self):
        entries = [
            ("nvidia/cublas/bin/cublas64_12.dll", "nvidia", "BINARY"),
            ("cudnn_ops_infer64_9.dll", ".", "BINARY"),
            ("nvrtc64_120_0.dll", ".", "BINARY"),
            ("nvJitLink_120_0.dll", ".", "BINARY"),
            ("av.libs/libx264-165.dll", "av.libs", "BINARY"),
            "web/index.html",
        ]
        cpu = cf.filter_binaries(entries, cpu_only=True)
        self.assertEqual(cpu, [("av.libs/libx264-165.dll", "av.libs", "BINARY"),
                               "web/index.html"])
        normal = cf.filter_binaries(entries, cpu_only=False)
        self.assertEqual(normal, entries)
        for name in ("cublas64_12.dll", "cublasLt64_12.dll",
                     "cudart64_12.dll", "cudnn64_9.dll",
                     "nvrtc64_120_0.dll", "nvJitLink_120_0.dll",
                     "cufft64_11.dll", "curand64_10.dll",
                     "cusolver64_11.dll", "cusparse64_12.dll",
                     "onnxruntime_providers_cuda.dll",
                     "onnxruntime_providers_tensorrt.dll"):
            with self.subTest(name=name):
                self.assertTrue(cf.is_nvidia_artifact("root/" + name))
        self.assertFalse(cf.is_nvidia_artifact("x/nonvidia.dll"))

    def test_old_vc_runtime_is_replaced_with_system_copy(self):
        root = tempfile.mkdtemp(prefix="aivideo_runtime_")
        self.addCleanup(shutil.rmtree, root, True)
        system = os.path.join(root, "system32")
        os.makedirs(system)
        for name in ("msvcp140.dll", "vcruntime140.dll"):
            _write(os.path.join(system, name), b"new")
        entries = [
            ("old/msvcp140.dll", ".", "BINARY"),
            ("old/vcruntime140.dll", ".", "BINARY"),
            ("old/other.dll", ".", "BINARY"),
        ]
        replaced = cf.replace_system_runtime_binaries(
            entries, system_dir=system)
        names = [os.path.basename(cf.artifact_path(entry))
                 for entry in replaced]
        self.assertEqual(names, ["other.dll", "msvcp140.dll",
                                 "vcruntime140.dll"])
        self.assertEqual(
            os.path.dirname(replaced[1][1]),
            os.path.abspath(system))


class PyInstallerSpecTest(unittest.TestCase):
    def setUp(self):
        self.source = _read_packaging("ai_video_studio.spec")

    def test_spec_compiles(self):
        compile(self.source, os.path.join(PACKAGING, "ai_video_studio.spec"),
                "exec")

    def test_spec_bundles_web_extension_and_compliance_documents(self):
        for token in ("web", "extension", "config.example.json",
                      "terms.example.txt", "THIRD_PARTY_NOTICES.md",
                      "PRIVACY.md", "LICENSE", "LICENSE_NOTICE.txt", "TRADEMARK.md",
                      "THIRD_PARTY_BUNDLE", "SOURCE_OFFER.md", "licenses",
                      "desktop_launcher.py",
                      "rapidocr_asset_entries", "vendor_tools",
                      "vendor_binaries.json", "yt-dlp"):
            with self.subTest(token=token):
                self.assertIn(token, self.source)

    def test_spec_bundles_the_whole_extension_directory(self):
        self.assertIn('("extension", "extension")', self.source)
        self.assertNotIn('os.path.join("extension", "presets.js")', self.source)
        extension = os.path.join(ROOT, "extension")
        for name in ("manifest.json", "popup.html", "popup.js",
                     "service-worker.js", "content.js", "presets.js",
                     "sites.js", "PRIVACY_POLICY.md"):
            with self.subTest(name=name):
                self.assertTrue(os.path.isfile(os.path.join(extension, name)),
                                name)
        icons = os.path.join(extension, "icons")
        self.assertTrue(os.path.isfile(os.path.join(icons, "brand-16.png")))

    def test_spec_bundles_faster_whisper_vad_assets(self):
        """VAD 模型是包数据：缺它冻结版本地转写必然 ONNX NO_SUCHFILE。"""
        self.assertIn('find_spec("faster_whisper")', self.source)
        self.assertIn('os.path.join("faster_whisper", "assets")', self.source)
        spec = importlib.util.find_spec("faster_whisper")
        if spec and spec.submodule_search_locations:
            assets = Path(list(spec.submodule_search_locations)[0]) / "assets"
            self.assertTrue((assets / "silero_vad_v6.onnx").is_file(),
                            "venv 内 faster_whisper/assets 缺失")

    def test_spec_bundles_jieba_dict_without_pycache_or_lac(self):
        """jieba 词典是包数据：缺它字幕断句回退字级硬切；但不得把
        __pycache__ 字节码缓存与 lac_small（paddle 专用、未声明）模型打进包。"""
        self.assertIn('find_spec("jieba")', self.source)
        self.assertIn('"__pycache__" in _rel.parts', self.source)
        self.assertIn('_rel.parts[0] == "lac_small"', self.source)
        spec = importlib.util.find_spec("jieba")
        if spec and spec.submodule_search_locations:
            jieba_dir = Path(list(spec.submodule_search_locations)[0])
            self.assertTrue((jieba_dir / "dict.txt").is_file(),
                            "venv 内 jieba/dict.txt 缺失")

    def test_spec_uses_compliance_hook_and_cpu_only_switch(self):
        for token in ("cf.compliance_excludes", "cf.filter_binaries",
                      "cf.filter_datas", "cf.cpu_only_enabled",
                      "AIVIDEO_CPU_ONLY", "nvidia", "libx264", "libx265",
                      "exclude_binaries=True", "console=False", "COLLECT"):
            with self.subTest(token=token):
                self.assertIn(token, self.source)
        self.assertIn("Analysis(", self.source)

    def test_spec_embeds_icon_and_version_resource(self):
        for token in ("start.ico", "version_info.txt", "icon=str(", "version=str("):
            with self.subTest(token=token):
                self.assertIn(token, self.source)
        icon = os.path.join(PACKAGING, "icons", "start.ico")
        version_file = os.path.join(PACKAGING, "version_info.txt")
        self.assertTrue(os.path.isfile(icon), icon)
        self.assertGreater(os.path.getsize(icon), 1000, icon)
        with open(version_file, encoding="utf-8") as file:
            version_text = file.read()
        for token in ("FileDescription", "ProductName", "CompanyName",
                      "FileVersion", "ProductVersion", "2.0.9",
                      "AIVideoStudio.exe"):
            with self.subTest(token=token):
                self.assertIn(token, version_text)
        self.assertIn("FixedFileInfo", version_text)
        self.assertIn("filevers=(2, 0, 9, 0)", version_text)

    def test_spec_fails_closed_when_third_party_bundle_is_missing(self):
        self.assertIn("require_third_party_bundle", self.source)
        self.assertNotIn("if bundle_dir.is_dir():", self.source)

    def test_spec_routes_source_offer_through_build_checks_gate(self):
        self.assertIn("bc.require_source_offer(ROOT)", self.source)
        self.assertNotIn(
            '(os.path.join("packaging", "SOURCE_OFFER.md"), ".")',
            self.source,
            "SOURCE_OFFER 不能继续走“存在才收集”的静默分支")

    def test_spec_builds_console_cli_from_aivideo_cli_entry(self):
        self.assertIn('"aivideo-cli"', self.source)
        self.assertIn("aivideo_cli.py", self.source)
        self.assertIn("cli_client", self.source)
        self.assertIn("console=True", self.source)

    def test_spec_collects_setup_wizard_and_gates_pyside6(self):
        self.assertIn('"setup_wizard"', self.source)
        self.assertIn('find_spec("PySide6")', self.source)
        self.assertIn("collect_submodules", self.source)
        self.assertIn("collect_dynamic_libs", self.source)
        self.assertIn("bc.require_pyside6(env=os.environ)", self.source)
        self.assertNotIn("import PySide6", self.source)
        self.assertNotIn("from PySide6", self.source)

    def test_spec_bundles_skill_directory_at_package_root(self):
        self.assertIn('("skill", "skill")', self.source)


class SpecExecutionTest(unittest.TestCase):
    """用假 PyInstaller / 假 vendor 模块执行 spec，验证发布资源门禁行为。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aivideo_spec_exec_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.spec_dir = os.path.join(self.tmp, "packaging")
        os.makedirs(os.path.join(self.spec_dir, "icons"))
        _write(os.path.join(self.spec_dir, "icons", "start.ico"), b"ICO")
        _write(os.path.join(self.spec_dir, "version_info.txt"), b"VS")
        self.source = _read_packaging("ai_video_studio.spec")

    def _exec_spec(self, require_offer, pyside6=True, require_pyside6=""):
        fake_cf = types.ModuleType("compliance_filters")
        fake_cf.cpu_only_enabled = lambda: True
        fake_cf.compliance_excludes = lambda cpu_only=True: []
        fake_cf.filter_binaries = lambda entries, cpu_only=True: entries
        fake_cf.replace_system_runtime_binaries = lambda entries, **kwargs: entries
        fake_cf.filter_datas = lambda datas, cpu_only=True: datas

        fake_vt = types.ModuleType("vendor_tools")
        fake_vt.MANIFEST_NAME = "vendor_binaries.json"
        fake_vt.rapidocr_asset_entries = lambda: []
        fake_vt.collect_tool_records = lambda: []
        fake_vt.binary_entries = lambda records: []
        fake_vt.yt_dlp_package_record = lambda: {}
        fake_vt.write_bundle_manifest = lambda *args: None

        fake_bc = types.ModuleType("build_checks")
        fake_bc.require_third_party_bundle = lambda path: path
        fake_bc.require_source_offer = build_checks.require_source_offer
        fake_bc.require_pyside6 = build_checks.require_pyside6

        analyses, executables, collected = [], [], []

        class _Analysis:
            def __init__(self, *args, **kwargs):
                self.binaries = list(kwargs.get("binaries") or [])
                self.datas = list(kwargs.get("datas") or [])
                self.hiddenimports = list(kwargs.get("hiddenimports") or [])
                self.scripts = list(args[0]) if args else []
                self.pure = []
                analyses.append(self)

        def _exe(*args, **kwargs):
            executables.append(kwargs)
            return object()

        def _collect(*args, **kwargs):
            collected.append(args)
            return object()

        spec_globals = {
            "SPECPATH": self.spec_dir,
            "Analysis": _Analysis,
            "PYZ": lambda pure: object(),
            "EXE": _exe,
            "COLLECT": _collect,
        }
        modules = {
            "compliance_filters": fake_cf,
            "vendor_tools": fake_vt,
            "build_checks": fake_bc,
        }
        real_find_spec = importlib.util.find_spec

        def _find_spec(name, *args, **kwargs):
            if name == "PySide6":
                return object() if pyside6 else None
            return real_find_spec(name, *args, **kwargs)

        with mock.patch.dict(sys.modules, modules), \
                mock.patch.dict(os.environ, {
                    build_checks.ENV_REQUIRE_SOURCE_OFFER: require_offer,
                    build_checks.ENV_REQUIRE_PYSIDE6: require_pyside6}), \
                mock.patch("importlib.util.find_spec", side_effect=_find_spec), \
                mock.patch("tempfile.mkdtemp",
                           return_value=os.path.join(self.tmp, "vendor")), \
                mock.patch.object(sys, "path", list(sys.path)):
            exec(compile(self.source, os.path.join(PACKAGING,
                                                   "ai_video_studio.spec"),
                         "exec"), spec_globals)
        return analyses, executables, collected

    def test_missing_offer_fails_release_build(self):
        with self.assertRaises(RuntimeError) as caught:
            self._exec_spec("1")
        message = str(caught.exception)
        self.assertIn("SOURCE_OFFER", message)
        self.assertIn("make_source_offer.py", message)

    def test_missing_offer_is_skipped_only_with_explicit_dev_switch(self):
        warnings = io.StringIO()
        with contextlib.redirect_stderr(warnings):
            analyses, _executables, _collected = self._exec_spec("0")
        self.assertIn("非发布", warnings.getvalue())
        bundled = [str(item[0]) for item in analyses[0].datas]
        self.assertFalse(any(name.endswith("SOURCE_OFFER.md")
                             for name in bundled))

    def test_existing_offer_is_bundled_at_package_root(self):
        offer = _write(os.path.join(self.spec_dir, "SOURCE_OFFER.md"),
                       b"# Source Offer\n")
        analyses, _executables, _collected = self._exec_spec("1")
        self.assertIn((offer, "."), analyses[0].datas)

    def test_missing_pyside6_fails_release_build(self):
        _write(os.path.join(self.spec_dir, "SOURCE_OFFER.md"),
               b"# Source Offer\n")
        with self.assertRaises(RuntimeError) as caught:
            self._exec_spec("1", pyside6=False, require_pyside6="1")
        message = str(caught.exception)
        self.assertIn("PySide6", message)
        self.assertIn("AIVIDEO_REQUIRE_PYSIDE6=0", message)

    def test_missing_pyside6_is_skipped_only_with_explicit_dev_switch(self):
        _write(os.path.join(self.spec_dir, "SOURCE_OFFER.md"),
               b"# Source Offer\n")
        warnings = io.StringIO()
        with contextlib.redirect_stderr(warnings):
            analyses, _executables, _collected = self._exec_spec(
                "1", pyside6=False, require_pyside6="0")
        self.assertIn("非发布", warnings.getvalue())
        self.assertFalse(any(name.startswith("PySide6")
                             for name in analyses[0].hiddenimports))

    def test_skill_directory_is_bundled_when_present(self):
        _write(os.path.join(self.spec_dir, "SOURCE_OFFER.md"),
               b"# Source Offer\n")
        skill_dir = os.path.join(os.path.dirname(self.spec_dir), "skill")
        _write(os.path.join(skill_dir, "aivideo-studio", "SKILL.md"),
               "# Skill\n", mode="w")
        analyses, _executables, _collected = self._exec_spec("1")
        datas = [(source, dest) for source, dest in analyses[0].datas]
        self.assertIn((skill_dir, "skill"), datas)

    def test_cli_is_a_third_console_executable_with_client_hiddenimport(self):
        _write(os.path.join(self.spec_dir, "SOURCE_OFFER.md"),
               b"# Source Offer\n")
        analyses, executables, collected = self._exec_spec("1")
        self.assertEqual(len(analyses), 3)
        self.assertEqual(len(executables), 3)
        self.assertEqual(executables[2]["name"], "aivideo-cli")
        self.assertTrue(executables[2]["console"])
        self.assertFalse(executables[0]["console"])
        self.assertTrue(executables[1]["console"])
        self.assertTrue(analyses[2].scripts[0].endswith("aivideo_cli.py"))
        self.assertIn("cli_client", analyses[2].hiddenimports)
        self.assertEqual(len(collected[0]), 9)
        self.assertTrue(executables[2]["icon"].endswith("start.ico"))

    def test_pyside6_present_collects_qt_modules_and_plugins(self):
        _write(os.path.join(self.spec_dir, "SOURCE_OFFER.md"),
               b"# Source Offer\n")
        fake_hooks = types.ModuleType("PyInstaller.utils.hooks")
        fake_hooks.collect_submodules = lambda name: [
            "PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets"]
        fake_hooks.collect_dynamic_libs = lambda name: [
            ("PySide6/Qt6Core.dll", "PySide6"),
            ("PySide6/plugins/platforms/qwindows.dll",
             "PySide6/plugins/platforms")]
        fake_pkg = types.ModuleType("PyInstaller")
        fake_pkg.__path__ = []
        fake_utils = types.ModuleType("PyInstaller.utils")
        fake_utils.__path__ = []
        real_find_spec = importlib.util.find_spec

        def _find_spec(name, *args, **kwargs):
            if name == "PySide6":
                return object()
            return real_find_spec(name, *args, **kwargs)

        with mock.patch.dict(sys.modules, {
                "PyInstaller": fake_pkg,
                "PyInstaller.utils": fake_utils,
                "PyInstaller.utils.hooks": fake_hooks}), \
                mock.patch("importlib.util.find_spec", side_effect=_find_spec):
            analyses, _executables, _collected = self._exec_spec("1")
        self.assertIn("PySide6.QtWidgets", analyses[0].hiddenimports)
        self.assertIn(("PySide6/plugins/platforms/qwindows.dll",
                       "PySide6/plugins/platforms"), analyses[0].binaries)

    def test_all_executables_use_start_icon(self):
        _write(os.path.join(self.spec_dir, "SOURCE_OFFER.md"),
               b"# Source Offer\n")
        _analyses, executables, _collected = self._exec_spec("1")
        start_icon = os.path.join(self.spec_dir, "icons", "start.ico")
        self.assertEqual(len(executables), 3)
        for kwargs in executables:
            self.assertEqual(kwargs["icon"], start_icon)


class BuildChecksTest(unittest.TestCase):
    def tmpdir(self):
        path = tempfile.mkdtemp(prefix="aivideo_build_")
        self.addCleanup(shutil.rmtree, path, True)
        return path

    def _bundle(self):
        root = self.tmpdir()
        os.makedirs(os.path.join(root, "licenses"))
        _write(os.path.join(root, "MANIFEST.json"),
               b'{"package_count": 1}', mode="wb")
        for name in build_checks.REQUIRED_LICENSES:
            _write(os.path.join(root, "licenses", name), b"full license text")
        return root

    def test_missing_bundle_blocks_build_with_actionable_error(self):
        missing = os.path.join(self.tmpdir(), "THIRD_PARTY_BUNDLE")
        with self.assertRaises(RuntimeError) as caught:
            build_checks.require_third_party_bundle(missing)
        self.assertIn("THIRD_PARTY_BUNDLE", str(caught.exception))
        self.assertIn("collect_notices.py", str(caught.exception))

    def test_empty_bundle_blocks_build(self):
        empty = self.tmpdir()
        with self.assertRaises(RuntimeError):
            build_checks.require_third_party_bundle(empty)

    def test_bundle_without_required_licenses_blocks_build(self):
        root = self._bundle()
        os.remove(os.path.join(root, "licenses", "GPL-2.0.txt"))
        with self.assertRaises(RuntimeError) as caught:
            build_checks.require_third_party_bundle(root)
        self.assertIn("GPL-2.0.txt", str(caught.exception))

    def test_complete_bundle_passes(self):
        root = self._bundle()
        self.assertEqual(build_checks.require_third_party_bundle(root), root)

    def test_release_assets_include_icon_version_and_installer_sources(self):
        assets = build_checks.release_asset_paths(ROOT)
        for label in ("icon", "version_file", "installer", "spec",
                      "license_notice"):
            with self.subTest(label=label):
                self.assertIn(label, assets)
                self.assertTrue(os.path.isfile(assets[label]), assets[label])

    def test_pyside6_gate_defaults_on_and_supports_explicit_off(self):
        self.assertTrue(build_checks.pyside6_required({}))
        for value in ("1", "true", "YES", "on"):
            with self.subTest(value=value):
                self.assertTrue(build_checks.pyside6_required(
                    {build_checks.ENV_REQUIRE_PYSIDE6: value}))
        for value in ("0", "false", "NO", "off"):
            with self.subTest(value=value):
                self.assertFalse(build_checks.pyside6_required(
                    {build_checks.ENV_REQUIRE_PYSIDE6: value}))

    def test_missing_pyside6_blocks_release_build_with_actionable_error(self):
        with self.assertRaises(RuntimeError) as caught:
            build_checks.require_pyside6(
                env={build_checks.ENV_REQUIRE_PYSIDE6: "1"},
                find_spec=lambda name: None)
        message = str(caught.exception)
        self.assertIn("PySide6", message)
        self.assertIn("setup_wizard", message)
        self.assertIn("AIVIDEO_REQUIRE_PYSIDE6=0", message)

    def test_present_pyside6_passes_without_warning(self):
        warnings = io.StringIO()
        self.assertTrue(build_checks.require_pyside6(
            env={}, find_spec=lambda name: object(), stream=warnings))
        self.assertEqual(warnings.getvalue(), "")

    def test_dev_build_can_explicitly_skip_pyside6_with_warning(self):
        warnings = io.StringIO()
        self.assertFalse(build_checks.require_pyside6(
            env={build_checks.ENV_REQUIRE_PYSIDE6: "0"},
            find_spec=lambda name: None, stream=warnings))
        self.assertIn("非发布", warnings.getvalue())
        self.assertIn("PySide6", warnings.getvalue())


class ShortcutIconGeneratorTest(unittest.TestCase):
    """快捷方式图标必须统一来自 make_icons.py 的玻璃品牌图，不再保留旧红色 stop。"""

    def test_legacy_red_stop_generator_is_removed(self):
        legacy = os.path.join(PACKAGING, "make_shortcut_icons.py")
        self.assertFalse(os.path.isfile(legacy),
                         "旧的红色 stop 方块生成器必须删除：%s" % legacy)
        for name in ("make_shortcuts.py", "make_icons.py"):
            with self.subTest(name=name):
                source = _read_packaging(name)
                self.assertNotIn("STOP_TOP", source)
                self.assertNotIn("STOP_BOTTOM", source)
                self.assertNotIn("make_shortcut_icons", source)

    def test_shortcuts_refresh_missing_icons_with_brand_generator(self):
        source = _read_packaging("make_shortcuts.py")
        self.assertIn("make_icons", source)
        self.assertIn("write_icons", source)

        module = _load_packaging_module(
            "aivideo_make_shortcuts", "make_shortcuts.py")
        calls = []

        def _write_icons(*args, **kwargs):
            calls.append((args, kwargs))
            return []

        fake = types.SimpleNamespace(write_icons=_write_icons)
        target = Path(tempfile.mkdtemp(prefix="aivideo_shortcut_icons_"))
        self.addCleanup(shutil.rmtree, target, True)

        with mock.patch.object(module, "ICON_DIR", target), \
                mock.patch.dict(sys.modules, {"make_icons": fake}), \
                mock.patch.object(sys, "path", list(sys.path)):
            module.ensure_icons()
            self.assertEqual(calls, [((target,), {})],
                             "缺失图标时必须委托 make_icons.write_icons")

            for name in ("start.ico", "stop.ico"):
                with open(target / name, "wb") as file:
                    file.write(b"ICO")
            calls.clear()
            module.ensure_icons()
        self.assertEqual(calls, [], "图标齐全时不得重复生成")

    def test_packaged_icons_share_brand_glass_seven_sizes(self):
        from PIL import Image

        payloads = {}
        for name in ("start.ico", "stop.ico"):
            path = os.path.join(PACKAGING, "icons", name)
            with Image.open(path) as icon:
                self.assertEqual(sorted(icon.ico.sizes()), [
                    (size, size) for size in (16, 24, 32, 48, 64, 128, 256)],
                    "%s 必须统一为 7 个品牌尺寸" % name)
            with open(path, "rb") as file:
                payloads[name] = file.read()
        self.assertEqual(payloads["start.ico"], payloads["stop.ico"],
                         "启动与停止图标必须使用同一玻璃品牌图")


class BundleSnapshotGateTest(unittest.TestCase):
    """MANIFEST 快照必须覆盖锁文件全部发行包，且不早于锁文件修改时间。"""

    def _now_iso(self, offset_seconds=0):
        moment = datetime.datetime.now(datetime.timezone.utc) + \
            datetime.timedelta(seconds=offset_seconds)
        return moment.isoformat()

    def _past(self, seconds=3600):
        return datetime.datetime.now().timestamp() - seconds

    def _root(self, manifest_names, lock_names, generated_at=None,
              lock_time=None):
        root = tempfile.mkdtemp(prefix="aivideo_bundle_gate_")
        self.addCleanup(shutil.rmtree, root, True)
        bundle = os.path.join(root, build_checks.BUNDLE_DIRNAME)
        os.makedirs(os.path.join(bundle, build_checks.LICENSE_SUBDIR))
        for name in build_checks.REQUIRED_LICENSES:
            _write(os.path.join(bundle, build_checks.LICENSE_SUBDIR, name),
                   b"full license text")
        lock = os.path.join(root, build_checks.LOCK_NAME)
        _write(lock, "".join("%s==1.0\n" % name for name in lock_names),
               mode="w")
        if lock_time is not None:
            os.utime(lock, (lock_time, lock_time))
        payload = {
            "schema_version": 1,
            "generated_at": generated_at or self._now_iso(),
            "package_count": len(manifest_names),
            "packages": [{"name": name, "version": "1.0"}
                         for name in manifest_names],
        }
        _write(os.path.join(bundle, build_checks.MANIFEST_NAME),
               json.dumps(payload).encode("utf-8"))
        return bundle

    def test_manifest_missing_lock_packages_blocks_build(self):
        bundle = self._root(["anyio"], ["anyio", "PySide6-Addons", "shiboken6"],
                            lock_time=self._past())
        with self.assertRaises(RuntimeError) as caught:
            build_checks.require_third_party_bundle(bundle)
        message = str(caught.exception).lower()
        self.assertIn("pyside6-addons", message)
        self.assertIn("shiboken6", message)
        self.assertIn("collect_notices.py", message)

    def test_stale_snapshot_blocks_build(self):
        bundle = self._root(
            ["anyio"], ["anyio"],
            generated_at="2020-01-01T00:00:00+00:00",
            lock_time=datetime.datetime.now().timestamp())
        with self.assertRaises(RuntimeError) as caught:
            build_checks.require_third_party_bundle(bundle)
        message = str(caught.exception)
        self.assertIn("requirements.lock.txt", message)
        self.assertIn("collect_notices.py", message)

    def test_fresh_manifest_covering_lock_packages_passes(self):
        bundle = self._root(
            ["AnyIO", "PySide6_Addons", "shiboken6"],
            ["anyio", "PySide6-Addons", "shiboken6"],
            lock_time=self._past())
        self.assertEqual(build_checks.require_third_party_bundle(bundle), bundle)

    def test_lock_names_are_normalized_pep503(self):
        root = tempfile.mkdtemp(prefix="aivideo_lock_names_")
        self.addCleanup(shutil.rmtree, root, True)
        lock = _write(os.path.join(root, "requirements.lock.txt"),
                      "# comment\nPySide6_Addons==6.8.3\n"
                      "typing_extensions==4.16.0\n"
                      "opencv-python==5.1.0.95\n", mode="w")
        self.assertEqual(build_checks.lock_package_names(lock),
                         ["pyside6-addons", "typing-extensions",
                          "opencv-python"])

    def test_repository_bundle_covers_lock_and_is_fresh(self):
        bundle = os.path.join(ROOT, build_checks.BUNDLE_DIRNAME)
        self.assertEqual(build_checks.bundle_problems(bundle), [],
                         "仓库内 THIRD_PARTY_BUNDLE 必须是覆盖当前锁文件的新快照")
        with open(os.path.join(bundle, build_checks.MANIFEST_NAME),
                  encoding="utf-8") as file:
            payload = json.load(file)
        self.assertGreater(payload["package_count"], 55)
        covered = {build_checks.normalize_package_name(item["name"])
                   for item in payload["packages"]}
        for name in ("pyside6", "pyside6-addons", "pyside6-essentials",
                     "shiboken6"):
            with self.subTest(name=name):
                self.assertIn(name, covered)


class SourceOfferBuildGateTest(unittest.TestCase):
    def tmpdir(self):
        path = tempfile.mkdtemp(prefix="aivideo_offer_gate_")
        self.addCleanup(shutil.rmtree, path, True)
        return path

    def test_requirement_defaults_to_on_and_supports_explicit_off(self):
        self.assertTrue(build_checks.source_offer_required({}))
        for value in ("1", "true", "YES", "on"):
            with self.subTest(value=value):
                self.assertTrue(build_checks.source_offer_required(
                    {build_checks.ENV_REQUIRE_SOURCE_OFFER: value}))
        for value in ("0", "false", "NO", "off"):
            with self.subTest(value=value):
                self.assertFalse(build_checks.source_offer_required(
                    {build_checks.ENV_REQUIRE_SOURCE_OFFER: value}))

    def test_missing_offer_blocks_release_build_with_actionable_error(self):
        root = self.tmpdir()
        with self.assertRaises(RuntimeError) as caught:
            build_checks.require_source_offer(
                root, env={build_checks.ENV_REQUIRE_SOURCE_OFFER: "1"})
        message = str(caught.exception)
        self.assertIn("SOURCE_OFFER", message)
        self.assertIn("make_source_offer.py", message)
        self.assertIn("AIVIDEO_REQUIRE_SOURCE_OFFER=0", message)

    def test_empty_offer_is_not_accepted_as_release_material(self):
        root = self.tmpdir()
        _write(os.path.join(root, "packaging", "SOURCE_OFFER.md"), b"")
        with self.assertRaises(RuntimeError):
            build_checks.require_source_offer(
                root, env={build_checks.ENV_REQUIRE_SOURCE_OFFER: "1"})

    def test_dev_build_can_explicitly_skip_and_prints_non_release_warning(self):
        root = self.tmpdir()
        warnings = io.StringIO()
        with contextlib.redirect_stderr(warnings):
            path = build_checks.require_source_offer(
                root, env={build_checks.ENV_REQUIRE_SOURCE_OFFER: "0"})
        self.assertEqual(path, "")
        self.assertIn("非发布", warnings.getvalue())
        self.assertIn("SOURCE_OFFER", warnings.getvalue())

    def test_existing_offer_is_returned_and_not_warned_about(self):
        root = self.tmpdir()
        offer = _write(os.path.join(root, "packaging", "SOURCE_OFFER.md"),
                       b"# Source Offer\n")
        warnings = io.StringIO()
        with contextlib.redirect_stderr(warnings):
            path = build_checks.require_source_offer(
                root, env={build_checks.ENV_REQUIRE_SOURCE_OFFER: "0"})
        self.assertEqual(path, offer)
        self.assertEqual(warnings.getvalue(), "")


class VendorToolTest(unittest.TestCase):
    def test_rapidocr_config_and_models_are_collected(self):
        entries = vendor_tools.rapidocr_asset_entries()
        sources = [os.fspath(item[0]).replace("\\", "/") for item in entries]
        destinations = {os.fspath(item[1]).replace("\\", "/") for item in entries}
        self.assertTrue(any(path.endswith("rapidocr_onnxruntime/config.yaml")
                            for path in sources))
        self.assertEqual(
            sum(1 for path in sources if path.endswith(".onnx")
                and "/rapidocr_onnxruntime/models/" in path), 3)
        self.assertIn("rapidocr_onnxruntime", destinations)
        self.assertIn("rapidocr_onnxruntime/models", destinations)

    def test_vendor_manifest_records_version_source_and_obligations(self):
        manifest = vendor_tools.load_manifest()
        by_name = {item["name"]: item for item in manifest["tools"]}
        for name in ("ffmpeg", "ffprobe", "yt-dlp"):
            with self.subTest(name=name):
                self.assertIn(name, by_name)
                self.assertTrue(by_name[name]["version"])
                self.assertTrue(by_name[name]["source"])
                self.assertTrue(by_name[name]["commercial_obligation"])
        self.assertIn("GPL", by_name["ffmpeg"]["commercial_obligation"])
        self.assertIn("源代码", by_name["ffmpeg"]["commercial_obligation"])
        self.assertEqual(by_name["ffmpeg"]["source_offer"],
                         vendor_tools.SOURCE_OFFER_NAME)
        self.assertEqual(by_name["ffprobe"]["source_offer"],
                         vendor_tools.SOURCE_OFFER_NAME)
        compliance = manifest["source_compliance"]
        self.assertEqual(compliance["source_offer"],
                         vendor_tools.SOURCE_OFFER_NAME)
        self.assertEqual(compliance["license_texts"],
                         list(vendor_tools.REQUIRED_COPYLEFT_LICENSE_TEXTS))
        self.assertIn("libx264", compliance["gpl_components"])
        self.assertIn("libx265", compliance["gpl_components"])

    def test_binary_entries_use_pyinstaller_destination_root(self):
        paths = [os.path.join(self.tmpdir(), name)
                 for name in ("ffmpeg.exe", "ffprobe.exe")]
        for path in paths:
            _write(path)
        records = [{"name": "ffmpeg", "path": paths[0]},
                   {"name": "ffprobe", "path": paths[1]}]
        self.assertEqual(vendor_tools.binary_entries(records),
                         [(paths[0], "."), (paths[1], ".")])

    def tmpdir(self):
        path = tempfile.mkdtemp(prefix="aivideo_vendor_")
        self.addCleanup(shutil.rmtree, path, True)
        return path


REPO_URL = "https://github.com/release-owner/aivideo-studio"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
TAG = "v2.0.0"


LICENSE_FIXTURES = {
    "GPL-3.0-or-later.txt": (
        "GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n"
        "Everyone is permitted to copy and distribute verbatim copies.\n"
        "END OF TERMS AND CONDITIONS\n"
        "How to Apply These Terms to Your New Programs\n"),
    "GPL-2.0.txt": (
        "GNU GENERAL PUBLIC LICENSE\nVersion 2, June 1991\n"
        "Everyone is permitted to copy and distribute verbatim copies.\n"
        "END OF TERMS AND CONDITIONS\n"
        "How to Apply These Terms to Your New Programs\n"),
    "LGPL-2.1.txt": (
        "GNU LESSER GENERAL PUBLIC LICENSE\nVersion 2.1, February 1999\n"
        "Everyone is permitted to copy and distribute verbatim copies.\n"
        "END OF TERMS AND CONDITIONS\n"
        "How to Apply These Terms to Your New Libraries\n"),
    "LGPL-3.0.txt": (
        "GNU LESSER GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n"
        "This version incorporates the terms of version 3 of the GNU GPL.\n"
        "6. Revised Versions of the GNU Lesser General Public License.\n"),
}


class SourceOfferTest(unittest.TestCase):
    def setUp(self):
        self.module = _load_source_offer()
        self.tmp = tempfile.mkdtemp(prefix="aivideo_offer_")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_public_repo_url_is_required_and_placeholders_are_rejected(self):
        bad_urls = (
            "",
            "not-a-url",
            "http://github.com/owner/repo",
            "https://localhost/owner/repo",
            "https://127.0.0.1/owner/repo",
            "https://example.com/owner/repo",
            "https://github.com/owner/{{REPO}}",
            "https://github.com/owner/repo?token=secret",
        )
        for url in bad_urls:
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.module.validate_repo_url(url)
        self.assertEqual(self.module.validate_repo_url(REPO_URL), REPO_URL)

    def test_missing_repo_url_never_writes_a_fake_offer(self):
        target = os.path.join(self.tmp, "SOURCE_OFFER.md")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.module.main(
                ["--version", "2.0.0", "--output", target]), 2)
        self.assertFalse(os.path.exists(target))

    def test_offer_contains_placeholders_sources_components_and_build_steps(self):
        text = self.module.render_offer(REPO_URL, "2.0.0")
        self.assertIn(REPO_URL, text)
        self.assertIn("2.0.0", text)
        self.assertIn("{{COMMIT}}", text)
        self.assertIn("{{TAG}}", text)
        self.assertIn("{{COMMIT_OR_TAG}}", text)
        self.assertIn(".zip", text)
        self.assertIn(".tar.gz", text)
        for token in ("GPL", "LGPL", "ffmpeg", "libx264", "libx265",
                      "Corresponding Source", "Build Instructions",
                      "requirements.lock.txt", "ai_video_studio.spec",
                      "collect_notices.py", "make_source_offer.py"):
            with self.subTest(token=token):
                self.assertIn(token, text)
        self.assertEqual(self.module.validate_offer_text(text), [])
        self.assertTrue(self.module.validate_offer_text(
            text, require_filled=True),
            "严格发布前必须阻断尚未填写的 commit/tag 占位")

    def test_offer_uses_plain_text_for_windows_users(self):
        text = self.module.render_offer(REPO_URL, "2.0.0", commit=COMMIT, tag=TAG)
        for token in ("# Source Offer", "**", "```", "|---", "](", "`"):
            with self.subTest(token=token):
                self.assertNotIn(token, text)
        for token in ("Source Offer", "Version:", "Repository:", "Commit:", "Tag:"):
            with self.subTest(token=token):
                self.assertIn(token, text)
        self.assertEqual(self.module.validate_offer_text(text, require_filled=True), [])

    def test_filled_commit_and_tag_remove_placeholders(self):
        text = self.module.render_offer(
            REPO_URL, "2.0.0", commit=COMMIT, tag=TAG)
        self.assertIn(COMMIT, text)
        self.assertIn(TAG, text)
        self.assertNotIn("{{COMMIT_OR_TAG}}", text)
        self.assertNotIn("{{COMMIT}}", text)
        self.assertNotIn("{{TAG}}", text)
        self.assertIn("/archive/%s.zip" % COMMIT, text)
        self.assertIn("/archive/%s.tar.gz" % COMMIT, text)
        self.assertEqual(self.module.validate_offer_text(
            text, require_filled=True), [])

    def test_unknown_host_needs_explicit_archive_urls(self):
        with self.assertRaises(ValueError):
            self.module.render_offer("https://git.sr.ht/~alice/aivideo", "1.0")
        text = self.module.render_offer(
            "https://git.sr.ht/~alice/aivideo", "1.0",
            source_zip_url="https://mirror.aivideo-studio.net/aivideo-1.0.zip",
            source_tar_url="https://mirror.aivideo-studio.net/aivideo-1.0.tar.gz")
        self.assertIn("https://mirror.aivideo-studio.net/aivideo-1.0.zip", text)
        self.assertIn("https://mirror.aivideo-studio.net/aivideo-1.0.tar.gz", text)

    def test_cli_writes_offer_to_requested_path(self):
        target = os.path.join(self.tmp, "SOURCE_OFFER.md")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.module.main([
                "--repo-url", REPO_URL, "--version", "2.0.0",
                "--commit", COMMIT, "--tag", TAG, "--output", target]), 0)
        with open(target, encoding="utf-8") as file:
            text = file.read()
        self.assertIn(COMMIT, text)
        self.assertEqual(self.module.validate_offer_text(
            text, require_filled=True), [])


class PortProbeTest(unittest.TestCase):
    def test_existing_service_is_preferred_across_8000_8020(self):
        ports = list(range(8000, 8021))
        url = port_probe.find_existing_url(
            ports=ports, probe=lambda port: port == 8017)
        self.assertEqual(url, "http://127.0.0.1:8017")

    def test_free_port_selection_skips_occupied_ports(self):
        ports = list(range(8000, 8021))
        chosen = port_probe.select_free_port(
            ports=ports,
            available=lambda port: port >= 8003)
        self.assertEqual(chosen, 8003)

    def test_choose_prefers_runtime_url_without_blind_scanning(self):
        probed = []
        self.assertEqual(
            port_probe.choose_launch_target(
                runtime_url="http://127.0.0.1:8001",
                probe=lambda port: probed.append(port) or True,
                available=lambda port: True),
            ("existing", "http://127.0.0.1:8001"))
        self.assertEqual(probed, [8001])

        probed.clear()
        self.assertEqual(
            port_probe.choose_launch_target(
                ports=[8000, 8001], runtime_url="",
                probe=lambda port: probed.append(port) or False,
                available=lambda port: port == 8001),
            ("port", 8001))
        self.assertEqual(probed, [], "没有 runtime.json 时不得盲扫端口")

        self.assertEqual(
            port_probe.choose_launch_target(
                ports=[8000], runtime_url="", probe=lambda port: False,
                available=lambda port: False),
            (None, None))


class NoticeCollectionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aivideo_notices_")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    @contextlib.contextmanager
    def _no_repo_offer(self):
        """负向用例隔离仓库里真实存在的 SOURCE_OFFER.md，避免被自动 staging。"""
        empty = os.path.join(self.tmp, "no-offer-roots")
        os.makedirs(empty, exist_ok=True)
        with mock.patch.object(collect_notices, "ROOT", empty), \
                mock.patch.object(collect_notices, "_HERE", empty):
            yield

    def test_license_filename_patterns(self):
        for name in ("LICENSE", "LICENSE.txt", "LICENSE_GEOS",
                     "LICENSE-3RD-PARTY.txt", "ThirdPartyNotices.txt",
                     "License.txt", "EULA", "NOTICE", "COPYING.LESSER",
                     "GPL-3.0-or-later.txt", "GPL-2.0.txt", "LGPL-2.1.txt"):
            with self.subTest(name=name):
                self.assertTrue(collect_notices.is_license_filename(name))
        for name in ("README.md", "LICENSES", "licensee.txt", "app.dll"):
            with self.subTest(name=name):
                self.assertFalse(collect_notices.is_license_filename(name))

    def _fake_dist(self, root, name, version, files, license_expr="MIT"):
        class _FakeDist:
            def __init__(self):
                self.metadata = {"Name": name, "Version": version,
                                 "License-Expression": license_expr}
                self.version = version
                self.files = files

            def locate_file(self, entry):
                return os.path.join(root, os.fspath(entry))

        return _FakeDist()

    def test_collect_distribution_licenses_copies_license_variants(self):
        root = os.path.join(self.tmp, "site-packages")
        rel = ["demo-1.0.dist-info/licenses/LICENSE",
               "demo-1.0.dist-info/licenses/ThirdPartyNotices.txt",
               "demo-1.0.dist-info/licenses/LICENSE_GEOS",
               "demo-1.0.dist-info/METADATA"]
        for item in rel:
            _write(os.path.join(root, item), b"license text")
        dist = self._fake_dist(root, "Demo", "1.0", rel)
        bundle = os.path.join(self.tmp, "bundle")
        record = collect_notices.collect_distribution_licenses(dist, bundle)
        self.assertFalse(record["missing"])
        self.assertEqual(record["name"], "Demo")
        self.assertEqual(len(record["files"]), 3)
        for item in record["files"]:
            self.assertEqual(len(item["sha256"]), 64)
            self.assertTrue(os.path.isfile(
                os.path.join(bundle, item["dest"].replace("/", os.sep))))
        self.assertTrue(any(item["dest"].endswith("LICENSE_GEOS")
                            for item in record["files"]))

    def test_missing_license_is_reported_not_faked(self):
        root = os.path.join(self.tmp, "site-packages")
        _write(os.path.join(root, "demo-1.0.dist-info/README.md"), b"readme")
        dist = self._fake_dist(
            root, "Demo", "1.0", ["demo-1.0.dist-info/README.md"])
        bundle = os.path.join(self.tmp, "bundle")
        record = collect_notices.collect_distribution_licenses(dist, bundle)
        self.assertTrue(record["missing"])
        self.assertEqual(record["files"], [])

    def test_environment_collection_writes_manifest_and_missing_list(self):
        root = os.path.join(self.tmp, "site-packages")
        _write(os.path.join(root, "good-1.0.dist-info/LICENSE"), b"MIT")
        _write(os.path.join(root, "empty-1.0.dist-info/README.md"), b"none")
        good = self._fake_dist(root, "Good", "1.0",
                               ["good-1.0.dist-info/LICENSE"])
        empty = self._fake_dist(root, "Empty", "1.0",
                                ["empty-1.0.dist-info/README.md"])
        bundle = os.path.join(self.tmp, "bundle")
        packages, missing = collect_notices.collect_environment_licenses(
            bundle, distributions=[good, empty])
        self.assertEqual(len(packages), 2)
        self.assertEqual(missing, [{"name": "Empty", "version": "1.0"}])
        manifest = os.path.join(bundle, collect_notices.MANIFEST_NAME)
        self.assertTrue(os.path.isfile(manifest))
        with open(manifest, encoding="utf-8") as file:
            payload = json.load(file)
        self.assertEqual(payload["package_count"], 2)

    def test_gpl_detection_covers_x264_x265_and_enable_gpl_ffmpeg(self):
        dist = os.path.join(self.tmp, "dist", "AIVideoStudio")
        _write(os.path.join(dist, "_internal", "av.libs", "libx264-165.dll"),
               b"MZ x264")
        _write(os.path.join(dist, "_internal", "av.libs", "libx265.dll"),
               b"MZ x265")
        _write(os.path.join(dist, "ffmpeg.exe"),
               b"configuration: --enable-gpl --enable-version3")
        _write(os.path.join(dist, "ffprobe.exe"),
               b"configuration: --disable-gpl")
        _write(os.path.join(dist, "app.exe"), b"this string is --enable-gpl only")
        findings = collect_notices.scan_gpl_artifacts([dist])
        kinds = sorted(item["kind"] for item in findings)
        self.assertEqual(kinds, ["ffmpeg-gpl", "gpl-encoder", "gpl-encoder"])
        self.assertTrue(any(item["path"].endswith("ffmpeg.exe")
                            for item in findings))
        self.assertIsNone(collect_notices.inspect_binary(
            os.path.join(dist, "ffprobe.exe")))
        self.assertIsNone(collect_notices.inspect_binary(
            os.path.join(dist, "app.exe")))

    def test_collect_writes_json_report_and_strict_exit_code(self):
        dist = os.path.join(self.tmp, "dist")
        _write(os.path.join(dist, "libx264-165.dll"), b"MZ")
        out = os.path.join(self.tmp, "bundle")
        report_path = os.path.join(self.tmp, "report.json")
        with self._no_repo_offer():
            report = collect_notices.collect(
                out_dir=out, dist_dir=dist, report_path=report_path,
                include_environment=False)
        self.assertFalse(report["gpl_ok"])
        self.assertFalse(report["gpl_check"]["dist_ok"])
        self.assertEqual(len(report["gpl_check"]["findings"]), 1)
        with open(report_path, encoding="utf-8") as file:
            stored = json.load(file)
        self.assertFalse(stored["gpl_ok"])
        self.assertEqual(stored["package_count"], 0)

        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()), self._no_repo_offer():
            self.assertEqual(collect_notices.main(
                ["--no-env", "--dist", dist, "--out",
                 os.path.join(self.tmp, "out2"), "--report",
                 os.path.join(self.tmp, "report2.json")]), 0)
            self.assertEqual(collect_notices.main(
                ["--no-env", "--strict", "--dist", dist, "--out",
                 os.path.join(self.tmp, "out3"), "--report",
                 os.path.join(self.tmp, "report3.json")]), 2)

    def _compliant_dist(self, with_offer=True, license_names=None):
        """构造一个含 GPL ffmpeg/x264 的 dist，许可文本与 offer 都放在 dist 内。"""
        source_offer = _load_source_offer()
        dist = os.path.join(
            tempfile.mkdtemp(prefix="dist-compliant-", dir=self.tmp),
            "AIVideoStudio")
        _write(os.path.join(dist, "_internal", "av.libs", "libx264-165.dll"),
               b"MZ x264")
        _write(os.path.join(dist, "_internal", "av.libs", "libx265.dll"),
               b"MZ x265")
        _write(os.path.join(dist, "ffmpeg.exe"),
               b"configuration: --enable-gpl --enable-version3")
        license_dir = os.path.join(dist, collect_notices.BUNDLE_DIRNAME,
                                   collect_notices.LICENSE_SUBDIR)
        names = (list(LICENSE_FIXTURES) if license_names is None
                 else list(license_names))
        for name in names:
            _write(os.path.join(license_dir, name),
                   LICENSE_FIXTURES[name].encode("utf-8"))
        if with_offer:
            _write(os.path.join(dist, collect_notices.SOURCE_OFFER_NAME),
                   source_offer.render_offer(
                       REPO_URL, "2.0.0", commit=COMMIT, tag=TAG),
                   mode="w")
        return dist

    def _strict(self, dist, tag):
        out = os.path.join(self.tmp, "out-" + tag)
        report = os.path.join(self.tmp, "report-%s.json" % tag)
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            code = collect_notices.main([
                "--no-env", "--strict", "--no-seed-licenses",
                "--dist", dist, "--out", out, "--report", report])
        return code, out, report

    def test_gpl_binaries_pass_strict_when_dist_has_licenses_and_offer(self):
        dist = self._compliant_dist()
        code, out, report_path = self._strict(dist, "ok")
        self.assertEqual(code, 0)
        with open(report_path, encoding="utf-8") as file:
            report = json.load(file)
        compliance = report["gpl_check"]["source_offer"]
        self.assertTrue(compliance["ok"], compliance)
        self.assertTrue(report["gpl_check"]["dist_ok"])
        self.assertTrue(compliance["required"])
        self.assertEqual(compliance["missing_license_texts"], [])
        self.assertEqual(compliance["errors"], [])
        self.assertTrue(os.path.isfile(
            os.path.join(dist, collect_notices.SOURCE_OFFER_NAME)))
        self.assertTrue(any(
            os.path.isfile(os.path.join(
                dist, collect_notices.BUNDLE_DIRNAME,
                collect_notices.LICENSE_SUBDIR, name))
            for name in LICENSE_FIXTURES), "dist 内许可文本必须可读取")

    def test_stub_license_text_is_not_treated_as_full_license(self):
        root = os.path.join(self.tmp, "stub-licenses")
        for name, text in LICENSE_FIXTURES.items():
            if name == "GPL-3.0-or-later.txt":
                text = ("GNU GENERAL PUBLIC LICENSE\n"
                        "Version 3, 29 June 2007\n")
            _write(os.path.join(root, name), text.encode("utf-8"))
        found = collect_notices.find_license_texts([root])
        self.assertIn("GPL-3.0", found["missing"])

    def test_missing_offer_blocks_strict_release(self):
        dist = self._compliant_dist(with_offer=False)
        with self._no_repo_offer():
            code, _out, report_path = self._strict(dist, "no-offer")
        self.assertEqual(code, 2)
        with open(report_path, encoding="utf-8") as file:
            report = json.load(file)
        compliance = report["gpl_check"]["source_offer"]
        self.assertFalse(compliance["ok"])
        self.assertIn("SOURCE_OFFER", " ".join(compliance["errors"]))

    def test_missing_gpl_or_lgpl_text_blocks_strict_release(self):
        for missing in ("GPL-2.0.txt", "GPL-3.0-or-later.txt",
                        "LGPL-2.1.txt", "LGPL-3.0.txt"):
            with self.subTest(missing=missing):
                dist = self._compliant_dist(
                    license_names=[name for name in LICENSE_FIXTURES
                                   if name != missing])
                code, _out, report_path = self._strict(
                    dist, "missing-" + missing.replace(".", "-"))
                self.assertEqual(code, 2)
                with open(report_path, encoding="utf-8") as file:
                    report = json.load(file)
                compliance = report["gpl_check"]["source_offer"]
                self.assertFalse(compliance["ok"])
                self.assertTrue(compliance["missing_license_texts"])

    def test_placeholder_offer_blocks_strict_release(self):
        source_offer = _load_source_offer()
        dist = self._compliant_dist(with_offer=False)
        _write(os.path.join(dist, collect_notices.SOURCE_OFFER_NAME),
               source_offer.render_offer(REPO_URL, "2.0.0"), mode="w")
        with self._no_repo_offer():
            code, _out, report_path = self._strict(dist, "placeholder")
        self.assertEqual(code, 2)
        with open(report_path, encoding="utf-8") as file:
            report = json.load(file)
        self.assertFalse(report["gpl_check"]["source_offer"]["ok"])

    def test_clean_dist_without_offer_is_not_blocked(self):
        dist = os.path.join(self.tmp, "dist-clean")
        _write(os.path.join(dist, "ffmpeg.exe"),
               b"configuration: --disable-gpl")
        _write(os.path.join(dist, "app.exe"), b"MZ")
        code, _out, report_path = self._strict(dist, "clean")
        self.assertEqual(code, 0)
        with open(report_path, encoding="utf-8") as file:
            report = json.load(file)
        self.assertFalse(report["gpl_check"]["source_offer"]["required"])
        self.assertTrue(report["gpl_check"]["source_offer"]["ok"])

    def test_collect_stages_canonical_license_texts_into_bundle(self):
        out = os.path.join(self.tmp, "bundle-seeded")
        collect_notices.collect(
            out_dir=out, include_environment=False, seed_licenses=True)
        license_dir = os.path.join(
            out, collect_notices.LICENSE_SUBDIR)
        for name in LICENSE_FIXTURES:
            with self.subTest(name=name):
                self.assertTrue(os.path.isfile(
                    os.path.join(license_dir, name)), name)
        found = collect_notices.find_license_texts([out])
        self.assertEqual(found["missing"], [])


class PrivacyDocumentTest(unittest.TestCase):
    def test_desktop_privacy_policy_contains_required_contracts(self):
        text = _read("PRIVACY.md")
        for token in ("本地优先", "无遥测", "不收集浏览历史", "BYOK",
                      "豆包", "DeepSeek", "画面语义", "联网检索",
                      "AI 自动命名说话人", "字幕片段", "关闭时不外发",
                      "Speaker auto-naming", "127.0.0.1", r"%LOCALAPPDATA%\AIVideoStudio",
                      "一键删除", "删除", "Chrome Web Store",
                      "Edge Add-ons", "English Summary", "API Key"):
            with self.subTest(token=token):
                self.assertIn(token, text)
        self.assertIn("不上传浏览历史", _read("extension", "popup.html"))

    def test_extension_privacy_policy_meets_store_review_requirements(self):
        text = _read("extension", "PRIVACY_POLICY.md")
        for token in ("Chrome Web Store", "Edge Add-ons", "单一用途",
                      "activeTab", "storage", "host_permissions", "127.0.0.1",
                      "浏览历史", "远程代码", "配对", "English Summary",
                      "删除"):
            with self.subTest(token=token):
                self.assertIn(token, text)
        self.assertIn("不上传数据到开发者", text)


class InstallerAndRequirementsTest(unittest.TestCase):
    def test_inno_setup_is_per_user_with_optional_data_removal(self):
        text = _read_packaging("installer.iss")
        for token in ("PrivilegesRequired=lowest",
                      r"{localappdata}\Programs\AIVideoStudio",
                      r"{localappdata}\AIVideoStudio",
                      "{autodesktop}", "{autoprograms}", "desktopicon",
                      "CurUninstallStepChanged", "MsgBox", "MB_YESNO",
                      "LicenseFile", "InfoBeforeFile", "InfoAfterFile",
                      "PRIVACY.md", "THIRD_PARTY_NOTICES.md",
                      "THIRD_PARTY_BUNDLE", "LICENSE_NOTICE.txt", "TRADEMARK.md", "GPL v3",
                      "SOURCE_OFFER.md", "源码",
                      "--stop", "停止服务", "UninstallRun"):
            with self.subTest(token=token):
                self.assertIn(token, text)
        self.assertNotIn("PrivilegesRequired=admin", text)

    def test_inno_uses_chinese_language_file(self):
        text = _read_packaging("installer.iss")
        self.assertIn(r"Languages\ChineseSimplified.isl", text)
        self.assertNotIn("compiler:Default.isl", text)
        self.assertIn('Name: "chinesesimp"', text)

    def test_inno_uses_start_icon_for_setup_and_stop_icon_for_stop_shortcut(self):
        text = _read_packaging("installer.iss")
        setup_lines = [line for line in text.splitlines()
                       if line.startswith("SetupIconFile=")]
        self.assertEqual(len(setup_lines), 1)
        self.assertIn(r"icons\start.ico", setup_lines[0])
        self.assertNotIn("stop.ico", setup_lines[0])

        files = text.split("[Files]", 1)[1].split("[", 1)[0]
        self.assertIn(r'Source: "icons\stop.ico"; DestDir: "{app}"', files)

        icons = text.split("[Icons]", 1)[1].split("[", 1)[0]
        stop_lines = [line for line in icons.splitlines()
                      if "停止服务" in line]
        self.assertEqual(len(stop_lines), 1)
        self.assertIn(r'IconFilename: "{app}\stop.ico"', stop_lines[0])
        start_lines = [line for line in icons.splitlines()
                       if line.startswith("Name:")
                       and "停止服务" not in line
                       and r'Filename: "{app}\{#MyAppExeName}"' in line]
        self.assertTrue(start_lines)
        for line in start_lines:
            self.assertNotIn("stop.ico", line,
                             "启动快捷方式不应使用停止图标")

    def test_inno_deletes_stale_program_files_before_upgrade(self):
        text = _read_packaging("installer.iss")
        self.assertIn("[InstallDelete]", text)
        section = text.split("[InstallDelete]", 1)[1].split("[", 1)[0]
        for token in ("_internal", "THIRD_PARTY_BUNDLE",
                      "AIVideoStudio.exe", "aivideo-cli.exe",
                      "yt-dlp.exe", "stop.ico", "docs"):
            with self.subTest(token=token):
                self.assertIn(token, section)
        self.assertNotIn(r"localappdata}\AIVideoStudio", section,
                         "InstallDelete 不得删除用户数据目录")

    def test_inno_bundle_is_mandatory_at_compile_time(self):
        text = _read_packaging("installer.iss")
        bundle_lines = [line for line in text.splitlines()
                        if r'Source: "..\THIRD_PARTY_BUNDLE\*"' in line]
        self.assertEqual(len(bundle_lines), 1)
        self.assertNotIn("skipifsourcedoesntexist", bundle_lines[0],
                         "THIRD_PARTY_BUNDLE 缺失时安装器必须编译失败")
        self.assertIn("THIRD_PARTY_BUNDLE", text)

    def test_inno_copies_bundled_skill_to_install_root(self):
        text = _read_packaging("installer.iss")
        files = text.split("[Files]", 1)[1].split("[", 1)[0]
        skill_lines = [line for line in files.splitlines()
                       if r'DestDir: "{app}\skill"' in line]
        self.assertEqual(len(skill_lines), 1, skill_lines)
        line = skill_lines[0]
        self.assertIn(r'Source: "{#DistDir}\_internal\skill\*"', line)
        self.assertIn("skipifsourcedoesntexist", line)
        self.assertIn("recursesubdirs", line)

    def test_inno_sets_file_version_resource(self):
        text = _read_packaging("installer.iss")
        self.assertIn("VersionInfoVersion={#MyAppVersion}", text)
        self.assertIn('MyAppVersion "2.0.9"', text)

    def test_compliance_copy_keeps_gpl_and_source_obligations(self):
        installer = _read_packaging("installer.iss")
        notice = _read_packaging("LICENSE_NOTICE.txt")
        for label, text in (("installer", installer), ("notice", notice)):
            for token in ("GPL 全功能源码可用", "商业授权",
                          "不设授权码", "激活服务器", "功能锁",
                          "SOURCE_OFFER", "第三方"):
                with self.subTest(source=label, token=token):
                    self.assertIn(token, text)
            for obsolete in ("¥", "29.9", "49.9", "19.9", "买断",
                             "一次购买", "永久使用", "持续免费更新",
                             "价格", "定价", "退款", "商户", "订单",
                             "支付", "销售", "SLA", "专属客服", "付费交付"):
                with self.subTest(source=label, obsolete=obsolete):
                    self.assertNotIn(obsolete, text)

    def test_user_docs_do_not_carry_pricing_or_payment_terms(self):
        documents = {
            "README.md": _read("README.md"),
            "PRIVACY.md": _read("PRIVACY.md"),
            "TRADEMARK.md": _read("TRADEMARK.md"),
            "CONTRIBUTING.md": _read("CONTRIBUTING.md"),
            "THIRD_PARTY_NOTICES.md": _read("THIRD_PARTY_NOTICES.md"),
            "LICENSE_NOTICE.txt": _read_packaging("LICENSE_NOTICE.txt"),
            "installer.iss": _read_packaging("installer.iss"),
        }
        obsolete_terms = ("¥", "29.9", "49.9", "19.9", "买断",
                          "一次购买", "永久使用", "持续免费更新",
                          "价格", "定价", "退款", "商户", "订单",
                          "支付", "SLA", "专属客服", "付费交付",
                          "售价", "收款", "购买渠道")
        for name, text in documents.items():
            for obsolete in obsolete_terms:
                with self.subTest(document=name, obsolete=obsolete):
                    self.assertNotIn(obsolete, text)

    def test_lock_pins_pyside6_runtime_for_setup_wizard(self):
        lock = {}
        for line in _read("requirements.lock.txt").splitlines():
            if "==" in line:
                name, version = line.split("==", 1)
                lock[name.strip()] = version.strip()
        self.assertEqual(len(lock), 39,
                         "锁文件包数变化时需同步 THIRD_PARTY_NOTICES 的 39 包声明")
        qt_packages = ("PySide6", "PySide6-Addons",
                       "PySide6-Essentials", "shiboken6")
        versions = {name: lock.get(name) for name in qt_packages}
        for name, version in versions.items():
            with self.subTest(name=name):
                self.assertIsNotNone(version, "requirements.lock.txt 缺少 " + name)
        self.assertEqual(len(set(versions.values())), 1,
                         "Qt 包版本必须一致：%s" % versions)
        clean = _read("requirements.clean.txt")
        self.assertIn("PySide6==", clean)

    def test_clean_requirements_exclude_legacy_packages_and_document_variants(self):
        text = _read("requirements.clean.txt")
        active = [line.strip() for line in text.splitlines()
                  if line.strip() and not line.lstrip().startswith("#")]
        self.assertTrue(active)
        self.assertTrue(all("==" in line for line in active))
        lowered = "\n".join(active).lower()
        for forbidden in ("browser-cookie3", "imagehash", "scipy",
                          "pywin32", "wmi", "shadowcopy"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, lowered)
        for token in ("CPU-only", "CUDA", "AIVIDEO_CPU_ONLY",
                      "nvidia-cublas-cu12", "nvidia-cudnn-cu12"):
            with self.subTest(token=token):
                self.assertIn(token, text)
        for package in ("fastapi", "uvicorn", "faster-whisper",
                        "rapidocr-onnxruntime", "sherpa-onnx",
                        "playwright", "yt-dlp"):
            with self.subTest(package=package):
                self.assertTrue(any(line.startswith(package + "==")
                                    for line in active), package)

        lock = {}
        for line in _read("requirements.lock.txt").splitlines():
            if "==" in line:
                name, version = line.split("==", 1)
                lock[name.strip()] = version.strip()
        for line in active:
            name, version = line.split("==", 1)
            self.assertEqual(lock.get(name.strip()), version.strip(), line)
        self.assertFalse(any(name.lower().startswith("nvidia-")
                             for name in lock),
                         "默认 CPU-only 的锁文件不得安装 NVIDIA 轮子")


if __name__ == "__main__":
    unittest.main()
