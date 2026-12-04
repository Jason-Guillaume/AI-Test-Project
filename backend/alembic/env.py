"""Alembic 迁移环境（V2 全新基线，不继承旧 114 个历史迁移）。"""
from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.core.config import settings
from app.core.database import Base
# 导入全部 V2 ORM 模型确保 Base.metadata 完整可见
from app.modules.agents import closure_models as _agent_closure_models  # noqa: F401
from app.modules.agents import models as _agent_models  # noqa: F401
from app.modules.agents import workspace_models as _agent_workspace_models  # noqa: F401
from app.modules.api_testing import models as _api_models  # noqa: F401
from app.modules.automation import models as _automation_models  # noqa: F401
from app.modules.data_factory import models as _data_factory_models  # noqa: F401
from app.modules.defects import models as _defect_models  # noqa: F401
from app.modules.execution import models as _execution_models  # noqa: F401
from app.modules.knowledge import models as _knowledge_models  # noqa: F401
from app.modules.mocking import models as _mock_models  # noqa: F401
from app.modules.notifications import models as _notification_models  # noqa: F401
from app.modules.projects import models as _project_models  # noqa: F401
from app.modules.recycle_bin import models as _recycle_bin_models  # noqa: F401
from app.modules.reports import models as _report_models  # noqa: F401
from app.modules.security_testing import models as _security_models  # noqa: F401
from app.modules.system import models as _system_models  # noqa: F401
from app.modules.test_management import asset_models as _test_asset_models  # noqa: F401
from app.modules.test_management import models as _test_mgmt_models  # noqa: F401
from app.modules.web_testing import models as _web_models  # noqa: F401

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _get_url() -> str:
    x_args = context.get_x_argument(as_dictionary=True)
    return x_args.get("database_url") or settings.DATABASE_URL


def run_migrations_offline() -> None:
    context.configure(
        url=_get_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = _get_url()
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
