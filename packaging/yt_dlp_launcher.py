# -*- coding: utf-8 -*-
"""随包 yt-dlp 控制台入口：由主 spec 用当前虚拟环境的 yt_dlp 包构建。"""
import sys

from yt_dlp import main


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]) or 0)
