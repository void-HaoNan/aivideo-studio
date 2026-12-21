# 第三方软件与许可声明

**项目**：视频信息提取台（AIVideoStudio）2.1.2 Windows 桌面版
**覆盖范围**：随安装包分发的组件、二进制、模型与外部工具。实际组件版本和许可文件摘要见安装目录 `THIRD_PARTY_BUNDLE/MANIFEST.json`。用户自行安装的 Python、curl、Node.js、Microsoft Edge 不属于本安装包。

> **这不是法律意见。** 本文依据各组件自带的 `LICENSE`、`METADATA`、`NOTICE`、SBOM 与模型元数据整理。许可证解释和具体分发义务应由发布者结合实际分发形态确认。
>
> **本文件不改变任何第三方许可。** 本项目原创代码以 `GPL-3.0-or-later` 发布并提供商业授权（见 `LICENSE`、`TRADEMARK.md`），但第三方组件仍分别适用其自身许可；本文件既不能替代、也不能改写这些许可。
>
> 本文件是第三方许可与来源说明，不替代各组件许可全文，也不声称所有组件都采用同一种许可。对应源码获取方式见 `docs/SOURCE_OFFER.md`。

---

## 目录

- [0. 结论摘要](#0-结论摘要)
- [1. 本项目自身许可](#1-本项目自身许可)
- [2. 前端与静态资源](#2-前端与静态资源)
- [3. 锁定的 Python 包（39 个）](#3-锁定的-python-包39-个)
- [4. 额外环境包（25 个）](#4-额外环境包25-个)
- [5. 随 Python 包分发的二进制与内置库](#5-随-python-包分发的二进制与内置库)
- [6. 模型权重与模型文件](#6-模型权重与模型文件)
- [7. 外部运行时与开发工具](#7-外部运行时与开发工具)
- [8. 打包分发时的合规清单](#8-打包分发时的合规清单)
- [9. 未决点与不确定点](#9-未决点与不确定点)
- [10. 核验方法与可复现命令](#10-核验方法与可复现命令)
- [附录 A：许可全文与长许可文本位置](#附录-a许可全文与长许可文本位置)

---

## 0. 结论摘要

### 0.1 依赖覆盖

- **锁定包**：`requirements.lock.txt` 共 39 行，全部为精确版本锁定（其中也包含传递依赖）；逐项列于第 3 节。CUDA 变体的 4 个 NVIDIA 包不在该文件内，列于 3.2。
- **Qt 运行时**：`PySide6`、`PySide6-Addons`、`PySide6-Essentials`、`shiboken6` 固定在 6.8.3（LGPL-3.0），供首次设置向导使用。39 个锁定包（含这 4 个 PySide6 包）在当前 `.venv` 中均已安装，合计 64 个发行包。
- **额外环境包**：当前 `.venv` 中另有 25 个发行包（运行期传递依赖、构建工具、CUDA 变体、环境工具包），逐项列于第 4 节。
- **覆盖核对**：`.venv` 内 `importlib.metadata.distributions()` 共 **64** 个发行包；与“39 个已安装的锁定包 + 25 个额外环境包”按规范化名称比对后，**无漏项、无额外包**（`huggingface-hub`/`huggingface_hub`、`sherpa-onnx`/`sherpa_onnx`、`typing-extensions`/`typing_extensions`、`pydantic-core`/`pydantic_core` 只是名称规范化差异）。
- **随包外部工具**：ffmpeg/ffprobe 由 `packaging/vendor_tools.py` 从构建机收集，yt-dlp 由 `yt_dlp` 包构建独立 exe；二者不属于 pip 发行包，见第 7、8 节。

### 0.2 不是“全部 MIT”

下列组件具有 MIT 之外的许可或额外义务，阅读时不要把它们当作 MIT：

| 类别 | 组件（示例） | 许可/义务 |
|---|---|---|
| 弱 copyleft（捆绑库） | PyAV 捆绑的 FFmpeg 核心；Shapely 捆绑的 GEOS；OpenCV 捆绑的 FFmpeg；Pillow 捆绑的 FriBiDi | **LGPL-3.0** 或 **LGPL-2.1** |
| 弱 copyleft（Qt 运行时） | `PySide6`、`PySide6-Essentials`、`shiboken6`；`PySide6-Addons` 内部分 Qt 附加模块 | **LGPL-3.0**（附加模块可能为 GPL-3.0/商业双许可） |
| 强 copyleft（随包外部程序） | Gyan.dev 的 FFmpeg 9.0.2 full build（`ffmpeg.exe`/`ffprobe.exe`） | **GPL-3.0**（构建启用 `--enable-gpl --enable-version3`） |
| 强 copyleft（wheel 内 DLL） | PyAV wheel 内的 `libx264`、`libx265`（**保留**，不再过滤） | **GPL-2.0**（上游许可） |
| 文件级 copyleft | `tqdm` | **MPL-2.0 AND MIT** |
| 专有 | `nvidia-cublas-cu12`、`nvidia-cuda-nvrtc-cu12`、`nvidia-cuda-runtime-cu12`、`nvidia-cudnn-cu12`（仅 CUDA 变体）、Microsoft Edge、OpenCV 内置的 Intel IPP ICV | NVIDIA EULA / Microsoft 专有条款 / Intel Simplified Software License |
| 捆绑运行时 | Playwright wheel 内的 `driver/node.exe` 与 Playwright 驱动；随包 VC++ 运行库 | Node.js **MIT**；Playwright 驱动 **Apache-2.0**；MSVC 运行库按 Microsoft 可再分发条款 |
| 公共领域/无义务 | `yt-dlp`（Unlicense） | Unlicense |
| PSF | Python 3.12、`typing-extensions`、`greenlet` 的部分文件 | PSF-2.0 / PSF |
| 其他 | Apache-2.0、BSD-2/3、BSL-1.0、MIT-CMU、Zlib、CC0-1.0 等 | 见各表 |

### 0.3 关键事实

- 前端 **Feather Icons** 为 MIT，版权行是 `Copyright (c) 2013-2023 Cole Bemis`；完整 MIT 文本见 [A.1](#a1-mit许可证feather-icons-所用文本)。
- 四个 NVIDIA 包均为 **专有 EULA**，不是开源许可；CPU-only 是默认构建，四个包只属于显式的 CUDA 变体，不得与主安装包混放。
- **Qt 运行时不是 MIT**：`PySide6`/`PySide6-Essentials`/`shiboken6` 为 LGPL-3.0，`PySide6-Addons` 内部分模块为 GPL-3.0/商业双许可；分发时必须附 LGPL-3.0 全文并允许替换 Qt 库，见 5.13 与 8.4。
- `onnxruntime` 自身是 MIT，但 wheel 内附 **`ThirdPartyNotices.txt`**；分发时必须一并保留。
- Whisper large-v3 的上游权重是 **Apache-2.0**，Systran 的 CTranslate2 转换仓库模型卡是 **MIT**；large-v3-turbo 上游与转换仓库模型卡均为 **MIT**。
- 说话人分离的 `segmentation.onnx` 来自 **pyannote/segmentation-3.0（MIT；pyannote-audio 为 Copyright (c) 2020 CNRS，模型卡为 Copyright (c) 2023 CNRS）**；`embedding.onnx` 是 **CAM++（3D-Speaker，Apache-2.0）** 的转换件，但**转换件本身没有声明 license 元数据**。
- 两个说话人模型的下载已固定到不可变 HF commit，并记录实测 SHA-256；校验值为空时 `fail closed`（拒绝下载与使用），下载前与使用已有文件前都会校验。
- RapidOCR 包为 Apache-2.0，随包模型为 PP-OCRv4 系列，来源于 PaddleOCR（Apache-2.0）；该 wheel 未附 `LICENSE` 文件。打包会用 `collect_data_files` 显式收集 `config.yaml` 与三个 ONNX 模型。
- **PyAV 的 GPL 编码器保留**：`libx264/libx265` 是运行期编码路径的一部分，打包不再按 GPL 过滤；GPL 义务改由许可文本、源码提供书与构建清单统一承担。因此不能再用“安装包已剔除 GPL 编码器”来描述发布物。

---

## 1. 本项目自身许可

仓库根目录 `LICENSE`：

```text
视频信息提取台 (AIVideoStudio)
Copyright (C) 2026 void-HaoNan

GNU General Public License, version 3（或任何更新版本）
```

本项目原创代码（`app/`、`web/`、`extension/`、根目录 Python 脚本、测试等）按 **GNU GPL v3（或任何更新版本，`GPL-3.0-or-later`）** 发布，同时由权利人提供商业授权（双重授权，见 `TRADEMARK.md`）。GPL 只覆盖本项目原创部分，不覆盖第 2–8 节列出的第三方组件、模型权重或外部工具；它们仍各自适用其自身许可。

**再分发提示**：随本项目的安装包再分发时，必须保留 `LICENSE`、本声明以及 `THIRD_PARTY_BUNDLE/` 中的逐包许可全文，并向接收者提供对应源代码的获取方式。`SOURCE_OFFER` 的生成与入包链路已就绪且有构建阻断（缺有效 offer 时发布构建失败），但仓库**尚无公开源码 URL 与 commit/tag**，因此这项义务要等真实发布元数据落地才闭合；在此之前安装包不得对外宣称为合规发布。

**GPL 兼容提示（发布前必须落实）**：

- PyAV wheel 内的 `libx264`、`libx265` 属 GPL-2.0。构建脚本**保留**这两个 DLL（删除会导致 `av`/`faster_whisper` 加载失败），因此随包分发时按 GPL-2.0 处理：附许可文本、版权声明与源码获取方式。
- 随包的 `ffmpeg.exe`/`ffprobe.exe` 当前来自 Gyan.dev 的 GPL-3.0 full build（`--enable-gpl --enable-version3`），按 GPL-3.0 处理；构建清单 `vendor_binaries.json` 记录版本、来源、SHA-256 与义务。
- NVIDIA CUDA / cuDNN 运行库为**专有许可**，不能与 GPL-3.0 的主程序放在同一个安装包里分发；CPU-only 是默认构建，GPU 组件必须以**独立可选包**提供，并在安装时展示 NVIDIA EULA。
- 外部程序（随包 ffmpeg/ffprobe、构建出的 `yt-dlp.exe`）以独立程序形式分发；GPL 义务不因“调用”产生，而因“随包分发”产生。

---

## 2. 前端与静态资源

### 2.1 Feather Icons

**使用位置**：`web/index.html:11-28` 的内联 SVG sprite；页面通过 `<use href="#i-…">` 引用。sprite 中共 22 个 `<symbol>`，包括 `i-gear`、`i-close`、`i-contrast`、`i-trash`、`i-pause`、`i-play`、`i-refresh`、`i-eye`、`i-eye-off`、`i-check`、`i-plus`、`i-download`、`i-link`、`i-external`、`i-search`、`i-seek`；另含 `i-info`、`i-chevron-down`、`i-arrow-up-right`、`i-volume-1`、`i-volume-2`、`i-volume-x`（播放器控制条与说明图标所用）。其中多数图形取自 Feather Icons，并按本项目需要做了内联与少量改写；`i-contrast`、`i-seek` 为项目自有图形，不归入 Feather。

**上游**：<https://github.com/feathericons/feather>

**许可**：MIT

**版权行**：

```text
Copyright (c) 2013-2023 Cole Bemis
```

> 仓库内没有单独的 Feather LICENSE 文件；`web/index.html` 中也没有逐文件的版权头。本声明即用于满足 MIT 许可对“在副本或实质部分中保留版权声明与许可声明”的要求。完整 MIT 文本见 [A.1](#a1-mit许可证feather-icons-所用文本)。

### 2.2 项目自有品牌资源

- `web/brand.svg`：本项目自有品牌图形。
- `extension/icons/brand-*.png`：由本项目品牌资源生成的插件图标（生成脚本见 `tmp/gen_brand_icons.py`，该目录不入 Git）。
- 以上资源随本项目按 GPL-3.0 发布，不属于第三方组件。

### 2.3 前端没有其他第三方库

- `web/app.js`、`web/app.css`、`extension/*.js`、`extension/*.css`、`extension/*.html` 未引入 jQuery、React、Vue、Lodash、Day.js、Highlight.js 等第三方前端库。
- `web/app.css` 未使用 `@font-face`，也未引用 Google Fonts 或其他外部字体；页面使用系统字体。
- 因此前端第三方清单只有 Feather Icons（第 2.1 节）。

---

## 3. 锁定的 Python 包（39 个）

版本取自 `requirements.lock.txt`；许可取自 `.venv` 中对应包的 `METADATA`（`License-Expression` 优先，其次 `License`/分类器）与包内许可文件。第 5 节说明随 wheel 分发的二进制。CPU-only 是默认变体；CUDA 变体的 4 个 NVIDIA 包见 3.2。39 个锁定包在当前 `.venv` 中均已安装，PySide6 四项为 6.8.3。

| # | 组件 | 版本 | 许可证（核验值） | 上游 | 备注 |
|---:|---|---|---|---|---|
| 1 | anyio | 4.16.0 | MIT | <https://github.com/agronholm/anyio> | |
| 2 | av | 16.1.0 | BSD-3-Clause | <https://github.com/PyAV-Org/PyAV> | PyAV；wheel 内置 FFmpeg 8.0.1 及编解码 DLL，见 5.2；`libx264/libx265` 保留 |
| 3 | click | 8.5.1 | BSD-3-Clause | <https://github.com/pallets/click> | |
| 4 | colorama | 0.4.6 | BSD-3-Clause | <https://github.com/tartley/colorama> | |
| 5 | ctranslate2 | 4.9.1 | MIT | <https://github.com/OpenNMT/CTranslate2> | wheel 内置 `cudnn64_9.dll`、`libiomp5md.dll`，见 5.4 |
| 6 | fastapi | 0.165.0 | MIT | <https://github.com/fastapi/fastapi> | |
| 7 | faster-whisper | 1.2.1 | MIT | <https://github.com/SYSTRAN/faster-whisper> | 版权行：`Copyright (c) 2023 SYSTRAN` |
| 8 | filelock | 4.3.1 | MIT | <https://github.com/tox-dev/filelock> | |
| 9 | flatbuffers | 25.12.19 | Apache-2.0 | <https://github.com/google/flatbuffers> | wheel 未附 `LICENSE` 文件 |
| 10 | fsspec | 2026.9.0 | BSD-3-Clause | <https://github.com/fsspec/filesystem_spec> | |
| 11 | h11 | 0.16.0 | MIT | <https://github.com/python-hyper/h11> | |
| 12 | hf-xet | 1.8.0 | Apache-2.0 | <https://github.com/huggingface/xet-core> | |
| 13 | httpcore2 | 2.16.2 | BSD-3-Clause | <https://github.com/pydantic/httpx2> | Pydantic 维护的 httpx2/httpcore2 分支 |
| 14 | httpx2 | 2.16.2 | BSD-3-Clause | <https://github.com/pydantic/httpx2> | 同上 |
| 15 | huggingface-hub | 2.4.0 | Apache-2.0 | <https://github.com/huggingface/huggingface_hub> | |
| 16 | idna | 3.20 | BSD-3-Clause | <https://github.com/kjd/idna> | |
| 17 | jieba | 0.42.1 | MIT | <https://github.com/fxsjy/jieba> | 中文分词，字幕按词边界断句；wheel 未附 `LICENSE` 文件，版权行与全文见 A.1 |
| 18 | numpy | 2.5.5 | **BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0** | <https://github.com/numpy/numpy> | wheel 内置 OpenBLAS、MSVC 运行库，见 5.6 |
| 19 | onnxruntime | 1.32.0 | MIT | <https://github.com/microsoft/onnxruntime> | wheel 内附 `ThirdPartyNotices.txt`，见 5.3 |
| 20 | opencv-python | 5.1.0.95 | **Apache-2.0**（OpenCV 库）+ **MIT**（Python 包装层） | <https://github.com/opencv/opencv-python> | 内置 `opencv_videoio_ffmpeg510_64.dll`（FFmpeg，LGPL-2.1），见 5.2 |
| 21 | packaging | 26.4 | **Apache-2.0 OR BSD-2-Clause** | <https://github.com/pypa/packaging> | 双许可，二选一 |
| 22 | pillow | 13.0.0 | **MIT-CMU** | <https://github.com/python-pillow/Pillow> | 静态捆绑 FreeType/FriBiDi 等，见 5.8 |
| 23 | playwright | 1.65.2 | Apache-2.0 | <https://github.com/microsoft/playwright-python> | 仅用于驱动本机 Edge；不下载浏览器；wheel 内含 Playwright driver（Node.js + JS），见 5.12 |
| 24 | protobuf | 7.36.2 | BSD-3-Clause | <https://github.com/protocolbuffers/protobuf> | 元数据写作 “3-Clause BSD License” |
| 25 | pydantic | 2.14.4 | MIT | <https://github.com/pydantic/pydantic> | |
| 26 | PySide6 | 6.8.3 | **LGPL-3.0**（上游同时提供 GPL-3.0 与商业许可） | <https://code.qt.io/cgit/pyside/pyside-setup.git/> | 首次设置向导的 Qt 绑定；许可全文见 `packaging/licenses/LGPL-3.0.txt` |
| 27 | PySide6-Addons | 6.8.3 | **LGPL-3.0**；部分 Qt 附加模块为 GPL-3.0/商业双许可 | <https://code.qt.io/cgit/pyside/pyside-setup.git/> | 构建机安装时收集全部子模块/动态库（含 Addons 中 GPL 模块）；GPL 模块由本项目 GPL-3.0-or-later 与 `SOURCE_OFFER.md` 覆盖 |
| 28 | PySide6-Essentials | 6.8.3 | **LGPL-3.0** | <https://code.qt.io/cgit/pyside/pyside-setup.git/> | QtCore/QtGui/QtWidgets 等基础模块 |
| 29 | pyyaml | 6.0.4 | MIT | <https://github.com/yaml/pyyaml> | |
| 30 | rapidocr-onnxruntime | 1.4.4 | Apache-2.0 | <https://github.com/RapidAI/RapidOCR> | wheel 内置 PP-OCRv4 ONNX 模型，见 6.5；wheel 未附 `LICENSE` |
| 31 | sherpa-onnx | 2.0.3 | Apache-2.0 | <https://github.com/k2-fsa/sherpa-onnx> | 依赖 `sherpa-onnx-core`，见 5.5 |
| 32 | shiboken6 | 6.8.3 | **LGPL-3.0** | <https://code.qt.io/cgit/pyside/pyside-setup.git/> | PySide6 的 C++ 绑定生成器运行时 |
| 33 | starlette | 1.10.0 | BSD-3-Clause | <https://github.com/Kludex/starlette> | |
| 34 | tokenizers | 0.23.3 | Apache-2.0 | <https://github.com/huggingface/tokenizers> | wheel 未附 `LICENSE` 文件 |
| 35 | tqdm | 4.70.1 | **MPL-2.0 AND MIT** | <https://github.com/tqdm/tqdm> | 文件级 copyleft；不同文件分别适用 MPL-2.0 或 MIT |
| 36 | truststore | 0.10.5 | MIT | <https://github.com/sethmlarson/truststore> | |
| 37 | typing-extensions | 4.16.0 | **PSF-2.0** | <https://github.com/python/typing_extensions> | 与 Python 相同的 PSF 许可 |
| 38 | uvicorn | 0.54.0 | BSD-3-Clause | <https://github.com/Kludex/uvicorn> | |
| 39 | yt-dlp | 2026.11.23 | **Unlicense** | <https://github.com/yt-dlp/yt-dlp> | 公共领域式许可，无署名强制要求；安装包会构建独立 `yt-dlp.exe` |

### 3.1 锁定包中的特别说明

- **`numpy` 不是单一 BSD-3**：其 SPDX 表达式为 `BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0`，覆盖 `numpy.libs/` 内 OpenBLAS、MSVC 运行库以及 `pocketfft`、`random`、`libdivide`、`highway`、`svml` 等内部组件。
- **`packaging` 是双许可**：可选择 Apache-2.0 或 BSD-2-Clause；本声明按两者并列记录。
- **`tqdm` 是 MPL-2.0 与 MIT 的组合**：其 `LICENCE` 明确标注 `MPL-2.0 2015-2026 (c) Casper da Costa-Luis`，并列出 MIT 部分。若分发修改过的 tqdm 文件，需按 MPL-2.0 提供相应源码。
- **`opencv-python` 至少涉及三层许可**：OpenCV 库为 Apache-2.0；Python 包装层 `cv2/LICENSE.txt` 为 MIT（Copyright (c) Olli-Pekka Heinisuo）；wheel 内 FFmpeg 为 LGPL-2.1（`cv2/LICENSE-3RD-PARTY.txt` 明确写明）。
- **`av` 的 wheel 同时含 LGPL 与 GPL 二进制**：FFmpeg 核心报告为 “LGPL version 3 or later”，但 `av.libs/` 还带有 `libx264-165*.dll`、`libx265*.dll`（上游为 GPL-2.0）。打包**保留**这两个 DLL，详见 5.2 与 8.6。
- **`sherpa-onnx` 的实际二进制在 `sherpa-onnx-core`**：`sherpa-onnx` 只是 Python 包装；`sherpa-onnx-core` 才是携带 `onnxruntime.dll` 与 C/C++ API DLL 的包。
- **`rapidocr-onnxruntime`、`ctranslate2`、`tokenizers`、`flatbuffers`、`sherpa-onnx-core`、`jieba`** 等 wheel 未附许可文件。本表对其他组件依据的是 `METADATA` 与上游仓库；分发时应补入对应许可全文。
- **`yt-dlp` 是 Unlicense**，不是 MIT；它允许无条件使用、复制、修改、分发，但仍不应删除其原有版权/许可声明。
- **PySide6 四项是 LGPL-3.0**：`PySide6`、`PySide6-Essentials`、`shiboken6` 以 LGPL-3.0 分发；`PySide6-Addons` 含 Qt 附加模块，其中部分模块上游为 GPL-3.0/商业双许可。首次设置向导只使用 QtCore/QtGui/QtWidgets，但构建时通过 `collect_submodules` 收集 PySide6 全部子模块、通过 `collect_dynamic_libs` 收集全部 Qt 动态库（含 PySide6-Addons 中的 GPL 模块），分发时须按实际收集结果核对。许可全文随 `packaging/licenses/LGPL-3.0.txt` 与 `THIRD_PARTY_BUNDLE/` 提供。

### 3.2 CUDA 变体的 4 个 NVIDIA 包（专有，默认不打包，不在锁文件内）

`requirements.clean.txt` 的 `[CUDA 12]` 注释块单独启用；CPU-only 构建（默认）会剔除它们与同名 DLL。

| 组件 | 版本 | 许可 | 备注 |
|---|---|---|---|
| nvidia-cublas-cu12 | 12.9.2.10 | **LicenseRef-NVIDIA-Proprietary** | NVIDIA CUDA EULA，见 5.1 |
| nvidia-cuda-nvrtc-cu12 | 12.9.86 | **LicenseRef-NVIDIA-Proprietary** | 同上 |
| nvidia-cuda-runtime-cu12 | 12.9.79 | **LicenseRef-NVIDIA-Proprietary** | 同上 |
| nvidia-cudnn-cu12 | 9.28.1.4 | **LicenseRef-NVIDIA-Proprietary** | NVIDIA SDK 许可协议，见 5.1 |

---

## 4. 额外环境包（25 个）

版本取自当前 `.venv` 的实际安装元数据；这些包未写入 `requirements.lock.txt`，由 pip 解析安装或作为环境工具手动安装。分四类：运行期传递依赖、构建工具（不进安装包）、CUDA 变体（见 3.2）、环境工具包（代码零引用，不进安装包）。

| # | 组件 | 版本 | 许可证（核验值） | 上游 | 备注 |
|---:|---|---|---|---|---|
| 1 | pydantic-core | 2.50.5 | MIT | <https://github.com/pydantic/pydantic/tree/main/pydantic-core> | `pydantic==2.14.4` 固定依赖 |
| 2 | sherpa-onnx-core | 2.0.3 | Apache-2.0 | <https://github.com/k2-fsa/sherpa-onnx> | 携带 `onnxruntime.dll`、`sherpa-onnx-c-api.dll` 等，见 5.5 |
| 3 | shapely | 2.2.0 | BSD-3-Clause | <https://github.com/shapely/shapely> | Windows wheel 捆绑 **GEOS（LGPL-2.1）** 与 MSVC 运行库，见 5.9 |
| 4 | pyclipper | 1.4.0 | MIT（Cython 包装）+ **BSL-1.0**（Clipper 6.4.2） | <https://github.com/fonttools/pyclipper> | 包装层 LICENSE 只有 MIT；`src/clipper.hpp` 头注明 Boost Software License 1.0 |
| 5 | six | 1.17.0 | MIT | <https://github.com/benjaminp/six> | RapidOCR 依赖 |
| 6 | greenlet | 3.5.6 | **MIT AND PSF-2.0** | <https://github.com/python-greenlet/greenlet> | wheel 内附 `LICENSE` 与 `LICENSE.PSF` |
| 7 | opentelemetry-api | 1.45.3 | Apache-2.0 | <https://github.com/open-telemetry/opentelemetry-python> | `fastapi` 直接依赖 |
| 8 | annotated-types | 0.8.0 | MIT | <https://github.com/annotated-types/annotated-types> | |
| 9 | annotated-doc | 0.0.7 | MIT | <https://github.com/fastapi/annotated-doc> | |
| 10 | typing-inspection | 0.4.5 | MIT | <https://github.com/pydantic/typing-inspection> | |
| 11 | nvidia-cublas-cu12 | 12.9.2.10 | **LicenseRef-NVIDIA-Proprietary** | <https://developer.nvidia.com/cuda-zone> | 仅 CUDA 变体，见 3.2/5.1 |
| 12 | nvidia-cuda-nvrtc-cu12 | 12.9.86 | **LicenseRef-NVIDIA-Proprietary** | <https://developer.nvidia.com/cuda-zone> | 仅 CUDA 变体 |
| 13 | nvidia-cuda-runtime-cu12 | 12.9.79 | **LicenseRef-NVIDIA-Proprietary** | <https://developer.nvidia.com/cuda-zone> | 仅 CUDA 变体 |
| 14 | nvidia-cudnn-cu12 | 9.28.1.4 | **LicenseRef-NVIDIA-Proprietary** | <https://developer.nvidia.com/cudnn> | 仅 CUDA 变体 |
| 15 | pyinstaller | 6.22.3 | **GPL-2.0-or-later WITH PyInstaller-exception** | <https://github.com/pyinstaller/pyinstaller> | 仅构建工具，其 bootloader 例外允许打包专有程序；不随安装包分发 |
| 16 | pyinstaller-hooks-contrib | 2026.10 | Apache-2.0（上游） | <https://github.com/pyinstaller/pyinstaller-hooks-contrib> | 仅构建工具 |
| 17 | altgraph | 0.17.5 | MIT | <https://github.com/ronaldoussoren/altgraph> | PyInstaller 依赖 |
| 18 | pefile | 2024.8.26 | MIT | <https://github.com/erocarrera/pefile> | PyInstaller 依赖 |
| 19 | pywin32-ctypes | 0.2.3 | BSD-3-Clause | <https://github.com/enthought/pywin32-ctypes> | PyInstaller 依赖 |
| 20 | pip | 25.0.1 | MIT | <https://github.com/pypa/pip> | 虚拟环境自带 |
| 21 | setuptools | 84.2.1 | MIT | <https://github.com/pypa/setuptools> | 虚拟环境自带 |
| 22 | comtypes | 1.5.0 | MIT | <https://github.com/enthought/comtypes> | 环境工具包（`uiautomation` 依赖）；代码零引用，打包显式排除，不随安装包分发 |
| 23 | pywin32 | 312 | PSF | <https://github.com/mhammond/pywin32> | 环境工具包；代码零引用，打包显式排除（见 9.1）；包内部分子组件另有许可（Scintilla 等） |
| 24 | uiautomation | 2.0.29 | Apache-2.0 | <https://github.com/yinkaisheng/Python-UIAutomation-for-Windows> | 环境工具包；代码零引用，打包显式排除，不随安装包分发 |
| 25 | windows-capture | 2.0.1 | MIT | <https://github.com/NiiightmareXD/windows-capture> | 环境工具包（Python 绑定位于上游 `windows-capture-python`）；代码零引用，打包显式排除，不随安装包分发 |

### 4.1 额外环境包中的特别说明

- **构建工具不进安装包**：`pyinstaller`、`pyinstaller-hooks-contrib`、`altgraph`、`pefile`、`pywin32-ctypes`、`pip`、`setuptools` 只在构建机存在；PyInstaller 自身为 GPL-2.0-or-later 并带 bootloader 例外，允许用其打包专有程序，但不要把 PyInstaller 本体随包分发。
- **`shapely` 的“主许可”之外还有捆绑库**：不能只看 PyPI 上的 BSD 标签。GEOS 为 LGPL-2.1，见 5.9。
- **`pyclipper` 的包装层与内置 C++ 库许可不同**：包装层 MIT，内置 Clipper 为 BSL-1.0。
- **NVIDIA 四包不参与默认构建**：CPU-only 构建会剔除，不应把它们写进“随主安装包分发”的清单。
- **环境工具包不进安装包**：`comtypes`、`pywin32`、`uiautomation`、`windows-capture` 是构建机上的录屏/自动化工具环境（本项目代码零引用），`compliance_filters.py` 的零引用排除表显式排除它们，不随安装包分发。
- **曾经的零引用遗留包已从干净依赖与打包中剔除**：`browser-cookie3`、`ImageHash`、`scipy`、`WMI`、`shadowcopy`、`lz4`、`PyWavelets`、`pycryptodomex`、`python-multipart` 均不在当前 `.venv`；`requirements.clean.txt` 与 `compliance_filters.py` 也显式排除这些名字，避免再次被带入发布包。`pywin32` 曾同在此列，后作为环境工具重新装入（见上一条与 9.1），排除仍然生效。若未来重新引入其他遗留包，须同步更新本节。

---

## 5. 随 Python 包分发的二进制与内置库

本节只记录**实际存在于当前 `.venv` 的 wheel 内**、会随 `pip install` 一起落盘的第三方二进制/库。不同平台、不同 wheel 构建可能不同；本文以本机 Windows x64 / CPython 3.12 的 wheel 为准。

> **与当前包清单的差异**：5.7（SciPy）、5.10（pywin32）、5.11 中的 `lz4`/`pycryptodomex`、以及 `browser-cookie3`/`ImageHash`/`PyWavelets` 对应的说明来自旧环境；这些包已不在当前 `.venv`，也不在打包清单中。相关小节保留作历史参考，**不再随安装包分发**。5.1 的 NVIDIA 四包仅属于显式 CUDA 变体。

### 5.1 NVIDIA CUDA / cuDNN 四包（专有）

| 包 | 版本 | 许可文件（相对 `.venv/Lib/site-packages/`） | 许可类型 |
|---|---|---|---|
| `nvidia-cublas-cu12` | 12.9.2.10 | `nvidia_cublas_cu12-12.9.2.10.dist-info/licenses/License.txt` | NVIDIA CUDA Toolkit EULA（专有） |
| `nvidia-cuda-nvrtc-cu12` | 12.9.86 | `nvidia_cuda_nvrtc_cu12-12.9.86.dist-info/licenses/License.txt` | NVIDIA CUDA Toolkit EULA（专有） |
| `nvidia-cuda-runtime-cu12` | 12.9.79 | `nvidia_cuda_runtime_cu12-12.9.79.dist-info/licenses/License.txt` | NVIDIA CUDA Toolkit EULA（专有） |
| `nvidia-cudnn-cu12` | 9.28.1.4 | `nvidia_cudnn_cu12-9.28.1.4.dist-info/licenses/LICENSE` | NVIDIA SDK License Agreement（专有） |

四包的许可字段均表达为 `LicenseRef-NVIDIA-Proprietary`：`nvidia-cublas-cu12` 与 `nvidia-cudnn-cu12` 使用 `License-Expression`，`nvidia-cuda-nvrtc-cu12` 与 `nvidia-cuda-runtime-cu12` 的 `License-Expression` 为空、由 `License` 字段表达；分类器为 `License :: Other/Proprietary License`。它们**不是** MIT/Apache/BSD，也不能按开源许可再许可。

从 EULA 文本可核对的要点（不是法律意见）：

- 许可包含“安装和使用 SDK”“修改示例源码”“将协议中标识为可分发部分以目标代码形式并入满足分发要求的应用”等授权。
- 分发要求包括：应用必须具有实质性附加功能；可分发部分只能由你的应用访问；分发条款必须与 EULA 一致；不得将 SDK 作为独立产品销售；不得反向工程、绕过加密/DRM；不得以导致 SDK 受开源许可约束的方式使用；遵守美国出口管制与制裁规定。
- cuDNN 的 SDK 协议还明确：SDK 可能捆绑 NVIDIA 或第三方软件，这些组件适用其单独声明；协议不授予商标/背书权。
- cuBLAS 的 EULA 内还包含第三方代码声明（Attachment B 等）；分发时应保留 EULA 全文及其中的第三方声明。

### 5.2 FFmpeg（三处不同来源，许可不同）

| 来源 | 实际文件/版本 | 许可 | 依据 |
|---|---|---|---|
| PyAV wheel（`av==16.1.0`） | `av.libs/avcodec-62*.dll`、`avformat-62*.dll`、`avutil-60*.dll`、`swscale-9*.dll` 等；二进制字符串为 **FFmpeg 8.0.1** | FFmpeg 核心：**LGPL-3.0-or-later**（`avutil`/`avcodec` 内报告 “LGPL version 3 or later”；构建参数含 `--enable-version3`，未检出 `--enable-gpl`） | 二进制字符串 |
| PyAV wheel 内的独立编解码 DLL | `av.libs/libx264-165*.dll`、`av.libs/libx265*.dll`（**打包保留**） | **GPL-2.0**（x264 / x265 上游许可） | 上游项目；wheel 未附单独许可文本 |
| opencv-python wheel（`opencv-python==5.1.0.95`） | `cv2/opencv_videoio_ffmpeg510_64.dll` | **LGPL-2.1** | `opencv_python-5.1.0.95.dist-info/METADATA` 明确写 “All wheels ship with FFmpeg licensed under the LGPLv2.1”；`cv2/LICENSE-3RD-PARTY.txt` 也写明 FFmpeg 随包分发并附 LGPL-2.1 全文 |
| Gyan.dev FFmpeg（**随安装包分发**） | `ffmpeg 9.0.2-full_build-www.gyan.dev`；`ffprobe` 同版本；由 `packaging/vendor_tools.py` 收集并记录 SHA-256 | **GPL-3.0** | `ffmpeg -version` 的配置含 `--enable-gpl --enable-version3`；安装目录 `LICENSE` 为 GPLv3 全文 |

补充说明：

- PyAV 的 wheel **没有**随附 FFmpeg 的独立 `LICENSE` 文件；`av-16.1.0.dist-info/licenses/` 只有 PyAV 自身的 BSD-3 文本与作者列表。因此，若分发 `.venv` 或基于该 wheel 制作安装包，需要自行补入 FFmpeg 的 LGPL-3.0 文本、x264/x265 的 GPL-2.0 文本及相应源码获取方式。
- PyAV wheel 中同时出现“FFmpeg 核心按 LGPL 构建”和“GPL 的 x264/x265 DLL”并不矛盾：它们是同一 wheel 内并列分发的独立库，但分发整个 wheel 时，GPL DLL 的源码/许可义务仍然存在。打包已明确**保留**这两个 DLL，因此不再适用“已剔除 GPL 编码器”的表述。
- `av.libs/` 还包含 FFmpeg 的编解码依赖与运行库（如 `libaom`、`libdav1d`、`libSvtAv1Enc`、`libvpx`、`libopenh264`、`libopus`、`libvorbis`、`libmp3lame`、`libspeex`、`libopencore-amr*`、`libvpl`、`zlib1`、`libiconv`、`libgcc_s_seh`、`libstdc++`、`libwinpthread`、`libwebp*`、`libsharpyuv` 等）。这些库各有自己的许可，分发前应逐项核对其 COPYING/LICENSE，不能只看 PyAV 的 BSD-3 元数据。
- OpenCV wheel 的 FFmpeg 是动态库形式（`opencv_videoio_ffmpeg510_64.dll`），LGPL-2.1 的“允许替换库”要求可通过替换该 DLL 满足；分发时需附 LGPL-2.1 全文与源码获取方式。
- OpenCV wheel 还**静态链接了 Intel IPP ICV**（`cv2/LICENSE-3RD-PARTY.txt` 明确写 “Intel(R) IPP ICV library statically linked within x86 and x86_64 opencv-python packages”，Intel IPP 2021 Update 10，Copyright (C) 1997 Intel Corporation）。其许可为 **Intel Simplified Software License (Version October 2022)**，属于专有许可：允许二进制形式的使用与再分发，但要求保留版权与条款、不得用 Intel 名义背书、**禁止反向工程/反编译/反汇编**，且不授予其他知识产权许可。分发 OpenCV wheel 时必须保留 `cv2/LICENSE-3RD-PARTY.txt` 中的这段文本。
- OpenCV wheel 还内置其他第三方库（如 libjpeg-turbo、libpng、zlib、OpenEXR 等），其声明集中在 `cv2/LICENSE-3RD-PARTY.txt`；该文件约 3645 行，分发时应整体保留，而不是只保留 Apache-2.0 文本。
- Gyan FFmpeg 现在**随安装包分发**：构建时 `vendor_tools.resolve_tool()` 从项目目录、`.venv\Scripts`、PATH 依次定位，复制到包根并写入 `vendor_binaries.json`（版本、来源、SHA-256、GPL 义务）；启动器把包目录加入 PATH，供 `ocr_frames.py`、`app/pipeline.py`、`app/metadata.py` 等 `subprocess` 调用。GPL-3.0 义务因此被触发，见 8.5。

### 5.3 onnxruntime 的 ThirdPartyNotices

- `onnxruntime==1.32.0` 自身许可：MIT（`onnxruntime/LICENSE`，Copyright (c) Microsoft Corporation）。
- 该 wheel 还附带 **`.venv/Lib/site-packages/onnxruntime/ThirdPartyNotices.txt`**（约 6325 行），覆盖 protobuf、OpenSSL、libprotobuf-mutator 等第三方组件。
- **分发 onnxruntime 时必须同时保留 `LICENSE` 与 `ThirdPartyNotices.txt`**；仅写“onnxruntime 是 MIT”是不完整的。
- `sherpa-onnx-core` 与 `sherpa-onnx` 的 wheel 内也带有 `onnxruntime.dll`；分发这些 wheel 时，同样应保留 onnxruntime 的 MIT 许可与 ThirdPartyNotices（见 5.5）。

### 5.4 ctranslate2 的二进制组件

`ctranslate2==4.9.1` 自身为 MIT（`License: MIT`），但 wheel 内除 `ctranslate2.dll` 外还包含：

| 文件 | 来源/版权 | 许可状态 |
|---|---|---|
| `ctranslate2/cudnn64_9.dll` | NVIDIA Corporation | NVIDIA cuDNN，专有 SDK 许可；wheel 未附该 DLL 的许可文本 |
| `ctranslate2/libiomp5md.dll` | Intel Corporation，`Copyright (C) 1997-2025, Intel Corporation. All Rights Reserved.` | Intel OpenMP 运行库；wheel 未附其许可文本 |
| `ctranslate2/ctranslate2.dll` | OpenNMT / CTranslate2 | MIT（包级许可） |

`ctranslate2` 的 dist-info 内**没有** `LICENSE` 或 `NOTICE` 文件；上述结论来自 METADATA 与二进制字符串。分发该 wheel 时，应补入 CTranslate2 的 MIT 文本、NVIDIA cuDNN 的 EULA，以及 Intel OpenMP 运行库的许可文本（后者需向 Intel 的发行说明确认具体版本条款）。

### 5.5 sherpa-onnx-core 的二进制组件

`requirements.lock.txt` 只锁 `sherpa-onnx==2.0.3`；实际二进制位于传递依赖 `sherpa-onnx-core==2.0.3`：

| 文件（相对 `.venv/Lib/site-packages/sherpa_onnx/lib/`） | 来源 | 许可 |
|---|---|---|
| `sherpa-onnx-c-api.dll`、`sherpa-onnx-cxx-api.dll`、`_sherpa_onnx.cp312-win_amd64.pyd` | k2-fsa / sherpa-onnx | Apache-2.0（`sherpa_onnx-2.0.3.dist-info/licenses/LICENSE`） |
| `onnxruntime.dll` | Microsoft ONNX Runtime | MIT + `ThirdPartyNotices.txt`（见 5.3） |

`sherpa-onnx-core` 的 dist-info 内没有 `LICENSE`/`NOTICE` 文件；Apache-2.0 文本可从 `sherpa_onnx` 包取得。分发时应同时保留 sherpa-onnx 的 Apache-2.0 文本与 onnxruntime 的 MIT/ThirdPartyNotices。

### 5.6 NumPy 捆绑库

`numpy==2.5.5` 的 wheel 内：

| 文件/目录 | 组件 | 许可 |
|---|---|---|
| `numpy.libs/libscipy_openblas64_-*.dll` | OpenBLAS（由 SciPy 项目构建的 OpenBLAS） | BSD-3-Clause |
| `numpy.libs/msvcp140-*.dll` | Microsoft Visual C++ 运行库 | Microsoft 可再分发运行库条款 |
| `numpy-2.5.5.dist-info/licenses/numpy/**` | pocketfft、lapack_lite、random（PCG64/Philox/SFC64 等）、libdivide、highway、dragon4、x86-simd-sort、SVML 等 | 分别为 BSD-3-Clause、0BSD、MIT、Zlib、CC0-1.0 等 |

NumPy 的 SPDX 表达式 `BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0` 与上述文件一致；不能简化为“NumPy 是 BSD-3”。

### 5.7 SciPy 捆绑库

`scipy==1.18.1` 的 `scipy.libs/libscipy_openblas-*.dll` 同时包含：

| 组件 | 许可 | 说明 |
|---|---|---|
| OpenBLAS | BSD-3-Clause | Copyright (c) 2011-2014, The OpenBLAS Project |
| LAPACK | BSD-3-Clause-Open-MPI | Copyright (c) 1992-2013 The University of Tennessee 等 |
| GCC runtime library（libgfortran） | **GPL-3.0-or-later WITH GCC-exception-3.1** | 静态链接进 OpenBLAS DLL；GCC 运行库例外允许非 GPL 程序使用 |

`scipy-1.18.1.dist-info/LICENSE.txt` 完整列出了上述三项及其许可全文。分发 SciPy wheel 时，应保留该文件；不要把 GCC 运行库的 GPL 误读为整个 SciPy 或本项目被 GPL 覆盖——GCC Runtime Library Exception 3.1 正是为避免这种结果。

### 5.8 Pillow 捆绑库

`pillow==13.0.0` 自身为 **MIT-CMU**（Copyright © 1997-2011 Secret Labs AB；© 1995-2011 Fredrik Lundh；© 2010 Jeffrey 'Alex' Clark and contributors）。其 Windows wheel 将多个库静态链接进 `PIL/_imaging*.pyd`。Pillow 随包 SBOM（`pillow-13.0.0.dist-info/sboms/pillow-13.0.0.cdx.json`）列出：

| 组件 | 许可 | 是否在 wheel 中 |
|---|---|---|
| FreeType 2.14.3 | FTL（FreeType License） | 是（`_imagingft` 内可检出 `FreeType library` / `FreeType version` 字符串） |
| FriBiDi 1.0.17 | **LGPL-2.1-or-later** | 是（`_imagingft` 内检出 `fribidi_*` 符号） |
| libjpeg-turbo 3.2.0 | IJG + BSD-3-Clause | 是（`_imaging` 内检出 libjpeg 相关字符串） |
| libtiff 4.7.2 | libtiff | 是（`_imaging` 内检出 `libtiff` 字符串） |
| libwebp 1.6.0 | BSD-3-Clause | 是（SBOM） |
| OpenJPEG 2.5.4 | BSD-2-Clause | 是（SBOM） |
| Little CMS 2.19.1 | MIT | 是（SBOM） |
| HarfBuzz 14.5.0 | MIT | 是（SBOM） |
| libavif 1.4.2 | BSD-2-Clause | 是（SBOM） |
| zlib-ng 2.3.3 | Zlib | 是（SBOM） |
| xz 5.8.4 | 0BSD（liblzma） | 是（SBOM） |
| raqm 0.11.0 | MIT | 是（SBOM） |
| libimagequant 4.4.1 | **GPL-3.0-or-later** | SBOM 标为 **optional**；本次二进制未检出 `LIQ_`/`liq_` 符号，是否实际链接未确认，见 9.3 |

`pillow-13.0.0.dist-info/licenses/LICENSE` 包含 Pillow 的 MIT-CMU 文本及上述各组件的许可文本（约 1629 行）。分发 Pillow wheel 时，应保留该文件；如果确认 libimagequant 被链接，还需按 GPL-3.0-or-later 处理。

### 5.9 Shapely 捆绑库（GEOS，LGPL-2.1）

`shapely==2.2.0` 自身为 BSD-3-Clause（Copyright (c) 2007, Sean C. Gillies；2019, Casper van der Wel；2007-2022, Shapely Contributors）。Windows wheel 内：

| 文件 | 组件 | 许可 |
|---|---|---|
| `shapely.libs/geos-*.dll`、`geos_c-*.dll` | GEOS（Geometry Engine Open Source） | **LGPL-2.1** |
| `shapely.libs/msvcp140-*.dll` | Microsoft Visual C++ 运行库 | Microsoft 可再分发运行库条款 |

`shapely-2.2.0.dist-info/licenses/LICENSE_GEOS` 明确写 “This binary distribution of shapely also bundles … GEOS … License: LGPLv2.1”；`LICENSE_win32` 写 MSVC 运行库条款。分发 Shapely wheel 时，不能只写 BSD-3，必须附 GEOS 的 LGPL-2.1 文本与源码获取方式。

### 5.10 pywin32 的捆绑组件

`pywin32==312` 的 `pywin32-312.dist-info/licenses/` 包含：

| 路径 | 组件/版权 | 许可 |
|---|---|---|
| `win32/License.txt` | Mark Hammond，1994-2008 | BSD-3-Clause 风格 |
| `com/License.txt` | pywin32 COM 组件 | 随包文本（BSD 风格） |
| `adodbapi/license.txt` | adodbapi | **LGPL-2.1** |
| `pythonwin/License.txt` | Pythonwin | Mark Hammond BSD 风格 |
| `pythonwin/pywin/idle/LICENSE.txt` | IDLE | PSF |
| `pythonwin/Scintilla/License.txt` | Scintilla/SciTE，Neil Hodgson | MIT 风格（需保留版权与许可声明） |
| `com/win32comext/mapi/src/MAPIStubLibrary/LICENSE` | Microsoft MAPI stub | MIT（Copyright (c) 2018 Microsoft） |

包元数据写 `License: PSF`，分类器为 `License :: OSI Approved :: Python Software Foundation License`；但 wheel 内实际包含上述多种声明。分发时应把整个 `licenses/` 目录一并保留。

### 5.11 其他 wheel 内的第三方代码

- **`lz4==4.4.5`**：`lz4` 包为 BSD-3-Clause；其 C 扩展内置 liblz4（上游 `lib/` 目录为 BSD-2-Clause）。若要分发，需同时保留两种 BSD 文本。
- **`pyclipper==1.4.0`**：包装层 MIT；`src/clipper.hpp` 注明 Clipper 6.4.2 使用 **Boost Software License 1.0**，`Copyright : Angus Johnson 2010-2017`。wheel 内的 `LICENSE` 只有 MIT，分发时应补入 BSL-1.0 文本（全文见 [A.4](#a4-boost-software-license-10)）。
- **`pycryptodomex==3.24.2`**：PyCrypto 来源代码为 public domain（Unlicense 式声明），直接贡献为 BSD-2-Clause；`LICENSE.rst` 同时包含两类文本。
- **`six==1.17.0`**：MIT，Copyright (c) 2010-2024 Benjamin Peterson。
- **`python-multipart==0.0.34`、`opentelemetry-api==1.45.2`**：Apache-2.0；wheel 内附 `LICENSE.txt`/`LICENSE`。
- **`greenlet==3.5.6`**：MIT + PSF-2.0；wheel 内附 `LICENSE` 与 `LICENSE.PSF`。

### 5.12 Playwright 内置驱动（Node.js + Playwright JS）

`playwright==1.65.2` 的 wheel 不只是 Python 绑定，还携带约 110 MB 的驱动（`playwright/driver/`）：

| 文件/目录 | 组件 | 许可 |
|---|---|---|
| `playwright/driver/node.exe` | Node.js **v26.13.1** | MIT（`playwright/driver/LICENSE` 为 Node.js 的 MIT 文本，含 V8、OpenSSL、simdjson 等 bundled deps 声明） |
| `playwright/driver/package/**` | Playwright 驱动（`playwright-core` 1.65.1 等 JS 包） | Apache-2.0（`package/LICENSE`） |
| `playwright/driver/package/NOTICE` | Microsoft / Puppeteer 来源声明 | 需保留 |
| `playwright/driver/package/ThirdPartyNotices.txt` | 驱动 `lib/` 内各 bundle 的第三方 npm 包清单；每个 bundle 旁有 `<bundle>.js.LICENSE` | 需随驱动保留 |

说明：

- 该 driver 用于在 Python 进程中启动浏览器协议服务；本项目用它以 `channel="msedge"` 驱动**用户已安装的 Edge**，不下载 Playwright 浏览器。
- 分发整个 `.venv` 或 Playwright wheel 时，必须同时保留 `playwright/driver/LICENSE`、`package/LICENSE`、`package/NOTICE`、`package/ThirdPartyNotices.txt` 及各 `<bundle>.js.LICENSE`。
- 这里的 `node.exe` 与第 7 节“外部 Node.js v24.22.1”是**两个不同来源**：前者随 Playwright wheel 分发，后者是开发机/测试机安装的 Node。二者都为 MIT，但版本与路径不同，不能混为一条。

### 5.13 PySide6 / Qt 运行时（首次设置向导）

PySide6 由 `spec` 在 `importlib.util.find_spec("PySide6")` 命中时收集：`collect_submodules("PySide6")` 收集全部 Python 绑定子模块（含 `PySide6-Addons`），`collect_dynamic_libs("PySide6")` 收集全部 Qt DLL 与 `plugins/platforms`、`plugins/styles` 等插件。发布构建门禁要求 PySide6 已安装；自行构建且未安装时不会把这些文件带入安装包，首次设置向导自动退化为浏览器设置页。

- 核心 Qt 库（QtCore/QtGui/QtWidgets）为 **LGPL-3.0**；`PySide6-Addons` 中的 Qt Charts 等附加模块上游为 **GPL-3.0/商业双许可**，随包收集时按本项目 GPL-3.0-or-later 与 `SOURCE_OFFER.md` 一并满足源码义务。
- 分发时必须随包提供 LGPL-3.0 全文（`THIRD_PARTY_BUNDLE/licenses/LGPL-3.0.txt` 与 `packaging/licenses/LGPL-3.0.txt`），保留 Qt 的版权与许可声明，并允许接收者替换 Qt 库文件（动态 DLL 形式默认满足；不要阻止替换或反向工程调试）。
- 若修改 Qt/PySide6 文件（本项目未修改），需按 LGPL-3.0 标注修改并提供对应源码。

---

## 6. 模型权重与模型文件

`models/` 已被 `.gitignore` 忽略，**不在 Git 仓库中**；以下内容描述的是构建环境实际存在、以及代码会下载/加载的模型。未来若随安装包分发权重，必须单独满足各模型的许可与使用条款。

### 6.1 Whisper large-v3（默认本地 ASR 模型之一）

| 项目 | 值 |
|---|---|
| 本地缓存 | `models/models--Systran--faster-whisper-large-v3/`（构建环境未下载，仅缓存了 turbo；下载时由 faster-whisper 写入） |
| 快照 revision | `edaa852ec7e145841d8ffdb056a99866b5f0a478` |
| 转换仓库 | <https://huggingface.co/Systran/faster-whisper-large-v3> |
| 转换仓库模型卡 license | **MIT**（Hugging Face API `cardData.license = "mit"`） |
| 上游权重 | <https://huggingface.co/openai/whisper-large-v3> |
| 上游模型卡 license | **Apache-2.0**（`cardData.license = "apache-2.0"`） |
| 代码 | `faster-whisper==1.2.1` 为 MIT（Copyright (c) 2023 SYSTRAN） |

说明：Systran 的模型卡把转换仓库标为 MIT，但底层权重来自 OpenAI 的 large-v3，上游模型卡标为 Apache-2.0。分发该 `model.bin` 时，建议同时保留 **Apache-2.0**（上游权重）与 **MIT**（Systran 转换仓库/代码）的许可文本，并注明转换来源与 revision。

### 6.2 Whisper large-v3-turbo（`config.json` 默认模型）

| 项目 | 值 |
|---|---|
| 本地缓存 | `models/models--mobiuslabsgmbh--faster-whisper-large-v3-turbo/` |
| 快照 revision | `0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf` |
| 转换仓库 | <https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo> |
| 转换仓库模型卡 license | **MIT** |
| 上游权重 | <https://huggingface.co/openai/whisper-large-v3-turbo> |
| 上游模型卡 license | **MIT** |

说明：`config.json` 默认 `asr.local.model = "large-v3-turbo"`；`app/asr_backends.py` 的代码默认值是 `large-v3`，两者并存时以配置为准。该 turbo 模型的上游权重与转换仓库均为 MIT，但若分发权重，仍应保留 MIT 文本与来源说明。

### 6.3 说话人分离：pyannote segmentation-3.0

| 项目 | 值 |
|---|---|
| 本地文件 | `models/diarization/segmentation.onnx` |
| 分发地址（固定 revision） | `https://huggingface.co/csukuangfj/sherpa-onnx-pyannote-segmentation-3-0/resolve/9403a6902bb58e3d5ae8c7e77c3422de279db2e0/model.onnx` |
| 固定 revision | `9403a6902bb58e3d5ae8c7e77c3422de279db2e0`（HF commit） |
| 固定 SHA-256 | `220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079`（已按官方文件核对） |
| ONNX 元数据 | `model_type = pyannote-segmentation-3.0`；`model_author = pyannote`；`maintainer = k2-fsar`；`license = https://huggingface.co/pyannote/segmentation-3.0/blob/main/LICENSE` |
| 上游模型 | <https://huggingface.co/pyannote/segmentation-3.0> |
| 模型卡 license | **MIT**（Hugging Face API；该模型为 gated/auto） |
| 代码库 | <https://github.com/pyannote/pyannote-audio>，**MIT**，`Copyright (c) 2020 CNRS` |
| 转换来源 | sherpa-onnx 的 `csukuangfj/pyannote-models` 转换（ONNX metadata `url_2` 指向该仓库） |

说明：ONNX 文件通过 metadata 指向 pyannote 的 LICENSE URL；该 URL 对应的 `pyannote/segmentation-3.0` 模型卡为 MIT。pyannote-audio 的版权行为 `Copyright (c) 2020 CNRS`，模型卡另标 `Copyright (c) 2023 CNRS`。Hugging Face 的 gated 模型访问可能另有账号/使用条款，下载与再分发前应确认。

### 6.4 说话人分离：CAM++（3D-Speaker）

| 项目 | 值 |
|---|---|
| 本地文件 | `models/diarization/embedding.onnx` |
| 分发地址（固定 revision） | `https://huggingface.co/csukuangfj/speaker-embedding-models/resolve/a8055d6daef723a6a4ecf4de233708575bf4994f/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx` |
| 固定 revision | `a8055d6daef723a6a4ecf4de233708575bf4994f`（HF commit；该 commit 下文件 SHA-256 与 GitHub Release 资产 digest 一致） |
| 固定 SHA-256 | `e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25`（已按官方文件核对） |
| ONNX 元数据 | `framework = 3d-speaker`；`language = Chinese`；`url = https://www.modelscope.cn/models/iic/speech_campplus_sv_zh-cn_16k-common/summary`；`comment = This model is from iic/speech_campplus_sv_zh-cn_16k-common`；`output_dim = 192` |
| 上游项目 | <https://github.com/modelscope/3D-Speaker>，**Apache-2.0** |
| 上游模型卡 | ModelScope `iic/speech_campplus_sv_zh-cn_16k-common`，`License = Apache License 2.0` |
| 转换件许可声明 | **无**：ONNX metadata 中没有 `license` 字段，仓库 `models/diarization/` 也没有 LICENSE 文件 |

说明：CAM++ 上游与 ModelScope 模型卡均为 Apache-2.0，但**当前 ONNX 转换件本身未声明 license**。分发该 `embedding.onnx` 前，应补入 Apache-2.0 文本、注明 3D-Speaker/ModelScope 来源与转换链（sherpa-onnx），并确认转换者是否有额外条款。这是第 9.5 节的不确定点。

### 6.5 RapidOCR 随包模型（PP-OCRv4）

`rapidocr_onnxruntime==1.4.4` 的 wheel 内直接包含：

| 文件（相对 `.venv/Lib/site-packages/rapidocr_onnxruntime/models/`） | 模型 |
|---|---|
| `ch_PP-OCRv4_det_infer.onnx` | PP-OCRv4 文本检测 |
| `ch_PP-OCRv4_rec_infer.onnx` | PP-OCRv4 文本识别 |
| `ch_ppocr_mobile_v2.0_cls_infer.onnx` | PP-OCR mobile 方向分类 |

- RapidOCR 项目：<https://github.com/RapidAI/RapidOCR>，**Apache-2.0**。
- 上述 PP-OCR 模型的来源项目 PaddleOCR：<https://github.com/PaddlePaddle/PaddleOCR>，**Apache-2.0**。
- `rapidocr-onnxruntime` 的 wheel **没有** `LICENSE` 文件；`rapidocr-onnxruntime==1.4.4` 的许可信息只能依据 METADATA 的 `License: Apache-2.0` 与上游仓库。分发时必须补入 Apache-2.0 文本，并保留 PaddleOCR/RapidOCR 的来源说明。

### 6.6 模型分发的通用提醒

- 模型权重不是“代码依赖”，其许可可能独立于运行库；不要因为 `faster-whisper` 是 MIT 就推断所有 Whisper 权重都是 MIT。
- 当前仓库不包含 `models/`；本地 Whisper 会在首次使用时自动下载（`app/asr_backends.py` 设置 `download_root=models`，`HF_ENDPOINT` 默认 `https://hf-mirror.com`），`app/model_manager.py` 的 `WhisperDownloadTracker` 只读取该缓存的字节增长用于进度展示。说话人分离模型由 `app/model_manager.py` 在用户显式同意（`consent_accepted=True`）后按需下载，下载目录会生成 `LICENSE_NOTICE.txt` 记录来源与许可；未同意时不创建目录、不发请求。
- 若未来把模型打进安装包，应逐模型核对：许可文本、版权行、来源 URL、revision、是否允许再分发、是否受 gated/使用条款限制。

---

## 7. 外部运行时与开发工具

这些组件**不在仓库内**，也不是 `pip install` 的产物。ffmpeg/ffprobe 与 yt-dlp 现在会**随安装包分发**（构建时收集），其余只要求构建机/用户环境已安装。构建环境实测版本如下，项目本身没有锁定这些版本。

| 组件 | 当前实测版本/路径 | 许可 | 与项目的关系 |
|---|---|---|---|
| Python | 3.12（实际版本以构建依赖清单为准） | **PSF-2.0**（`LICENSE.txt` 明确为 PSF License Version 2） | 构建与本地运行环境 |
| FFmpeg / ffprobe | 实际版本、通用来源类别与 SHA-256 以 `vendor_binaries.json` 为准 | **GPL-3.0**（配置含 `--enable-gpl --enable-version3`） | **随包分发**：下载合并、探时长、抽音频、抽帧、抖音 DASH 合并 |
| yt-dlp | 2026.11.23（由 `yt_dlp` 包构建 `yt-dlp.exe`） | **Unlicense** | **随包分发**：B 站/YouTube/X(Twitter) 链接导入 |
| curl | 版本以用户或构建环境为准；常见来源为 Git for Windows 或 Windows 系统组件 | **curl license**（MIT 风格；许可随相应安装提供） | 仅抖音路径下载截获到的 DASH 分片；**未随包** |
| Node.js | 版本以测试环境为准 | **MIT**（Node.js 本身）；随附 npm 为 **Artistic-2.0**，corepack 为 MIT，V8 为 BSD-3 等 | **只用于测试**：在 Node `vm` 中执行 `web/app.js` 与 `extension/` 脚本；运行服务不需要。Playwright wheel 另带其驱动运行时，见 5.12 |
| Microsoft Edge | 版本以用户安装为准 | **Microsoft 专有许可**（Edge 软件许可条款） | 仅抖音：Playwright `channel="msedge"` 启动已安装的 Edge；**不可再分发** |
| Windows | Windows 11 10.0.26300 | Microsoft 专有许可 | 运行平台 |

补充：

- **Gyan FFmpeg 是 GPLv3 构建**，不是 LGPL 构建；其 `full_build` 还包含大量外部库（x264、x265、libvpx、aom、dav1d、SVT-AV1、opus、vorbis、mp3lame 等），这些库各自有自己的许可。它已随安装包分发，必须按 8.5 处理源码提供与许可文本。
- **yt-dlp 是 Unlicense**，随包 exe 由当前虚拟环境的 `yt_dlp` 包构建；保留其版权/许可声明即可。
- **curl** 的许可要求保留版权与许可声明；当前未随包分发，若将来随包，应附 `LICENSE`。
- **Node.js** 仅测试使用；若分发，需附 Node 的 MIT 文本以及其 `LICENSE` 中列出的 bundled deps（npm Artistic-2.0、V8 BSD-3、simdjson Apache-2.0 等）。
- **Edge 不可再分发**：项目只调用用户已安装的 Edge，不复制其二进制；Edge 的自动化使用还应遵守 Microsoft 的软件许可与 Edge 使用条款。

---

## 8. 打包分发时的合规清单

> 本节是“需要做什么”的清单，不是“已经做完”的声明。打包链路已按“随包分发”实现（onedir + 安装器 + 许可 bundle），并已完成 CPU-only 构建、`--self-check`、启停与 Inno 编译实测；但**公开发布物尚不存在**：没有公开源码 URL 与有效 `SOURCE_OFFER.md`，没有归档可复核的 `dist/` 产物，也没有干净虚拟机上的安装/升级/卸载验收。因此不得宣称已合规发布。

### 8.1 通用原则

1. **逐组件保留版权行、许可文本、免责声明**；不要用一句“本项目使用 GPL-3.0”概括所有第三方。
2. **不要把第三方代码重新许可为 GPL-3.0**；本项目的 GPL-3.0 只覆盖原创代码。
3. **修改过的第三方文件要标注修改**（Apache-2.0、MPL-2.0、LGPL/GPL 都有类似要求）。
4. **二进制分发要附源码获取方式**；仅附许可文本通常不够。
5. **保留所有 NOTICE/ThirdPartyNotices**，尤其是 Apache-2.0 与 onnxruntime。
6. **确认分发形态**：源码仓库、wheel、便携版 `.venv`、安装器、Docker 镜像、SaaS，各自触发不同义务。
7. **打包产物必须可复核**：`collect_notices.py --strict` 生成的 `THIRD_PARTY_BUNDLE/`、`compliance_report.json` 与 `vendor_binaries.json` 要随发布归档，`--self-check` 结果要留证。

### 8.2 MIT / BSD / Apache-2.0 / MPL-2.0 / PSF / Unlicense

| 许可 | 主要义务 | 本清单中的代表组件 |
|---|---|---|
| MIT | 保留版权声明与许可声明；不得删除 | 本项目、FastAPI、Pydantic、faster-whisper、Feather Icons、CTranslate2、PyInstaller 依赖等 |
| BSD-2-Clause | 保留版权、条件、免责声明 | `packaging` 的 BSD-2 选项 |
| BSD-3-Clause | 在 BSD-2 基础上，不得用作者/项目名背书 | click、starlette、uvicorn、idna、PyAV、Shapely、NumPy、pywin32-ctypes 等 |
| Apache-2.0 | 附许可全文；保留 NOTICE（如有）；标注修改；专利授权与终止条款 | huggingface-hub、hf-xet、tokenizers、flatbuffers、playwright、opentelemetry-api、RapidOCR、sherpa-onnx、OpenCV、pyinstaller-hooks-contrib |
| MPL-2.0 | 对 MPL 覆盖的文件，分发修改版时需以 MPL 提供源码；文件级 copyleft | tqdm（部分文件） |
| PSF-2.0 | 保留 PSF 许可与版权；遵守 PSF 关于名称/商标的条款 | Python 3.12、typing-extensions、greenlet 的 PSF 部分 |
| Unlicense | 无强制署名；保留“public domain”声明即可 | yt-dlp |
| BSL-1.0 | 保留版权与许可声明（目标代码形式除外） | pyclipper 内置 Clipper |
| MIT-CMU | 保留版权与许可声明；不得用 Secret Labs AB/作者名义背书 | Pillow |
| Zlib / 0BSD / CC0-1.0 | 保留声明（CC0/0BSD 无署名强制） | NumPy 的部分组件、Pillow 的 zlib-ng/xz |

### 8.3 已移除的 LGPL-3.0 组件：`browser-cookie3`

`browser-cookie3` 已从依赖与 `.venv` 移除，不再随包分发，因此当前构建不触发其 LGPL-3.0 义务。若未来重新引入，必须：附 LGPL-3.0 全文、保留版权/许可声明、提供完整源码或有效获取方式、允许接收者修改并替换该库，并在修改时标注修改。

### 8.4 LGPL-2.1 / LGPL-3.0 捆绑库

| 组件 | 分发时的最低动作 |
|---|---|
| GEOS（Shapely wheel 内 `geos*.dll`，RapidOCR 依赖） | 附 LGPL-2.1 全文与 GEOS 源码获取方式；保留 Shapely 的 `LICENSE_GEOS`；确保可替换 DLL |
| OpenCV FFmpeg（`opencv_videoio_ffmpeg510_64.dll`） | 附 LGPL-2.1 全文与 FFmpeg 源码获取方式；保留 `cv2/LICENSE-3RD-PARTY.txt`；允许替换该 DLL |
| FriBiDi（Pillow wheel 静态链接） | 附 LGPL-2.1 全文与 FriBiDi 源码获取方式；由于是静态链接，需确认 LGPL-2.1 对“允许修改/反向工程调试”的要求可通过提供目标文件/源码方式满足 |
| PySide6 / Qt（`PySide6`、`PySide6-Essentials`、`shiboken6` 及 `PySide6-Addons` 内 LGPL 模块） | 附 LGPL-3.0 全文与 Qt/PySide6 源码获取方式；保留 Qt 版权声明；以动态 DLL 分发并允许替换 Qt 库；`PySide6-Addons` 中 GPL-3.0 模块随本项目 GPL 发布并提供 `SOURCE_OFFER.md` |
| adodbapi（pywin32 wheel 内） | pywin32 已移除；若重新引入，附 LGPL-2.1 全文与源码获取方式，保留 `adodbapi/license.txt` |

LGPL-2.1 允许以动态链接方式使用库而不把应用整体置于 LGPL；但“允许替换库”“提供源码/目标文件”是分发时的关键。静态链接场景（如 Pillow 的 FriBiDi）应特别谨慎，建议在分发前由维护者确认具体满足方式。

PyAV 的 FFmpeg 核心为 **LGPL-3.0-or-later**，处理方式与上述 LGPL-2.1 组件类似，但许可文本应使用 LGPL-3.0，并同样提供 FFmpeg 对应源码/获取方式、允许替换 `av*.dll`。同一 wheel 内的 x264/x265 为 GPL-2.0，另见 8.6。

### 8.5 GPL-3.0：随包 Gyan FFmpeg

`ffmpeg.exe`/`ffprobe.exe` 现在**会**被打进安装包（onedir 根目录，`vendor_binaries.json` 记录版本/来源/SHA-256），因此义务已触发：

- 附 **GPL-3.0 全文**（本地：Gyan 安装目录 `LICENSE`；上游 <https://www.gnu.org/licenses/gpl-3.0.html>）。
- 提供**完整对应源码**，或有效的书面要约/网络下载方式；Gyan 的 full build 源码与构建脚本可从 <https://www.gyan.dev/ffmpeg/builds/> 获取。
- 若安装器面向“User Product”，还需考虑 GPLv3 的 **Installation Information** 要求；如果只是把独立可执行文件放在同一介质中，通常按“聚合”处理，但不要自行下结论。
- 不得对 FFmpeg 或其衍生作品附加额外限制。
- **当前状态**：源码提供书的生成、入包与阻断已具备——`make_source_offer.py` 在缺少真实公开仓库 URL 时退出码 2，spec 的 `require_source_offer()` 在发布构建缺 offer 时直接失败，安装器缺 `SOURCE_OFFER.md` 时编译失败。仓库仍没有公开源码 URL 与 commit/tag，因此无法生成有效的 `SOURCE_OFFER.md`；这是发布元数据缺口，不是代码缺口。

### 8.6 GPL-2.0：PyAV wheel 内的 x264/x265

- 当前 `av` wheel 同时包含 LGPL 的 FFmpeg 与 GPL 的 `libx264`/`libx265` DLL；打包**保留**这两个 DLL（删除会导致 `av`/`faster_whisper` 加载失败）。分发整个 wheel/安装包时：
  - 附 **GPL-2.0 全文**与 x264/x265 的版权声明；
  - 提供对应源码或有效书面要约（x264: <https://code.videolan.org/videolan/x264>；x265: <https://bitbucket.org/multicoreware/x265_git>）；
  - 不要声称整个 wheel 只是 BSD-3；PyAV 自身是 BSD-3，但 wheel 内含 GPL 二进制。
- 不能再用“构建脚本已剔除 GPL 编码器”作为合规论据；如果要改变策略，只能换用不含 x264/x265 的构建并重新做导入冒烟。

### 8.7 NVIDIA 专有 EULA

CPU-only 是默认构建，四个 NVIDIA 包不进入主安装包。若另行分发 CUDA 变体（或其中的 DLL）：

- 附对应 **EULA 全文**：CUDA Toolkit EULA（三个包）与 cuDNN SDK 协议（`nvidia-cudnn-cu12`）。
- 只在“应用具有实质性附加功能”“可分发部分仅由你的应用访问”的前提下分发；不要把 NVIDIA DLL 作为独立产品/独立下载项再分发。
- 分发条款不得与 EULA 冲突；不得反向工程、绕过技术保护；不得以导致 SDK 受开源许可约束的方式使用。
- 遵守美国出口管制/制裁条款；不要把 SDK 提供给受制裁国家/主体。
- 不使用 NVIDIA 名称/商标暗示背书（除非另有书面协议）。
- 保留 EULA 内的第三方声明（cuBLAS 的 Attachment B 等）。
- **无法提供 NVIDIA 源码**：EULA 只授予目标代码形式的分发权；不要承诺提供 NVIDIA 组件的源码。

### 8.8 Apache-2.0 的 NOTICE 与 onnxruntime ThirdPartyNotices

- 对 Apache-2.0 组件：附 Apache-2.0 全文；若上游提供 `NOTICE`，在分发物中保留其内容（至少在新文件的 NOTICE 中引用）。
- **onnxruntime**：必须保留 `.venv/Lib/site-packages/onnxruntime/ThirdPartyNotices.txt`；若再分发 `sherpa-onnx-core` 内的 `onnxruntime.dll`，同样保留。
- 若修改 Apache-2.0 文件，需在文件中标注修改。
- **Intel IPP ICV（OpenCV 内置）**：保留 `cv2/LICENSE-3RD-PARTY.txt` 中的 Intel Simplified Software License 文本与 `Copyright (C) 1997 Intel Corporation`；不得反向工程/反编译/反汇编，不得用 Intel 名义背书。
- `rapidocr-onnxruntime`、`tokenizers`、`flatbuffers`、`ctranslate2`、`jieba` 等 wheel 未附 `LICENSE` 文件；分发时应补入 Apache-2.0/MIT 全文，不能只依赖 wheel 内文件。

### 8.9 源码提供方式（建议模板）

对每个需要源码的 copyleft 组件，至少提供：

1. 组件名、版本、上游 URL、实际使用的 revision/构建；
2. 许可名称与全文；
3. 源码获取地址（或书面要约的收件方式与有效期）；
4. 若修改过，说明修改内容与日期；
5. 对二进制 wheel：说明如何替换该库/重新链接（LGPL 场景）。

对 GPL 组件（Gyan FFmpeg、x264/x265），应提供“完整对应源码”，而不只是项目自身的源码；GPL 的“对应源码”包括构建与安装所需的脚本。

**本项目源码提供书（`SOURCE_OFFER.md`）**：`packaging/source_offer.py` / `make_source_offer.py` 会生成随安装包分发的文本，包含本项目公开仓库 URL、版本 tag/commit、构建步骤、第三方源码地址（ffmpeg/ffprobe、x264/x265、PyAV/FFmpeg、onnxruntime 等）与书面要约有效期，由 spec 打进包根、由安装器放进 `{app}` 与 `{app}\docs`。未提供真实公开仓库 URL 时脚本以退出码 2 失败；缺 commit/tag 时写占位符，`collect_notices.py --strict` 继续阻断，spec 与 Inno 也各自拒绝缺 offer 的发布构建。**当前仓库没有公开仓库 URL 与 commit/tag**，因此真实 offer 尚未生成，这是唯一剩余的外部发布元数据项。

### 8.10 模型权重的分发

模型默认不随包，由用户在首次使用/勾选同意后下载；若将来随包分发：

- Whisper large-v3：同时保留 **Apache-2.0**（上游）与 **MIT**（Systran 转换）文本，注明 revision。
- Whisper large-v3-turbo：MIT，注明上游与转换仓库。
- pyannote segmentation-3.0：MIT，保留 `Copyright (c) 2020 CNRS` 与模型卡的 `Copyright (c) 2023 CNRS`；确认 gated 访问条款。
- CAM++：Apache-2.0，注明 3D-Speaker/ModelScope 来源；**当前 ONNX 转换件未声明 license，分发前必须补齐**。
- RapidOCR PP-OCRv4：Apache-2.0，注明 PaddleOCR/RapidOCR 来源；wheel 未附 LICENSE，需补入。**这三个 ONNX 模型会随安装包分发**（`vendor_tools.rapidocr_asset_entries()` 显式收集），因此其许可文本必须进入 `THIRD_PARTY_BUNDLE/`。

### 8.11 商标、平台与第三方服务

- 本项目名称、品牌图形为项目自有；第三方名称（NVIDIA、Microsoft、FFmpeg、Whisper、pyannote、CAM++、RapidOCR、PaddleOCR、Feather 等）归各自权利人所有，本声明不授予商标许可。
- 通过 yt-dlp 下载 B站/抖音/YouTube/X(Twitter) 内容、通过 Edge 截获抖音媒体流、通过豆包/画面语义 API 处理内容时，还需遵守各平台的服务条款、robots/反爬规则与著作权规定；这些**不在**本第三方软件许可清单的覆盖范围内。
- 若上架 Edge Add-ons/Chrome Web Store，还需遵守商店的开发者协议与隐私政策要求。

### 8.12 明确不做出的声明

- 本文件**不**声称“所有第三方组件均为 MIT”。
- 本文件**不**声称“源码提供、NOTICE、GPL/LGPL、NVIDIA 义务已经全部履行”。
- 本文件**不**声称当前安装包已可合法对外分发；在公开源码 URL 与有效 `SOURCE_OFFER.md` 补齐前，不应宣称“已合规发布”。代码与打包侧的缺口已关闭，剩余阻断是外部事项（公开仓库与 tag、真实发布 offer、干净 VM 验收、商店审核、支持渠道）。
- 本文件**不**构成对任何具体分发形态的法律结论；实际分发前应逐项核对并保留证据。

---

## 9. 未决点与不确定点

以下问题已在本机核验，但仍存在无法仅凭仓库文件闭合的部分；分发前应逐项确认。

### 9.1 已移除的零引用遗留包

- 旧环境中的 `browser-cookie3`、`ImageHash`、`scipy`、`WMI`、`shadowcopy`、`lz4`、`PyWavelets`、`pycryptodomex`、`python-multipart` 已不在当前 `.venv`（64 个发行包）。
- `pywin32` 曾在此列，后作为环境工具重新装入 `.venv`（与 `comtypes`、`uiautomation`、`windows-capture` 一起，见第 4 节）；代码零引用，打包排除仍然生效，不随安装包分发。
- `compliance_filters.ZERO_REFERENCE_MODULES` 与 `requirements.clean.txt` 显式排除这些名字，避免打包时被再次带入；`packaging/ai_video_studio.spec` 使用同一份排除表。
- 结论：第 4 节不再把已移除的遗留包写成“当前环境包”；若未来重新引入，必须同步恢复其许可义务。

### 9.2 PyAV wheel 内 FFmpeg 与 x264/x265 的许可组合

- 实测：FFmpeg 核心报告 “LGPL version 3 or later”，构建参数未检出 `--enable-gpl`；但同一 `av.libs/` 内有 `libx264-165*.dll` 与 `libx265*.dll`。
- 未确认：这两个 DLL 是否在运行时被实际加载；PyAV 构建脚本为何在 LGPL 构建中仍打包 GPL 编解码库；wheel 的官方第三方声明是否另有说明。
- 影响：分发该 wheel 时，GPL-2.0 义务应按“wheel 内含 GPL 二进制”处理，除非维护者能证明这些 DLL 不被分发/使用。
- 建议：向 PyAV 上游确认，或在打包时排除不需要的 DLL；不要仅凭 PyAV 的 BSD-3 元数据就认为整个 wheel 是 BSD-3。

### 9.3 Pillow 的 `libimagequant`

- Pillow SBOM 将 `libimagequant 4.4.1` 标为 `scope: optional`，许可为 **GPL-3.0-or-later**。
- 本次在 `PIL/_imaging*.pyd` 中未检出 `LIQ_`/`liq_` 符号，因此**不能确认**该库是否实际静态链接进当前 Windows wheel。
- 影响：若实际链接，Pillow wheel 的分发可能触发 GPL-3.0 义务；若未链接，则只需按 SBOM 说明其为可选组件。
- 建议：分发前用二进制符号/`dumpbin`/`strings` 复核，或向 Pillow 维护者确认该平台 wheel 的构建配置。

### 9.4 多个 wheel 未附许可文件

以下包在当前 wheel 中没有 `LICENSE`/`NOTICE` 文件，本文依据 `METADATA` 与上游仓库判断：

- `rapidocr-onnxruntime`（Apache-2.0；且随包模型无许可文件）
- `ctranslate2`（MIT；且含 NVIDIA/Intel 二进制）
- `tokenizers`（Apache-2.0）
- `flatbuffers`（Apache-2.0）
- `sherpa-onnx-core`（Apache-2.0；二进制）
- `jieba`（MIT；上游版权行与全文已收录于 A.1，分发时随附）
- `pyinstaller-hooks-contrib`（Apache-2.0，仅构建工具）

影响：仅复制 wheel 内的文件不足以满足“附许可全文/NOTICE”的要求；分发时应从上游仓库或本文附录补齐。

### 9.5 CAM++ 转换件未声明许可

- `embedding.onnx` 的 metadata 明确来源为 ModelScope `iic/speech_campplus_sv_zh-cn_16k-common`、framework `3d-speaker`，但**没有 `license` 字段**。
- 上游 3D-Speaker 仓库与 ModelScope 模型卡均为 Apache-2.0；转换件由 sherpa-onnx 生态制作。
- 未确认：转换者是否对 ONNX 文件附加了额外条款；`models/diarization/` 目录没有 LICENSE。
- 建议：分发前联系转换来源或补入 Apache-2.0 文本与完整来源链；不要仅凭“上游是 Apache-2.0”就推断转换件已完成合规。

### 9.6 pyannote 的 gated 访问

- `pyannote/segmentation-3.0` 在 Hugging Face 上是 gated（`gated: auto`），模型卡 license 为 MIT。
- 未确认：gated 访问条款是否对再分发、商业使用或衍生物增加限制；`segmentation.onnx` 的 metadata 只指向 pyannote 的 LICENSE URL。
- 建议：分发前阅读 Hugging Face 模型页的访问条款，并保留 MIT 文本与 CNRS 版权行。

### 9.7 NVIDIA EULA 的解释与 redistributable 范围

- 本文只摘录了 EULA 中与分发相关的条款；未逐条判断“四个 wheel 中的哪些 DLL 属于可分发部分”。
- `nvidia-cudnn-cu12` 的 SDK 协议与 CUDA Toolkit EULA 文本不同；cuBLAS EULA 还含第三方代码声明。
- 未确认：在 MIT 项目中打包这些 DLL 是否满足“应用具有实质性附加功能”“仅由应用访问”等条件；这需要结合实际安装器结构判断。
- 建议：分发前由维护者（必要时咨询法律顾问）确认；不要把 NVIDIA DLL 作为独立下载项，也不要承诺其源码。

### 9.8 外部工具的版本与分发

- 项目没有锁定 FFmpeg/ffprobe 的版本；当前构建机版本（Gyan 9.0.2 full build）与 SHA-256 由 `vendor_binaries.json` 在构建时记录，换机器构建会得到不同记录。
- Gyan FFmpeg 是 GPLv3 full build，**已随包分发**；yt-dlp 由 `yt_dlp` 包构建，随包分发；curl 来自 Git for Windows，未随包；Node 仅测试；Edge 专有且不可再分发。
- 已实测：CPU-only PyInstaller 构建、`--self-check`（导入 `av`/`faster_whisper`/`onnxruntime`/`rapidocr_onnxruntime`，校验 RapidOCR 资源与随包 ffmpeg/ffprobe/yt-dlp）、启动/停止、Inno Setup 6 编译。未验收：干净 Windows 虚拟机上的全新安装、覆盖升级与卸载，以及发布物归档；这些属外部事项。

### 9.9 其他

- **wheel 变体差异**：不同平台/不同构建的 wheel 可能捆绑不同的库（例如 Pillow 的 libimagequant）。本文只对当前 Windows x64/CPython 3.12 环境负责。
- **`requirements.lock.txt` 只锁定 39 个包（其中也包含传递依赖，含 4 个 PySide6 包）**：其余运行期传递依赖（`pyclipper`、`shapely`、`six`、`sherpa-onnx-core` 等）由 pip 解析；未来重新安装可能得到不同版本，届时第 3、4 节需重新核对。
- **`models/` 不入 Git**：本文对模型的描述基于构建环境缓存；干净克隆不会包含这些文件。
- **`config.json` 不入 Git**：默认模型选择可能因用户配置而不同。
- **`onnxruntime` 的 ThirdPartyNotices 很长**：本文只确认其存在与路径，未逐条核对全部第三方组件；分发时应原样保留。
- **`av`/`opencv` 的 FFmpeg 版本不同**：PyAV 为 8.0.1，OpenCV 的 DLL 名为 `ffmpeg510`（对应 OpenCV 5.1 的 FFmpeg 封装）；两者不能混用同一份许可说明。
- **`libiomp5md.dll` 的具体许可版本**：wheel 内无许可文本，本文只记录版权与来源；分发前应向 Intel 确认对应版本的运行库许可。
- **VC++ 运行库替换**：`compliance_filters.replace_system_runtime_binaries()` 用构建机 `System32` 的 `msvcp140*`/`vcruntime140*` 替换 PyInstaller 拣到的旧副本；这些 DLL 按 Microsoft 可再分发运行库条款随包，需在安装目录保留相应声明。

---

## 10. 核验方法与可复现命令

以下命令均在源码仓库根目录执行；发布前需按当前构建环境重新核对依赖。多行 `<<"PY"` 示例使用 Git Bash 的 heredoc 语法；在 cmd/PowerShell 中请把示例保存为临时 `.py` 文件后用 `.venv\Scripts\python.exe 临时文件.py` 运行。

### 10.1 依赖覆盖（39 个锁定包均已安装；已安装合计 64）

```bat
.venv\Scripts\python.exe -c "import importlib.metadata as m; print(len(list(m.distributions())))"
```

预期/实测：`64`（39 个锁定包 + 25 个额外环境包）。

逐项比对（名称规范化后无漏项）：

```bat
.venv\Scripts\python.exe - <<"PY"
import importlib.metadata as md
direct = set("""anyio av click colorama ctranslate2 fastapi faster-whisper filelock
flatbuffers fsspec h11 hf-xet httpcore2 httpx2 huggingface-hub idna jieba numpy
onnxruntime opencv-python packaging pillow playwright protobuf pydantic pyyaml
rapidocr-onnxruntime sherpa-onnx starlette tokenizers tqdm truststore
typing-extensions uvicorn yt-dlp""".split())
qt = set("""pyside6 pyside6-addons pyside6-essentials shiboken6""".split())
extra = set("""pydantic-core sherpa-onnx-core shapely pyclipper six greenlet
opentelemetry-api annotated-types annotated-doc typing-inspection
nvidia-cublas-cu12 nvidia-cuda-nvrtc-cu12 nvidia-cuda-runtime-cu12 nvidia-cudnn-cu12
pyinstaller pyinstaller-hooks-contrib altgraph pefile pywin32-ctypes pip setuptools
comtypes pywin32 uiautomation windows-capture""".split())
installed = {d.metadata["Name"].lower().replace("_", "-") for d in md.distributions()}
print("missing direct:", direct - installed)
print("missing qt    :", qt - installed, "（应为空；发布构建门禁要求已安装）")
print("unlisted      :", sorted(installed - direct - qt - extra))
PY
```

实测：`missing direct` 与 `unlisted` 均为空（仅名称连字符/下划线规范化差异，已在上式统一）；`missing qt` 也为空。

### 10.2 版本与许可元数据

```bat
.venv\Scripts\python.exe - <<"PY"
import importlib.metadata as md
for name in ["av","numpy","pillow","opencv-python","onnxruntime","tqdm","shapely","pyclipper","pyinstaller","nvidia-cudnn-cu12"]:
    m = md.metadata(name)
    print(name, m.get("Version"), "|", m.get("License-Expression") or m.get("License"))
PY
```

### 10.3 包内许可文件

```bat
dir .venv\Lib\site-packages\av-16.1.0.dist-info\licenses
dir .venv\Lib\site-packages\onnxruntime
dir .venv\Lib\site-packages\shapely-2.2.0.dist-info\licenses
type .venv\Lib\site-packages\onnxruntime\ThirdPartyNotices.txt | more
```

### 10.4 二进制捆绑核对

```bat
dir .venv\Lib\site-packages\av.libs
dir .venv\Lib\site-packages\cv2\opencv_videoio_ffmpeg*.dll
dir .venv\Lib\site-packages\ctranslate2\*.dll
dir .venv\Lib\site-packages\sherpa_onnx\lib
dir .venv\Lib\site-packages\numpy.libs
dir .venv\Lib\site-packages\shapely.libs
dir .venv\Lib\site-packages\rapidocr_onnxruntime\models
dir .venv\Lib\site-packages\playwright\driver
.venv\Lib\site-packages\playwright\driver\node.exe --version
```

### 10.5 打包清单与自检

```bat
type packaging\vendor_binaries.json
.venv\Scripts\python.exe packaging\collect_notices.py --dist dist\AIVideoStudio --strict
dist\AIVideoStudio\AIVideoStudio.exe --self-check --self-check-out dist\selfcheck.json
```

实测边界：最终 CPU-only 构建、`--self-check`、启停与 Inno 编译已单独执行并通过；构建产物与 `dist/` 不入库，因此仓库本身无法离线复核产物。`vendor_binaries.json` 中的 ffmpeg/ffprobe 记录来自当前构建机；`SOURCE_OFFER.md` 尚未生成（缺少公开仓库 URL 与 commit/tag）。

### 10.6 模型元数据

```bat
.venv\Scripts\python.exe - <<"PY"
import re
for f in ["models/diarization/segmentation.onnx", "models/diarization/embedding.onnx"]:
    b = open(f, "rb").read()
    print("===", f)
    for kw in [b"model_type", b"model_author", b"framework", b"license", b"comment", b"url"]:
        for m in list(re.finditer(re.escape(kw), b))[:2]:
            i = m.start()
            print(kw, "=>", b[max(0, i-20):i+180].decode("utf-8", "replace"))
PY
```

实测要点：

- `segmentation.onnx`：`model_type = pyannote-segmentation-3.0`，`model_author = pyannote`，`license = https://huggingface.co/pyannote/segmentation-3.0/blob/main/LICENSE`。
- `embedding.onnx`：`framework = 3d-speaker`，`url = https://www.modelscope.cn/models/iic/speech_campplus_sv_zh-cn_16k-common/summary`，`comment = This model is from iic/speech_campplus_sv_zh-cn_16k-common`，**无 `license` 字段**。

### 10.7 外部工具版本

```bat
where ffmpeg ffprobe curl node
ffmpeg -version
curl --version
node --version
where msedge
```

实测：FFmpeg 9.0.2-full_build（Gyan，`--enable-gpl --enable-version3`）；curl 8.21.0；Node v24.22.1；Edge 158.0.4370.45。

### 10.8 模型卡许可（Hugging Face）

```bat
.venv\Scripts\python.exe - <<"PY"
from huggingface_hub import HfApi
api = HfApi()
for rid in ["Systran/faster-whisper-large-v3",
            "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
            "openai/whisper-large-v3",
            "openai/whisper-large-v3-turbo",
            "pyannote/segmentation-3.0"]:
    info = api.model_info(rid)
    print(rid, (info.cardData or {}).get("license"), info.gated)
PY
```

实测：`Systran/...` = mit；`mobiuslabsgmbh/...` = mit；`openai/whisper-large-v3` = apache-2.0；`openai/whisper-large-v3-turbo` = mit；`pyannote/segmentation-3.0` = mit（gated: auto）。

### 10.9 本文未直接验证的内容

- 未对干净克隆/新机器做安装验证；未验证 pip 解析出的运行期传递依赖是否仍为这 10 个。
- 未对 NVIDIA EULA、GPL/LGPL 做法律审查；只做文本摘录与事实核对。
- 未验证 PyAV 的 x264/x265 是否在运行时被加载；未验证 Pillow 的 libimagequant 是否实际链接。
- 未验证所有 Apache-2.0 组件的 NOTICE 文件是否完整；只确认了 onnxruntime 的 ThirdPartyNotices 存在。
- 安装器已用 Inno Setup 6 实际编译，`THIRD_PARTY_BUNDLE/MANIFEST.json` 缺失时编译直接失败；仍未在干净虚拟机验收安装/升级/卸载，也未归档可复核的发布产物。
- 未逐个核对 Playwright driver 内每个 `<bundle>.js.LICENSE` 与 `ThirdPartyNotices.txt` 的 npm 包清单；只确认这些文件存在及其顶层许可。
- 未验证模型权重在 Hugging Face/ModelScope 之外的再分发条款。

---

## 附录 A：许可全文与长许可文本位置

### A.1 MIT（许可证，Feather Icons 所用文本）

```text
The MIT License (MIT)

Copyright (c) 2013-2023 Cole Bemis

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
```

其他 MIT 组件使用同一文本，仅版权行不同；例如：

- anyio：`Copyright (c) 2018 Alex Grönholm`
- FastAPI：`Copyright (c) 2018 Sebastián Ramírez`
- faster-whisper：`Copyright (c) 2023 SYSTRAN`
- jieba：`Copyright (c) 2013 Sun Junyi`（取自上游仓库 `LICENSE`，wheel 未附；见 9.4）
- pydantic-core：`Copyright (c) 2022 Samuel Colvin`
- truststore：`Copyright (c) 2022 Seth Michael Larson`
- six：`Copyright (c) 2010-2024 Benjamin Peterson`
- annotated-types：`Copyright (c) 2022 the contributors`
- annotated-doc：`Copyright (c) 2025 Sebastián Ramírez`
- typing-inspection：`Copyright (c) Pydantic Services Inc. 2025 to present`
- shadowcopy：`Copyright 2023 Charles Machalow`
- pyclipper（包装层）：`Copyright (c) 2015 Gregor Ratajc, Lukas Treyer, Maxime Chalton`

### A.2 BSD-2-Clause（ImageHash 所用文本）

```text
Copyright (c) 2013-2022, Johannes Buchner
All rights reserved.

Redistribution and use in source and binary forms, with or without modification, are permitted provided that the following conditions are met:

    Redistributions of source code must retain the above copyright notice, this list of conditions and the following disclaimer.
    Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following disclaimer in the documentation and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

其他 BSD-2 组件：liblz4（`Copyright (c) 2012-2013, Steeve Morin`）、libavif、OpenJPEG（各自版权行不同）。

### A.3 BSD-3-Clause（Click 所用文本）

```text
Copyright 2014 Pallets

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are
met:

1.  Redistributions of source code must retain the above copyright
    notice, this list of conditions and the following disclaimer.

2.  Redistributions in binary form must reproduce the above copyright
    notice, this list of conditions and the following disclaimer in the
    documentation and/or other materials provided with the distribution.

3.  Neither the name of the copyright holder nor the names of its
    contributors may be used to endorse or promote products derived from
    this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A
PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED
TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR
PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF
LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING
NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

其他 BSD-3 组件（版权行不同）：PyAV、starlette、uvicorn、idna、fsspec、httpcore2、httpx2、Shapely、SciPy、NumPy 的 BSD-3 部分等。

### A.4 Boost Software License 1.0

```text
Boost Software License - Version 1.0 - August 17th, 2003

Permission is hereby granted, free of charge, to any person or organization
obtaining a copy of the software and accompanying documentation covered by
this license (the "Software") to use, reproduce, display, distribute,
execute, and transmit the Software, and to prepare derivative works of the
Software, and to permit third-parties to whom the Software is furnished to
do so, all subject to the following:

The copyright notices in the Software and this entire statement, including
the above license grant, this restriction and the following disclaimer,
must be included in all copies of the Software, in whole or in part, and
all derivative works of the Software, unless such copies or derivative
works are solely in the form of machine-executable object code generated by
a source language processor.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE, TITLE AND NON-INFRINGEMENT. IN NO EVENT
SHALL THE COPYRIGHT HOLDERS OR ANYONE DISTRIBUTING THE SOFTWARE BE LIABLE
FOR ANY DAMAGES OR OTHER LIABILITY, WHETHER IN CONTRACT, TORT OR OTHERWISE,
ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
DEALINGS IN THE SOFTWARE.
```

适用：`pyclipper` 内置的 Clipper 6.4.2（`Copyright : Angus Johnson 2010-2017`）。

### A.5 Unlicense（yt-dlp 所用文本）

```text
This is free and unencumbered software released into the public domain.

Anyone is free to copy, modify, publish, use, compile, sell, or
distribute this software, either in source code form or as a compiled
binary, for any purpose, commercial or non-commercial, and by any
means.

In jurisdictions that recognize copyright laws, the author or authors
of this software dedicate any and all copyright interest in the
software to the public domain. We make this dedication for the benefit
of the public at large and to the detriment of our heirs and
successors. We intend this dedication to be an overt act of
relinquishment in perpetuity of all present and future rights to this
software under copyright law.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.
IN NO EVENT SHALL THE AUTHORS BE LIABLE FOR ANY CLAIM, DAMAGES OR
OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE,
ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR
OTHER DEALINGS IN THE SOFTWARE.

For more information, please refer to <http://unlicense.org/>
```

### A.6 curl license（当前系统 curl 所用文本）

```text
COPYRIGHT AND PERMISSION NOTICE

Copyright (c) 1996 - 2026, Daniel Stenberg, <daniel@haxx.se>, and many
contributors, see the THANKS file.

All rights reserved.

Permission to use, copy, modify, and distribute this software for any purpose
with or without fee is hereby granted, provided that the above copyright
notice and this permission notice appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT OF THIRD PARTY RIGHTS. IN
NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE
OR OTHER DEALINGS IN THE SOFTWARE.

Except as contained in this notice, the name of a copyright holder shall not
be used in advertising or otherwise to promote the sale, use or other dealings
in this Software without prior written authorization of the copyright holder.
```

### A.7 长许可文本的位置

以下许可正文较长，本文不重复粘贴；分发时必须随分发物提供完整文本。

| 许可 | 适用组件（示例） | 规范文本 | 本机可核对位置 |
|---|---|---|---|
| Apache-2.0 | huggingface-hub、hf-xet、tokenizers、flatbuffers、playwright、opentelemetry-api、RapidOCR、sherpa-onnx、OpenCV | <https://www.apache.org/licenses/LICENSE-2.0> | `.venv/Lib/site-packages/hf_xet-1.8.0.dist-info/licenses/LICENSE`；`.venv/Lib/site-packages/packaging-26.4.dist-info/licenses/LICENSE.APACHE`；`cv2/LICENSE-3RD-PARTY.txt`（含 Apache 部分） |
| MPL-2.0 | tqdm（部分文件） | <https://mozilla.org/MPL/2.0/> | `.venv/Lib/site-packages/tqdm-4.70.1.dist-info/licenses/LICENCE` |
| LGPL-3.0 | PySide6 / Qt 运行时（`PySide6`、`PySide6-Essentials`、`shiboken6`、`PySide6-Addons` 的 LGPL 模块） | <https://www.gnu.org/licenses/lgpl-3.0.html> | `packaging/licenses/LGPL-3.0.txt`；`THIRD_PARTY_BUNDLE/licenses/LGPL-3.0.txt` |
| LGPL-2.1 | GEOS（Shapely）、OpenCV 的 FFmpeg、Pillow 的 FriBiDi | <https://www.gnu.org/licenses/old-licenses/lgpl-2.1.html> | `.venv/Lib/site-packages/shapely-2.2.0.dist-info/licenses/LICENSE_GEOS`；`.venv/Lib/site-packages/cv2/LICENSE-3RD-PARTY.txt` |
| GPL-3.0 | Gyan FFmpeg（**随包**） | <https://www.gnu.org/licenses/gpl-3.0.html> | Gyan 安装目录 `LICENSE`；`packaging/vendor_binaries.json` 记录来源 |
| GPL-2.0 | PyAV wheel 内 x264/x265（**随包**） | <https://www.gnu.org/licenses/old-licenses/gpl-2.0.html> | wheel 未附；见上游 x264/x265 |
| PSF-2.0 | Python 3.12、typing-extensions、greenlet 的 PSF 部分 | <https://docs.python.org/3/license.html> | Python 安装目录的 `LICENSE.txt`；greenlet 包内的 `licenses/LICENSE.PSF` |
| MIT-CMU | Pillow | 见 `pillow-13.0.0.dist-info/licenses/LICENSE` | `.venv/Lib/site-packages/pillow-13.0.0.dist-info/licenses/LICENSE` |
| NVIDIA CUDA EULA | nvidia-cublas-cu12、nvidia-cuda-nvrtc-cu12、nvidia-cuda-runtime-cu12（仅 CUDA 变体） | 随包 | 三个 `nvidia_*-cu12-*.dist-info/licenses/License.txt` |
| NVIDIA SDK 协议 | nvidia-cudnn-cu12（仅 CUDA 变体） | 随包 | `.venv/Lib/site-packages/nvidia_cudnn_cu12-9.28.1.4.dist-info/licenses/LICENSE` |
| Intel Simplified Software License | OpenCV 内置 Intel IPP ICV | `cv2/LICENSE-3RD-PARTY.txt` 内 | `.venv/Lib/site-packages/cv2/LICENSE-3RD-PARTY.txt` |
| Node.js MIT + Playwright Apache-2.0 | Playwright wheel 的 `driver/` | 随包 | `.venv/Lib/site-packages/playwright/driver/LICENSE`；`driver/package/LICENSE`；`driver/package/NOTICE`；`driver/package/ThirdPartyNotices.txt` |
| onnxruntime ThirdPartyNotices | onnxruntime、sherpa-onnx-core 内的 `onnxruntime.dll` | 随包 | `.venv/Lib/site-packages/onnxruntime/ThirdPartyNotices.txt` |

---

### 维护提示

- 更新 `requirements.lock.txt` 或重新创建 `.venv` 后，应重新生成第 3、4 节并核对 39/25 的数量（当前 39 个锁定包均已安装，合计 64 个发行包）。
- 升级 PyAV、Pillow、Shapely、NumPy、ctranslate2、sherpa-onnx、RapidOCR 时，应重新核对第 5 节的捆绑库（不同 wheel 构建可能不同）。
- 新增模型或更换模型来源时，应重新核对第 6 节的许可与 revision。
- 任何打包分发前，先按第 8 节逐项打勾，保存本文件与各许可全文的副本，并用真实 URL/commit/tag 生成 `SOURCE_OFFER.md`。
