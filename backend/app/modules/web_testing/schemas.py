"""Web UI 自动化 Pydantic v2 请求与响应契约模型。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

BrowserEngine = Literal["chromium", "firefox", "webkit"]

LocatorStrategy = Literal[
    "test_id",
    "role",
    "label",
    "placeholder",
    "text",
    "page_object",
    "css",
    "xpath",
]

WebActionType = Literal[
    "navigate",
    "click",
    "dblclick",
    "hover",
    "fill",
    "clear",
    "press",
    "select",
    "check",
    "uncheck",
    "upload",
    "download",
    "wait",
    "wait_for_selector",
    "wait_for_url",
    "wait_for_load_state",
    "wait_for_text",
    "switch_page",
    "switch_frame",
    "set_cookie",
    "set_local_storage",
    "save_auth_state",
    "assert_visible",
    "assert_hidden",
    "assert_text",
    "assert_value",
    "assert_url",
    "assert_title",
    "assert_count",
    "assert_attribute",
    "screenshot",
    "call_action",
]


class LocatorSpec(BaseModel):
    """语义化定位器配置，优先使用 test_id/role/label/placeholder/text。"""

    strategy: LocatorStrategy = "test_id"
    value: str = Field(..., min_length=1, max_length=500)
    name: str | None = Field(default=None, max_length=200)  # role 策略时的可访问名称
    exact: bool = False
    page_object: str | None = Field(default=None, max_length=160)
    fallback_reason: str = Field(default="", max_length=300)


class WebPageObjectCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    url_path: str = Field(default="/", max_length=500)
    locators: dict[str, Any] = Field(default_factory=dict)
    description: str = ""


class WebPageObjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    url_path: str | None = Field(default=None, max_length=500)
    locators: dict[str, Any] | None = None
    description: str | None = None


class WebPageObjectCloneRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)


class WebPageObjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    url_path: str
    locators: dict[str, Any]
    description: str
    created_at: datetime
    updated_at: datetime


class WebAuthProfileCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    storage_state: dict[str, Any] = Field(default_factory=lambda: {"cookies": [], "origins": []})


class WebAuthProfileUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    storage_state: dict[str, Any] | None = None


class WebAuthProfileOut(BaseModel):
    """登录态响应契约，绝不回显明文 Cookie 或 Token。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    masked_summary: str
    created_at: datetime
    updated_at: datetime


class WebStepSpec(BaseModel):
    """受控结构化 Web UI 测试步骤定义（禁止原始 Python/JS 代码）。"""

    action: WebActionType
    selector: str = Field(default="", max_length=500)
    locator: LocatorSpec | None = None
    value: Any = ""
    attribute: str | None = Field(default=None, max_length=120)
    expected: Any = None
    timeout_ms: int | None = Field(default=None, ge=500, le=60000)
    page_index: int | None = Field(default=None, ge=0, le=20)
    frame_selector: str | None = Field(default=None, max_length=300)
    file_name: str | None = Field(default=None, max_length=200)
    file_content: str | None = None
    auth_profile_name: str | None = Field(default=None, max_length=160)
    scenario_id: int | None = None
    description: str = Field(default="", max_length=300)
    sensitive: bool = False


class WebExecuteRequest(BaseModel):
    """Web UI 执行请求，支持直接执行步骤、可复用步骤资产或已审核的正式 Web 用例。"""

    name: str = Field(default="", max_length=200)
    case_id: int | None = None
    asset_id: int | None = None
    start_url: str = ""
    steps: list[dict[str, Any]] = Field(default_factory=list)
    browser: BrowserEngine = "chromium"
    headless: bool = True
    viewport_width: int = Field(default=1280, ge=320, le=3840)
    viewport_height: int = Field(default=720, ge=240, le=2160)
    environment_id: int | None = None
    auth_profile_id: int | None = None
    save_auth_profile_name: str | None = Field(default=None, max_length=160)
    test_data: dict[str, Any] = Field(default_factory=dict)
    timeout_ms: int = Field(default=15000, ge=1000, le=60000)
    max_duration_seconds: int = Field(default=120, ge=5, le=600)
    record_trace: bool = True
    allow_draft_debug: bool = False

    @model_validator(mode="after")
    def _check_target_or_case(self) -> WebExecuteRequest:
        if self.case_id is None and self.asset_id is None and not self.start_url:
            raise ValueError("未指定 case_id 或 asset_id 时必须提供 start_url")
        return self


