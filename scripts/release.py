# -*- coding: utf-8 -*-
"""一键标准化发版脚本：冻结检查 → 快检 → 源码声明 → 构建 → 门禁 → 安装器 & 轻量补丁 → 校验。

用法（仓库根目录）：
    python scripts/release.py                           # 默认增量打包 + 门禁 + 安装器 + 轻量补丁
    python scripts/release.py --clean                   # 完整冷构建（发正式大版本推荐）
    python scripts/release.py --fast-compress           # 内部测试快速压缩（lzma2/fast）
    python scripts/release.py --skip-build              # 复用已有 dist/AIVideoStudio 直接验门禁并出安装包
    python scripts/release.py --publish                 # 校验全部通过后自动推送 tag 与发布 GitHub Release
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
PY = sys.executable
REPO_URL = "https://github.com/void-HaoNan/aivideo-studio"


def _run(cmd: list[str], env: dict | None = None, check: bool = True) -> subprocess.CompletedProcess:
    print(f"  $ {' '.join(cmd)}")
    return subprocess.run(cmd, cwd=str(ROOT), env=env, check=check)


def _find_iscc() -> str:
    found = shutil.which("iscc")
    if found:
        return found
    for candidate in (
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
        Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
    ):
        if candidate.is_file():
            return str(candidate)
    raise RuntimeError("未找到 Inno Setup 6 (ISCC.exe)，请先安装 Inno Setup 6")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _git_output(*args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=str(ROOT), capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="视频信息提取台标准化发布流水线")
    parser.add_argument("--clean", action="store_true", help="PyInstaller 使用 --clean 冷构建")
    parser.add_argument("--cpu-only", action="store_true",
                        help="仅打包 CPU-only 变体（默认自动打入完整 NVIDIA CUDA 12 GPU 运行库）")
    parser.add_argument("--skip-build", action="store_true", help="复用已有 dist/AIVideoStudio")
    parser.add_argument("--skip-tests", action="store_true", help="跳过前置 dev_check --fast")
    parser.add_argument("--fast-compress", action="store_true",
                        help="安装器改用 lzma2/fast 加速内部验证（正式发布请保持默认 lzma2/max）")
    parser.add_argument("--allow-dirty", action="store_true", help="允许未提交工作区继续打包（仅本地测试）")
    parser.add_argument("--publish", action="store_true", help="全部通过后推送 main+tag 并创建 GitHub Release")
    args = parser.parse_args(argv)

    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    tag = f"v{version}"
    print(f"=== 开始发布流水线：{tag} ===")

    if not args.allow_dirty:
        dirty = _git_output("status", "--porcelain")
        if dirty:
            print("[FAIL] 工作区存在未提交改动，违反 Code Freeze 原则；请先提交或使用 --allow-dirty：\n" + dirty,
                  file=sys.stderr)
            return 1

    print("[1/6] 校验全仓版本号一致性...")
    _run([PY, "scripts/bump_version.py", "--check"])

    if not args.skip_tests:
        print("[2/6] 运行核心快检...")
        _run([PY, "scripts/dev_check.py", "--fast"])

    if not args.skip_build:
        variant = "CPU-only" if args.cpu_only else "GPU CUDA 12"
        print(f"[3/6] 执行 PyInstaller 打包（{variant} · {'冷构建' if args.clean else '增量构建'}）...")
        env = dict(os.environ)
        env["AIVIDEO_REQUIRE_SOURCE_OFFER"] = "1"
        env["AIVIDEO_REQUIRE_PYSIDE6"] = "1"
        env["AIVIDEO_CPU_ONLY"] = "1" if args.cpu_only else "0"
        cmd = [PY, "-m", "PyInstaller", "--noconfirm"]
        if args.clean:
            cmd.append("--clean")
        cmd.append("packaging/ai_video_studio.spec")
        _run(cmd, env=env)

    if not args.cpu_only:
        internal_dir = ROOT / "dist" / "AIVideoStudio" / "_internal"
        has_cuda = (internal_dir / "nvidia").is_dir() or any(
            p.name.lower().startswith(("cublas64_", "cudnn"))
            for p in internal_dir.glob("*.dll")
        )
        if not has_cuda:
            raise RuntimeError(
                "防呆拦截：GPU 发布包缺少 CUDA/cuBLAS 运行库（dist/AIVideoStudio/_internal/nvidia）。"
                "请确认使用 AIVIDEO_CPU_ONLY=0 构建（不要误发 CPU-only 包）！"
            )

    print("[4/6] 运行发布自动门禁（audit_dist + /healthz + --self-check + --stop）...")
    _run([PY, "packaging/release_gate.py", "--skip-build", "--report", f"gate-report-{version}.json"])

    print("[5/6] 编译 Windows 安装器 + 轻量补丁包...")
    iscc = _find_iscc()
    iscc_cmd = [iscc]
    if args.fast_compress:
        iscc_cmd.append("/DCompressionMode=lzma2/fast")
    iscc_cmd.append(str(ROOT / "packaging" / "installer.iss"))
    _run(iscc_cmd)
    _run([PY, "scripts/build_patch.py", "--version", version])

    setup_exe = ROOT / "dist" / "installer" / f"AIVideoStudio-Setup-{version}.exe"
    patch_zip = ROOT / "dist" / "installer" / f"AIVideoStudio-Patch-{version}.zip"
    if not setup_exe.is_file():
        raise RuntimeError(f"安装器未生成：{setup_exe}")
    print("\n=== 发布产物校验信息 ===")
    for art in (setup_exe, patch_zip):
        if art.is_file():
            sz = art.stat().st_size
            print(f"  文件：{art.name} ({sz:,} 字节 / {sz / (1024 * 1024):.1f} MB)")
            print(f"  SHA-256：{_sha256(art)}")

    if args.publish:
        print(f"\n[6/6] 推送分支与标签 {tag} 并发布 GitHub Release...")
        _run(["git", "push", "origin", "main"])
        _run(["git", "push", "origin", tag])
        gh = shutil.which("gh") or "gh"
        assets = [str(setup_exe)]
        if patch_zip.is_file():
            assets.append(str(patch_zip))
        _run([gh, "release", "create", tag, *assets, "--title", f"视频信息提取台 {tag}", "--generate-notes"])

    print(f"\n[OK] {tag} 发布流水线完成！")
    return 0


if __name__ == "__main__":
    sys.exit(main())
