# -*- coding: utf-8 -*-
"""dist 完整性审核：按清单逐项检查发布物，任何缺失都以退出码 2 阻断。

用法（仓库根目录）::

    python packaging/audit_dist.py --dist dist/AIVideoStudio
    python packaging/audit_dist.py --dist dist/AIVideoStudio --json audit.json

审核只读取本地文件，不运行 PyInstaller / Inno Setup，不启动服务，也不联网。
清单路径与打包定义保持一致：

- 三个可执行入口在 dist 根：``AIVideoStudio.exe`` / ``yt-dlp.exe`` /
  ``aivideo-cli.exe``；
- ``web/``、``extension/``、``skill/``、``faster_whisper/assets`` 与包内文档
  落在 ``_internal/``（PyInstaller onedir 的共享目录）；
- RapidOCR 目标路径取自 spec 调用的
  ``vendor_tools.rapidocr_asset_entries()``：``rapidocr_onnxruntime/config.yaml``
  与 ``rapidocr_onnxruntime/models/*.onnx``；
- ffmpeg/ffprobe 的文件名取自包内 ``vendor_binaries.json`` 的
  ``tools[].bundled_path``；
- 随包 PySide6 存在时要求 ``PySide6/**/platforms/qwindows.dll``。

``release_gate.py`` 在随包 skill 检查之后调用本模块；审核失败不会启动服务。
"""
import argparse
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import build_checks

SCHEMA_VERSION = 1

EXECUTABLES = ("AIVideoStudio.exe", "yt-dlp.exe", "aivideo-cli.exe")
WEB_FILES = ("index.html", "app.js", "app.css", "brand.svg",
             "pay-alipay.png", "pay-wechat.png")
EXTENSION_FILES = ("manifest.json", "popup.html", "popup.css", "popup.js",
                   "service-worker.js", "content.js", "sites.js",
                   "presets.js")
EXTENSION_ICONS = ("brand-16.png", "brand-32.png", "brand-48.png",
                   "brand-128.png")
SKILL_DIR = os.path.join("skill", "aivideo-studio")
SKILL_FILE = "SKILL.md"
SKILL_REFERENCES = "references"
VAD_RELATIVE = os.path.join("faster_whisper", "assets", "silero_vad_v6.onnx")
RAPIDOCR_DIR = "rapidocr_onnxruntime"
DEFAULT_RAPIDOCR_MODELS = (
    "ch_PP-OCRv4_det_infer.onnx",
    "ch_PP-OCRv4_rec_infer.onnx",
    "ch_ppocr_mobile_v2.0_cls_infer.onnx",
)
VENDOR_MANIFEST = "vendor_binaries.json"
MEDIA_TOOLS = ("ffmpeg", "ffprobe")
ROOT_DOCUMENTS = ("LICENSE", "PRIVACY.md", "THIRD_PARTY_NOTICES.md",
                  "SOURCE_OFFER.md")
BUNDLE_DIR = "THIRD_PARTY_BUNDLE"
BUNDLE_MANIFEST = os.path.join(BUNDLE_DIR, "MANIFEST.json")
LICENSE_DIR = os.path.join(BUNDLE_DIR, "licenses")


def _relative(dist, path):
    try:
        relative = os.path.relpath(path, dist)
    except ValueError:
        return os.path.abspath(path).replace(os.sep, "/")
    return relative.replace(os.sep, "/")


def _check(checks, dist, check_id, category, path, status, detail):
    checks.append({
        "id": check_id,
        "category": category,
        "path": _relative(dist, path),
        "status": status,
        "detail": detail,
    })


def _file_check(checks, dist, check_id, category, path, min_bytes=1):
    if not os.path.isfile(path):
        _check(checks, dist, check_id, category, path, "fail", "缺失")
        return False
    size = os.path.getsize(path)
    if size < min_bytes:
        _check(checks, dist, check_id, category, path, "fail",
               "文件过小（%d 字节 < %d），视为不完整" % (size, min_bytes))
        return False
    _check(checks, dist, check_id, category, path, "pass",
           "存在（%d 字节）" % size)
    return True


def _directory_check(checks, dist, check_id, category, path):
    if not os.path.isdir(path):
        _check(checks, dist, check_id, category, path, "fail", "缺失")
        return False
    count = 0
    for _dirpath, _dirnames, filenames in os.walk(path):
        count += sum(1 for name in filenames
                     if os.path.isfile(os.path.join(_dirpath, name)))
    if count == 0:
        _check(checks, dist, check_id, category, path, "fail",
               "目录为空，没有参考文档")
        return False
    _check(checks, dist, check_id, category, path, "pass",
           "存在（%d 个文件）" % count)
    return True


