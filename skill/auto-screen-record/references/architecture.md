# 架构与数据流（只录制）

## 管线
```
Discover(探测元素/选择器/真实状态) → Rehearse(dry-run排练校验) → Record
   state_probe → 读软件状态 → launch_edge(干净Profile) → 预载目标页(免导航)
   → record_window(真实输入+光标日志+目标跟踪) → 交付原片+光标日志
```
剪辑/推拉镜头/逐帧标注/去死时间/VFR规整 → 交给剪辑软件 agent，不在本 skill。

## 分层
- **通用核心（scripts/，App 无关）**：win(只读Win32)、winctl(受限窗口操作)、ctl(输入+光标日志)、
  uia(UIA)、cdp(浏览器CDP)、record_window、launch_edge/explorer、state_probe。
- **App 适配层（现写）**：读该软件状态的 CLI/API 封装 + 具体演示驱动，由 agent 按 driver-guide.md 现写，不随 skill 附带。
  换一个软件 = 换适配层，核心不动。

## 关键数据流：墙钟 ↔ 光标
- ctl.py 每个输入动作写 `{t:墙钟ms, x, y, a:move|down|up|scroll, target}` 到光标日志（NDJSON）。
- record_window 的 sidecar 记 `start_epoch_ms / rect / fps / 目标跟踪 / 污染区间`。
- 光标日志是逐动作真实墙钟坐标，供剪辑 agent 自行对齐/取用；本 skill 不做逐帧标注或镜头生成。
- gdigrab 产物可能是 VFR；是否规整 CFR 由剪辑 agent 决定，本 skill 只出原始录屏。

## 状态模型
- 环境状态：屏幕锁/前台窗口/目标窗口位置（state_probe）。
- 软件状态：任务列表/总结/实体/翻译缓存/设置（App CLI/API）。
- 录制状态：--target-file 跟踪目标窗口句柄+进程白名单；窗口切换/销毁有宽限与污染检测。

## 并发与幂等
- record_window 用「按输出路径的命名互斥锁」防同输出双开。
- **record_window 用后台线程持续抽干驱动 stdout/stderr**：否则管道缓冲区写满后驱动 print 阻塞、录制中途卡死。
- 录制时不并行做会动鼠标的操作。
- Playwright sync API 非线程安全：evaluate 在主线程；看门狗独立线程只监控、不并发调 evaluate。