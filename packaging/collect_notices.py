# -*- coding: utf-8 -*-
"""自动化第三方许可清单与 GPL 二进制自检。

用途：在发布机器上扫描当前 Python 环境与 PyInstaller 输出目录，收集各发行包
自带的 ``LICENSE`` / ``ThirdPartyNotices.txt`` / ``LICENSE-3RD-PARTY.txt`` /
``LICENSE_GEOS`` / NVIDIA EULA 等文本，生成随安装包分发的
``THIRD_PARTY_BUNDLE/``，并输出机器可读的 ``compliance_report.json``。

同时识别会被保留并随包分发的强 copyleft 二进制：

- PyAV 的 ``libx264*`` / ``libx265*``（GPL-2.0）；
- 带 ``--enable-gpl`` 构建配置的 ffmpeg/ffprobe/FFmpeg 库。

这些二进制是运行期需要、**默认保留**的。保留它们时，发布包必须同时携带
完整 GPL-3.0 / GPL-2.0 / LGPL-2.1 / LGPL-3.0 文本和 SOURCE_OFFER.md；
``packaging/licenses/`` 会由本脚本复制进 ``THIRD_PARTY_BUNDLE/licenses/``。
``--strict`` 不再仅因发现 GPL 二进制就阻断，而是在缺少上述许可文本、
缺少 SOURCE_OFFER.md，或 offer 仍含 commit/tag 占位符/无效仓库地址时
以退出码 2 阻断发布。

构建内部仍保留真实扫描路径用于校验；写入 ``THIRD_PARTY_BUNDLE/`` 的
``MANIFEST.json`` / ``compliance_report.json`` 是公开序列化：只保留通用来源
类别、版本、``bundled_path``、SHA-256、许可与门禁结论，不写入本机绝对路径。

脚本只读取本地文件；``--probe-ffmpeg`` 才会执行 ffmpeg ``-version``，默认只做
字节扫描，不启动外部程序。非 strict 模式始终生成报告并以 0 退出，便于打包
流水线先留证。
"""
import argparse
import datetime
import hashlib
import importlib.metadata as metadata
import json
import os
import platform
import re
import shutil
import subprocess
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import compliance_filters as cf
import source_offer

BUNDLE_DIRNAME = "THIRD_PARTY_BUNDLE"
REPORT_NAME = "compliance_report.json"
MANIFEST_NAME = "MANIFEST.json"
SOURCE_OFFER_NAME = source_offer.SOURCE_OFFER_NAME
LICENSE_SUBDIR = source_offer.LICENSE_SUBDIR
LICENSE_SOURCE_DIR = os.path.join(_HERE, LICENSE_SUBDIR)
SCHEMA_VERSION = 1
MAX_TEXT_SCAN_BYTES = 512 * 1024 * 1024
MAX_LICENSE_READ_BYTES = 4 * 1024 * 1024

# 依赖包里的许可文件命名：LICENSE、LICENSE.txt、LICENSE_GEOS、
# LICENSE-3RD-PARTY.txt、ThirdPartyNotices.txt、License.txt、EULA、NOTICE、
# COPYING.LESSER、GPL-3.0-or-later.txt、LGPL-2.1.txt 等。只匹配“许可/声明”
# 文件，不把普通 README 全量拷入。
LICENSE_NAME_RE = re.compile(
    r"^(?:licen[cs]e|copying|notice|thirdpartynotices|eula|gpl|lgpl)"
    r"(?:[-_.][A-Za-z0-9][A-Za-z0-9._-]*)?"
    r"(?:\.(?:txt|md|rst|html?))?$",
    re.IGNORECASE,
)

# ffmpeg 家族：仅这些名字才做 --enable-gpl 字节扫描。
_FFMPEG_LIKE = ("ffmpeg", "ffprobe", "avcodec", "avformat", "avutil")
_SKIP_DIRS = {".git", "__pycache__", ".mypy_cache", ".pytest_cache",
              "node_modules", ".venv", "venv"}


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_license_filename(name):
    """文件名是否属于应收集的许可/第三方声明文本。"""
    return bool(LICENSE_NAME_RE.match(os.path.basename(os.fspath(name))))


