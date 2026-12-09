"""用例执行侧 Schema：执行绑定、执行集、直接运行预览/启动、手工结果登记与代码优先自动化资产。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

AssetType = Literal["api_definition", "scenario", "web_case", "web_ui_asset", "pipeline", "security_scan", "automation_test"]
CoverageRole = Literal["full", "partial"]


class ExecutionLinkCreate(BaseModel):
    asset_type: AssetType
    asset_id: int = Field(ge=1)
    coverage_role: CoverageRole = "full"
    is_required: bool = False
    note: str = Field(default="", max_length=255)


class ExecutionLinkUpdate(BaseModel):
    coverage_role: CoverageRole | None = None
    is_required: bool | None = None
    status: Literal["active", "stale"] | None = None
    note: str | None = Field(default=None, max_length=255)


class ExecutionLinkOut(BaseModel):
    id: int
    case_id: int
    asset_type: str
    asset_type_label: str
    asset_id: int
    asset_title: str
    asset_revision: str
    asset_available: bool
    executor: str
    capability: str = "direct"  # direct / dedicated / evidence_only / unavailable
    coverage_role: str
    is_required: bool = False
    version: int = 1
    status: str
    provenance: str
    note: str
    created_at: datetime


class ExecutionSetMemberIn(BaseModel):
    case_id: int | None = Field(default=None, ge=1)
    suite_id: int | None = Field(default=None, ge=1)
    include_children: bool = False

    @model_validator(mode="after")
    def _one_target(self) -> ExecutionSetMemberIn:
        if (self.case_id is None) == (self.suite_id is None):
            raise ValueError("成员必须且只能引用一条用例或一个目录")
        if self.case_id is not None and self.include_children:
            raise ValueError("仅目录成员可声明包含子目录")
        return self


class ExecutionSetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    members: list[ExecutionSetMemberIn] = Field(default_factory=list, max_length=2000)


class ExecutionSetUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    members: list[ExecutionSetMemberIn] | None = Field(default=None, max_length=2000)
    expected_version: int | None = None


class ExecutionSetMemberOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    case_id: int | None
    suite_id: int | None
    include_children: bool
    sort_order: int
    label: str = ""


class ExecutionSetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    name: str
    description: str
    version: int
    source_plan_id: int | None
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime
    member_count: int = 0
    case_count: int = 0


class ExecutionSetDetailOut(ExecutionSetOut):
    members: list[ExecutionSetMemberOut] = Field(default_factory=list)


class CaseRunSelection(BaseModel):
    """直接运行的选择范围：显式用例 ID 和/或一个执行集，均在服务端展开去重。"""

    case_ids: list[int] = Field(default_factory=list, max_length=2000)
    execution_set_id: int | None = None
    environment_id: int | None = None
    # 显式选择的绑定 ID；为空时每条用例使用其唯一可执行绑定，存在多个时需要用户选择
    link_ids: list[int] = Field(default_factory=list, max_length=4000)
    execution_mode: Literal["serial", "parallel"] = "serial"
    max_concurrency: int = Field(default=4, ge=1, le=16)
    timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)


class CaseRunStart(CaseRunSelection):
    name: str = Field(default="", max_length=200)
    idempotency_key: str | None = Field(default=None, max_length=120)
    preview_digest: str | None = Field(default=None, max_length=128)
    approved_intent_digest: str | None = Field(default=None, max_length=128)
    confirm_environment: bool = False


class CaseRunRerunRequest(BaseModel):
    mode: Literal["original_manifest", "current_version"] = "current_version"
    name: str = Field(default="", max_length=200)
    environment_id: int | None = None
    preview_digest: str | None = Field(default=None, max_length=128)
    confirm_environment: bool = False
    idempotency_key: str | None = Field(default=None, max_length=120)


class CaseRunTargetOut(BaseModel):
    case_id: int
    case_key: str
    case_title: str
    case_version: int
    mode: Literal["manual", "auto", "dedicated", "evidence", "ambiguous"]
    link_id: int | None = None
    binding_version: int | None = None
    coverage_role: str = "full"
    is_required: bool = False
    asset_type: str | None = None
    asset_id: int | None = None
    asset_title: str = ""
    asset_revision: str = ""
    candidate_link_ids: list[int] = Field(default_factory=list)
    candidate_labels: list[str] = Field(default_factory=list)
    reason: str = ""
    # 去重键：同一资产、幂等允许共享且请求数据/断言/环境完全一致的目标只执行一次
    dedupe_key: str = ""
    group_id: str = ""
    shared_execution_policy: str = "isolated"


class CaseRunPreviewOut(BaseModel):
    case_count: int
    manual_count: int
    auto_count: int
    unique_auto_target_count: int
    not_runnable_count: int
    ambiguous_count: int
    environment_id: int | None
    environment_fingerprint: str = ""
    effective_config_version: str = ""
    has_sensitive_material: bool = False
    execution_set_version: int | None = None
    preview_digest: str = ""
    dedupe_groups: list[dict[str, Any]] = Field(default_factory=list)
    targets: list[CaseRunTargetOut]
    warnings: list[str] = Field(default_factory=list)


class ManualStepResult(BaseModel):
    index: int = Field(ge=0)
    status: Literal["passed", "failed", "blocked", "skipped", "not_run"]
    actual: str = Field(default="", max_length=4000)
    skip_reason: str = Field(default="", max_length=1000)


class ManualResultUpdate(BaseModel):
    status: Literal["passed", "failed", "blocked", "skipped", "unexecuted"]
    actual_result: str = Field(default="", max_length=8000)
    comment: str = Field(default="", max_length=2000)
    step_results: list[ManualStepResult] = Field(default_factory=list, max_length=200)
    submission_mode: Literal["draft", "final"] = "final"
    expected_version: int | None = None
    attachment_artifact_ids: list[int] = Field(default_factory=list, max_length=20)


class ManualResultAmendRequest(ManualResultUpdate):
    amendment_reason: str = Field(..., min_length=1, max_length=1000)
    expected_run_version: int | None = None


class AutomationTestOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    source_key: str
    source_repo_id: int | None = None
    source_local_project_id: int | None = None
    framework: str
    canonical_key: str
    parameter_key: str
    display_name: str
    source_path: str
    labels: dict
    explicit_case_keys: list
    status: str
    alias_of_id: int | None
    last_git_sha: str
    last_branch: str
    last_status: str
    first_seen_at: datetime
    last_seen_at: datetime
    linked_case_ids: list[int] = Field(default_factory=list)
    latest_run_id: int | None = None
    mapping_status: str = "independent"


class AutomationAliasRequest(BaseModel):
    """把旧身份（改名/参数变更前）标记为新身份的别名，历史结果保留在原资产上。"""

    target_id: int = Field(ge=1)


class AutomationBulkReviewRequest(BaseModel):
    link_ids: list[int] = Field(..., min_length=1, max_length=200)
    coverage_role: CoverageRole = "full"
    is_required: bool | None = None
    reason: str = Field(default="经人工审核确认代码自动化覆盖范围", max_length=500)


class AutomationIngestOut(BaseModel):
    ingestion_id: int
    run_id: int | None
    deduplicated: bool
    amendment_no: int = 0
    logical_count: int
    attempt_count: int
    created_asset_count: int
    mapped_case_links: int
    unresolved: list[dict]
