"""自动化测试中心接口契约。

定义流水线 MCP 连接、远端任务发现、自动化项目绑定、执行记录及历史 Allure 报告的请求与响应模型。
所有凭据字段（mcp_secret）只出现在写入请求中，响应中仅返回是否已配置的布尔值。
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator, model_validator

ProviderType = Literal["MCP"]
CodeRepositoryProvider = Literal["CODEUP", "GIT_HTTP"]
McpAuthType = Literal["none", "bearer", "basic"]
McpServerProfile = Literal["jenkins", "custom"]
BindingStatus = Literal["BOUND", "REBIND_REQUIRED", "LOCAL_ONLY"]
NotifyCondition = Literal["ALWAYS", "ONLY_FAILED", "NEVER"]
ExecutionStatus = Literal["PENDING", "RUNNING", "SUCCESS", "FAILED", "CANCELLED", "TIMEOUT", "UNVERIFIED"]
CommitMatchStatus = Literal["MATCHED", "MISMATCH", "UNREPORTED", "UNKNOWN"]

_PARAM_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


def _validate_http_url(value: str, label: str) -> str:
    """校验 HTTP/HTTPS 地址格式，禁止内嵌凭据、查询参数或片段。"""
    normalized = value.strip()
    parsed = urlsplit(normalized)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"{label}必须是有效的 HTTP 或 HTTPS URL")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError(f"{label}不能包含账号密码、查询参数或 URL 片段")
    return normalized


def _validate_mcp_endpoint(value: str) -> str:
    """校验 MCP Streamable HTTP 地址格式，禁止在 URL 中内嵌凭据、查询参数或片段。"""
    return _validate_http_url(value, "MCP 地址")


def _validate_resource_path(value: str | None) -> str:
    """校验远端流水线 / Jenkins Job 全路径，防止路径穿越和控制字符。"""
    if value is None:
        raise ValueError("远端任务标识不能为空")
    path = value.strip().strip("/")
    segments = path.split("/")
    if (
        not path
        or len(path) > 255
        or any(
            not part
            or part in {".", ".."}
            or part.strip() != part
            or re.search(r"[\\?#%\x00-\x1f]", part)
            for part in segments
        )
    ):
        raise ValueError("远端任务标识不合法")
    return path


class IntegrationCreate(BaseModel):
    """创建项目级流水线 MCP 连接。明文凭据只在写入时传入，入库前加密。"""

    provider_type: ProviderType = "MCP"
    name: str = Field(min_length=1, max_length=100)
    mcp_endpoint: str = Field(min_length=1, max_length=1000)
    mcp_auth_type: McpAuthType = "basic"
    mcp_username: str | None = Field(None, max_length=200)
    mcp_secret: str | None = Field(None, max_length=4000)
    mcp_server_profile: McpServerProfile = "jenkins"
    mcp_tool_mapping: dict[str, Any] | None = None
    enabled: bool = True
    default_timeout_seconds: int = Field(3600, ge=60, le=10800)

    @field_validator("name", "mcp_endpoint", "mcp_username", mode="before")
    @classmethod
    def strip_text(cls, value: Any) -> Any:
        """去除首尾空白，避免隐性空格导致认证或名称冲突。"""
        return value.strip() if isinstance(value, str) else value

    @field_validator("mcp_endpoint")
    @classmethod
    def endpoint_valid(cls, value: str) -> str:
        """校验 MCP 地址合法性。"""
        return _validate_mcp_endpoint(value)

    @model_validator(mode="after")
    def auth_fields_valid(self) -> "IntegrationCreate":
        """按认证方式校验必填项。"""
        if self.mcp_auth_type == "bearer" and not self.mcp_secret:
            raise ValueError("Bearer 认证必须填写访问令牌")
        if self.mcp_auth_type == "basic":
            if not self.mcp_username:
                raise ValueError("Basic 认证必须填写用户名")
            if not self.mcp_secret:
                raise ValueError("Basic 认证必须填写 API Token")
        return self


class IntegrationUpdate(BaseModel):
    """更新流水线 MCP 连接。凭据留空表示沿用原加密值。"""

    name: str | None = Field(None, min_length=1, max_length=100)
    mcp_endpoint: str | None = Field(None, min_length=1, max_length=1000)
    mcp_auth_type: McpAuthType | None = None
    mcp_username: str | None = Field(None, max_length=200)
    mcp_secret: str | None = Field(None, max_length=4000)
    mcp_server_profile: McpServerProfile | None = None
    mcp_tool_mapping: dict[str, Any] | None = None
    enabled: bool | None = None
    default_timeout_seconds: int | None = Field(None, ge=60, le=10800)

    @field_validator("name", "mcp_endpoint", "mcp_username", mode="before")
    @classmethod
    def strip_optional_text(cls, value: Any) -> Any:
        """清理可选文本字段的首尾空白。"""
        return value.strip() if isinstance(value, str) else value

    @field_validator("mcp_endpoint")
    @classmethod
    def endpoint_valid(cls, value: str | None) -> str | None:
        """更新 MCP 地址时同样校验格式。"""
        if value is None:
            return None
        return _validate_mcp_endpoint(value)


class IntegrationResponse(BaseModel):
    """流水线 MCP 连接响应，不包含任何明文凭据。"""

    id: int
    project_id: int
    name: str
    provider_type: str = "MCP"
    enabled: bool = True
    mcp_endpoint: str | None = None
    mcp_auth_type: str = "none"
    mcp_username: str | None = None
    secret_configured: bool = False
    mcp_server_profile: str = "jenkins"
    mcp_tool_mapping: dict[str, Any] = Field(default_factory=dict)
    connection_status: str = "unknown"
    executable_ready: bool = False
    discovered_tools: list[dict[str, Any]] = Field(default_factory=list)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    last_checked_at: datetime | None = None
    last_error: str | None = None
    default_timeout_seconds: int
    created_at: datetime
    updated_at: datetime | None = None


class IntegrationListResponse(BaseModel):
    """接入配置分页。"""

    items: list[IntegrationResponse]
    total: int
    page: int
    page_size: int


class ConnectionTestResponse(BaseModel):
    """MCP 连接测试与可执行能力评估结果。"""

    ok: bool
    executable_ready: bool = False
    message: str
    service_version: str | None = None
    server_name: str | None = None
    discovered_tools: list[dict[str, Any]] = Field(default_factory=list)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    missing_required_tools: list[str] = Field(default_factory=list)


class RemoteJobItem(BaseModel):
    """远端流水线 / Jenkins Job 列表项（可选携带参数化构建声明）。"""

    full_name: str
    name: str
    url: str = ""
    description: str = ""
    buildable: bool = True
    parameters: list[str] = Field(default_factory=list)
    parameterized: bool | None = None


class RemoteJobListResponse(BaseModel):
    """远端任务列表响应。"""

    items: list[RemoteJobItem]


class CheckoutParamConfig(BaseModel):
    """所选仓库、分支与提交传递给 Jenkins Job 的参数映射约定。"""

    branch_param: str = Field("BRANCH", max_length=64)
    commit_param: str = Field("GIT_COMMIT", max_length=64)
    repo_url_param: str = Field("REPO_URL", max_length=64)
    run_id_param: str = Field("PLATFORM_EXECUTION_ID", max_length=64)
    pass_commit_sha: bool = True
    pass_repo_url: bool = True

    @field_validator("branch_param", "commit_param", "repo_url_param", "run_id_param", mode="before")
    @classmethod
    def normalize_param_key(cls, value: Any) -> str:
        """校验参数名为合法环境变量/Jenkins 参数键，允许留空表示不传递。"""
        if value is None:
            return ""
        text = str(value).strip()
        if not text:
            return ""
        if not _PARAM_KEY_RE.fullmatch(text):
            raise ValueError(f"构建参数名不合法：{text}")
        return text


class CodeRepositoryCreate(BaseModel):
    """创建项目级代码仓库绑定（支持通用 Git HTTP 用户名/密码与云效 Codeup OpenAPI）。"""

    provider: CodeRepositoryProvider = "CODEUP"
    name: str = Field(min_length=1, max_length=120)
    api_base_url: str = Field("https://openapi-rdc.aliyuncs.com", max_length=300)
    organization_id: str = Field("", max_length=100)
    repository_id: str = Field("", max_length=255)
    repository_url: str = Field("", max_length=500)
    auth_username: str = Field("", max_length=200)
    default_branch: str = Field("", max_length=200)
    access_token: str = Field("", max_length=4000)
    enabled: bool = True

    @field_validator(
        "name",
        "api_base_url",
        "organization_id",
        "repository_id",
        "repository_url",
        "auth_username",
        "default_branch",
        mode="before",
    )
    @classmethod
    def strip_repo_text(cls, value: Any) -> Any:
        """清理字符串首尾空白。"""
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def validate_provider_fields(self) -> "CodeRepositoryCreate":
        """按接入方式校验必填项与 URL 合法性。"""
        if self.provider == "GIT_HTTP":
            if not self.repository_url:
                raise ValueError("Git 仓库地址不能为空")
            self.repository_url = _validate_http_url(self.repository_url, "Git 仓库地址")
            if bool(self.auth_username) != bool(self.access_token):
                raise ValueError("Git HTTP 认证需同时填写用户名和密码；公开仓库可将两项均留空")
            # 通用 Git 模式不依赖 Codeup OpenAPI 字段，统一归一化为空串。
            self.api_base_url = ""
            self.organization_id = ""
            self.repository_id = ""
            return self

        if not self.api_base_url:
            raise ValueError("Codeup OpenAPI 地址不能为空")
        self.api_base_url = _validate_http_url(self.api_base_url, "Codeup OpenAPI 地址")
        if not self.organization_id:
            raise ValueError("请填写云效企业组织 ID")
        if not self.repository_id:
            raise ValueError("请填写 Codeup 仓库 ID 或路径")
        if not self.access_token:
            raise ValueError("请填写 Codeup 只读访问令牌")
        self.auth_username = ""
        return self


class CodeRepositoryUpdate(BaseModel):
    """更新代码仓库配置；access_token（令牌或 Git 密码）留空表示沿用原加密凭据。"""

    name: str | None = Field(None, min_length=1, max_length=120)
    api_base_url: str | None = Field(None, max_length=300)
    organization_id: str | None = Field(None, max_length=100)
    repository_id: str | None = Field(None, max_length=255)
    repository_url: str | None = Field(None, max_length=500)
    auth_username: str | None = Field(None, max_length=200)
    default_branch: str | None = Field(None, max_length=200)
    access_token: str | None = Field(None, max_length=4000)
    clear_credentials: bool = False
    enabled: bool | None = None

    @field_validator(
        "name",
        "api_base_url",
        "organization_id",
        "repository_id",
        "repository_url",
        "auth_username",
        "default_branch",
        mode="before",
    )
    @classmethod
    def strip_optional_repo_text(cls, value: Any) -> Any:
        """清理可选文本字段的首尾空白。"""
        return value.strip() if isinstance(value, str) else value

    @field_validator("api_base_url")
    @classmethod
    def api_base_valid(cls, value: str | None) -> str | None:
        """校验更新后的 Codeup OpenAPI 地址。"""
        if value is None or value == "":
            return value
        return _validate_http_url(value, "Codeup OpenAPI 地址")


class CodeRepositoryResponse(BaseModel):
    """项目代码仓库响应（绝不返回明文访问令牌或 Git 密码）。"""

    id: int
    project_id: int
    name: str
    provider: str = "CODEUP"
    api_base_url: str
    organization_id: str
    repository_id: str
    repository_url: str
    auth_username: str = ""
    default_branch: str
    remote_default_branch: str | None = None
    token_configured: bool = False
    connection_status: str = "unknown"
    last_checked_at: datetime | None = None
    last_error: str | None = None
    enabled: bool = True
    created_at: datetime
    updated_at: datetime | None = None


class CodeRepositoryListResponse(BaseModel):
    """代码仓库分页列表。"""

    items: list[CodeRepositoryResponse]
    total: int
    page: int
    page_size: int


class CodeRepositoryTestResponse(BaseModel):
    """代码仓库只读连通性测试结果。"""

    ok: bool
    message: str
    repository_url: str = ""
    remote_default_branch: str | None = None
    resolved_default_branch: str = ""
    needs_default_branch_selection: bool = False
    branch_sample_count: int = 0


class CodeBranchItem(BaseModel):
    """远端代码库真实分支项。"""

    name: str
    commit_sha: str
    commit_short_sha: str
    commit_title: str = ""
    committed_at: str | None = None
    default_branch: bool = False
    protected: bool = False


class CodeBranchListResponse(BaseModel):
    """远端代码库分支分页响应。"""

    items: list[CodeBranchItem]
    page: int
    per_page: int
    next_page: int | None = None
    total: int | None = None
    total_pages: int | None = None
    default_branch: str = ""


class AutomationProjectCreate(BaseModel):
    """创建自动化项目，可选绑定代码仓库和流水线。"""

    integration_config_id: int | None = None
    code_repository_id: int | None = None
    name: str = Field(min_length=1, max_length=120)
    description: str = Field("", max_length=500)
    repository_url: str = Field("", max_length=500)
    repository_id: str = Field("", max_length=64)
    pipeline_id: str | None = Field(None, max_length=255)
    pipeline_name: str = Field("", max_length=120)
    default_branch: str = Field("", max_length=200)
    default_environment: str = Field("", max_length=100)
    pytest_args: str = Field("", max_length=500)
    test_tags: str = Field("", max_length=300)
    test_scope: str = Field("", max_length=500)
    pipeline_params: dict[str, str] = Field(default_factory=dict)
    checkout_param_config: CheckoutParamConfig | None = None
    timeout_seconds: int = Field(3600, ge=60, le=10800)
    notification_channel_id: int | None = None
    notify_condition: NotifyCondition = "ALWAYS"

    @field_validator("pipeline_id")
    @classmethod
    def pipeline_id_safe(cls, value: str | None) -> str | None:
        """校验远端 Job 全路径。"""
        return _validate_resource_path(value) if value else None

    @model_validator(mode="after")
    def validate_pipeline_binding(self) -> "AutomationProjectCreate":
        """远端任务和连接成对保存，本地项目可省略两者。"""
        if (self.integration_config_id is None) != (self.pipeline_id is None):
            raise ValueError("流水线连接和远端任务必须同时指定")
        return self


class AutomationProjectUpdate(BaseModel):
    """更新自动化项目，或将待重新绑定项目重新绑定到新的 MCP 连接与远端任务。"""

    name: str | None = Field(None, min_length=1, max_length=120)
    description: str | None = Field(None, max_length=500)
    code_repository_id: int | None = None
    clear_code_repository: bool = False
    repository_url: str | None = Field(None, max_length=500)
    repository_id: str | None = Field(None, max_length=64)
    pipeline_id: str | None = Field(None, max_length=255)
    pipeline_name: str | None = Field(None, max_length=120)
    default_branch: str | None = Field(None, max_length=200)
    default_environment: str | None = Field(None, max_length=100)
    pytest_args: str | None = Field(None, max_length=500)
    test_tags: str | None = Field(None, max_length=300)
    test_scope: str | None = Field(None, max_length=500)
    pipeline_params: dict[str, str] | None = None
    checkout_param_config: CheckoutParamConfig | None = None
    timeout_seconds: int | None = Field(None, ge=60, le=10800)
    notification_channel_id: int | None = None
    clear_notification_channel: bool = False
    notify_condition: NotifyCondition | None = None
    enabled: bool | None = None
    integration_config_id: int | None = None

    @field_validator("pipeline_id")
    @classmethod
    def pipeline_id_safe(cls, value: str | None) -> str | None:
        """更新远端任务标识时同样校验路径安全。"""
        return _validate_resource_path(value) if value is not None else None


class AutomationProjectResponse(BaseModel):
    """自动化项目及绑定状态、代码仓库与最近执行摘要。"""

    id: int
    project_id: int
    integration_config_id: int | None
    integration_config_name: str = ""
    code_repository_id: int | None = None
    code_repository_name: str = ""
    code_repository_provider: str | None = None
    provider_type: str = "MCP"
    binding_status: BindingStatus = "BOUND"
    legacy_provider_type: str | None = None
    name: str
    description: str
    repository_url: str
    repository_id: str
    pipeline_id: str
    pipeline_name: str
    default_branch: str
    default_environment: str
    pytest_args: str
    test_tags: str
    test_scope: str
    pipeline_params: dict[str, str]
    checkout_param_config: CheckoutParamConfig = Field(default_factory=CheckoutParamConfig)
    timeout_seconds: int
    notification_channel_id: int | None
    notify_condition: str
    enabled: bool
    last_status: str | None = None
    last_execution_at: datetime | None = None
    created_at: datetime


class AutomationProjectListResponse(BaseModel):
    """自动化项目分页。"""

    items: list[AutomationProjectResponse]
    total: int
    page: int
    page_size: int


class ExecutionTrigger(BaseModel):
    """手动触发参数化构建。留空字段使用自动化项目默认值。"""

    branch: str | None = Field(None, max_length=200)
    environment_name: str | None = Field(None, max_length=100)
    pytest_args: str | None = Field(None, max_length=500)
    test_tags: str | None = Field(None, max_length=300)
    test_scope: str | None = Field(None, max_length=500)
    pipeline_id: str | None = Field(None, max_length=255)
    extra_params: dict[str, str] | None = None
    idempotency_key: str | None = Field(None, max_length=120)

    @field_validator("pipeline_id")
    @classmethod
    def resource_path_safe(cls, value: str | None) -> str | None:
        """校验手动指定的远端任务标识。"""
        return _validate_resource_path(value) if value else value

    @field_validator("idempotency_key")
    @classmethod
    def idempotency_key_safe(cls, value: str | None) -> str | None:
        """幂等键只接受可见且可入库的短标识。"""
        if value is None or value == "":
            return None
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{8,120}", value):
            raise ValueError("幂等键不合法")
        return value


class LocalExecutionTrigger(BaseModel):
    """从本机配置中选定脚本、环境及预览时的 HEAD。"""

    model_config = {"extra": "forbid"}
    profile: str = Field(min_length=1, max_length=120)
    script: str = Field(min_length=1, max_length=500)
    commit_sha: str = Field(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")
    branch: str = Field(max_length=200)
    environment_name: str = Field("", max_length=100)
    idempotency_key: str = Field(pattern=r"^[A-Za-z0-9_.:-]{8,120}$")


class LocalExecutionSnapshot(BaseModel):
    """持久化运行前的工作区证据和进程退出信息。"""

    profile: str
    script: str
    script_sha256: str
    worktree_dirty: bool
    worktree_status: list[str]
    worktree_status_sha256: str
    worktree_status_truncated: bool
    exit_code: int | None = None
    log_truncated: bool = False


class ExecutionResponse(BaseModel):
    """执行记录。同时保留平台执行 ID、队列 ID、构建号、代码版本追溯及历史平台信息。"""

    id: int
    project_id: int
    automation_project_id: int
    automation_project_name: str
    integration_config_id: int | None = None
    integration_config_name: str = ""
    code_repository_id: int | None = None
    repository_name: str = ""
    repository_url: str = ""
    pipeline_id: str
    pipeline_run_id: str | None
    external_queue_id: str | None = None
    external_build_number: str | None = None
    provider_type: str = "MCP"
    legacy_provider_type: str | None = None
    external_run_url: str = ""
    trigger_source: str
    status: ExecutionStatus
    dispatch_state: str = "CONFIRMED"
    sync_stopped: bool = False
    branch: str
    environment_name: str
    pytest_args: str
    test_tags: str
    test_scope: str
    git_commit: str
    expected_commit_sha: str = ""
    actual_commit_sha: str = ""
    commit_match_status: CommitMatchStatus = "UNKNOWN"
    checkout_warning: str = ""
    external_status: str
    stop_requested: bool = False
    stop_reason: Literal["CANCELLED", "TIMEOUT"] | None = None
    log_excerpt: str
    error_message: str
    started_at: datetime | None
    finished_at: datetime | None
    duration_ms: int | None
    notify_status: str
    report_id: int | None
    local_execution: LocalExecutionSnapshot | None = None
    created_at: datetime


class ExecutionListResponse(BaseModel):
    """执行历史分页。"""

    items: list[ExecutionResponse]
    total: int
    page: int
    page_size: int


class ConsoleLogResponse(BaseModel):
    """构建日志响应。"""

    execution_id: int
    content: str
    truncated: bool


class ReportResponse(BaseModel):
    """Allure 报告元数据（兼容查看历史云效 Flow / Dagu 报告）。"""

    id: int
    execution_id: int
    project_id: int
    automation_project_id: int
    automation_project_name: str
    status: str
    total_cases: int
    passed_cases: int
    failed_cases: int
    broken_cases: int
    skipped_cases: int
    unknown_cases: int
    pass_rate: float
    duration_ms: int | None
    suite_summary: list[dict]
    history_included: bool
    branch: str
    environment_name: str
    repository_name: str = ""
    repository_url: str = ""
    git_commit: str
    expected_commit_sha: str = ""
    actual_commit_sha: str = ""
    commit_match_status: CommitMatchStatus = "UNKNOWN"
    checkout_warning: str = ""
    external_build_number: str | None = None
    external_queue_id: str | None = None
    provider_type: str = "MCP"
    external_run_url: str = ""
    generated_at: datetime | None
    created_at: datetime


class ReportListResponse(BaseModel):
    """报告分页。"""

    items: list[ReportResponse]
    total: int
    page: int
    page_size: int


class ReportGrantResponse(BaseModel):
    """短期报告访问地址。token 只在这一次响应中出现。"""

    token: str
    expires_at: datetime
    index_url: str


class ReportCompareResponse(BaseModel):
    """两次报告的统计差。"""

    left: ReportResponse
    right: ReportResponse
    delta: dict[str, float]
