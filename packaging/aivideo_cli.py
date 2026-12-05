# -*- coding: utf-8 -*-
"""视频信息提取台命令行客户端。

用法示例::

    python packaging/aivideo_cli.py status
    python packaging/aivideo_cli.py videos list
    python packaging/aivideo_cli.py videos add "https://example.com/v"
    python packaging/aivideo_cli.py videos watch <vid>
    python packaging/aivideo_cli.py settings set --set ui_theme=dark
    python packaging/aivideo_cli.py api GET /api/videos

服务地址默认从数据目录的 ``runtime.json`` 发现，访问令牌来自
``AIVIDEO_APP_TOKEN`` 或数据目录的 ``app_token`` 文件；两者都不会写入输出。
成功结果输出 ``{"ok": true, "data": ...}``，错误输出到 stderr 并返回非零退出码。
"""
import argparse
import json
import os
import shutil
import sys
import time
from urllib.parse import quote

try:
    import cli_client
except ImportError:
    _HERE = os.path.dirname(os.path.abspath(__file__))
    if _HERE not in sys.path:
        sys.path.insert(0, _HERE)
    import cli_client  # noqa: F811 - 包内加载时补一次同目录搜索

VERSION = "1.0.0"
DEFAULT_TIMEOUT = cli_client.DEFAULT_TIMEOUT
TRANSLATE_POLL_INTERVAL = 2.0
TRANSLATE_WAIT_TIMEOUT = 300.0
EXIT_OK = 0
EXIT_API = 1
EXIT_USAGE = 2
EXIT_DISCOVERY = 3
EXIT_AWAITING_CONFIRM = 4
EXIT_CONFIRMATION = 5
EXIT_INTERRUPTED = 130

_ADD_WARNING = (
    "未提交任务。加 --yes 才会创建并开始处理；完成后默认会自动生成付费总结"
    "（auto_summarize_enabled 默认开启），处理过程也可能调用云端字幕/画面语义接口。")
_UPLOAD_WARNING = (
    "未上传。加 --yes 才会把文件写入本机导入目录；上传本身不会创建任务，"
    "创建任务请使用 videos add --yes（可能触发付费总结）。")


class ConfirmationError(cli_client.CliError):
    exit_code = EXIT_CONFIRMATION


class AwaitingConfirmError(cli_client.CliError):
    exit_code = EXIT_AWAITING_CONFIRM

    def __init__(self, vids, payload=None):
        self.vids = [str(vid) for vid in vids if vid]
        self.payload = payload
        first = self.vids[0] if self.vids else "<id>"
        message = "视频超长，需人工确认后执行 videos continue %s --yes" % first
        if len(self.vids) > 1:
            message += "；待确认任务：" + ", ".join(self.vids)
        super().__init__(message)



class CliArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise cli_client.UsageError(message)


def build_parser():
    parser = CliArgumentParser(
        prog="aivideo-cli",
        description=(
            "视频信息提取台命令行客户端（默认访问本机服务；显式 --base-url "
            "可指向远程，但不向非回环地址发送令牌）"),
        epilog=(
            "安全门：删除/写入/重跑等操作必须加 --yes；真实云端付费调用必须加 "
            "--yes-cost；videos add、videos batch、upload 默认 dry-run，加 --yes "
            "才提交；超长视频等待人工确认时退出码 4，按提示执行 "
            "videos continue <id> --yes；被 Ctrl+C 中断时退出码 130。"))
    _add_common(parser)
    parser.add_argument("--version", action="store_true", help="显示版本并退出")

    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = False

    _leaf(sub, "status", "服务状态：runtime、健康检查与系统信息",
          cmd_status)

    _leaf(sub, "health", "健康检查 GET /healthz", cmd_health)
    _leaf(sub, "info", "系统信息 GET /api/system/info", cmd_info)
    _leaf(sub, "environment", "运行环境体检 GET /api/system/environment",
          cmd_environment)

    stop = _leaf(sub, "stop", "停止整个服务 POST /api/system/shutdown",
                 cmd_stop)
    stop.add_argument("--reason", default="cli",
                      help="停机原因，写入 app_shutdown 事件（默认 cli）")
    _add_yes_flag(stop, help_text=(
        "确认停止整个服务（所有进行中的任务会中断，界面连接断开）；"
        "缺少时退出码 5"))

    install = _leaf(sub, "skill-install",
                    "把内置 aivideo-studio 技能安装到 Agent 技能目录",
                    cmd_skill_install)
    install.add_argument("--dest", metavar="DIR",
                         help="目标目录；默认 ~/.agents/skills/aivideo-studio")
    _add_yes_flag(install, help_text=(
        "确认覆盖目标目录中内容不同的同名技能；缺少时退出码 5"))

    storage = _group(sub, "storage", "存储统计与清理")
    ssub = storage.add_subparsers(dest="storage_command", metavar="ACTION")
    ssub.required = True
    _leaf(ssub, "show", "存储占用 GET /api/system/storage",
          cmd_storage_show)
    cleanup = _leaf(ssub, "cleanup", "清理已完成任务的媒体文件",
                    cmd_storage_cleanup)
    cleanup.add_argument("--no-video", action="store_true", help="保留原视频")
    cleanup.add_argument("--no-frames", action="store_true", help="保留抽帧")
    cleanup.add_argument("--no-audio", action="store_true", help="保留音频")
    _add_yes_flag(cleanup)

    _add_douyin(sub)
    _add_bili(sub)
    _add_system(sub)

    _leaf(sub, "search", "全文搜索 GET /api/search", cmd_search) \
        .add_argument("query", help="搜索关键词")
    sub.choices["search"].add_argument("--vid", help="只搜指定任务")
    sub.choices["search"].add_argument(
        "--src", choices=("asr", "ocr", "visual", "ent", "all"), default="all",
        help="搜索范围（默认 all）")

    _leaf(sub, "parse", "导入预览 POST /api/parse", cmd_parse) \
        .add_argument("source", help="链接、分享文案或本地文件路径")
    _leaf(sub, "playlist", "合集/分 P 预览 POST /api/parse/playlist",
          cmd_playlist).add_argument("source", help="合集链接")
    upload = _leaf(sub, "upload", "上传本地媒体 POST /api/uploads（默认 dry-run）",
                   cmd_upload)
    upload.add_argument("file", help="本地音视频文件")
    upload.add_argument("--filename", help="服务端使用的文件名")
    _add_yes_flag(upload, help_text=(
        "确认真正上传；缺少时走 dry-run（只校验并返回上传计划，退出码 0）"))

    _add_videos(sub)
    _add_settings(sub)
    _add_terms(sub)
    _add_models(sub)
    _add_setup_wizard(sub)

    _leaf(sub, "entity-overview", "实体总览 GET /api/entity-overview",
          cmd_entity_overview)
    events = _leaf(sub, "events", "全局事件流 GET /api/app/events", cmd_events)
    events.add_argument("--max-events", type=int, default=None,
                        help="收到 N 条事件后退出")

    api = _leaf(sub, "api", "直接访问任意接口", cmd_api)
    api.add_argument("method", help="HTTP 方法，如 GET/POST/PUT/DELETE")
    api.add_argument("path", help="接口路径，如 /api/videos")
    api.add_argument("--json", dest="json_body", metavar="JSON",
                     help="请求体 JSON；支持 @文件 或 -（stdin）")
    api.add_argument("--query", action="append", default=[], metavar="K=V",
                     help="查询参数，可重复")
    api.add_argument("--header", action="append", default=[], metavar="K:V",
                     help="额外请求头，可重复")
    api.add_argument("-o", "--output", help="把响应写入文件")

    return parser


def _add_common(parser, suppress=False):
    default = argparse.SUPPRESS if suppress else None
    parser.add_argument("--base-url", default=default, metavar="URL",
                        help="服务地址；默认读取 runtime.json")
    parser.add_argument("--data-dir", default=default, metavar="DIR",
                        help="数据目录；默认按 AIVIDEO_DATA_DIR/运行形态推断")
    parser.add_argument("--timeout", type=float,
                        default=default,
                        metavar="SECONDS",
                        help=("请求超时秒数；videos translate run 用它作为等待"
                              "后台作业的总上限（未显式设置时默认 300 秒，"
                              "0 表示不设上限）"))
    parser.add_argument("--pretty", action="store_true",
                        default=default if suppress else False,
                        help="缩进输出 JSON")
    parser.add_argument("--verbose", action="store_true",
                        default=default if suppress else False,
                        help="把请求方法与状态打印到 stderr（不含令牌）")


