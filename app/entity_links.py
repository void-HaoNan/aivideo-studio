"""实体联网匹配链接：为总结里的每个实体找到最可信的跳转地址。

流程（搜索加打分为主，疑难交大模型）：
1. 每个没有官网链接的实体做一次联网搜索（约 5 条候选）。
2. 规则打分：实体名是否完整出现在标题 / 链接里、域名可信度、该类实体的常见站点、
   摘要与实体描述的相关度、链接是否像“主页”而不是某篇文章。
3. 最高分不达门槛 → 不给链接（保持搜索图标兜底）。
4. 前两名得分接近且都达标 → 交给大模型二选一（每次只发一个很小的请求）。
结果按任务缓存在 data_dir/entity_links/<vid>.json，缓存记录匹配时的实体集合；
实体集合变化（重处理/重建）后旧链接即失效，同一批实体才复用缓存。
"""
import json
import os
import re
import tempfile
import threading
import urllib.parse

import db
import entity_merge
import llm_summary
import runtime_paths
import websearch

MAX_ENTITIES_PER_VIDEO = 40
CANDIDATES = 5
# 候选至少要达到的分数；前两名分差小于该值时交给大模型裁决
MIN_SCORE = 1.20
AMBIGUOUS_GAP = 0.18

# 域名可信度：越接近 1 越可信
DOMAIN_AUTHORITY = {
    "github.com": 0.95, "gitee.com": 0.85, "huggingface.co": 0.95, "arxiv.org": 0.80,
    "pypi.org": 0.85, "npmjs.com": 0.85, "developer.mozilla.org": 0.85,
    "wikipedia.org": 0.65, "baike.baidu.com": 0.60, "zhihu.com": 0.45,
    "bilibili.com": 0.45, "youtube.com": 0.45, "douyin.com": 0.45,
    "microsoft.com": 0.90, "openai.com": 0.90, "anthropic.com": 0.90, "deepmind.com": 0.85,
    "nvidia.com": 0.90, "apple.com": 0.90, "google.com": 0.85,
    "baidu.com": 0.55, "qq.com": 0.55, "bytedance.com": 0.85,
}
# 明显偏低质或内容农场的域名
DOMAIN_PENALTY = {
    "baijiahao.baidu.com": -0.30, "zhidao.baidu.com": -0.25, "tieba.baidu.com": -0.15,
    "csdn.net": -0.10, "so.com": -0.15, "toutiao.com": -0.10, "163.com": -0.05,
}
# 人物：个人主页的常见地址（按视频来源平台加权）
PERSON_HOME = {
    "space.bilibili.com": 1.00,
    "douyin.com/user": 1.00,
    "youtube.com/@": 0.95,
    "github.com": 0.80,
    "x.com": 0.55, "twitter.com": 0.55, "weibo.com": 0.60, "zhihu.com/people": 0.60,
}
# 其它类型：常见“官方 / 权威”地址
TYPE_HOME = {
    "company": {"github.com": 0.50},
    "ai": {"huggingface.co": 0.70, "github.com": 0.55, "arxiv.org": 0.55},
    "tool": {"github.com": 0.70, "gitee.com": 0.55, "pypi.org": 0.65, "npmjs.com": 0.60},
    "term": {"wikipedia.org": 0.45, "baike.baidu.com": 0.40, "developer.mozilla.org": 0.40, "zhihu.com": 0.20},
    "person": PERSON_HOME,
    "game": {"steampowered.com": 0.60, "store.playstation.com": 0.55},
    "music": {"music.163.com": 0.45, "y.qq.com": 0.45, "open.spotify.com": 0.45, "music.youtube.com": 0.40},
    "media": {"douban.com": 0.50, "imdb.com": 0.50, "bangumi.tv": 0.45},
    "resource": {"github.com": 0.50, "coursera.org": 0.40, "bilibili.com": 0.20},
}
PLATFORM_HOME = {
    "bilibili.com": ("space.bilibili.com", "bilibili"),
    "douyin.com": ("douyin.com/user", "douyin"),
    "youtube.com": ("youtube.com/@", "youtube"),
    "youtu.be": ("youtube.com/@", "youtube"),
    "x.com": ("x.com/", "twitter"),
    "twitter.com": ("x.com/", "twitter"),
}
PLATFORM_LABEL = {"bilibili": "bilibili UP主", "douyin": "抖音", "youtube": "YouTube 频道",
                  "twitter": "X/Twitter"}

