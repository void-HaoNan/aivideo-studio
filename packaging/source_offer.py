# -*- coding: utf-8 -*-
"""生成可分发的 SOURCE_OFFER（GPL/LGPL 对应源码获取说明）。

发布者传入**公开发布仓库 URL 与版本号**后运行可执行入口
``packaging/make_source_offer.py``::

    python packaging/make_source_offer.py \
        --repo-url https://github.com/<owner>/<repo> \
        --version 2.0.0 \
        --commit <40 位 commit> \
        --tag v2.0.0

本模块也可直接以 ``python packaging/source_offer.py`` 执行，或由测试导入
``render_offer`` / ``validate_offer_text``。渲染完全离线：不联网、不探测
仓库是否存在，也不推测 commit/tag。
未提供 commit/tag 时写入 ``{{COMMIT}}`` / ``{{TAG}}`` 占位，发布前必须替换；
``collect_notices.py --strict`` 会阻断仍含占位符的 offer。

没有真实仓库 URL 时脚本以退出码 2 失败，且不写任何文件，避免生成
``example.com`` 之类的虚假源码地址。未知代码托管平台必须显式传入
``--source-zip-url`` 与 ``--source-tar-url``，脚本不会拼造归档地址。
"""
import argparse
import datetime
import ipaddress
import os
import re
import sys
from urllib.parse import quote, urlparse

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
SOURCE_OFFER_NAME = "SOURCE_OFFER.md"
DEFAULT_OUTPUT = os.path.join(_HERE, SOURCE_OFFER_NAME)
LICENSE_SUBDIR = "licenses"

COMMIT_PLACEHOLDER = "{{COMMIT}}"
TAG_PLACEHOLDER = "{{TAG}}"
REF_PLACEHOLDER = "{{COMMIT_OR_TAG}}"

# 随包分发时需要一并提供的 copyleft 许可全文。文件名同时用于
# packaging/licenses/ 静态文本与 THIRD_PARTY_BUNDLE/licenses/ 落地文件。
LICENSE_TEXTS = {
    "GPL-3.0": "GPL-3.0-or-later.txt",
    "GPL-2.0": "GPL-2.0.txt",
    "LGPL-2.1": "LGPL-2.1.txt",
    "LGPL-3.0": "LGPL-3.0.txt",
}

# 用于校验文本确实是完整的 GNU 许可，而不是只有标题的空文件/说明。
# 使用“标题 + 版本行”的连续片段判定，避免 GPLv3 正文末尾提到
# “GNU Lesser General Public License” 时被误判成 LGPLv3 全文。
LICENSE_MARKERS = {
    "GPL-3.0": ("gnu general public license version 3, 29 june 2007",
                "end of terms and conditions",
                "how to apply these terms to your new programs"),
    "GPL-2.0": ("gnu general public license version 2, june 1991",
                "end of terms and conditions",
                "how to apply these terms to your new programs"),
    "LGPL-2.1": ("gnu lesser general public license version 2.1, "
                 "february 1999",
                 "end of terms and conditions",
                 "how to apply these terms to your new libraries"),
    "LGPL-3.0": ("gnu lesser general public license version 3, "
                 "29 june 2007",
                 "revised versions of the gnu lesser general public license"),
}

# GPL / LGPL 组件及上游源码入口。这些地址来自组件官方项目，不是本次发布的
# 仓库地址；具体二进制对应的源码由发布者用 commit/tag 固定。
GPL_COMPONENTS = (
    {
        "component": "FFmpeg / ffprobe（Gyan.dev full build）",
        "license": "GPL-3.0-or-later",
        "bundled_as": "ffmpeg.exe / ffprobe.exe（独立程序）",
        "source": "https://ffmpeg.org/download.html",
        "build": "https://www.gyan.dev/ffmpeg/builds/",
        "notes": "随包二进制为 --enable-gpl --enable-version3 构建；"
                 "对应源码与构建脚本由 Gyan.dev 提供，版本与 SHA-256 见 "
                 "vendor_binaries.json。",
    },
    {
        "component": "x264",
        "license": "GPL-2.0-or-later",
        "bundled_as": "av.libs/libx264-*.dll（PyAV wheel）",
        "source": "https://code.videolan.org/videolan/x264",
        "build": "",
        "notes": "PyAV wheel 内的独立编码库；wheel 未附单独许可文本，"
                 "本安装包补入 GPL-2.0 全文。",
    },
    {
        "component": "x265",
        "license": "GPL-2.0-or-later",
        "bundled_as": "av.libs/libx265*.dll（PyAV wheel）",
        "source": "https://bitbucket.org/multicoreware/x265_git",
        "build": "",
        "notes": "PyAV wheel 内的独立编码库；wheel 未附单独许可文本，"
                 "本安装包补入 GPL-2.0 全文。",
    },
)