def _iter_license_candidates(paths):
    """产出 likely license 文本路径；用于 GPL/LGPL 内容检查。"""
    for root in paths or []:
        if not root:
            continue
        root = os.path.abspath(os.fspath(root))
        if os.path.isfile(root):
            if is_license_filename(root):
                yield root
            continue
        if not os.path.isdir(root):
            continue
        for current, dirnames, filenames in os.walk(root):
            dirnames[:] = [name for name in dirnames
                           if name.lower() not in _SKIP_DIRS]
            for filename in filenames:
                if is_license_filename(filename):
                    yield os.path.join(current, filename)


def _read_license_text(path):
    try:
        with open(path, "rb") as file:
            data = file.read(MAX_LICENSE_READ_BYTES)
    except OSError:
        return ""
    text = data.decode("utf-8", "ignore")
    return re.sub(r"\s+", " ", text).lower()


def find_license_texts(paths, required=None):
    """在目录中查找完整的 GPL/LGPL 文本，返回 found/missing 详情。

    判定依据是许可正文中的版本行，而不是文件名，避免把空白文件或仅有
    标题的说明误当成完整许可。
    """
    required_ids = list(required or source_offer.LICENSE_TEXTS)
    found, searched = {}, []
    for path in _iter_license_candidates(paths):
        searched.append(path)
        text = _read_license_text(path)
        if not text:
            continue
        for license_id in required_ids:
            if license_id in found:
                continue
            markers = source_offer.LICENSE_MARKERS[license_id]
            if all(marker in text for marker in markers):
                found[license_id] = path
    return {
        "required": required_ids,
        "found": found,
        "missing": [item for item in required_ids if item not in found],
        "searched": searched,
    }


def seed_license_texts(bundle_root, source_dir=None):
    """把 packaging/licenses/ 下的 canonical GPL/LGPL 全文复制进许可包。

    这些文本是完整 GNU 许可正文，不是伪造或摘要；复制后由 strict 检查
    再次校验内容，避免空文件/占位文本混入发布包。
    """
    source_dir = os.path.abspath(source_dir or LICENSE_SOURCE_DIR)
    target_dir = os.path.join(os.path.abspath(bundle_root), LICENSE_SUBDIR)
    records = []
    for license_id, filename in source_offer.LICENSE_TEXTS.items():
        source = os.path.join(source_dir, filename)
        if not os.path.isfile(source):
            continue
        os.makedirs(target_dir, exist_ok=True)
        target = os.path.join(target_dir, filename)
        shutil.copy2(source, target)
        records.append({
            "license": license_id,
            "filename": filename,
            "source": os.path.join("packaging", LICENSE_SUBDIR,
                                   filename).replace("\\", "/"),
            "dest": os.path.relpath(target, bundle_root).replace("\\", "/"),
            "bytes": os.path.getsize(target),
            "sha256": _sha256(target),
        })
    return records


def find_source_offer(paths, explicit=None):
    """按显式路径、目录根、docs/ 的顺序查找 SOURCE_OFFER.md。"""
    if explicit:
        candidate = os.path.abspath(os.fspath(explicit))
        return candidate if os.path.isfile(candidate) else ""
    for root in paths or []:
        if not root:
            continue
        root = os.path.abspath(os.fspath(root))
        if os.path.isfile(root):
            if os.path.basename(root).lower() == SOURCE_OFFER_NAME.lower():
                return root
            continue
        for candidate in (os.path.join(root, SOURCE_OFFER_NAME),
                          os.path.join(root, "docs", SOURCE_OFFER_NAME)):
            if os.path.isfile(candidate):
                return candidate
    return ""


