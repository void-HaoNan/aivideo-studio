# -*- coding: utf-8 -*-
"""分享链接清洗与元数据解析。

目标：把「一段分享文案」变成可直接入库的规范链接、标题、标签、封面地址。
本地完成，不把用户链接发给第三方解析站；yt-dlp 不可用时自动降级为文案解析。
"""
import html
import http.client
import io
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import urllib.error

log = logging.getLogger("aivideo.metadata")

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # Windows 下不弹黑窗


def _subprocess_kwargs():
    if os.name == "nt" and _CREATE_NO_WINDOW:
        return {"creationflags": _CREATE_NO_WINDOW}
    return {}


def _storage_path(path: str) -> str:
    """封面入库路径：优先相对程序目录；跨盘（relpath 抛 ValueError）时返回绝对路径。

    冻结版程序目录（``_MEIPASS``）与 DATA_DIR 可能在同盘不同目录，也可能不同盘；
    后者无法表示成相对路径，返回绝对路径交给调用方（pipeline/main）换算。
    """
    try:
        return os.path.relpath(path, BASE).replace("\\", "/")
    except ValueError:
        return os.path.abspath(path)

URL_RE = re.compile(
    r"https?://[^\s\u2e80-\u2eff\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf"
    r"\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef，。；、）)\]}\"']+",
    re.I,
)
HASHTAG_RE = re.compile(r"#([^\s#，。；、）)\]}\"']{1,32})")
TRACK_PREFIXES = ("utm_", "spm_", "share_", "ref_", "from_", "hs_")
DROP_KEYS = {
    "vd_source", "spm_id_from", "share_source", "share_mid", "share_plat",
    "share_session_id", "share_tag", "share_times", "unique_k", "u_code",
    "buvid", "buvid_v2", "buvid_v3", "buvid_fp", "timestamp", "ts", "seid",
    "from_source", "source", "scene", "goto", "click_id", "log_id", "msToken",
    "X-Bogus", "verifyFp", "s_v_web_id", "a_bogus", "webid", "wid",
}
KEEP_KEYS = {"v", "t", "list", "bvid", "avid", "modal_id", "video_id", "id"}
# B站视频路径已含 BV/av 时，查询串里的身份参数会制造同一视频的第二个 source。
BILIBILI_PLAY_KEYS = ("p", "t")
BILIBILI_VIDEO_PATH_RE = re.compile(r"^/video/(BV[0-9A-Za-z]{10}|av\d+)(?:/|$)", re.I)
BILIBILI_BV_RE = re.compile(r"^BV[0-9A-Za-z]{10}$", re.I)
PLATFORM_RULES = (
    ("douyin", ("douyin.com", "iesdouyin.com")),
    ("bilibili", ("bilibili.com", "b23.tv", "bili2233.cn")),
    ("youtube", ("youtube.com", "youtu.be", "youtube-nocookie.com")),
    ("twitter", ("x.com", "twitter.com")),
)
NOISE_TITLE = re.compile(
    r"[\s\-—_|｜:：]*("
    r"抖音|哔哩哔哩|bilibili|b站|YouTube|快手|小红书|微博|西瓜视频"
    r"|超清|高清|完整版|原视频"
    r")[\s\-—_|｜:：]*", re.I)
# 分享模板噪声只在分享文案里清理，且要求是独立片段，避免误删
# 「手机如何复制链接到剪贴板」这类正常标题中的「复制链接/复制此链接」。
SHARE_NOISE_RE = re.compile(
    r"(?<![^\s\-—_|｜:：，,。；、])("
    r"复制此链接"
    r"|复制链接[，,、\s]*打开[^\s，。；、]{0,8}"
    r"|复制打开[^\s，。；、]{0,8}"
    r"|打开抖音[^\s，。；、]{0,6}"
    r"|打开APP"
    r"|长按复制"
    r"|已分享"
    r")[\s\-—_|｜:：，,。；、]*", re.I)
GENERIC_TAGS = {"热点", "热门", "推荐", "视频", "分享", "日常", "搞笑", "精选", "原创"}
DOUYIN_METRIC_PREFIX = re.compile(
    r"^(?:\d+(?:\.\d+)?\s+[A-Za-z]\s+)?"
    r"\d{1,2}/\d{1,2}\s*[·•:]?\s*\d{1,2}(?:am|pm)\s+[A-Za-z]+:/\s*", re.I)


def _hostname(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        host = urllib.parse.urlsplit(raw if "://" in raw else "//" + raw).hostname or ""
    except ValueError:
        return ""
    return host.rstrip(".").lower()


def _host_matches(host: str, suffixes) -> bool:
    return any(host == suffix or host.endswith("." + suffix) for suffix in suffixes)


def detect_platform(url: str) -> str:
    if os.path.isfile(url or ""):
        return "local"
    host = _hostname(url)
    for name, keys in PLATFORM_RULES:
        if _host_matches(host, keys):
            return name
    return "generic"


def _clean_hashtag(tag: str) -> str:
    tag = re.sub(r"\s+", "", tag or "").strip("# .,;:!?，。；：！？")
    if not tag or tag.lower() in GENERIC_TAGS or len(tag) > 30:
        return ""
    return tag


DESCRIPTION_MAX_CHARS = 2000
# 零宽/方向控制字符：会污染摘要指纹与展示，清洗时直接去掉。
_ZERO_WIDTH_RE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060\ufeff\u180e]")
_HTML_BREAK_RE = re.compile(r"(?i)<br\s*/?>|</(?:p|div|li|h[1-6])\s*>")
_HTML_DROP_RE = re.compile(r"(?is)<(?:script|style)\b.*?</(?:script|style)\s*>")
_HTML_TAG_RE = re.compile(r"<[^>]{0,400}>")


