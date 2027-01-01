# -*- coding: utf-8 -*-
"""SQLite 存储层：任务、分段、画面文字、实体"""
import hashlib
import hmac
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager

import secretbox
import entity_merge
import metadata
import runtime_paths
import text_sanitize

# 默认库位置随运行形态变化：源码模式仍在仓库根 data/app.db，冻结版落到用户数据目录。
# 保留模块级 DB_PATH，测试与调用方仍可直接 db.DB_PATH = ... 注入。
DB_PATH = runtime_paths.data_path("data", "app.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (
  id          TEXT PRIMARY KEY,
  source      TEXT NOT NULL,
  platform    TEXT,
  title       TEXT,
  description TEXT,               -- 平台简介/分享文案正文（空值不参与总结指纹）
  duration    REAL DEFAULT 0,
  status      TEXT DEFAULT 'pending',
  stage       TEXT,
  progress    INTEGER DEFAULT 0,
  error       TEXT,
  workdir     TEXT,
  video_path  TEXT,
  backend     TEXT,
  force       INTEGER DEFAULT 0,
  asr_enabled INTEGER,            -- NULL=跟随全局；0=关；1=开
  ocr_enabled INTEGER,            -- NULL=跟随全局；0=关；1=开
  vision_enabled INTEGER,         -- NULL=跟随全局；0=关；1=开
  diarization_enabled INTEGER,    -- NULL=跟随全局；0=关；1=开
  options_customized INTEGER DEFAULT 0, -- 1=重新处理保存的局部覆盖；0=跟随全局
  thumbnail_url TEXT,             -- 平台封面地址
  cover_path    TEXT,             -- 本地缓存封面（相对项目根目录）
  cover_failed_at TEXT,           -- 封面下载失败时间：24h 内负缓存，成功后清空
  tags          TEXT,             -- JSON 数组：分享文案/平台标签
  author        TEXT,
  asr_backend_override TEXT,      -- 任务级 ASR 引擎覆盖（重识别用），NULL=跟随全局
  skip_download INTEGER DEFAULT 0,-- 重识别标记（兼容保留；复用由 video_path 是否存在决定）
  stage_timings TEXT DEFAULT '{}',-- 各流水线阶段耗时（毫秒 JSON 对象）
  ocr_status  TEXT DEFAULT 'pending',
  ocr_error   TEXT,
  vision_status TEXT DEFAULT 'pending',
  vision_error  TEXT,
  result_epoch  INTEGER DEFAULT 0, -- 结果轮次：重处理/重建/回滚时递增，旧轮次写入据此作废
  result_complete INTEGER DEFAULT 0, -- 当前轮次结果是否已完整落库（真正 done 时置 1）
  content_kind TEXT,              -- 内容形态：video / audio / image_text / mixed
  manifest_path TEXT,             -- 混合素材清单（图片 + 视频）路径
  created_at  TEXT,
  updated_at  TEXT
);
CREATE TABLE IF NOT EXISTS segments (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id  TEXT NOT NULL,
  idx       INTEGER,
  start     REAL,
  end       REAL,
  text      TEXT,
  speaker   TEXT,
  source_kind  TEXT,              -- NULL=主视频旧字幕；image=实况/动图附属视频
  source_ref   TEXT,              -- 素材稳定标识（如 image-4）
  source_label TEXT,              -- 素材引用标签（如 动图1）
  display_order INTEGER           -- 素材在清单中的展示顺序
);
CREATE TABLE IF NOT EXISTS ocr_blocks (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id  TEXT NOT NULL,
  start     REAL,
  end       REAL,
  text      TEXT,
  score     REAL,
  source_kind  TEXT,              -- video / image
  source_ref   TEXT,              -- 素材稳定标识（manifest asset id 或路径）
  source_label TEXT,              -- 静态素材引用标签（如 图1）
  display_order INTEGER           -- 素材在清单中的展示顺序
);
CREATE TABLE IF NOT EXISTS visual_blocks (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id  TEXT NOT NULL,
  start     REAL,
  end       REAL,
  text      TEXT,
  verbatim  TEXT,
  frame     TEXT,
  model     TEXT,
  source_kind  TEXT,
  source_ref   TEXT,
  source_label TEXT,
  display_order INTEGER
);
CREATE TABLE IF NOT EXISTS speaker_aliases (
  video_id    TEXT NOT NULL,
  speaker     TEXT NOT NULL,
  name        TEXT,
  evidence_idx INTEGER,
  source      TEXT,
  signature   TEXT,
  confirmed   INTEGER DEFAULT 0,
  PRIMARY KEY(video_id, speaker)
);
CREATE TABLE IF NOT EXISTS entities (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id  TEXT NOT NULL,
  type      TEXT,
  value     TEXT,
  start     REAL,
  meta      TEXT
);
CREATE TABLE IF NOT EXISTS summaries (
  video_id    TEXT PRIMARY KEY,
  model       TEXT,
  provider    TEXT,
  overview    TEXT,
  highlights  TEXT,
  chapters    TEXT,
  entities    TEXT,
  tools       TEXT,
  takeaways   TEXT,
  sources     TEXT,
  scoring     TEXT,
  raw         TEXT,
  status      TEXT DEFAULT 'pending',
  error       TEXT,
  started_at  TEXT,
  created_at  TEXT
);
-- 视频追问：每条提问/回答一行；citations/usage 存 JSON，删除任务时一并清理。
CREATE TABLE IF NOT EXISTS qa_messages (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id    TEXT NOT NULL,
  role        TEXT NOT NULL,
  content     TEXT NOT NULL,
  citations   TEXT DEFAULT '[]',
  usage       TEXT DEFAULT '{}',
  created_at  TEXT
);
CREATE TABLE IF NOT EXISTS settings (
  key         TEXT PRIMARY KEY,
  value       TEXT,
  updated_at  TEXT
);
-- 用量账本：只记录真正返回 usage 且没有其它持久化位置的调用（视觉理解、
-- 翻译、实体裁决，以及失败的总结/问答尝试）。ASR 与联网搜索接口不返回
-- usage，不写估算值，也不在这里虚构 0 用量记录。成功总结与成功问答仍以
-- summaries.scoring / qa_messages 为准，避免重复计数。
CREATE TABLE IF NOT EXISTS usage_events (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id    TEXT,
  kind        TEXT NOT NULL,
  model       TEXT,
  provider    TEXT,
  prompt_tokens INTEGER DEFAULT 0,
  completion_tokens INTEGER DEFAULT 0,
  total_tokens INTEGER DEFAULT 0,
  calls       INTEGER DEFAULT 0,
  ok          INTEGER DEFAULT 1,
  created_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_usage_kind ON usage_events(kind);
-- 步骤5：重跑前的结果备份（JSON 快照），成功提交、失败回滚，保证不丢数据
-- epoch=这份快照保护的那一轮；complete=快照里旧结果自身是否来自完整轮次
CREATE TABLE IF NOT EXISTS result_backups (
  video_id    TEXT PRIMARY KEY,
  payload     TEXT,
  epoch       INTEGER,
  complete    INTEGER,
  created_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_seg_video ON segments(video_id);
CREATE INDEX IF NOT EXISTS idx_ocr_video ON ocr_blocks(video_id);
CREATE INDEX IF NOT EXISTS idx_ent_video ON entities(video_id);
CREATE INDEX IF NOT EXISTS idx_qa_video ON qa_messages(video_id);
"""

# 第2批-1：表名清单集中定义。四档语义不同，别合并成一个：
# - USER_METADATA_TABLES：用户输入（手动说话人姓名），不随重跑清空/备份/回滚，
#   只在删除任务时清理；暂停、恢复、失败回滚后都必须保留
# - RESULT_TABLES：只清内容结果，保留总结与用户元数据（clear_results 用）
# - ALL_RESULT_TABLES：全部结果含总结（重建/迁移/备份用，不含用户元数据）
# - TASK_TABLES：连用户元数据与备份一起删（删任务用）
USER_METADATA_TABLES = ("speaker_aliases",)
RESULT_TABLES = ("segments", "ocr_blocks", "visual_blocks", "entities")
ALL_RESULT_TABLES = RESULT_TABLES + ("summaries",)
# qa_messages 只随删任务清理：重跑/重建时保留历史追问，避免不必要地覆盖用户对话。
# usage_events 与总结/问答一样属于任务级计量：删任务时一并清理，重跑/回滚不动。
TASK_TABLES = ALL_RESULT_TABLES + USER_METADATA_TABLES + (
    "result_backups", "qa_messages", "usage_events")

# 备份 payload 里除结果表之外的保留键：重建前视频元数据快照。
# 回滚时单独 UPDATE videos，绝不把它当作结果表遍历/INSERT。
VIDEO_META_SNAPSHOT_KEY = "__video_meta__"
VIDEO_META_SNAPSHOT_FIELDS = (
    "title", "description", "duration", "video_path", "author", "tags",
    "thumbnail_url", "cover_path", "content_kind", "manifest_path",
)


def _video_meta_snapshot(row):
    """从 videos 行提取重建会重置、回滚必须恢复的展示/内容元数据。"""
    keys = set(row.keys()) if hasattr(row, "keys") else set(row)
    return {key: row[key] for key in VIDEO_META_SNAPSHOT_FIELDS if key in keys}

# 唯一 worker 只处理这三种状态；其余状态（done/failed/interrupted/
# awaiting_confirm/paused）都是不可运行的入口状态，取出后必须跳过。
RUNNABLE_STATUSES = ("pending", "downloading", "processing")
# 运行中或暂停中的任务不能被强制重建：重建会清空结果并改写在跑任务的状态
BUSY_STATUSES = RUNNABLE_STATUSES + ("paused",)

OPTION_KEYS = ("asr_enabled", "ocr_enabled", "vision_enabled", "diarization_enabled")

# 固定预设：网页与插件共用 extension/presets.js，后端只保留同一套键与映射。
TASK_PRESET_OPTIONS = {
    "asr": {"asr_enabled": True, "ocr_enabled": False,
            "vision_enabled": False, "diarization_enabled": False},
    "asr_ocr": {"asr_enabled": True, "ocr_enabled": True,
                "vision_enabled": False, "diarization_enabled": False},
    "ocr_vision": {"asr_enabled": False, "ocr_enabled": True,
                   "vision_enabled": True, "diarization_enabled": False},
    "interview": {"asr_enabled": True, "ocr_enabled": True,
                  "vision_enabled": False, "diarization_enabled": True},
    "full": {"asr_enabled": True, "ocr_enabled": True,
             "vision_enabled": True, "diarization_enabled": True},
}
TASK_PRESET_KEYS = tuple(TASK_PRESET_OPTIONS) + ("custom",)


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def options_for_preset(key):
    """固定预设对应的四项开关；custom 没有固定组合，返回空映射。"""
    if key == "custom":
        return {}
    return dict(TASK_PRESET_OPTIONS[key])


def preset_for_options(options):
    """由四项开关反推预设键；不匹配任何固定组合时返回 custom。"""
    for key, preset in TASK_PRESET_OPTIONS.items():
        if all(bool(options.get(name)) == value for name, value in preset.items()):
            return key
    return "custom"


@contextmanager
def conn():
    """短连接上下文：提交/回滚后始终关闭，避免 Windows 文件占用与连接泄漏。"""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def init():
    with conn() as c:
        c.executescript(SCHEMA)
        # 旧库兼容性迁移：补列，不重建表，避免丢失历史数据
        cols = {r["name"] for r in c.execute("PRAGMA table_info(videos)")}
        for col in ("asr_enabled", "ocr_enabled", "vision_enabled", "diarization_enabled"):
            if col not in cols:
                c.execute(f"ALTER TABLE videos ADD COLUMN {col} INTEGER")
        for col, decl in (("description", "TEXT"),
                          ("thumbnail_url", "TEXT"), ("cover_path", "TEXT"),
                          ("cover_failed_at", "TEXT"),
                          ("tags", "TEXT"), ("author", "TEXT"),
                          ("asr_backend_override", "TEXT"), ("skip_download", "INTEGER"),
                          ("stage_timings", "TEXT"), ("ocr_status", "TEXT"), ("ocr_error", "TEXT"),
                          ("vision_status", "TEXT"), ("vision_error", "TEXT"),
                          ("started_at", "TEXT"), ("finished_at", "TEXT"),
                          ("content_kind", "TEXT"), ("manifest_path", "TEXT"),
                          ("options_customized", "INTEGER DEFAULT 0")):
            if col not in cols:
                c.execute(f"ALTER TABLE videos ADD COLUMN {col} {decl}")
        # 旧任务即使带着历史非空四项值，也默认不是主动定制；迁移后统一跟随全局设置。
        c.execute("UPDATE videos SET options_customized=0 WHERE options_customized IS NULL")
        # 结果轮次状态列（旧库补列，不重建表）。迁移时把历史 done 任务视为完整轮次：
        # 升级前“done 后提交备份失败”留下的残留备份属于更旧内容，不能再盖回来；
        # 其余状态保持未完成，旧的回滚语义不变。
        added_complete = "result_complete" not in cols
        for col in ("result_epoch", "result_complete"):
            if col not in cols:
                c.execute(f"ALTER TABLE videos ADD COLUMN {col} INTEGER DEFAULT 0")
        if added_complete:
            c.execute("UPDATE videos SET result_complete=1 WHERE status='done'")
        # 混合内容：旧库补素材来源列。旧结果都来自视频，迁移时只补一次
        # source_kind='video'，不伪造 source_ref/source_label/display_order。
        block_source_cols = (("source_kind", "TEXT"), ("source_ref", "TEXT"),
                             ("source_label", "TEXT"), ("display_order", "INTEGER"))
        for table in ("ocr_blocks", "visual_blocks"):
            table_cols = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
            added_source = "source_kind" not in table_cols
            for col, decl in block_source_cols:
                if col not in table_cols:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            if added_source:
                c.execute(f"UPDATE {table} SET source_kind='video' "
                          "WHERE source_kind IS NULL")
        # 字幕转写也可能来自实况/动图附属视频：补来源列但绝不回填 source_kind。
        # 旧字幕全部属于主视频，四列保持 NULL 即为“无来源”契约；回填 video 会让
        # 旧字幕被误当成图片或需要重新推导来源。
        seg_cols = {r["name"] for r in c.execute("PRAGMA table_info(segments)")}
        for col, decl in block_source_cols:
            if col not in seg_cols:
                c.execute(f"ALTER TABLE segments ADD COLUMN {col} {decl}")
        backup_cols = {r["name"] for r in c.execute("PRAGMA table_info(result_backups)")}
        for col in ("epoch", "complete"):
            if col not in backup_cols:
                c.execute(f"ALTER TABLE result_backups ADD COLUMN {col} INTEGER")
        sum_cols = {r["name"] for r in c.execute("PRAGMA table_info(summaries)")}
        if "scoring" not in sum_cols:
            c.execute("ALTER TABLE summaries ADD COLUMN scoring TEXT")
        if "started_at" not in sum_cols:
            c.execute("ALTER TABLE summaries ADD COLUMN started_at TEXT")
        for col in ("entities", "tools"):
            if col not in sum_cols:
                c.execute(f"ALTER TABLE summaries ADD COLUMN {col} TEXT")
        # qa_messages 兼容迁移：表本身由 SCHEMA 建好，这里只补齐可能缺失的列。
        qa_cols = {r["name"] for r in c.execute("PRAGMA table_info(qa_messages)")}
        for col, decl in (("citations", "TEXT DEFAULT '[]'"), ("usage", "TEXT DEFAULT '{}'"),
                          ("created_at", "TEXT")):
            if col not in qa_cols:
                c.execute(f"ALTER TABLE qa_messages ADD COLUMN {col} {decl}")
        c.execute("CREATE INDEX IF NOT EXISTS idx_qa_video ON qa_messages(video_id)")
        # 旧版本兼容只在迁移里处理：已废止设置键、旧版 tools、旧版 B 站 source
        # 和旧 DPAPI 密文都在这里转换；重复 init 结果一致。
        _migrate_legacy_settings(c)
        _migrate_legacy_summary_tools(c)
        _migrate_legacy_bilibili_sources(c)
        _migrate_legacy_secrets(c)
        # T1 去重：建 source 唯一索引前，先清理历史重复（保留最新一条，删旧条的关联数据）
        dups = c.execute(
            "SELECT source, COUNT(*) n FROM videos GROUP BY source HAVING n > 1"
        ).fetchall()
        for row in dups:
            src = row["source"]
            ids = [r["id"] for r in c.execute(
                "SELECT id FROM videos WHERE source=? ORDER BY created_at DESC", (src,)
            ).fetchall()]
            for old in ids[1:]:                       # 保留最新，删其余
                for tbl in TASK_TABLES:
                    c.execute(f"DELETE FROM {tbl} WHERE video_id=?", (old,))
                c.execute("DELETE FROM videos WHERE id=?", (old,))
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_videos_source ON videos(source)")


SECRET_REENTRY_KEY = "secret_reentry_required"


def _migrate_legacy_settings(c):
    """删除已废止设置键；老库里的工具开关不再参与任何运行逻辑。"""
    c.executemany("DELETE FROM settings WHERE key=?",
                  [(key,) for key in RETIRED_SETTING_KEYS])


def _migrate_legacy_summary_tools(c):
    """把旧版 summaries.tools 合并进 entities（按旧版读法补 tool 角色）。

    迁移只改写 summaries.entities，保留原总结行、任务 ID 与全部结果表；
    tools 仍保留为 type=tool 实体的派生视图。重复执行时 merge 结果不变。
    """
    rows = c.execute(
        "SELECT video_id, entities, tools FROM summaries "
        "WHERE COALESCE(tools,'')<>''").fetchall()
    for row in rows:
        try:
            tools = json.loads(row["tools"])
        except (TypeError, ValueError):
            continue
        if not isinstance(tools, list):
            continue
        tools = [item for item in tools if isinstance(item, str) and item.strip()]
        if not tools:
            continue
        try:
            entities = json.loads(row["entities"]) if row["entities"] else []
        except (TypeError, ValueError):
            entities = []
        if not isinstance(entities, list):
            entities = []
        lookup = _make_entity_lookup(*_text_sources(c, row["video_id"]))
        merged = entity_merge.merge_entities(
            entities, tools, lookup=lookup, legacy_tools=True)
        c.execute("UPDATE summaries SET entities=? WHERE video_id=?",
                  (json.dumps(merged, ensure_ascii=False), row["video_id"]))


def _migrate_legacy_bilibili_sources(c):
    """把旧版 B 站 source 规范成「视频 ID + p/t」。

    旧版把 bvid/avid/id/v/list 等参数一并写进 source。这里只更新能安全
    改写的行：规范链接已被其它任务占用时保持原行不动，避免唯一索引冲突，
    更不会合并/删除任务或字幕、OCR、视觉、总结、说话人数据。
    """
    video_cols = {r["name"] for r in c.execute("PRAGMA table_info(videos)")}
    if not {"source", "platform", "created_at"} <= video_cols:
        return                          # 极老库连平台列都没有，无法安全判定 B 站身份
    rows = c.execute(
        "SELECT id, source, platform FROM videos ORDER BY created_at DESC, id DESC"
    ).fetchall()
    reserved = {row["source"]: row["id"] for row in rows}
    for row in rows:
        source = row["source"] or ""
        if metadata.detect_platform(source) != "bilibili":
            continue
        try:
            canonical = metadata.normalize_url(source)
        except Exception:
            continue
        if not canonical or canonical == source or not canonical.startswith(
                ("http://", "https://")):
            continue
        owner = reserved.get(canonical)
        if owner is not None and owner != row["id"]:
            continue
        c.execute("UPDATE videos SET source=?, platform='bilibili' WHERE id=?",
                  (canonical, row["id"]))
        reserved[canonical] = row["id"]


def _read_reentry_keys(c):
    row = c.execute("SELECT value FROM settings WHERE key=?",
                    (SECRET_REENTRY_KEY,)).fetchone()
    if not row:
        return set()
    try:
        value = json.loads(row["value"])
    except (TypeError, ValueError):
        return set()
    if not isinstance(value, list):
        return set()
    return {str(item) for item in value if isinstance(item, str) and item}


def _write_reentry_keys(c, keys):
    c.execute(
        "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
        (SECRET_REENTRY_KEY, json.dumps(sorted(keys), ensure_ascii=False), now()))


def _migrate_legacy_secrets(c):
    """旧 DPAPI 密文能读就重新封装；读不出来只标记重填，绝不静默清空。

    标记写进 secret_reentry_required，get_settings 原样回传，前端据此提示
    用户重新填写密钥；原密文保留在设置表里，用户账户恢复后仍可再次尝试。
    """
    reentry = _read_reentry_keys(c)
    changed = False
    for row in c.execute("SELECT key, value FROM settings").fetchall():
        key = row["key"]
        if key not in SECRET_SETTINGS:
            continue
        try:
            stored = json.loads(row["value"])
        except (TypeError, ValueError):
            stored = row["value"]
        if not isinstance(stored, str) or not stored:
            continue
        value, status = secretbox.rewrap(stored)
        if status == "rewrapped":
            c.execute("UPDATE settings SET value=?, updated_at=? WHERE key=?",
                      (json.dumps(value, ensure_ascii=False), now(), key))
        elif status == "unreadable" and key not in reentry:
            reentry.add(key)
            changed = True
    if changed or c.execute("SELECT 1 FROM settings WHERE key=?",
                            (SECRET_REENTRY_KEY,)).fetchone():
        _write_reentry_keys(c, reentry)


def new_id():
    return uuid.uuid4().hex[:12]


def create_video(source, platform):
    vid = new_id()
    ts = now()
    with conn() as c:
        c.execute(
            "INSERT INTO videos(id,source,platform,status,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            (vid, source, platform, "pending", ts, ts),
        )
    return vid


def create_video_unique(source, platform, attempts=2):
    """并发安全建任务：source 已存在时不报错，返回 (已有 id, False)。

    调用方查重与 INSERT 之间仍有并发窗口（两个请求同时未命中），靠
    videos.source 唯一索引兜底：撞约束后重新查重，把并发对手刚建的那条
    交回调用方复用。重查仍为空（对手已删行）时重试一次 INSERT。

    本地文件先用 find_by_source 做一次规范路径查重：同一文件的大小写/8.3
    短路径写法不同不会撞 UNIQUE(source)，必须先归一到同一任务。
    """
    existing = find_by_source(source)
    if existing:
        return existing["id"], False
    for _ in range(attempts):
        vid = new_id()
        ts = now()
        try:
            with conn() as c:
                c.execute(
                    "INSERT INTO videos(id,source,platform,status,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (vid, source, platform, "pending", ts, ts),
                )
            return vid, True
        except sqlite3.IntegrityError:
            row = find_by_source(source)
            if row:
                return row["id"], False
    raise sqlite3.IntegrityError("videos.source 唯一约束冲突，且重新查重仍未找到已有任务")


def _local_path_identity(value):
    """本地文件 source 的身份键：realpath + normcase；非本地路径返回 None。

    Windows 下同一文件可能以大小写不同、8.3 短路径或含 ``..`` 的写法出现，
    只比较字符串会让同一文件建出多个任务。realpath 负责消解短路径/符号链接，
    normcase 统一盘符与大小写。
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or text.startswith(("http://", "https://", "local://")):
        return None
    try:
        if not os.path.isabs(text):
            return None
        return os.path.normcase(os.path.realpath(text))
    except (OSError, ValueError):
        return None


def find_by_source(source):
    """T1：按 source 查已有任务，返回最新一条 dict 或 None。

    先做精确匹配（链接与历史数据保持原语义）；未命中且输入像本地文件路径时，
    再按 realpath + normcase 归一比较，避免同一文件换一种写法被当成新任务。
    """
    with conn() as c:
        row = c.execute(
            "SELECT * FROM videos WHERE source=? ORDER BY created_at DESC LIMIT 1", (source,)
        ).fetchone()
        if row:
            return dict(row)
        identity = _local_path_identity(source)
        if identity is None:
            return None
        rows = c.execute(
            "SELECT * FROM videos WHERE source NOT LIKE 'http://%' "
            "AND source NOT LIKE 'https://%' AND source NOT LIKE 'local://%' "
            "ORDER BY created_at DESC").fetchall()
        for candidate in rows:
            if _local_path_identity(candidate["source"]) == identity:
                return dict(candidate)
    return None


def rebuild_video(vid, platform, workdir=None):
    """T1：强制重建——复用同一 vid（保持 source 唯一），清空旧结果与产物记录，重置为 pending。
    状态检查与重置在同一条 UPDATE 里完成：任务运行中/暂停时命中 0 行，返回 None，
    避免把正在执行的任务改写成 pending 并清空结果。

    清空旧结果前先按 result_backups/result_epoch 语义整包备份（含旧总结，
    以及 title/description/duration 等会被本次重建重置的视频元数据）：
    新一轮失败时 worker 或创建失败收尾会回滚出重建前内容，不再把旧总结
    无备份地永久删除；轮次同时前进，旧轮次的迟到总结写入仍会被栅栏挡住。
    """
    ts = now()
    with conn() as c:
        c.execute("BEGIN IMMEDIATE")
        v = c.execute("SELECT * FROM videos WHERE id=?", (vid,)).fetchone()
        if not v:
            return None
        video_meta = _video_meta_snapshot(v)
        epoch = int(v["result_epoch"] or 0) + 1
        cur = c.execute(
            "UPDATE videos SET platform=?, status='pending', stage='排队中', progress=0, "
            "error=NULL, video_path=NULL, duration=0, title=NULL, description=NULL, "
            "asr_enabled=NULL, ocr_enabled=NULL, vision_enabled=NULL, "
            "diarization_enabled=NULL, options_customized=0, "
            "asr_backend_override=NULL, skip_download=0, backend=NULL, force=0, "
            "stage_timings='{}', ocr_status='pending', ocr_error=NULL, "
            "vision_status='pending', vision_error=NULL, "
            "result_epoch=?, result_complete=0, "
            "started_at=NULL, finished_at=NULL, updated_at=? WHERE id=? AND status NOT IN (?,?,?,?)",
            (platform, epoch, ts, vid, *BUSY_STATUSES),
        )
        if cur.rowcount == 0:
            return None
        payload = {}
        for t in ALL_RESULT_TABLES:
            payload[t] = [dict(r) for r in c.execute(
                f"SELECT * FROM {t} WHERE video_id=?", (vid,)).fetchall()]
        # 保留键随 payload 落库：回滚时用它恢复 title/description/duration 等元数据。
        # 即使本轮没有任何结果行（零结果任务）也要写快照——重建会先把这些元数据
        # 重置，创建/处理失败时没有快照就再也恢复不回来。
        payload[VIDEO_META_SNAPSHOT_KEY] = video_meta
        c.execute(
            "INSERT INTO result_backups(video_id,payload,epoch,complete,created_at) "
            "VALUES(?,?,?,?,?) ON CONFLICT(video_id) DO UPDATE SET "
            "payload=excluded.payload,epoch=excluded.epoch,"
            "complete=excluded.complete,created_at=excluded.created_at",
            (vid, json.dumps(payload, ensure_ascii=False, default=str),
             epoch, int(v["result_complete"] or 0), now()))
        for tbl in ALL_RESULT_TABLES:
            c.execute(f"DELETE FROM {tbl} WHERE video_id=?", (vid,))
    # 重建已开启新轮次：旧轮次的总结锁登记必须失效，避免新总结被旧调用阻塞
    _forget_summary_lock(vid)
    # 清理旧产物文件，避免抖音 part 文件/旧音频在重建时被误用
    if workdir and os.path.isdir(workdir):
        for name in os.listdir(workdir):
            if name.startswith("part") and name.endswith(".mp4"):
                try:
                    os.remove(os.path.join(workdir, name))
                except OSError:
                    pass
    return vid


def update(vid, _force_status=False, **fields):
    """更新任务字段。

    暂停保护：任务已处于 paused 时，任何普通状态写（pending/downloading/
    processing/done/failed/awaiting_confirm 等）都不会覆盖 paused——解除暂停
    只能由 control.resume 用 db.transition 条件更新显式完成。
    _force_status=True 是内部显式逃生口（重跑准备失败时恢复原状态）。
    用单条 CASE 更新保证判断与写入原子，避免暂停线程与 worker 线程的竞态窗口。
    SET 子句按赋值列表拼接：只传 status 也不会出现悬空逗号。
    """
    if not fields:
        return
    # 直接写任务级四项开关即视为主动定制；只有重新处理会走这条路径。
    # 旧库迁移留下的非空值不会经过这里，options_customized 仍为 0。
    if "options_customized" not in fields and any(key in fields for key in OPTION_KEYS):
        fields["options_customized"] = 1
    # 错误文本可能回显已配置密钥或上游返回的 Authorization：落库前统一遮蔽。
    for key in ("error", "ocr_error", "vision_error"):
        if isinstance(fields.get(key), str) and fields[key]:
            fields[key] = text_sanitize.redact_text(fields[key])
    fields["updated_at"] = now()
    requested_status = fields.get("status")
    protected = not _force_status and "status" in fields
    status = fields.pop("status") if protected else None
    # 被暂停保护挡下的 done 不能顺带改写终态字段：状态仍停在 paused 时，
    # stage/progress/finished_at 必须保持暂停前的值（pipeline 已按让出处理）。
    guarded = {"stage", "progress", "finished_at"} if protected and requested_status == "done" else ()
    assignments, params = [], []
    for key, value in fields.items():
        if key in guarded:
            assignments.append(f"{key}=CASE WHEN status='paused' THEN {key} ELSE ? END")
        else:
            assignments.append(f"{key}=?")
        params.append(value)
    # 结果完整性随 done 一起落库：pipeline 真正走完（状态确实变成 done）时，
    # 当前轮次的结果才算完整。done 后提交备份失败时，这个标记让下一次重处理
    # 丢弃残留备份而不是拿更旧内容回滚。暂停保护同样生效：状态没变成 done
    # 就不把轮次标成完整。
    if requested_status == "done":
        assignments.append(
            "result_complete=CASE WHEN status='paused' THEN COALESCE(result_complete,0) ELSE 1 END"
            if protected else "result_complete=1")
    if protected:
        assignments.append("status=CASE WHEN status='paused' THEN status ELSE ? END")
        params.append(status)
    with conn() as c:
        c.execute(f"UPDATE videos SET {', '.join(assignments)} WHERE id=?",
                  (*params, vid))


def transition(vid, from_statuses, **fields):
    """原子状态迁移：仅当当前状态属于 from_statuses 时写入 fields，返回是否命中。

    检查与切换在同一条条件 UPDATE 内完成，并发重复请求只有一个能命中；
    调用方据此决定是否入队，避免同一任务被重复提交或重复重建。
    """
    target = fields.get("status")
    allowed = tuple(from_statuses)
    if not target or not allowed:
        return False
    for key in ("error", "ocr_error", "vision_error"):
        if isinstance(fields.get(key), str) and fields[key]:
            fields[key] = text_sanitize.redact_text(fields[key])
    fields["updated_at"] = now()
    assignments = [f"{k}=?" for k in fields if k != "status"]
    params = [v for k, v in fields.items() if k != "status"]
    assignments.append("status=?")
    params.append(target)
    params.append(vid)
    params.extend(allowed)
    sql = (f"UPDATE videos SET {', '.join(assignments)} WHERE id=? "
           f"AND status IN ({', '.join('?' for _ in allowed)})")
    with conn() as c:
        return c.execute(sql, params).rowcount == 1


def get(vid):
    with conn() as c:
        row = c.execute("SELECT * FROM videos WHERE id=?", (vid,)).fetchone()
    return dict(row) if row else None


def result_epoch(vid):
    """当前结果轮次；任务已删除返回 None。

    重处理/重建/回滚都会推进它，调用方据此判断“这次结果是否还是当前轮次的”。
    """
    row = get(vid)
    return None if not row else int(row.get("result_epoch") or 0)


def parse_stage_timings(value):
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def list_videos(limit=50):
    """任务列表：默认 50 条保持旧调用契约，显式传更大值即可分页/全量读取。"""
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 50
    limit = max(0, limit)
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM videos ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["tags"] = json.loads(d.get("tags") or "[]")
        except Exception:
            d["tags"] = []
        d["stage_timings"] = parse_stage_timings(d.get("stage_timings"))
        out.append(d)
    return out


def list_completed_videos(limit=500):
    """已完成任务（供磁盘清理统计/批量删除产物使用）。"""
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 500
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM videos WHERE status='done' ORDER BY created_at DESC LIMIT ?",
            (max(0, limit),)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["tags"] = json.loads(d.get("tags") or "[]")
        except Exception:
            d["tags"] = []
        d["stage_timings"] = parse_stage_timings(d.get("stage_timings"))
        out.append(d)
    return out


def clear_results(vid):
    """清空本轮内容结果。总结与用户元数据（手动说话人姓名）不在此清理范围。"""
    with conn() as c:
        for t in RESULT_TABLES:
            c.execute(f"DELETE FROM {t} WHERE video_id=?", (vid,))


def _forget_summary_lock(vid):
    """任务进入新轮次/被删除时丢弃进程内总结锁登记。

    只移除登记，不替持有者释放锁：在途总结继续持有旧锁对象直到自己结束，
    但它已属于被作废的轮次；新一轮请求拿到的是全新锁，不会被旧调用阻塞。
    延迟导入避免 db ←→ llm_summary 的模块级循环依赖。
    """
    try:
        import llm_summary
        forget = getattr(llm_summary, "forget_lock", None)
        if callable(forget):
            forget(vid)
    except Exception:
        pass


# ------------------------------------------------------------------ 结果备份（重跑不丢数据）


def backup_results(vid):
    """重跑前把旧结果整包存为 JSON 快照；随后清空主表。返回是否有旧数据。

    用户元数据（speaker_aliases）不参与快照与清空：手动姓名不随重跑丢失，
    失败回滚也不会把别名回退到旧快照。

    每次调用都开启一个新的结果轮次：result_epoch 递增、result_complete 清 0，
    快照记录本轮 epoch 与被快照内容自身的完整性，供回滚判断归属。

    整个快照（读取各结果表 → 写备份 → 清空主表）在同一个写事务里完成：
    四张结果表必须来自同一时刻，并发写入既不能插入到快照中间，也不能让
    快照读到一半新一半旧的内容。

    任务已删除时直接返回 False：不读结果、不写备份，避免生成孤儿备份行；
    备份 UPSERT 仍带 EXISTS，兜住“检查后、写入前被删除”的窗口。
    """
    with conn() as c:
        c.execute("BEGIN IMMEDIATE")
        v = c.execute("SELECT COALESCE(result_epoch,0) epoch, "
                      "COALESCE(result_complete,0) complete FROM videos WHERE id=?",
                      (vid,)).fetchone()
        if not v:
            has = False
        else:
            epoch = int(v["epoch"]) + 1
            payload = {}
            has = False
            for t in ALL_RESULT_TABLES:
                rows = [dict(r) for r in c.execute(f"SELECT * FROM {t} WHERE video_id=?", (vid,)).fetchall()]
                payload[t] = rows
                if rows:
                    has = True
            backed_up = True
            if has:
                cur = c.execute("INSERT INTO result_backups(video_id,payload,epoch,complete,created_at) "
                                "SELECT ?,?,?,?,? WHERE EXISTS(SELECT 1 FROM videos WHERE id=?) "
                                "ON CONFLICT(video_id) DO UPDATE SET payload=excluded.payload,"
                                "epoch=excluded.epoch,complete=excluded.complete,"
                                "created_at=excluded.created_at",
                                (vid, json.dumps(payload, ensure_ascii=False, default=str),
                                 epoch, int(v["complete"]), now(), vid))
                if cur.rowcount == 0:       # 校验后任务被删除：不报告已备份
                    has = False
                    backed_up = False
            if backed_up:
                # 新一轮开始：轮次身份前进，旧轮次的迟到写入与旧备份归属都不再匹配
                c.execute("UPDATE videos SET result_epoch=?, result_complete=0 WHERE id=?",
                          (epoch, vid))
                # 清空主表（含 summaries，避免旧总结配新转写）
                for t in ALL_RESULT_TABLES:
                    c.execute(f"DELETE FROM {t} WHERE video_id=?", (vid,))
    # 事务已提交：本轮开始（或任务已删）后，旧轮次的总结锁登记必须失效。
    _forget_summary_lock(vid)
    return has


def commit_staging(vid, epoch):
    """重跑成功：只丢弃本轮备份。

    必须传入本轮开始时的 result_epoch，按归属删除，绝不删掉下一次
    重处理刚写入的新备份。
    """
    with conn() as c:
        c.execute("DELETE FROM result_backups WHERE video_id=? AND epoch=?",
                  (vid, int(epoch)))


def has_staging(vid):
    with conn() as c:
        return c.execute("SELECT 1 FROM result_backups WHERE video_id=?", (vid,)).fetchone() is not None


def rollback_staging(vid):
    """重跑失败：清掉半成品，恢复备份快照。

    归属判断（不靠时间戳）：
    - 当前轮次结果已完整（done 后提交备份失败的残留备份）：备份属于更旧内容，
      直接丢弃，绝不覆盖当前完整结果，返回 False；
    - 备份 epoch 与当前轮次不符：备份属于其它轮次，同样丢弃，返回 False；
    - 只有当前轮次确实未完成时才恢复快照，返回 True。

    旧版备份快照可能含 speaker_aliases：回滚时跳过用户元数据，
    避免把重跑期间用户手动改过的姓名回退成旧值。

    payload 里的 VIDEO_META_SNAPSHOT_KEY 是重建前的视频元数据快照（title/
    description/duration 等）：只 UPDATE videos 对应列，不参与结果表遍历。

    先 BEGIN IMMEDIATE 拿写锁再校验任务是否存在：视频已删除时不读取快照、
    不重建任何结果行，只清掉可能残留的孤儿备份并返回 False。
    """
    with conn() as c:
        c.execute("BEGIN IMMEDIATE")
        v = c.execute("SELECT COALESCE(result_epoch,0) epoch, "
                      "COALESCE(result_complete,0) complete FROM videos WHERE id=?",
                      (vid,)).fetchone()
        if not v:
            c.execute("DELETE FROM result_backups WHERE video_id=?", (vid,))
            return False
        row = c.execute("SELECT payload, epoch, complete FROM result_backups "
                        "WHERE video_id=?", (vid,)).fetchone()
        if not row:
            return False
        if v["complete"] or (row["epoch"] is not None
                             and int(row["epoch"]) != int(v["epoch"])):
            c.execute("DELETE FROM result_backups WHERE video_id=?", (vid,))
            return False
        payload = json.loads(row["payload"])
        for t in ALL_RESULT_TABLES:
            c.execute(f"DELETE FROM {t} WHERE video_id=?", (vid,))
        for t, rows in payload.items():
            # 保留键不是结果表：元数据单独 UPDATE，绝不拼进 INSERT TABLE 语句
            if t == VIDEO_META_SNAPSHOT_KEY or not rows or t in USER_METADATA_TABLES:
                continue
            cols = list(rows[0].keys())
            sql = f"INSERT INTO {t}({','.join(cols)}) VALUES({','.join('?' for _ in cols)})"
            c.executemany(sql, [[r.get(col) for col in cols] for r in rows])
        meta = payload.get(VIDEO_META_SNAPSHOT_KEY)
        if isinstance(meta, dict):
            fields = [key for key in VIDEO_META_SNAPSHOT_FIELDS if key in meta]
            if fields:
                c.execute(
                    f"UPDATE videos SET {', '.join(f'{key}=?' for key in fields)} "
                    "WHERE id=?", [*(meta[key] for key in fields), vid])
        # 快照可能拍在自动总结运行中：恢复出来的 running 行必须像服务重启恢复
        # 那样落成可重试终态，否则前端会永久显示“生成中”。
        _settle_running_summaries(c, [vid], SUMMARY_ROLLBACK_ERROR)
        # 恢复旧快照同样是一次结果归属变更：轮次递增，作废被中断轮次的迟到写入；
        # 完整性回到快照内容自身的状态
        c.execute("UPDATE videos SET result_epoch=?, result_complete=? WHERE id=?",
                  (int(v["epoch"]) + 1, int(row["complete"] or 0), vid))
        c.execute("DELETE FROM result_backups WHERE video_id=?", (vid,))
    # 回滚同样推进轮次：被中断轮次的总结锁登记作废
    _forget_summary_lock(vid)
    return True


def append_segment(vid, seg, idx, speaker=None, source_kind=None,
                   source_ref=None, source_label=None, display_order=None):
    """流式转写：单段落库，立即可被其他连接读到。

    存在性校验与插入合并在同一条 INSERT...SELECT...WHERE EXISTS 里：
    任务已删除时直接落 0 行，worker 迟到写入不会留下孤儿分段。

    实况/动图转写由 seg 携带 source_kind/source_ref/source_label/display_order
    （也可用同名参数显式传入）；主视频字幕四列为空。start/end 原样落库，
    调用方必须传附属视频片段内的真实时间，这里不做任何时间换算。
    """
    def source_field(key, override):
        return override if override is not None else seg.get(key)

    with conn() as c:
        c.execute(
            "INSERT INTO segments(video_id,idx,start,end,text,speaker,"
            "source_kind,source_ref,source_label,display_order) "
            "SELECT ?,?,?,?,?,?,?,?,?,? WHERE EXISTS(SELECT 1 FROM videos WHERE id=?)",
            (vid, idx, seg["start"], seg["end"], seg["text"], speaker,
             source_field("source_kind", source_kind),
             source_field("source_ref", source_ref),
             source_field("source_label", source_label),
             source_field("display_order", display_order), vid))


def update_speakers(vid, rows):
    """说话人分离完成后按 idx 回填，不改动已推送的文本与时间轴。"""
    with conn() as c:
        c.executemany("UPDATE segments SET speaker=? WHERE video_id=? AND idx=?",
                      [(r.get("speaker"), vid, i) for i, r in enumerate(rows)])


def speaker_id(value):
    """说话人编号统一按字符串归一：ASR 给整数、HTTP 路径给字符串，都落到同一键。"""
    return "" if value is None else str(value)


def speaker_signature(rows, speaker):
    """某说话人当前分组签名：段号 + 时间轴，用于判断重跑后是不是同一批分组。"""
    key = speaker_id(speaker)
    selected = [{"idx": r.get("idx"), "start": round(float(r.get("start") or 0), 2),
                 "end": round(float(r.get("end") or 0), 2)}
                for r in rows if speaker_id(r.get("speaker")) == key]
    payload = json.dumps(selected, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def save_speaker_alias(vid, speaker, name, evidence_idx=None, source="auto",
                       signature="", confirmed=True):
    """保存说话人别名。

    manual 是用户输入，auto 永远不得覆盖它——即使该 manual 别名当前 confirmed=0
    （分组失配后姓名被隐藏，但归属仍属于用户）。

    任务已删除时 INSERT...SELECT...WHERE EXISTS 落 0 行，不留下孤儿别名。
    """
    with conn() as c:
        c.execute(
            "INSERT INTO speaker_aliases(video_id,speaker,name,evidence_idx,source,signature,confirmed) "
            "SELECT ?,?,?,?,?,?,? WHERE EXISTS(SELECT 1 FROM videos WHERE id=?) "
            "ON CONFLICT(video_id,speaker) DO UPDATE SET "
            "name=excluded.name,evidence_idx=excluded.evidence_idx,source=excluded.source,"
            "signature=excluded.signature,confirmed=excluded.confirmed "
            "WHERE speaker_aliases.source<>'manual' OR excluded.source='manual'",
            (vid, speaker_id(speaker), name, evidence_idx, source, signature, int(confirmed), vid))


def get_speaker_aliases(vid):
    with conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM speaker_aliases WHERE video_id=?", (vid,))]
    for row in rows:
        row["speaker"] = speaker_id(row.get("speaker"))
    return rows


def get_speakers(vid):
    with conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT idx,start,end,speaker FROM segments WHERE video_id=? AND speaker IS NOT NULL "
            "ORDER BY idx", (vid,))]
        aliases = {speaker_id(r["speaker"]): dict(r) for r in c.execute(
            "SELECT * FROM speaker_aliases WHERE video_id=?", (vid,))}
    for row in rows:
        row["speaker"] = speaker_id(row.get("speaker"))
    ids = sorted({r["speaker"] for r in rows},
                 key=lambda value: (int(value) if str(value).isdigit() else 9999, str(value)))
    numerals = "一二三四五六七八九"
    out = []
    for index, speaker in enumerate(ids):
        alias = aliases.get(speaker)
        signature = speaker_signature(rows, speaker)
        confirmed = bool(alias and alias.get("confirmed") and alias.get("signature") == signature)
        name = alias.get("name", "") if confirmed else ""
        fallback = "说话人" + (numerals[index] if index < len(numerals) else str(index + 1))
        out.append({"id": speaker, "name": name, "label": name or fallback,
                    "confirmed": confirmed, "evidence_idx": alias.get("evidence_idx") if alias else None,
                    "source": alias.get("source") if alias else ""})
    return out


def restore_manual_speakers(vid, aliases):
    """重跑后恢复手动姓名：签名一致才确认。

    签名失配时保留别名里的原签名（不覆写为当前签名），姓名先隐藏；
    分组恢复成同一批后再次恢复即可重新确认，用户输入不会因一次重跑被永久抹掉。
    """
    with conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT idx,start,end,speaker FROM segments WHERE video_id=?", (vid,))]
    for row in rows:
        row["speaker"] = speaker_id(row.get("speaker"))
    present = {row["speaker"] for row in rows if row["speaker"]}
    for alias in aliases:
        if alias.get("source") != "manual":
            continue
        speaker = speaker_id(alias["speaker"])
        current = speaker_signature(rows, speaker)
        stored = alias.get("signature") or ""
        if stored:
            confirmed = current == stored
        elif speaker in present:
            # 旧库别名没有签名：以当前真实分组为基线，保住用户手动填写的姓名
            stored, confirmed = current, True
        else:
            # 说话人本轮尚未出现：空分组不是有效基线，保留空签名，
            # 等真实分组回来后仍可按上面的分支重新确认。
            stored, confirmed = "", False
        save_speaker_alias(vid, speaker, alias["name"], alias.get("evidence_idx"),
                           "manual", stored, confirmed)


def segments_since(vid, idx=0, limit=1000):
    """断线重连补发：取 idx 及之后的段（含该 idx，按时间轴顺序）；调用方传最后一段 idx+1。"""
    with conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT idx,start,end,text,speaker,source_kind,source_ref,"
            "source_label,display_order FROM segments "
            "WHERE video_id=? AND idx>=? ORDER BY idx LIMIT ?", (vid, idx, limit))]


