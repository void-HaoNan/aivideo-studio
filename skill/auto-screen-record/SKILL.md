---
name: auto-screen-record
description: >-
  全自动操控 Windows 电脑并录制软件演示，产出「去死时间 + 逐帧光标标注」的录屏素材。
  当用户要自动操作某个软件并录屏、做带鼠标坐标/时间戳标注的演示素材、把重复的录屏流程沉淀为自动化、
  或要求精剪录屏去掉重复帧/只留必要操作时使用。触发词：自动录屏、操控电脑录制、演示素材、
  光标标注录屏、去重复帧、录屏自动化、screen recording automation。
  不适用于：单张截图、纯视频剪辑（无操控录制）、已有视频的格式转换。
  Use when the user asks to auto-control a Windows app and record an annotated demo,
  turn a repeated recording workflow into automation, or trim duplicate/dead frames from screen recordings.
---

# 全自动操控 + 录屏（通用）

把「操控软件 → 录屏 → 去死时间 → 逐帧标注」做成可复用管线。**核心原则：先读真实状态，再动手；
脚本负责高效执行，状态判断负责不出错。** 死脚本假设固定状态是本流程一切事故的根源。

## Inputs to collect
- 目标软件与要演示的操作序列（哪些界面/功能、顺序）。
- 录制画框（默认主屏 `0,0,1920,1032`，不含任务栏；托盘类才用全屏）。
- 输出目录、日志目录（`SCREENREC_LOG_DIR`）、干净 Edge Profile（`SCREENREC_EDGE_PROFILE`）。
- 是否涉及付费/破坏性操作（翻译、AI 追问、重处理、删任务、改设置）——**先征得用户同意**。
- 演示对象是否动态（如「当前第一个视频」）——动态则运行时读，不写死 ID。

## Procedure
1. **预检读状态**：跑 `scripts/state_probe.py --hwnd <目标> --port <CDP>`。
   原因：屏幕锁、窗口被挪副屏、目标销毁都会让盲跑失败；先读出来再决策。
   屏幕锁→请用户解锁；目标不在主屏→重启干净 Edge 回主屏，而不是硬录。
2. **读软件真实状态**：用目标软件自己的接口/CLI 读当前状态（任务列表、总结是否就绪、设置）。
   原因：演示对象可能已被用户删/换；写死 ID 会录到不存在的东西。动态目标运行时取。
3. **准备干净环境**：`launch_edge.py --clean --profile <独立Profile> --port 9222`。
   原因：独立 Profile 不带走用户浏览历史/个性化内容；只杀本 Profile 的 Edge，不碰用户的。
4. **异步操作预处理**：翻译等耗时异步操作**先预缓存**（如 `videos translate run`），录制时秒开。
   原因：几十秒的处理等待入镜就是「重复帧/死时间」，预缓存后镜头里只有结果。
5. **录制**：`record_window.py --rect … --out … --driver <驱动> --hwnd <目标> --auto-front`。
   驱动用真实鼠标/键盘（ctl.py）+ 光标日志；`--auto-front` 只最大化/置前**被录目标窗口**。
   原因：真实光标才有可标注的坐标；目标跟踪 + 污染检测保证画面干净。
6. **等待内容完整**：AI 流式回答要等「长度稳定不增长」才算完成；别一有内容就截断。
   原因：过早判定会录到半截回答。
7. **去死时间**：`trim_static.py --video … [--protect-target <动作> --protect-s N]`。
   原因：只剪「画面无变化 + 光标无活动 ≥2s」；要展示的内容（译文/AI 回答）用保护窗口留住。
8. **规整 + 标注**：`normalize_video.py --video … --fix-blank` → `annotate.py --video … --log … --out … --hover-points`。
   原因：gdigrab 产物是 VFR，先规整成 30fps CFR，标注按 i/fps 推墙钟才对齐；剪后必须重映射光标日志。
9. **质检**：见 references/quality-checklist.md。原片=标注版时长、死帧占比、内容完整、动作点齐全。
   原因：自动质检初筛 + 用户人工评审，迭代到「与人工效果一致」。

## 安全硬规则（违反即失败）
- **付费/联网、破坏性操作先征得同意**再加 `--yes`/`--yes-cost`；只读命令不需要。
- **隐私**：不拍用户桌面/任务栏/浏览历史/用户窗口；录制用独立干净 Profile。
- **窗口**：只对「当前被录目标窗口」最大化+置前；不最小化/还原/关闭其它窗口。
- **鼠标介入即停**：用户大幅移动鼠标（阈值约 60px）立即停止并询问；小幅漂移不判停。
- **密钥掩码**：云端密钥全程掩码，不打印/不落盘/不进日志。
- **不自行停止/重启用户服务**；需要时先征得同意。

## Output contract
每段产出（输出目录下）：原片 `<名>.mp4`、`<名>.标注版.mp4`、`<名>.坐标.csv/.json`、
`<名>.camera.json`、`<名>.区域截图.json`、`<名>.标注帧/`、`<名>.区域截图/`、`<名>.回放/`、`<名>.sidecar.json`。
备份（日志目录）：`<名>.修剪前.mp4`、`<名>.原始VFR.mp4`。原片与标注版时长必须一致。

## Failure handling
- 屏幕锁 → 停下请用户解锁，不硬录。
- 目标窗口被挪副屏/销毁 → 中止并保留已录；重启干净 Edge 回主屏再录。
- 鼠标介入 → 立即停，向用户报告并询问下一步，不自动重试。
- 标注 0 事件 → 核对光标日志路径（日志目录 vs 素材目录），别想当然。
- 同一输出被双开 → record_window 命名互斥锁会拒绝第二个；先清残留进程。
- 详见 references/lessons.md。

## Examples
Input: 「自动打开某软件，把它的 AI 总结功能录成带光标标注的演示素材，去掉等待的重复帧。」
Output: 走 state_probe→读状态→干净 Edge→record→trim(保护内容)→normalize→annotate，
产出原片+标注版+坐标/镜头/关键帧，原片=标注版时长，AI 回答完整、无死时间。
完整 AIVideoStudio S00/S12 示例见 references/example-aivideo.md。

## Windows (win32) platform notes
- Shell 为 PowerShell 5.1：用 `& '<python>' '<script>' …`；不支持 `&&`；单引号字面量。
- Python 用目标软件 venv（含 cv2/numpy/uiautomation/playwright/pywin32/comtypes）；ffmpeg/ffprobe 需在 PATH。
- 路径含中文/空格要加引号；驱动参数里的路径用正斜杠（shlex 会吃反斜杠）。
- 环境变量：`SCREENREC_LOG_DIR`（日志/备份）、`SCREENREC_EDGE_PROFILE`（干净 Profile）。
