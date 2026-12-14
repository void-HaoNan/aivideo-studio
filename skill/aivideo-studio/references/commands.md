# aivideo-cli 命令参考

与 `packaging/aivideo_cli.py` 的 argparse 定义逐项对应。命令默认访问本机服务
（`127.0.0.1`/`localhost`/`::1`）；显式 `--base-url` 可指向远程，但 CLI 不会向非回环地址发送令牌。
成功输出 `{"ok": true, "data": ...}`（下文示例省略外层，直接展示 `data` 的结构）；
失败输出到 stderr：`{"ok": false, "error": "...", "exit_code": 1, "status": 400, "body": {...}}`。

## 全局参数

除 `--version` 外，均可放在子命令之前或之后：

| 参数 | 说明 |
| --- | --- |
| `--base-url URL` | 服务地址；默认读 `AIVIDEO_BASE_URL` 或数据目录的 `runtime.json` |
| `--data-dir DIR` | 覆盖数据目录（影响服务发现与令牌读取） |
| `--timeout SECONDS` | 单次请求超时，默认 60；`0` 表示不设超时。`videos translate run` 还用它作为等待后台作业的总上限：未显式设置时默认 300 秒，`0` 表示一直等到终态 |
| `--pretty` | 缩进输出 JSON |
| `--verbose` | 请求方法与状态码打印到 stderr（不含令牌） |
| `--version` | 输出版本信封 `{"ok": true, "data": {"name": "aivideo-cli", "version": "1.0.0"}}` 并退出 |

`--version` 仅顶层可用：不要写在子命令之后（子命令不识别该旗标）；与子命令同时出现时
只输出版本并退出（退出码 0）。

```powershell
aivideo-cli --version
```

```json
{"ok": true, "data": {"name": "aivideo-cli", "version": "1.0.0"}}
```

## 安全门

由 CLI 在发请求前实现：破坏性/付费命令缺少对应旗标时退出码 5，且不会向服务发出该操作请求；
`add`/`batch`/`upload` 缺 `--yes` 则走 dry-run（退出码 0）。零请求只适用于破坏性/付费门禁：
`add`/`batch` 的 dry-run 会调用 `POST /api/parse` 预览，`upload` 的 dry-run 只在本地校验、不发请求。

| 旗标 / 退出码 | 适用命令 | 语义 |
| --- | --- | --- |
| `--yes` | `videos add`、`videos batch`、`upload`、`videos delete`、`videos reprocess`、`videos continue`、`videos qa clear`（别名 `videos clear`）、`videos speaker clear`、`storage cleanup`、`settings set`、`terms set`、`terms add`、`models download`、`models local-download`、`stop`、`skill-install`（仅覆盖内容不同的目标时）、`douyin logout`、`bili logout` | 确认执行破坏性或写入型操作；`add`/`batch`/`upload` 不加时走 dry-run（退出码 0），其余不加时退出码 5 |
| `--yes-cost` | `videos summarize`、`videos qa ask`（别名 `videos ask`）、`videos translate run`、`videos entity-links refresh`、`settings test`、`settings test-search`、`settings test-asr`、`settings test-vision` | 确认会真实调用云端/搜索服务、可能计费；缺少时退出码 5 |
| 退出码 `4` | `videos add`、`videos continue`、`videos batch` | 命中 `awaiting_confirm`（超长视频）；stderr 带 `task_id`/`task_ids`，人工确认后执行 `videos continue <vid> --yes` |
| 退出码 `5` | 非 dry-run 的 `--yes`/`--yes-cost` 命令 | 缺少 `--yes` 或 `--yes-cost`；仅这些破坏性/付费门禁零请求 |
| 退出码 `130` | 所有命令 | 被 Ctrl+C 中断；stderr 的 `exit_code` 同为 130 |

- `models download` 同时需要 `--yes` 与 `--consent`：先检查 `--yes`（缺则退出码 5），再检查 `--consent`（缺则退出码 2）。
- `models local-download` 只下载约 1.6 GB 的本地转写模型（faster-whisper large-v3-turbo），只需 `--yes`（带宽/磁盘门禁，缺则退出码 5）；`models local-progress` 与 `models local-cancel` 不在门禁内。
- `videos translate run` 提交的是异步作业：CLI 每 2 秒轮询 `videos translate get` 直到终态，进度写 stderr；总等待上限由 `--timeout` 控制（未显式设置时 300 秒）。超时退出码 1，但作业可能仍在后台运行，可稍后用 `videos translate get` 复查。
- 退出码 4 的复查：`videos add` / `videos continue` 在响应状态不明确时会再查 timeline；`videos batch` 同步模式会再查任务列表。长视频也可能在异步下载后才进入 `awaiting_confirm`，需 `watch` / `get` 观察。
- `settings models`、`videos ocr`、`setup-wizard accept` 不在门禁内：`settings models` 只列上游模型，`videos ocr` 改全局 OCR 开关，`setup-wizard accept` 是用户声明动作。
- `douyin login-begin`、`douyin login-complete`、`douyin status`、`douyin works` 不在门禁内：都是只读授权/发现调用，不创建任务、不下载媒体。
- `douyin logout`、`bili logout` 属破坏会话，必须 `--yes`：清除外部 CLI 的本机登录凭据，
  之后需要用户本人重新扫码/登录，agent 不得代登录。
- `bili status`、`bili folders`、`bili fav`、`bili history`、`bili later`、`bili resolve` 不在门禁内：
  只读调用外部工具 `bit`，不创建任务、不下载媒体，也不提供任何写操作。
- `system cli-updates` 只读版本缓存，不改配置、不在门禁内；安装/更新受控 CLI 副本只能由
  用户在界面点击“一键安装”触发（`POST /api/douyin/official/install`、`POST /api/bili/install`），
  CLI 不暴露安装命令。
- `videos add` / `videos batch` 提交后，处理完成会自动触发摘要（全局 `auto_summarize_enabled` 默认开启）；
  摘要调用付费模型，提交前必须告知用户。

## 命令树

```text
aivideo-cli
├── status | health | info | environment
├── stop [--reason REASON] --yes
├── storage show | cleanup
├── douyin status | login-begin | login-complete | logout --yes |
│          works [--source own|favorites] [--count N] [--max-time CURSOR]
├── bili status | folders | later | logout --yes |
│        fav --media-id ID [--page N] |
│        history [--limit N] |
│        resolve TEXT
├── system cli-updates
├── skill-install [--dest DIR] [--yes]
├── search <query> [--vid V] [--src asr|ocr|visual|ent|all]
├── parse <source>
├── playlist <source>
├── upload <file> [--filename NAME] [--yes]
├── videos list|get|timeline|add|batch|batch-status|delete|continue|reprocess|
│         pause|resume|ocr|watch|stream|cover|frames|frame|assets|asset|motion|
│         export|summary|summarize|ask|clear
│   ├── qa list|ask|clear
│   ├── translate get|run
│   ├── entity-links get|refresh
│   └── speaker rename|clear
├── settings get|set|providers|search-providers|templates|
│            test|test-search|test-asr|test-vision|models|extension-token
├── terms get|set|add
├── models status|diarization|progress|download|local-download|local-progress|local-cancel
├── setup-wizard status|accept|reopen
├── entity-overview
├── events [--max-events N]
└── api <METHOD> <PATH> [--json ...] [--query K=V] [--header K:V] [-o FILE]
```

