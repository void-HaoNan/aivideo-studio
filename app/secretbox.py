# -*- coding: utf-8 -*-
"""API 密钥本地加密存储。

Windows 下使用 DPAPI（CryptProtectData / CryptUnprotectData），密文与当前
用户账户绑定，拷走数据库文件也无法直接解密。macOS 下使用系统 Keychain
（/usr/bin/security），Linux 下使用 secret-tool（Secret Service）。任何平台
在安全后端不可用时都拒绝保存并抛错，绝不退回明文。

存储格式：
  dpapi:v1:<base64(DPAPI blob)>
  keychain:v2:<随机令牌>   （密码 base64 后经 security -i stdin 写入）
  keychain:v1:<随机令牌>   （旧版，读取兼容；密码曾以 argv 明文写入）
  secretservice:v1:<随机令牌>

历史版本还写过 dpapi:<base64>、dpapi:v0:<base64> 与裸 base64；
db.init 会调用 rewrap 把它们重新封装成 dpapi:v1，读不出来的密文保留原值
并要求用户重填，绝不静默清空。
"""
import base64
import ctypes
import logging
import os
import shutil
import subprocess
import sys
import uuid

logger = logging.getLogger("secretbox")

DPAPI_PREFIX = "dpapi:v1:"
# v2 把明文 base64 后经 security -i 的 stdin 写入，密码不出现在 argv；
# v1 是旧版直接用 -w 明文传参写入的令牌，读取时继续兼容。
KEYCHAIN_PREFIX = "keychain:v2:"
LEGACY_KEYCHAIN_PREFIX = "keychain:v1:"
SECRETSERVICE_PREFIX = "secretservice:v1:"
# 旧版 DPAPI 密文没有版本号，或使用 dpapi:v0:；另有历史版本只存了裸 base64。
LEGACY_DPAPI_PREFIXES = ("dpapi:v0:", "dpapi:")
LEGACY_DPAPI_RAW_PREFIX = "AQAAANCMnd8BFdERjHo"

_KEYCHAIN_BIN = "/usr/bin/security"
_SECRET_TOOL = "secret-tool"
_KEYCHAIN_ACCOUNT = "video-asr"
_KEYCHAIN_SERVICE_PREFIX = "video-asr:"
_SUBPROCESS_TIMEOUT = 30

_dll = None
_k32 = None

if sys.platform == "win32":
    try:
        from ctypes import wintypes

        class _DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD),
                        ("pbData", ctypes.POINTER(ctypes.c_byte))]

        _dll = ctypes.WinDLL("crypt32", use_last_error=True)
        _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

        _dll.CryptProtectData.argtypes = [
            ctypes.POINTER(_DATA_BLOB), wintypes.LPCWSTR,
            ctypes.POINTER(_DATA_BLOB), wintypes.LPVOID, wintypes.LPVOID,
            wintypes.DWORD, ctypes.POINTER(_DATA_BLOB)]
        _dll.CryptProtectData.restype = wintypes.BOOL

        _dll.CryptUnprotectData.argtypes = [
            ctypes.POINTER(_DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR),
            ctypes.POINTER(_DATA_BLOB), wintypes.LPVOID, wintypes.LPVOID,
            wintypes.DWORD, ctypes.POINTER(_DATA_BLOB)]
        _dll.CryptUnprotectData.restype = wintypes.BOOL

        _k32.LocalFree.argtypes = [wintypes.HLOCAL]
        _k32.LocalFree.restype = wintypes.HLOCAL
    except Exception:
        _dll = None
        _k32 = None


# ---------------------------------------------------------------- 平台探测
def _platform_backend():
    """当前平台首选的安全存储后端；不支持的平台返回空串。"""
    if sys.platform == "win32":
        return "dpapi"
    if sys.platform == "darwin":
        return "keychain"
    if sys.platform.startswith("linux"):
        return "secretservice"
    return ""


def _keychain_available():
    # macOS 自带 /usr/bin/security；直接按平台即可判定。显式
    # SecretStore("keychain") 在其他平台上也允许通过真实命令路径复用同一实现。
    if sys.platform == "darwin":
        return True
    return os.path.isfile(_KEYCHAIN_BIN) and os.access(_KEYCHAIN_BIN, os.X_OK)


def _secret_tool_available():
    return shutil.which(_SECRET_TOOL) is not None


def _backend_available(backend):
    if backend == "dpapi":
        return _dll is not None
    if backend == "keychain":
        return _keychain_available()
    if backend == "secretservice":
        return _secret_tool_available()
    return False


def available():
    """当前平台是否具备安全存储能力（DPAPI / Keychain / Secret Service）。"""
    return _backend_available(_platform_backend())


# ---------------------------------------------------------------- DPAPI
def _dpapi_ready():
    # Windows 上沿用模块级 available()，便于既有测试通过 patch 关闭 DPAPI；
    # 其他平台上的 dpapi 密文本来也无法解密。
    return available() if sys.platform == "win32" else _dll is not None