LGPL_COMPONENTS = (
    {
        "component": "FFmpeg（PyAV wheel 内置核心）",
        "license": "LGPL-3.0-or-later",
        "bundled_as": "av.libs/avcodec-*.dll、avformat-*.dll、avutil-*.dll 等",
        "source": "https://ffmpeg.org/download.html",
        "notes": "动态库形式，接收者可替换 av*.dll；本安装包补入 LGPL-3.0 全文。",
    },
    {
        "component": "FFmpeg（OpenCV wheel 内置）",
        "license": "LGPL-2.1",
        "bundled_as": "cv2/opencv_videoio_ffmpeg*.dll",
        "source": "https://ffmpeg.org/download.html",
        "notes": "动态库形式，接收者可替换该 DLL；本安装包补入 LGPL-2.1 全文。",
    },
    {
        "component": "PySide6 / Qt（Qt for Python）",
        "license": "LGPL-3.0",
        "bundled_as": "PySide6/、shiboken6/ 的 Qt DLL 与 Python 绑定"
                      "（PySide6-Essentials 及 PySide6-Addons 中的 LGPL 模块）",
        "source": "https://download.qt.io/official_releases/QtForPython/",
        "notes": "Qt 官方构建，本安装包为 PySide6 6.8.3；上游源码仓库为 "
                 "https://code.qt.io/cgit/pyside/pyside-setup.git/ 与 "
                 "https://code.qt.io/cgit/qt/。以动态 DLL 形式分发，"
                 "接收者可替换 Qt/PySide6 库文件；PySide6-Addons 中的 "
                 "GPL 模块按本项目 GPL-3.0-or-later 的源码归档提供。",
    },
)

_ARCHIVE_HOSTS = {
    "github.com": "github",
    "www.github.com": "github",
    "gitlab.com": "gitlab",
    "gitee.com": "gitee",
    "www.gitee.com": "gitee",
    "codeberg.org": "codeberg",
}
_BAD_HOSTS = {"localhost", "localhost.localdomain", "0.0.0.0", "::1"}
_BAD_HOST_SUFFIXES = (".local", ".internal", ".invalid", ".example",
                      ".test", "example.com", "example.org", "example.net")
_PLACEHOLDER_RE = re.compile(
    r"\{\{|\}\}|\b(?:todo|tbd|changeme|change-me|your[-_]?(?:org|user|name|repo)|"
    r"owner/repo|placeholder)\b",
    re.IGNORECASE,
)
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


def _public_host(hostname):
    host = (hostname or "").strip().lower()
    if not host or host in _BAD_HOSTS:
        return False
    if any(host == suffix.lstrip(".") or host.endswith(suffix)
           for suffix in _BAD_HOST_SUFFIXES):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return "." in host
    return not (address.is_private or address.is_loopback or
                address.is_link_local or address.is_reserved or
                address.is_multicast or address.is_unspecified)


def _validate_public_url(url, field="URL", allow_query=False):
    value = str(url or "").strip()
    if not value:
        raise ValueError("%s 不能为空" % field)
    if _PLACEHOLDER_RE.search(value):
        raise ValueError("%s 含占位符，不能作为真实地址：%s" % (field, value))
    parsed = urlparse(value)
    if parsed.scheme != "https":
        raise ValueError("%s 必须使用 https：%s" % (field, value))
    if parsed.username or parsed.password:
        raise ValueError("%s 不得包含凭据：%s" % (field, value))
    if parsed.fragment or (parsed.query and not allow_query):
        raise ValueError("%s 不得包含查询串或片段：%s" % (field, value))
    if not _public_host(parsed.hostname):
        raise ValueError("%s 不是公开主机：%s" % (field, value))
    return value if parsed.query else value.rstrip("/")


