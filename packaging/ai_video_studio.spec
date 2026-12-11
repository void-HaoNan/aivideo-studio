# -*- coding: utf-8 -*-
"""PyInstaller onedir 打包模板：商业桌面包 AIVideoStudio。

构建（在仓库根目录执行）::

    pyinstaller --noconfirm --clean packaging/ai_video_studio.spec

CPU-only 是默认变体（不收集约 2GB 的 NVIDIA CUDA/cuDNN 轮子）。GPU 加速包
设置 ``AIVIDEO_CPU_ONLY=0`` 再构建，此时显式收集已安装的 nvidia/* 运行库
（cuBLAS/cuDNN/nvrtc/cudart）与 ctranslate2 自带 DLL::

    set AIVIDEO_CPU_ONLY=0
    pyinstaller --noconfirm --clean packaging/ai_video_studio.spec

合规钩子见 ``packaging/compliance_filters.py``：

- 显式 exclude 零引用遗留包（browser-cookie3 / ImageHash / scipy / pywin32 /
  WMI / shadowcopy）；
- PyAV 的 ``libx264*`` / ``libx265*`` **保留**：它们是运行期编码路径的一部分，
  不再按 GPL 过滤；GPL 义务由 ``vendor_binaries.json``、``packaging/licenses/``
  与发布者生成的 ``packaging/SOURCE_OFFER.md`` 统一处理；
- CPU-only（默认）时剔除 ``nvidia-*`` 轮子、NVIDIA 命名空间与散落的 CUDA/cuDNN DLL。

随包外部工具与 OCR 资源：

- ``packaging/vendor_tools.py`` 从当前机器定位 ffmpeg/ffprobe，记录版本、来源、
  SHA-256 与商业义务；
- RapidOCR 的 ``config.yaml`` 与 ``models/*.onnx`` 显式收集，避免打包后 OCR 初始化
  找不到模型；
- ``yt-dlp`` 由独立控制台 Analysis 从当前虚拟环境的 ``yt_dlp`` 包构建，和主程序
  共用 ``_internal``，最终用户无需另装 Python 或 yt-dlp；
- ``aivideo-cli`` 是第二个独立控制台入口（``packaging/aivideo_cli.py`` +
  ``cli_client``），同样共享 ``_internal``；
- 首次设置向导 ``setup_wizard`` 依赖 PySide6（LGPL-3.0）：发布构建缺失时通过
  ``build_checks.require_pyside6`` 终止（仅开发构建可用
  ``AIVIDEO_REQUIRE_PYSIDE6=0`` 跳过）；安装后收集 Qt 子模块与动态库；
- 仓库根 ``skill/`` 随包放到安装目录 ``skill/``，随命令行客户端提供给外部 Agent。
"""
import importlib.util
import os
import sys
import tempfile
from pathlib import Path

SPEC_DIR = Path(SPECPATH).resolve()
ROOT = SPEC_DIR.parent
if str(SPEC_DIR) not in sys.path:
    sys.path.insert(0, str(SPEC_DIR))

import compliance_filters as cf
import vendor_tools as vt
import build_checks as bc

# 显式排除的零引用遗留模块（与 cf.ZERO_REFERENCE_MODULES 保持一致）：
# browser_cookie3, imagehash, scipy, pywin32, win32, win32com, pythonwin,
# pywintypes, wmi, shadowcopy。CPU-only（默认）下由 cf 额外剔除 nvidia-*。
CPU_ONLY = cf.cpu_only_enabled()
APP_NAME = "AIVideoStudio"
ENTRY_POINT = ROOT / "packaging" / "desktop_launcher.py"
YTDLP_ENTRY = ROOT / "packaging" / "yt_dlp_launcher.py"
CLI_ENTRY = ROOT / "packaging" / "aivideo_cli.py"
APP_ICON = ROOT / "packaging" / "icons" / "start.ico"
VERSION_FILE = ROOT / "packaging" / "version_info.txt"
for _required in (APP_ICON, VERSION_FILE):
    if not _required.is_file():
        raise FileNotFoundError(f"发布资源缺失：{_required}")

# 静态资源：web/ 目录、完整浏览器插件、模板配置、条款与合规文档。
# main.py 在冻结模式下用 _MEIPASS 作为 BASE，因此这些文件必须落在 exe 根目录
# 对应的相对位置（web/、extension/、根目录文档）。extension/ 必须整目录收集：
# 首次设置向导会把随包插件复制到 %LOCALAPPDATA%\AIVideoStudio\extension 后
# 交由 Edge/Chrome 加载，缺 manifest、popup、service worker 或图标都不可用。
DATA_SPECS = [
    ("web", "web"),
    ("extension", "extension"),
    ("config.example.json", "."),
    ("terms.example.txt", "."),
    ("THIRD_PARTY_NOTICES.md", "."),
    ("PRIVACY.md", "."),
    ("LICENSE", "."),
    (os.path.join("packaging", "LICENSE_NOTICE.txt"), "."),
    ("TRADEMARK.md", "."),
    ("CONTRIBUTING.md", "."),
    ("skill", "skill"),
    ("docs", "docs"),
    (os.path.join("packaging", "icons", "start.ico"), "icons"),
]

