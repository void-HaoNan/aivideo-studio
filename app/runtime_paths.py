# -*- coding: utf-8 -*-
"""运行路径与进程级基础设施：程序目录、用户数据、缓存模型、单实例锁、日志。

两种运行形态：
- 开发源码模式：PROGRAM_DIR / DATA_DIR 默认都指向仓库根目录，保持现有
  数据、work/、models/ 与测试契约不变；
- PyInstaller 冻结模式：PROGRAM_DIR 取 sys._MEIPASS（只读静态资源），
  DATA_DIR 落在用户可写目录，CACHE_DIR/models 跟随数据目录。

三个根目录都可以用环境变量覆盖（AIVIDEO_DATA_DIR / AIVIDEO_CACHE_DIR /
AIVIDEO_MODELS_DIR），便于绿色版、多实例测试与自定义安装。
"""
import logging
import logging.handlers
import os
import sys

import text_sanitize

APP_NAME = "AIVideoStudio"
ENV_DATA_DIR = "AIVIDEO_DATA_DIR"
ENV_CACHE_DIR = "AIVIDEO_CACHE_DIR"
ENV_MODELS_DIR = "AIVIDEO_MODELS_DIR"

# 冻结后 sys.executable 是 exe 本身，不能再直接执行 .py 脚本；主程序启动时
# 识别这个参数，把脚本名映射回打包进 exe 的内部 worker。
INTERNAL_WORKER_FLAG = "--internal-worker"

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def is_frozen():
    """是否运行在 PyInstaller 冻结包内。"""
    return bool(getattr(sys, "frozen", False))


def _program_dir():
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            return os.path.abspath(meipass)
    return _REPO_ROOT


def _env_path(name):
    value = os.environ.get(name, "").strip()
    if not value:
        return ""
    return os.path.abspath(os.path.expanduser(value))


def _default_data_dir():
    override = _env_path(ENV_DATA_DIR)
    if override:
        return override
    if not is_frozen():
        return _REPO_ROOT
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA", "").strip()
        if not base:
            base = os.path.join(os.path.expanduser("~"), "AppData", "Local")
        return os.path.abspath(os.path.join(base, APP_NAME))
    return os.path.abspath(os.path.join(os.path.expanduser("~"), ".local", "share",
                                        "ai-video-studio"))


def _default_cache_dir(data_dir):
    override = _env_path(ENV_CACHE_DIR)
    if override:
        return override
    return os.path.join(data_dir, "cache") if is_frozen() else _REPO_ROOT


def _default_models_dir(cache_dir):
    return _env_path(ENV_MODELS_DIR) or os.path.join(cache_dir, "models")


def _snapshot():
    program_dir = _program_dir()
    data_dir = _default_data_dir()
    cache_dir = _default_cache_dir(data_dir)
    models_dir = _default_models_dir(cache_dir)
    return program_dir, data_dir, cache_dir, models_dir


PROGRAM_DIR, DATA_DIR, CACHE_DIR, MODELS_DIR = _snapshot()


def refresh():
    """重新按当前环境变量与冻结状态计算四个根目录（测试/启动早期可重入）。

    返回刷新后的路径字典，方便调用方一次性拿到全部位置。
    """
    global PROGRAM_DIR, DATA_DIR, CACHE_DIR, MODELS_DIR
    PROGRAM_DIR, DATA_DIR, CACHE_DIR, MODELS_DIR = _snapshot()
    return paths()


def configure(program_dir=None, data_dir=None, cache_dir=None, models_dir=None):
    """显式覆盖根目录（不改环境变量），未提供的项按当前环境重新计算。

    主要用于单测与绿色版启动参数；常规覆盖请优先使用环境变量。
    """
    global PROGRAM_DIR, DATA_DIR, CACHE_DIR, MODELS_DIR
    PROGRAM_DIR, DATA_DIR, CACHE_DIR, MODELS_DIR = _snapshot()
    if program_dir:
        PROGRAM_DIR = os.path.abspath(program_dir)
    if data_dir:
        DATA_DIR = os.path.abspath(data_dir)
        if not cache_dir:
            CACHE_DIR = os.path.join(DATA_DIR, "cache")
    if cache_dir:
        CACHE_DIR = os.path.abspath(cache_dir)
    if models_dir:
        MODELS_DIR = os.path.abspath(models_dir)
    elif cache_dir or data_dir:
        MODELS_DIR = _default_models_dir(CACHE_DIR)
    return paths()