def segment_texts(vid):
    """只取 (idx, text)：供翻译缓存指纹等轻量读取，不加载 OCR/视觉/清单。"""
    with conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT idx,text FROM segments WHERE video_id=? ORDER BY idx", (vid,))]


def save_ocr(vid, blocks):
    """写入画面文字；任务已删除时逐行 EXISTS 校验失败，不产生孤儿行。"""
    with conn() as c:
        c.executemany(
            "INSERT INTO ocr_blocks(video_id,start,end,text,score,"
            "source_kind,source_ref,source_label,display_order) "
            "SELECT ?,?,?,?,?,?,?,?,? WHERE EXISTS(SELECT 1 FROM videos WHERE id=?)",
            [(vid, b["start"], b["end"], b["text"], b.get("score"),
              b.get("source_kind"), b.get("source_ref"), b.get("source_label"),
              b.get("display_order"), vid) for b in blocks],
        )


def save_visual(vid, blocks):
    """写入画面语义；任务已删除时逐行 EXISTS 校验失败，不产生孤儿行。"""
    with conn() as c:
        c.executemany(
            "INSERT INTO visual_blocks(video_id,start,end,text,verbatim,frame,model,"
            "source_kind,source_ref,source_label,display_order) "
            "SELECT ?,?,?,?,?,?,?,?,?,?,? WHERE EXISTS(SELECT 1 FROM videos WHERE id=?)",
            [(vid, b["start"], b["end"], b["text"], b.get("verbatim", ""),
              b.get("frame", ""), b.get("model", ""), b.get("source_kind"),
              b.get("source_ref"), b.get("source_label"), b.get("display_order"), vid)
             for b in blocks],
        )


