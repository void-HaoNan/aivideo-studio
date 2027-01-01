# -*- coding: utf-8 -*-
"""本机文件导入的安全落盘。

浏览器无法提供拖入文件的真实路径，因此 POST 上传的字节流需要先落到本机：
``DATA_DIR/imports/<uuid>/<safe-name>``。目录 UUID 隔离同名文件，文件名只保留
白名单内的音视频扩展名并去掉路径分隔符/控制字符；先写同目录临时文件，校验通过
后再 ``os.replace`` 原子发布，任何异常都会删除临时文件与本次创建的目录。

不依赖 python-multipart：调用方可以直接把请求体流或 ``UploadFile.file`` 交给
``save_upload(stream, filename)``；如果拿到的是 ``request.stream()`` 这类异步
可迭代对象，使用 ``save_upload_async(stream, filename)``。
"""
import errno
import os
import re
import shutil
import threading
import time
import unicodedata
import uuid

import runtime_paths

VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".ts", ".m2ts", ".mts",
    ".wmv", ".m4v", ".3gp", ".mpg", ".mpeg", ".vob", ".rmvb", ".rm",
}
AUDIO_EXTENSIONS = {
    ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".amr",
    ".mka", ".ac3", ".wv",
}
IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp",
}
MEDIA_EXTENSIONS = VIDEO_EXTENSIONS | AUDIO_EXTENSIONS | IMAGE_EXTENSIONS

IMPORTS_DIRNAME = "imports"
MAX_UPLOAD_BYTES = 8 * 1024 ** 3
DISK_RESERVE_BYTES = 512 * 1024 ** 2
CHUNK_SIZE = 1024 * 1024
MAX_NAME_CHARS = 120
DEFAULT_RATE_MAX_EVENTS = 60
DEFAULT_RATE_WINDOW_SECONDS = 60

# 临时文件必须留在磁盘上，但写到一半才失败同样要清理；这个错误码单独映射成
# “磁盘不足”，让 HTTP 层返回 507 而不是笼统的 500。
_ENOSPC = getattr(errno, "ENOSPC", 28)

_INVALID_NAME_CHARS = re.compile(r'[\x00-\x1f<>:"/\\|?*]')
_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *("COM%d" % i for i in range(1, 10)),
    *("LPT%d" % i for i in range(1, 10)),
}


class UploadError(ValueError):
    """上传被拒绝：文件名、大小或流读取不符合契约。"""


class UnsupportedMediaType(UploadError):
    """扩展名不在音视频白名单内。"""


class UploadTooLarge(UploadError):
    """流字节数超过大小上限。"""


class UploadStorageFull(UploadError):
    """导入目录所在磁盘空间不足（含写入途中 ENOSPC）。"""


class UploadRateLimited(UploadError):
    """同一时间窗内上传次数过多；``retry_after`` 为建议等待秒数。"""

    def __init__(self, message, retry_after=0.0):
        super().__init__(message)
        self.retry_after = max(0.0, float(retry_after or 0.0))


def imports_root():
    """所有本机导入文件的根目录（跟随 runtime_paths.DATA_DIR）。"""
    return os.path.join(runtime_paths.DATA_DIR, IMPORTS_DIRNAME)


def is_media_filename(filename):
    try:
        return os.path.splitext(os.fspath(filename))[1].lower() in MEDIA_EXTENSIONS
    except (TypeError, ValueError):
        return False


def safe_filename(filename):
    """只保留安全 basename 与白名单扩展名；不安全/不支持时抛 UploadError。"""
    try:
        raw = os.fspath(filename)
    except TypeError:
        raise UnsupportedMediaType("缺少文件名")
    if not isinstance(raw, str):
        raise UnsupportedMediaType("文件名必须是文本")
    name = unicodedata.normalize("NFC", raw.replace("\\", "/").split("/")[-1])
    name = _INVALID_NAME_CHARS.sub("_", name).strip().strip(".")
    if not name:
        raise UnsupportedMediaType("缺少文件名")
    stem, ext = os.path.splitext(name)
    if ext.lower() not in MEDIA_EXTENSIONS:
        raise UnsupportedMediaType(f"不支持的文件类型：{ext or name}")
    stem = stem.strip().strip(".")[:MAX_NAME_CHARS].rstrip(" .") or "upload"
    if stem.upper() in _RESERVED_NAMES:
        stem = "_" + stem
    return stem + ext