def _load_manifest(dist):
    """读取包内工具清单；包内缺失时回退仓库副本，仅用于解析文件名。"""
    candidates = (
        os.path.join(dist, "_internal", VENDOR_MANIFEST),
        os.path.join(ROOT, "packaging", VENDOR_MANIFEST),
    )
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as file:
                payload = json.load(file)
        except (OSError, ValueError):
            continue
        if isinstance(payload, dict):
            return payload
    return {}


def _tool_bundled_paths(manifest):
    paths = {}
    tools = manifest.get("tools")
    if not isinstance(tools, list):
        return paths
    for item in tools:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name:
            continue
        bundled = item.get("bundled_path")
        if isinstance(bundled, str) and bundled:
            paths[name] = os.path.basename(bundled.replace("\\", "/"))
    return paths


def _rapidocr_models(manifest):
    models = []
    rapidocr = manifest.get("rapidocr")
    raw = rapidocr.get("models") if isinstance(rapidocr, dict) else None
    if isinstance(raw, list):
        for name in raw:
            base = os.path.basename(str(name).replace("\\", "/"))
            if base and base not in models:
                models.append(base)
    return models or list(DEFAULT_RAPIDOCR_MODELS)


def _find_child_case_insensitive(directory, name):
    if not os.path.isdir(directory):
        return ""
    target = name.lower()
    try:
        entries = os.listdir(directory)
    except OSError:
        return ""
    for entry in entries:
        if entry.lower() == target:
            return os.path.join(directory, entry)
    return ""


def _audit_qt(checks, dist, internal):
    pyside = _find_child_case_insensitive(internal, "PySide6")
    primary = os.path.join(internal, "PySide6", "plugins", "platforms",
                           "qwindows.dll")
    if not pyside:
        _check(checks, dist, "qt.qwindows", "qt", primary, "skip",
               "未检测到随包 PySide6（非发布构建），跳过 Qt 插件检查")
        return
    candidates = [
        os.path.join(pyside, "plugins", "platforms", "qwindows.dll"),
        os.path.join(pyside, "Qt", "plugins", "platforms", "qwindows.dll"),
    ]
    found = next((path for path in candidates if os.path.isfile(path)), "")
    if not found:
        for dirpath, _dirnames, filenames in os.walk(pyside):
            if os.path.basename(dirpath).lower() != "platforms":
                continue
            match = next((name for name in filenames
                          if name.lower() == "qwindows.dll"), "")
            if match:
                found = os.path.join(dirpath, match)
                break
    if found:
        _check(checks, dist, "qt.qwindows", "qt", found, "pass",
               "存在（%d 字节）" % os.path.getsize(found))
    else:
        _check(checks, dist, "qt.qwindows", "qt", primary, "fail",
               "随包 PySide6 缺少 platforms/qwindows.dll")


def _audit_gpu_runtime(checks, dist, internal, require_gpu=False):
    if not require_gpu:
        return
    nvidia_dir = _find_child_case_insensitive(internal, "nvidia")
    cuda_hits = []
    for dirpath, _dirnames, filenames in os.walk(internal):
        for name in filenames:
            low = name.lower()
            if low.startswith(("cublas64_12", "cudnn")) and low.endswith(".dll"):
                cuda_hits.append(os.path.join(dirpath, name))
                if len(cuda_hits) >= 4:
                    break
        if len(cuda_hits) >= 4:
            break
    target = nvidia_dir or os.path.join(internal, "nvidia")
    if cuda_hits:
        _check(checks, dist, "gpu.cuda_runtime", "gpu", cuda_hits[0], "pass",
               "存在（已检出 %d+ 个 CUDA 12 / cuDNN DLL）" % len(cuda_hits))
    else:
        _check(checks, dist, "gpu.cuda_runtime", "gpu", target, "fail",
               "GPU 发布包缺少 CUDA 12 / cuDNN 运行库（请设置 AIVIDEO_CPU_ONLY=0 重新构建）")