def _add_yes_flag(parser, cost=False, help_text=None):
    if cost:
        parser.add_argument(
            "--yes-cost", action="store_true",
            help=help_text or "确认会真实调用云端付费 API 并产生费用；缺少时退出码 5")
    else:
        parser.add_argument(
            "--yes", action="store_true",
            help=help_text or "确认执行破坏性/写入操作；缺少时退出码 5")



def _group(sub, name, help_text):
    return sub.add_parser(name, parents=[_common_parser()], help=help_text,
                          description=help_text)


def _leaf(sub, name, help_text, func):
    parser = sub.add_parser(name, parents=[_common_parser()], help=help_text,
                            description=help_text)
    parser.set_defaults(func=func)
    return parser


_COMMON = None


def _common_parser():
    global _COMMON
    if _COMMON is None:
        _COMMON = CliArgumentParser(add_help=False)
        _add_common(_COMMON, suppress=True)
    return _COMMON


def _add_douyin(sub):
    douyin = _group(
        sub, "douyin",
        "抖音官方 CLI 只读发现（自有作品/收藏）；媒体获取仍走本机 Edge 管线")
    dsub = douyin.add_subparsers(dest="douyin_command", metavar="ACTION")
    dsub.required = True
    _leaf(dsub, "status",
          "官方通道安装/登录状态 GET /api/douyin/official/status",
          cmd_douyin_status)
    _leaf(dsub, "login-begin",
          "扫码登录第一步 POST /api/douyin/official/login/begin"
          "（只读授权，无需 --yes；pending 时把 qr_image_path 原样路径展示给"
          "用户扫码）", cmd_douyin_login_begin)
    _leaf(dsub, "login-complete",
          "扫码登录状态查询 GET /api/douyin/official/login/complete"
          "（串行调用；pending 时按 retry_after_seconds 间隔重试，禁止并发）",
          cmd_douyin_login_complete)
    works = _leaf(
        dsub, "works",
        "官方发现作品 GET /api/douyin/official/works（只读，不创建任务）",
        cmd_douyin_works)
    works.add_argument("--source", choices=("own", "favorites"), default="own",
                       help="作品来源：own=自己的作品（默认），favorites=收藏")
    works.add_argument("--count", type=int, default=10,
                       help="返回条数 1-30（默认 10）")
    works.add_argument("--max-time", type=int, default=None,
                       metavar="CURSOR",
                       help="分页游标：上一页返回的 next_max_time，原样传回；"
                            "own 单位毫秒、favorites 单位微秒")
    logout = _leaf(
        dsub, "logout",
        "退出抖音账号 POST /api/douyin/official/logout（破坏会话，会清除 "
        "douyin-open-cli 本机凭据；需 --yes，之后重新扫码登录）",
        cmd_douyin_logout)
    _add_yes_flag(logout, help_text=(
        "确认退出抖音账号并清除 douyin-open-cli 的本机登录凭据；"
        "缺少时退出码 5"))


def _add_bili(sub):
    bili = _group(
        sub, "bili",
        "B站外部 CLI bit（bili-tools）只读发现（收藏夹/历史/稍后再看/链接解析）；"
        "外部工具需你自行 winget install QwerProg.bili-tools 安装并 "
        "bit auth login 登录；媒体仍走本机下载管线")
    bsub = bili.add_subparsers(dest="bili_command", metavar="ACTION")
    bsub.required = True
    _leaf(bsub, "status",
          "bit 安装/登录状态 GET /api/bili/status"
          "（未安装/未登录也返回 200，按 hint 转告用户）", cmd_bili_status)
    _leaf(bsub, "folders",
          "收藏夹列表 GET /api/bili/folders（只读，不创建任务）",
          cmd_bili_folders)
    fav = _leaf(bsub, "fav",
                "收藏夹内容 GET /api/bili/fav（只读，不创建任务）",
                cmd_bili_fav)
    fav.add_argument("--media-id", required=True, metavar="ID",
                     help="收藏夹 media_id，取自 bili folders")
    fav.add_argument("--page", type=int, default=1,
                     help="页码，从 1 起（默认 1）")
    history = _leaf(bsub, "history",
                    "观看历史 GET /api/bili/history（只读，不创建任务）",
                    cmd_bili_history)
    history.add_argument("--limit", type=int, default=30,
                         help="条数 1-100（默认 30）")
    _leaf(bsub, "later",
          "稍后再看 GET /api/bili/later（只读，不创建任务）", cmd_bili_later)
    resolve = _leaf(bsub, "resolve",
                    "解析视频链接 GET /api/bili/resolve（只读，不创建任务）",
                    cmd_bili_resolve)
    resolve.add_argument("text", help="视频 URL、BV 号或 b23.tv 短链")
    logout = _leaf(
        bsub, "logout",
        "退出 B站账号 POST /api/bili/logout（破坏会话，会清除 bit 本机凭据；"
        "需 --yes；外部工具由用户自行安装，本软件不代登录）",
        cmd_bili_logout)
    _add_yes_flag(logout, help_text=(
        "确认退出 B站账号并清除 bit 的本机登录凭据；缺少时退出码 5"))


def _add_system(sub):
    system = _group(
        sub, "system",
        "系统与外部 CLI 版本检查（只读）；外部 CLI 不由本软件安装或升级")
    ssub = system.add_subparsers(dest="system_command", metavar="ACTION")
    ssub.required = True
    _leaf(ssub, "cli-updates",
          "外部 CLI 版本/兼容性检查 GET /api/system/cli-updates"
          "（只读，读取启动时缓存）", cmd_system_cli_updates)