def _chunk_bytes(chunk):
    if isinstance(chunk, str):
        raise UploadError("上传流必须是二进制数据")
    if isinstance(chunk, (bytes, bytearray, memoryview)):
        return bytes(chunk)
    raise UploadError("上传流返回了无法识别的内容")


def _iter_chunks(stream):
    if hasattr(stream, "read"):
        while True:
            chunk = stream.read(CHUNK_SIZE)
            if chunk is None:
                raise UploadError("上传流读取失败")
            if not chunk:
                return
            yield _chunk_bytes(chunk)
    try:
        iterator = iter(stream)
    except TypeError:
        raise UploadError("上传流不可读")
    for chunk in iterator:
        if chunk is None:
            raise UploadError("上传流读取失败")
        if not chunk:
            continue
        yield _chunk_bytes(chunk)


async def _iter_async_chunks(stream):
    if hasattr(stream, "read"):
        while True:
            chunk = stream.read(CHUNK_SIZE)
            if hasattr(chunk, "__await__"):
                chunk = await chunk
            if chunk is None:
                raise UploadError("上传流读取失败")
            if not chunk:
                return
            yield _chunk_bytes(chunk)
        return
    try:
        iterator = stream.__aiter__()
    except AttributeError:
        raise UploadError("上传流不可读")
    async for chunk in iterator:
        if chunk is None:
            raise UploadError("上传流读取失败")
        if not chunk:
            continue
        yield _chunk_bytes(chunk)


def _prepare(filename):
    """创建本次导入的 uuid 目录，返回 (safe_name, import_dir, final, temp)。"""
    name = safe_filename(filename)
    root = imports_root()
    os.makedirs(root, exist_ok=True)
    for _attempt in range(5):
        import_dir = os.path.join(root, uuid.uuid4().hex)
        try:
            os.makedirs(import_dir, exist_ok=False)
            break
        except FileExistsError:
            continue
    else:
        raise UploadError("无法创建导入目录")
    return (name, import_dir,
            os.path.join(import_dir, name),
            os.path.join(import_dir, ".upload-" + uuid.uuid4().hex + ".part"))


def _publish(temp_path, final_path):
    os.replace(temp_path, final_path)
    return os.path.abspath(final_path)


def _cleanup(import_dir, temp_path):
    try:
        os.remove(temp_path)
    except OSError:
        pass
    shutil.rmtree(import_dir, ignore_errors=True)


def _limit(max_bytes):
    try:
        value = int(max_bytes)
    except (TypeError, ValueError):
        raise UploadError("上传大小上限无效")
    if value <= 0:
        raise UploadError("上传大小上限必须大于 0")
    return value


