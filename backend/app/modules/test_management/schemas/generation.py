"""用例/测试点生成批次、草稿与审核入库闭环 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class GenerationDraftInput(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    payload: dict[str, Any] = Field(default_factory=dict)


class CaseGenerationBatchCreate(BaseModel):
    requirement_id: int | None = None
    scope_id: int | None = None
    strategy_id: int | None = None
    target_type: Literal["test_point", "test_case"] = "test_case"
    source_type: Literal["requirement", "api", "knowledge", "agent"] = "agent"
    source_summary: str = ""
    knowledge_refs: list[dict[str, Any]] = Field(default_factory=list)
    agent_session_id: int | None = None
    drafts: list[GenerationDraftInput] = Field(..., min_length=1)


class CaseGenerationDraftOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    batch_id: int
    project_id: int
    draft_type: str
    title: str
    payload: dict[str, Any]
    review_status: str
    review_comment: str
    reviewed_by: int | None = None
    reviewed_at: datetime | None = None
    duplicate_case_id: int | None = None
    duplicate_point_id: int | None = None
    similarity_score: float
    committed_point_id: int | None = None
    committed_case_id: int | None = None
    committed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class CaseGenerationBatchOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    requirement_id: int | None = None
    scope_id: int | None = None
    strategy_id: int | None = None
    target_type: str
    source_type: str
    source_summary: str
    knowledge_refs: list[dict[str, Any]]
    agent_session_id: int | None = None
    status: str
    total_count: int
    accepted_count: int
    rejected_count: int
    committed_count: int
    created_by: int | None = None
    created_at: datetime
    updated_at: datetime


class CaseGenerationBatchDetailOut(CaseGenerationBatchOut):
    drafts: list[CaseGenerationDraftOut] = Field(default_factory=list)


class DraftReviewAction(BaseModel):
    draft_id: int
    decision: Literal["accepted", "rejected", "modified"]
    comment: str = ""
    title: str | None = Field(default=None, min_length=1, max_length=255)
    payload: dict[str, Any] | None = None


class BatchReviewRequest(BaseModel):
    actions: list[DraftReviewAction] = Field(..., min_length=1)


class BatchCommitRequest(BaseModel):
    draft_ids: list[int] | None = None
    default_suite_id: int | None = None
    skip_duplicates: bool = True


class BatchCommitOut(BaseModel):
    batch_id: int
    committed_count: int
    skipped_count: int
    created_point_ids: list[int] = Field(default_factory=list)
    created_case_ids: list[int] = Field(default_factory=list)
    skipped_details: list[dict[str, Any]] = Field(default_factory=list)
