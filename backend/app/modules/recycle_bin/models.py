"""统一回收站与永久删除审批 ORM 模型。

回收站仅保存删除索引、删除来源快照与审批流状态；
具体业务资源的恢复与物理清除严格通过 SoftDeleteHandler 注册契约回调所属模块完成。
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


def default_retention_expiry() -> datetime:
    return datetime.now(UTC) + timedelta(days=30)


class RecycleBinRecord(Base):
    """统一回收站资源删除记录表。"""

    __tablename__ = "recycle_bin_records"
    __table_args__ = (
        Index("ix_recycle_bin_project_type_status", "project_id", "resource_type", "status"),
        Index("ix_recycle_bin_resource_lookup", "project_id", "resource_type", "resource_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    resource_type: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    resource_id: Mapped[int] = mapped_column(Integer, nullable=False)
    resource_key: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    resource_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    deleted_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    deleted_by_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    delete_source: Mapped[str] = mapped_column(String(64), nullable=False, default="manual")
    delete_reason: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    snapshot_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="deleted", index=True)  # deleted/restored/purge_pending/purged
    deleted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)
    restored_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    restored_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    purged_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    retention_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=default_retention_expiry, index=True)


class RecyclePurgeApproval(Base):
    """永久删除审批记录表（高危物理删除必须经项目负责人或平台管理员审批）。"""

    __tablename__ = "recycle_purge_approvals"
    __table_args__ = (
        Index("ix_recycle_purge_project_status", "project_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    record_id: Mapped[int] = mapped_column(ForeignKey("recycle_bin_records.id", ondelete="CASCADE"), nullable=False, index=True)
    requested_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    requested_by_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    request_reason: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending", index=True)  # pending/approved/rejected
    reviewed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reviewed_by_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    review_comment: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
