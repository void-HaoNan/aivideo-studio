# -*- coding: utf-8 -*-
"""分层开发快检脚本（测试金字塔：fast / frontend / full）。

用法（仓库根目录）：
    python scripts/dev_check.py             # 默认 --fast（~5-10 秒核心门禁）
    python scripts/dev_check.py --frontend  # 并行运行前端行为大套件
    python scripts/dev_check.py --full      # 并行运行全量 unittest 套件
"""
from __future__ import annotations

import argparse
import concurrent.futures
import os
import py_compile
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
PY = sys.executable

FAST_GROUPS = [
    ["tests.test_metadata_urls", "tests.test_asr_improvements", "tests.test_asr_device",
     "tests.test_commercial_api.TermsTest", "tests.test_extension"],
    ["tests.test_web_contracts", "tests.test_ui_regressions",
     "tests.test_ux_polish_round3", "tests.test_frontend_review_fixes"],
    ["tests.test_setup_wizard", "tests.test_setup_wizard_api", "tests.test_packaging_assets"],
]

FRONTEND_GROUPS = [
    ["tests.test_frontend_behavior"],
    ["tests.test_frontend_v2"],
    ["tests.test_frontend_fixes", "tests.test_frontend_remaining", "tests.test_ux_audit_round2"],
]


def _check_js_syntax() -> tuple[bool, str]:
    node = shutil.which("node")
    if not node:
        return True, "跳过 JS 语法检查（未找到 node）"
    targets = [ROOT / "web" / "app.js"] + sorted((ROOT / "extension").glob("*.js"))
    for path in targets:
        if not path.is_file():
            continue
        proc = subprocess.run([node, "--check", str(path)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            return False, f"JS 语法错误 {path.relative_to(ROOT)}:\n{proc.stderr or proc.stdout}"
    return True, f"JS 语法检查通过（{len(targets)} 个文件）"


def _check_py_compile() -> tuple[bool, str]:
    targets = [
        ROOT / "asr_backends.py",
        ROOT / "ocr_frames.py",
        ROOT / "run_server.py",
        *sorted((ROOT / "app").glob("*.py")),
        *sorted((ROOT / "packaging").glob("*.py")),
        *sorted((ROOT / "scripts").glob("*.py")),
    ]
    checked = 0
    for path in targets:
        if not path.is_file():
            continue
        try:
            py_compile.compile(str(path), doraise=True)
            checked += 1
        except py_compile.PyCompileError as exc:
            return False, f"Python 语法错误 {path.relative_to(ROOT)}:\n{exc}"
    return True, f"Python 语法检查通过（{checked} 个文件）"


def _check_version_sync() -> tuple[bool, str]:
    proc = subprocess.run(
        [PY, str(ROOT / "scripts" / "bump_version.py"), "--check"],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    out = (proc.stdout or proc.stderr or "").strip()
    return proc.returncode == 0, out


def _check_smoke_contracts() -> tuple[bool, str]:
    proc = subprocess.run(
        [PY, str(ROOT / "scripts" / "smoke_e2e.py"), "--skip-network"],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    out = (proc.stdout or proc.stderr or "").strip()
    return proc.returncode == 0, out


def _run_unit_group(modules: list[str]) -> tuple[bool, str, float, list[str]]:
    t0 = time.monotonic()
    proc = subprocess.run(
        [PY, "-m", "unittest", *modules],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    dt = time.monotonic() - t0
    output = (proc.stderr or proc.stdout or "").strip()
    return proc.returncode == 0, output, dt, modules


def _run_groups_parallel(groups: list[list[str]], max_workers: int) -> bool:
    ok_all = True
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_run_unit_group, grp) for grp in groups]
        for fut in concurrent.futures.as_completed(futs):
            ok, output, dt, mods = fut.result()
            label = ", ".join(m.replace("tests.", "") for m in mods)
            last_lines = [ln for ln in output.splitlines() if ln.strip()][-3:]
            summary = " | ".join(last_lines) if last_lines else ("OK" if ok else "FAILED")
            if ok:
                print(f"  [PASS] ({dt:4.1f}s) {label} -> {summary}")
            else:
                ok_all = False
                print(f"  [FAIL] ({dt:4.1f}s) {label}")
                print(output[-2500:])
    return ok_all


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="分层开发快检与并行回归测试工具")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fast", action="store_true", help="默认：静态检查 + 核心回归（约 5-10 秒）")
    mode.add_argument("--frontend", action="store_true", help="并行执行全部前端行为大套件")
    mode.add_argument("--full", action="store_true", help="并行执行全部 tests/test_*.py")
    parser.add_argument("--workers", type=int, default=min(4, os.cpu_count() or 2),
                        help="并行工作线程数（默认 4）")
    args = parser.parse_args(argv)

    t_start = time.monotonic()
    print("=== [1/3] 静态与版本一致性检查 ===")
    for fn in (_check_version_sync, _check_js_syntax, _check_py_compile):
        ok, msg = fn()
        print(f"  [{'OK' if ok else 'FAIL'}] {msg}")
        if not ok:
            return 1

    print("=== [2/3] 前后端零404路由、核心接口与排版防溢出审计 ===")
    smoke_ok, smoke_msg = _check_smoke_contracts()
    print(smoke_msg)
    if not smoke_ok:
        return 1

    print("=== [3/3] 并行单元测试 ===")
    if args.full:
        all_mods = [f"tests.{p.stem}" for p in sorted((ROOT / "tests").glob("test_*.py"))]
        buckets: list[list[str]] = [[] for _ in range(max(1, args.workers))]
        for idx, mod in enumerate(all_mods):
            buckets[idx % len(buckets)].append(mod)
        groups = [b for b in buckets if b]
    elif args.frontend:
        groups = FRONTEND_GROUPS
    else:
        groups = FAST_GROUPS

    ok = _run_groups_parallel(groups, max_workers=max(1, args.workers))
    elapsed = time.monotonic() - t_start
    print(f"=== 总耗时：{elapsed:.2f}s · 结果：{'全部通过' if ok else '存在失败'} ===")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
