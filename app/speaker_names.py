# -*- coding: utf-8 -*-
import json

import db
from llm_summary import _call_llm


PROMPT = """你是视频字幕的说话人名称解析器。输入是带声纹编号、段号和原文的字幕。
只能根据明确的自我介绍或对话称呼建立声纹编号与姓名映射，不得根据标题、常识或人脸猜测。
每个姓名必须给出包含该姓名的原文段号 evidence_idx 和 0-100 置信度。
无明确证据时不要输出该声纹。只输出严格 JSON：
{"speakers":[{"speaker":"0","name":"张三","evidence_idx":0,"confidence":95}]}"""

# 长视频可能包含数千段：输入只保留预算内的关键段，避免撑爆模型上下文。
MAX_PROMPT_CHARS = 16000
FIRST_SEGMENTS_PER_SPEAKER = 3
INTRO_KEYWORDS = (
    "我是", "我叫", "本人", "我的名字", "名字是", "叫我", "大家好", "这里是",
    "my name is", "i'm", "i am", "this is",
)


def _line_for(seg, position):
    idx = seg.get("idx")
    try:
        idx = int(idx)
    except (TypeError, ValueError):
        idx = position
    return f"[段{idx}][说话人{seg.get('speaker')}] {seg.get('text', '')}"


def _has_intro(text):
    lowered = str(text or "").lower()
    return any(keyword.lower() in lowered for keyword in INTRO_KEYWORDS)


def _select_segment_lines(segments, max_chars=None):
    """按字符预算采样字幕段：优先自我介绍与前几段，再均匀补充上下文。

    输出顺序按原始时间轴排序，evidence_idx 仍指向完整段列表，模型给出的
    证据段号不受采样影响。
    """
    if not segments:
        return []
    if max_chars is None:
        max_chars = MAX_PROMPT_CHARS
    try:
        max_chars = int(max_chars)
    except (TypeError, ValueError):
        max_chars = MAX_PROMPT_CHARS
    if max_chars < 1:
        max_chars = MAX_PROMPT_CHARS

    seen = set()
    ranked = []

    def add(position):
        if position not in seen:
            seen.add(position)
            ranked.append(position)

    by_speaker = {}
    for position, segment in enumerate(segments):
        by_speaker.setdefault(db.speaker_id(segment.get("speaker")), []).append(position)

    # 1) 每位说话人至少保留首段，保证所有人都可能被命名。
    for positions in by_speaker.values():
        if positions:
            add(positions[0])
    # 2) 自我介绍/身份说明段是最强证据，优先进入预算。
    for position, segment in enumerate(segments):
        if _has_intro(segment.get("text")):
            add(position)
    # 3) 每位说话人的前几段。
    for positions in by_speaker.values():
        for position in positions[:FIRST_SEGMENTS_PER_SPEAKER]:
            add(position)
    # 4) 剩余时间轴均匀采样，避免只看到开头。
    remaining = [position for position in range(len(segments)) if position not in seen]
    slots = max(1, max_chars // 120)
    step = max(1, len(remaining) // slots) if remaining else 1
    for position in remaining[::step]:
        add(position)

    ranked.sort()
    lines, used = [], 0
    for position in ranked:
        line = _line_for(segments[position], position)
        cost = len(line) + 1
        if lines and used + cost > max_chars:
            continue
        if not lines and cost > max_chars:
            line = line[:max_chars - 1] + "…"
            cost = len(line) + 1
        lines.append(line)
        used += cost
    return lines


def _segments_with_idx(vid, segments):
    """内存 ASR 段没有 idx；签名必须用带 idx 的库内段，否则永远对不上。"""
    if segments and all(s.get("idx") is not None for s in segments):
        return segments
    try:
        stored = db.get_timeline(vid).get("segments") or []
    except Exception:
        stored = []
    return stored or segments


def _known_speaker_state(vid, segments):
    """当前分组的已知姓名集合。

    manual 永远不能被自动命名覆盖（即使因分组失配 confirmed=0）；
    auto 姓名只在其签名仍匹配当前分组时才算已知，否则允许按新分组重新命名。
    """
    present = {db.speaker_id(s.get("speaker")) for s in segments
               if s.get("speaker") is not None}
    by_speaker = {key: db.speaker_signature(segments, key) for key in present}
    known = set()
    for alias in db.get_speaker_aliases(vid):
        key = db.speaker_id(alias.get("speaker"))
        if alias.get("source") == "manual" or (
                alias.get("confirmed") and alias.get("signature") == by_speaker.get(key)):
            known.add(key)
    return present, by_speaker, known


def resolve_names(vid, segments):
    segments = _segments_with_idx(vid, segments)
    if not segments:
        return {}
    present, by_speaker, known = _known_speaker_state(vid, segments)
    if not present or present <= known:
        # 所有说话人都已有可信姓名：不为了“再确认一次”把字幕发给付费 LLM。
        return {}
    lines = "\n".join(_select_segment_lines(segments))
    content, _, _ = _call_llm([
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": lines},
    ], timeout=90)
    text = content.strip()
    if text.startswith("```"):
        text = text.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    data = json.loads(text)
    candidates = data.get("speakers", []) if isinstance(data, dict) else []
    by_idx = {int(s.get("idx", i)): s for i, s in enumerate(segments)}
    result = {}
    for item in candidates:
        if not isinstance(item, dict):
            continue
        speaker = db.speaker_id(item.get("speaker"))
        name = str(item.get("name") or "").strip()
        try:
            evidence_idx = int(item.get("evidence_idx"))
            confidence = float(item.get("confidence") or 0)
        except (TypeError, ValueError):
            continue
        evidence = by_idx.get(evidence_idx)
        if (speaker not in by_speaker
                or speaker in known or not name or len(name) > 30 or confidence < 80
                or evidence is None or name not in (evidence.get("text") or "")):
            continue
        signature = by_speaker[speaker]
        db.save_speaker_alias(vid, speaker, name, evidence_idx, "auto", signature, True)
        result[speaker] = {"name": name, "evidence_idx": evidence_idx,
                           "source": "auto", "confirmed": True,
                           "ai_inferred": True}
    if result:
        # 顶层标记便于前端区分“AI 推断”与“人工确认”，并提示可一键撤销/改名。
        result["ai_inferred"] = True
    return result
