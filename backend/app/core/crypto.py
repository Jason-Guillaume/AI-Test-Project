"""敏感凭据 Fernet 对称加密与脱敏工具。

源码复用自 jamofer/testjam (commit c23f6767, MIT) services/integration_crypto.py 模式。
凭据严禁明文落库，且接口响应只返回脱敏摘要。
"""
from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings


def _get_fernet() -> Fernet:
    """获取 Fernet 加密器；非生产环境在未配置 ENCRYPTION_KEY 时由 SECRET_KEY 确定性派生。"""
    if settings.ENCRYPTION_KEY:
        key = settings.ENCRYPTION_KEY.encode("utf-8")
    else:
        digest = hashlib.sha256(settings.SECRET_KEY.encode("utf-8")).digest()
        key = base64.urlsafe_b64encode(digest)
    return Fernet(key)


def encrypt_secret(plain_text: str) -> str:
    """将明文凭据加密为 Fernet 密文字符串。"""
    return _get_fernet().encrypt(plain_text.encode("utf-8")).decode("utf-8")


def decrypt_secret(cipher_text: str) -> str:
    """解密 Fernet 密文；密钥不匹配或密文损坏时抛出 ValueError。"""
    try:
        return _get_fernet().decrypt(cipher_text.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("凭据解密失败，请检查 ENCRYPTION_KEY 配置") from exc


def mask_secret(plain_text: str) -> str:
    """生成不可逆脱敏摘要，用于前端列表与详情展示。"""
    if not plain_text:
        return "****"
    if len(plain_text) <= 6:
        return "******"
    return f"{plain_text[:2]}****{plain_text[-2:]}"