def clean_description(text) -> str:
    """清洗作品简介：保留换行与 #话题，去 HTML/零宽字符和多余空行。"""
    value = str(text or "")
    value = _HTML_DROP_RE.sub(" ", value)
    value = _HTML_BREAK_RE.sub("\n", value)
    value = _HTML_TAG_RE.sub("", value)
    value = html.unescape(value).replace("\u00a0", " ")
    value = _ZERO_WIDTH_RE.sub("", value)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    lines, blank = [], False
    for raw_line in value.split("\n"):
        line = re.sub(r"[ \t\f\v]+", " ", raw_line).strip()
        if line:
            lines.append(line)
            blank = False
        elif lines and not blank:
            lines.append("")
            blank = True
    return "\n".join(lines).strip()[:DESCRIPTION_MAX_CHARS]


def clean_title(title: str) -> str:
    """去掉标题里的平台尾巴、重复空白与冗余符号。"""
    s = re.sub(r"\s+", " ", (title or "")).strip()
    s = DOUYIN_METRIC_PREFIX.sub("", s)
    s = HASHTAG_RE.sub(" ", s)
    s = NOISE_TITLE.sub(" ", s)
    s = re.sub(r"\s*[-—_|｜]{2,}\s*", " ", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" -—_|｜:：,，.。;；、")
    return s[:120]


SHARE_CONTEXT_MARKERS = (
    "复制此链接", "复制这段内容",
    "来自哔哩哔哩", "来自bilibili", "来自B站", "打开哔哩哔哩", "打开B站",
    "来自YouTube", "打开YouTube", "Watch on YouTube",
    "来自抖音", "打开抖音", "打开Dou音",
)
_SHARE_CONTEXT_BEFORE = re.compile(
    r"(?:" + "|".join(re.escape(marker) for marker in SHARE_CONTEXT_MARKERS) +
    r")[\s:：，,。；;、\-—_|｜]*$", re.I)
_SHARE_CONTEXT_AFTER = re.compile(
    r"^[\s:：，,。；;、\-—_|｜]*(?:" +
    "|".join(re.escape(marker) for marker in SHARE_CONTEXT_MARKERS) + r")", re.I)


def _share_context_url(text, urls):
    """按固定分享提示与链接的紧邻关系选择视频链接，不按平台优先级猜测。"""
    for match in URL_RE.finditer(text):
        before = text[max(0, match.start() - 48):match.start()]
        after = text[match.end():match.end() + 48]
        if _SHARE_CONTEXT_BEFORE.search(before) or _SHARE_CONTEXT_AFTER.match(after):
            return match.group(0)
    return ""


def clean_share_text(raw: str) -> dict:
    """从整段分享文案里拆出链接、可读标题和 #标签。"""
    text = raw or ""
    urls = URL_RE.findall(text)
    url = _share_context_url(text, urls) or (urls[0] if urls else "")
    url = url.rstrip(".,;:!?，。；：！？）)]}】") if url else ""
    tags = []
    for t in HASHTAG_RE.findall(text):
        t = _clean_hashtag(t)
        if t and t not in tags:
            tags.append(t)
        if len(tags) >= 12:
            break
    # 去掉 URL、@账号、话题后，剩余部分通常就是分享文案里的标题
    body = URL_RE.sub(" ", text)
    body = re.sub(r"@[^\s，。；、]{1,30}", " ", body)
    body = HASHTAG_RE.sub(" ", body)
    body = re.sub(r"https?://\S+", " ", body)
    body = SHARE_NOISE_RE.sub(" ", body)
    body = clean_title(body)
    if len(body) < 2:
        body = ""
    return {"url": url, "title": body, "tags": tags}


def _filtered_query(url: str, extra_keep=()) -> list:
    q = urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query, keep_blank_values=False)
    out = []
    for k, v in q:
        low = k.lower()
        if low in DROP_KEYS or low.startswith(TRACK_PREFIXES):
            continue
        if low.startswith("share") or low.endswith("_source") or low.startswith("from"):
            continue
        if k in KEEP_KEYS or k in extra_keep:
            out.append((k, v))
    return out


def _bilibili_search_page(parts, host: str) -> bool:
    """B站搜索页不是视频，Python 侧与插件一致返回空。"""
    path = parts.path or ""
    return host.startswith("search.") or path == "/search" or path.startswith("/search/")


