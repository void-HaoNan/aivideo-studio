# -*- coding: utf-8 -*-
"""一键停止逻辑离线回归：只读 runtime.json + 命令行校验 + 进程树终止。

绝不接触真实服务：setUp 把 stop_server 里所有会读进程 / 起子进程的默认实现
替换成“被调用即失败”的桩，所有用例只走注入的假进程状态。
"""
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGING = os.path.join(ROOT, "packaging")
for _path in (ROOT, os.path.join(ROOT, "app"), PACKAGING):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def _load_stop_server():
    path = os.path.join(PACKAGING, "stop_server.py")
    spec = importlib.util.spec_from_file_location("aivideo_stop_server", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["aivideo_stop_server"] = module
    spec.loader.exec_module(module)
    return module


stop_server = _load_stop_server()


class _FakeProcess:
    """假进程状态：记录终止调用，可模拟 taskkill 成功/失败。"""

    def __init__(self, pid, command, alive=True, port_owner=False, kill_ok=True):
        self.pid = pid
        self.command = command
        self.alive = alive
        self.port_owner = port_owner
        self.kill_ok = kill_ok
        self.terminated = []
        self.port_checks = []

    def alive_fn(self, pid):
        return self.alive and int(pid) == self.pid

    def command_fn(self, pid):
        return self.command if int(pid) == self.pid else ""

    def port_fn(self, pid, port):
        self.port_checks.append((int(pid), port))
        return self.port_owner

    def terminate_fn(self, pid, timeout=30):
        self.terminated.append(int(pid))
        if self.kill_ok:
            self.alive = False
        return self.kill_ok, "已终止" if self.kill_ok else "拒绝访问"


class StopServerBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aivideo_stop_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.project = os.path.join(self.tmp, "proj")
        os.makedirs(self.project, exist_ok=True)
        self.runtime = os.path.join(self.project, "runtime.json")

        patcher = mock.patch.object(
            stop_server, "terminate_tree",
            side_effect=AssertionError("测试不得调用真实 taskkill"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_runtime(self, payload=None, raw=None):
        os.makedirs(os.path.dirname(self.runtime), exist_ok=True)
        if raw is not None:
            with open(self.runtime, "w", encoding="utf-8") as file:
                file.write(raw)
            return
        with open(self.runtime, "w", encoding="utf-8") as file:
            json.dump(payload or {}, file)

    def run_stop(self, proc, dry_run=False, wait_seconds=0.01,
                 expected_executable=None, http_post=None, data_dir=None,
                 graceful_timeout=0.01):
        output = []
        code = stop_server.stop(
            runtime_path=self.runtime,
            project_root=self.project,
            dry_run=dry_run,
            alive=proc.alive_fn,
            command_line=proc.command_fn,
            port_owner=proc.port_fn,
            terminate=proc.terminate_fn,
            wait_seconds=wait_seconds,
            emit=output.append,
            expected_executable=expected_executable,
            http_post=http_post,
            data_dir=data_dir,
            graceful_timeout=graceful_timeout)
        return code, output

    def write_token(self, token="graceful-token", data_dir=None):
        directory = data_dir or self.project
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, "app_token"), "w",
                  encoding="utf-8") as file:
            file.write(token)
        return token

    def server_cmd(self, script=None):
        exe = os.path.join(self.project, ".venv", "Scripts", "python.exe")
        script = script or os.path.join(self.project, "run_server.py")
        return '"%s" "%s"' % (exe, script)


class RuntimeFileTest(StopServerBase):
    def test_default_runtime_path_honors_data_dir_override(self):
        env = {stop_server.ENV_DATA_DIR: os.path.join(self.tmp, "custom")}
        self.assertEqual(
            stop_server.default_runtime_path(self.project, env=env),
            os.path.join(os.path.abspath(os.path.join(self.tmp, "custom")),
                         "runtime.json"))
        self.assertEqual(stop_server.default_runtime_path(self.project, env={}),
                         os.path.join(self.project, "runtime.json"))

    def test_frozen_default_runtime_uses_runtime_paths_data_dir(self):
        sys.path.insert(0, os.path.join(ROOT, "app"))
        import runtime_paths
        data_dir = os.path.join(self.tmp, "localappdata")
        with mock.patch.object(stop_server.sys, "frozen", True, create=True), \
                mock.patch.object(runtime_paths, "DATA_DIR", data_dir):
            self.assertEqual(
                stop_server.default_runtime_path(self.project, env={}),
                os.path.join(data_dir, "runtime.json"))

    def test_missing_runtime_is_not_running_and_does_nothing(self):
        proc = _FakeProcess(4242, "")
        code, output = self.run_stop(proc)
        self.assertEqual(code, 0)
        self.assertEqual(proc.terminated, [])
        self.assertTrue(any("未运行" in line for line in output))

    def test_corrupted_runtime_is_cleaned_without_killing(self):
        self.write_runtime(raw="{not json")
        proc = _FakeProcess(4242, "")
        code, output = self.run_stop(proc)
        self.assertEqual(code, 0)
        self.assertEqual(proc.terminated, [])
        self.assertFalse(os.path.exists(self.runtime))
        self.assertTrue(any("损坏" in line for line in output))

    def test_non_object_and_invalid_pid_are_cleaned(self):
        for payload in ([], {"pid": None}, {"pid": "abc"}, {"pid": 0},
                        {"pid": -5}, {"pid": True}, {}):
            with self.subTest(payload=payload):
                self.write_runtime(payload)
                proc = _FakeProcess(4242, "")
                code, output = self.run_stop(proc)
                self.assertEqual(code, 0)
                self.assertEqual(proc.terminated, [], payload)
                self.assertFalse(os.path.exists(self.runtime), payload)
                self.assertTrue(output)

    def test_numeric_string_pid_is_accepted(self):
        self.write_runtime({"pid": "4242", "port": 8000})
        proc = _FakeProcess(4242, self.server_cmd())
        code, _ = self.run_stop(proc)
        self.assertEqual(code, 0)
        self.assertEqual(proc.terminated, [4242])

    def test_runtime_keys_parser(self):
        self.assertEqual(stop_server.runtime_pid({"pid": 12}), 12)
        self.assertIsNone(stop_server.runtime_pid({"pid": "12x"}))
        self.assertIsNone(stop_server.runtime_pid([]))
        self.assertEqual(stop_server.runtime_port({"port": "8001"}), 8001)
        self.assertIsNone(stop_server.runtime_port({"port": 0}))
        self.assertIsNone(stop_server.runtime_port({"port": 70000}))
        self.assertIsNone(stop_server.runtime_port({}))


class CommandLineMatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aivideo_cmd_")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_finds_run_server_in_quoted_command_line(self):
        command = ('"C:\\Program Files\\Py\\python.exe" '
                   '"D:\\My Project\\run_server.py" --port 8000')
        self.assertEqual(stop_server.find_server_script(command),
                         "D:\\My Project\\run_server.py")
        self.assertEqual(
            stop_server.find_server_script('python.exe run_server.py'),
            "run_server.py")
        self.assertEqual(
            stop_server.find_server_script('python.exe "run_server.py"'),
            "run_server.py")
        self.assertEqual(
            stop_server.find_server_script('python.exe other_server.py'), "")

    def test_script_location_requires_current_project(self):
        root = os.path.join(self.tmp, "proj")
        self.assertEqual(
            stop_server.script_location(os.path.join(root, "run_server.py"),
                                        root), "project")
        self.assertEqual(
            stop_server.script_location(
                os.path.join(root, "..", "other", "run_server.py"), root),
            "foreign")
        self.assertEqual(
            stop_server.script_location("run_server.py", root), "relative")
        self.assertEqual(
            stop_server.script_location(".\\run_server.py", root), "relative")
        self.assertEqual(
            stop_server.script_location("..\\other\\run_server.py", root),
            "foreign")
        self.assertEqual(stop_server.script_location("", root), "foreign")


class OutputDecodingTest(unittest.TestCase):
    def test_utf8_and_console_codepage_output_are_decoded(self):
        self.assertEqual(
            stop_server._decode_output("视频信息提取台".encode("utf-8")),
            "视频信息提取台")
        if sys.platform == "win32":
            self.assertEqual(
                stop_server._decode_output("视频信息提取台".encode("gbk")),
                "视频信息提取台")


class StopFlowTest(StopServerBase):
    def test_stops_project_process_and_removes_runtime(self):
        self.write_runtime({"pid": 4242, "port": 8000})
        proc = _FakeProcess(4242, self.server_cmd())
        code, output = self.run_stop(proc)
        self.assertEqual(code, 0)
        self.assertEqual(proc.terminated, [4242])
        self.assertFalse(os.path.exists(self.runtime))
        self.assertTrue(any("已停止" in line for line in output))

    def test_pid_reused_by_foreign_process_is_not_killed(self):
        self.write_runtime({"pid": 4242, "port": 8000})
        proc = _FakeProcess(4242, '"C:\\Windows\\System32\\notepad.exe"')
        code, output = self.run_stop(proc)
        self.assertEqual(code, 0)
        self.assertEqual(proc.terminated, [])
        self.assertFalse(os.path.exists(self.runtime), "陈旧文件应被清理")
        self.assertTrue(any("复用" in line for line in output))

    def test_run_server_from_other_project_is_not_killed(self):
        other = os.path.join(self.tmp, "other", "run_server.py")
        self.write_runtime({"pid": 4242, "port": 8000})
        proc = _FakeProcess(4242, '"python.exe" "%s"' % other)
        code, _ = self.run_stop(proc)
        self.assertEqual(code, 0)
        self.assertEqual(proc.terminated, [])
        self.assertFalse(os.path.exists(self.runtime))

    def test_exited_pid_is_stale_and_not_killed(self):
        self.write_runtime({"pid": 4242, "port": 8000})
        proc = _FakeProcess(4242, self.server_cmd(), alive=False)
        code, output = self.run_stop(proc)
        self.assertEqual(code, 0)
        self.assertEqual(proc.terminated, [])
        self.assertFalse(os.path.exists(self.runtime))
        self.assertTrue(any("已退出" in line for line in output))

    def test_relative_run_server_with_owned_port_is_stopped(self):
        self.write_runtime({"pid": 4242, "port": 8123})
        proc = _FakeProcess(4242, '"python.exe" run_server.py',
                            port_owner=True)
        code, _ = self.run_stop(proc)
        self.assertEqual(code, 0)
        self.assertEqual(proc.terminated, [4242])
        self.assertEqual(proc.port_checks, [(4242, 8123)])
        self.assertFalse(os.path.exists(self.runtime))

    def test_relative_run_server_without_port_evidence_is_refused(self):
        self.write_runtime({"pid": 4242, "port": 8123})
        proc = _FakeProcess(4242, '"python.exe" run_server.py',
                            port_owner=False)
        code, output = self.run_stop(proc)
        self.assertEqual(code, 1)
        self.assertEqual(proc.terminated, [])
        self.assertTrue(os.path.exists(self.runtime),
                        "无法确认身份时不得清理仍可能有效的 runtime.json")
        self.assertTrue(any("拒绝终止" in line for line in output))

    def test_unreadable_command_line_is_refused(self):
        self.write_runtime({"pid": 4242, "port": 8000})
        proc = _FakeProcess(4242, "")  # 查询命令行失败 → 空
        code, _ = self.run_stop(proc)
        self.assertEqual(code, 1)
        self.assertEqual(proc.terminated, [])
        self.assertTrue(os.path.exists(self.runtime))

    def test_dry_run_verifies_but_never_terminates(self):
        self.write_runtime({"pid": 4242, "port": 8000})
        proc = _FakeProcess(4242, self.server_cmd())
        code, output = self.run_stop(proc, dry_run=True)
        self.assertEqual(code, 0)
        self.assertEqual(proc.terminated, [])
        self.assertTrue(os.path.exists(self.runtime))
        self.assertTrue(any("--dry-run" in line for line in output))

    def test_dry_run_is_read_only_for_every_runtime_state(self):
        cases = [
            ("corrupt", None, "{not json", _FakeProcess(4242, "")),
            ("empty", {}, None, _FakeProcess(4242, "")),
            ("exited", {"pid": 4242, "port": 8000}, None,
             _FakeProcess(4242, self.server_cmd(), alive=False)),
            ("foreign", {"pid": 4242, "port": 8000}, None,
             _FakeProcess(4242, '"C:\\Windows\\notepad.exe"')),
            ("unknown", {"pid": 4242, "port": 8000}, None,
             _FakeProcess(4242, "")),
        ]
        for name, payload, raw, proc in cases:
            with self.subTest(name=name):
                if raw is not None:
                    self.write_runtime(raw=raw)
                else:
                    self.write_runtime(payload)
                code, output = self.run_stop(proc, dry_run=True)
                self.assertEqual(proc.terminated, [], name)
                self.assertTrue(os.path.exists(self.runtime),
                                "dry-run 全程只读，不得删除 runtime.json")
                self.assertTrue(output)

    def test_terminate_failure_keeps_runtime_and_returns_error(self):
        self.write_runtime({"pid": 4242, "port": 8000})
        proc = _FakeProcess(4242, self.server_cmd(), kill_ok=False)
        code, output = self.run_stop(proc)
        self.assertEqual(code, 1)
        self.assertEqual(proc.terminated, [4242])
        self.assertTrue(os.path.exists(self.runtime))
        self.assertTrue(any("失败" in line for line in output))

    def test_self_pid_and_system_pids_are_never_killed(self):
        for pid in (os.getpid(), 4, 2, 1):
            with self.subTest(pid=pid):
                self.write_runtime({"pid": pid, "port": 8000})
                proc = _FakeProcess(pid, self.server_cmd())
                code, _ = self.run_stop(proc)
                self.assertEqual(code, 0)
                self.assertEqual(proc.terminated, [])

    def test_frozen_launcher_instance_can_be_stopped_by_same_exe(self):
        exe = os.path.join(self.project, "AIVideoStudio.exe")
        self.write_runtime({"pid": 4242, "port": 8000, "mode": "desktop",
                            "executable": exe})
        proc = _FakeProcess(4242, '"%s" --no-browser' % exe)
        code, output = self.run_stop(proc, expected_executable=exe)
        self.assertEqual(code, 0)
        self.assertEqual(proc.terminated, [4242])
        self.assertFalse(os.path.exists(self.runtime))
        self.assertTrue(any("已停止" in line for line in output))

    def test_frozen_runtime_only_accepts_the_recorded_launcher(self):
        exe = os.path.join(self.project, "AIVideoStudio.exe")
        self.write_runtime({"pid": 4242, "port": 8000, "mode": "desktop",
                            "executable": exe})
        proc = _FakeProcess(
            4242, '"C:\\Windows\\System32\\notepad.exe"')
        code, output = self.run_stop(proc, expected_executable=exe)
        self.assertEqual(code, 0)
        self.assertEqual(proc.terminated, [])
        self.assertFalse(os.path.exists(self.runtime))
        self.assertTrue(any("复用" in line for line in output))

    def test_frozen_runtime_with_unknown_identity_keeps_runtime(self):
        exe = os.path.join(self.project, "AIVideoStudio.exe")
        self.write_runtime({"pid": 4242, "port": 8000, "mode": "desktop",
                            "executable": exe})
        proc = _FakeProcess(4242, "")
        code, _ = self.run_stop(proc, expected_executable=exe)
        self.assertEqual(code, 1)
        self.assertEqual(proc.terminated, [])
        self.assertTrue(os.path.exists(self.runtime))

    def test_frozen_dry_run_does_not_stop_or_delete(self):
        exe = os.path.join(self.project, "AIVideoStudio.exe")
        self.write_runtime({"pid": 4242, "port": 8000, "mode": "desktop",
                            "executable": exe})
        proc = _FakeProcess(4242, '"%s"' % exe)
        code, output = self.run_stop(proc, dry_run=True,
                                     expected_executable=exe)
        self.assertEqual(code, 0)
        self.assertEqual(proc.terminated, [])
        self.assertTrue(os.path.exists(self.runtime))
        self.assertTrue(any("--dry-run" in line for line in output))

    def test_runtime_rewritten_by_new_instance_is_not_deleted(self):
        self.write_runtime({"pid": 4242, "port": 8000})
        proc = _FakeProcess(4242, self.server_cmd())

        def terminate_and_spawn(pid, timeout=30):
            self.write_runtime({"pid": 9999, "port": 8000})
            proc.alive = False
            return True, ""

        output = []
        code = stop_server.stop(
            runtime_path=self.runtime, project_root=self.project,
            alive=proc.alive_fn, command_line=proc.command_fn,
            port_owner=proc.port_fn, terminate=terminate_and_spawn,
            wait_seconds=0.01, emit=output.append)
        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(self.runtime))
        with open(self.runtime, encoding="utf-8") as file:
            self.assertEqual(json.load(file)["pid"], 9999)

    def test_main_dry_run_on_missing_runtime_exits_zero(self):
        missing = os.path.join(self.tmp, "nope", "runtime.json")
        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            code = stop_server.main(["--runtime", missing, "--dry-run"])
        self.assertEqual(code, 0)
        self.assertIn("未运行", stdout.getvalue())
        self.assertEqual(stop_server.build_parser().parse_args([]).wait_seconds,
                         10.0)