def validate_repo_url(url):
    """校验公开发布仓库 URL；不联网，只排除明显的本地/示例/占位地址。"""
    value = _validate_public_url(url, "仓库 URL")
    parsed = urlparse(value)
    segments = [part for part in parsed.path.split("/") if part]
    if len(segments) < 2:
        raise ValueError("仓库 URL 必须包含 owner/repo 路径：%s" % value)
    lowered = {part.lower() for part in segments}
    if lowered & {"owner", "repo", "your-org", "your-user"}:
        raise ValueError("仓库 URL 仍含示例占位段：%s" % value)
    return value


def validate_version(version):
    value = str(version or "").strip()
    if not value or not _VERSION_RE.match(value) or _PLACEHOLDER_RE.search(value):
        raise ValueError("版本号不能为空且只能包含字母数字 . _ + -：%r" % version)
    return value


def _validate_ref(value, field):
    if value is None or not str(value).strip():
        return ""
    ref = str(value).strip()
    if not _REF_RE.match(ref) or _PLACEHOLDER_RE.search(ref):
        raise ValueError("%s 不是有效的 git 引用：%r" % (field, value))
    return ref


def _repo_path(repo_url):
    path = urlparse(repo_url).path.strip("/")
    if path.lower().endswith(".git"):
        path = path[:-4]
    return path


def _archive_urls(repo_url, ref, source_zip_url=None, source_tar_url=None):
    """返回 (zip, tar.gz)；未知托管平台必须显式提供两个归档地址。"""
    if source_zip_url or source_tar_url:
        if not (source_zip_url and source_tar_url):
            raise ValueError("必须同时提供 --source-zip-url 与 --source-tar-url")
        return (_validate_public_url(source_zip_url, "源码 zip URL",
                                     allow_query=True),
                _validate_public_url(source_tar_url, "源码 tar.gz URL",
                                     allow_query=True))

    parsed = urlparse(repo_url)
    host = (parsed.hostname or "").lower()
    kind = _ARCHIVE_HOSTS.get(host)
    path = _repo_path(repo_url)
    encoded = quote(ref, safe="")
    if kind == "github":
        if len([part for part in path.split("/") if part]) != 2:
            raise ValueError("GitHub 仓库 URL 必须是 https://github.com/owner/repo")
        return ("https://%s/%s/archive/%s.zip" % (host, path, encoded),
                "https://%s/%s/archive/%s.tar.gz" % (host, path, encoded))
    if kind == "gitee":
        return ("https://%s/%s/repository/archive/%s.zip" % (host, path, encoded),
                "https://%s/%s/repository/archive/%s.tar.gz" % (host, path, encoded))
    if kind == "codeberg":
        return ("https://%s/%s/archive/%s.zip" % (host, path, encoded),
                "https://%s/%s/archive/%s.tar.gz" % (host, path, encoded))
    if kind == "gitlab":
        project = path.rsplit("/", 1)[-1]
        return ("https://%s/%s/-/archive/%s/%s-%s.zip"
                % (host, path, encoded, project, encoded),
                "https://%s/%s/-/archive/%s/%s-%s.tar.gz"
                % (host, path, encoded, project, encoded))
    raise ValueError(
        "未知代码托管平台 %s；请显式提供 --source-zip-url 与 --source-tar-url，"
        "脚本不会拼造归档地址" % host)


def _component_table(components):
    rows = []
    for item in components:
        row = "组件：%s\n许可：%s\n随包形式：%s\n源码入口：%s" % (
            item["component"], item["license"], item["bundled_as"],
            item["source"])
        notes = str(item.get("notes") or "").strip()
        if notes:
            row += "\n说明：%s" % notes
        rows.append(row)
    return "\n\n".join(rows)