def _add_videos(sub):
    videos = _group(sub, "videos", "任务管理、事件流、导出与追问")
    vsub = videos.add_subparsers(dest="videos_command", metavar="ACTION")
    vsub.required = True

    _leaf(vsub, "list", "任务列表 GET /api/videos", cmd_videos_list)
    _leaf(vsub, "get", "任务详情 GET /api/videos/{vid}/timeline",
          cmd_videos_get).add_argument("vid")
    _leaf(vsub, "timeline", "同 get", cmd_videos_get).add_argument("vid")

    add = _leaf(vsub, "add", "新建任务 POST /api/videos（默认 dry-run）",
                cmd_videos_add)
    add.add_argument("source", help="链接、分享文案或本地文件路径")
    add.add_argument("--force", action="store_true", help="复用该 source 重建")
    _add_option_flags(add)
    _add_yes_flag(add, help_text=(
        "确认提交并开始处理；缺少时走 dry-run（POST /api/parse 预览，退出码 0）。"
        "注意：完成后默认会自动生成付费总结"
        "（auto_summarize_enabled=True），处理过程也可能调用云端接口"))

    batch = _leaf(vsub, "batch", "批量导入 POST /api/videos/batch（默认 dry-run）",
                  cmd_videos_batch)
    batch.add_argument("urls", nargs="*", help="链接列表")
    batch.add_argument("--file", help="从文件读取链接（每行一条，# 开头忽略）")
    batch.add_argument("--force", action="store_true")
    batch.add_argument("--background", action="store_true", help="后台作业")
    _add_yes_flag(batch, help_text=(
        "确认提交并开始处理；缺少时走 dry-run（逐条 POST /api/parse 预览，"
        "退出码 0）。注意：完成后默认会自动生成"
        "付费总结（auto_summarize_enabled=True）"))
    _leaf(vsub, "batch-status", "批量作业进度 GET /api/batch-imports/{job}",
          cmd_videos_batch_status).add_argument("job_id")

    delete = _leaf(vsub, "delete", "删除任务 DELETE /api/videos/{vid}",
                   cmd_videos_delete)
    delete.add_argument("vid")
    _add_yes_flag(delete, help_text="确认删除任务记录与磁盘产物；缺少时退出码 5")

    continue_cmd = _leaf(
        vsub, "continue", "重试/确认继续 POST /api/videos/{vid}/continue",
        cmd_videos_continue)
    continue_cmd.add_argument("vid")
    _add_yes_flag(continue_cmd, help_text=(
        "确认继续处理（超长视频必须人工确认，绝不自动确认）；缺少时退出码 5"))

    reprocess = _leaf(vsub, "reprocess",
                      "重新处理 POST /api/videos/{vid}/reprocess",
                      cmd_videos_reprocess)
    reprocess.add_argument("vid")
    reprocess.add_argument("--backend", choices=("local", "doubao"))
    _add_option_flags(reprocess)
    _add_yes_flag(reprocess, help_text=(
        "确认清空并重跑该任务结果（可能重新调用云端接口）；缺少时退出码 5"))

    _leaf(vsub, "pause", "暂停 POST /api/videos/{vid}/pause",
          cmd_videos_pause).add_argument("vid")
    _leaf(vsub, "resume", "继续 POST /api/videos/{vid}/resume",
          cmd_videos_resume).add_argument("vid")

    ocr = _leaf(vsub, "ocr", "切换全局画面文字（OCR）开关 POST /api/videos/{vid}/ocr",
                cmd_videos_ocr)
    ocr.add_argument("vid")
    group = ocr.add_mutually_exclusive_group(required=True)
    group.add_argument("--enabled", action="store_true")
    group.add_argument("--disabled", action="store_true")

    watch = _leaf(vsub, "watch", "任务事件流 GET /api/videos/{vid}/events",
                  cmd_videos_watch)
    watch.add_argument("vid")
    watch.add_argument(
        "--since", type=int, default=None,
        help="已收到的最后字幕段 idx；重连时传 idx+1 从下一段开始（服务端 idx>= 含该段）")
    watch.add_argument("--after", type=int, default=None, help="已有事件 seq")
    watch.add_argument("--stream-id", default=None, help="上次的事件流标识")
    watch.add_argument("--max-events", type=int, default=None)

    stream = _leaf(vsub, "stream", "下载原视频 GET /api/videos/{vid}/stream",
                   cmd_videos_stream)
    stream.add_argument("vid")
    stream.add_argument("-o", "--output", required=True)

    cover = _leaf(vsub, "cover", "下载封面 GET /api/videos/{vid}/cover",
                  cmd_videos_cover)
    cover.add_argument("vid")
    cover.add_argument("-o", "--output", required=True)

    _leaf(vsub, "frames", "抽帧列表 GET /api/videos/{vid}/frames",
          cmd_videos_frames).add_argument("vid")
    frame = _leaf(vsub, "frame", "下载单帧 GET /api/videos/{vid}/frames/{name}",
                  cmd_videos_frame)
    frame.add_argument("vid")
    frame.add_argument("name")
    frame.add_argument("-o", "--output", required=True)

    _leaf(vsub, "assets", "图片素材列表 GET /api/videos/{vid}/assets",
          cmd_videos_assets).add_argument("vid")
    asset = _leaf(vsub, "asset",
                  "下载图片素材 GET /api/videos/{vid}/assets/{index}",
                  cmd_videos_asset)
    asset.add_argument("vid")
    asset.add_argument("index", type=int)
    asset.add_argument("-o", "--output", required=True)

    motion = _leaf(vsub, "motion",
                   "下载实况/动图 GET /api/videos/{vid}/assets/{index}/motion",
                   cmd_videos_motion)
    motion.add_argument("vid")
    motion.add_argument("index", type=int)
    motion.add_argument("-o", "--output", required=True)

    export = _leaf(vsub, "export", "导出 Markdown/SRT/VTT/TXT",
                   cmd_videos_export)
    export.add_argument("vid")
    export.add_argument("--format", choices=("md", "srt", "vtt", "txt"),
                        default="md")
    export.add_argument("-o", "--output", help="写入文件；省略则返回文本内容")

    _leaf(vsub, "summary", "读取总结 GET /api/videos/{vid}/summary",
          cmd_videos_summary).add_argument("vid")
    summarize = _leaf(vsub, "summarize",
                      "生成总结 POST /api/videos/{vid}/summarize",
                      cmd_videos_summarize)
    summarize.add_argument("vid")
    summarize.add_argument("--force", action="store_true")
    summarize.add_argument("--template")
    summarize.add_argument("--custom-prompt")
    summarize.add_argument("--stream", action="store_true")
    summarize.add_argument("--max-events", type=int, default=None)
    _add_yes_flag(summarize, cost=True, help_text=(
        "确认真实调用云端大模型生成总结并产生费用；缺少时退出码 5"))

    qa = vsub.add_parser("qa", parents=[_common_parser()], help="视频追问",
                         description="视频追问")
    qsub = qa.add_subparsers(dest="qa_command", metavar="ACTION")
    qsub.required = True
    _leaf(qsub, "list", "追问历史 GET /api/videos/{vid}/qa",
          cmd_qa_list).add_argument("vid")
    ask = _leaf(qsub, "ask", "追问 POST /api/videos/{vid}/qa",
                cmd_qa_ask)
    ask.add_argument("vid")
    ask.add_argument("question")
    ask.add_argument("--stream", action="store_true")
    ask.add_argument("--max-events", type=int, default=None)
    _add_yes_flag(ask, cost=True, help_text=(
        "确认真实调用云端大模型追问并产生费用；缺少时退出码 5"))
    clear = _leaf(qsub, "clear", "清空追问 DELETE /api/videos/{vid}/qa",
                  cmd_qa_clear)
    clear.add_argument("vid")
    _add_yes_flag(clear, help_text="确认删除该任务的追问历史；缺少时退出码 5")

    ask_alias = _leaf(vsub, "ask", "追问（同 qa ask）", cmd_qa_ask)
    ask_alias.add_argument("vid")
    ask_alias.add_argument("question")
    ask_alias.add_argument("--stream", action="store_true")
    ask_alias.add_argument("--max-events", type=int, default=None)
    _add_yes_flag(ask_alias, cost=True, help_text=(
        "确认真实调用云端大模型追问并产生费用；缺少时退出码 5"))

    clear_alias = _leaf(vsub, "clear", "清空追问历史（同 qa clear）",
                        cmd_qa_clear)
    clear_alias.add_argument("vid")
    _add_yes_flag(clear_alias, help_text=(
        "确认删除该任务的追问历史；缺少时退出码 5"))

    translate = vsub.add_parser("translate", parents=[_common_parser()],
                                help="字幕翻译", description="字幕翻译")
    tsub = translate.add_subparsers(dest="translate_command", metavar="ACTION")
    tsub.required = True
    get = _leaf(tsub, "get", "读取译文 GET /api/videos/{vid}/translate",
                cmd_translate_get)
    get.add_argument("vid")
    get.add_argument("--target", default="zh", choices=("zh", "en", "ja", "ko"))
    run = _leaf(tsub, "run", "生成译文 POST /api/videos/{vid}/translate",
                cmd_translate_run)
    run.add_argument("vid")
    run.add_argument("--target", default="zh", choices=("zh", "en", "ja", "ko"))
    run.add_argument("--force", action="store_true")
    _add_yes_flag(run, cost=True, help_text=(
        "确认真实调用云端大模型翻译字幕并产生费用；缺少时退出码 5"))

    links = vsub.add_parser("entity-links", parents=[_common_parser()],
                            help="实体链接", description="实体链接")
    lsub = links.add_subparsers(dest="links_command", metavar="ACTION")
    lsub.required = True
    _leaf(lsub, "get", "读取实体链接 GET /api/videos/{vid}/entity-links",
          cmd_entity_links_get).add_argument("vid")
    refresh = _leaf(
        lsub, "refresh", "触发实体匹配 POST /api/videos/{vid}/entity-links",
        cmd_entity_links_refresh)
    refresh.add_argument("vid")
    _add_yes_flag(refresh, cost=True, help_text=(
        "确认真实发起联网搜索并可能调用云端大模型（产生费用）；缺少时退出码 5"))

    speaker = vsub.add_parser("speaker", parents=[_common_parser()],
                              help="说话人别名", description="说话人别名")
    spsub = speaker.add_subparsers(dest="speaker_command", metavar="ACTION")
    spsub.required = True
    rename = _leaf(spsub, "rename", "重命名说话人",
                   cmd_speaker_rename)
    rename.add_argument("vid")
    rename.add_argument("speaker")
    rename.add_argument("name")
    clear = _leaf(spsub, "clear", "撤销说话人别名", cmd_speaker_clear)
    clear.add_argument("vid")
    clear.add_argument("speaker")
    _add_yes_flag(clear, help_text="确认撤销说话人别名；缺少时退出码 5")


