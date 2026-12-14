"""平台原生本地项目与自动化流水线 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class LocalProjectCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    root_path: str = Field(..., min_length=1, max_length=600)
    default_branch: str = Field(default="main", max_length=120)
    remote_git_url: str = Field(default="", max_length=500)
    env_vars: dict[str, str] = Field(default_factory=dict)
    secret_env_vars: dict[str, str] = Field(default_factory=dict)
    runtime_config: dict[str, Any] = Field(default_factory=dict)
    artifact_globs: list[str] = Field(default_factory=list)
    description: str = ""


class LocalProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    default_branch: str | None = Field(default=None, max_length=120)
    remote_git_url: str | None = Field(default=None, max_length=500)
    env_vars: dict[str, str] | None = None
    secret_env_vars: dict[str, str] | None = None
    runtime_config: dict[str, Any] | None = None
    artifact_globs: list[str] | None = None
    description: str | None = None


class LocalProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    root_path: str
    default_branch: str
    remote_git_url: str
    detected_profile: dict[str, Any]
    env_vars: dict[str, Any]
    secret_env_keys: list[str] = Field(default_factory=list)
    runtime_config: dict[str, Any]
    artifact_globs: list[str]
    description: str
    created_at: datetime
    updated_at: datetime


class GitRepoCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    repo_url: str = Field(..., min_length=1, max_length=500)
    default_branch: str = "main"
    credential_id: int | None = None


class GitRepoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    repo_url: str
    default_branch: str
    cached_branches: list[str]
    created_at: datetime


class PipelineStepSpec(BaseModel):
    """单个流水线步骤定义。"""

    id: str = Field(..., min_length=1, max_length=80)
    name: str = Field(default="", max_length=160)
    command: str | list[str]
    depends_on: list[str] = Field(default_factory=list)
    working_dir: str = ""
    env: dict[str, str] = Field(default_factory=dict)
    condition: str = "on_success"  # on_success / always / on_failure / 安全表达式
    timeout_seconds: int | None = Field(default=None, ge=1, le=7200)
    retries: int = Field(default=0, ge=0, le=3)
    allow_failure: bool = False
    artifact_globs: list[str] = Field(default_factory=list)
    junit_xml_paths: list[str] = Field(default_factory=list)
    allure_results_dir: str = ""


class PipelineCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    local_project_id: int | None = None
    repository_id: int | None = None
    definition_format: Literal["yaml", "taskfile", "json"] = "yaml"
    definition_yaml: str = ""
    definition_json: dict[str, Any] = Field(default_factory=dict)
    default_params: dict[str, Any] = Field(default_factory=dict)
    fail_fast: bool = True
    timeout_seconds: int = Field(default=1800, ge=1, le=7200)
    max_retries: int = Field(default=0, ge=0, le=5)
    is_idempotent: bool = True
    require_approval: bool = False
    schedule_cron: str = ""
    schedule_enabled: bool = False
    schedule_timezone: str = "Asia/Shanghai"
    schedule_branch: str = ""
    schedule_environment_id: int | None = None
    schedule_overlap_policy: Literal["skip", "queue"] = "skip"
    schedule_misfire_grace_seconds: int = Field(default=300, ge=10, le=3600)
    schedule_service_user_id: int | None = None
    notify_webhook_url: str = ""
    notify_channel_id: int | None = None
    notify_on_events: list[str] = Field(default_factory=lambda: ["succeeded", "failed", "timed_out"])
    notify_mention_all: bool = False
    report_share_ttl_hours: int = Field(default=168, ge=1, le=24 * 90)
    description: str = ""


class PipelineUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    local_project_id: int | None = None
    repository_id: int | None = None
    definition_format: Literal["yaml", "taskfile", "json"] | None = None
    definition_yaml: str | None = None
    definition_json: dict[str, Any] | None = None
    default_params: dict[str, Any] | None = None
    fail_fast: bool | None = None
    timeout_seconds: int | None = Field(default=None, ge=1, le=7200)
    max_retries: int | None = Field(default=None, ge=0, le=5)
    is_idempotent: bool | None = None
    require_approval: bool | None = None
    schedule_cron: str | None = None
    schedule_enabled: bool | None = None
    schedule_timezone: str | None = None
    schedule_branch: str | None = None
    schedule_environment_id: int | None = None
    schedule_overlap_policy: Literal["skip", "queue"] | None = None
    schedule_misfire_grace_seconds: int | None = Field(default=None, ge=10, le=3600)
    schedule_service_user_id: int | None = None
    notify_webhook_url: str | None = None
    notify_channel_id: int | None = None
    notify_on_events: list[str] | None = None
    notify_mention_all: bool | None = None
    report_share_ttl_hours: int | None = Field(default=None, ge=1, le=24 * 90)
    description: str | None = None
    change_note: str = ""


class PipelinePublishRequest(BaseModel):
    change_note: str = Field(default="", max_length=300)


class PipelineValidateResponse(BaseModel):
    valid: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    layers: list[list[str]] = Field(default_factory=list)
    step_count: int = 0
    requires_approval: bool = False


class PipelineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    local_project_id: int | None = None
    repository_id: int | None = None
    name: str
    status: str
    current_version: int
    published_version: int | None = None
    definition_format: str
    definition_yaml: str
    definition_json: dict[str, Any]
    default_params: dict[str, Any]
    fail_fast: bool
    timeout_seconds: int
    max_retries: int
    is_idempotent: bool
    require_approval: bool
    schedule_cron: str
    schedule_enabled: bool
    schedule_timezone: str = "UTC"
    schedule_branch: str = ""
    schedule_environment_id: int | None = None
    schedule_overlap_policy: str = "skip"
    schedule_misfire_grace_seconds: int = 300
    schedule_revision: int = 1
    schedule_last_triggered_at: datetime | None = None
    schedule_last_skip_reason: str = ""
    schedule_service_user_id: int | None = None
    archived_at: datetime | None = None
    next_scheduled_run_at: datetime | None = None
    notify_channel_id: int | None = None
    notify_on_events: list[str] = Field(default_factory=list)
    notify_mention_all: bool = False
    report_share_ttl_hours: int = 168
    description: str
    created_at: datetime
    updated_at: datetime


class PipelineVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    pipeline_id: int
    version_number: int
    status: str
    definition_format: str
    change_note: str
    published_at: datetime | None = None
    created_at: datetime


class PipelineTriggerRequest(BaseModel):
    branch: str = ""
    environment_id: int | None = None
    requested_commit_sha: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    trigger_source: Literal["manual", "agent", "schedule"] = "manual"
    priority: int = Field(default=50, ge=1, le=100)
    idempotency_key: str | None = None
    schedule_occurrence_key: str | None = None
    scheduled_for: datetime | None = None
    depends_on_job_ids: list[int] = Field(default_factory=list)
    use_draft: bool = False


class PipelineRerunRequest(BaseModel):
    params: dict[str, Any] = Field(default_factory=dict)
    priority: int = Field(default=50, ge=1, le=100)
    use_latest_commit: bool = False


class PipelineScheduleEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    pipeline_id: int
    occurrence_key: str
    scheduled_for: datetime
    outcome: str
    reason: str
    pipeline_run_id: int | None = None
    created_at: datetime


class CronPreviewRequest(BaseModel):
    cron: str = Field(..., min_length=1, max_length=120)
    timezone: str = Field(default="Asia/Shanghai", max_length=64)
    count: int = Field(default=5, ge=1, le=20)


class CronPreviewOccurrence(BaseModel):
    local: str
    utc: str


class CronPreviewResponse(BaseModel):
    valid: bool
    timezone: str
    occurrences: list[CronPreviewOccurrence] = Field(default_factory=list)
    error: str = ""


class RunnerPreflightOut(BaseModel):
    ready: bool
    missing: list[str] = Field(default_factory=list)
    versions: dict[str, str] = Field(default_factory=dict)
    checks: list[dict[str, Any]] = Field(default_factory=list)


class PipelineAttemptOut(BaseModel):
    """外部可见的尝试摘要，排除实际存储路径。"""

    attempt: int
    status: str
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int | None = None
    exit_code: int | None = None
    error_message: str | None = None
    retry_reason: str | None = None
    log_artifact_id: int | None = None
    size_bytes: int | None = None
    sha256: str | None = None
    truncated: bool = False


class PipelineStepRunOut(BaseModel):
    attempts: list[PipelineAttemptOut] = Field(default_factory=list)
    model_config = ConfigDict(from_attributes=True)

    id: int
    pipeline_run_id: int
    step_key: str
    name: str
    command: str
    depends_on: list[str]
    status: str
    exit_code: int | None = None
    pid: int | None = None
    duration_ms: int
    log_artifact_id: int | None = None
    output_vars: dict[str, Any]
    error_message: str
    started_at: datetime | None = None
    finished_at: datetime | None = None


class PipelineRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    pipeline_id: int
    pipeline_name: str = ""
    local_project_id: int | None = None
    job_id: int
    test_run_id: int
    version_number: int
    trigger_source: str
    parent_run_id: int | None = None
    branch: str
    environment_id: int | None = None
    repository_id: int | None = None
    requested_commit_sha: str = ""
    resolved_commit_sha: str = ""
    schedule_occurrence_key: str | None = None
    scheduled_for: datetime | None = None
    params_json: dict[str, Any]
    status: str
    duration_ms: int
    log_artifact_id: int | None = None
    allure_artifact_id: int | None = None
    allure_version_id: int | None = None
    allure_report_status: str = ""
    allure_report_error: str = ""
    report_id: int | None = None
    report_share_id: int | None = None
    canonical_summary_json: dict[str, Any] = Field(default_factory=dict)
    error_message: str
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime
    steps: list[PipelineStepRunOut] = Field(default_factory=list)


class LogPageOut(BaseModel):
    offset: int
    next_offset: int
    total_bytes: int
    has_more: bool
    content: str


from app.modules.automation.script_schemas import (  # noqa: E402, F401
    ScriptFileContentOut,
    ScriptFileDeleteOut,
    ScriptFileDiffOut,
    ScriptFileNode,
    ScriptFileRenameOut,
    ScriptFileRenameRequest,
    ScriptFileRevisionOut,
    ScriptFileRollbackRequest,
    ScriptFileSaveOut,
    ScriptFileSaveRequest,
    ScriptRunOut,
    ScriptRunRequest,
    ScriptSearchMatchOut,
    ScriptSearchOut,
)