def _bilibili_video_id(parts, host: str) -> str:
    """只从视频路径或结构化 bvid/aid 参数取身份，避免搜索页里的 BV 字样被当成视频。"""
    path = parts.path or ""
    if _bilibili_search_page(parts, host):
        return ""
    match = BILIBILI_VIDEO_PATH_RE.match(path)
    if match:
        raw = match.group(1)
        return ("BV" if raw[:2].lower() == "bv" else "av") + raw[2:]
    query = urllib.parse.parse_qs(parts.query, keep_blank_values=False)
    bvid = (query.get("bvid") or [""])[0].strip()
    if BILIBILI_BV_RE.match(bvid):
        return "BV" + bvid[2:]
    for key in ("avid", "aid"):
        value = (query.get(key) or [""])[0].strip()
        if value.isdigit():
            return "av" + value
    return ""


def _bilibili_play_query(url: str) -> str:
    query = urllib.parse.parse_qsl(
        urllib.parse.urlsplit(url).query, keep_blank_values=False)
    return urllib.parse.urlencode(
        [(key, value) for key, value in query if key in BILIBILI_PLAY_KEYS])


def bilibili_identity(url: str):
    """B 站视频的精确身份 (BV/av 号, 分P)；非 B 站或无法识别时返回 None。

    只认视频路径或 bvid/avid/aid 参数，旧版 source 里的 id/v/list/avid 等
    附属参数不会改变身份，也不会把搜索页里的 BV 字样当成视频。
    """
    try:
        parts = urllib.parse.urlsplit((url or "").strip())
    except ValueError:
        return None
    if detect_platform(url) != "bilibili":
        return None
    video_id = _bilibili_video_id(parts, _hostname(url))
    if not video_id:
        return None
    query = urllib.parse.parse_qs(parts.query, keep_blank_values=False)
    part = (query.get("p") or [""])[0].strip()
    if not part.isdigit() or int(part) < 1:
        part = "1"
    else:
        part = str(int(part))       # p=01 与 p=1 是同一分P
    return video_id, part


def normalize_url(raw: str) -> str:
    """去掉追踪参数，按平台重建规范链接；不改动能定位视频的核心参数。"""
    url = (raw or "").strip()
    if not url.startswith(("http://", "https://")):
        return url
    parts = urllib.parse.urlsplit(url)
    netloc = parts.netloc.lower()
    host = _hostname(url)
    path = parts.path.rstrip("/")

    if _host_matches(host, ("youtu.be",)):
        vid = path.strip("/").split("/")[0]
        return f"https://www.youtube.com/watch?v={vid}" if vid else url
    if _host_matches(host, ("youtube.com", "youtube-nocookie.com")):
        q = dict(_filtered_query(url))
        if not q.get("v"):
            m = re.search(r"/(?:embed|shorts|live)/([A-Za-z0-9_\-]{6,})", path)
            if m:
                q["v"] = m.group(1)
        if q.get("v"):
            return "https://www.youtube.com/watch?v=" + q["v"]
        return urllib.parse.urlunsplit(("https", "www.youtube.com", path, urllib.parse.urlencode(q), ""))

    if _host_matches(host, ("b23.tv", "bili2233.cn")):
        # 短链交给 yt-dlp / 浏览器按重定向处理，这里先剥掉追踪参数
        return urllib.parse.urlunsplit(("https", host, path, "", ""))
    if _host_matches(host, ("bilibili.com",)):
        if _bilibili_search_page(parts, host):
            return ""
        vid = _bilibili_video_id(parts, host)
        if vid:
            q = _bilibili_play_query(url)
            return "https://www.bilibili.com/video/" + vid + ("?" + q if q else "")
        q = urllib.parse.urlencode(_filtered_query(url, extra_keep=("p",)))
        return urllib.parse.urlunsplit(("https", host, path, q, ""))

    if _host_matches(host, ("douyin.com", "iesdouyin.com")):
        q = dict(urllib.parse.parse_qsl(parts.query))
        vid = q.get("modal_id") or q.get("video_id") or q.get("aweme_id")
        if vid:
            return "https://www.douyin.com/video/" + str(vid).strip("/")
        m = re.search(r"/video/(\d+)", path)
        if m:
            return "https://www.douyin.com/video/" + m.group(1)
        if host == "v.douyin.com":
            q2 = urllib.parse.urlencode(_filtered_query(url))
            return urllib.parse.urlunsplit(("https", host, path, q2, ""))
        q2 = urllib.parse.urlencode(_filtered_query(url))
        return urllib.parse.urlunsplit(("https", "www.douyin.com", path, q2, ""))

    if _host_matches(host, ("x.com", "twitter.com")):
        # 推文身份只认 status 编号；s/t 等分享追踪参数全部丢弃，
        # twitter.com 与 x.com 归一到同一 source，避免同推重复建任务。
        m = re.match(r"/i/(?:web/)?status/(\d+)", path)
        if m:
            return "https://x.com/i/status/" + m.group(1)
        m = re.match(r"/([^/]+)/status(?:es)?/(\d+)", path)
        if m and m.group(1) != "i":
            return "https://x.com/" + m.group(1) + "/status/" + m.group(2)
        return ""

    q = urllib.parse.urlencode(_filtered_query(url))
    return urllib.parse.urlunsplit((parts.scheme or "https", netloc, path, q, ""))


