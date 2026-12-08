# 示例：AIVideoStudio（S00–S16）

App 适配层示例：核心管线不变，只换「读状态 + 演示驱动」。驱动在 scripts/examples/aivideo_s00…s16.py。

## 环境
- Python：`D:\AI-video\.venv\Scripts\python.exe`（含 cv2/numpy/uiautomation/playwright/pywin32/comtypes）。
- 设 `SCREENREC_LOG_DIR`（日志/备份）、`SCREENREC_EDGE_PROFILE`（干净 Profile）。
- 软件源码态运行：`--data-dir D:\AI-video`；CLI 用 `aivideo-cli`。

## 跑 S00（软件介绍）
1. 读状态：`aivideo-cli --data-dir D:\AI-video videos list` 取第一个视频；确认总结就绪。
2. 预翻译（付费，先同意）：`videos translate run <id> --target en --yes-cost`；`settings set --set translate_target_language=en --yes`。
3. 预检：`python scripts/state_probe.py --hwnd <edge> --port 9222`。
4. 干净 Edge：`python scripts/launch_edge.py --clean --profile %SCREENREC_EDGE_PROFILE% --port 9222`。
5. 预载目标页（免导航）：goto `http://127.0.0.1:8000/?vid=<id>` 并等就绪。
6. 录制：`python scripts/record_window.py --rect 0,0,1920,1032 --out <素材>/S00.mp4
   --driver scripts/examples/aivideo_s00.py --driver-arg "--hwnd <edge> --port 9222 --vid <id>"
   --hwnd <edge> --auto-front --log-dir %SCREENREC_LOG_DIR%`。
   （驱动检测已在目标页则跳过 goto；顶部左→右一遍过，翻译秒开，AI 回答等长度稳定+停留。）
7. 质检：画面无污染、AI 回答完整、译文可见、开头无刷新闪烁。剪辑/标注交给剪辑 agent。

## 其它镜头
- S05 主界面巡览 / S09 字幕 / S10 画面 / S11 实体 / S13 播放器字幕翻译 / S14 设置 / S15 赞助：对应 aivideo_s05/s09/s10/s11/s13/s14/s15.py。
- S07 链接导入 / S08 本地导入：aivideo_s07/s08.py（粘贴链接/路径→导入）。
- S01 下载 / S03 安装器：aivideo_s01/s03.py（GitHub releases / Inno Setup 向导，uia 找按钮）。
- S16 托盘退出：aivideo_s16.py（全屏画框、不用 --auto-front、展开隐藏图标→右键→退出；会停服务，先征得同意）。

## 适配到别的软件
- 换「读状态」：用该软件的 API/CLI/UIA 读当前真实状态。
- 换「演示驱动」：参照 examples 用 ctl(真实输入)+cdp/uia(定位) 写操作序列；
  动态目标运行时读；异步操作预缓存；流式回答等长度稳定；巡览一遍过；操作快、展示停 1–2s。
- 核心 record_window/state_probe/launch_edge 不动。