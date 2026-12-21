"""本地敏感信息加密（Fernet / AES-128-CBC + HMAC）。

密钥文件仅保存在本机 data/secret.key，不上传、不写日志。
若 cryptography 未安装，则降级为本地混淆并明确标记（保证程序仍可启动）。
"""
from __future__ import annotations

import base64
import hashlib
import os

from .config import KEY_PATH

_PREFIX_FERNET = "enc:v1:"
_PREFIX_FALLBACK = "enc:v0:"

try:
    from cryptography.fernet import Fernet, InvalidToken  # type: ignore

    _HAS_CRYPTO = True
except Exception:  # pragma: no cover
    _HAS_CRYPTO = False


def _load_key() -> bytes:
    if KEY_PATH.exists():
        return KEY_PATH.read_bytes().strip()
    key = Fernet.generate_key() if _HAS_CRYPTO else base64.urlsafe_b64encode(os.urandom(32))
    KEY_PATH.write_bytes(key)
    try:
        os.chmod(KEY_PATH, 0o600)
    except Exception:
        pass
    return key


def _xor(data: bytes, key: bytes) -> bytes:
    stream = hashlib.sha256(key).digest()
    out = bytearray()
    for i, b in enumerate(data):
        out.append(b ^ stream[i % len(stream)])
    return bytes(out)


def encrypt(plain: str) -> str:
    if not plain:
        return ""
    key = _load_key()
    if _HAS_CRYPTO:
        return _PREFIX_FERNET + Fernet(key).encrypt(plain.encode("utf-8")).decode("ascii")
    raw = base64.urlsafe_b64encode(_xor(plain.encode("utf-8"), key)).decode("ascii")
    return _PREFIX_FALLBACK + raw


def decrypt(token: str) -> str:
    if not token:
        return ""
    key = _load_key()
    if token.startswith(_PREFIX_FERNET):
        if not _HAS_CRYPTO:
            return ""
        try:
            return Fernet(key).decrypt(token[len(_PREFIX_FERNET):].encode("ascii")).decode("utf-8")
        except (InvalidToken, Exception):
            return ""
    if token.startswith(_PREFIX_FALLBACK):
        try:
            raw = base64.urlsafe_b64decode(token[len(_PREFIX_FALLBACK):].encode("ascii"))
            return _xor(raw, key).decode("utf-8")
        except Exception:
            return ""
    # 兼容历史明文
    return token


def mask(secret: str, keep: int = 4) -> str:
    if not secret:
        return ""
    if len(secret) <= keep * 2:
        return "*" * len(secret)
    return secret[:keep] + "*" * (len(secret) - keep * 2) + secret[-keep:]