def _add_option_flags(parser):
    for flag, dest, label in (
            ("asr", "asr", "字幕转写"),
            ("ocr", "ocr", "画面文字转写"),
            ("vision", "vision", "画面语义转写"),
            ("diarization", "diarization", "说话人分离")):
        parser.add_argument(
            "--" + flag, action=argparse.BooleanOptionalAction, dest=dest,
            default=None, help="开启/关闭%s" % label)


def _add_settings(sub):
    settings = _group(sub, "settings", "设置、服务商与连通性测试")
    ssub = settings.add_subparsers(dest="settings_command", metavar="ACTION")
    ssub.required = True

    _leaf(ssub, "get", "读取设置 GET /api/settings", cmd_settings_get)
    setter = _leaf(ssub, "set", "保存设置 PUT /api/settings",
                   cmd_settings_set)
    setter.add_argument("--json", dest="values_json", metavar="JSON",
                        help="设置 JSON；支持 @文件 或 -")
    setter.add_argument("--set", action="append", default=[], metavar="K=V",
                        help="单项设置，值按 JSON 解析；可重复")
    setter.add_argument("--set-json", action="append", default=[],
                        metavar="K=JSON", help="单项设置，值必须是 JSON")
    _add_yes_flag(setter, help_text=(
        "确认修改全局设置（含密钥/开关；清除密钥用值 __CLEAR__）；缺少时退出码 5"))
    _leaf(ssub, "providers", "总结服务商 GET /api/providers",
          cmd_settings_providers)
    _leaf(ssub, "search-providers", "检索服务商 GET /api/search-providers",
          cmd_settings_search_providers)
    _leaf(ssub, "templates", "总结模板 GET /api/summary-templates",
          cmd_settings_templates)

    for name, help_text, func in (
            ("test", "测试总结模型 POST /api/settings/test", cmd_settings_test),
            ("test-search", "测试联网检索 POST /api/settings/test-search",
             cmd_settings_test_search),
            ("test-asr", "测试云端字幕 POST /api/settings/test-asr",
             cmd_settings_test_asr),
            ("test-vision", "测试画面语义 POST /api/settings/test-vision",
             cmd_settings_test_vision),
            ("models", "列出模型 POST /api/settings/models",
             cmd_settings_models)):
        leaf = _leaf(ssub, name, help_text, func)
        leaf.add_argument("--json", dest="values_json", metavar="JSON",
                          help="草稿设置 JSON；支持 @文件 或 -")
        if name != "models":
            _add_yes_flag(leaf, cost=True, help_text=(
                "确认真实调用云端付费 API 做连通性测试；缺少时退出码 5"))

    _leaf(ssub, "extension-token", "生成插件配对码 POST /api/settings/extension-token",
          cmd_settings_extension_token)


def _add_terms(sub):
    terms = _group(sub, "terms", "转写热词表")
    tsub = terms.add_subparsers(dest="terms_command", metavar="ACTION")
    tsub.required = True
    _leaf(tsub, "get", "读取热词 GET /api/terms", cmd_terms_get)
    setter = _leaf(tsub, "set", "覆盖热词 PUT /api/terms", cmd_terms_set)
    setter.add_argument("--term", action="append", default=[])
    setter.add_argument("--file", help="从文件读取（每行一条）")
    _add_yes_flag(setter, help_text="确认覆盖热词表；缺少时退出码 5")
    add = _leaf(tsub, "add", "追加热词 POST /api/terms/add", cmd_terms_add)
    add.add_argument("--term", action="append", default=[])
    add.add_argument("--vid", help="同时加入该任务的实体")
    _add_yes_flag(add, help_text="确认追加/覆盖热词表；缺少时退出码 5")


def _add_models(sub):
    models = _group(sub, "models", "本地模型（转写 / 说话人分离）")
    msub = models.add_subparsers(dest="models_command", metavar="ACTION")
    msub.required = True
    _leaf(msub, "status", "模型状态 GET /api/models/diarization",
          cmd_models_status)
    _leaf(msub, "diarization", "同 status", cmd_models_status)
    _leaf(msub, "progress", "下载进度 GET /api/models/diarization/progress",
          cmd_models_progress)
    download = _leaf(msub, "download", "下载模型（必须 --consent 与 --yes）",
                     cmd_models_download)
    download.add_argument("--consent", action="store_true",
                          help="确认已阅读模型许可证")
    _add_yes_flag(download, help_text=(
        "确认下载大模型文件并消耗带宽；缺少时退出码 5"))
    local_download = _leaf(
        msub, "local-download",
        "预下载本地转写模型（约 1.6 GB，必须 --yes）",
        cmd_models_local_download)
    _add_yes_flag(local_download, help_text=(
        "确认下载约 1.6 GB 的本地转写模型并消耗带宽；缺少时退出码 5"))
    _leaf(msub, "local-progress", "本地转写模型下载进度 "
          "GET /api/models/local/progress", cmd_models_local_progress)
    _leaf(msub, "local-cancel", "取消本地转写模型下载 "
          "POST /api/models/local/cancel", cmd_models_local_cancel)


def _add_setup_wizard(sub):
    wizard = _group(sub, "setup-wizard", "首次设置向导")
    wsub = wizard.add_subparsers(dest="wizard_command", metavar="ACTION")
    wsub.required = True
    _leaf(wsub, "status", "读取向导状态 GET /api/system/setup-wizard",
          cmd_wizard_status)
    _leaf(wsub, "accept", "接受隐私与版权声明 POST /api/system/setup-wizard",
          cmd_wizard_accept)
    _leaf(wsub, "reopen", "重新打开向导 POST /api/system/setup-wizard/reopen",
          cmd_wizard_reopen)


