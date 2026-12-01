"""统一回收站与永久删除审批 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class RecycleBinRecordOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int
    project_id: int
    resource_type: str
    resource_id: int
    resource_key: str
    resource_name: str
    deleted_by: int | None = None
    deleted_by_name: str
    delete_source: str
    delete_reason: str
    snapshot_json: dict[str, Any]
    status: str
    deleted_at: datetime
    restored_at: datetime | None = None
    purged_at: datetime | None = None
    retention_expires_at: datetime


class RecycleBatchRestoreRequest(BaseModel):
    record_ids: list[int] = Field(..., min_length=1, max_length=200)
    conflict_strategy: Literal["reject", "rename"] = "reject"


class RecycleRestoreItemResult(BaseModel):
    record_id: int
    resource_type: str
    resource_id: int
    restored: bool
    conflict_reason: str = ""
    renamed_key: str = ""


class RecycleBatchRestoreResponse(BaseModel):
    restored_count: int
    conflict_count: int
    results: list[RecycleRestoreItemResult]


class RecyclePurgeRequestCreate(BaseModel):
    reason: str = Field(..., min_length=2, max_length=255)


class RecyclePurgeReviewDecision(BaseModel):
    approve: bool = True
    comment: str = Field(default="", max_length=255)


class RecyclePurgeApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    record_id: int
    requested_by: int | None = None
    requested_by_name: str
    request_reason: str
    status: str
    reviewed_by: int | None = None
    reviewed_by_name: str
    review_comment: str
    created_at: datetime
    reviewed_at: datetime | None = None


class RecycleCleanupPolicyRequest(BaseModel):
    retention_days: int = Field(default=30, ge=0, le=3650)
    resource_type: str | None = None
    dry_run: bool = False


class RecycleCleanupResult(BaseModel):
    matched_count: int
    purged_count: int
    skipped_blocked_count: int
    dry_run: bool
    skipped_reasons: list[str]