def save_entities(vid, ents):
    """写入实体；任务已删除时逐行 EXISTS 校验失败，不产生孤儿行。"""
    with conn() as c:
        c.executemany(
            "INSERT INTO entities(video_id,type,value,start,meta) "
            "SELECT ?,?,?,?,? WHERE EXISTS(SELECT 1 FROM videos WHERE id=?)",
            [(vid, e["type"], e["value"], e.get("start"), json.dumps(e.get("meta", {}), ensure_ascii=False), vid) for e in ents],
        )


def _text_sources(c, vid):
    """三个文本通道；回顾旧 tools 迁移时用于补齐真实时间点，时间线也复用。"""
    segs = [dict(r) for r in c.execute(
        "SELECT idx,start,end,text,speaker,source_kind,source_ref,"
        "source_label,display_order FROM segments WHERE video_id=? ORDER BY idx", (vid,))]
    ocrs = [dict(r) for r in c.execute(
        "SELECT start,end,text,score,source_kind,source_ref,source_label,display_order "
        "FROM ocr_blocks WHERE video_id=? "
        "ORDER BY COALESCE(display_order,0), start, id", (vid,))]
    visual = [dict(r) for r in c.execute(
        "SELECT start,end,text,verbatim,frame,model,source_kind,source_ref,"
        "source_label,display_order FROM visual_blocks WHERE video_id=? "
        "ORDER BY COALESCE(display_order,0), start, id", (vid,))]
    return segs, ocrs, visual


