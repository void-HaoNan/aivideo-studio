#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
用本机 Edge（真实浏览器）打开抖音页面，截获视频直链。
会弹出可见窗口；若出现验证码，请在弹出的窗口里手动完成，脚本会自动继续。

用法:
  python douyin_grab.py "<视频页面URL>" [--timeout 120] [--out PATH] [--profile DIR]
输出:
  tmp/media_urls.json  （直链与页面信息；hint 字段承载登录/验证码提示；
  assets/content_manifest 描述目标作品的图片/视频内容清单，图片另存到
  结果目录下的 content_assets/）
"""
import argparse
import asyncio
import datetime
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse

BASE = os.path.dirname(os.path.abspath(__file__))
# 数据目录可通过 DATA_DIR 覆盖（便携版/单元测试）；未设置时仍使用项目目录。
COOKIE_JSON = ""

PROFILE = os.path.join(BASE, "browser_profile")
OUT = os.path.join(BASE, "tmp", "media_urls.json")

# 结构化状态提示：pipeline 可原样展示给用户，也可按前缀做机器判断。
LOGIN_REQUIRED = "LOGIN_REQUIRED: 请在弹出的 Edge 窗口中完成抖音登录后重试"
CAPTCHA_REQUIRED = "CAPTCHA_REQUIRED: 请在弹出的 Edge 窗口中完成验证码验证"
AUTH_WAIT_SECONDS = 600
# 图文/note 页的实况视频常在图片之后才挂载（实测约 12s）：图片就绪后再给
# 一个有限等待窗口，发现实况证据立即结束，纯静态图最多多等这么久。
MOTION_SETTLE_SECONDS = 12
_STATE_HINTS = {
    "login_required": LOGIN_REQUIRED,
    "captcha_required": CAPTCHA_REQUIRED,
}

_CAPTCHA_KEYWORDS = (
    "验证码", "captcha", "安全验证", "滑块验证", "人机验证", "请完成验证",
    "verify", "verification",
)
_LOGIN_KEYWORDS = (
    "扫码登录", "登录后查看", "请先登录", "登录已过期", "登录失效", "登录已失效",
    "登录状态失效", "登录状态已失效", "登陆失效", "登陆已失效", "重新登录", "重新登陆",
    "请登录", "手机号登录", "账号登录", "密码登录", "login", "session expired",
    "sign in again",
)

PAGE_STATE_PROBE_JS = r"""
() => {
  const visible = (el) => {
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return !el.hidden && style.display !== 'none' && style.visibility !== 'hidden'
      && (rect.width > 0 || rect.height > 0);
  };
  const regions = Array.from(document.querySelectorAll(
    '[role="dialog"], [class*="login" i], [id*="login" i], '
    + '[data-e2e*="login" i], [class*="passport" i]'
  ));
  const dialogText = regions.filter(visible)
    .map((el) => el.innerText || el.textContent || '')
    .filter(Boolean);
  const bodyText = document.body ? document.body.innerText : '';
  return { body: bodyText, dialog: dialogText.join('\n') };
}
"""


def _data_root():
    data_dir = os.environ.get("DATA_DIR", "").strip()
    return os.path.abspath(data_dir) if data_dir else BASE


def resolve_cookie_path(cli_path=None):
    if cli_path:
        return cli_path
    env = os.environ.get("DOUYIN_COOKIE_JSON", "").strip()
    if env:
        return env
    if os.environ.get("DATA_DIR", "").strip():
        return os.path.join(_data_root(), "cookies", "douyin.json")
    return os.path.join(BASE, "cookies", "douyin.json")


def resolve_profile_path(cli_path=None):
    """浏览器用户目录：命令行 > 环境变量 > DATA_DIR > 模块默认值。"""
    if cli_path:
        return cli_path
    env = os.environ.get("DOUYIN_PROFILE", "").strip()
    if env:
        return env
    if os.environ.get("DATA_DIR", "").strip():
        return os.path.join(_data_root(), "browser_profile")
    return PROFILE


def resolve_out_path(cli_path=None):
    """结果 JSON 路径：命令行 > 环境变量 > DATA_DIR > 模块默认值。"""
    if cli_path:
        return cli_path
    env = os.environ.get("DOUYIN_OUT_JSON", "").strip()
    if env:
        return env
    if os.environ.get("DATA_DIR", "").strip():
        return os.path.join(_data_root(), "tmp", "media_urls.json")
    return OUT


def detect_page_state(title="", url="", body_text="", dialog_text=""):
    """识别登录弹窗/登录态过期/验证码页：返回 login_required / captcha_required。

    探针返回 ``{"body": ..., "dialog": ...}`` 时只把可见登录/验证弹窗区域的
    文本当作状态证据；正文（含评论区）里出现“登录/验证码”不算。字符串入参
    仍按旧版合并文本处理，兼容既有调用方与测试。
    """
    structured = isinstance(body_text, dict)
    if structured:
        payload = body_text
        body = str(payload.get("body") or "")
        dialog = str(payload.get("dialog") or payload.get("dialog_text") or "")
    else:
        body = str(body_text or "")
        dialog = str(dialog_text or "")

    title_text = str(title or "").lower()
    url_text = str(url or "").lower()
    if any(keyword in title_text for keyword in _CAPTCHA_KEYWORDS) or \
            "captcha" in url_text or "verify" in url_text:
        return "captcha_required"
    if any(keyword in title_text for keyword in _LOGIN_KEYWORDS) or \
            "/login" in url_text:
        return "login_required"
    # 标题直接以“登录”为主题时也视为登录页；正文里的“登录”导航按钮太多，
    # 不能作为通用关键词，否则正常页面会被误报。
    if "登录" in str(title or ""):
        return "login_required"

    dialog_lower = dialog.lower()
    if dialog_lower:
        if any(keyword in dialog_lower for keyword in _CAPTCHA_KEYWORDS):
            return "captcha_required"
        if any(keyword in dialog_lower for keyword in _LOGIN_KEYWORDS):
            return "login_required"

    if not structured:
        text = f"{title or ''} {body}".lower()
        if any(keyword in text for keyword in _CAPTCHA_KEYWORDS):
            return "captcha_required"
        if any(keyword in text for keyword in _LOGIN_KEYWORDS):
            return "login_required"
    return ""


def detect_login_state(title="", url="", body_text="", dialog_text=""):
    """兼容命名：与 detect_page_state 返回同一状态枚举。"""
    return detect_page_state(title, url, body_text, dialog_text)


def state_hint(state):
    """把状态枚举转成用户可读的结构化提示；未知状态返回空串。"""
    return _STATE_HINTS.get(state or "", "")


def page_hint(title="", url="", body_text="", dialog_text=""):
    """直接返回可写入结果 JSON 的提示字符串；页面正常时返回 None。"""
    hint = state_hint(detect_page_state(title, url, body_text, dialog_text))
    return hint or None

def clean_description(text):
    """清洗作品简介：保留换行与 #话题，去 HTML/零宽字符和多余空行。"""
    value = _HTML_DROP_RE.sub(" ", str(text or ""))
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


SAME_SITE = {"no_restriction": "None", "lax": "Lax", "strict": "Strict", "none": "None"}


