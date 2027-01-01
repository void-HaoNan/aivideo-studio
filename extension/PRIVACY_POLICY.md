# 视频信息提取台插件 隐私政策

**扩展名称**：视频信息提取台插件（AIVideoStudio Helper）
**版本**：2.1.2
**适用商店**：Chrome Web Store、Microsoft Edge Add-ons
**更新日期**：2026-12-12

本文是插件商店审核与用户阅读用的独立隐私政策。桌面程序的数据处理细节见安装包与仓库根目录的 [`PRIVACY.md`](../PRIVACY.md)。

---

## 1. 单一用途

插件只有一个用途：**在你点击提交时，把当前受支持的视频页面交给本机运行的「视频信息提取台」桌面程序处理**。它不提供新闻、广告、购物比价、账号同步或其他功能。

插件不收集浏览历史，不上传数据到开发者服务器，无遥测、无广告 SDK；桌面程序本地优先，默认在本机完成处理。

---

## 2. 权限与理由

| 权限 | 具体用途 | 是否读取浏览历史 | 是否上传到开发者 |
|---|---|---|---|
| `activeTab` | 你点击插件图标后，临时读取**当前活动标签页**的 URL 与标题，在弹窗内本地校验并规范化受支持页面的链接 | 否 | 否 |
| `storage` | 保存本机服务地址（`serverUrl`）、配对令牌（`pairToken`）、最近打开的任务编号（`currentTaskId`）、弹窗主题偏好（`consoleTheme`）与非敏感处理开关缓存（`consoleSettingsCache`，不含最近任务或密钥）；最近任务列表每次打开弹窗时从本机服务实时读取，不写入浏览器存储 | 否 | 否，仅浏览器本地 |
| `http://127.0.0.1/*`、`http://localhost/*` | 与本机 `8000`–`8020` 服务通信；自动检测时也尝试 `8080`、`8081`、`8888`、`9000` 备用端口 | 否 | 仅本机回环 |

插件**不申请**任何第三方网站 `host_permissions`，也**不注入**任何 `content_scripts`；不申请 `tabs`、`history`、`cookies`、`webRequest`、`downloads`、`bookmarks`、`management`、`nativeMessaging`、`<all_urls>`、`scripting` 或远程代码权限。

> 权限最小化说明：`activeTab` 只在用户点击插件图标后临时授予，插件没有遍历全部标签页、后台读取网页或读取浏览历史的能力。Manifest 的 `host_permissions` 仅包含本机回环地址 `127.0.0.1` 与 `localhost`。

---

## 3. 数据处理流程

1. 你点击插件图标打开弹窗时，`activeTab` 临时授予插件读取当前活动标签页的 URL 与标题，弹窗在本地完成链接规范化，不向网页注入脚本；
2. 弹窗打开时会向本机服务查询该页面 URL 是否已在任务列表中（读取最近 100 条任务用于匹配，用于图标徽标与“已处理”提示）；这一步不创建任务；
3. **只有你点击“处理当前视频”后**，插件才向 `127.0.0.1` / `localhost` 的本机服务发送该页面 URL 与你选择的处理预设；
4. 桌面程序在本机完成字幕转写、画面文字识别、学习笔记整理与本地存储；
5. 弹窗每次打开都会从本机服务读取全局处理设置，并用 `/api/videos` 返回的最近 100 条任务匹配当前页面；最近任务最多展示 5 条（列表默认完整显示 3 条，其余滚动查看）。这些任务数据只在内存中缓存 3 秒，不写入浏览器 `storage`。

插件不会：

- 读取或上传你的浏览历史、书签、密码、Cookie、下载记录；
- 在后台定时扫描标签页或自动提交任务；
- 读取当前视频页面以外的内容；
- 把任何数据发送到开发者服务器或第三方广告/统计服务；
- 从远程加载或执行 JavaScript / WASM；所有代码都包含在安装包内。

---

## 4. 与本机服务的通信

- 默认地址：`http://127.0.0.1:8000`，端口可在插件中配置；自动检测覆盖 `8000`–`8020`，并保留 `8080`、`8081`、`8888`、`9000` 备用端口；
- 手动保存服务地址前，插件先请求该地址的 `/healthz` 并核对服务标识；只有确认是视频信息提取台后才写入本地存储，避免把配对令牌发到占用同一端口的其他程序；
- 桌面程序只监听 `127.0.0.1` / `localhost`，不监听局域网或公网；
- 首次配对使用桌面程序生成的一次性配对码；配对成功后服务端登记扩展 Origin 并签发独立令牌，令牌保存在插件本地存储，插件以 `runtime.id` 对应的 Origin 与 `extension_token_set` 判断是否真正配对；
- 通信内容仅限健康检查、全局处理设置的读取与保存（`GET/PUT /api/settings`）、配对（`POST /api/extension/pair`）、页面是否已处理检查、任务提交（`POST /api/videos`）、重新处理请求、任务状态/最近任务查询（`GET /api/videos`）；
- 若你修改服务地址，插件只会向该地址发送上述数据；请只填写你自己的本机地址。

