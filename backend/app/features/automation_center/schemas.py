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
McpAuthType = Literal["none", "bearer", "basic"]
McpServerProfile = Literal["jenkins", "custom"]
BindingStatus = Literal["BOUND", "REBIND_REQUIRED"]
NotifyCondition = Literal["ALWAYS", "ONLY_FAILED", "NEVER"]
ExecutionStatus = Literal["PENDING", "RUNNING", "SUCCESS", "FAILED", "CANCELLED", "TIMEOUT", "UNVERIFIED"]


def _validate_mcp_endpoint(value: str) -> str:
    """校验 MCP Streamable HTTP 地址格式，禁止在 URL 中内嵌凭据、查询参数或片段。"""
    normalized = value.strip()
    parsed = urlsplit(normalized)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("MCP 地址必须是有效的 HTTP 或 HTTPS URL")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("MCP 地址不能包含账号密码、查询参数或 URL 片段")
    return normalized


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
    """远端流水线 / Jenkins Job 列表项。"""

    full_name: str
    name: str
    url: str = ""
    description: str = ""
    buildable: bool = True


class RemoteJobListResponse(BaseModel):
    """远端任务列表响应。"""

    items: list[RemoteJobItem]


class AutomationProjectCreate(BaseModel):
    """创建自动化项目并绑定一个 MCP 连接与远端任务。"""

    integration_config_id: int
    name: str = Field(min_length=1, max_length=120)
    description: str = Field("", max_length=500)
    repository_url: str = Field("", max_length=500)
    repository_id: str = Field("", max_length=64)
    pipeline_id: str = Field(min_length=1, max_length=255)
    pipeline_name: str = Field("", max_length=120)
    default_branch: str = Field("master", max_length=200)
    default_environment: str = Field("", max_length=100)
    pytest_args: str = Field("", max_length=500)
    test_tags: str = Field("", max_length=300)
    test_scope: str = Field("", max_length=500)
    pipeline_params: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: int = Field(3600, ge=60, le=10800)
    notification_channel_id: int | None = None
    notify_condition: NotifyCondition = "ALWAYS"

    @field_validator("pipeline_id")
    @classmethod
    def pipeline_id_safe(cls, value: str) -> str:
        """校验远端 Job 全路径。"""
        return _validate_resource_path(value)


class AutomationProjectUpdate(BaseModel):
    """更新自动化项目，或将待重新绑定项目重新绑定到新的 MCP 连接与远端任务。"""

    name: str | None = Field(None, min_length=1, max_length=120)
    description: str | None = Field(None, max_length=500)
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
    """自动化项目及绑定状态、最近执行摘要。"""

    id: int
    project_id: int
    integration_config_id: int
    integration_config_name: str = ""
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


class ExecutionResponse(BaseModel):
    """执行记录。同时保留平台执行 ID、队列 ID、构建号及历史平台信息。"""

    id: int
    project_id: int
    automation_project_id: int
    automation_project_name: str
    integration_config_id: int | None = None
    integration_config_name: str = ""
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
    git_commit: str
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