def load_cookies():
    if not os.path.isfile(COOKIE_JSON):
        return []
    with open(COOKIE_JSON, encoding="utf-8-sig") as file:
        data = json.load(file)
    items = data.get("cookies", data) if isinstance(data, dict) else data
    out = []
    for c in items:
        d = c.get("domain") or ""
        if "douyin" not in d:
            continue
        ck = {
            "name": c.get("name"),
            "value": c.get("value"),
            "domain": d,
            "path": c.get("path") or "/",
            "httpOnly": bool(c.get("httpOnly")),
            "secure": bool(c.get("secure")),
        }
        if c.get("expirationDate"):
            ck["expires"] = float(c["expirationDate"])
        ss = SAME_SITE.get((c.get("sameSite") or "").lower())
        if ss:
            ck["sameSite"] = ss
        out.append(ck)
    return out


MEDIA_RE = re.compile(r"(douyinvod|\.mp4|/video/tos/|aweme/v1/play)", re.I)
VIDEO_ID_RE = re.compile(r"/(?:video|note)/(\d+)")
MODAL_ID_RE = re.compile(r"[?&](?:modal_id|vid)=(\d+)")

# 静态图片：只认明确的图片响应/扩展名，绝不因为 URL 是 /video/ 就当成视频。
IMAGE_URL_RE = re.compile(r"\.(?:jpe?g|png|webp|gif|avif|bmp|heic)(?:[?#]|$)", re.I)
_IMAGE_NOISE_RE = re.compile(
    r"(avatar|/user/|emoji|sprite|favicon|logo|icon|aweme_comment)", re.I)
MIN_CONTENT_IMAGE_EDGE = 120          # 更小的图是头像/图标/表情，不是作品内容
MAX_IMAGE_BYTES = 30 * 1024 * 1024
MIN_LIVE_VIDEO_BYTES = 1024
MAX_LIVE_VIDEO_BYTES = 200 * 1024 * 1024
ASSETS_SUBDIR = "content_assets"
# 图片动态信息：普通图片 still；动画 WebP/GIF/APNG 为 animation；
# 实况照片为 live；有实况线索但拿不到可靠资源时保持 unknown。
IMAGE_MOTIONS = ("still", "animation", "live", "unknown")
# 动图/实况检测完成后按显示分组重排 label：静态图 图1…，动图/实况 动图1…。
DYNAMIC_IMAGE_MOTIONS = ("animation", "live")
MOTION_LABEL = "动图"
LABEL_PREFIX = {"image": "图", "video": "视频", "audio": "音频"}
# 只接受页面结构/状态给出的实况证据，URL 主机与图片序号都不算证据。
LIVE_EVIDENCE = ("container-video", "play_addr")
DESCRIPTION_MAX_CHARS = 2000
_ZERO_WIDTH_RE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060\ufeff\u180e]")
_HTML_BREAK_RE = re.compile(r"(?i)<br\s*/?>|</(?:p|div|li|h[1-6])\s*>")
_HTML_DROP_RE = re.compile(r"(?is)<(?:script|style)\b.*?</(?:script|style)\s*>")
_HTML_TAG_RE = re.compile(r"<[^>]{0,400}>")
_IMAGE_TYPES = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".webp": "image/webp", ".gif": "image/gif", ".avif": "image/avif",
    ".bmp": "image/bmp", ".heic": "image/heic",
}
_IMAGE_MAGIC = (
    (b"\xff\xd8\xff", "jpg"),
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
    (b"BM", "bmp"),
)

