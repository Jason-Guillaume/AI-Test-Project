"""密码哈希、JWT 签发/校验（含 jti 与 token_version）与 API Token 工具。

源码参考与复用自 jamofer/testjam (commit c23f6767, MIT) auth/security.py。
"""
from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import bcrypt
import jwt

from app.core.config import settings


def hash_password(plain_password: str) -> str:
    """使用 bcrypt 对明文密码进行单向加盐哈希。"""
    raw = plain_password.encode("utf-8")
    if len(raw) > 72:
        raise ValueError("密码字节长度不能超过 72 字节")
    return bcrypt.hashpw(raw, bcrypt.gensalt()).decode("utf-8")


def verify_password(plain_password: str, password_hash: str) -> bool:
    """校验明文密码与 bcrypt 哈希是否匹配。"""
    raw = plain_password.encode("utf-8")
    if len(raw) > 72:
        return False
    try:
        return bcrypt.checkpw(raw, password_hash.encode("utf-8"))
    except ValueError:
        return False


def create_access_token(
    *,
    user_id: int,
    token_version: int,
    expires_minutes: int | None = None,
) -> tuple[str, str, datetime]:
    """签发带唯一 jti、过期时间与 token_version 的访问令牌。"""
    now = datetime.now(UTC)
    expire_delta = timedelta(minutes=expires_minutes or settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    expires_at = now + expire_delta
    jti = uuid.uuid4().hex
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "jti": jti,
        "ver": token_version,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    return token, jti, expires_at


def decode_access_token(token: str) -> dict[str, Any]:
    """解码并验证 JWT 访问令牌，过期或签名非法时抛出 jwt.PyJWTError。"""
    return jwt.decode(
        token,
        settings.SECRET_KEY,
        algorithms=[settings.JWT_ALGORITHM],
        options={"require": ["sub", "jti", "ver", "exp"]},
    )


def generate_api_token() -> tuple[str, str, str]:
    """生成平台 API Token，返回 (明文 token, 前缀, SHA-256 哈希)。"""
    raw = f"atp_{secrets.token_urlsafe(32)}"
    prefix = raw[:12]
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return raw, prefix, digest


def hash_api_token(raw_token: str) -> str:
    """计算 API Token 的 SHA-256 哈希用于数据库比对。"""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
