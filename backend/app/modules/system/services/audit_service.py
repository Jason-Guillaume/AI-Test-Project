"""操作审计日志写入（含敏感字段自动脱敏）与查询服务。"""
from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.auth_deps import AuthContext, require_org_role
from app.core.logging import request_id_ctx
from app.core.pagination import PaginatedResponse
from app.core.redaction import redact_sensitive_data
from app.modules.system.models import AuditLog, OrganizationMember
from app.modules.system.schemas import AuditLogOut


def record_audit(
    db: Session,
    *,
    action: str,
    resource_type: str,
    resource_id: str | int = "",
    summary: str = "",
    actor_user_id: int | None = None,
    actor_username: str = "system",
    organization_id: int | None = None,
    project_id: int | None = None,
    detail: dict | None = None,
) -> AuditLog:
    """记录关键业务操作审计日志（自动脱敏 detail，调用方统一 commit 保证原子落库）。"""
    safe_detail = redact_sensitive_data(detail) if detail is not None else None
    log = AuditLog(
        actor_user_id=actor_user_id,
        actor_username=actor_username,
        organization_id=organization_id,
        project_id=project_id,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id),
        summary=summary,
        detail=safe_detail,
        request_id=request_id_ctx.get(),
    )
    db.add(log)
    return log


class AuditService:
    """操作审计查询服务（严格遵守组织隔离，不依赖下游业务模块）。"""

    @staticmethod
    def list_audits(
        db: Session,
        auth: AuthContext,
        *,
        page: int,
        page_size: int,
        organization_id: int | None = None,
        action: str | None = None,
        keyword: str | None = None,
    ) -> PaginatedResponse[AuditLogOut]:
        stmt = select(AuditLog)
        if not auth.is_admin:
            my_org_ids = select(OrganizationMember.organization_id).where(
                OrganizationMember.user_id == auth.user_id
            )
            stmt = stmt.where(
                or_(
                    AuditLog.actor_user_id == auth.user_id,
                    AuditLog.organization_id.in_(my_org_ids),
                )
            )
        if organization_id is not None:
            require_org_role(db, auth, organization_id, min_role="member")
            stmt = stmt.where(AuditLog.organization_id == organization_id)
        if action:
            stmt = stmt.where(AuditLog.action == action.strip())
        if keyword:
            pattern = f"%{keyword.strip()}%"
            stmt = stmt.where(
                or_(AuditLog.summary.ilike(pattern), AuditLog.actor_username.ilike(pattern))
            )

        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(
            stmt.order_by(AuditLog.id.desc()).offset((page - 1) * page_size).limit(page_size)
        ).all()
        return PaginatedResponse(
            items=[AuditLogOut.model_validate(r) for r in rows],
            total=total,
            page=page,
            page_size=page_size,
        )