def stage_source_offer(bundle_root, explicit=None):
    """把发布者已生成的 offer 复制进许可包；不存在时返回空字符串。"""
    candidates = []
    if explicit:
        candidates.append(explicit)
    candidates.extend([
        os.path.join(ROOT, SOURCE_OFFER_NAME),
        os.path.join(_HERE, SOURCE_OFFER_NAME),
    ])
    source = next((path for path in candidates
                   if path and os.path.isfile(path)), "")
    if not source:
        return ""
    target = os.path.join(os.path.abspath(bundle_root), SOURCE_OFFER_NAME)
    if os.path.normcase(os.path.abspath(source)) != os.path.normcase(target):
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(source, target)
    return target


def verify_source_compliance(findings, paths, explicit_offer=None):
    """检查保留 GPL 二进制时许可文本与 SOURCE_OFFER 是否齐全。

    仅当发现 GPL 二进制（ffmpeg --enable-gpl / libx264 / libx265）时要求
    GPL-2.0、GPL-3.0、LGPL-2.1、LGPL-3.0 全文和已填好真实 commit/tag 的
    SOURCE_OFFER；没有 GPL 二进制时不做额外要求。
    """
    required = bool(findings)
    license_result = find_license_texts(paths) if required else {
        "required": list(source_offer.LICENSE_TEXTS), "found": {},
        "missing": [], "searched": []}
    offer_path = find_source_offer(paths, explicit=explicit_offer) \
        if required else ""
    errors = []
    if required:
        if license_result["missing"]:
            errors.append("缺少 GPL/LGPL 许可全文：%s"
                          % ", ".join(license_result["missing"]))
        if not offer_path:
            errors.append("缺少 %s（GPL/LGPL 源码获取说明）" % SOURCE_OFFER_NAME)
        else:
            try:
                with open(offer_path, encoding="utf-8") as file:
                    offer_text = file.read()
            except OSError as exc:
                errors.append("无法读取 %s：%s" % (SOURCE_OFFER_NAME, exc))
            else:
                errors.extend(source_offer.validate_offer_text(
                    offer_text, require_filled=True))
    return {
        "required": required,
        "ok": not errors,
        "offer_path": offer_path,
        "license_texts": license_result["found"],
        "missing_license_texts": license_result["missing"],
        "checked_paths": [os.path.abspath(os.fspath(path))
                          for path in paths or [] if path],
        "errors": errors,
    }


def _metadata_field(meta, name):
    if meta is None:
        return ""
    try:
        value = meta.get(name)
    except Exception:
        return ""
    return str(value or "")


def distribution_info(dist):
    """返回 (展示名, 版本, 许可证表达式)，兼容 importlib.metadata 与测试假对象。"""
    meta = getattr(dist, "metadata", None)
    name = (_metadata_field(meta, "Name")
            or str(getattr(dist, "name", "") or "unknown"))
    version = (str(getattr(dist, "version", "") or "")
               or _metadata_field(meta, "Version") or "unknown")
    license_expr = (_metadata_field(meta, "License-Expression")
                    or _metadata_field(meta, "License"))
    return name, version, license_expr


def _normalized_name(name):
    return re.sub(r"[-_.]+", "-", str(name)).strip("-").lower() or "unknown"


def _safe_component(value):
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value)).strip("._")
    return cleaned or "unknown"


def _license_dest_rel(entry, package_dir):
    """保留 dist-info 内的相对层级（licenses/LICENSE 等），并阻断路径穿越。"""
    parts = list(getattr(entry, "parts", None) or
                 re.split(r"[\\/]+", os.fspath(entry)))
    parts = [part for part in parts if part not in ("", ".", "..")]
    if parts and re.match(r"^[A-Za-z]:$", parts[0]):
        parts = parts[1:]
    if parts and re.search(r"\.(?:dist|egg)-info$", parts[0], re.IGNORECASE):
        parts = parts[1:]
    if not parts:
        parts = [os.path.basename(os.fspath(entry))]
    return os.path.join(package_dir, *parts)


