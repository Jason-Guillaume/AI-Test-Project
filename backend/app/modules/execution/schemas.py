"""统一执行与产物协议 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class JobSubmitRequest(BaseModel):
    """提交统一调度任务请求体。"""

    job_type: str = Field(..., min_length=1, max_length=40)
    payload: dict[str, Any] = Field(default_factory=dict)
    priority: int = Field(default=50, ge=1, le=100)
    concurrency_key: str = Field(default="", max_length=120)
    depends_on_job_ids: list[int] = Field(default_factory=list)
    idempotency_key: str | None = Field(default=None, max_length=120)
    is_idempotent: bool = True
    max_retries: int = Field(default=0, ge=0, le=5)
    timeout_seconds: int = Field(default=300, ge=1, le=7200)
    lease_seconds: int = Field(default=60, ge=5, le=600)
    require_approval: bool = False


class JobApprovalRequest(BaseModel):
    """人工审批待确认任务请求体。"""

    decision: Literal["approve", "reject"]
    comment: str = Field(default="", max_length=500)


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int
    project_id: int
    parent_job_id: int | None = None
    root_job_id: int | None = None
    job_type: str
    status: str
    phase: str = "queued"
    status_reason: str = ""
    pause_requested: bool = False
    role_name: str = ""
    attempt_no: int = 1
    effective_config_json: dict[str, Any] = Field(default_factory=dict)
    usage_json: dict[str, Any] = Field(default_factory=dict)
    priority: int = 50
    concurrency_key: str = ""
    depends_on_job_ids: list[int] = Field(default_factory=list)
    idempotency_key: str | None = None
    is_idempotent: bool
    max_retries: int
    retry_count: int
    timeout_seconds: int
    lease_seconds: int = 60
    worker_id: str = ""
    pid: int | None = None
    heartbeat_at: datetime | None = None
    lease_expires_at: datetime | None = None
    cancel_requested: bool = False
    require_approval: bool = False
    approval_status: str = "none"
    approved_by: int | None = None
    approved_at: datetime | None = None
    approval_comment: str = ""
    result_summary: dict[str, Any] = Field(default_factory=dict)
    progress: int
    error_message: str
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime
    updated_at: datetime | None = None


class JobEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    job_id: int
    project_id: int
    event_type: str
    message: str
    progress: int | None = None
    data_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class ProjectQuotaUpdate(BaseModel):
    max_concurrent_jobs: int = Field(default=4, ge=1, le=64)
    max_daily_jobs: int = Field(default=500, ge=1, le=50000)
    max_timeout_seconds: int = Field(default=3600, ge=10, le=14400)
    max_memory_mb: int = Field(default=2048, ge=128, le=65536)
    max_cpu_seconds: int = Field(default=1800, ge=10, le=14400)


class ProjectQuotaOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    project_id: int
    max_concurrent_jobs: int
    max_daily_jobs: int
    max_timeout_seconds: int
    max_memory_mb: int
    max_cpu_seconds: int
    updated_at: datetime | None = None


class TestRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    job_id: int | None = None
    plan_id: int | None = None
    suite_id: int | None = None
    environment_id: int | None = None
    run_type: str
    name: str
    status: str
    total_count: int
    passed_count: int
    failed_count: int
    blocked_count: int = 0
    skipped_count: int
    cancelled_count: int = 0
    unexecuted_count: int = 0
    duration_ms: int
    version: int = 1
    current_report_id: int | None = None
    amended_at: datetime | None = None
    summary_json: dict
    started_at: datetime
    finished_at: datetime | None = None
    created_at: datetime


class TestResultOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    run_id: int
    project_id: int
    case_id: int | None = None
    case_title: str
    status: str
    duration_ms: int
    actual_result: str
    error_message: str
    step_logs: list
    metrics_json: dict
    automation_test_id: int | None = None
    attempt_no: int = 1
    is_final: bool = True
    version: int = 1
    executed_by: int | None = None
    created_at: datetime


class ArtifactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    run_id: int | None = None
    result_id: int | None = None
    kind: str
    name: str
    content_type: str
    size_bytes: int
    sha256: str
    created_at: datetime