_SHORT_ASCII_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9+#._-]{0,2}")


def _text_mentions_name(text, name, key):
    """原文是否出现实体名；短 ASCII 名必须独立成词，不能命中更长单词内部。"""
    raw = str(name or "").strip()
    if _SHORT_ASCII_NAME_RE.fullmatch(raw):
        token = r"(?<![A-Za-z0-9])" + re.escape(raw) + r"(?![A-Za-z0-9])"
        return bool(re.search(token, text, re.I))
    return bool(key) and key in entity_merge.canonical_name(text)


def _make_entity_lookup(segs, ocrs, visual):
    """旧 tools-only 名字首次出现的时间点与原文短句。"""

    def lookup(name):
        key = entity_merge.canonical_name(name)
        if not key:
            return {}
        best = None
        # 三个通道都要看完：通道顺序不是时间顺序，必须取真正最早的 start。
        for items in (segs, ocrs, visual):
            for item in items:
                text = str(item.get("text") or "")
                if not text or not _text_mentions_name(text, name, key):
                    continue
                try:
                    t = float(item.get("start") or 0)
                except (TypeError, ValueError):
                    t = 0.0
                if best is None or t < best["t"]:
                    best = {"t": t, "evidence": text[:80]}
        return best or {}

    return lookup


def _video_content_meta(c, vid):
    row = c.execute(
        "SELECT description,content_kind,manifest_path,video_path,cover_path,workdir "
        "FROM videos WHERE id=?", (vid,)).fetchone()
    if not row:
        return {}
    kind = row["content_kind"]
    return {"description": row["description"] or "",
            "content_kind": kind, "manifest_path": row["manifest_path"],
            "main_video_path": (None if kind == "image" else row["video_path"]),
            "workdir": row["workdir"]}