def iter_license_files(dist):
    """遍历一个发行包实际存在且命中的许可文件，产出 (entry, 绝对路径)。"""
    seen = set()
    for entry in getattr(dist, "files", None) or []:
        if not is_license_filename(entry):
            continue
        try:
            located = dist.locate_file(entry)
        except Exception:
            continue
        path = os.path.abspath(os.fspath(located))
        key = os.path.normcase(path)
        if key in seen or not os.path.isfile(path):
            continue
        seen.add(key)
        yield entry, path


def collect_distribution_licenses(dist, bundle_root):
    """复制单个发行包的许可文本，返回可写入报告的记录。"""
    name, version, license_expr = distribution_info(dist)
    package_dir = f"{_normalized_name(name)}-{_safe_component(version)}"
    records = []
    used = set()
    for entry, source in iter_license_files(dist):
        dest_rel = _license_dest_rel(entry, package_dir)
        candidate = os.path.join(bundle_root, dest_rel)
        if candidate in used:
            stem, ext = os.path.splitext(candidate)
            index = 2
            while candidate in used:
                candidate = f"{stem}-{index}{ext}"
                index += 1
        used.add(candidate)
        os.makedirs(os.path.dirname(candidate), exist_ok=True)
        shutil.copy2(source, candidate)
        records.append({
            "source": "python-environment",
            "dest": os.path.relpath(candidate, bundle_root).replace("\\", "/"),
            "bytes": os.path.getsize(candidate),
            "sha256": _sha256(candidate),
        })
    return {
        "name": name,
        "version": version,
        "license": license_expr,
        "package_dir": package_dir,
        "files": records,
        "missing": not records,
    }


_WINDOWS_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:[A-Za-z]:[\\/]|\\\\)[^\s\"'()<>|,;]+")
_POSIX_PATH_RE = re.compile(
    r"(?<![\w:/])/(?:home|Users|root|mnt|tmp|opt|usr|var)/"
    r"[^\s\"'()<>|,;]+")


def _portable_name(path):
    """把本机路径压成末级名称，避免公开元数据泄露构建机目录。"""
    parts = [part for part in re.split(r"[\\/]+", str(path).strip()) if part]
    return parts[-1] if parts else "local-path"


def _redact_local_paths(text):
    """兜底清洗自由文本中的绝对路径；只保留末级文件名。"""
    value = _WINDOWS_PATH_RE.sub(
        lambda match: _portable_name(match.group(0)), str(text))
    return _POSIX_PATH_RE.sub(
        lambda match: _portable_name(match.group(0)), value)


def _public_package(package):
    """单个发行包的公开记录：来源类别、版本、许可与文件摘要。"""
    package = package or {}
    files = [{
        "source": "python-environment",
        "dest": os.fspath(item.get("dest") or ""),
        "bytes": int(item.get("bytes") or 0),
        "sha256": str(item.get("sha256") or ""),
    } for item in package.get("files") or []]
    return {
        "name": str(package.get("name") or "unknown"),
        "version": str(package.get("version") or "unknown"),
        "license": str(package.get("license") or ""),
        "package_dir": os.fspath(package.get("package_dir") or ""),
        "files": files,
        "missing": bool(package.get("missing")),
    }


def _public_finding(finding):
    """GPL 二进制发现项：保留类别/来源/末级名称，去掉扫描绝对路径。"""
    source = finding or {}
    result = {}
    for key, value in source.items():
        if key in ("path", "source_path", "absolute_path", "bundle_root"):
            continue
        result[key] = _redact_local_paths(value) if isinstance(value, str) \
            else value
    path = str(source.get("path") or "")
    if path:
        result["bundled_path"] = _portable_name(path)
    return result


