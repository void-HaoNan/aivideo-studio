# -*- coding: utf-8 -*-
"""随包外部工具与 RapidOCR 资源的确定性收集。

构建时从**当前机器**定位 ffmpeg / ffprobe，读取版本与 SHA-256；写入包内
``vendor_binaries.json`` 的是公开序列化（来源类别、版本、``bundled_path``、
SHA-256 与许可），不含本机绝对路径。真实路径只保留在构建内部记录中，供
PyInstaller 收集二进制。RapidOCR 的 config.yaml 与模型清单同样记录在包内清单。
yt-dlp 由
同一个 PyInstaller spec 从已安装的 ``yt_dlp`` 包生成独立控制台 exe，因此它的
版本/来源来自当前虚拟环境，而不是依赖用户另行安装。

这些工具不通过 pip 安装，也不要求最终用户配置 PATH：启动器会把包内目录加入
PATH。商业义务（尤其是 GPL ffmpeg 的源码提供义务）同时写入清单，供合规文档
统一处理。
"""
import datetime
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
MANIFEST_NAME = "vendor_binaries.json"
MANIFEST_PATH = os.path.join(_HERE, MANIFEST_NAME)
SCHEMA_VERSION = 1
SOURCE_OFFER_NAME = "SOURCE_OFFER.md"

# GPL 二进制保留在包内时，安装包必须同时携带的 canonical 许可全文。
REQUIRED_COPYLEFT_LICENSE_TEXTS = (
    "GPL-3.0-or-later.txt",
    "GPL-2.0.txt",
    "LGPL-2.1.txt",
    "LGPL-3.0.txt",
)
GPL_COMPONENTS = ("ffmpeg", "ffprobe", "libx264", "libx265")

COMMERCIAL_OBLIGATIONS = {
    "ffmpeg": (
        "GPL-3.0-or-later（当前机器为 Gyan.dev full build，含 --enable-gpl 与 "
        "libx264/libx265）。随商业软件分发时必须履行 GPL：提供对应源代码或"
        "书面源码获取方式、保留版权/许可声明，并确保用户可替换库文件。"
        "具体源码归档与构建说明见 SOURCE_OFFER.md，许可全文见 "
        "THIRD_PARTY_BUNDLE/licenses/。"
    ),
    "ffprobe": (
        "与同源 ffmpeg 相同：GPL-3.0-or-later。分发时需提供对应源代码或"
        "书面源码获取方式，并保留版权/许可声明。源码见 SOURCE_OFFER.md，"
        "许可全文见 THIRD_PARTY_BUNDLE/licenses/。"
    ),
    "yt-dlp": (
        "Unlicense（公共领域）。可免费随包分发；保留其版权与许可声明，"
        "不承诺任何平台可用性或 SLA。"
    ),
}
TOOL_LICENSES = {
    "ffmpeg": "GPL-3.0-or-later",
    "ffprobe": "GPL-3.0-or-later",
    "yt-dlp": "Unlicense",
}
FFMPEG_TOOLS = ("ffmpeg", "ffprobe")
DEFAULT_TOOLS = FFMPEG_TOOLS + ("yt-dlp",)

_VERSION_RE = re.compile(r"^(?:ffmpeg|ffprobe) version\s+(\S+)", re.I)


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _search_dirs(search_dirs=None):
    if search_dirs is not None:
        return [os.path.abspath(os.fspath(path)) for path in search_dirs]
    dirs = [
        os.path.join(ROOT, ".venv", "Scripts"),
        os.path.join(ROOT, "packaging", "vendor"),
        ROOT,
        os.path.dirname(os.path.abspath(sys.executable)),
    ]
    seen, result = set(), []
    for path in dirs:
        key = os.path.normcase(os.path.abspath(path))
        if key not in seen:
            seen.add(key)
            result.append(path)
    return result