class GracefulShutdownTest(StopServerBase):
    """停止顺序：先用 data 目录令牌请求 /api/system/shutdown，失败再 taskkill。"""

    def test_graceful_shutdown_uses_data_token_before_taskkill(self):
        self.write_runtime({"pid": 4242, "port": 8123})
        proc = _FakeProcess(4242, self.server_cmd())
        token = self.write_token()
        calls = []

        def http_post(port, supplied_token, timeout=8.0):
            calls.append((port, supplied_token, timeout))
            proc.alive = False
            return True

        code, output = self.run_stop(proc, http_post=http_post)
        self.assertEqual(code, 0)
        self.assertEqual(calls[0][:2], (8123, token))
        self.assertEqual(proc.terminated, [],
                         "优雅停机成功后不得再调用 taskkill")
        self.assertFalse(os.path.exists(self.runtime))
        self.assertTrue(any("优雅" in line or "已停止" in line for line in output))

    def test_graceful_shutdown_reads_token_from_data_dir_override(self):
        self.write_runtime({"pid": 4242, "port": 8123})
        proc = _FakeProcess(4242, self.server_cmd())
        custom = os.path.join(self.tmp, "custom-data")
        token = self.write_token("custom-token", data_dir=custom)
        calls = []

        def http_post(port, supplied_token, timeout=8.0):
            calls.append((port, supplied_token))
            proc.alive = False
            return True

        code, _ = self.run_stop(proc, http_post=http_post, data_dir=custom)
        self.assertEqual(code, 0)
        self.assertEqual(calls, [(8123, token)])
        self.assertEqual(proc.terminated, [])

    def test_missing_token_falls_back_to_taskkill(self):
        self.write_runtime({"pid": 4242, "port": 8123})
        proc = _FakeProcess(4242, self.server_cmd())
        attempted = []

        def http_post(port, token, timeout=8.0):
            attempted.append((port, token))
            return True

        code, _ = self.run_stop(proc, http_post=http_post)
        self.assertEqual(code, 0)
        self.assertEqual(attempted, [], "没有令牌时不得发起停机请求")
        self.assertEqual(proc.terminated, [4242])

    def test_graceful_request_failure_falls_back_to_taskkill(self):
        self.write_runtime({"pid": 4242, "port": 8123})
        proc = _FakeProcess(4242, self.server_cmd())
        self.write_token()

        def http_post(port, token, timeout=8.0):
            return False

        code, output = self.run_stop(proc, http_post=http_post)
        self.assertEqual(code, 0)
        self.assertEqual(proc.terminated, [4242])
        self.assertTrue(any("回退" in line for line in output))

    def test_graceful_timeout_falls_back_to_taskkill(self):
        self.write_runtime({"pid": 4242, "port": 8123})
        proc = _FakeProcess(4242, self.server_cmd())
        self.write_token()

        def http_post(port, token, timeout=8.0):
            return True

        code, output = self.run_stop(proc, http_post=http_post)
        self.assertEqual(code, 0)
        self.assertEqual(proc.terminated, [4242],
                         "进程未在优雅窗口内退出时必须兜底 taskkill")
        self.assertTrue(any("超时" in line or "回退" in line for line in output))

    def test_graceful_reporting_never_contains_the_token(self):
        self.write_runtime({"pid": 4242, "port": 8123})
        proc = _FakeProcess(4242, self.server_cmd())
        token = self.write_token("super-secret-token")

        def http_post(port, supplied_token, timeout=8.0):
            return False

        _, output = self.run_stop(proc, http_post=http_post)
        self.assertNotIn(token, "\n".join(output))

    def test_dry_run_never_sends_graceful_request(self):
        self.write_runtime({"pid": 4242, "port": 8123})
        proc = _FakeProcess(4242, self.server_cmd())
        self.write_token()
        called = []

        def http_post(port, token, timeout=8.0):
            called.append(port)
            return True

        code, _ = self.run_stop(proc, dry_run=True, http_post=http_post)
        self.assertEqual(code, 0)
        self.assertEqual(called, [])
        self.assertEqual(proc.terminated, [])


