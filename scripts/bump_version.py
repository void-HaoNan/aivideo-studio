# -*- coding: utf-8 -*-
"""版本号管理真源工具（桌面主体与浏览器插件独立版本，互不耦合）。

- 桌面主体真源：仓库根 `VERSION`
- 浏览器插件真源：`extension/manifest.json`（与 Microsoft Edge 官方商店线上版本保持一致）

用法（仓库根目录）：
    python scripts/bump_version.py --check             # 同时校验主体与插件两套版本号各自一致
    python scripts/bump_version.py 2.1.4               # 仅升桌面主体版本号（不动插件版本）
    python scripts/bump_version.py --extension 2.2.0   # 仅升浏览器插件版本号（准备提审商店时使用）
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
VERSION_FILE = ROOT / "VERSION"
EXT_MANIFEST = ROOT / "extension" / "manifest.json"
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")


def _tuple_str(version: str) -> str:
    major, minor, patch = version.split(".")
    return f"({major}, {minor}, {patch}, 0)"


APP_TARGETS: list[tuple[str, list[tuple[str, str]]]] = [
    ("app/main.py", [
        (r'^(APP_VERSION\s*=\s*")\d+\.\d+\.\d+(")', r"\g<1>{v}\g<2>"),
    ]),
    ("run_server.py", [
        (r'^(VERSION\s*=\s*")\d+\.\d+\.\d+(")', r"\g<1>{v}\g<2>"),
    ]),
    ("packaging/desktop_launcher.py", [
        (r'^(VERSION\s*=\s*")\d+\.\d+\.\d+(")', r"\g<1>{v}\g<2>"),
    ]),
    ("packaging/build_checks.py", [
        (r'^(APP_VERSION\s*=\s*")\d+\.\d+\.\d+(")', r"\g<1>{v}\g<2>"),
    ]),
    ("packaging/installer.iss", [
        (r'^(#define\s+MyAppVersion\s+")\d+\.\d+\.\d+(")', r"\g<1>{v}\g<2>"),
    ]),
    ("packaging/version_info.txt", [
        (r"(filevers=)\(\d+,\s*\d+,\s*\d+,\s*\d+\)", r"\g<1>{tuple}"),
        (r"(prodvers=)\(\d+,\s*\d+,\s*\d+,\s*\d+\)", r"\g<1>{tuple}"),
        (r"(StringStruct\('FileVersion',\s*')\d+\.\d+\.\d+('\))", r"\g<1>{v}\g<2>"),
        (r"(StringStruct\('ProductVersion',\s*')\d+\.\d+\.\d+('\))", r"\g<1>{v}\g<2>"),
    ]),
    ("PRIVACY.md", [
        (r"^(\*\*版本\*\*：)\d+\.\d+\.\d+", r"\g<1>{v}"),
    ]),
    ("packaging/PRIVACY_NOTICE.txt", [
        (r"(适用版本：Windows 桌面版 )\d+\.\d+\.\d+", r"\g<1>{v}"),
    ]),
    ("THIRD_PARTY_NOTICES.md", [
        (r"(\*\*项目\*\*：视频信息提取台（AIVideoStudio）)\d+\.\d+\.\d+", r"\g<1>{v}"),
    ]),
    ("README.md", [
        (r"^(\|\s*(?:当前版本|桌面端版本)\s*\|\s*)\d+\.\d+\.\d+(\s*\|)", r"\g<1>{v}\g<2>"),
        (r"(--version\s+)\d+\.\d+\.\d+", r"\g<1>{v}"),
    ]),
    ("tests/test_commercial_api.py", [
        (r'(self\.assertEqual\(main\.APP_VERSION,\s*")\d+\.\d+\.\d+("\))', r"\g<1>{v}\g<2>"),
        (r'(self\.assertEqual\(headers\["x-app-version"\],\s*")\d+\.\d+\.\d+("\))', r"\g<1>{v}\g<2>"),
        (r'(self\.assertEqual\(json\.loads\(body\)\["version"\],\s*")\d+\.\d+\.\d+("\))', r"\g<1>{v}\g<2>"),
    ]),
    ("tests/test_packaging_assets.py", [
        (r'("FileVersion",\s*"ProductVersion",\s*")\d+\.\d+\.\d+(",)', r"\g<1>{v}\g<2>"),
        (r'(self\.assertIn\("filevers=)\(\d+,\s*\d+,\s*\d+,\s*\d+\)(",\s*version_text\))', r"\g<1>{tuple}\g<2>"),
        (r"""(self\.assertIn\('MyAppVersion ")\d+\.\d+\.\d+("',\s*text\))""", r"\g<1>{v}\g<2>"),
    ]),
]

EXTENSION_TARGETS: list[tuple[str, list[tuple[str, str]]]] = [
    ("extension/manifest.json", [
        (r'("version"\s*:\s*")\d+\.\d+\.\d+(")', r"\g<1>{v}\g<2>"),
    ]),
    ("extension/PRIVACY_POLICY.md", [
        (r"^(\*\*版本\*\*：)\d+\.\d+\.\d+", r"\g<1>{v}"),
    ]),
    ("README.md", [
        (r"^(\|\s*官方插件版本\s*\|\s*)\d+\.\d+\.\d+", r"\g<1>{v}"),
    ]),
    ("tests/test_extension.py", [
        (r'(self\.assertEqual\(manifest\["version"\],\s*")\d+\.\d+\.\d+("\))', r"\g<1>{v}\g<2>"),
    ]),
]


def read_app_version() -> str:
    if not VERSION_FILE.is_file():
        raise RuntimeError(f"缺少桌面端版本号真源文件：{VERSION_FILE}")
    ver = VERSION_FILE.read_text(encoding="utf-8").strip()
    if not SEMVER_RE.match(ver):
        raise RuntimeError(f"VERSION 文件格式非法（期望 X.Y.Z）：{ver!r}")
    return ver


def read_extension_version() -> str:
    data = json.loads(EXT_MANIFEST.read_text(encoding="utf-8"))
    ver = str(data.get("version") or "").strip()
    if not SEMVER_RE.match(ver):
        raise RuntimeError(f"extension/manifest.json 版本号非法：{ver!r}")
    return ver


def _apply_targets(targets: list[tuple[str, list[tuple[str, str]]]],
                   target_version: str, check_only: bool = False) -> list[str]:
    if not SEMVER_RE.match(target_version):
        raise ValueError(f"非法版本号（期望 X.Y.Z）：{target_version!r}")
    t_str = _tuple_str(target_version)
    mismatches: list[str] = []
    for rel, rules in targets:
        path = ROOT / rel
        if not path.is_file():
            mismatches.append(f"{rel}（文件不存在）")
            continue
        original = path.read_text(encoding="utf-8")
        updated = original
        for pattern, repl_tpl in rules:
            repl = repl_tpl.format(v=target_version, tuple=t_str)
            new_text, count = re.subn(pattern, repl, updated, flags=re.M)
            if count == 0:
                mismatches.append(f"{rel}（未匹配规则：{pattern}）")
            updated = new_text
        if updated != original:
            if check_only:
                mismatches.append(f"{rel}（版本号与 {target_version} 不一致）")
            else:
                path.write_text(updated, encoding="utf-8", newline="\n")
    return mismatches


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="桌面主体与浏览器插件独立版本号校验/升版工具")
    parser.add_argument("version", nargs="?", help="目标版本号（如 2.1.4）；默认修改桌面端版本号")
    parser.add_argument("--extension", action="store_true",
                        help="仅修改/校验浏览器插件版本号（与桌面主体解耦）")
    parser.add_argument("--check", action="store_true", help="校验全仓桌面主体与插件版本一致性")
    args = parser.parse_args(argv)

    if args.check:
        app_ver = read_app_version()
        ext_ver = read_extension_version()
        issues = []
        if not args.extension:
            issues.extend(_apply_targets(APP_TARGETS, app_ver, check_only=True))
        issues.extend(_apply_targets(EXTENSION_TARGETS, ext_ver, check_only=True))
        if issues:
            print(f"[FAIL] 版本号一致性校验失败（桌面端={app_ver}，插件={ext_ver}）：", file=sys.stderr)
            for item in issues:
                print(f"  - {item}", file=sys.stderr)
            return 1
        print(f"[OK] 桌面端 {len(APP_TARGETS)} 处与 VERSION ({app_ver}) 一致；"
              f"插件 {len(EXTENSION_TARGETS)} 处与 manifest.json ({ext_ver}) 一致。")
        return 0

    if not args.version:
        print(f"app={read_app_version()} extension={read_extension_version()}")
        return 0

    if args.extension:
        issues = _apply_targets(EXTENSION_TARGETS, args.version, check_only=False)
        if issues:
            print("[WARN] 部分插件版本规则未匹配：", file=sys.stderr)
            for item in issues:
                print(f"  - {item}", file=sys.stderr)
            return 1
        print(f"[OK] 已将浏览器插件独立版本号同步更新至 {args.version}（未改动桌面主体版本）。")
        return 0

    VERSION_FILE.write_text(args.version + "\n", encoding="utf-8", newline="\n")
    issues = _apply_targets(APP_TARGETS, args.version, check_only=False)
    if issues:
        print("[WARN] 部分桌面端版本规则未匹配：", file=sys.stderr)
        for item in issues:
            print(f"  - {item}", file=sys.stderr)
        return 1
    print(f"[OK] 已将桌面主体 VERSION 及 {len(APP_TARGETS)} 个文件更新至 {args.version}（未改动插件版本）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
