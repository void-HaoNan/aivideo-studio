# 视频信息提取台（二代桌面版）

> **版本**：2.0.0（`run_server.py` / `app/main.py` / `packaging/desktop_launcher.py` / 插件 manifest 四处一致）
> **形态**：Windows 10/11 x64 单机应用；FastAPI + 原生 JS 的本地 Web UI；BYOK（用户自带模型密钥）
> **许可**：原创代码 `GPL-3.0-or-later`；闭源集成/OEM 可另行取得商业授权
> **源码状态**：`master` 尚无 commit、没有 remote，公开源码仓库 URL 尚未发布；本文以磁盘代码为准。
> **构建状态**：最近一轮未重新构建，`dist/` 为旧产物，不作为验收依据；发布前必须按 [3.2](#32-构建cpu-only-默认) 重新构建并在干净 Windows 环境完成安装与启停验收。
> **验证基线**：测试统一用 `python -m unittest discover -s tests -t .`；本文不写死测试数量，以运行输出为准。

---

## 一、产品定位

### 1.1 这是什么

一个**本地优先**的视频与图文内容提取台：把 B 站、抖音、YouTube、本地视频与本地图片/动图/实况照片，处理成“字幕、画面文字、画面语义、说话人、结构化总结、可追问的知识条目”，并导出为 Markdown / SRT / WebVTT / 纯文本。

- 默认所有媒体、转写、抽帧、总结记录都留在本机用户数据目录；云端能力（LLM、豆包 ASR、视觉模型、搜索）全部由用户自配密钥。
- 单机单实例：一个进程 + SQLite + 一个本地端口，系统浏览器只作为界面。
- 没有账号体系、没有遥测、没有自动更新、没有远程配置、没有授权/激活服务器。

### 1.2 许可事实

| 方式 | 适用对象 | 说明 |
|---|---|---|
| `GPL-3.0-or-later` | 任何人 | 可使用、修改、再分发；再分发修改版须按 GPL 提供对应源码；**功能完整** |
| 企业内部使用 | 企业/团队 | GPL 下内部使用与修改不构成分发，不触发源码义务 |
| 商业授权（OEM/闭源集成） | 闭源集成、白标、作为商业产品一部分 | 仅覆盖原创代码；第三方 LGPL/GPL/专有组件的义务不因商业授权消失；具体范围以授权合同为准 |

`LICENSE` 采用 “version 3 or any later version”；对外文案统一写 `GPL-3.0-or-later`。安装器展示的 `packaging/LICENSE_NOTICE.txt` 同样写“GPL-3.0（或任何更新版本）”，表述已统一。名称与品牌归权利人（`TRADEMARK.md`），贡献条款见 `CONTRIBUTING.md`。

### 1.3 当前实现事实

- **合规强制门禁**：未在本机确认隐私说明与版权声明时，创建任务会被拒绝并返回 409；确认可在首次设置向导完成，也可在 Web 设置页补做。确认状态只保存在本机设置中，不联网校验。
- **插件配对不做功能门控**：插件配对始终可用；`premium_unlocked` 已从默认设置与通用写入白名单中移除，历史数据库中的同名行仅作无作用数据保留，配对、总结、导出等任何接口都不依赖它。
- **赞助页只做自愿标记**：页面按“日常维护（默认）/测试与文档/长期迭代”三档展示，确认后仅在本机 `localStorage` 写入标记，不调用后端、不解锁功能；确认最深档位后展示作者手机与 QQ（作者批准公开），不采集交易信息、不保存记录。
- **首次设置向导是本机状态机**：`GET/POST /api/system/setup-wizard` 维护 `setup_completed`；托盘菜单“设置向导”直接打开向导，`POST /api/system/setup-wizard/reopen` 只写 `wizard-request` 请求文件，由桌面壳轮询消费，不绕过主界面门禁。
- **测试连接费用提示**：界面明确“会发起一次真实 API 请求，可能产生少量费用”，与 `/api/settings/test*` 及视觉/ASR/搜索测试的实际行为一致。
- **运行时不读取任何许可证文件**：`data/license.json` 是孤立残留（仅 `trial_started_at`，无代码读取，已被 `.gitignore` 忽略）。
- **安装器与许可提示保持合规口径**：`packaging/installer.iss` 与 `packaging/LICENSE_NOTICE.txt` 均保留 GPL 全功能源码说明、`SOURCE_OFFER` 说明与第三方组件许可清单。
- **默认安全边界已收紧**：运行期持久生成 `X-App-Token` 并默认保护全部 `/api/*`，不再是“未配置就没有保护”。

### 1.4 一代仓库

一代开源项目位于 `D:/video-asr`（MIT，Copyright (c) 2026 void-HaoNan），**独立维护、独立发布**。本仓库是二代代码库；本文档更新**不改动一代仓库**。

---

## 二、功能说明

### 2.1 导入

- **单条 / 多行批量链接**：一次最多 50 条；同一请求内串行创建，逐条可起 yt-dlp。
- **平台链接**：`POST /api/parse/playlist` 解析 B 站分 P/合集后勾选批量导入；YouTube 走 yt-dlp；简介从元数据读取并清洗。
- **抖音**：Playwright 驱动**本机 Edge**，保留人工登录/验证码提示，已移除反检测参数；页面标题与简介随清单回传，优先于分享口令。清单没有绑定到可用主视频时，静默保留已下载的视频；纯图片清单不会复活旧主视频，任务按图文任务继续（H2/M10 已修复）。可选叠加抖音官方 `douyin-open-cli` 作为只读发现通道（见 [2.12](#212-抖音官方-cli-双通道只读发现)）。
- **B站画质**：设置项 `download_quality` 可选 `360p` / `480p` / `720p` / `1080p` / `1080p60` / `4k`，默认 `720p`。本机 `bit` 已安装且已登录时优先用 `bit video download -Q <id> -e avc` 走登录态取高画质并混流；**当前视频不支持所选画质时按 4k→1080p60→1080p→720p→480p→360p 逐级自动回退到可用画质**，全部失败或 `bit` 未安装/未登录时回退现有 yt-dlp 路径。任务阶段栏记录实际画质与回退说明。
- **本地文件**：原生绝对路径选择，或浏览器拖入后由 `/api/uploads` 流式落盘（单文件上限 8 GiB）；纯音频（mp3/m4a/flac/wav）自动跳过抽帧并标记“纯音频模式（无视频画面）”。
- **图片 / 动图 / 实况混合**：按真实素材清单分别处理，不把图片拼成视频。

### 2.2 字幕转写

- **本地**：faster-whisper `large-v3-turbo`，有 NVIDIA GPU 时 CUDA/float16，失败自动回退 CPU/int8；16k 单声道 WAV 用 `wave + numpy` 解码，绕过 PyAV。首次使用按需下载模型，SSE 推送进度。本地语言默认留空，由 Whisper 自动识别；`config.example.json` 不再固定 `zh`（H1 已修复）。
- **云端**：火山引擎豆包录音文件识别。语言字段按官方文档三态：留空不发送；`auto` → `audio.enable_auto_lang=true`；指定语种 → `audio.language`；官方支持中文、英文及上海话、闽南语、四川话、陕西话、粤语等方言。音频超过 20 MB（约 10.9 分钟）会自动回退本地，并在任务错误栏提示，无确认弹窗（M1）。
- 热词表 `terms.txt` 可视化编辑，可从关键实体一键加词；超长单段按中英文句末标点二次断句；SSE 实时推送字幕。

### 2.3 OCR 与画面语义

- 完整时间轴抽帧 + 可选场景检测（`-fps_mode vfr`）+ SHA-256 精确复用 + 可选 dHash 抖动帧复用；RapidOCR 做画面文字，视觉模型做画面语义，按“OCR 文本变化 + 帧间差异”信息量加权选帧。
- 图片、动图、实况的 OCR/语义时间戳为 `None`，不伪造时间轴；纯图片任务主视频路径为空、时长 0。
- 帧/OCR 悬浮预览优先出现在当前文字行上方（视口坐标定位），空间不足翻到下方，都放不下则隐藏，不覆盖当前行（H6 已修复）。

### 2.4 说话人

- 本地推理：`pyannote/segmentation-3.0`（MIT）+ 3D-Speaker CAM++（Apache-2.0）。模型不随包，需在“本机环境”勾选同意后按需下载；下载地址固定到不可变 HF commit 并强制校验 SHA-256，校验值为空即拒绝下载/使用。
- 支持手动改名、撤销 AI 推断姓名；说话人标签可过滤。
- **自动命名有独立开关，默认关闭**：设置页「AI 自动命名说话人」对应 `speaker_auto_name_enabled`，默认 `False`；开启后才会把带说话人编号、段号和原文的关键字幕片段（预算内，最多约 16000 字符）发送到用户配置的 LLM。关闭时该功能不发起任何请求；失败静默忽略。这是真实计费调用，已在隐私说明中披露。

### 2.5 图文、动画与实况

- 静态图编号 `图N`，动图/实况编号 `动图N`，各自独立 `index` 与 `display_order`。
- 动画 WebP/GIF/APNG 以代表帧参与 OCR/画面语义，记录真实帧数与时长，`has_audio=false`。
- 实况照片 `kind=image`，首帧作为图片，附属视频存 `live_video_path`，通过 `/api/videos/{vid}/assets/{index}/motion` 播放；不进入主视频、不当作独立素材。
- 实况有音轨且 ASR 开启时，按片段独立抽音频转写，字幕带 `source_kind=image` / `source_ref` / `source_label`，时间为 clip-local 真实时间；点击字幕切到对应动图并 seek。只有图片 + 动图/实况时，任务 `content_kind` 仍为 `image`。

### 2.6 总结、追问、翻译、实体与导出

- **总结**：默认通用纪要（模板选择与补充要求 UI 已移除，API 仍兼容 `template` / `custom_prompt`）；三通道 + 简介指纹缓存；Map-Reduce 章节按时间对齐；要点带 `[MM:SS]`，图片带 `[图N]`；SSE 流式阶段；失败保留上一份成功总结。
- **追问（Q&A）**：严格基于当前视频三通道内容，SSE 增量，引用可点击跳播；历史落 `qa_messages`，取**最新 N 条**并按时间正序返回（H3 已修复）。
- **翻译**：目标语言 zh/en/ja/ko，结果缓存到 `translations/<vid>-<lang>.json`，缓存带原文指纹，重新转写后自动失效（M8 已修复）。
- **实体链接**：九类标签过滤，有有效 `http/https` 官网才可点击，否则灰显；缓存与当前实体集合指纹绑定，重新总结后会重新匹配（M7 已修复）。
- **导出**：Markdown（含 YAML Frontmatter）、SRT、WebVTT、TXT，未选任务时禁用。
- **全局搜索**：`Ctrl+K` 或左侧按钮唤起，跨任务搜索字幕、OCR、画面语义、实体；结果带所属视频并可跳转。图片类结果带素材映射，不再伪造 `00:00`（H5/M9 已修复）。

### 2.7 素材轮播与面板隔离

- 图片/实况放在原生横向滚动轨道，CSS `scroll-snap` 对齐；按钮、圆点、计数器、`←/→` 均可翻页；翻页驱动真实 `scrollLeft`，不伪造时间轴。
- 轮播区分 `pending` 目标页与 `settled` 落定页；中间栏只显示当前 settled 素材的字幕/画面/实体，总结仍用全量内容。
- 离开视频页暂停主视频，离开实况页暂停实况；素材 MIME 优先用清单 `content_type`，其次固定扩展名映射（`.webp → image/webp`），最后才用系统猜测。
- 主视频与实况片段共用同一套脚本生成的玻璃控制条（`.player-controls`），按当前幻灯片绑定受控媒体；实况不启用原生 `controls`，静态图页不显示控制条。

### 2.8 布局、响应式与快捷键

- 宽屏三栏（任务 / 播放器 / 总结）；`<=899px` 单列，顺序为任务→播放器→总结；高度用 `dvh` / `clamp()`。
- 快捷键：`Space` 播放/暂停，`←/→` 快退快进 5 秒（图片任务为切换素材），`J/K` 上/下一条字幕，`[`/`]` 调倍速，`Ctrl+K` 全局搜索，`Esc` 关闭对话框。
- 键盘可操作：字幕/OCR/搜索行与总结章节/要点行使用完整 `role="button"` + `Enter`/`Space`；进度条上的章节标记使用原生 `button`。320px 下控制条自动收起时间标签并压缩按钮与间距；设置打开时背景 `inert`，关闭后焦点回到触发按钮。
- **悬浮字幕**：固定两行（有译文时为原文一行 + 译文一行，无译文时原文最多两行），高度恒定，不随字数撑高。字幕条宽度约为画面宽度的 96%（左右各留约 2% 边距），并按视频实际画面区域（letterbox 感知）自适应不同分辨率。字号按显示模式分成两项设置：预览窗口用 `subs_font_size`（12–28，默认 15），全屏用 `subs_font_size_fullscreen`（12–48，默认 25），二者独立可调；位置也随模式切换——预览窗口字幕下移到播放预览条、贴近进度条（bottom 约 6–8px），全屏保持标准字幕位（bottom 84px），进入/退出全屏时重算布局。背景不透明度可调。溢出处理仅平滑滚动：采用"停留—滚动—停留"三段曲线（开头停留 0.8-1.5s、结尾停留 0.5-1s、中段 smoothstep 缓动），速度按 Netflix 字幕阅读规范封顶 20 字符/秒；超出可读速度时自动分段为按窗口容量切块的静态显示（单块≥5/6 秒，段内完整呈现）。暂停时字幕保留，滚动冻结。

### 2.9 设置四页

“常规 / 模型与 API / 本机环境 / 赞助与插件”。保存统一走 `PUT /api/settings`，由 `_validate_settings` 按 `db.DEFAULT_SETTINGS` 逐键校验，未知键直接 400；密钥留空表示“保持原值”，`__CLEAR__` 表示清除。字幕与翻译六项设置（目标语言 `translate_target_language`、译文默认开启 `translate_default_on`、悬浮字幕默认开启 `subs_default_on`、预览字号 `subs_font_size`（12–28，默认 15）、全屏字号 `subs_font_size_fullscreen`（12–48，默认 25）、背景不透明度 `subs_bg_opacity`）随保存落库（H4 已修复）；预览与全屏字号独立保存，分别对应预览窗口（字幕贴近播放进度条，bottom 约 6–8px）和全屏（标准字幕位，bottom 84px）；溢出处理固定为平滑滚动，不再提供设置项（旧库残留的 `subs_overflow` 会被忽略并在迁移时清除）。未完成隐私/版权确认时，界面自动弹出确认框（与首次向导同文本），确认前创建任务会被拒绝；「本机环境」页可查看确认状态并重开桌面向导。

### 2.10 浏览器插件

MV3，版本 2.0.0，`extension/` 可解压加载。主程序侧提供“生成配对码”；插件弹窗负责填写服务地址、自动探测端口、展示最近 5 条任务状态与已处理页徽标。

- **导入与提交**：在支持的视频页直接提交当前页，按预设选择处理项；画面语义等会产生费用的选项首次开启需勾选费用同意；提交时把预设与四项开关保存为全局默认。
- **重复与重跑**：已存在的任务不重复创建，可对新配置一键重新处理。
- **主题同步**：弹窗与徽标跟随主程序保存的深浅主题与强调色（品牌蓝，徽标色 `#1d4ed8`）。
- 配对：一次性配对码 → 服务端签发独立 Bearer，绑定 `Origin`（扩展 ID），配对码随即失效。插件端拒绝把配对码当令牌保存。
- 端口探测覆盖 8000–8020，另有 8080/8081/8888/9000 备用（M13 已修复）；手动保存地址前先请求 `/healthz` 校验服务身份（M14 已修复）；预检（OPTIONS）只校验已登记 Origin、不要求 Bearer（H7 已修复）。
- 插件隐私政策已按实现改写（M15 已修复）。

### 2.11 源码模式与安装包能力

打包定义（spec、安装器、许可收集、发布门禁）已实现并有离线测试覆盖；本轮未构建，`dist/` 为旧产物，不作为验收依据。发布前必须重新构建，并在干净 Windows 环境完成安装、启动、停止、升级与卸载验收。

| 能力 | 源码模式 | 安装包（PyInstaller onedir） |
|---|---|---|
| 本地 ASR | 可用（需先装依赖） | 可用：PyAV 的 `libx264/libx265` **保留**，自检会导入 `av`/`faster_whisper` |
| 画面 OCR | 可用 | 可用：`config.yaml` 与三个 ONNX 模型显式收集，自检会校验 |
| ffmpeg/ffprobe | 依赖系统 PATH | **随包**：构建时从本机收集并写入清单（当前为 GPL-3.0 的 Gyan full build，含 x264/x265） |
| 平台链接导入 | 依赖 yt-dlp | **随包**：由 `yt_dlp` 包构建独立 `yt-dlp.exe`，与主程序共享 `_internal` |
| 命令行客户端 | `python packaging/aivideo_cli.py ...` | **随包**：独立控制台 `aivideo-cli.exe`，与主程序共享 `_internal`；只访问本机服务 |
| 首次设置向导 | 有 PySide6 时原生向导，否则浏览器确认框 | **随包**：五页可操作向导（合规确认→组件下载/进度/取消→处理偏好→云服务状态→完成摘要），除合规页外均可跳过用默认；UI 与 web 产品令牌一致；原生向导完成前不自动进入主界面 |
| Agent skill | `skill/aivideo-studio` | **随包**：安装器把 `_internal\skill\aivideo-studio` 复制到安装根 `skill\aivideo-studio`；CLI 兼容 `_internal\skill` 旧布局 |
| 托盘与退出通知 | 系统浏览器 + 控制台；`一键启动.bat` 另含托盘 | 托盘四菜单（打开界面/打开日志/设置向导/退出）；设置向导直接打开，HTTP 重开只写请求文件；停机前广播 `app_shutdown`，已开标签页显示终态页 |
| 停止服务 | `一键停止.bat` / `python packaging/stop_server.py` | 托盘「退出视频信息提取台」、`aivideo-cli stop --yes`、`AIVideoStudio.exe --stop` 与开始菜单「视频信息提取台 停止服务」；均先 HTTP 优雅停机，失败再兜底强制结束进程树 |
| 窗口形态 | 系统浏览器 | **正式不引入 `pywebview`**：窗口形态为系统浏览器；安装时由 `CloseApplications` 处理文件占用，卸载前会先走 `--stop` 安全停止。启动器保留可选的 `pywebview` 代码分支，但不安装、不打包、不作为验收路径 |
| 云端 ASR / LLM / 搜索 | 可用（需 Key） | 可用（需 Key）；依赖随包 ffmpeg/ffprobe |

命令行安全门：破坏性/真实计费操作缺少 `--yes` / `--yes-cost` 时退出码 5 且不发请求；`videos add`、`videos batch` 与 `upload` 缺 `--yes` 时走 dry-run（退出码 0），其中 `add`/`batch` 会先调用 `/api/parse` 生成只读解析预览，`upload` 的 dry-run 不发请求。

### 2.12 抖音官方 CLI 双通道（只读发现）

抖音导入有两条互不替代的通道：

- **媒体通道（本机 Edge，不变）**：`app/pipeline.py` 的 `download_douyin` 继续负责打开本机 Edge、复用登录态、抓取页面与媒体；网页、插件与 `videos add` 的既有路径完全保留。
- **发现通道（官方 `douyin-open-cli`，只读）**：软件只读调用用户自行安装并扫码授权的官方 CLI，读取自有作品与收藏的作品 ID、标题和分享 URL。端点 `GET /api/douyin/official/status` 与 `GET /api/douyin/official/works` 不创建任务、不写任何抖音数据；CLI 侧对应 `aivideo-cli douyin status` 与 `aivideo-cli douyin works [--source own|favorites] [--count N]`。

边界与降级：

- 官方 CLI 仅提供 `auth login/status/logout`、`video list`、`video text/parse`、`user favorites`、`self update` 与 `help`，**没有媒体直链或下载能力**。因此官方通道只用于发现作品，取到链接后仍交给 Edge 管线获取媒体。
- 安装与扫码授权由用户自行完成（`douyin-open-cli auth login`）；软件不代用户登录，也不读取或记录其凭据。
- `works` 在未安装时返回 503 并提示官方安装方式，未登录或授权失效同样返回 503 并提示重新 `auth login`，CLI 执行失败返回 502；`status` 始终返回 200，用 `hint` 说明状态。任何情况下都可以继续手动粘贴作品链接导入，不影响原有 Edge 路径。
- 官方接口可能调整或下线；软件只做只读调用，异常时降级为提示，不阻塞导入。

**两套会话互不通用**：官方 CLI 的 OpenAPI Access Token **不能**转换成 `douyin.com`
网页 Cookie，因此不能用 CLI 授权自动登录下载浏览器，官方 CLI 本身也没有媒体下载能力。
媒体通道使用数据目录下独立的 `browser_profile`：首次在“从抖音账号导入”卡片或“平台账号”
卡点击“登录浏览器”，在弹出的 Edge 中完成一次登录；登录态保存在本机，长期有效，无需重复
登录。“官方 CLI 授权”和“下载浏览器：未登录/已登录”是两行独立状态，互不影响；行尾刷新按钮
可重新检测，已登录时也允许再次打开浏览器换号。

下载浏览器状态只读 profile 的 `Default/Network/Cookies`（缺失时回退 `Default/Cookies`），
只查询 `sessionid` / `sessionid_ss` 的 host/name 是否存在，**不读取 Cookie 值**；查询前把
数据库复制到临时文件，避免与正在运行的 Edge 争锁。相关端点：`GET /api/douyin/browser/status`
返回 `profile_exists`、`logged_in`、`cookie_count` 与中文 `hint`；`POST /api/douyin/browser/login`
用持久化 profile 可见窗口打开 `https://www.douyin.com/`，非阻塞，Edge 不存在时返回 503。

### 2.13 平台账号与外部 CLI 更新

抖音与B站的账号通道都依赖**外部 CLI**：抖音官方 `douyin-open-cli` 与B站社区
`bili-tools`（命令名 `bit`）。本软件只读调用它们，并提供“一键安装”受控副本：只安装
锁定的支持版本（抖音 `1.0.12`、B站 `1.0.4`）到独立目录
`%LOCALAPPDATA%\AIVideoStudio\external-cli\{douyin-open-cli|bit}`，下载必须通过 SHA256
校验，缺校验和或不匹配即失败关闭。应用更新时只在受控副本版本不等于锁定版本时后台自动
更新；用户经 winget/官方渠道自装的副本**绝不静默改写**，只提示可一键切换到支持版本。
软件不代登录、不代退出，也不读取它们的凭据文件。平台账号卡与首次设置向导的“组件与下载”
页都提供同一套“一键安装”按钮（进行中禁用并显示下载/安装/完成/失败四态，失败可重试）；
未安装时仍显示官方链接（可选文本复制）与安装命令；有新版本时黄色提示
“新版可用，建议更新”；大版本不兼容时红色提示；每行“刷新”按钮重新读取版本检查结果。

**统一切换流程（由前端执行）**：用户确认会清除当前 CLI 的本机凭据 → `logout` → `login/begin`
获取新二维码 → 用户本人扫码 → `login/complete` → 刷新 `status` 确认新的 `account_id`。

- 抖音：`POST /api/douyin/official/logout`、`POST /api/douyin/official/login/begin`、
  `GET /api/douyin/official/login/complete`；CLI 对应 `aivideo-cli douyin logout --yes`
  以及已有的 `login-begin` / `login-complete`。
- B站：`POST /api/bili/logout`、`POST /api/bili/login/begin`、`GET /api/bili/login/complete`；
  CLI 对应 `aivideo-cli bili logout --yes`。
- 两个 `logout` 都是破坏会话操作：缺少 `--yes` 时退出码 5，且不会发出任何请求。登录/扫码
  始终由用户本人完成。

**启动检查与版本信息**：应用启动时由 lifespan 起后台 daemon 线程检查两平台最新版（urllib
超时 5 秒，失败静默，不阻塞启动），结果写入数据目录的 `cli-versions.json`。只读端点
`GET /api/system/cli-updates`（CLI：`aivideo-cli system cli-updates`）返回 `checked_at` 与
两平台的 `installed`、`version`、`latest`、`update_available`、`compatible`、`install_url`。
抖音最新版取自官方版本接口；Windows 不支持其自升级，需按官方指南覆盖安装；B站最新版取自
GitHub Releases，外部副本更新用 `winget upgrade QwerProg.bili-tools`。响应每平台还带
`supported_version`（锁定支持版本）、`managed_version`（受控副本版本，无受控副本为
`null`）与 `install_in_progress`；`update_available` 语义不变（相对最新版）。启动时若发现
受控副本版本不等于锁定版本，会在后台自动更新到锁定版本（SHA256 校验通过才替换），
外部安装保持不动。受控安装端点：`POST /api/douyin/official/install`、
`POST /api/bili/install`（进行中 409），进度用对应的 `GET .../install/progress` 轮询。

**兼容基线**：两个通道只支持主版本 `1.x`（`>=1,<2`）。检测到大版本越界时，`status`、`works`、
`folders` 等通道端点返回 503 与中文提示“CLI 大版本不兼容，请等待软件更新或安装 1.x 版本；
手动粘贴链接导入不受影响”。此时以及未安装、未登录、CLI 调用失败时，都继续支持手动粘贴
视频链接导入，媒体获取与转写管线不变。

---

## 三、安装、构建、自检与测试

### 3.1 源码运行

前置：Windows 10/11 x64、Python 3.12、`ffmpeg` / `ffprobe` / `curl` 在 PATH、Node.js（仅测试）、Microsoft Edge（仅抖音导入）。

```bat
cd /d D:\AI-video
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.clean.txt
```

源码模式有两个启动入口：

- **纯服务入口**：`.venv\Scripts\python.exe run_server.py`。只启动本机服务（FastAPI + uvicorn），**不含**托盘、启动提示窗和首次设置向导，也不会自动打开浏览器；启动后按控制台提示访问 `http://127.0.0.1:8000`（端口被占用时在 8000–8020 顺延，实际地址写入 `runtime.json`）。适合开发调试和脚本调用。
- **完整桌面入口**：双击仓库根 `一键启动.bat`，或执行 `.venv\Scripts\python.exe packaging\desktop_launcher.py`。提供启动提示窗、单实例复用、系统托盘、首次设置向导、退出通知与安全停止。
- 需要桌面快捷方式时，在项目根执行 `.venv\Scripts\python.exe packaging\make_shortcuts.py`，生成或刷新「启动视频信息提取台.lnk」与「停止视频信息提取台.lnk」；`--verify` 只读校验，不修改。

`requirements.lock.txt` 锁定 38 个包（含 PySide6 6.8.3 四项）；CPU-only 为默认变体，CUDA 12 依赖在 `requirements.clean.txt` 注释块中按需启用。PySide6 用于首次设置向导，未安装时程序回退浏览器界面并提示完成设置，主功能不受影响。

### 3.2 构建（CPU-only 默认）

```bat
set AIVIDEO_CPU_ONLY=1
python packaging\make_source_offer.py --repo-url https://github.com/<owner>/<repo> --version 2.0.0 --commit <40 位 commit> --tag v2.0.0
pyinstaller --noconfirm --clean packaging\ai_video_studio.spec
.venv\Scripts\python.exe packaging\collect_notices.py --dist dist\AIVideoStudio --strict
"%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" packaging\installer.iss
```

- `AIVIDEO_CPU_ONLY` 默认开启；设为 `0` 才构建 CUDA 变体。CPU-only 会剔除 `nvidia-*` 轮子、NVIDIA 命名空间与散落的 CUDA/cuDNN DLL；GPU 组件不放进同一个安装包。
- PyInstaller 从依赖目录拣到的旧版 VC++ 运行库会被替换为当前 Windows `System32` 的 `msvcp140`/`vcruntime140` 系列，随包分发，用户无需另装 VC++ Redistributable。
- `packaging/vendor_tools.py` 从当前机器定位 ffmpeg/ffprobe，记录版本、来源、SHA-256 与商业义务到包内 `vendor_binaries.json`；缺工具时构建直接失败，避免产出“能启动但无法处理视频”的包。
- RapidOCR 的 `config.yaml` 与三个 `models/*.onnx` 显式收集；`collect_notices.py` 生成 `THIRD_PARTY_BUNDLE/`（含 `licenses/` 下的 GPL/LGPL 全文）、`compliance_report.json` 与 `SOURCE_OFFER.md` 副本，加 `--strict` 时发现违规、缺许可或缺有效源码提供书以退出码 2 阻断发布。
- spec 构建三个可执行入口：主程序 `AIVideoStudio.exe`、`yt-dlp.exe` 与 `aivideo-cli.exe`，三者共享 `_internal`；`aivideo-cli` 是第三个可执行入口（第二个控制台），使用独立 Analysis，hiddenimports 含 `cli_client`。
- 首次设置向导模块 `setup_wizard` 加入主程序 hiddenimports；PySide6 仅在构建机 `importlib.util.find_spec("PySide6")` 命中时用 `collect_submodules` / `collect_dynamic_libs` 收集 Qt 子模块、DLL 与 platforms/styles 插件，未安装时 spec 仍可解析。发布构建门禁要求构建机具备 PySide6。
- 仓库根 `skill/` 目录（Agent skill）随包进入 `_internal/skill/`；安装器把它复制到安装根 `skill\aivideo-studio`。目录不存在时 spec 跳过该条 datas，不阻断构建。
- `packaging/source_offer.py` / `make_source_offer.py` 生成 `SOURCE_OFFER.md`：未提供真实公开仓库 URL 时以退出码 2 失败；缺少 commit/tag 时写入 `{{COMMIT}}`/`{{TAG}}` 占位，`--strict` 会继续阻断。该文件同时被 spec 打进包根、被安装器放进 `{app}` 与 `{app}\docs`，缺失时 Inno 编译失败。
- `installer.iss` 提供每用户安装、停止快捷方式、卸载前安全停止与“是否保留用户数据”询问；`THIRD_PARTY_BUNDLE/MANIFEST.json` 缺失时 `#ifnexist` 直接让 Inno 编译失败，不会产出缺少 GPL/LGPL 全文的安装包。

> **构建事实边界**：v2.0.0 发布构建已按上述流程执行（PyInstaller 三入口 + `collect_notices --dist --strict` + Inno Setup），产物在 `dist/`（不入库），冻结版 `--self-check` 通过。安装、启动、停止、升级、卸载验收需要在干净 Windows 环境由使用者完成后才算发布验收通过；构建产物的大小/哈希等事实记录在被忽略的本地交接文件中，不写入本文以免漂移。

### 3.2.1 打包完整性审核

构建完成后、启动服务前，用清单驱动的审核确认发布物没有静默缺件：

```bat
.venv\Scripts\python.exe packaging\audit_dist.py --dist dist\AIVideoStudio
.venv\Scripts\python.exe packaging\audit_dist.py --dist dist\AIVideoStudio --json dist\audit.json
```

退出码 `0` 表示清单全部通过，`2` 表示存在任一阻断级缺失。`--json` 后不加路径（或传 `-`）时把完整报告写到 stdout；报告含逐项 `id/category/path/status/detail` 与 `summary`（total/passed/failed/skipped）。`packaging/release_gate.py` 在随包 skill 检查之后自动调用同一审核，失败时不启动服务。

清单逐项检查（每项缺失都阻断）：

- dist 根三个可执行入口：`AIVideoStudio.exe`、`yt-dlp.exe`、`aivideo-cli.exe`。
- `_internal/web/`：`index.html`、`app.js`、`app.css`、`brand.svg`、`pay-alipay.png`、`pay-wechat.png`。
- `_internal/extension/`：`manifest.json`、`popup.html/css/js`、`service-worker.js`、`content.js`、`sites.js`、`presets.js`，以及 `icons/` 下 4 个 PNG。
- `_internal/skill/aivideo-studio/`：`SKILL.md` 与非空的 `references/` 目录（至少一份参考文档）。
- `_internal/faster_whisper/assets/silero_vad_v6.onnx`：本地转写 VAD 模型，缺它时冻结版会报 ONNX 文件不存在。
- RapidOCR：`_internal/rapidocr_onnxruntime/config.yaml` 与 `models/*.onnx`；目标路径与 spec 的 `vendor_tools.rapidocr_asset_entries()` 一致，模型名取包内 `vendor_binaries.json`（清单缺失时按三个标准模型核对）。
- ffmpeg/ffprobe：按包内 `_internal/vendor_binaries.json` 的 `tools[].bundled_path` 在 `_internal/` 下核对文件；包内清单缺失时回退仓库 `packaging/vendor_binaries.json`，两者都没有则按 `ffmpeg.exe`/`ffprobe.exe` 默认名核对。
- Qt：随包存在 PySide6 时要求 `PySide6/**/platforms/qwindows.dll`；未带 PySide6 的构建记 `SKIP`。
- `_internal/icons/start.ico`。
- `_internal/` 根文档：`LICENSE`、`PRIVACY.md`、`THIRD_PARTY_NOTICES.md`、`SOURCE_OFFER.md`；`THIRD_PARTY_BUNDLE/MANIFEST.json` 与 `licenses/` 下 GPL-3.0-or-later、GPL-2.0、LGPL-2.1、LGPL-3.0 四份许可全文（空文件视为不完整）。

输出逐项 `PASS` / `FAIL` / `SKIP` 并给出汇总。分发边界如下：

- 随包分发：`aivideo-cli.exe`（命令行客户端）与 `yt-dlp.exe`（B站/YouTube 下载引擎）。
- `douyin-open-cli` 是抖音官方外部工具，按官方条款仅从官方渠道安装；本软件检测并调用用户已安装的版本，不随包再分发。
- `bili-tools`（命令名 `bit`）是 B站社区外部工具，本软件只检测并只读调用用户已安装的版本，不随包再分发。安装：`winget install QwerProg.bili-tools`（或按 https://github.com/qwerprog/bili-tools 自行安装）；登录由用户在终端运行 `bit auth login` 完成，凭据保存在 `%APPDATA%\bit\cookies.json`，本软件不读取该文件、不代登录。该通道仅提供收藏夹、观看历史、稍后再看与链接解析等发现能力，不提供写操作；媒体仍由随包 `yt-dlp` 与项目内解析管线获取。

### 3.3 自检

```bat
dist\AIVideoStudio\AIVideoStudio.exe --self-check --self-check-out dist\selfcheck.json
```

自检会导入 `av`、`faster_whisper`、`onnxruntime`、`rapidocr_onnxruntime`，检查 RapidOCR 的 `config.yaml`/模型数量，并确认 `ffmpeg`、`ffprobe`、`yt-dlp` 在随包 PATH 上；任一失败返回非 0。自检针对构建产物，本轮未构建时不可执行。

### 3.4 测试

```bat
.venv\Scripts\python.exe -m unittest discover -s tests -t .
```

当前结果以运行输出为准（`Ran ... tests` 与最终 `OK`；环境相关项可能跳过），本文不写死数量。测试全部为 `unittest`，使用临时 SQLite/临时目录，`tests/__init__.py` 有进程级离线守卫，非回环网络直接拒绝。

测试的真实性边界：API/流水线/前端行为测试是真实执行；打包测试是**源码字符串与纯函数断言**，dist 审核测试使用**临时假 dist 夹具**（不运行真实构建），UI 布局测试是 **CSS 正则**；自动化套件不包含构建产物运行、安装/升级/卸载、干净机器依赖、真实两进程锁竞争或真实商店审核。因此“测试全绿”不能单独证明发布形态可用。

### 3.5 Skill 注册（给 Agent 用户）

软件安装目录包含 `skill\aivideo-studio`（安装器把随包的 `_internal\skill\aivideo-studio` 复制到安装根；命令行客户端同时兼容 `_internal\skill` 旧布局；源码态在仓库根 `skill\aivideo-studio`）。安装后让 agent 发现本 skill：

```bat
"%LOCALAPPDATA%\Programs\AIVideoStudio\aivideo-cli.exe" skill-install
```

该命令把技能目录复制到用户级技能目录 `%USERPROFILE%\.agents\skills\aivideo-studio`（Kimi Code 扫描的技能目录）。源码态等价命令为 `.venv\Scripts\python.exe packaging\aivideo_cli.py skill-install`。也可以手动把安装目录的 `skill\aivideo-studio` 整个目录复制过去；`--dest DIR` 可指定其它目录。目标已存在且内容相同则幂等成功，内容不同则需 `--yes` 覆盖。用户要求 agent 安装本软件时，应同时执行该注册。

停止服务由托盘「退出视频信息提取台」、`aivideo-cli stop --yes`、`AIVideoStudio.exe --stop` 或开始菜单「视频信息提取台 停止服务」完成：先 HTTP 优雅停机并广播终态页，失败再兜底强制结束进程树。`stop` 属破坏性命令，需用户明确同意。

---

## 四、发布与合规状态

### 4.1 已验证修复（代码层与离线测试）

| ID | 问题 | 修复位置 | 验证方式 |
|---|---|---|---|
| B2 | 合规过滤删除 `libx264/libx265`，`av` 加载失败 | `packaging/ai_video_studio.spec`、`compliance_filters.py` 不再过滤，改为记录 GPL 义务 | 单元测试断言编码器保留；构建后由 `--self-check` 覆盖导入 |
| B3 | RapidOCR 未打模型与 `config.yaml` | spec 通过 `vendor_tools.rapidocr_asset_entries()` 收集，自检校验 | 测试断言 3 个 `.onnx` + `config.yaml` 进入 datas |
| B4 | ffmpeg/ffprobe 未随包 | spec 从本机收集到包根，启动器把包目录加入 PATH | `vendor_binaries.json` 记录版本/来源/SHA-256；自检检查工具存在 |
| B5 | 安装版无 `yt-dlp.exe` | 独立控制台 Analysis 从 `yt_dlp` 包构建，共享 `_internal` | spec/测试断言构建入口；启动器自检检查 `yt-dlp` |
| B1（工具部分） | 缺源码提供书与 copyleft 许可全文 | `packaging/source_offer.py` / `make_source_offer.py` 生成 `SOURCE_OFFER.md`；`packaging/licenses/` 提供 GPL-3.0/GPL-2.0/LGPL-2.1/LGPL-3.0 全文；spec 与安装器引用，`--strict` 阻断占位符 | `tests/test_packaging_assets.py` 覆盖渲染、占位符校验与入包 |
| B6 | 无停止入口、停止脚本不认启动器 | `desktop_launcher.py --stop/--dry-run`、`stop_server.py` 身份校验、安装器开始菜单与 `UninstallRun` | `tests/test_stop_server.py`、`tests/test_packaging_assets.py`；真实启停需在目标机复核 |
| H1 | 本地 ASR 被固定 `language="zh"` | `config.example.json` 置 `null`，`asr_backends.py` 用 `conf.get("language") or None` | 源码核对；本地语言项不再强制 |
| H2 | 抖音清单覆盖主视频导致“成功但为空” | `app/pipeline.py` 的 `_usable_manifest_video()` 仅在可用时覆盖 | 源码核对；相关回归在 `tests/test_pipeline_desktop.py` 等 |
| H3 | Q&A 永远取最早 N 条 | `app/db.py` 子查询 `ORDER BY id DESC LIMIT ?` 后外层正序 | `tests/test_qa_and_templates.py` |
| H4 | 字幕/翻译设置不落库 | `web/app.js` 的 `values` 与状态同步；六项设置统一校验 | 前端行为测试 |
| H5 | 图片搜索排序 `None` 比较 500 | `rows.sort(key=lambda x: (x.get("start") is None, x.get("start") or 0))` | `tests/test_visual_search.py` |
| H6 | 帧预览被 `backdrop-filter` 包含块改写 | 预览挂到页面级容器，按视口坐标定位，放不下则隐藏 | `tests/test_ui_regressions.py` 等 |
| H7 | 插件预检 OPTIONS 要求 Authorization | `app/main.py` 只校验已登记 Origin，写请求仍要求 Bearer | `tests/test_extension_behavior.py` |
| H10（关闭） | 插件配对与旧功能门冲突 | 前端移除置灰与功能门判断，插件配对始终可用；旧标记仅作本机数据保留 | `tests/test_frontend_v2.py`、`tests/test_ui_regressions.py`、`tests/test_web_contracts.py`；源码核对 |
| M3/M4 | worker 退出与回滚竞态 | `worker._loop` 检查 `_shutdown`；回滚带 epoch 栅栏 | `tests/test_worker_protocol.py`、`tests/test_reliability.py` |
| M5 | 零结果任务重建丢元数据 | 备份包含 `VIDEO_META_SNAPSHOT_KEY`，失败按快照恢复 | `tests/test_reliability.py` |
| M7 | 实体链接缓存不失效 | `entity_links.load_cache(vid, entities)` 与实体键绑定 | `tests/test_entity_links.py` |
| M8 | 翻译缓存不失效 | 缓存写入 `source_digest`（段号+文本），不匹配视为无缓存 | `tests/test_transcript_translate.py` |
| M9 | 图片/实体搜索无素材映射、伪造 `00:00` | `_attach_search_assets` 覆盖 OCR/语义，前端无 `assetIndex` 不显示时间 | `tests/test_visual_search.py`、前端测试 |
| M10–M12 | 自动总结 skipped 文案、Q&A 发送按钮、筛选后轮询、抖音清单降级 | `web/app.js` 状态机与 `allItems.some(...)`；`app/pipeline.py` 静默保留/降级 | 前端行为测试、`tests/test_pipeline_desktop.py` |
| M13–M15 | 插件端口、地址身份校验、隐私政策漂移 | 插件探测 8000–8020；保存前 `/healthz`；隐私政策按实现改写 | `tests/test_extension_behavior.py`、`tests/test_packaging_assets.py` |
| H9 | 说话人模型 SHA-256 为空、校验形同虚设 | `app/model_manager.py` 固定两个 HF commit 与实测 SHA-256，空值 `fail closed`，下载前与复用本地文件前都校验 | `tests/test_model_manager.py`；源码核对 |
| M2 | 说话人自动命名无开关、无条件外发字幕 | `speaker_auto_name_enabled` 默认 `False`，设置页显式开关；关闭时不发请求 | `tests/test_diarization_settings.py`、`tests/test_speaker_names.py` |
| 新增 | 环境体检无统一入口 | `app/env_check.py` 提供 `/api/system/environment`：ffmpeg/ffprobe/curl/yt-dlp/Edge/GPU/Whisper/说话人模型/路径逐项结构化结果 | `tests/test_commercial_api.py`；源码核对 |
| 新增 | 视觉用量未按实际 usage 记账 | `app/vision_understanding.py` 只记录上游真实返回的 usage；ASR 与联网搜索不写估算或占位 0 | `tests/test_vision_budget.py`、`tests/test_vision_understanding.py` |
| 新增 | 冻结版封面路径基准不一致 | `app/pipeline.py` 的 `_cover_rel_to_data()` 统一为相对 `DATA_DIR` | `tests/test_cover_paths.py` |
| H8（关闭） | 仅写请求有 `X-App-Token` | 启动阶段持久生成令牌（0600），默认保护全部 `/api/*`；`/healthz`、`/config.js`、静态资源与 `/api/extension/pair` 除外，SSE 查询参数与同源 HttpOnly Cookie 放行读取 | `tests/test_security_hardening.py`、`tests/test_security_api.py` |
| 新增 | 热词表 GET 失败后保存会覆盖服务器数据 | 前端标记加载失败并禁止保存（`web/app.js`） | 前端行为测试 |
| 新增 | exe 无图标/版本、安装器英文语言、无升级清理 | `packaging/ai_video_studio.spec` 使用 `packaging/icons/start.ico` 与 `packaging/version_info.txt`；`installer.iss` 使用 `ChineseSimplified.isl`、`[InstallDelete]`、`LicenseFile`/`InfoBefore`/`InfoAfter` | `tests/test_packaging_assets.py`；构建与安装器编译需在发布前重新执行 |
| 新增 | 窗口后端依赖未决 | **正式决定不引入 `pywebview`**：以系统浏览器为窗口形态，`--stop` 与开始菜单「视频信息提取台 停止服务」为安全停止路径 | 停止脚本与启动器测试覆盖；真实启停需目标机复核 |
| 新增 | 发布物可缺 `SOURCE_OFFER.md` | `make_source_offer.py` 缺真实仓库 URL 时退出码 2；spec 的 `require_source_offer()` 与 `installer.iss` 的 `Source` 条目缺 offer 时构建/编译失败 | `tests/test_packaging_assets.py`、`tests/test_release_gate.py` |
| 新增 | 合规确认可被绕过 | 未确认隐私/版权时创建任务返回 409；Web 设置页补确认入口；确认键移出通用设置白名单 | 合规门禁回归测试 |
| 新增 | 抖音临时分片残留、说话人超时进程未回收、逐图重建 OCR 引擎、场景检测硬依赖 `-fps_mode` | 分片清理与成品改名；`kill()` 后 `wait()`；OCR 引擎可跨图片复用；FFmpeg <5.1 时明确报错而非静默出空 | `tests/test_douyin_grab.py`、`tests/test_process_cancellation.py`、`tests/test_ocr_frames.py` |

### 4.2 剩余外部事项

当前首要事项是按 [3.2](#32-构建cpu-only-默认) 重新构建并在干净 Windows 环境完成全链路验收；其余为发布与运营侧的外部事务，仓库内工具已准备相应阻断与校验。

| 项 | 现状 | 关闭条件 |
|---|---|---|
| **公开仓库 URL / commit / tag** | `master` 没有任何 commit、没有 remote；`make_source_offer.py` 缺真实 URL 时以退出码 2 失败，不会伪造地址 | 建立 git 基线，公开源码仓库，打 `v2.0.0` tag，取得 40 位 commit |
| **真实发布 `SOURCE_OFFER.md`** | 生成器、spec 入包、安装器引用与 `--strict` 阻断都已就绪；因缺真实发布元数据，尚未生成有效 offer | 用真实 URL + commit/tag 生成 `SOURCE_OFFER.md`，重新构建并确认安装器把它放进 `{app}` 与 `{app}\docs` |
| **干净环境安装 / 启动 / 升级 / 卸载验收** | 打包定义与离线测试已就绪；最近一轮未重新构建，`dist/` 为旧产物 | 重新构建后，在干净 Windows 环境完成正常启动、二次复用、dry-run/正式停止、覆盖升级及卸载“保留/删除用户数据”两条分支 |
| **商店审核** | Edge Add-ons / Chrome Web Store 均未提交；无商店主页 URL、截图与支持地址 | 准备材料并完成一次真实审核 |
| **公开支持渠道** | 界面不常驻个人联系方式；赞助页最深档位在用户确认后展示作者手机与 QQ（作者批准公开），不作为工单渠道 | 发布页/商店页提供可用的支持邮箱或工单渠道 |

代码签名同样属于外部配置（证书采购与签名流程），不影响上述五类的技术准备；未签名不改变功能与许可，但会触发 SmartScreen 提示。

### 4.3 此前已关闭的代码层问题（按主题归并）

以下历史审计项已落地并有测试覆盖，编号沿用旧审计便于对照；它们不代表发布验收已完成。

- **中危项（M1、M2、M6、M18）**：云端 ASR >20 MB 自动回退本地并提示；说话人自动命名改为默认关闭的显式开关；流式总结 409 路径只释放一次锁；用量账本只记录上游真实返回的 usage，ASR 与联网搜索不写估算或占位 0。
- **资源与清理**：事件缓冲按视频以 `deque(maxlen=500)` 封顶；抖音 `partN.mp4` 成功后清理并统一改名为 `source.mp4`；说话人分离子进程 `kill()` 后 `wait()` 回收；OCR 引擎可跨图片复用（`engines_initialized` 计数可核对）；封面抓取一次解析后直连已校验公网 IP，`GET /cover` 只读缓存/占位图。
- **时间与路径**：场景检测块结束时间取下一真实帧时间；冻结版封面统一按 `DATA_DIR` 归一；FFmpeg <5.1 缺 `-fps_mode` 时给出明确错误；无时间素材用 `t=None` + `source_kind/source_ref/source_label`，不伪造 `t=0`。
- **一致性与配额**：`backup_results` 使用 `BEGIN IMMEDIATE` 事务快照；任务删除清理 `entity_links`/`translations` 缓存；`put_settings` 密钥与其它字段同一事务；删除/重处理/重试/强制重建清理 `_summary_locks`；上传有 Content-Length、磁盘余量与频率限制，批量导入限制条数/URL 长度并提供 `background=true` + `/api/batch-imports/{job_id}`；本地文件去重按 `realpath + normcase` 归一。
- **前端细节**：合规弹窗“稍后再说”/Esc 不写永久跳过标记；热词 GET 失败禁止保存覆盖；键盘可操作的完整 `role="button"`；设置面板 `inert` 与焦点恢复；320px 控制条不溢出；空简介不占位；重新总结同步实体链接；`loadSummary()` 不重置译文/字幕开关；主视频加载失败可见可重试；摘要轮询超时给出可操作失败状态；新轮次清理轮询、译文缓存、阶段历史与在途响应；倍率切换不串任务。
- **安全、打包与隐私**：运行期持久生成 `X-App-Token` 并默认保护全部 `/api/*`；错误体统一擦除已配置密钥；exe 图标与版本资源、中文安装语言、`[InstallDelete]`、卸载前 `--stop`；`SOURCE_OFFER` 在生成、spec 与 Inno 三处均有阻断。

---

## 五、数据、隐私与外部调用边界

### 5.1 目录与数据库

三个根目录由 `app/runtime_paths.py` 统一解析，均可用环境变量覆盖（`AIVIDEO_DATA_DIR` / `AIVIDEO_CACHE_DIR` / `AIVIDEO_MODELS_DIR`）：

| 路径 | 源码模式 | 冻结安装版 |
|---|---|---|
| 程序目录 `PROGRAM_DIR` | 仓库根 | `sys._MEIPASS`（`_internal`） |
| 数据目录 `DATA_DIR` | 仓库根 | `%LOCALAPPDATA%\AIVideoStudio` |
| 缓存/模型 `CACHE_DIR` / `MODELS_DIR` | 源码模式与数据目录同为仓库根，模型在 `<仓库根>\models` | `DATA_DIR\cache` 与 `DATA_DIR\cache\models` |

`data/app.db` 核心表：`videos`、`segments`、`ocr_blocks`、`visual_blocks`、`speakers`、`summaries`、`result_backups`、`qa_messages`、`settings`、`stage_timings`。`work/<vid>/` 存原视频、音频、抽帧、图片/动图/实况附属文件与 `content_manifest.json`；另有 `translations/`、`entity_links/`、`logs/app.log`、`terms.txt`、`config.json`、`runtime.json`。

### 5.2 持久化与恢复

- 页面用 `last_vid` 与 `?vid=` 双向同步，刷新/重启恢复上次任务，只读已有总结，不自动重生成。
- 总结与状态写库；重跑/重建前把含 `summaries` 的结果整包备份到 `result_backups`（含元数据快照），成功提交、失败回滚；服务重启遗留的 `running` 收口为可重试终态。
- `result_epoch` + `result_complete` 作为轮次栅栏，迟到写入不会产生孤儿行。

### 5.3 密钥存储

- Windows DPAPI；macOS Keychain；Linux Secret Service。后端不可用时**拒绝保存明文**；旧密文 rewrap 失败保留原值并要求重填。
- 设置读取只回掩码（前 6 后 4）；配对码只显示一次并恒定时间比较。
- 日志不落密钥；上游异常正文在回显到 API / `summary.error` 前会统一擦除已配置密钥（设置表与环境变量来源），并有 `tests/test_redaction_unified.py` 回归。

### 5.4 外部调用边界（谁在什么时候发出什么）

| 动作 | 目标 | 发送内容 | 触发方式 |
|---|---|---|---|
| AI 总结 / 追问 / 翻译 | 用户配置的 OpenAI 兼容 LLM | 字幕、OCR、画面语义、简介、实体、问题 | 自动总结开启或手动点击 |
| **说话人自动命名** | 同上 | 带说话人编号、段号与原文的关键字幕片段（预算内，最多约 16000 字符，不含音视频） | 仅在设置中显式开启「AI 自动命名说话人」且已配置总结接口时；默认关闭 |
| 云端 ASR | 火山引擎豆包 | 音频（≤20 MB base64，或公网 URL） | 用户选择云端 |
| 画面语义 | 用户配置的视觉模型 | 抽帧图片（压缩后） | 开启画面语义 |
| 联网检索 | `https://api.deepseek.com/v1/tools/search` | 查询词 | 开启联网检索；无 Key 时零请求降级 |
| 模型下载 | HuggingFace / GitHub Release | 无用户内容 | 首次使用或手动下载 |
| 平台导入 | B 站 / YouTube（yt-dlp）、抖音（本机 Edge） | 链接；抖音登录态由 `browser_profile` 持久化，`cookies/douyin.json` 仅为遗留的可选覆盖、无界面入口 | 用户导入 |
| 封面抓取 | 远端图片 URL | 无用户内容 | 读取封面接口（GET 有写副作用） |
| **测试连接 / 测试 ASR / 测试视觉 / 测试搜索 / 模型列表** | 各服务商 | 真实请求：LLM 消耗 token、test-asr 真实转写、test-vision 生成图片、test-search 真实检索 | 用户点击；界面已提示“会发起一次真实请求，可能产生少量费用” |
| 插件 | 仅 `127.0.0.1` / `localhost` | 链接、页面 URL、任务查询 | 用户操作 |

明确不会发生：无遥测、无广告 SDK、无自动更新、无开发者中转；未配置云端能力时不发起对应请求。

### 5.5 本机安全边界

已有：只监听回环、`TrustedHost` 校验、写请求 Origin / `Sec-Fetch-Site` 校验、严格 CSP、生产关闭 `/api/docs`、路径 `realpath` 包含性校验、上传 `.part` 原子发布与 Content-Length/磁盘余量/频率限制、重定向逐跳同源校验（Authorization 不跨主机）、封面抓取防 DNS rebinding、错误体擦除密钥。

默认保护：启动阶段在本机数据目录持久生成 `X-App-Token`（原子写、`0600`），**默认保护全部 `/api/*`**；仅 `/healthz`、`/config.js`、静态资源以及首次配对入口 `/api/extension/pair` 免令牌。浏览器页面通过 `/config.js` 下发的 `HttpOnly`、`SameSite=Strict` Cookie 读取媒体，SSE 可用查询参数携带令牌，已配对插件用独立 Bearer。写请求仍要求请求头令牌或已配对 Bearer，Cookie 不授权写操作。

剩余暴露面只在“同机其他用户/低权限进程”这一场景：能读取本机令牌文件的进程可以冒充页面访问 API；这需要操作系统账户隔离与磁盘加密配合，不属于软件可单独消除的边界。

### 5.6 隐私文档

`PRIVACY.md` 已按实现更新：无账号、无遥测、无自动更新，云端调用逐项列出数据范围与触发条件，并说明首次设置向导内的隐私/版权确认、Web 设置页补确认入口与自愿赞助的本机标记。抖音导入的浏览器登录态与 `browser_profile` 保存范围以 `PRIVACY.md` 为准；不想保留登录态时可删除该目录。`extension/PRIVACY_POLICY.md` 已按插件实现改写，支持渠道统一指向商店页/发布页。

界面不常驻个人联系方式；赞助页最深档位在用户确认后展示作者手机与 QQ（作者批准公开），不作为支持工单渠道。公开支持渠道与商店主页随发布落地，商店审核仍是外部事项。

---

## 六、API 概览

所有端点同源、仅回环；生产默认关闭 `/api/docs`。以下只是常用示例，完整路由与参数以 `skill/aivideo-studio/references/api.md` 与服务端 OpenAPI 为准。

```
GET  /healthz · /api/system/{info,environment,storage}   存活（版本在 X-App-Version 头）、路径/用量、体检、磁盘
GET|POST /api/system/setup-wizard · POST /api/system/setup-wizard/reopen   首次设置向导状态、完成与重开请求
GET  /api/app/events                                     全局 SSE（停机前推送 app_shutdown）
POST /api/system/shutdown                                停止整个服务（先应答，约 0.5 秒后优雅停机）
POST /api/system/storage/cleanup                         清理已完成任务的媒体文件
GET  /api/models/diarization                             说话人模型状态与下载进度
POST /api/models/diarization/download                    下载说话人模型（需 consent）
GET  /api/models/diarization/progress                    下载进度
GET|PUT /api/terms · POST /api/terms/add                 热词表
GET|POST /api/videos · POST /api/parse · /api/parse/playlist · /api/uploads · /api/videos/batch
GET  /api/batch-imports/{job_id}                         批量导入进度
POST /api/videos/{vid}/{continue,reprocess,pause,resume,ocr} · DELETE /api/videos/{vid}
PUT|DELETE /api/videos/{vid}/speakers/{speaker}          说话人改名、撤销
GET  /api/videos/{vid}/{timeline,events,stream,cover}    时间线、SSE、媒体流、封面
GET  /api/videos/{vid}/frames[/{frame_name}] · /assets[/{i}][/motion]   抽帧、混合素材、实况/动图视频
GET  /api/search                                         跨任务搜索
GET  /api/videos/{vid}/summary · POST /summarize[/stream]        读取已存总结、生成/流式总结
GET|POST|DELETE /api/videos/{vid}/qa · POST /qa/stream   追问历史/提问/清空/流式
GET|POST /api/videos/{vid}/translate · /entity-links · GET /api/entity-overview
GET  /api/videos/{vid}/export?fmt=md|srt|vtt|txt         导出
GET|PUT /api/settings · GET /api/providers · /api/search-providers · /api/summary-templates
POST /api/settings/{test,test-asr,test-vision,test-search,models}
POST /api/settings/extension-token · POST /api/extension/pair     一次性配对码、插件配对（免令牌）
GET  /api/douyin/official/status                         抖音官方 CLI 安装/登录状态（只读）
GET  /api/douyin/official/works?source=own|favorites&count=N    官方发现自有作品/收藏（只读，不建任务）
GET  /api/douyin/browser/status                          下载浏览器 profile/登录态（只读 Cookie host/name）
POST /api/douyin/browser/login                           可见窗口打开抖音登录页（复用 browser_profile）
POST /api/douyin/official/logout · /api/bili/logout      退出平台账号（清除外部 CLI 本机凭据）
POST /api/douyin/official/install · /api/bili/install    一键安装/更新受控 CLI 副本（锁定支持版本，进行中 409）
GET  /api/douyin/official/install/progress · /api/bili/install/progress  安装进度（downloading/installing/done/error）
POST /api/bili/login/begin · GET /api/bili/login/complete     B站扫码登录（前端执行，用户本人扫码）
GET  /api/bili/{status,folders,fav,history,later,resolve}    B站外部 CLI 只读发现
GET  /api/system/cli-updates                             外部 CLI 安装/版本/兼容性检查（含 supported_version、managed_version、install_in_progress）
```

契约注意：`/api/*` 默认要求 `X-App-Token`（或同源 Cookie、已配对插件 Bearer），仅 `/healthz`、`/config.js`、静态资源与 `/api/extension/pair` 免令牌；`GET /config.js` 会下发 `HttpOnly` 同源 Cookie 供媒体读取。`segments_since` 语义是“含该 idx”，第三方按文档传“最后一段 idx”会重复最后一段。

---

## 七、近期改进（压缩版历史）

- **本轮产品体验**：合规强制门禁（未确认时创建任务 409，Web 设置页可补确认）；首次设置向导（发布构建强制 PySide6，原生向导完成前不自动进入主界面）；托盘四菜单；停机前 `app_shutdown` 让已开标签页显示终态页；完整 `aivideo-cli` 与 `skill/aivideo-studio`；赞助页改为三档自愿支持、仅本机标记；spec 增加第三个可执行入口（第二个控制台）与 PySide6 条件收集。
- **播放与字幕**：悬浮字幕固定两行、预览与全屏字号分别取各自设置（`subs_font_size` / `subs_font_size_fullscreen`）；溢出固定为平滑滚动（三段曲线+阅读速度封顶+超速自动分段），背景不透明度可调，暂停时保留；译文开启联动悬浮字幕，翻译为后台作业，按钮显示"翻译中 x/y 段"进度并实时渲染部分译文。
- **总结可靠性**：总结与状态持久化；`result_epoch` + `result_backups` 的备份/提交/回滚（含零结果元数据快照）；重启遗留 `running` 收口；刷新恢复上次任务；失败保留旧总结；Q&A 取最新 N 条。
- **混合素材与交互**：图片/动图/实况独立编号与 clip-local 字幕；WebP MIME；轮播 pending/settled 与面板隔离；静态图不显示播放控件、动图/实况复用同一套玻璃控制条，初次进入与往返切任务均稳定，旧媒体事件不复活控件；四页设置、Popover 提示、窄屏单列、任务行实时状态、简介展开与快捷键；帧预览视口定位。
- **导入与语言**：批量/分 P；抖音人工登录提示、标题与简介清洗、无有效主视频时静默保留或降级；纯音频模式；豆包语言三态（留空 / auto / 指定）；本地 Whisper 语言不再固定 `zh`。
- **安全与工程**：密钥存储无明文回退；一次性配对码 + 独立 Bearer + Origin 绑定；路径包含性校验、CSP、生产关闭 docs；单实例锁、端口回退、原子写 `runtime.json`、离线测试守卫、前端 Node VM 行为测试；`X-App-Token` 客户端注入。
- **此前收尾轮**：说话人模型固定 HF revision + SHA-256 并 `fail closed`；默认 `X-App-Token` 保护全部 `/api/*`；视觉用量按真实 usage 记账；冻结版封面路径归一；热词加载失败禁止覆盖保存；`speaker_auto_name_enabled` 默认关闭；exe 图标/版本、中文安装语言、`[InstallDelete]`、卸载前 `--stop`；确定不引入 `pywebview`；`SOURCE_OFFER` 在生成、spec、Inno 三处阻断。构建与验收状态以本文构建说明和 [3.4](#34-测试) 为准。

---

## 八、文档范围与免责声明

- 本文档只描述当前磁盘代码事实，不构成发布验收结论；本轮未构建，`dist/` 旧产物不可作为可用性证据。
- 发布前仍需处理：**公开仓库 URL/commit/tag**、**真实发布 `SOURCE_OFFER.md`**、**干净 Windows 环境全链路验收**、**商店审核**、**公开支持渠道**与代码签名（详见 [4.2](#42-剩余外部事项)）。在这些事项关闭前，不得宣称“已合规发布”或“开箱即用”。
- 法律相关表述仅为风险提示，不构成法律意见。
