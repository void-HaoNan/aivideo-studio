"""字幕翻译：检测字幕语种，并用已配置的大模型把字幕逐段翻译成目标语言。

结果按“任务 + 目标语言”缓存为 data_dir/translations/<vid>-<lang>.json，
同一任务同一语言只翻译一次；原文始终保留，译文只作为附加行。
缓存同时记录被翻译原文的指纹：字幕重转写后原文变化，旧译文不再返回。
"""
import hashlib
import json
import os
import re
import tempfile

import db
import llm_summary
import runtime_paths

# 支持的翻译目标语言：代码 -> 中文名
TRANSLATE_TARGETS = {"zh": "简体中文", "en": "英语", "ja": "日语", "ko": "韩语"}
DEFAULT_TARGET = "zh"
# 每次请求交给模型的段数：太多会超时或漏项，太少则请求次数过多
BATCH_SIZE = 40

_HIRAGANA = re.compile(r"[\u3040-\u309f]")
_KATAKANA = re.compile(r"[\u30a0-\u30ff]")
_HANGUL = re.compile(r"[\uac00-\ud7af\u1100-\u11ff]")
_CJK = re.compile(r"[\u4e00-\u9fff]")
_LATIN = re.compile(r"[A-Za-z]")


def detect_language(texts):
    """按字符脚本粗略判断字幕语种：ja / ko / zh / en；无法判断时返回空串。

    规则：出现平假名或片假名即日语；出现谚文即韩语；汉字多于拉丁字母即中文；
    其余以拉丁字母为主时按英语处理。
    """
    sample = "".join(str(t or "") for t in list(texts)[:400])
    if not sample.strip():
        return ""
    if _HIRAGANA.search(sample) or _KATAKANA.search(sample):
        return "ja"
    if _HANGUL.search(sample):
        return "ko"
    cjk = len(_CJK.findall(sample))
    latin = len(_LATIN.findall(sample))
    if cjk > latin:
        return "zh"
    if latin > 0 and latin >= cjk:
        return "en"
    return ""


def _cache_path(vid, lang):
    root = os.path.join(runtime_paths.paths()["data_dir"], "translations")
    os.makedirs(root, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_-]", "", str(vid))
    return os.path.join(root, f"{safe}-{lang}.json")


class TranslationItems(dict):
    """译文映射；附带翻译时所用原文的指纹。

    保存缓存时优先使用它而不是现读数据库：翻译请求在途时用户可能已重转写，
    把新指纹贴到旧译文上会让缓存永远命中错误内容。
    """

    def __init__(self, *args, source_digest="", **kwargs):
        super().__init__(*args, **kwargs)
        self.source_digest = source_digest


def source_digest(segments):
    """字幕原文指纹：段号 + 文本的稳定摘要，重转写后必然变化。"""
    rows = []
    for segment in segments or []:
        if not isinstance(segment, dict):
            continue
        try:
            idx = int(segment.get("idx") or 0)
        except (TypeError, ValueError):
            idx = 0
        rows.append([idx, str(segment.get("text") or "")])
    rows.sort()
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode("utf-8")).hexdigest()


def _current_digest(vid):
    """当前字幕原文指纹；数据库读不到时返回 None（无法校验，按原缓存使用）。"""
    try:
        import db
        return source_digest(db.segment_texts(vid))
    except Exception:
        return None