`videos get` 与 `videos timeline` 完全等价；`models status` 与 `models diarization` 完全等价；
`videos ask` 等价于 `videos qa ask`，`videos clear` 等价于 `videos qa clear`。

## 系统与体检

### `status`

服务地址、runtime、健康检查与系统信息汇总。

```json
{
  "url": "http://127.0.0.1:8000",
  "runtime": {"port": 8000, "pid": 4242, "version": "2.0.0", "mode": "source", "executable": "<仓库根>\\.venv\\Scripts\\python.exe"},
  "health": {"service": "video-asr", "status": "ok"},
  "info": {"service": "video-asr", "version": "2.0.0", "frozen": false, "paths": {"data_dir": "<仓库根>"}, "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "calls": 0, "tasks": 0}}
}
```

`info` 失败时该字段为 `null`，并带 `info_error`，不影响整体退出码。

### `health`

`GET /healthz`。

```json
{"service": "video-asr", "status": "ok"}
```

### `info`

`GET /api/system/info`：`service`、`version`、`frozen`、`paths`（program/data/cache/models/work/logs）、`usage`（token 用量汇总）。

### `environment`

`GET /api/system/environment`，全部离线。顶层键：`ffmpeg`、`ffprobe`、`curl`、`yt_dlp`、`edge`、`gpu`、`whisper_models`、`diarization_models`、`diarization_ready`、`paths`。

```json
{
  "ffmpeg": {"ok": true, "path": "C:\\tools\\ffmpeg.exe"},
  "gpu": {"cuda_available": true, "device_count": 1, "device_name": "NVIDIA GeForce RTX 4060", "recommended_device": "cuda", "recommended_compute": "float16"},
  "diarization_ready": false
}
```

### `storage show`

`GET /api/system/storage`。

```json
{
  "videos_bytes": 1073741824, "audio_bytes": 52428800, "frames_bytes": 10485760,
  "cover_bytes": 204800, "other_bytes": 1024, "work_bytes": 1137701376,
  "task_count": 3, "db_bytes": 2097152, "models_bytes": 3221225472,
  "total_bytes": 4362070528, "completed_tasks": 2, "reclaimable_bytes": 1124073472
}
```

### `storage cleanup --yes`

`POST /api/system/storage/cleanup`。删除**已完成任务**的原视频/抽帧/音频，文字与摘要保留。必须加 `--yes`，否则退出码 5 且零请求。

| 参数 | 说明 |
| --- | --- |
| `--no-video` | 保留原视频 |
| `--no-frames` | 保留抽帧 |
| `--no-audio` | 保留音频 |

三个保留开关都不加时三类都清理。破坏性操作，先征得用户同意再加 `--yes`。

```json
{"ok": true, "cleaned_tasks": 2, "freed_bytes": 1124073472, "errors": [], "cleaned_ids": ["0123456789ab"]}
```

### `stop [--reason REASON] --yes`

`POST /api/system/shutdown`，停止**整个服务**：uvicorn、后台 worker 与子进程都会退出，进行中的任务中断，已打开页面通过全局 SSE 收到 `app_shutdown`。破坏性操作：缺 `--yes` 时退出码 5 且零请求；先向用户复述影响并获得明确同意。

| 参数 | 说明 |
| --- | --- |
| `--reason REASON` | 停机原因，写入 `app_shutdown` 的 `reason`（默认 `cli`） |

```powershell
aivideo-cli stop --yes
aivideo-cli stop --yes --reason maintenance
```

```json
{"ok": true}
```

接口先返回该 JSON，约 0.5 秒后才真正停机；桌面壳已注册优雅停机，开发态（`run_server.py`）回退为标记关闭后直接退出。停止后 `status` 以退出码 3 结束属预期。

## 搜索与导入

### `search <query> [--vid VID] [--src SRC]`

`GET /api/search`。`--src`：`asr`（字幕）、`ocr`（画面文字+画面语义）、`visual`（画面语义）、`ent`（LLM 实体）、`all`（默认，字幕+画面文字+画面语义）。每次最多 50 条。

```json
{"items": [{"video_id": "0123456789ab", "start": 12.5, "text": "这里讲的是……", "src": "asr", "source_kind": null, "source_ref": null, "source_label": null, "display_order": null}]}
```

### `parse <source>`

`POST /api/parse`，导入前预览：清洗分享文案，返回规范链接、标题、平台、标签、封面、时长。不发任务；链接场景可能访问网络。

```json
{"source": "https://www.bilibili.com/video/BV1xx411c7mD", "platform": "bilibili", "title": "标题", "author": "UP 主", "tags": ["科技"], "thumbnail_url": "https://...", "duration": 0.0}
```

### `playlist <source>`

`POST /api/parse/playlist`，预览 B 站合集/分 P；非合集降级为单条目。

```json
{"is_collection": true, "title": "合集标题", "items": [{"index": 1, "title": "P1", "url": "https://www.bilibili.com/video/BV1xx411c7mD?p=1", "duration": 0.0}]}
```

### `upload <file> [--filename NAME] [--yes]`

上传本地音视频到导入目录。默认 dry-run：只在本地检查文件是否存在并取大小，**不发任何请求**。

```text
# 缺 --yes（dry-run，退出码 0）
{"dry_run": true, "requires_yes": true, "file": "D:\\media\\clip.mp4", "filename": "clip.mp4", "bytes": 10485760, "warning": "未上传。加 --yes 才会把文件写入本机导入目录；上传本身不会创建任务，创建任务请使用 videos add --yes（可能触发付费总结）。"}
```

加 `--yes` 后走 `POST /api/uploads?filename=NAME`，以原始字节流上传：

```json
{"ok": true, "path": "<仓库根>\\imports\\clip.mp4", "source": "<仓库根>\\imports\\clip.mp4", "filename": "clip.mp4", "platform": "local"}
```

上限、磁盘余量与频率由服务端校验（413/429/507）。上传不会创建任务；随后用返回的 `path` 作为 `videos add <path> --yes` 的 `source`。

## 抖音官方发现通道

抖音媒体仍由本机 Edge 抓取管线获取；本组命令只读调用用户自行安装并扫码授权的官方
`douyin-open-cli`，用于发现自有作品与收藏。官方 CLI 只有授权、`video list`、
`video text/parse`、`user favorites`、`self update` 与 `help`，**没有媒体直链或下载能力**。
发现类命令不创建任务、不需要 `--yes`，也不会下载媒体；拿到 `url` 后仍用 `videos add` 导入。
`logout` 属破坏会话操作，需要 `--yes`。

### `douyin status`

`GET /api/douyin/official/status`，安装与登录状态；未安装/未登录也返回 200，按 `hint` 转告用户。
响应含 `account_id`（open_id）、`cli_version`、`compatible`（主版本 `1.x`）与
`update_available`（读启动检查缓存，无缓存为 `false`）。

```json
{"installed": true, "logged_in": true, "account_id": "open_id_123", "cli_version": "1.0.12", "compatible": true, "update_available": false, "hint": "官方通道已就绪：仅用于发现自有作品与收藏；媒体获取仍走本机 Edge 抓取管线。"}
```

### `douyin login-begin`

`POST /api/douyin/official/login/begin`。只读授权类操作，**不需要 `--yes`**，也不下载媒体。
已登录直接返回 `{"state": "logged_in"}`；待扫码时后端读取官方 CLI 返回的二维码文件并转成
data URL，同时保留原始路径 `qr_image_path`：

