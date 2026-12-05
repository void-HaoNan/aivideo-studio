# -*- coding: utf-8 -*-
"""发布门禁：构建 → 启动 → /healthz → --self-check → --stop 全链路回归。"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGING = os.path.join(ROOT, "packaging")
for _path in (ROOT, PACKAGING):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def _load_gate():
    path = os.path.join(PACKAGING, "release_gate.py")
    if not os.path.isfile(path):
        raise AssertionError("缺少 packaging/release_gate.py")
    spec = importlib.util.spec_from_file_location("aivideo_release_gate", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["aivideo_release_gate"] = module
    spec.loader.exec_module(module)
    return module


class _FakeProcess:
    def __init__(self):
        self.terminated = False
        self.killed = False
        self.returncode = 0

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return self.returncode


class ReleaseGateTest(unittest.TestCase):
    def setUp(self):
        self.gate = _load_gate()
        self.tmp = tempfile.mkdtemp(prefix="aivideo_gate_test_")
        self.addCleanup(self._cleanup)
        self.data = os.path.join(self.tmp, "data")
        self.report = os.path.join(self.tmp, "gate.json")
        self.exe = os.path.join(self.tmp, "AIVideoStudio.exe")
        with open(self.exe, "wb") as file:
            file.write(b"MZ")
        skill = os.path.join(self.tmp, "_internal", "skill",
                             "aivideo-studio", "SKILL.md")
        os.makedirs(os.path.dirname(skill), exist_ok=True)
        with open(skill, "w", encoding="utf-8") as file:
            file.write("# Skill\n")

    def _cleanup(self):
        import shutil
        shutil.rmtree(self.tmp, True)

    def _run(self, events, self_check=None, heartbeat=True, audit_ok=True):
        process = _FakeProcess()
        exe = os.path.join(self.tmp, "AIVideoStudio.exe")
        with open(exe, "wb") as file:
            file.write(b"MZ")

        def _build(*_args):
            events.append("build")
            return exe

        def _audit(dist):
            events.append(("audit", dist))
            if audit_ok:
                return {"ok": True, "checks": [],
                        "summary": {"total": 1, "failed": 0}}
            return {
                "ok": False,
                "checks": [{"id": "vad.silero_vad_v6.onnx", "status": "fail",
                            "detail": "缺少文件"}],
                "summary": {"total": 1, "failed": 1},
            }

        def _launch(exe, port, env):
            events.append(("start", port))
            return process

        def _health(url, timeout):
            events.append(("health", url))
            return heartbeat

        def _check(exe, out_path):
            events.append(("self_check", exe))
            if self_check is not None:
                raise self_check

        def _stop(exe, env):
            events.append("stop")
            return 0

        result = self.gate.run_gate(
            root=ROOT,
            dist_dir=self.tmp,
            data_dir=self.data,
            port=8123,
            report_path=self.report,
            require_bundle=False,
            build_project=_build,
            launch_server=_launch,
            wait_for_health=_health,
            run_self_check=_check,
            stop_server=_stop,
            audit_dist=_audit,
        )
        return result, events, process

    def test_gate_runs_build_start_health_self_check_stop_in_order(self):
        events = []
        result, events, _process = self._run(events)
        self.assertTrue(result["ok"], result)
        self.assertEqual(events, [
            "build", ("audit", self.tmp), ("start", 8123),
            ("health", "http://127.0.0.1:8123/healthz"),
            ("self_check", os.path.join(self.tmp, "AIVideoStudio.exe")),
            "stop",
        ])
        for name in ("build", "audit", "start", "health", "self_check", "stop"):
            self.assertIn(name, [step["name"] for step in result["steps"]])
        with open(self.report, encoding="utf-8") as file:
            self.assertTrue(json.load(file)["ok"])

    def test_gate_still_stops_server_when_self_check_fails(self):
        events = []
        result, events, process = self._run(
            events, self_check=RuntimeError("self-check failed"))
        self.assertFalse(result["ok"])
        self.assertIn("self-check failed", result["error"])
        self.assertEqual(events[-1], "stop")
        self.assertFalse(process.terminated, "官方 --stop 成功时不应强杀")

    def test_gate_blocks_start_when_dist_audit_fails(self):
        events = []
        result, events, _process = self._run(events, audit_ok=False)
        self.assertFalse(result["ok"])
        self.assertIn("silero_vad_v6", result["error"])
        self.assertNotIn(("start", 8123), events,
                         "dist 审核失败时不得启动服务")
        self.assertNotIn("stop", events, "未启动服务时不得调用 --stop")
        audit_step = [step for step in result["steps"]
                      if step["name"] == "audit"]
        self.assertEqual(len(audit_step), 1)
        self.assertFalse(audit_step[0]["ok"])

    def test_gate_uses_dist_audit_module_by_default(self):
        seen = {}

        def _run_audit(dist, **_kwargs):
            seen["dist"] = dist
            return {"ok": True, "checks": [],
                    "summary": {"total": 1, "failed": 0}}

        with mock.patch.object(self.gate.dist_audit, "run_audit",
                               side_effect=_run_audit):
            result = self.gate.run_gate(
                root=ROOT,
                exe_path=self.exe,
                data_dir=self.data,
                port=8123,
                require_bundle=False,
                build_project=lambda: None,
                launch_server=lambda exe, port, env: _FakeProcess(),
                wait_for_health=lambda url, timeout: True,
                run_self_check=lambda exe, out: None,
                stop_server=lambda exe, env: 0,
                report_path=self.report,
            )
        self.assertTrue(result["ok"], result)
        self.assertEqual(seen["dist"], os.path.dirname(self.exe))
        self.assertIn("audit", [step["name"] for step in result["steps"]])

    def test_gate_escalates_to_terminate_when_stop_fails(self):
        process = _FakeProcess()

        def _stop(exe, env):
            raise RuntimeError("stop failed")

        result = self.gate.run_gate(
            root=ROOT,
            exe_path=self.exe,
            data_dir=self.data,
            port=8123,
            require_bundle=False,
            build_project=lambda: None,
            launch_server=lambda exe, port, env: process,
            wait_for_health=lambda url, timeout: True,
            run_self_check=lambda exe, out: None,
            stop_server=_stop,
            audit_dist=lambda dist: {"ok": True, "checks": [],
                                     "summary": {"failed": 0}},
            report_path=self.report,
        )
        self.assertFalse(result["ok"])
        self.assertIn("stop failed", result["error"])
        self.assertTrue(process.terminated)

    def test_health_probe_requires_matching_service_id(self):
        payload = json.dumps({"service": "video-asr", "status": "ok"}).encode()

        class _Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, _size=-1):
                return payload

        def _opener(url, timeout=0):
            self.assertTrue(url.endswith("/healthz"))
            return _Response()

        result = self.gate.wait_for_health(
            "http://127.0.0.1:8123/healthz", timeout=2,
            opener=_opener, sleep=lambda _s: None)
        self.assertEqual(result["service"], "video-asr")

        bad = json.dumps({"service": "other"}).encode()

        class _BadResponse(_Response):
            def read(self, _size=-1):
                return bad

        with self.assertRaises(RuntimeError):
            self.gate.wait_for_health(
                "http://127.0.0.1:8123/healthz", timeout=0,
                opener=lambda url, timeout=0: _BadResponse(),
                sleep=lambda _s: None)

    def test_find_exe_rejects_missing_build_output(self):
        with self.assertRaises(RuntimeError) as caught:
            self.gate.find_exe(os.path.join(self.tmp, "dist"))
        self.assertIn("AIVideoStudio.exe", str(caught.exception))

    def test_gate_requires_third_party_bundle_before_build(self):
        empty_dist = os.path.join(self.tmp, "dist")
        os.makedirs(empty_dist)
        events = []
        result = self.gate.run_gate(
            root=self.tmp,
            dist_dir=empty_dist,
            data_dir=self.data,
            build_project=lambda: events.append("build"),
            launch_server=lambda *args: events.append("start"),
            wait_for_health=lambda *args: True,
            run_self_check=lambda *args: None,
            stop_server=lambda *args: 0,
            report_path=self.report,
            require_bundle=True,
        )
        self.assertFalse(result["ok"])
        self.assertIn("THIRD_PARTY_BUNDLE", result["error"])
        self.assertEqual(events, [], "缺失合规 bundle 时不得开始构建")

    def test_gate_requires_bundled_skill_md_before_start(self):
        events = []
        dist = os.path.join(self.tmp, "fresh-dist")
        os.makedirs(dist)
        exe = os.path.join(dist, "AIVideoStudio.exe")
        with open(exe, "wb") as file:
            file.write(b"MZ")
        result = self.gate.run_gate(
            root=ROOT,
            exe_path=exe,
            data_dir=self.data,
            port=8123,
            report_path=self.report,
            require_bundle=False,
            build_project=lambda: None,
            launch_server=lambda *args: events.append("start"),
            wait_for_health=lambda *args: True,
            run_self_check=lambda *args: None,
            stop_server=lambda *args: 0,
        )
        self.assertFalse(result["ok"])
        self.assertIn("SKILL.md", result["error"])
        self.assertEqual(events, [], "缺少随包 skill 时不得启动服务")
        self.assertNotIn("skill", [
            step["name"] for step in result["steps"] if step["ok"]],
            "skill 缺失必须记为失败步骤")

    def test_bundled_skill_check_accepts_packaged_skill(self):
        path = self.gate.require_bundled_skill(self.tmp)
        self.assertTrue(path.endswith(os.path.join(
            "_internal", "skill", "aivideo-studio", "SKILL.md")))

    def test_cli_parser_exposes_build_and_installer_options(self):
        args = self.gate.build_parser().parse_args(
            ["--skip-build", "--dist", "dist", "--port", "8010",
             "--timeout", "60", "--installer"])
        self.assertTrue(args.skip_build)
        self.assertEqual(args.dist, "dist")
        self.assertEqual(args.port, 8010)
        self.assertEqual(args.timeout, 60)
        self.assertTrue(args.installer)

    def test_default_build_requires_source_offer(self):
        root = self.tmp
        exe = os.path.join(root, "dist", "AIVideoStudio", "AIVideoStudio.exe")
        os.makedirs(os.path.dirname(exe))
        with open(exe, "wb") as file:
            file.write(b"MZ")
        calls = []

        def _runner(command, **kwargs):
            calls.append((command, kwargs))
            return mock.Mock(returncode=0)

        built = self.gate.build_project(root=root, runner=_runner)
        self.assertEqual(built, exe)
        command, kwargs = calls[0]
        self.assertIn(os.path.join(root, "packaging",
                                   "ai_video_studio.spec"), command)
        self.assertEqual(kwargs["env"]["AIVIDEO_REQUIRE_SOURCE_OFFER"], "1",
                         "发布门禁构建必须默认要求 SOURCE_OFFER")
        self.assertEqual(kwargs["env"]["AIVIDEO_REQUIRE_PYSIDE6"], "1",
                         "发布门禁构建必须包含首次设置向导所需的 PySide6")
        if "AIVIDEO_REQUIRE_SOURCE_OFFER" not in os.environ:
            self.assertNotIn("AIVIDEO_REQUIRE_SOURCE_OFFER", os.environ,
                             "不得把发布要求写回当前进程环境")

    def test_gate_stop_uses_isolated_data_dir(self):
        seen = {}

        def _stop(exe, env):
            seen.update(env)
            return 0

        result = self.gate.run_gate(
            root=ROOT,
            exe_path=self.exe,
            data_dir=self.data,
            port=8123,
            require_bundle=False,
            build_project=lambda: None,
            launch_server=lambda exe, port, env: _FakeProcess(),
            wait_for_health=lambda url, timeout: True,
            run_self_check=lambda exe, out: None,
            stop_server=_stop,
            audit_dist=lambda dist: {"ok": True, "checks": [],
                                     "summary": {"failed": 0}},
            report_path=self.report,
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(seen["AIVIDEO_DATA_DIR"], os.path.abspath(self.data))

    def test_gate_never_stops_instance_it_did_not_launch(self):
        result = self.gate.run_gate(
            root=ROOT,
            exe_path=self.exe,
            data_dir=self.data,
            port=8123,
            require_bundle=False,
            build_project=lambda: None,
            launch_server=mock.Mock(side_effect=RuntimeError("port busy")),
            wait_for_health=lambda url, timeout: True,
            run_self_check=lambda exe, out: None,
            stop_server=mock.Mock(),
            audit_dist=lambda dist: {"ok": True, "checks": [],
                                     "summary": {"failed": 0}},
            report_path=self.report,
        )
        self.assertFalse(result["ok"])
        self.assertIn("port busy", result["error"])
        self.assertNotIn("stop", [step["name"] for step in result["steps"]],
                         "本门禁未启动实例时不得调用 --stop")

    def test_default_launch_command_isolated_from_real_instance(self):
        calls = []

        class _Popen:
            def __init__(self, command, **kwargs):
                calls.append((command, kwargs))

        process = self.gate.launch_server(
            self.exe, 8123, {"PATH": ""}, popen=_Popen)
        self.assertIsInstance(process, _Popen)
        command, kwargs = calls[0]
        self.assertIn("--no-browser", command)
        self.assertIn("--allow-multi", command)
        self.assertIn("--port", command)
        self.assertIn("8123", command)
        self.assertEqual(kwargs["cwd"], os.path.dirname(self.exe))


if __name__ == "__main__":
    unittest.main()
