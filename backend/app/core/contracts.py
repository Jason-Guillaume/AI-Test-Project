"""全平台并行开发公共架构契约（类型、协议与领域边界定义）。

各领域 Agent 跨模块集成时必须遵守本文件定义的契约数据结构与接口协议，
避免私自创建重复状态机、重复结果结构或绕过权限上下文。
"""
from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

# ─── 1. 执行与报告协议（Job / TestRun / TestResult / Artifact / Report） ────────

JobStatus = Literal["queued", "running", "succeeded", "failed", "cancelled", "timeout"]
RunType = Literal["manual", "api", "scenario", "web", "local_pipeline", "security", "ci_import"]
ResultStatus = Literal["passed", "failed", "blocked", "skipped", "error"]
ArtifactKind = Literal["screenshot", "trace", "video", "log", "allure", "report", "attachment"]
NotificationSeverity = Literal["info", "warning", "error"]
ToolRiskLevel = Literal["read_only", "write_low", "side_effect_high"]


class JobContract(BaseModel):
    """全平台唯一异步/同步作业契约。"""

    id: int
    organization_id: int
    project_id: int
    job_type: str
    status: JobStatus = "queued"
    idempotency_key: str | None = None
    timeout_seconds: int = Field(default=300, ge=5, le=7200)
    progress: int = Field(default=0, ge=0, le=100)
    error_message: str = ""
    created_at: datetime


class TestResultContract(BaseModel):
    """全平台唯一用例/步骤/扫描项结果明细契约。"""

    case_id: int | None = None
    case_title: str
    status: ResultStatus
    duration_ms: int = Field(default=0, ge=0)
    actual_result: str = ""
    error_message: str = ""
    step_logs: list[dict[str, Any]] = Field(default_factory=list)
    metrics_json: dict[str, Any] = Field(default_factory=dict)


class TestRunContract(BaseModel):
    """全平台唯一测试执行批次契约。"""

    id: int
    organization_id: int
    project_id: int
    job_id: int | None = None
    run_type: RunType
    name: str
    status: str
    total_count: int = 0
    passed_count: int = 0
    failed_count: int = 0
    skipped_count: int = 0
    duration_ms: int = 0
    summary_json: dict[str, Any] = Field(default_factory=dict)


class ArtifactContract(BaseModel):
    """测试产物元数据与受控访问契约（大文件落受控目录，不入数据库）。"""

    id: int
    project_id: int
    run_id: int | None = None
    result_id: int | None = None
    kind: ArtifactKind
    name: str
    content_type: str = "application/octet-stream"
    storage_path: str
    size_bytes: int = Field(default=0, ge=0)
    sha256: str = ""


class ReportContract(BaseModel):
    """测试报告统一输出契约。"""

    id: int
    project_id: int
    run_id: int | None = None
    report_type: str
    title: str
    summary_json: dict[str, Any] = Field(default_factory=dict)
    artifact_ids: list[int] = Field(default_factory=list)


# ─── 2. 本地 Runner 调用与任务取消契约（严禁外部 CI 平台） ─────────────────────


class TaskCancellationToken:
    """线程安全的本地执行任务取消令牌。"""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._reason: str = ""
        self._cancelled_at: datetime | None = None

    def cancel(self, reason: str = "用户主动取消") -> None:
        """触发取消信号。"""
        if not self._event.is_set():
            self._reason = reason
            self._cancelled_at = datetime.now(UTC)
            self._event.set()

    @property
    def is_cancelled(self) -> bool:
        """检查任务是否已收到取消信号。"""
        return self._event.is_set()

    @property
    def reason(self) -> str:
        """获取取消原因。"""
        return self._reason

    @property
    def cancelled_at(self) -> datetime | None:
        """获取取消时间戳。"""
        return self._cancelled_at


class LocalRunnerRequest(BaseModel):
    """平台内部本地 Runner 调用请求契约。"""

    job_id: int
    project_id: int
    workspace_key: str = Field(..., min_length=1, max_length=120)
    runner_kind: Literal["pytest", "api_suite", "scenario", "web_playwright", "security_scan"]
    target_ref: str = Field(..., min_length=1, max_length=300)
    env_vars: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: int = Field(default=300, ge=5, le=3600)