datas = []
for source, destination in DATA_SPECS:
    source_path = ROOT / source
    if source_path.exists():
        datas.append((str(source_path), destination))

# faster-whisper 随包 VAD 模型（silero_vad_v6.onnx）是包数据而非代码：
# hiddenimports 只收 .py，缺它时本地转写必然 ONNX NO_SUCHFILE 失败。
_fw_spec = importlib.util.find_spec("faster_whisper")
if _fw_spec and _fw_spec.submodule_search_locations:
    _fw_assets = Path(list(_fw_spec.submodule_search_locations)[0]) / "assets"
    if _fw_assets.is_dir():
        datas.append((str(_fw_assets), os.path.join("faster_whisper", "assets")))

# jieba 中文分词词典（dict.txt 等）是包数据：字幕按词边界断句需要它，
# 只打 .py 会在 initialize() 时找不到词典而回退到字级硬切。
# 排除 __pycache__（版本相关字节码缓存）与 lac_small（paddle 模式专用模型
# 权重，paddlepaddle 不在依赖内用不到，且会带入未声明的模型权重）。
_jieba_spec = importlib.util.find_spec("jieba")
if _jieba_spec and _jieba_spec.submodule_search_locations:
    _jieba_dir = Path(list(_jieba_spec.submodule_search_locations)[0])
    for _f in _jieba_dir.rglob("*"):
        if not _f.is_file() or _f.suffix in (".py", ".pyc"):
            continue
        _rel = _f.relative_to(_jieba_dir)
        if "__pycache__" in _rel.parts or _rel.parts[0] == "lac_small":
            continue
        datas.append((str(_f), str(Path("jieba") / _rel.parent)))

# GPL/LGPL 源码获取说明是发布物的一部分：默认缺失即终止构建（发布门禁同样
# 默认要求）；仅本地开发构建可显式设置 AIVIDEO_REQUIRE_SOURCE_OFFER=0 跳过，
# 并会打印“非发布构建”警告。
source_offer = bc.require_source_offer(ROOT)
if source_offer:
    datas.append((source_offer, "."))

# RapidOCR 必须带 config.yaml 与三个 ONNX 模型；只打 Python 模块会在初始化时
# 报 FileNotFoundError，实际构建/OCR 冒烟会失败。
rapidocr_entries = vt.rapidocr_asset_entries()
datas.extend(rapidocr_entries)

# GPL/LGPL canonical 全文由 collect_notices.py 生成的完整 bundle 提供；
# 缺失 MANIFEST 或四份 copyleft 全文时立即失败，避免产出不合规安装包。
bundle_dir = ROOT / "THIRD_PARTY_BUNDLE"
bc.require_third_party_bundle(bundle_dir)
datas.extend(
    (str(path), str(Path("THIRD_PARTY_BUNDLE") / path.relative_to(bundle_dir).parent))
    for path in bundle_dir.rglob("*")
    if path.is_file() and path.name != "compliance_report.json"
)

# 从当前机器取 ffmpeg/ffprobe，记录版本、来源和 GPL 商业义务。缺工具时直接
# 失败，避免产出“能启动但无法处理视频”的残缺安装包。
vendor_records = vt.collect_tool_records()
binaries = vt.binary_entries(vendor_records)
vendor_records.append(vt.yt_dlp_package_record())
manifest_dir = tempfile.mkdtemp(prefix="aivideo_vendor_")
manifest_path = os.path.join(manifest_dir, vt.MANIFEST_NAME)
vt.write_bundle_manifest(manifest_path, vendor_records, rapidocr_entries)
datas.append((manifest_path, "."))

hiddenimports = [
    "app.main",
    "run_server",
    "runtime_paths",
    "worker",
    "pipeline",
    "db",
    "douyin_grab",
    "diarize_cli",
    "asr_backends",
    "jieba",
    "jieba.finalseg",
    "jieba.posseg",
    "jieba.analyse",
    "ocr_frames",
    "rapidocr_onnxruntime",
    "sherpa_onnx",
    "faster_whisper",
    "ctranslate2",
    "onnxruntime",
    "av",
    "playwright.async_api",
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "stop_server",
    "desktop_shell",
    "startup_ui",
    "startup_qt",
    "desktop_tray",
    "setup_wizard",
]