```json
{"state": "pending", "qr_data_url": "data:image/png;base64,...", "qr_image_path": "C:\\Users\\me\\AppData\\Local\\Temp\\douyin-qr.png", "expires_at": "2026-12-05T12:00:00Z", "retry_after_seconds": 3}
```

`login-begin` 输出里的 `qr_image_path` 是**原样本地路径**，Agent 必须把它完整展示给用户，
让用户自行用抖音扫一扫扫码；不要把 base64 当作图片描述或写入日志。二维码文件缺失时
返回 502，CLI 未安装返回 503。

### `douyin login-complete`

`GET /api/douyin/official/login/complete`。后端加锁串行查询一次授权结果，返回四态之一：

```json
{"state": "pending", "detail": "等待扫码确认", "retry_after_seconds": 3}
```

- `logged_in`：扫码完成，可继续 `douyin works`。
- `pending`：尚未确认，按 `retry_after_seconds`（≥2 秒）**串行**重试，禁止并发轮询。
- `expired`：二维码过期，可重新执行 `douyin login-begin`。
- `error`：CLI 明确返回错误状态或无法识别的状态，按 `detail` 提示；调用失败/二维码异常返回 502，未安装返回 503。

### `douyin works [--source own|favorites] [--count N] [--max-time CURSOR]`

`GET /api/douyin/official/works`。`--source` 默认 `own`（自己的作品），`favorites` 为收藏；
`--count` 默认 10，范围 1-30。只返回作品发现所需字段，`url` 优先官方分享链接，
缺失时回退 `https://www.douyin.com/video/<item_id>`。

分页使用响应里的 `next_max_time` 作为下一页 `--max-time` 游标（原样传回，不要换算单位：
`own` 是毫秒，`favorites` 是微秒）；`next_max_time` 为 `null` 表示没有更多。

```powershell
aivideo-cli douyin works
aivideo-cli douyin works --source favorites --count 5
aivideo-cli douyin works --source own --count 10 --max-time 1700000000123
```

```json
{"items": [{"item_id": "7300000000000000001", "title": "作品标题", "url": "https://www.iesdouyin.com/share/video/7300000000000000001/", "create_time": 1690000000}], "has_more": true, "next_max_time": 1700000000000}
```

错误与降级：`douyin works` 未安装或未登录返回 503（中文 `hint` 提示安装/重新 `auth login`），
官方 CLI 调用失败返回 502，`source`/`count`/`max_time` 非法返回 400；`douyin status` 始终返回 200，
用 `hint` 说明状态。安装、升级与扫码授权由用户
自行完成；失败时提示用户继续手动粘贴作品链接导入，不影响原有 Edge 路径。
官方接口可能调整或下线，本组命令只做只读调用。

### `douyin logout --yes`

`POST /api/douyin/official/logout`，清除 douyin-open-cli 的本机登录凭据并退出当前账号。
破坏会话，缺少 `--yes` 时退出码 5 且零请求；之后需要用户重新扫码授权。

```powershell
aivideo-cli douyin logout --yes
```

```json
{"ok": true}
```

## B站外部 CLI 发现通道

B站媒体仍由本机下载管线获取；本组命令只读调用用户自行安装并登录的外部社区工具
bili-tools（命令名 `bit`，https://github.com/qwerprog/bili-tools），用于发现收藏夹、
观看历史、稍后再看与解析链接。`bit` 不随本软件分发；用户可在界面点击“一键安装”把
锁定版本 `1.0.4` 写入 `%LOCALAPPDATA%\AIVideoStudio\external-cli\bit`，也可在终端运行
`winget install QwerProg.bili-tools`（或按项目说明自行安装），再运行
`bit auth login` 本人完成登录。受控安装不会改写 winget 副本。凭据由 bit 自己保存在
`%APPDATA%\bit\cookies.json`，本软件不读取该文件，也不会代登录。

发现类命令全部只读、不需要 `--yes`：不提供收藏夹增删、点赞、投币、上传等写操作，也不
下载媒体。拿到 `url` 后仍用 `videos add` 导入，媒体获取走本机下载管线。`logout` 会清除
本机登录凭据，属破坏会话操作，需要 `--yes`。

### `bili status`

`GET /api/bili/status`，外部工具安装与登录状态；未安装/未登录也返回 200，按 `hint` 转告用户。
响应含 `account_id`（uid）、`cli_version`、`compatible`（主版本 `1.x`）与
`update_available`（读启动检查缓存，无缓存为 `false`）。

```json
{"installed": true, "logged_in": true, "account_id": "12345678", "cli_version": "1.0.4", "compatible": true, "update_available": false, "hint": "B站通道已就绪：仅用于只读发现收藏夹、观看历史、稍后再看与解析链接；媒体获取仍走本机下载管线。"}
```

未安装时 `hint` 给出 `winget install QwerProg.bili-tools`；未登录时给出 `bit auth login`，
并说明凭据文件由 bit 自己维护、本软件不会读取。

### `bili folders`

`GET /api/bili/folders`，收藏夹列表。`media_id` 用于后续 `bili fav --media-id`。

```powershell
aivideo-cli bili folders
```

```json
{"items": [{"media_id": "111111", "title": "默认收藏夹", "count": 3}]}
```

### `bili fav --media-id ID [--page N]`

`GET /api/bili/fav`，收藏夹内容。`--media-id` 必填，取自 `bili folders`；`--page` 从 1 起，默认 1。
`bit fav show` 的分页旗标在 README 未写明，本实现按 `--page N` 传参（第 1 页不带该旗标），
待真实联调校准。

```powershell
aivideo-cli bili fav --media-id 111111
aivideo-cli bili fav --media-id 111111 --page 2
```

```json
{"media_id": "111111", "page": 1, "items": [{"bvid": "BV1xx411c7mD", "title": "视频标题", "url": "https://www.bilibili.com/video/BV1xx411c7mD", "author": "UP主", "duration": 125, "cover": "https://i0.hdslb.com/bfs/a.jpg", "pubdate": 1690000000}], "has_more": true, "next_page": 2}
```

### `bili history [--limit N]`

`GET /api/bili/history`，观看历史（`bit history list --limit N -c archive`）。`--limit` 默认 30，
范围 1-100。返回 `items`、`limit`、`has_more` 与可选的 `next_page`。

```powershell
aivideo-cli bili history
aivideo-cli bili history --limit 5
```

```json
{"items": [{"bvid": "BV1hh411c7mH", "title": "看过的视频", "url": "https://www.bilibili.com/video/BV1hh411c7mH", "author": "UP主", "duration": 600, "cover": null, "pubdate": 1690000000}], "limit": 5, "has_more": false, "next_page": null}
```

### `bili later`

`GET /api/bili/later`，稍后再看列表。

```powershell
aivideo-cli bili later
```

```json
{"items": [{"bvid": "BV1ll411c7mL", "title": "稍后再看", "url": "https://www.bilibili.com/video/BV1ll411c7mL", "author": "UP主", "duration": 90, "cover": null, "pubdate": null}]}
```

### `bili resolve TEXT`

`GET /api/bili/resolve`，解析视频 URL、BV 号或 b23.tv 短链，返回单条归一结果。

```powershell
aivideo-cli bili resolve BV1xx411c7mD
aivideo-cli bili resolve https://b23.tv/abc
```

```json
{"item": {"bvid": "BV1xx411c7mD", "title": "解析标题", "url": "https://www.bilibili.com/video/BV1xx411c7mD", "author": "UP主", "duration": 300, "cover": "https://i0.hdslb.com/bfs/r.jpg", "pubdate": 1690000200}}
```

