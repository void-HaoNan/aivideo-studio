# -*- coding: utf-8 -*-
"""轻量业务代码更新补丁包构建器（跳过 ~1.3 GB 不变的 CUDA/Qt/FFmpeg 运行库底座）。

适用于已经安装过同大版本完整安装器的用户，将日常更新包从 ~1.4 GB 缩小至 ~15-30 MB。
新用户或跨大版本依赖升级仍使用完整安装器 AIVideoStudio-Setup-<version>.exe。

用法：
    python scripts/build_patch.py
    python scripts/build_patch.py --dist dist/AIVideoStudio --out dist/installer
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# 仅打包频繁迭代的业务层与入口，排除体积庞大且极少变动的底层运行库目录
HEAVY_INTERNAL_DIRS = {
    "PySide6", "shiboken6", "torch", "ctranslate2", "onnxruntime",
    "nvidia", "cv2", "av.libs", "numpy.libs", "scipy.libs", "PIL",
    "rapidocr_onnxruntime", "faster_whisper", "cryptography", "lxml",
    "babel", "tzdata", "tcl", "tk", "tcl8", "tk8", "playwright", "jieba",
}
HEAVY_BINARY_EXTS = {".dll", ".pyd", ".so", ".lib", ".exe"}

APPLY_PATCH_BAT = r"""@echo off
chcp 65001 >nul
setlocal
set "TARGET=%LOCALAPPDATA%\Programs\AIVideoStudio"
if not "%~1"=="" set "TARGET=%~1"
if not exist "%TARGET%\AIVideoStudio.exe" (
  echo [错误] 未在 "%TARGET%" 找到已安装的 视频信息提取台。
  echo 请先运行完整安装器 AIVideoStudio-Setup.exe，或将安装目录作为参数传入。
  pause
  exit /b 1
)
echo [1/3] 正在安全停止运行中的本机服务...
"%TARGET%\AIVideoStudio.exe" --stop >nul 2>&1
timeout /t 2 /nobreak >nul
echo [2/3] 正在覆盖更新业务文件（保留你的任务与个人数据）...
xcopy /E /Y /I /Q "%~dp0payload\*" "%TARGET%\" >nul
if errorlevel 1 (
  echo [错误] 文件复制失败，请先手动从右下角托盘退出软件后重试。
  pause
  exit /b 1
)
echo [3/3] 轻量补丁更新完成！可从桌面或开始菜单重新启动 视频信息提取台。
pause
"""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _should_include(path: Path, rel: Path) -> bool:
    parts = rel.parts
    if not parts:
        return False
    # 根目录：包含主/CLI 入口与合规说明，排除 ffmpeg/ffprobe/yt-dlp
    if len(parts) == 1:
        name = parts[0].lower()
        return name in ("aivideostudio.exe", "aivideo-cli.exe",
                        "source_offer.md", "license", "privacy.md")
    if parts[0].lower() != "_internal":
        return False
    if len(parts) >= 2 and parts[1] in HEAVY_INTERNAL_DIRS:
        return False
    # 排除 _internal 顶层大型 DLL/CUDA 运行库（如 cublas/cudnn/python312.dll 等）
    if len(parts) == 2 and rel.suffix.lower() in HEAVY_BINARY_EXTS:
        return False
    if rel.suffix.lower() in (".dll", ".pyd") and path.stat().st_size > 2 * 1024 * 1024:
        return False
    return True


def build_patch(dist_dir: Path, out_dir: Path, version: str) -> dict:
    if not (dist_dir / "AIVideoStudio.exe").is_file():
        raise RuntimeError(f"dist 产物缺失：{dist_dir / 'AIVideoStudio.exe'}")
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / f"AIVideoStudio-Patch-{version}.zip"
    files_manifest = []
    raw_bytes = 0

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in sorted(dist_dir.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(dist_dir)
            if not _should_include(path, rel):
                continue
            rel_posix = rel.as_posix()
            size = path.stat().st_size
            raw_bytes += size
            zf.write(path, f"payload/{rel_posix}")
            files_manifest.append({
                "path": rel_posix,
                "size": size,
                "sha256": _sha256(path),
            })
        manifest = {
            "project": "AIVideoStudio",
            "version": version,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "file_count": len(files_manifest),
            "uncompressed_bytes": raw_bytes,
            "files": files_manifest,
        }
        zf.writestr("patch-manifest.json",
                    json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        zf.writestr("apply_patch.bat", APPLY_PATCH_BAT.replace("\n", "\r\n"))

    zip_size = zip_path.stat().st_size
    zip_sha = _sha256(zip_path)
    return {
        "ok": True,
        "version": version,
        "path": str(zip_path),
        "size_bytes": zip_size,
        "size_mb": round(zip_size / (1024 * 1024), 2),
        "file_count": len(files_manifest),
        "sha256": zip_sha,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建轻量业务代码热更新补丁包")
    parser.add_argument("--dist", default=str(ROOT / "dist" / "AIVideoStudio"))
    parser.add_argument("--out", default=str(ROOT / "dist" / "installer"))
    parser.add_argument("--version", help="版本号（默认从 VERSION 读取）")
    args = parser.parse_args(argv)

    version = (args.version or (ROOT / "VERSION").read_text(encoding="utf-8").strip())
    info = build_patch(Path(args.dist), Path(args.out), version)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