_running = set()
_running_lock = threading.Lock()


def entity_key(etype, name):
    return f"{etype}|{name}"


def entity_keys(entities):
    """实体集合的稳定指纹：类型 + 名称，排序去重。"""
    keys = set()
    for entity in entities or []:
        if not isinstance(entity, dict):
            continue
        keys.add(entity_key(str(entity.get("type") or ""),
                            str(entity.get("name") or entity.get("value") or "")))
    return sorted(keys)


def _current_entity_keys(vid):
    """任务当前总结里的实体集合；无法判定（无库/读失败）时返回 None。

    必须与接口层 ``_summary_entities`` 的口径一致：只有 status='done' 的总结
    才提供实体，且实体先经 merge_entities 规范化（去空名/去重/去首尾空格）。
    否则缓存签名的键与接口层统计的实体对不上，旧链接会让 matched 超过 total。
    """
    try:
        import db                       # 延迟导入：打分/搜索等纯函数不依赖数据库
        with db.conn() as c:
            row = c.execute(
                "SELECT status, entities FROM summaries WHERE video_id=?", (vid,)).fetchone()
    except Exception:
        return None
    if not row or row["status"] != "done":
        return []
    try:
        parsed = json.loads(row["entities"]) if row["entities"] else []
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, list):
        return []
    return entity_keys(entity_merge.merge_entities(parsed))


def _cache_path(vid):
    root = os.path.join(runtime_paths.paths()["data_dir"], "entity_links")
    os.makedirs(root, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_-]", "", str(vid))
    return os.path.join(root, f"{safe}.json")