缺少可识别条目时返回 502（`bit` 未返回可解析的视频信息）；不要把它当成“视频不存在”的
结论，按 `detail` 提示用户检查链接或改用 `videos add` 的常规解析。

### `bili logout --yes`

`POST /api/bili/logout`，清除 bit 保存的本机登录凭据并退出当前账号。破坏会话，
缺少 `--yes` 时退出码 5 且零请求；之后由用户本人在终端重新 `bit auth login`。

```powershell
aivideo-cli bili logout --yes
```

```json
{"ok": true}
```

### 字段与容错假设（待真实联调校准）

`bit --json` 的信封字段表未在 README 给出，本实现按下述结构探测，缺失字段一律容忍：

- 列表位置：`data.items`、`data.list`、`data.medias`、`data.media_list`、`data.medialist`、
  `data.videos`、`data.archives`、`data.folders`、`data.favorites`、`data.favs`，允许再嵌套一层。
- 视频条目：`bvid`/`bv_id`、`title`/`name`、`author`/`owner.name`/`upper.name`、
  `duration`/`length`（秒或 `mm:ss`/`hh:mm:ss`）、`cover`/`pic`、`pubdate`/`ctime`；
  条目可能再包一层 `media`/`archive`/`video`/`item` 对象；
  缺 `bvid` 时尝试从 `url` 提取；缺 `url` 时回退 `https://www.bilibili.com/video/<bvid>`。
- 分页：`has_more`/`hasMore`/`more`、`next_page`/`nextPage`，都没有时按当前页 +1 推断。
- 失败：`ok=false` 或 `success=false` + `error.code`/`error.message`；登录失效使用
  `AUTH_REQUIRED`/`NOT_LOGGED_IN` 等标记，中文“未登录/登录已失效”同样识别。

错误与降级：未安装或未登录返回 503（中文 `hint` 给出 winget 安装 / `bit auth login` 指引），
`bit` 调用失败返回 502，`media_id`/`page`/`limit`/`text` 非法返回 400；`bili status` 始终返回 200。
安装、升级与登录由用户自行完成；失败时提示用户继续手动粘贴视频链接导入，不影响原有下载管线。

## 任务

### `videos list`

`GET /api/videos`，最近 100 条任务与队列长度。

```json
{"items": [{"id": "0123456789ab", "title": "标题", "platform": "bilibili", "status": "done", "stage": "完成", "progress": 100, "duration": 600.0, "tags": ["科技"], "error": null, "queue_position": null}], "queue": 0}
```

状态值：`pending`、`downloading`、`processing`、`paused`、`done`、`failed`、`interrupted`、`awaiting_confirm`。

### `videos get <vid>` / `videos timeline <vid>`

`GET /api/videos/{vid}/timeline`。返回任务字段、`video`、`segments`、`ocr`、`visual`、`speakers`、`entities`、`llm_entities`、`assets`、`manifest`、`content_kind`、`stage_timings` 等。

```json
{
  "video": {"id": "0123456789ab", "title": "标题", "status": "done", "tags": []},
  "segments": [{"idx": 0, "start": 0.0, "end": 2.4, "text": "第一句字幕", "speaker": "0"}],
  "ocr": [], "visual": [], "speakers": [{"id": "0", "name": "", "label": "说话人一", "confirmed": false, "evidence_idx": null, "source": ""}],
  "entities": [], "llm_entities": [], "assets": []
}
```

### `videos add <source> [--yes]`

`POST /api/videos`。`source` 可为 http/https 链接、分享文案或已存在的本地媒体路径。缺 `--yes` 为 dry-run。

| 参数 | 说明 |
| --- | --- |
| `--force` | 复用该 source 重建（清空旧结果重新排队）；运行中/暂停中会 409 |
| `--asr` / `--no-asr` | 字幕转写开关 |
| `--ocr` / `--no-ocr` | 画面文字开关 |
| `--vision` / `--no-vision` | 画面语义开关 |
| `--diarization` / `--no-diarization` | 说话人分离开关 |
| `--yes` | 安全门：真正提交；不加则 dry-run |

四项开关只做合法性校验，不写任务局部覆盖；任务执行时读取最新全局设置。

`--force` 会在同一 `vid` 上清空旧结果重新排队，属破坏性操作：先向用户说明会丢失当前结果，再连同 `--yes` 一起提交。

未加 `--yes` 时是 dry-run（退出码 0）：只调用 `POST /api/parse` 预览，不创建任务。

```json
{"dry_run": true, "requires_yes": true, "preview": {"source": "https://...", "platform": "bilibili", "title": "标题", "author": "UP 主", "tags": [], "thumbnail_url": "https://...", "duration": 0.0}, "warning": "未提交任务。加 --yes 才会创建并开始处理；完成后默认会自动生成付费总结（auto_summarize_enabled 默认开启），处理过程也可能调用云端字幕/画面语义接口。"}
```

加 `--yes` 提交成功：

```json
{"id": "0123456789ab", "platform": "bilibili", "title": "标题", "tags": ["科技"]}
```

已存在且未 `--force`（复用，不重复下载转写）：

```json
{"id": "0123456789ab", "platform": "bilibili", "title": "标题", "tags": [], "reused": true, "status": "done", "message": "该视频已在任务列表中，已为你打开（不会重复下载与字幕转写）"}
```

提交结果若为 `awaiting_confirm`，CLI 以退出码 4 结束，stderr 含 `task_id`/`task_ids`。必须转交用户，不得自动 `videos continue`。

### `videos batch [URL ...] [--file FILE] [--force] [--background] [--yes]`

`POST /api/videos/batch`。位置参数与 `--file` 可同时使用；文件每行一条，空行与 `#` 开头忽略（UTF-8 BOM 兼容）。单次最多 50 条，单条最长 2048 字符。

| 参数 | 说明 |
| --- | --- |
| `--file FILE` | 从文件读取链接（每行一条，`#` 开头忽略；`-` 表示 stdin） |
| `--force` | 对已存在的 source 重建（清空旧结果），属破坏性操作 |
| `--background` | 后台作业，只返回 `job_id`，用 `videos batch-status` 轮询 |
| `--yes` | 安全门：真正提交；不加则 dry-run |

不加 `--yes` 时逐条调用 `POST /api/parse` 预览（退出码 0，不创建任务，单条解析失败只记在该条）：

```json
{"dry_run": true, "requires_yes": true, "count": 2, "items": [{"url": "https://...", "ok": true, "preview": {"source": "https://...", "platform": "bilibili", "title": "标题", "tags": []}}, {"url": "https://bad", "ok": false, "status": 400, "error": "链接格式无效，请检查后重新粘贴"}], "warning": "未提交任务。加 --yes 才会创建并开始处理；完成后默认会自动生成付费总结（auto_summarize_enabled 默认开启），处理过程也可能调用云端字幕/画面语义接口。"}
```

加 `--yes` 后同步结果：

```json
{"items": [{"url": "https://...", "ok": true, "reused": false, "id": "0123456789ab", "platform": "bilibili", "title": "标题", "tags": []}], "created": 1, "reused": 0, "errors": []}
```

后台结果：

```json
{"job_id": "a1b2c3d4e5f60718", "status": "running", "total": 3, "processed": 0, "poll": "/api/batch-imports/a1b2c3d4e5f60718"}
```