def resolve_tool(name, search_dirs=None, which=None):
    """定位工具：优先项目自带/虚拟环境，其次 PATH；找不到返回空字符串。"""
    filename = name if os.path.splitext(name)[1] else name + ".exe"
    for directory in _search_dirs(search_dirs):
        candidate = os.path.join(directory, filename)
        if os.path.isfile(candidate):
            return os.path.abspath(candidate)
    finder = which or shutil.which
    found = finder(name)
    return os.path.abspath(found) if found else ""


def probe_version(name, path, run=None):
    """执行 ``-version`` / ``--version`` 读取版本；失败返回空字符串。"""
    command = [path, "--version"] if name == "yt-dlp" else [path, "-version"]
    runner = run or subprocess.run
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = runner(command, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=15,
                           check=False, **kwargs)
    except (OSError, subprocess.SubprocessError):
        return ""
    output = completed.stdout or b""
    if isinstance(output, str):
        text = output
    else:
        text = output.decode("utf-8", "replace")
    first = text.splitlines()[0].strip() if text.splitlines() else ""
    match = _VERSION_RE.match(first)
    return match.group(1) if match else first


def _source_label(name, path, search_dirs):
    try:
        which = shutil.which(name)
    except OSError:
        which = ""
    if which and os.path.normcase(os.path.abspath(which)) == \
            os.path.normcase(os.path.abspath(path)):
        return "PATH"
    venv = os.path.join(ROOT, ".venv")
    if os.path.normcase(os.path.abspath(path)).startswith(
            os.path.normcase(os.path.abspath(venv)) + os.sep):
        return "project-venv"
    if os.path.normcase(os.path.abspath(path)).startswith(
            os.path.normcase(os.path.abspath(ROOT)) + os.sep):
        return "project"
    return "local"


def tool_record(name, path, run=None):
    """构造单个随包工具的版本、来源、哈希与商业义务记录。"""
    path = os.path.abspath(os.fspath(path))
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    return {
        "name": name,
        "version": probe_version(name, path, run=run),
        "source": "%s (%s)" % (path, _source_label(name, path, None)),
        "source_path": path,
        "path": path,
        "source_kind": _source_label(name, path, None),
        "bundled_path": os.path.basename(path),
        "bytes": os.path.getsize(path),
        "sha256": _sha256(path),
        "license": TOOL_LICENSES[name],
        "source_offer": (SOURCE_OFFER_NAME if name in FFMPEG_TOOLS else ""),
        "required_license_texts": (
            list(REQUIRED_COPYLEFT_LICENSE_TEXTS)
            if name in FFMPEG_TOOLS else []),
        "commercial_obligation": COMMERCIAL_OBLIGATIONS[name],
    }


def collect_tool_records(names=FFMPEG_TOOLS, search_dirs=None, run=None,
                         resolver=None):
    """定位并记录 ffmpeg/ffprobe；构建时缺工具直接失败，避免静默残缺包。"""
    records = []
    for name in names:
        path = (resolver(name) if resolver is not None
                else resolve_tool(name, search_dirs=search_dirs))
        if not path:
            raise RuntimeError(f"打包缺少必需工具 {name}，请先安装或放入 vendor 目录")
        records.append(tool_record(name, path, run=run))
    return records


def yt_dlp_package_record(package_version=None):
    """yt-dlp 独立 exe 的来源记录（由 spec 用当前环境构建）。"""
    version = package_version
    if not version:
        try:
            version = importlib.metadata.version("yt-dlp")
        except importlib.metadata.PackageNotFoundError:
            version = ""
    spec = importlib.util.find_spec("yt_dlp")
    source_path = os.path.abspath(getattr(spec, "origin", "") or "")
    return {
        "name": "yt-dlp",
        "version": version or "unknown",
        "source": ("PyInstaller console exe built from current venv "
                   "yt_dlp package (%s)" % source_path),
        "source_path": source_path,
        "source_kind": "project-venv-package",
        "bundled_path": "yt-dlp.exe",
        "bytes": 0,
        "sha256": "",
        "license": TOOL_LICENSES["yt-dlp"],
        "source_offer": "",
        "required_license_texts": [],
        "commercial_obligation": COMMERCIAL_OBLIGATIONS["yt-dlp"],
        "build": "pyinstaller:yt-dlp",
    }


