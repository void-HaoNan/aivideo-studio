# 架构与数据流

## 管线
```
state_probe(读环境状态) → 读软件状态(CLI/API/CDP) → launch_edge(干净Profile)
   → record_window(真实输入+光标日志+目标跟踪) → trim_static(去死时间+光标重映射)
   → normalize_video(VFR→CFR) → annotate(逐帧标注+镜头+关键帧+区域截图+回放) → 质检
```

## 分层
- **通用核心（scripts/，App 无关）**：win(只读Win32)、winctl(受限窗口操作)、ctl(输入+光标日志)、
  uia(UIA)、cdp(浏览器CDP)、record_window、trim_static、annotate、normalize_video、launch_edge/explorer、state_probe。
- **App 适配层（示例）**：读该软件状态的 CLI/API 封装 + 具体演示驱动。见 example-aivideo.md。
  换一个软件 = 换适配层，核心不动。

## 关键数据流：墙钟 ↔ 帧 ↔ 光标
- ctl.py 每个输入动作写 `{t:墙钟ms, x, y, a:move|down|up|scroll, target}` 到光标日志（NDJSON）。
- record_window 的 sidecar 记 `start_epoch_ms / rect / fps`。帧 i 的墙钟 = start + i*1000/fps。
- **前提：视频必须是 CFR**。gdigrab 掉帧产物是 VFR，帧 i 与 start+i/fps 会越走越偏 → 先 normalize_video 规整。
- annotate 按帧墙钟查光标日志得每帧坐标；动作点(down/up/scroll+悬停到达)生成 camera.json 镜头关键帧、
  标注帧、区域截图、回放。
- **剪枝后必须重映射**：trim_static 保留帧→原墙钟，把光标日志事件映射到最近保留帧的新墙钟，
  再交给 annotate，保证原片=标注版时长、坐标对齐。

## 状态模型
- 环境状态：屏幕锁/前台窗口/目标窗口位置（state_probe）。
- 软件状态：任务列表/总结/实体/翻译缓存/设置（App CLI/API）。
- 录制状态：--target-file 跟踪目标窗口句柄+进程白名单；窗口切换/销毁有宽限与污染检测。

## 并发与幂等
- record_window 用「按输出路径的命名互斥锁」防同输出双开。
- 剪枝/标注是 CPU 后台任务，不碰鼠标；录制时不并行做会动鼠标的操作。
- normalize/trim 都先备份原片再覆盖，可回滚。
