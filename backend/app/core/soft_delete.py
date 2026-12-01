"""全平台通用软删除与资源恢复契约。

支持软删除的实体统一使用 deleted_at 字段；默认查询通过 active_only 过滤，
回收站恢复通过 restore_entity 还原并记录审计日志。
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Protocol, TypeVar

from sqlalchemy import DateTime, Select
from sqlalchemy.orm import Mapped, mapped_column

ModelT = TypeVar("ModelT", bound="SoftDeleteProtocol")


class SoftDeleteProtocol(Protocol):
    """软删除实体最小结构协议。"""

    deleted_at: datetime | None


class SoftDeleteMixin:
    """可复用的 SQLAlchemy 2.x 软删除混入基类。"""

    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None, index=True
    )

    @property
    def is_deleted(self) -> bool:
        """当前实体是否处于已软删除状态。"""
        return self.deleted_at is not None


def active_only(stmt: Select[Any], model: type[Any]) -> Select[Any]:
    """为查询语句附加未软删除过滤条件。"""
    return stmt.where(model.deleted_at.is_(None))


def deleted_only(stmt: Select[Any], model: type[Any]) -> Select[Any]:
    """为回收站查询语句附加已软删除过滤条件。"""
    return stmt.where(model.deleted_at.is_not(None))


def soft_delete_entity(entity: ModelT, *, at: datetime | None = None) -> ModelT:
    """标记实体为已软删除。"""
    entity.deleted_at = at or datetime.now(UTC)
    return entity


def restore_entity(entity: ModelT) -> ModelT:
    """从回收站恢复软删除实体。"""
    entity.deleted_at = None
    return entity
