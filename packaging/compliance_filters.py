# -*- coding: utf-8 -*-
"""打包合规过滤规则：零引用遗留包、PyAV GPL 编码 DLL、可选 CPU-only 变体。

本模块不依赖 PyInstaller，可被 `.spec`、`collect_notices.py` 与离线单测共同导入。
规则只做“文件/模块名”级别的确定性判断，不猜测许可证结论：

- 六个遗留包在当前源码中没有被引用（见 THIRD_PARTY_NOTICES.md 第 9.1 节），
  打包时显式 exclude，避免把 LGPL 的 browser-cookie3、pywin32 捆绑库等
  无必要地带进商业安装包；
- PyAV 的 ``av.libs/libx264*.dll``、``libx265*.dll`` 是 GPL-2.0 二进制，同时
  也是部分视频编码路径的必需运行时；默认保留，不再过滤，由合规文档统一说明
  GPL 义务与源码提供方式；
- ``AIVIDEO_CPU_ONLY`` 默认开启（设为 0/false/no/off 才关闭），排除 NVIDIA
  CUDA / cuDNN 轮子（约 1.9GB）与散落在根目录的 NVIDIA DLL，生成可独立运行
  的 CPU 轻量安装包。
"""
import os
import re
import sys

ENV_CPU_ONLY = "AIVIDEO_CPU_ONLY"

# 当前代码库零引用的遗留发行包/模块。保留显式名字，便于审计与测试。
# comtypes/uiautomation/windows_capture 与 pywin32 同为环境工具包（录屏/
# 自动化用途），代码零引用，显式排除避免被意外带入安装包。
ZERO_REFERENCE_MODULES = (
    "browser_cookie3",
    "imagehash",
    "scipy",
    "pywin32",
    "win32",
    "win32com",
    "pythonwin",
    "pywintypes",
    "wmi",
    "shadowcopy",
    "comtypes",
    "uiautomation",
    "windows_capture",
)

# PyInstaller excludes 里额外写的发行包名（不是可导入模块名，但能提示打包器）。
ZERO_REFERENCE_DISTRIBUTIONS = (
    "browser-cookie3",
    "ImageHash",
    "scipy",
    "pywin32",
    "WMI",
    "shadowcopy",
    "comtypes",
    "uiautomation",
    "windows-capture",
)

# GPL 编码器仍会被识别并记入合规报告，但默认保留在包内：PyAV 的部分
# 编码路径依赖 libx264/libx265，删掉会导致运行期 import/编码失败。
GPL_ENCODER_PATTERNS = ("libx264", "libx265")

# CPU-only 变体额外排除的 NVIDIA 命名空间/模块与发行包名。
NVIDIA_MODULES = (
    "nvidia",
    "nvidia.cublas",
    "nvidia.cuda_cupti",
    "nvidia.cuda_nvrtc",
    "nvidia.cuda_runtime",
    "nvidia.cudnn",
    "nvidia.cufft",
    "nvidia.curand",
    "nvidia.cusolver",
    "nvidia.cusparse",
    "nvidia.nccl",
    "nvidia.nvjitlink",
    "nvidia.nvtx",
)
NVIDIA_DISTRIBUTIONS = (
    "nvidia-cublas-cu12",
    "nvidia-cuda-cupti-cu12",
    "nvidia-cuda-nvrtc-cu12",
    "nvidia-cuda-runtime-cu12",
    "nvidia-cudnn-cu12",
    "nvidia-cufft-cu12",
    "nvidia-curand-cu12",
    "nvidia-cusolver-cu12",
    "nvidia-cusparse-cu12",
    "nvidia-nccl-cu12",
    "nvidia-nvjitlink-cu12",
    "nvidia-nvtx-cu12",
)

# PyInstaller 会从不同依赖目录里拣到旧版 VC++ 运行库；onnxruntime 1.32 与
# 14.31 的 msvcp140.dll 组合会在 import 时直接访问冲突崩溃。统一改用当前
# Windows System32 的 VC++ 运行库，既避免重复 DLL 冲突，也不要求用户另装
# VC++ Redistributable（文件随包分发）。
SYSTEM_RUNTIME_DLLS = (
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "msvcp140_atomic_wait.dll",
    "msvcp140_codecvt_ids.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
    "vcruntime140_threads.dll",
)
_SYSTEM_RUNTIME_NAMES = {name.lower() for name in SYSTEM_RUNTIME_DLLS}

