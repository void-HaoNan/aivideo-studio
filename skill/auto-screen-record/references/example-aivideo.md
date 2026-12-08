# 示例：AIVideoStudio（S00 软件介绍 / S12 AI总结）

App 适配层示例：核心管线不变，只换「读状态 + 演示驱动」。软件 CLI 见 `skill/aivideo-studio`。

## 环境
- Python：`D:\AI-video\.venv\Scripts\python.exe`（含 cv2/numpy/uiautomation/playwright/pywin32/comtypes）。
- 设 `SCREENREC_LOG_DIR`（日志/备份）、`SCREENREC_EDGE_PROFILE`（干净 Profile）。
- 软件源码态运行：`--data-dir D:\AI-video`；CLI 用 `aivideo-cli`。

## 跑 S00（软件介绍）
1. 读状态：`aivideo-cli --data-dir D:\AI-video videos list` 取第一个视频；`videos summary <id>` 确认总结就绪。
2. 预翻译（付费，先同意）：`aivideo-cli … videos translate run <id> --target en --yes-cost`；
   并 `settings set --set translate_target_language=en --yes`（录完改回 zh）。
3. 清追问残留（破坏性，先同意）：`videos qa clear <id> --yes`。
4. 预检：`python scripts/state_probe.py --hwnd <edge> --port 9222`。
5. 干净 Edge：`python scripts/launch_edge.py --clean --profile %SCREENREC_EDGE_PROFILE% --port 9222`。
6. 录制：`python scripts/record_window.py --rect 0,0,1920,1032 --out <素材>/S00.mp4
   --driver scripts/examples/aivideo_s00.py --driver-arg "--hwnd <edge> --port 9222"
   --hwnd <edge> --auto-front --log-dir %SCREENREC_LOG_DIR%`。
   （aivideo_s00 运行时动态读第一个视频并导航，顶部左→右一遍过，翻译秒开，AI 回答等长度稳定。）
7. 剪枝（保护译文展示）：`python scripts/trim_static.py --video <素材>/S00.mp4
   --protect-target 字幕翻译-移开鼠标 --protect-s 10`。
8. 规整+标注：`normalize_video.py --video … --fix-blank` → `annotate.py --video … --log <重映射日志> --out … --hover-points`。
9. 质检：原片=标注版时长；AI 回答完整；译文可见；无死时间。

## 跑 S12（AI总结专段）
- 导航到目标视频页后，用 `scripts/examples/aivideo_s12.py` 录制（分区停留 + 章节跳转 + 新问题追问滚到底）。
- 剪枝无需翻译保护；其余同上。

## 适配到别的软件
- 换「读状态」：用该软件的 API/CLI/UIA 读当前真实状态。
- 换「演示驱动」：参照 aivideo_s00/s12 用 ctl(真实输入)+cdp/uia(定位) 写操作序列；
  动态目标运行时读；异步操作预缓存；流式回答等长度稳定；巡览一遍过。
- 核心 record/trim/normalize/annotate/state_probe 不动。
