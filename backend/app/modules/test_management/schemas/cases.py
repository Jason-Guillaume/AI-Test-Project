"""测试用例、版本快照、批量操作与多格式导入导出 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.test_management.schemas.api_matching import (
    ApiCandidateOut,
    ApiCasesLinkMutationOut,
    ApiCasesRebindRequest,
    ApiCasesUnbindRequest,
    ApiLinkSummaryOut,
    AutoBindApisOut,
    AutoBindApisPreviewOut,
    AutoBindApisRequest,
    AutoBindCandidateOut,
    AutoBindFailureItem,
    AutoBindItemResult,
    CaseApiRebindRequest,
    LinkedCaseItemOut,
    SelectedApiBinding,
    TestCaseApiLinksOut,
)


class TestCaseCreate(BaseModel):
    suite_id: int | None = None
    requirement_id: int | None = None
    scope_id: int | None = None
    test_point_id: int | None = None
    api_definition_id: int | None = None
    scenario_id: int | None = None
    external_id: str | None = None
    title: str = Field(..., min_length=1, max_length=255)
    category: str = Field(default="functional", max_length=64)
    case_type: Literal["manual", "api", "web", "script", "scenario"] = "manual"
    priority: Literal["P0", "P1", "P2", "P3"] = "P2"
    preconditions: str = ""
    steps: list[dict[str, Any]] = Field(default_factory=list)
    test_data: dict[str, Any] = Field(default_factory=dict)
    expected_result: str = ""
    assertions: list[dict[str, Any]] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    knowledge_refs: list[dict[str, Any]] = Field(default_factory=list)
    # 默认不声明幂等：只有用户明确确认的接口用例才允许自动重试
    is_idempotent: bool = False
    sort_order: int = 0


class TestCaseUpdate(BaseModel):
    suite_id: int | None = None
    requirement_id: int | None = None
    scope_id: int | None = None
    test_point_id: int | None = None
    api_definition_id: int | None = None
    scenario_id: int | None = None
    external_id: str | None = None
    title: str | None = Field(default=None, min_length=1, max_length=255)
    category: str | None = Field(default=None, max_length=64)
    case_type: Literal["manual", "api", "web", "script", "scenario"] | None = None
    priority: Literal["P0", "P1", "P2", "P3"] | None = None
    preconditions: str | None = None
    steps: list[dict[str, Any]] | None = None
    test_data: dict[str, Any] | None = None
    expected_result: str | None = None
    assertions: list[dict[str, Any]] | None = None
    tags: list[str] | None = None
    knowledge_refs: list[dict[str, Any]] | None = None
    is_idempotent: bool | None = None
    sort_order: int | None = None
    expected_version: int | None = Field(default=None, ge=1)
    change_note: str = ""


class TestCaseCloneRequest(BaseModel):
    target_suite_id: int | None = None
    title: str | None = None


class TestCaseBatchUpdate(BaseModel):
    case_ids: list[int] = Field(..., min_length=1)
    suite_id: int | None = None
    requirement_id: int | None = None
    scope_id: int | None = None
    test_point_id: int | None = None
    api_definition_id: int | None = None
    case_type: Literal["manual", "api", "web", "script", "scenario"] | None = None
    category: str | None = None
    priority: Literal["P0", "P1", "P2", "P3"] | None = None
    review_status: Literal["draft", "approved", "rejected"] | None = None
    tags: list[str] | None = None
    archive: bool | None = None


class TestCaseBatchDelete(BaseModel):
    case_ids: list[int] = Field(..., min_length=1)


class TestCaseReviewRequest(BaseModel):
    review_status: Literal["approved", "rejected"]
    comment: str = ""


class TestCaseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    suite_id: int | None = None
    requirement_id: int | None = None
    scope_id: int | None = None
    test_point_id: int | None = None
    generation_batch_id: int | None = None
    api_definition_id: int | None = None
    scenario_id: int | None = None
    external_id: str | None = None
    title: str
    category: str
    case_type: str
    priority: str
    review_status: str
    preconditions: str
    steps: list[dict[str, Any]]
    test_data: dict[str, Any]
    expected_result: str
    assertions: list[dict[str, Any]]
    tags: list[str]
    knowledge_refs: list[dict[str, Any]]
    is_idempotent: bool
    sort_order: int
    version: int
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class TestCaseRevisionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    case_id: int
    version: int
    snapshot: dict[str, Any]
    changed_by: int | None = None
    change_note: str
    created_at: datetime


class TestCaseFieldDiff(BaseModel):
    """测试用例单字段版本差异项。"""

    field: str
    before: Any = None
    after: Any = None
    changed: bool


class TestCaseDiffOut(BaseModel):
    """测试用例两个历史版本的结构化字段差异。"""

    case_id: int
    from_version: int
    to_version: int
    changed_fields: list[str] = Field(default_factory=list)
    diffs: list[TestCaseFieldDiff] = Field(default_factory=list)
    from_snapshot: dict[str, Any] = Field(default_factory=dict)
    to_snapshot: dict[str, Any] = Field(default_factory=dict)


class ImportRowPreview(BaseModel):
    row: int
    sheet_name: str = ""
    suite_path: str = ""
    title: str = ""
    case_type: str = "manual"
    priority: str = "P2"
    category: str = "functional"
    preconditions: str = ""
    steps: list[dict[str, Any]] = Field(default_factory=list)
    test_data: dict[str, Any] = Field(default_factory=dict)
    assertions: list[dict[str, Any]] = Field(default_factory=list)
    expected_result: str = ""
    tags: list[str] = Field(default_factory=list)
    external_id: str | None = None
    requirement_key: str = ""
    test_point_title: str = ""
    mapped_requirement_id: int | None = None
    mapped_test_point_id: int | None = None
    mapped_api_definition_id: int | None = None
    mapped_api_label: str = ""
    api_method: str = ""
    api_path: str = ""
    api_link_unresolved: bool = False
    valid: bool = True
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    duplicate_case_id: int | None = None
    duplicate_reason: str = ""


class ImportSheetPreviewOut(BaseModel):
    """单个工作表的表头、示例值、映射与行数校验汇总。"""

    sheet_name: str
    header_row: int = 1
    headers: list[str] = Field(default_factory=list)
    sample_values: dict[str, str] = Field(default_factory=dict)
    applied_mapping: dict[str, str] = Field(default_factory=dict)
    missing_required_fields: list[str] = Field(default_factory=list)
    total_rows: int = 0
    valid_rows: int = 0
    invalid_rows: int = 0
    duplicate_rows: int = 0


class ImportPreviewOut(BaseModel):
    file_format: Literal["csv", "xlsx", "xmind"]
    available_sheets: list[str] = Field(default_factory=list)
    selected_sheet: str | None = None
    selected_sheets: list[str] = Field(default_factory=list)
    header_row: int = 1
    sheet_previews: list[ImportSheetPreviewOut] = Field(default_factory=list)
    is_native_format: bool = False
    lossy_warning: str | None = None
    detected_headers: list[str] = Field(default_factory=list)
    sample_values: dict[str, str] = Field(default_factory=dict)
    applied_mapping: dict[str, str] = Field(default_factory=dict)
    missing_required_fields: list[str] = Field(default_factory=list)
    preview_digest: str = ""
    preview_expires_at: str | None = None
    duplicate_strategy: str = "skip"
    unresolved_api_links: int = 0
    total_rows: int
    valid_rows: int
    invalid_rows: int
    duplicate_rows: int
    items: list[ImportRowPreview]


class ExportCountOut(BaseModel):
    count: int


class ImportConfirmOut(BaseModel):
    file_format: Literal["csv", "xlsx", "xmind"]
    total_rows: int
    created: int
    updated: int
    skipped: int
    suites_created: int
    failed: int
    partial_success: bool
    preview_digest: str = ""
    created_case_ids: list[int] = Field(default_factory=list)
    errors: list[dict[str, Any]] = Field(default_factory=list)
    skipped_items: list[dict[str, Any]] = Field(default_factory=list)


__all__ = [
    "ApiCandidateOut",
    "ApiCasesLinkMutationOut",
    "ApiCasesRebindRequest",
    "ApiCasesUnbindRequest",
    "ApiLinkSummaryOut",
    "AutoBindApisOut",
    "AutoBindApisPreviewOut",
    "AutoBindApisRequest",
    "AutoBindCandidateOut",
    "AutoBindFailureItem",
    "AutoBindItemResult",
    "CaseApiRebindRequest",
    "ExportCountOut",
    "ImportConfirmOut",
    "ImportPreviewOut",
    "ImportRowPreview",
    "ImportSheetPreviewOut",
    "LinkedCaseItemOut",
    "SelectedApiBinding",
    "TestCaseApiLinksOut",
    "TestCaseBatchDelete",
    "TestCaseBatchUpdate",
    "TestCaseCloneRequest",
    "TestCaseCreate",
    "TestCaseDiffOut",
    "TestCaseFieldDiff",
    "TestCaseOut",
    "TestCaseReviewRequest",
    "TestCaseRevisionOut",
    "TestCaseUpdate",
]