_DOUYIN_WORK_PATH_RE = re.compile(r"/(?:video|note)/\d+")
_DOUYIN_ID_KEYS = ("modal_id", "video_id", "aweme_id")


def is_douyin_non_work_url(url: str) -> bool:
    """抖音链接是否无法定位到具体作品（用户主页/搜索页/首页等）。

    分享短链（v.douyin.com）先放行，由浏览器重定向后再判定目标作品；
    只有 video/note 编号或 modal_id 类参数才算作品链接。
    """
    host = _hostname(url)
    if not _host_matches(host, ("douyin.com", "iesdouyin.com")):
        return False
    if host == "v.douyin.com":
        return False
    try:
        parts = urllib.parse.urlsplit((url or "").strip())
    except ValueError:
        return False
    query = urllib.parse.parse_qs(parts.query, keep_blank_values=False)
    if any((query.get(key) or [""])[0].strip().isdigit()
           for key in _DOUYIN_ID_KEYS):
        return False
    return not bool(_DOUYIN_WORK_PATH_RE.search(parts.path or ""))


def yt_dlp_exe():
    """yt-dlp 可执行文件：优先项目自带，其次系统 PATH。第2批-2：pipeline 也复用此实现。"""
    exe = os.path.join(os.path.dirname(PY), "yt-dlp.exe")
    if os.path.isfile(exe):
        return exe
    return shutil.which("yt-dlp")


def _parse_info(info: dict, share: dict, canonical: str) -> dict:
    """把 yt-dlp info 与分享文案合并，文案优先保留人类可读的标题/标签。"""
    title = clean_title(info.get("title") or "") or share["title"] or os.path.basename(canonical)
    tags = []
    for t in list(share["tags"]) + [str(x) for x in (info.get("tags") or []) if x]:
        t = _clean_hashtag(t)
        if t and t not in tags:
            tags.append(t)
        if len(tags) >= 12:
            break
    thumb = info.get("thumbnail") or ""
    if not thumb:
        thumbs = [x for x in (info.get("thumbnails") or []) if isinstance(x, dict) and x.get("url")]
        if thumbs:
            thumb = thumbs[-1]["url"]
    duration = info.get("duration") or 0
    try:
        duration = float(duration)
    except Exception:
        duration = 0.0
    return {
        "source": canonical,
        "platform": detect_platform(canonical),
        "title": title[:120],
        "author": str(info.get("uploader") or info.get("channel") or "").strip()[:80],
        "tags": tags,
        "thumbnail_url": thumb,
        "duration": duration,
        "description": clean_description(info.get("description")),
    }


def _numeric_duration(value):
    try:
        duration = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    return duration if duration >= 0 else 0.0


def _bilibili_entry_url(entry, fallback_id=""):
    """从 yt-dlp 条目还原可再次导入的 B 站视频链接。"""
    for key in ("webpage_url", "original_url", "url"):
        value = str(entry.get(key) or "").strip()
        if value.startswith(("http://", "https://")):
            return value
        if BILIBILI_BV_RE.match(value) or re.match(r"^av\d+$", value, re.I):
            return _bilibili_entry_url({"id": value})
    entry_id = str(entry.get("id") or fallback_id or "").strip()
    if entry_id:
        if entry_id.lower().startswith("bv"):
            entry_id = "BV" + entry_id[2:]
            return f"https://www.bilibili.com/video/{entry_id}"
        if entry_id.lower().startswith("av") or entry_id.isdigit():
            number = entry_id[2:] if entry_id.lower().startswith("av") else entry_id
            return f"https://www.bilibili.com/video/av{number}"
    return ""


def is_bare_bilibili_id(text: str) -> bool:
    """判断标题是否只是裸 BV/av 号（元数据抓取失败时的占位标题）。"""
    return bool(re.match(r"^(?:BV[0-9A-Za-z]{10}|av\d+)(?:\?.*)?$",
                         str(text or "").strip(), re.I))


def _fetch_bilibili_web_info(canonical: str, timeout: int = 10) -> dict:
    """直调 B 站公开视频详情接口获取真实标题、UP 主、简介、封面与时长。"""
    identity = bilibili_identity(canonical)
    if not identity:
        return {}
    video_id, part_num = identity
    if video_id.lower().startswith("bv"):
        query = "bvid=" + urllib.parse.quote(video_id)
    else:
        query = "aid=" + urllib.parse.quote(video_id[2:])
    api = "https://api.bilibili.com/x/web-interface/view?" + query
    request = urllib.request.Request(api, headers={
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"),
        "Referer": "https://www.bilibili.com/",
    })
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8", errors="ignore"))
    except Exception as exc:
        log.warning("B站公开视频接口获取失败（%s）：%s", video_id, exc)
        return {}
    if not isinstance(payload, dict) or payload.get("code") not in (0, None):
        return {}
    data = payload.get("data")
    if not isinstance(data, dict):
        return {}
    title = clean_title(str(data.get("title") or ""))
    pages = data.get("pages") if isinstance(data.get("pages"), list) else []
    try:
        part_idx = int(part_num or 1)
    except (TypeError, ValueError):
        part_idx = 1
    if part_idx > 1 and len(pages) >= part_idx:
        part_name = clean_title(str((pages[part_idx - 1] or {}).get("part") or ""))
        if part_name and part_name not in title:
            title = f"{title} - P{part_idx} {part_name}" if title else part_name
    owner = data.get("owner") if isinstance(data.get("owner"), dict) else {}
    thumb = str(data.get("pic") or "").strip()
    if thumb.startswith("//"):
        thumb = "https:" + thumb
    return {
        "title": title[:120],
        "author": str(owner.get("name") or "").strip()[:80],
        "description": clean_description(data.get("desc") or ""),
        "thumbnail_url": thumb,
        "duration": _numeric_duration(data.get("duration")),
    }


