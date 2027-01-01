# 浏览器插件商店提审完整指南（Edge Add-ons & Chrome Web Store）

本指南面向 **视频信息提取台插件（AIVideoStudio Helper）** 的正式商店上架，已按最小权限架构（`activeTab` + `storage` + 仅本机回环 `127.0.0.1` / `localhost`，**无第三方网站 `host_permissions`、无 `content_scripts`**）整理好全部材料和避坑话术。

---

## 一、一键生成上传包与合规素材

在仓库根目录执行：

```powershell
.venv\Scripts\python.exe packaging\pack_extension.py
```

自动产出到 `dist/extension/`：
- `aivideo-extension-vX.Y.Z.zip`：直接上传到 Edge / Chrome 商店的干净扩展包
- `store-assets/edge-logo-300x300.png`：Edge Add-ons 商店 300×300 图标
- `store-assets/chrome-icon-128x128.png`：Chrome Web Store 128×128 规范留白图标
- `store-assets/chrome-promo-440x280.png`：Chrome 440×280 小宣传图（24-bit RGB，无透明通道）
- `store-assets/screenshot-*.png`：1280×800 24-bit RGB 商店截图（**建议后续再补 1 张实际点击插件弹窗的 1280×800 截图**）

---

## 二、上架前准备：隐私政策公网 URL

两个商店都必填一个**公网可访问的 HTTPS 隐私政策链接**，直接使用本仓库已公开文件（或开启 GitHub Pages 后使用 Pages URL）：

- GitHub 源码页：`https://github.com/void-HaoNan/aivideo-studio/blob/main/extension/PRIVACY_POLICY.md`
- 推荐（开启 GitHub Pages 后）：`https://void-haonan.github.io/aivideo-studio/extension/PRIVACY_POLICY`

---

## 三、推荐提审顺序

1. **先提 Microsoft Edge Add-ons**（https://partner.microsoft.com/dashboard/microsoftedge）
   - **免费**注册开发者账号（微软个人账号即可），国内直连顺畅，审核通常 **3–7 天**。
2. **再提 Chrome Web Store**（https://chrome.google.com/webstore/devconsole）
   - 需一次性 **$5** 注册费（国际信用卡），采用当前精简权限后审核通常 **1–5 天**。

---

## 四、商店表单可直接复制的文案（已避开 YouTube 下载器拒审红线）

> ⚠️ **关键避坑**：商店标题、简介与截图中**切勿出现“下载 YouTube 视频 / Video Downloader / 抓取视频”字样**，一律定位为**本地学习笔记与字幕转写伴侣**。

### 1. 名称与一句话简介
- **中文名称**：视频信息提取台插件
- **英文名称**：AIVideoStudio Helper
- **中文简介**：一键将当前受支持的视频页面交给本机「视频信息提取台」桌面程序，进行本地字幕转写、画面文字提取与学习笔记整理。
- **英文简介**：Companion extension for the local AIVideoStudio desktop app — send the active supported video page URL to your local workspace for offline transcription, OCR, and study notes.

### 2. 单一用途声明（Single Purpose）
- **英文（Chrome 审核推荐填英文）**：
  > This extension has a single purpose: when the user clicks the submit button in the popup, it sends the canonical URL of the active supported video page to the user's locally running AIVideoStudio desktop application (`127.0.0.1` / `localhost`) for local transcription and note-taking.

### 3. 权限理由（Permission Justifications）
- **`activeTab`**：
  > Temporarily reads the active tab's URL and title only after the user explicitly clicks the extension icon, so the popup can validate and display the current video page without requesting broad `tabs` or third-party host permissions.
- **`storage`**：
  > Stores local companion configuration only: `serverUrl`, one-time-exchanged `pairToken`, `currentTaskId`, `consoleTheme`, and non-sensitive UI preset toggles (`consoleSettingsCache`). Recent task lists are never persisted to browser storage.
- **Host permissions (`http://127.0.0.1/*`, `http://localhost/*`)**：
  > Required exclusively to communicate with the user's locally running AIVideoStudio desktop service (default port 8000, auto-detect 8000–8020 and fallback ports) via `/healthz`, `/api/settings`, `/api/extension/pair`, and `/api/videos`. No external or remote server is contacted.
- **Remote code**：勾选 **No, I am not using remote code**（全部脚本均内置在扩展包内）。

### 4. 隐私实践勾选（Privacy Practices）
- 勾选 **Website content**（仅点击图标时读取当前活动标签页 URL/标题，仅点击提交时发送 URL 至本机 `127.0.0.1`）。
- **全部不勾选**：Web history、Authentication information、Personal communications、Financial、Health、Location、User activity。
- 勾选三条合规认证（不出售数据、不用于无关用途、不用于信用评估）。

### 5. 审核员测试说明（Reviewer Testing Notes — 非常重要！）
直接粘贴到 Chrome Web Store「测试说明」/ Edge「Notes for certification」：

> **Companion Desktop App Required**: This extension connects to the open-source local desktop app **AIVideoStudio** (`https://github.com/void-HaoNan/aivideo-studio/releases`).
>
> **How to test**:
> 1. Install and launch AIVideoStudio on Windows (it binds only to `http://127.0.0.1:8000` by default).
> 2. Open the desktop app → Settings → Account/Extension → click **"Generate Pair Code"**.
> 3. Open any supported public video page, click the extension icon, expand **"插件配对" (Pairing)**, paste the pair code, and click **Pair**.
> 4. Click **"处理当前视频" (Submit)** — the URL is sent strictly to `http://127.0.0.1:<port>/api/videos`, and the local desktop workspace starts offline transcription.
> 5. Without the local desktop app running, the popup gracefully displays a connection notice and lets the user verify/configure the localhost port. No external network calls are made by the extension.