def paths():
    return {
        "program_dir": PROGRAM_DIR,
        "data_dir": DATA_DIR,
        "cache_dir": CACHE_DIR,
        "models_dir": MODELS_DIR,
        "work_dir": work_dir(),
        "logs_dir": logs_dir(),
    }


def ensure_dirs():
    """创建全部可写目录；只读的 PROGRAM_DIR 不在此列。"""
    for path in (DATA_DIR, CACHE_DIR, MODELS_DIR,
                 os.path.join(DATA_DIR, "data"), work_dir(), logs_dir()):
        os.makedirs(path, exist_ok=True)
    return paths()


def program_path(*parts):
    return os.path.join(PROGRAM_DIR, *parts)


def data_path(*parts):
    return os.path.join(DATA_DIR, *parts)


def cache_path(*parts):
    return os.path.join(CACHE_DIR, *parts)


def models_dir():
    return MODELS_DIR


def work_dir(vid=None):
    base = os.path.join(DATA_DIR, "work")
    return os.path.join(base, vid) if vid else base


def logs_dir():
    return os.path.join(DATA_DIR, "logs")


def terms_path():
    return os.path.join(DATA_DIR, "terms.txt")


def config_path():
    return os.path.join(DATA_DIR, "config.json")


def worker_name(script_path):
    """脚本路径 → 内部 worker 名（去目录、去 .py 后缀）。"""
    name = os.path.basename(os.fspath(script_path))
    if name.lower().endswith(".py"):
        name = name[:-3]
    return name


def worker_command(name, *args):
    """冻结模式下的 worker 调度参数尾部；前缀由启动器（exe）提供。"""
    return [INTERNAL_WORKER_FLAG, name, *[os.fspath(a) for a in args]]


def python_command(script_path, *args):
    """构造“起一个 Python 脚本子进程”的命令。

    开发模式直接用当前解释器执行源码脚本；冻结模式不能再跑 .py，改为
    让 exe 自身以内部 worker 模式重新进入，脚本名映射到打包内的模块。
    """
    if is_frozen():
        return [sys.executable, *worker_command(worker_name(script_path), *args)]
    return [sys.executable, os.fspath(script_path), *[os.fspath(a) for a in args]]


class SingleInstanceLock:
    """基于数据目录锁文件的单实例锁，防止双开并发写 SQLite。

    进程退出（含崩溃）时操作系统自动释放文件锁，因此不需要清理“陈旧锁”。
    锁文件本身保留在磁盘上，不删除，避免删除/创建之间的竞态。
    """

    def __init__(self, path=None):
        self.path = path or data_path(".instance.lock")
        self.acquired = False
        self._handle = None

    def acquire(self):
        if self.acquired:
            return True
        parent = os.path.dirname(os.path.abspath(self.path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        handle = open(self.path, "a+b")
        try:
            if sys.platform == "win32":
                import msvcrt
                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        self.acquired = True
        return True

    def release(self):
        handle, self._handle = self._handle, None
        self.acquired = False
        if handle is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            handle.close()

    def __enter__(self):
        return self.acquire()

    def __exit__(self, exc_type, exc, tb):
        self.release()
        return False


def setup_logging(level=logging.INFO, logger=None):
    """在 DATA_DIR/logs/app.log 配置 5MB x 5 的轮转日志，重复调用不叠加 handler。"""
    root = logger or logging.getLogger()
    target = os.path.abspath(os.path.join(logs_dir(), "app.log"))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    for handler in root.handlers:
        if (isinstance(handler, logging.handlers.RotatingFileHandler)
                and os.path.abspath(getattr(handler, "baseFilename", "")) == target):
            if not any(isinstance(item, text_sanitize.RedactFilter)
                       for item in handler.filters):
                handler.addFilter(text_sanitize.RedactFilter())
            root.setLevel(level)
            return root
    handler = logging.handlers.RotatingFileHandler(
        target, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s [%(name)s] %(message)s"))
    # 上游异常常带 Authorization / api_key：写盘前统一遮蔽。
    handler.addFilter(text_sanitize.RedactFilter())
    root.addHandler(handler)
    root.setLevel(level)
    return root