def _public_source_compliance(compliance):
    """GPL/LGPL 材料检查结果的公开视图，不包含本机路径。"""
    compliance = compliance or {}
    texts = compliance.get("license_texts") or {}
    return {
        "required": bool(compliance.get("required")),
        "ok": bool(compliance.get("ok")),
        "offer_path": SOURCE_OFFER_NAME if compliance.get("offer_path") else "",
        "license_texts": {key: _portable_name(value)
                          for key, value in texts.items()},
        "missing_license_texts": list(
            compliance.get("missing_license_texts") or []),
        "errors": [_redact_local_paths(str(error))
                   for error in compliance.get("errors") or []],
    }


def public_compliance_report(report):
    """把内部合规报告转成可随包分发的公开报告。

    门禁结论（``gpl_ok`` / ``dist_ok`` / ``source_offer``）保留，--strict
    仍按内部报告判定；本机目录、扫描根与二进制绝对路径不进入公开 JSON。
    """
    report = report or {}
    check = report.get("gpl_check") or {}
    return {
        "schema_version": report.get("schema_version"),
        "generated_at": report.get("generated_at"),
        "tool": report.get("tool"),
        "python": report.get("python"),
        "platform": report.get("platform"),
        "cpu_only": bool(report.get("cpu_only")),
        "package_count": int(report.get("package_count") or 0),
        "license_file_count": int(report.get("license_file_count") or 0),
        "missing_license": [
            {"name": item.get("name"), "version": item.get("version")}
            for item in report.get("missing_license") or []],
        "gpl_ok": bool(report.get("gpl_ok")),
        "gpl_binaries_present": bool(report.get("gpl_binaries_present")),
        "gpl_check": {
            "ok": bool(check.get("ok")),
            "dist_ok": bool(check.get("dist_ok")),
            "binaries_present": bool(check.get("binaries_present")),
            "dist_binaries_present": bool(check.get("dist_binaries_present")),
            "findings": [_public_finding(item)
                         for item in check.get("findings") or []],
            "source_offer": _public_source_compliance(
                check.get("source_offer")),
            "dist_source_offer": _public_source_compliance(
                check.get("dist_source_offer")),
        },
        "packages": [_public_package(item)
                     for item in report.get("packages") or []],
    }


def collect_environment_licenses(bundle_root, distributions=None):
    """扫描当前环境（或注入的发行包列表），生成 bundle 与清单。

    返回 ``(packages, missing)``；缺许可文件的包不会被伪造，只记入 missing，
    由发布人员按 THIRD_PARTY_NOTICES.md 手工补齐。
    """
    os.makedirs(bundle_root, exist_ok=True)
    dists = list(distributions if distributions is not None
                 else metadata.distributions())
    packages, missing, seen = [], [], set()
    for dist in sorted(dists, key=lambda item: _normalized_name(
            distribution_info(item)[0])):
        name, version, _license = distribution_info(dist)
        key = (_normalized_name(name), str(version))
        if key in seen:
            continue
        seen.add(key)
        record = collect_distribution_licenses(dist, bundle_root)
        packages.append(record)
        if record["missing"]:
            missing.append({"name": name, "version": version})
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": _now(),
        "package_count": len(packages),
        "missing_license": missing,
        "packages": [_public_package(package) for package in packages],
    }
    _write_json(os.path.join(bundle_root, MANIFEST_NAME), manifest)
    return packages, missing


def _contains_bytes(path, needle, max_bytes=MAX_TEXT_SCAN_BYTES):
    """分块搜索二进制中的构建配置字符串，避免整文件读入内存。"""
    tail_len = max(0, len(needle) - 1)
    carry = b""
    total = 0
    with open(path, "rb") as file:
        while total < max_bytes:
            chunk = file.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            combined = carry + chunk
            if needle in combined:
                return True
            carry = combined[-tail_len:] if tail_len else b""
    return False


def _probe_ffmpeg(path):
    """执行 ``ffmpeg -version`` 作为字节扫描的兜底；失败返回空字符串。"""
    try:
        completed = subprocess.run(
            [path, "-version"], capture_output=True, timeout=10,
            check=False,
        )
    except Exception:
        return ""
    output = (completed.stdout or b"") + (completed.stderr or b"")
    return output.decode("utf-8", "ignore")