def _manifest_workdir(raw_path, fallback=""):
    """把 manifest_path（文件或目录）解析成 content_assets.load_manifest 的工作目录。"""
    text = str(raw_path or "").strip()
    candidates = []
    if text:
        candidates.append(text)
        if not os.path.isabs(text):
            if fallback:
                candidates.append(os.path.join(fallback, text))
            candidates.append(os.path.join(runtime_paths.DATA_DIR, text))
            candidates.append(os.path.join(runtime_paths.PROGRAM_DIR, text))
    if fallback:
        candidates.append(fallback)
    for path in candidates:
        if path and os.path.isdir(path):
            return os.path.abspath(path)
        if path and os.path.isfile(path):
            return os.path.dirname(os.path.abspath(path))
    return ""


# 清单里不属于 content_assets 归一化白名单、但素材 API 与播放需要的动态字段。
_MOTION_MANIFEST_FIELDS = ("motion", "motion_frames", "has_audio", "duration",
                           "live_video_url", "live_video_path", "content_type")


def _safe_relative_asset_path(value, workdir=""):
    """任务目录内相对路径；目录外绝对路径、越界与空值一律拒绝。

    给的绝对路径若确实落在 workdir 内，转换成相对路径而不是直接丢弃，
    避免不同抓取实现混用绝对/相对写法时丢失动态资源。
    """
    text = str(value or "").strip().replace("\\", "/")
    if not text or "\x00" in text:
        return ""
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        if not workdir:
            return ""
        try:
            root = os.path.realpath(os.path.abspath(workdir))
            target = os.path.realpath(text)
            if os.path.normcase(os.path.commonpath([root, target])) != os.path.normcase(root):
                return ""
            return os.path.relpath(target, root).replace("\\", "/")
        except (OSError, ValueError):
            return ""
    parts = []
    for part in text.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            return ""
        parts.append(part)
    return "/".join(parts)


def _raw_asset_relpath(raw, workdir):
    """把原始清单条目的 path 尽量规范成相对路径，用于和归一化条目对齐。"""
    text = str(raw.get("path") or "").strip()
    if not text:
        return ""
    if os.path.isabs(text) or re.match(r"^[A-Za-z]:", text):
        try:
            root = os.path.realpath(os.path.abspath(workdir))
            target = os.path.realpath(text)
            if os.path.normcase(os.path.commonpath([root, target])) == os.path.normcase(root):
                return os.path.relpath(target, root).replace("\\", "/")
        except (OSError, ValueError):
            return ""
        return ""
    return _safe_relative_asset_path(text)


def _manifest_raw_items(data):
    payload = data
    if isinstance(payload, dict):
        inner = payload.get("content_manifest")
        if isinstance(inner, dict):
            payload = inner
        items = payload.get("items")
        if items is None:
            items = payload.get("assets")
    elif isinstance(payload, (list, tuple)):
        items = payload
    else:
        items = []
    if not isinstance(items, (list, tuple)):
        return []
    return [item for item in items if isinstance(item, dict)]


def _merge_manifest_extras(raw, manifest, workdir):
    """把归一化会丢弃的动态字段（motion/实况视频等）按原始清单合并回来。

    content_assets 只保留固定素材字段；简介与实况资源属于素材附属信息，
    这里按 id → path → order 对齐后补回，绝不改写已有核心字段。
    """
    if not isinstance(manifest, dict):
        return manifest
    payload = raw
    if isinstance(payload, dict):
        inner = payload.get("content_manifest")
        if isinstance(inner, dict):
            payload = inner
        description = str(payload.get("description") or "").strip()
        if description and not str(manifest.get("description") or "").strip():
            manifest["description"] = description[:2000]
    raw_items = _manifest_raw_items(raw)
    if not raw_items:
        return manifest
    items = manifest.get("items") or []
    for item in items:
        if not isinstance(item, dict):
            continue
        rid = str(item.get("id") or "")
        path = str(item.get("path") or "")
        match = None
        if rid:
            match = next((raw_item for raw_item in raw_items
                          if str(raw_item.get("id") or "") == rid), None)
        if match is None and path:
            match = next((raw_item for raw_item in raw_items
                          if _raw_asset_relpath(raw_item, workdir) == path), None)
        if match is None and item.get("order") is not None:
            try:
                order = int(item.get("order"))
            except (TypeError, ValueError):
                order = None
            if order is not None:
                for raw_item in raw_items:
                    try:
                        raw_order = int(raw_item.get("order"))
                    except (TypeError, ValueError):
                        continue
                    if raw_order == order and str(raw_item.get("kind") or item.get("kind")) \
                            == str(item.get("kind")):
                        match = raw_item
                        break
        if match is None:
            continue
        for key in _MOTION_MANIFEST_FIELDS:
            value = match.get(key)
            if value is None or value == "" or value == [] or value is False:
                continue
            current = item.get(key)
            if current is not None and current != "" and current != []:
                continue                 # 已归一化的字段优先，原始清单只补缺失项
            if key != "content_type" and item.get("motion") == "still" \
                    and key in ("duration", "has_audio", "motion_frames",
                                "live_video_url", "live_video_path"):
                continue                 # 静态图片不能被原始清单附上动态元数据
            item[key] = value
    return manifest


def _load_manifest_for_video(meta):
    if not meta.get("manifest_path") and str(meta.get("content_kind") or "") not in (
            "image", "mixed"):
        return None
    workdir = _manifest_workdir(meta.get("manifest_path"), meta.get("workdir"))
    if not workdir:
        return None
    try:
        import content_assets
    except Exception:
        return None
    try:
        path = str(meta.get("manifest_path") or "").strip()
        resolved = path
        if path and not os.path.isabs(path):
            for base in (runtime_paths.DATA_DIR, runtime_paths.PROGRAM_DIR):
                candidate = os.path.join(base, path)
                if os.path.isfile(candidate):
                    resolved = candidate
                    break
        raw_file = ""
        if resolved and os.path.isfile(resolved):
            raw_file = resolved
        elif resolved and os.path.isdir(resolved):
            candidate = os.path.join(resolved, content_assets.MANIFEST_FILENAME)
            raw_file = candidate if os.path.isfile(candidate) else ""
        if not raw_file:
            candidate = os.path.join(workdir, content_assets.MANIFEST_FILENAME)
            raw_file = candidate if os.path.isfile(candidate) else ""
        if not raw_file:
            return content_assets.load_manifest(workdir)
        with open(raw_file, encoding="utf-8-sig") as file:
            raw = json.load(file)
        manifest = content_assets.normalize_manifest(raw, workdir=workdir)
        return _merge_manifest_extras(raw, manifest, workdir)
    except Exception:
        return None