def _dpapi_seal(plain):
    raw = plain.encode("utf-8")
    buf = ctypes.create_string_buffer(raw)  # 保活到系统调用结束
    src = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    dst = _DATA_BLOB()
    ok = _dll.CryptProtectData(
        ctypes.byref(src), "video-asr api key", None, None, None, 0,
        ctypes.byref(dst))
    if not ok:
        raise RuntimeError("Windows DPAPI 加密失败，已拒绝保存明文密钥")
    try:
        out = ctypes.string_at(dst.pbData, dst.cbData)
    finally:
        _k32.LocalFree(dst.pbData)
    return DPAPI_PREFIX + base64.b64encode(out).decode("ascii")


def _dpapi_payload(stored):
    """取旧/新 DPAPI 密文里的 base64 载荷；无法识别返回空串。"""
    if not isinstance(stored, str) or not stored:
        return ""
    for prefix in (DPAPI_PREFIX,) + LEGACY_DPAPI_PREFIXES:
        if stored.startswith(prefix):
            return stored[len(prefix):]
    if stored.startswith(LEGACY_DPAPI_RAW_PREFIX):
        return stored
    return ""


def is_legacy_ciphertext(stored):
    """是否为迁移前写入的 DPAPI 密文格式。"""
    if not isinstance(stored, str) or not stored or stored.startswith(DPAPI_PREFIX):
        return False
    return stored.startswith(LEGACY_DPAPI_PREFIXES) or stored.startswith(
        LEGACY_DPAPI_RAW_PREFIX)


def _dpapi_unseal(stored):
    try:
        raw = base64.b64decode(_dpapi_payload(stored))
        buf = ctypes.create_string_buffer(raw)
        src = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
        dst = _DATA_BLOB()
        ok = _dll.CryptUnprotectData(
            ctypes.byref(src), None, None, None, None, 0, ctypes.byref(dst))
        if not ok:
            return ""
        try:
            return ctypes.string_at(dst.pbData, dst.cbData).decode("utf-8")
        finally:
            _k32.LocalFree(dst.pbData)
    except Exception:
        return ""


# ---------------------------------------------------------------- Keychain / Secret Service
def _run_secure(cmd, stdin_text=None):
    """调用系统安全存储命令行；失败统一收敛为 RuntimeError，绝不回退明文。"""
    try:
        return subprocess.run(
            cmd, input=stdin_text, capture_output=True, text=True,
            timeout=_SUBPROCESS_TIMEOUT, check=False)
    except Exception as exc:  # noqa: BLE001 - 任何调用失败都必须拒绝保存
        raise RuntimeError(f"系统安全存储调用失败：{type(exc).__name__}") from exc


def _is_keychain_ciphertext(stored):
    return stored.startswith((KEYCHAIN_PREFIX, LEGACY_KEYCHAIN_PREFIX))


def _keychain_seal(plain):
    if not _keychain_available():
        raise RuntimeError("macOS Keychain 不可用，已拒绝保存明文密钥")
    token = uuid.uuid4().hex
    service = _KEYCHAIN_SERVICE_PREFIX + token
    # security 没有从 stdin 读取原始密码的 add 参数；直接用 -w <明文>
    # 会让密码出现在 argv / ps 输出里。改用 -i 批处理，把 base64 后的
    # 密码放在 stdin 的命令行中（base64 不含空格/引号/换行，可安全分词）。
    encoded = base64.b64encode(plain.encode("utf-8")).decode("ascii")
    command = (f"add-generic-password -U -a {_KEYCHAIN_ACCOUNT} "
               f"-s {service} -w {encoded}\n")
    proc = _run_secure([_KEYCHAIN_BIN, "-i"], stdin_text=command)
    if proc.returncode != 0:
        raise RuntimeError("macOS Keychain 写入失败，已拒绝保存明文密钥")
    return KEYCHAIN_PREFIX + token


def _keychain_unseal(stored):
    if not _keychain_available():
        logger.warning("macOS Keychain 不可用，密文密钥已忽略")
        return ""
    if stored.startswith(KEYCHAIN_PREFIX):
        token = stored[len(KEYCHAIN_PREFIX):].strip()
        encoded = True
    elif stored.startswith(LEGACY_KEYCHAIN_PREFIX):
        token = stored[len(LEGACY_KEYCHAIN_PREFIX):].strip()
        encoded = False
    else:
        return ""
    if not token:
        return ""
    service = _KEYCHAIN_SERVICE_PREFIX + token
    try:
        proc = _run_secure([
            _KEYCHAIN_BIN, "find-generic-password", "-a", _KEYCHAIN_ACCOUNT,
            "-s", service, "-w",
        ])
    except RuntimeError:
        return ""
    if proc.returncode != 0:
        return ""
    value = proc.stdout.rstrip("\n")
    if not encoded:
        return value
    try:
        return base64.b64decode(value.encode("ascii")).decode("utf-8")
    except Exception:
        return ""