def parse_content_length(value):
    """解析 Content-Length；缺省返回 None，非法（负数/小数/非数字）抛 UploadError。

    调用方在读取请求体之前用它做一次上限判断，避免把超大请求先收完再拒绝。
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if not text.isdigit():
        raise UploadError("Content-Length 无效")
    return int(text)


def check_upload_size(content_length, max_bytes=MAX_UPLOAD_BYTES):
    """按声明的 Content-Length 提前拒绝超大上传；None 表示分块传输。"""
    limit = _limit(max_bytes)
    if content_length is None:
        return None
    if content_length > limit:
        raise UploadTooLarge(
            f"文件超过上传上限（{limit // (1024 * 1024)}MB）")
    return content_length


def ensure_disk_space(path, needed_bytes=0, reserve_bytes=DISK_RESERVE_BYTES):
    """确认导入目录所在磁盘在预留空间之外还能容纳 ``needed_bytes``。

    预留空间用于数据库、日志、封面与临时文件，避免上传把整块磁盘写满。
    """
    try:
        needed = max(0, int(needed_bytes or 0))
        reserve = max(0, int(reserve_bytes or 0))
    except (TypeError, ValueError):
        raise UploadError("磁盘空间参数无效")
    root = os.path.abspath(path)
    try:
        os.makedirs(root, exist_ok=True)
    except OSError:
        raise UploadError("无法创建导入目录")
    try:
        free = shutil.disk_usage(root).free
    except OSError:
        raise UploadError("无法读取磁盘剩余空间")
    if free < needed + reserve:
        raise UploadStorageFull(
            f"磁盘剩余空间不足：需要约 {(needed + reserve) // (1024 * 1024)}MB，"
            f"当前仅剩 {free // (1024 * 1024)}MB")


class UploadRateLimiter:
    """进程内滑动窗口限流：默认每分钟 60 次，超出返回建议等待秒数。"""

    def __init__(self, max_events=DEFAULT_RATE_MAX_EVENTS,
                 window_seconds=DEFAULT_RATE_WINDOW_SECONDS, clock=None):
        self.max_events = max(1, int(max_events))
        self.window_seconds = max(0.1, float(window_seconds))
        self._clock = clock or time.monotonic
        self._events = []
        self._lock = threading.Lock()

    def _prune(self, now):
        cutoff = now - self.window_seconds
        while self._events and self._events[0] <= cutoff:
            self._events.pop(0)

    def acquire(self):
        """记录一次上传尝试；超过窗口上限时抛 ``UploadRateLimited``。"""
        now = self._clock()
        with self._lock:
            self._prune(now)
            if len(self._events) >= self.max_events:
                retry_after = self.window_seconds - (now - self._events[0])
                raise UploadRateLimited(
                    "上传过于频繁，请稍后再试", retry_after=max(0.1, retry_after))
            self._events.append(now)


def save_upload(stream, filename, max_bytes=None):
    """把同步二进制流安全落到 DATA_DIR/imports 并返回绝对路径。

    ``stream`` 需提供 ``read(size)``，或本身就是字节块可迭代对象。超过
    ``max_bytes``（默认 ``MAX_UPLOAD_BYTES``）、空文件、非音视频扩展名都会抛
    ``UploadError``，且不会留下临时文件或半成品目录。
    """
    limit = _limit(MAX_UPLOAD_BYTES if max_bytes is None else max_bytes)
    _name, import_dir, final_path, temp_path = _prepare(filename)
    written = 0
    try:
        with open(temp_path, "wb") as file:
            for chunk in _iter_chunks(stream):
                written += len(chunk)
                if written > limit:
                    raise UploadTooLarge(
                        f"文件超过上传上限（{limit // (1024 * 1024)}MB）")
                file.write(chunk)
            if written == 0:
                raise UploadError("上传内容为空")
            file.flush()
            os.fsync(file.fileno())
        return _publish(temp_path, final_path)
    except BaseException as exc:
        _cleanup(import_dir, temp_path)
        if _is_disk_full(exc):
            raise UploadStorageFull("磁盘空间不足，上传已取消") from exc
        raise


def _is_disk_full(exc):
    return isinstance(exc, OSError) and getattr(exc, "errno", None) == _ENOSPC


async def save_upload_async(stream, filename, max_bytes=None):
    """``save_upload`` 的异步版本，用于 ``request.stream()`` 这类异步迭代器。"""
    limit = _limit(MAX_UPLOAD_BYTES if max_bytes is None else max_bytes)
    _name, import_dir, final_path, temp_path = _prepare(filename)
    written = 0
    try:
        with open(temp_path, "wb") as file:
            async for chunk in _iter_async_chunks(stream):
                written += len(chunk)
                if written > limit:
                    raise UploadTooLarge(
                        f"文件超过上传上限（{limit // (1024 * 1024)}MB）")
                file.write(chunk)
            if written == 0:
                raise UploadError("上传内容为空")
            file.flush()
            os.fsync(file.fileno())
        return _publish(temp_path, final_path)
    except BaseException as exc:
        _cleanup(import_dir, temp_path)
        if _is_disk_full(exc):
            raise UploadStorageFull("磁盘空间不足，上传已取消") from exc
        raise
