"""跨模块只读查询 model_configs 表的 SQLAlchemy Core 适配器。

用于彻底消除 knowledge -> agents 的 ORM 导入循环依赖，
仅以只读方式读取模型配置所需字段，不修改 model_configs 表结构或数据。
"""
from __future__ import annotations

from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.orm import Session

_metadata = sa.MetaData()

_model_configs_table = sa.Table(
    "model_configs",
    _metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("organization_id", sa.Integer, nullable=False),
    sa.Column("name", sa.String(120), nullable=False),
    sa.Column("provider", sa.String(40), nullable=False),
    sa.Column("model_kind", sa.String(24), nullable=False),
    sa.Column("base_url", sa.String(500), nullable=False),
    sa.Column("model_id", sa.String(160), nullable=False),
    sa.Column("encrypted_api_key", sa.Text, nullable=False),
    sa.Column("timeout_seconds", sa.Integer, nullable=False),
    sa.Column("max_retries", sa.Integer, nullable=False),
    sa.Column("is_active", sa.Boolean, nullable=False),
)


@dataclass(frozen=True)
class ModelConfigRecord:
    """只读模型配置视图（字段与 model_configs 表保持兼容）。"""

    id: int
    organization_id: int
    name: str
    provider: str
    model_kind: str
    base_url: str
    model_id: str
    encrypted_api_key: str
    timeout_seconds: int
    max_retries: int
    is_active: bool


def _row_to_record(row: sa.RowMapping | None) -> ModelConfigRecord | None:
    if row is None:
        return None
    return ModelConfigRecord(
        id=int(row["id"]),
        organization_id=int(row["organization_id"]),
        name=str(row["name"] or ""),
        provider=str(row["provider"] or ""),
        model_kind=str(row["model_kind"] or ""),
        base_url=str(row["base_url"] or ""),
        model_id=str(row["model_id"] or ""),
        encrypted_api_key=str(row["encrypted_api_key"] or ""),
        timeout_seconds=int(row["timeout_seconds"] or 30),
        max_retries=int(row["max_retries"] or 0),
        is_active=bool(row["is_active"]),
    )


def get_active_model_config(
    db: Session, *, organization_id: int, model_config_id: int
) -> ModelConfigRecord | None:
    """按组织边界只读查询已启用的模型配置。"""
    stmt = sa.select(_model_configs_table).where(
        _model_configs_table.c.id == model_config_id,
        _model_configs_table.c.organization_id == organization_id,
        _model_configs_table.c.is_active.is_(True),
    )
    row = db.execute(stmt).mappings().first()
    return _row_to_record(row)


def get_model_config_by_id(db: Session, model_config_id: int) -> ModelConfigRecord | None:
    """按主键只读查询模型配置。"""
    stmt = sa.select(_model_configs_table).where(_model_configs_table.c.id == model_config_id)
    row = db.execute(stmt).mappings().first()
    return _row_to_record(row)