class WebExploreRequest(BaseModel):
    """Agent 受控探索已授权页面并生成可审核 UI 草稿的请求。"""

    target_url: str = Field(..., min_length=8, max_length=1000)
    draft_title: str = Field(default="", max_length=200)
    page_object_name: str | None = Field(default=None, max_length=160)
    browser: BrowserEngine = "chromium"
    auth_profile_id: int | None = None
    environment_id: int | None = None
    suite_id: int | None = None
    max_elements: int = Field(default=12, ge=1, le=40)
    timeout_ms: int = Field(default=15000, ge=1000, le=60000)


class WebExploreDraftOut(BaseModel):
    """探索生成的草稿响应（写入测试管理模块，默认 review_status=draft）。"""

    case_id: int
    title: str
    review_status: str
    page_object_id: int | None = None
    run_id: int
    screenshot_artifact_id: int | None = None
    discovered_elements: list[dict[str, Any]]
    generated_steps: list[dict[str, Any]]


class WebDraftReviewRequest(BaseModel):
    """人工审核 Web UI 自动化草稿请求。"""

    decision: Literal["approved", "rejected"]
    note: str = Field(default="", max_length=500)


class WebBrowserStatusOut(BaseModel):
    """Playwright 浏览器运行时状态。"""

    browsers: dict[str, dict[str, Any]]
    active_runs: list[int]
    max_concurrency: int


class WebUiAssetCreate(BaseModel):
    """创建可复用 Web UI 步骤资产请求。"""

    name: str = Field(..., min_length=1, max_length=160)
    description: str = ""
    start_url: str = Field(default="", max_length=1000)
    steps_json: list[dict[str, Any]] = Field(default_factory=list)
    page_object_ids: list[int] = Field(default_factory=list)
    auth_profile_id: int | None = None


class WebUiAssetUpdate(BaseModel):
    """更新可复用 Web UI 步骤资产请求（携带 version / expected_version 乐观锁）。"""

    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = None
    start_url: str | None = Field(default=None, max_length=1000)
    steps_json: list[dict[str, Any]] | None = None
    page_object_ids: list[int] | None = None
    auth_profile_id: int | None = None
    version: int | None = Field(default=None, ge=1)
    expected_version: int | None = Field(default=None, ge=1)


class WebUiAssetCloneRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)


class WebUiAssetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    description: str
    start_url: str
    steps_json: list[dict[str, Any]]
    page_object_ids: list[int]
    auth_profile_id: int | None = None
    version: int
    is_archived: bool
    archived_at: datetime | None = None
    created_by: int | None = None
    created_at: datetime
    updated_at: datetime


class WebUiAssetBoundCaseRef(BaseModel):
    link_id: int
    case_id: int
    case_title: str
    case_version: int
    coverage_role: str
    is_required: bool
    status: str


class WebUiAssetRecentRunRef(BaseModel):
    run_id: int
    name: str
    status: str
    environment_id: int | None = None
    is_draft_debug: bool = False
    asset_version: int | None = None
    screenshot_artifact_ids: list[int] = Field(default_factory=list)
    trace_artifact_ids: list[int] = Field(default_factory=list)
    artifact_ids: list[int] = Field(default_factory=list)
    created_at: datetime


class WebUiAssetReferencesOut(BaseModel):
    """Web UI 步骤资产引用影响分析结果。"""

    asset_id: int
    bound_case_count: int
    active_link_count: int
    recent_run_count: int
    can_delete: bool
    bound_cases: list[WebUiAssetBoundCaseRef] = Field(default_factory=list)
    recent_runs: list[WebUiAssetRecentRunRef] = Field(default_factory=list)


class WebUiAssetBindCaseRequest(BaseModel):
    """将 Web UI 步骤资产绑定到业务测试用例的请求（默认仅部分覆盖，不自动宣称全量通过）。"""

    case_id: int = Field(..., ge=1)
    coverage_role: Literal["full", "partial"] = "partial"
    is_required: bool = False
    note: str = Field(default="", max_length=255)


class WebUiAssetRunOut(BaseModel):
    """Web UI 步骤资产或调试运行历史项（含步骤快照、截图与 Trace 产物引用）。"""

    run_id: int
    name: str
    status: str
    browser: str = "chromium"
    environment_id: int | None = None
    asset_id: int | None = None
    asset_version: int | None = None
    is_draft_debug: bool = False
    steps_snapshot: list[dict[str, Any]] = Field(default_factory=list)
    screenshot_artifact_ids: list[int] = Field(default_factory=list)
    trace_artifact_ids: list[int] = Field(default_factory=list)
    artifact_ids: list[int] = Field(default_factory=list)
    duration_ms: int = 0
    created_at: datetime
