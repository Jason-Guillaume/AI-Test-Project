"""平台原生本地项目与自动化流水线 ORM 模型。

彻底移除 Jenkins / Dagu / 云效等外部 CI Provider 与连接配置；
所有流水线执行均在受控本地工作区运行，并统一关联唯一 Job / TestRun / TestResult / Artifact。
"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class LocalProject(Base):
    """授权本地项目工作区注册表（本地构建与测试的核心执行对象）。"""

    __tablename__ = "local_projects"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_local_projects_project_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    root_path: Mapped[str] = mapped_column(String(600), nullable=False)
    default_branch: Mapped[str] = mapped_column(String(120), nullable=False, default="main")
    remote_git_url: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    detected_profile: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)  # languages/deps/build_tools/test_frameworks
    env_vars: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)  # 普通环境变量
    secret_env_encrypted: Mapped[str] = mapped_column(Text, nullable=False, default="")  # 加密敏感环境变量 JSON
    runtime_config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)  # python_bin/node_bin/network_policy/use_temp_dir
    artifact_globs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class GitRepository(Base):
    """可选远端 Git 代码来源表（仅作为代码同步来源，不属于外部 CI 平台）。"""

    __tablename__ = "git_repositories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    repo_url: Mapped[str] = mapped_column(String(500), nullable=False)
    default_branch: Mapped[str] = mapped_column(String(120), nullable=False, default="main")
    credential_id: Mapped[int | None] = mapped_column(ForeignKey("credentials.id", ondelete="SET NULL"), nullable=True)
    cached_branches: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class Pipeline(Base):
    """平台原生本地流水线定义表（支持草稿、版本发布、DAG 编排与按需定时触发）。"""

    __tablename__ = "pipelines"
    __table_args__ = (
        Index("ix_pipelines_project_status", "project_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    local_project_id: Mapped[int | None] = mapped_column(ForeignKey("local_projects.id", ondelete="SET NULL"), nullable=True, index=True)
    repository_id: Mapped[int | None] = mapped_column(ForeignKey("git_repositories.id", ondelete="SET NULL"), nullable=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="draft", index=True)  # draft/published/archived
    current_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    published_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    definition_format: Mapped[str] = mapped_column(String(24), nullable=False, default="yaml")  # yaml/taskfile/json
    definition_yaml: Mapped[str] = mapped_column(Text, nullable=False, default="")
    definition_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    default_params: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    fail_fast: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=600)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_idempotent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    require_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    schedule_cron: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    schedule_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    schedule_timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="UTC")
    schedule_branch: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    schedule_environment_id: Mapped[int | None] = mapped_column(
        ForeignKey("environments.id", ondelete="SET NULL"), nullable=True
    )
    schedule_overlap_policy: Mapped[str] = mapped_column(String(24), nullable=False, default="skip")  # skip/queue
    schedule_misfire_grace_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=300)
    schedule_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    schedule_last_triggered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    schedule_last_skip_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    schedule_service_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    notify_webhook_url: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    notify_channel_id: Mapped[int | None] = mapped_column(
        ForeignKey("notification_channels.id", ondelete="SET NULL"), nullable=True
    )
    notify_on_events: Mapped[list] = mapped_column(JSONB, nullable=False, default=lambda: ["succeeded", "failed", "timed_out"])
    notify_mention_all: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    report_share_ttl_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=168)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class PipelineVersion(Base):
    """流水线不可变版本快照表（记录草稿校验与每次正式发布版本）。"""

    __tablename__ = "pipeline_versions"
    __table_args__ = (
        UniqueConstraint("pipeline_id", "version_number", name="uq_pipeline_version_num"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pipeline_id: Mapped[int] = mapped_column(ForeignKey("pipelines.id", ondelete="CASCADE"), nullable=False, index=True)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="draft")  # draft/published
    definition_format: Mapped[str] = mapped_column(String(24), nullable=False, default="yaml")
    definition_yaml: Mapped[str] = mapped_column(Text, nullable=False, default="")
    definition_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    change_note: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class PipelineRun(Base):
    """流水线历史执行记录表（严格绑定唯一 jobs.id 与 test_runs.id）。"""

    __tablename__ = "pipeline_runs"
    __table_args__ = (
        Index("ix_pipeline_runs_pipeline_created", "pipeline_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    pipeline_id: Mapped[int] = mapped_column(ForeignKey("pipelines.id", ondelete="CASCADE"), nullable=False, index=True)
    local_project_id: Mapped[int | None] = mapped_column(ForeignKey("local_projects.id", ondelete="SET NULL"), nullable=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    test_run_id: Mapped[int] = mapped_column(ForeignKey("test_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    trigger_source: Mapped[str] = mapped_column(String(24), nullable=False, default="manual")  # manual/agent/schedule/rerun
    parent_run_id: Mapped[int | None] = mapped_column(ForeignKey("pipeline_runs.id", ondelete="SET NULL"), nullable=True)
    branch: Mapped[str] = mapped_column(String(120), nullable=False, default="main")
    environment_id: Mapped[int | None] = mapped_column(
        ForeignKey("environments.id", ondelete="SET NULL"), nullable=True
    )
    repository_id: Mapped[int | None] = mapped_column(
        ForeignKey("git_repositories.id", ondelete="SET NULL"), nullable=True
    )
    requested_commit_sha: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    resolved_commit_sha: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    schedule_occurrence_key: Mapped[str | None] = mapped_column(String(200), nullable=True, unique=True, index=True)
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    params_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    workspace_run_dir: Mapped[str] = mapped_column(String(600), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="queued", index=True)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    log_artifact_id: Mapped[int | None] = mapped_column(ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True)
    allure_artifact_id: Mapped[int | None] = mapped_column(ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True)
    allure_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("allure_report_versions.id", ondelete="SET NULL"), nullable=True
    )
    allure_report_status: Mapped[str] = mapped_column(String(24), nullable=False, default="")
    allure_report_error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    report_id: Mapped[int | None] = mapped_column(ForeignKey("reports.id", ondelete="SET NULL"), nullable=True)
    report_share_id: Mapped[int | None] = mapped_column(
        ForeignKey("public_reports.id", ondelete="SET NULL"), nullable=True
    )
    canonical_summary_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    triggered_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class PipelineStepRun(Base):
    """流水线单步骤真实执行明细表（真实退出码、耗时、PID、日志产物与输出变量）。"""

    __tablename__ = "pipeline_step_runs"
    __table_args__ = (
        Index("ix_pipeline_step_runs_run_step", "pipeline_run_id", "step_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pipeline_run_id: Mapped[int] = mapped_column(ForeignKey("pipeline_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    step_key: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    command: Mapped[str] = mapped_column(Text, nullable=False, default="")
    depends_on: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="queued")  # queued/running/succeeded/failed/skipped/cancelled/timed_out
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    log_storage_path: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    log_artifact_id: Mapped[int | None] = mapped_column(ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True)
    attempts: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default="[]")
    output_vars: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class ScriptFileRevision(Base):
    """自动化脚本工作区文件版本快照表（支撑历史版本对比与一键回滚）。"""

    __tablename__ = "script_file_revisions"
    __table_args__ = (
        Index("ix_script_file_rev_lookup", "local_project_id", "rel_path", "revision_no"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    local_project_id: Mapped[int] = mapped_column(ForeignKey("local_projects.id", ondelete="CASCADE"), nullable=False, index=True)
    rel_path: Mapped[str] = mapped_column(String(500), nullable=False)
    revision_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    content_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    author_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    change_note: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class PipelineScheduleEvent(Base):
    """流水线定时调度触发/跳过/错过审计记录表（提供可观测原因与防重复凭据）。"""

    __tablename__ = "pipeline_schedule_events"
    __table_args__ = (
        Index("ix_pipeline_schedule_events_pipeline_created", "pipeline_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    pipeline_id: Mapped[int] = mapped_column(ForeignKey("pipelines.id", ondelete="CASCADE"), nullable=False, index=True)
    occurrence_key: Mapped[str] = mapped_column(String(200), nullable=False, unique=True, index=True)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False, index=True)  # triggered/skipped_overlap/skipped_unauthorized/skipped_unpublished/missed/failed
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    pipeline_run_id: Mapped[int | None] = mapped_column(ForeignKey("pipeline_runs.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