def inspect_binary(path, probe_ffmpeg=False):
    """检查单个候选二进制；命中 GPL 时返回 finding，否则返回 None。"""
    name = os.path.basename(os.fspath(path)).lower()
    if cf.is_gpl_encoder_artifact(path):
        return {
            "kind": "gpl-encoder",
            "reason": "PyAV/FFmpeg 捆绑的 x264/x265 编码器（GPL-2.0）",
        }
    if not name.startswith(_FFMPEG_LIKE):
        return None
    try:
        if _contains_bytes(path, b"--enable-gpl"):
            return {
                "kind": "ffmpeg-gpl",
                "reason": "二进制包含 --enable-gpl 构建配置（GPL 构建）",
            }
    except OSError:
        return None
    if probe_ffmpeg:
        output = _probe_ffmpeg(path)
        if "--enable-gpl" in output:
            return {
                "kind": "ffmpeg-gpl",
                "reason": "ffmpeg -version 报告 --enable-gpl（GPL 构建）",
            }
    return None


def _append_finding(findings, seen, path, source, probe_ffmpeg=False):
    key = os.path.normcase(os.path.abspath(path))
    if key in seen or not os.path.isfile(path):
        return
    finding = inspect_binary(path, probe_ffmpeg=probe_ffmpeg)
    if finding is None:
        return
    seen.add(key)
    finding.update({"path": os.path.abspath(path), "source": source})
    findings.append(finding)


def scan_gpl_artifacts(roots, probe_ffmpeg=False):
    """递归扫描目录/文件列表中的候选 GPL 二进制，返回 findings。"""
    if isinstance(roots, (str, bytes, os.PathLike)):
        roots = [roots]
    findings, seen = [], set()
    for root in roots or []:
        root = os.path.abspath(os.fspath(root))
        if os.path.isfile(root):
            _append_finding(findings, seen, root, "dist", probe_ffmpeg)
            continue
        if not os.path.isdir(root):
            continue
        for current, dirnames, filenames in os.walk(root):
            dirnames[:] = [name for name in dirnames
                           if name.lower() not in _SKIP_DIRS]
            for filename in filenames:
                lower = filename.lower()
                if not (cf.is_gpl_encoder_artifact(filename)
                        or lower.startswith(_FFMPEG_LIKE)):
                    continue
                _append_finding(findings, seen, os.path.join(current, filename),
                                "dist", probe_ffmpeg)
    return sorted(findings, key=lambda item: item["path"].lower())


def scan_environment_gpl(probe_ffmpeg=False, distributions=None):
    """扫描已安装发行包的二进制清单以及 PATH 上的 ffmpeg/ffprobe。"""
    findings, seen = [], set()
    dists = list(distributions if distributions is not None
                 else metadata.distributions())
    for dist in dists:
        name, _version, _license = distribution_info(dist)
        for entry in getattr(dist, "files", None) or []:
            lower = os.path.basename(os.fspath(entry)).lower()
            if not (cf.is_gpl_encoder_artifact(entry)
                    or lower.startswith(_FFMPEG_LIKE)):
                continue
            try:
                path = os.path.abspath(os.fspath(dist.locate_file(entry)))
            except Exception:
                continue
            _append_finding(findings, seen, path, f"python-env:{name}",
                            probe_ffmpeg)
    for binary in ("ffmpeg", "ffprobe"):
        path = shutil.which(binary)
        if path:
            _append_finding(findings, seen, path, "PATH", probe_ffmpeg)
    return sorted(findings, key=lambda item: item["path"].lower())


def _write_json(path, payload):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return path


