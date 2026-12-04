"""可编排业务场景与版本快照 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class BusinessScenarioCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: str = ""
    preconditions: str = ""
    input_params: dict[str, Any] = Field(default_factory=dict)
    setup_steps: list[dict[str, Any]] = Field(default_factory=list)
    steps: list[dict[str, Any]] = Field(default_factory=list)
    teardown_steps: list[dict[str, Any]] = Field(default_factory=list)
    assertions: list[dict[str, Any]] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    stop_on_failure: bool = True


class BusinessScenarioUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    preconditions: str | None = None
    input_params: dict[str, Any] | None = None
    setup_steps: list[dict[str, Any]] | None = None
    steps: list[dict[str, Any]] | None = None
    teardown_steps: list[dict[str, Any]] | None = None
    assertions: list[dict[str, Any]] | None = None
    tags: list[str] | None = None
    stop_on_failure: bool | None = None
    expected_version: int | None = Field(default=None, ge=1)
    change_note: str = ""


class BusinessScenarioOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    description: str
    preconditions: str
    input_params: dict[str, Any]
    setup_steps: list[dict[str, Any]]
    steps: list[dict[str, Any]]
    teardown_steps: list[dict[str, Any]]
    assertions: list[dict[str, Any]]
    tags: list[str]
    stop_on_failure: bool
    version: int
    created_by: int | None = None
    created_at: datetime
    updated_at: datetime


class BusinessScenarioRevisionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    scenario_id: int
    version: int
    snapshot: dict[str, Any]
    changed_by: int | None = None
    change_note: str
    created_at: datetime
