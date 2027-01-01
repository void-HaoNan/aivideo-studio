# 视频信息提取台（AIVideoStudio）

**本地优先的视频信息提取工具**：把 B站、抖音、YouTube、X/Twitter 链接或本地视频、音频、图集，处理成字幕、画面文字、画面语义、说话人、AI 总结与可追问的知识条目，并导出为 Markdown / SRT / WebVTT / TXT。

字幕转写 · 画面 OCR · AI 总结 · 翻译 · 说话人分离 · 全文搜索 · 命令行自动化

| 项目 | 说明 |
|---|---|
| 桌面端版本 | 2.1.3 |
| 官方插件版本 | 2.1.2（独立版本号，[Edge 官方商店一键安装](https://microsoftedge.microsoft.com/addons/detail/kjigmjodcilfkbcbmiejgbhclifipgph)） |
| 运行平台 | Windows 10/11 x64 |
| 运行形态 | 本机 FastAPI 服务 + 系统浏览器界面 + 系统托盘；安装版附带独立命令行客户端 |
| 原创代码许可 | `GPL-3.0-or-later` |
| 源码仓库 | <https://github.com/void-HaoNan/aivideo-studio> |
| 默认数据位置 | 安装版 `%LOCALAPPDATA%\AIVideoStudio`；源码模式为 `<仓库根>` |

## 目录

- [产品简介](#产品简介)
- [界面预览](#界面预览)
- [功能总览](#功能总览)
- [安装](#安装)
- [快速开始](#快速开始)
- [外部 CLI](#外部-cli)
- [使用](#使用)
- [CLI 与 Agent Skill](#cli-与-agent-skill)
- [构建](#构建)
- [测试](#测试)
- [文档地图](#文档地图)
- [许可与第三方](#许可与第三方)
- [赞助](#赞助)
- [隐私与数据边界](#隐私与数据边界)

---

## 产品简介

视频信息提取台是一个单机应用：一个本机进程、一个 SQLite 数据库、一个回环端口，系统浏览器只承担界面。视频下载、音频抽取、抽帧、OCR、字幕转写、说话人分离、结果存储默认都在本机完成；云端能力（AI 总结、豆包云端转写、画面语义、联网检索）全部由用户自行配置密钥，未配置时不发起对应请求。

- **本地优先**：本地转写使用 faster-whisper `large-v3-turbo`，画面文字使用本地 RapidOCR，说话人分离使用本地模型。没有开发者账号体系、没有遥测、没有广告 SDK、软件自身没有自动更新，也没有开发者中转服务器（平台登录由外部 CLI 或本机浏览器 Profile 管理）。
- **云端可选**：云端能力分别配置、分别启用；本地功能不需要任何账号或密钥。
- **单机单实例**：重复启动会复用已有实例；端口被占用时在 `8000–8020` 内顺延，实际地址写入 `<数据目录>/runtime.json`。
- **可自动化**：安装版随包提供 `aivideo-cli.exe`，导入、等待、总结、翻译、导出、设置、模型与平台账号都能通过命令行完成；同一套能力以 Agent Skill 形式随包分发。

## 界面预览

**横屏视图（主界面 / 实体总览 / 播放与字幕）**

<table>
  <tr>
    <td colspan="2"><img src="docs/screenshots/01-main-ui.png" alt="主界面：素材预览、画面转写与 AI 总结" /></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/screenshots/09-entity-overview.png" alt="实体总览：按类型归类去重的实体清单与来源任务" /></td>
    <td width="50%"><img src="docs/screenshots/08-player-subtitles.png" alt="播放器与悬浮字幕效果" /></td>
  </tr>
</table>

**竖屏长图（AI 总结与追问 / 设置 / 任务列表）**

<table>
  <tr>
    <td align="center"><img src="docs/screenshots/02-summary-overview.png" width="133" alt="全文概要与章节速览" /></td>
    <td align="center"><img src="docs/screenshots/03-summary-chapters.png" width="134" alt="要点速览与关键结论" /></td>
    <td align="center"><img src="docs/screenshots/04-entities-actions.png" width="132" alt="关键实体与行动项" /></td>
    <td align="center"><img src="docs/screenshots/05-qa-dialog.png" width="132" alt="基于当前任务内容的追问对话" /></td>
    <td align="center"><img src="docs/screenshots/06-settings.png" width="147" alt="设置：处理方式、自动总结、下载画质、字幕与翻译" /></td>
    <td align="center"><img src="docs/screenshots/07-task-list.png" width="117" alt="统一高度的任务卡片列表" /></td>
  </tr>
</table>

## 功能总览

| 模块 | 能做什么 | 运行位置 |
|---|---|---|
| 导入 | B站、抖音、YouTube、X/Twitter 链接；本地上传；批量链接与分P/合集；图片、动图、实况照片 | 本机（抖音使用本机 Edge；B站优先用 bit 登录态，失败回退 yt-dlp；YouTube、X/Twitter 用 yt-dlp） |
| 字幕转写 | 本地 faster-whisper `large-v3-turbo`；可选豆包云端转写；热词表；SSE 实时上屏 | 默认本地；云端可选 |
| 画面文字 | 完整时间轴抽帧、场景检测、帧复用与去重、RapidOCR | 本机 |
| 画面语义 | 按“OCR 文本变化 + 帧间差异”选帧，交给视觉模型描述画面 | 云端视觉模型（可选） |
| 总结与追问 | 通用纪要、章节对齐、要点带 `[MM:SS]`、流式输出、基于当前任务内容的追问 | 云端 LLM（可选） |
| 翻译 | zh / en / ja / ko，后台作业、部分译文实时渲染、本机缓存 | 云端 LLM（可选） |
| 说话人 | pyannote 分割 + CAM++ 声纹嵌入；手动改名、撤销 AI 命名、按说话人过滤 | 本机模型（按需下载） |
| 播放与字幕 | 固定两行悬浮字幕、预览/全屏独立字号、背景不透明度、平滑滚动、译文联动 | 浏览器 |
| 检索与导出 | 跨任务搜索字幕、画面文字、画面语义、实体；导出 Markdown / SRT / WebVTT / TXT | 本机 |
| 平台账号 | 抖音与 B站的“我的作品 / 我的收藏”，收藏夹、分页、多选批量导入 | 检测并调用外部 CLI |
| 扩展与自动化 | MV3 浏览器插件、`aivideo-cli`、随包 Agent Skill | 本机 |

默认处理项为字幕转写与画面文字转写开启，画面语义与说话人分离关闭，任务完成后自动生成总结（可在设置中关闭以控制费用）。图片、动图、实况照片按真实素材清单分别处理，不会被拼成视频；纯音频文件自动跳过抽帧并标记为无画面模式。

## 安装

### 安装包

安装包由项目的 [Releases 页面](https://github.com/void-HaoNan/aivideo-studio/releases) 提供。安装器为每用户安装，默认目录 `%LOCALAPPDATA%\Programs\AIVideoStudio`，不需要管理员权限。

安装后会在开始菜单创建：

- 「视频信息提取台」：启动应用；
- 「视频信息提取台 停止服务」：安全停止后台服务；
- 「视频信息提取台 隐私政策」「第三方许可」「源码获取」：对应文档入口。

安装包已包含运行所需的主要组件，最终用户无需另装 Python、ffmpeg 或 yt-dlp：

- `AIVideoStudio.exe`：主程序与桌面壳；
- `aivideo-cli.exe`：命令行客户端；
- `yt-dlp.exe`：B站/YouTube/X(Twitter) 下载引擎；
- `ffmpeg.exe` / `ffprobe.exe`：转码、抽音频、抽帧；
- `web/`、`extension/`、`skill/aivideo-studio/`：Web 界面、浏览器插件与 Agent Skill；
- `THIRD_PARTY_BUNDLE/`、`docs/`：第三方许可、源码提供书与用户告知。

卸载时会询问是否保留用户数据；选择删除会连同任务数据库、媒体与缓存一起移除。

### 源码运行

前置条件：

- Windows 10/11 x64；
- Python 3.12；
- `ffmpeg`、`ffprobe`、`curl` 在 `PATH`；
- Microsoft Edge（仅抖音导入需要）；
- Node.js（仅前端夹具测试需要，运行软件不需要）。

```bat
cd /d <仓库根>
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.clean.txt
```

源码模式有两个启动入口：

- **纯服务入口**：`.venv\Scripts\python.exe run_server.py`。只启动本机服务，不含托盘、启动提示窗和首次设置向导，也不自动打开浏览器；适合开发调试与脚本调用。
- **完整桌面入口**：双击 `<仓库根>\一键启动.bat`，或执行 `.venv\Scripts\python.exe packaging\desktop_launcher.py`。提供启动提示窗、单实例复用、系统托盘、首次设置向导与安全停止。

需要桌面快捷方式时，在仓库根执行：

```bat
.venv\Scripts\python.exe packaging\make_shortcuts.py
```

该命令生成或刷新「启动视频信息提取台.lnk」与「停止视频信息提取台.lnk」；`--verify` 只做只读校验。

`requirements.clean.txt` 默认是 CPU-only 变体，CUDA 12 依赖在文件内的注释块中按需启用。PySide6 用于首次设置向导；缺少界面组件时程序回退到浏览器设置页，主功能不受影响。发布构建要求构建机具备 PySide6，详见[构建](#构建)。

## 快速开始

### 首次设置向导

桌面入口首次启动会进入五页设置向导；纯服务入口不包含向导，可在浏览器设置页完成确认。具备 PySide6 时为原生向导，缺少界面组件时回退浏览器设置页。向导与本机 Web 界面使用同一套设计令牌，配色和控件风格一致：

| 页面 | 内容 | 是否可跳过 |
|---|---|---|
| 欢迎与合规 | 隐私说明与版权声明的两项勾选；两项都勾选后才能继续 | 否 |
| 组件与下载 | 说话人分离模型、本地转写模型、Microsoft Edge 官方商店浏览器插件一键安装、外部 CLI 行；显示下载/安装进度，可取消与重试 | 可跳过，使用默认状态 |
| 处理偏好 | 本地/云端转写引擎、自动总结、说话人分离、画面文字识别、画面语义 | 可跳过，写入默认值 |
| 云服务（可选） | 四组可写配置：AI 总结（DeepSeek，默认 provider=deepseek）、豆包云端转写、千问画面语义（含 OpenAI 兼容 base_url、模型下拉与获取模型列表）、DeepSeek 搜索 API；每组带教程按钮 | 可跳过 |
| 完成 | 本次选择的摘要；完成后进入主界面 | — |

除合规页外，各页都可以跳过并使用默认值。向导完成状态写入本机设置 `setup_completed`；未完成时不会自动进入主界面。之后可从系统托盘「设置向导」重新打开，或在「设置 → 本机环境 → 设置向导」中重开。合规确认状态只保存在本机，不联网校验；确认前创建任务会被拒绝。

### 首次导入

1. 在顶部输入框粘贴 B站/抖音/YouTube/X 链接或本地文件路径，点击「导入」；也可以展开「从抖音账号导入」「从 B站账号导入」选择作品/收藏，或用「批量 / 分P」一次提交多条链接。
2. 选择本次处理项（字幕转写、画面文字、画面语义、说话人分离）。默认处理项来自设置；新任务完成后默认自动生成总结。
3. 在任务列表查看下载、转写、抽帧与总结进度；任务行会实时显示当前阶段，详情栏可查看字幕、画面文字、画面语义、实体与总结。
4. 对完成的任务生成总结、追问、翻译或导出；未选任务时导出按钮禁用。

### 云端服务与教程

云端能力全部可选，未配置密钥时不发起对应请求。首次设置向导的「云服务」页可以直接填写四组配置，也可以随时在「设置 → 模型与 API」修改：

| 能力 | 默认服务商 / 地址 | 保存的设置键 |
|---|---|---|
| AI 总结、追问与翻译 | DeepSeek，`https://api.deepseek.com/v1`；也可选其他 OpenAI 兼容服务商 | `provider`、`api_base`、`model`、`api_key` |
| 云端字幕转写 | 火山引擎豆包，资源 ID 默认 `volc.seedasr.auc` | `asr_doubao_key`、`asr_doubao_resource_id` |
| 画面语义 | 千问 DashScope，`https://dashscope.aliyuncs.com/compatible-mode/v1`；可切换 OpenAI 兼容服务 | `vision_provider`、`vision_api_base`、`vision_model`、`vision_api_key` |
| 联网检索 | DeepSeek 官方搜索 API | `search_provider`、`search_api_key` |

画面语义的模型下拉支持「获取模型列表」。软件按模型 ID 中的 `vl` / `vision` / `omni` / `gpt-4o` / `gemini` / `claude` 等标记筛选视觉模型；千问或 OpenAI 兼容服务下优先自动选中 `qwen-vl-plus`，其次 `qwen-vl-max`、`qwen3-omni-flash`。不匹配这些标记的模型仍可选择，但会明确提示「该模型可能不支持视觉理解」，保存或测试连接时同样会给出提醒。

主设置与首次向导共用 `vision_provider`：`qwen` 表示千问 DashScope，`openai` 表示其他 OpenAI 兼容服务。两处都支持选择服务商、编辑 API 地址、获取并选择视觉模型；切换服务商不会覆盖用户当前模型，保存后重新打开任一界面都会读取同一份配置。旧配置缺少该键时按 API 地址推断，不会清空原设置。

界面控件沿用同一组设计令牌：按钮高度、卡片间距、强调色、轨道与焦点样式保持一致。外部 CLI 下载使用原生进度语义，总大小未知时显示不确定进度，已知后显示真实百分比；设置页不透明度与播放器音量共用 range 轨道、滑块和键盘焦点交互，Qt 向导采用对应的视觉与状态表现。

每组配置右侧的「教程」按钮用系统默认浏览器打开本地教程页 [docs/tutorials/cloud.html](docs/tutorials/cloud.html) 的对应章节（`#deepseek`、`#doubao`、`#qwen`、`#search`、`#extension`）。教程页是纯静态 HTML，不加载脚本或统计代码。密钥只保存在本机，界面与日志不会回显明文。

### 停止服务

托盘菜单包含「打开界面」「打开日志」「设置向导」「退出视频信息提取台」四项。关闭浏览器窗口不会停止后台服务。停止方式：

- 右键系统托盘图标 →「退出视频信息提取台」；
- 开始菜单 →「视频信息提取台 停止服务」；
- 命令行 `aivideo-cli stop --yes`；
- `AIVideoStudio.exe --stop`。

以上入口都先走 HTTP 优雅停机，向已打开的页面广播 `app_shutdown` 终态事件，再兜底结束进程树。`stop` 是破坏性操作，命令行缺少 `--yes` 时退出码 5 且不发出请求。

## 外部 CLI

抖音与 B站的账号通道依赖两个**外部独立维护的工具**。本软件只检测、调用它们，不修改平台数据，不随包再分发，也不代用户登录：

| 工具 | 维护方 | 用途 | 与本软件的关系 |
|---|---|---|---|
| `douyin-open-cli` | 抖音开放平台（官方） | 自有作品、收藏的只读发现；OpenAPI 令牌授权 | 检测、调用；不随包分发 |
| `bit`（bili-tools） | 社区项目 qwerprog（非 B站官方） | 自有作品、收藏夹、观看历史、稍后再看、链接解析；可按登录态下载 | 检测、调用；不随包分发 |

两个通道的列表能力都只负责“选片”。取到作品链接后，媒体仍由本机的下载管线获取：

- **抖音**：官方 CLI 没有媒体直链或下载能力，媒体由本机 Edge 管线获取；
- **B站**：优先用 `bit` 的登录态下载高画质，不可用时回退 yt-dlp；
- **YouTube**：使用 yt-dlp。
- **X/Twitter**：使用 yt-dlp，支持 `x.com` 与 `twitter.com` 的推文视频链接（含 `/i/status/` 形式）；需要登录才能观看的内容可在 `config.json` 的 `download.cookies_from_browser` 填入本机浏览器（如 `edge` / `chrome`）复用登录态。

未安装、未登录、版本不兼容或调用失败时，都可以继续手动粘贴视频链接导入，转写与总结管线不受影响。

### 国内网络镜像与回退顺序

模型与 GitHub 资产下载默认走国内可访问的镜像；所有镜像只改变下载路由，不改变完整性校验：

- **Hugging Face 模型 / 快照**：说话人分离 ONNX 模型与 faster-whisper 本地转写快照默认使用 `https://hf-mirror.com`。设置环境变量 `HF_ENDPOINT` 可覆盖，例如企业内网镜像；空值或未设置时回到默认镜像。文件地址按 `huggingface.co` → `HF_ENDPOINT` 重写，SHA256 校验仍然强制。
- **B站 bit 包**：GitHub Release 直连失败后回退到 `https://ghproxy.net/https://github.com/...`。下载顺序固定为 direct → ghproxy；空文件或非 ZIP 内容（包括 HTTP 200 的网络错误页）会继续尝试下一来源。校验和来源也按同样顺序回退，最终仍必须通过 SHA256 校验，校验和缺失或不匹配一律失败关闭。
- **抖音官方 CLI**：使用抖音 CDN（`lf-aihub.douyinpic.com`）直连，不经过 ghproxy；校验和规则与 bit 相同。
- **失败关闭**：镜像返回错误、空文件或错误内容都不会被当作成功；旧受控副本保持可用。

### 平台账号与外部 CLI 更新

**一键安装与受控副本**：平台账号卡和首次设置向导的「组件与下载」页提供同一套“一键安装”按钮，只安装本软件锁定的**支持版本**（抖音 `1.0.12`、B站 `1.0.4`），写入独立受控目录：

```
%LOCALAPPDATA%\AIVideoStudio\external-cli\douyin-open-cli
%LOCALAPPDATA%\AIVideoStudio\external-cli\bit
```

- 下载必须通过 SHA256 校验；缺少校验和、校验不匹配、下载中断或解压失败都视为安装失败，保留旧版本，不替换可执行文件。
- 应用更新时只在受控副本版本不等于锁定版本时后台自动更新这份**受控副本**；用户经 winget 或官方渠道自行安装的副本绝不会被静默改写，只提示可一键切换到支持版本。
- 安装进行中再次请求返回 409；界面转为轮询进度，不重复启动下载。按钮显示下载、安装、完成、失败四种状态，失败可重试；每行有「刷新」按钮重新读取版本检查结果。
- 未安装时仍展示官方链接与安装命令：抖音按[官方安装指南](https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/douyin-open-cli-installation-guide.md)获取；B站可执行 `winget install QwerProg.bili-tools`，或按 <https://github.com/qwerprog/bili-tools> 自行安装。
- 安装与扫码授权始终由用户本人完成；本软件**不代登录**，也不读取或记录外部 CLI 的凭据文件（B站 `bit` 的登录态保存在 `%APPDATA%\bit\cookies.json`，本软件不读取该文件）。

**统一切换流程**（由应用前端执行，同账号或换账号都适用）：

1. 用户确认会清除当前外部 CLI 的本机凭据；
2. 调用对应平台的 `logout`；
3. 调用 `login/begin` 获取新的二维码；
4. 用户本人扫码；
5. 调用 `login/complete`；
6. 刷新 `status`，确认新的 `account_id`。

抖音对应 `POST /api/douyin/official/logout`、`POST /api/douyin/official/login/begin`、`GET /api/douyin/official/login/complete`；B站对应 `POST /api/bili/logout`、`POST /api/bili/login/begin`、`GET /api/bili/login/complete`。命令行侧为 `aivideo-cli douyin logout --yes`、`aivideo-cli bili logout --yes`，抖音另有 `aivideo-cli douyin login-begin` / `login-complete`；B站扫码由应用前端直接调用上述接口。两个 `logout` 都是破坏会话操作，缺少 `--yes` 时退出码 5 且不会发出任何请求。

**启动检查**：应用启动时由 lifespan 起后台 daemon 线程检查两个平台的最新版（固定超时，失败静默，不阻塞启动），结果写入 `<数据目录>/cli-versions.json`。抖音官方 CLI 的冷启动在本机可能需要数秒，应用另外把上次成功的安装与登录状态保存到 `<数据目录>/cache/douyin-official-status.json`（不含令牌）；重启后先显示该结果并后台刷新，不再让首屏一直停在“正在检查”。退出登录会同时清除这份状态缓存。

只读端点 `GET /api/system/cli-updates`（CLI：`aivideo-cli system cli-updates`）返回：

- `checked_at`，以及两个平台各自的 `installed`、`version`、`latest`、`update_available`、`compatible`、`install_url`；
- `supported_version`（锁定的支持版本）、`managed_version`（受控副本版本，无受控副本时为 `null`）、`install_in_progress`。

「本机环境」页的平台账号卡会显示安装、登录、版本与兼容状态；有新版时提示“新版可用”，大版本越界时给出红色不兼容提示。

**兼容基线**：两个通道只支持主版本 `1.x`（`>=1,<2`）。检测到大版本越界时，`works`、`folders`、`fav` 等读取端点返回 503 与中文提示，`status` 仍返回 200 并用 `compatible` 与 `hint` 说明不兼容；此时按提示安装 `1.x` 版本或等待软件更新，并回退到手动粘贴链接导入。

### 下载浏览器（抖音）

抖音的“发现”和“下载”使用两套互不通用的会话：

- 官方 CLI 的 OpenAPI 令牌**不能**转换成 `douyin.com` 网页 Cookie，因此不能用 CLI 授权自动登录下载浏览器；
- 媒体通道使用 `<数据目录>/browser_profile` 下的独立浏览器 Profile。首次在「从抖音账号导入」卡片或「平台账号」卡点击「登录浏览器」，在弹出的 Edge 中完成一次登录即可，登录态保存在本机并长期有效，无需重复登录；
- 「官方 CLI 授权」和「下载浏览器：未登录/已登录」是两行独立状态，互不影响；行尾刷新按钮可重新检测，已登录时也允许再次打开浏览器换号；
- 登录状态只读取 Profile 中 `sessionid` / `sessionid_ss` 的 host/name 是否存在，**不读取 Cookie 值**；查询前会复制数据库到临时文件，避免与正在运行的 Edge 争锁；
- 不想保留抖音登录态时，可退出应用后删除 `browser_profile` 目录。

## 使用

### 导入

- **单条与批量**：单条链接直接导入；批量导入一次最多 50 条，支持粘贴多行链接或从文件读取。
- **分P与合集**：B站分P/合集先解析为只读清单，勾选后批量导入。
- **平台链接**：B站、抖音、YouTube、X/Twitter；简介从元数据读取并清洗。抖音通过 Playwright 驱动本机 Edge，保留人工登录/验证码提示；页面标题与简介随清单回传，优先于分享口令。
- **B站画质**：默认 `720p`，设置中可选 480P / 720P / 1080P / 1080P60 / 4K。本机已安装并登录 `bit` 时优先用其登录态下载高画质并混流；当前视频不支持所选画质时，按 `4k → 1080p60 → 1080p → 720p → 480p → 360p` 逐级回退到可用画质。全部失败或 `bit` 不可用时回退 yt-dlp，任务阶段栏会记录实际画质与回退说明。
- **本地文件**：可直接选择绝对路径，或拖入浏览器后由 `/api/uploads` 流式落盘；单文件上限 8 GiB。纯音频（mp3 / m4a / flac / wav）自动跳过抽帧并标记为“纯音频模式（无视频画面）”。
- **图片 / 动图 / 实况**：静态图编号 `图N`，动图/实况编号 `动图N`，各自独立排序；动图以代表帧参与 OCR 与画面语义；实况照片的首帧作为图片，附属视频单独播放；实况有音轨且开启字幕转写时，按片段独立转写并映射回对应素材。

#### 双平台“我的作品 / 我的收藏”

抖音与 B站使用同一套账号导入交互：

- **只读发现**：抖音官方 CLI 用 OpenAPI 令牌，B站 `bit` 用自身登录态；两者都只读取自有作品与收藏，不创建任务、不写平台数据；
- **收藏夹与分页**：B站通过下拉选择收藏夹，按页码翻页；抖音按游标翻页（`next_max_time`，原样回传，不换算单位）；
- **多选批量导入**：列表支持全选与多选，按所选作品批量导入，导入后仍走正常的下载、转写与总结管线；
- **原始链接**：每个条目保留原始作品链接，可复制后手动粘贴导入；任何通道不可用时，这条路径始终可用。

### 播放与字幕

- **固定两行**：悬浮字幕高度恒定。有译文时第一行原文、第二行译文；**没有译文时第二行优先显示下一句原文**（无下一句时当前原文最多两行折行）。字幕条宽度约为画面宽度的 96%，按视频实际画面区域自适应不同分辨率。
- **字号分别可调**：预览窗口字号 `subs_font_size` 默认 15（范围 12–28），全屏字号 `subs_font_size_fullscreen` 默认 25（范围 12–48）；两项独立保存、独立生效。
- **背景不透明度**：`subs_bg_opacity` 默认 62%（范围 0–100）。
- **溢出只做平滑滚动**：不提供其它溢出模式。采用“开头停留 → smoothstep 缓动 → 结尾停留”的三段曲线，滚动速度按阅读规范封顶 20 字符/秒；超出可读速度时自动切为静态分段，保证每段完整可读。暂停时字幕保留，滚动冻结。
- **译文联动字幕**：打开「译文」会自动打开悬浮字幕；关闭字幕不影响译文开关的独立状态。控制条上的「译文 / 字幕」只对当次打开的任务生效，下次打开按设置中的默认开关恢复。
- **后台翻译作业**：翻译请求立即返回快照，前端轮询获取进度；按钮显示“翻译中 x/y 段”，部分译文实时渲染。完成、失败、无需翻译（无字幕、语种未识别、已是目标语言）与命中本机缓存都有明确提示。
- **设置实时生效**：保存字号、全屏字号与背景不透明度后，当前已打开的字幕立即应用，不会改变用户手动选择的译文/字幕开关。

### 设置

设置分为四页，保存统一走 `PUT /api/settings`，由服务端按 `db.DEFAULT_SETTINGS` 逐键校验；未知键返回 400。密钥留空表示保持原值，值 `__CLEAR__` 表示清除。

| 页面 | 主要内容 |
|---|---|
| 常规 | 默认处理方式与四项处理开关、自动总结、说话人自动命名、单任务 Token 上限、下载画质、字幕与翻译、主题外观 |
| 模型与 API | AI 总结模型、字幕转写模型（本地/豆包）、画面处理模型、联网搜索模型；各自的地址、模型与密钥 |
| 本机环境 | 本机能力体检、说话人模型下载、存储统计与清理、平台账号、设置向导 |
| 赞助与插件 | 自愿赞助入口、插件配对、停止服务说明 |

字幕与翻译的六项设置：

| 键 | 含义 | 默认与范围 |
|---|---|---|
| `translate_target_language` | 译文目标语言 | `zh`，可选 zh / en / ja / ko |
| `translate_default_on` | 打开任务时默认显示译文 | 关闭 |
| `subs_default_on` | 打开任务时默认显示悬浮字幕 | 关闭 |
| `subs_font_size` | 预览窗口字幕字号 | 15，12–28 |
| `subs_font_size_fullscreen` | 全屏字幕字号 | 25，12–48 |
| `subs_bg_opacity` | 字幕背景不透明度 | 62，0–100 |

已废止的 `subs_overflow` 会被忽略并在数据库迁移时清除；溢出处理固定为平滑滚动。设置页对总结、字幕转写、画面语义与搜索的连通性测试都会发起一次真实请求，界面会提示可能产生少量费用。

#### 转写设备与显卡适配

本地字幕转写支持 `asr_device` 设置（设置 → 模型与 API → 字幕转写模型 → 转写设备），默认 `auto`：

| 取值 | 行为 |
|---|---|
| `auto` | 先验证显卡：设备数 → cuBLAS/cuDNN 运行库可加载 → ctranslate2 能枚举 CUDA 计算类型。全部通过才用 GPU/float16，否则自动使用 CPU/int8，并在环境页与任务状态里说明原因 |
| `cpu` | 始终使用 CPU/int8，不探测 GPU；适合无独显、旧驱动或追求稳定性的机器 |
| `cuda` | 强制使用 GPU。验证不通过、模型加载失败或转写阶段 CUDA 报错时直接给出可操作错误，**不会**悄悄回退 CPU |

`auto` 仍保留加载阶段与转写阶段两道 CPU 兜底：显卡通过验证但实际初始化或解码失败（常见于新架构、显存不足）时，会改用 CPU/int8 重试并记录 `device_fallback_from` / `device_fallback_reason`。`cuda` 是显式强制选项，因此不做静默回退；需要容错请用 `auto`。

不同显卡的适配建议：

- **无 NVIDIA 显卡 / 核显**：保持 `auto`（会自动用 CPU）或显式选 `cpu`，不要选 `cuda`。
- **较旧的 NVIDIA 显卡（如 GTX 10 系、部分 Pascal）**：`auto` 只会在运行库与计算类型都验证通过时启用 GPU；旧卡通常不支持 float16 加速，验证失败会自动用 CPU，比强开 GPU 更稳。
- **较新的 NVIDIA 显卡（含 Blackwell）**：需要与显卡驱动匹配的 CUDA/cuDNN。若环境页提示“CUDA 运行库缺失”或“无法加载计算类型”，先更新显卡驱动并安装匹配的 cuBLAS/cuDNN；仍不可用时用 `cpu` 完成任务。
- **多卡 / 显存紧张**：当前只使用默认 CUDA 设备；显存不足导致转写失败时，`auto` 会回退 CPU，`cuda` 则明确报错。

设置页「本机环境 → 本机能力体检」的 GPU 行按验证结果三档着色：绿色表示 GPU 可用且当前使用 GPU（或已主动选择 CPU），黄色表示 CUDA 不可用、已自动使用 CPU 并附带原因，红色表示强制 `cuda` 但验证失败、转写会直接报错。

### 浏览器扩展

- Manifest V3，权限仅 `activeTab` 与 `storage`；申请的本机访问范围为 `127.0.0.1` / `localhost`，并按支持的平台申请对应页面权限；不申请浏览历史权限。
- **官方商店一键安装（推荐）**：已正式上架 Microsoft Edge 官方扩展商店（[点击前往安装](https://microsoftedge.microsoft.com/addons/detail/kjigmjodcilfkbcbmiejgbhclifipgph)），支持商店自动更新、无需开启开发者模式；首次设置向导的「组件与下载」页与主程序「设置 → 赞助与插件」均提供「前往安装」快捷入口，点击自动打开浏览器直达商店安装页。
- 主程序「设置 → 赞助与插件 → 插件配对」生成一次性配对码；插件弹窗填写服务地址、自动探测端口并完成配对。配对码只显示一次，成功后服务端签发独立 Bearer 并绑定扩展 Origin，配对码随即失效。
- 端口探测覆盖 `8000–8020`，并回退到 `8080`、`8081`、`8888`、`9000`；手动保存地址前会请求 `/healthz` 校验服务身份。
- 弹窗展示最近任务状态与当前页处理徽标，主题与强调色跟随主程序；扩展图标与主程序玻璃品牌一致。
- 在支持的视频页可直接提交当前页，按预设选择处理项；会产生费用的选项首次开启需确认。已存在的任务不会重复创建，可按新配置一键重新处理。

### 快捷键

| 快捷键 | 作用 |
|---|---|
| `Space` | 播放 / 暂停 |
| `←` / `→` | 快退 / 快进 5 秒（图片任务为切换素材） |
| `J` / `K` | 上一条 / 下一条字幕 |
| `[` / `]` | 降低 / 提高播放倍速 |
| `Ctrl+K` | 打开全局搜索 |
| `Esc` | 关闭对话框 |

## CLI 与 Agent Skill

### 命令行客户端

安装版为 `aivideo-cli.exe`（不写入 `PATH`，使用完整路径），源码态为 `packaging/aivideo_cli.py`。两种形态的命令、参数与输出一致。命令默认访问本机服务；显式 `--base-url` 或环境变量 `AIVIDEO_BASE_URL` 可指向远程，但 CLI 不会向非回环地址发送令牌。

成功时 stdout 输出 `{"ok": true, "data": ...}`；失败时 stderr 输出 JSON，包含 `error` 与 `exit_code`，并视情况带 `status`、`body`。事件流（`videos watch`、`events`、`--stream`）每行一个 JSON 对象。令牌在输出中统一脱敏为 `***`。

| 命令组 | 用途 |
|---|---|
| `status` / `health` / `info` / `environment` | 服务状态、健康检查、系统信息、本机能力体检 |
| `parse` / `playlist` / `upload` | 链接预览、合集/分P预览、本地上传 |
| `videos` | 任务列表与详情、添加、批量、暂停/继续、重跑、删除、事件流、抽帧与素材、总结、追问、翻译、实体链接、说话人、导出 |
| `search` / `entity-overview` / `events` | 跨任务搜索、实体总览、全局事件流 |
| `settings` | 读取/保存设置、服务商、模板、连通性测试、插件配对码 |
| `terms` | 热词表读取、覆盖、追加 |
| `models` | 说话人模型与本地转写模型的状态、下载、进度、取消 |
| `storage` | 存储占用与媒体清理 |
| `douyin` / `bili` | 两个平台账号的只读发现与退出；抖音另有扫码登录 |
| `system` | 外部 CLI 版本与兼容性检查（只读） |
| `setup-wizard` | 向导状态、接受声明、重开向导 |
| `api` | 直接访问任意接口（方法、路径、查询、请求头、JSON、下载） |
| `stop` / `skill-install` | 停止服务、注册 Agent Skill |

安全门由 CLI 在发请求前执行：

- 破坏性或写入型操作必须加 `--yes`（删除、重跑、继续、清空追问、撤销说话人、清理存储、写设置/热词、下载模型、停止服务、退出平台账号；`skill-install` 仅在覆盖内容不同的目标时需要）；缺少时退出码 5，且不会发出该操作请求。
- 真实云端调用必须加 `--yes-cost`（生成总结、追问、翻译、刷新实体链接、连通性测试）；缺少时退出码 5。
- `videos add`、`videos batch`、`upload` 默认 dry-run：`add`/`batch` 会调用 `POST /api/parse` 生成只读预览，`upload` 只在本地校验文件；三者都不创建任务，退出码 0。
- 超长视频命中人工确认时退出码 4，stderr 带 `task_id` / `task_ids`；需要用户决定后再执行 `videos continue <id> --yes`。

| 退出码 | 含义 |
|---|---|
| 0 | 成功，读取 stdout 的 `data` |
| 1 | 接口错误（4xx / 5xx） |
| 2 | 用法错误（参数、JSON、缺少必需项） |
| 3 | 服务发现或连接失败 |
| 4 | `awaiting_confirm`：超长视频待人工确认 |
| 5 | 缺少 `--yes` 或 `--yes-cost` |
| 130 | 被 Ctrl+C 中断（stderr 的 `exit_code` 同为 130） |

### Agent Skill

安装版在安装根包含 `skill\aivideo-studio`（安装器把随包的 `_internal\skill\aivideo-studio` 复制到安装根；CLI 同时兼容 `_internal\skill` 旧布局）。源码态为 `<仓库根>\skill\aivideo-studio`。

让 Agent 发现本 Skill：

```bat
"%LOCALAPPDATA%\Programs\AIVideoStudio\aivideo-cli.exe" skill-install
```

该命令把技能目录复制到用户级技能目录 `%USERPROFILE%\.agents\skills\aivideo-studio`。源码态等价命令为 `.venv\Scripts\python.exe packaging\aivideo_cli.py skill-install`；`--dest DIR` 可指定其它技能目录。目标已存在且内容相同则幂等成功，内容不同时需加 `--yes` 覆盖。

Skill 覆盖导入、等待与重连、总结、追问、翻译、导出、设置、模型、存储与平台账号的完整操作流程，并附带命令、API 与外部 CLI 三份参考文档（见[文档地图](#文档地图)）。CI 或 Agent 可以完全通过 `aivideo-cli` 操作本软件，不需要驱动浏览器界面。

## 构建

构建在仓库根执行，默认 CPU-only。发布构建的流程是：生成源码提供书 → PyInstaller → 收集第三方许可 → 产物完整性审核 → 编译安装器。

```bat
set AIVIDEO_CPU_ONLY=1
python packaging\make_source_offer.py --repo-url https://github.com/void-HaoNan/aivideo-studio --version 2.1.3 --commit <40 位 commit> --tag v2.1.2
pyinstaller --noconfirm --clean packaging\ai_video_studio.spec
.venv\Scripts\python.exe packaging\collect_notices.py --dist dist\AIVideoStudio --strict
.venv\Scripts\python.exe packaging\audit_dist.py --dist dist\AIVideoStudio
"%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" packaging\installer.iss
```

- **CPU-only 默认**：`AIVIDEO_CPU_ONLY` 默认开启；设为 `0` 才构建 CUDA 变体。CPU-only 会剔除 `nvidia-*` 轮子、NVIDIA 命名空间与散落的 CUDA/cuDNN DLL，GPU 组件不混入同一个安装包。CUDA 变体显式收集构建机已安装的 `nvidia/*` 运行库（cuBLAS/cuDNN/nvrtc/cudart，约 2GB）与 ctranslate2 自带 DLL，安装后无需另装 CUDA 即可在受支持的 NVIDIA 显卡上启用 GPU 转写；安装包体积相应增大。
- **三个可执行入口**：spec 构建主程序 `AIVideoStudio.exe`、`yt-dlp.exe` 与 `aivideo-cli.exe`，三者共享 `_internal`；`aivideo-cli` 使用独立 Analysis 与隐藏导入。
- **发布门禁**：发布构建要求构建机安装 PySide6（首次设置向导），并要求 `SOURCE_OFFER.md` 已生成且不含占位符；缺失时构建失败，只有显式关闭门禁的本地非发布构建可以跳过。
- **随包工具**：`packaging/vendor_tools.py` 从构建机定位 ffmpeg/ffprobe，记录版本、来源、SHA-256 与许可义务到 `vendor_binaries.json`；缺工具时构建直接失败。RapidOCR 的 `config.yaml` 与 ONNX 模型显式收集。
- **许可收集**：`collect_notices.py --dist ... --strict` 生成 `THIRD_PARTY_BUNDLE/`（含 GPL/LGPL 全文）、`compliance_report.json` 与 `SOURCE_OFFER.md` 副本；发现违规、缺许可或缺少有效源码提供书时以退出码 2 阻断发布。
- **源码提供书**：`make_source_offer.py` 缺真实仓库 URL 时以退出码 2 失败；缺少 commit/tag 时写入占位符，`--strict` 会继续阻断。该文件同时进入包根、安装目录与 `docs/`。
- **安装器**：每用户安装、中文界面、停止快捷方式、卸载前安全停止、卸载时询问是否保留用户数据；`THIRD_PARTY_BUNDLE/MANIFEST.json` 缺失时 Inno 编译失败。

### 产物完整性审核

`audit_dist.py` 按清单逐项检查构建产物，当前清单 41 项，缺任一项即阻断：

- `dist` 根三个可执行入口：`AIVideoStudio.exe`、`yt-dlp.exe`、`aivideo-cli.exe`；
- `_internal/web/` 的页面、脚本、样式、品牌图与两张赞赏图片；
- `_internal/extension/` 的 manifest、弹窗、Service Worker、内容脚本、站点/预设脚本与四个图标；
- `_internal/skill/aivideo-studio/` 的 `SKILL.md` 与非空 `references/`；
- faster-whisper 的 VAD 模型；
- RapidOCR 的 `config.yaml` 与 ONNX 模型；
- ffmpeg / ffprobe（按包内清单记录的实际文件名核对）；
- Qt 的 `platforms/qwindows.dll`（未带 PySide6 时记 `SKIP`）；
- 启动图标；
- `LICENSE`、`PRIVACY.md`、`THIRD_PARTY_NOTICES.md`、`SOURCE_OFFER.md`、第三方清单与 GPL/LGPL 许可全文。

退出码 `0` 表示全部通过，`2` 表示存在阻断级缺失；`--json` 可输出逐项报告。

### 发布门禁与自检

`packaging/release_gate.py` 按顺序执行：

```
build → audit → start → health → self_check → stop
```

即构建、检查随包 Skill 与产物完整性、启动服务、等待 `/healthz`、执行 `--self-check`、最后只用 `--stop` 路径停止进程。任一步失败都会阻止后续步骤，并保证走官方停止路径收尾。

构建产物自检：

```bat
dist\AIVideoStudio\AIVideoStudio.exe --self-check --self-check-out dist\selfcheck.json
```

自检会导入 `av`、`faster_whisper`、`onnxruntime`、`rapidocr_onnxruntime`，检查 RapidOCR 的配置与模型，并确认 `ffmpeg`、`ffprobe`、`yt-dlp` 在随包 `PATH` 上；任一失败返回非 0。

## 测试

全量测试使用 `unittest`，命令与 `CONTRIBUTING.md` 一致：

```bat
.venv\Scripts\python.exe -m unittest discover -s tests -t .
```

测试使用临时 SQLite 与临时目录；`tests/__init__.py` 有进程级离线守卫，非回环网络直接拒绝。前端行为测试用 Node 的 `vm` 加载真实 `web/app.js` 与最小 DOM 夹具，不需要 npm 安装；未安装 Node 时相关用例跳过。具体用例数量以运行输出为准，本文不写死。

需要注意测试的真实性边界：API、流水线、前端行为测试是真实执行；打包测试主要是源码字符串与纯函数断言，产物审核测试使用临时假 `dist` 夹具，UI 布局测试是 CSS 正则断言。自动化套件不包含安装/升级/卸载、干净机器依赖、真实两进程锁竞争或商店审核，因此“测试全绿”不能单独替代发布形态验收。

## 文档地图

| 文档 | 内容 |
|---|---|
| [PRIVACY.md](PRIVACY.md) | 隐私政策、数据存储位置、外部调用范围与删除方式 |
| [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) | 第三方组件、模型与许可义务清单 |
| [THIRD_PARTY_BUNDLE/MANIFEST.json](THIRD_PARTY_BUNDLE/MANIFEST.json) | 随包分发的组件版本与许可快照 |
| [TRADEMARK.md](TRADEMARK.md) | 名称、图标、GPL 与商业授权边界 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 贡献流程、贡献授权条款与提交前检查 |
| [packaging/SOURCE_OFFER.md](packaging/SOURCE_OFFER.md) | GPL/LGPL 组件的源码获取说明 |
| [skill/aivideo-studio/SKILL.md](skill/aivideo-studio/SKILL.md) | Agent Skill 主入口与硬规则 |
| [skill/aivideo-studio/references/commands.md](skill/aivideo-studio/references/commands.md) | 完整命令树、参数与示例 |
| [skill/aivideo-studio/references/api.md](skill/aivideo-studio/references/api.md) | 主要 HTTP 路由、SSE 与 NDJSON |
| [skill/aivideo-studio/references/external-clis.md](skill/aivideo-studio/references/external-clis.md) | 外部 CLI 的安装、登录、切换、更新与边界 |
| [docs/tutorials/cloud.html](docs/tutorials/cloud.html) | 本机静态教程：DeepSeek / 豆包 / 千问视觉 / 搜索 API / 浏览器插件 |
| [extension/PRIVACY_POLICY.md](extension/PRIVACY_POLICY.md) | 浏览器插件隐私政策 |
| [LICENSE](LICENSE) | GNU GPL v3 全文 |

## 许可与第三方

本项目原创代码以 **GNU GPL v3（或任何更新版本，SPDX：`GPL-3.0-or-later`）** 发布，见 [LICENSE](LICENSE)。任何人都可以使用、修改、再分发；再分发修改版时须按 GPL 提供对应源码并保留版权与许可声明。GPL 版功能完整，没有授权码、激活服务器或功能锁。

需要闭源集成、把本项目作为商业产品一部分而不开放源码时，可向权利人取得商业授权；商业授权只覆盖原创代码，不覆盖第三方组件与模型，第三方许可义务不因商业授权而消失。名称与品牌不随 GPL 授权，修改版必须更换名称与图标，详见 [TRADEMARK.md](TRADEMARK.md)。

随包分发的第三方组件各自适用其自身许可，主要包括：

- **FFmpeg / ffprobe**：随包的 Gyan full build 为 GPL 构建（含 x264/x265）；对应源码与构建信息见 `SOURCE_OFFER.md` 与 `vendor_binaries.json`。
- **PySide6 / Qt**：LGPL-3.0；分发时须保留许可文本并允许替换 Qt 库文件。
- **yt-dlp**：Unlicense。
- **RapidOCR 与 PP-OCR 模型**：Apache-2.0。
- **faster-whisper**：MIT；`large-v3-turbo` 模型卡为 MIT。
- **说话人模型**：pyannote segmentation-3.0（MIT）与 3D-Speaker CAM++（Apache-2.0）。

完整的组件、版本、许可文本与义务见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 和安装目录下的 `THIRD_PARTY_BUNDLE/`。GPL/LGPL 二进制的对应源码通过 [packaging/SOURCE_OFFER.md](packaging/SOURCE_OFFER.md) 与仓库源码归档提供。

## 赞助

设置页的赞助入口是对维护工作的**自愿赞助**：页面展示赞赏图片，确认后只写入本机标记（浏览器本机存储），不调用后端、不解锁任何功能，也不处理付款信息；该标记可随时撤回。是否赞助不影响软件功能与许可。

## 隐私与数据边界

### 本机数据

三个根目录由 `app/runtime_paths.py` 统一解析，均可用环境变量覆盖（`AIVIDEO_DATA_DIR` / `AIVIDEO_CACHE_DIR` / `AIVIDEO_MODELS_DIR`）：

| 路径 | 源码模式 | 安装版 |
|---|---|---|
| 程序目录 | `<仓库根>` | `_internal`（PyInstaller 只读资源） |
| 数据目录 | `<仓库根>` | `%LOCALAPPDATA%\AIVideoStudio` |
| 缓存 / 模型 | `<仓库根>` 及其 `models` | `<数据目录>\cache` 与 `<数据目录>\cache\models` |

`<数据目录>` 下主要有：`data/app.db`（任务、字幕、OCR、画面语义、说话人、总结、追问、设置）、`work/<vid>/`（原视频、音频、抽帧、素材与清单）、`browser_profile/`（抖音下载浏览器登录态）、`translations/`、`entity_links/`、`logs/app.log`、`terms.txt`、`config.json`、`runtime.json` 与 `cli-versions.json`。

### 外部调用

| 动作 | 目标 | 发送内容 | 触发方式 |
|---|---|---|---|
| AI 总结 / 追问 / 翻译 | 用户配置的 OpenAI 兼容 LLM | 字幕、画面文字、画面语义、简介、实体、问题 | 自动总结开启或手动操作 |
| 说话人自动命名 | 同上 | 预算内的关键字幕片段（带说话人编号与段号，不含音视频） | 仅在设置中显式开启；默认关闭 |
| 云端字幕转写 | 火山引擎豆包 | 音频（超过大小上限时自动回退本地） | 用户选择云端 |
| 画面语义 | 用户配置的视觉模型 | 压缩后的抽帧图片 | 开启画面语义 |
| 联网检索 | 用户配置的搜索 API | 查询词 | 开启联网检索；无密钥时零请求降级 |
| 模型下载 | HuggingFace / GitHub Release | 无用户内容 | 首次使用或手动下载 |
| 平台导入 | B站（bit 登录态或 yt-dlp）、YouTube（yt-dlp）、X/Twitter（yt-dlp）、抖音（本机 Edge） | 链接；抖音登录态保存在本机 `browser_profile` | 用户导入 |
| 封面抓取 | 远端图片 URL | 无用户内容 | 读取封面 |
| 连通性测试 | 各服务商 | 真实请求：消耗 token、真实转写、生成测试图片或真实检索 | 用户点击；界面已提示可能产生少量费用 |
| 浏览器插件 | 仅 `127.0.0.1` / `localhost` | 链接、页面 URL、任务查询 | 用户操作 |

明确不会发生：无遥测、无广告 SDK、软件自身无自动更新（外部 CLI 受控副本的更新机制见前文）、无开发者中转；未配置云端能力时不发起对应请求。

### 凭据与密钥

- 密钥使用 Windows DPAPI 加密，密文与当前用户账户绑定；系统凭据后端不可用时拒绝保存明文，不会回退到明文存储。
- 设置读取只返回掩码（前若干位与后若干位）；日志不记录密钥；上游异常正文回显前会统一擦除已配置密钥。
- 插件配对码只显示一次并恒定时间比较；配对成功后服务端签发独立 Bearer 并绑定扩展 Origin。

### 本机服务安全

- 只监听回环地址；校验 `Host`、写请求 `Origin` 与 `Sec-Fetch-Site`；严格 CSP；生产关闭 `/api/docs`。
- 启动阶段在本机持久生成 `X-App-Token`，**默认保护全部 `/api/*`**；仅 `/healthz`、`/config.js`、静态资源与首次配对入口 `/api/extension/pair` 免令牌。
- 页面通过 `/config.js` 下发的 `HttpOnly`、`SameSite=Strict` Cookie 读取媒体；SSE 可用查询参数携带令牌；已配对插件使用独立 Bearer。Cookie 不授权写操作。
- 路径使用 `realpath` 做包含性校验；上传采用 `.part` 原子发布并校验 Content-Length、磁盘余量与频率；重定向逐跳同源校验，封面抓取防 DNS rebinding。

### 删除数据

删除任务会清理该任务的数据库记录、媒体、抽帧与缓存条目；「存储」页可清理已完成任务的原视频、音频与抽帧并保留字幕与总结。卸载时选择删除用户数据，会移除整个 `<数据目录>`。不想保留抖音登录态时，退出应用后删除 `browser_profile` 目录即可。

隐私说明、插件权限与数据删除方式的完整表述见 [PRIVACY.md](PRIVACY.md) 与 [extension/PRIVACY_POLICY.md](extension/PRIVACY_POLICY.md)。
