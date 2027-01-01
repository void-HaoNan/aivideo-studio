# -*- coding: utf-8 -*-
"""多格式导出：Markdown（YAML Frontmatter）/ SubRip SRT / WebVTT / 纯文本逐字稿。

全部是纯函数：不读写文件、不访问数据库、不依赖当前时间，输入相同则输出相同。
Markdown 的 Frontmatter 使用标准双引号 YAML 标量，可被 Obsidian、Notion、
思源笔记等工具直接识别；字幕时间戳统一按秒数四舍五入到毫秒。
"""
import json
import re

_ILLEGAL_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_WINDOWS_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [f"COM{i}" for i in range(1, 10)]
    + [f"LPT{i}" for i in range(1, 10)]
)
_NUMERALS = "一二三四五六七八九"
_MISSING = object()


def _get(item, key, default=None):
    """兼容 dict / sqlite3.Row / 普通对象。"""
    if item is None:
        return default
    getter = getattr(item, "get", None)
    if callable(getter):
        try:
            return getter(key, default)
        except TypeError:
            pass
    try:
        return item[key]
    except (KeyError, IndexError, TypeError):
        return getattr(item, key, default)


def _text(value):
    if value is None:
        return ""
    return str(value).strip()


def _single_line(value):
    return re.sub(r"\s+", " ", _text(value)).strip()


def _seconds(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, number)


