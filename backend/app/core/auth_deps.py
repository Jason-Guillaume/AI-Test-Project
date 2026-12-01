"""用户认证与组织级 RBAC 依赖（底层安全内核，仅依赖 system 模型，不依赖 projects）。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.errors import AppError
from app.core.security import decode_access_token, hash_api_token

bearer_scheme = HTTPBearer(auto_error=False)
ORG_ROLE_RANK = {"owner": 3, "admin": 2, "member": 1}


@dataclass(frozen=True)
class AuthContext:
    """当前请求已认证主体信息。"""

    user_id: int
    username: str
    is_admin: bool
    token_jti: str | None = None
    token_expires_at: datetime | None = None
    auth_type: Literal["jwt", "api_token"] = "jwt"


def _authenticate_api_token(db: Session, raw_token: str) -> AuthContext:
    """校验平台 API Token（atp_ 前缀）并返回认证上下文。"""
    from app.modules.system.models import ApiToken, User

    digest = hash_api_token(raw_token)
    api_token = db.scalar(select(ApiToken).where(ApiToken.token_hash == digest))
    if api_token is None or api_token.revoked_at is not None:
        raise AppError(401, "INVALID_TOKEN", "API 令牌无效或已吊销")
    if api_token.expires_at and api_token.expires_at <= datetime.now(UTC):
        raise AppError(401, "TOKEN_EXPIRED", "API 令牌已过期")

    user = db.get(User, api_token.user_id)
    if user is None or not user.is_active:
        raise AppError(401, "USER_INACTIVE", "用户不存在或已停用")

    api_token.last_used_at = datetime.now(UTC)
    db.commit()
    return AuthContext(
        user_id=user.id,
        username=user.username,
        is_admin=user.is_admin,
        auth_type="api_token",
    )


def _authenticate_jwt(db: Session, raw_token: str) -> AuthContext:
    """校验标准 JWT 访问令牌（签名、黑名单与 token_version）。"""
    from app.modules.system.models import RevokedToken, User

    try:
        payload = decode_access_token(raw_token)
    except jwt.ExpiredSignatureError as exc:
        raise AppError(401, "TOKEN_EXPIRED", "登录令牌已过期，请重新登录") from exc
    except jwt.PyJWTError as exc:
        raise AppError(401, "INVALID_TOKEN", "无效的认证令牌") from exc

    jti = str(payload["jti"])
    user_id = int(payload["sub"])
    token_ver = int(payload["ver"])
    expires_at = datetime.fromtimestamp(int(payload["exp"]), tz=UTC)

    revoked = db.scalar(select(RevokedToken.id).where(RevokedToken.jti == jti))
    if revoked is not None:
        raise AppError(401, "TOKEN_REVOKED", "登录令牌已失效，请重新登录")

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise AppError(401, "USER_INACTIVE", "用户不存在或已停用")
    if user.token_version != token_ver:
        raise AppError(401, "TOKEN_REVOKED", "密码已变更或会话已全部吊销，请重新登录")

    return AuthContext(
        user_id=user.id,
        username=user.username,
        is_admin=user.is_admin,
        token_jti=jti,
        token_expires_at=expires_at,
        auth_type="jwt",
    )


def get_auth_context(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> AuthContext:
    """校验 Bearer Token（JWT 或平台 API Token）并返回认证上下文。"""
    if credentials is None or not credentials.credentials:
        raise AppError(401, "UNAUTHORIZED", "未提供认证令牌")
    raw_token = credentials.credentials.strip()
    if raw_token.startswith("atp_"):
        return _authenticate_api_token(db, raw_token)
    return _authenticate_jwt(db, raw_token)


def require_platform_admin(auth: AuthContext = Depends(get_auth_context)) -> AuthContext:
    """管理后台权限边界：要求当前用户为平台管理员。"""
    if not auth.is_admin:
        raise AppError(403, "FORBIDDEN", "仅平台管理员可执行此操作")
    return auth


def require_org_role(
    db: Session,
    auth: AuthContext,
    organization_id: int,
    *,
    min_role: str = "member",
) -> str:
    """校验用户对组织的访问权限；不可见组织统一返 404，角色不足返 403。"""
    from app.modules.system.models import Organization, OrganizationMember

    org = db.get(Organization, organization_id)
    if org is None or org.deleted_at is not None:
        raise AppError(404, "ORGANIZATION_NOT_FOUND", "组织不存在")
    if auth.is_admin:
        return "owner"

    role = db.scalar(
        select(OrganizationMember.role).where(
            OrganizationMember.organization_id == organization_id,
            OrganizationMember.user_id == auth.user_id,
        )
    )
    if role is None:
        raise AppError(404, "ORGANIZATION_NOT_FOUND", "组织不存在")
    if ORG_ROLE_RANK.get(role, 0) < ORG_ROLE_RANK[min_role]:
        raise AppError(403, "FORBIDDEN", "你在该组织下权限不足")
    return role