# 只在目标内容容器里取图/取播放器 src；容器外的头像、推荐流、广告一律不采集。
CONTENT_PROBE_JS = r"""
() => {
  const CONTAINERS = [
    '[data-e2e="note-detail"]',
    '[data-e2e="feed-active-video"]',
    '[data-e2e="detail-video"]',
    '[data-e2e="image-detail"]',
    '.swiper'
  ];
  const roots = [];
  for (const sel of CONTAINERS) {
    document.querySelectorAll(sel).forEach((el) => {
      if (!roots.includes(el)) roots.push(el);
    });
  }
  const inRoots = (el) => roots.some((r) => r === el || r.contains(el));
  const noise = (el) => {
    for (let n = el; n && n !== document.body; n = n.parentElement) {
      const tag = (n.tagName || '').toLowerCase();
      if (tag === 'header' || tag === 'nav' || tag === 'aside' || tag === 'footer') return true;
      const cls = String(n.className || '').toLowerCase();
      const de = String((n.getAttribute && n.getAttribute('data-e2e')) || '').toLowerCase();
      if (/avatar|recommend|suggest|sidebar|comment|advert|ad-/.test(cls + ' ' + de)) return true;
      if (tag === 'a' && /\/user\//.test(n.getAttribute('href') || '')) return true;
    }
    return false;
  };
  const visible = (el) => {
    if (!el || el.hidden) return false;
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return style.display !== 'none' && style.visibility !== 'hidden'
      && (rect.width > 0 || rect.height > 0);
  };
  // 简介保留段落换行；只压缩行内空白，空行折叠交给 Python 清洗。
  const textOf = (el) => String(el.innerText || el.textContent || '')
    .replace(/\r\n?/g, '\n')
    .replace(/[ \t\f\v]+/g, ' ')
    .split('\n').map((line) => line.trim()).join('\n')
    .replace(/\n{3,}/g, '\n\n').trim();
  const pageId = (() => {
    const match = location.pathname.match(/\/(?:video|note)\/(\d+)/);
    if (match) return match[1];
    try {
      const query = new URLSearchParams(location.search);
      return query.get('modal_id') || query.get('video_id') || '';
    } catch (err) { return ''; }
  })();
  const isNote = /\/note\//.test(location.pathname)
    || !!document.querySelector('[data-e2e="note-detail"], [data-e2e="image-detail"]');
  const detailRoots = [];
  for (const sel of [
    '[data-e2e="note-detail"]', '[data-e2e="video-detail"]',
    '[data-e2e="video-info-detail"]', '[data-e2e="detail-video"]',
    '[class*="note-content"]', '[class*="video-info-detail"]'
  ]) {
    document.querySelectorAll(sel).forEach((el) => {
      if (!detailRoots.includes(el)) detailRoots.push(el);
    });
  }
  const inDetailScope = (el) => inRoots(el)
    || detailRoots.some((root) => root === el || root.contains(el));
  const readDescription = () => {
    const explicit = [
      '[data-e2e="video-desc"]', '[data-e2e="note-desc"]',
      '[data-e2e="detail-desc"]', '[data-e2e="note-title"]'
    ];
    const scoped = ['[class*="note-text"]', '[class*="video-desc"]', '[class*="desc"]'];
    for (const group of [explicit, scoped]) {
      for (const sel of group) {
        let best = '';
        for (const el of Array.from(document.querySelectorAll(sel))) {
          if (noise(el) || !visible(el)) continue;
          if (group === scoped && !inDetailScope(el)) continue;
          const text = textOf(el);
          if (text.length > best.length) best = text;
        }
        if (best) return best;
      }
    }
    return '';
  };
  const meta = document.querySelector('meta[property="og:description"]')
    || document.querySelector('meta[name="description"]');
  const ogDescription = meta ? (meta.getAttribute('content') || '') : '';
  const videoSrc = (v) => {
    let src = v.currentSrc || v.src || '';
    if (!src) {
      const source = v.querySelector('source');
      if (source) src = source.src || source.getAttribute('src') || '';
    }
    if (!src) src = v.getAttribute('data-src') || '';
    return src || '';
  };
  const audioOnly = (v, src) => {
    const ct = String(v.getAttribute('data-content-type') || '').toLowerCase();
    if (ct.startsWith('audio/')) return true;
    return /\.(mp3|m4a|aac|wav|flac|ogg)(\?|#|$)/i.test(String(src || ''));
  };
  const audioState = (v) => {
    try {
      if (typeof v.webkitAudioDecodedByteCount === 'number'
          && v.webkitAudioDecodedByteCount > 0) return true;
      if (typeof v.mozHasAudio === 'boolean') return v.mozHasAudio;
    } catch (err) { }
    return null;
  };
  // 实况照片：只在图文/note 页面上，同一 slide 容器内恰好一张内容图 + 一个视频。
  // 视频页的主播放器与图片封面不会被当成实况；CDN 主机和图片位置不作为证据。
  const pairedLive = (img) => {
    if (!isNote) return null;
    let node = img.parentElement;
    for (let depth = 0; node && depth < 8; node = node.parentElement, depth++) {
      if (node === document.body || !inRoots(node)) continue;
      const images = Array.from(node.querySelectorAll('img'))
        .filter((x) => inRoots(x) && !noise(x) && !!(x.currentSrc || x.src));
      // 同一张图在轮播里常有 active/preload 两个 img 节点：按 URL 去重。
      const imageUrls = new Set(images.map((x) => x.currentSrc || x.src));
      if (imageUrls.size !== 1 || !images.includes(img)) continue;
      const videoMap = new Map();
      for (const candidate of Array.from(node.querySelectorAll('video'))) {
        if (noise(candidate)) continue;
        const src = videoSrc(candidate);
        if (!src || audioOnly(candidate, src)) continue;
        if (!videoMap.has(src)) videoMap.set(src, candidate);
      }
      if (videoMap.size !== 1) continue;
      const video = Array.from(videoMap.values())[0];
      const iw = img.naturalWidth || img.width || 0;
      const ih = img.naturalHeight || img.height || 0;
      const vw = video.videoWidth || 0;
      const vh = video.videoHeight || 0;
      if (iw && ih && vw && vh) {
        const imageRatio = iw / ih;
        const videoRatio = vw / vh;
        if (Math.abs(imageRatio - videoRatio) / Math.max(imageRatio, videoRatio) > 0.2) {
          continue;
        }
      }
      const src = videoSrc(video);
      const downloadable = /^https?:\/\//i.test(src) ? src : '';
      return {
        video_url: downloadable,
        evidence: 'container-video',
        duration: Number.isFinite(video.duration) && video.duration > 0
          ? video.duration : null,
        has_audio: audioState(video)
      };
    }
    return null;
  };
  const parseState = (text) => {
    try { return JSON.parse(text); } catch (err) { return null; }
  };
  const findAweme = (node, depth) => {
    if (!node || depth > 12) return null;
    if (Array.isArray(node)) {
      for (const item of node) {
        const found = findAweme(item, depth + 1);
        if (found) return found;
      }
      return null;
    }
    if (typeof node !== 'object') return null;
    const id = String(node.aweme_id || node.awemeId || node.item_id || '');
    if (pageId && id === String(pageId)
        && (Array.isArray(node.images) || node.video)) return node;
    for (const key of Object.keys(node)) {
      const found = findAweme(node[key], depth + 1);
      if (found) return found;
    }
    return null;
  };
  // 页面状态里与目标作品绑定的 images[].video.play_addr：只按图片 URL/uri
  // 匹配，绝不按第几张图猜测。
  const statePairs = () => {
    if (!pageId) return [];
    const sources = [];
    for (const el of Array.from(document.querySelectorAll(
        'script[type="application/json"], #RENDER_DATA'))) {
      let text = el.textContent || '';
      if (!text.trim()) continue;
      if (el.id === 'RENDER_DATA') {
        for (let i = 0; i < 2 && /^%7B/i.test(text.trim()); i++) {
          try { text = decodeURIComponent(text); } catch (err) { break; }
        }
      }
      sources.push(text);
    }
    try {
      if (window._ROUTER_DATA) sources.push(JSON.stringify(window._ROUTER_DATA));
    } catch (err) { }
    for (const text of sources) {
      const data = parseState(text);
      if (!data) continue;
      const aweme = findAweme(data, 0);
      if (!aweme || !Array.isArray(aweme.images)) continue;
      const pairs = [];
      for (const entry of aweme.images) {
        if (!entry || typeof entry !== 'object') continue;
        const video = entry.video || entry.video_info || null;
        const play = video && video.play_addr;
        const urls = play && Array.isArray(play.url_list)
          ? play.url_list.filter(Boolean) : [];
        if (!urls.length) continue;
        const imageUrls = [];
        if (Array.isArray(entry.url_list)) imageUrls.push(...entry.url_list);
        for (const key of ['display_image', 'origin_image', 'image']) {
          const image = entry[key];
          if (image && Array.isArray(image.url_list)) imageUrls.push(...image.url_list);
        }
        pairs.push({
          image_urls: imageUrls.map((u) => String(u)),
          uri: String(entry.uri || (entry.image && entry.image.uri) || ''),
          video_url: String(urls[0]),
          duration: Number(video.duration || 0) || null
        });
      }
      if (pairs.length) return pairs;
    }
    return [];
  };
  if (!roots.length) {
    return { items: [], page_url: location.href, scoped: false,
             video_present: false, is_note: isNote,
             description: '', og_description: ogDescription, live_pairs: [] };
  }
  const nodes = [];
  for (const el of Array.from(document.images)) {
    if (!inRoots(el) || noise(el)) continue;
    let url = el.currentSrc || el.src || '';
    const lazy = el.getAttribute('data-src') || el.getAttribute('data-original') || '';
    if ((!url || url.startsWith('data:')) && lazy) url = lazy;
    if (!url) continue;
    const node = { el, kind: 'image', url,
      width: el.naturalWidth || el.width || 0,
      height: el.naturalHeight || el.height || 0,
      duration: 0, has_audio: false };
    const live = pairedLive(el);
    if (live) {
      node.live_evidence = live.evidence;
      if (live.video_url) node.live_video_url = live.video_url;
      if (live.duration) node.live_video_duration = live.duration;
      if (live.has_audio !== null) node.live_video_has_audio = live.has_audio;
    }
    nodes.push(node);
  }
  for (const v of Array.from(document.querySelectorAll('video'))) {
    if (!inRoots(v) || noise(v)) continue;
    const url = videoSrc(v);
    if (!url) continue;
    nodes.push({ el: v, kind: 'video', url,
      width: v.videoWidth || 0,
      height: v.videoHeight || 0,
      duration: Number.isFinite(v.duration) ? v.duration : 0,
      has_audio: audioState(v) });
  }
  nodes.sort((a, b) => {
    const pos = a.el.compareDocumentPosition(b.el);
    if (pos & Node.DOCUMENT_POSITION_FOLLOWING) return -1;
    if (pos & Node.DOCUMENT_POSITION_PRECEDING) return 1;
    return 0;
  });
  return { items: nodes.map(({ el, ...rest }) => rest),
           page_url: location.href, scoped: true, is_note: isNote,
           video_present: Array.from(document.querySelectorAll('video'))
             .some((v) => inRoots(v)),
           description: readDescription(), og_description: ogDescription,
           live_pairs: statePairs() };
}
"""


def video_id(url):
    """从抖音页面 URL 中取作品 id；短链/首页等无法判断目标时返回空串。"""
    match = VIDEO_ID_RE.search(url or "") or MODAL_ID_RE.search(url or "")
    return match.group(1) if match else ""