同步模式下 CLI 会复查返回项（必要时再查 `GET /api/videos`），命中 `awaiting_confirm` 时退出码 4，stderr 带 `task_id`/`task_ids`。后台模式立即返回作业号，不会当场复查；后续用 `videos watch` / `videos get` 观察。

### `videos batch-status <job_id>`

`GET /api/batch-imports/{job_id}`。作业完成后保留 1 小时，过期 404。

```json
{"job_id": "a1b2c3d4e5f60718", "status": "done", "total": 3, "processed": 3, "created": 2, "reused": 1, "errors": [], "items": [], "started_at": "2026-01-01 10:00:00", "finished_at": "2026-01-01 10:00:20", "updated_at": 1767225630.0}
```

### `videos delete <vid> --yes`

`DELETE /api/videos/{vid}`。删除任务记录、字幕/OCR/总结/追问等子表、翻译与实体链接缓存，并尽力删除 `work/<vid>`。不可恢复；先征得同意再加 `--yes`，缺旗标退出码 5 且零请求。

```json
{"ok": true, "disk_removed": true, "disk_error": ""}
```

### `videos continue <vid> --yes`

`POST /api/videos/{vid}/continue`。用于 `interrupted`（重试）或 `awaiting_confirm`（超长视频确认继续）；会先备份旧结果再入队。必须加 `--yes`。

```json
{"ok": true}
```

退出码 4 表示任务仍在 `awaiting_confirm`：必须转交用户决定，不得自动继续。stderr 示例：

```json
{"ok": false, "error": "视频超长，需人工确认后执行 videos continue 0123456789ab --yes", "exit_code": 4, "status": "awaiting_confirm", "task_id": "0123456789ab", "task_ids": ["0123456789ab"]}
```

### `videos reprocess <vid> --yes`

`POST /api/videos/{vid}/reprocess`。允许状态：`done`、`failed`、`interrupted`、`awaiting_confirm`。复用已下载视频，先备份旧结果，失败自动回滚。必须加 `--yes`。

| 参数 | 说明 |
| --- | --- |
| `--backend local\|doubao` | 只覆盖本任务的字幕引擎；省略则沿用本任务已有引擎 |
| `--asr` / `--no-asr` 等 | 同 `videos add` 的四项开关 |

```json
{"ok": true, "id": "0123456789ab", "backend": "local"}
```

### `videos pause <vid>` / `videos resume <vid>`

`POST /api/videos/{vid}/pause`、`POST /api/videos/{vid}/resume`。

```json
{"ok": true, "status": "paused"}
```

### `videos ocr <vid> --enabled|--disabled`

`POST /api/videos/{vid}/ocr`。必须二选一。只改**全局** `ocr_enabled`；任务已保存自定义处理项时返回 409，应改用 `videos reprocess`。该命令不在 `--yes` 门禁内，但仍应先确认用户确实要改全局开关。

```json
{"ok": true, "ocr_enabled": true, "scope": "global"}
```

### `videos watch <vid>`

`GET /api/videos/{vid}/events`，NDJSON 事件流。首条是 `snapshot`。

| 参数 | 说明 |
| --- | --- |
| `--since N` | 已收到的最后字幕段 `idx`；重连时传 `idx+1`（服务端按 `idx>=` 补发，含该段） |
| `--after N` | 已收到的最后事件 `seq` |
| `--stream-id ID` | 上次的进程级事件流标识；不匹配则从头重放 |
| `--max-events N` | 收到 N 条后退出 |

```text
{"event":"message","id":null,"data":{"type":"snapshot","id":"0123456789ab","stream_id":"...","status":"processing","stage":"字幕转写","progress":40,"error":"","summary":{"status":"none","started_at":"","error":""},"seq":3}}
{"event":"message","id":"seg-12","data":{"type":"segment","idx":12,"resume":true,"segment":{"start":36.2,"end":38.9,"text":"……","speaker":"0","source_kind":null,"source_ref":null,"source_label":null,"display_order":null}}}
{"event":"message","id":"evt-4","data":{"type":"status","status":"done","stage":"完成"}}
```

服务端连接最长 300 秒；超时或断线后不会自动重连，由调用方带上 `--since <最后一段 idx+1>`（和 `--after`/`--stream-id`）自行重连。`done` 后仍会等待总结终态事件。`watch` / `get` 只观察、不改变状态；看到 `awaiting_confirm` 后把任务转交用户，确认后执行 `videos continue <vid> --yes`。

### `videos stream <vid> -o FILE`

`GET /api/videos/{vid}/stream`，下载原视频。

```json
{"path": "D:\\out\\video.mp4", "bytes": 104857600, "content_type": "video/mp4", "status": 200}
```

### `videos cover <vid> -o FILE`

`GET /api/videos/{vid}/cover`，下载封面。输出同上（`content_type` 为图片类型）。

### `videos frames <vid>`

`GET /api/videos/{vid}/frames`。

```json
{"items": [{"name": "f_00001.jpg", "index": 1, "t": 0.0, "url": "/api/videos/0123456789ab/frames/f_00001.jpg"}], "count": 1, "duration": 600.0}
```

### `videos frame <vid> <name> -o FILE`

`GET /api/videos/{vid}/frames/{name}`，`name` 形如 `f_00001.jpg`。

### `videos assets <vid>`

`GET /api/videos/{vid}/assets`，混合内容（图文/实况）的图片素材清单。

```json
{"items": [{"id": "image-1", "kind": "image", "order": 1, "label": "", "source_url": "https://...", "width": 1280, "height": 720, "content_type": "image/jpeg", "path": "<仓库根>\\work\\0123456789ab\\assets\\1.jpg", "motion": "live", "live_video_path": "<仓库根>\\work\\0123456789ab\\assets\\1.mov"}], "count": 1, "content_kind": "mixed"}
```

### `videos asset <vid> <index> -o FILE`

`GET /api/videos/{vid}/assets/{index}`，下载单张图片素材。

### `videos motion <vid> <index> -o FILE`

`GET /api/videos/{vid}/assets/{index}/motion`，下载实况/动图资源；素材没有 `live_video_path` 时 404。

### `videos export <vid> [--format md|srt|vtt|txt] [-o FILE]`

`GET /api/videos/{vid}/export?fmt=...`，默认 `md`。`md` 含摘要与时间线，其余为字幕格式。

省略 `-o` 时正文内联：

```json
{"format": "md", "bytes": 2048, "content_type": "text/markdown; charset=utf-8", "content": "# 标题\n\n..."}
```

指定 `-o` 时写文件：

```json
{"format": "md", "path": "D:\\out\\0123456789ab.md", "bytes": 2048, "content_type": "text/markdown; charset=utf-8"}
```

### `videos summary <vid>`

`GET /api/videos/{vid}/summary`，只读缓存，不调用模型。

```json
{"status": "done", "overview": "……", "highlights": [], "chapters": [], "entities": [], "takeaways": [], "model": "deepseek-chat", "provider": "deepseek", "error": ""}
```

从未生成时返回 `{"status": "none", "description": "..."}`。

### `videos summarize <vid> --yes-cost`

`POST /api/videos/{vid}/summarize`，调用云端大模型生成摘要，**计费**。

| 参数 | 说明 |
| --- | --- |
| `--force` | 绕过缓存强制重新生成 |
| `--template NAME` | 总结模板 key（见 `settings templates`） |
| `--custom-prompt TEXT` | 额外要求，长度由服务端限制 |
| `--stream` | 改用 `POST /api/videos/{vid}/summarize/stream`，输出 NDJSON |
| `--max-events N` | 流式模式下收到 N 条后退出 |
| `--yes-cost` | 安全门：确认计费 |

