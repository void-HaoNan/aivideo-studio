# 配置优先级说明

> 配套护栏测试：`tests/test_config_example_defaults.py`

## 一、优先级规则（最容易踩坑的一条）

读取配置时按下面的顺序取值，**先命中者生效**：

```
config.json（用户自己的，放数据目录）
    ↓ 没有该文件时（整文件择一，不做逐键合并）
config.example.json（随包发行的模板）
    ↓ 选中的文件里没有该键时
代码默认值（各模块的 DEFAULT_* 常量、_bounded_int 的字面量、db.DEFAULT_SETTINGS）
```

**关键点：`config.example.json` 里显式写出的值会覆盖代码默认值。**

也就是说，**只改代码默认值对随包实例完全无效**——因为没有 `config.json` 的实例
回退用的正是随包的 example 文件，那里的显式值会赢。

### 真实事故（2026-12-06）

视觉模型输出被 `max_tokens` 截断导致 JSON 解析失败、任务标记 `partial`。
第一次修复只把代码里的 `vision_understanding.DEFAULT_MAX_TOKENS` 提高，
但 `config.example.json` 里显式写着 `vision.max_tokens: 1200`，配置值覆盖了
代码默认值——**那次修复对真实实例一点作用都没有**。观察到的"截断位置变了"
只是批次内容不同造成的假象。

第二次修复把 example 与代码默认**一起**改（1200 → 4096），才真正生效。

### 改默认值的正确做法

1. 同时改 `config.example.json` 和代码里的默认值
2. 跑 `python -m unittest tests.test_config_example_defaults` 确认一致
3. 如果有意让两者不一致，必须在测试的 `KNOWN_DIVERGENCES` 里登记并写明理由

## 二、已登记的分歧

| 键 | example | 代码默认 | 说明 |
|---|---|---|---|
| `asr.local.model` | `large-v3-turbo` | `large-v3` | **生效**。example 固定为随包发行的模型；改代码默认模型不会影响随包实例 |
| `asr.local.device` | `cuda` | `auto` | **死键**。运行时被 DB 设置 `asr_device` 遮蔽（strict 模式不再读 device） |
| `asr.doubao.language` | `zh-CN` | `""` | **死键**。`asr_config.resolve()` 恒用 DB 值覆盖为多语种默认 |

## 三、另一层优先级：DB 设置 > config

部分键还会被数据库里的用户设置覆盖，优先级高于配置文件：

- `vision.api_base` / `vision.model` / `vision.api_key` ← DB 的 `vision_*` 设置
- `asr.local.device` ← DB 的 `asr_device`（因此 example 的 device 是死键）
- `asr.doubao.language` ← DB 的 `asr_doubao_language`

对应代码：`app/pipeline.py` 的 `vision_cfg` 构造、`app/asr_config.py` 的 `resolve()`。

## 四、数值键的静默夹取

视觉与 OCR 的数值键都经 `_bounded_int(conf, key, default, low, high)` 读取：
**超出区间的值会被静默夹到边界，不会报错**。所以 `config.example.json` 里的数值
必须落在代码允许的区间内，护栏测试里有对应断言。

## 五、缺失键

代码有默认值但 example 未写的键（21 个，如 `asr.local.hotwords`、`ocr.max_width`、
`vision.stream` 等）会直接用代码默认值——这是正常的，但意味着 example 作为
"配置说明书"并不完整。
