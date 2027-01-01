#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
字幕转写引擎抽象层：本地 faster-whisper（本地字幕转写）/ 豆包（云端字幕转写，
火山引擎录音文件识别）
统一输出结构：
{
  "backend": "local|doubao",
  "model": "...",
  "language": "zh",
  "duration": 176.0,
  "elapsed": 65.1,
  "meta": {...},
  "segments": [{"start": 0.0, "end": 1.2, "text": "...", "speaker": "1"}]
}
"""
import base64
import ctypes
import glob
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import wave
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager

BASE = os.path.dirname(os.path.abspath(__file__))
import sysconfig
import threading
import time
import uuid
import urllib.error
import urllib.request

import http_redirect

try:
    import numpy as _np
except ImportError:                     # 理论上 requirements 已固定 numpy
    _np = None


class ASRError(Exception):
    pass


class ASRConfigError(ASRError):
    """配置缺失/不可用，需要人工处理后重试"""


class ASRConfigUnrecoverable(ASRConfigError):
    """配置错误且无法通过自动回退修复：必须把可操作的错误交给用户。"""


class ASRRequestError(ASRError):
    """调用失败（网络、鉴权、服务端错误）"""


class ASRHTTPError(ASRRequestError):
    """HTTP 层失败：保留状态码，供查询轮询区分瞬时错误与永久错误。"""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status

    @property
    def transient(self):
        """网络/限流/服务端错误可重试；其余 4xx（含 401/403）立即失败。"""
        return self.status in (408, 425, 429) or 500 <= self.status < 600


class ASRCancelled(Exception):
    """协作式取消：调度层必须原样上抛，既不回退本地，也不包装成请求错误。"""


class _SegmentCallbackError(ASRRequestError):
    """段回调（落库/SSE 推送）失败：必须让字幕转写整体失败，且不触发云端→本地回退"""


def _emit_segment(on_segment, seg, idx, backend):
    """回调承载增量落库与推送，失败意味着段落缺失，不能当作无害的推送异常吞掉。

    ASRCancelled 是调度层的取消信号，必须原样上抛继续走取消/暂停路径，
    不能被包装成 _SegmentCallbackError（否则删除中的任务会被记成字幕转写失败）。
    """
    try:
        on_segment(seg, idx)
    except ASRCancelled:
        raise
    except Exception as e:
        raise _SegmentCallbackError(
            f"字幕转写段回调失败（第 {idx + 1} 段）：{e}") from e


def _close_generator(gen):
    """尽力关闭转写段生成器；关闭失败不影响取消本身。"""
    closer = getattr(gen, "close", None)
    if closer is None:
        return
    try:
        closer()
    except Exception:
        pass


# ---------------------------------------------------------------- 本地后端
def _runtime_lib_base():
    """CUDA 运行库的搜索根目录。

    源码运行用 pip 的 purelib；PyInstaller 冻结后 purelib 指向不存在的
    ``_internal/Lib/site-packages``，必须改用 ``_MEIPASS``（_internal 根），
    打包时 NVIDIA DLL 与 ctranslate2 自带 DLL 都落在这下面。
    """
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return sysconfig.get_paths()["purelib"]


def _cuda_ptx_cache_dir():
    """持久化 NVIDIA CUDA PTX JIT 缓存目录（避免默认 128MB 缓存被挤出导致重启后首帧卡 60+ 秒）。"""
    try:
        import runtime_paths
        base = runtime_paths.CACHE_DIR
        # 源码态 CACHE_DIR 为仓库根，放在 cache/cuda_ptx 下（已在 .gitignore）
        if os.path.basename(base).lower() != "cache":
            base = os.path.join(base, "cache")
    except Exception:
        base = os.path.join(BASE, "cache")
    return os.path.join(base, "cuda_ptx")


def _configure_cuda_ptx_cache():
    """在加载 CUDA/ONNX Runtime 前扩大并固定 PTX 磁盘缓存到 2 GB。"""
    os.environ.setdefault("CUDA_CACHE_DISABLE", "0")
    os.environ.setdefault("CUDA_CACHE_MAXSIZE", "2147483648")
    cache_dir = os.environ.get("CUDA_CACHE_PATH") or _cuda_ptx_cache_dir()
    try:
        os.makedirs(cache_dir, exist_ok=True)
        os.environ.setdefault("CUDA_CACHE_PATH", cache_dir)
    except OSError:
        pass
    return os.environ.get("CUDA_CACHE_PATH", "")


def _setup_cuda_dlls():
    _configure_cuda_ptx_cache()
    nvidia_dir = os.path.join(_runtime_lib_base(), "nvidia")
    if not os.path.isdir(nvidia_dir):
        return
    current_path = os.environ.get("PATH", "")
    existing = {os.path.normcase(os.path.abspath(p))
                for p in current_path.split(os.pathsep) if p}
    prepend = []
    for bin_dir in glob.glob(os.path.join(nvidia_dir, "*", "bin")):
        try:
            os.add_dll_directory(bin_dir)
        except (AttributeError, OSError):
            pass
        key = os.path.normcase(os.path.abspath(bin_dir))
        if key not in existing:
            existing.add(key)
            prepend.append(bin_dir)
    if prepend:
        os.environ["PATH"] = (
            os.pathsep.join(prepend) + os.pathsep + current_path
            if current_path else os.pathsep.join(prepend)
        )


def _notify_status(on_status, message):
    """状态回调只用于提示，任何回调异常都不能影响转写本身。"""
    if on_status is None:
        return
    try:
        on_status(message)
    except Exception:
        pass


_DEVICE_CHOICES = ("auto", "cpu", "cuda")

# CUDA 运行库分组：每组只要有一个候选可加载即视为齐全。
# 版本覆盖 CUDA 11/12/13 与 cuDNN 8/9；Linux 用 .so 名称。
_CUDA_LIBRARY_GROUPS = (
    ("cuBLAS", ("cublas64_13.dll", "cublas64_12.dll", "cublas64_11.dll",
                "libcublas.so.13", "libcublas.so.12", "libcublas.so.11")),
    ("cuDNN", ("cudnn64_9.dll", "cudnn64_8.dll",
               "libcudnn.so.9", "libcudnn.so.8")),
)


def _cuda_library_dirs():
    """ctranslate2 查找 CUDA 运行库的目录：pip 的 nvidia/*/bin 与自带 DLL 目录。"""
    purelib = _runtime_lib_base()
    dirs = list(glob.glob(os.path.join(purelib, "nvidia", "*", "bin")))
    bundled = os.path.join(purelib, "ctranslate2")
    if os.path.isdir(bundled):
        dirs.append(bundled)
    seen, unique = set(), []
    for directory in dirs:
        key = os.path.normcase(os.path.abspath(directory))
        if key not in seen:
            seen.add(key)
            unique.append(directory)
    return unique


def _load_library(name, dirs):
    """按完整路径优先、裸文件名兜底尝试加载一个 DLL；失败只表示该候选不可用。"""
    loader = getattr(ctypes, "WinDLL", ctypes.CDLL)
    candidates = [os.path.join(directory, name) for directory in dirs
                  if os.path.isfile(os.path.join(directory, name))]
    candidates.append(name)
    for candidate in candidates:
        try:
            loader(candidate)
            return True
        except (OSError, AttributeError):
            continue
    return False


def _cuda_libraries_status():
    """检查 cuBLAS / cuDNN 运行库是否可加载，返回 (齐全, 缺失分组名列表)。

    只加载运行库本身，不创建模型、不跑推理；用于在加载大模型前给出可操作的
    失败原因（例如 Blackwell 新卡配了旧 cuDNN）。
    """
    dirs = _cuda_library_dirs()
    missing = [name for name, candidates in _CUDA_LIBRARY_GROUPS
               if not any(_load_library(candidate, dirs) for candidate in candidates)]
    return (not missing, missing)


def _cuda_device_count():
    import ctranslate2
    return int(ctranslate2.get_cuda_device_count())


def _cuda_compute_types():
    import ctranslate2
    return set(ctranslate2.get_supported_compute_types("cuda"))


def _unavailable_probe(reason):
    return {"available": False, "reason": reason, "device": "cpu", "compute": "int8"}


def probe_cuda(count_fn=None):
    """轻量 CUDA 可用性验证，返回 {available, reason, device, compute}。

    顺序：设备数 → cuBLAS/cuDNN DLL 可加载 → ctranslate2 能枚举 CUDA 计算类型。
    不加载 Whisper 模型，也不做真实转写，只验证显卡驱动与运行库链路。
    """
    _setup_cuda_dlls()
    try:
        count = int((count_fn or _cuda_device_count)())
    except ImportError as exc:
        return _unavailable_probe(
            f"未安装 ctranslate2（{type(exc).__name__}），无法使用 GPU 加速")
    except Exception as exc:
        return _unavailable_probe(
            f"CUDA 设备检测失败（{type(exc).__name__}: {exc}）")
    if count <= 0:
        return _unavailable_probe("未检测到可用的 NVIDIA CUDA 设备")
    try:
        libraries_ok, missing = _cuda_libraries_status()
    except Exception:
        libraries_ok, missing = True, []
    if not libraries_ok:
        return _unavailable_probe(
            "CUDA 运行库缺失（缺少 %s）：请更新显卡驱动，或安装与当前 CUDA "
            "版本匹配的 cuBLAS/cuDNN 运行库" % "、".join(missing))
    try:
        compute_types = _cuda_compute_types()
    except Exception as exc:
        return _unavailable_probe(
            "CUDA 设备存在但无法加载计算类型（%s）：常见于驱动过旧或 cuDNN "
            "版本与 ctranslate2 不匹配" % type(exc).__name__)
    if not compute_types:
        return _unavailable_probe(
            "CUDA 设备存在但未返回可用计算类型：请检查驱动与 cuDNN 版本")
    compute = "float16" if "float16" in compute_types else sorted(compute_types)[-1]
    return {"available": True, "reason": "", "device": "cuda", "compute": compute}


def _cuda_available():
    """CUDA 是否真的可用：兼容旧调用方，复用同一套探测。"""
    try:
        return bool(probe_cuda()["available"])
    except Exception:
        return False


def _read_device_setting():
    """读取全局转写设备设置；App 层不可用时返回 None（保持旧配置行为）。"""
    try:
        import db
        value = db.get_setting("asr_device", None)
    except Exception:
        return None
    return value if value in _DEVICE_CHOICES else None


def _local_conf(asr_conf):
    """把全局 asr_device 注入本地配置；显式传入的 asr_device 优先。"""
    conf = dict(asr_conf.get("local") or {})
    if "asr_device" not in conf:
        setting = _read_device_setting()
        if setting:
            conf["asr_device"] = setting
    return conf


def _prepare_hf_env(conf, models_dir):
    """按配置设置 HuggingFace 下载源；未配置时保留环境变量或官方默认值。

    不再无条件写死第三方镜像：只有用户显式配置 hf_endpoint（或环境变量
    HF_ENDPOINT）时才使用镜像，否则使用 huggingface.co 官方源。
    """
    endpoint = (conf.get("hf_endpoint") or "").strip()
    if endpoint:
        os.environ["HF_ENDPOINT"] = endpoint
    os.environ.setdefault("HF_HOME", models_dir)
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")


def decode_audio_pcm16_float32(audio_path):
    """直接把标准 16k/单声道/16-bit PCM WAV 读成 float32 波形。

    本项目音频统一由 ffmpeg 产出 audio.16k.wav；这类文件用标准库 wave +
    numpy 即可解码，完全绕过 PyAV（及其内置的 GPL libx264/libx265 组件）。
    非 16k/非单声道/非 16-bit 的音频返回 None，由调用方回退传文件路径。
    """
    if _np is None:
        return None
    try:
        import wave
    except ImportError:
        return None
    try:
        with wave.open(audio_path, "rb") as wav:
            if (wav.getnchannels() != 1 or wav.getframerate() != 16000
                    or wav.getsampwidth() != 2 or wav.getcomptype() != "NONE"):
                return None
            raw = wav.readframes(wav.getnframes())
    except (wave.Error, EOFError, OSError, ValueError, TypeError):
        return None
    if not raw:
        return None
    data = _np.frombuffer(raw, dtype="<i2").astype(_np.float32) / 32768.0
    return data if data.size else None


# 字幕断句标点：句末（。！？；!?;）+ 从句（，、），在自然边界断句而非短语中途。
# 字幕断句标点：优先句末（。！？；!?;），次选从句（，、,），在自然边界断句而非短语中途。
_SENTENCE_END_PUNCT = "。！？；!?;"
_CLAUSE_BREAK_PUNCT = "，、,"
_SUB_BREAK_PUNCT = _SENTENCE_END_PUNCT + _CLAUSE_BREAK_PUNCT
_DEFAULT_ZH_PUNCT_PROMPT = "以下是普通话的句子，带有规范的中文标点符号。你好，今天我们来聊聊这个话题，你觉得呢？"
_TRAILING_PARTICLES = frozenset("了着过呢吗吧啊呀嘛啦的")

_DIRTY_URL_RE = re.compile(r"(?:https?|ftp)://|^www\.|\.[a-z]{2,4}/", re.I)
_DIRTY_PATH_RE = re.compile(r"^[A-Za-z]:\\|^/(?:Users|home|tmp|var|etc)/")
_DIRTY_LICENSE_RE = re.compile(
    r"^(?:CC\s+BY|BY-NC|BY-SA|MIT\s+License|Apache[- ]2\.0|GPL|LGPL|BSD-\d)", re.I)
_REPLACE_PAIR_RE = re.compile(r"^(.+?)\s*(?:=>|->|＝＞|→)\s*(.+?)$")
_BV_ID_RE = re.compile(r"^(?:BV[0-9A-Za-z]{8,}|av\d+)$")
_TITLE_LATIN_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z][A-Za-z0-9._+-]{1,23}(?![A-Za-z0-9])")
_TITLE_STOPWORDS = frozenset({
    "the", "and", "for", "with", "this", "that", "from", "into", "your", "you",
    "are", "was", "were", "have", "has", "not", "but", "how", "what", "why",
    "all", "new", "top", "best", "full", "free", "pro", "max", "mini", "plus",
    "video", "audio", "mp4", "mkv", "wav", "jpg", "png", "http", "https", "www",
    "com", "cn", "org", "net", "html", "vs", "ep", "part", "vol", "hd", "4k",
})


def is_dirty_term(term):
    """过滤会污染 Whisper 解码或无意义的脏热词（网址、本机路径、许可协议、纯数字/符号、超长句）。"""
    text = str(term or "").strip()
    if not text or text.startswith("#"):
        return True
    pair = _REPLACE_PAIR_RE.match(text)
    if pair:
        wrong, right = pair.group(1).strip(), pair.group(2).strip()
        if not wrong or not right or wrong == right:
            return True
        if _DIRTY_URL_RE.search(wrong) or _DIRTY_URL_RE.search(right):
            return True
        return False
    if len(text) > 40:
        return True
    if _DIRTY_URL_RE.search(text) or _DIRTY_PATH_RE.search(text):
        return True
    if _DIRTY_LICENSE_RE.search(text):
        return True
    if all(ch.isdigit() or not ch.isalnum() for ch in text):
        return True
    if len(text) == 1 and text.isascii():
        return True
    return False


def parse_terms(lines):
    """把热词行解析为 (plain_terms, replacement_rules)，自动清洗脏条目与去重。

    支持：
    - 普通专名（如 `ComfyUI`、`DeepSeek`）：按视频相关性注入 prompt + 事后大小写/空格规范化；
    - 精确纠错对（如 `Cano => Kano`、`抽正 => 抽帧`）：仅用于转写后精确替换，零误伤且不污染解码。
    """
    plain, rules = [], []
    seen_plain, seen_rules = set(), set()
    for raw in lines or []:
        for line in str(raw or "").splitlines():
            text = line.strip()
            if is_dirty_term(text):
                continue
            pair = _REPLACE_PAIR_RE.match(text)
            if pair:
                wrong, right = pair.group(1).strip(), pair.group(2).strip()
                rkey = wrong.casefold()
                if rkey not in seen_rules:
                    seen_rules.add(rkey)
                    rules.append((wrong, right))
                pkey = right.casefold()
                if not is_dirty_term(right) and pkey not in seen_plain:
                    seen_plain.add(pkey)
                    plain.append(right)
                continue
            pkey = text.casefold()
            if pkey not in seen_plain:
                seen_plain.add(pkey)
                plain.append(text)
    rules.sort(key=lambda item: len(item[0]), reverse=True)
    return plain, rules


def _extract_title_terms(video_context, limit=4):
    """从当前视频标题（首行）提取干净的专名（如 Visa、Kano、ComfyUI），跳过 BV 号与常用词。"""
    if not video_context:
        return []
    title_line = str(video_context).splitlines()[0].strip()
    if not title_line:
        return []
    out, seen = [], set()
    for m in _TITLE_LATIN_RE.finditer(title_line):
        tok = m.group(0).strip("._+-")
        low = tok.lower()
        if (len(tok) < 2 or low in _TITLE_STOPWORDS or _BV_ID_RE.match(tok)
                or tok.isdigit() or _DIRTY_URL_RE.search(tok)):
            continue
        if low not in seen:
            seen.add(low)
            out.append(tok)
            if len(out) >= limit:
                break
    return out


def select_prompt_terms(plain_terms, video_context=None, max_terms=6, max_chars=55):
    """按视频上下文筛选真正相关的少量专名进入 initial_prompt，杜绝跨领域热词污染解码。"""
    chosen, seen, total = [], set(), 0

    def _add(term):
        nonlocal total
        key = term.casefold()
        if key in seen or len(chosen) >= max_terms:
            return
        add_len = len(term) + (1 if chosen else 0)
        if total + add_len > max_chars:
            return
        seen.add(key)
        chosen.append(term)
        total += add_len

    if video_context is not None:
        ctx = str(video_context)
        ctx_low = ctx.casefold()
        ctx_compact = re.sub(r"\s+", "", ctx_low)
        for term in plain_terms or []:
            tlow = term.casefold()
            tcompact = re.sub(r"\s+", "", tlow)
            if (len(tcompact) >= 2 and (tlow in ctx_low or (len(tcompact) >= 4 and tcompact in ctx_compact))):
                _add(term)
        for tok in _extract_title_terms(ctx, limit=4):
            _add(tok)
        return chosen

    # 未传 video_context（如底层直调或单元测试）：保持向后兼容，按字符上限取前排清洗后的词
    for term in plain_terms or []:
        _add(term)
    return chosen


def _compile_term_corrector(plain_terms, replacement_rules):
    """预编译事后纠错规则：显式 `错词 => 正词` + 英文/驼峰专名规范化（零误伤）。"""
    compiled = []
    for wrong, right in replacement_rules or []:
        if wrong.isascii():
            pat = re.compile(r"(?<![A-Za-z0-9])" + re.escape(wrong) + r"(?![A-Za-z0-9])", re.I)
            compiled.append((pat, right))
        else:
            compiled.append((wrong, right))

    seen_canon = set()
    for term in sorted(plain_terms or [], key=len, reverse=True):
        if len(term) < 3 or not any("A" <= c <= "z" for c in term):
            continue
        # 仅规范含大写或特殊符号的专名（如 ComfyUI、DeepSeek、Visa、AGENTS.md），跳过纯小写普通词
        if term.islower() and term.isalpha():
            continue
        key = term.casefold()
        if key in seen_canon:
            continue
        seen_canon.add(key)
        # 支持驼峰专名中间被 Whisper 插空格（如 Comfy UI -> ComfyUI、Deep Seek -> DeepSeek）
        camel_parts = re.findall(r"[A-Z]+[a-z0-9]*|[a-z0-9]+|[^A-Za-z0-9]+", term)
        if len(camel_parts) >= 2 and all(p.isalnum() for p in camel_parts):
            expr = r"\s*".join(re.escape(p) for p in camel_parts)
        else:
            expr = re.escape(term)
        pat = re.compile(r"(?<![A-Za-z0-9])" + expr + r"(?![A-Za-z0-9])", re.I)
        compiled.append((pat, term))
    return compiled


def apply_term_corrections(text, plain_terms=None, replacement_rules=None, _compiled=None):
    """对转写产出的单段文本做确定性专名纠错（100% 在解码后执行，永不伤标点与速度）。"""
    if not text:
        return text
    rules = _compiled if _compiled is not None else _compile_term_corrector(
        plain_terms, replacement_rules)
    out = text
    for matcher, target in rules:
        if isinstance(matcher, str):
            if matcher in out:
                out = out.replace(matcher, target)
        else:
            out = matcher.sub(target, out)
    return out


def _make_part(wlist):
    text = "".join(w["word"] for w in wlist).strip()
    if not wlist or not text:
        return None
    return {"start": round(wlist[0]["start"], 3),
            "end": round(wlist[-1]["end"], 3), "text": text}


def _split_words(wlist, offset):
    """按累计字符数把词列表切成 head/tail，整词不拆（head 总长 ≤ offset）。"""
    head, tail, acc = [], [], 0
    for w in wlist:
        if acc + len(w["word"]) <= offset:
            head.append(w)
            acc += len(w["word"])
        else:
            tail.append(w)
    return head, tail


_JIEBA = None


def _get_jieba():
    global _JIEBA
    try:
        if _JIEBA is None:
            import logging as _logging
            import jieba
            jieba.setLogLevel(_logging.ERROR)
            jieba.initialize()
            _JIEBA = jieba
        return _JIEBA
    except Exception:           # noqa: BLE001 - 分词失败不影响断句主流程
        return None


def _jieba_boundaries(text):
    """中文分词词边界（字符偏移），供整词断句；jieba 不可用时静默回退。"""
    if not text:
        return []
    jb = _get_jieba()
    if jb is None:
        return []
    try:
        bounds, acc = [], 0
        for word in jb.cut(text):
            acc += len(word)
            bounds.append(acc)
        return bounds
    except Exception:           # noqa: BLE001 - 分词失败不影响断句主流程
        return []


def _splits_ascii_token(full_text, offset):
    """判断 offset 是否落在连续英文单词或数字/小数内部（禁止切出 C|omfy 或 77.|0）。"""
    if offset <= 0 or offset >= len(full_text):
        return False
    left, right = full_text[offset - 1], full_text[offset]
    if left.isascii() and right.isascii():
        if left.isalnum() and right.isalnum():
            return True
        if (left == "." and right.isdigit()) or (right == "." and left.isdigit()):
            return True
    return False


def _best_break_offset(cur, cur_text, min_chars, next_word=""):
    """超预算时的分级最佳断点：句末标点 > 从句标点/空格/停顿 > 联合分词词边界。

    联合 `cur_text + next_word` 计算词边界，避免因盲视下词把「下载」「回到」
    「Comfy」等词从中间劈成两半。返回 head 的字符偏移（≥min_chars 且 < len(cur_text)）。
    """
    full_text = cur_text + (next_word or "")
    limit = len(cur_text)

    def _pick(cands):
        valid = [c for c in cands
                 if min_chars <= c < limit and not _splits_ascii_token(full_text, c)]
        return max(valid) if valid else -1

    # 1. 最优先：句末标点（。！？；!?;）
    sent_cands = []
    for ch in _SENTENCE_END_PUNCT:
        idx = cur_text.rfind(ch)
        if idx >= 0:
            sent_cands.append(idx + 1)
    best = _pick(sent_cands)
    if best > 0:
        return best

    # 2. 次优先：从句标点（，、,）、空格、词间明显停顿
    clause_cands = []
    for ch in [" "] + list(_CLAUSE_BREAK_PUNCT):
        idx = cur_text.rfind(ch)
        if idx >= 0:
            clause_cands.append(idx + 1)
    acc = 0
    for i in range(1, len(cur)):
        acc += len(cur[i - 1]["word"])
        if cur[i]["start"] - cur[i - 1]["end"] >= 0.08:
            clause_cands.append(acc)
    best = _pick(clause_cands)
    if best > 0:
        return best

    # 3. 兜底：结合下词一起分词的词边界，确保整词不拆
    return _pick(_jieba_boundaries(full_text))


def _is_cjk_char(ch):
    return bool(ch) and "\u4e00" <= ch <= "\u9fff"


def _snap_moved_word_time(moved, prev_words, next_words):
    """若被前段吸走的孤字与下一段间存在异常大静音，把时间戳对齐到下一段真实起播前。"""
    if not next_words:
        return
    nxt_start = next_words[0]["start"]
    if nxt_start - moved["end"] >= 0.35:
        floor = prev_words[-1]["end"] if prev_words else 0.0
        moved["start"] = round(max(floor, nxt_start - 0.18), 3)
        moved["end"] = round(nxt_start, 3)


def _repair_split_word_boundaries(part_words, max_chars):
    """后处理修复跨段被劈开的词：
    1) 英文/数字词被劈开（如 ...炸全家C | omfy → ...炸全家 | Comfy）；
    2) Whisper 词时间戳错位把下一句首字吸到停顿前（如 ...视频下 | 载完成 → ...视频 | 下载完成）。
    """
    if len(part_words) < 2:
        return part_words
    jb = _get_jieba()
    punct_end = _SUB_BREAK_PUNCT + ".。:：\"”'’）)]】》"

    for i in range(len(part_words) - 1):
        prev_w = part_words[i]
        next_w = part_words[i + 1]
        if len(prev_w) < 2 or not next_w:
            continue
        prev_text = "".join(w["word"] for w in prev_w)
        next_text = "".join(w["word"] for w in next_w)
        if not prev_text or not next_text:
            continue
        if prev_text[-1] in punct_end or prev_text[-1].isspace():
            continue

        # 1) 修复英文词被从中间劈开（例如 C | omfy）
        next_lead = next_text.lstrip()
        if (prev_text[-1].isascii() and prev_text[-1].isalpha()
                and next_lead and next_lead[0].isascii() and next_lead[0].isalpha()):
            moved_tokens = []
            while (len(prev_w) > 1
                   and prev_w[-1]["word"].isascii()
                   and prev_w[-1]["word"].isalpha()
                   and len(next_text) + sum(len(x["word"]) for x in moved_tokens) + len(prev_w[-1]["word"]) <= max_chars + 6):
                moved_tokens.append(prev_w.pop())
            if moved_tokens:
                moved_tokens.reverse()
                for tok in reversed(moved_tokens):
                    _snap_moved_word_time(tok, prev_w, next_w)
                    next_w.insert(0, tok)
                continue

        # 2) 修复中文双字/多字词首字被吸到上段尾（如 视频下|载完成、复制链接回|到提取台）
        if jb is None:
            continue
        last_tok = prev_w[-1]["word"]
        last_stripped = last_tok.strip()
        if (not last_stripped or len(last_stripped) > 2
                or not all(_is_cjk_char(c) for c in last_stripped)):
            continue
        if not next_lead or not _is_cjk_char(next_lead[0]):
            continue
        if len(next_text) + len(last_tok) > max_chars + 4:
            continue
        tail_ctx = prev_text[-6:]
        head_ctx = next_text[:6]
        cut_pos = len(tail_ctx)
        try:
            tokens = list(jb.cut(tail_ctx + head_ctx))
        except Exception:
            continue
        pos = 0
        split_inside = False
        for tok in tokens:
            tok_end = pos + len(tok)
            if pos < cut_pos < tok_end:
                # 只有当移除上段末尾单个 token 恰好落在完整词首边界时才移动
                if cut_pos - pos == len(last_stripped):
                    split_inside = True
                break
            pos = tok_end
        if split_inside:
            moved = prev_w.pop()
            _snap_moved_word_time(moved, prev_w, next_w)
            next_w.insert(0, moved)
            continue

        # 3) 逗号/顿号后仅剩 1 个孤立汉字且紧接下一段（如「...逐句对应,在 | 设置里...」），
        #    该单字通常是下句介词/主语被 Whisper 错配到停顿前，移回下段开头。
        if (len(prev_w) >= 3 and len(last_stripped) == 1
                and _is_cjk_char(last_stripped)
                and prev_w[-2]["word"].rstrip()
                and prev_w[-2]["word"].rstrip()[-1] in _CLAUSE_BREAK_PUNCT):
            moved = prev_w.pop()
            _snap_moved_word_time(moved, prev_w, next_w)
            next_w.insert(0, moved)
            continue

        # 4) 禁止以句尾/结构助词开头（如「...跟AI讲 | 了卡帕西...」「...鼻青脸肿 | 的塑料卡片...」）：
        #    无明显停顿时把句首单个助词归回上段末尾。
        first_tok = next_w[0]["word"]
        first_stripped = first_tok.strip()
        if (len(next_w) >= 2 and len(first_stripped) == 1
                and first_stripped in _TRAILING_PARTICLES
                and next_w[0]["start"] - prev_w[-1]["end"] < 0.35
                and len(prev_text) + len(first_tok) <= max_chars + 4):
            moved = next_w.pop(0)
            prev_w.append(moved)

    return [wlist for wlist in part_words if wlist]


def _sentence_units(text):
    """按句末标点切句，但保护小数/版本号：前后皆数字的点（77.0 / V4.1）不作
    句末；英文句点仅在后面是空白或结尾时才断句。避免把数字拆到相邻两段。"""
    units, buf = [], []
    n = len(text)
    for i, ch in enumerate(text):
        buf.append(ch)
        if ch in "。！？；!?;":
            units.append("".join(buf))
            buf = []
        elif ch == ".":
            prev = text[i - 1] if i > 0 else ""
            nxt = text[i + 1] if i + 1 < n else ""
            if prev.isdigit() and nxt.isdigit():
                continue
            if nxt == "" or nxt.isspace():
                units.append("".join(buf))
                buf = []
    if buf:
        units.append("".join(buf))
    return [unit for unit in units if unit]


def _hard_split_text(text, max_chars):
    """单个句子仍超长时均衡切分：先按预算算出份数与均衡目标长度，再优先在
    逗号/空格处断开，否则按目标长度硬切。避免贪心切出「满预算+极小尾巴」，
    且硬切点不得落在小数/版本号中间。"""
    total = len(text)
    if total <= max_chars:
        return [text]
    num_parts = (total + max_chars - 1) // max_chars
    target = (total + num_parts - 1) // num_parts
    parts, rest = [], text
    while len(rest) > target:
        window = rest[:target]
        cut = max((window.rfind(ch) for ch in "，,、；;：: \t"), default=-1)
        cut = target if cut < target // 2 else cut + 1
        # 切点若落在小数/版本号中间，右移越过该数字，保持数字完整。
        guard = 0
        while cut < len(rest) and guard < 8:
            left = rest[cut - 1] if cut > 0 else ""
            right = rest[cut]
            if (left == "." and right.isdigit()) or (right == "." and left.isdigit()):
                cut += 1
                guard += 1
            else:
                break
        parts.append(rest[:cut])
        rest = rest[cut:]
    if rest:
        parts.append(rest)
    return parts


def _split_text_by_chars(text, max_chars):
    units = _sentence_units(text)
    total = sum(len(unit) for unit in units)
    if total <= max_chars:
        return [text]
    # 均衡目标：按份数把总长摊平，使各段近似等长，而不是贪心填满预算后
    # 留下极小尾巴（拆分不规则的主要来源）。句子单元仍优先整段保留。
    num_parts = (total + max_chars - 1) // max_chars
    target = (total + num_parts - 1) // num_parts
    parts, current = [], ""
    for unit in units:
        if len(unit) > max_chars:
            if current:
                parts.append(current)
                current = ""
            parts.extend(_hard_split_text(unit, max_chars))
        elif current and len(current) + len(unit) > target:
            parts.append(current)
            current = unit
        else:
            current += unit
    if current:
        parts.append(current)
    return parts or [text]


def refine_segments(segments, max_chars=80, max_duration=15.0):
    """对超长字幕段做语义二次断句，并按字符比例平滑拆分时间戳。

    - 只在文本长度 > max_chars 时切分；短段原样返回（保持向后兼容）。
    - 优先在中文/英文句末标点（。！？；.!?;）处断开，单句仍过长时再按
      逗号/空格/字符硬切，避免出现无法阅读的超长块。
    - 每个子段继承原段的其它字段（speaker 等），时间轴首尾严格对齐原段。
    """
    try:
        max_chars = int(max_chars)
    except (TypeError, ValueError):
        max_chars = 80
    if max_chars < 1:
        max_chars = 80
    # max_duration 保留在签名中供调用方配置；当前只按字符预算触发断句，
    # 短句不会因为时长被强行拆开。

    refined = []
    for seg in segments or []:
        if not isinstance(seg, dict):
            refined.append(seg)
            continue
        text = seg.get("text") or ""
        try:
            start = float(seg.get("start") or 0.0)
            end = float(seg.get("end") or start)
        except (TypeError, ValueError):
            start, end = 0.0, 0.0
        if end < start:
            end = start
        # 文本本身必须超过字符预算才切分，短句不会被时长强行拆开；
        # max_duration 保留为调用方未来的时长上限开关。
        too_long = len(text) > max_chars
        parts = _split_text_by_chars(text, max_chars) if too_long else [text]
        if len(parts) <= 1:
            item = dict(seg)
            item["start"] = round(start, 3)
            item["end"] = round(end, 3)
            refined.append(item)
            continue

        total_chars = sum(len(part) for part in parts) or 1
        cursor = start
        consumed = 0
        duration = end - start
        for index, part in enumerate(parts):
            consumed += len(part)
            if index == len(parts) - 1:
                part_end = end
            else:
                part_end = round(start + duration * (consumed / total_chars), 3)
                if part_end <= cursor:
                    part_end = min(end, round(cursor + 0.001, 3))
            item = dict(seg)
            item["start"] = round(cursor, 3)
            item["end"] = round(part_end, 3)
            item["text"] = part
            refined.append(item)
            cursor = part_end
    return refined


def segment_by_words(words, max_chars=40, max_duration=7.0, pause_gap=0.6):
    """按词时间戳 + 自然停顿精确断句。

    断句依据：句末标点（。！？；!?;，不含英文句点以保护小数）→ 词间停顿
    ≥ pause_gap → 字符/时长预算。时间戳取词的真实 start/end，不再按字符比例
    估算；按词边界切分使小数/版本号天然完整。words: [{"word","start","end"}]。
    """
    try:
        max_chars = int(max_chars)
    except (TypeError, ValueError):
        max_chars = 80
    if max_chars < 1:
        max_chars = 80
    try:
        max_duration = float(max_duration)
    except (TypeError, ValueError):
        max_duration = 15.0
    if max_duration <= 0:
        max_duration = 15.0
    try:
        pause_gap = float(pause_gap)
    except (TypeError, ValueError):
        pause_gap = 0.6
    # 最小段长：句末标点（。！？；）≥6 字即可自然断句；停顿/逗号仍保持最小段长防碎段。
    min_chars = max(12, max_chars // 4)
    sent_min_chars = min(6, min_chars)
    clause_min_chars = max(min_chars, (max_chars * 2) // 3)
    part_words, cur, cur_text = [], [], ""
    cur_start = None
    prev_end = None

    def flush():
        nonlocal cur, cur_text, cur_start
        text = cur_text.strip()
        if cur and text:
            part_words.append(list(cur))
        cur, cur_text, cur_start = [], "", None

    for w in words or []:
        word = w.get("word") or ""
        if not word:
            continue
        try:
            ws = float(w.get("start") or 0.0)
            we = float(w.get("end") or ws)
        except (TypeError, ValueError):
            continue
        if we < ws:
            we = ws
        if cur and prev_end is not None:
            gap = ws - prev_end
            if gap >= pause_gap and len(cur_text.strip()) >= min_chars:
                flush()
        if cur and (len(cur_text) + len(word) > max_chars
                    or we - cur_start > max_duration):
            # 超字符/时长预算时结合 incoming word 回溯到自然边界断刀，
            # 整词留到下一段，避免把词首切到上一段尾。
            off = _best_break_offset(cur, cur_text, min_chars, next_word=word)
            if off > 0:
                head, tail = _split_words(cur, off)
                if head and "".join(x["word"] for x in head).strip():
                    part_words.append(head)
                cur = tail
                cur_text = "".join(x["word"] for x in cur)
                cur_start = cur[0]["start"] if cur else None
            else:
                flush()
        if cur_start is None:
            cur_start = ws
        cur.append({"word": word, "start": ws, "end": we})
        cur_text += word
        prev_end = we
        stripped = cur_text.strip()
        if stripped:
            last_ch = stripped[-1]
            if last_ch in _SENTENCE_END_PUNCT and len(stripped) >= sent_min_chars:
                flush()
            elif last_ch in _CLAUSE_BREAK_PUNCT and len(stripped) >= clause_min_chars:
                flush()
    flush()
    part_words = _repair_split_word_boundaries(part_words, max_chars)
    parts = [p for p in (_make_part(wl) for wl in part_words) if p]
    # 字符预算硬切可能留下极小尾巴（也切开英文词）：把过短尾段并入前一段。
    # 合并必须仍满足字符/时长预算——否则被拉长的词尾时间戳（whisper 把末词
    # 对齐到跨静音的段尾）会经合并继承进前段，击穿 max_duration/max_chars。
    merge_min = max(5, min_chars // 3)
    merged = []
    for part in parts:
        if merged and len(part["text"]) < merge_min:
            prev = merged[-1]
            new_len = len(prev["text"]) + len(part["text"])
            new_dur = part["end"] - prev["start"]
            if new_len <= max_chars and new_dur <= max_duration:
                prev["text"] += part["text"]
                prev["end"] = part["end"]
                continue
        merged.append(part)
    # 词时间戳可能相邻重叠（whisper 对 BPE 子词给出的 end/start 交错）：
    # 把前段 end 钳到后段 start，避免两条字幕同时显示。
    for i in range(len(merged) - 1):
        nxt_start = merged[i + 1]["start"]
        if merged[i]["end"] > nxt_start:
            merged[i]["end"] = round(max(merged[i]["start"], nxt_start), 3)
    return merged


_MODEL_CACHE = {}          # (model_source, device, compute, dir) -> WhisperModel
_BATCHED_CACHE = {}        # (id(model), id(BatchedPipelineCls)) -> BatchedInferencePipeline
_MODEL_LOCK = threading.Lock()


def _is_model_access_error(exc):
    """是否本地模型缺失/下载/缓存解析类错误。

    这类错误发生在 ctranslate2 初始化 CUDA 之前，与显卡无关，不能标成
    「CUDA 初始化失败」再回退 CPU（回退后同样必然失败）。
    """
    module = type(exc).__module__ or ""
    name = type(exc).__name__
    if name in ("LocalEntryNotFoundError", "IncompleteSnapshotError",
                "OfflineModeIsEnabled", "HfHubHTTPError",
                "RepositoryNotFoundError", "RevisionNotFoundError",
                "GatedRepoError", "EntryNotFoundError"):
        return True
    if module.startswith(("huggingface_hub", "httpx", "httpcore")):
        return True
    return isinstance(exc, (ConnectionError, TimeoutError,
                            urllib.error.URLError))


def _resolve_local_model_source(model_name, models_dir):
    """优先把已缓存的 HF 模型解析成本地 snapshot 目录。

    直接把目录交给 WhisperModel 可绕开 snapshot_download 对 refs/main 与
    在线解析的依赖（离线、缓存缺 refs/main 或仓库重命名时不再报找不到
    snapshot / 去连 HuggingFace）。没有本地缓存时保持原模型名，由
    faster-whisper 按需下载。
    """
    try:
        import model_manager
    except Exception:
        return model_name
    try:
        model_manager.ensure_local_transcription_refs(models_dir)
    except Exception:
        pass
    try:
        snapshot = model_manager.resolve_local_transcription_model(
            models_dir, model_name)
    except Exception:
        snapshot = ""
    return snapshot or model_name


def transcribe_local(audio_path, conf, models_dir, on_segment=None, should_stop=None,
                     on_status=None, on_device_fallback=None):
    """on_segment(seg, idx) 在每段产出时立即回调，用于实时推送。

    should_stop: 可选取消谓词，每消费一段前调用；返回真值时关闭段生成器并抛 ASRCancelled。
    """
    _setup_cuda_dlls()
    _prepare_hf_env(conf, models_dir)

    try:
        import faster_whisper as _fw_mod
        WhisperModel = _fw_mod.WhisperModel
        BatchedInferencePipeline = getattr(_fw_mod, "BatchedInferencePipeline", None)
    except ImportError as e:
        raise ASRConfigError(f"未安装 faster-whisper: {e}")

    # 术语表（terms.txt / conf.hotwords）改作 initial_prompt 注入，而非 faster-whisper
    # 的 hotwords：实测 hotwords 会偏置解码、压制标点（任意语言/长度标点→0），全量时
    # 还与前文叠加超 448 token 崩溃；initial_prompt 作为上下文提示与 cond_prev=True
    # 共存，反而大幅提升标点与专名识别（240s 样本标点 18→109，专名 MiniMax 识别正确）。
    raw_term_lines = []
    if conf.get("hotwords"):
        raw_term_lines.extend(str(conf.get("hotwords")).splitlines())
    term_file = conf.get("term_file")
    if term_file and not os.path.isabs(term_file):
        term_file = os.path.join(BASE, term_file)   # 第2批-4：相对路径基于项目根
    if term_file and os.path.isfile(term_file):
        with open(term_file, encoding="utf-8-sig") as f:
            raw_term_lines.extend(f.read().splitlines())
    plain_terms, replacement_rules = parse_terms(raw_term_lines)
    video_context = conf.get("video_context")
    title_terms = _extract_title_terms(video_context, limit=4) if video_context else []
    compiled_corrector = _compile_term_corrector(
        plain_terms + title_terms, replacement_rules)

    # 三层解耦：
    # 1) 若显式传入完整自然句子作 hotwords（含中文句末标点），原样保留；
    # 2) 否则只按当前视频上下文（video_context）筛选真正命中的少量专名（≤6 词、≤55 字）
    #    放在 prompt 前部，末尾始终以自然中文标点句收尾，杜绝无关热词污染解码与吞标点；
    # 3) 全量热词表 + 「错词 => 正词」在解码后由 compiled_corrector 确定性纠错，100% 生效。
    explicit_hotwords = str(conf.get("hotwords") or "").strip()
    _lang_hint = str(conf.get("language") or "").strip().lower()
    _want_zh_punct = bool(conf.get("punctuation_prompt", True)) and (
        not _lang_hint or _lang_hint.startswith("zh")
    )
    _max_prompt_chars = 150
    if explicit_hotwords and any(ch in explicit_hotwords for ch in "。！？"):
        terms_prompt = explicit_hotwords
    else:
        prompt_terms = select_prompt_terms(
            plain_terms, video_context=video_context, max_terms=6, max_chars=55)
        if _want_zh_punct:
            if prompt_terms:
                terms_prompt = f"常见术语：{'、'.join(prompt_terms)}。{_DEFAULT_ZH_PUNCT_PROMPT}"
            else:
                terms_prompt = _DEFAULT_ZH_PUNCT_PROMPT
        else:
            terms_prompt = " ".join(prompt_terms)
    if len(terms_prompt) > _max_prompt_chars:
        _kept, _len = [], 0
        for _term in terms_prompt.split():
            _add = len(_term) + (1 if _kept else 0)
            if _len + _add > _max_prompt_chars:
                break
            _kept.append(_term)
            _len += _add
        terms_prompt = " ".join(_kept)

    # asr_device 是用户设置（auto/cpu/cuda），语义严格；device 是 config.json 的
    # 旧技术键，保留原有“不可用即回退”的兼容行为，避免老配置升级后直接失败。
    strict = "asr_device" in conf
    raw_device = conf.get("asr_device") if strict else conf.get("device")
    requested_device = str(raw_device or "auto").strip().lower()
    if requested_device not in _DEVICE_CHOICES:
        requested_device = "auto" if strict else "cuda"
    fallback_from = None
    fallback_reason = None
    probe = None

    if requested_device == "cpu":
        # 强制 CPU 时固定 int8：config.json 的技术默认 compute_type 常为 float16，
        # 直接沿用会在 CPU 上加载失败。
        device, compute = "cpu", "int8"
    elif not _cuda_available():
        # GPU 不可用：auto 自动回退 CPU；强制 cuda 则给出可操作错误，绝不悄悄回退。
        if strict:
            try:
                probe = probe_cuda()
            except Exception:
                probe = None
        reason = ((probe or {}).get("reason")
                  or "CUDA 不可用（未检测到可用的 NVIDIA CUDA 设备）")
        if strict and requested_device == "cuda":
            raise ASRConfigError(
                f"已强制使用 GPU（asr_device=cuda），但 CUDA 不可用：{reason}。"
                "请更新显卡驱动并安装匹配的 CUDA/cuDNN 运行库，"
                "或在设置中把「转写设备」改为 auto 或 cpu")
        fallback_from = "cuda"
        if strict:
            fallback_reason = reason
            _notify_status(on_status,
                           f"GPU 不可用（{reason}），已自动使用 CPU（int8）")
        else:
            fallback_reason = ("未检测到可用的 NVIDIA CUDA 设备"
                               if requested_device == "cuda" else "CUDA 不可用")
            _notify_status(on_status,
                           "未检测到可用的 CUDA 设备，已自动回退到 CPU（int8）")
        device, compute = "cpu", "int8"
    elif strict:
        try:
            probe = probe_cuda()
        except Exception:
            probe = None
        device = "cuda"
        compute = conf.get("compute_type") or (
            (probe or {}).get("compute") or "float16")
    else:
        # 旧配置：auto 交给 ctranslate2 自行选择，cuda 直接用 GPU。
        device = requested_device
        compute = conf.get("compute_type") or "float16"

    model_name = conf.get("model", "large-v3")
    model_source = _resolve_local_model_source(model_name, models_dir)

    def _model_access_message(exc):
        return (
            f"本地转写模型 {model_name} 不可用：未在本地模型目录"
            f"（{models_dir}）找到完整缓存，且无法从 HuggingFace 获取"
            f"（{exc}）。请检查网络后重试，或先在「模型与 API」中"
            "下载本地转写模型")

    def _load_model(dev, comp):
        # 模型常驻：首次加载约数秒，之后同配置任务直接复用，首段延迟大幅下降
        cache_key = (model_source, dev, comp, models_dir)
        with _MODEL_LOCK:
            model = _MODEL_CACHE.get(cache_key)
            if model is None:
                model = WhisperModel(model_source, device=dev,
                                     compute_type=comp, download_root=models_dir)
                _MODEL_CACHE[cache_key] = model
        return model

    t0 = time.time()
    try:
        model = _load_model(device, compute)
    except Exception as e:
        if _is_model_access_error(e):
            raise ASRRequestError(_model_access_message(e)) from e
        if strict and requested_device == "cuda":
            raise ASRConfigError(
                f"已强制使用 GPU（asr_device=cuda），但本地模型加载失败：{e}。"
                "请检查显卡驱动与 CUDA/cuDNN 运行库，"
                "或在设置中把「转写设备」改为 auto 或 cpu") from e
        if device in ("cuda", "auto"):
            fallback_from = fallback_from or "cuda"
            fallback_reason = f"CUDA 初始化失败：{e}"
            _notify_status(on_status,
                           "CUDA 初始化失败，已自动回退到 CPU（int8）继续转写")
            if on_device_fallback is not None:
                on_device_fallback()
            device, compute = "cpu", "int8"
            try:
                model = _load_model(device, compute)
            except Exception as cpu_error:
                if _is_model_access_error(cpu_error):
                    raise ASRRequestError(
                        _model_access_message(cpu_error)) from cpu_error
                raise ASRRequestError(
                    f"本地模型加载失败（cpu/int8）：{cpu_error}")
        else:
            raise ASRRequestError(f"本地模型加载失败（{device}/{compute}）：{e}")

    t1 = time.time()
    # 默认恢复第一代解码行为：condition_on_previous_text=True。实测（240s 真实
    # 样本）独立窗口(False)会丢跨窗上下文，标点显著减少（前段 5 vs 18）、内容更碎。
    # True 维持上下文连贯，复读由上下文抑制，无需额外重复惩罚。术语表改作
    # initial_prompt（见上）后与上下文共存，不再需要「热词/上下文二选一」清热词。
    condition_on_previous = bool(conf.get("condition_on_previous_text", True))
    # 重复抑制默认关闭（与第一代一致）：condition_on_previous_text=True 已用上下文
    # 防跨窗复读；实测重复惩罚+n-gram 阻断会压制重复出现的标点 token、降低标点密度
    # （前段 18→12），并在含背景音乐语段诱发提前终止丢内容。仍可经 config 显式开启
    # （repetition_penalty>1.0 / no_repeat_ngram_size>=2）应对个别噪声音段的段内循环。
    try:
        repetition_penalty = float(conf.get("repetition_penalty", 1.0))
    except (TypeError, ValueError):
        repetition_penalty = 1.0
    if repetition_penalty < 1.0:
        repetition_penalty = 1.0
    try:
        no_repeat_ngram_size = int(conf.get("no_repeat_ngram_size", 0))
    except (TypeError, ValueError):
        no_repeat_ngram_size = 0
    if no_repeat_ngram_size < 0:
        no_repeat_ngram_size = 0
    split_enabled = bool(conf.get("split_long_segments", True))
    # 对齐影视字幕规范：中文约 15-20 字/行、最多 2 行（一条 ≈40 字上限），
    # 单条最长 ~7s，阅读速度约 6-7 字/秒。可经 config 覆盖。
    max_chars = conf.get("max_segment_chars", 40)
    max_duration = conf.get("max_segment_duration", 7.0)
    pause_gap = conf.get("segment_pause_gap", 0.6)
    # 精确断句需要词时间戳：开启拆分时默认启用 word_timestamps，按词的真实
    # 时刻+停顿断句，取代按字符比例估算时间戳。可经配置显式关闭。
    word_timestamps = bool(conf.get("word_timestamps", split_enabled))
    kwargs = dict(
        language=conf.get("language") or None,
        beam_size=conf.get("beam_size", 5),
        vad_filter=bool(conf.get("vad", True)),
        condition_on_previous_text=condition_on_previous,
        word_timestamps=word_timestamps,
        repetition_penalty=repetition_penalty,
        no_repeat_ngram_size=no_repeat_ngram_size,
    )
    if kwargs["vad_filter"]:
        kwargs["vad_parameters"] = dict(min_silence_duration_ms=conf.get("min_silence_ms", 500))
    if terms_prompt:
        kwargs["initial_prompt"] = terms_prompt

    # 标准 16k 单声道 WAV 直接喂 float32 波形，完全绕过 PyAV（含 GPL 解码器）；
    # 其它格式仍回退传文件路径，由 faster-whisper 自行解码。
    audio_array = decode_audio_pcm16_float32(audio_path)
    model_input = audio_array if audio_array is not None else audio_path
    # GPU→CPU 重试会从头重新转写整段音频：已经回调落库的前缀绝不能再次
    # 推送，否则 segments 表按 (video_id, idx) 留下重复字幕。重试时跳过
    # 已推送的前缀、idx 顺延；返回值仍携带完整时间轴供分离/总结使用。
    emitted = []

    def _consume(seg_iter):
        segments = list(emitted)
        skip = len(emitted)
        seen = 0
        # 跨 whisper 段累积词：VAD 常把口语切成很短的段，逐段断句会碎成 2-8 字。
        # 先把短段的词拼起来，累积到约半预算或句末再统一断句，产出连贯字幕。
        pending = []
        pending_chars = 0
        merge_target = max(20, max_chars // 2)

        def emit_parts(parts):
            nonlocal seen
            for part in parts:
                if seen < skip:
                    seen += 1
                    continue
                if compiled_corrector and part.get("text"):
                    part = dict(part)
                    part["text"] = apply_term_corrections(
                        part["text"], _compiled=compiled_corrector)
                segments.append(part)
                if on_segment:
                    _emit_segment(on_segment, part, len(segments) - 1, "local")
                emitted.append(part)

        def flush_pending():
            nonlocal pending, pending_chars
            if pending:
                emit_parts(segment_by_words(pending, max_chars, max_duration,
                                            pause_gap))
            pending, pending_chars = [], 0

        # 关键：保持生成器懒消费，每产出一段立刻回调，而不是等全部完成
        iterator = iter(seg_iter)
        while True:
            if should_stop is not None and should_stop():
                _close_generator(seg_iter)
                raise ASRCancelled("本地字幕转写已取消")
            try:
                s = next(iterator)
            except StopIteration:
                break
            seg = {"start": round(s.start, 3), "end": round(s.end, 3),
                   "text": s.text.strip()}
            words = getattr(s, "words", None)
            if split_enabled and words:
                pending.extend({"word": w.word, "start": w.start, "end": w.end}
                               for w in words)
                pending_chars += len(seg["text"])
                ends_sentence = bool(seg["text"]) and seg["text"][-1] in _SENTENCE_END_PUNCT
                if pending_chars >= max_chars * 2 or (ends_sentence
                                                      and pending_chars >= merge_target):
                    flush_pending()
            else:
                flush_pending()
                if compiled_corrector and seg.get("text"):
                    seg["text"] = apply_term_corrections(
                        seg["text"], _compiled=compiled_corrector)
                parts = (refine_segments([seg], max_chars, max_duration)
                         if split_enabled else [seg])
                emit_parts(parts)
        flush_pending()
        return segments

    def _load_batched(mdl):
        if BatchedInferencePipeline is None:
            return None
        bkey = (id(mdl), id(BatchedInferencePipeline))
        with _MODEL_LOCK:
            pipe = _BATCHED_CACHE.get(bkey)
            if pipe is None:
                pipe = BatchedInferencePipeline(model=mdl)
                _BATCHED_CACHE[bkey] = pipe
        return pipe

    def _parse_batch_size():
        raw = conf.get("batch_size", 8)
        if isinstance(raw, bool):
            return 8
        try:
            val = int(raw)
        except (TypeError, ValueError):
            return 8
        return max(1, min(32, val))

    want_batched = (device == "cuda"
                    and bool(conf.get("batched", True))
                    and BatchedInferencePipeline is not None)
    batch_size = _parse_batch_size() if want_batched else None
    used_batched = False

    def _run_transcribe_once(mdl, use_batched):
        if use_batched:
            pipe = _load_batched(mdl)
            b_kwargs = {k: v for k, v in kwargs.items()
                        if k not in ("vad_filter", "condition_on_previous_text")}
            b_kwargs["batch_size"] = batch_size
            seg_iter, inf = pipe.transcribe(model_input, **b_kwargs)
            return _consume(seg_iter), inf
        seg_iter, inf = mdl.transcribe(model_input, **kwargs)
        return _consume(seg_iter), inf

    try:
        if want_batched:
            try:
                segments, info = _run_transcribe_once(model, use_batched=True)
                used_batched = True
            except (ASRCancelled, _SegmentCallbackError):
                raise
            except Exception:
                # 批处理异常先回退同 GPU 标准解码，失败再走 GPU→CPU 回退链
                used_batched = False
                segments, info = _run_transcribe_once(model, use_batched=False)
        else:
            segments, info = _run_transcribe_once(model, use_batched=False)
    except ASRCancelled:
        raise                       # 取消：原样上抛，不包装成请求错误
    except _SegmentCallbackError:
        raise                       # 段落没落库：中止转写并保留原异常链
    except Exception as e:
        if strict and requested_device == "cuda":
            raise ASRConfigError(
                f"已强制使用 GPU（asr_device=cuda），但本地转写失败：{e}。"
                "该显卡可能不受当前 CUDA/cuDNN 版本支持，"
                "或在设置中把「转写设备」改为 auto / cpu") from e
        if device != "cpu":
            # 转写阶段（含编码/解码）也可能因 GPU 运行库或新架构失败：
            # 不止模型加载要回退，转写本身同样回退到 CPU 重试，避免任务直接失败。
            fallback_from = fallback_from or "cuda"
            fallback_reason = fallback_reason or f"转写失败（{device}/{compute}）：{e}"
            _notify_status(on_status,
                           f"转写失败（{device}/{compute}），已自动回退 CPU（int8）重试")
            if on_device_fallback is not None:
                on_device_fallback()
            device, compute = "cpu", "int8"
            used_batched = False
            model = _load_model(device, compute)
            try:
                segments, info = _run_transcribe_once(model, use_batched=False)
            except ASRCancelled:
                raise
            except _SegmentCallbackError:
                raise
            except Exception as cpu_error:
                raise ASRRequestError(f"本地字幕转写失败：{cpu_error}") from cpu_error
        else:
            raise ASRRequestError(f"本地字幕转写失败：{e}") from e

    meta = {"device": device, "compute_type": compute,
            "requested_device": requested_device,
            "batched": used_batched,
            "batch_size": batch_size if used_batched else None,
            "hotwords": None,
            "initial_prompt": terms_prompt or None,
            "vad": kwargs["vad_filter"],
            "audio_input": "array" if audio_array is not None else "path",
            "av_bypassed": audio_array is not None,
            "split_long_segments": split_enabled,
            "word_timestamps": word_timestamps}
    if fallback_from:
        meta["device_fallback_from"] = fallback_from
        meta["device_fallback_reason"] = fallback_reason
    return {
        "backend": "local",
        "model": model_name,
        "language": info.language,
        "duration": round(info.duration, 3),
        "elapsed": round(time.time() - t1, 2),
        "load_seconds": round(t1 - t0, 2),
        "meta": meta,
        "segments": segments,
    }


# ---------------------------------------------------------------- 豆包后端
SUBMIT_URL = "https://openspeech.bytedance.com/api/v3/auc/bigmodel/submit"
QUERY_URL = "https://openspeech.bytedance.com/api/v3/auc/bigmodel/query"
OK_CODE = "20000000"
# 官方录音文件识别支持的 25 个语种代码；空字符串表示不指定语言（官方默认
# 中英文及上海话、闽南语、四川话、陕西话、粤语），auto 表示非流式自动识别。
DOUBAO_LANGUAGE_AUTO = "auto"
DOUBAO_LANGUAGES = (
    "zh-CN", "en-US", "ja-JP", "id-ID", "es-MX", "pt-BR", "de-DE", "fr-FR",
    "ko-KR", "fil-PH", "ms-MY", "th-TH", "ar-SA", "it-IT", "bn-BD", "el-GR",
    "nl-NL", "ru-RU", "tr-TR", "vi-VN", "pl-PL", "ro-RO", "ne-NP", "uk-UA",
    "yue-CN",
)
PENDING_CODES = {"20000001", "20000002"}
# 无公网 URL 时单次请求 base64 直传硬上限（20 MB）；跨切片总上限 120 MB / 2 小时。
MAX_INLINE_AUDIO_BYTES = 20 * 1024 * 1024
MAX_TOTAL_INLINE_AUDIO_BYTES = 120 * 1024 * 1024
MAX_INLINE_DURATION_SEC = 7200.0
DOUBAO_CHUNK_MIN_DURATION = 180.0
DOUBAO_TARGET_CHUNK_SEC = 150.0
DOUBAO_MAX_CHUNKS = 6
DOUBAO_DEFAULT_CONCURRENCY = 3
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DOUBAO_THROTTLE_CODES = {"45000010", "45000011", "45000012", "45000013"}


def _probe_wav_info(audio_path):
    """解析标准 16k/单声道/16-bit PCM WAV，返回 (nframes, rate, duration_sec) 或 None。"""
    try:
        with wave.open(audio_path, "rb") as wf:
            if (wf.getnchannels() != 1 or wf.getframerate() != 16000
                    or wf.getsampwidth() != 2 or wf.getcomptype() != "NONE"):
                return None
            nframes = wf.getnframes()
            rate = wf.getframerate()
            if nframes <= 0 or rate <= 0:
                return None
            return nframes, rate, nframes / float(rate)
    except Exception:
        return None


def _find_wav_silence_splits(wav_path, target_chunk_sec=DOUBAO_TARGET_CHUNK_SEC,
                             max_chunks=DOUBAO_MAX_CHUNKS, search_window=15.0):
    """流式读取 16k PCM WAV 计算 100ms RMS 能量，在静音窗口中点切分时间段。

    2 小时音频仅流式按 10 秒块读取，内存峰值 < 5 MB，零外部进程依赖。
    返回 ``[(start_sec, end_sec), ...]``。
    """
    info = _probe_wav_info(wav_path)
    if info is None:
        return []
    nframes, rate, duration = info
    target = max(30.0, float(target_chunk_sec))
    max_c = max(1, int(max_chunks))
    chunk_count = max(1, min(max_c, int(math.ceil(duration / target))))
    if chunk_count <= 1:
        return [(0.0, round(duration, 3))]

    step_sec = duration / chunk_count
    targets = [step_sec * i for i in range(1, chunk_count)]
    # 按 100ms 帧流式计算 RMS（仅保留轻量标量列表：2 小时仅 72000 个 float ≈ 0.5 MB）
    frame_samples = rate // 10           # 100ms = 1600 samples
    read_frames = rate * 10              # 每次读 10 秒
    rms_values = []
    with wave.open(wav_path, "rb") as wf:
        leftover = b""
        while True:
            raw = wf.readframes(read_frames)
            if not raw:
                break
            buf = leftover + raw
            usable = (len(buf) // (frame_samples * 2)) * (frame_samples * 2)
            leftover = buf[usable:]
            if usable <= 0:
                continue
            if _np is not None:
                arr = _np.frombuffer(buf[:usable], dtype="<i2").astype(_np.float32) / 32768.0
                blocks = arr.reshape(-1, frame_samples)
                rms = _np.sqrt(_np.mean(blocks * blocks, axis=1))
                rms_values.extend(rms.tolist())
            else:
                import struct
                n_blk = usable // (frame_samples * 2)
                for b_i in range(n_blk):
                    chunk_b = buf[b_i * frame_samples * 2:(b_i + 1) * frame_samples * 2]
                    vals = struct.unpack(f"<{frame_samples}h", chunk_b)
                    rms_values.append(
                        (sum((v / 32768.0) ** 2 for v in vals) / frame_samples) ** 0.5)

    if not rms_values:
        return [(0.0, round(duration, 3))]

    # 自适应静音阈值：取能量分布第 20 百分位与 0.015 中的较小者（最小 0.003）
    sorted_rms = sorted(rms_values)
    p20 = sorted_rms[min(len(sorted_rms) - 1, int(len(sorted_rms) * 0.2))]
    silence_thr = max(0.003, min(0.015, p20 * 1.5 + 0.002))

    cut_points = []
    prev_cut = 0.0
    total_bins = len(rms_values)
    for t_target in targets:
        lo = max(int((prev_cut + 5.0) * 10), int((t_target - search_window) * 10))
        hi = min(total_bins - 1, int((t_target + search_window) * 10))
        if hi <= lo:
            cut_t = min(duration, max(prev_cut + 1.0, t_target))
        else:
            # 找窗口内最长连续静音段的中点；若无静音段，取最低 RMS 帧
            best_len, best_mid = 0, None
            run_start = None
            for idx in range(lo, hi + 1):
                if rms_values[idx] <= silence_thr:
                    if run_start is None:
                        run_start = idx
                else:
                    if run_start is not None:
                        run_len = idx - run_start
                        if run_len > best_len:
                            best_len = run_len
                            best_mid = (run_start + idx - 1) / 2.0
                        run_start = None
            if run_start is not None:
                run_len = (hi + 1) - run_start
                if run_len > best_len:
                    best_len = run_len
                    best_mid = (run_start + hi) / 2.0
            if best_mid is not None and best_len >= 2:
                cut_t = (best_mid + 0.5) / 10.0
            else:
                min_idx = min(range(lo, hi + 1), key=lambda i: rms_values[i])
                cut_t = (min_idx + 0.5) / 10.0
        cut_t = round(min(duration, max(prev_cut + 1.0, cut_t)), 3)
        cut_points.append(cut_t)
        prev_cut = cut_t

    spans = []
    cursor = 0.0
    for cp in cut_points:
        if cp > cursor:
            spans.append((cursor, cp))
            cursor = cp
    if duration > cursor:
        spans.append((cursor, round(duration, 3)))
    return spans


def _compress_wav_to_mp3(wav_path, start_sec=None, duration_sec=None, out_path=None):
    """用本地 ffmpeg 把 WAV（或其时间段）转为 16k 单声道 64kbps MP3；失败返回 None。"""
    if not out_path:
        return None
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    if start_sec is not None and start_sec > 0:
        cmd.extend(["-ss", f"{float(start_sec):.3f}"])
    if duration_sec is not None and duration_sec > 0:
        cmd.extend(["-t", f"{float(duration_sec):.3f}"])
    cmd.extend(["-i", wav_path, "-ar", "16000", "-ac", "1", "-b:a", "64k", out_path])
    kwargs = {"capture_output": True, "timeout": 120}
    if os.name == "nt" and _CREATE_NO_WINDOW:
        kwargs["creationflags"] = _CREATE_NO_WINDOW
    try:
        proc = subprocess.run(cmd, **kwargs)
    except Exception:
        return None
    if proc.returncode != 0 or not os.path.isfile(out_path):
        return None
    try:
        if os.path.getsize(out_path) <= 0:
            return None
    except OSError:
        return None
    return out_path


def _slice_wav_file(wav_path, start_sec, end_sec, out_path):
    """无 ffmpeg 时的兜底：直接用标准库 wave 切出 WAV 子片段。"""
    with wave.open(wav_path, "rb") as src:
        rate = src.getframerate()
        params = src.getparams()
        start_f = max(0, int(round(start_sec * rate)))
        end_f = min(src.getnframes(), int(round(end_sec * rate)))
        src.setpos(start_f)
        remaining = max(0, end_f - start_f)
        with wave.open(out_path, "wb") as dst:
            dst.setnchannels(params.nchannels)
            dst.setsampwidth(params.sampwidth)
            dst.setframerate(rate)
            block = rate * 10
            while remaining > 0:
                chunk = src.readframes(min(block, remaining))
                if not chunk:
                    break
                dst.writeframes(chunk)
                remaining -= len(chunk) // (params.nchannels * params.sampwidth)
    return out_path


def _doubao_poll_delays(max_interval):
    """自适应轮询退避序列：前期 1.0/1.5/2.0/3.0s 快速探测，逐步收敛到 max_interval。"""
    cap = max(2.0, float(max_interval))
    for base in (1.0, 1.5, 2.0, 3.0):
        yield min(base, cap)
    while True:
        yield cap


def _post(url, payload, headers, timeout=60):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with http_redirect.open_same_origin(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return dict(resp.headers), body
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise ASRHTTPError(e.code, f"HTTP {e.code}: {body[:400]}") from e
    except urllib.error.URLError as e:
        raise ASRRequestError(f"网络错误：{e.reason}") from e
    except Exception as e:
        # 读取超时（TimeoutError）、响应头/体类型异常等：统一收敛为请求错误，
        # 否则调度层看不到 ASRError，云端失败固定回退本地字幕转写就不会生效。
        raise ASRRequestError(f"请求失败（{type(e).__name__}）：{e}") from e


def _doubao_headers(conf):
    """构造豆包鉴权头（每次请求用新的 request-id）。"""
    return {
        "Content-Type": "application/json",
        "X-Api-Key": (conf.get("api_key") or "").strip(),
        "X-Api-Resource-Id": conf.get("resource_id", "volc.seedasr.auc"),
        "X-Api-Request-Id": str(uuid.uuid4()),
        "X-Api-Sequence": "-1",
    }


def doubao_submit_probe(audio_path, conf):
    """连通性探测：只提交一段极短音频，验证 Key/资源包可用，不等待字幕转写结果。"""
    if not (conf.get("api_key") or "").strip():
        raise ASRConfigError("未配置云端字幕转写 API Key")
    if not os.path.isfile(audio_path):
        raise ASRConfigError("探针音频不存在")
    with open(audio_path, "rb") as f:
        audio_b64 = base64.b64encode(f.read()).decode("ascii")
    payload = {
        "user": {"uid": "video-asr-local"},
        "audio": {"data": audio_b64, "format": "wav", "rate": 16000, "bits": 16, "channel": 1},
        "request": {"model_name": "bigmodel", "show_utterances": True},
    }
    resp_headers, body = _post(SUBMIT_URL, payload, _doubao_headers(conf))
    code = resp_headers.get("X-Api-Status-Code") or resp_headers.get("x-api-status-code") or ""
    if code and code != OK_CODE and code not in PENDING_CODES:
        raise ASRRequestError(
            f"云端字幕转写提交失败 [{code}] {resp_headers.get('X-Api-Message','')} {body[:200]}")
    return True


def _sleep_interruptibly(seconds, should_stop):
    """把轮询长睡眠拆成短间隔，取消时快速响应，而不是睡满整个 interval。"""
    if should_stop is None:
        time.sleep(seconds)
        return
    step = 0.1
    end = time.time() + seconds
    while True:
        if should_stop():
            raise ASRCancelled("云端字幕转写已取消")
        remaining = end - time.time()
        if remaining <= 0:
            return
        time.sleep(min(step, remaining))


def _build_doubao_payload(audio_field, audio_format, conf, language):
    audio_payload = dict(audio_field, format=audio_format, rate=16000, channel=1)
    if audio_format == "wav":
        audio_payload["bits"] = 16
    if language == DOUBAO_LANGUAGE_AUTO:
        audio_payload["enable_auto_lang"] = True
    elif language:
        audio_payload["language"] = language
    payload = {
        "user": {"uid": "video-asr-local"},
        "audio": audio_payload,
        "request": {
            "model_name": "bigmodel",
            "enable_speaker_info": bool(conf.get("enable_speaker_info", False)),
            "show_utterances": True,
            "ssd_version": str(conf.get("ssd_version", "300")),
            "enable_itn": bool(conf.get("enable_itn", True)),
            "enable_punc": bool(conf.get("enable_punc", True)),
            "enable_ddc": bool(conf.get("enable_ddc", False)),
        },
    }
    if conf.get("boosting_table_id"):
        payload["request"]["boosting_table_id"] = conf["boosting_table_id"]
    if conf.get("boosting_table_name"):
        payload["request"]["boosting_table_name"] = conf["boosting_table_name"]
    if conf.get("correct_table_id"):
        payload["request"]["correct_table_id"] = conf["correct_table_id"]
    return payload


def _submit_and_poll_doubao(payload, conf, should_stop=None, throttle_cb=None):
    """提交单次豆包录音识别并自适应轮询直到完成；遇流控 429 自动退避重试。"""
    headers = _doubao_headers(conf)
    if should_stop is not None and should_stop():
        raise ASRCancelled("云端字幕转写已取消")

    submit_retries = 3
    for attempt in range(submit_retries):
        try:
            resp_headers, body = _post(SUBMIT_URL, payload, headers)
        except ASRHTTPError as exc:
            if exc.status == 429 and attempt + 1 < submit_retries:
                if throttle_cb:
                    throttle_cb()
                _sleep_interruptibly(min(8.0, 2.0 ** (attempt + 1)), should_stop)
                headers = _doubao_headers(conf)
                continue
            raise
        code = resp_headers.get("X-Api-Status-Code") or resp_headers.get("x-api-status-code") or ""
        if code in _DOUBAO_THROTTLE_CODES and attempt + 1 < submit_retries:
            if throttle_cb:
                throttle_cb()
            _sleep_interruptibly(min(8.0, 2.0 ** (attempt + 1)), should_stop)
            headers = _doubao_headers(conf)
            continue
        if code and code != OK_CODE and code not in PENDING_CODES:
            raise ASRRequestError(
                f"云端字幕转写提交失败 [{code}] {resp_headers.get('X-Api-Message', '')} {body[:300]}")
        break

    max_interval = max(2, int(conf.get("poll_interval", 5)))
    delays = _doubao_poll_delays(max_interval)
    deadline = time.time() + int(conf.get("timeout_sec", 1800))
    result = None
    while time.time() < deadline:
        _sleep_interruptibly(next(delays), should_stop)
        if should_stop is not None and should_stop():
            raise ASRCancelled("云端字幕转写已取消")
        try:
            q_headers, q_body = _post(QUERY_URL, {}, headers)
        except ASRHTTPError as e:
            if not e.transient:
                # 401/403 等永久 4xx：配置/权限问题，重试只会拖到超时，立即失败回退本地
                raise
            if e.status == 429 and throttle_cb:
                throttle_cb()
            print(f"  [doubao] 查询重试：{e}", file=sys.stderr)
            continue
        except ASRRequestError as e:
            print(f"  [doubao] 查询重试：{e}", file=sys.stderr)
            continue
        q_code = q_headers.get("X-Api-Status-Code") or q_headers.get("x-api-status-code") or ""
        if q_code == OK_CODE:
            result = json.loads(q_body) if q_body.strip() else {}
            break
        if q_code in PENDING_CODES or not q_code:
            continue
        raise ASRRequestError(
            f"云端字幕转写查询失败 [{q_code}] {q_headers.get('X-Api-Message', '')} {q_body[:300]}")

    if result is None:
        raise ASRRequestError(f"云端字幕转写超时（>{conf.get('timeout_sec', 1800)}s）")
    return result


def _parse_doubao_utterances(result, offset_sec=0.0):
    res = result.get("result") or {}
    utterances = res.get("utterances") or []
    segments = []
    for u in utterances:
        add = u.get("additions") or {}
        segments.append({
            "start": round(((u.get("start_time", 0) or 0) / 1000.0) + offset_sec, 3),
            "end": round(((u.get("end_time", 0) or 0) / 1000.0) + offset_sec, 3),
            "text": (u.get("text") or "").strip(),
            "speaker": add.get("speaker_id") or add.get("speaker"),
        })
    duration = ((result.get("audio_info") or {}).get("duration") or 0) / 1000.0
    return segments, duration


def _transcribe_doubao(audio_path, conf, audio_public_url=None, should_stop=None,
                       on_status=None):
    api_key = (conf.get("api_key") or "").strip()
    if not api_key:
        raise ASRConfigError(
            "云端字幕转写缺少 API Key。三种处理方式：\n"
            "  1) 在设置页填写云端字幕转写 API Key（DPAPI 加密存储）；\n"
            "  2) 用环境变量 DOUBAO_API_KEY 注入后重试；\n"
            "  3) 将字幕转写引擎改回 local（本地字幕转写）。"
        )

    language = str(conf.get("language") or "").strip()
    url = (audio_public_url or conf.get("audio_public_url") or "").strip()
    t0 = time.time()

    if url:
        payload = _build_doubao_payload({"url": url}, "wav", conf, language)
        result = _submit_and_poll_doubao(payload, conf, should_stop=should_stop)
        segments, duration = _parse_doubao_utterances(result, 0.0)
        return {
            "backend": "doubao",
            "model": conf.get("resource_id", "volc.seedasr.auc"),
            "language": language,
            "duration": round(duration, 3),
            "elapsed": round(time.time() - t0, 2),
            "meta": {"ssd_version": str(conf.get("ssd_version")),
                     "audio_source": url,
                     "chunked": False,
                     "chunk_count": 1,
                     "audio_format": "wav"},
            "segments": segments,
        }

    if not os.path.isfile(audio_path):
        raise ASRConfigError(
            "云端字幕转写既无公网 URL，本地音频文件也不存在。\n"
            "  处理方式：\n"
            "  1) 确认音频路径正确；\n"
            "  2) 或在 asr.doubao.audio_public_url 填入公网 URL；\n"
            f"  当前路径：{audio_path}"
        )

    wav_info = _probe_wav_info(audio_path)
    if wav_info is None:
        # 非标准 WAV / 离线单测假文件：沿用原有单段直传与 20MB 校验
        try:
            audio_size = os.path.getsize(audio_path)
        except OSError as e:
            raise ASRConfigError(f"读取音频失败：{e}")
        if audio_size > MAX_INLINE_AUDIO_BYTES:
            raise ASRConfigUnrecoverable(
                f"音频文件过大（{audio_size / 1024 / 1024:.1f}MB），"
                "无公网 URL 时云端字幕转写不再整段 base64 直传；"
                "请配置 asr.doubao.audio_public_url，或改用本地字幕转写")
        try:
            with open(audio_path, "rb") as f:
                audio_b64 = base64.b64encode(f.read()).decode("ascii")
        except Exception as e:
            raise ASRConfigError(f"读取音频失败：{e}")
        payload = _build_doubao_payload({"data": audio_b64}, "wav", conf, language)
        result = _submit_and_poll_doubao(payload, conf, should_stop=should_stop)
        segments, duration = _parse_doubao_utterances(result, 0.0)
        return {
            "backend": "doubao",
            "model": conf.get("resource_id", "volc.seedasr.auc"),
            "language": language,
            "duration": round(duration, 3),
            "elapsed": round(time.time() - t0, 2),
            "meta": {"ssd_version": str(conf.get("ssd_version")),
                     "audio_source": f"base64:{os.path.basename(audio_path)}",
                     "chunked": False,
                     "chunk_count": 1,
                     "audio_format": "wav"},
            "segments": segments,
        }

    _, _, wav_duration = wav_info
    if wav_duration > MAX_INLINE_DURATION_SEC:
        raise ASRConfigUnrecoverable(
            f"音频时长过长（{wav_duration / 60:.1f} 分钟，超过无公网 URL 直传上限 "
            f"{MAX_INLINE_DURATION_SEC / 60:.0f} 分钟）；"
            "请配置 asr.doubao.audio_public_url，或改用本地字幕转写")

    chunk_enabled = bool(conf.get("chunk_enabled", True))
    speaker_on = bool(conf.get("enable_speaker_info", False))
    try:
        min_chunk_dur = float(conf.get("chunk_min_duration", DOUBAO_CHUNK_MIN_DURATION))
    except (TypeError, ValueError):
        min_chunk_dur = DOUBAO_CHUNK_MIN_DURATION
    do_chunk = chunk_enabled and (not speaker_on) and wav_duration >= min_chunk_dur

    spans = (
        _find_wav_silence_splits(
            audio_path,
            target_chunk_sec=float(conf.get("target_chunk_sec", DOUBAO_TARGET_CHUNK_SEC)),
            max_chunks=int(conf.get("max_chunks", DOUBAO_MAX_CHUNKS)),
        )
        if do_chunk else [(0.0, wav_duration)]
    )
    if not spans:
        spans = [(0.0, wav_duration)]
    chunked = len(spans) > 1

    try:
        raw_conc = conf.get("concurrency", DOUBAO_DEFAULT_CONCURRENCY)
        concurrency = (DOUBAO_DEFAULT_CONCURRENCY if isinstance(raw_conc, bool)
                       else max(1, min(5, int(raw_conc))))
    except (TypeError, ValueError):
        concurrency = DOUBAO_DEFAULT_CONCURRENCY

    # 准备各段编码音频并先做体积安全校验（任一片 >20MB 或总计 >120MB 均在发起网络前报错）
    prepared = []   # [(start_sec, end_sec, audio_format, payload_bytes)]
    total_bytes = 0
    with tempfile.TemporaryDirectory(prefix="aivideo-doubao-") as tmpdir:
        try:
            raw_size = os.path.getsize(audio_path)
        except OSError as e:
            raise ASRConfigError(f"读取音频失败：{e}")
        for idx, (s0, s1) in enumerate(spans):
            if should_stop is not None and should_stop():
                raise ASRCancelled("云端字幕转写已取消")
            use_mp3 = chunked or raw_size > 1024 * 1024
            enc_path = None
            enc_fmt = "wav"
            if use_mp3:
                mp3_out = os.path.join(tmpdir, f"chunk_{idx:02d}.mp3")
                enc_path = _compress_wav_to_mp3(
                    audio_path,
                    start_sec=s0 if chunked else None,
                    duration_sec=(s1 - s0) if chunked else None,
                    out_path=mp3_out,
                )
                if enc_path:
                    enc_fmt = "mp3"
            if not enc_path:
                if chunked:
                    wav_out = os.path.join(tmpdir, f"chunk_{idx:02d}.wav")
                    enc_path = _slice_wav_file(audio_path, s0, s1, wav_out)
                else:
                    enc_path = audio_path
                enc_fmt = "wav"
            try:
                size = os.path.getsize(enc_path)
            except OSError as e:
                raise ASRConfigError(f"读取音频失败：{e}")
            if size > MAX_INLINE_AUDIO_BYTES:
                raise ASRConfigUnrecoverable(
                    f"音频文件过大（第 {idx + 1} 段 {size / 1024 / 1024:.1f}MB），"
                    "无公网 URL 时云端字幕转写单段不得超过 20MB；"
                    "请配置 asr.doubao.audio_public_url，或改用本地字幕转写")
            total_bytes += size
            if total_bytes > MAX_TOTAL_INLINE_AUDIO_BYTES:
                raise ASRConfigUnrecoverable(
                    f"音频直传总大小过大（{total_bytes / 1024 / 1024:.1f}MB > 120MB），"
                    "请配置 asr.doubao.audio_public_url，或改用本地字幕转写")
            with open(enc_path, "rb") as fh:
                data_bytes = fh.read()
            prepared.append((s0, s1, enc_fmt, data_bytes))

    # 并发提交与轮询；遇流控自动压低有效并发
    abort_evt = threading.Event()
    effective_stop = lambda: abort_evt.is_set() or (should_stop is not None and bool(should_stop()))
    throttle_lock = threading.Lock()
    throttle_gate = threading.BoundedSemaphore(concurrency)
    throttle_state = {"dropped": 0}

    def on_throttle():
        with throttle_lock:
            if throttle_state["dropped"] < concurrency - 1:
                if throttle_gate.acquire(blocking=False):
                    throttle_state["dropped"] += 1

    def run_chunk(item):
        try:
            s0, _s1, fmt, data_bytes = item
            b64 = base64.b64encode(data_bytes).decode("ascii")
            payload = _build_doubao_payload({"data": b64}, fmt, conf, language)
            with throttle_gate:
                res = _submit_and_poll_doubao(
                    payload, conf, should_stop=effective_stop, throttle_cb=on_throttle)
            return _parse_doubao_utterances(res, offset_sec=s0)
        except BaseException:
            abort_evt.set()
            raise

    all_segments = []
    total_dur = 0.0
    if len(prepared) == 1:
        fmt_label = "MP3 压缩" if prepared[0][2] == "mp3" else "原音频"
        _notify_status(on_status, f"云端字幕转写中（{fmt_label}单段识别）")
        segs, dur = run_chunk(prepared[0])
        all_segments = segs
        total_dur = dur or wav_duration
    else:
        fmt_label = "MP3 压缩" if prepared[0][2] == "mp3" else "WAV"
        _notify_status(
            on_status,
            f"云端字幕转写中（{fmt_label}，{len(prepared)} 分片 {min(concurrency, len(prepared))} 路并发）")
        chunk_results = [None] * len(prepared)
        first_error = None
        completed_chunks = 0
        with ThreadPoolExecutor(max_workers=min(concurrency, len(prepared))) as pool:
            fut_to_idx = {pool.submit(run_chunk, item): i
                          for i, item in enumerate(prepared)}
            for fut in as_completed(fut_to_idx):
                i = fut_to_idx[fut]
                try:
                    chunk_results[i] = fut.result()
                    completed_chunks += 1
                    _notify_status(
                        on_status,
                        f"云端字幕转写中（已完成 {completed_chunks}/{len(prepared)} 分片）")
                except BaseException as exc:
                    if first_error is None:
                        first_error = exc
                    abort_evt.set()
                    for other in fut_to_idx:
                        if other is not fut:
                            other.cancel()
        if first_error is not None:
            raise first_error
        for segs, dur in chunk_results:
            all_segments.extend(segs)
            total_dur += dur
        all_segments.sort(key=lambda s: (s["start"], s["end"]))
        total_dur = wav_duration or total_dur

    audio_fmt_used = prepared[0][2] if prepared else "wav"
    return {
        "backend": "doubao",
        "model": conf.get("resource_id", "volc.seedasr.auc"),
        "language": language,
        "duration": round(total_dur, 3),
        "elapsed": round(time.time() - t0, 2),
        "meta": {"ssd_version": str(conf.get("ssd_version")),
                 "audio_source": f"base64:{os.path.basename(audio_path)}",
                 "chunked": chunked,
                 "chunk_count": len(prepared),
                 "audio_format": audio_fmt_used},
        "segments": all_segments,
    }


def transcribe_doubao(audio_path, conf, audio_public_url=None, should_stop=None,
                      on_status=None):
    """云端字幕转写入口：把解析/响应类型等非 ASRError 异常统一收敛为 ASRRequestError，
    让调度层的“云端失败固定回退本地”能真正生效；取消与 KeyboardInterrupt/SystemExit 不拦截。"""
    try:
        return _transcribe_doubao(audio_path, conf, audio_public_url,
                                  should_stop=should_stop, on_status=on_status)
    except ASRCancelled:
        raise
    except ASRError:
        raise
    except Exception as e:
        raise ASRRequestError(f"云端字幕转写异常（{type(e).__name__}）：{e}") from e


# ---------------------------------------------------------------- 调度
def _inject_cloud_key(asr_conf):
    """把环境变量 Key 注入到 doubao 子字典（修复原实现注入到顶层不生效的问题）。"""
    env_key = os.environ.get("DOUBAO_API_KEY")
    doubao = dict(asr_conf.get("doubao") or {})
    if env_key and not (doubao.get("api_key") or "").strip():
        doubao["api_key"] = env_key
    conf = dict(asr_conf)
    conf["doubao"] = doubao
    return conf


def transcribe(audio_path, asr_conf, models_dir, audio_public_url=None, on_segment=None,
               effective_backend=None, should_stop=None, local_context=None,
               on_status=None, on_device_fallback=None):
    """
    统一字幕转写调度。
    - effective_backend: 由上层根据设置解析出的实际后端（local/doubao）；不传则用 asr_conf.backend。
    - should_stop: 可选取消谓词；触发时抛 ASRCancelled 原样上抛，绝不回退/包装。
    - local_context: 可选零参可调用对象，返回上下文管理器；本地字幕转写（含云端失败
      回退）在这层上下文内执行。调度层用它让云端网络提交/轮询不持 CPU 许可，只在
      回退本地时重新取得同一许可；None 表示调用方已持许可或无需许可。
    - step44：云端字幕转写失败固定自动回退本地字幕转写（无开关）；回退结果带
      fallback_from/fallback_reason，由上层落成任务行提示，回退不改变已推送段落的语义。
      例外：``ASRConfigUnrecoverable``（如 >20MB 且无公网 URL）是可修正的配置
      错误，必须直接上抛可操作信息，不得悄悄回退本地。
    """
    asr_conf = _inject_cloud_key(asr_conf)
    backend = (effective_backend or asr_conf.get("backend") or "local").lower()

    @contextmanager
    def _local_permit():
        if local_context is None:
            yield
            return
        with local_context():
            yield

    def _local():
        with _local_permit():
            return transcribe_local(audio_path, _local_conf(asr_conf), models_dir,
                                    on_segment=on_segment, should_stop=should_stop,
                                    on_status=on_status,
                                    on_device_fallback=on_device_fallback)

    def _fallback_to_local(error):
        """云端失败固定回退本地字幕转写；本地失败不在这里处理，避免二次回退。"""
        # step44：固定自动回退，不再读取 allow_fallback 开关
        print(f"  [ASR] {backend} 失败（{str(error)[:120]}），自动回退到本地字幕转写", file=sys.stderr)
        result = _local()
        result["fallback_from"] = backend
        result["fallback_reason"] = str(error)[:300]
        return result

    try:
        if backend == "doubao":
            doubao_kw = {"should_stop": should_stop}
            if on_status is not None:
                try:
                    import inspect as _insp
                    if "on_status" in _insp.signature(transcribe_doubao).parameters:
                        doubao_kw["on_status"] = on_status
                except (TypeError, ValueError):
                    pass
            result = transcribe_doubao(audio_path, asr_conf.get("doubao") or {}, audio_public_url,
                                       **doubao_kw)
            # 云端转写同样享受事后确定性热词/纠错词典规范化（不依赖云端热词接口）
            lconf = _local_conf(asr_conf)
            raw_term_lines = []
            if lconf.get("hotwords"):
                raw_term_lines.extend(str(lconf.get("hotwords")).splitlines())
            tfile = lconf.get("term_file")
            if tfile and not os.path.isabs(tfile):
                tfile = os.path.join(BASE, tfile)
            if tfile and os.path.isfile(tfile):
                with open(tfile, encoding="utf-8-sig") as tf:
                    raw_term_lines.extend(tf.read().splitlines())
            p_terms, r_rules = parse_terms(raw_term_lines)
            t_terms = _extract_title_terms(lconf.get("video_context"), limit=4)
            corrector = _compile_term_corrector(p_terms + t_terms, r_rules)
            if corrector and result.get("segments"):
                for seg in result["segments"]:
                    if seg.get("text"):
                        seg["text"] = apply_term_corrections(
                            seg["text"], _compiled=corrector)
            # 豆包是批处理接口：结果返回后逐段补发，保持前端体验与本地一致
            if on_segment:
                for i, seg in enumerate(result["segments"]):
                    _emit_segment(on_segment, seg, i, backend)
            return result
        if backend == "local":
            return _local()
        raise ASRConfigError(f"未知的字幕转写引擎：{backend}（可选 local / doubao）")
    except ASRCancelled:
        raise                       # 取消：原样上抛，绝不回退、绝不包装
    except _SegmentCallbackError:
        raise                       # 回调失败=段落缺失：整体失败，绝不回退重转
    except ASRConfigUnrecoverable:
        raise                       # 配置错误需用户处理，自动回退只会掩盖问题
    except ASRError as e:
        if backend != "local":
            return _fallback_to_local(e)
        raise
    except Exception as e:
        # 兜底：云端任何未预期异常都不能绕过回退，本地则按请求错误上抛
        error = ASRRequestError(f"{backend} 字幕转写异常（{type(e).__name__}）：{e}")
        if backend != "local":
            return _fallback_to_local(error)
        raise error from e
