"""自动化中心流水线 Provider 的统一契约。

定义 ProviderError、统一执行结果 ProviderExecution、连接检测结果 ProviderConnectionResult
以及远程任务项 RemoteJob，供 MCP 流水线适配器与上层编排服务解耦协作。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol


class ProviderError(Exception):
    """Provider 调用失败；message 必须已经去除认证信息。"""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        *,
        is_timeout: bool = False,
        is_tool_error: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.is_timeout = is_timeout
        self.is_tool_error = is_tool_error


@dataclass(frozen=True)
class RemoteJob:
    """远端流水线 / Jenkins Job 摘要（含可选的参数化构建声明）。"""

    full_name: str
    name: str
    url: str = ""
    description: str = ""
    buildable: bool = True
    parameters: tuple[str, ...] = ()
    parameterized: bool | None = None


@dataclass(frozen=True)
class ProviderExecution:
    """各平台映射后的统一运行结果。"""

    provider_type: str
    external_run_id: str | None = None
    queue_id: str | None = None
    build_number: str | None = None
    run_url: str | None = None
    status: str = "PENDING"
    external_status: str = ""
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int | None = None
    error_message: str | None = None
    trigger_source: str = "MANUAL"
    uncertain: bool = False
    actual_commit_sha: str | None = None
    build_parameters: dict[str, str] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)


@dataclass(frozen=True)
class ProviderConnectionResult:
    """连接测试与工具能力评估的统一结果。"""

    ok: bool
    message: str
    executable_ready: bool = False
    service_version: str | None = None
    server_name: str | None = None
    discovered_tools: list[dict[str, Any]] = field(default_factory=list)
    capabilities: dict[str, Any] = field(default_factory=dict)
    missing_required_tools: list[str] = field(default_factory=list)


class AutomationProvider(Protocol):
    """Provider 层执行接口。"""

    provider_type: str

    def test_connection(self, resource_id: str | None = None) -> ProviderConnectionResult: ...

    def list_jobs(self, parent_full_name: str | None = None) -> list[RemoteJob]: ...

    def inspect_job_parameters(self, resource_id: str) -> list[str] | None: ...

    def trigger_run(self, resource_id: str, params: dict[str, Any]) -> ProviderExecution: ...

    def get_run(
        self,
        resource_id: str,
        external_run_id: str | None = None,
        *,
        queue_id: str | None = None,
        build_number: str | None = None,
    ) -> ProviderExecution: ...

    def stop_run(
        self,
        resource_id: str,
        external_run_id: str | None = None,
        *,
        queue_id: str | None = None,
        build_number: str | None = None,
    ) -> bool: ...

    def get_log(
        self,
        resource_id: str,
        external_run_id: str | None = None,
        *,
        build_number: str | None = None,
        max_bytes: int = 200_000,
    ) -> str | None: ...
