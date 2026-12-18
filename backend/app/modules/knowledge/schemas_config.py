"""知识库检索策略与摘要预算有界配置契约（含嵌套 PATCH 局部更新模型）。"""
from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def _validate_finite_positive(v: float | None, *, name: str, max_val: float) -> float | None:
    if v is None:
        return None
    if not math.isfinite(v) or v <= 0 or v > max_val:
        raise ValueError(f"{name} 必须为 (0, {max_val}] 范围内的有限正数")
    return v


class RetrievalConfig(BaseModel):
    """知识库检索与分块可配置参数。"""

    model_config = ConfigDict(extra="allow")

    chunk_size: int = Field(600, ge=64, le=4000)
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

    @model_validator(mode="after")
    def _validate_chunk_overlap(self) -> RetrievalConfig:
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("重叠窗口 chunk_overlap 必须小于单块上限 chunk_size")
        return self


class RetrievalConfigPatch(BaseModel):
    """检索配置局部更新补丁（仅覆盖显式传入字段，保留未编辑项）。"""

    chunk_size: int | None = Field(None, ge=64, le=4000)
    chunk_overlap: int | None = Field(None, ge=0, le=1000)
    retrieval_mode: Literal["hybrid", "keyword_only", "vector_only"] | None = None
    vector_weight: float | None = Field(None, ge=0.0, le=1.0)
    keyword_weight: float | None = Field(None, ge=0.0, le=1.0)
    rrf_k: int | None = Field(None, ge=1, le=500)
    top_k: int | None = Field(None, ge=1, le=50)
    candidate_k: int | None = Field(None, ge=5, le=100)
    score_threshold: float | None = Field(None, ge=0.0, le=1.0)
    keyword_strategy: Literal["hybrid_fts_trgm", "fts_only", "trgm_only"] | None = None
    rerank_enabled: bool | None = None
    rerank_top_n: int | None = Field(None, ge=1, le=50)
    rerank_failure_policy: Literal["degrade", "strict"] | None = None
    deduplicate_by_document: bool | None = None
    max_chunks_per_document: int | None = Field(None, ge=1, le=20)
    embedding_dim: int | None = Field(None, ge=64, le=3072)
    use_summary_routing: bool | None = None
    summary_trust_policy: Literal["approved_only", "verified_or_approved"] | None = None


class SummaryConfig(BaseModel):
    """知识库摘要自动化与有界预算配置（默认关闭自动摘要，绝不静默丢弃或放宽预算）。"""

    model_config = ConfigDict(extra="allow")

    auto_summarize: bool = False
    prompt_version: str = Field("kc-summary-v1", max_length=32)
    max_batch_documents: int = Field(20, ge=1, le=50)
    max_input_tokens: int = Field(6000, ge=100, le=10_000_000)
    max_output_tokens: int = Field(1500, ge=64, le=2_000_000)
    max_total_tokens: int | None = Field(None, ge=164, le=12_000_000)
    max_calls: int = Field(20, ge=1, le=1000)
    max_cost_usd: float | None = None
    max_wall_clock_seconds: float | None = Field(None, ge=5.0, le=3600.0)
    timeout_seconds: int = Field(45, ge=5, le=180)
    max_retries: int = Field(1, ge=0, le=3)

    @field_validator("max_cost_usd")
    @classmethod
    def _check_cost(cls, v: float | None) -> float | None:
        return _validate_finite_positive(v, name="max_cost_usd", max_val=1000.0)

    @field_validator("max_wall_clock_seconds")
    @classmethod
    def _check_wall_clock(cls, v: float | None) -> float | None:
        if v is not None and not math.isfinite(v):
            raise ValueError("max_wall_clock_seconds 必须为有限数值")
        return v

    @model_validator(mode="after")
    def _check_total_tokens(self) -> SummaryConfig:
        if self.max_total_tokens is not None and self.max_total_tokens < (self.max_input_tokens + self.max_output_tokens):
            raise ValueError("max_total_tokens 不得小于 max_input_tokens 与 max_output_tokens 之和")
        return self


class SummaryConfigPatch(BaseModel):
    """摘要配置局部更新补丁（仅覆盖显式传入字段，保留原有预算与兼容字段）。"""

    auto_summarize: bool | None = None
    prompt_version: str | None = Field(None, max_length=32)
    max_batch_documents: int | None = Field(None, ge=1, le=50)
    max_input_tokens: int | None = Field(None, ge=100, le=10_000_000)
    max_output_tokens: int | None = Field(None, ge=64, le=2_000_000)
    max_total_tokens: int | None = Field(None, ge=164, le=12_000_000)
    max_calls: int | None = Field(None, ge=1, le=1000)
    max_cost_usd: float | None = None
    max_wall_clock_seconds: float | None = Field(None, ge=5.0, le=3600.0)
    timeout_seconds: int | None = Field(None, ge=5, le=180)
    max_retries: int | None = Field(None, ge=0, le=3)

    @field_validator("max_cost_usd")
    @classmethod
    def _check_cost(cls, v: float | None) -> float | None:
        return _validate_finite_positive(v, name="max_cost_usd", max_val=1000.0)

    @field_validator("max_wall_clock_seconds")
    @classmethod
    def _check_wall_clock(cls, v: float | None) -> float | None:
        if v is not None and not math.isfinite(v):
            raise ValueError("max_wall_clock_seconds 必须为有限数值")
        return v
