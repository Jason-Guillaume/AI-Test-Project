"""统一测试报告、Allure 报告中心与 JUnit XML 导入 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

UnifiedReportType = Literal[
    "manual",
    "api",
    "scenario",
    "ui",
    "local_pipeline",
    "security",
    "plan",
    "case_run",
    "ci",
]


class ReportCreateFromRunRequest(BaseModel):
    run_id: int
    report_type: UnifiedReportType | None = None
    title: str | None = Field(default=None, max_length=255)


class ReportOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    run_id: int | None = None
    report_type: str
    title: str
    revision_no: int = 1
    is_current: bool = True
    supersedes_report_id: int | None = None
    publication_status: str = "published"
    amendment_reason: str = ""
    amended_at: datetime | None = None
    summary_json: dict[str, Any]
    allure_artifact_id: int | None = None
    created_at: datetime


class ReportEvidenceItem(BaseModel):
    artifact_id: int
    kind: str
    name: str
    content_type: str
    size_bytes: int
    result_id: int | None = None


class ReportResultItem(BaseModel):
    id: int
    case_id: int | None = None
    case_title: str
    status: str
    duration_ms: int
    actual_result: str
    error_message: str
    step_logs: list[Any]
    metrics_json: dict[str, Any]


class ReportDetailOut(BaseModel):
    report: ReportOut
    run_status: str
    revision_no: int = 1
    is_current: bool = True
    supersedes_report_id: int | None = None
    current_report_id: int | None = None
    publication_status: str = "published"
    amendment_reason: str = ""
    original_finished_at: datetime | None = None
    amended_at: datetime | None = None
    total_count: int
    executed_count: int
    passed_count: int
    failed_count: int
    blocked_count: int
    skipped_count: int
    cancelled_count: int
    unexecuted_count: int
    duration_ms: int
    pass_rate: float
    failure_reasons: list[dict[str, Any]]
    results: list[ReportResultItem]
    evidences: list[ReportEvidenceItem]
    allure_versions: list[AllureVersionOut] = Field(default_factory=list)


class PublicReportCreate(BaseModel):
    expires_hours: int = Field(default=72, ge=1, le=720)


class PublicReportOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    report_id: int
    share_token: str
    expires_at: datetime
    revoked_at: datetime | None = None
    access_count: int = 0
    last_accessed_at: datetime | None = None
    created_at: datetime


class PublicReportListItemOut(PublicReportOut):
    """项目公开报告分享管理列表项（附带关联报告标题与有效性摘要）。"""

    report_title: str = ""
    report_type: str = ""
    is_expired: bool = False
    is_revoked: bool = False


class ReportTrendPoint(BaseModel):
    run_id: int
    name: str
    run_type: str
    status: str
    pass_rate: float
    total_count: int
    passed_count: int
    failed_count: int
    blocked_count: int
    skipped_count: int
    cancelled_count: int
    duration_ms: int
    created_at: datetime


class AllureVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    report_id: int | None = None
    run_id: int | None = None
    pipeline_id: int | None = None
    environment_id: int | None = None
    version_no: int
    source_type: str
    results_artifact_id: int | None = None
    bundle_artifact_id: int | None = None
    entry_file: str
    summary_json: dict[str, Any]
    size_bytes: int
    is_cleaned: bool
    cleaned_at: datetime | None = None
    created_at: datetime
    report_title: str = ""
    view_url: str = ""
    share_token: str | None = None
    share_url: str | None = None
    share_expires_at: datetime | None = None


class AllureCleanupRequest(BaseModel):
    keep_latest_versions: int = Field(default=5, ge=0, le=100)
    older_than_days: int = Field(default=0, ge=0, le=3650)


class AllureCleanupResult(BaseModel):
    cleaned_versions: int
    freed_bytes: int


class JUnitImportFailureDetail(BaseModel):
    case_title: str
    status: str
    error_message: str
    duration_ms: int


class JUnitImportResponse(BaseModel):
    idempotent_reused: bool
    idempotency_key: str
    run_id: int
    report_id: int
    run_status: str
    total_count: int
    passed_count: int
    failed_count: int
    blocked_count: int
    skipped_count: int
    cancelled_count: int
    duration_ms: int
    pass_rate: float
    failures: list[JUnitImportFailureDetail]