def hit_video_id(hit):
    """媒体请求被捕获时页面正在播放的作品 id（优先用捕获时记录的字段）。"""
    return hit.get("page_video_id") or video_id(hit.get("page_url"))


class TargetMismatch(RuntimeError):
    """用户输入的作品与浏览器最终展示/记录的作品不一致。"""


def resolve_target_video_id(input_url="", final_url="", recorded_id=""):
    """确定目标作品 id：用户输入优先；输入与落地 URL 指向不同作品时直接失败。

    只信任最终 URL 会把“推荐流自动跳转/重定向到别的作品”误当成目标，因此
    输入 id 与 final_url id 同时存在且不一致时必须报错，而不是改绑。
    """
    input_id = video_id(input_url)
    final_id = video_id(final_url)
    recorded_id = str(recorded_id or "").strip()
    if input_id and recorded_id and input_id != recorded_id:
        raise TargetMismatch(f"输入作品 {input_id} 与记录作品 {recorded_id} 不一致")
    claimed = input_id or recorded_id
    if claimed and final_id and claimed != final_id:
        raise TargetMismatch(f"输入作品 {claimed} 被重定向到其他作品 {final_id}")
    return claimed or final_id


def _valid_src(src):
    """播放器 src 是否是可确认的播放证据（排除空值与占位地址）。"""
    if not isinstance(src, str):
        return False
    src = src.strip()
    return bool(src) and not src.startswith(("about:", "data:"))


def _downloadable_src(src):
    """可下载的播放器地址；blob: 只存在于页面 MediaSource，不能当成品回退。"""
    if not _valid_src(src):
        return False
    return not src.strip().lower().startswith("blob:")


_AUDIO_URL_RE = re.compile(r"\.(?:mp3|m4a|aac|wav|flac|ogg)(?:[?#]|$)", re.I)


def _audio_only_src(src, content_type=""):
    return str(content_type or "").lower().startswith("audio/") or bool(
        _AUDIO_URL_RE.search(str(src or "")))


def capture_ready(hits, src, page_url="", target_id=""):
    """等待循环的结束条件：目标作品有可下载命中，或目标页面有可下载播放地址。

    推荐流/广告的命中、首页自动播放的 src 都不能结束等待；blob: src 只能
    证明页面在播放，没有可下载命中时结束等待会得到空流，因此不算就绪。
    """
    page_id = video_id(page_url)
    target_id = target_id or page_id
    if not target_id:
        return False
    if _downloadable_src(src) and not _audio_only_src(src) and page_id == target_id:
        return True
    return any(hit_video_id(hit) == target_id for hit in hits or [])


def _content_items(data):
    for payload in (data.get("content_manifest"), {"items": data.get("assets") or []}):
        if not isinstance(payload, dict):
            continue
        for item in payload.get("items") or []:
            if isinstance(item, dict):
                yield item


def _live_media_urls(data):
    """清单里标记为实况附属视频的 URL：它们不是作品主视频，不能参与主视频下载。"""
    urls = set()
    for item in _content_items(data):
        url = _http_url(item.get("live_video_url"))
        if url:
            urls.add(url)
    return urls


def _declared_content_kind(data):
    payload = data.get("content_manifest")
    if not isinstance(payload, dict):
        return ""
    return str(payload.get("kind") or "").strip().lower()


def _only_image_items(data):
    kinds = {str(item.get("kind") or "").strip().lower()
             for item in _content_items(data)}
    kinds.discard("")
    return kinds == {"image"}


def target_media_urls(data, target_url=None):
    """只返回目标视频页面播放期间捕获的媒体直链。

    首页、推荐流和广告的请求同样会命中 douyinvod，不能因为体积大就拿来用；
    没有页面归属信息的旧记录一律不信任。图片作品与实况附属视频没有主视频。
    """
    input_url = target_url if video_id(target_url) else (data.get("input") or "")
    target_id = resolve_target_video_id(input_url, data.get("final_url"),
                                        data.get("target_video_id"))
    if not target_id:
        return []
    if _declared_content_kind(data) == "image" or _only_image_items(data):
        return []
    live_urls = _live_media_urls(data)
    urls, seen = [], set()
    for hit in data.get("hits") or []:
        url = hit.get("url") or ""
        if "douyinvod" not in url or url in seen or url in live_urls:
            continue
        if hit_video_id(hit) != target_id:
            continue
        seen.add(url)
        urls.append(url)
    return urls


def _positive_int(value):
    try:
        number = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number > 0 else None


