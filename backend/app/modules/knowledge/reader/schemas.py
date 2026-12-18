"""知识中心阅读底座 Pydantic 请求与响应契约模型。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ReaderBlockOut(BaseModel):
    """规范化原文块（基于 unicode_codepoint_v1 码点偏移与 SHA-256 摘录指纹）。"""

    block_id: str
    block_type: str = "text"
    text: str
    start_offset: int
    end_offset: int
    coord_system: str = "unicode_codepoint_v1"
    page_number: int | None = None
    excerpt_hash: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class SummaryStatusBriefOut(BaseModel):
    """作用域当前摘要状态与审核态简要视图。"""

    summary_id: int | None = None
    generation_status: str = "not_generated"
    review_status: str = "not_reviewed"
    verification_status: str = "unverified"
    revision_number: int | None = None
    stale_reason: str = ""
    summary_text: str = ""
    summary_json: dict[str, Any] = Field(default_factory=dict)
    coverage_processed: int = 0
    coverage_total: int = 0
    updated_at: datetime | None = None


class CatalogDocumentItemOut(BaseModel):
    """文档目录分页单项（不含全文与向量数据）。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    knowledge_base_id: int | None = None
    knowledge_base_name: str = ""
    title: str
    category: str
    source_type: str
    source_origin: str
    source_ref: str
    current_version: int
    index_status: str
    parse_status: str
    keyword_status: str
    vector_status: str
    chunk_count: int
    vector_chunk_count: int
    section_count: int = 0
    summary_status: str = "not_generated"
    review_status: str = "not_reviewed"
    content_hash: str
    created_at: datetime
    updated_at: datetime


class CatalogPageOut(BaseModel):
    """文档目录分页响应。"""

    items: list[CatalogDocumentItemOut]
    page: int
    page_size: int
    total: int
    has_more: bool


class DocumentDetailOut(BaseModel):
    """受保护知识文档详情（含活跃阅读投影、章节数、版本数与当前摘要状态）。"""

    id: int
    project_id: int
    knowledge_base_id: int | None = None
    knowledge_base_name: str = ""
    title: str
    category: str
    source_type: str
    source_origin: str
    source_ref: str
    artifact_id: int | None = None
    current_version: int
    viewing_version: int = 1
    is_historical_version: bool = False
    content_hash: str
    index_status: str
    parse_status: str
    keyword_status: str
    vector_status: str
    parser_used: str
    chunker_used: str
    chunk_count: int
    vector_chunk_count: int
    section_count: int
    version_count: int
    active_projection_revision: str = ""
    parser_fingerprint: str = ""
    current_summary: SummaryStatusBriefOut = Field(default_factory=SummaryStatusBriefOut)
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    index_error: str = ""
    indexed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class SectionNodeOut(BaseModel):
    """章节树节点视图。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    document_id: int
    document_version: int
    projection_revision: str
    parent_section_id: int | None = None
    section_key: str
    title: str
    ordinal: int
    depth: int
    heading_path: str
    is_synthetic: bool
    page_start: int | None = None
    page_end: int | None = None
    block_count: int = 0
    char_count: int = 0
    content_hash: str
    child_count: int = 0
    summary_status: str = "not_generated"
    review_status: str = "not_reviewed"


class SectionPageOut(BaseModel):
    """章节树分页响应。"""

    document_id: int
    document_version: int
    projection_revision: str = ""
    items: list[SectionNodeOut]
    page: int
    page_size: int
    total: int
    has_more: bool


class SectionDetailOut(BaseModel):
    """单章节阅读详情（规范化原文块 + 当前章节摘要）。"""

    section: SectionNodeOut
    blocks: list[ReaderBlockOut]
    normalized_text: str
    current_summary: SummaryStatusBriefOut = Field(default_factory=SummaryStatusBriefOut)


class DocumentContentBlockOut(BaseModel):
    """文档规范化原文内容块（携带所属章节与码点坐标）。"""

    section_id: int
    section_title: str
    heading_path: str
    block_id: str
    block_type: str
    text: str
    start_offset: int
    end_offset: int
    coord_system: str = "unicode_codepoint_v1"
    page_number: int | None = None
    excerpt_hash: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class DocumentContentPageOut(BaseModel):
    """文档有界规范化原文分页响应（严禁降级拼叠重叠 RAG 切片）。"""

    document_id: int
    document_version: int
    projection_revision: str = ""
    is_chunk_fallback: bool = False
    items: list[DocumentContentBlockOut]
    page: int
    page_size: int
    total: int
    has_more: bool
    returned_bytes: int
    max_bytes: int
    truncated_by_bytes: bool = False
    next_cursor: str | None = None


class ChunkPageItemOut(BaseModel):
    """技术切片分页单项（不暴露向量数组）。"""

    id: int
    document_id: int
    version_number: int
    index_generation: int
    chunk_index: int
    section_path: str
    page_number: int | None = None
    chunk_type: str
    token_count: int
    content: str
    content_hash: str
    is_active: bool
    has_embedding: bool
    created_at: datetime


class ChunkPageOut(BaseModel):
    """技术切片分页响应。"""

    document_id: int
    items: list[ChunkPageItemOut]
    page: int
    page_size: int
    total: int
    has_more: bool


class VersionPageItemOut(BaseModel):
    """文档历史版本分页单项。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    document_id: int
    version_number: int
    content_hash: str
    change_note: str
    chunk_count: int
    index_status: str
    created_by: int | None = None
    created_at: datetime