def fetch_bilibili_meta(url: str, timeout: int = 10) -> dict:
    """B 站元数据兜底：优先公开 web-interface/view 接口，失败再尝试本机 bit CLI。"""
    canonical = normalize_url(url)
    info = _fetch_bilibili_web_info(canonical, timeout=timeout)
    if info.get("title"):
        return info
    try:
        import bili_tools
        resolved = (bili_tools.resolve(canonical) or {}).get("item") or {}
        title = clean_title(str(resolved.get("title") or ""))
        if title and not is_bare_bilibili_id(title):
            thumb = str(resolved.get("cover") or "").strip()
            if thumb.startswith("//"):
                thumb = "https:" + thumb
            return {
                "title": title[:120],
                "author": str(resolved.get("author") or "").strip()[:80],
                "description": "",
                "thumbnail_url": thumb,
                "duration": _numeric_duration(resolved.get("duration")),
            }
    except Exception as exc:
        log.debug("B站 bit CLI 兜底解析不可用（%s）：%s", canonical, exc)
    return {}


def _bilibili_pagelist(canonical, timeout):
    """B 站公开分 P 接口：不依赖 yt-dlp，失败返回空列表。"""
    identity = bilibili_identity(canonical)
    if not identity:
        return []
    video_id, _part = identity
    if video_id.lower().startswith("bv"):
        query = "bvid=" + urllib.parse.quote(video_id)
    else:
        query = "aid=" + urllib.parse.quote(video_id[2:])
    api = "https://api.bilibili.com/x/player/pagelist?" + query + "&jsonp=jsonp"
    request = urllib.request.Request(api, headers={
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"),
        "Referer": "https://www.bilibili.com/",
    })
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8", errors="ignore"))
    except Exception:
        return []
    pages = data.get("data") if isinstance(data, dict) else None
    if not isinstance(pages, list):
        return []
    items = []
    for position, page in enumerate(pages, 1):
        if not isinstance(page, dict):
            continue
        number = page.get("page") or position
        try:
            number = int(number)
        except (TypeError, ValueError):
            number = position
        title = clean_title(str(page.get("part") or "")) or f"P{number}"
        items.append({
            "index": number,
            "title": title[:120],
            "url": f"https://www.bilibili.com/video/{video_id}?p={number}",
            "duration": _numeric_duration(page.get("duration")),
        })
    return items


def parse_bilibili_playlist(raw: str, timeout: int = 25) -> dict:
    """识别 B 站分 P / 合集链接，返回可逐条导入的条目列表。

    优先用 ``yt-dlp --flat-playlist -J``；不可用或失败时回退 B 站公开
    pagelist 接口。任何异常都降级为单条目，绝不阻断正常导入。
    """
    share = clean_share_text(raw or "")
    canonical = normalize_url(share["url"] or (raw or "").strip())
    fallback_title = (share["title"] or os.path.basename(canonical) or "B站视频")[:120]
    single = {
        "is_collection": False,
        "title": fallback_title,
        "items": [{"index": 1, "title": fallback_title,
                   "url": canonical, "duration": 0.0}],
    }
    if detect_platform(canonical) != "bilibili" or not canonical.startswith(
            ("http://", "https://")):
        return single

    explicit_collection = False
    try:
        parts = urllib.parse.urlsplit(canonical)
        query = urllib.parse.parse_qs(parts.query, keep_blank_values=False)
        explicit_collection = (bool((query.get("list") or [""])[0])
                               or "/list/" in (parts.path or ""))
    except ValueError:
        pass

    exe = yt_dlp_exe()
    if exe:
        try:
            proc = subprocess.run(
                [exe, "--flat-playlist", "-J", "--skip-download", "--no-warnings",
                 canonical],
                capture_output=True, text=True, encoding="utf-8", errors="ignore",
                timeout=timeout, **_subprocess_kwargs())
            if proc.returncode == 0 and (proc.stdout or "").strip().startswith("{"):
                info = json.loads(proc.stdout)
                entries = info.get("entries") if isinstance(info, dict) else None
                items = []
                for position, entry in enumerate(entries or [], 1):
                    if not isinstance(entry, dict):
                        continue
                    title = (clean_title(str(entry.get("title") or ""))
                             or f"P{position}")
                    items.append({
                        "index": position,
                        "title": title[:120],
                        "url": _bilibili_entry_url(entry, info.get("id", "")),
                        "duration": _numeric_duration(entry.get("duration")),
                    })
                if not items and isinstance(info, dict):
                    title = (clean_title(str(info.get("title") or ""))
                             or fallback_title)
                    items = [{
                        "index": 1,
                        "title": title[:120],
                        "url": canonical,
                        "duration": _numeric_duration(info.get("duration")),
                    }]
                if items:
                    title = clean_title(str(info.get("title") or "")) or fallback_title
                    return {
                        "is_collection": bool(len(items) > 1 or explicit_collection),
                        "title": title[:120],
                        "items": items,
                    }
        except Exception:
            pass

    items = _bilibili_pagelist(canonical, timeout)
    if items:
        return {
            "is_collection": bool(len(items) > 1 or explicit_collection),
            "title": fallback_title,
            "items": items,
        }
    return single