_CPU_ONLY_FALSE = ("0", "false", "no", "off")
_GPL_ENCODER_RE = re.compile(r"^libx26[45]", re.IGNORECASE)
_NVIDIA_PART_RE = re.compile(r"(?:^|[\\/_.-])nvidia(?:[\\/_.-]|$)", re.IGNORECASE)
# PyInstaller 可能把 CUDA/cuDNN 的 DLL 摊平到 _internal 根目录，因此还要按
# 文件名识别常见运行时 DLL，不能只看路径里是否出现 nvidia。
_NVIDIA_DLL_RE = re.compile(
    r"^(?:"
    r"cublas(?:Lt)?[0-9_]*|cudart[0-9_]*|cudnn[A-Za-z0-9_]*|"
    r"nvrtc[0-9_]*|nvJitLink[0-9_]*|cufft[0-9_]*|curand[0-9_]*|"
    r"cusolver[0-9_]*|cusparse[0-9_]*|nccl[0-9_]*|"
    r"nvToolsExt[0-9_]*|nvml|cupti[0-9_]*|nvperf[0-9_]*|"
    r"onnxruntime_providers_(?:cuda|tensorrt)"
    r")\.dll$",
    re.IGNORECASE,
)


def cpu_only_enabled(explicit=None):
    """是否构建 CPU-only 轻量包：默认开启；仅显式 false 值关闭。"""
    if explicit is not None:
        return bool(explicit)
    value = os.environ.get(ENV_CPU_ONLY, "").strip().lower()
    return value not in _CPU_ONLY_FALSE


def compliance_excludes(cpu_only=False):
    """返回 PyInstaller ``excludes`` 列表（含零引用包，CPU-only 时含 NVIDIA）。"""
    excludes = list(ZERO_REFERENCE_MODULES) + list(ZERO_REFERENCE_DISTRIBUTIONS)
    if cpu_only:
        excludes.extend(NVIDIA_MODULES)
        excludes.extend(NVIDIA_DISTRIBUTIONS)
    # 去重但保持稳定顺序，便于 spec/测试比对。
    seen, result = set(), []
    for name in excludes:
        key = name.lower()
        if key not in seen:
            seen.add(key)
            result.append(name)
    return result


def artifact_path(entry):
    """从 PyInstaller 的 ``(path, dest, type)`` 元组或纯路径里取出路径。"""
    if isinstance(entry, (tuple, list)) and entry:
        return os.fspath(entry[0])
    return os.fspath(entry)


def is_gpl_encoder_artifact(path):
    """文件名是否属于 PyAV 捆绑的 GPL 编码 DLL（libx264*/libx265*）。"""
    name = os.path.basename(artifact_path(path))
    return bool(_GPL_ENCODER_RE.match(name))


def is_nvidia_artifact(path):
    """路径是否落在 NVIDIA 轮子/命名空间内，或是摊平的 CUDA/cuDNN DLL。"""
    normalized = os.fspath(path).replace("\\", "/")
    parts = [part for part in normalized.split("/") if part]
    if any(_NVIDIA_PART_RE.search(part) for part in parts):
        return True
    name = os.path.basename(normalized)
    return bool(_NVIDIA_DLL_RE.match(name))


def should_exclude_artifact(path, cpu_only=False):
    """单个二进制/数据项是否应被合规过滤钩子剔除。

    GPL 编码器保留（PyAV 运行期需要），仅由合规报告标注义务。
    """
    if cpu_only and is_nvidia_artifact(path):
        return True
    return False


def filter_artifacts(entries, cpu_only=False):
    """过滤 PyInstaller ``binaries`` / ``datas`` 列表，保留原始条目类型。"""
    kept = []
    for entry in entries or []:
        if should_exclude_artifact(artifact_path(entry), cpu_only=cpu_only):
            continue
        kept.append(entry)
    return kept


# spec 里的惯用别名：binaries 与 datas 走同一套过滤规则。
def filter_binaries(entries, cpu_only=False):
    return filter_artifacts(entries, cpu_only=cpu_only)


def filter_datas(entries, cpu_only=False):
    return filter_artifacts(entries, cpu_only=cpu_only)


def system_runtime_dir():
    """当前 Windows 的 System32 目录；非 Windows 返回空字符串。"""
    if sys.platform != "win32":
        return ""
    root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    return os.path.join(root, "System32")


def system_runtime_binaries(system_dir=None):
    """返回当前系统 VC++ 运行库的 PyInstaller binaries 条目。"""
    directory = system_dir or system_runtime_dir()
    if not directory:
        return []
    return [(name, os.path.join(directory, name), "BINARY")
            for name in SYSTEM_RUNTIME_DLLS
            if os.path.isfile(os.path.join(directory, name))]


def replace_system_runtime_binaries(entries, system_dir=None):
    """剔除依赖目录里的旧 VC++ DLL，改用 System32 的新版本。"""
    kept = [entry for entry in entries or []
            if os.path.basename(artifact_path(entry)).lower()
            not in _SYSTEM_RUNTIME_NAMES]
    kept.extend(system_runtime_binaries(system_dir=system_dir))
    return kept


def audit_summary(cpu_only=False):
    """给合规报告/构建日志使用的可序列化摘要。"""
    return {
        "cpu_only": bool(cpu_only),
        "zero_reference_excludes": list(compliance_excludes(cpu_only=cpu_only)),
        "gpl_encoder_patterns": list(GPL_ENCODER_PATTERNS),
    }
