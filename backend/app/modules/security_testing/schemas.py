"""业务系统安全测试 Pydantic v2 请求与响应契约模型。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.execution.schemas import TestRunOut

ScanMode = Literal["passive", "active"]
RiskLevel = Literal["critical", "high", "medium", "low", "info"]
SecurityCheckType = Literal[
    "headers",
    "tls",
    "auth_session",
    "access_control",
    "isolation",
    "input_validation",
    "sensitive_leak",
    "dependency_audit",
    "source_code_audit",
    "secret_scan",
    "zap",
]


class SecurityScanConfigCreate(BaseModel):
    target_id: int
    environment_id: int | None = None
    name: str = Field(..., min_length=1, max_length=160)
    scan_mode: ScanMode = "passive"
    auth_credential_id: int | None = None
    zap_api_url: str = Field(default="", max_length=500)
    options: dict[str, Any] = Field(default_factory=dict)


class SecurityScanConfigUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    environment_id: int | None = None
    scan_mode: ScanMode | None = None
    auth_credential_id: int | None = None
    zap_api_url: str | None = Field(default=None, max_length=500)
    options: dict[str, Any] | None = None


class SecurityScanConfigCloneRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)


class SecurityScanConfigOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    target_id: int
    environment_id: int | None = None
    name: str
    scan_mode: str
    zap_api_url: str = ""
    options: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class ActiveScanApprovalRequest(BaseModel):
    """主动安全测试人工审批请求（仅非生产环境且目标开启 allow_active_scan 时允许）。"""

    approved: bool = True
    approval_note: str = Field(..., min_length=2, max_length=500)


class SecurityExecuteRequest(BaseModel):
    """单次安全扫描执行覆盖参数（可选，缺省使用配置中的边界策略）。"""

    check_types: list[SecurityCheckType] | None = None
    timeout_seconds: int | None = Field(default=None, ge=5, le=600)
    rate_limit_rps: float | None = Field(default=None, ge=0.5, le=20.0)
    max_requests: int | None = Field(default=None, ge=1, le=200)


class SecurityFindingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    run_id: int
    scan_config_id: int | None = None
    title: str
    risk_level: str
    cwe_id: str
    url: str
    evidence: str
    remediation: str
    review_status: str
    defect_id: int | None = None
    created_at: datetime


class SecurityDefectDraftOut(BaseModel):
    """从安全发现生成的待确认缺陷草稿（不直接写入 defects 表）。"""

    finding_id: int
    project_id: int
    run_id: int
    title: str
    category: str = "security"
    severity: str
    priority: str
    reproduction_steps: str
    actual_result: str
    expected_result: str
    requires_human_confirmation: bool = True


class FindingReviewRequest(BaseModel):
    """安全发现人工复核请求；转为正式缺陷必须 review_status=confirmed。"""

    review_status: Literal["confirmed", "false_positive"]
    convert_to_defect: bool = False
    defect_title: str | None = Field(default=None, max_length=255)
    defect_severity: Literal["critical", "high", "medium", "low"] | None = None
    assignee_user_id: int | None = None


class SecurityEnginesStatusOut(BaseModel):
    """本机安全检查引擎可用性探测结果。"""

    engines: dict[str, dict[str, Any]]
    active_runs: list[int]


class SecurityFindingRetestOut(BaseModel):
    """针对单条历史安全发现的快捷重测结果（含是否仍检出与修复判定）。"""

    run: TestRunOut
    finding_id: int
    source_run_id: int
    scan_config_id: int
    check_types_used: list[str]
    still_present: bool
    remediated: bool