MOTION_STATES = ("still", "animation", "live", "unknown")


def _asset_duration(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")) or number <= 0:
        return None
    return number


def _asset_motion_frames(value):
    """动图帧清单原样透出；数字帧数保留，其余不可信值置空。"""
    if isinstance(value, list):
        return [str(item) for item in value if isinstance(item, str) and item.strip()]
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        count = int(value)
        return count if count > 0 else None
    return None


def _asset_web_url(value):
    text = str(value or "").strip()
    return text if text.lower().startswith(("http://", "https://")) else ""


def _asset_motion(item, live_video_path):
    state = str(item.get("motion") or "").strip().lower()
    if state in MOTION_STATES:
        return state
    return "live" if live_video_path else "still"


def _asset_content_type(value):
    text = str(value or "").split(";")[0].strip().lower()
    return text if "/" in text else ""


def _motion_fields(item, vid, index, workdir=""):
    """图片素材的动态附属字段：kind 仍是 image，实况/动图只增加附属信息。"""
    live_path = _safe_relative_asset_path(item.get("live_video_path") or "", workdir)
    motion = _asset_motion(item, live_path)
    still = motion == "still"
    return {
        "content_type": _asset_content_type(item.get("content_type")),
        "motion": motion,
        "motion_frames": None if still else _asset_motion_frames(item.get("motion_frames")),
        "duration": None if still else _asset_duration(item.get("duration")),
        "has_audio": False if still else (
            item.get("has_audio") if isinstance(item.get("has_audio"), bool) else False),
        "live_video_url": _asset_web_url(item.get("live_video_url")),
        "live_video_path": live_path,
        "motion_url": (f"/api/videos/{vid}/assets/{index}/motion"
                       if motion in ("live", "animation") and live_path else ""),
    }


def _manifest_image_assets(manifest, vid, workdir=""):
    if not isinstance(manifest, dict):
        return [], {}
    images = [item for item in (manifest.get("items") or [])
              if isinstance(item, dict) and item.get("kind") == "image"]
    assets, by_ref, by_label, by_order, by_index = [], {}, {}, {}, {}
    for index, item in enumerate(images, 1):
        ref = str(item.get("id") or "")
        label = str(item.get("label") or f"图{index}")
        path = str(item.get("path") or "")
        name = os.path.basename(path.replace("\\", "/")) if path else label
        asset = {
            "index": index, "id": ref, "kind": "image", "label": label,
            "name": name, "caption": "", "path": path,
            "url": f"/api/videos/{vid}/assets/{index}",
            "source_ref": ref, "display_order": item.get("order"),
        }
        asset.update(_motion_fields(item, vid, index, workdir))
        assets.append(asset)
        if ref:
            by_ref[ref] = asset
        by_label[label] = asset
        if item.get("order") is not None:
            by_order[item.get("order")] = asset
        by_index[index] = asset
    return assets, {"ref": by_ref, "label": by_label,
                    "order": by_order, "index": by_index}


def _derived_image_assets(blocks, vid):
    """清单缺失时从已落库的图片块恢复最小素材表，保证旧结果仍可预览。"""
    assets, mapping, seen = [], {}, set()
    ordered = sorted(
        [b for b in blocks if (b.get("source_kind") or "").lower() == "image"],
        key=lambda b: (b.get("display_order") is None, b.get("display_order") or 0))
    for block in ordered:
        ref = str(block.get("source_ref") or "")
        label = str(block.get("source_label") or "")
        key = ref or label
        if not key or key in seen:
            continue
        seen.add(key)
        index = len(assets) + 1
        name = os.path.basename(ref.replace("\\", "/")) if ref else label
        asset = {"index": index, "id": ref, "kind": "image",
                 "label": label or f"图{index}", "name": name, "caption": "",
                 "path": ref if ref and not ref.startswith(("http://", "https://")) else "",
                 "url": f"/api/videos/{vid}/assets/{index}",
                 "source_ref": ref, "display_order": block.get("display_order"),
                 "content_type": "", "motion": "unknown", "motion_frames": None,
                 "duration": None, "has_audio": False, "live_video_url": "",
                 "live_video_path": "", "motion_url": ""}
        assets.append(asset)
        mapping[key] = asset
    return assets, mapping


def _decorate_image_blocks(blocks, assets, mapping):
    by_ref = mapping.get("ref") or {}
    by_label = mapping.get("label") or {}
    by_order = mapping.get("order") or {}
    by_index = mapping.get("index") or {}
    single = assets[0] if len(assets) == 1 else None
    for block in blocks:
        if (block.get("source_kind") or "").lower() != "image":
            continue
        ref = str(block.get("source_ref") or "")
        label = str(block.get("source_label") or "")
        asset = by_ref.get(ref) or by_label.get(label)
        if asset is None and block.get("display_order") is not None:
            asset = by_order.get(block.get("display_order"))
        if asset is None:
            # 旧素材块只带 图N 标签时按原位置 index 回映射：动态素材改名 动图N
            # 后 index/id 不变，图4 仍必须指向 id=image-4 的同一素材。
            match = re.fullmatch(r"\s*(?:动\s*)?图\s*(\d{1,3})\s*", label)
            if match:
                asset = by_index.get(int(match.group(1)))
        if asset is None:
            asset = single
        if asset is not None:
            for key in ("asset_index", "image_index"):
                block.setdefault(key, asset["index"])
            block.setdefault("asset_id", asset.get("id") or asset.get("source_ref"))



def _asset_rows(ocrs, visual):
    """按素材来源聚合时间线引用：图片标签与展示顺序供总结/问答引用。"""
    out, seen = [], set()
    for item in list(ocrs or []) + list(visual or []):
        ref = item.get("source_ref")
        kind = item.get("source_kind") or ("video" if ref else None)
        label = item.get("source_label")
        if not kind:
            continue
        key = (kind, ref, label)
        if key in seen:
            continue
        seen.add(key)
        out.append({"kind": kind, "source_ref": ref, "source_label": label,
                    "display_order": item.get("display_order")})
    out.sort(key=lambda item: (item.get("display_order") is None,
                               item.get("display_order") or 0,
                               item.get("source_label") or ""))
    return out


def get_timeline(vid):
    llm_ents = []
    with conn() as c:
        meta = _video_content_meta(c, vid)
        segs, ocrs, visual = _text_sources(c, vid)
        ents = [dict(r) for r in c.execute("SELECT type,value,start,meta FROM entities WHERE video_id=? ORDER BY start", (vid,))]
        # 中间「实体」面板与右侧「关键实体」共用 summaries.entities 的 LLM 固定类别实体。
        # 旧版 tools 已在 init 迁移进 entities，读取路径不再保留兼容分支。
        row = c.execute("SELECT entities FROM summaries WHERE video_id=?", (vid,)).fetchone()
        if row and row["entities"]:
            try:
                parsed = json.loads(row["entities"])
                if isinstance(parsed, list):
                    llm_ents = [x for x in parsed if isinstance(x, dict)]
            except (TypeError, ValueError):
                pass
    for e in ents:
        try:
            e["meta"] = json.loads(e["meta"] or "{}")
        except Exception:
            e["meta"] = {}

    manifest = _load_manifest_for_video(meta)
    if not str(meta.get("description") or "").strip() and isinstance(manifest, dict):
        meta["description"] = str(manifest.get("description") or "")
    assets, mapping = _manifest_image_assets(
        manifest, vid, _manifest_workdir(meta.get("manifest_path"), meta.get("workdir")))
    if not assets:
        assets, mapping = _derived_image_assets(list(ocrs) + list(visual), vid)
    _decorate_image_blocks(ocrs, assets, mapping)
    _decorate_image_blocks(visual, assets, mapping)

    kind = meta.get("content_kind")
    if not kind and isinstance(manifest, dict):
        kind = manifest.get("kind")
    if not kind:
        image_rows = [b for b in list(ocrs) + list(visual)
                      if (b.get("source_kind") or "").lower() == "image"]
        kind = ("mixed" if image_rows and meta.get("main_video_path") else
                ("image" if image_rows else ("video" if meta.get("main_video_path") else "")))
    meta = {k: v for k, v in meta.items() if k != "workdir"}
    meta["content_kind"] = kind or meta.get("content_kind")
    if kind == "image":
        meta["main_video_path"] = None
    meta["manifest"] = {"kind": kind or "", "assets": assets,
                        "main_video_path": meta.get("main_video_path") or "",
                        "description": meta.get("description") or ""}

    llm_ents = entity_merge.merge_entities(llm_ents)
    return {"segments": segs, "ocr": ocrs, "visual": visual, "speakers": get_speakers(vid),
            "entities": ents, "llm_entities": llm_ents, "assets": assets, **meta}


# ------------------------------------------------------------------ 视频追问（Q&A）
def list_qa_messages(vid, limit=100):
    """返回某视频最新的 N 条追问记录，并按时间正序排列。

    追问上下文只需要最近几轮，页面刷新也要先看到最新问答；先按 id 倒序取
    最新 N 条，再在外层正序输出。citations/usage 自动解析为 JSON 结构。
    """
    try:
        limit = max(1, int(limit))
    except (TypeError, ValueError):
        limit = 100
    with conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT id,video_id,role,content,citations,usage,created_at FROM ("
            "SELECT id,video_id,role,content,citations,usage,created_at FROM qa_messages "
            "WHERE video_id=? ORDER BY id DESC LIMIT ?) ORDER BY id ASC", (vid, limit))]
    for row in rows:
        for key, fallback in (("citations", []), ("usage", {})):
            try:
                row[key] = json.loads(row[key]) if row[key] else fallback
            except (TypeError, ValueError):
                row[key] = fallback
    return rows


def append_qa_message(vid, role, content, citations=None, usage=None):
    """写入一条追问消息；任务已删除时落 0 行并返回 None，不产生孤儿记录。"""
    role = str(role or "").strip()
    content = str(content or "")
    if not role or not content:
        return None
    with conn() as c:
        cur = c.execute(
            "INSERT INTO qa_messages(video_id,role,content,citations,usage,created_at) "
            "SELECT ?,?,?,?,?,? WHERE EXISTS(SELECT 1 FROM videos WHERE id=?)",
            (vid, role, content, json.dumps(citations or [], ensure_ascii=False),
             json.dumps(usage or {}, ensure_ascii=False), now(), vid))
        return cur.lastrowid if cur.rowcount else None


def clear_qa_messages(vid):
    with conn() as c:
        return c.execute("DELETE FROM qa_messages WHERE video_id=?", (vid,)).rowcount


USAGE_KEYS = ("prompt_tokens", "completion_tokens", "total_tokens", "calls")


def _usage_counts(value):
    """把任意来源的 usage 收敛成非负整数；缺失的 total 用两项相加补齐。"""
    src = value if isinstance(value, dict) else {}
    out = {}
    for key in USAGE_KEYS:
        try:
            out[key] = max(0, int(src.get(key) or 0))
        except (TypeError, ValueError):
            out[key] = 0
    if not out["total_tokens"]:
        out["total_tokens"] = out["prompt_tokens"] + out["completion_tokens"]
    return out


