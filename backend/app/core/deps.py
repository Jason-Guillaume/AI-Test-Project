"""平台统一认证、组织与项目 RBAC 授权依赖门面。

system 层请直接导入 app.core.auth_deps 以保持单向依赖；
项目及下游业务模块可统一导入本模块的 require_project_role / resolve_project_context。
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.auth_deps import (
    ORG_ROLE_RANK,
    AuthContext,
    bearer_scheme,
    get_auth_context,
    require_org_role,
    require_platform_admin,
)
from app.core.errors import AppError

PROJECT_ROLE_RANK = {"owner": 3, "tester": 2, "viewer": 1}

__all__ = [
    "ORG_ROLE_RANK",
    "PROJECT_ROLE_RANK",
    "AuthContext",
    "ProjectContext",
    "bearer_scheme",
    "get_auth_context",
    "require_org_role",
    "require_platform_admin",
    "require_project_role",
    "resolve_project_context",
]


@dataclass(frozen=True)
class ProjectContext:
    """统一用户与项目权限上下文契约（供全部业务模块与 Agent 工具使用）。"""

    auth: AuthContext
    organization_id: int
    project_id: int
    effective_role: str


def require_project_role(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    min_role: str = "viewer",
) -> tuple[int, str]:
    """校验用户对项目的访问权限，返回 (organization_id, effective_role)。"""
    from app.modules.projects.models import Project, ProjectMember
    from app.modules.system.models import OrganizationMember

    project = db.get(Project, project_id)
    if project is None or project.deleted_at is not None:
        raise AppError(404, "PROJECT_NOT_FOUND", "项目不存在")
    if auth.is_admin:
        return project.organization_id, "owner"
    if project.archived_at is not None:
        raise AppError(404, "PROJECT_NOT_FOUND", "项目已归档或不存在")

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


def resolve_project_context(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    min_role: str = "viewer",
) -> ProjectContext:
    """解析并返回标准化的用户+项目权限上下文对象。"""
    organization_id, effective_role = require_project_role(
        db, auth, project_id, min_role=min_role
    )
    return ProjectContext(
        auth=auth,
        organization_id=organization_id,
        project_id=project_id,
        effective_role=effective_role,
    )