任务不是 `done` 时返回 400；同一任务正在生成时返回 409；缓存命中且未 `--force` 时直接返回旧结果。流式事件示例：

```text
{"event":"message","id":null,"data":{"type":"status","phase":"prepare"}}
{"event":"message","id":null,"data":{"type":"delta","text":"……","phase":"reduce","attempt":1}}
{"event":"message","id":null,"data":{"type":"done","summary":{"status":"done","overview":"……"}}}
```

### `videos qa list <vid>`

`GET /api/videos/{vid}/qa`，追问历史。

```json
{"messages": [{"id": 1, "role": "user", "content": "问题", "citations": [], "usage": {}, "created_at": "2026-01-01 10:00:00"}]}
```

### `videos qa ask <vid> <question> --yes-cost`

`POST /api/videos/{vid}/qa`，基于视频内容追问，**计费**；问答会持久化。必须加 `--yes-cost`。

```json
{"answer": "回答内容 [01:23]", "citations": [{"label": "01:23", "t": 83.0}], "model": "deepseek-chat", "provider": "deepseek", "usage": {"prompt_tokens": 1200, "completion_tokens": 200, "total_tokens": 1400}}
```

`--stream` 改用 `POST /api/videos/{vid}/qa/stream` 输出 NDJSON；`--max-events N` 限制条数；`--yes-cost` 确认计费（必需）。别名 `videos ask <vid> <question>` 参数完全相同。

### `videos qa clear <vid> --yes`

`DELETE /api/videos/{vid}/qa`，清空该任务的追问历史（不可恢复）。必须加 `--yes`。别名 `videos clear <vid> --yes`。

```json
{"ok": true, "deleted": 4}
```

### `videos translate get <vid> [--target zh|en|ja|ko]`

`GET /api/videos/{vid}/translate?target=...`，读取译文缓存与当前翻译作业快照，默认 `zh`。只读，不需要旗标；运行中 `items` 可能只含部分译文。

```json
{"detected": "en", "target": "zh", "needed": true, "target_name": "中文", "items": {"0": "第一句译文"}, "translating": true, "progress": {"done": 2, "total": 5}, "error": null}
```

### `videos translate run <vid> [--target ...] [--force] --yes-cost`

`POST /api/videos/{vid}/translate`，用已配置的大模型翻译字幕，**计费**，必须加 `--yes-cost`。原文不变，译文缓存；`--force` 重新翻译。任务没有字幕时 400。`videos translate get` 只读缓存，不需要旗标。

该路由是异步作业：POST 立即返回快照，`translating: true` 时 CLI 每 2 秒轮询 `GET` 同一路径，直到 `translating: false` 才把最终 payload 写到 stdout。轮询进度是 **stderr 上的人读行**（每行一段中文，不是 JSON）：

```text
翻译中 0/5 段
翻译中 2/5 段
翻译中 5/5 段
```

终态成功示例（stdout 外层仍是 `{"ok": true, "data": ...}`）：

```json
{"detected": "en", "target": "zh", "needed": true, "target_name": "中文", "items": {"0": "第一句译文"}, "translating": false, "progress": {"done": 5, "total": 5}, "error": null}
```

失败：终态 `error` 非空时 CLI 退出码 1，stderr 的 `error` 就是服务端中文信息（不加前缀），stdout 为空：

```json
{"ok": false, "error": "翻译过程中出错：配额不足", "exit_code": 1}
```

超时：等待总上限默认 300 秒，可用全局 `--timeout` 覆盖（`0` 表示一直等）。超时退出码 1，作业可能仍在后台运行，可稍后用 `videos translate get` 复查：

```json
{"ok": false, "error": "等待译文超时（300 秒）：翻译作业可能仍在后台运行，稍后用 videos translate get 0123456789ab --target zh 查看进度。", "exit_code": 1}
```

```powershell
aivideo-cli videos translate run 0123456789ab --target zh --yes-cost
aivideo-cli --timeout 600 videos translate run 0123456789ab --yes-cost
```

### `videos entity-links get <vid>`

`GET /api/videos/{vid}/entity-links`。

```json
{"status": "done", "links": {"person|某某": {"url": "https://...", "title": "某某 - 主页", "source": "search", "score": 0.92, "why": "同名且领域一致", "query": "某某 官方主页"}}, "matched": 1, "total": 2}
```

### `videos entity-links refresh <vid> --yes-cost`

`POST /api/videos/{vid}/entity-links`，后台联网检索实体链接，前端/CLI 轮询 `get`。会使用联网检索服务并可能调用云端大模型裁决，属付费操作，必须加 `--yes-cost`。

```json
{"status": "running", "links": {}, "matched": 0, "total": 2}
```

### `videos speaker rename <vid> <speaker> <name>`

`PUT /api/videos/{vid}/speakers/{speaker}`，给说话人设置别名（1–30 字符）。

```json
{"ok": true, "speaker": "0", "name": "主持人"}
```

### `videos speaker clear <vid> <speaker> --yes`

`DELETE /api/videos/{vid}/speakers/{speaker}`，撤销别名。必须加 `--yes`。

```json
{"ok": true, "speaker": "0", "removed": 1}
```

## 设置

### `settings get`

`GET /api/settings`。密钥字段以掩码返回（如 `"sk-abc***1234"`），并带 `api_key_set`、`asr_doubao_key_set` 等布尔标记；不得尝试还原。

### `settings set --yes`

`PUT /api/settings`，写入全局设置。必须加 `--yes`，否则退出码 5 且零请求。至少提供一种来源：

| 参数 | 说明 |
| --- | --- |
| `--json JSON` | 整个 `values` 对象；支持 `@文件` 或 `-`（stdin） |
| `--set K=V` | 单项，值先按 JSON 解析（数字/布尔/null/数组/对象），失败按字符串 |
| `--set-json K=JSON` | 单项，值必须是合法 JSON |

常用可写键（服务端逐键校验，非法值返回 400）：

| 键 | 取值 | 默认 | 说明 |
| --- | --- | --- | --- |
| `subs_font_size` | 12–28 的整数 | 15 | 预览窗口悬浮字幕字号（px） |
| `subs_font_size_fullscreen` | 12–48 的整数 | 25 | 全屏字幕字号（px） |
| `subs_bg_opacity` | 0–100 的整数 | 62 | 悬浮字幕背景不透明度（%） |
| `auto_summarize_enabled` | 布尔 | `true` | 新任务完成后是否自动生成付费摘要 |
| `download_quality` | `480p` / `720p` / `1080p` / `1080p60` / `4k` | `720p` | B站下载画质；非法值返回 400 |
| `asr_device` | `auto` / `cpu` / `cuda` | `auto` | 本地字幕转写设备；非法值返回 400。`auto` 先验证 GPU 与 CUDA 运行库，可用才用 GPU，否则用 CPU/int8 并记录原因；`cpu` 强制 CPU；`cuda` 强制 GPU，不可用或加载/转写失败时直接报错而不是悄悄回退 |

字幕字号按显示模式拆分：预览窗口用 `subs_font_size`（12–28，默认 15），全屏用 `subs_font_size_fullscreen`（12–48，默认 25），两者独立保存、互不影响。位置规则随模式变化：预览窗口字幕下移至播放预览条（贴近进度条，bottom 约 6–8px），全屏保持标准字幕位（bottom 84px），进出全屏时自动重算布局。

