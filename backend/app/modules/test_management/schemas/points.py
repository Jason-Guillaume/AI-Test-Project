"""测试点 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class TestPointCreate(BaseModel):
    requirement_id: int | None = None
    scope_id: int | None = None
    strategy_id: int | None = None
    title: str = Field(..., min_length=1, max_length=255)
    description: str = ""
    category: str = Field(default="functional", max_length=48)
    priority: Literal["P0", "P1", "P2", "P3"] = "P2"
    review_status: Literal["draft", "approved", "rejected"] = "approved"
    tags: list[str] = Field(default_factory=list)
    knowledge_refs: list[dict[str, Any]] = Field(default_factory=list)


class TestPointUpdate(BaseModel):
    requirement_id: int | None = None
    scope_id: int | None = None
    strategy_id: int | None = None
    title: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    category: str | None = Field(default=None, max_length=48)
    priority: Literal["P0", "P1", "P2", "P3"] | None = None
    review_status: Literal["draft", "approved", "rejected"] | None = None
    tags: list[str] | None = None
    knowledge_refs: list[dict[str, Any]] | None = None


class TestPointOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    requirement_id: int | None = None
    scope_id: int | None = None
    strategy_id: int | None = None
    generation_batch_id: int | None = None
    title: str
    description: str
    category: str
    priority: str
    review_status: str
    tags: list[str]
    knowledge_refs: list[dict[str, Any]]
    created_by: int | None = None
    created_at: datetime
    updated_at: datetime