def render_offer(repo_url, version, commit=None, tag=None,
                 source_zip_url=None, source_tar_url=None,
                 generated_at=None):
    """渲染 SOURCE_OFFER 文本；缺少真实仓库 URL 时抛 ValueError。"""
    repo = validate_repo_url(repo_url)
    release_version = validate_version(version)
    commit_ref = _validate_ref(commit, "commit")
    tag_ref = _validate_ref(tag, "tag")
    archive_ref = commit_ref or tag_ref or REF_PLACEHOLDER
    zip_url, tar_url = _archive_urls(
        repo, archive_ref, source_zip_url=source_zip_url,
        source_tar_url=source_tar_url)
    commit_text = commit_ref or COMMIT_PLACEHOLDER
    tag_text = tag_ref or TAG_PLACEHOLDER
    generated = generated_at or datetime.datetime.now(
        datetime.timezone.utc).isoformat()

    gpl_table = _component_table(GPL_COMPONENTS)
    lgpl_table = _component_table(LGPL_COMPONENTS)
    return """Source Offer / 对应源码获取说明

Project: 视频信息提取台 (AIVideoStudio)
Version: {version}
Repository: {repo}
Commit: {commit}
Tag: {tag}
Generated at (UTC): {generated}

本文件是 GPL / LGPL 组件的书面源码获取说明。随本安装包分发的
GPL/LGPL 二进制，其 Corresponding Source 可通过下面的项目源码归档与
各组件上游源码入口获得。发布者必须在发布前补齐真实 commit/tag，
并把本文件随安装包一起分发。

Corresponding Source / 项目对应源码

源码 zip（.zip）：{zip_url}
源码 tarball（.tar.gz）：{tar_url}

归档地址中的引用必须是实际发布所用的 commit 或 tag。若本文件仍有
未替换的 Commit/Tag/源码归档引用占位符，则它还不是有效的源码提供方式，
不得对外发布；collect_notices.py --strict 会阻断。

GPL Components / GPL 组件

{gpl_table}

LGPL Components / LGPL 组件

{lgpl_table}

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
2. 执行 git clone {repo}，然后执行 git checkout {commit_or_tag}。
3. 执行 python -m venv .venv，激活后执行
   pip install -r requirements.lock.txt。
4. 准备与 vendor_binaries.json 版本一致的 ffmpeg/ffprobe，并放入 PATH
   或 packaging/vendor/。
5. 运行 python packaging/make_source_offer.py --repo-url {repo}
   --version {version} --commit {commit_or_tag} --tag {tag}
   生成 packaging/SOURCE_OFFER.md。
6. 运行 pyinstaller --noconfirm --clean packaging/ai_video_studio.spec
   生成 dist/AIVideoStudio/。
7. 运行 python packaging/collect_notices.py --dist dist/AIVideoStudio --strict
   生成第三方许可清单并自检。
8. 在 packaging/ 目录运行 iscc installer.iss 生成安装器；安装器会携带
   SOURCE_OFFER.md 与 THIRD_PARTY_BUNDLE/。
""".format(
        version=release_version, repo=repo, commit=commit_text, tag=tag_text,
        generated=generated, zip_url=zip_url, tar_url=tar_url,
        gpl_table=gpl_table, lgpl_table=lgpl_table,
        commit_or_tag=archive_ref)


_REQUIRED_OFFER_MARKERS = (
    "Source Offer",
    "Version:",
    "Repository:",
    "Commit:",
    "Tag:",
    "Corresponding Source",
    "GPL Components",
    "LGPL Components",
    "ffmpeg",
    "libx264",
    "libx265",
    "Build Instructions",
    "requirements.lock.txt",
    "ai_video_studio.spec",
    "collect_notices.py",
    "make_source_offer.py",
    ".zip",
    ".tar.gz",
)
_REPOSITORY_RE = re.compile(r"(?m)^Repository:\s*(\S+)\s*$")