def _positive_float(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")) or number <= 0:
        return None
    return number


def _http_url(value):
    text = str(value or "").strip()
    return text if text.lower().startswith(("http://", "https://")) else ""


def _content_type(value):
    text = str(value or "").split(";")[0].strip().lower()
    return text if "/" in text else ""


def _image_content_type(url):
    path = str(url or "").split("?", 1)[0].lower()
    return _IMAGE_TYPES.get(os.path.splitext(path)[1], "")


def _video_content_type(url):
    return "video/mp4" if ".mp4" in str(url or "").lower() else ""


def _scope_rejected(item):
    """页面探针显式标记的推荐/广告/头像/图标一律不接受。"""
    scope = str(item.get("scope") or "").strip().lower()
    role = str(item.get("role") or "").strip().lower()
    if scope and scope != "target":
        return True
    return role in ("avatar", "icon", "emoji", "logo", "ad", "advert", "recommend")


def _image_item_ok(item):
    url = _http_url(item.get("url"))
    if not url or _IMAGE_NOISE_RE.search(url):
        return False
    width = _positive_int(item.get("width"))
    height = _positive_int(item.get("height"))
    if width and height and (width < MIN_CONTENT_IMAGE_EDGE
                             or height < MIN_CONTENT_IMAGE_EDGE):
        return False
    return True


def _pick_video_hit(hits, exclude=()):
    """目标作品命中里挑视频轨：优先 content-type，其次无类型声明的 .mp4。"""
    def eligible(hit):
        return _http_url(hit.get("url")) not in exclude

    for hit in hits or []:
        if not eligible(hit):
            continue
        if str(hit.get("content_type") or "").lower().startswith("video/"):
            return hit
    for hit in hits or []:
        if not eligible(hit):
            continue
        if not str(hit.get("content_type") or "").strip():
            url = str(hit.get("url") or "").lower()
            if ".mp4" in url or "/video/tos/" in url:
                return hit
    return None


def _probe_live_pairs(probe):
    pairs = []
    for pair in (probe or {}).get("live_pairs") or []:
        if not isinstance(pair, dict):
            continue
        video_url = _http_url(pair.get("video_url") or pair.get("play_addr"))
        if not video_url:
            continue
        image_urls = [str(url) for url in pair.get("image_urls") or []
                      if _http_url(url)]
        uri = str(pair.get("uri") or "").strip()
        if not image_urls and len(uri) < 6:
            continue
        pairs.append({"image_urls": image_urls, "uri": uri,
                      "video_url": video_url})
    return pairs


def _pair_matches_source(pair, source):
    if source in pair["image_urls"]:
        return True
    uri = pair["uri"]
    return len(uri) >= 6 and uri in urllib.parse.unquote(source)


def _match_play_addr_pairs(sources, pairs):
    """图片 URL/uri 与 play_addr 一一对应；交叉命中视为证据不足。"""
    matched = {}
    for source in set(sources):
        hits = [pair for pair in pairs if _pair_matches_source(pair, source)]
        if len(hits) == 1:
            matched[source] = hits[0]
    usage = {}
    for pair in matched.values():
        usage[id(pair)] = usage.get(id(pair), 0) + 1
    return {source: pair for source, pair in matched.items()
            if usage[id(pair)] == 1}


def build_content_assets(probe, page_url="", target_id="", image_hits=None,
                         media_hits=None):
    """把页面探针与目标绑定的响应命中整理成内容资产。

    探针只返回目标内容容器内的图片和 video.currentSrc；这里再做一次目标
    作品 id 校验、头像/图标/重复过滤，并保持页面顺序。静态图片的 duration
    固定为 None、has_audio 固定为 False，绝不伪造视频时间。此时动态信息还
    未确认，label 先按图片顺序占位，落盘后由 relabel_content_assets 统一重排。
    """
    if isinstance(probe, (list, tuple)):
        probe = {"items": list(probe)}
    probe = probe if isinstance(probe, dict) else {}
    page_url = str(probe.get("page_url") or page_url or "")
    page_id = video_id(page_url)
    target_id = str(target_id or page_id or "").strip()
    if not target_id or not page_id or page_id != target_id:
        return []

    image_types = {}
    for hit in image_hits or []:
        url = str(hit.get("url") or "")
        if url and url not in image_types:
            image_types[url] = _content_type(hit.get("content_type"))
    bound_media = [hit for hit in (media_hits or [])
                   if hit_video_id(hit) == target_id]

    items = [raw for raw in probe.get("items") or []
             if isinstance(raw, dict) and not _scope_rejected(raw)]
    image_sources = []
    live_urls = set()
    for raw in items:
        if str(raw.get("kind") or "").strip().lower() != "image":
            continue
        if not _image_item_ok(raw):
            continue
        url = _http_url(raw.get("url"))
        if not url:
            continue
        image_sources.append(url)
        evidence = str(raw.get("live_evidence") or "").strip()
        if evidence in LIVE_EVIDENCE:
            live_url = _http_url(raw.get("live_video_url"))
            if live_url:
                live_urls.add(live_url)
    play_addr = _match_play_addr_pairs(image_sources, _probe_live_pairs(probe))
    live_urls.update(pair["video_url"] for pair in play_addr.values())
    is_note = bool(probe.get("is_note"))

    assets, seen = [], set()
    for raw in items:
        kind = str(raw.get("kind") or "").strip().lower()
        if kind not in ("image", "video"):
            continue
        live_url, live_evidence = "", ""
        if kind == "image":
            if not _image_item_ok(raw):
                continue
            source = _http_url(raw.get("url"))
            content_type = image_types.get(source) or _content_type(
                raw.get("content_type")) or _image_content_type(source)
            evidence = str(raw.get("live_evidence") or "").strip()
            if evidence in LIVE_EVIDENCE:
                live_evidence = evidence
                live_url = _http_url(raw.get("live_video_url"))
            pair = play_addr.get(source)
            if pair and not live_url:
                # 同容器视频只有 blob: 时，页面状态的 play_addr 是明确的下载证据。
                live_evidence, live_url = "play_addr", pair["video_url"]
        else:
            # 图文/note 页上的 video 属于实况图片，不能当作品主视频。
            if is_note:
                continue
            source = _http_url(raw.get("url"))
            if _audio_only_src(source, raw.get("content_type")):
                continue
            if source in live_urls:
                continue
            if not _downloadable_src(source):
                # blob: 只在页面内可播；改用同一目标作品捕获到的视频轨直链。
                hit = _pick_video_hit(bound_media, exclude=live_urls)
                source = _http_url((hit or {}).get("url"))
                content_type = _content_type((hit or {}).get("content_type"))
            else:
                content_type = _content_type(raw.get("content_type"))
            content_type = content_type or _video_content_type(source)
            if not source or source in live_urls:
                continue
        if (kind, source) in seen:
            continue
        seen.add((kind, source))
        asset = {
            "id": "",
            "kind": kind,
            "order": len(assets) + 1,
            "label": "",
            "source_url": source,
            "width": _positive_int(raw.get("width")),
            "height": _positive_int(raw.get("height")),
            "duration": None if kind == "image" else _positive_float(raw.get("duration")),
            "has_audio": False if kind == "image" else (
                raw.get("has_audio") if isinstance(raw.get("has_audio"), bool) else None),
            "page_video_id": target_id,
            "content_type": content_type,
        }
        if kind == "image":
            # 普通图片默认 still，保存阶段按字节升级为 animation；
            # 实况要等附属视频落盘才算 live，证据存在但未确认时保持 unknown。
            asset["motion"] = "unknown" if live_evidence else "still"
            if live_evidence:
                asset["live_evidence"] = live_evidence
            if live_url:
                asset["live_video_url"] = live_url
        assets.append(asset)

    counters = {}
    for asset in assets:
        ordinal = counters.get(asset["kind"], 0) + 1
        counters[asset["kind"]] = ordinal
        asset["id"] = f"{asset['kind']}-{ordinal}"
    return relabel_content_assets(assets)


def relabel_content_assets(assets):
    """实况/动画检测完成后统一重排显示标签：静态图 图N、动图/实况 动图N。

    只改 label；id 与 order 留在原位置，旧引用仍可按 id、index 映射。
    """
    counters = {}
    for asset in assets or []:
        kind = str(asset.get("kind") or "")
        dynamic = (kind == "image"
                   and str(asset.get("motion") or "") in DYNAMIC_IMAGE_MOTIONS)
        group = "motion" if dynamic else kind
        if group != "motion" and group not in LABEL_PREFIX:
            continue                     # 类型不明的资产不猜标签
        ordinal = counters.get(group, 0) + 1
        counters[group] = ordinal
        prefix = MOTION_LABEL if group == "motion" else LABEL_PREFIX[group]
        asset["label"] = f"{prefix}{ordinal}"
    return assets


def manifest_kind(assets):
    kinds = {asset.get("kind") for asset in assets or []}
    if not kinds:
        return ""
    if len(kinds) == 1:
        return next(iter(kinds))
    return "mixed"


def build_content_manifest(assets, target_video_id="", source_url="", title="",
                           description=""):
    created_at = datetime.datetime.now(datetime.timezone.utc) \
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    manifest = {
        "kind": manifest_kind(assets),
        "created_at": created_at,
        "main_video_path": "",
        "items": relabel_content_assets(assets or []),
    }
    if target_video_id:
        manifest["target_video_id"] = target_video_id
    if source_url:
        manifest["source_url"] = source_url
    if title:
        manifest["title"] = title
    cleaned_description = clean_description(description)
    if cleaned_description:
        manifest["description"] = cleaned_description
    return manifest


def image_content_ready(assets, target_id=""):
    """纯图片作品的就绪条件：目标图片存在且内容里没有视频。"""
    if not assets:
        return False
    if any(asset.get("kind") == "video" for asset in assets):
        return False
    if target_id and any(asset.get("page_video_id") != target_id for asset in assets):
        return False
    return any(asset.get("kind") == "image" for asset in assets)


def _probe_has_live_evidence(probe):
    """页面是否已给出实况证据（同 slide 视频或目标作品 play_addr）。"""
    for item in (probe or {}).get("items") or []:
        if not isinstance(item, dict) or item.get("kind") != "image":
            continue
        if str(item.get("live_evidence") or "").strip() in LIVE_EVIDENCE:
            return True
    return bool((probe or {}).get("live_pairs"))


def _probe_has_visual_video(probe):
    if (probe or {}).get("is_note"):
        return False                    # note 页的 video 是实况素材，不是作品主视频
    live_urls = set()
    for item in (probe or {}).get("items") or []:
        if not isinstance(item, dict) or item.get("kind") != "image":
            continue
        if str(item.get("live_evidence") or "").strip() in LIVE_EVIDENCE:
            url = _http_url(item.get("live_video_url"))
            if url:
                live_urls.add(url)
    for item in (probe or {}).get("items") or []:
        if not isinstance(item, dict) or item.get("kind") != "video":
            continue
        if _http_url(item.get("url")) in live_urls:
            continue
        if not _audio_only_src(item.get("url"), item.get("content_type")):
            return True
    return False


async def evaluate_content(page):
    """读取目标内容容器的图片/播放器信息；失败时返回空探针而不是中断抓取。"""
    try:
        probe = await page.evaluate(CONTENT_PROBE_JS)
    except Exception:
        return {"items": [], "page_url": ""}
    if isinstance(probe, list):
        return {"items": probe}
    return probe if isinstance(probe, dict) else {"items": []}


def resolve_assets_dir(out_path="", cli_path=""):
    """图片落盘目录：命令行 > 结果 JSON 同目录下的 content_assets/。"""
    if cli_path:
        return os.path.abspath(cli_path)
    base = os.path.dirname(os.path.abspath(out_path or resolve_out_path()))
    return os.path.join(base, ASSETS_SUBDIR)


def _image_extension(data):
    """按文件头确认字节确实是图片；HTML 错误页即使声明 image/* 也拒绝。"""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 64:
        return ""
    if len(data) > MAX_IMAGE_BYTES:
        return ""
    head = bytes(data[:32])
    for magic, ext in _IMAGE_MAGIC:
        if head.startswith(magic):
            return ext
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if b"ftypavif" in head or b"ftypavis" in head:
        return "avif"
    if b"ftypheic" in head or b"ftypheix" in head or b"ftypmif1" in head:
        return "heic"
    return ""


def _motion_result(frames, duration):
    return {"motion": "animation", "motion_frames": frames,
            "duration": duration, "has_audio": False}


def _webp_motion(data):
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    declared = int.from_bytes(data[4:8], "little")
    end = min(len(data), 8 + declared) if declared else len(data)
    pos, animated, frames, total_ms = 12, False, 0, 0
    while pos + 8 <= end:
        fourcc = data[pos:pos + 4]
        size = int.from_bytes(data[pos + 4:pos + 8], "little")
        payload = data[pos + 8:pos + 8 + size]
        if fourcc == b"VP8X" and payload and payload[0] & 0x02:
            animated = True
        elif fourcc == b"ANIM":
            animated = True
        elif fourcc == b"ANMF":
            animated = True
            frames += 1
            if len(payload) >= 15:
                total_ms += payload[12] | (payload[13] << 8) | (payload[14] << 16)
        pos += 8 + size + (size & 1)
    if not animated or frames < 2:
        return None
    return _motion_result(frames, total_ms / 1000.0 if total_ms > 0 else None)


def _gif_motion(data):
    if data[:6] not in (b"GIF87a", b"GIF89a") or len(data) < 13:
        return None
    packed = data[10]
    pos = 13
    if packed & 0x80:
        pos += 3 * (2 ** ((packed & 0x07) + 1))
    frames, total_cs, pending_delay = 0, 0, 0
    end = len(data)
    while pos < end:
        marker = data[pos]
        if marker == 0x3B:
            break
        if marker == 0x21:
            if pos + 1 >= end:
                break
            label = data[pos + 1]
            pos += 2
            if label == 0xF9 and pos + 3 < end and data[pos] >= 4:
                pending_delay = data[pos + 2] | (data[pos + 3] << 8)
            while pos < end:
                size = data[pos]
                pos += 1
                if size == 0:
                    break
                pos += size
        elif marker == 0x2C:
            if pos + 10 > end:
                break
            frames += 1
            total_cs += pending_delay
            pending_delay = 0
            flags = data[pos + 9]
            pos += 10
            if flags & 0x80:
                pos += 3 * (2 ** ((flags & 0x07) + 1))
            if pos >= end:
                break
            pos += 1                     # LZW 最小码长
            while pos < end:
                size = data[pos]
                pos += 1
                if size == 0:
                    break
                pos += size
        else:
            break
    if frames < 2:
        return None
    return _motion_result(frames, total_cs / 100.0 if total_cs > 0 else None)


def _png_motion(data):
    signature = b"\x89PNG\r\n\x1a\n"
    if not data.startswith(signature):
        return None
    pos, frames, total, animated, seen_idat = 8, 0, 0.0, False, False
    end = len(data)
    while pos + 12 <= end:
        length = int.from_bytes(data[pos:pos + 4], "big")
        ctype = data[pos + 4:pos + 8]
        payload = data[pos + 8:pos + 8 + length]
        if ctype == b"acTL" and not seen_idat and len(payload) >= 8:
            frames = int.from_bytes(payload[0:4], "big")
            animated = frames >= 2
        elif ctype == b"IDAT":
            seen_idat = True
        elif ctype == b"fcTL" and len(payload) >= 24:
            numerator = int.from_bytes(payload[20:22], "big")
            denominator = int.from_bytes(payload[22:24], "big") or 100
            total += numerator / denominator
        elif ctype == b"IEND":
            break
        pos += 12 + length
    if not animated or frames < 2:
        return None
    return _motion_result(frames, total if total > 0 else None)


def image_motion(data):
    """按文件字节判断图片是静态还是动画；动画返回帧数与真实总时长。"""
    ext = _image_extension(data)
    if not ext:
        return {"motion": "unknown", "duration": None, "has_audio": None}
    parser = {"webp": _webp_motion, "gif": _gif_motion, "png": _png_motion}.get(ext)
    info = parser(data) if parser else None
    if info:
        return info
    return {"motion": "still", "duration": None, "has_audio": False}


def _video_extension(data):
    """按文件头确认实况视频字节；HTML 错误页/占位内容一律拒绝。"""
    if not isinstance(data, (bytes, bytearray)):
        return ""
    if len(data) < MIN_LIVE_VIDEO_BYTES or len(data) > MAX_LIVE_VIDEO_BYTES:
        return ""
    raw = bytes(data)
    if len(raw) >= 12 and raw[4:8] == b"ftyp":
        return "mp4"
    if raw[:4] == b"\x1aE\xdf\xa3":
        return "webm"
    return ""


def save_live_video_bytes(dest_dir, asset, data):
    """安全写入实况附属视频：文件名由图片 URL 摘要生成，字节必须是视频容器。"""
    ext = _video_extension(data)
    if not ext:
        raise ValueError("响应不是可识别的视频数据")
    url = str((asset or {}).get("source_url") or "")
    order = _positive_int((asset or {}).get("order")) or 1
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
    os.makedirs(dest_dir, exist_ok=True)
    name = f"live_{order:02d}_{digest}.{ext}"
    path = os.path.join(dest_dir, name)
    fd, tmp = tempfile.mkstemp(dir=dest_dir, prefix=".live.", suffix="." + ext)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return path


def probe_media_file(path):
    """ffprobe 读取真实时长与音轨；不可用时返回 None，绝不猜测。"""
    info = {"duration": None, "has_audio": None}
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "format=duration:stream=codec_type", "-of", "json", path],
            capture_output=True, text=True, encoding="utf-8", errors="ignore",
            timeout=60)
        if proc.returncode != 0:
            return info
        data = json.loads(proc.stdout or "{}")
    except Exception:
        return info
    info["duration"] = _positive_float((data.get("format") or {}).get("duration"))
    types = [str(stream.get("codec_type") or "").lower()
             for stream in data.get("streams") or [] if isinstance(stream, dict)]
    if "audio" in types:
        info["has_audio"] = True
    elif "video" in types:
        info["has_audio"] = False
    return info


