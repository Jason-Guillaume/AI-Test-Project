"""知识库管理、文档生命周期、模型绑定与检索契约统一导出入口。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.knowledge.schemas_search import (
    AgentKnowledgeSearchResponse,
    ChunkingConfig,
    ChunkPreviewItemOut,
    ChunkPreviewRequest,
    ChunkPreviewResponse,
    KnowledgeChunkOut,
    KnowledgeCitation,
    KnowledgeHitOut,
    KnowledgeSearchRequest,
    RebuildPreviewOut,
    RebuildRequest,
    RebuildStartOut,
    RetrievalDiagnosticsOut,
    StageTimingsOut,
)

__all__ = [
    "BUSINESS_ASSET_TYPES",
    "KNOWLEDGE_CATEGORIES",
    "AgentKnowledgeSearchResponse",
    "BatchDocumentIdsRequest",
    "BusinessAssetSyncOut",
    "BusinessAssetSyncRequest",
    "ChunkPreviewItemOut",
    "ChunkPreviewRequest",
    "ChunkPreviewResponse",
    "ChunkingConfig",
    "EffectiveModelBindingOut",
    "KnowledgeBaseCreate",
    "KnowledgeBaseHealthOut",
    "KnowledgeBaseOut",
    "KnowledgeBaseUpdate",
    "KnowledgeChunkOut",
    "KnowledgeCitation",
    "KnowledgeDocCreate",
    "KnowledgeDocOut",
    "KnowledgeDocUpdate",
    "KnowledgeDocVersionOut",
    "KnowledgeHitOut",
    "KnowledgeModelOptionOut",
    "KnowledgeSearchRequest",
    "RebuildPreviewOut",
    "RebuildRequest",
    "RebuildStartOut",
    "RetrievalConfig",
    "RetrievalDiagnosticsOut",
    "StageTimingsOut",
]

KNOWLEDGE_CATEGORIES = (
    "general",
    "requirement",
    "business_doc",
    "api_doc",
    "test_case",
    "business_flow",
    "defect",
    "test_standard",
    "tech_doc",
)

BUSINESS_ASSET_TYPES = (
    "api_definition",
    "test_case",
    "test_suite",
    "business_scenario",
    "defect",
    "project_overview",
)


class RetrievalConfig(BaseModel):
    """知识库检索与分块可配置参数。"""

    chunk_size: int = Field(600, ge=100, le=4000)
    chunk_overlap: int = Field(80, ge=0, le=1000)
    retrieval_mode: Literal["hybrid", "keyword_only", "vector_only"] = "hybrid"
    vector_weight: float = Field(0.6, ge=0.0, le=1.0)
    keyword_weight: float = Field(0.4, ge=0.0, le=1.0)
    rrf_k: int = Field(60, ge=1, le=500)
    top_k: int = Field(5, ge=1, le=50)
    candidate_k: int = Field(20, ge=5, le=100)
    score_threshold: float = Field(0.0, ge=0.0, le=1.0)
    keyword_strategy: Literal["hybrid_fts_trgm", "fts_only", "trgm_only"] = "hybrid_fts_trgm"
    rerank_enabled: bool = False
    rerank_top_n: int = Field(10, ge=1, le=50)
    rerank_failure_policy: Literal["degrade", "strict"] = "degrade"
    deduplicate_by_document: bool = False
    max_chunks_per_document: int = Field(3, ge=1, le=20)
    embedding_dim: int = Field(256, ge=64, le=3072)
    use_summary_routing: bool = False
    summary_trust_policy: Literal["approved_only", "verified_or_approved"] = "approved_only"


class SummaryConfig(BaseModel):
    """知识库摘要自动化与预算配置（默认关闭自动摘要，需显式开启）。"""

    auto_summarize: bool = False
    prompt_version: str = Field("kc-summary-v1", max_length=32)
    max_batch_documents: int = Field(20, ge=1, le=50)
    max_input_tokens: int = Field(6000, ge=500, le=32000)
    max_output_tokens: int = Field(1500, ge=256, le=8192)
    timeout_seconds: int = Field(45, ge=5, le=180)
    max_retries: int = Field(1, ge=0, le=3)


class KnowledgeBaseCreate(BaseModel):
    """创建项目级知识库请求。"""

    name: str = Field(..., min_length=1, max_length=120)
    category: str = Field("general", max_length=64)
    description: str = Field("", max_length=2000)
    embedding_model_id: int | None = None
    rerank_model_id: int | None = None
    summary_model_id: int | None = None
    chunking_config: ChunkingConfig | None = None
    retrieval_config: RetrievalConfig = Field(default_factory=RetrievalConfig)
    summary_config: SummaryConfig | None = None
    authorized_asset_types: list[str] = Field(default_factory=list)
    is_default: bool = False


class KnowledgeBaseUpdate(BaseModel):
    """更新知识库配置请求。"""

    name: str | None = Field(None, min_length=1, max_length=120)
    category: str | None = Field(None, max_length=64)
    description: str | None = Field(None, max_length=2000)
    embedding_model_id: int | None = None
    rerank_model_id: int | None = None
    summary_model_id: int | None = None
    chunking_config: ChunkingConfig | None = None
    retrieval_config: RetrievalConfig | None = None
    summary_config: SummaryConfig | None = None
    authorized_asset_types: list[str] | None = None
    is_default: bool | None = None


class EffectiveModelBindingOut(BaseModel):
    """知识库实际生效模型解析结果（明确区分绑定来源、健康状态与维度）。"""

    model_kind: Literal["embedding", "rerank", "chat"]
    source: Literal["override", "kb", "org_default", "unavailable"]
    model_config_id: int | None = None
    name: str = ""
    provider: str = ""
    model_id: str = ""
    last_health_status: str = "unknown"
    probed_dimension: int | None = None
    probed_protocol: str = ""
    last_tested_at: datetime | None = None


class KnowledgeModelOptionOut(BaseModel):
    """项目内可选的组织授权 Embedding/Rerank 模型（无明文凭据）。"""

    id: int
    name: str
    provider: str
    model_kind: str
    model_id: str
    base_url: str
    masked_api_key: str
    is_default: bool
    is_active: bool
    last_health_status: str
    last_tested_at: datetime | None = None
    probed_dimension: int | None = None
    probed_protocol: str = ""
    capability_probe_json: dict[str, Any] = Field(default_factory=dict)


class KnowledgeBaseOut(BaseModel):
    """知识库响应模型（含冻结索引代际指纹、重建标记与分块/检索配置）。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    category: str
    description: str
    embedding_model_id: int | None
    rerank_model_id: int | None
    summary_model_id: int | None = None
    summary_config_json: dict[str, Any] = Field(default_factory=dict)
    active_index_generation: int = 1
    active_embedding_fingerprint: str = ""
    active_embedding_dim: int | None = None
    active_embedding_model: str = ""
    active_embedding_model_id: int | None = None
    rebuild_required: bool = False
    rebuild_reason: str = ""
    chunking_config_json: dict[str, Any] = Field(default_factory=dict)
    retrieval_config_json: dict[str, Any]
    authorized_asset_types: list[str]
    is_default: bool
    deleted_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class KnowledgeBaseHealthOut(BaseModel):
    """知识库模型生效态、索引代际指纹与解析/关键词/向量覆盖度诊断摘要。"""

    knowledge_base_id: int
    active_index_generation: int
    active_embedding_fingerprint: str
    active_embedding_dim: int | None = None
    active_embedding_model: str = ""
    rebuild_required: bool
    rebuild_reason: str = ""
    effective_embedding: EffectiveModelBindingOut
    effective_rerank: EffectiveModelBindingOut
    total_documents: int
    parsed_documents: int
    keyword_indexed_documents: int
    vector_indexed_documents: int
    failed_documents: int
    keyword_only_documents: int
    stale_generation_documents: int
    total_active_chunks: int
    vector_active_chunks: int
    vector_coverage_ratio: float