def load_cached(vid, lang, segments=None):
    """读取译文缓存；原文指纹与当前字幕不一致时视为失效，返回 None。

    未显式传入 segments 时按数据库里的当前字幕计算指纹（接口层不传也能
    在重转写后自动失效）。
    """
    try:
        with open(_cache_path(vid, lang), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    digest = source_digest(segments) if segments is not None else _current_digest(vid)
    if digest is not None and data.get("source_digest") != digest:
        return None
    return data


def save_cached(vid, lang, detected, items, segments=None):
    digest = getattr(items, "source_digest", "") or (
        source_digest(segments) if segments is not None else _current_digest(vid))
    payload = {"detected": detected, "target": lang, "items": items,
               "source_digest": digest or ""}
    path = _cache_path(vid, lang)
    fd, tmp = tempfile.mkstemp(prefix="tr-", suffix=".json", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return payload


def clear_cached(vid, lang=None):
    """删除某任务的译文缓存（删除任务/重转写后清理）；未命中返回 False。"""
    languages = [lang] if lang else list(TRANSLATE_TARGETS)
    removed = False
    for item in languages:
        try:
            os.remove(_cache_path(vid, item))
            removed = True
        except OSError:
            continue
    return removed


def _parse_batch(content, expected):
    text = str(content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S)
    try:
        data = json.loads(text)
    except ValueError:
        m = re.search(r"\[.*\]", text, re.S)
        if not m:
            return None
        try:
            data = json.loads(m.group(0))
        except ValueError:
            return None
    if not isinstance(data, list) or len(data) != expected:
        return None
    return [str(x if isinstance(x, str) else (x.get("text", "") if isinstance(x, dict) else "")) for x in data]


def _record_translate_usage(usage, model="", provider="", ok=True):
    """字幕翻译没有其它用量落点，记入全局账本；计量失败不影响翻译。"""
    try:
        db.record_usage(None, "translate", usage, model=model,
                        provider=provider, ok=ok)
    except Exception:
        pass


def translate_segments(segments, target, detected="", config=None, on_batch=None):
    """逐批翻译字幕，返回 {"idx": "译文"}。某一批失败时该批保持不翻译，不影响其它批次。

    返回值自带本次被翻译原文的指纹（源字幕重转写后旧译文不会命中缓存）。

    on_batch 是可选的进度回调，每批处理完（含失败批次）调用一次
    ``on_batch(done, total, out)``：done 为累计已处理段数，total 为非空字幕
    总段数，out 为当前已得到的译文（后台作业据此展示部分结果）。
    """
    lang = TRANSLATE_TARGETS.get(target, TRANSLATE_TARGETS[DEFAULT_TARGET])
    rows = [(int(s["idx"]), str(s.get("text") or "")) for s in segments if str(s.get("text") or "").strip()]
    total = len(rows)
    out = TranslationItems(source_digest=source_digest(segments))
    for start in range(0, len(rows), BATCH_SIZE):
        batch = rows[start:start + BATCH_SIZE]
        lines = [t for _, t in batch]
        source = TRANSLATE_TARGETS.get(detected, detected or "原语言") if detected else "原语言"
        messages = [
            {"role": "system", "content":
                f"你是专业的字幕翻译。把用户给出的 JSON 字符串数组逐条从{source}翻译成{lang}，"
                "保持数组长度与顺序不变，不合并、不拆分、不添加解释；专有名词保留通用写法。只输出 JSON 字符串数组。"},
            {"role": "user", "content": json.dumps(lines, ensure_ascii=False)},
        ]
        translated = None
        for _ in range(2):
            try:
                content, model, provider, usage = llm_summary._call_llm_with_usage(
                    messages, timeout=120, json_mode=True, config=config)
            except Exception:
                if llm_summary._last_call_attempted():
                    _record_translate_usage(
                        llm_summary._usage_for_call(
                            getattr(llm_summary._LAST_USAGE, "value", {}) or {}),
                        ok=False)
                break
            _record_translate_usage(usage, model=model, provider=provider)
            translated = _parse_batch(content, len(batch))
            if translated is not None:
                break
        if translated is not None:
            for (idx, original), text in zip(batch, translated):
                clean = text.strip()
                if clean and clean != original:
                    out[idx] = clean
        # 失败批次同样推进进度：否则长视频里失败的那一批会让进度永远停住
        if callable(on_batch):
            on_batch(min(start + len(batch), total), total, out)
    return out
