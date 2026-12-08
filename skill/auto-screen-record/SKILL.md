---
name: auto-screen-record
description: >-
  全自动操控 Windows 电脑并录制软件演示，产出干净录屏原片＋逐动作光标日志。
  当用户要自动操作某个软件并录屏、收集演示素材、把重复的录屏流程沉淀为自动化时使用。
  触发词：自动录屏、操控电脑录制、演示素材、录屏自动化、screen recording automation。
  不适用于：单张截图、视频剪辑/推拉镜头/逐帧标注/去死时间/格式规整（这些交给剪辑软件 agent）、已有视频的格式转换。
  Use when the user asks to auto-control a Windows app and record raw demo footage, or turn a repeated
  recording workflow into automation. Editing / camera zoom / annotation / dead-time trimming / normalization
  belong to the editing-software agent, not this skill.
---

# 全自动操控 + 录屏（通用 · 只录制）

把「操控软件 → 录屏」做成可复用管线，产出**原始录屏素材**。**核心原则：先读真实状态，再动手；
脚本负责高效执行，状态判断负责不出错。** 死脚本假设固定状态是本流程一切事故的根源。

**职责边界：本 skill 只负责操控＋录制＋收集素材。** 剪辑、推拉镜头、逐帧标注、去死时间、
VFR→CFR 规整等一切视频处理，交给剪辑软件（如 OpenFilm）的 agent，不在本 skill 内做。

## Inputs to collect
- 目标软件与要演示的操作序列（哪些界面/功能、顺序）。
- 录制画框（默认主屏 `0,0,1920,1032`，不含任务栏；托盘类才用全屏 `0,0,1920,1080`）。
- 输出目录、日志目录（`SCREENREC_LOG_DIR`）、干净 Edge Profile（`SCREENREC_EDGE_PROFILE`）。
- 是否涉及付费/破坏性操作（翻译、AI 追问、重处理、删任务、改设置、安装、停服务）——**先征得用户同意**。
- 演示对象是否动态（如「当前第一个视频」）——动态则运行时读，不写死 ID。

## Procedure
1. **预检读状态**：`scripts/state_probe.py --hwnd <目标> --port <CDP>`。屏幕锁→请用户解锁；目标不在主屏→重启干净 Edge 回主屏。
2. **读软件真实状态**：用目标软件自己的接口/CLI 读当前状态。动态目标运行时取。
3. **准备干净环境**：`launch_edge.py --clean --profile <独立Profile> --port 9222`。只杀本 Profile 的 Edge，不碰用户的。
4. **异步操作预处理**：翻译等耗时异步操作**先预缓存**，录制时秒开（避免处理等待入镜）。
5. **预载免导航**：录制前先 `goto` 到目标页并等就绪；驱动检测已在目标页则**跳过 goto**——整页重载会在开头造成刷新闪烁。
6. **录制**：`record_window.py --rect … --out … --driver <驱动> --hwnd <目标> --auto-front`。
   驱动用真实鼠标/键盘（ctl.py）+ 光标日志；`--auto-front` 只最大化/置前**被录目标窗口**（托盘类露任务栏时不用 --auto-front）。
7. **等待内容完整**：AI 流式回答等「长度稳定不增长」才算完成，再停留 1–2s 展示。
8. **节奏**：操作类点击/移动要快（move≈0.25s、点击后 wait≈0.35s）；展示类内容停留 1–2s。避免重复滑动/悬停。
9. **录后质检（只查录制质量）**：画面无污染、内容完整、目标全程在画框。见 references/quality-checklist.md。
   剪辑/标注/规整不在此做——把原片＋光标日志交给剪辑 agent。

## 安全硬规则（违反即失败）
- **付费/联网、破坏性操作先征得同意**再加 `--yes`/`--yes-cost`；只读命令不需要。
- **隐私**：不拍用户桌面/任务栏/浏览历史/用户窗口；录制用独立干净 Profile。
- **窗口**：只对「当前被录目标窗口」最大化+置前；不最小化/还原/关闭其它窗口。
- **鼠标介入即停**：用户大幅移动鼠标（阈值约 60px）立即停止并询问；小幅漂移不判停。
- **密钥掩码**：云端密钥全程掩码，不打印/不落盘/不进日志（读设置只取所需字段）。
- **不自行停止/重启用户服务**；需要时先征得同意。

## Output contract
每段产出（输出目录下）：原片 `<名>.mp4`、光标日志 `<名>_cursor.jsonl`（ctl 逐动作 {t,x,y,a,target}）、
`<名>.sidecar.json`（rect/fps/start_epoch_ms/目标跟踪/污染检测）。
**不做**标注版/camera 镜头/区域截图/回放/去死时间/规整——那些是剪辑 agent 的事。

## Failure handling
- 屏幕锁 → 停下请用户解锁，不硬录。
- 目标窗口被挪副屏/销毁 → 中止并保留已录；重启干净 Edge 回主屏再录。
- 鼠标介入 → 立即停，向用户报告并询问下一步，不自动重试。
- 同一输出被双开 → record_window 命名互斥锁会拒绝第二个；先清残留进程。
- **驱动 stdout 必须被持续抽干**：record_window 用后台线程读驱动 stdout/stderr，否则管道写满后驱动 print 阻塞、录制中途卡死。
- 详见 references/lessons.md。

## Examples
Input: 「自动打开某软件，把它的 AI 总结功能录成演示素材。」
Output: state_probe→读状态→干净 Edge→预载→record，产出原片＋光标日志＋sidecar；AI 回答完整、画面干净。
完整 AIVideoStudio S00–S16 示例见 scripts/examples/ 与 references/example-aivideo.md。

## Windows (win32) platform notes
- Shell 为 PowerShell 5.1：用 `& '<python>' '<script>' …`；不支持 `&&`；单引号字面量。
- Python 用目标软件 venv（含 cv2/numpy/uiautomation/playwright/pywin32/comtypes）；ffmpeg/ffprobe 需在 PATH。
- 路径含中文/空格要加引号；驱动参数里的路径用正斜杠（shlex 会吃反斜杠）。
- 环境变量：`SCREENREC_LOG_DIR`（日志/备份）、`SCREENREC_EDGE_PROFILE`（干净 Profile）。
- Playwright sync API 非线程安全：evaluate 必须在主线程；看门狗用独立线程只监控、不并发调 evaluate。