def validate_offer_text(text, require_filled=False):
    """校验 SOURCE_OFFER 内容；返回错误列表（空列表表示通过）。

    ``require_filled=True`` 用于发布前严格检查：仍含 commit/tag 占位符、
    缺少真实仓库 URL 或结构字段时均返回错误。
    """
    body = str(text or "")
    errors = []
    for marker in _REQUIRED_OFFER_MARKERS:
        if marker not in body:
            errors.append("SOURCE_OFFER 缺少字段：%s" % marker)
    match = _REPOSITORY_RE.search(body)
    if not match:
        errors.append("SOURCE_OFFER 缺少 Repository 地址")
    else:
        try:
            validate_repo_url(match.group(1))
        except ValueError as exc:
            errors.append("SOURCE_OFFER 仓库地址无效：%s" % exc)
    if require_filled:
        placeholders = sorted(set(re.findall(r"\{\{[A-Z_]+\}\}", body)))
        if placeholders:
            errors.append("SOURCE_OFFER 仍有未填写的占位符：%s（发布前必须填入"
                          "真实 commit/tag）" % ", ".join(placeholders))
    return errors


def write_offer(path, text, overwrite=True):
    """写入 offer；默认拒绝覆盖，避免误改已填好真实 commit/tag 的发布文件。"""
    target = os.path.abspath(path)
    if os.path.exists(target) and not overwrite:
        raise FileExistsError(target)
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as file:
        file.write(text)
    os.replace(tmp, target)
    return target


def build_parser():
    parser = argparse.ArgumentParser(
        description="生成 GPL/LGPL 对应源码获取说明（SOURCE_OFFER.md，离线）")
    parser.add_argument("--repo-url", help="公开发布仓库 URL（必须真实可用）")
    parser.add_argument("--version", help="发布版本号，例如 2.0.0")
    parser.add_argument("--commit", help="发布所用 commit；不填则写入占位符")
    parser.add_argument("--tag", help="发布标签；不填则写入占位符")
    parser.add_argument("--source-zip-url",
                        help="未知托管平台的源码 zip 地址（与 tar 成对提供）")
    parser.add_argument("--source-tar-url",
                        help="未知托管平台的源码 tar.gz 地址（与 zip 成对提供）")
    parser.add_argument("--output", default=DEFAULT_OUTPUT,
                        help="输出路径（默认 packaging/SOURCE_OFFER.md）")
    parser.add_argument("--force", action="store_true",
                        help="允许覆盖已存在的文件")
    parser.add_argument("--check", metavar="PATH",
                        help="只校验已有 offer（严格模式），不生成")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.check:
        try:
            with open(args.check, encoding="utf-8") as file:
                text = file.read()
        except OSError as exc:
            print("无法读取 SOURCE_OFFER：%s" % exc, file=sys.stderr)
            return 2
        errors = validate_offer_text(text, require_filled=True)
        if errors:
            for error in errors:
                print(error, file=sys.stderr)
            return 2
        print("SOURCE_OFFER 校验通过：%s" % args.check)
        return 0
    if not args.repo_url:
        parser.print_usage(sys.stderr)
        print("生成失败：必须提供真实的 --repo-url；不会生成虚假源码地址",
              file=sys.stderr)
        return 2
    if not args.version:
        parser.print_usage(sys.stderr)
        print("生成失败：必须提供 --version", file=sys.stderr)
        return 2
    try:
        text = render_offer(
            args.repo_url, args.version, commit=args.commit, tag=args.tag,
            source_zip_url=args.source_zip_url,
            source_tar_url=args.source_tar_url)
    except ValueError as exc:
        print("生成失败：%s" % exc, file=sys.stderr)
        return 2
    try:
        target = write_offer(args.output, text, overwrite=args.force)
    except FileExistsError:
        print("目标已存在：%s（如确认覆盖请加 --force）" % args.output,
              file=sys.stderr)
        return 2
    except OSError as exc:
        print("写入失败：%s" % exc, file=sys.stderr)
        return 1
    warnings = validate_offer_text(text, require_filled=True)
    print("已生成：%s" % target)
    if warnings:
        print("注意：仍含占位符或未完成字段，发布前必须补齐：", file=sys.stderr)
        for warning in warnings:
            print("  - %s" % warning, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
