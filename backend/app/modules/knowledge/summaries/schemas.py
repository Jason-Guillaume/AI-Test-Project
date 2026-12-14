"""知识中心证据摘要运行时 Pydantic 契约与接口模型。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SummaryScopeType = Literal["section", "document", "topic", "base"]
SummaryGenerationStatus = Literal[
    "not_generated",
    "queued",
    "running",
    "ready",
    "partial",
    "failed",
    "cancelled",
    "stale",
]
SummaryReviewStatus = Literal["not_reviewed", "approved", "rejected"]
SummaryReviewDecision = Literal["approved", "rejected"]


class EvidenceAnchor(BaseModel):
    """原文证据锚点契约（unicode_codepoint_v1 坐标系）。"""

    evidence_id: str = Field(..., min_length=1, max_length=64)
    document_id: int
    document_version: int = 1
    content_hash: str = ""
    projection_revision: str = ""
    section_id: int | None = None
    block_id: str = ""
    start_offset: int = Field(default=0, ge=0)
    end_offset: int = Field(default=0, ge=0)
    coord_system: Literal["unicode_codepoint_v1"] = "unicode_codepoint_v1"
    page_number: int | None = None
    excerpt_hash: str = ""
    chunk_ids: list[int] = Field(default_factory=list)
    excerpt: str = ""


class CitedFactItem(BaseModel):
    """带证据引用的事实、规则或约束条目。"""

    text: str = Field(..., min_length=1, max_length=1200)
    evidence_ids: list[str] = Field(default_factory=list)


class TermItem(BaseModel):
    """带证据引用的领域术语定义条目。"""

    term: str = Field(..., min_length=1, max_length=160)
    definition: str = Field(..., min_length=1, max_length=800)
    evidence_ids: list[str] = Field(default_factory=list)


class StatedFlowItem(BaseModel):
    """带证据引用的原文流程条目。"""

    name: str = Field(..., min_length=1, max_length=200)
    steps: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class TestSuggestionItem(BaseModel):
    """基于证据的测试建议（显式标注为 inference，严禁与原文事实混淆）。"""

    kind: Literal["inference"] = "inference"
    title: str = Field(..., min_length=1, max_length=240)
    rationale: str = Field(..., min_length=1, max_length=1200)
    evidence_ids: list[str] = Field(default_factory=list)


class CoverageInfo(BaseModel):
    """摘要覆盖度与分片失败披露信息。"""

    processed: int = Field(default=0, ge=0)
    total: int = Field(default=0, ge=0)
    is_partial: bool = False
    failed_units: list[str] = Field(default_factory=list)


class SummaryPayload(BaseModel):
    """版本化摘要结构化载荷（schema_version=1）。"""

    schema_version: Literal[1] = 1
    abstract: str = Field(..., min_length=1, max_length=3000)
    source_facts: list[CitedFactItem] = Field(default_factory=list)
    source_rules: list[CitedFactItem] = Field(default_factory=list)
    source_constraints: list[CitedFactItem] = Field(default_factory=list)
    terms: list[TermItem] = Field(default_factory=list)
    stated_flows: list[StatedFlowItem] = Field(default_factory=list)
    test_suggestions: list[TestSuggestionItem] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    coverage: CoverageInfo = Field(default_factory=CoverageInfo)
    is_extractive_fallback: bool = False
    evidence_anchors: dict[str, dict[str, Any]] = Field(default_factory=dict)


class SummaryJobPreviewRequest(BaseModel):
    """摘要任务预览与预算估算请求（零模型调用）。"""

    scope_type: SummaryScopeType
    knowledge_base_id: int | None = None
    document_id: int | None = None
    document_ids: list[int] = Field(default_factory=list)
    section_id: int | None = None
    topic_key: str | None = Field(default=None, max_length=120)
    category: str | None = Field(default=None, max_length=64)
    model_config_id: int | None = None
    max_batch_documents: int = Field(default=20, ge=1, le=50)


class SummaryJobPreviewOut(BaseModel):
    """摘要任务预览结果（范围统计、Token 估算与模型可用性）。"""

    scope_type: str
    scope_key: str
    document_count: int
    section_count: int
    estimated_input_tokens: int
    max_batch_documents: int
    truncated_document_count: int = 0
    manifest_digest: str
    model_available: bool
    model_name: str = ""
    model_fingerprint: str = ""
    will_use_extractive_fallback: bool = False
    warnings: list[str] = Field(default_factory=list)


class SummaryJobCreateRequest(SummaryJobPreviewRequest):
    """提交摘要生成后台任务请求。"""

    force_regenerate: bool = False
    allow_extractive_fallback: bool = True
    idempotency_key: str | None = Field(default=None, max_length=120)


class SummaryJobOut(BaseModel):
    """摘要后台任务状态、覆盖度与脱敏用量视图。"""

    job_id: int
    project_id: int
    status: str
    phase: str = ""
    progress: int = 0
    deduplicated: bool = False
    summary_ids: list[int] = Field(default_factory=list)
    coverage_processed: int = 0
    coverage_total: int = 0
    error_message: str = ""
    usage: dict[str, Any] = Field(default_factory=dict)
    result_summary: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class SummaryReviewRequest(BaseModel):
    """摘要人工审核请求（乐观锁防并发覆盖）。"""

    decision: SummaryReviewDecision
    comment: str = Field(default="", max_length=1000)
    expected_review_revision: int = Field(..., ge=1)


class KnowledgeSummaryOut(BaseModel):
    """不可变摘要修订对外响应模型。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    knowledge_base_id: int | None
    scope_type: str
    scope_key: str
    document_id: int | None
    document_version: int | None
    section_id: int | None
    projection_revision: str
    revision_number: int
    is_current: bool
    supersedes_summary_id: int | None
    input_manifest_hash: str
    prompt_version: str
    output_schema_version: int
    model_config_id: int | None
    model_fingerprint: str
    generation_status: str
    stale_reason: str
    failure_category: str
    failure_message: str
    summary_json: dict[str, Any]
    summary_text: str
    coverage_processed: int
    coverage_total: int
    job_id: int | None
    review_status: str
    reviewed_by: int | None
    reviewed_at: datetime | None
    review_comment: str
    review_revision: int
    usage_json: dict[str, Any]
    created_by: int | None
    created_at: datetime
    updated_at: datetime


class SummaryListOut(BaseModel):
    """摘要分页列表响应。"""

    items: list[KnowledgeSummaryOut]
    total: int
    page: int
    page_size: int
