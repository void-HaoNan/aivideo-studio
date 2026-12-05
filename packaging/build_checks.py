# -*- coding: utf-8 -*-
"""构建期发布资产校验：供 PyInstaller spec、发布门禁和测试共用。

这里的检查只读本地文件，不启动 PyInstaller / Inno Setup，也不联网。目标是在
生成安装包之前失败，而不是把缺失的合规材料带进发布物。
"""
import datetime
import importlib.util
import json
import os
import re
import sys

APP_NAME = "AIVideoStudio"
APP_VERSION = "2.0.1"
ICON_NAME = "start.ico"
VERSION_FILE_NAME = "version_info.txt"
BUNDLE_DIRNAME = "THIRD_PARTY_BUNDLE"
MANIFEST_NAME = "MANIFEST.json"
LOCK_NAME = "requirements.lock.txt"
LICENSE_SUBDIR = "licenses"
SOURCE_OFFER_NAME = "SOURCE_OFFER.md"
ENV_REQUIRE_SOURCE_OFFER = "AIVIDEO_REQUIRE_SOURCE_OFFER"
ENV_REQUIRE_PYSIDE6 = "AIVIDEO_REQUIRE_PYSIDE6"
_DISABLED_VALUES = frozenset(("0", "false", "no", "off"))

# 与 packaging/source_offer.py 的 LICENSE_TEXTS 保持一致；GPL/LGPL 全文必须
# 随包分发，缺任何一份都不能生成发布构建。
REQUIRED_LICENSES = (
    "GPL-3.0-or-later.txt",
    "GPL-2.0.txt",
    "LGPL-2.1.txt",
    "LGPL-3.0.txt",
)


def release_asset_paths(root):
    """返回发布构建依赖的关键本地文件；路径键稳定，便于测试与门禁复用。"""
    root = os.path.abspath(os.fspath(root))
    packaging = os.path.join(root, "packaging")
    return {
        "icon": os.path.join(packaging, "icons", ICON_NAME),
        "version_file": os.path.join(packaging, VERSION_FILE_NAME),
        "installer": os.path.join(packaging, "installer.iss"),
        "spec": os.path.join(packaging, "ai_video_studio.spec"),
        "license_notice": os.path.join(packaging, "LICENSE_NOTICE.txt"),
        "build_checks": os.path.join(packaging, "build_checks.py"),
        "release_gate": os.path.join(packaging, "release_gate.py"),
    }


def source_offer_path(root):
    return os.path.join(os.path.abspath(os.fspath(root)), "packaging",
                        SOURCE_OFFER_NAME)


def source_offer_required(env=None):
    """发布构建默认要求 SOURCE_OFFER；显式设为 0/false/no/off 才允许跳过。"""
    environ = os.environ if env is None else env
    value = str(environ.get(ENV_REQUIRE_SOURCE_OFFER, "")).strip().lower()
    return value not in _DISABLED_VALUES


def require_source_offer(root, env=None, stream=None):
    """返回可打包的 SOURCE_OFFER 路径；发布构建缺失或为空时抛 RuntimeError。

    普通开发构建可显式设置 ``AIVIDEO_REQUIRE_SOURCE_OFFER=0`` 跳过，但会在
    stderr 打印“非发布构建”警告，避免把无源码提供说明的包误当成发布物。
    """
    path = source_offer_path(root)
    if os.path.isfile(path) and os.path.getsize(path) > 0:
        return path
    if source_offer_required(env):
        raise RuntimeError(
            "缺少有效的 %s，发布构建终止：%s\n"
            "先运行 python packaging/make_source_offer.py --repo-url <公开仓库> "
            "--version <版本> --commit <commit> --tag <tag> 生成真实源码获取"
            "说明；脚本不会伪造仓库地址。\n"
            "仅本地非发布构建可显式设置 AIVIDEO_REQUIRE_SOURCE_OFFER=0 跳过。"
            % (SOURCE_OFFER_NAME, path))
    print("警告：非发布构建，未包含 %s（%s）。该产物不得对外发布。"
          % (SOURCE_OFFER_NAME, path), file=stream or sys.stderr)
    return ""


def pyside6_required(env=None):
    """发布构建默认要求 PySide6；显式设为 0/false/no/off 才允许跳过。"""
    environ = os.environ if env is None else env
    value = str(environ.get(ENV_REQUIRE_PYSIDE6, "")).strip().lower()
    return value not in _DISABLED_VALUES


def require_pyside6(env=None, find_spec=None, stream=None):
    """确认构建环境有 PySide6；发布构建缺失时抛 RuntimeError。

    首次设置向导 ``setup_wizard`` 依赖 PySide6。普通开发构建可显式设置
    ``AIVIDEO_REQUIRE_PYSIDE6=0`` 跳过，但会打印“非发布构建”警告。
    """
    if find_spec is None:
        find_spec = importlib.util.find_spec
    if find_spec("PySide6") is not None:
        return True
    if pyside6_required(env):
        raise RuntimeError(
            "缺少 PySide6，发布构建终止：首次设置向导 setup_wizard 需要 "
            "PySide6。\n"
            "在构建环境按 requirements.lock.txt 安装锁定版本后重试。\n"
            "仅本地非发布构建可显式设置 AIVIDEO_REQUIRE_PYSIDE6=0 跳过。")
    print("警告：非发布构建，未安装 PySide6；产物不含首次设置向导的 Qt "
          "运行库，不得对外发布。", file=stream or sys.stderr)
    return False


