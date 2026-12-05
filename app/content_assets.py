# -*- coding: utf-8 -*-
"""内容清单：图片/视频混合资产的规范化、落盘与视觉采样映射。

抖音的“图片 + 视频”作品里，静态图片没有时间轴：本模块绝不替图片生成
时长、时间戳或音频轨。ASR 只消费真实带声音的资产，视觉采样按资产类型
取图，图片永远以 timestamp=None 呈现。label 只是展示序号：静态图 图N、
动图/实况 动图N，资产 id 与 order 始终留在原位置。
"""
import datetime
import html
import json
import math
import os
import re
import tempfile

MANIFEST_FILENAME = "content_manifest.json"
ASSET_KINDS = ("image", "video", "audio")
MANIFEST_KINDS = ("image", "video", "audio", "mixed")
IMAGE_MOTIONS = ("still", "animation", "live", "unknown")
# 动图/实况在展示上独立编号（动图1、动图2…），静态图继续 图1、图2…。
DYNAMIC_IMAGE_MOTIONS = ("animation", "live")
MOTION_LABEL_PREFIX = "动图"
LABEL_PREFIX = {"image": "图", "video": "视频", "audio": "音频"}
DESCRIPTION_MAX_CHARS = 2000
_ZERO_WIDTH_RE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060\ufeff\u180e]")
_HTML_BREAK_RE = re.compile(r"(?i)<br\s*/?>|</(?:p|div|li|h[1-6])\s*>")
_HTML_DROP_RE = re.compile(r"(?is)<(?:script|style)\b.*?</(?:script|style)\s*>")
_HTML_TAG_RE = re.compile(r"<[^>]{0,400}>")

_URL_SCHEMES = ("http://", "https://")
_IMAGE_EXTENSIONS = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".webp": "image/webp", ".gif": "image/gif", ".avif": "image/avif",
    ".bmp": "image/bmp", ".heic": "image/heic",
}
_VIDEO_EXTENSIONS = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime",
    ".webm": "video/webm", ".mkv": "video/x-matroska",
}
_AUDIO_EXTENSIONS = {
    ".m4a": "audio/mp4", ".mp3": "audio/mpeg", ".aac": "audio/aac",
    ".wav": "audio/wav", ".ogg": "audio/ogg", ".flac": "audio/flac",
}


class ManifestPathError(ValueError):
    """清单里的路径越界或不合法。"""


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _description(value):
    """简介清洗：保留换行与 #话题，去 HTML/零宽字符和多余空行。"""
    text = _HTML_DROP_RE.sub(" ", str(value or ""))
    text = _HTML_BREAK_RE.sub("\n", text)
    text = _HTML_TAG_RE.sub("", text)
    text = html.unescape(text).replace("\u00a0", " ")
    text = _ZERO_WIDTH_RE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines, blank = [], False
    for raw_line in text.split("\n"):
        line = re.sub(r"[ \t\f\v]+", " ", raw_line).strip()
        if line:
            lines.append(line)
            blank = False
        elif lines and not blank:
            lines.append("")
            blank = True
    return "\n".join(lines).strip()[:DESCRIPTION_MAX_CHARS]


def _positive_int(value):
    try:
        number = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number > 0 else None