---

## 5. 数据存储与删除

| 数据 | 位置 | 删除方式 |
|---|---|---|
| 本机服务地址（`serverUrl`）、配对令牌（`pairToken`）、最近打开的任务编号（`currentTaskId`）、弹窗主题偏好（`consoleTheme`） | 浏览器扩展 `storage` | 在扩展管理页移除插件，或使用插件/浏览器的一键清除扩展数据功能 |
| 视频、音频、帧、转写与总结结果 | 桌面程序用户数据目录 `%LOCALAPPDATA%\AIVideoStudio` | 在桌面程序删除任务、清理媒体，或退出后删除该目录 |
| API Key（大模型/豆包/视觉/搜索） | 桌面程序本机配置（DPAPI/本地加密） | 在桌面程序设置中清空，或删除用户数据目录 |

插件本身不保存视频文件、转写文本或 API Key。删除插件不会自动删除桌面程序中的任务数据；两者需分别清理。

---

## 6. 第三方数据外发

插件本身**不向任何第三方发送数据**。桌面程序只在你主动启用并配置以下功能时，才由桌面程序直接发往你选择的服务商：

- 豆包云字幕转写：音频 → 火山引擎 `openspeech.bytedance.com`；
- 大模型总结：字幕/OCR/画面摘要 → 你配置的 OpenAI 兼容接口（默认 DeepSeek）；
- 画面语义：抽样帧 → 你配置的视觉模型接口；
- 联网检索：检索词 → DeepSeek 官方 Search API。

开发者不参与这些请求，也不接收其内容。请阅读对应服务商的隐私政策。

---

## 7. 商店数据披露

- **Web history**：不收集、不上传。
- **Website content**：在你点击插件图标时临时读取当前活动标签页的 URL/标题；仅在你点击提交时把受支持视频页面的 URL 发送到本机服务。
- **Authentication information**：不使用账号；配对令牌仅用于本机服务认证。
- **Personal communications / financial / health / location / user activity**：不收集。
- **Remote code**：不使用。

---

## 8. 政策变更与联系方式

- 本政策随插件版本更新；重大变更会在商店说明或桌面程序发布说明中提示；
- 隐私问题请通过商店页面的开发者联系方式，或发布页提供的支持渠道联系；
- 我们会在合理期限内回复。

---

## 9. English Summary

**AIVideoStudio Helper — Privacy Policy (Summary)**

This extension has a single purpose: send the **current supported video page** to the locally running AIVideoStudio desktop companion app for local transcription and note-taking when you click “Submit”. It requests only `activeTab`, `storage`, and loopback host permissions (`http://127.0.0.1/*`, `http://localhost/*`). It injects **no content scripts** into third-party websites and requests **no third-party site host permissions**, `tabs`, `history`, `cookies`, `webRequest`, `<all_urls>` or remote-code permissions.

The extension does **not collect browsing history**, does **not upload data to the developer**, and contains **no telemetry, analytics or ads**. When you open the popup it reads the active tab's URL/title via `activeTab`, asks the local service whether that URL has already been processed (the latest 100 tasks are read for matching, cached in memory for 3 seconds and never written to browser storage), and shows up to five recent tasks fetched from the local service. Data is sent only to `127.0.0.1` / `localhost` (default port 8000; auto-detection covers 8000–8020 plus 8080/8081/8888/9000). Only `serverUrl`, `pairToken`, `currentTaskId`, `consoleTheme`, and non-sensitive UI preset toggles (`consoleSettingsCache`, excluding task history and API keys) are stored in browser `storage`. Removing the extension clears all stored keys. Before saving a manually entered server address, the extension verifies `/healthz` service identity so the pairing token is never sent to an unrelated program on the same port.

The desktop app performs all processing locally by default. Only when you enable and configure a third-party feature (Doubao cloud ASR, LLM summarization, vision understanding or web search) does the desktop app send the necessary data directly to the provider you selected, using your own API key (BYOK). The developer does not receive that data.

User data is stored by the desktop app under `%LOCALAPPDATA%\AIVideoStudio` and can be deleted per task, via media cleanup, by removing the data directory, or during uninstall. Deleting the extension does not delete desktop task data.

Contact: use the developer contact shown on the Chrome Web Store / Edge Add-ons listing or the support channel on the release page.
