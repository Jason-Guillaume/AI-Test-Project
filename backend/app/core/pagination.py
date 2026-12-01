"""平台统一分页请求参数与分页响应协议。"""
from __future__ import annotations

from typing import Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PaginatedResponse(BaseModel, Generic[T]):
    """全平台唯一分页响应信封。"""

    items: list[T] = Field(default_factory=list)
    total: int
    page: int
    page_size: int