def run_audit(dist_dir, require_gpu=False):
    """返回逐项审核报告；``ok`` 为 True 表示没有阻断级缺失。"""
    dist = os.path.abspath(os.fspath(dist_dir))
    internal = os.path.join(dist, "_internal")
    checks = []

    for name in EXECUTABLES:
        _file_check(checks, dist, "exe.%s" % name, "executables",
                    os.path.join(dist, name))

    for name in WEB_FILES:
        _file_check(checks, dist, "web.%s" % name, "web",
                    os.path.join(internal, "web", name))

    for name in EXTENSION_FILES:
        _file_check(checks, dist, "extension.%s" % name, "extension",
                    os.path.join(internal, "extension", name))
    for name in EXTENSION_ICONS:
        _file_check(checks, dist, "extension.icons.%s" % name,
                    "extension", os.path.join(internal, "extension",
                                             "icons", name))

    _file_check(checks, dist, "skill.SKILL.md", "skill",
                os.path.join(internal, SKILL_DIR, SKILL_FILE))
    _directory_check(checks, dist, "skill.references", "skill",
                     os.path.join(internal, SKILL_DIR, SKILL_REFERENCES))

    _file_check(checks, dist, "vad.silero_vad_v6.onnx", "vad",
                os.path.join(internal, VAD_RELATIVE))

    _file_check(checks, dist, "ocr.config", "ocr",
                os.path.join(internal, RAPIDOCR_DIR, "config.yaml"))
    manifest = _load_manifest(dist)
    for name in _rapidocr_models(manifest):
        _file_check(checks, dist, "ocr.model.%s" % name, "ocr",
                    os.path.join(internal, RAPIDOCR_DIR, "models", name))

    bundled_paths = _tool_bundled_paths(manifest)
    for name in MEDIA_TOOLS:
        filename = bundled_paths.get(name, "%s.exe" % name)
        detail = "" if name in bundled_paths else "（清单未记录，按默认文件名）"
        if not _file_check(checks, dist, "media.%s" % name, "media",
                           os.path.join(internal, filename)):
            if detail:
                checks[-1]["detail"] += detail

    _audit_qt(checks, dist, internal)
    _audit_gpu_runtime(checks, dist, internal, require_gpu=require_gpu)

    _file_check(checks, dist, "icon.start.ico", "icons",
                os.path.join(internal, "icons", "start.ico"))

    for name in ROOT_DOCUMENTS:
        _file_check(checks, dist, "compliance.doc.%s" % name, "compliance",
                    os.path.join(internal, name))
    _file_check(checks, dist, "compliance.bundle_manifest", "compliance",
                os.path.join(internal, BUNDLE_MANIFEST))
    for name in build_checks.REQUIRED_LICENSES:
        _file_check(checks, dist, "compliance.license.%s" % name,
                    "compliance", os.path.join(internal, LICENSE_DIR, name))

    failed = sum(1 for check in checks if check["status"] == "fail")
    passed = sum(1 for check in checks if check["status"] == "pass")
    skipped = sum(1 for check in checks if check["status"] == "skip")
    return {
        "schema_version": SCHEMA_VERSION,
        "dist": dist,
        "ok": failed == 0,
        "checks": checks,
        "summary": {
            "total": len(checks),
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
        },
    }


def require_dist_audit(dist_dir, require_gpu=False):
    """审核失败时抛出 RuntimeError，供发布门禁在启动服务前阻断。"""
    report = run_audit(dist_dir, require_gpu=require_gpu)
    if report["ok"]:
        return report
    failed = [check for check in report["checks"]
              if check["status"] == "fail"]
    lines = ["%s（%s）：%s" % (check["id"], check["path"], check["detail"])
             for check in failed]
    raise RuntimeError(
        "dist 完整性审核未通过（%d 项失败）：\n  - %s"
        % (len(failed), "\n  - ".join(lines)))


def format_report(report):
    """把报告渲染成逐项 PASS/FAIL/SKIP 清单与汇总。"""
    lines = ["dist 完整性审核：%s" % report["dist"], ""]
    for check in report["checks"]:
        lines.append("[%s] %s / %s  %s"
                     % (check["status"].upper(), check["category"],
                        check["id"], check["detail"]))
    summary = report["summary"]
    lines.append("")
    lines.append("汇总：PASS %d / FAIL %d / SKIP %d（共 %d 项）"
                 % (summary["passed"], summary["failed"],
                    summary["skipped"], summary["total"]))
    lines.append("结果：%s" % ("通过" if report["ok"] else "阻断（退出码 2）"))
    return "\n".join(lines)


def _write_json(report, path):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)


def build_parser():
    parser = argparse.ArgumentParser(
        description="按清单审核 PyInstaller dist 完整性（缺失即退出码 2）")
    parser.add_argument("--dist", default=os.path.join(
        ROOT, "dist", "AIVideoStudio"), help="dist 目录")
    parser.add_argument(
        "--json", nargs="?", const="-", metavar="PATH",
        help="输出 JSON 报告；省略 PATH 或传 - 时写到 stdout")
    parser.add_argument(
        "--require-gpu", action="store_true",
        help="强制要求 dist/_internal 包含 CUDA 12 / cuDNN GPU 运行库")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    report = run_audit(args.dist, require_gpu=args.require_gpu)
    code = 0 if report["ok"] else 2
    if args.json == "-":
        # stdout 可能被重定向到非 UTF-8 控制台或管道；ASCII 转义保证可解析。
        print(json.dumps(report, ensure_ascii=True, indent=2))
        return code
    if args.json:
        _write_json(report, args.json)
    print(format_report(report))
    return code


if __name__ == "__main__":
    sys.exit(main())