`download_quality` 只影响 B站链接：本机 `bit` 已安装且已登录时用登录态取流（`bit video download -Q <id> -e avc`，质量 id：360p=16、480p=32、720p=64、1080p=80、1080p60=116、4k=120）。**当前视频不支持所选画质时按 4k→1080p60→1080p→720p→480p→360p 逐级自动回退到可用画质**，返回实际画质与 `所选→实际` 说明；全部档位失败或 `bit` 不可用、未登录时走 yt-dlp 默认路径。抖音、YouTube、X/Twitter 与本地文件不使用该设置。

```powershell
aivideo-cli settings set --set download_quality=1080p --yes
```

悬浮字幕溢出固定为平滑滚动（三段曲线 + 20 字符/秒封顶 + 超速自动分段），没有对应设置项；
`subs_overflow` 已废止，写入会按未知键返回 400。

`asr_device` 只影响本地 faster-whisper，云端字幕转写不受影响。`auto` 的 GPU 验证包括设备数、cuBLAS/cuDNN DLL 可加载、ctranslate2 可枚举 CUDA 计算类型；验证通过后若模型加载或转写阶段仍失败，会回退 CPU/int8 并记录 `device_fallback_from` / `device_fallback_reason`。`cuda` 是强制选项，失败时直接返回可操作错误，不会自动改 CPU。环境页的 GPU 行会显示当前实际设备与回退原因。

`setup_completed`、`privacy_accepted`、`copyright_accepted` 由首次设置向导或 web 确认页写入；
通用 `settings set` 拒写这三个键（不要用 CLI 绕过合规确认，确需替用户接受声明请用 `setup-wizard accept`）。

密钥特殊值：`"__CLEAR__"` 清除；含 `***` 或空串表示"不修改"。没有 `settings clear-key` 之类的命令——清除密钥的路径就是：

```powershell
aivideo-cli settings set --set api_key=__CLEAR__ --yes
```

返回保存后的完整设置（密钥仍为掩码）。

```powershell
aivideo-cli settings set --set ui_theme=dark --set auto_summarize_enabled=false --yes
```

```json
{"ui_theme": "dark", "auto_summarize_enabled": false, "api_key": "sk-abc***1234", "api_key_set": true}
```

### `settings providers`

`GET /api/providers`，内置总结服务商预设（公开信息，无密钥）。

### `settings search-providers`

`GET /api/search-providers`，联网检索服务商清单（公开信息，无密钥）。

### `settings templates`

`GET /api/summary-templates`。

```json
{"templates": [{"key": "general", "label": "通用总结", "description": "……"}]}
```

### `settings test [--json JSON] --yes-cost`

`POST /api/settings/test`，用草稿或已保存配置测试总结模型，会真实调用模型、**计费**。

```json
{"ok": true, "model": "deepseek-chat", "reply": "可用"}
```

### `settings test-search [--json JSON] --yes-cost`

`POST /api/settings/test-search`，测试联网检索配置，会发起真实检索请求。

```json
{"ok": true, "provider": "deepseek"}
```

### `settings test-asr [--json JSON] --yes-cost`

`POST /api/settings/test-asr`，提交一段极短静音 WAV 探测云端字幕鉴权，会占用少量额度。

```json
{"ok": true, "message": "云端字幕转写鉴权通过，已成功提交测试音频"}
```

### `settings test-vision [--json JSON] --yes-cost`

`POST /api/settings/test-vision`，测试画面语义模型，会真实调用模型。

```json
{"ok": true, "model": "qwen-vl-plus", "vision_supported": true, "reply": "……"}
```

若 `vision_model` 的 id 不含 `vl` / `vision` / `omni` / `gpt-4o` / `gemini` / `claude` 等视觉标记，响应仍为 `ok: true`，但会带
`vision_supported: false` 与中文 `warning`（「该模型可能不支持视觉理解」）；保存设置时 `PUT /api/settings`
也会在响应里附 `vision_warning`。警告不阻止保存，调用方必须转告用户确认模型是否支持图片输入。

四个 `settings test*` 命令都必须加 `--yes-cost`；`--json` 都是"草稿设置对象"，支持 `@文件` / `-`；不写库。

### `settings models [--json JSON]`

`POST /api/settings/models`，用草稿或已保存配置请求上游 OpenAI 兼容 `/models`，只列模型、不写设置。该命令不属于付费门禁，不需要 `--yes-cost`。

```json
{"ok": true, "models": ["deepseek-chat", "deepseek-reasoner"]}
```

请求体默认使用 `api_base` / `api_key`。要列画面语义服务商的模型时，改传 `vision_api_base` / `vision_api_key`
草稿（例如千问 DashScope 或其他 OpenAI 兼容地址），响应结构不变；服务端只对视觉草稿执行同样的 HTTPS/本机回环校验。

```json
{"values": {"vision_api_base": "https://dashscope.aliyuncs.com/compatible-mode/v1", "vision_api_key": "sk-..."}}
```

模型列表中的视觉模型按 `vl` / `vision` / `omni` / `gpt-4o` / `gemini` / `claude` 等 id 标记筛选；
不匹配的模型仍可选用，但设置向导与测试连接会提示「该模型可能不支持视觉理解」。

### `settings extension-token`

`POST /api/settings/extension-token`，生成一次性浏览器插件配对码。字段为 `token`：

```json
{"token": "<一次性配对码>"}
```

该值只在此响应出现一次，且**不在 CLI 的 `***` 脱敏范围内**：不要写入文件、日志或提交，也不要在输出里转述。配对成功后该码失效。

## 热词

### `terms get`

`GET /api/terms`。

```json
{"terms": ["视频信息提取台"], "count": 1}
```

### `terms set --yes`

`PUT /api/terms`，**覆盖**整个热词表。必须加 `--yes`，并提供 `--term`（可重复，支持多行）或 `--file`（每行一条）。上限 5000 条、单条 100 字符。

```json
{"ok": true, "terms": ["视频信息提取台", "说话人分离"], "count": 2}
```

### `terms add --yes`

`POST /api/terms/add`，追加去重；`--vid` 会同时加入该任务的关键实体名。必须加 `--yes`（会写热词表）。

```json
{"ok": true, "added": ["新词"], "added_count": 1, "terms": ["视频信息提取台", "新词"], "count": 2}
```

## 本地转写模型

本地字幕转写使用 faster-whisper large-v3-turbo（HF 仓库 `mobiuslabsgmbh/faster-whisper-large-v3-turbo`，约 1.6 GB）。首次转写时由后台自动下载，也可提前下载，避免首个任务等待。

### `models local-progress`

`GET /api/models/local/progress`，只读，不联网下载。返回 `status`（`idle`/`running`/`done`/`failed`）、`percent`、`downloaded_bytes`、`total_bytes`、`file`、`error`、`cancelled`、`ready`。

```json
{"status": "running", "percent": 45.0, "downloaded_bytes": 729000000, "total_bytes": 1621665983, "file": "model.bin", "files": [], "error": "", "cancelled": false, "ready": false, "started_at": "...", "finished_at": ""}
```

### `models local-download --yes`

`POST /api/models/local/download`，后台逐文件下载到本机 HF 缓存（网络下载）。必须加 `--yes`，缺则退出码 5 且零请求；正在下载时 409。取消以 `status=failed` + `cancelled:true` + `error=已取消下载` 收尾。