class KnowledgeDocCreate(BaseModel):
    """创建或导入知识文档请求（兼容 V2 既有调用）。"""

    title: str = Field(..., min_length=1, max_length=200)
    content: str = Field(..., min_length=1)
    source_type: str = Field("markdown", max_length=32)
    category: str = Field("general", max_length=64)
    source_origin: str = Field("manual", max_length=64)
    source_ref: str = Field("", max_length=255)
    knowledge_base_id: int | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    change_note: str = Field("初始创建", max_length=255)
    async_index: bool = False


class KnowledgeDocUpdate(BaseModel):
    """更新知识文档并产生新版本请求。"""

    title: str | None = Field(None, min_length=1, max_length=200)
    content: str | None = None
    category: str | None = Field(None, max_length=64)
    source_type: str | None = Field(None, max_length=32)
    source_ref: str | None = Field(None, max_length=255)
    metadata: dict[str, Any] | None = None
    change_note: str = Field("内容更新", max_length=255)
    async_index: bool = False


class KnowledgeDocOut(BaseModel):
    """知识文档响应模型（含独立解析/关键词/向量状态与代际指纹）。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    knowledge_base_id: int | None = None
    title: str
    category: str = "general"
    source_type: str
    source_origin: str = "manual"
    source_ref: str = ""
    artifact_id: int | None = None
    content_hash: str = ""
    current_version: int = 1
    index_status: str = "pending"
    parse_status: str = "pending"
    keyword_status: str = "pending"
    vector_status: str = "pending"
    parser_used: str = ""
    chunker_used: str = ""
    index_generation: int = 1
    embedding_fingerprint: str = ""
    vector_chunk_count: int = 0
    index_error: str = ""
    last_job_id: int | None = None
    chunk_count: int
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    indexed_at: datetime | None = None
    deleted_at: datetime | None = None
    created_at: datetime
    updated_at: datetime | None = None


class KnowledgeDocVersionOut(BaseModel):
    """知识文档版本历史响应。"""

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


class BatchDocumentIdsRequest(BaseModel):
    """批量删除或回收站恢复请求。"""

    document_ids: list[int] = Field(..., min_length=1, max_length=200)
    hard_delete: bool = False


class BusinessAssetSyncRequest(BaseModel):
    """授权同步项目业务资产到知识库请求。"""

    knowledge_base_id: int | None = None
    asset_types: list[str] = Field(..., min_length=1)
    authorized: bool = Field(..., description="必须显式确认为 true 才允许将业务资产纳入检索")
    limit_per_type: int = Field(50, ge=1, le=200)


class BusinessAssetSyncOut(BaseModel):
    """业务资产同步结果。"""

    knowledge_base_id: int
    synced_count: int
    skipped_unchanged: int
    asset_types: list[str]
    document_ids: list[int]
    job_id: int | None = None
