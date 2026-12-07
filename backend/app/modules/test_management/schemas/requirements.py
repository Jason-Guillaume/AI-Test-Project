"""需求、测试范围树、测试策略与覆盖率追踪 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class TestRequirementCreate(BaseModel):
    code: str = Field(..., min_length=1, max_length=80)
    title: str = Field(..., min_length=1, max_length=255)
    description: str = ""
    source_type: Literal["manual", "import", "doc", "agent"] = "manual"
    source_ref: str = ""
    priority: Literal["P0", "P1", "P2", "P3"] = "P2"
    status: Literal["draft", "active", "covered", "archived"] = "active"
    tags: list[str] = Field(default_factory=list)
    knowledge_refs: list[dict[str, Any]] = Field(default_factory=list)


class TestRequirementUpdate(BaseModel):
    code: str | None = Field(default=None, min_length=1, max_length=80)
    title: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    source_type: Literal["manual", "import", "doc", "agent"] | None = None
    source_ref: str | None = None
    priority: Literal["P0", "P1", "P2", "P3"] | None = None
    status: Literal["draft", "active", "covered", "archived"] | None = None
    tags: list[str] | None = None
    knowledge_refs: list[dict[str, Any]] | None = None


class TestRequirementImportRequest(BaseModel):
    items: list[TestRequirementCreate] = Field(..., min_length=1)
    duplicate_strategy: Literal["skip", "overwrite"] = "skip"


class TestRequirementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    code: str
    title: str
    description: str
    source_type: str
    source_ref: str
    priority: str
    status: str
    tags: list[str]
    knowledge_refs: list[dict[str, Any]]
    created_by: int | None = None
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class TestScopeCreate(BaseModel):
    requirement_id: int | None = None
    parent_id: int | None = None
    name: str = Field(..., min_length=1, max_length=160)
    description: str = ""
    scope_type: Literal["module", "feature", "boundary", "regression"] = "module"
    in_scope: list[str] = Field(default_factory=list)
    out_of_scope: list[str] = Field(default_factory=list)
    sort_order: int = 0


class TestScopeUpdate(BaseModel):
    requirement_id: int | None = None
    parent_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = None
    scope_type: Literal["module", "feature", "boundary", "regression"] | None = None
    in_scope: list[str] | None = None
    out_of_scope: list[str] | None = None
    sort_order: int | None = None


class TestScopeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    requirement_id: int | None = None
    parent_id: int | None = None
    name: str
    description: str
    scope_type: str
    in_scope: list[str]
    out_of_scope: list[str]
    sort_order: int
    created_at: datetime
    updated_at: datetime


class TestScopeTreeNode(TestScopeOut):
    children: list[TestScopeTreeNode] = Field(default_factory=list)


class TestStrategyCreate(BaseModel):
    requirement_id: int | None = None
    scope_id: int | None = None
    name: str = Field(..., min_length=1, max_length=200)
    objectives: str = ""
    test_types: list[str] = Field(default_factory=list)
    entry_criteria: list[str] = Field(default_factory=list)
    exit_criteria: list[str] = Field(default_factory=list)
    risks: list[dict[str, Any]] = Field(default_factory=list)
    status: Literal["draft", "active", "archived"] = "active"


class TestStrategyUpdate(BaseModel):
    requirement_id: int | None = None
    scope_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)
    objectives: str | None = None
    test_types: list[str] | None = None
    entry_criteria: list[str] | None = None
    exit_criteria: list[str] | None = None
    risks: list[dict[str, Any]] | None = None
    status: Literal["draft", "active", "archived"] | None = None


class TestStrategyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    requirement_id: int | None = None
    scope_id: int | None = None
    name: str
    objectives: str
    test_types: list[str]
    entry_criteria: list[str]
    exit_criteria: list[str]
    risks: list[dict[str, Any]]
    status: str
    created_at: datetime
    updated_at: datetime


class RequirementCoverageRow(BaseModel):
    requirement_id: int
    code: str
    title: str
    scope_count: int
    strategy_count: int
    point_count: int
    case_count: int
    covered_point_count: int
    approved_cases: int = 0
    executed_cases: int = 0
    verified_pass_cases: int = 0
    needs_reverification_cases: int = 0
    latest_passed_cases: int
    latest_failed_cases: int
    point_coverage_rate: float | None = None
    execution_rate: float | None = None
    verified_pass_rate: float | None = None


class TestCoverageSummary(BaseModel):
    window_days: int = 30
    environment_id: int | None = None
    denominator: str = "未删除且未归档的活跃需求、测试点与测试用例（分母为 0 返回 null，前台显示 N/A）"
    total_requirements: int
    covered_requirements: int
    verified_requirements: int = 0
    requirement_coverage_rate: float | None = None
    verified_requirement_rate: float | None = None
    total_points: int
    covered_points: int
    point_coverage_rate: float | None = None
    total_cases: int
    approved_cases: int = 0
    executed_cases: int = 0
    verified_pass_cases: int = 0
    needs_reverification_cases: int = 0
    execution_rate: float | None = None
    verified_pass_rate: float | None = None
    rows: list[RequirementCoverageRow]
