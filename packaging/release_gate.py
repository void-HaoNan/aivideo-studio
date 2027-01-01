# -*- coding: utf-8 -*-
"""发布自动门禁：构建 → dist 审核 → 启动 → /healthz → --self-check → --stop。

用法（仓库根目录）::

    python packaging/release_gate.py --report gate-report.json

默认会先运行 PyInstaller，再用独立的临时数据目录启动冻结包，确认
``/healthz`` 返回 ``service=video-asr``，执行 ``--self-check``，最后只用官方
``--stop`` 路径停止进程。启动前还会确认产物包含
``_internal/skill/aivideo-studio/SKILL.md``，并在启动服务前运行
``audit_dist`` 完整性审核（可执行入口、web/extension/skill、VAD 模型、
RapidOCR、ffmpeg/ffprobe、Qt 插件与合规文档逐项检查），缺任何一项都不启动
服务。构建默认设置 ``AIVIDEO_REQUIRE_SOURCE_OFFER=1`` 与
``AIVIDEO_REQUIRE_PYSIDE6=1``，缺少真实 ``packaging/SOURCE_OFFER.md`` 或
PySide6 时门禁失败，不产出不合规发布包。任何一步失败都会留下 JSON 报告并
返回 1；不会安装、覆盖或启动用户现有的应用实例。
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import audit_dist as dist_audit
import build_checks

HOST = "127.0.0.1"
DEFAULT_PORT = 8123
HEALTH_PATH = "/healthz"
SERVICE_ID = "video-asr"
EXE_NAME = "AIVideoStudio.exe"
SKILL_RELATIVE = os.path.join("_internal", "skill", "aivideo-studio",
                              "SKILL.md")
CREATE_NO_WINDOW = 0x08000000


def version_from_installer(root=ROOT):
    """从 installer.iss 读取版本，避免门禁与安装器版本漂移。"""
    path = os.path.join(os.path.abspath(root), "packaging", "installer.iss")
    with open(path, encoding="utf-8") as file:
        for line in file:
            if line.startswith("#define MyAppVersion "):
                return line.split('"', 2)[1]
    raise RuntimeError("installer.iss 缺少 MyAppVersion")


def dist_dir_for(root=ROOT):
    return os.path.join(os.path.abspath(root), "dist", "AIVideoStudio")


def find_exe(dist_dir):
    exe = os.path.join(os.path.abspath(dist_dir), EXE_NAME)
    if not os.path.isfile(exe):
        raise RuntimeError(f"构建产物缺失：{exe}")
    return exe


def bundled_skill_path(dist_dir):
    """随包 skill 的固定位置：_internal/skill/aivideo-studio/SKILL.md。"""
    return os.path.join(os.path.abspath(dist_dir), SKILL_RELATIVE)


def require_bundled_skill(dist_dir):
    """构建产物必须带上安装器复制到安装根的 skill，否则门禁失败。"""
    path = bundled_skill_path(dist_dir)
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        raise RuntimeError(
            f"构建产物缺少 skill/aivideo-studio/SKILL.md：{path}\n"
            "确认仓库根 skill/aivideo-studio/SKILL.md 存在后重新构建，"
            "安装器会把它复制到安装根的 skill/。")
    return path


def build_project(root=ROOT, runner=subprocess.run, env=None):
    """构建发布包；默认强制要求 SOURCE_OFFER，不允许门禁静默跳过。"""
    spec = os.path.join(os.path.abspath(root), "packaging",
                        "ai_video_studio.spec")
    build_env = dict(os.environ if env is None else env)
    build_env[build_checks.ENV_REQUIRE_SOURCE_OFFER] = "1"
    build_env[build_checks.ENV_REQUIRE_PYSIDE6] = "1"
    build_env.setdefault("AIVIDEO_CPU_ONLY", "0")
    command = [sys.executable, "-m", "PyInstaller", "--noconfirm",
               "--clean", spec]
    runner(command, cwd=os.path.abspath(root), env=build_env, check=True)
    return find_exe(dist_dir_for(root))


def make_env(data_dir):
    data_dir = os.path.abspath(data_dir)
    os.makedirs(data_dir, exist_ok=True)
    env = dict(os.environ)
    env["AIVIDEO_DATA_DIR"] = data_dir
    env["AIVIDEO_CACHE_DIR"] = os.path.join(data_dir, "cache")
    env["AIVIDEO_MODELS_DIR"] = os.path.join(data_dir, "cache", "models")
    return env


def launch_server(exe, port, env, popen=subprocess.Popen):
    command = [os.path.abspath(exe), "--no-browser", "--allow-multi",
               "--port", str(int(port))]
    kwargs = {
        "cwd": os.path.dirname(os.path.abspath(exe)),
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    return popen(command, **kwargs)


def wait_for_health(url, timeout=60.0, opener=urllib.request.urlopen,
                    sleep=time.sleep, clock=time.monotonic):
    deadline = clock() + max(0.0, float(timeout))
    last_error = ""
    while True:
        try:
            with opener(url, timeout=2) as response:
                payload = json.loads(response.read(64 * 1024).decode(
                    "utf-8", "replace"))
            if isinstance(payload, dict) and payload.get("service") == SERVICE_ID:
                return payload
            last_error = f"service={payload!r}"
        except (OSError, ValueError, urllib.error.URLError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
        if clock() >= deadline:
            raise RuntimeError(
                f"/healthz 在 {timeout:.0f} 秒内未返回 service={SERVICE_ID}"
                f"（最后错误：{last_error}）")
        sleep(0.5)


def run_self_check(exe, out_path, runner=subprocess.run):
    command = [os.path.abspath(exe), "--self-check",
               "--self-check-out", os.path.abspath(out_path)]
    runner(command, cwd=os.path.dirname(os.path.abspath(exe)), check=True,
           timeout=180)
    with open(out_path, encoding="utf-8") as file:
        payload = json.load(file)
    if not payload.get("ok"):
        raise RuntimeError(f"self-check 未通过：{out_path}")
    return payload


def stop_server(exe, env, runner=subprocess.run):
    command = [os.path.abspath(exe), "--stop", "--wait-seconds", "10"]
    result = runner(command, cwd=os.path.dirname(os.path.abspath(exe)),
                    env=env, capture_output=True, timeout=30)
    if result.returncode != 0:
        output = (result.stderr or b"").decode("utf-8", "replace")
        raise RuntimeError(f"--stop 退出码 {result.returncode}：{output.strip()}")
    return result


def find_iscc():
    found = shutil.which("iscc")
    if found:
        return found
    candidates = [
        os.path.join(os.environ.get("LOCALAPPDATA", ""),
                     "Programs", "Inno Setup 6", "ISCC.exe"),
        os.path.join(os.environ.get("ProgramFiles(x86)", ""),
                     "Inno Setup 6", "ISCC.exe"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    raise RuntimeError("未找到 ISCC.exe；请安装 Inno Setup 6.3+ 或把 iscc 加入 PATH")


def compile_installer(root=ROOT, runner=subprocess.run):
    iscc = find_iscc()
    packaging = os.path.join(os.path.abspath(root), "packaging")
    runner([iscc, os.path.join(packaging, "installer.iss")],
           cwd=packaging, check=True)
    version = version_from_installer(root)
    setup = os.path.join(os.path.abspath(root), "dist", "installer",
                         f"AIVideoStudio-Setup-{version}.exe")
    if not os.path.isfile(setup):
        raise RuntimeError(f"安装器编译后未找到 {setup}")
    return setup


def _write_report(report, path):
    if not path:
        return
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)


def run_gate(root=ROOT, dist_dir=None, exe_path=None, data_dir=None,
             port=DEFAULT_PORT, timeout=60.0, report_path=None,
             skip_build=False, require_bundle=True,
             build_project=None, launch_server=None, wait_for_health=None,
             run_self_check=None, stop_server=None, compile_installer=None,
             audit_dist=None):
    """执行完整发布门禁并返回报告；失败时也保证走官方 --stop 收尾。"""
    root = os.path.abspath(root)
    build_project = build_project or globals()["build_project"]
    launch_server = launch_server or globals()["launch_server"]
    wait_for_health = wait_for_health or globals()["wait_for_health"]
    run_self_check = run_self_check or globals()["run_self_check"]
    stop_server = stop_server or globals()["stop_server"]
    audit_dist = audit_dist or (lambda dist: dist_audit.run_audit(dist))
    dist_dir = os.path.abspath(dist_dir or dist_dir_for(root))
    created_data = data_dir is None
    data_dir = os.path.abspath(data_dir or tempfile.mkdtemp(
        prefix="aivideo_gate_"))
    report = {"ok": False, "steps": [], "root": root, "dist": dist_dir,
              "data_dir": data_dir, "port": int(port)}
    process = None
    env = make_env(data_dir)
    failure = None

    def step(name, action):
        try:
            value = action()
        except Exception as exc:
            report["steps"].append({
                "name": name, "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
            })
            raise
        report["steps"].append({"name": name, "ok": True})
        return value

    try:
        if require_bundle:
            step("bundle", lambda: build_checks.require_third_party_bundle(
                os.path.join(root, build_checks.BUNDLE_DIRNAME)))
        if exe_path is None and not skip_build:
            exe_path = step("build", lambda: build_project(root))
        if exe_path is None:
            exe_path = step("locate", lambda: find_exe(dist_dir))
        exe_path = os.path.abspath(exe_path)
        report["exe"] = exe_path
        if not os.path.isfile(exe_path):
            raise RuntimeError(f"构建产物缺失：{exe_path}")
        audit_dir = os.path.dirname(exe_path)
        step("skill", lambda: require_bundled_skill(audit_dir))

        def _audit():
            result = audit_dist(audit_dir)
            if not isinstance(result, dict) or not result.get("ok"):
                checks = result.get("checks", []) if isinstance(
                    result, dict) else []
                failed = [check for check in checks
                          if isinstance(check, dict)
                          and check.get("status") == "fail"]
                names = ", ".join(str(check.get("id")) for check in failed[:8])
                raise RuntimeError(
                    "dist 完整性审核未通过：%d 项失败%s"
                    % (len(failed), ("：" + names) if names else ""))
            report["dist_audit"] = {
                "ok": True,
                "summary": result.get("summary", {}),
            }
            return result

        step("audit", _audit)

        process = step("start", lambda: launch_server(exe_path, port, env))
        url = f"http://{HOST}:{int(port)}{HEALTH_PATH}"
        report["url"] = url

        def _health():
            result = wait_for_health(url, timeout)
            if result is False:
                raise RuntimeError("/healthz 返回失败")
            return result

        def _check():
            out = report_path + ".self-check.json" if report_path else os.path.join(
                data_dir, "self-check.json")
            result = run_self_check(exe_path, out)
            if result is False:
                raise RuntimeError("--self-check 返回失败")
            report["self_check"] = out
            return result

        step("health", _health)
        step("self_check", _check)
    except Exception as exc:
        failure = exc
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if process is not None:
            try:
                step("stop", lambda: stop_server(exe_path, env))
            except Exception as exc:
                report["error"] = report.get("error") or f"{type(exc).__name__}: {exc}"
                if failure is None:
                    failure = exc
                try:
                    process.terminate()
                except Exception:
                    pass
            try:
                process.wait(timeout=5)
            except Exception:
                try:
                    process.kill()
                except Exception:
                    pass
        if created_data and (failure is None or process is None):
            shutil.rmtree(data_dir, True)

    report["ok"] = failure is None
    if failure is not None:
        report["error"] = report.get("error") or str(failure)

    if compile_installer is not None:
        # 安装器编译放在停止之后，避免安装器构建占用运行中的 dist 文件。
        try:
            report["installer"] = step("installer",
                                       lambda: compile_installer(root))
        except Exception as exc:
            report["ok"] = False
            report["error"] = report.get("error") or f"{type(exc).__name__}: {exc}"
    _write_report(report, report_path)
    return report


def build_parser():
    parser = argparse.ArgumentParser(description="构建→启动→healthz→self-check→停止 发布门禁")
    parser.add_argument("--root", default=ROOT, help="仓库根目录")
    parser.add_argument("--dist", help="PyInstaller 输出目录（默认 dist/AIVideoStudio）")
    parser.add_argument("--exe", help="直接指定 AIVideoStudio.exe（跳过构建）")
    parser.add_argument("--data-dir", help="隔离的数据目录（默认临时目录）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--timeout", type=float, default=60.0,
                        help="等待 /healthz 的秒数")
    parser.add_argument("--report", help="门禁 JSON 报告路径")
    parser.add_argument("--skip-build", action="store_true",
                        help="复用已有 dist 产物，不运行 PyInstaller")
    parser.add_argument("--no-bundle-check", action="store_true",
                        help="跳过 THIRD_PARTY_BUNDLE 预检（仅本地调试）")
    parser.add_argument("--installer", action="store_true",
                        help="停止成功后用 iscc 编译一次安装器")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    report = run_gate(
        root=args.root,
        dist_dir=args.dist,
        exe_path=args.exe,
        data_dir=args.data_dir,
        port=args.port,
        timeout=args.timeout,
        report_path=args.report,
        skip_build=args.skip_build or bool(args.exe),
        require_bundle=not args.no_bundle_check,
        compile_installer=compile_installer if args.installer else None,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
