"""知识中心与业务资产关联及智能体安全交接 Pydantic 契约。"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

HandoffActionKey = Literal[
    "extract_test_points",
    "generate_test_cases",
    "analyze_security_risks",
    "analyze_version_diff",
    "check_test_coverage",
    "knowledge_qa",
]

HandoffAccessMode = Literal["read_only", "draft_generation"]


class RelatedAssetItem(BaseModel):
    """经服务端核验的真实关联业务资产条目（仅来源于 business_sync）。"""

    asset_type: str
    asset_id: int
    title: str
    subtitle: str = ""
    status: str | None = None
    provenance: Literal["business_sync"] = "business_sync"
    source_ref: str
    verified: bool = True
    route_path: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class RelatedAssetsResponse(BaseModel):
    """文档关联业务资产列表响应。"""

    document_id: int
    total: int
    items: list[RelatedAssetItem] = Field(default_factory=list)
    notice: str = ""


class HandoffPresetOut(BaseModel):
    """单个智能体知识交接动作预设及其当前角色可用状态。"""

    action_key: HandoffActionKey
    label: str
    description: str
    access_mode: HandoffAccessMode
    allowed: bool
    disabled_reason: str = ""


class ExcerptAnchor(BaseModel):
    """用户显式圈选的有界原文摘录锚点。"""

    block_id: str | None = Field(default=None, max_length=64)
    start_offset: int | None = Field(default=None, ge=0)
    end_offset: int | None = Field(default=None, ge=0)
    excerpt_text: str = Field(default="", max_length=2000)
    excerpt_hash: str | None = Field(default=None, max_length=64)
    page_number: int | None = Field(default=None, ge=1)


class AgentHandoffPreviewRequest(BaseModel):
    """智能体知识交接范围预览请求（零 LLM 调用，仅校验并生成 Scope Manifest）。"""

    action_key: HandoffActionKey = "knowledge_qa"
    document_id: int | None = Field(default=None, ge=1)
    knowledge_base_id: int | None = Field(default=None, ge=1)
    section_ids: list[int] = Field(default_factory=list, max_length=20)
    excerpt_anchor: ExcerptAnchor | None = None
    expected_document_version: int | None = Field(default=None, ge=1)
    expected_projection_revision: str | None = Field(default=None, max_length=64)
    compare_version: int | None = Field(default=None, ge=1)
    user_note: str = Field(default="", max_length=500)


class HandoffContextRef(BaseModel):
    """兼容 PageContext / SuperAgentPanel / ContextResolver 的上下文引用项。"""

    key: str
    resource_type: str
    resource_id: int
    label: str
    revision: str | int
    path: str = ""
    project_id: int


class HandoffPinnedSection(BaseModel):
    """已钉选并经服务端鉴权核验的章节摘要信息。"""

    section_id: int
    title: str
    heading_path: str
    page_start: int | None = None
    page_end: int | None = None
    estimated_tokens: int


class AgentHandoffPreviewResponse(BaseModel):
    """智能体知识交接预览响应（含清单摘要、漂移告警、预填提示词与上下文引用）。"""

    project_id: int
    effective_role: str
    action_key: HandoffActionKey
    action_label: str
    access_mode: HandoffAccessMode
    allowed: bool
    allowed_actions: list[HandoffActionKey]
    presets: list[HandoffPresetOut]
    document_id: int
    document_title: str
    document_version: int
    projection_revision: str
    pinned_sections: list[HandoffPinnedSection] = Field(default_factory=list)
    has_excerpt_anchor: bool = False
    manifest_digest: str
    estimated_tokens: int
    scope_drifted: bool = False
    drift_warnings: list[str] = Field(default_factory=list)
    prefilled_prompt: str
    context_refs: list[HandoffContextRef] = Field(default_factory=list)
    page_context_hint: dict[str, Any] = Field(default_factory=dict)
    requires_user_confirmation: bool = True
    confirmation_notice: str