def _youtube_entry_url(entry):
    for key in ("webpage_url", "original_url", "url"):
        value = str(entry.get(key) or "").strip()
        if value.startswith(("http://", "https://")):
            return value
        if re.fullmatch(r"[-_A-Za-z0-9]{6,20}", value):
            return f"https://www.youtube.com/watch?v={value}"
    entry_id = str(entry.get("id") or "").strip()
    if entry_id and re.fullmatch(r"[-_A-Za-z0-9]{6,20}", entry_id):
        return f"https://www.youtube.com/watch?v={entry_id}"
    return ""


def parse_youtube_playlist(raw: str, timeout: int = 25) -> dict:
    """识别 YouTube 播放列表链接（含 watch?v=...&list=...），异常降级为单条目。"""
    share = clean_share_text(raw or "")
    raw_url = (share["url"] or (raw or "").strip()).strip()
    canonical = normalize_url(raw_url)
    fallback_title = (share["title"] or os.path.basename(canonical or raw_url) or "YouTube 视频")[:120]
    single = {
        "is_collection": False,
        "title": fallback_title,
        "items": [{"index": 1, "title": fallback_title,
                   "url": canonical or raw_url, "duration": 0.0}],
    }
    if detect_platform(raw_url) != "youtube" or not raw_url.startswith(("http://", "https://")):
        return single
    try:
        parts = urllib.parse.urlsplit(raw_url)
        query = urllib.parse.parse_qs(parts.query, keep_blank_values=False)
        list_id = (query.get("list") or [""])[0].strip()
    except ValueError:
        list_id = ""
    if not list_id:
        return single
    playlist_url = f"https://www.youtube.com/playlist?list={urllib.parse.quote(list_id)}"
    exe = yt_dlp_exe()
    if not exe:
        return single
    try:
        proc = subprocess.run(
            [exe, "--flat-playlist", "-J", "--skip-download", "--no-warnings",
             playlist_url],
            capture_output=True, text=True, encoding="utf-8", errors="ignore",
            timeout=timeout, **_subprocess_kwargs())
        if proc.returncode == 0 and (proc.stdout or "").strip().startswith("{"):
            info = json.loads(proc.stdout)
            entries = info.get("entries") if isinstance(info, dict) else None
            items = []
            for position, entry in enumerate(entries or [], 1):
                if not isinstance(entry, dict):
                    continue
                item_url = _youtube_entry_url(entry)
                if not item_url:
                    continue
                title = (clean_title(str(entry.get("title") or ""))
                         or f"视频 {position}")
                items.append({
                    "index": position,
                    "title": title[:120],
                    "url": item_url,
                    "duration": _numeric_duration(entry.get("duration")),
                })
            if items:
                title = clean_title(str(info.get("title") or "")) or fallback_title
                return {
                    "is_collection": True,
                    "title": title[:120],
                    "items": items,
                }
    except Exception:
        pass
    return single


def parse_playlist(raw: str, timeout: int = 25) -> dict:
    """统一分 P / 合集解析：支持 B 站分 P/合集 与 YouTube 播放列表。"""
    share = clean_share_text(raw or "")
    target = (share["url"] or (raw or "").strip()).strip()
    if detect_platform(target) == "youtube":
        return parse_youtube_playlist(raw, timeout=timeout)
    return parse_bilibili_playlist(raw, timeout=timeout)


def _ytdlp_network_args():
    """从本机设置读取可选下载代理与浏览器 Cookie（未配置或无数据库时为空）。"""
    args = []
    try:
        import db as _db
        proxy = str(_db.get_setting("download_proxy", "") or "").strip()
        browser = str(_db.get_setting("download_cookies_browser", "") or "").strip().lower()
        if proxy and proxy.startswith(("http://", "https://", "socks5://", "socks5h://")):
            args.extend(["--proxy", proxy])
        if browser in ("edge", "chrome", "firefox"):
            args.extend(["--cookies-from-browser", browser])
    except Exception:
        pass
    return args