def build_report(bundle_root, packages, findings, cpu_only,
                 checked_environment=False, checked_roots=None,
                 source_compliance=None, dist_source_compliance=None):
    """构造稳定的合规自检 JSON 结构。

    ``gpl_ok`` 表示 GPL 二进制是否已按 GPL/LGPL 要求附带许可全文与
    SOURCE_OFFER；没有 GPL 二进制时同样为 True。是否真的存在 GPL
    二进制由 ``gpl_binaries_present`` 单独记录。
    """
    findings = list(findings or [])
    dist_findings = [item for item in findings
                     if str(item.get("source", "")) == "dist"]
    environment_findings = [item for item in findings
                            if str(item.get("source", "")) != "dist"]
    source_compliance = source_compliance or {
        "required": False, "ok": True, "offer_path": "",
        "license_texts": {}, "missing_license_texts": [],
        "checked_paths": [], "errors": []}
    dist_source_compliance = dist_source_compliance or source_compliance
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": _now(),
        "tool": "packaging/collect_notices.py",
        "python": platform.python_version(),
        "platform": platform.platform(),
        "cpu_only": bool(cpu_only),
        "bundle_root": os.path.abspath(bundle_root),
        "package_count": len(packages),
        "license_file_count": sum(len(pkg.get("files") or [])
                                  for pkg in packages),
        "missing_license": [{"name": pkg.get("name"),
                             "version": pkg.get("version")}
                            for pkg in packages if pkg.get("missing")],
        "gpl_ok": source_compliance["ok"],
        "gpl_binaries_present": bool(findings),
        "gpl_check": {
            "ok": source_compliance["ok"],
            "dist_ok": dist_source_compliance["ok"],
            "binaries_present": bool(findings),
            "dist_binaries_present": bool(dist_findings),
            "checked_environment": bool(checked_environment),
            "checked_roots": [os.path.abspath(path)
                              for path in (checked_roots or [])],
            "dist_findings": dist_findings,
            "environment_findings": environment_findings,
            "findings": findings,
            "source_offer": source_compliance,
            "dist_source_offer": dist_source_compliance,
        },
        "packages": packages,
    }


