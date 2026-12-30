"""Windows DPAPI（CryptProtectData / CryptUnprotectData）当前用户级密钥加解密。

安全纪律：
- 仅依赖 Python 标准库 ctypes，不启动任何外部进程；
- 不使用 CRYPTPROTECT_LOCAL_MACHINE，密钥绑定当前 Windows 用户；
- 非 Windows 平台拒绝本地落盘密钥（明确抛 MODEL_SECRET_STORE_UNSUPPORTED），绝不退化为明文存储；
- 错误详情绝不携带密钥明文或密文原文。
"""
from __future__ import annotations

import base64
import ctypes
import os
from ctypes import wintypes

from app.core.errors import DomainError

CRYPTPROTECT_UI_FORBIDDEN = 0x1
DPAPI_FORMAT_TAG = "windows_current_user_v1"


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.c_void_p)]


def is_dpapi_supported() -> bool:
    return os.name == "nt"


def _protect_func():
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    return crypt32, kernel32


def encrypt_secret(plaintext: str) -> str:
    """加密非空 UTF-8 密钥字符串，返回 base64 密文。"""
    if not plaintext:
        raise DomainError("MODEL_API_KEY_INVALID", "不允许加密空密钥字符串", source="dpapi")
    if not is_dpapi_supported():
        raise DomainError(
            "MODEL_SECRET_STORE_UNSUPPORTED",
            "当前操作系统不支持 Windows DPAPI 本地密钥加密存储，密钥未写入磁盘；可改用环境变量引用",
            source="dpapi",
            details={"platform": os.name},
        )
    crypt32, kernel32 = _protect_func()
    raw = plaintext.encode("utf-8")
    buf_in = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
    blob_in = _DataBlob(cbData=len(raw), pbData=ctypes.cast(buf_in, ctypes.c_void_p))
    blob_out = _DataBlob(cbData=0, pbData=None)
    ok = crypt32.CryptProtectData(
        ctypes.byref(blob_in), "DVDS Model API Key", None, None, None,
        CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out),
    )
    if not ok or not blob_out.pbData or blob_out.cbData == 0:
        raise DomainError("MODEL_SECRET_ENCRYPT_FAILED", "Windows DPAPI 密钥加密失败，未写入任何密钥文件", source="dpapi")
    try:
        enc_bytes = ctypes.string_at(blob_out.pbData, int(blob_out.cbData))
    finally:
        kernel32.LocalFree(blob_out.pbData)
    return base64.b64encode(enc_bytes).decode("ascii")


def decrypt_secret(ciphertext_b64: str) -> str:
    """解密 base64 DPAPI 密文；失败抛脱敏领域错误（不回显密文内容）。"""
    if not is_dpapi_supported():
        raise DomainError("MODEL_SECRET_STORE_UNSUPPORTED", "非 Windows 平台不支持 DPAPI 本地密钥解密", source="dpapi")
    try:
        raw_cipher = base64.b64decode(ciphertext_b64.encode("ascii"), validate=True)
    except Exception as exc:
        raise DomainError("MODEL_SECRET_DECRYPT_FAILED", "密钥密文编码损坏", source="dpapi") from exc
    if not raw_cipher:
        raise DomainError("MODEL_SECRET_DECRYPT_FAILED", "密钥密文为空", source="dpapi")
    crypt32, kernel32 = _protect_func()
    buf_in = (ctypes.c_ubyte * len(raw_cipher)).from_buffer_copy(raw_cipher)
    blob_in = _DataBlob(cbData=len(raw_cipher), pbData=ctypes.cast(buf_in, ctypes.c_void_p))
    blob_out = _DataBlob(cbData=0, pbData=None)
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None,
        CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out),
    )
    if not ok or not blob_out.pbData or blob_out.cbData == 0:
        raise DomainError("MODEL_SECRET_DECRYPT_FAILED", "DPAPI 密钥解密失败（可能由其他系统用户或机器加密）", source="dpapi")
    try:
        plain_bytes = ctypes.string_at(blob_out.pbData, int(blob_out.cbData))
    finally:
        kernel32.LocalFree(blob_out.pbData)
    try:
        return plain_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DomainError("MODEL_SECRET_DECRYPT_FAILED", "解密后的密钥编码异常", source="dpapi") from exc


def redact_secrets(text: str, secrets: list[str]) -> str:
    out = text
    for s in secrets:
        if s and len(s) >= 4:
            out = out.replace(s, "***REDACTED***")
    return out