def parse(raw: str, timeout: int = 25) -> dict:
    """解析分享文案/链接；任何异常都降级为「文案 + 规范链接」，不阻断导入。"""
    share = clean_share_text(raw)
    canonical = normalize_url(share["url"] or raw.strip())
    result = {
        "source": canonical,
        "platform": detect_platform(canonical),
        "title": (share["title"] or os.path.basename(canonical))[:120],
        "author": "",
        "tags": share["tags"],
        "thumbnail_url": "",
        "duration": 0.0,
        "description": "",
    }
    if not canonical.startswith(("http://", "https://")):
        return result
    exe = yt_dlp_exe()
    if exe:
        t0 = time.monotonic()
        try:
            cmd = [exe, "-J", "--no-playlist", "--skip-download", "--no-warnings"]
            cmd.extend(_ytdlp_network_args())
            cmd.append(canonical)
            p = subprocess.run(
                cmd,
                capture_output=True, text=True, encoding="utf-8", errors="ignore",
                timeout=timeout, **_subprocess_kwargs(),
            )
            if p.returncode == 0 and p.stdout.strip().startswith("{"):
                info = json.loads(p.stdout)
                merged = _parse_info(info, share, canonical)
                # 文案里没有标题时采用平台标题；有标题时保留用户分享文案的可读标题
                if not share["title"]:
                    result.update(merged)
                else:
                    result.update(merged)
                    result["title"] = share["title"][:120]
                result["source"] = canonical
            else:
                err_tail = (p.stderr or "").strip().splitlines()[-1:] or [""]
                log.warning(
                    "yt-dlp 元数据解析返回 %s（耗时 %.2fs，%s）：%s",
                    p.returncode, time.monotonic() - t0, canonical, err_tail[0][:200])
        except Exception as exc:
            log.warning(
                "yt-dlp 元数据解析异常（耗时 %.2fs，%s）：%s",
                time.monotonic() - t0, canonical, exc)
    # B 站 yt-dlp 匿名 -J 容易遇到风控/超时导致标题退化为裸 BV 号：
    # 当标题为空、仍为裸 BV/av 号或缺少作者/封面时，用 B 站公开详情接口 + bit CLI 兜底补全。
    if result["platform"] == "bilibili" and (
            not result["title"] or is_bare_bilibili_id(result["title"])
            or not result["author"]):
        bmeta = fetch_bilibili_meta(canonical, timeout=min(timeout, 12))
        if bmeta:
            if (not share["title"]
                    and (not result["title"] or is_bare_bilibili_id(result["title"]))
                    and bmeta.get("title")):
                result["title"] = bmeta["title"][:120]
            if not result["author"] and bmeta.get("author"):
                result["author"] = bmeta["author"]
            if not result["description"] and bmeta.get("description"):
                result["description"] = bmeta["description"]
            if not result["thumbnail_url"] and bmeta.get("thumbnail_url"):
                result["thumbnail_url"] = bmeta["thumbnail_url"]
            if not result["duration"] and bmeta.get("duration"):
                result["duration"] = bmeta["duration"]
    return result


THUMBNAIL_MAX_BYTES = 5 * 1024 * 1024
THUMBNAIL_TIMEOUT = 12
THUMBNAIL_MAX_REDIRECTS = 3


def _ip_is_public(ip):
    return not (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified)


def _resolve_public_ips(host, port):
    """只解析一次并返回全部公网 IP；任何私有/保留地址混入都整体拒绝。

    连接阶段直接使用这里返回的 IP，不再让底层库按主机名二次解析，因此
    攻击者无法在“校验通过”和“真正连接”之间把 DNS 换成内网地址。
    """
    if not host or host.lower() in ("localhost", "localhost.localdomain"):
        raise ValueError("封面地址不在允许范围")
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError):
        raise ValueError("封面域名无法解析")
    if not infos:
        raise ValueError("封面域名无法解析")
    addresses = []
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            raise ValueError("封面域名解析结果无效")
        if not _ip_is_public(ip):
            raise ValueError("封面地址不在允许范围")
        text = str(ip)
        if text not in addresses:
            addresses.append(text)
    if not addresses:
        raise ValueError("封面域名无法解析")
    return tuple(addresses)


def _host_is_public(host):
    """拒绝回环、私网、链路本地、保留与组播地址；解析失败一律拒绝。"""
    if not host or host.lower() in ("localhost", "localhost.localdomain"):
        return False
    try:
        return _ip_is_public(ipaddress.ip_address(host))
    except ValueError:
        pass
    try:
        _resolve_public_ips(host, None)
        return True
    except ValueError:
        return False


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """把已校验的 IP 传给 socket，避免标准库按主机名重新解析（DNS rebinding）。"""

    def __init__(self, host, port, ip, timeout):
        super().__init__(host, port, timeout=timeout)
        self._ip = ip

    def connect(self):
        self.sock = socket.create_connection(
            (self._ip, self.port), self.timeout, self.source_address)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """直连已校验 IP，但 SNI 与证书校验仍使用原始主机名。"""

    def __init__(self, host, port, ip, timeout):
        super().__init__(host, port, timeout=timeout,
                         context=ssl.create_default_context())
        self._ip = ip

    def connect(self):
        sock = socket.create_connection(
            (self._ip, self.port), self.timeout, self.source_address)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except Exception:
            sock.close()
            raise


class _PinnedResponse:
    """http.client 响应的窄封装，保持 download_thumbnail 需要的读接口。"""

    def __init__(self, connection, response, url, ip):
        self._connection = connection
        self._response = response
        self._url = url
        self.ip = ip

    @property
    def status(self):
        return self._response.status

    @property
    def headers(self):
        return self._response.headers

    def read(self, size=-1):
        return self._response.read(size)

    def close(self):
        try:
            self._response.close()
        finally:
            try:
                self._connection.close()
            except Exception:
                pass

    def geturl(self):
        return self._url


