Source Offer / 对应源码获取说明

Project: 视频信息提取台 (AIVideoStudio)
Version: 2.0.8
Repository: https://github.com/void-HaoNan/aivideo-studio
Commit: 1c0fb05ec19dcdc5a18ce7c7b107601eb1392268
Tag: v2.0.8
Generated at (UTC): 2026-12-11T19:18:41.915663+00:00

本文件是 GPL / LGPL 组件的书面源码获取说明。随本安装包分发的
GPL/LGPL 二进制，其 Corresponding Source 可通过下面的项目源码归档与
各组件上游源码入口获得。发布者必须在发布前补齐真实 commit/tag，
并把本文件随安装包一起分发。

Corresponding Source / 项目对应源码

源码 zip（.zip）：https://github.com/void-HaoNan/aivideo-studio/archive/1c0fb05ec19dcdc5a18ce7c7b107601eb1392268.zip
源码 tarball（.tar.gz）：https://github.com/void-HaoNan/aivideo-studio/archive/1c0fb05ec19dcdc5a18ce7c7b107601eb1392268.tar.gz

归档地址中的引用必须是实际发布所用的 commit 或 tag。若本文件仍有
未替换的 Commit/Tag/源码归档引用占位符，则它还不是有效的源码提供方式，
不得对外发布；collect_notices.py --strict 会阻断。

GPL Components / GPL 组件

组件：FFmpeg / ffprobe（Gyan.dev full build）
许可：GPL-3.0-or-later
随包形式：ffmpeg.exe / ffprobe.exe（独立程序）
源码入口：https://ffmpeg.org/download.html
说明：随包二进制为 --enable-gpl --enable-version3 构建；对应源码与构建脚本由 Gyan.dev 提供，版本与 SHA-256 见 vendor_binaries.json。

组件：x264
许可：GPL-2.0-or-later
随包形式：av.libs/libx264-*.dll（PyAV wheel）
源码入口：https://code.videolan.org/videolan/x264
说明：PyAV wheel 内的独立编码库；wheel 未附单独许可文本，本安装包补入 GPL-2.0 全文。

组件：x265
许可：GPL-2.0-or-later
随包形式：av.libs/libx265*.dll（PyAV wheel）
源码入口：https://bitbucket.org/multicoreware/x265_git
说明：PyAV wheel 内的独立编码库；wheel 未附单独许可文本，本安装包补入 GPL-2.0 全文。

LGPL Components / LGPL 组件

组件：FFmpeg（PyAV wheel 内置核心）
许可：LGPL-3.0-or-later
随包形式：av.libs/avcodec-*.dll、avformat-*.dll、avutil-*.dll 等
源码入口：https://ffmpeg.org/download.html
说明：动态库形式，接收者可替换 av*.dll；本安装包补入 LGPL-3.0 全文。

组件：FFmpeg（OpenCV wheel 内置）
许可：LGPL-2.1
随包形式：cv2/opencv_videoio_ffmpeg*.dll
源码入口：https://ffmpeg.org/download.html
说明：动态库形式，接收者可替换该 DLL；本安装包补入 LGPL-2.1 全文。

组件：PySide6 / Qt（Qt for Python）
许可：LGPL-3.0
随包形式：PySide6/、shiboken6/ 的 Qt DLL 与 Python 绑定（PySide6-Essentials 及 PySide6-Addons 中的 LGPL 模块）
源码入口：https://download.qt.io/official_releases/QtForPython/
说明：Qt 官方构建，本安装包为 PySide6 6.8.3；上游源码仓库为 https://code.qt.io/cgit/pyside/pyside-setup.git/ 与 https://code.qt.io/cgit/qt/。以动态 DLL 形式分发，接收者可替换 Qt/PySide6 库文件；PySide6-Addons 中的 GPL 模块按本项目 GPL-3.0-or-later 的源码归档提供。

Source Notes / 源码说明

本安装包没有修改上述第三方组件；如发布者修改了任何 GPL/LGPL 组件，
必须在对应源码归档中提供修改后的完整源码并标注修改。

GPL/LGPL 许可全文随安装包放在 THIRD_PARTY_BUNDLE/licenses/，安装器
同时把本文件复制到 docs/SOURCE_OFFER.md。

组件版本、通用来源类别与 SHA-256 记录在 vendor_binaries.json。
上游项目地址仅用于获取第三方源码；本项目原创代码的源码以 Repository
与上面的 zip/tarball 归档为准。

Build Instructions / 构建说明

1. 安装 Windows 10/11 x64、Python 3.12 与 Inno Setup 6.x。
2. 执行 git clone https://github.com/void-HaoNan/aivideo-studio，然后执行 git checkout 1c0fb05ec19dcdc5a18ce7c7b107601eb1392268。
3. 执行 python -m venv .venv，激活后执行
   pip install -r requirements.lock.txt。
4. 准备与 vendor_binaries.json 版本一致的 ffmpeg/ffprobe，并放入 PATH
   或 packaging/vendor/。
5. 运行 python packaging/make_source_offer.py --repo-url https://github.com/void-HaoNan/aivideo-studio
   --version 2.0.8 --commit 1c0fb05ec19dcdc5a18ce7c7b107601eb1392268 --tag v2.0.8
   生成 packaging/SOURCE_OFFER.md。
6. 运行 pyinstaller --noconfirm --clean packaging/ai_video_studio.spec
   生成 dist/AIVideoStudio/。
7. 运行 python packaging/collect_notices.py --dist dist/AIVideoStudio --strict
   生成第三方许可清单并自检。
8. 在 packaging/ 目录运行 iscc installer.iss 生成安装器；安装器会携带
   SOURCE_OFFER.md 与 THIRD_PARTY_BUNDLE/。
