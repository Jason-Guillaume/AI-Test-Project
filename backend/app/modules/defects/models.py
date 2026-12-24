"""缺陷管理与飞书受控分享 ORM 模型。

复用自 jamofer/testjam (c23f6767, MIT) 缺陷主表、编号与活动流模式，
扩展测试资产关联、附件/截图隔离、飞书受控匿名分享与访问审计。
"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


DEFAULT_SHARE_ALLOWED_FIELDS = [
    "defect_key",
    "title",
    "severity",
    "priority",
    "status",
    "reproduction_steps",
    "actual_result",
    "expected_result",
    "root_cause",
]


class Defect(Base):
    """缺陷主表。"""

    __tablename__ = "defects"
    __table_args__ = (
        UniqueConstraint("project_id", "defect_key", name="uq_defect_project_key"),
        Index("ix_defects_project_status_deleted", "project_id", "status", "deleted_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    defect_key: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    module_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    category: Mapped[str] = mapped_column(String(40), nullable=False, default="functional")  # functional/api/ui/security/performance
    severity: Mapped[str] = mapped_column(String(24), nullable=False, default="medium")  # critical/high/medium/low
    priority: Mapped[str] = mapped_column(String(16), nullable=False, default="P2")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="待确认", index=True)
    reproduction_steps: Mapped[str] = mapped_column(Text, nullable=False, default="")
    actual_result: Mapped[str] = mapped_column(Text, nullable=False, default="")
    expected_result: Mapped[str] = mapped_column(Text, nullable=False, default="")
    root_cause: Mapped[str] = mapped_column(Text, nullable=False, default="")
    api_evidence: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    fix_record: Mapped[str] = mapped_column(Text, nullable=False, default="")
    assignee_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    reporter_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    linked_case_id: Mapped[int | None] = mapped_column(ForeignKey("test_cases.id", ondelete="SET NULL"), nullable=True, index=True)
    linked_plan_id: Mapped[int | None] = mapped_column(ForeignKey("test_plans.id", ondelete="SET NULL"), nullable=True, index=True)
    linked_run_id: Mapped[int | None] = mapped_column(ForeignKey("test_runs.id", ondelete="SET NULL"), nullable=True)
    linked_result_id: Mapped[int | None] = mapped_column(ForeignKey("test_results.id", ondelete="SET NULL"), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    deleted_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    delete_source: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    delete_reason: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class DefectComment(Base):
    """缺陷评论与完整变更历史记录表。"""

    __tablename__ = "defect_comments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    defect_id: Mapped[int] = mapped_column(ForeignKey("defects.id", ondelete="CASCADE"), nullable=False, index=True)
    author_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    author_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    is_system_event: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False, default="comment", index=True)
    field_changes: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class DefectAttachment(Base):
    """缺陷附件与截图元数据表（大文件存于受控文件系统，默认标记为内部附件不对外公开）。"""

    __tablename__ = "defect_attachments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    defect_id: Mapped[int] = mapped_column(ForeignKey("defects.id", ondelete="CASCADE"), nullable=False, index=True)
    artifact_id: Mapped[int] = mapped_column(ForeignKey("artifacts.id", ondelete="CASCADE"), nullable=False, index=True)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(120), nullable=False, default="application/octet-stream")
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_screenshot: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_internal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    uploaded_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class DefectShareBatch(Base):
    """飞书缺陷受控分享批次（高强度不可预测令牌、有效期、最小可见范围与可撤销）。"""

    __tablename__ = "defect_share_batches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    share_token: Mapped[str] = mapped_column(String(96), unique=True, nullable=False, index=True)
    require_review_before_writeback: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    include_attachments: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    allowed_fields: Mapped[list] = mapped_column(JSONB, nullable=False, default=lambda: list(DEFAULT_SHARE_ALLOWED_FIELDS))
    feishu_channel_id: Mapped[int | None] = mapped_column(ForeignKey("notification_channels.id", ondelete="SET NULL"), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    feishu_webhook_notified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    access_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_accessed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class DefectShareItem(Base):
    """分享批次内的缺陷授权项与开发人员受控回写提案。"""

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


class DefectShareAccessLog(Base):
    """飞书匿名分享页面访问与外部操作审计表。"""

    __tablename__ = "defect_share_access_logs"
    __table_args__ = (
        Index("ix_defect_share_access_batch_created", "batch_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("defect_share_batches.id", ondelete="CASCADE"), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False, index=True)  # view/feedback/denied
    defect_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actor_name: Mapped[str] = mapped_column(String(120), nullable=False, default="anonymous")
    client_ip: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    user_agent: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    detail_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
