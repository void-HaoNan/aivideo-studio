# 通用走查示例（Discover→Rehearse→Record）

本 skill 不附带任何项目驱动。以下为对**任意项目**现写驱动的通用走查流程。驱动模板见 driver-guide.md。

## 例：给某 Web 应用录「功能演示」
1. **Discover**：
   - 起干净浏览器：`launch_edge.py --clean --profile %SCREENREC_EDGE_PROFILE% --port 9222`。
   - 读真实状态：用该应用 API/CLI 取当前演示对象（如第一个任务），确认就绪。
   - dump 目标页可交互元素与选择器（button/input/[role=button] 的 id/role/text/testid）。
2. **现写驱动**：按 driver-guide.md 骨架，填操作序列（真实输入 ctl + 定位 cdp）。预载目标页免导航。
3. **Rehearse**：`--dry` 跑一遍，逐步 check 全绿；修正选择器/时序到全绿。
4. **Record**：`record_window.py --rect 0,0,1920,1032 --out <素材>/<名>.mp4 --driver <驱动> --hwnd <edge> --auto-front --log-dir %SCREENREC_LOG_DIR%`。
5. **质检**：画面无污染、内容完整、开头无刷新闪烁。剪辑/标注交给剪辑 agent。

## 例：桌面软件 / 安装器 / 托盘
- 用 uia.controls dump 控件，find 按钮真实点击；安装器逐页「下一步/安装/完成」。
- 托盘图标可能在隐藏溢出区（点「显示隐藏的图标」）；托盘段用全屏画框 `0,0,1920,1080`、不用 --auto-front。
- 会停服务/安装等破坏性操作先征得用户同意。

## 适配到别的软件
- 换「读状态」：用该软件 API/CLI/UIA 读当前真实状态。
- 换「演示驱动」：按 driver-guide.md 骨架现写；选择器来自 Discover 实测；等真实状态；操作快展示停。
- 核心 record_window/state_probe/launch_edge/ctl/cdp/uia 不动。