def _relative_to_workdir(path, workdir):
    root = os.path.realpath(os.path.abspath(workdir))
    target = os.path.realpath(path)
    try:
        inside = os.path.commonpath([root, target])
    except ValueError as exc:
        raise ValueError("图片保存路径不在任务目录内") from exc
    if os.path.normcase(inside) != os.path.normcase(root):
        raise ValueError("图片保存路径不在任务目录内")
    return os.path.relpath(target, root).replace("\\", "/")


def save_image_bytes(dest_dir, asset, data, content_type=""):
    """安全写入一张目标图片：校验图片头、限长、文件名由 URL 摘要生成。

    ``content_type`` 只用于调用方语义，安全性完全以文件头魔数为准。
    """
    ext = _image_extension(data)
    if not ext:
        raise ValueError("响应不是可识别的图片数据")
    url = str((asset or {}).get("source_url") or "")
    order = _positive_int((asset or {}).get("order")) or 1
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
    os.makedirs(dest_dir, exist_ok=True)
    name = f"asset_{order:02d}_{digest}.{ext}"
    path = os.path.join(dest_dir, name)
    fd, tmp = tempfile.mkstemp(dir=dest_dir, prefix=".asset.", suffix="." + ext)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return path


async def save_content_images(ctx, assets, dest_dir, workdir=None):
    """用浏览器上下文的请求保存目标图片；单张失败重试并记录原因，不再静默跳过。"""
    request = getattr(ctx, "request", None)
    if request is None:
        return 0
    if workdir:
        root = os.path.realpath(os.path.abspath(workdir))
        dest = os.path.realpath(os.path.abspath(dest_dir))
        try:
            inside = os.path.commonpath([root, dest])
        except ValueError:
            inside = ""
        if os.path.normcase(inside) != os.path.normcase(root):
            return 0                       # 越界目录不落盘，避免写出任务目录
    saved = 0
    for asset in assets or []:
        if asset.get("kind") != "image":
            continue
        url = _http_url(asset.get("source_url"))
        if not url:
            continue
        asset["saved"] = False
        failure = ""
        for attempt, backoff in enumerate((0.0, 1.0, 3.0), start=1):
            if backoff:
                await asyncio.sleep(backoff)
            try:
                response = await request.get(
                    url, headers={"Referer": "https://www.douyin.com/"},
                    timeout=30000)
                if not getattr(response, "ok", False):
                    failure = "HTTP %s" % getattr(response, "status", "错误")
                    continue
                data = await response.body()
                content_type = _content_type(
                    (getattr(response, "headers", None) or {}).get("content-type"))
                if not content_type:
                    content_type = _content_type(asset.get("content_type"))
                path = save_image_bytes(dest_dir, asset, data, content_type)
                asset["path"] = (_relative_to_workdir(path, workdir)
                                 if workdir else path.replace("\\", "/"))
                asset["saved"] = True
                asset["content_type"] = _image_content_type(path) or content_type
                motion = image_motion(data) or {}
                if str(asset.get("live_evidence") or "").strip() in LIVE_EVIDENCE:
                    # 实况线索存在时，静态首帧不能冒充“普通静态图”。
                    asset["motion"] = "unknown"
                    asset["duration"] = None
                    asset["has_audio"] = False
                    asset.pop("motion_frames", None)
                else:
                    asset["motion"] = motion.get("motion") or "unknown"
                    asset["duration"] = motion.get("duration")
                    asset["has_audio"] = motion.get("has_audio")
                    if motion.get("motion_frames"):
                        asset["motion_frames"] = motion["motion_frames"]
                    else:
                        asset.pop("motion_frames", None)
                saved += 1
                break
            except Exception as exc:
                failure = str(exc)[:200]
                continue
        if not asset.get("saved"):
            asset["error"] = failure or "下载失败"
    return saved


