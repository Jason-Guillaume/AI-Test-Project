"""统一回收站核心服务：删除索引记录与注册表查询（批量恢复与清理执行由 recycle_action_service 承载并在此兼容导出）。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.pagination import PaginatedResponse
from app.modules.recycle_bin.models import RecycleBinRecord
from app.modules.recycle_bin.recycle_action_service import RecycleActionMixin
from app.modules.recycle_bin.registry import soft_delete_registry
from app.modules.recycle_bin.schemas import RecycleBinRecordOut

__all__ = ["RecycleBinService"]


class RecycleBinService(RecycleActionMixin):
    """统一资源回收站服务（仅通过 SoftDeleteRegistry 契约调用所属模块）。"""

    @staticmethod
    def record_soft_delete(
        db: Session,
        *,
        organization_id: int,
        project_id: int,
        resource_type: str,
        resource_id: int,
        resource_key: str,
        resource_name: str,
        deleted_by: int | None,
        deleted_by_name: str,
        delete_source: str = "manual",
        delete_reason: str = "",
        snapshot_json: dict[str, Any] | None = None,
        retention_days: int = 30,
    ) -> RecycleBinRecord:
        """由各业务模块在执行软删除时登记回收站索引（同事务内 flush）。"""
        now = datetime.now(UTC)
        existing = db.scalar(
            select(RecycleBinRecord).where(
                RecycleBinRecord.project_id == project_id,
                RecycleBinRecord.resource_type == resource_type,
                RecycleBinRecord.resource_id == resource_id,
                RecycleBinRecord.status == "deleted",
            )
        )
        if existing is not None:
            existing.deleted_at = now
            existing.deleted_by = deleted_by
            existing.deleted_by_name = deleted_by_name
            existing.delete_source = delete_source
            existing.delete_reason = delete_reason
            existing.snapshot_json = snapshot_json or existing.snapshot_json
            existing.retention_expires_at = now + timedelta(days=retention_days)
            db.flush()
            return existing

        rec = RecycleBinRecord(
            organization_id=organization_id,
            project_id=project_id,
            resource_type=resource_type,
            resource_id=resource_id,
            resource_key=resource_key,
            resource_name=resource_name,
            deleted_by=deleted_by,
            deleted_by_name=deleted_by_name,
            delete_source=delete_source,
            delete_reason=delete_reason,
            snapshot_json=snapshot_json or {},
            status="deleted",
            deleted_at=now,
            retention_expires_at=now + timedelta(days=retention_days),
        )
        db.add(rec)
        db.flush()
        return rec

    @staticmethod
    def mark_restored_by_resource(
        db: Session,
        *,
        project_id: int,
        resource_type: str,
        resource_id: int,
        restored_by: int | None,
    ) -> None:
        """业务模块直接恢复自身资源时，同步更新回收站索引状态。"""
        rec = db.scalar(
            select(RecycleBinRecord).where(
                RecycleBinRecord.project_id == project_id,
                RecycleBinRecord.resource_type == resource_type,
                RecycleBinRecord.resource_id == resource_id,
                RecycleBinRecord.status.in_(["deleted", "purge_pending"]),
            )
        )
        if rec is not None:
            rec.status = "restored"
            rec.restored_at = datetime.now(UTC)
            rec.restored_by = restored_by
            db.flush()

    @staticmethod
    def list_records(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        page: int,
        page_size: int,
        resource_type: str | None = None,
        status_filter: str | None = "deleted",
        keyword: str | None = None,
    ) -> PaginatedResponse[RecycleBinRecordOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(RecycleBinRecord).where(RecycleBinRecord.project_id == project_id)
        if resource_type:
            stmt = stmt.where(RecycleBinRecord.resource_type == resource_type)
        if status_filter:
            stmt = stmt.where(RecycleBinRecord.status == status_filter)
        if keyword and keyword.strip():
            pat = f"%{keyword.strip()}%"
            stmt = stmt.where(
                RecycleBinRecord.resource_name.ilike(pat) | RecycleBinRecord.resource_key.ilike(pat)
            )
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(
            stmt.order_by(RecycleBinRecord.deleted_at.desc()).offset((page - 1) * page_size).limit(page_size)
        ).all()
        return PaginatedResponse(
            items=[RecycleBinRecordOut.model_validate(row) for row in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

    @staticmethod
    def list_registered_types(db: Session, auth: AuthContext, project_id: int) -> list[str]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return soft_delete_registry.list_resource_types()