def _duration(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:  # NaN / inf / 0 / 负数都不可信
        return None
    return number


def _bool_or_none(value):
    return value if isinstance(value, bool) else None


def _motion_frames(value, workdir=None):
    """动图帧数或代表帧路径清单：两种契约都保留，路径必须落在任务目录内。"""
    if isinstance(value, (list, tuple)):
        frames = []
        for frame in value:
            rel = _coerce_path(frame, workdir)
            if rel:
                frames.append(rel)
        return frames
    return _positive_int(value)


def _content_type(value):
    text = _text(value).split(";")[0].strip().lower()
    return text if "/" in text else ""


def _extension(url):
    path = str(url or "").split("?", 1)[0].split("#", 1)[0].lower()
    _, ext = os.path.splitext(path)
    return ext


def _type_from_source(url, content_type=""):
    if content_type.startswith("image/"):
        return "image"
    if content_type.startswith("video/"):
        return "video"
    if content_type.startswith("audio/"):
        return "audio"
    ext = _extension(url)
    if ext in _IMAGE_EXTENSIONS:
        return "image"
    if ext in _VIDEO_EXTENSIONS:
        return "video"
    if ext in _AUDIO_EXTENSIONS:
        return "audio"
    # 不以 URL 路径段（如 /video/）判断类型：图文作品的页面地址同样含 /video/。
    return ""


def _default_content_type(kind, url):
    ext = _extension(url)
    return {"image": _IMAGE_EXTENSIONS, "video": _VIDEO_EXTENSIONS,
            "audio": _AUDIO_EXTENSIONS}.get(kind, {}).get(ext, "")


def _safe_url(value):
    text = _text(value)
    return text if text.lower().startswith(_URL_SCHEMES) else ""


def _is_absolute_path(text):
    text = str(text or "")
    return (os.path.isabs(text) or bool(re.match(r"^[A-Za-z]:", text))
            or text.startswith("\\\\") or text.startswith("//"))


def _safe_relpath(value):
    """把清单路径规范成 workdir 内的 posix 相对路径；越界或绝对路径直接拒绝。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if "\x00" in text:
        raise ManifestPathError("清单路径包含非法字符")
    text = text.replace("\\", "/")
    if _is_absolute_path(text):
        raise ManifestPathError(f"清单路径必须是任务目录内的相对路径：{text}")
    parts = []
    for part in text.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ManifestPathError(f"清单路径不允许越界：{text}")
        parts.append(part)
    return "/".join(parts)


def _coerce_path(value, workdir=None):
    """绝对路径只有在 workdir 内才转成相对路径，否则拒绝。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if not _is_absolute_path(text):
        return _safe_relpath(text)
    if not workdir:
        raise ManifestPathError(f"无法校验绝对路径是否越界：{text}")
    root = os.path.realpath(os.path.abspath(workdir))
    target = os.path.realpath(text)
    try:
        inside = os.path.commonpath([root, target])
    except ValueError as exc:                     # Windows 不同盘符
        raise ManifestPathError(f"清单路径不在任务目录内：{text}") from exc
    if os.path.normcase(inside) != os.path.normcase(root):
        raise ManifestPathError(f"清单路径不在任务目录内：{text}")
    return os.path.relpath(target, root).replace("\\", "/")


def _resolve_within(workdir, relpath):
    root = os.path.realpath(os.path.abspath(workdir))
    rel = _safe_relpath(relpath)
    target = os.path.realpath(os.path.join(root, rel))
    try:
        inside = os.path.commonpath([root, target])
    except ValueError as exc:
        raise ManifestPathError(f"路径不在任务目录内：{relpath}") from exc
    if os.path.normcase(inside) != os.path.normcase(root):
        raise ManifestPathError(f"路径不在任务目录内：{relpath}")
    return target


def _unwrap(data):
    if isinstance(data, (list, tuple)):
        return {"items": list(data)}
    if not isinstance(data, dict):
        return {}
    inner = data.get("content_manifest")
    if isinstance(inner, dict):
        return inner
    if "items" not in data and isinstance(data.get("assets"), (list, tuple)):
        return dict(data, items=list(data["assets"]))
    return data


def _normalize_item(raw, workdir=None):
    if not isinstance(raw, dict):
        return None
    kind = _text(raw.get("kind")).lower()
    url = _safe_url(raw.get("source_url") or raw.get("url"))
    content_type = _content_type(raw.get("content_type"))
    if kind not in ASSET_KINDS:
        kind = _type_from_source(url, content_type)
    if kind not in ASSET_KINDS:
        return None
    path = _coerce_path(raw.get("path"), workdir)
    frames = []
    for frame in raw.get("frames") or []:
        rel = _coerce_path(frame, workdir)
        if rel:
            frames.append(rel)
    if not url and not path:
        return None
    motion = _text(raw.get("motion")).lower()
    if kind == "image":
        if motion not in IMAGE_MOTIONS:
            motion = "still"
        if motion == "still":
            duration, has_audio = None, False
        elif motion == "animation":
            duration, has_audio = _duration(raw.get("duration")), False
        else:                        # live / unknown：只有真实实况视频才带时长
            duration = _duration(raw.get("duration")) if motion == "live" else None
            has_audio = _bool_or_none(raw.get("has_audio"))
    else:
        motion = ""
        duration = _duration(raw.get("duration"))
        has_audio = _bool_or_none(raw.get("has_audio"))
    item = {
        "id": _text(raw.get("id")),
        "kind": kind,
        "order": _positive_int(raw.get("order")),
        "label": _text(raw.get("label")),
        "source_url": url,
        "width": _positive_int(raw.get("width")),
        "height": _positive_int(raw.get("height")),
        "duration": duration,
        "has_audio": has_audio,
        "page_video_id": _text(raw.get("page_video_id")),
        "content_type": content_type or _default_content_type(kind, url),
        "path": path,
    }
    if kind == "image":
        item["motion"] = motion
        motion_frames = _motion_frames(raw.get("motion_frames"), workdir)
        if motion_frames:
            item["motion_frames"] = motion_frames
        live_url = _safe_url(raw.get("live_video_url"))
        if live_url:
            item["live_video_url"] = live_url
        live_path = _coerce_path(raw.get("live_video_path"), workdir)
        if live_path:
            item["live_video_path"] = live_path
    if frames:
        item["frames"] = frames
    saved = raw.get("saved")
    if isinstance(saved, bool):
        item["saved"] = saved
    return item


def _item_key(item):
    if item["source_url"]:
        return (item["kind"], "url:" + item["source_url"])
    if item["path"]:
        return (item["kind"], "path:" + item["path"])
    return None


def _fill_missing(target, extra):
    for key, value in extra.items():
        if key in ("id", "kind", "order", "label") or key == "frames":
            continue
        if target.get(key) in (None, "", False) and value not in (None, "", False):
            target[key] = value
    if not target.get("frames") and extra.get("frames"):
        target["frames"] = list(extra["frames"])


def derive_kind(items, explicit=None):
    """按资产真实类型决定清单类型；显式 kind 只在没有条目时生效。"""
    kinds = {item["kind"] for item in items if item.get("kind") in ASSET_KINDS}
    if not kinds:
        return explicit if explicit in MANIFEST_KINDS else ""
    if len(kinds) == 1:
        return next(iter(kinds))
    return "mixed"


def _label_group(item):
    """显示分组：静态图与动图/实况分别编号，视频/音频各自计数。"""
    if item.get("kind") != "image":
        return item.get("kind") or "image"
    motion = str(item.get("motion") or "").lower()
    return "motion" if motion in DYNAMIC_IMAGE_MOTIONS else "image"


def assign_labels(items):
    """按显示分组重排 label（图1…、动图1…、视频1…）；id/order 留在原位置。

    旧清单的全局图片序号（例如实况图的 图4）不再沿用：调用方按 id、index
    映射旧引用，label 只负责展示。
    """
    counters = {}
    for item in items:
        group = _label_group(item)
        ordinal = counters.get(group, 0) + 1
        counters[group] = ordinal
        prefix = MOTION_LABEL_PREFIX if group == "motion" else LABEL_PREFIX[group]
        item["label"] = f"{prefix}{ordinal}"
    return items


def normalize_manifest(data, workdir=None):
    """把清单/资产数组规范化；图片显示标签按静态/动图分组重排。

    静态图与纯动画图没有时长/音轨；实况图片的时长与音轨只来自真实附属
    视频。id、order 不因标签重排而改变。
    """
    payload = _unwrap(data)
    raw_items = payload.get("items", payload.get("assets")) or []
    if not isinstance(raw_items, (list, tuple)):
        raise ValueError("内容清单 items 必须是数组")

    decorated = []
    for index, raw in enumerate(raw_items):
        item = _normalize_item(raw, workdir)
        if not item:
            continue
        decorated.append((item["order"] if item["order"] else index + 1, index, item))
    decorated.sort(key=lambda row: (row[0], row[1]))

    items, seen, seen_ids = [], {}, set()
    for _, _, item in decorated:
        key = _item_key(item)
        if key is not None:
            previous = seen.get(key)
            if previous is not None:
                _fill_missing(previous, item)
                continue
            seen[key] = item
        items.append(item)

    assign_labels(items)
    counters = {}
    for order, item in enumerate(items, start=1):
        item["order"] = order
        ordinal = counters.get(item["kind"], 0) + 1
        counters[item["kind"]] = ordinal
        if not item["id"]:
            item["id"] = f"{item['kind']}-{ordinal}"
        if item["id"] in seen_ids:
            item["id"] = f"{item['id']}-{order}"
        seen_ids.add(item["id"])

    main_video_path = _coerce_path(payload.get("main_video_path"), workdir)
    if not main_video_path:
        for item in items:
            if item["kind"] == "video" and item["path"]:
                main_video_path = item["path"]
                break

    created_at = payload.get("created_at")
    if isinstance(created_at, datetime.datetime):
        created_at = created_at.astimezone(datetime.timezone.utc) \
            .strftime("%Y-%m-%dT%H:%M:%SZ")
    else:
        created_at = _text(created_at)

    manifest = {
        "kind": derive_kind(items, _text(payload.get("kind")).lower()),
        "created_at": created_at,
        "main_video_path": main_video_path,
        "items": items,
    }
    target_id = _text(payload.get("target_video_id"))
    if target_id:
        manifest["target_video_id"] = target_id
    source_url = _safe_url(payload.get("source_url"))
    if source_url:
        manifest["source_url"] = source_url
    title = _text(payload.get("title"))
    if title:
        manifest["title"] = title[:120]
    description = _description(payload.get("description"))
    if description:
        # 空简介不写字段：旧清单/旧总结指纹不被无内容字段扰动。
        manifest["description"] = description
    return manifest


def manifest_file(workdir):
    return os.path.join(os.path.abspath(workdir), MANIFEST_FILENAME)


def write_manifest(workdir, assets, kind=None):
    """规范化后原子写入 `<workdir>/content_manifest.json`，返回写入的清单。"""
    workdir = os.path.abspath(workdir)
    payload = _unwrap(assets)
    payload = dict(payload)
    if kind in MANIFEST_KINDS and not payload.get("kind"):
        payload["kind"] = kind
    manifest = normalize_manifest(payload, workdir=workdir)
    if kind in MANIFEST_KINDS and not manifest["items"]:
        manifest["kind"] = kind
    if not manifest["created_at"]:
        manifest["created_at"] = _utc_now()

    os.makedirs(workdir, exist_ok=True)
    path = manifest_file(workdir)
    fd, tmp = tempfile.mkstemp(prefix=".content-manifest.", suffix=".json", dir=workdir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(manifest, file, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return manifest


def load_manifest(workdir):
    """读取任务目录的内容清单；没有清单时返回空清单，格式错误时明确失败。"""
    path = manifest_file(workdir)
    if not os.path.isfile(path):
        return {"kind": "", "created_at": "", "main_video_path": "", "items": []}
    with open(path, encoding="utf-8-sig") as file:
        try:
            data = json.load(file)
        except ValueError as exc:
            raise ValueError(f"内容清单无法解析：{exc}") from exc
    return normalize_manifest(data, workdir=workdir)


def asset_path(workdir, asset):
    """资产在任务目录内的绝对路径；空路径返回空串，越界抛 ManifestPathError。"""
    if isinstance(asset, dict):
        rel = asset.get("path") or ""
    else:
        rel = asset or ""
    if not rel:
        return ""
    return _resolve_within(workdir, rel)


def _same_file(left, right):
    return os.path.normcase(os.path.normpath(left)) == os.path.normcase(os.path.normpath(right))


def _path_matches(stored, given, workdir=None):
    stored = str(stored or "").strip()
    given = str(given or "").strip()
    if not stored or not given:
        return False
    if workdir:
        try:
            return _same_file(_resolve_within(workdir, stored),
                              _resolve_within(workdir, given))
        except ManifestPathError:
            if not _is_absolute_path(given):
                return False
            try:
                return _same_file(_resolve_within(workdir, stored),
                                  os.path.realpath(given))
            except ManifestPathError:
                return False
    left = stored.replace("\\", "/")
    right = given.replace("\\", "/")
    if os.path.normcase(left) == os.path.normcase(right):
        return True
    return os.path.normcase(right).endswith("/" + os.path.normcase(left))


def asset_for_path(manifest, path, workdir=None):
    """按文件路径找对应资产；越界路径直接视为未命中。"""
    text = str(path or "").strip()
    if not text:
        return None
    items = normalize_manifest(manifest)["items"]
    for item in items:
        if item["path"] and _path_matches(item["path"], text, workdir):
            return item
    return None


def asset_for_frame(manifest, frame_path, workdir=None):
    """把抽帧文件映射到视频资产；图片资产永远不会认领视频抽帧。"""
    items = normalize_manifest(manifest)["items"]
    direct = asset_for_path({"items": items}, frame_path, workdir=workdir)
    if direct:
        return direct if direct["kind"] in ("video", "audio") else None
    for item in items:
        if item["kind"] not in ("video", "audio"):
            continue
        for frame in item.get("frames") or []:
            if _path_matches(frame, frame_path, workdir):
                return item
    videos = [item for item in items if item["kind"] == "video"]
    if len(videos) == 1:
        return videos[0]
    return None


def _sample_entries(video_sampled):
    if not video_sampled:
        return []
    if isinstance(video_sampled, dict):
        entries = list(video_sampled.items())
    else:
        entries = []
        for sample in video_sampled:
            if isinstance(sample, dict):
                path = sample.get("path") or sample.get("file") or ""
                stamp = sample.get("timestamp", sample.get("time"))
                entries.append((path, stamp))
            else:
                entries.append((sample, None))
    out = []
    for path, stamp in entries:
        path = str(path or "").strip()
        if not path:
            continue
        try:
            timestamp = float(stamp)
        except (TypeError, ValueError):
            timestamp = None
        if timestamp is not None and (timestamp != timestamp or timestamp < 0):
            timestamp = None
        out.append({"path": path.replace("\\", "/"), "timestamp": timestamp})
    return out


def visual_samples(manifest, video_sampled=None):
    """视觉输入：图片按清单顺序、时间戳为空；视频抽帧沿用真实时间戳。"""
    normalized = normalize_manifest(manifest)
    items = normalized["items"]
    pending = _sample_entries(video_sampled)
    assigned = {}
    loose = []
    for sample in pending:
        owner = asset_for_frame({"items": items}, sample["path"])
        sample = dict(sample, kind="video", asset_id=owner["id"] if owner else "",
                      label=owner["label"] if owner else "")
        if owner:
            assigned.setdefault(owner["id"], []).append(sample)
        else:
            loose.append(sample)

    samples = []
    for item in items:
        if item["kind"] == "image":
            samples.append({"asset_id": item["id"], "kind": "image",
                            "label": item["label"], "path": item["path"],
                            "timestamp": None, "duration": None})
        elif item["kind"] == "video":
            samples.extend(assigned.pop(item["id"], []))
    for item in items:
        if item["kind"] == "audio":
            samples.extend(assigned.pop(item["id"], []))
    samples.extend(loose)
    for sample in samples:
        sample.setdefault("duration", None)
    return samples


def audio_items(manifest):
    """参与 ASR 的媒体项：视频/音频，以及真实带音轨的实况附属片段。

    静态图与纯动画图没有音轨，永远不参与；实况图片也仍是 kind=image、
    保留 动图N 编号，只有 motion=live、has_audio=True 且已落盘
    live_video_path 时，才返回把 path 指向该附属视频的副本——ASR 读的是
    附属视频里的真实声音。清单里图片自己的 path 不会被改写。
    """
    sources = []
    for item in normalize_manifest(manifest)["items"]:
        if item["kind"] in ("video", "audio"):
            if item["has_audio"] is not False:
                sources.append(item)
            continue
        if (item["kind"] == "image"
                and str(item.get("motion") or "").lower() == "live"
                and item.get("has_audio") is True
                and item.get("live_video_path")):
            media = dict(item)
            media["path"] = item["live_video_path"]
            sources.append(media)
    return sources


def items_of_kind(manifest, kind):
    return [item for item in normalize_manifest(manifest)["items"]
            if item["kind"] == kind]
