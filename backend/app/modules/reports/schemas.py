"""报告中心与公开分享报告 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ReportOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    run_id: int | None = None
    report_type: str
    title: str
    summary_json: dict[str, Any]
    allure_artifact_id: int | None = None
    created_at: datetime


class PublicReportCreate(BaseModel):
    expires_hours: int = Field(default=72, ge=1, le=720)


class PublicReportOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    report_id: int
    share_token: str
    expires_at: datetime
    revoked_at: datetime | None = None
    created_at: datetime


class ReportTrendPoint(BaseModel):
    run_id: int
    name: str
    run_type: str
    pass_rate: float
    total_count: int
    failed_count: int
    created_at: datetime