def _secretservice_seal(plain):
    if not _secret_tool_available():
        raise RuntimeError("Secret Service（secret-tool）不可用，已拒绝保存明文密钥")
    token = uuid.uuid4().hex
    service = _KEYCHAIN_SERVICE_PREFIX + token
    proc = _run_secure([
        _SECRET_TOOL, "store", "--label", "video-asr api key",
        "service", service, "account", _KEYCHAIN_ACCOUNT,
    ], stdin_text=plain)
    if proc.returncode != 0:
        raise RuntimeError("Secret Service 写入失败，已拒绝保存明文密钥")
    return SECRETSERVICE_PREFIX + token


def _secretservice_unseal(stored):
    if not _secret_tool_available():
        logger.warning("Secret Service（secret-tool）不可用，密文密钥已忽略")
        return ""
    token = stored[len(SECRETSERVICE_PREFIX):].strip()
    if not token:
        return ""
    service = _KEYCHAIN_SERVICE_PREFIX + token
    try:
        proc = _run_secure([
            _SECRET_TOOL, "lookup", "service", service, "account", _KEYCHAIN_ACCOUNT,
        ])
    except RuntimeError:
        return ""
    if proc.returncode != 0:
        return ""
    return proc.stdout.rstrip("\n")


# ---------------------------------------------------------------- 统一入口
def seal(plain: str) -> str:
    """加密明文；安全后端不可用或加密失败时拒绝保存，绝不退回明文。"""
    if not plain:
        return plain
    backend = _platform_backend()
    if not available():
        raise RuntimeError("系统安全存储不可用，已拒绝保存明文密钥")
    if backend == "dpapi":
        return _dpapi_seal(plain)
    if backend == "keychain":
        return _keychain_seal(plain)
    if backend == "secretservice":
        return _secretservice_seal(plain)
    raise RuntimeError("当前平台不支持安全存储，已拒绝保存明文密钥")


def rewrap(stored: str):
    """把旧版 DPAPI 密文重新封装成当前格式。

    返回 (值, 状态)：current=无需处理；rewrapped=已用当前后端重新封装；
    unreadable=当前账户/平台无法解密，调用方必须保留原密文并要求用户重填，
    绝不能当作空密钥静默清空。
    """
    if not isinstance(stored, str) or not stored:
        return stored, "current"
    if not is_legacy_ciphertext(stored):
        return stored, "current"
    if not _dpapi_ready():
        return stored, "unreadable"
    plain = _dpapi_unseal(stored)
    if not plain:
        return stored, "unreadable"
    try:
        return seal(plain), "rewrapped"
    except RuntimeError:
        return stored, "unreadable"


def unseal(stored: str) -> str:
    """解密存储值；非本模块的密文原样返回，损坏的密文返回空串。

    历史脏数据可能把密钥存成非字符串，这里兜底忽略并记 warning，避免
    get_settings 永久 500；warning 不含任何密文内容。
    """
    if not isinstance(stored, str):
        logger.warning("unseal 收到非字符串密文，已忽略")
        return ""
    if not stored:
        return stored
    if stored.startswith(DPAPI_PREFIX) or is_legacy_ciphertext(stored):
        if not _dpapi_ready():
            logger.warning("DPAPI 不可用，密文密钥已忽略")
            return ""
        return _dpapi_unseal(stored)
    if _is_keychain_ciphertext(stored):
        return _keychain_unseal(stored)
    if stored.startswith(SECRETSERVICE_PREFIX):
        return _secretservice_unseal(stored)
    return stored


class SecretStore:
    """跨平台密钥存储抽象。

    默认按平台自动选择后端（Windows DPAPI / macOS Keychain / Linux
    Secret Service）。显式传入 backend 可用于诊断或测试；任何情况下都
    不会把明文写入返回值。
    """

    def __init__(self, backend=None):
        self.backend = backend or _platform_backend()

    def available(self):
        if self.backend == _platform_backend():
            return available()
        return _backend_available(self.backend)

    @property
    def prefix(self):
        return {
            "dpapi": DPAPI_PREFIX,
            "keychain": KEYCHAIN_PREFIX,
            "secretservice": SECRETSERVICE_PREFIX,
        }.get(self.backend, "")

    def seal(self, plain):
        if self.backend == _platform_backend():
            return seal(plain)
        if not plain:
            return plain
        if not _backend_available(self.backend):
            raise RuntimeError("系统安全存储不可用，已拒绝保存明文密钥")
        if self.backend == "keychain":
            return _keychain_seal(plain)
        if self.backend == "secretservice":
            return _secretservice_seal(plain)
        if self.backend == "dpapi":
            return _dpapi_seal(plain)
        raise RuntimeError("当前平台不支持安全存储，已拒绝保存明文密钥")

    def unseal(self, stored):
        if self.backend == _platform_backend():
            return unseal(stored)
        if not isinstance(stored, str) or not stored:
            return stored if isinstance(stored, str) else ""
        if stored.startswith(DPAPI_PREFIX) or is_legacy_ciphertext(stored):
            return _dpapi_unseal(stored) if _backend_available("dpapi") else ""
        if _is_keychain_ciphertext(stored):
            return _keychain_unseal(stored)
        if stored.startswith(SECRETSERVICE_PREFIX):
            return _secretservice_unseal(stored)
        return stored