# GPU 变体（AIVIDEO_CPU_ONLY=0）：ctranslate2 运行期才 LoadLibrary CUDA，
# 二进制依赖分析收不到 NVIDIA 轮子，必须按已安装的 nvidia/* 显式收集，
# 保持 nvidia/<pkg>/bin 布局；冻结后 asr_backends 以 _MEIPASS 为根搜索。
# ctranslate2 自带 DLL（cudnn 加载器 stub 等）一并收集，与源码环境一致。
if not CPU_ONLY:
    from PyInstaller.utils.hooks import collect_dynamic_libs
    binaries.extend(collect_dynamic_libs("ctranslate2"))
    _nv_spec = importlib.util.find_spec("nvidia")
    if _nv_spec and _nv_spec.submodule_search_locations:
        # nvidia/* 是无 __init__.py 的命名空间子包，pkgutil.iter_modules
        # 会跳过，直接按目录枚举。
        for _nv_root in _nv_spec.submodule_search_locations:
            for _nv_dir in sorted(Path(_nv_root).iterdir()):
                if _nv_dir.is_dir() and (_nv_dir / "bin").is_dir():
                    binaries.extend(
                        collect_dynamic_libs("nvidia." + _nv_dir.name))

# pywebview 是可选窗口依赖：装了才打入，未装时启动器自动回退系统浏览器。
if importlib.util.find_spec("webview") is not None:
    hiddenimports.extend([
        "webview",
        "webview.platforms.edgechromium",
    ])

# PySide6 是首次设置向导的运行依赖：发布构建缺失时由 require_pyside6 终止，
# 仅开发构建可用 AIVIDEO_REQUIRE_PYSIDE6=0 跳过。已安装时收集 Qt 子模块与
# 动态库（含 platforms/styles 插件）。Qt 以 LGPL-3.0 分发，许可文本随
# THIRD_PARTY_BUNDLE/licenses/ 提供。
if importlib.util.find_spec("PySide6") is not None:
    from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules
    hiddenimports.extend(collect_submodules("PySide6"))
    binaries.extend(collect_dynamic_libs("PySide6"))
else:
    bc.require_pyside6(env=os.environ)

analysis = Analysis(
    [str(ENTRY_POINT)],
    pathex=[str(ROOT), str(ROOT / "app"), str(SPEC_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=cf.compliance_excludes(cpu_only=CPU_ONLY),
    noarchive=False,
)

# 合规过滤钩子：Analysis 之后再去一次 NVIDIA 二进制，覆盖显式收集与
# 依赖分析进来的 nvidia 目录等（excludes 只能按模块名排除）。GPL 编码器保留。
analysis.binaries = cf.filter_binaries(analysis.binaries, cpu_only=CPU_ONLY)
analysis.binaries = cf.replace_system_runtime_binaries(analysis.binaries)
analysis.datas = cf.filter_datas(analysis.datas, cpu_only=CPU_ONLY)

pyz = PYZ(analysis.pure)

exe = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(APP_ICON),
    version=str(VERSION_FILE),
)

# 独立 yt-dlp 控制台 exe：从当前 venv 的 yt_dlp 包构建，与主程序共享 _internal。
yt_analysis = Analysis(
    [str(YTDLP_ENTRY)],
    pathex=[str(ROOT), str(SPEC_DIR)],
    binaries=[],
    datas=[],
    hiddenimports=["yt_dlp"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=cf.compliance_excludes(cpu_only=CPU_ONLY),
    noarchive=False,
)
yt_analysis.binaries = cf.filter_binaries(
    yt_analysis.binaries, cpu_only=CPU_ONLY)
yt_analysis.binaries = cf.replace_system_runtime_binaries(
    yt_analysis.binaries)
yt_analysis.datas = cf.filter_datas(yt_analysis.datas, cpu_only=CPU_ONLY)
yt_pyz = PYZ(yt_analysis.pure)
yt_exe = EXE(
    yt_pyz,
    yt_analysis.scripts,
    [],
    exclude_binaries=True,
    name="yt-dlp",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(APP_ICON),
)

# 独立 aivideo-cli 控制台 exe：命令行客户端只依赖标准库与同目录 cli_client，
# 与主程序共享 _internal；冻结后文件名固定为 aivideo-cli.exe。
cli_analysis = Analysis(
    [str(CLI_ENTRY)],
    pathex=[str(ROOT), str(SPEC_DIR)],
    binaries=[],
    datas=[],
    hiddenimports=["cli_client"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=cf.compliance_excludes(cpu_only=CPU_ONLY),
    noarchive=False,
)
cli_analysis.binaries = cf.filter_binaries(
    cli_analysis.binaries, cpu_only=CPU_ONLY)
cli_analysis.binaries = cf.replace_system_runtime_binaries(
    cli_analysis.binaries)
cli_analysis.datas = cf.filter_datas(cli_analysis.datas, cpu_only=CPU_ONLY)
cli_pyz = PYZ(cli_analysis.pure)
cli_exe = EXE(
    cli_pyz,
    cli_analysis.scripts,
    [],
    exclude_binaries=True,
    name="aivideo-cli",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(APP_ICON),
)

coll = COLLECT(
    exe,
    analysis.binaries,
    analysis.datas,
    yt_exe,
    yt_analysis.binaries,
    yt_analysis.datas,
    cli_exe,
    cli_analysis.binaries,
    cli_analysis.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name=APP_NAME,
)
