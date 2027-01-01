# -*- coding: utf-8 -*-
"""单一版本号真源工具：校验全仓版本一致性，或一键把所有版本引用同步到新版本。

用法（仓库根目录）：
    python scripts/bump_version.py --check          # 校验所有文件与 VERSION 一致
    python scripts/bump_version.py 2.1.4            # 一键升版到 2.1.4
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = ROOT / "VERSION"
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")


def _tuple_str(version: str) -> str:
    major, minor, patch = version.split(".")
    return f"({major}, {minor}, {patch}, 0)"


# (相对路径, (正则匹配, 替换模板，支持 {v} 与 {tuple}))
TARGETS: list[tuple[str, list[tuple[str, str]]]] = [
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
    ("extension/manifest.json", [
        (r'("version"\s*:\s*")\d+\.\d+\.\d+(")', r"\g<1>{v}\g<2>"),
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
    ("extension/PRIVACY_POLICY.md", [
        (r"^(\*\*版本\*\*：)\d+\.\d+\.\d+", r"\g<1>{v}"),
    ]),
    ("README.md", [
        (r"^(\|\s*当前版本\s*\|\s*)\d+\.\d+\.\d+(\s*\|)", r"\g<1>{v}\g<2>"),
        (r"(--version\s+)\d+\.\d+\.\d+", r"\g<1>{v}"),
    ]),
    ("tests/test_commercial_api.py", [
        (r'(self\.assertEqual\(main\.APP_VERSION,\s*")\d+\.\d+\.\d+("\))', r"\g<1>{v}\g<2>"),
        (r'(self\.assertEqual\(headers\["x-app-version"\],\s*")\d+\.\d+\.\d+("\))', r"\g<1>{v}\g<2>"),
        (r'(self\.assertEqual\(json\.loads\(body\)\["version"\],\s*")\d+\.\d+\.\d+("\))', r"\g<1>{v}\g<2>"),
    ]),
    ("tests/test_extension.py", [
        (r'(self\.assertEqual\(manifest\["version"\],\s*")\d+\.\d+\.\d+("\))', r"\g<1>{v}\g<2>"),
    ]),
    ("tests/test_packaging_assets.py", [
        (r'("FileVersion",\s*"ProductVersion",\s*")\d+\.\d+\.\d+(",)', r"\g<1>{v}\g<2>"),
        (r'(self\.assertIn\("filevers=)\(\d+,\s*\d+,\s*\d+,\s*\d+\)(",\s*version_text\))', r"\g<1>{tuple}\g<2>"),
        (r"""(self\.assertIn\('MyAppVersion ")\d+\.\d+\.\d+("',\s*text\))""", r"\g<1>{v}\g<2>"),
    ]),
]


def read_version() -> str:
    if not VERSION_FILE.is_file():
        raise RuntimeError(f"缺少版本号真源文件：{VERSION_FILE}")
    ver = VERSION_FILE.read_text(encoding="utf-8").strip()
    if not SEMVER_RE.match(ver):
        raise RuntimeError(f"VERSION 文件格式非法（期望 X.Y.Z）：{ver!r}")
    return ver


def apply_version(target_version: str, check_only: bool = False) -> list[str]:
    if not SEMVER_RE.match(target_version):
        raise ValueError(f"非法版本号（期望 X.Y.Z）：{target_version!r}")
    t_str = _tuple_str(target_version)
    mismatches: list[str] = []

    if not check_only:
        VERSION_FILE.write_text(target_version + "\n", encoding="utf-8", newline="\n")

    for rel, rules in TARGETS:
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
    parser = argparse.ArgumentParser(description="全仓单一版本号校验与一键升版工具")
    parser.add_argument("version", nargs="?", help="目标版本号（如 2.1.4）；省略且带 --check 时仅校验")
    parser.add_argument("--check", action="store_true", help="校验全仓所有版本文件与 VERSION 一致")
    args = parser.parse_args(argv)

    if args.check:
        ver = args.version or read_version()
        issues = apply_version(ver, check_only=True)
        if issues:
            print(f"[FAIL] 版本号一致性校验失败（期望 {ver}）：", file=sys.stderr)
            for item in issues:
                print(f"  - {item}", file=sys.stderr)
            return 1
        print(f"[OK] 全仓 {len(TARGETS)} 个版本文件均与 VERSION ({ver}) 一致。")
        return 0

    if not args.version:
        print(read_version())
        return 0

    issues = apply_version(args.version, check_only=False)
    if issues:
        print("[WARN] 部分规则未匹配：", file=sys.stderr)
        for item in issues:
            print(f"  - {item}", file=sys.stderr)
        return 1
    print(f"[OK] 已将 VERSION 及 {len(TARGETS)} 个关联文件同步更新至 {args.version}。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
