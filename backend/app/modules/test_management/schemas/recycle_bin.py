"""软删除回收站与资源恢复契约 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

RecycleResourceType = Literal[
    "requirement",
    "scope",
    "strategy",
    "test_point",
    "test_case",
    "test_suite",
    "test_plan",
    "business_scenario",
]


class RecycleBinItemOut(BaseModel):
    resource_type: RecycleResourceType
    resource_id: int
    title: str
    deleted_at: datetime


class RecycleBinActionRequest(BaseModel):
    resource_type: RecycleResourceType
    resource_ids: list[int] = Field(..., min_length=1)


class RecycleBinActionOut(BaseModel):
    resource_type: RecycleResourceType
    affected: int
    affected_ids: list[int] = Field(default_factory=list)
