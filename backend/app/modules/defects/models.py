"""缺陷管理与飞书受控分享 ORM 模型（复用自 jamofer/testjam bug 模型并扩展飞书匿名分享回写）。"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class Defect(Base):
    """缺陷主表。"""

    __tablename__ = "defects"
    __table_args__ = (
        UniqueConstraint("project_id", "defect_key", name="uq_defect_project_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    defect_key: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    module_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    category: Mapped[str] = mapped_column(String(40), nullable=False, default="functional")  # functional/api/ui/security/performance
    severity: Mapped[str] = mapped_column(String(24), nullable=False, default="medium")  # critical/high/medium/low
    priority: Mapped[str] = mapped_column(String(16), nullable=False, default="P2")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="待确认", index=True)  # 待确认/处理中/已修复/已关闭/已拒绝
    reproduction_steps: Mapped[str] = mapped_column(Text, nullable=False, default="")
    actual_result: Mapped[str] = mapped_column(Text, nullable=False, default="")
    expected_result: Mapped[str] = mapped_column(Text, nullable=False, default="")
    api_evidence: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    fix_record: Mapped[str] = mapped_column(Text, nullable=False, default="")
    assignee_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reporter_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    linked_run_id: Mapped[int | None] = mapped_column(ForeignKey("test_runs.id", ondelete="SET NULL"), nullable=True)
    linked_result_id: Mapped[int | None] = mapped_column(ForeignKey("test_results.id", ondelete="SET NULL"), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class DefectComment(Base):
    """缺陷评论与状态变更活动记录。"""

    __tablename__ = "defect_comments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    defect_id: Mapped[int] = mapped_column(ForeignKey("defects.id", ondelete="CASCADE"), nullable=False, index=True)
    author_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    author_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    is_system_event: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class DefectShareBatch(Base):
    """飞书缺陷受控分享批次（高强度可撤销/可过期令牌）。"""

    __tablename__ = "defect_share_batches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    share_token: Mapped[str] = mapped_column(String(96), unique=True, nullable=False, index=True)
    require_review_before_writeback: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    feishu_webhook_notified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class DefectShareItem(Base):
    """分享批次内的缺陷授权项与开发人员回写提案。"""

    __tablename__ = "defect_share_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("defect_share_batches.id", ondelete="CASCADE"), nullable=False, index=True)
    defect_id: Mapped[int] = mapped_column(ForeignKey("defects.id", ondelete="CASCADE"), nullable=False, index=True)
    proposed_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    proposed_fix_note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    submitted_by_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    submitted_source: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    writeback_status: Mapped[str] = mapped_column(String(24), nullable=False, default="none")  # none/pending_review/applied/rejected
    reviewed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