def normalize_package_name(name):
    """按 PEP 503 归一化发行包名，兼容 PySide6_Addons 与 PySide6-Addons。"""
    return re.sub(r"[-_.]+", "-", str(name)).strip("-").lower()


def default_lock_path(bundle_dir):
    """许可包默认与仓库根的 requirements.lock.txt 同级。"""
    root = os.path.dirname(os.path.abspath(os.fspath(bundle_dir)))
    return os.path.join(root, LOCK_NAME)


def lock_package_names(lock_path):
    """读取锁定文件中的发行包名（已归一化），忽略注释与选项行。"""
    names = []
    with open(lock_path, encoding="utf-8") as file:
        for line in file:
            line = line.split("#", 1)[0].strip()
            if "==" not in line:
                continue
            name = line.split("==", 1)[0].strip()
            name = name.split("[", 1)[0].strip()
            if name:
                names.append(normalize_package_name(name))
    return names


def manifest_snapshot_problems(manifest, lock_path):
    """校验 MANIFEST 快照覆盖锁文件全部发行包且不早于锁文件修改时间。"""
    problems = []
    if not isinstance(manifest, dict) or not os.path.isfile(lock_path):
        return problems
    lock_names = lock_package_names(lock_path)
    covered = set()
    for item in manifest.get("packages") or []:
        if isinstance(item, dict) and item.get("name"):
            covered.add(normalize_package_name(item["name"]))
    missing = [name for name in lock_names if name not in covered]
    if missing:
        problems.append(
            "MANIFEST.json 未覆盖 requirements.lock.txt 中的发行包：%s；"
            "先重新运行 python packaging/collect_notices.py 生成新快照"
            % ", ".join(missing))
    generated = manifest.get("generated_at")
    if not generated:
        problems.append(
            "MANIFEST.json 缺少 generated_at，无法确认合规快照新鲜度；"
            "先重新运行 python packaging/collect_notices.py")
        return problems
    try:
        generated_at = datetime.datetime.fromisoformat(
            str(generated).replace("Z", "+00:00"))
    except ValueError:
        problems.append(
            "MANIFEST.json generated_at 无法解析：%s；"
            "先重新运行 python packaging/collect_notices.py" % generated)
        return problems
    if generated_at.tzinfo is None:
        generated_at = generated_at.replace(tzinfo=datetime.timezone.utc)
    lock_mtime = datetime.datetime.fromtimestamp(
        os.path.getmtime(lock_path), datetime.timezone.utc)
    if generated_at < lock_mtime:
        problems.append(
            "MANIFEST.json 快照早于 requirements.lock.txt 的修改时间"
            "（%s < %s）；先重新运行 python packaging/collect_notices.py"
            % (generated_at.isoformat(), lock_mtime.isoformat()))
    return problems


def bundle_problems(bundle_dir, licenses=REQUIRED_LICENSES, lock_path=None):
    """检查 THIRD_PARTY_BUNDLE 是否存在且包含可发布的最小材料。

    同级存在 requirements.lock.txt 时，还要求 MANIFEST.json 覆盖锁文件中的
    全部发行包且生成时间不早于锁文件修改时间，避免旧合规快照混入发布包。
    """
    bundle_dir = os.path.abspath(os.fspath(bundle_dir))
    problems = []
    if not os.path.isdir(bundle_dir):
        return [f"缺少目录 {bundle_dir}"]
    with os.scandir(bundle_dir) as entries:
        if not any(entries):
            problems.append(f"目录为空 {bundle_dir}")
            return problems
    manifest = os.path.join(bundle_dir, MANIFEST_NAME)
    if not os.path.isfile(manifest):
        problems.append(f"缺少 {MANIFEST_NAME}")
    else:
        try:
            with open(manifest, encoding="utf-8") as file:
                payload = json.load(file)
        except (OSError, ValueError) as exc:
            problems.append(f"{MANIFEST_NAME} 无法解析：{exc}")
        else:
            if not isinstance(payload, dict):
                problems.append(f"{MANIFEST_NAME} 不是 JSON 对象")
            else:
                problems.extend(manifest_snapshot_problems(
                    payload, lock_path or default_lock_path(bundle_dir)))
    license_dir = os.path.join(bundle_dir, LICENSE_SUBDIR)
    for name in licenses:
        path = os.path.join(license_dir, name)
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            problems.append(f"缺少许可全文 {LICENSE_SUBDIR}/{name}")
    return problems


def require_third_party_bundle(bundle_dir, licenses=REQUIRED_LICENSES,
                               lock_path=None):
    """缺失或不完整时抛出 RuntimeError，阻止 PyInstaller/发布门禁继续。"""
    problems = bundle_problems(bundle_dir, licenses=licenses,
                               lock_path=lock_path)
    if problems:
        raise RuntimeError(
            "THIRD_PARTY_BUNDLE 缺失或不完整，构建终止：\n  - "
            + "\n  - ".join(problems)
            + "\n先运行 python packaging/collect_notices.py 生成合规材料。")
    return os.path.abspath(os.fspath(bundle_dir))