def collect(out_dir=None, dist_dir=None, report_path=None, scan_paths=None,
            include_environment=True, probe_ffmpeg=False, cpu_only=None,
            distributions=None, seed_licenses=True, source_offer_path=None):
    """执行完整收集并返回报告；报告默认落在 bundle 目录内。

    ``seed_licenses=True`` 时把 packaging/licenses/ 的 GPL/LGPL 全文
    复制进 ``THIRD_PARTY_BUNDLE/licenses/``；``source_offer_path`` 可指定
    发布者已生成的 SOURCE_OFFER.md，否则自动查找仓库根目录与 packaging/，
    并复制进许可包。
    """
    bundle_root = os.path.abspath(out_dir or os.path.join(ROOT, BUNDLE_DIRNAME))
    os.makedirs(bundle_root, exist_ok=True)
    if seed_licenses:
        seed_license_texts(bundle_root)
    if source_offer_path is not None:
        stage_source_offer(bundle_root, explicit=source_offer_path)
    else:
        stage_source_offer(bundle_root)

    packages = []
    if include_environment:
        packages, _missing = collect_environment_licenses(
            bundle_root, distributions=distributions)

    findings = []
    if include_environment:
        findings.extend(scan_environment_gpl(
            probe_ffmpeg=probe_ffmpeg, distributions=distributions))
    roots = [path for path in (scan_paths or []) if path]
    if dist_dir:
        roots.append(dist_dir)
    for root in roots:
        findings.extend(scan_gpl_artifacts(root, probe_ffmpeg=probe_ffmpeg))
    deduped, seen = [], set()
    for finding in findings:
        key = os.path.normcase(os.path.abspath(finding["path"]))
        if key not in seen:
            seen.add(key)
            deduped.append(finding)

    compliance_paths = [bundle_root] + roots
    source_compliance = verify_source_compliance(
        deduped, compliance_paths, explicit_offer=source_offer_path)
    dist_findings = [item for item in deduped
                     if str(item.get("source", "")) == "dist"]
    dist_source_compliance = (
        verify_source_compliance(
            dist_findings, compliance_paths, explicit_offer=source_offer_path)
        if dist_dir else source_compliance)

    report = build_report(
        bundle_root, packages, deduped,
        cpu_only=cf.cpu_only_enabled(cpu_only),
        checked_environment=include_environment,
        checked_roots=roots,
        source_compliance=source_compliance,
        dist_source_compliance=dist_source_compliance,
    )
    target = report_path or os.path.join(bundle_root, REPORT_NAME)
    _write_json(target, public_compliance_report(report))
    report["report_path"] = os.path.abspath(target)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="收集第三方许可并自检 GPL 二进制（离线）")
    parser.add_argument("--dist", help="PyInstaller 输出目录（dist/AIVideoStudio）")
    parser.add_argument("--scan", action="append", default=[],
                        help="额外扫描目录，可重复")
    parser.add_argument("--out", default=os.path.join(ROOT, BUNDLE_DIRNAME),
                        help=f"许可文本输出目录（默认 {BUNDLE_DIRNAME}/）")
    parser.add_argument("--report", help="报告 JSON 路径（默认在 --out 内）")
    parser.add_argument("--no-env", action="store_true",
                        help="不扫描当前 Python 环境（离线测试/仅检查 dist）")
    parser.add_argument("--probe-ffmpeg", action="store_true",
                        help="字节扫描未命中时执行 ffmpeg -version 兜底")
    parser.add_argument("--cpu-only", action="store_true",
                        help="按 CPU-only 变体记录报告")
    parser.add_argument("--no-seed-licenses", action="store_true",
                        help="不把 packaging/licenses/ 的 GPL/LGPL 全文复制进许可包"
                             "（用于验证缺失许可会被阻断）")
    parser.add_argument("--source-offer",
                        help="已生成的 SOURCE_OFFER.md 路径；默认自动查找")
    parser.add_argument("--strict", action="store_true",
                        help="保留 GPL 二进制却没有 GPL/LGPL 全文或有效 "
                             "SOURCE_OFFER 时以退出码 2 阻断发布；"
                             "指定 --dist 时只阻断输出目录内的违规")
    args = parser.parse_args(argv)

    try:
        report = collect(
            out_dir=args.out,
            dist_dir=args.dist,
            report_path=args.report,
            scan_paths=args.scan,
            include_environment=not args.no_env,
            probe_ffmpeg=args.probe_ffmpeg,
            cpu_only=True if args.cpu_only else None,
            seed_licenses=not args.no_seed_licenses,
            source_offer_path=args.source_offer,
        )
    except Exception as exc:
        print(f"合规清单生成失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(f"许可包：{report['package_count']} 个，"
          f"许可文本：{report['license_file_count']} 份")
    print(f"报告：{report['report_path']}")
    compliance = report["gpl_check"]["source_offer"]
    if not report["gpl_binaries_present"]:
        print("GPL 二进制自检：未发现 libx264/libx265 或 --enable-gpl ffmpeg")
    elif compliance["ok"]:
        print("GPL 二进制自检：通过（已附 GPL/LGPL 全文与有效的 SOURCE_OFFER）")
        print(f"  SOURCE_OFFER：{compliance['offer_path']}")
    else:
        print(f"GPL 二进制自检：发现 {len(report['gpl_check']['findings'])} 个"
              " GPL 二进制，但合规材料不完整", file=sys.stderr)
        for finding in report["gpl_check"]["findings"]:
            print(f"  - {finding['kind']}: {finding['path']}", file=sys.stderr)
        for error in compliance["errors"]:
            print(f"  - {error}", file=sys.stderr)
    if args.strict:
        # 指定 --dist 时只把“真的打进了输出目录”的 GPL 二进制及其合规材料
        # 作为发布阻断项；构建环境里的 PyAV wheel / PATH ffmpeg 仍写进报告。
        blockers = (not report["gpl_check"]["dist_ok"] if args.dist
                    else not report["gpl_check"]["ok"])
        if blockers:
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
