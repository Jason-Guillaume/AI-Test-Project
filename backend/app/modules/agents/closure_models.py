"""SuperAgent 可用性与执行闭环扩展 ORM 模型（F0–F5 持久化表）。

覆盖：
- F0 作用域化幂等记录表（actor + operation + request_fingerprint）
- F2 Worker 延迟审批加密续跑快照表
- F4 预算与并发分布式预留账本表
- F5 产物条目持久化入库映射表与脚本两阶段写入意向表
"""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class SuperAgentIdempotencyRecord(Base):
    """F0 作用域化幂等记录表（按项目、操作人、动作与规范化请求指纹隔离）。"""

    __tablename__ = "superagent_idempotency_records"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "actor_user_id",
            "operation",
            "idempotency_key",
            name="uq_sa_idempotency_scope",
        ),
        Index("ix_sa_idempotency_expires_at", "expires_at"),
        Index("ix_sa_idempotency_op_status", "project_id", "operation", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    actor_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(32), nullable=False, default="task")
    resource_id: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="completed")
    response_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class SuperAgentWorkerContinuation(Base):
    """F2 Worker 延迟工具审批持久化续跑快照（Fernet 加密保存模型历史与调用参数）。"""

    __tablename__ = "superagent_worker_continuations"
    __table_args__ = (
        Index("ix_sa_worker_cont_worker_status", "worker_run_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("superagent_tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    worker_run_id: Mapped[int] = mapped_column(
        ForeignKey("superagent_worker_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
    plan_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending_approval", index=True)
    encrypted_messages_blob: Mapped[str] = mapped_column(Text, nullable=False, default="")
    encrypted_args_blob: Mapped[str] = mapped_column(Text, nullable=False, default="")
    deferred_calls_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    model_snapshot_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    auth_context_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    loop_state_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class SuperAgentBudgetReservation(Base):
    """F4 模型调用预算与并发预留账本（支持租约超时回收、崩溃对账与供应商用量区分）。"""

    __tablename__ = "superagent_budget_reservations"
    __table_args__ = (
        Index("ix_sa_budget_res_task_status", "task_id", "status"),
        Index("ix_sa_budget_res_scope_status", "organization_id", "project_id", "provider", "status"),
        Index("ix_sa_budget_res_session_status", "session_id", "status"),
        Index("ix_sa_budget_res_lease", "lease_expires_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    task_id: Mapped[int | None] = mapped_column(
        ForeignKey("superagent_tasks.id", ondelete="CASCADE"), nullable=True, index=True
    )
    session_id: Mapped[int | None] = mapped_column(
        ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=True, index=True
    )
    worker_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("superagent_worker_runs.id", ondelete="SET NULL"), nullable=True
    )
    role_name: Mapped[str] = mapped_column(String(40), nullable=False, default="worker")
    provider: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    model_name: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    pricing_status: Mapped[str] = mapped_column(String(24), nullable=False, default="unknown")
    pricing_version: Mapped[str] = mapped_column(String(48), nullable=False, default="")
    pricing_source: Mapped[str] = mapped_column(String(32), nullable=False, default="model_config")
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="USD")
    request_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    reserved_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reserved_cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cached_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reasoning_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    actual_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    actual_cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    estimated_cost_usd: Mapped[Decimal] = mapped_column(Numeric(14, 6), nullable=False, default=Decimal("0"))
    actual_billed_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(14, 6), nullable=True)
    usage_source: Mapped[str] = mapped_column(String(24), nullable=False, default="reserved")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="reserved", index=True)
    lease_token: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    lease_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class SuperAgentArtifactItemCommit(Base):
    """F5 产物条目与已入库业务资源的稳定映射表（跨修订防重复创建，默认锁定）。"""

    __tablename__ = "superagent_artifact_item_commits"
    __table_args__ = (
        UniqueConstraint("artifact_id", "item_id", name="uq_sa_artifact_item_commit"),
        Index("ix_sa_artifact_item_res", "project_id", "resource_type", "resource_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    artifact_id: Mapped[int] = mapped_column(
        ForeignKey("superagent_artifacts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    item_id: Mapped[str] = mapped_column(String(128), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(48), nullable=False)
    resource_id: Mapped[int] = mapped_column(Integer, nullable=False)
    resource_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    committed_revision_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    committed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    committed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class SuperAgentFileWriteIntent(Base):
    """F5 脚本与多文件发布两阶段意向表（独立短事务落盘，失败自动补偿恢复）。"""

    __tablename__ = "superagent_file_write_intents"
    __table_args__ = (
        Index("ix_sa_file_intent_status", "project_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    artifact_id: Mapped[int] = mapped_column(
        ForeignKey("superagent_artifacts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    revision_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    item_id: Mapped[str] = mapped_column(String(128), nullable=False)
    target_path: Mapped[str] = mapped_column(String(512), nullable=False)
    existed_before: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    previous_content_sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    backup_storage_path: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    new_content_sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="staged", index=True)
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)
