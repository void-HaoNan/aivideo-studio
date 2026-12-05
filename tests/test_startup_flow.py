# -*- coding: utf-8 -*-
"""启动链路回归：无 runtime 不盲扫、锁竞争轮询、取消、UI 幂等与 shutdown 顺序。

全部离线：端口探测、浏览器打开、uvicorn、单实例锁都用注入的替身，
不启动真实服务、不打开真实浏览器、不读写仓库数据文件。
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import types
import unittest
import urllib.request
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGING = os.path.join(ROOT, "packaging")
for _path in (ROOT, os.path.join(ROOT, "app"), PACKAGING):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def _load_packaging_module(module_name, filename):
    path = os.path.join(PACKAGING, filename)
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


desktop_launcher = _load_packaging_module(
    "aivideo_desktop_launcher_startup", "desktop_launcher.py")
port_probe = _load_packaging_module(
    "aivideo_port_probe_startup", "port_probe.py")

import desktop_shell
import run_server


def tearDownModule():
    """清理进程级退出标记，避免影响同进程后续测试模块。"""
    desktop_launcher._reset_app_closing()


class _FakeClock:
    """每次调用前进固定步长的 perf_counter 替身。"""

    def __init__(self, start=100.0, step=1.0):
        self.now = float(start)
        self.step = float(step)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        value = self.now
        self.now += self.step
        return value


class _RecordingLogger:
    def __init__(self):
        self.info_messages = []
        self.warnings = []

    def info(self, message, *args, **kwargs):
        self.info_messages.append(message % args if args else str(message))

    def warning(self, message, *args, **kwargs):
        self.warnings.append(message % args if args else str(message))

    def debug(self, message, *args, **kwargs):
        pass


class _Lock:
    def __init__(self):
        self.released = 0

    def release(self):
        self.released += 1


class _WorkerStub:
    def __init__(self):
        self.calls = 0

    def shutdown(self):
        self.calls += 1


class _ServerApi:
    """run_server 模块替身：只记录调用，不触碰真实文件/端口。"""

    def __init__(self, runtime_path, lock=None, port=8010):
        self.runtime_path = runtime_path
        self.lock = lock
        self.port = port
        self.lock_calls = []
        self.select_calls = []
        self.writes = []
        self.removes = 0
        self.order = []

    def _acquire_lock(self, allow_multi):
        self.lock_calls.append(allow_multi)
        return self.lock

    def _select_port(self, preferred, last):
        self.select_calls.append((preferred, last))
        return self.port

    def _write_runtime(self, port):
        self.writes.append(int(port))
        self.order.append("runtime-write")
        return {"port": int(port)}

    def _remove_runtime(self):
        self.removes += 1
        self.order.append("runtime")
        return True

    def _runtime_path(self):
        return self.runtime_path


class _RuntimeStub:
    def __init__(self, path):
        self.path = path

    def _runtime_path(self):
        return self.path


class _FakeServer:
    def __init__(self, config):
        self.config = config
        self.started = False
        self.should_exit = False
        self.force_exit = False
        self.run_count = 0

    def run(self):
        self.run_count += 1
        self.started = True


def _fake_uvicorn():
    module = types.ModuleType("uvicorn")
    module.configs = []
    module.servers = []

    def _config(*args, **kwargs):
        config = types.SimpleNamespace(args=args, kwargs=kwargs)
        module.configs.append(config)
        return config

    def _server(config):
        server = _FakeServer(config)
        module.servers.append(server)
        return server

    module.Config = _config
    module.Server = _server
    return module


class _BrokenUvicorn(types.ModuleType):
    def __init__(self):
        super().__init__("uvicorn")

    def Config(self, *args, **kwargs):
        raise RuntimeError("config boom")

    def Server(self, config):
        raise AssertionError("Config 失败后不得创建 Server")


class _BrokenWebview:
    def create_window(self, *args, **kwargs):
        raise RuntimeError("WebView2 初始化失败")

    def start(self):
        raise AssertionError("初始化失败后不得启动窗口")


class _Response:
    def __init__(self, body):
        self.body = body

    def read(self, _size=None):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def _tempdir(testcase):
    path = tempfile.mkdtemp(prefix="aivideo_startup_")
    testcase.addCleanup(shutil.rmtree, path, True)
    return path


class RuntimeDiscoveryTest(unittest.TestCase):
    def test_without_runtime_no_port_is_probed(self):
        probed = []
        with mock.patch.object(desktop_launcher, "_runtime_url", return_value=""):
            url = desktop_launcher.discover_running_url(
                probe=lambda port: probed.append(port) or False)
        self.assertEqual(url, "")
        self.assertEqual(probed, [], "没有 runtime.json 时不得盲扫 8000–8020")

    def test_runtime_candidate_is_probed_before_anything_else(self):
        probed = []
        url = "http://127.0.0.1:8017"
        with mock.patch.object(desktop_launcher, "_runtime_url", return_value=url):
            found = desktop_launcher.discover_running_url(
                probe=lambda port: probed.append(port) or True)
        self.assertEqual(found, url)
        self.assertEqual(probed, [8017])

    def test_stale_runtime_does_not_trigger_default_scan(self):
        probed = []
        with mock.patch.object(desktop_launcher, "_runtime_url",
                               return_value="http://127.0.0.1:8017"):
            found = desktop_launcher.discover_running_url(
                probe=lambda port: probed.append(port) or False)
        self.assertEqual(found, "")
        self.assertEqual(probed, [8017])

    def test_explicit_ports_keep_legacy_diagnostic_scan(self):
        probed = []
        with mock.patch.object(desktop_launcher, "_runtime_url", return_value=""):
            found = desktop_launcher.discover_running_url(
                probe=lambda port: probed.append(port) or port == 8002,
                ports=[8000, 8001, 8002])
        self.assertEqual(found, "http://127.0.0.1:8002")
        self.assertEqual(probed, [8000, 8001, 8002])

    def test_valid_non_object_runtime_json_is_ignored(self):
        for raw in ("[]", '"not-an-object"', "42", "null", "{}"):
            with self.subTest(raw=raw):
                path = os.path.join(_tempdir(self), "runtime.json")
                with open(path, "w", encoding="utf-8") as file:
                    file.write(raw)
                stub = _RuntimeStub(path)
                self.assertEqual(desktop_launcher._runtime_url(stub), "")
                probed = []
                self.assertEqual(
                    desktop_launcher.discover_running_url(
                        server_module=stub,
                        probe=lambda port: probed.append(port) or True),
                    "")
                self.assertEqual(probed, [])
                self.assertEqual(
                    desktop_launcher.wait_for_existing_instance(
                        server_module=stub, timeout=0.0,
                        probe=lambda port: probed.append(port) or True),
                    "")
                self.assertEqual(probed, [])

    def _probe_body(self, body):
        opener = mock.Mock()
        opener.open.return_value = _Response(body)
        with mock.patch.object(desktop_launcher, "_direct_opener",
                               return_value=opener):
            return desktop_launcher.probe_service(8000)

    def test_probe_requires_exact_service_identifier(self):
        self.assertTrue(self._probe_body(
            b'{"service": "video-asr", "status": "ok"}'))
        self.assertFalse(self._probe_body(
            b'{"service": "other", "status": "ok"}'))

    def test_loopback_probe_uses_a_direct_opener_despite_proxy_env(self):
        env = {
            "HTTP_PROXY": "http://203.0.113.9:3128",
            "HTTPS_PROXY": "http://203.0.113.9:3128",
            "ALL_PROXY": "socks5://203.0.113.9:1080",
            "NO_PROXY": "",
            "http_proxy": "http://203.0.113.9:3128",
            "https_proxy": "http://203.0.113.9:3128",
            "all_proxy": "socks5://203.0.113.9:1080",
            "no_proxy": "",
        }
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(urllib.request, "getproxies",
                                  return_value={"http": env["HTTP_PROXY"]}):
            opener = desktop_launcher._direct_opener()
        http_handlers = opener.handle_open.get("http", ())
        self.assertFalse(
            any(isinstance(handler, urllib.request.ProxyHandler)
                for handler in http_handlers),
            "127.0.0.1 探测不得使用环境代理")
        self.assertFalse(
            any(hasattr(handler, "proxy_open") for handler in http_handlers))

    def test_probe_service_opens_health_url_through_direct_opener(self):
        opener = mock.Mock()
        opener.open.return_value = _Response(
            b'{"service": "video-asr", "status": "ok"}')
        with mock.patch.object(desktop_launcher, "_direct_opener",
                               return_value=opener), \
                mock.patch.object(desktop_launcher.urllib.request,
                                  "urlopen") as urlopen:
            self.assertTrue(desktop_launcher.probe_service(8017, timeout=0.2))
        opener.open.assert_called_once_with(
            "http://127.0.0.1:8017/healthz", timeout=0.2)
        urlopen.assert_not_called()


class MainPrecheckTest(unittest.TestCase):
    def _run_main(self, argv=None, patches=None):
        instance = mock.Mock()
        logger = _RecordingLogger()
        shared = [
            mock.patch.object(desktop_launcher, "_runtime_url",
                              return_value=""),
            mock.patch.object(desktop_launcher.runtime_paths, "setup_logging"),
            mock.patch.object(desktop_launcher, "DesktopApp",
                              return_value=instance),
        ]
        with contextlib.ExitStack() as stack:
            for patch in shared + list(patches or []):
                stack.enter_context(patch)
            code = desktop_launcher.main(
                [] if argv is None else argv, logger=logger)
        self.assertEqual(code, 0)
        return instance, logger

    def test_first_launch_does_not_scan_ports(self):
        probed = []

        def probe(port, timeout=0.6):
            probed.append(port)
            return False

        instance, _logger = self._run_main(
            ["--no-browser"],
            [mock.patch.object(desktop_launcher, "probe_service",
                               side_effect=probe)])
        self.assertEqual(probed, [], "首次启动不得预扫 21 个端口")
        instance.run.assert_called_once_with()

    def test_stage_timings_are_logged_without_a_runtime_file(self):
        probed = []

        def probe(port, timeout=0.6):
            probed.append(port)
            return False

        _instance, logger = self._run_main(
            ["--no-browser"],
            [mock.patch.object(desktop_launcher, "probe_service",
                               side_effect=probe)])
        text = "\n".join(logger.info_messages)
        self.assertIn("process_start", text)
        self.assertIn("precheck", text)
        self.assertTrue(all("启动阶段" in line for line in logger.info_messages))

    def test_second_launch_reuses_url_without_starting_or_opening_browser(self):
        url = "http://127.0.0.1:8017"
        output = io.StringIO()
        with mock.patch.object(desktop_launcher, "_runtime_url",
                               return_value=url), \
                mock.patch.object(desktop_launcher, "probe_service",
                                  return_value=True), \
                mock.patch.object(desktop_launcher.runtime_paths,
                                  "setup_logging"), \
                mock.patch.object(desktop_launcher.DesktopApp, "run",
                                  side_effect=AssertionError("不得二次启动")), \
                mock.patch.object(desktop_launcher, "_present_existing",
                                  side_effect=lambda url, no_browser=False: desktop_launcher._open_existing(url, no_browser=no_browser)), \
                mock.patch.object(desktop_launcher.webbrowser, "open") as opened, \
                contextlib.redirect_stdout(output):
            code = desktop_launcher.main([])
        self.assertEqual(code, 0)
        opened.assert_not_called()
        self.assertIn(url, output.getvalue())


class LockContentionTest(unittest.TestCase):
    def test_wait_polls_runtime_and_health_until_ready(self):
        runtime = "http://127.0.0.1:8017"
        clock = _FakeClock(start=0.0, step=1.0)
        sleeps = []
        probed = []
        with mock.patch.object(
                desktop_launcher, "_runtime_url",
                side_effect=["", "", runtime]):
            url = desktop_launcher.wait_for_existing_instance(
                timeout=10.0,
                probe=lambda port: probed.append(port) or True,
                sleep=sleeps.append,
                clock=clock)
        self.assertEqual(url, runtime)
        self.assertEqual(sleeps, [desktop_launcher.LOCK_POLL_INTERVAL,
                                  desktop_launcher.LOCK_POLL_INTERVAL])
        self.assertEqual(probed, [8017], "只探测 runtime 给出的端口")

    def test_wait_returns_empty_after_timeout(self):
        clock = _FakeClock(start=0.0, step=100.0)
        sleeps = []
        with mock.patch.object(desktop_launcher, "_runtime_url",
                               return_value=""):
            url = desktop_launcher.wait_for_existing_instance(
                timeout=1.0, probe=lambda port: True,
                sleep=sleeps.append, clock=clock)
        self.assertEqual(url, "")
        self.assertLessEqual(len(sleeps), 1)

    def test_start_waits_for_existing_instance_before_failing(self):
        api = _ServerApi(os.path.join(_tempdir(self), "runtime.json"), lock=False)
        app = desktop_launcher.DesktopApp(server_module=api, lock_wait=0.25)
        with mock.patch.object(
                desktop_launcher, "wait_for_existing_instance",
                return_value="http://127.0.0.1:8017") as waiter, \
                mock.patch.object(desktop_launcher, "discover_running_url",
                                  return_value=""):
            with self.assertRaises(desktop_launcher.ExistingInstanceError) as caught:
                app.start()
        self.assertEqual(caught.exception.url, "http://127.0.0.1:8017")
        waiter.assert_called_once()
        self.assertEqual(waiter.call_args.kwargs["timeout"], 0.25)
        self.assertIs(waiter.call_args.kwargs["server_module"], api)

    def test_start_reports_timeout_when_lock_holder_never_becomes_healthy(self):
        api = _ServerApi(os.path.join(_tempdir(self), "runtime.json"), lock=False)
        app = desktop_launcher.DesktopApp(server_module=api, lock_wait=0.5)
        with mock.patch.object(
                desktop_launcher, "wait_for_existing_instance",
                return_value="") as waiter, \
                mock.patch.object(desktop_launcher, "discover_running_url",
                                  return_value=""):
            with self.assertRaises(desktop_launcher.ExistingInstanceError) as caught:
                app.start()
        self.assertEqual(caught.exception.url, "")
        self.assertEqual(caught.exception.waited, 0.5)
        waiter.assert_called_once()


class StartupProgressTest(unittest.TestCase):
    def _build_app(self, progress):
        runtime_path = os.path.join(_tempdir(self), "runtime.json")
        api = _ServerApi(runtime_path, lock=_Lock())
        timeline = desktop_launcher.StartupTimeline(
            clock=_FakeClock(), logger=_RecordingLogger(), progress=progress)
        app = desktop_launcher.DesktopApp(
            server_module=api, webview_loader=lambda: None,
            worker_module=_WorkerStub(), timeline=timeline,
            probe=lambda port: True)
        return app, api, timeline

    def test_progress_stages_follow_startup_order(self):
        events = []
        app, _api, _timeline = self._build_app(events.append)
        fake_uvicorn = _fake_uvicorn()
        with mock.patch.dict(sys.modules, {"uvicorn": fake_uvicorn}):
            app.start()
        with mock.patch.object(desktop_launcher.webbrowser, "open",
                               return_value=True):
            backend = app.open_window()
        self.assertEqual(backend, "browser")
        stages = [event["stage"] for event in events]
        self.assertEqual(stages, ["check_instance", "select_port",
                                  "prepare_runtime", "load_server",
                                  "wait_health", "open_ui"])
        self.assertTrue(all("elapsed" in event for event in events))
        config = fake_uvicorn.configs[0]
        self.assertIsNone(config.kwargs["log_config"],
                          "uvicorn 不得覆盖应用日志配置")
        self.assertFalse(config.kwargs["access_log"])
        self.assertEqual(config.kwargs["timeout_graceful_shutdown"],
                         desktop_launcher.GRACEFUL_SHUTDOWN_SECONDS,
                         "SSE 长连接不得拖住 uvicorn 关闭")
        self.assertIn(desktop_launcher.GRACEFUL_SHUTDOWN_SECONDS, (2, 3))
        self.assertTrue(app._runtime_written)

    def test_timing_marks_are_logged_in_order(self):
        progress = []
        app, _api, timeline = self._build_app(progress.append)
        fake_uvicorn = _fake_uvicorn()
        with mock.patch.dict(sys.modules, {"uvicorn": fake_uvicorn}):
            app.start()
        with mock.patch.object(desktop_launcher.webbrowser, "open",
                               return_value=True):
            app.open_window()
        self.assertEqual(list(timeline.marks),
                         ["lock", "port", "runtime", "listen", "browser"])
        text = "\n".join(timeline.logger.info_messages)
        for stage in ("lock", "port", "runtime", "listen", "browser"):
            self.assertIn(stage, text)
        self.assertTrue(all("用时" in line
                            for line in timeline.logger.info_messages))

    def test_progress_callback_failure_never_breaks_startup(self):
        def broken(_event):
            raise RuntimeError("ui unavailable")

        app, _api, _timeline = self._build_app(broken)
        with mock.patch.dict(sys.modules, {"uvicorn": _fake_uvicorn()}):
            app.start()
        self.assertTrue(app._runtime_written)


class UiIdempotencyTest(unittest.TestCase):
    def test_auto_mode_uses_official_browser_without_explicit_webview(self):
        class _UnusedWebview:
            def create_window(self, *args, **kwargs):
                raise AssertionError("auto 默认不得创建 WebView2 窗口")

            def start(self):
                raise AssertionError("auto 默认不得启动 WebView2")

        with mock.patch.object(desktop_launcher, "_import_webview",
                               return_value=_UnusedWebview()):
            app = desktop_launcher.DesktopApp(
                window_mode="auto", worker_module=_WorkerStub(),
                probe=lambda port: True)
        app.url = "http://127.0.0.1:8010"
        with mock.patch.object(desktop_launcher.webbrowser, "open",
                               return_value=True):
            self.assertEqual(app.open_window(), "browser")

    def test_open_window_opens_browser_only_once_per_lifetime(self):
        app = desktop_launcher.DesktopApp(
            webview_loader=lambda: None, worker_module=_WorkerStub(),
            probe=lambda port: True)
        app.url = "http://127.0.0.1:8010"
        opened = []
        with mock.patch.object(desktop_launcher.webbrowser, "open",
                               side_effect=lambda *a, **k: opened.append(a)
                               or True):
            first = app.open_window()
            second = app.open_window()
        self.assertEqual((first, second), ("browser", "browser"))
        self.assertEqual(opened, [("http://127.0.0.1:8010",)],
                         "同一服务生命周期只自动打开一次浏览器")

    def test_new_app_lifecycle_opens_again_without_ttl(self):
        opener = mock.Mock(return_value=True)
        with mock.patch.object(desktop_launcher.webbrowser, "open", opener):
            for _attempt in range(2):
                app = desktop_launcher.DesktopApp(
                    webview_loader=lambda: None,
                    worker_module=_WorkerStub(), probe=lambda port: True)
                app.url = "http://127.0.0.1:8010"
                self.assertEqual(app.open_window(), "browser")
        self.assertEqual(opener.call_count, 2,
                         "同进程新实例（重启）不受时间窗抑制")

    def test_webview_init_failure_falls_back_to_browser_once(self):
        app = desktop_launcher.DesktopApp(
            webview_loader=lambda: _BrokenWebview(),
            worker_module=_WorkerStub(), probe=lambda port: True)
        app.url = "http://127.0.0.1:8010"
        opener = mock.Mock(return_value=True)
        with mock.patch.object(desktop_launcher.webbrowser, "open", opener):
            first = app.open_window()
            second = app.open_window()
        self.assertEqual((first, second), ("browser", "browser"))
        self.assertEqual(opener.call_count, 1)
        self.assertEqual(app._ui_backend, "browser")

    def test_webview_init_failure_in_explicit_mode_resets_backend(self):
        app = desktop_launcher.DesktopApp(
            window_mode="webview", webview_loader=lambda: _BrokenWebview(),
            worker_module=_WorkerStub(), probe=lambda port: True)
        app.url = "http://127.0.0.1:8010"
        with mock.patch.object(desktop_launcher.webbrowser, "open") as opener:
            with self.assertRaises(RuntimeError):
                app.open_window()
        opener.assert_not_called()
        self.assertIsNone(app._ui_backend, "失败后不得留下 webview 后端")

    def test_second_launch_does_not_auto_open_by_default(self):
        opener = mock.Mock(return_value=True)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = desktop_launcher._open_existing(
                "http://127.0.0.1:8010", opener=opener)
        self.assertEqual(code, 0)
        opener.assert_not_called()
        self.assertIn("http://127.0.0.1:8010", output.getvalue())

    def test_force_reopen_opens_exactly_once(self):
        opener = mock.Mock(return_value=True)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = desktop_launcher._open_existing(
                "http://127.0.0.1:8010", force=True, opener=opener)
        self.assertEqual(code, 0)
        opener.assert_called_once_with("http://127.0.0.1:8010", new=2)

    def test_explicit_ui_interface_reports_open_failure(self):
        opener = mock.Mock(return_value=False)
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            code = desktop_launcher.open_existing_ui(
                "http://127.0.0.1:8010", opener=opener)
        self.assertEqual(code, 1)
        self.assertIn("http://127.0.0.1:8010", errors.getvalue())

    def test_automatic_browser_failure_is_reportable(self):
        for opener in (mock.Mock(return_value=False),
                       mock.Mock(side_effect=OSError("shell failed"))):
            app = desktop_launcher.DesktopApp(
                webview_loader=lambda: None, worker_module=_WorkerStub())
            app.url = "http://127.0.0.1:8010"
            with self.subTest(opener=opener), \
                    mock.patch.object(desktop_launcher.webbrowser, "open", opener):
                with self.assertRaisesRegex(RuntimeError, "8010"):
                    app.open_window()

    def test_explicit_browser_exception_returns_failure(self):
        opener = mock.Mock(side_effect=OSError("shell failed"))
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            code = desktop_launcher.open_existing_ui(
                "http://127.0.0.1:8010", opener=opener)
        self.assertEqual(code, 1)
        self.assertIn("http://127.0.0.1:8010", errors.getvalue())

    def test_no_browser_or_shutdown_request_never_opens(self):
        opener = mock.Mock(return_value=True)
        with contextlib.redirect_stdout(io.StringIO()):
            code = desktop_launcher._open_existing(
                "http://127.0.0.1:8010", no_browser=True, force=True,
                opener=opener)
        self.assertEqual(code, 0)
        opener.assert_not_called()

        app = desktop_launcher.DesktopApp(
            webview_loader=lambda: None, worker_module=_WorkerStub())
        app.url = "http://127.0.0.1:8010"
        app.request_shutdown()
        with mock.patch.object(desktop_launcher.webbrowser, "open", opener):
            self.assertEqual(app.open_window(), "none")
        opener.assert_not_called()


class RequestShutdownTest(unittest.TestCase):
    def test_request_shutdown_is_idempotent_and_only_signals(self):
        app = desktop_launcher.DesktopApp(
            no_browser=True, worker_module=_WorkerStub())
        server = _FakeServer(config=None)
        app._server = server
        with mock.patch.object(app, "shutdown") as shutdown:
            self.assertTrue(app.request_shutdown())
            self.assertTrue(app.request_shutdown())
        self.assertTrue(server.should_exit)
        self.assertTrue(app._stop_event.is_set())
        shutdown.assert_not_called()

    def test_request_before_start_cancels_without_touching_lock(self):
        api = _ServerApi(os.path.join(_tempdir(self), "runtime.json"),
                         lock=_Lock())
        worker = _WorkerStub()
        app = desktop_launcher.DesktopApp(
            server_module=api, worker_module=worker)
        app.request_shutdown()
        with self.assertRaises(desktop_launcher.StartupCancelled):
            app.start()
        self.assertEqual(api.lock_calls, [], "取消后不得再探测/获取锁")
        self.assertEqual(api.writes, [])
        self.assertEqual(worker.calls, 0)
        self.assertTrue(app._shutdown_done)

    def test_request_during_health_wait_cancels_and_cleans_up(self):
        lock = _Lock()
        api = _ServerApi(os.path.join(_tempdir(self), "runtime.json"), lock=lock)
        worker = _WorkerStub()
        state = {}

        def probe(_port):
            state["app"].request_shutdown()
            return False

        app = desktop_launcher.DesktopApp(
            server_module=api, worker_module=worker, probe=probe,
            startup_timeout=5.0)
        state["app"] = app
        with mock.patch.dict(sys.modules, {"uvicorn": _fake_uvicorn()}):
            with self.assertRaises(desktop_launcher.StartupCancelled):
                app.start()
        self.assertEqual(api.writes, [app.port])
        self.assertEqual(api.removes, 1, "取消后必须删除 runtime.json")
        self.assertEqual(lock.released, 1, "取消后必须释放单实例锁")
        self.assertEqual(worker.calls, 1)

    def test_run_does_not_open_browser_after_shutdown_request(self):
        app = desktop_launcher.DesktopApp(
            webview_loader=lambda: None, worker_module=_WorkerStub())
        app.url = "http://127.0.0.1:8010"

        def cancelled_start():
            app.request_shutdown()

        app.start = cancelled_start
        with mock.patch.object(desktop_launcher.webbrowser, "open") as opener:
            app.run()
        opener.assert_not_called()


class ShutdownBehaviorTest(unittest.TestCase):
    def test_shutdown_before_start_does_not_touch_worker(self):
        worker = _WorkerStub()
        app = desktop_launcher.DesktopApp(worker_module=worker)
        with mock.patch.object(app, "_worker_api") as worker_api:
            app.shutdown()
        worker_api.assert_not_called()
        self.assertEqual(worker.calls, 0)

    def test_join_timeout_keeps_lock_and_runtime(self):
        api = _ServerApi(os.path.join(_tempdir(self), "runtime.json"))
        worker = _WorkerStub()
        stop = threading.Event()
        thread = threading.Thread(target=stop.wait, daemon=True)
        thread.start()
        self.addCleanup(stop.set)
        app = desktop_launcher.DesktopApp(
            server_module=api, worker_module=worker)
        app._server = _FakeServer(config=None)
        app._thread = thread
        app._runtime_written = True
        app._lock = _Lock()
        with mock.patch.object(desktop_launcher, "FORCE_EXIT_JOIN_SECONDS",
                               0.01):
            app.shutdown(timeout=0.01)
        self.assertTrue(thread.is_alive())
        self.assertTrue(app._server.should_exit)
        self.assertTrue(app._server.force_exit,
                        "join 超时后必须请求 uvicorn 强制退出")
        self.assertEqual(worker.calls, 1)
        self.assertEqual(api.removes, 0,
                         "服务线程未退出时不得删除 runtime.json")
        self.assertEqual(app._lock.released, 0,
                         "服务线程未退出时不得释放单实例锁")

    def test_force_exit_after_join_timeout_cleans_up_when_thread_dies(self):
        api = _ServerApi(os.path.join(_tempdir(self), "runtime.json"))
        lock = _Lock()
        worker = _WorkerStub()
        server = _FakeServer(config=None)

        class _SlowThread:
            def __init__(self):
                self.alive = True
                self.joins = []

            def is_alive(self):
                return self.alive

            def join(self, timeout=None):
                self.joins.append(timeout)
                if server.force_exit:
                    self.alive = False

        thread = _SlowThread()
        app = desktop_launcher.DesktopApp(
            server_module=api, worker_module=worker)
        app._server = server
        app._thread = thread
        app._runtime_written = True
        app._lock = lock
        with mock.patch.object(desktop_launcher, "FORCE_EXIT_JOIN_SECONDS",
                               0.25):
            app.shutdown(timeout=0.01)

        self.assertEqual(thread.joins[0], 0.01)
        self.assertEqual(thread.joins[1], 0.25)
        self.assertTrue(server.force_exit)
        self.assertEqual(worker.calls, 1)
        self.assertEqual(api.removes, 1,
                         "强制退出成功后必须清理 runtime.json")
        self.assertEqual(lock.released, 1,
                         "强制退出成功后必须释放单实例锁")

    def test_worker_shutdown_is_requested_before_waiting_for_server(self):
        events = []

        class _OrderThread:
            def is_alive(self):
                return True

            def join(self, timeout=None):
                events.append(("join", timeout))

        class _OrderServer:
            def __init__(self):
                self._should_exit = False
                self.force_exit = False

            @property
            def should_exit(self):
                return self._should_exit

            @should_exit.setter
            def should_exit(self, value):
                events.append(("server", value))
                self._should_exit = value

        class _OrderWorker:
            def shutdown(self):
                events.append(("worker", None))

        app = desktop_launcher.DesktopApp(
            worker_module=_OrderWorker())
        app._server = _OrderServer()
        app._thread = _OrderThread()
        with mock.patch.object(desktop_launcher, "FORCE_EXIT_JOIN_SECONDS",
                               0.01):
            app.shutdown(timeout=0.01)

        self.assertEqual(events[0], ("server", True))
        self.assertEqual(events[1], ("worker", None),
                         "必须先暂停 worker，再等待 uvicorn 关闭")
        self.assertEqual(events[2][0], "join")

    def test_shutdown_order_is_server_worker_runtime_lock(self):
        order = []

        class _OrderServer:
            def __init__(self):
                self._should_exit = False

            @property
            def should_exit(self):
                return self._should_exit

            @should_exit.setter
            def should_exit(self, value):
                order.append("server")
                self._should_exit = value

        class _OrderWorker:
            def shutdown(self):
                order.append("worker")

        class _OrderLock:
            def release(self):
                order.append("lock")

        class _OrderApi(_ServerApi):
            def _remove_runtime(self):
                order.append("runtime")
                return True

        api = _OrderApi(os.path.join(_tempdir(self), "runtime.json"))
        app = desktop_launcher.DesktopApp(
            server_module=api, worker_module=_OrderWorker())
        app._server = _OrderServer()
        app._runtime_written = True
        app._lock = _OrderLock()
        app.shutdown(timeout=0.01)
        self.assertEqual(order, ["server", "worker", "runtime", "lock"])

    def test_start_failure_cleans_runtime_and_lock(self):
        lock = _Lock()
        api = _ServerApi(os.path.join(_tempdir(self), "runtime.json"), lock=lock)
        worker = _WorkerStub()
        app = desktop_launcher.DesktopApp(
            server_module=api, worker_module=worker, probe=lambda port: True)
        with mock.patch.dict(sys.modules, {"uvicorn": _BrokenUvicorn()}):
            with self.assertRaises(RuntimeError):
                app.start()
        self.assertEqual(api.writes, [app.port])
        self.assertEqual(api.removes, 1, "启动异常后必须删除 runtime.json")
        self.assertEqual(lock.released, 1, "启动异常后必须释放锁")
        self.assertTrue(app._shutdown_done)
        self.assertEqual(worker.calls, 0, "服务对象未创建时不得触碰 worker")


class AppClosingNoticeTest(unittest.TestCase):
    """退出前必须先通知 SSE 客户端，且通知失败不得阻塞退出。"""

    class _Bus:
        def __init__(self, order, fail=False):
            self.order = order
            self.fail = fail

        def mark_app_closing(self, reason="shutdown"):
            self.order.append(("mark", reason))
            if self.fail:
                raise RuntimeError("events unavailable")

        def reset_app_closing(self):
            self.order.append("reset")

    def _order_server(self, order):
        class _OrderServer:
            def __init__(self):
                self._should_exit = False
                self.force_exit = False

            @property
            def should_exit(self):
                return self._should_exit

            @should_exit.setter
            def should_exit(self, value):
                order.append(("server", value))
                self._should_exit = value

        return _OrderServer()

    def _order_worker(self, order):
        class _OrderWorker:
            def shutdown(self):
                order.append(("worker", None))

        return _OrderWorker()

    def test_shutdown_marks_app_closing_before_stopping_server(self):
        order = []
        bus = self._Bus(order)
        app = desktop_launcher.DesktopApp(worker_module=self._order_worker(order))
        app._server = self._order_server(order)
        with mock.patch.object(desktop_launcher, "_app_events",
                               return_value=bus), \
                mock.patch.object(desktop_launcher.time, "sleep",
                                  side_effect=lambda seconds:
                                  order.append(("sleep", seconds))):
            app.shutdown(timeout=0.01)

        self.assertEqual(order[0], ("mark", "shutdown"))
        self.assertEqual(order[1],
                         ("sleep", desktop_launcher.CLOSING_BROADCAST_SECONDS))
        self.assertIn(("server", True), order,
                      "SSE 广播窗口必须留在停 uvicorn 之前")
        self.assertIn(("worker", None), order)
        self.assertIn(desktop_launcher.CLOSING_BROADCAST_SECONDS, (0.2, 0.3))

    def test_request_shutdown_announces_before_setting_should_exit(self):
        order = []
        bus = self._Bus(order)
        app = desktop_launcher.DesktopApp(no_browser=True)
        app._server = self._order_server(order)
        with mock.patch.object(desktop_launcher, "_app_events",
                               return_value=bus), \
                mock.patch.object(desktop_launcher.time, "sleep",
                                  side_effect=lambda seconds:
                                  order.append(("sleep", seconds))):
            app.request_shutdown()
            app.request_shutdown()

        self.assertEqual(order[:3], [
            ("mark", "shutdown"),
            ("sleep", desktop_launcher.CLOSING_BROADCAST_SECONDS),
            ("server", True),
        ], "重复请求只广播一次，且广播发生在停服务之前")
        self.assertEqual(order.count(("mark", "shutdown")), 1)
        self.assertEqual(order.count(
            ("sleep", desktop_launcher.CLOSING_BROADCAST_SECONDS)), 1)

    def test_closing_notice_failure_does_not_block_shutdown(self):
        order = []
        bus = self._Bus(order, fail=True)
        worker = self._order_worker(order)
        app = desktop_launcher.DesktopApp(worker_module=worker)
        app._server = self._order_server(order)
        with mock.patch.object(desktop_launcher, "_app_events",
                               return_value=bus), \
                mock.patch.object(desktop_launcher.time, "sleep") as sleeper:
            app.shutdown(timeout=0.01)

        sleeper.assert_not_called()
        self.assertIn(("server", True), order)
        self.assertIn(("worker", None), order)

    def test_import_failure_of_events_does_not_block_request_shutdown(self):
        app = desktop_launcher.DesktopApp(no_browser=True)
        server = _FakeServer(config=None)
        app._server = server
        with mock.patch.object(desktop_launcher, "_app_events",
                               side_effect=ImportError("no app package")):
            self.assertTrue(app.request_shutdown())
        self.assertTrue(server.should_exit)

    def test_start_resets_app_closing(self):
        order = []
        bus = self._Bus(order)
        runtime_path = os.path.join(_tempdir(self), "runtime.json")
        api = _ServerApi(runtime_path, lock=_Lock())
        timeline = desktop_launcher.StartupTimeline(
            clock=_FakeClock(), logger=_RecordingLogger())
        app = desktop_launcher.DesktopApp(
            server_module=api, webview_loader=lambda: None,
            worker_module=_WorkerStub(), timeline=timeline,
            probe=lambda port: True)
        with mock.patch.object(desktop_launcher, "_app_events",
                               return_value=bus), \
                mock.patch.dict(sys.modules, {"uvicorn": _fake_uvicorn()}):
            app.start()
        self.assertIn("reset", order, "启动流程必须复位关闭标记")


class ShutdownHandlerRegistrationTest(unittest.TestCase):
    def _start(self, main_module, logger=None):
        runtime_path = os.path.join(_tempdir(self), "runtime.json")
        api = _ServerApi(runtime_path, lock=_Lock())
        timeline = desktop_launcher.StartupTimeline(
            clock=_FakeClock(), logger=_RecordingLogger())
        app = desktop_launcher.DesktopApp(
            server_module=api, worker_module=_WorkerStub(), timeline=timeline,
            probe=lambda port: True, logger=logger)
        with mock.patch.object(desktop_launcher, "_app_main",
                               return_value=main_module), \
                mock.patch.dict(sys.modules, {"uvicorn": _fake_uvicorn()}):
            app.start()
        return app

    def test_start_registers_graceful_shutdown_handler(self):
        registered = []
        module = types.SimpleNamespace(set_shutdown_handler=registered.append)
        app = self._start(module)
        self.assertEqual(len(registered), 1, "服务就绪后必须注册停机处理器")
        handler = registered[0]
        self.assertTrue(callable(handler))

        server = _FakeServer(config=None)
        app._server = server
        order = []

        class _Bus:
            def mark_app_closing(self, reason="shutdown"):
                order.append(("mark", reason))

        with mock.patch.object(desktop_launcher, "_app_events",
                               return_value=_Bus()), \
                mock.patch.object(desktop_launcher.time, "sleep"), \
                mock.patch.object(app, "shutdown") as shutdown:
            handler("agent-request")
        self.assertTrue(app._stop_event.is_set())
        self.assertTrue(server.should_exit, "Handler 必须走 request_shutdown 路径")
        self.assertIn(("mark", "agent-request"), order,
                      "停止端点的 reason 必须透传到 app_shutdown")
        shutdown.assert_not_called()

    def test_missing_registration_api_does_not_block_startup(self):
        logger = _RecordingLogger()
        app = self._start(None, logger=logger)
        self.assertTrue(app.url, "缺少注册入口不得阻断启动")
        self.assertTrue(any("停止端点" in warning for warning in logger.warnings))


class SetupSettingsTest(unittest.TestCase):
    def test_setup_completed_flag_short_circuits(self):
        self.assertTrue(desktop_launcher.is_setup_complete(
            {"setup_completed": True}))

    def test_legacy_accepted_terms_count_as_completed(self):
        self.assertTrue(desktop_launcher.is_setup_complete(
            {"privacy_accepted": True, "copyright_accepted": True}))

    def test_partial_or_missing_acceptance_is_incomplete(self):
        for settings in ({}, {"privacy_accepted": True},
                         {"copyright_accepted": True},
                         {"setup_completed": False,
                          "privacy_accepted": True,
                          "copyright_accepted": False}):
            with self.subTest(settings=settings):
                self.assertFalse(
                    desktop_launcher.is_setup_complete(settings))

    def test_unreadable_settings_fail_closed(self):
        with mock.patch.object(desktop_launcher, "read_settings",
                               return_value=None):
            self.assertFalse(desktop_launcher.is_setup_complete(),
                             "设置无法读取时按未完成处理，走首次向导")
        with mock.patch.object(desktop_launcher, "read_settings",
                               side_effect=OSError("db locked")):
            self.assertFalse(desktop_launcher.is_setup_complete())

    def test_default_settings_check_reads_same_process_db(self):
        with mock.patch.object(desktop_launcher, "read_settings",
                               return_value={"privacy_accepted": True,
                                             "copyright_accepted": True}):
            self.assertTrue(desktop_launcher.is_setup_complete())


class WizardRequestFileTest(unittest.TestCase):
    def test_request_and_consume_roundtrip(self):
        data_dir = _tempdir(self)
        with mock.patch.object(desktop_launcher.runtime_paths,
                               "DATA_DIR", data_dir):
            self.assertFalse(desktop_launcher.consume_wizard_request())
            self.assertTrue(desktop_launcher.request_setup_wizard())
            path = os.path.join(data_dir, "wizard-request")
            self.assertTrue(os.path.isfile(path))
            with open(path, encoding="utf-8") as file:
                payload = json.load(file)
            self.assertIn("requested_at", payload)
            self.assertTrue(desktop_launcher.consume_wizard_request())
            self.assertFalse(os.path.exists(path),
                             "消费后必须删除请求文件")
            self.assertFalse(desktop_launcher.consume_wizard_request())


class SetupWizardLoaderTest(unittest.TestCase):
    def test_loader_returns_none_without_module(self):
        with mock.patch.dict(sys.modules, {"setup_wizard": None}), \
                mock.patch.object(desktop_launcher.os.path, "isfile",
                                  return_value=False):
            self.assertIsNone(desktop_launcher.load_setup_wizard())

    def test_loader_accepts_plain_top_level_module(self):
        fake = types.ModuleType("setup_wizard")
        fake.available = True
        with mock.patch.dict(sys.modules, {"setup_wizard": fake}):
            self.assertIs(desktop_launcher.load_setup_wizard(), fake)


class AppModuleResolutionTest(unittest.TestCase):
    """app/*.py 以顶层模块名运行；启动器必须复用同一份实例。"""

    def test_live_top_level_events_module_is_preferred(self):
        live = types.ModuleType("events")
        shadow = types.ModuleType("app.events")
        with mock.patch.dict(sys.modules, {"events": live,
                                           "app.events": shadow}):
            self.assertIs(desktop_launcher._app_events(), live)

    def test_live_top_level_db_module_is_preferred(self):
        live = types.ModuleType("db")
        shadow = types.ModuleType("app.db")
        with mock.patch.dict(sys.modules, {"db": live, "app.db": shadow}):
            self.assertIs(desktop_launcher._app_db(), live)


class RunServerLoggingTest(unittest.TestCase):
    def test_run_server_disables_uvicorn_access_log_and_log_config(self):
        with mock.patch.object(run_server, "_running_under_test",
                               return_value=False), \
                mock.patch.object(run_server.runtime_paths, "setup_logging"), \
                mock.patch.object(run_server, "_select_port",
                                  return_value=8000), \
                mock.patch.object(run_server, "_write_runtime"), \
                mock.patch.object(run_server, "_remove_runtime"), \
                mock.patch.object(run_server, "_stop_worker"), \
                mock.patch.object(run_server.uvicorn, "run") as uvicorn_run:
            code = run_server.main(["--allow-multi"])
        self.assertEqual(code, 0)
        args, kwargs = uvicorn_run.call_args
        self.assertEqual(args[0], "app.main:app")
        self.assertEqual(kwargs["host"], "127.0.0.1")
        self.assertIsNone(kwargs["log_config"])
        self.assertFalse(kwargs["access_log"])

    def test_remove_runtime_ignores_non_object_payload(self):
        with tempfile.TemporaryDirectory() as temp, \
                mock.patch.object(run_server.runtime_paths, "DATA_DIR", temp):
            path = os.path.join(temp, "runtime.json")
            with open(path, "w", encoding="utf-8") as file:
                file.write("[]")
            self.assertFalse(run_server._remove_runtime())
            self.assertTrue(os.path.exists(path))


class PortProbeStartupTest(unittest.TestCase):
    def _runtime_file(self, payload):
        path = os.path.join(_tempdir(self), "runtime.json")
        with open(path, "w", encoding="utf-8") as file:
            json.dump(payload, file)
        return path

    def test_choose_probes_only_runtime_url(self):
        probed = []
        target = port_probe.choose_launch_target(
            runtime_url="http://127.0.0.1:8017",
            probe=lambda port: probed.append(port) or True,
            available=lambda port: True)
        self.assertEqual(target, ("existing", "http://127.0.0.1:8017"))
        self.assertEqual(probed, [8017])

    def test_choose_never_scans_without_runtime(self):
        probed = []
        target = port_probe.choose_launch_target(
            runtime_url="",
            probe=lambda port: probed.append(port) or False,
            available=lambda port: port == 8003)
        self.assertEqual(target, ("port", 8003))
        self.assertEqual(probed, [])

    def test_stale_runtime_falls_back_to_free_port_without_scan(self):
        probed = []
        target = port_probe.choose_launch_target(
            runtime_url="http://127.0.0.1:8017",
            probe=lambda port: probed.append(port) or False,
            available=lambda port: port == 8004)
        self.assertEqual(target, ("port", 8004))
        self.assertEqual(probed, [8017])

    def test_main_uses_runtime_json_for_existing_service(self):
        path = self._runtime_file({"port": 8017,
                                   "url": "http://127.0.0.1:8017"})
        output = io.StringIO()
        probed = []
        with contextlib.redirect_stdout(output):
            code = port_probe.main(
                ["--find"], runtime_path=path,
                probe=lambda port: probed.append(port) or True,
                available=lambda port: True)
        self.assertEqual(code, 0)
        self.assertEqual(output.getvalue().strip(),
                         "existing http://127.0.0.1:8017")
        self.assertEqual(probed, [8017])

    def test_main_without_runtime_never_probes_ports(self):
        missing = os.path.join(_tempdir(self), "runtime.json")
        output = io.StringIO()
        probed = []
        with contextlib.redirect_stdout(output):
            code = port_probe.main(
                ["--find"], runtime_path=missing,
                probe=lambda port: probed.append(port) or False,
                available=lambda port: port == 8005)
        self.assertEqual(code, 0)
        self.assertEqual(output.getvalue().strip(), "port 8005")
        self.assertEqual(probed, [])

    def test_read_runtime_url_rejects_corrupt_or_foreign_payloads(self):
        missing = os.path.join(_tempdir(self), "runtime.json")
        self.assertEqual(port_probe.read_runtime_url(path=missing), "")
        for raw in ("{not json", "[]", "42"):
            path = os.path.join(_tempdir(self), "runtime.json")
            with open(path, "w", encoding="utf-8") as file:
                file.write(raw)
            with self.subTest(raw=raw):
                self.assertEqual(port_probe.read_runtime_url(path=path), "")
        foreign = self._runtime_file({"url": "http://10.0.0.5:8017"})
        self.assertEqual(port_probe.read_runtime_url(path=foreign), "")


class DesktopShellContractTest(unittest.TestCase):
    def test_service_alive_tracks_thread_and_shutdown_request(self):
        app = desktop_launcher.DesktopApp(no_browser=True)
        self.assertFalse(app.service_alive())
        app._thread = types.SimpleNamespace(is_alive=lambda: True)
        self.assertTrue(app.service_alive())
        app.request_shutdown()
        self.assertFalse(app.service_alive())

    def test_active_tasks_use_worker_active_count(self):
        worker = types.SimpleNamespace(
            active_count=lambda: 0,
            pending=mock.Mock(side_effect=AssertionError(
                "has_active_tasks 必须使用 active_count")))
        app = desktop_launcher.DesktopApp(no_browser=True, worker_module=worker)
        self.assertFalse(app.has_active_tasks())
        worker.active_count = lambda: 2
        self.assertTrue(app.has_active_tasks())

    def test_active_task_check_fails_closed(self):
        for worker in (
                types.SimpleNamespace(
                    active_count=mock.Mock(side_effect=RuntimeError("busy"))),
                types.SimpleNamespace()):
            with self.subTest(worker=worker):
                app = desktop_launcher.DesktopApp(
                    no_browser=True, worker_module=worker)
                self.assertTrue(app.has_active_tasks())

    def test_active_task_check_fails_closed_when_worker_is_missing(self):
        app = desktop_launcher.DesktopApp(no_browser=True)
        with mock.patch.object(app, "_worker_api", return_value=None):
            self.assertTrue(app.has_active_tasks())


class CliContractTest(unittest.TestCase):
    def test_launcher_cli_flags_are_preserved(self):
        args = desktop_launcher.build_parser().parse_args(
            ["--no-browser", "--allow-multi", "--port", "8123"])
        self.assertTrue(args.no_browser)
        self.assertTrue(args.allow_multi)
        self.assertEqual(args.port, 8123)
        self.assertTrue(desktop_launcher.build_parser().parse_args(
            ["--stop", "--dry-run"]).stop)

    def test_webview_flag_is_alias_for_window_webview(self):
        parser = desktop_launcher.build_parser()
        self.assertEqual(parser.parse_args(["--webview"]).window, "webview")
        self.assertEqual(
            parser.parse_args(["--window", "webview"]).window, "webview")

    def test_invalid_cli_error_is_logged_without_a_console(self):
        with mock.patch.object(desktop_launcher.LOGGER, "error") as log_error, \
                mock.patch.object(desktop_launcher.runtime_paths,
                                  "setup_logging"), \
                contextlib.redirect_stderr(io.StringIO()):
            code = desktop_launcher.main(["--definitely-invalid"])
        self.assertEqual(code, 2)
        log_error.assert_called()

    def test_window_default_matches_official_browser_form(self):
        parser = desktop_launcher.build_parser()
        self.assertEqual(parser.parse_args([]).window, "browser")
        self.assertEqual(parser.parse_args(["--window", "auto"]).window, "auto")
        help_text = parser.format_help()
        self.assertIn("系统浏览器", help_text)
        self.assertIn("--webview", help_text)
        self.assertNotIn("auto=有 pywebview 时用 WebView2", help_text)


class MainShellBranchTest(unittest.TestCase):
    def _run_main(self, argv, results):
        apps = []
        runs = []
        shell_class = mock.Mock()

        class _Shell:
            def __init__(self, *args, **kwargs):
                self.progress = mock.Mock()

            def run(self, app):
                runs.append(app)
                return results.pop(0)

        shell_class.side_effect = lambda *a, **k: _Shell(*a, **k)

        def _app(**kwargs):
            app = mock.Mock()
            apps.append((kwargs, app))
            return app

        with mock.patch.object(desktop_launcher, "discover_running_url",
                               return_value=""), \
                mock.patch.object(desktop_launcher.runtime_paths,
                                  "setup_logging"), \
                mock.patch.object(desktop_launcher, "configure_bundled_tools"), \
                mock.patch.object(desktop_launcher, "DesktopApp",
                                  side_effect=_app) as app_factory, \
                mock.patch.object(desktop_shell, "DesktopShell", shell_class):
            code = desktop_launcher.main(argv)
        return code, apps, runs, app_factory, shell_class

    def test_shell_retry_creates_a_fresh_app_and_timeline(self):
        code, apps, runs, app_factory, shell_class = self._run_main(
            ["--window", "auto"], [desktop_shell.RETRY, 0])
        self.assertEqual(code, 0)
        self.assertEqual(app_factory.call_count, 2)
        self.assertEqual(len(runs), 2)
        self.assertIsNot(runs[0], runs[1])
        self.assertEqual(apps[0][0]["window_mode"], "browser",
                         "auto 在正式启动路径使用系统浏览器")
        self.assertEqual(apps[1][0]["window_mode"], "browser")
        self.assertEqual(shell_class.call_count, 1,
                         "重试复用主线程 shell，但必须使用新的 DesktopApp")

    def test_webview_alias_skips_shell_and_starts_webview_app(self):
        app = mock.Mock()
        with mock.patch.object(desktop_launcher, "discover_running_url",
                               return_value=""), \
                mock.patch.object(desktop_launcher.runtime_paths,
                                  "setup_logging"), \
                mock.patch.object(desktop_launcher, "configure_bundled_tools"), \
                mock.patch.object(desktop_launcher, "DesktopApp",
                                  return_value=app) as app_factory, \
                mock.patch.object(desktop_shell, "DesktopShell") as shell_class:
            code = desktop_launcher.main(["--webview"])
        self.assertEqual(code, 0)
        self.assertEqual(app_factory.call_args.kwargs["window_mode"], "webview")
        app.run.assert_called_once_with()
        shell_class.assert_not_called()


if __name__ == "__main__":
    unittest.main()