def _items(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


def _yaml_str(value):
    """JSON 双引号字符串是合法 YAML 标量，可安全承载引号、反斜杠与换行。"""
    return json.dumps(_text(value), ensure_ascii=False)


def _ms(seconds):
    return max(0, int(round(_seconds(seconds) * 1000)))


def _clock_srt(seconds):
    total = _ms(seconds)
    hours, rem = divmod(total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _clock_vtt(seconds):
    return _clock_srt(seconds).replace(",", ".")


def _clock_short(seconds):
    total = int(_seconds(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _clock_txt(seconds):
    """纯文本逐字稿固定 ``[MM:SS]``；超过一小时把小时折算进分钟。"""
    total = int(_seconds(seconds))
    return f"{total // 60:02d}:{total % 60:02d}"


def _clock_duration(seconds):
    total = int(round(_seconds(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _speaker_map(speakers):
    """支持 db.get_speakers() 的列表、{id: label} 字典与纯字符串列表。"""
    mapping = {}
    if isinstance(speakers, dict):
        for key, value in speakers.items():
            if isinstance(value, dict):
                label = value.get("label") or value.get("name") or key
            else:
                label = value
            if _text(label):
                mapping[str(key)] = _text(label)
        return mapping
    for index, item in enumerate(_items(speakers)):
        if isinstance(item, dict):
            key = item.get("id", index)
            label = item.get("label") or item.get("name") or ""
            if _text(label):
                mapping[str(key)] = _text(label)
        else:
            label = _text(item)
            if label:
                mapping[str(index)] = label
                mapping[label] = label
    return mapping


def _speaker_label(segment, mapping):
    raw = _get(segment, "speaker")
    if raw is None or _text(raw) == "":
        return ""
    key = str(raw)
    if key in mapping:
        return mapping[key]
    if key.isdigit():
        index = int(key)
        suffix = _NUMERALS[index] if index < len(_NUMERALS) else str(index + 1)
        return "说话人" + suffix
    return key


def _speaker_prefix(segment, mapping):
    label = _speaker_label(segment, mapping)
    return f"{label}: " if label else ""


def _cue_text(segment, mapping):
    text = _text(_get(segment, "text"))
    if not text:
        return ""
    return _speaker_prefix(segment, mapping) + text


def export_srt(segments, speakers=None):
    """标准 SubRip：``HH:MM:SS,mmm --> HH:MM:SS,mmm``，带可选说话人前缀。"""
    mapping = _speaker_map(speakers)
    blocks = []
    for segment in _items(segments):
        body = _cue_text(segment, mapping)
        if not body:
            continue
        start = _seconds(_get(segment, "start"))
        end = max(start, _seconds(_get(segment, "end")))
        blocks.append(
            f"{len(blocks) + 1}\n"
            f"{_clock_srt(start)} --> {_clock_srt(end)}\n"
            f"{body}"
        )
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def _escape_vtt(value):
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def export_vtt(segments, speakers=None):
    """标准 WebVTT：``WEBVTT`` 头 + 点号毫秒时间戳。"""
    mapping = _speaker_map(speakers)
    cues = []
    for segment in _items(segments):
        body = _cue_text(segment, mapping)
        if not body:
            continue
        start = _seconds(_get(segment, "start"))
        end = max(start, _seconds(_get(segment, "end")))
        cues.append(
            f"{_clock_vtt(start)} --> {_clock_vtt(end)}\n"
            f"{_escape_vtt(body)}"
        )
    if not cues:
        return "WEBVTT\n"
    return "WEBVTT\n\n" + "\n\n".join(cues) + "\n"


def export_txt(segments, speakers=None):
    """带 ``[MM:SS]`` 时间戳的纯文本逐字稿；有说话人时附在时间戳之后。"""
    mapping = _speaker_map(speakers)
    lines = []
    for segment in _items(segments):
        text = _single_line(_get(segment, "text"))
        if not text:
            continue
        prefix = _speaker_prefix(segment, mapping)
        lines.append(f"[{_clock_txt(_get(segment, 'start'))}] {prefix}{text}")
    return "\n".join(lines) + ("\n" if lines else "")


def safe_filename(title, ext):
    """清洗 Windows 非法文件名字符，并补上安全扩展名。"""
    raw_ext = _text(ext).lstrip(".")
    if "." in raw_ext:
        raw_ext = raw_ext.rsplit(".", 1)[-1]
    raw_ext = re.sub(r"[^0-9A-Za-z]", "", raw_ext)[:10]
    extension = raw_ext.lower() or "txt"
    name = _ILLEGAL_FILENAME.sub("_", _text(title))
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name:
        name = "未命名"
    if name.upper() in _RESERVED_WINDOWS_NAMES:
        name += "_"
    name = name[:120].rstrip(" .") or "未命名"
    return f"{name}.{extension}"


def _video_tags(video):
    raw = _get(video, "tags")
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            parsed = [part for part in re.split(r"[,，、]", text)]
        raw = parsed
    out, seen = [], set()
    for item in _items(raw):
        tag = _single_line(item)
        if tag and tag not in seen:
            seen.add(tag)
            out.append(tag)
    return out


def _normalized_entity(item):
    if isinstance(item, str):
        name = _single_line(item)
        return {"type": "term", "name": name} if name else None
    if not isinstance(item, dict):
        return None
    name = _single_line(item.get("name") or item.get("value"))
    if not name:
        return None
    entity = {"type": _single_line(item.get("type")) or "term", "name": name}
    url = _single_line(item.get("url"))
    if url.startswith(("http://", "https://")):
        entity["url"] = url
    context = _single_line(item.get("context"))
    if context:
        entity["context"] = context
    if "t" in item and item.get("t") is not None:
        entity["t"] = _seconds(item.get("t"))
    return entity


def _entities(video, timeline, summary):
    """优先总结实体，其次时间线 LLM 实体，最后规则实体；按 (type,name) 去重。"""
    summary = summary or {}
    timeline = timeline or {}
    candidates = _items(summary.get("entities"))
    if not candidates:
        candidates = _items(timeline.get("llm_entities"))
    if not candidates:
        candidates = _items(timeline.get("entities"))
    out, seen = [], set()
    for item in candidates:
        entity = _normalized_entity(item)
        if not entity:
            continue
        key = (entity["type"], entity["name"])
        if key in seen:
            continue
        seen.add(key)
        out.append(entity)
    return out


def _frontmatter(video, timeline, summary, entities):
    video = video or {}
    title = _single_line(_get(video, "title")) or "未命名视频"
    tags = _video_tags(video)
    duration = _seconds(_get(video, "duration"))
    lines = [
        "---",
        f"title: {_yaml_str(title)}",
        f"platform: {_yaml_str(_get(video, 'platform'))}",
        f"source: {_yaml_str(_get(video, 'source'))}",
        f"author: {_yaml_str(_get(video, 'author'))}",
        f"duration: {_yaml_str(_clock_duration(duration))}",
        f"duration_seconds: {round(duration, 3)}",
        f"created_at: {_yaml_str(_get(video, 'created_at'))}",
    ]
    if tags:
        lines.append("tags:")
        lines.extend(f"  - {_yaml_str(tag)}" for tag in tags)
    else:
        lines.append("tags: []")
    if entities:
        lines.append("entities:")
        for entity in entities:
            lines.append(f"  - type: {_yaml_str(entity['type'])}")
            lines.append(f"    name: {_yaml_str(entity['name'])}")
            if entity.get("url"):
                lines.append(f"    url: {_yaml_str(entity['url'])}")
            if entity.get("context"):
                lines.append(f"    context: {_yaml_str(entity['context'])}")
            if "t" in entity:
                lines.append(f"    t: {round(float(entity['t']), 3)}")
    else:
        lines.append("entities: []")
    lines.append("---")
    return lines, title, duration, tags


def _summary_lines(summary, entities):
    summary = summary or {}
    lines = ["## AI 总结", ""]
    overview = _text(summary.get("overview"))
    highlights = _items(summary.get("highlights"))
    chapters = _items(summary.get("chapters"))
    takeaways = _items(summary.get("takeaways"))
    sources = _items(summary.get("sources"))
    summary_entities = _items(summary.get("entities"))

    # 时间线上的规则实体可以进 Frontmatter，但没有 AI 总结时不能在正文里
    # 冒充“关键实体”而掩盖“暂无 AI 总结”的事实。
    if not any((overview, highlights, chapters, takeaways, sources,
                summary_entities)):
        lines.append("_暂无 AI 总结。_")
        return lines

    if overview:
        lines.extend(["### 概述", "", overview, ""])

    if highlights:
        lines.extend(["### 要点", ""])
        for item in highlights:
            text = _single_line(_get(item, "text") if isinstance(item, dict) else item)
            if not text:
                continue
            t = _get(item, "t", _MISSING) if isinstance(item, dict) else _MISSING
            stamp = f"[{_clock_short(t)}] " if t is not _MISSING and t is not None else ""
            lines.append(f"- {stamp}{text}")
        lines.append("")

    if chapters:
        lines.extend(["### 章节", ""])
        for chapter in chapters:
            title = _single_line(_get(chapter, "title"))
            if not title:
                continue
            t = _get(chapter, "t", _MISSING)
            stamp = f"[{_clock_short(t)}] " if t is not _MISSING and t is not None else ""
            body = _single_line(_get(chapter, "summary"))
            suffix = f"：{body}" if body else ""
            lines.append(f"- {stamp}**{title}**{suffix}")
        lines.append("")

    if entities:
        lines.extend(["### 关键实体", ""])
        for entity in entities:
            label = f"- **{entity['name']}**（{entity['type']}）"
            if entity.get("context"):
                label += f"：{entity['context']}"
            if entity.get("url"):
                label += f" [链接]({entity['url']})"
            lines.append(label)
        lines.append("")

    if takeaways:
        lines.extend(["### 结论", ""])
        for item in takeaways:
            text = _single_line(item if not isinstance(item, dict)
                                else item.get("text") or item.get("value"))
            if text:
                lines.append(f"- {text}")
        lines.append("")

    if sources:
        lines.extend(["### 来源", ""])
        for source in sources:
            if not isinstance(source, dict):
                if _text(source):
                    lines.append(f"- {_single_line(source)}")
                continue
            title = _single_line(source.get("title")) or _single_line(source.get("url"))
            url = _single_line(source.get("url"))
            snippet = _single_line(source.get("snippet"))[:220]
            if not title:
                continue
            if url.startswith(("http://", "https://")):
                line = f"- [{title}]({url})"
            else:
                line = f"- {title}"
            if snippet:
                line += f"：{snippet}"
            lines.append(line)
        lines.append("")
    return lines


def _transcript_lines(timeline):
    timeline = timeline or {}
    segments = _items(timeline.get("segments"))
    mapping = _speaker_map(timeline.get("speakers"))
    lines = ["## 字幕转写", ""]
    if not segments:
        lines.extend(["_（无字幕转写）_", ""])
        return lines
    wrote = False
    for segment in segments:
        text = _single_line(_get(segment, "text"))
        if not text:
            continue
        label = _speaker_label(segment, mapping)
        prefix = f"**{label}**：" if label else ""
        lines.append(f"- [{_clock_short(_get(segment, 'start'))}] {prefix}{text}")
        wrote = True
    if not wrote:
        lines.extend(["_（无字幕转写）_", ""])
    else:
        lines.append("")
    return lines


def _block_tag(block):
    start = _get(block, "start")
    if start is None or start == "":
        label = _single_line(_get(block, "source_label"))
        if label:
            return label
    return _clock_short(start)


def _ocr_lines(timeline):
    blocks = _items((timeline or {}).get("ocr"))
    lines = ["## 画面文字", ""]
    found = False
    for block in blocks:
        raw = _text(_get(block, "text"))
        parts = [_single_line(part) for part in raw.splitlines()]
        parts = [part for part in parts if part]
        if not parts:
            continue
        lines.append(f"- [{_block_tag(block)}] {parts[0]}")
        for cont in parts[1:]:
            lines.append(f"  {cont}")
        found = True
    lines.extend([""] if found else ["_（无画面文字）_", ""])
    return lines


def _visual_lines(timeline):
    blocks = _items((timeline or {}).get("visual"))
    lines = ["## 画面语义时间轴", ""]
    found = False
    for block in blocks:
        text = _single_line(_get(block, "text"))
        verbatim = _single_line(_get(block, "verbatim"))
        frame = _single_line(_get(block, "frame"))
        if not text and not verbatim:
            continue
        line = f"- [{_block_tag(block)}] {text or verbatim}"
        extras = []
        if verbatim and verbatim != text:
            extras.append(f"原文：{verbatim}")
        if frame:
            extras.append(f"帧：{frame}")
        if extras:
            line += "（" + "；".join(extras) + "）"
        lines.append(line)
        found = True
    lines.extend([""] if found else ["_（无画面语义）_", ""])
    return lines


def export_markdown(video, timeline, summary):
    """完整 Markdown：YAML Frontmatter + AI 总结 + 字幕/画面时间轴。"""
    video = video or {}
    timeline = timeline or {}
    summary = summary or {}
    entities = _entities(video, timeline, summary)
    front, title, duration, tags = _frontmatter(video, timeline, summary, entities)

    lines = list(front)
    lines.extend(["", f"# {title}", ""])
    meta = []
    if _get(video, "platform"):
        meta.append(f"平台：{_single_line(_get(video, 'platform'))}")
    if _get(video, "author"):
        meta.append(f"作者：{_single_line(_get(video, 'author'))}")
    if duration > 0:
        meta.append(f"时长：{_clock_duration(duration)}")
    source = _single_line(_get(video, "source"))
    if source.startswith(("http://", "https://")):
        meta.append(f"[查看原视频]({source})")
    if tags:
        meta.append("标签：" + "、".join(tags))
    if meta:
        lines.extend([" > ".join(meta), ""])

    desc = _text(_get(video, "description"))
    if desc:
        lines.extend(["## 作品简介", "", desc, ""])

    lines.extend(_summary_lines(summary, entities))
    lines.extend(_transcript_lines(timeline))
    lines.extend(_ocr_lines(timeline))
    lines.extend(_visual_lines(timeline))
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines) + "\n"
