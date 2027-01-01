# 视频信息提取台 隐私政策与数据处理说明

**适用产品**：视频信息提取台（AIVideoStudio）Windows 桌面版、同名 Chrome / Edge 浏览器插件
**版本**：2.1.3
**更新日期**：2026-12-12

> 一句话摘要：默认本地处理，不做遥测，不收集浏览历史；只有你主动启用云端字幕、画面语义、总结或联网检索时，必要数据才会发送到你自行配置的第三方 API。软件不建立账号体系，也没有授权服务器或激活校验。

本文同时面向桌面端用户与 Chrome Web Store / Microsoft Edge Add-ons 商店审核。插件商店审核所需的权限说明、数据用途与删除方式在[第 5 节](#5-浏览器插件权限与数据说明)单独列出；英文摘要见[第 10 节](#10-english-summary)。

---

## 1. 核心承诺

| 承诺 | 具体含义 |
|---|---|
| **本地优先（Local-first）** | 视频下载、抽音频、抽帧、OCR、字幕转写、说话人分离、结果存储默认都在你的电脑上完成。未启用云端功能时，音视频内容不出本机。 |
| **无遥测（No telemetry）** | 不包含崩溃上报、埋点、统计 SDK、广告 SDK 或“使用情况”上传；不会向开发者服务器发送任何心跳、设备指纹或使用日志。 |
| **不收集浏览历史** | 桌面端不读取浏览器历史；插件不申请 `history` 权限，也不会上传你访问过的页面列表。 |
| **不售卖、不共享数据** | 开发者不接收、不出售、不共享你的视频内容、转写结果、API Key 或浏览记录。 |
| **用户自带密钥（BYOK）** | 大模型、豆包云转写、画面语义、联网搜索均使用你自己申请的 API Key 与接口地址；费用与数据条款由你与服务商直接约定。 |
| **可彻底删除** | 删除任务、清理媒体、清空配置、卸载并删除用户数据目录均可由你自行完成，见[第 7 节](#7-数据存储位置与删除方式)。 |

本软件是本地工具，不要求注册账号，不建立开发者侧用户数据库。

### 1.1 首次设置向导与自愿赞助

首次启动时，桌面程序先显示本机的设置向导：隐私说明、版权确认、环境体检与可选的云端配置都在向导内完成；在 `setup_completed` 写入本机设置前，原生向导不会自动进入主界面。缺少界面组件时回退到浏览器界面并提示完成设置。之后可从系统托盘菜单的“设置向导”重新打开，或通过 `POST /api/system/setup-wizard/reopen` 发起请求。

设置页中的赞助入口是对维护工作的自愿支持，不改变任何功能，不提供功能解锁、授权码或激活校验。确认后只在本机浏览器存储中保存一个标记；程序不处理付款信息、不保存交易记录，也不上传该标记。

---

## 2. 适用范围

本文覆盖：

- `AIVideoStudio.exe` 桌面程序及其本机服务（`http://127.0.0.1:8000`–`8020`）；
- 随安装包分发的 `web/` 前端、`extension/` 浏览器插件；
- 安装目录与用户数据目录中的配置、数据库、日志、缓存与模型文件。

不覆盖：

- 你自行安装的 Python、FFmpeg、curl、Node.js、Microsoft Edge 等外部程序；
- 你配置的第三方 API 服务商（DeepSeek、火山引擎豆包、视觉模型服务等）各自的隐私政策；
- 你访问的视频平台（哔哩哔哩、抖音、YouTube、X/Twitter 等）的隐私政策。

---

## 3. 数据外发范围：什么时候、发什么、发给谁

只有你主动启用对应功能并配置了服务商时，才会发生下列外发。所有外发都由你的本机程序直接发往服务商，不经过开发者中转。

| 功能 | 默认状态 | 外发数据 | 接收方 | 触发条件 |
|---|---|---|---|---|
| 本地字幕转写（faster-whisper） | 开启 | 无 | 仅本机 | 始终本地推理 |
| 画面文字转写（RapidOCR） | 开启 | 无 | 仅本机 | 始终本地推理 |
| 说话人分离（sherpa-onnx） | 关闭 | 无 | 仅本机 | 启用后本地推理 |
| AI 自动命名说话人 | 关闭 | 带说话人编号、段号和原文的字幕片段（仅预算内的关键段，最多约 16000 字符） | 与 AI 总结相同的大模型接口 | 你在设置中显式开启「AI 自动命名说话人」且已有总结 API 配置；关闭时不外发 |
| 视频下载 / 元数据解析 | 按任务 | 视频页面 URL、必要的请求头；若你配置了 Cookie 来源，则使用该 Cookie | 视频平台、yt-dlp 访问的站点 | 你提交网络视频链接时 |
| 豆包云字幕转写 | 关闭（默认本地） | 音频数据（无公网 URL 时以 base64 直传，或你配置的公网音频 URL）、语言/术语等请求参数 | 火山引擎 `openspeech.bytedance.com` | 你把字幕引擎切到“豆包”并填写 API Key |
| 大模型总结 | 任务完成后可自动触发（可关闭） | 字幕文本、OCR 文本、画面语义摘要、实体候选、视频标题/作者/标签；启用联网检索时还有检索词与检索结果 | 你配置的 OpenAI 兼容接口（默认 `https://api.deepseek.com/v1`） | 生成总结/问答时 |
| 画面语义转写 | 关闭 | 抽样帧的 JPEG（base64 data URL）、提示词与模型参数 | 你配置的视觉模型接口 | 启用“画面语义”并填写接口与 Key |
| 联网检索 | 默认开启，但未配置 Key 时不调用 | 由视频实体生成的检索词 | DeepSeek 官方 Search API | 总结时启用“联网检索”且配置了 DeepSeek Key |
| 字幕翻译（译文） | 关闭；打开“译文”开关后触发，同一任务只翻译一次 | 字幕文本全文、目标语言 | 与 AI 总结相同的大模型接口 | 你在播放器中打开“译文”，且字幕语种与翻译语言不同 |
| 实体联网匹配 | 总结生成后自动执行（每个视频最多 40 个实体） | 实体名称、实体上下文与原文摘录；疑难时附 2 条候选网页 | 联网搜索服务；前两名得分接近时还会调用 AI 总结模型做一次判断 | 任务已有总结且配置了搜索 Key |
| 浏览器插件 | 用户点击触发 | 当前标签页的视频页面 URL、处理预设；配对令牌 | **仅本机** `127.0.0.1` / `localhost` 服务 | 你在插件中点击“交给本机处理” |

### 3.1 不会外发的内容

- 不发送浏览器历史、书签、密码、下载记录、输入法内容或其他标签页内容；
- 不发送与本任务无关的本地文件；
- 不把 API Key 发给开发者或任何非你配置的服务商；
- 不把整段视频上传到开发者服务器（云端字幕只发音频，画面语义只发抽样帧）；
- 「AI 自动命名说话人」关闭时，字幕片段不会因该功能外发；即使开启，也只发送预算内的关键字幕片段，不发送音视频文件。

---

### 3.2 第三方 API 与应用更新说明

第三方服务商可能按其条款记录请求、做内容审核或用于服务改进。请在配置前阅读对应服务商的隐私政策与数据处理条款，并自行判断视频内容是否适合发送。你可以随时关闭相关开关、清空 API Key，回到纯本地模式。

关于应用更新与模型/CLI 下载：应用不做任何遥测、心跳或使用统计；只有当你主动点击「检查更新」、或显式开启默认关闭的「自动更新」开关时，程序才会以只读方式向 GitHub Releases（`github.com/void-HaoNan/aivideo-studio`）查询最新版本号并在确认/空闲时下载安装包；当你主动下载本地 Whisper / 说话人分离模型或安装抖音/B站官方 CLI 时，程序会直接向对应开源托管源拉取文件。

---

## 4. 密钥与配置的存储

- 大模型、豆包、视觉、搜索 API Key 保存在本机用户数据目录的配置/数据库中；
- Windows 上密钥使用 DPAPI 或本地加密容器保存，不以明文写入日志；
- 插件与本机服务通过一次性配对码建立信任，之后使用本机令牌；令牌只保存在插件本地存储与本机数据库；
- API Key 只随你配置的接口请求发送，并通过同源重定向限制避免被转发到其他主机；
- 日志默认只记录任务阶段、错误类型与耗时，不记录完整密钥；排障时请自行检查再分享日志。

---

## 5. 浏览器插件权限与数据说明

插件名称：**视频信息提取台插件**；Manifest V3；单一用途：把当前视频页面交给本机桌面程序处理。

### 5.1 权限逐项说明

| 权限 | 用途 | 是否可读取浏览历史 | 是否上传数据 |
|---|---|---|---|
| `activeTab` | 你点击插件图标后临时读取**当前活动标签页**的 URL 与标题，在弹窗本地规范化受支持页面链接，并在你提交时交给本机服务 | 否，不申请 `history` | 否，只发给本机 |
| `storage` | 只保存本机服务地址（`serverUrl`）、配对令牌（`pairToken`）、最近打开的任务编号（`currentTaskId`）、弹窗主题偏好（`consoleTheme`）与非敏感处理开关缓存（不含最近任务或密钥）；最近任务只在内存中缓存 3 秒 | 否 | 否，保存在浏览器本地 |
| `host_permissions` 中的 `http://127.0.0.1/*`、`http://localhost/*` | 与本机 `8000`–`8020` 服务通信（端口可配置） | 否 | 仅本机回环 |

插件**不申请**任何第三方网站 `host_permissions` 或 `content_scripts`，也**不申请**：`tabs`、`history`、`cookies`、`webRequest`、`downloads`、`bookmarks`、`management`、`nativeMessaging`、`<all_urls>` 或任何远程代码执行权限。

### 5.2 插件的数据流

1. 你打开受支持的视频页面并点击插件图标；
2. 插件通过 `activeTab` 临时读取当前活动标签页的 URL 与标题；标题只用于弹窗展示，内容脚本返回页面内规范化后的视频链接，不读取播放状态；
3. 弹窗打开时向本机服务读取全局处理设置，并用本机 `/api/videos` 返回的最近 100 条任务判断该页面是否已处理；这一步不创建任务；
4. 只有你点击提交后，插件才把该 URL 与处理预设发送到 `127.0.0.1` / `localhost` 的本机服务；标题不会外发；
5. 本机服务完成下载、转写与存储；插件每次打开弹窗从本机服务读取最多 5 条最近任务用于展示，任务数据只在内存中缓存 3 秒，不写入浏览器存储。

插件不会在后台遍历标签页、不会定时上报、不会把数据发送到开发者服务器或任何第三方。

### 5.3 商店数据披露口径

- **Authentication information**：不使用账号登录；插件令牌仅为本机配对，不属于用户身份认证信息。
- **Personal communications**：不读取邮件、聊天或评论内容。
- **Financial and payment information**：不收集。
- **Health information**：不收集。
- **Location**：不收集。
- **Web history**：不收集、不上传。
- **Website content**：在你打开插件或点击提交时读取当前受支持视频页面的 URL/标题；仅把 URL（不含标题）发送至本机服务。
- **User activity**：不收集点击流、鼠标轨迹或键盘输入。

### 5.4 远程代码

插件不加载、不执行任何远程托管代码；所有 JavaScript 均包含在安装包内。插件与本机服务的通信仅走 HTTP 回环地址。

---

## 6. 本机服务的安全边界

- 服务只绑定 `127.0.0.1`，不监听 `0.0.0.0` 或局域网地址；
- Host / Origin 校验只接受 `127.0.0.1` 与 `localhost`，拒绝跨站状态修改请求；
- 端口在 `8000`–`8020` 内自动顺延，实际端口写入本机 `runtime.json`；
- 启动时在本机数据目录持久生成本机访问令牌，默认保护全部 `/api/*` 接口（`/healthz`、`/config.js` 与静态资源除外）；页面通过同源 `HttpOnly` Cookie 与请求头携带令牌；
- 插件配对使用一次性配对码，配对成功后删除配对码；
- 第三方 API 重定向限制为同源，避免 API Key 被转发到其他主机；
- 单实例锁避免两个进程同时写同一个 SQLite 数据库。

这些措施降低误暴露风险，但不能替代操作系统账户隔离、磁盘加密与你自己对 API Key 的保管。

---

## 7. 数据存储位置与删除方式

### 7.1 默认位置

安装版（冻结包）默认使用：

```text
%LOCALAPPDATA%\AIVideoStudio\
├─ data\            任务数据库与设置（不含账号或授权信息）
├─ work\            每个任务的视频/音频/帧/转写产物
├─ logs\            app.log 及轮转日志
├─ cache\models\    下载的 Whisper / 说话人分离模型
└─ browser_profile\ 抖音导入时启动的可见 Edge 使用的独立用户目录
```

`browser_profile\` 是抖音导入时由程序启动的可见 Edge 窗口使用的持久化独立浏览器 profile，可能保留你在该窗口内的平台登录 Cookie 与浏览历史。它不是你的日常浏览器配置；不再需要抖音导入时，可退出程序后整目录删除。

源码/绿色版可能使用仓库根目录或环境变量 `AIVIDEO_DATA_DIR` / `AIVIDEO_CACHE_DIR` / `AIVIDEO_MODELS_DIR` 指定的位置。安装目录本身（`%LOCALAPPDATA%\Programs\AIVideoStudio`）只放程序与文档。

### 7.2 删除方式

| 想删除的内容 | 操作 |
|---|---|
| 单个任务及其媒体 | 在任务列表删除该任务；程序会同时清理 `work/<任务ID>/` 下的视频、音频、帧等派生产物（删除失败会提示手动清理路径） |
| 已完成任务的媒体、保留转写结果 | 使用“存储管理/清理已完成媒体”功能，按开关选择删除视频、音频或帧 |
| API Key / 配置 | 在设置中清空对应密钥并保存；或退出程序后删除配置/数据库文件 |
| 抖音导入的浏览器 profile | 退出程序后删除 `%LOCALAPPDATA%\AIVideoStudio\browser_profile\`；该目录可能含平台登录 Cookie 与浏览历史 |
| 全部本机数据 | 退出程序后一键删除整个 `%LOCALAPPDATA%\AIVideoStudio` 目录 |
| 卸载时 | 安装器会询问是否保留用户数据：选择“是”保留，选择“否”递归删除该数据目录 |
| 插件数据 | 在浏览器扩展管理页移除插件，浏览器会清除其 `storage`；本机服务中的任务数据需在桌面程序中另行删除 |

删除是即时的、不可恢复的。第三方服务商已收到的请求数据不受本机删除操作影响，需按服务商政策另行处理。

---

## 8. 数据保留与安全

- 本机数据保留到你主动删除为止；程序不设置自动上传或云端备份；
- 日志按 5MB × 5 轮转，超出后自动覆盖最旧文件；
- 模型缓存可随时删除，下次使用会重新下载（需网络）；
- 建议使用操作系统账户密码、BitLocker 等磁盘加密保护本机数据；
- 若设备共用，请在离开前退出程序并清理敏感任务。

---

## 9. 儿童、敏感内容与政策变更

- 本产品面向具备完全民事行为能力的成年用户，不面向儿童设计；
- 请勿使用本产品处理违法违规、侵犯他人隐私或著作权的内容；
- 处理他人视频、会议、访谈前，请确保你拥有合法授权；
- 本政策更新时会在安装包与仓库中更新版本号与日期；重大变更会在应用内或发布说明中提示。

---

## 10. English Summary

**AIVideoStudio Privacy Policy (Summary)**

AIVideoStudio is a local-first Windows desktop app with a companion Chrome/Edge extension. By default, video downloading, audio extraction, frame sampling, OCR, speech-to-text, speaker diarization and result storage all run on your device. The app contains **no telemetry, analytics, ads, crash reporting or account system**, and it does **not collect or upload your browsing history**.

Data leaves your device only when you explicitly enable and configure a third-party feature using your own API key (BYOK):

- **Doubao cloud ASR**: audio data is sent to Volcengine's `openspeech.bytedance.com`;
- **LLM summarization**: transcript, OCR text, visual summaries and related metadata are sent to the OpenAI-compatible endpoint you configure (default DeepSeek);
- **Speaker auto-naming (off by default)**: when you enable it, transcript snippets with speaker IDs, segment numbers and source text are sent to the same LLM endpoint to infer names; when disabled, they are not sent for this purpose;
- **Vision understanding**: sampled JPEG frames are sent to the vision endpoint you configure;
- **Web search**: generated queries are sent to the official DeepSeek Search API.

The desktop app binds only to `127.0.0.1` (ports 8000–8020), validates Host/Origin, and stores API keys locally with Windows DPAPI or local encryption. The browser extension requests only `activeTab` and `storage`, plus loopback and supported video-site host permissions. It has no `tabs`, `history`, `cookies`, `webRequest`, `<all_urls>` or remote-code permissions. It reads the current video page URL/title for display and sends only the URL plus your processing preset to your local service after you click the submit button; the title is not sent, and the page's playback state is never read. It shows up to five recent tasks fetched from the local service (the service returns the latest 100 for matching, cached in memory for three seconds); it does not scan other tabs or upload data to the developer.

User data is stored under `%LOCALAPPDATA%\AIVideoStudio` (or the directory you configure), including a dedicated `browser_profile` directory used by the visible Edge window for Douyin imports, which may retain platform login cookies and browsing history and can be deleted as a whole. You can delete individual tasks, clean completed media, clear API keys, remove the whole data directory, or uninstall; the installer asks whether to keep the data directory. Deleting local data does not delete copies already received by third-party providers.

The app has no account system, license server, activation check or purchase telemetry. Update checks to GitHub Releases run only when you click "Check for Updates" or explicitly enable the opt-in auto-update switch (off by default); no analytics or telemetry are sent.

On first launch, a local setup wizard runs before the main window opens: privacy and copyright confirmations, an environment check and optional cloud configuration are completed there, and the main window is not opened automatically until setup is marked complete when the native wizard is available; without the optional Qt component the app falls back to the browser UI with a setup reminder. The same wizard can be reopened from the tray menu. The in-app sponsorship entry is a voluntary way to support maintenance: it changes no features, unlocks nothing, and only stores a marker in local browser storage. The app does not process payment details, store transaction records or upload that marker.

Contact: the deepest voluntary sponsorship tier in the app reveals the author's phone 13402897089 and QQ 2190344209, which the author has chosen to publish publicly; business-licensing and privacy questions can also be raised through those details or the release page.

---

## 11. 联系方式

- 公开源码仓库：`https://github.com/void-HaoNan/aivideo-studio`；
- 作者联系方式：应用内赞助页最深一档展示作者手机 13402897089 与 QQ 2190344209（作者已批准公开）；
- 商业授权与隐私问题：请通过上述手机 / QQ 或发布页说明联系权利人；
- 我们会在合理期限内回复与本政策相关的问题。
