# 开发、验收与标准化发布流程手册

本手册用于规范「视频信息提取台（AIVideoStudio）」从日常开发、发版前验收冻结到打包发布的全流程，避免边打包边返工和版本漂移。

---

## 1. 日常开发节奏（~5-10 秒快速反馈）

1. **分支隔离**：新功能或较大切改建议在独立分支开发（`git checkout -b feat/xxx`），验证完毕后合入 `main`。
2. **改完即跑快检**：
   ```powershell
   python scripts/dev_check.py            # 约 5-10 秒：版本校验 + JS/Python 语法 + 核心单测
   python scripts/dev_check.py --frontend # 并行跑前端大套件（行为测试 + V2）
   python scripts/dev_check.py --full     # 并行跑全量 unittest
   ```
3. **禁止静默吞错**：外部接口、元数据抓取、模型调用降级时必须输出 `logging.warning`（含原因与耗时），方便日志定位。

---

## 2. 发版前 3 分钟真机冒烟清单（Code Freeze 前必过）

在决定打 tag 打包前，**先执行代码冻结（Code Freeze）**：只修阻断级 Bug，新的 UI 调整一律排到下一个版本。

依次确认以下真实场景：
1. **一键脚本冒烟**：
   ```powershell
   python scripts/smoke_e2e.py --audio <60秒真实音频.wav>
   ```
   - 校验 `/healthz`、首页关键元素与官方 Edge 插件商店入口完整；
   - 校验真实 B 站链接能还原中文标题（不退化为裸 BV 号）；
   - 校验真实音频首段 `first_t` 无吞字、标点完整、跨领域热词已被隔离。
2. **本机页面 1 分钟肉眼巡检**：
   - 重启本地服务并打开主界面，确认任务卡片、字幕/画面转写切换与跟播、设置抽屉各页签排版无遮挡；
   - 确认「设置 → 赞助与插件 → 前往安装」可正常跳转 Microsoft Edge 官方商店页。

---

## 3. 一键升版与打包发布

1. **统一修改版本号（桌面端与插件独立版本，互不耦合）**：
   ```powershell
   python scripts/bump_version.py 2.1.4               # 只升桌面主体版本号（不动 Edge 插件）
   python scripts/bump_version.py --extension 2.2.0   # 仅改动 extension/ 准备提审微软商店时单独升插件号
   python scripts/bump_version.py --check
   ```
2. **提交版本改动并生成 `SOURCE_OFFER.md`**：
   ```powershell
   git add -A
   git commit -m "feat: release v2.1.4 ..."
   $sha = git rev-parse HEAD
   python packaging/make_source_offer.py --repo-url https://github.com/void-HaoNan/aivideo-studio --version 2.1.4 --commit $sha --tag v2.1.4 --force
   Copy-Item -Force packaging\SOURCE_OFFER.md THIRD_PARTY_BUNDLE\SOURCE_OFFER.md
   git add packaging/SOURCE_OFFER.md THIRD_PARTY_BUNDLE/SOURCE_OFFER.md
   git commit -m "chore: 2.1.4 源码声明"
   git tag v2.1.4
   ```
3. **一键打包、门禁、生成完整安装器 + 轻量补丁包**：
   ```powershell
   python scripts/release.py              # 增量构建 + 41项审计 + /healthz + --self-check + 安装器 + ~20MB 补丁包
   # 正式大版本冷构建：python scripts/release.py --clean
   # 内部快速体验包：  python scripts/release.py --fast-compress
   ```
4. **推送并发布 GitHub Release**：
   - 确认 `gate-report-<version>.json` 全绿、安装器与轻量补丁包的 SHA-256 输出无误后：
   ```powershell
   git push origin main
   git push origin v2.1.4
   # 或直接运行 python scripts/release.py --skip-build --publish
   ```
