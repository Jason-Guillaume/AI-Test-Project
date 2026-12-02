"""项目授权出站目标白名单管理服务。"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.projects.models import AuthorizedTarget
from app.modules.projects.schemas import (
    AuthorizedTargetCreateRequest,
    AuthorizedTargetOut,
    AuthorizedTargetUpdateRequest,
)
from app.modules.system.service import record_audit


class AuthorizedTargetService:
    """项目授权出站目标白名单管理服务。"""

    @staticmethod
    def list_targets(db: Session, auth: AuthContext, project_id: int) -> list[AuthorizedTargetOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(AuthorizedTarget)
            .where(AuthorizedTarget.project_id == project_id)
            .order_by(AuthorizedTarget.id.desc())
        ).all()
        return [AuthorizedTargetOut.model_validate(t) for t in rows]

    @staticmethod
    def create_target(
        db: Session, auth: AuthContext, project_id: int, body: AuthorizedTargetCreateRequest
    ) -> AuthorizedTargetOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        host = body.host.strip().lower()
        dup = db.scalar(
            select(AuthorizedTarget.id).where(
                AuthorizedTarget.project_id == project_id,
                AuthorizedTarget.scheme == body.scheme,
                AuthorizedTarget.host == host,
                AuthorizedTarget.port == body.port,
            )
        )
        if dup is not None:
            raise AppError(409, "TARGET_EXISTS", "该授权目标已存在")
        target = AuthorizedTarget(
            project_id=project_id,
            scheme=body.scheme,
            host=host,
            port=body.port,
            allow_active_scan=body.allow_active_scan,
            note=body.note.strip(),
        )
        db.add(target)
        db.flush()
        record_audit(
            db,
            action="authorized_target.create",
            resource_type="authorized_target",
            resource_id=target.id,
            summary=f"添加授权目标：{target.scheme}://{target.host}:{target.port}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(target)
        return AuthorizedTargetOut.model_validate(target)

    @staticmethod
    def update_target(
        db: Session,
        auth: AuthContext,
        project_id: int,
        target_id: int,
        body: AuthorizedTargetUpdateRequest,
    ) -> AuthorizedTargetOut:
        """更新授权出站目标配置（避免删除重建触发 security_scan_configs 级联误删）。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        target = db.scalar(
            select(AuthorizedTarget).where(
                AuthorizedTarget.id == target_id, AuthorizedTarget.project_id == project_id
            )
        )
        if target is None:
            raise AppError(404, "TARGET_NOT_FOUND", "授权目标不存在")

        new_scheme = body.scheme if body.scheme is not None else target.scheme
        new_host = body.host.strip().lower() if body.host is not None else target.host
        new_port = body.port if body.port is not None else target.port
        if (new_scheme, new_host, new_port) != (target.scheme, target.host, target.port):
            dup = db.scalar(
                select(AuthorizedTarget.id).where(
                    AuthorizedTarget.project_id == project_id,
                    AuthorizedTarget.scheme == new_scheme,
                    AuthorizedTarget.host == new_host,
                    AuthorizedTarget.port == new_port,
                    AuthorizedTarget.id != target.id,
                )
            )
            if dup is not None:
                raise AppError(409, "TARGET_EXISTS", "该授权目标已存在")
            target.scheme = new_scheme
            target.host = new_host
            target.port = new_port
        if body.allow_active_scan is not None:
            target.allow_active_scan = body.allow_active_scan
        if body.note is not None:
            target.note = body.note.strip()

        record_audit(
            db,
            action="authorized_target.update",
            resource_type="authorized_target",
            resource_id=target.id,
            summary=f"更新授权目标：{target.scheme}://{target.host}:{target.port}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(target)
        return AuthorizedTargetOut.model_validate(target)

    @staticmethod
    def delete_target(db: Session, auth: AuthContext, project_id: int, target_id: int) -> None:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        target = db.scalar(
            select(AuthorizedTarget).where(
                AuthorizedTarget.id == target_id, AuthorizedTarget.project_id == project_id
            )
        )
        if target is None:
            raise AppError(404, "TARGET_NOT_FOUND", "授权目标不存在")
        db.delete(target)
        record_audit(
            db,
            action="authorized_target.delete",
            resource_type="authorized_target",
            resource_id=target.id,
            summary=f"移除授权目标：{target.scheme}://{target.host}:{target.port}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