```json
{"ok": true, "started": true, "progress": {"status": "running", "percent": 0.0}}
```

### `models local-cancel`

`POST /api/models/local/cancel`，协作取消进行中的下载（逐文件分片检查，清理 `.incomplete` 残留）；没有下载时返回 `cancelled:false`，不算错误。

```json
{"ok": true, "cancelled": true, "progress": {"status": "running", "percent": 45.0}}
```

## 说话人模型

### `models status` / `models diarization`

`GET /api/models/diarization`。

```json
{"models": [{"key": "segmentation", "filename": "segmentation.onnx", "source": "https://...", "license": "MIT", "license_url": "https://...", "size_bytes": 1234567, "actual_bytes": 1234567, "installed": true, "path": "..."}], "dir": "...", "ready": true, "specs": [], "progress": {"status": "idle", "percent": 0.0, "downloaded_bytes": 0, "total_bytes": 0, "file": "", "files": [], "error": "", "started_at": "", "finished_at": ""}}
```

### `models progress`

`GET /api/models/diarization/progress`，返回 `status`（`idle`/`running`/`done`/`failed`）、`percent`、字节数、当前文件。

### `models download --yes --consent`

`POST /api/models/diarization/download`，下载说话人分离模型（网络下载）。两个旗标都必需：缺 `--yes` 先返回退出码 5（零请求）；有 `--yes` 但缺 `--consent` 返回退出码 2（表示未确认已阅读模型许可证）。正在下载时 409。

```json
{"ok": true, "started": true, "progress": {"status": "running", "percent": 0.0}}
```

## 首次设置向导

### `setup-wizard status`

`GET /api/system/setup-wizard`。

```json
{"completed": true, "privacy_accepted": true, "copyright_accepted": true}
```

### `setup-wizard accept`

`POST /api/system/setup-wizard`，一次写入两项声明：`privacy_accepted` 与 `copyright_accepted`。服务端还会同写 `setup_completed=True`，直接影响启动门禁（与 web 确认页一致）；这三键不能用通用 `settings set` 写入。这是代表用户接受法律声明，只在用户明确要求时执行。

```json
{"completed": true, "privacy_accepted": true, "copyright_accepted": true}
```

### `setup-wizard reopen`

`POST /api/system/setup-wizard/reopen`，写请求文件让桌面壳重新打开向导。

```json
{"ok": true}
```

## 技能注册

### `skill-install [--dest DIR] [--yes]`

把内置技能目录复制到用户级 Agent 技能目录，让 Kimi Code 等 agent 识别本软件。

- 源：源码态为 `<仓库根>\skill\aivideo-studio`；冻结态为安装根的 `skill\aivideo-studio`（随后探测 `_internal\skill\aivideo-studio`，兼容 PyInstaller onedir）。
- 目标：默认 `%USERPROFILE%\.agents\skills\aivideo-studio`；`--dest DIR` 可指定其它目录。
- 目标不存在：直接复制。目标已存在且内容相同：幂等成功，退出码 0。
- 目标已存在且内容不同：缺 `--yes` 退出码 5，提示覆盖需确认；加 `--yes` 后同步为源目录内容（删除源中不存在的旧文件）。
- 这是本地文件操作，不访问本机服务。

```powershell
aivideo-cli skill-install
aivideo-cli skill-install --dest D:\agents\skills\aivideo-studio
```

```json
{"installed": "C:\\Users\\<用户名>\\.agents\\skills\\aivideo-studio", "files": 3}
```

## 系统与外部 CLI 版本

### `system cli-updates`

`GET /api/system/cli-updates`，只读返回两个外部 CLI 的安装/版本/兼容性检查结果。
启动时后台异步检查并写入数据目录的 `cli-versions.json`，失败静默；本命令不安装、
不升级、不改配置，也不需要 `--yes`。

```powershell
aivideo-cli system cli-updates
```

```json
{"checked_at": "2026-12-05T00:00:00Z", "douyin": {"installed": true, "version": "1.0.12", "latest": "1.0.12", "update_available": false, "compatible": true, "install_url": "https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/douyin-open-cli-installation-guide.md", "supported_version": "1.0.12", "managed_version": "1.0.12", "install_in_progress": false}, "bili": {"installed": true, "version": "1.0.4", "latest": "1.0.4", "update_available": false, "compatible": true, "install_url": "https://github.com/qwerprog/bili-tools/releases/latest", "supported_version": "1.0.4", "managed_version": null, "install_in_progress": false}}
```

- 兼容基线是主版本 `1.x`（`>=1,<2`）。`compatible=false` 表示大版本越界；此时通道端点
  返回 503 与中文提示，提示用户安装 1.x 版本或等待软件更新，并回退手动粘贴链接导入。
- `update_available` 只来自缓存检查结果；没有缓存时为 `false`，语义仍是相对**最新版**。
- `supported_version` 是本软件锁定的支持版本；`managed_version` 是受控副本版本，
  无受控副本时为 `null`；`install_in_progress` 表示受控安装是否进行中。
- 受控安装只能由用户在界面点击“一键安装”触发：
  `POST /api/douyin/official/install`、`POST /api/bili/install`（进行中 409），
  进度用 `GET /api/douyin/official/install/progress` 与
  `GET /api/bili/install/progress` 轮询。下载必须通过 SHA256 校验，缺校验和或不匹配
  即失败关闭；只写 `%LOCALAPPDATA%\AIVideoStudio\external-cli\{douyin-open-cli|bit}`，
  不改写用户经 winget/官方渠道自装的副本。

## 全局视图与事件

### `entity-overview`

`GET /api/entity-overview`，全部已完成视频的实体按类型归并去重，附各类型跳转方式。

```json
{"types": {"person": {"某某": {"name": "某某", "videos": [{"id": "0123456789ab", "title": "标题"}], "url": "https://...", "source": "search"}}}, "jump_methods": {"person": "个人主页（视频来源平台的账号页……）"}}
```

### `events [--max-events N]`

`GET /api/app/events`，全局事件流（心跳 + 停机通知）。收到 `app_shutdown` 自动退出；`--max-events N` 收到 N 条退出。

```text
{"event":"app_shutdown","id":null,"data":{"reason":"shutdown"}}
```

心跳是 SSE 注释行 `: ping`，CLI 不输出。

### `api <METHOD> <PATH> [--json ...] [--query K=V] [--header K:V] [-o FILE]`

任意接口透传，用于尚未封装的路由或调试。**它不经过 `--yes`/`--yes-cost` 门禁**：不要用它绕过确认规则去执行删除、重处理、设置写入或付费调用。

```powershell
aivideo-cli api GET /api/videos
aivideo-cli api POST /api/videos --json '{"url": "https://..."}'
aivideo-cli api PUT /api/settings --json @settings.json
aivideo-cli api GET /api/search --query q=关键词 --query src=asr
aivideo-cli api GET /api/videos/0123456789ab/cover -o D:\out\cover.jpg
```

- `--json`：请求体，支持字面量、`@文件`、`-`（stdin）。
- `--query K=V`：可重复。
- `--header K:V`：可重复；不要用它覆盖 `X-App-Token`。
- `-o FILE`：GET 无请求体时流式下载；其它情况写响应字节并返回 `{"path","bytes","content_type"}`。
- 不加 `-o`：JSON 响应返回解析后的对象，非 JSON 返回文本。

停止服务请用 `stop --yes`（会先要求用户确认），或让用户通过系统托盘菜单「退出视频信息提取台」。
