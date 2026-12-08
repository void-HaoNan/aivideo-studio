# 链路功能拆解 × 成熟方案替换分析

> 现链路是实践拼出来的，非最优。本文按「每个环节到底要实现什么功能」拆解，给出成熟替代。
> 核心结论：**Web 应用与桌面软件应分两条路径**，现链路把两者都当「全屏抓屏+真实鼠标」是最大次优点。

## 环节 1：屏幕采集
- **功能**：把目标画面变成视频帧。
- **现状（已落地双后端）**：`record_window --capture wgc`（WGC 单窗口，capture_wgc.py，windows-capture 库）为桌面首选；`--capture ddagrab`（DXGI 全屏）次选；gdigrab 仅兼容回退。原 gdigrab 痛点：抓帧强制 SetCursorPos→光标闪烁；GPU 窗口黑屏；GPU→CPU 搬运耗 CPU；全屏抓→非目标窗口入镜污染。
- **成熟替代**：
  - **Windows.Graphics.Capture (WGC)**：可按**窗口**捕获，被遮挡/移动也能抓→**从根上消除"非目标入镜"污染**，无需目标置前铺满。现代首选。
  - **DXGI Desktop Duplication（ffmpeg ddagrab / Python dxcam）**：全屏低延迟、GPU 纹理零拷贝，配 h264_nvenc 近 0% CPU。
- **建议（已实现）**：Web/单窗口→WGC 窗口捕获（`--capture wgc`，帧用 `-use_wallclock_as_timestamps 1` 对齐时长）；全屏→ddagrab。弃 gdigrab。WGC 最小化窗口抓不到。

## 环节 2：输入模拟
- **功能**：驱动目标执行点击/输入/滚动。
- **现状**：ctl.py SendInput 真实鼠标键盘（坐标驱动）。痛点：坐标脆弱、无自动等待。
- **成熟替代**：
  - **Web→Playwright 输入**（page.click/fill，CDP 注入+自动等待），比坐标可靠得多。
  - **桌面→pywinauto/UIA Invoke**（控件级，非坐标）。
- **权衡**：Playwright 输入不移动真实光标→演示需"可见光标"时，用**注入光标 overlay**（Playwright 录屏自带）或保留 SendInput 做混合。

## 环节 3：元素定位
- **功能**：找到要操作的元素。
- **现状**：CDP querySelector + UIA。痛点：脆弱 CSS 易碎。
- **成熟替代**：
  - **Web→Playwright locator**（getByRole/getByText/getByTestId，自动等待）。
  - **自定义画布/无 DOM→OmniParser**（微软，纯视觉解析屏幕为结构化可交互元素+Set-of-Marks），或 UI-TARS/ShowUI 视觉 grounding。
- **建议**：有 DOM 用 Playwright locator；无 DOM/自绘用 OmniParser 视觉兜底。

## 环节 4：状态感知
- **功能**：读真实状态再动手，避免死脚本。
- **现状**：state_probe + 应用 API/CLI。已较优。
- **成熟替代**：应用 API/CLI 优先；无 API 用可访问性树/Playwright wait_for。配合 Discover→Rehearse→Record。保留。

## 环节 5：光标轨迹
- **功能**：记录光标供后期标注/跟随。
- **现状**：ctl NDJSON 光标日志。可用。
- **成熟替代**：Playwright CLI 录屏自带 action callouts；或保留 NDJSON 交剪辑 agent。保留 NDJSON（通用）。

## 环节 6：窗口管理
- **功能**：让目标可被正确捕获。
- **现状**：winctl SetForegroundWindow 置前铺满。
- **成熟替代**：若用 WGC 窗口捕获，**无需置前铺满**（被遮挡也能抓）→去掉强制最大化，减少对用户窗口干扰。pywinauto 管理窗口。

## 环节 7：录制编排
- **功能**：协调"采集+驱动"，防卡死、保完整。
- **现状**：record_window（ffmpeg 子进程+驱动子进程+stdout 抽干+互斥锁）。
- **成熟替代**：
  - **Web→Playwright 内置录屏**（record_video_dir，按 context 录、自动收尾），无需自管 ffmpeg 抓屏。
  - **桌面→WGC/dxcam + 编排**；或 OBS(obs-websocket) 做场景化录制。
- **建议**：Web 用 Playwright 内置录屏；桌面保留编排但换 WGC/dxcam 采集。

## 环节 8：环境准备/隐私隔离
- **功能**：干净环境，不带用户隐私。
- **现状**：launch_edge 独立 clean profile。已较优。
- **成熟替代**：Playwright browser context（天然隔离）。保留。

## 目标架构（分路径）
- **Web 应用路径**：Playwright 一体化（context 隔离 + locator 定位 + 自动等待输入 + 内置录屏 + 光标 overlay）。弃 gdigrab/SendInput/自管 ffmpeg。
- **桌面软件路径**：WGC 窗口捕获（或 dxcam 全屏）+ pywinauto/UIA 控件输入 + 真实光标日志 + 编排。无需强制置前。
- **通用保留**：Discover→Rehearse→Record 方法论、状态感知、NDJSON 光标日志、stdout 抽干防卡死、隐私隔离。

## 参考
- WGC vs DXGI：https://sageinfinity.github.io/docs/FAQ/dxgiwgc
- Magpie 捕获对比：https://blog.gitcode.com/af040b9609a231023a25a04e1a3c041f.html
- OmniParser：https://github.com/microsoft/OmniParser
- UI grounding 综述：https://github.com/OpenAdaptAI/openadapt-grounding/blob/main/docs/literature_review.md
- Playwright 录屏/演示：https://github.com/iamaanahmad/agents-video-editing-skills (screen-recording-demos)
- gdigrab 光标闪烁：https://ffmpeg.org/pipermail/ffmpeg-trac/2025-May/073648.html