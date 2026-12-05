# -*- coding: utf-8 -*-
"""ASR 配置解析：把数据库设置覆盖到 config.json，产出最终生效的 asr 配置。

设计原则（第3批-1 明确三层模型）：
- config.json 是技术默认值（设备、模型、热词文件等），优先级最低；
- 数据库设置是用户设置（后端选择、云 Key、开关），只覆盖"用户显式保存过"的项；
- 任务级覆盖（videos.asr_backend_override）优先级最高，由 pipeline.process 在解析后应用，
  只作用于单条视频，不写回全局设置。
未保存过的设置项回落到 config.json，保证老用户升级后行为不变。
"""
import db

# 数据库中 ASR 相关设置键 -> asr_conf 中的目标路径
# step44：asr_fallback / asr_cloud_enabled 已废止——云失败固定自动回退本地，无总开关
_SETTING_MAP = {
    "asr_backend":             ("backend",),
    "asr_doubao_key":          ("doubao", "api_key"),
    "asr_doubao_resource_id":  ("doubao", "resource_id"),
    "asr_doubao_boosting_id":  ("doubao", "boosting_table_id"),
    "asr_doubao_correct_id":   ("doubao", "correct_table_id"),
    "asr_doubao_language":     ("doubao", "language"),
}

# 这些键的空值本身是有效语义（官方默认行为），必须覆盖 config.json 的旧值。
_EMPTY_IS_VALUE = {"asr_doubao_language"}

def _set_path(d, path, value):
    cur = d
    for p in path[:-1]:
        cur = cur.setdefault(p, {})
    cur[path[-1]] = value


def resolve(base_cfg, overrides=None):
    """
    base_cfg: config.json 全量配置字典
    返回合并后的 asr 配置字典（不修改入参）。
    """
    import copy
    asr = copy.deepcopy(base_cfg.get("asr") or {})
    asr.setdefault("backend", "local")
    asr.setdefault("local", {})
    asr.setdefault("doubao", {})

    for key, path in _SETTING_MAP.items():
        # 步骤5修复：仅当用户显式保存过该项才覆盖 config.json。
        # 原实现 get_setting(key,None) 在无记录时返回 DEFAULT_SETTINGS 的值，
        # 导致 config.json 的 backend/allow_fallback 被默认值静默覆盖。
        if overrides is not None and key in overrides:
            val = overrides[key]
        elif db.has_setting(key):
            val = db.get_setting(key, None)
        elif key in _EMPTY_IS_VALUE:
            # 语言默认空值必须生效：官方默认支持中英文及方言，
            # 不能被 config.json 里的旧 language 字段重新固定成单一语种。
            val = db.DEFAULT_SETTINGS.get(key, "")
        else:
            continue
        if val is None:
            continue
        if val == "" and key not in _EMPTY_IS_VALUE:
            continue
        if key in _EMPTY_IS_VALUE and not isinstance(val, str):
            val = ""
        _set_path(asr, path, val)

    return asr


