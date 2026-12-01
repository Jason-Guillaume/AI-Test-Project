"""统一执行与产物协议 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from pydantic import BaseModel, ConfigDict


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int
    project_id: int
    job_type: str
    status: str
    idempotency_key: str | None = None
    is_idempotent: bool
    max_retries: int
    retry_count: int
    timeout_seconds: int
    progress: int
    error_message: str
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime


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