class LauncherAssetTest(unittest.TestCase):
    def test_stop_batch_uses_venv_python_and_stop_script(self):
        path = os.path.join(ROOT, "一键停止.bat")
        self.assertTrue(os.path.isfile(path))
        with open(path, "rb") as file:
            raw = file.read()
        text = raw.decode("gbk")
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
        self.assertIn(".venv\\Scripts\\python.exe", text)
        self.assertIn("packaging\\stop_server.py", text)
        self.assertIn("%*", text, "应透传参数，便于 --dry-run 验证")
        self.assertIn("exit /b", text)
        self.assertNotIn("taskkill", text.lower(), "终止逻辑只在 Python 里")
        self.assertIn("视频信息提取台", text)

    def test_start_batch_delegates_port_health_and_browser_to_launcher(self):
        path = os.path.join(ROOT, "一键启动.bat")
        with open(path, "rb") as file:
            raw = file.read()
        text = raw.decode("gbk")
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
        self.assertIn("packaging\\desktop_launcher.py", text)
        self.assertIn('"%PY%" "%ENTRY%"', text)
        for forbidden in ("Start-Sleep", "packaging\\port_probe.py",
                          "start \"\" \"!URL!\"", "--port %PORT%"):
            self.assertNotIn(forbidden, text)

    def test_stop_script_never_enumerates_processes(self):
        with open(os.path.join(PACKAGING, "stop_server.py"),
                  encoding="utf-8") as file:
            source = file.read()
        self.assertIn("taskkill", source)
        for token in ("/T", "/F", "runtime.json", "run_server.py",
                      "AIVIDEO_DATA_DIR", "--dry-run"):
            with self.subTest(token=token):
                self.assertIn(token, source)
        for forbidden in ("tasklist", "psutil", "process_iter"):
            self.assertNotIn(forbidden, source.lower())


if __name__ == "__main__":
    unittest.main()