def _read_cache(vid):
    try:
        with open(_cache_path(vid), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def load_cache(vid, entities=None):
    """读取某任务的链接缓存；缓存绑定的实体集合与当前实体不一致时视为失效。

    缓存只在“同一批总结实体”上有效：重处理/重建后实体集合变化，旧链接
    （包括已消失实体的链接）全部作废，返回 None 让接口层重新触发匹配。
    未显式传入 entities 时读取当前总结实体；数据库不可用时不做校验。
    """
    data = _read_cache(vid)
    if data is None:
        return None
    keys = entity_keys(entities) if entities is not None else _current_entity_keys(vid)
    links = data.get("links")
    if keys is not None:
        stored = data.get("entities")
        if not isinstance(stored, list) or sorted({str(item) for item in stored}) != keys:
            return None
        # matched 统计的对象必须都还在当前实体集合里：超出 total 的旧链接一律丢弃
        key_set = set(keys)
        data["links"] = ({key: hit for key, hit in links.items() if key in key_set}
                         if isinstance(links, dict) else {})
    elif not isinstance(links, dict):
        data["links"] = {}
    return data


def clear_cache(vid):
    """删除某任务的链接缓存（删除任务/放弃匹配后清理）；文件不存在返回 False。"""
    try:
        os.remove(_cache_path(vid))
        return True
    except OSError:
        return False


def _save_cache(vid, data):
    path = _cache_path(vid)
    fd, tmp = tempfile.mkstemp(prefix="el-", suffix=".json", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def platform_of(source):
    """根据视频来源判断平台，返回 (个人主页的域名特征, 平台名)；未知平台返回 ("", "")。"""
    try:
        host = (urllib.parse.urlsplit(str(source or "")).hostname or "").lower()
    except ValueError:
        host = ""
    for domain, value in PLATFORM_HOME.items():
        # 按域名边界匹配：x.com 不得命中 netflix.com 这类后缀陷阱。
        if host == domain or host.endswith("." + domain):
            return value
    return "", ""


def build_query(entity, platform):
    name = str(entity.get("name") or entity.get("value") or "").strip()
    etype = str(entity.get("type") or "")
    if etype == "person":
        if platform in PLATFORM_LABEL:
            return f'{name} {PLATFORM_LABEL[platform]} 个人主页'
        return f"{name} 个人主页"
    if etype == "term":
        return f"{name} 是什么"
    return f"{name} 官网"


def _host(url):
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _norm(text):
    return re.sub(r"[\s\-_·.。,:：'\"“”‘’!！?？()（）\[\]【】]+", "", str(text or "")).lower()


def score_candidate(entity, item, home_hint):
    """给一条搜索结果打分；返回 (总分, 说明)。分值约为 0–3。"""
    name = str(entity.get("name") or entity.get("value") or "").strip()
    etype = str(entity.get("type") or "")
    title = str(item.get("title") or "")
    url = str(item.get("url") or "")
    snippet = str(item.get("snippet") or "")
    host = _host(url)
    if not host or not url.startswith(("http://", "https://")):
        return 0.0, "无效链接"
    name_n, title_n, url_n = _norm(name), _norm(title), _norm(url)
    score, why = 0.0, []
    # 1) 名称匹配
    if name_n and name_n in title_n:
        score += 1.0; why.append("标题含实体名")
    elif name_n and any(part and part in title_n for part in re.split(r"\s+", name) if len(part) >= 2):
        score += 0.45; why.append("标题部分匹配")
    if name_n and name_n in url_n:
        score += 0.35; why.append("链接含实体名")
    # 2) 域名可信度与站点类型
    for domain, value in DOMAIN_AUTHORITY.items():
        if host == domain or host.endswith("." + domain):
            score += 0.45 * value; why.append(f"可信站点 {domain}")
            break
    for domain, value in DOMAIN_PENALTY.items():
        if host == domain or host.endswith("." + domain):
            score += value; why.append("低质站点")
            break
    if etype == "person" and home_hint and (home_hint in host or home_hint in url.lower()):
        # 人物：优先视频来源平台的个人主页（如 B 站的空间页）
        score += 0.45 * 1.0; why.append("来源平台的个人主页")
    else:
        for domain, value in TYPE_HOME.get(etype, {}).items():
            if (domain in host) or (domain in url.lower()):
                score += 0.45 * value; why.append(f"{etype} 常见站点")
                break
    # 3) 是否像主页而不是某篇文章
    path_depth = len([p for p in urllib.parse.urlsplit(url).path.split("/") if p])
    if path_depth <= 1:
        score += 0.20; why.append("主页型链接")
    elif path_depth >= 4:
        score -= 0.15; why.append("深层文章链接")
    # 4) 摘要相关度：与实体的上下文 / 原文证据做字符二元组重合
    ctx = _norm(entity.get("context") or "") + _norm(entity.get("evidence") or "")
    snip = _norm(snippet) + title_n
    if ctx and snip:
        grams = {ctx[i:i + 2] for i in range(0, len(ctx) - 1, 2)}
        hit = sum(1 for g in grams if g in snip)
        rel = min(1.0, hit / max(1, len(grams)))
        score += 0.40 * rel
        if rel >= 0.3:
            why.append("摘要相关")
    return round(score, 3), "；".join(why)


def _record_entity_link_usage(usage, model="", provider="", ok=True):
    """实体裁决调用没有其它用量落点，记入全局账本；计量失败不影响匹配。"""
    try:
        db.record_usage(None, "entity_link", usage, model=model,
                        provider=provider, ok=ok)
    except Exception:
        pass


def _ask_llm(entity, candidates):
    """前两名接近时让大模型二选一；返回选中的序号，失败或都不合适返回 -1。"""
    name = str(entity.get("name") or entity.get("value") or "")
    etype = str(entity.get("type") or "")
    lines = [
        {"index": i, "title": c["title"], "url": c["url"], "snippet": str(c.get("snippet") or "")[:200]}
        for i, c in enumerate(candidates)
    ]
    messages = [
        {"role": "system", "content":
            "你在做实体链接消歧。用户给出一个实体和几条候选网页，请判断哪一条最可能是该实体"
            "的官方页面或本人主页。只有标题、链接与实体明显对应时才选择，否则返回 -1。"
            "只输出 JSON：{\"index\": 序号或 -1}"},
        {"role": "user", "content": json.dumps(
            {"entity": name, "type": etype, "context": entity.get("context") or "",
             "evidence": entity.get("evidence") or "", "candidates": lines}, ensure_ascii=False)},
    ]
    try:
        content, model, provider, usage = llm_summary._call_llm_with_usage(
            messages, timeout=60, json_mode=True)
    except Exception:
        if llm_summary._last_call_attempted():
            _record_entity_link_usage(
                llm_summary._usage_for_call(
                    getattr(llm_summary._LAST_USAGE, "value", {}) or {}),
                ok=False)
        return -1
    _record_entity_link_usage(usage, model=model, provider=provider)
    m = re.search(r"-?\d+", str(content or ""))
    if not m:
        return -1
    index = int(m.group(0))
    return index if 0 <= index < len(candidates) else -1


def resolve_one(entity, home_hint="", platform="", search=websearch.search, adjudicate=_ask_llm):
    """为单个实体找链接；找不到返回 None。"""
    name = str(entity.get("name") or entity.get("value") or "").strip()
    if not name:
        return None
    query = build_query(entity, platform)
    try:
        items = search(query, limit=CANDIDATES, timeout=8)
    except Exception:
        items = []
    seen, unique = set(), []
    for item in items or []:
        url = str((item or {}).get("url") or "")
        if not url.startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        unique.append({"title": str(item.get("title") or "")[:200], "url": url,
                       "snippet": str(item.get("snippet") or "")[:300]})
    scored = []
    for item in unique:
        value, why = score_candidate(entity, item, home_hint)
        if value > 0:
            scored.append((value, why, item))
    scored.sort(key=lambda row: row[0], reverse=True)
    if not scored or scored[0][0] < MIN_SCORE:
        return None
    chosen = 0
    source = "search"
    if len(scored) > 1 and scored[1][0] >= MIN_SCORE and scored[0][0] - scored[1][0] < AMBIGUOUS_GAP:
        pick = adjudicate(entity, [scored[0][2], scored[1][2]])
        if pick == 1:
            chosen = 1
            source = "llm"
    value, why, item = scored[chosen]
    return {"url": item["url"], "title": item["title"], "source": source, "score": value, "why": why, "query": query}


def resolve_video(vid, entities, source_url=""):
    """在后台线程里为缺少官网链接的实体逐个匹配；结果写入缓存。

    缓存与实体集合绑定：只有上一次匹配用的实体集合与本次完全一致时才复用
    已有结果；否则整份链接作废，按本次实体重新匹配（避免把已消失实体的
    旧链接算进 matched）。
    """
    home_hint, platform = platform_of(source_url)
    keys = entity_keys(entities)
    raw = _read_cache(vid) or {}
    stored = raw.get("entities")
    if not isinstance(stored, list) or sorted({str(item) for item in stored}) != keys:
        raw = {}
    links = raw.get("links") if isinstance(raw.get("links"), dict) else {}
    key_set = set(keys)
    links = {key: hit for key, hit in links.items() if key in key_set}
    _save_cache(vid, {"status": "running", "links": links, "entities": keys})
    pending = [e for e in entities if isinstance(e, dict)
               and not str(e.get("url") or "").strip()
               and entity_key(str(e.get("type") or ""), str(e.get("name") or e.get("value") or "")) not in links]
    for entity in pending[:MAX_ENTITIES_PER_VIDEO]:
        key = entity_key(str(entity.get("type") or ""), str(entity.get("name") or entity.get("value") or ""))
        try:
            hit = resolve_one(entity, home_hint, platform)
        except Exception:
            hit = None
        links[key] = hit   # None 也记录：没有找到就不再重复搜索
    cache = {"status": "done", "links": links, "entities": keys}
    _save_cache(vid, cache)
    return cache


def start(vid, entities, source_url=""):
    """启动后台匹配；同一任务同时只跑一个。返回 "running" 或 "done"。"""
    try:
        _running_lock.acquire()
        if vid in _running:
            return "running"
        _running.add(vid)
    finally:
        _running_lock.release()

    def work():
        try:
            resolve_video(vid, entities, source_url)
        except Exception:
            try:
                _save_cache(vid, {"status": "done", "links": {},
                                  "entities": entity_keys(entities)})
            except Exception:
                pass
        finally:
            with _running_lock:
                _running.discard(vid)

    threading.Thread(target=work, daemon=True, name=f"entity-links-{vid}").start()
    return "running"


def status_of(vid):
    with _running_lock:
        if vid in _running:
            return "running"
    cache = load_cache(vid)
    if cache and cache.get("status") == "done":
        return "done"
    if cache and cache.get("status") == "running":
        return "running"   # 上次进程退出时被打断：由接口层重新触发
    return "none"
