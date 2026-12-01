"""测试管理与业务场景 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class TestSuiteCreate(BaseModel):
    parent_id: int | None = None
    name: str = Field(..., min_length=1, max_length=160)
    description: str = ""
    execution_mode: Literal["serial", "parallel"] = "serial"
    max_concurrency: int = Field(default=4, ge=1, le=20)
    sort_order: int = 0
    tags: list[str] = Field(default_factory=list)


class TestSuiteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    parent_id: int | None = None
    name: str
    description: str
    execution_mode: str
    max_concurrency: int
    sort_order: int
    tags: list[str]
    created_at: datetime


class BusinessScenarioCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: str = ""
    input_params: dict[str, Any] = Field(default_factory=dict)
    steps: list[dict[str, Any]] = Field(default_factory=list)
    stop_on_failure: bool = True


class BusinessScenarioOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    description: str
    input_params: dict[str, Any]
    steps: list[dict[str, Any]]
    stop_on_failure: bool
    version: int
    created_at: datetime


class TestCaseCreate(BaseModel):
    suite_id: int | None = None
    api_definition_id: int | None = None
    scenario_id: int | None = None
    external_id: str | None = None
    title: str = Field(..., min_length=1, max_length=255)
    case_type: Literal["manual", "api", "web", "script", "scenario"] = "manual"
    priority: Literal["P0", "P1", "P2", "P3"] = "P2"
    preconditions: str = ""
    steps: list[dict[str, Any]] = Field(default_factory=list)
    test_data: dict[str, Any] = Field(default_factory=dict)
    expected_result: str = ""
    assertions: list[dict[str, Any]] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    is_idempotent: bool = True
    sort_order: int = 0


class TestCaseUpdate(BaseModel):
    suite_id: int | None = None
    api_definition_id: int | None = None
    scenario_id: int | None = None
    title: str | None = None
    priority: Literal["P0", "P1", "P2", "P3"] | None = None
    preconditions: str | None = None
    steps: list[dict[str, Any]] | None = None
    test_data: dict[str, Any] | None = None
    expected_result: str | None = None
    assertions: list[dict[str, Any]] | None = None
    tags: list[str] | None = None
    is_idempotent: bool | None = None
    change_note: str = ""


class TestCaseBatchUpdate(BaseModel):
    case_ids: list[int] = Field(..., min_length=1)
    suite_id: int | None = None
    priority: Literal["P0", "P1", "P2", "P3"] | None = None
    review_status: Literal["draft", "approved", "rejected"] | None = None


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
    api_definition_id: int | None = None
    scenario_id: int | None = None
    external_id: str | None = None
    title: str
    case_type: str
    priority: str
    review_status: str
    preconditions: str
    steps: list[dict[str, Any]]
    test_data: dict[str, Any]
    expected_result: str
    assertions: list[dict[str, Any]]
    tags: list[str]
    is_idempotent: bool
    sort_order: int
    version: int
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class TestPlanCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    version_name: str = ""
    environment_id: int | None = None
    owner_user_id: int | None = None
    description: str = ""
    suite_ids: list[int] = Field(default_factory=list)
    case_ids: list[int] = Field(default_factory=list)


class TestPlanOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    environment_id: int | None = None
    owner_user_id: int | None = None
    name: str
    version_name: str
    description: str
    status: str
    created_at: datetime


class ExecuteRequest(BaseModel):
    environment_id: int | None = None
    variables: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = None
    max_retries: int = Field(default=0, ge=0, le=3)
    timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)
    generate_report: bool = True
