"""测试套件、测试计划与统一执行参数 Pydantic Schema。"""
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


class TestSuiteUpdate(BaseModel):
    parent_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = None
    execution_mode: Literal["serial", "parallel"] | None = None
    max_concurrency: int | None = Field(default=None, ge=1, le=20)
    sort_order: int | None = None
    tags: list[str] | None = None


class TestSuiteReorderCasesRequest(BaseModel):
    case_ids: list[int] = Field(..., min_length=1)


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
    updated_at: datetime


class TestSuiteTreeNode(TestSuiteOut):
    case_count: int = 0
    children: list["TestSuiteTreeNode"] = Field(default_factory=list)


class TestPlanCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    version_name: str = ""
    environment_id: int | None = None
    owner_user_id: int | None = None
    description: str = ""
    execution_mode: Literal["serial", "parallel"] = "serial"
    max_concurrency: int = Field(default=4, ge=1, le=20)
    execution_params: dict[str, Any] = Field(default_factory=dict)
    scope_ids: list[int] = Field(default_factory=list)
    suite_ids: list[int] = Field(default_factory=list)
    case_ids: list[int] = Field(default_factory=list)
    scenario_ids: list[int] = Field(default_factory=list)


class TestPlanUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    version_name: str | None = None
    environment_id: int | None = None
    owner_user_id: int | None = None
    description: str | None = None
    execution_mode: Literal["serial", "parallel"] | None = None
    max_concurrency: int | None = Field(default=None, ge=1, le=20)
    execution_params: dict[str, Any] | None = None
    status: Literal["draft", "active", "completed", "archived"] | None = None
    scope_ids: list[int] | None = None
    suite_ids: list[int] | None = None
    case_ids: list[int] | None = None
    scenario_ids: list[int] | None = None


class TestPlanItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    plan_id: int
    scope_id: int | None = None
    suite_id: int | None = None
    case_id: int | None = None
    scenario_id: int | None = None
    sort_order: int


class TestPlanOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    environment_id: int | None = None
    owner_user_id: int | None = None
    name: str
    version_name: str
    version: int
    description: str
    execution_mode: str
    max_concurrency: int
    execution_params: dict[str, Any]
    status: str
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class TestPlanDetailOut(TestPlanOut):
    items: list[TestPlanItemOut] = Field(default_factory=list)


class ExecuteRequest(BaseModel):
    environment_id: int | None = None
    variables: dict[str, Any] = Field(default_factory=dict)
    execution_mode: Literal["serial", "parallel"] | None = None
    max_concurrency: int | None = Field(default=None, ge=1, le=20)
    idempotency_key: str | None = None
    max_retries: int = Field(default=0, ge=0, le=3)
    timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)
    generate_report: bool = True
