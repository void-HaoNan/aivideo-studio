# -*- coding: utf-8 -*-
"""SOURCE_OFFER 生成命令入口。

用法::

    python packaging/make_source_offer.py \
        --repo-url https://github.com/<owner>/<repo> \
        --version 2.0.0 --commit <40 位 commit> --tag v2.0.0

具体校验与渲染逻辑在 ``packaging/source_offer.py``；本文件只保留可执行入口。
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import source_offer

if __name__ == "__main__":
    sys.exit(source_offer.main())