class LocalRunnerResult(BaseModel):
    """本地 Runner 执行结果契约。"""

    status: JobStatus
    exit_code: int = 0
    duration_ms: int = Field(default=0, ge=0)
    stdout_artifact_path: str | None = None
    stderr_artifact_path: str | None = None
    results: list[TestResultContract] = Field(default_factory=list)
    error_message: str = ""


class LocalRunnerProtocol(Protocol):
    """本地受控执行器抽象协议。"""

    def execute(
        self,
        request: LocalRunnerRequest,
        *,
        cancellation: TaskCancellationToken | None = None,
    ) -> LocalRunnerResult: ...


# ─── 3. 业务场景执行契约 ──────────────────────────────────────────────────────


class ScenarioStepSpec(BaseModel):
    """业务场景单步编排规格。"""

    step_order: int = Field(..., ge=1)
    name: str = Field(..., min_length=1, max_length=200)
    step_type: Literal["api", "web", "data_setup", "assertion", "wait"]
    target_ref_id: int | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    extractors: dict[str, str] = Field(default_factory=dict)
    assertions: list[dict[str, Any]] = Field(default_factory=list)
    continue_on_failure: bool = False


@dataclass
class ScenarioExecutionContext:
    """业务场景运行态上下文（串联变量提取与取消信号）。"""

    project_id: int
    environment_id: int | None = None
    variables: dict[str, Any] = field(default_factory=dict)
    step_logs: list[dict[str, Any]] = field(default_factory=list)
    cancellation: TaskCancellationToken = field(default_factory=TaskCancellationToken)


# ─── 4. Agent Tool 注册与调用契约（唯一 Pydantic AI Runtime） ────────────────


@dataclass(frozen=True)
class AgentToolSpec:
    """Agent 工具注册元数据规格。"""

    name: str
    description: str
    risk_level: ToolRiskLevel
    required_project_role: Literal["viewer", "tester", "owner"] = "viewer"
    requires_human_approval: bool = False
    handler: Callable[..., Any] | None = None


class AgentToolRegistryProtocol(Protocol):
    """Agent 工具注册中心协议。"""

    def list_tools(self) -> list[AgentToolSpec]: ...

    def get_tool(self, name: str) -> AgentToolSpec | None: ...


# ─── 5. RAG 检索与引用结果契约 ───────────────────────────────────────────────


class RagQueryRequest(BaseModel):
    """项目级 RAG 知识检索请求。"""

    project_id: int
    query: str = Field(..., min_length=1, max_length=1000)
    top_k: int = Field(default=5, ge=1, le=20)
    min_score: float = Field(default=0.0, ge=0.0, le=1.0)
    document_ids: list[int] | None = None


class RagCitation(BaseModel):
    """RAG 检索引用片段（显式标记为不可信外部文本数据）。"""

    document_id: int
    document_title: str
    chunk_id: int
    chunk_index: int
    score: float
    snippet: str
    source_uri: str = ""
    untrusted_data: Literal[True] = True


class RagSearchResponse(BaseModel):
    """RAG 检索响应契约。"""

    query: str
    retrieval_mode: Literal["hybrid", "vector", "keyword"] = "keyword"
    latency_ms: int = Field(default=0, ge=0)
    citations: list[RagCitation] = Field(default_factory=list)


class RagRetrieverProtocol(Protocol):
    """知识库检索服务协议。"""

    def search(self, request: RagQueryRequest) -> RagSearchResponse: ...


# ─── 6. 回收站与站内通知契约 ─────────────────────────────────────────────────


class RecycleBinItem(BaseModel):
    """通用回收站条目展示契约。"""

    resource_type: str
    resource_id: int
    organization_id: int | None = None
    project_id: int | None = None
    name: str
    deleted_at: datetime


class NotificationEvent(BaseModel):
    """站内通知与受控 Webhook 通知事件契约（no-throw 语义）。"""

    organization_id: int
    project_id: int | None = None
    recipient_user_ids: list[int] = Field(default_factory=list)
    event_type: str
    title: str
    content: str
    resource_type: str = ""
    resource_id: str = ""
    severity: NotificationSeverity = "info"


class NotificationDispatcherProtocol(Protocol):
    """通知分发器协议（内部捕获异常，不得阻断主事务）。"""

    def dispatch(self, event: NotificationEvent) -> None: ...