def rapidocr_asset_entries(module_loader=None):
    """返回 RapidOCR 的 ``config.yaml`` 与全部 ONNX 模型的 datas 条目。"""
    spec = (module_loader or importlib.util.find_spec)(
        "rapidocr_onnxruntime")
    origin = getattr(spec, "origin", "") if spec is not None else ""
    if not origin:
        raise RuntimeError("打包缺少 rapidocr_onnxruntime，无法收集 OCR 模型")
    package_root = os.path.dirname(os.path.abspath(origin))
    config = os.path.join(package_root, "config.yaml")
    models = os.path.join(package_root, "models")
    if not os.path.isfile(config):
        raise RuntimeError("RapidOCR 缺少 config.yaml：%s" % config)
    if not os.path.isdir(models):
        raise RuntimeError("RapidOCR 缺少 models 目录：%s" % models)
    onnx_files = sorted(
        os.path.join(models, name) for name in os.listdir(models)
        if name.lower().endswith(".onnx"))
    if not onnx_files:
        raise RuntimeError("RapidOCR models 目录没有 .onnx 模型：%s" % models)
    entries = [(config, "rapidocr_onnxruntime")]
    entries.extend((path, "rapidocr_onnxruntime/models") for path in onnx_files)
    return entries


def public_tool_record(record):
    """工具记录的公开视图：去掉本机路径，保留来源类别、版本与摘要。

    构建内部记录（``tool_record`` / ``yt_dlp_package_record``）仍带真实
    ``path``，供 PyInstaller ``binary_entries`` 定位文件；只有写入包内
    ``vendor_binaries.json`` 时才经过本函数脱敏。
    """
    record = dict(record or {})
    name = str(record.get("name") or "tool")
    source_kind = str(record.get("source_kind") or "bundled")
    public = {key: value for key, value in record.items()
              if key not in ("path", "source_path", "source")}
    public["source"] = "%s (%s)" % (name, source_kind)
    return public


def binary_entries(records):
    """工具记录 → PyInstaller ``binaries`` 条目（放进 _internal 根）。"""
    return [(os.path.abspath(item["path"]), ".") for item in records
            if item.get("path")]


def source_compliance_record():
    """随包清单中的 GPL/LGPL 源码与许可文件索引。"""
    return {
        "source_offer": SOURCE_OFFER_NAME,
        "license_dir": "THIRD_PARTY_BUNDLE/licenses",
        "license_texts": list(REQUIRED_COPYLEFT_LICENSE_TEXTS),
        "gpl_components": list(GPL_COMPONENTS),
    }


def write_bundle_manifest(path, tool_records, rapidocr_entries,
                          generated_at=None):
    """把实际打包的工具/OCR 资源写入随包清单，返回 JSON 路径。"""
    payload = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": generated_at or datetime.datetime.now(
            datetime.timezone.utc).isoformat(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "tools": [public_tool_record(record) for record in tool_records],
        "rapidocr": {
            "config": next((
                os.path.basename(source) for source, dest in rapidocr_entries
                if os.path.basename(source) == "config.yaml"), ""),
            "models": sorted(os.path.basename(source)
                             for source, _dest in rapidocr_entries
                             if source.lower().endswith(".onnx")),
        },
        "source_compliance": source_compliance_record(),
        "commercial_note": (
            "ffmpeg/ffprobe 为 GPL 构建，随包分发必须履行 GPL 源码提供等义务；"
            "详见 commercial_obligation、SOURCE_OFFER.md 与安装包内 "
            "THIRD_PARTY_BUNDLE/licenses/。"
        ),
    }
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)
    return os.path.abspath(path)


def load_manifest(path=None):
    with open(path or MANIFEST_PATH, encoding="utf-8") as file:
        return json.load(file)
