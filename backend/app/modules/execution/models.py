"""统一执行与产物协议模型（全平台唯一：Job / JobEvent / ProjectExecutionQuota / TestRun / TestResult / Artifact）。

严禁为 API/UI/CI/安全/AI 评测各自建立独立的任务状态机与结果表。
统一任务状态：queued / running / waiting_approval / succeeded / failed / cancelled / timed_out。
"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

JOB_STATUSES = (
    "preparing",
    "queued",
    "retry_pending",
    "running",
    "waiting_approval",
    "succeeded",
    "failed",
    "cancelled",
    "timed_out",
)
TERMINAL_JOB_STATUSES = frozenset({"succeeded", "failed", "cancelled", "timed_out"})


def utcnow() -> datetime:
    return datetime.now(UTC)


class Job(Base):
    """全平台统一调度与异步执行任务表。"""

    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_project_status", "project_id", "status"),
        Index("ix_jobs_status_priority_created", "status", "priority", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    parent_job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True, index=True)
    root_job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True, index=True)
    job_type: Mapped[str] = mapped_column(String(40), nullable=False, index=True)  # api/scenario/suite/plan/web/pipeline/security/data_factory/superagent_parent/superagent_worker
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="queued", index=True)
    phase: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    status_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    pause_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    role_name: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    effective_config_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    usage_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=50)  # 1-100，越大越优先
    concurrency_key: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    depends_on_job_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    idempotency_key: Mapped[str | None] = mapped_column(String(120), unique=True, nullable=True)
    is_idempotent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=300)
    lease_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    claim_token: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    worker_id: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    pid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    require_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    approval_status: Mapped[str] = mapped_column(String(24), nullable=False, default="none")  # none/pending/approved/rejected
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approval_comment: Mapped[str] = mapped_column(Text, nullable=False, default="")
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    result_summary: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    triggered_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class JobEvent(Base):
    """统一任务执行事件流表（支撑实时 SSE 推送、进度审计与故障排查）。"""

    __tablename__ = "job_events"
    __table_args__ = (
        Index("ix_job_events_job_id", "job_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    progress: Mapped[int | None] = mapped_column(Integer, nullable=True)
    data_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class ProjectExecutionQuota(Base):
    """项目级任务并发与资源配额配置表。"""

    __tablename__ = "project_execution_quotas"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    max_concurrent_jobs: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    max_daily_jobs: Mapped[int] = mapped_column(Integer, nullable=False, default=500)
    max_timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=3600)
    max_memory_mb: Mapped[int] = mapped_column(Integer, nullable=False, default=2048)
    max_cpu_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=1800)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class TestRun(Base):
    """全平台统一测试业务执行批次表（复用 TestJam execution 语义并扩展至全测试域）。"""

    __tablename__ = "test_runs"
    __table_args__ = (
        Index("ix_test_runs_project_created", "project_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True, index=True)
    plan_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    suite_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    environment_id: Mapped[int | None] = mapped_column(ForeignKey("environments.id", ondelete="SET NULL"), nullable=True)
    run_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)  # manual/api/scenario/web/pipeline/security/ci_import
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="running", index=True)
    total_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    passed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    blocked_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cancelled_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unexecuted_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    import_idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True, index=True)
    intent_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    current_report_id: Mapped[int | None] = mapped_column(
        ForeignKey("reports.id", ondelete="SET NULL", use_alter=True, name="fk_test_runs_current_report_id"),
        nullable=True,
    )
    amended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    summary_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    triggered_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class TestResult(Base):
    """全平台统一用例/步骤/扫描项结果明细表。"""

    __tablename__ = "test_results"
    __table_args__ = (
        Index("ix_test_results_run_status", "run_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("test_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    case_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    case_title: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, index=True)  # passed/failed/blocked/skipped/error
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    actual_result: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    step_logs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    metrics_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # 代码优先结果：稳定自动化资产身份、重试尝试序号与是否为该逻辑测试的最终结论（重试不重复计数）
    automation_test_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_final: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    executed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class Artifact(Base):
    """测试产物元数据表（截图、Trace、日志、Allure 归档等大文件存于文件系统，不入库）。"""

    __tablename__ = "artifacts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("test_runs.id", ondelete="CASCADE"), nullable=True, index=True)
    result_id: Mapped[int | None] = mapped_column(ForeignKey("test_results.id", ondelete="CASCADE"), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(40), nullable=False, index=True)  # screenshot/trace/video/log/allure/report/attachment
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(120), nullable=False, default="application/octet-stream")
    storage_path: Mapped[str] = mapped_column(String(500), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class ExecutionSnapshot(Base):
    """受限加密执行快照表：与公开清单视图物理隔离，仅授权 Worker 按范围与用途解密。"""

    __tablename__ = "execution_snapshots"
    __table_args__ = (
        Index("ix_exec_snapshots_project_run", "project_id", "run_id"),
        Index("ix_exec_snapshots_job", "job_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("test_runs.id", ondelete="CASCADE"), nullable=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
    schema_version: Mapped[str] = mapped_column(String(32), nullable=False, default="exec-snapshot-v1")
    purpose: Mapped[str] = mapped_column(String(48), nullable=False, default="case_run_execution")
    effective_config_version: Mapped[str] = mapped_column(String(64), nullable=False)
    manifest_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    key_id: Mapped[str] = mapped_column(String(32), nullable=False, default="primary")
    ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    credential_refs_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ExecutionOperationClaim(Base):
    """持久化的执行派发/所有权围栏记录：防过期 Worker 启动或提交结果，并保护非幂等操作。"""

    __tablename__ = "execution_operation_claims"
    __table_args__ = (
        Index("uq_exec_op_claims_run_op", "run_id", "operation_key", unique=True),
        Index("ix_exec_op_claims_job_state", "job_id", "state"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("test_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    operation_key: Mapped[str] = mapped_column(String(160), nullable=False)
    claim_token: Mapped[str] = mapped_column(String(64), nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="claimed")
    is_idempotent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    intended_config_version: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    observed_config_version: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    block_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    claimed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
