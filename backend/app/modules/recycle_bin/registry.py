"""软删除统一注册契约（SoftDeleteHandler Protocol 与模块注册表）。

各业务模块（如 defects、reports、test_management）向本注册表注册自身的
恢复冲突校验、资源恢复、关联依赖校验和物理清除处理器；
回收站模块严禁直接跨模块读写其他业务模块的 ORM 表。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy.orm import Session


@dataclass
class RestoreCheckResult:
    """恢复前置检查结果（冲突与关联关系校验）。"""

    can_restore: bool
    conflict_reason: str = ""
    missing_dependencies: list[str] = field(default_factory=list)


@dataclass
class RestoreOutcome:
    """资源恢复结果。"""

    restored: bool
    renamed_key: str = ""
    detail: str = ""


@dataclass
class PurgeCheckResult:
    """永久删除前置依赖检查结果。"""

    can_purge: bool
    blocking_reasons: list[str] = field(default_factory=list)


class SoftDeleteHandler(Protocol):
    """业务模块软删除与回收站契约接口。"""

    resource_type: str

    def check_restore(self, db: Session, *, project_id: int, resource_id: int) -> RestoreCheckResult:
        """检查资源是否可恢复，返回唯一键冲突或缺失父级关联。"""
        ...

    def restore(
        self, db: Session, *, project_id: int, resource_id: int, conflict_strategy: str = "reject"
    ) -> RestoreOutcome:
        """执行本模块资源的软删除恢复（支持 reject 或 rename 冲突策略）。"""
        ...

    def check_purge(self, db: Session, *, project_id: int, resource_id: int) -> PurgeCheckResult:
        """检查物理永久删除前是否存在强关联依赖。"""
        ...

    def purge(self, db: Session, *, project_id: int, resource_id: int) -> bool:
        """执行本模块资源的物理清除，返回是否实际删除。"""
        ...


class SoftDeleteRegistry:
    """进程内软删除契约注册表。"""

    def __init__(self) -> None:
        self._handlers: dict[str, SoftDeleteHandler] = {}

    def register(self, handler: SoftDeleteHandler) -> None:
        self._handlers[handler.resource_type] = handler

    def get(self, resource_type: str) -> SoftDeleteHandler | None:
        return self._handlers.get(resource_type)

    def list_resource_types(self) -> list[str]:
        return sorted(self._handlers.keys())


soft_delete_registry = SoftDeleteRegistry()
