"""测试用例与接口定义安全匹配、预览确认及双向关联管理 Pydantic Schema。"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ApiCandidateOut(BaseModel):
    """单个候选接口摘要。"""

    api_definition_id: int
    method: str
    path: str
    name: str = ""
    label: str = ""


class ApiLinkSummaryOut(BaseModel):
    """用例当前已关联的接口摘要（含主绑定与辅助执行绑定）。"""

    link_id: int | None = None
    api_definition_id: int
    method: str
    path: str
    name: str = ""
    provenance: str = "manual"
    is_primary: bool = False


class SelectedApiBinding(BaseModel):
    """用户确认阶段显式指定的单条用例目标接口绑定。"""

    case_id: int
    api_definition_id: int


class AutoBindApisRequest(BaseModel):
    """接口用例自动匹配预览与确认请求体。"""

    case_ids: list[int] | None = None
    suite_id: int | None = None
    include_descendants: bool = True
    api_definition_id: int | None = None
    set_case_type_api: bool = False
    overwrite_existing: bool = False
    normalize_route_fallback: bool = False
    preview_digest: str | None = None
    selected_case_ids: list[int] | None = None
    selected_bindings: list[SelectedApiBinding] | None = None


class AutoBindCandidateOut(BaseModel):
    """自动匹配预览中的单条用例候选结果。"""

    case_id: int
    case_key: str
    case_title: str
    case_version: int = 1
    current_primary_api_id: int | None = None
    current_primary_api_label: str = ""
    current_secondary_links: list[ApiLinkSummaryOut] = Field(default_factory=list)
    matched_api_definition_id: int | None = None
    matched_method: str | None = None
    matched_path: str = ""
    matched_api_label: str = ""
    evidence_tier: Literal["explicit_endpoint", "step", "precondition", "title", ""] = ""
    match_tier: Literal["exact_route", "parameterized_route", "normalized_route", ""] = ""
    competing_candidates: list[ApiCandidateOut] = Field(default_factory=list)
    is_ambiguous: bool = False
    proposed_action: Literal[
        "bind",
        "rebind",
        "skip_already_bound",
        "review_ambiguous",
        "review_precondition_only",
        "unmatched",
    ] = "unmatched"
    selectable: bool = False
    reason: str = ""


class AutoBindApisPreviewOut(BaseModel):
    """接口用例自动匹配预览响应体（含确定性快照摘要防漂移）。"""

    scanned: int = 0
    matched: int = 0
    already_bound: int = 0
    unmatched: int = 0
    ambiguous: int = 0
    precondition_only: int = 0
    preview_digest: str = ""
    preview_expires_at: str | None = None
    candidates: list[AutoBindCandidateOut] = Field(default_factory=list)


class AutoBindFailureItem(BaseModel):
    """批量绑定确认阶段单条失败/过期/未解析明细。"""

    case_id: int
    api_definition_id: int | None = None
    code: str
    reason: str


class AutoBindItemResult(BaseModel):
    """批量绑定确认阶段逐条执行结果（applied/unchanged/skipped/failed）。"""

    case_id: int
    api_definition_id: int | None = None
    status: Literal["applied", "unchanged", "skipped", "failed"]
    code: str = ""
    reason: str = ""
    case_version: int | None = None


class AutoBindApisOut(BaseModel):
    """接口用例自动绑定确认响应体。"""

    scanned: int = 0
    matched: int = 0
    updated: int = 0
    already_bound: int = 0
    unmatched: int = 0
    ambiguous: int = 0
    stale: int = 0
    unresolved: int = 0
    failed: int = 0
    preview_digest: str = ""
    failures: list[AutoBindFailureItem] = Field(default_factory=list)
    results: list[AutoBindItemResult] = Field(default_factory=list)


class TestCaseApiLinksOut(BaseModel):
    """用例侧查看主接口与辅助接口关联列表。"""

    case_id: int
    primary_api_definition_id: int | None = None
    links: list[ApiLinkSummaryOut] = Field(default_factory=list)


class CaseApiRebindRequest(BaseModel):
    """用例侧绑定或改绑接口请求体。"""

    api_definition_id: int
    make_primary: bool = True
    remove_previous_primary_link: bool = False
    set_case_type_api: bool = False
    note: str = ""


class LinkedCaseItemOut(BaseModel):
    """接口侧查看已关联用例摘要。"""

    case_id: int
    case_key: str
    title: str
    case_type: str
    priority: str
    review_status: str
    is_primary: bool = False
    link_id: int | None = None
    provenance: str = "manual"


class ApiCasesUnbindRequest(BaseModel):
    """接口侧批量解绑关联用例请求体。"""

    case_ids: list[int] = Field(..., min_length=1)


class ApiCasesRebindRequest(BaseModel):
    """接口侧批量改绑关联用例至目标接口请求体。"""

    case_ids: list[int] = Field(..., min_length=1)
    target_api_definition_id: int
    set_as_primary: bool = True
    remove_source_link: bool = True
    note: str = ""


class ApiCasesLinkMutationOut(BaseModel):
    """接口侧批量解绑/改绑结果。"""

    updated: int = 0
    skipped: int = 0
    stale: int = 0
    affected_case_ids: list[int] = Field(default_factory=list)