class Context:
    def __init__(self, args, env, stdout, stderr):
        self.args = args
        self.env = env
        self.stdout = stdout
        self.stderr = stderr
        self.data_dir = (getattr(args, "data_dir", None)
                         or cli_client.default_data_dir(env=env))
        self.token = cli_client.read_token(env=env, data_dir=self.data_dir)
        self._client = None

    @property
    def pretty(self):
        return bool(getattr(self.args, "pretty", False))

    @property
    def verbose(self):
        return bool(getattr(self.args, "verbose", False))

    @property
    def timeout(self):
        value = getattr(self.args, "timeout", None)
        return DEFAULT_TIMEOUT if value is None else value

    @property
    def translate_wait_timeout(self):
        value = getattr(self.args, "timeout", None)
        return TRANSLATE_WAIT_TIMEOUT if value is None else value

    def redact(self, text):
        text = str(text)
        if self.token:
            text = text.replace(self.token, "***")
        return text

    def redact_obj(self, value):
        if isinstance(value, str):
            return self.redact(value)
        if isinstance(value, dict):
            return {key: self.redact_obj(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.redact_obj(item) for item in value]
        return value

    def client(self):
        if self._client is None:
            base_url = cli_client.discover_base_url(
                getattr(self.args, "base_url", None), env=self.env,
                data_dir=self.data_dir)
            self._client = cli_client.Client(
                base_url, token=self.token, timeout=self.timeout,
                verbose=self.verbose, log=self.stderr)
        return self._client

    def runtime(self):
        if getattr(self.args, "base_url", None) or \
                (self.env.get(cli_client.ENV_BASE_URL) or "").strip():
            return None
        return cli_client.read_runtime(env=self.env, data_dir=self.data_dir)


def _seg(value):
    return quote(str(value), safe="")


def _option_body(args):
    body = {}
    for key in ("asr_enabled", "ocr_enabled", "vision_enabled",
                "diarization_enabled"):
        attr = key[:-len("_enabled")]
        value = getattr(args, attr, None)
        if value is not None:
            body[key] = bool(value)
    return body


def _require_output(args):
    output = getattr(args, "output", None)
    if not output:
        raise cli_client.UsageError("该命令需要 -o/--output 指定输出文件")
    return output


def _stream_events(ctx, events, max_events=None):
    count = 0
    for event in events:
        _write_line(ctx, event, pretty=False)
        count += 1
        if max_events is not None and max_events > 0 and count >= max_events:
            break
    return None


def _require_yes(args, action, reason):
    if getattr(args, "yes", False):
        return
    raise ConfirmationError(
        "%s requires --yes：%s 请确认后重新执行并加 --yes。" % (action, reason))


def _require_yes_cost(args, action, reason):
    if getattr(args, "yes_cost", False):
        return
    raise ConfirmationError(
        "%s requires --yes-cost：%s 请确认费用后重新执行并加 --yes-cost。"
        % (action, reason))


def _payload_status(payload):
    if not isinstance(payload, dict):
        return ""
    for key in ("status", "state"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    if payload.get("awaiting_confirm") is True:
        return "awaiting_confirm"
    video = payload.get("video")
    if isinstance(video, dict):
        return _payload_status(video)
    return ""


def _timeline_status(client, vid):
    try:
        data = client.json(
            "GET", "/api/videos/%s/timeline" % _seg(vid))
    except cli_client.CliError:
        return ""
    return _payload_status(data)


def _raise_if_awaiting(ctx, payload, vid=None):
    if vid is None and isinstance(payload, dict):
        vid = payload.get("id")
    status = _payload_status(payload)
    if status == "awaiting_confirm":
        raise AwaitingConfirmError([vid] if vid else [], payload)
    if vid and status in ("", "pending", "downloading", "processing"):
        if _timeline_status(ctx.client(), vid) == "awaiting_confirm":
            raise AwaitingConfirmError([vid], payload)


def _raise_if_batch_awaiting(ctx, payload):
    if not isinstance(payload, dict):
        return
    items = payload.get("items")
    if not isinstance(items, list):
        return
    awaiting = []
    candidates = []
    for item in items:
        if not isinstance(item, dict):
            continue
        vid = item.get("id")
        if not vid:
            continue
        if _payload_status(item) == "awaiting_confirm":
            if vid not in awaiting:
                awaiting.append(vid)
        else:
            candidates.append(vid)
    if not awaiting and candidates:
        try:
            listing = ctx.client().json("GET", "/api/videos")
        except cli_client.CliError:
            listing = None
        if isinstance(listing, dict):
            statuses = {row.get("id"): row.get("status")
                        for row in listing.get("items") or []
                        if isinstance(row, dict)}
            for vid in candidates:
                if statuses.get(vid) == "awaiting_confirm" and vid not in awaiting:
                    awaiting.append(vid)
    if awaiting:
        raise AwaitingConfirmError(awaiting, payload)



# ------------------------------------------------------------------ 系统
def cmd_status(args, ctx):
    client = ctx.client()
    data = {"url": client.base_url}
    runtime = ctx.runtime()
    if runtime:
        data["runtime"] = {
            key: runtime.get(key) for key in
            ("port", "pid", "version", "mode", "executable")
            if key in runtime}
    data["health"] = client.json("GET", "/healthz")
    try:
        data["info"] = client.json("GET", "/api/system/info")
    except cli_client.CliError as exc:
        data["info"] = None
        data["info_error"] = ctx.redact(str(exc))
    return data


def cmd_health(args, ctx):
    return ctx.client().json("GET", "/healthz")


def cmd_info(args, ctx):
    return ctx.client().json("GET", "/api/system/info")


def cmd_environment(args, ctx):
    return ctx.client().json("GET", "/api/system/environment")


def cmd_douyin_status(args, ctx):
    return ctx.client().json("GET", "/api/douyin/official/status")


def cmd_douyin_login_begin(args, ctx):
    return ctx.client().json("POST", "/api/douyin/official/login/begin")


def cmd_douyin_login_complete(args, ctx):
    return ctx.client().json("GET", "/api/douyin/official/login/complete")


def cmd_douyin_works(args, ctx):
    params = {"source": args.source, "count": args.count}
    if args.max_time is not None:
        params["max_time"] = args.max_time
    return ctx.client().json(
        "GET", "/api/douyin/official/works", params=params)


def cmd_douyin_logout(args, ctx):
    _require_yes(args, "douyin logout",
                 "会清除 douyin-open-cli 的本机登录凭据并终止当前账号会话。")
    return ctx.client().json("POST", "/api/douyin/official/logout")


def cmd_bili_status(args, ctx):
    return ctx.client().json("GET", "/api/bili/status")


def cmd_bili_folders(args, ctx):
    return ctx.client().json("GET", "/api/bili/folders")


def cmd_bili_fav(args, ctx):
    return ctx.client().json(
        "GET", "/api/bili/fav",
        params={"media_id": args.media_id, "page": args.page})


def cmd_bili_history(args, ctx):
    return ctx.client().json("GET", "/api/bili/history",
                             params={"limit": args.limit})


def cmd_bili_later(args, ctx):
    return ctx.client().json("GET", "/api/bili/later")


def cmd_bili_resolve(args, ctx):
    return ctx.client().json("GET", "/api/bili/resolve",
                             params={"text": args.text})


def cmd_bili_logout(args, ctx):
    _require_yes(args, "bili logout",
                 "会清除 bit 保存的本机登录凭据并终止当前账号会话。")
    return ctx.client().json("POST", "/api/bili/logout")


def cmd_system_cli_updates(args, ctx):
    return ctx.client().json("GET", "/api/system/cli-updates")


def cmd_stop(args, ctx):
    _require_yes(args, "stop",
                 "会停止整个本机服务：uvicorn、后台 worker 与子进程都会退出，"
                 "所有进行中的任务会中断，已打开的页面会收到 app_shutdown。")
    return ctx.client().json("POST", "/api/system/shutdown",
                             body={"reason": args.reason or "cli"})


def _skill_source_dir(env):
    for candidate in cli_client.skill_source_dirs(env=env):
        if os.path.isfile(os.path.join(candidate, "SKILL.md")):
            return candidate
    raise cli_client.CliError(
        "未找到内置技能目录：安装目录应包含 "
        "skill\\aivideo-studio\\SKILL.md")


def _tree_files(root):
    files = {}
    for base, _dirs, names in os.walk(root):
        for name in names:
            full = os.path.join(base, name)
            files[os.path.normpath(os.path.relpath(full, root))] = full
    return files


def _tree_matches(source_files, dest):
    existing = _tree_files(dest) if os.path.isdir(dest) else {}
    if set(existing) != set(source_files):
        return False
    for rel, source in source_files.items():
        try:
            with open(source, "rb") as left, open(existing[rel], "rb") as right:
                if left.read() != right.read():
                    return False
        except OSError:
            return False
    return True


def _install_tree(source_files, dest):
    for rel, source in sorted(source_files.items()):
        target = os.path.join(dest, rel)
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copyfile(source, target)
        except OSError as exc:
            raise cli_client.CliError("复制技能文件失败：%s" % exc)
    for rel in sorted(set(_tree_files(dest)) - set(source_files)):
        try:
            os.remove(os.path.join(dest, rel))
        except OSError as exc:
            raise cli_client.CliError("删除旧技能文件失败：%s" % exc)


def cmd_skill_install(args, ctx):
    """把内置 skill 复制到 Agent 技能目录；内容相同则幂等成功。"""
    source = _skill_source_dir(ctx.env)
    files = _tree_files(source)
    if not files:
        raise cli_client.CliError("内置技能目录为空：%s" % source)
    dest = (os.path.abspath(args.dest) if args.dest
            else cli_client.default_skill_dir(env=ctx.env))
    if os.path.exists(dest) and not os.path.isdir(dest):
        raise cli_client.CliError("目标路径不是目录：%s" % dest)
    if _tree_matches(files, dest):
        return {"installed": dest, "files": len(files)}
    if os.path.isdir(dest) and _tree_files(dest) \
            and not getattr(args, "yes", False):
        raise ConfirmationError(
            "skill-install requires --yes：目标目录已存在且内容不同（%s），"
            "确认覆盖后请加 --yes 重新执行。" % dest)
    _install_tree(files, dest)
    return {"installed": dest, "files": len(files)}


def cmd_storage_show(args, ctx):
    return ctx.client().json("GET", "/api/system/storage")


def cmd_storage_cleanup(args, ctx):
    _require_yes(args, "storage cleanup",
                 "会删除已完成任务的原视频/抽帧/音频，文字与总结保留。")
    body = {
        "remove_video": not args.no_video,
        "remove_frames": not args.no_frames,
        "remove_audio": not args.no_audio,
    }
    return ctx.client().json("POST", "/api/system/storage/cleanup", body=body)


# ------------------------------------------------------------------ 搜索/导入
def cmd_search(args, ctx):
    params = {"q": args.query, "src": args.src}
    if args.vid:
        params["vid"] = args.vid
    return ctx.client().json("GET", "/api/search", params=params)


def cmd_parse(args, ctx):
    return ctx.client().json("POST", "/api/parse", body={"url": args.source})


def cmd_playlist(args, ctx):
    return ctx.client().json(
        "POST", "/api/parse/playlist", body={"url": args.source})


def cmd_upload(args, ctx):
    path = os.path.abspath(args.file)
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        raise cli_client.CliError("读取上传文件失败：%s" % exc)
    if not getattr(args, "yes", False):
        return {"dry_run": True, "requires_yes": True,
                "file": path, "filename": args.filename or os.path.basename(path),
                "bytes": size, "warning": _UPLOAD_WARNING}
    return ctx.client().upload("/api/uploads", path,
                               filename=args.filename)


# ------------------------------------------------------------------ 任务
def cmd_videos_list(args, ctx):
    return ctx.client().json("GET", "/api/videos")


def cmd_videos_get(args, ctx):
    return ctx.client().json(
        "GET", "/api/videos/%s/timeline" % _seg(args.vid))


def cmd_videos_add(args, ctx):
    if not getattr(args, "yes", False):
        preview = ctx.client().json(
            "POST", "/api/parse", body={"url": args.source})
        return {"dry_run": True, "requires_yes": True,
                "preview": preview, "warning": _ADD_WARNING}
    body = {"url": args.source}
    if args.force:
        body["force"] = True
    body.update(_option_body(args))
    result = ctx.client().json("POST", "/api/videos", body=body)
    _raise_if_awaiting(ctx, result)
    return result


def _read_url_file(path):
    if path == "-":
        text = sys.stdin.read()
    else:
        try:
            with open(path, encoding="utf-8-sig") as file:
                text = file.read()
        except OSError as exc:
            raise cli_client.CliError("读取链接文件失败：%s" % exc)
    return [line.strip() for line in text.splitlines()
            if line.strip() and not line.strip().startswith("#")]


def cmd_videos_batch(args, ctx):
    urls = [url.strip() for url in args.urls if url.strip()]
    if args.file:
        urls.extend(_read_url_file(args.file))
    if not urls:
        raise cli_client.UsageError(
            "请提供至少一条链接（位置参数或 --file）")
    if not getattr(args, "yes", False):
        client = ctx.client()
        items = []
        for url in urls:
            try:
                preview = client.json("POST", "/api/parse",
                                      body={"url": url})
            except cli_client.ApiError as exc:
                items.append({"url": url, "ok": False,
                              "status": exc.status,
                              "error": ctx.redact(exc.detail)})
            else:
                items.append({"url": url, "ok": True, "preview": preview})
        return {"dry_run": True, "requires_yes": True,
                "count": len(urls), "items": items,
                "warning": _ADD_WARNING}
    body = {"urls": urls}
    if args.force:
        body["force"] = True
    if args.background:
        body["background"] = True
    result = ctx.client().json("POST", "/api/videos/batch", body=body)
    _raise_if_batch_awaiting(ctx, result)
    return result


def cmd_videos_batch_status(args, ctx):
    return ctx.client().json(
        "GET", "/api/batch-imports/%s" % _seg(args.job_id))


def cmd_videos_delete(args, ctx):
    _require_yes(args, "videos delete",
                 "会删除任务记录、字幕/总结与 work/<vid> 磁盘产物。")
    return ctx.client().json("DELETE", "/api/videos/%s" % _seg(args.vid))


def cmd_videos_continue(args, ctx):
    _require_yes(args, "videos continue",
                 "会继续处理该任务；超长视频必须由人工确认，不会自动确认。")
    result = ctx.client().json(
        "POST", "/api/videos/%s/continue" % _seg(args.vid))
    _raise_if_awaiting(ctx, result, args.vid)
    return result


def cmd_videos_reprocess(args, ctx):
    _require_yes(args, "videos reprocess",
                 "会清空并重跑该任务结果，可能重新下载/转写并产生云端费用。")
    body = _option_body(args)
    if args.backend:
        body["backend"] = args.backend
    return ctx.client().json(
        "POST", "/api/videos/%s/reprocess" % _seg(args.vid), body=body)


def cmd_videos_pause(args, ctx):
    return ctx.client().json(
        "POST", "/api/videos/%s/pause" % _seg(args.vid))


def cmd_videos_resume(args, ctx):
    return ctx.client().json(
        "POST", "/api/videos/%s/resume" % _seg(args.vid))


def cmd_videos_ocr(args, ctx):
    return ctx.client().json(
        "POST", "/api/videos/%s/ocr" % _seg(args.vid),
        body={"enabled": bool(args.enabled)})


def cmd_videos_watch(args, ctx):
    params = {}
    if args.since is not None:
        params["since"] = args.since
    if args.after is not None:
        params["after"] = args.after
    if args.stream_id:
        params["stream_id"] = args.stream_id
    events = ctx.client().iter_sse(
        "/api/videos/%s/events" % _seg(args.vid), params=params)
    return _stream_events(ctx, events, args.max_events)


def cmd_videos_stream(args, ctx):
    return ctx.client().download(
        "/api/videos/%s/stream" % _seg(args.vid),
        _require_output(args))


def cmd_videos_cover(args, ctx):
    return ctx.client().download(
        "/api/videos/%s/cover" % _seg(args.vid), _require_output(args))


def cmd_videos_frames(args, ctx):
    return ctx.client().json(
        "GET", "/api/videos/%s/frames" % _seg(args.vid))


def cmd_videos_frame(args, ctx):
    return ctx.client().download(
        "/api/videos/%s/frames/%s" % (_seg(args.vid), _seg(args.name)),
        _require_output(args))


def cmd_videos_assets(args, ctx):
    return ctx.client().json(
        "GET", "/api/videos/%s/assets" % _seg(args.vid))


def cmd_videos_asset(args, ctx):
    return ctx.client().download(
        "/api/videos/%s/assets/%d" % (_seg(args.vid), args.index),
        _require_output(args))


def cmd_videos_motion(args, ctx):
    return ctx.client().download(
        "/api/videos/%s/assets/%d/motion" % (_seg(args.vid), args.index),
        _require_output(args))


def cmd_videos_export(args, ctx):
    status, headers, data = ctx.client().request_bytes(
        "GET", "/api/videos/%s/export" % _seg(args.vid),
        params={"fmt": args.format})
    output = getattr(args, "output", None)
    if output:
        try:
            with open(output, "wb") as file:
                file.write(data)
        except OSError as exc:
            raise cli_client.CliError("写入导出文件失败：%s" % exc)
        return {"format": args.format, "path": os.path.abspath(output),
                "bytes": len(data),
                "content_type": headers.get("content-type", "")}
    return {"format": args.format, "bytes": len(data),
            "content_type": headers.get("content-type", ""),
            "content": data.decode("utf-8", "replace")}


def _summary_params(args):
    params = {}
    if args.force:
        params["force"] = "true"
    if args.template:
        params["template"] = args.template
    if args.custom_prompt is not None:
        params["custom_prompt"] = args.custom_prompt
    return params


def cmd_videos_summary(args, ctx):
    return ctx.client().json(
        "GET", "/api/videos/%s/summary" % _seg(args.vid))


def cmd_videos_summarize(args, ctx):
    _require_yes_cost(args, "videos summarize",
                      "会真实调用云端大模型生成总结并产生费用。")
    path = "/api/videos/%s/summarize" % _seg(args.vid)
    params = _summary_params(args)
    if args.stream:
        events = ctx.client().iter_sse(
            path + "/stream", params=params, method="POST")
        return _stream_events(ctx, events, args.max_events)
    return ctx.client().json("POST", path, params=params)


def cmd_qa_list(args, ctx):
    return ctx.client().json(
        "GET", "/api/videos/%s/qa" % _seg(args.vid))


def cmd_qa_ask(args, ctx):
    _require_yes_cost(args, "videos qa ask",
                      "会真实调用云端大模型回答追问并产生费用。")
    path = "/api/videos/%s/qa" % _seg(args.vid)
    if args.stream:
        events = ctx.client().iter_sse(
            path + "/stream", method="POST", body={"question": args.question})
        return _stream_events(ctx, events, args.max_events)
    return ctx.client().json(
        "POST", path, body={"question": args.question})


def cmd_qa_clear(args, ctx):
    _require_yes(args, "videos qa clear",
                 "会删除该任务的追问历史。")
    return ctx.client().json(
        "DELETE", "/api/videos/%s/qa" % _seg(args.vid))


def cmd_translate_get(args, ctx):
    return ctx.client().json(
        "GET", "/api/videos/%s/translate" % _seg(args.vid),
        params={"target": args.target})


def _monotonic():
    return time.monotonic()


def _sleep(seconds):
    time.sleep(seconds)


def _translation_error(payload):
    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, str) and error.strip():
        return error.strip()
    return ""


def _write_translation_progress(ctx, payload, previous):
    progress = payload.get("progress") if isinstance(payload, dict) else None
    try:
        line = "翻译中 %d/%d 段" % (int(progress.get("done") or 0),
                                  int(progress.get("total") or 0))
    except (AttributeError, TypeError, ValueError):
        line = "翻译中"
    if line != previous:
        ctx.stderr.write(line + "\n")
        ctx.stderr.flush()
    return line


def _translation_result(payload):
    error = _translation_error(payload)
    if error:
        raise cli_client.CliError(error)
    return payload


def _await_translation(ctx, client, args, snapshot):
    """POST 快照仍在翻译时，按固定间隔轮询 GET 直到终态。

    后端是异步作业：POST/GET 立即返回同一份快照，运行中 items 可能只含部分
    译文；终态 translating=false。轮询期间进度写 stderr（人读行），终态
    payload 由调用方写 stdout。总等待上限复用全局 --timeout，未显式设置时
    用 TRANSLATE_WAIT_TIMEOUT。
    """
    if not isinstance(snapshot, dict):
        raise cli_client.CliError("服务返回的翻译快照无效")
    if not snapshot.get("translating"):
        return _translation_result(snapshot)
    wait = ctx.translate_wait_timeout
    deadline = None if not wait or wait <= 0 else _monotonic() + wait
    path = "/api/videos/%s/translate" % _seg(args.vid)
    params = {"target": args.target}
    previous = _write_translation_progress(ctx, snapshot, "")
    while True:
        _sleep(TRANSLATE_POLL_INTERVAL)
        payload = client.json("GET", path, params=params)
        if not isinstance(payload, dict):
            raise cli_client.CliError("服务返回的翻译快照无效")
        previous = _write_translation_progress(ctx, payload, previous)
        if not payload.get("translating"):
            return _translation_result(payload)
        if deadline is not None and _monotonic() >= deadline:
            raise cli_client.CliError(
                "等待译文超时（%g 秒）：翻译作业可能仍在后台运行，"
                "稍后用 videos translate get %s --target %s 查看进度。"
                % (wait, args.vid, args.target))


def cmd_translate_run(args, ctx):
    _require_yes_cost(args, "videos translate run",
                      "会真实调用云端大模型翻译字幕并产生费用。")
    path = "/api/videos/%s/translate" % _seg(args.vid)
    client = ctx.client()
    snapshot = client.json(
        "POST", path, body={"target": args.target, "force": bool(args.force)})
    return _await_translation(ctx, client, args, snapshot)


def cmd_entity_links_get(args, ctx):
    return ctx.client().json(
        "GET", "/api/videos/%s/entity-links" % _seg(args.vid))


def cmd_entity_links_refresh(args, ctx):
    _require_yes_cost(args, "videos entity-links refresh",
                      "会发起联网搜索，并可能调用云端大模型裁决，产生费用。")
    return ctx.client().json(
        "POST", "/api/videos/%s/entity-links" % _seg(args.vid))


def cmd_speaker_rename(args, ctx):
    return ctx.client().json(
        "PUT", "/api/videos/%s/speakers/%s" % (
            _seg(args.vid), _seg(args.speaker)),
        body={"name": args.name})


def cmd_speaker_clear(args, ctx):
    _require_yes(args, "videos speaker clear",
                 "会撤销该说话人的自动/手动别名。")
    return ctx.client().json(
        "DELETE", "/api/videos/%s/speakers/%s" % (
            _seg(args.vid), _seg(args.speaker)))


# ------------------------------------------------------------------ 设置
def _read_json_source(source):
    if source == "-":
        text = sys.stdin.read()
    elif source.startswith("@"):
        try:
            with open(source[1:], encoding="utf-8-sig") as file:
                text = file.read()
        except OSError as exc:
            raise cli_client.CliError("读取 JSON 文件失败：%s" % exc)
    else:
        text = source
    try:
        return json.loads(text)
    except ValueError as exc:
        raise cli_client.UsageError("JSON 无效：%s" % exc)


def _collect_values(args, allow_empty=False):
    values = {}
    source = getattr(args, "values_json", None)
    if source:
        parsed = _read_json_source(source)
        if not isinstance(parsed, dict):
            raise cli_client.UsageError("--json 必须是 JSON 对象")
        values.update(parsed)
    for item in getattr(args, "set", []) or []:
        key, sep, raw = item.partition("=")
        if not sep or not key.strip():
            raise cli_client.UsageError("--set 需要 KEY=VALUE：%s" % item)
        try:
            value = json.loads(raw)
        except ValueError:
            value = raw
        values[key.strip()] = value
    for item in getattr(args, "set_json", []) or []:
        key, sep, raw = item.partition("=")
        if not sep or not key.strip():
            raise cli_client.UsageError("--set-json 需要 KEY=JSON：%s" % item)
        try:
            values[key.strip()] = json.loads(raw)
        except ValueError as exc:
            raise cli_client.UsageError(
                "--set-json 的值不是有效 JSON（%s）：%s" % (key, exc))
    if not values and not allow_empty:
        raise cli_client.UsageError(
            "至少提供一个设置项：--json、--set 或 --set-json")
    return values


def cmd_settings_get(args, ctx):
    return ctx.client().json("GET", "/api/settings")


def cmd_settings_set(args, ctx):
    values = _collect_values(args)
    _require_yes(args, "settings set",
                 "会修改全局设置（含密钥/开关）；清除密钥请把值设为 __CLEAR__。")
    return ctx.client().json(
        "PUT", "/api/settings", body={"values": values})


def cmd_settings_providers(args, ctx):
    return ctx.client().json("GET", "/api/providers")


def cmd_settings_search_providers(args, ctx):
    return ctx.client().json("GET", "/api/search-providers")


def cmd_settings_templates(args, ctx):
    return ctx.client().json("GET", "/api/summary-templates")


def _post_values(args, ctx, path):
    values = _collect_values(args, allow_empty=True)
    return ctx.client().json("POST", path, body={"values": values})


def cmd_settings_test(args, ctx):
    _require_yes_cost(args, "settings test",
                      "会真实调用云端大模型并产生费用。")
    return _post_values(args, ctx, "/api/settings/test")


def cmd_settings_test_search(args, ctx):
    _require_yes_cost(args, "settings test-search",
                      "会真实调用云端搜索 API 并可能产生费用。")
    return _post_values(args, ctx, "/api/settings/test-search")


def cmd_settings_test_asr(args, ctx):
    _require_yes_cost(args, "settings test-asr",
                      "会向云端字幕服务提交探针音频并消耗配额/费用。")
    return _post_values(args, ctx, "/api/settings/test-asr")


def cmd_settings_test_vision(args, ctx):
    _require_yes_cost(args, "settings test-vision",
                      "会真实调用云端画面语义模型并产生费用。")
    return _post_values(args, ctx, "/api/settings/test-vision")


def cmd_settings_models(args, ctx):
    return _post_values(args, ctx, "/api/settings/models")


def cmd_settings_extension_token(args, ctx):
    return ctx.client().json("POST", "/api/settings/extension-token", body={})


# ------------------------------------------------------------------ 热词/模型
def _terms_from_args(args):
    terms = []
    for item in args.term or []:
        terms.extend(line.strip() for line in str(item).splitlines()
                     if line.strip())
    path = getattr(args, "file", None)
    if path:
        terms.extend(_read_url_file(path))
    return terms


def cmd_terms_get(args, ctx):
    return ctx.client().json("GET", "/api/terms")


def cmd_terms_set(args, ctx):
    terms = _terms_from_args(args)
    if not terms:
        raise cli_client.UsageError("请用 --term 或 --file 提供热词")
    _require_yes(args, "terms set", "会覆盖整个热词表。")
    return ctx.client().json("PUT", "/api/terms", body={"terms": terms})


def cmd_terms_add(args, ctx):
    body = {"terms": _terms_from_args(args)}
    if args.vid:
        body["vid"] = args.vid
    if not body["terms"] and not body.get("vid"):
        raise cli_client.UsageError("请用 --term/--file 提供热词，或用 --vid 选择任务")
    _require_yes(args, "terms add", "会追加并可能覆盖热词表。")
    return ctx.client().json("POST", "/api/terms/add", body=body)


def cmd_models_status(args, ctx):
    return ctx.client().json("GET", "/api/models/diarization")


def cmd_models_progress(args, ctx):
    return ctx.client().json("GET", "/api/models/diarization/progress")


def cmd_models_download(args, ctx):
    _require_yes(args, "models download",
                 "会下载大模型文件并消耗带宽与磁盘空间。")
    if not args.consent:
        raise cli_client.UsageError("下载模型前必须加 --consent 确认已阅读模型许可证")
    return ctx.client().json(
        "POST", "/api/models/diarization/download",
        body={"consent_accepted": True})


def cmd_models_local_download(args, ctx):
    _require_yes(args, "models local-download",
                 "会下载约 1.6 GB 的本地转写模型并消耗带宽与磁盘空间。")
    return ctx.client().json("POST", "/api/models/local/download", body={})


def cmd_models_local_progress(args, ctx):
    return ctx.client().json("GET", "/api/models/local/progress")


def cmd_models_local_cancel(args, ctx):
    return ctx.client().json("POST", "/api/models/local/cancel", body={})


def cmd_wizard_status(args, ctx):
    return ctx.client().json("GET", "/api/system/setup-wizard")


def cmd_wizard_accept(args, ctx):
    return ctx.client().json(
        "POST", "/api/system/setup-wizard",
        body={"privacy_accepted": True, "copyright_accepted": True})


def cmd_wizard_reopen(args, ctx):
    return ctx.client().json("POST", "/api/system/setup-wizard/reopen", body={})


def cmd_entity_overview(args, ctx):
    return ctx.client().json("GET", "/api/entity-overview")


def cmd_events(args, ctx):
    events = ctx.client().iter_sse("/api/app/events")
    count = 0
    for event in events:
        _write_line(ctx, event, pretty=False)
        count += 1
        if event.get("event") == "app_shutdown":
            break
        if args.max_events is not None and args.max_events > 0 \
                and count >= args.max_events:
            break
    return None


def cmd_api(args, ctx):
    method = str(args.method or "").upper()
    if not method:
        raise cli_client.UsageError("缺少 HTTP 方法")
    params = {}
    for item in args.query or []:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise cli_client.UsageError("--query 需要 K=V：%s" % item)
        params[key] = value
    headers = {}
    for item in args.header or []:
        key, sep, value = item.partition(":")
        if not sep or not key.strip():
            raise cli_client.UsageError("--header 需要 K:V：%s" % item)
        headers[key.strip()] = value.strip()
    body = _read_json_source(args.json_body) if args.json_body else None
    client = ctx.client()
    if args.output:
        if method == "GET" and body is None:
            return client.download(args.path, args.output, params=params,
                                   headers=headers)
        _status, response_headers, data = client.request_bytes(
            method, args.path, body=body, params=params, headers=headers)
        try:
            with open(args.output, "wb") as file:
                file.write(data)
        except OSError as exc:
            raise cli_client.CliError("写入响应文件失败：%s" % exc)
        return {"path": os.path.abspath(args.output), "bytes": len(data),
                "content_type": response_headers.get("content-type", "")}
    return client.request(method, args.path, body=body, params=params,
                          headers=headers)


# ------------------------------------------------------------------ 输出
def _write_json(stream, payload, pretty=False):
    json.dump(payload, stream, ensure_ascii=False,
              indent=2 if pretty else None)
    stream.write("\n")
    stream.flush()


def _write_line(ctx, payload, pretty=False):
    _write_json(ctx.stdout, ctx.redact_obj(payload), pretty=pretty)


def _ok(ctx, data):
    _write_json(ctx.stdout, {"ok": True, "data": ctx.redact_obj(data)},
                pretty=ctx.pretty)


def _error_payload(ctx, message, exit_code, status=None, body=None):
    payload = {"ok": False, "error": message, "exit_code": exit_code}
    if status is not None:
        payload["status"] = int(status)
    if body is not None:
        payload["body"] = body
    if ctx is not None:
        payload = ctx.redact_obj(payload)
    return payload


def _write_error(stream, payload, pretty=False):
    _write_json(stream, payload, pretty=pretty)


def main(argv=None, env=None, stdout=None, stderr=None):
    env = os.environ if env is None else env
    stdout = stdout if stdout is not None else sys.stdout
    stderr = stderr if stderr is not None else sys.stderr
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except cli_client.UsageError as exc:
        _write_error(stderr, _error_payload(None, str(exc), EXIT_USAGE),
                     pretty=False)
        return EXIT_USAGE
    if getattr(args, "version", False):
        _write_json(stdout, {"ok": True, "data": {
            "name": "aivideo-cli", "version": VERSION}},
            pretty=bool(getattr(args, "pretty", False)))
        return EXIT_OK
    if not getattr(args, "command", None):
        _write_error(stderr, _error_payload(
            None, "缺少命令；使用 --help 查看命令列表", EXIT_USAGE),
            pretty=False)
        return EXIT_USAGE
    ctx = Context(args, env, stdout, stderr)
    try:
        result = args.func(args, ctx)
        if result is not None:
            _ok(ctx, result)
        return EXIT_OK
    except cli_client.ApiError as exc:
        _write_error(stderr, _error_payload(
            ctx, exc.detail, exc.exit_code, status=exc.status,
            body=exc.payload), pretty=ctx.pretty)
        return exc.exit_code
    except AwaitingConfirmError as exc:
        payload = {"ok": False, "error": str(exc),
                   "exit_code": EXIT_AWAITING_CONFIRM,
                   "status": "awaiting_confirm"}
        if exc.vids:
            payload["task_id"] = exc.vids[0]
            payload["task_ids"] = list(exc.vids)
        if exc.payload is not None:
            payload["body"] = exc.payload
        _write_error(stderr, ctx.redact_obj(payload), pretty=ctx.pretty)
        return EXIT_AWAITING_CONFIRM
    except cli_client.UsageError as exc:
        _write_error(stderr, _error_payload(ctx, str(exc), EXIT_USAGE),
                     pretty=ctx.pretty)
        return EXIT_USAGE
    except cli_client.CliError as exc:
        _write_error(stderr, _error_payload(
            ctx, str(exc), exc.exit_code), pretty=ctx.pretty)
        return exc.exit_code
    except BrokenPipeError:
        return EXIT_OK
    except KeyboardInterrupt:
        _write_error(stderr, _error_payload(
            ctx, "已中断", EXIT_INTERRUPTED), pretty=ctx.pretty)
        return EXIT_INTERRUPTED
    except Exception as exc:  # noqa: BLE001 - CLI 必须给 agent 可读错误
        _write_error(stderr, _error_payload(
            ctx, "内部错误：%s: %s" % (type(exc).__name__, exc), EXIT_API),
            pretty=ctx.pretty)
        return EXIT_API


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    sys.exit(main())
