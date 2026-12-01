"""平台统一认证与 RBAC 授权依赖。

所有权限检查必须在后端执行：
- JWT 校验包含签名、过期时间、revoked_tokens 黑名单及 user.token_version（改密/全端失效）；
- 跨组织、跨项目未授权访问统一返回 404（隐藏资源存在性），角色权限不足返回 403。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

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
PROJECT_ROLE_RANK = {"owner": 3, "tester": 2, "viewer": 1}


@dataclass(frozen=True)
class AuthContext:
    """当前请求已认证主体信息。"""

    user_id: int
    username: str
    is_admin: bool
    token_jti: str | None = None
    token_expires_at: datetime | None = None


def get_auth_context(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> AuthContext:
    """校验 Bearer Token（JWT 或平台 API Token）并返回认证上下文。"""
    from app.modules.system.models import ApiToken, RevokedToken, User

    if credentials is None or not credentials.credentials:
        raise AppError(401, "UNAUTHORIZED", "未提供认证令牌")

    raw_token = credentials.credentials.strip()

    # 支持平台 API Token（atp_ 前缀）
    if raw_token.startswith("atp_"):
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
        return AuthContext(user_id=user.id, username=user.username, is_admin=user.is_admin)

    # 标准 JWT 校验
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

    # 校验单令牌吊销黑名单（退出登录立即失效）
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
    )


def require_platform_admin(auth: AuthContext = Depends(get_auth_context)) -> AuthContext:
    """要求当前用户为平台管理员。"""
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


def require_project_role(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    min_role: str = "viewer",
) -> tuple[int, str]:
    """校验用户对项目的访问权限，返回 (organization_id, effective_role)。

    规则：
    - 平台管理员拥有 owner 权限；
    - 组织 owner/admin 对所属组织下项目自动拥有 owner 权限；
    - 项目成员按 project_members.role 判定；
    - 无权访问的项目统一返回 404（防越权探测），有权但角色不足返回 403。
    """
    from app.modules.projects.models import Project, ProjectMember
    from app.modules.system.models import OrganizationMember

    project = db.get(Project, project_id)
    if project is None or project.deleted_at is not None:
        raise AppError(404, "PROJECT_NOT_FOUND", "项目不存在")
    if auth.is_admin:
        return project.organization_id, "owner"

    org_role = db.scalar(
        select(OrganizationMember.role).where(
            OrganizationMember.organization_id == project.organization_id,
            OrganizationMember.user_id == auth.user_id,
        )
    )
    if org_role is None:
        raise AppError(404, "PROJECT_NOT_FOUND", "项目不存在")

    if org_role in {"owner", "admin"}:
        effective = "owner"
    else:
        effective = db.scalar(
            select(ProjectMember.role).where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == auth.user_id,
            )
        )
        if effective is None:
            raise AppError(404, "PROJECT_NOT_FOUND", "项目不存在")

    if PROJECT_ROLE_RANK.get(effective, 0) < PROJECT_ROLE_RANK[min_role]:
        raise AppError(403, "FORBIDDEN", "你在该项目下权限不足")
    return project.organization_id, effective
