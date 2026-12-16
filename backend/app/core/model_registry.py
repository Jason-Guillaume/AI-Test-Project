"""全平台 V2 ORM 模型集中注册入口（供 Alembic、独立 RQ Worker 与调度器共享）。

职责边界：
- 仅导入声明式 ORM 模型模块，严禁导入任何 FastAPI 路由、应用实例或业务执行器；
- 冷启动时校验 `Base.metadata.sorted_tables`，提前暴露任何缺失的外键目标表。
"""
from __future__ import annotations

import importlib

from app.core.database import Base

# 全部 V2 ORM 模型模块清单（与 Alembic 迁移目标保持单一事实源）
ORM_MODEL_MODULES: tuple[str, ...] = (
    "app.modules.agents.closure_models",
    "app.modules.agents.models",
    "app.modules.agents.workspace_models",
    "app.modules.api_testing.models",
    "app.modules.automation.models",
    "app.modules.data_factory.models",
    "app.modules.defects.models",
    "app.modules.execution.models",
    "app.modules.knowledge.models",
    "app.modules.knowledge.reader_models",
    "app.modules.mocking.models",
    "app.modules.notifications.models",
    "app.modules.projects.models",
    "app.modules.recycle_bin.models",
    "app.modules.reports.models",
    "app.modules.security_testing.models",
    "app.modules.system.models",
    "app.modules.test_management.asset_models",
    "app.modules.test_management.models",
    "app.modules.web_testing.models",
)


def register_all_models(*, validate_foreign_keys: bool = True) -> list[str]:
    """幂等导入全部 V2 ORM 模型，并可选校验所有外键目标表已在 metadata 注册。"""
    for mod_path in ORM_MODEL_MODULES:
        importlib.import_module(mod_path)
    if validate_foreign_keys:
        # 触发 SQLAlchemy 外键依赖排序解析，冷启动期即阻断缺失 FK 目标表的隐患
        _ = Base.metadata.sorted_tables
    return sorted(Base.metadata.tables.keys())