class VersionPageOut(BaseModel):
    """文档历史版本分页响应。"""

    document_id: int
    items: list[VersionPageItemOut]
    page: int
    page_size: int
    total: int
    has_more: bool


class VersionDetailOut(VersionPageItemOut):
    """文档单版本有界预览详情。"""

    content_preview: str = ""
    total_bytes: int = 0
    truncated: bool = False
    projection_revision: str = ""
    section_count: int = 0


class EvidenceResolveOut(BaseModel):
    """不可变原文证据锚点解析响应。"""

    status: Literal["verified", "excerpt_mismatch", "unavailable"]
    reason: str = ""
    document_id: int
    document_version: int
    document_title: str = ""
    section_id: int | None = None
    section_title: str = ""
    heading_path: str = ""
    projection_revision: str = ""
    block_id: str = ""
    block_type: str = ""
    start_offset: int | None = None
    end_offset: int | None = None
    coord_system: str = "unicode_codepoint_v1"
    page_number: int | None = None
    excerpt: str = ""
    block_text: str = ""
    expected_excerpt_hash: str = ""
    actual_excerpt_hash: str = ""
    content_hash: str = ""


class VersionCompareOut(BaseModel):
    """双版本规范化原文与摘要有界对比响应。"""

    document_id: int
    from_version: int
    to_version: int
    from_content_hash: str
    to_content_hash: str
    changed: bool
    added_lines: int
    removed_lines: int
    diff_lines: list[str]
    truncated: bool
    max_lines: int
    from_summary: SummaryStatusBriefOut = Field(default_factory=SummaryStatusBriefOut)
    to_summary: SummaryStatusBriefOut = Field(default_factory=SummaryStatusBriefOut)
    summary_changed: bool = False


class TopicCardOut(BaseModel):
    """知识概览主题分组卡片。"""

    knowledge_base_id: int | None = None
    knowledge_base_name: str = ""
    category: str
    document_count: int
    parsed_count: int
    summarized_count: int
    summary_coverage_ratio: float | None = None
    latest_updated_at: datetime | None = None


class RecentUpdateOut(BaseModel):
    """知识概览最近更新文档项。"""

    document_id: int
    title: str
    category: str
    source_type: str
    current_version: int
    parse_status: str
    summary_status: str = "not_generated"
    updated_at: datetime


class HealthActionItemOut(BaseModel):
    """知识概览可执行健康检查项。"""

    code: str
    severity: Literal["info", "warning", "error"]
    title: str
    count: int
    detail: str
    document_ids: list[int] = Field(default_factory=list)


class KnowledgeOverviewOut(BaseModel):
    """知识中心概览聚合视图（零分母覆盖率必须返回 None）。"""

    project_id: int
    knowledge_base_id: int | None = None
    active_documents: int
    parsed_documents: int
    available_sections: int
    active_chunks: int
    keyword_indexed_documents: int
    vector_indexed_documents: int
    summarized_documents: int
    keyword_coverage_ratio: float | None = None
    vector_coverage_ratio: float | None = None
    summary_coverage_ratio: float | None = None
    topic_cards: list[TopicCardOut] = Field(default_factory=list)
    recent_updates: list[RecentUpdateOut] = Field(default_factory=list)
    health_items: list[HealthActionItemOut] = Field(default_factory=list)
    summary_preview: SummaryStatusBriefOut | None = None
