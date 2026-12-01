"""Mock 管理 Pydantic Schema（规则、异常故障注入、场景状态与请求日志）。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

MockHttpMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]


class MockFaultConfig(BaseModel):
    """异常响应与故障注入配置。"""

    type: Literal["none", "malformed_json", "empty_body", "timeout_simulation"] = "none"
    status_code: int | None = Field(default=None, ge=100, le=599)
    extra_delay_ms: int = Field(default=0, ge=0, le=5000)


class MockRuleCreate(BaseModel):
    environment_id: int | None = None
    name: str = Field(..., min_length=1, max_length=160)
    method: MockHttpMethod = "GET"
    path_pattern: str = Field(..., min_length=1, max_length=500)
    match_headers: dict[str, str] = Field(default_factory=dict)
    match_query: dict[str, str] = Field(default_factory=dict)
    match_body: dict[str, Any] | str | None = None
    response_status: int = Field(default=200, ge=100, le=599)
    response_headers: dict[str, str] = Field(default_factory=dict)
    response_body: Any = None
    delay_ms: int = Field(default=0, ge=0, le=10000)
    fault_config: MockFaultConfig | None = None
    scenario_name: str | None = None
    required_state: str | None = None
    next_state: str | None = None
    enabled: bool = True


class MockRuleUpdate(BaseModel):
    environment_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=160)
    method: MockHttpMethod | None = None
    path_pattern: str | None = Field(default=None, min_length=1, max_length=500)
    match_headers: dict[str, str] | None = None
    match_query: dict[str, str] | None = None
    match_body: dict[str, Any] | str | None = None
    response_status: int | None = Field(default=None, ge=100, le=599)
    response_headers: dict[str, str] | None = None
    response_body: Any = None
    delay_ms: int | None = Field(default=None, ge=0, le=10000)
    fault_config: MockFaultConfig | None = None
    scenario_name: str | None = None
    required_state: str | None = None
    next_state: str | None = None
    enabled: bool | None = None


class MockRuleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    environment_id: int | None = None
    name: str
    method: str
    path_pattern: str
    match_headers: dict[str, str] = Field(default_factory=dict)
    match_query: dict[str, str] = Field(default_factory=dict)
    match_body: Any = None
    response_status: int
    response_headers: dict[str, str] = Field(default_factory=dict)
    response_body: Any = None
    delay_ms: int
    fault_config: dict[str, Any] | None = None
    scenario_name: str | None = None
    required_state: str | None = None
    next_state: str | None = None
    wiremock_stub_id: str | None = None
    enabled: bool
    created_at: datetime


class MockLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    rule_id: int | None = None
    method: str
    path: str
    request_headers: dict[str, Any] = Field(default_factory=dict)
    request_body: str = ""
    response_status: int
    created_at: datetime


class MockScenarioStateOut(BaseModel):
    scenario_name: str
    current_state: str