async def save_live_videos(ctx, assets, dest_dir, workdir=None):
    """下载实况照片的附属视频到 content_assets；失败时保持 motion=unknown。"""
    request = getattr(ctx, "request", None)
    if request is None:
        return 0
    if workdir:
        root = os.path.realpath(os.path.abspath(workdir))
        dest = os.path.realpath(os.path.abspath(dest_dir))
        try:
            inside = os.path.commonpath([root, dest])
        except ValueError:
            inside = ""
        if os.path.normcase(inside) != os.path.normcase(root):
            return 0
    saved = 0
    for asset in assets or []:
        if asset.get("kind") != "image":
            continue
        url = _http_url(asset.get("live_video_url"))
        if not url:
            continue
        try:
            response = await request.get(
                url, headers={"Referer": "https://www.douyin.com/"}, timeout=60000)
            if not getattr(response, "ok", False):
                continue
            data = await response.body()
            path = save_live_video_bytes(dest_dir, asset, data)
            asset["live_video_path"] = (_relative_to_workdir(path, workdir)
                                        if workdir else path.replace("\\", "/"))
            info = probe_media_file(path)
            asset["motion"] = "live"
            asset["duration"] = info.get("duration")
            asset["has_audio"] = info.get("has_audio")
            asset.pop("motion_frames", None)
            saved += 1
        except Exception:
            continue
    return saved


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--timeout", type=int, default=120)
    ap.add_argument("--cookie", default="", help="抖音 cookie JSON 路径（可选）")
    ap.add_argument("--out", default="", help="结果 JSON 路径（默认 DATA_DIR/tmp/media_urls.json）")
    ap.add_argument("--profile", default="", help="浏览器用户目录（默认 DATA_DIR/browser_profile）")
    ap.add_argument("--assets-dir", default="",
                    help="目标图片保存目录（默认结果 JSON 同目录下的 content_assets/）")
    args = ap.parse_args()

    global COOKIE_JSON
    COOKIE_JSON = resolve_cookie_path(args.cookie)
    out_path = resolve_out_path(args.out)
    profile_path = resolve_profile_path(args.profile)
    assets_dir = resolve_assets_dir(out_path, args.assets_dir)

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    hits = []
    image_hits = []

    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        # 使用真实 Edge 窗口、保持正常浏览器特征；不做任何反检测伪装。
        ctx = await p.chromium.launch_persistent_context(
            user_data_dir=profile_path,
            channel="msedge",
            headless=False,
            viewport={"width": 1280, "height": 800},
        )
        try:
            await ctx.add_cookies(load_cookies())
        except Exception as e:
            print(f"[警告] Cookie 注入部分失败：{str(e)[:120]}")

        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        # 首页加载只用于生成签名 Cookie，期间推荐流/广告的媒体请求不能计入目标视频。
        capture = {"armed": False}

        def on_response(resp):
            if not capture["armed"]:
                return
            try:
                u = resp.url
                ct = (resp.headers or {}).get("content-type", "")
                page_url = page.url
                page_id = video_id(page_url)
                if MEDIA_RE.search(u):
                    hits.append({"url": u, "status": resp.status, "content_type": ct,
                                 "page_url": page_url, "page_video_id": page_id})
                elif (str(ct).lower().startswith("image/")
                      or IMAGE_URL_RE.search(u)) and not _IMAGE_NOISE_RE.search(u):
                    # 只作为目标图片的 content-type/来源证据；是否属于作品由页面
                    # 探针（目标内容容器）决定，响应本身不能证明是内容图。
                    image_hits.append({"url": u, "status": resp.status,
                                       "content_type": ct, "page_url": page_url,
                                       "page_video_id": page_id})
            except Exception:
                pass

        page.on("response", on_response)

        print("打开首页（让浏览器自行生成签名 Cookie）…")
        try:
            await page.goto("https://www.douyin.com/", wait_until="domcontentloaded", timeout=45000)
            await page.wait_for_timeout(3000)
        except Exception as e:
            print(f"[警告] 首页加载异常：{str(e)[:120]}")
        hits.clear()                       # 首页推荐/广告流到此为止
        image_hits.clear()
        capture["armed"] = True

        print("打开视频页…")
        try:
            await page.goto(args.url, wait_until="domcontentloaded", timeout=45000)
        except Exception as e:
            print(f"[警告] 视频页加载异常：{str(e)[:120]}")

        input_video_id = video_id(args.url)
        # 短链没有 id：以跳转落地页的作品作为目标，之后若再跳到别的作品视为重定向失败。
        landed_video_id = video_id(page.url)
        target_id = input_video_id or landed_video_id
        deadline = args.timeout
        waited = 0
        src = None
        ready = False
        hint = None
        last_hint = None
        probe = None
        image_assets = []
        image_ready = False
        settle_until = 0
        while waited < deadline:
            await page.wait_for_timeout(3000)
            waited += 3
            title = await page.title()
            try:
                src = await page.evaluate(
                    "() => { const v = document.querySelector('video'); return v ? (v.currentSrc || v.src) : null }"
                )
            except Exception:
                src = None
            ready = capture_ready(hits, src, page.url, target_id)
            if not ready and waited >= 6:
                # 图文作品没有媒体流：目标容器里出现图片后，再给实况视频一个
                # 有限的挂载窗口（实测晚于图片约 6s），发现证据立即结束。
                probe = await evaluate_content(page)
                image_assets = build_content_assets(
                    probe, page.url, target_id, image_hits, hits)
                # 真正的画面视频尚未就绪时不能只收封面；MP3 背景音乐不算画面视频。
                if image_content_ready(image_assets, target_id) \
                        and not _probe_has_visual_video(probe):
                    if not image_ready:
                        image_ready = True
                        settle_until = min(deadline, waited + MOTION_SETTLE_SECONDS)
                        print(f"[{waited}s] 目标作品是图片内容："
                              f"{len(image_assets)} 张图片，等待实况资源")
                    if _probe_has_live_evidence(probe):
                        ready = True
                        print(f"[{waited}s] 已发现实况/动态资源："
                              f"{len(image_assets)} 张图片")
                    elif waited >= settle_until:
                        ready = True
                        print(f"[{waited}s] 目标作品是图片内容："
                              f"{len(image_assets)} 张图片")
            if ready:
                hint = None
                print(f"[{waited}s] 目标作品已就绪：媒体请求 {len(hits)} 条")
                if src:
                    print(f"video.src = {src[:120]}")
                break
            try:
                body_text = await page.evaluate(PAGE_STATE_PROBE_JS)
            except Exception:
                body_text = ""
            state = detect_page_state(title, page.url, body_text)
            hint = state_hint(state) or None
            if state in _STATE_HINTS:
                # 保留可见 Edge 窗口供人工登录/验证；完成后同一页面继续抓取。
                deadline = max(deadline, AUTH_WAIT_SECONDS)
            if hint and hint != last_hint:
                # 登录/验证码只提示一次，避免每 3 秒刷屏；flush 供主程序即时更新阶段。
                print(f"[{waited}s] {hint}", flush=True)
                last_hint = hint
            elif not hint:
                print(f"[{waited}s] 等待目标作品媒体流，标题：{title[:40]}")

        final_url = page.url
        title = await page.title()
        if not ready:
            try:
                body_text = await page.evaluate(PAGE_STATE_PROBE_JS)
            except Exception:
                body_text = ""
            hint = page_hint(title, final_url, body_text) or hint
        try:
            target_video_id = resolve_target_video_id(args.url, final_url, landed_video_id)
        except TargetMismatch as e:
            # 明确失败：输入作品被重定向/跳转到别的作品时，绝不改绑并下载其他流。
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump({"input": args.url, "title": title, "final_url": final_url,
                           "target_video_id": "", "video_src": None, "hits": [],
                           "hint": hint, "error": str(e), "assets": [],
                           "description": "",
                           "content_manifest": build_content_manifest([], "", args.url)},
                          f, ensure_ascii=False, indent=2)
            print(f"[错误] {e}")
            await ctx.close()
            raise SystemExit(2)

        # 输出前再按目标作品过滤一次：页面在推荐流里跳转时也可能捕获到别的作品。
        if target_video_id:
            hits[:] = [h for h in hits if hit_video_id(h) == target_video_id]
        else:
            hits.clear()
        if not ready:
            print(f"[超时] 未等到目标作品 {target_video_id or '（无法识别）'} 的媒体流")
        # src 只有在目标页面上取得且可下载时才算目标作品的成品证据；blob: 不能回退。
        target_src = (src if _downloadable_src(src) and not _audio_only_src(src)
                      and video_id(final_url) == target_video_id else None)

        # 最终以落地页的最新状态重建内容清单：图片顺序、播放器 currentSrc 都取当前页。
        try:
            probe = await evaluate_content(page)
        except Exception:
            probe = {"items": [], "page_url": final_url}
        raw_description = ""
        if isinstance(probe, dict):
            raw_description = str(probe.get("description") or "").strip()
            if not raw_description:
                raw_description = str(probe.get("og_description") or "").strip()
        description = clean_description(raw_description)

        assets = build_content_assets(probe, final_url, target_video_id,
                                      image_hits, hits)
        live_urls = {asset.get("live_video_url") for asset in assets
                     if asset.get("kind") == "image" and asset.get("live_video_url")}
        if target_src in live_urls:
            target_src = None           # 实况附属视频不是作品主视频
        if assets and all(asset.get("kind") == "image" for asset in assets):
            target_src = None           # 纯图片作品没有主视频
        if assets:
            saved = await save_content_images(
                ctx, assets, assets_dir, os.path.dirname(out_path) or ".")
            if saved:
                print(f"已保存 {saved} 张目标图片：{assets_dir}")
            live_saved = await save_live_videos(
                ctx, assets, assets_dir, os.path.dirname(out_path) or ".")
            if live_saved:
                print(f"已保存 {live_saved} 个实况附属视频：{assets_dir}")
            # 实况/动画检测完成后再统一编号：静态图 图N，动图/实况 动图N。
            relabel_content_assets(assets)
        manifest = build_content_manifest(
            assets, target_video_id, args.url, title, description)

        result = {
            "input": args.url,
            "title": title,
            "final_url": final_url,
            "target_video_id": target_video_id,
            "video_src": target_src,
            "hits": hits,
            "hint": hint,
            "description": description,
            "assets": assets,
            "content_manifest": manifest,
        }
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(f"结果已写入：{out_path}（内容资产 {len(assets)} 项）")
        await ctx.close()


if __name__ == "__main__":
    asyncio.run(main())