def record_usage(video_id, kind, usage, model="", provider="", ok=True):
    """记录一次调用的真实用量；没有上游 usage 时按 0 落库，绝不估算。

    成功总结与成功问答已分别存进 summaries.scoring / qa_messages，不再写入账本，
    避免 usage_totals 重复计数。只有视觉理解、翻译、实体裁决以及失败的总结/问答
    尝试会在上游真实返回 usage 时写入。ASR 与联网搜索接口不返回 usage，
    调用方不得为它们记录估算值或占位 0 用量。任务已删除时不写孤儿行，返回 False。
    """
    kind = str(kind or "").strip()[:40]
    if not kind:
        return False
    counts = _usage_counts(usage)
    values = (video_id or None, kind, str(model or ""), str(provider or ""),
              counts["prompt_tokens"], counts["completion_tokens"],
              counts["total_tokens"], counts["calls"], 1 if ok else 0, now())
    with conn() as c:
        if video_id:
            cur = c.execute(
                "INSERT INTO usage_events(video_id,kind,model,provider,prompt_tokens,"
                "completion_tokens,total_tokens,calls,ok,created_at) "
                "SELECT ?,?,?,?,?,?,?,?,?,? WHERE EXISTS(SELECT 1 FROM videos WHERE id=?)",
                (*values, video_id))
            return cur.rowcount > 0
        c.execute(
            "INSERT INTO usage_events(video_id,kind,model,provider,prompt_tokens,"
            "completion_tokens,total_tokens,calls,ok,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            values)
        return True


def usage_totals():
    """全库 token 用量汇总。

    三个来源相加，互相不重叠：
    - summaries.scoring.usage：成功的总结调用；
    - qa_messages.usage：成功的视频问答调用；
    - usage_events：视觉理解、翻译、实体裁决，以及失败的总结/问答尝试。
      ASR 与联网搜索不返回 usage，不计入汇总，也不写入虚构的 0 用量。
    """
    total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
             "calls": 0, "tasks": 0}

    def add(usage):
        counts = _usage_counts(usage)
        for key in USAGE_KEYS:
            total[key] += counts[key]

    with conn() as c:
        summary_rows = [r["scoring"] for r in c.execute("SELECT scoring FROM summaries")]
        qa_rows = [r["usage"] for r in c.execute(
            "SELECT usage FROM qa_messages WHERE role='assistant'")]
        event_rows = [dict(r) for r in c.execute(
            "SELECT prompt_tokens,completion_tokens,total_tokens,calls FROM usage_events")]
    for raw in summary_rows:
        try:
            scoring = json.loads(raw or "{}")
        except (TypeError, ValueError):
            continue
        usage = scoring.get("usage") if isinstance(scoring, dict) else None
        if not isinstance(usage, dict):
            continue
        total["tasks"] += 1
        add(usage)
    for raw in qa_rows:
        try:
            usage = json.loads(raw or "{}")
        except (TypeError, ValueError):
            continue
        if isinstance(usage, dict):
            add(usage)
    for row in event_rows:
        add(row)
    return total


# ------------------------------------------------------------------ 设置
DEFAULT_SETTINGS = {
    "provider": "deepseek",
    "api_base": "https://api.deepseek.com/v1",
    "api_key": "",              # 空则读取环境变量 DEEPSEEK_API_KEY
    "model": "deepseek-v4-pro",
    "web_search": True,
    # 联网检索的官方 API 提供商与密钥；空值表示按环境变量/默认值推断
    "search_provider": "",
    "search_api_key": "",
    # ---- 商业桌面化与合规 ----
    # 总结模板：general=通用纪要 / study=学习笔记 / interview=访谈要点 / review=评测清单
    "summary_template": "general",
    # 用户补充的额外总结要求（512 字以内，参与输入指纹）
    "summary_custom_prompt": "",
    # 与已废止的 auto_summarize 区分：这里只控制新任务完成后是否自动总结，便于控制费用
    "auto_summarize_enabled": True,
    # 用户已阅读隐私政策 / 版权合规声明
    "privacy_accepted": False,
    "copyright_accepted": False,
    # 首次安装向导是否走完；老装机没有该键时按两项声明均已接受推断
    "setup_completed": False,
    # 上次打开的本地导入目录，便于下次直接定位
    "last_local_dir": "",
    # 下载画质与网络：B站 bit 及 yt-dlp（YouTube/X）共用画质上限；代理与浏览器 Cookie 默认关闭
    "download_quality": "720p",
    "download_proxy": "",
    "download_cookies_browser": "",
    # 画面文字优化开关（感知哈希去重 / 场景切换抽帧）
    "ocr_dedup_phash": False,
    "ocr_scene_detect": False,
    # 单任务 token 上限护栏：0=不限，>0 时在超预算后停止继续调用
    "token_budget_per_task": 0,
    "asr_enabled": True,
    "ocr_enabled": True,
    "vision_enabled": False,
    # 最近一次全局处理方式；四项开关才是执行依据，二者保存时保持同步
    "task_preset": "asr_ocr",
    "vision_provider": "qwen",
    "vision_api_base": "",
    "vision_model": "qwen3.8-omni-flash",
    "vision_api_key": "",
    "extension_token": "",
    "extension_origin": "",
    # 一次性配对码：生成后只返回给主面板一次，配对成功即删除，读设置接口永不回传
    "extension_pair_code": "",
    # 迁移时无法解密的旧密钥列表：原密文保留，前端据此要求用户重填
    "secret_reentry_required": [],
    # ---- 语音转文字（ASR）配置 ----
    "asr_backend": "local",     # local=本地 faster-whisper；doubao=豆包云 ASR（失败自动回退本地）
    # 本地转写设备：auto=先验证 GPU 可用再决定；cpu=强制 CPU；cuda=强制 GPU
    # （不可用时报明确错误，不悄悄回退）。仅影响本地 faster-whisper。
    "asr_device": "auto",
    "diarization_enabled": False,
    # 说话人 AI 自动命名：默认关闭；只有显式开启才会把字幕片段发给 LLM
    "speaker_auto_name_enabled": False,
    "asr_doubao_key": "",       # 豆包 API Key，加密存储（DPAPI）
    "asr_doubao_resource_id": "volc.seedasr.auc",
    "asr_doubao_boosting_id": "",   # 控制台热词表 ID（可选）
    "asr_doubao_correct_id": "",    # 控制台替换词表 ID（可选，用于纠正易错的专有名词）
    # 云端识别语言：空=官方默认（中英文及上海话、闽南语、四川话、陕西话、粤语）；
    # auto=自动识别；其余为官方 25 语种代码
    "asr_doubao_language": "",
    # 界面主题（深浅模式 / 强调色）：保存在本机仅供浏览器插件读取，使插件弹窗与主程序一致
    "ui_theme": "light",
    "ui_accent": "mint",
    # 字幕默认翻译语言（zh / en / ja / ko）：字幕语种与之不同时，在原文下方附加一行译文
    "translate_target_language": "zh",
    # 打开任务时是否默认显示译文 / 悬浮字幕；控制条上的按钮只对当次生效
    "translate_default_on": False,
    "subs_default_on": False,
    # 播放器悬浮字幕外观：字号 px / 背景不透明度 %（溢出处理固定为平滑滚动，无设置项）
    # 预览窗口与全屏各用一套字号：预览 12–28、全屏 12–48
    "subs_font_size": 15,
    "subs_font_size_fullscreen": 25,
    "subs_bg_opacity": 62,
    # 应用自动更新：开启后启动时检查 GitHub Releases 新版，空闲时自动下载并升级；
    # 默认关闭（ opt-in），避免未经同意自动安装。
    "auto_update_enabled": False,
}

# 已废止的设置键（开关行为固定进后台，老库迁移时清除，get_settings 不再返回）
RETIRED_SETTING_KEYS = ("asr_fallback", "asr_cloud_enabled", "auto_summarize", "max_search",
                        "subs_overflow")

# 需要加密存储的设置键（SecretBox / DPAPI）
SECRET_SETTINGS = {"api_key", "asr_doubao_key", "vision_api_key", "extension_token",
                   "extension_pair_code", "search_api_key"}


def _mask(value):
    if not value:
        return ""
    if len(value) <= 10:
        return "***"
    return value[:6] + "***" + value[-4:]


def get_settings():
    out = dict(DEFAULT_SETTINGS)
    with conn() as c:
        for r in c.execute("SELECT key,value FROM settings"):
            if r["key"] in RETIRED_SETTING_KEYS:
                continue
            try:
                val = json.loads(r["value"])
            except Exception:
                val = r["value"]
            out[r["key"]] = secretbox.unseal(val) if r["key"] in SECRET_SETTINGS else val
    # key 掩码（前端展示用，真实 key 只在服务端）
    masked = dict(out)
    if not isinstance(masked.get(SECRET_REENTRY_KEY), list):
        masked[SECRET_REENTRY_KEY] = []
    if masked.get("api_key"):
        masked["api_key_set"] = True
        masked["api_key"] = _mask(masked["api_key"])
    elif os.environ.get("DEEPSEEK_API_KEY"):
        masked["api_key_set"] = True
        masked["api_key"] = "环境变量 ***"
    else:
        masked["api_key_set"] = False
    # 豆包 ASR Key 掩码
    if masked.get("asr_doubao_key"):
        masked["asr_doubao_key_set"] = True
        masked["asr_doubao_key"] = _mask(masked["asr_doubao_key"])
    elif os.environ.get("DOUBAO_API_KEY"):
        masked["asr_doubao_key_set"] = True
        masked["asr_doubao_key"] = "环境变量 ***"
    else:
        masked["asr_doubao_key_set"] = False
    if masked.get("vision_api_key"):
        masked["vision_api_key_set"] = True
        masked["vision_api_key"] = _mask(masked["vision_api_key"])
    elif os.environ.get("VISION_API_KEY"):
        masked["vision_api_key_set"] = True
        masked["vision_api_key"] = "环境变量 ***"
    else:
        masked["vision_api_key_set"] = False
    # 官方搜索 API Key：与总结/ASR/画面语义密钥同样只回传掩码
    if masked.get("search_api_key"):
        masked["search_api_key_set"] = True
        masked["search_api_key"] = _mask(masked["search_api_key"])
    elif os.environ.get("DEEPSEEK_API_KEY"):
        masked["search_api_key_set"] = True
        masked["search_api_key"] = "环境变量 ***"
    else:
        masked["search_api_key_set"] = False
    if masked.get("extension_token"):
        masked["extension_token_set"] = True
        masked["extension_token"] = _mask(masked["extension_token"])
    else:
        masked["extension_token_set"] = False
    # 配对码只在生成时的那一次响应里出现，任何读取接口都不回传（含掩码与 _set 标记）
    masked.pop("extension_pair_code", None)
    return masked


def get_setting(key, default=None):
    if key in RETIRED_SETTING_KEYS:
        return default
    with conn() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if r is None:
        return DEFAULT_SETTINGS.get(key, default)
    try:
        val = json.loads(r["value"])
    except Exception:
        val = r["value"]
    return secretbox.unseal(val) if key in SECRET_SETTINGS else val


def has_setting(key):
    """设置项是否被用户显式保存过（步骤5：供 asr_config 判断是否回落到 config.json）。"""
    with conn() as c:
        return c.execute("SELECT 1 FROM settings WHERE key=?", (key,)).fetchone() is not None


