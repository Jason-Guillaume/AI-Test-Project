"""SuperAgent 多角色协作工作空间 ORM 模型（9 张表）。

复用于 AgentSession / AgentMessage / Job / JobEvent / AgentConfig / ModelConfig 之上，
补齐团队策略、不可变配置版本、任务聚合、版本化 DAG 计划、动态 Worker 实例、
持久化人工介入 Inbox、结构化产物与修订以及单调游标事件流。
"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class AgentTeam(Base):
    """项目级 Agent 团队编排策略表（Supervisor / Planner / Worker 池 / Reviewer 与预算规则）。"""

    __tablename__ = "agent_teams"
    __table_args__ = (
        UniqueConstraint("project_id", "slug", name="uq_agent_team_project_slug"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    supervisor_agent_id: Mapped[int | None] = mapped_column(ForeignKey("agent_configs.id", ondelete="SET NULL"), nullable=True)
    planner_agent_id: Mapped[int | None] = mapped_column(ForeignKey("agent_configs.id", ondelete="SET NULL"), nullable=True)
    reviewer_agent_id: Mapped[int | None] = mapped_column(ForeignKey("agent_configs.id", ondelete="SET NULL"), nullable=True)
    worker_agent_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    role_model_policies_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    knowledge_base_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    approval_rules_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    max_concurrency: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    token_budget: Mapped[int] = mapped_column(Integer, nullable=False, default=120000)
    cost_budget_usd: Mapped[float] = mapped_column(Float, nullable=False, default=5.0)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=1800)
    max_nodes: Mapped[int] = mapped_column(Integer, nullable=False, default=12)
    max_rework_rounds: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class AgentConfigRevision(Base):
    """AI 资源不可变版本快照表（统一服务于 team / agent / skill 版本发布与回滚）。"""

    __tablename__ = "agent_config_revisions"
    __table_args__ = (
        UniqueConstraint("resource_type", "resource_id", "version_no", name="uq_agent_cfg_rev"),
        Index("ix_agent_cfg_rev_project_res", "project_id", "resource_type", "resource_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    resource_type: Mapped[str] = mapped_column(String(32), nullable=False)  # team / agent / skill
    resource_id: Mapped[int] = mapped_column(Integer, nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    change_note: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class SuperAgentTask(Base):
    """SuperAgent 协作任务聚合表（串联会话、父作业、团队快照、预算与页面上下文）。"""

    __tablename__ = "superagent_tasks"
    __table_args__ = (
        Index("ix_sa_tasks_project_phase", "project_id", "phase"),
        Index("ix_sa_tasks_project_creator", "project_id", "created_by"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    parent_job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True, index=True)
    team_id: Mapped[int | None] = mapped_column(ForeignKey("agent_teams.id", ondelete="SET NULL"), nullable=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    goal: Mapped[str] = mapped_column(Text, nullable=False, default="")
    mode: Mapped[str] = mapped_column(String(24), nullable=False, default="execute")  # auto / direct / execute / plan_first
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued", index=True)
    phase: Mapped[str] = mapped_column(String(32), nullable=False, default="planning")
    status_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    current_plan_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_concurrency: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    token_budget: Mapped[int] = mapped_column(Integer, nullable=False, default=120000)
    cost_budget_usd: Mapped[float] = mapped_column(Float, nullable=False, default=5.0)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=1800)
    max_rework_rounds: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    rework_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    page_context_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    context_refs_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    effective_team_snapshot_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    usage_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False, default="", index=True)
    planning_job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
    planning_attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    clarification_state_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class SuperAgentPlanRevision(Base):
    """结构化版本化 DAG 执行计划表（已运行节点禁止原地修改，修订递增版本号）。"""

    __tablename__ = "superagent_plan_revisions"
    __table_args__ = (
        UniqueConstraint("task_id", "version_no", name="uq_sa_plan_task_version"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("superagent_tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    goal: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="draft")  # draft / confirmed / superseded / rejected
    nodes_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    edges_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    validation_errors_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    created_by_role: Mapped[str] = mapped_column(String(32), nullable=False, default="planner")
    confirmed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    planning_job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    input_snapshot_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    lease_owner: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class SuperAgentWorkerRun(Base):
    """任务作用域一层动态 Worker 实例表（关联唯一 jobs.id，禁止递归派生）。"""

    __tablename__ = "superagent_worker_runs"
    __table_args__ = (
        Index("ix_sa_workers_task_node", "task_id", "node_key"),
        UniqueConstraint("task_id", "plan_version", "node_key", name="uq_sa_workers_task_plan_node"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("superagent_tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    plan_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    node_key: Mapped[str] = mapped_column(String(80), nullable=False)
    role_template: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True, index=True)
    agent_config_id: Mapped[int | None] = mapped_column(ForeignKey("agent_configs.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="queued", index=True)
    phase: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    status_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    depends_on_keys: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    input_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    output_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    output_schema_name: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    model_config_id: Mapped[int | None] = mapped_column(ForeignKey("model_configs.id", ondelete="SET NULL"), nullable=True)
    actual_model_name: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    actual_provider: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    token_budget: Mapped[int] = mapped_column(Integer, nullable=False, default=16000)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=300)
    usage_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    tool_calls_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    review_claim_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    review_lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class SuperAgentHumanRequest(Base):
    """持久化人工介入与 Inbox 待处理事项表（计划确认、信息补充、风险审批、产物审核）。"""

    __tablename__ = "superagent_human_requests"
    __table_args__ = (
        Index("ix_sa_human_req_project_status", "project_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("superagent_tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    worker_run_id: Mapped[int | None] = mapped_column(ForeignKey("superagent_worker_runs.id", ondelete="SET NULL"), nullable=True)
    approval_id: Mapped[int | None] = mapped_column(ForeignKey("agent_approvals.id", ondelete="SET NULL"), nullable=True)
    artifact_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    request_type: Mapped[str] = mapped_column(String(32), nullable=False)  # plan_confirm / missing_input / risk_approval / artifact_review
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    schema_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    payload_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    bound_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    impact_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    risk_level: Mapped[str] = mapped_column(String(24), nullable=False, default="medium")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending", index=True)
    response_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    requested_by_worker: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class SuperAgentArtifact(Base):
    """结构化草稿产物主表（支持 14 类业务产物、乐观锁防覆盖、Reviewer 复审与幂等入库）。"""

    __tablename__ = "superagent_artifacts"
    __table_args__ = (
        Index("ix_sa_artifacts_task_type", "task_id", "artifact_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("superagent_tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    worker_run_id: Mapped[int | None] = mapped_column(ForeignKey("superagent_worker_runs.id", ondelete="SET NULL"), nullable=True)
    artifact_type: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft", index=True)
    current_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    review_status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")  # pending / passed / needs_rework
    review_report_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    source_refs_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    committed_refs_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    idempotency_key: Mapped[str | None] = mapped_column(String(160), unique=True, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by_worker: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class SuperAgentArtifactRevision(Base):
    """结构化草稿产物修订表（人工编辑与 AI 独立建议分层存储，支持选择性采纳与回滚）。"""

    __tablename__ = "superagent_artifact_revisions"
    __table_args__ = (
        UniqueConstraint("artifact_id", "revision_no", name="uq_sa_artifact_rev"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    artifact_id: Mapped[int] = mapped_column(ForeignKey("superagent_artifacts.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    revision_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    author_type: Mapped[str] = mapped_column(String(24), nullable=False, default="worker")  # worker / reviewer / human
    author_label: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    author_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    base_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    diff_summary_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    is_suggestion: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class SuperAgentEvent(Base):
    """持久化唯一事件游标表（支撑 SSE Last-Event-ID 断线续传、快照对账与客户端去重）。"""

    __tablename__ = "superagent_events"
    __table_args__ = (
        Index("ix_sa_events_task_id", "task_id", "id"),
        Index("ix_sa_events_session_id", "session_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    task_id: Mapped[int | None] = mapped_column(ForeignKey("superagent_tasks.id", ondelete="CASCADE"), nullable=True)
    session_id: Mapped[int | None] = mapped_column(ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=True)
    worker_run_id: Mapped[int | None] = mapped_column(ForeignKey("superagent_worker_runs.id", ondelete="SET NULL"), nullable=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
    event_family: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    payload_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    trace_id: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    attempt_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    plan_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    job_event_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
