"""密码哈希、访问令牌与第三方凭证的认证加密。

凭证使用 AES-GCM（带版本、随机 nonce 与认证标签），不再使用可预测的重复异或流。
主密钥来自 DXA_SECRET_KEY / data/secret.key；轮换时可用
DXA_CREDENTIAL_PREVIOUS_KEYS 提供旧主密钥，历史密文仍能解密，重新保存即升级。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from functools import lru_cache
from typing import Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .config import (
    ACCESS_TOKEN_TTL,
    CREDENTIAL_PREVIOUS_KEYS,
    SECRET_KEY,
)

CREDENTIAL_VERSION = "v1"


class CredentialError(RuntimeError):
    """凭证解密失败：密钥错误、密文损坏或版本不支持。"""


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return f"pbkdf2_sha256$120000${_b64e(salt)}${_b64e(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, rounds, salt, digest = stored.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        candidate = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), _b64d(salt), int(rounds)
        )
        return hmac.compare_digest(_b64e(candidate), digest)
    except (ValueError, TypeError):
        return False


# --------------------------------------------------------------------------
# 访问令牌（token_version 参与签名，便于主动吊销）
# --------------------------------------------------------------------------

def create_access_token(user_id: str, token_version: int = 0) -> str:
    payload = {
        "sub": user_id,
        "exp": int(time.time()) + ACCESS_TOKEN_TTL,
        "ver": int(token_version or 0),
    }
    body = _b64e(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signature = _b64e(hmac.new(SECRET_KEY.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{signature}"


def decode_access_token(token: str) -> Optional[str]:
    """兼容旧令牌（无 ver 字段，按版本 0 处理）。"""
    try:
        body, signature = token.split(".", 1)
        expected = _b64e(hmac.new(SECRET_KEY.encode(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(signature, expected):
            return None
        payload = json.loads(_b64d(body))
        if int(payload["exp"]) < int(time.time()):
            return None
        return str(payload["sub"])
    except (ValueError, KeyError, TypeError):
        return None


def token_claims(token: str) -> Optional[dict]:
    """返回令牌声明（含 ver），用于与数据库中的 token_version 比对。"""
    try:
        body, signature = token.split(".", 1)
        expected = _b64e(hmac.new(SECRET_KEY.encode(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(signature, expected):
            return None
        payload = json.loads(_b64d(body))
        if int(payload["exp"]) < int(time.time()):
            return None
        return payload
    except (ValueError, KeyError, TypeError):
        return None


def new_refresh_token() -> str:
    return secrets.token_urlsafe(36)


# --------------------------------------------------------------------------
# 第三方凭证：AES-GCM 认证加密
# --------------------------------------------------------------------------

@lru_cache(maxsize=8)
def _derived_key(master: str) -> bytes:
    """从主密钥派生独立的凭证加密密钥（域分离，避免与令牌签名混用）。"""
    return hashlib.pbkdf2_hmac(
        "sha256", master.encode("utf-8"), b"dxa-credential-v1", 120_000, dklen=32
    )


def _master_keys() -> list[str]:
    keys = [SECRET_KEY]
    keys.extend(k for k in CREDENTIAL_PREVIOUS_KEYS if k and k not in keys)
    return keys


def encrypt_credential(value: str) -> str:
    """返回 v1.<nonce>.<ciphertext+tag>，每次加密 nonce 都不同。"""
    nonce = os.urandom(12)
    cipher = AESGCM(_derived_key(SECRET_KEY)).encrypt(nonce, value.encode("utf-8"), None)
    return f"{CREDENTIAL_VERSION}.{_b64e(nonce)}.{_b64e(cipher)}"


def _decrypt_legacy(payload: str) -> str:
    """兼容 v1.5.1 及以前的重复异或密文，读取后重新保存即自动升级。"""
    key = SECRET_KEY.encode("utf-8")
    raw = _b64d(payload)
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(raw)).decode("utf-8")


def decrypt_credential(cipher_text: str) -> str:
    """解密凭证；失败显式抛错，绝不静默返回空值。"""
    if not cipher_text:
        return ""
    parts = cipher_text.split(".")
    if len(parts) == 3 and parts[0] == CREDENTIAL_VERSION:
        nonce, cipher = _b64d(parts[1]), _b64d(parts[2])
        for master in _master_keys():
            try:
                plain = AESGCM(_derived_key(master)).decrypt(nonce, cipher, None)
                return plain.decode("utf-8")
            except (InvalidTag, UnicodeDecodeError, ValueError):
                continue
        raise CredentialError("凭证解密失败：主密钥不匹配或密文已被篡改")
    if len(parts) in (1, 2):
        try:
            return _decrypt_legacy(cipher_text)
        except (UnicodeDecodeError, ValueError) as exc:
            raise CredentialError("旧格式凭证解密失败") from exc
    raise CredentialError(f"不支持的凭证格式：{parts[0][:16]}")
