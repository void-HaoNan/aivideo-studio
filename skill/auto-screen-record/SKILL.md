---
name: auto-screen-record
description: >-
  通用「全自动操控 Windows 软件 + 录屏」技能：对任意项目（Web 应用 / 桌面软件）自动执行演示操作并录制干净原片＋逐动作光标日志。
  当用户要自动操作某个软件录演示、收集演示素材、把重复录屏流程沉淀为自动化时使用。触发词：自动录屏、操控电脑录制、演示素材、录屏自动化、screen recording automation。
  不适用于：单张截图、视频剪辑/推拉镜头/逐帧标注/去死时间/格式规整（交给剪辑 agent）、已有视频格式转换。
  Use to auto-control ANY Windows app and record raw demo footage. Project-specific drivers are written on the fly
  by the agent following the Discover→Rehearse→Record method in this skill, NOT shipped with the skill.
---

# 全自动操控 + 录屏（通用技能）

对**任意项目**自动执行演示操作并录制干净原片。**双路径**：Web 应用走 Playwright 一体化（record_web），桌面软件走 WGC 单窗口采集（record_window --capture wgc，抗遮挡/无需置前/无非目标入镜）+UIA，无 windows-capture 时回退 DXGI(ddagrab)。本 skill 只提供**通用录制核心 + 驱动编写方法论**；
**具体项目的演示驱动由当时的 agent 现写**，不随 skill 附带。目标：现写的驱动**首次正式录制就达到校准质量**，不反复试错。

**职责边界**：本 skill 只操控＋录制＋收集素材。剪辑/推拉镜头/标注/去死时间/规整交给剪辑 agent。

## 核心原则（决定首次成败）
1. **先读真实状态，再动手**：死脚本假设固定状态是一切事故根源。动手前读环境状态＋软件真实状态。
2. **三段式 Discover→Rehearse→Record，绝不跳过排练直接录**：
   - **Discover 探测**：读目标页面/窗口，dump 可交互元素（按钮/输入/选择/可点区域）与真实选择器，不凭空假设。
   - **Rehearse 排练**：以 dry-run 跑一遍操作序列，校验每步选择器命中、状态到达、时序合理；修正后才正式录。
   - **Record 录制**：排练通过才正式录，一次到位。
3. **稳健选择器**：优先 role/可见文本/稳定 id（`getByRole`/`getByText`/`#stableId`），脆弱 CSS/nth-child 兜底。选择器来自 Discover 实测，不猜。
4. **等真实状态，不硬等**：等元素可见/可用、等接口就绪、等流式内容长度稳定；不用固定 sleep 赌时序。
5. **操作快、展示停**：操作类点击/移动快（move≈0.25s、点击后 wait≈0.35s）；展示类内容停 1–2s。巡览一遍过，不重复滑动/悬停。

## Inputs to collect
- 目标软件与演示操作序列（哪些界面/功能、顺序）。
- 录制画框（默认主屏 `0,0,1920,1032` 不含任务栏；托盘类用全屏 `0,0,1920,1080`）。
- 输出目录、日志目录（`SCREENREC_LOG_DIR`）、干净浏览器 Profile（`SCREENREC_EDGE_PROFILE`）。
- 付费/破坏性操作（翻译/AI 追问/重处理/删任务/改设置/安装/停服务）——**先征得用户同意**。
- 演示对象是否动态——动态则运行时读，不写死 ID。

## Procedure
1. **预检环境**：`scripts/state_probe.py --hwnd <目标> --port <CDP>`。屏幕锁→请用户解锁；目标不在主屏→重启干净浏览器回主屏。
2. **Discover**：读软件真实状态（CLI/API/CDP/UIA），dump 目标页可交互元素与选择器；确定演示对象（动态则运行时取）。
3. **准备干净环境**：Web 用 `launch_edge.py --clean --profile <独立Profile> --port 9222`；桌面窗口用 winctl 置前。只动被录目标，不碰用户其它窗口。
4. **异步预处理**：翻译等耗时异步操作先预缓存，录制时秒开（避免处理等待入镜）。
5. **现写驱动**：按 references/driver-guide.md 的模板写操作序列（真实输入 ctl + 定位 cdp/uia）。**预载目标页**，驱动检测已在目标页则跳过 goto（免开头整页刷新闪烁）。
6. **Rehearse 排练**：dry-run 跑驱动，逐步校验选择器命中/状态到达；修正到全绿。
7. **Record（先判目标类型选路径）**：
   - **Web 应用**→`record_web.py --url <URL> --out <目录> --driver <web驱动>`（Playwright 内置录屏+光标 overlay，驱动提供 run(page,args)）。无视口污染/光标闪烁。
   - **桌面/安装器/托盘**→`record_window.py --capture wgc --rect … --out … --driver <驱动> --hwnd <目标>`（WGC 单窗口抗遮挡、无需置前铺满、无非目标入镜，需 windows-capture；无则 `--capture ddagrab --auto-front`，旧 ffmpeg 再回退 gdigrab；托盘段露任务栏不用 --auto-front）。后台线程持续抽干驱动 stdout/stderr。
8. **等内容完整**：AI 流式回答等长度稳定再判完成，停留 1–2s 展示。
9. **录后质检**：见 references/quality-checklist.md。画面无污染、内容完整、开头无刷新闪烁。剪辑交给剪辑 agent。

## 安全硬规则（违反即失败）
- 付费/联网、破坏性操作先征得同意；只读命令不需要。
- 隐私：不拍用户桌面/任务栏/浏览历史/用户窗口；用独立干净 Profile。
- 窗口：只对「当前被录目标窗口」最大化+置前；不最小化/还原/关闭其它窗口。
- 鼠标介入即停：用户大幅移动鼠标（约 60px）立即停并询问；小幅漂移不判停。
- 密钥掩码：云端密钥全程掩码，不打印/不落盘/不进日志；读设置只取所需字段。
- 不自行停止/重启用户服务；需要时先征得同意。

## Output contract
每段产出：原片 `<名>.mp4`、光标日志 `<名>_cursor.jsonl`（逐动作 {t,x,y,a,target}）、`<名>.sidecar.json`（rect/fps/start_epoch_ms/目标跟踪/污染检测）。
**不做**标注版/camera 镜头/区域截图/回放/去死时间/规整。

## Failure handling
- 屏幕锁→停下请用户解锁。目标被挪副屏/销毁→中止保留已录，重启干净浏览器回主屏。
- 鼠标介入→立即停并询问，不自动重试。同输出双开→命名互斥锁拒绝第二个。
- **驱动 stdout 必须持续抽干**：否则管道写满后 print 阻塞、录制中途卡死（看似卡在某步）。
- **gdigrab 光标闪烁**：抓帧时 SetCursorPos 重定位光标致多屏/高DPI 闪烁；可 `--draw-mouse 0` 或改 ddagrab（见 references/lessons.md）。
- 详见 references/lessons.md。

## Windows (win32) platform notes
- PowerShell 5.1：`& '<python>' '<script>' …`；不支持 `&&`；单引号字面量。
- Python 用目标软件 venv（cv2/numpy/uiautomation/playwright/pywin32/comtypes）；ffmpeg/ffprobe 在 PATH。
- 中文/空格路径加引号；驱动参数路径用正斜杠（shlex 吃反斜杠）。
- Playwright sync API 非线程安全：evaluate 在主线程；看门狗独立线程只监控。