def save_settings(values: dict):
    # 密钥只允许字符串：HTTP 层已校验，这里再兜底，防止直接调用方写入非 str 密文
    for k in SECRET_SETTINGS:
        if k in values and not isinstance(values[k], str):
            raise TypeError(f"设置项 {k} 必须是字符串")
    with conn() as c:
        reentry = _read_reentry_keys(c)
        cleared = False
        for k, v in values.items():
            if k not in DEFAULT_SETTINGS:
                continue
            val = secretbox.seal(v) if k in SECRET_SETTINGS else v
            c.execute("INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) "
                      "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                      (k, json.dumps(val, ensure_ascii=False), now()))
            if k in SECRET_SETTINGS and k in reentry:
                reentry.discard(k)
                cleared = True
        if cleared:
            _write_reentry_keys(c, reentry)


def clear_setting(key):
    """删除单个设置项（用于清除密钥，回退到环境变量/默认值）。"""
    with conn() as c:
        c.execute("DELETE FROM settings WHERE key=?", (key,))
        if key in SECRET_SETTINGS:
            reentry = _read_reentry_keys(c)
            if key in reentry:
                reentry.discard(key)
                _write_reentry_keys(c, reentry)


def secret_equal(expected, supplied) -> bool:
    """恒定时间比较两个秘密字符串。

    hmac.compare_digest 对 str 只支持 ASCII，非 ASCII 输入会抛 TypeError；
    这里退化为按 UTF-8 字节比较（同样恒定时间），非字符串则一律不相等。
    """
    if not isinstance(expected, str) or not isinstance(supplied, str):
        return False
    if not expected or not supplied:
        return False
    try:
        return hmac.compare_digest(expected, supplied)
    except TypeError:
        return hmac.compare_digest(expected.encode("utf-8", "surrogatepass"),
                                   supplied.encode("utf-8", "surrogatepass"))


def take_pair_code(candidate) -> bool:
    """一次性消费扩展配对码：命中就删除，同一个码只能成功一次。

    删除条件带上刚刚读到的存储值：并发请求里先到者删掉后，后到者的
    DELETE 命中 0 行并返回 False，调用方按 403 处理。
    """
    if not isinstance(candidate, str) or not candidate:
        return False
    with conn() as c:
        row = c.execute("SELECT value FROM settings WHERE key=?",
                        ("extension_pair_code",)).fetchone()
        if not row:
            return False
        stored_json = row["value"]
        try:
            stored = json.loads(stored_json)
        except (TypeError, ValueError):
            stored = stored_json
        expected = secretbox.unseal(stored) if isinstance(stored, str) else ""
        if not secret_equal(expected, candidate):
            return False
        cur = c.execute("DELETE FROM settings WHERE key=? AND value=?",
                        ("extension_pair_code", stored_json))
        return cur.rowcount == 1


# ------------------------------------------------------------------ 总结
# 进行中的总结尝试属于哪个结果轮次。start_summary 与写库在同一事务里把轮次钉住，
# 迟到写入据此判定归属：重处理/重建/回滚推进轮次后，旧尝试的写入一律作废。
# 只存进程内状态：跨重启的 running 总结由 recover_running_summaries 收口。
_summary_rounds = {}
_summary_rounds_lock = threading.Lock()


def _remember_summary_round(vid, epoch):
    with _summary_rounds_lock:
        _summary_rounds[vid] = int(epoch)


def _forget_summary_round(vid, epoch):
    """只清除这一次尝试登记的轮次，不误删后来者（同一 vid 的新一轮）的登记。"""
    with _summary_rounds_lock:
        if _summary_rounds.get(vid) == int(epoch):
            _summary_rounds.pop(vid, None)


def summary_attempt_epoch(vid):
    """本次总结尝试所属的结果轮次；没有登记时取当前轮次，任务已删除返回 None。"""
    with _summary_rounds_lock:
        if vid in _summary_rounds:
            return _summary_rounds[vid]
    return result_epoch(vid)


def start_summary(vid, started_at=None, expected_epoch=None):
    """持久化本轮开始时间；同一运行中的重复标记不重置计时。

    任务已删除时 INSERT...SELECT...WHERE EXISTS 落 0 行，RETURNING 无结果，
    返回 None 且不产生孤儿总结行。

    expected_epoch：调用方检查任务状态时看到的结果轮次。轮次在校验前已前进
    （任务刚开始重处理/重建）时同样落 0 行并返回 None，调用方按“旧轮次作废”
    处理，绝不把新一轮当成旧轮次来总结。

    同时把本次尝试钉在当前结果轮次上：轮次在写入事务里现读，避免与重处理交错。
    """
    with conn() as c:
        where = "EXISTS(SELECT 1 FROM videos WHERE id=?"
        params = [vid, started_at or now(), now(), vid]
        if expected_epoch is not None:
            where += " AND COALESCE(result_epoch,0)=?"
            params.append(int(expected_epoch))
        row = c.execute(
            "INSERT INTO summaries(video_id,status,error,started_at,created_at) "
            f"SELECT ?,'running','',?,? WHERE {where}) "
            "ON CONFLICT(video_id) DO UPDATE SET status='running',"
            "started_at=CASE WHEN summaries.status='running' "
            "AND COALESCE(summaries.started_at,'')<>'' THEN summaries.started_at "
            "ELSE excluded.started_at END "
            "RETURNING started_at",
            tuple(params)).fetchone()
        if not row:
            return None
        epoch_row = c.execute("SELECT COALESCE(result_epoch,0) epoch FROM videos WHERE id=?",
                              (vid,)).fetchone()
    _remember_summary_round(vid, epoch_row["epoch"] if epoch_row else 0)
    return row["started_at"]


def save_summary(vid, data: dict):
    """保存总结。第1批-2（H2）：
    - 补 error 字段落库，前端能显示真实失败原因；
    - 失败时不覆盖已有的成功总结，只把错误记到该行，避免用户丢掉上一次结果。
    - 写入路径都带 EXISTS 校验：任务已删除时不再产生孤儿总结行。

    轮次栅栏：data 带 epoch（本次尝试开始时登记的轮次）时，只有当前轮次仍是它
    才落库；否则这次写入是旧轮次的迟到结果，丢弃并返回 False，既不覆盖新结果，
    也不会把新轮次标成失败。不带 epoch 的调用（迁移期/启动恢复/直接播种）
    按当前轮次写入。
    返回是否真正写入。
    """
    pack = lambda k: json.dumps(data.get(k), ensure_ascii=False) if isinstance(data.get(k), (list, dict)) else (data.get(k) or "")
    status = data.get("status", "done")
    err = text_sanitize.redact_text(str(data.get("error") or ""))[:400]
    epoch = data.get("epoch")
    epoch = int(epoch) if epoch is not None else None
    try:
        with conn() as c:
            # 存在性 + 轮次归属合并进同一条条件语句，避免“先读后写”的竞态
            exists = "EXISTS(SELECT 1 FROM videos WHERE id=?"
            gate = [vid]
            if epoch is not None:
                exists += " AND COALESCE(result_epoch,0)=?"
                gate.append(epoch)
            exists += ")"
            # 失败保留旧成功总结：判断条件与更新合并进一条条件 UPDATE，
            # 避免“先读后写”之间任务被删除后仍写回孤儿行。
            if status == "failed":
                cur = c.execute(
                    f"UPDATE summaries SET status='done',error=? WHERE video_id=? "
                    f"AND status IN ('done','running') AND COALESCE(overview,'')<>'' "
                    f"AND {exists}",
                    (err, vid, *gate))
                if cur.rowcount == 1:
                    return True
            cols = ("video_id", "model", "provider", "overview", "highlights", "chapters",
                    "entities", "tools", "takeaways", "sources", "scoring", "raw", "status", "error",
                    "started_at", "created_at")
            vals = (vid, data.get("model", ""), data.get("provider", ""), data.get("overview", ""),
                    pack("highlights"), pack("chapters"), pack("entities"), pack("tools"),
                    pack("takeaways"), pack("sources"), pack("scoring"), pack("raw"),
                    status, err, data.get("started_at") or "", now())
            # UPSERT 而非 INSERT OR REPLACE：REPLACE 会先删旧行，导致无法再从同表读回旧 started_at
            updates = ", ".join(f"{col}=excluded.{col}" for col in cols
                                if col not in ("video_id", "started_at"))
            sql = (
                f"INSERT INTO summaries({','.join(cols)}) "
                f"SELECT {','.join('?' for _ in cols)} WHERE {exists} "
                f"ON CONFLICT(video_id) DO UPDATE SET {updates}, "
                "started_at=CASE WHEN COALESCE(excluded.started_at,'')<>'' THEN excluded.started_at "
                "ELSE COALESCE(summaries.started_at,'') END"
            )
            cur = c.execute(sql, (*vals, *gate))
            return cur.rowcount > 0
    finally:
        if epoch is not None:
            _forget_summary_round(vid, epoch)


SUMMARY_INTERRUPTED_ERROR = "服务重启，总结已中断，请重新生成总结"
SUMMARY_ROLLBACK_ERROR = "任务重跑失败已回滚，总结已中断，请重新生成总结"


def _settle_running_summaries(c, vids, error):
    """在给定连接/事务内把 running 总结落成可重试终态。

    与 recover_running_summaries（经 save_summary 失败语义）一致：running 里
    包着上一轮成功总结（overview 非空）时恢复 done 只写 error，旧内容保留；
    没有旧内容的落 failed。这样回滚恢复出的运行中总结不会永久停在生成中。
    """
    for vid in vids:
        c.execute(
            "UPDATE summaries SET status='done', error=? WHERE video_id=? "
            "AND status='running' AND COALESCE(overview,'')<>''", (error, vid))
        c.execute(
            "UPDATE summaries SET status='failed', error=? WHERE video_id=? AND status='running'",
            (error, vid))


def recover_running_summaries(error=SUMMARY_INTERRUPTED_ERROR):
    """服务重启恢复：遗留 running 总结落成可重试终态，不再永久计时。

    走 save_summary 的失败语义：running 里包着上一轮成功总结时恢复 done 并只写
    error（旧内容与评分保留）；没有旧内容的落 failed。非 running 记录不动。
    """
    with conn() as c:
        vids = [r["video_id"] for r in c.execute(
            "SELECT video_id FROM summaries WHERE status='running'")]
    for vid in vids:
        save_summary(vid, {"status": "failed", "error": error})
    return vids


def get_summary(vid):
    with conn() as c:
        r = c.execute("SELECT * FROM summaries WHERE video_id=?", (vid,)).fetchone()
        meta = _video_content_meta(c, vid)
    if not r:
        return None
    d = dict(r)
    for k in ("highlights", "chapters", "entities", "tools", "takeaways", "sources", "scoring", "raw"):
        try:
            d[k] = json.loads(d[k]) if d[k] else ([] if k != "raw" else "")
        except Exception:
            d[k] = [] if k != "raw" else ""
    # 旧版 tools 已在 init 迁移进 entities；这里只做角色内去重，不再读取 tools。
    if isinstance(d.get("entities"), list):
        d["entities"] = entity_merge.merge_entities(d["entities"])
    for key, value in meta.items():
        if key != "workdir":
            d.setdefault(key, value)
    manifest = None
    if not d.get("content_kind") or not str(d.get("description") or "").strip():
        manifest = _load_manifest_for_video(meta)
    if isinstance(manifest, dict):
        if not d.get("content_kind") and manifest.get("kind"):
            d["content_kind"] = manifest["kind"]
            if manifest["kind"] == "image":
                d["main_video_path"] = None
        if not str(d.get("description") or "").strip():
            d["description"] = str(manifest.get("description") or "")
    if not d.get("description"):
        d["description"] = ""
    return d