def _thumbnail_url_shape_allowed(url):
    """只校验 URL 形态（http(s)、默认端口、无用户信息），不做 DNS 解析。"""
    try:
        parts = urllib.parse.urlsplit((url or "").strip())
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    if parts.username or parts.password:
        return False
    try:
        port = parts.port
    except ValueError:
        return False
    return port in (None, 80, 443) and bool(parts.hostname)


def _thumbnail_url_allowed(url):
    """封面 URL 只允许 http(s)、默认/80/443 端口、公网主机，且不得带用户信息。"""
    if not isinstance(url, str) or not url.strip():
        return False
    return _thumbnail_url_shape_allowed(url) and \
        _host_is_public(urllib.parse.urlsplit(url.strip()).hostname or "")


def _request_target(parts):
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    return target


def _open_pinned(url):
    """建立到已校验 IP 的连接并发起 GET；主机名只用于 Host/SNI/证书校验。"""
    parts = urllib.parse.urlsplit(url.strip())
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    addresses = _resolve_public_ips(host, port)
    last_error = None
    for ip in addresses:
        if parts.scheme == "https":
            connection = _PinnedHTTPSConnection(host, port, ip, THUMBNAIL_TIMEOUT)
        else:
            connection = _PinnedHTTPConnection(host, port, ip, THUMBNAIL_TIMEOUT)
        try:
            connection.putrequest("GET", _request_target(parts),
                                  skip_host=True, skip_accept_encoding=True)
            connection.putheader("Host", parts.netloc)
            connection.putheader(
                "User-Agent",
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 Chrome/131.0 Safari/537.36")
            if _host_matches(host, ("bilibili.com", "hdslb.com", "b23.tv")):
                connection.putheader("Referer", "https://www.bilibili.com/")
            connection.putheader("Accept", "image/*")
            connection.putheader("Connection", "close")
            connection.endheaders()
            response = connection.getresponse()
        except Exception as exc:
            last_error = exc
            try:
                connection.close()
            except Exception:
                pass
            continue
        return _PinnedResponse(connection, response, url, ip)
    if last_error is not None:
        raise last_error
    raise ValueError("封面域名无法解析")


def _open_thumbnail(url):
    """只抓取公网图片；最多 3 跳，每跳重新解析并绑定到已校验的公网 IP。"""
    current = url
    for _ in range(THUMBNAIL_MAX_REDIRECTS + 1):
        if not _thumbnail_url_shape_allowed(current):
            raise ValueError("封面地址不在允许范围")
        response = _open_pinned(current)
        if response.status in (301, 302, 303, 307, 308):
            location = (response.headers or {}).get("Location")
            response.close()
            if not location:
                raise ValueError("封面重定向缺少目标地址")
            current = urllib.parse.urljoin(current, location)
            continue
        if response.status >= 400:
            status = response.status
            headers = response.headers
            response.close()
            raise urllib.error.HTTPError(current, status, "封面请求失败",
                                         headers, None)
        return response
    raise ValueError("封面重定向次数过多")


def download_thumbnail(url: str, workdir: str) -> str:
    """把封面落到本地，返回相对程序目录的路径（跨盘时为绝对路径）；失败返回空串。

    安全边界：只抓公网 http(s) 图片、限制 5MB、校验 Content-Type 并用
    Pillow 重新编码为 JPEG，绝不把远端返回的任意字节直接写进工作目录。
    """
    if not url or not str(url).startswith(("http://", "https://")):
        return ""
    try:
        os.makedirs(workdir, exist_ok=True)
        response = _open_thumbnail(str(url).strip())
        try:
            content_type = (response.headers.get("Content-Type") or "").lower()
            if not content_type.startswith("image/"):
                return ""
            data = response.read(THUMBNAIL_MAX_BYTES + 1)
            if not data or len(data) > THUMBNAIL_MAX_BYTES:
                return ""
        finally:
            response.close()
        from PIL import Image
        with Image.open(io.BytesIO(data)) as image:
            image.verify()
        with Image.open(io.BytesIO(data)) as image:
            image = image.convert("RGB")
            image.thumbnail((640, 640))
            path = os.path.join(workdir, "cover.jpg")
            image.save(path, "JPEG", quality=85)
        return _storage_path(path)
    except Exception:
        return ""


def cover_from_video(video_path: str, workdir: str, duration: float = 0) -> str:
    """没有网络封面时，从成片抽一帧做封面。"""
    try:
        os.makedirs(workdir, exist_ok=True)
        out = os.path.join(workdir, "cover.jpg")
        at = min(10.0, max(0.5, (duration or 0) / 10))
        p = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", str(at),
             "-i", video_path, "-frames:v", "1", "-vf", "scale=320:-2", out],
            capture_output=True, timeout=60, **_subprocess_kwargs(),
        )
        if p.returncode == 0 and os.path.isfile(out) and os.path.getsize(out) > 1024:
            return _storage_path(out)
    except Exception:
        pass
    return ""
