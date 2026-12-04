"""跨模块只读查询 model_configs 与 model_providers 表的 SQLAlchemy Core 适配器。

用于彻底消除 knowledge -> agents 的 ORM 导入循环依赖：
- 仅以只读方式读取模型与供应商配置所需字段，不修改表结构或数据；
- 强制校验组织隔离、model_kind 精确匹配、启停状态与 test_double 环境门禁；
- 支持从关联供应商继承 base_url、加密凭据与扩展请求头，并支持组织级默认模型解析。
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError

_metadata = sa.MetaData()

_model_providers_table = sa.Table(
    "model_providers",
    _metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("organization_id", sa.Integer, nullable=False),
    sa.Column("name", sa.String(120), nullable=False),
    sa.Column("provider_type", sa.String(40), nullable=False),
    sa.Column("base_url", sa.String(500), nullable=False),
    sa.Column("encrypted_api_key", sa.Text, nullable=False),
    sa.Column("extra_headers", JSONB, nullable=False),
    sa.Column("is_active", sa.Boolean, nullable=False),
)

_model_configs_table = sa.Table(
    "model_configs",
    _metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("organization_id", sa.Integer, nullable=False),
    sa.Column("provider_id", sa.Integer, nullable=True),
    sa.Column("name", sa.String(120), nullable=False),
    sa.Column("provider", sa.String(40), nullable=False),
    sa.Column("model_kind", sa.String(24), nullable=False),
    sa.Column("base_url", sa.String(500), nullable=False),
    sa.Column("model_id", sa.String(160), nullable=False),
    sa.Column("encrypted_api_key", sa.Text, nullable=False),
    sa.Column("masked_api_key", sa.String(64), nullable=False),
    sa.Column("context_window", sa.Integer, nullable=False),
    sa.Column("max_tokens", sa.Integer, nullable=False),
    sa.Column("timeout_seconds", sa.Integer, nullable=False),
    sa.Column("max_retries", sa.Integer, nullable=False),
    sa.Column("capability_probe_json", JSONB, nullable=False),
    sa.Column("last_health_status", sa.String(32), nullable=False),
    sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("is_default", sa.Boolean, nullable=False),
    sa.Column("is_active", sa.Boolean, nullable=False),
)


@dataclass(frozen=True)
class ModelConfigRecord:
    """只读模型配置视图（合并供应商继承后的有效端点与凭据信息）。"""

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
    provider_id: int | None = None
    masked_api_key: str = "未配置"
    extra_headers: dict[str, str] = field(default_factory=dict)
    context_window: int = 8192
    max_tokens: int = 2048
    capability_probe_json: dict[str, Any] = field(default_factory=dict)
    last_health_status: str = "unknown"
    last_tested_at: datetime | None = None
    is_default: bool = False


def is_test_environment() -> bool:
    """判断当前是否运行在隔离测试环境（ENVIRONMENT == 'test'）。"""
    env = os.getenv("ENVIRONMENT", settings.ENVIRONMENT).strip().lower()
    return env == "test"


def _hydrate_with_provider(db: Session, row: sa.RowMapping) -> ModelConfigRecord:
    base_url = str(row["base_url"] or "")
    enc_key = str(row["encrypted_api_key"] or "")
    extra_headers: dict[str, str] = {}
    provider_id = row["provider_id"]
    if provider_id is not None:
        prov = db.execute(
            sa.select(_model_providers_table).where(
                _model_providers_table.c.id == int(provider_id),
                _model_providers_table.c.organization_id == int(row["organization_id"]),
            )
        ).mappings().first()
        if prov is None or not bool(prov["is_active"]):
            raise AppError(409, "MODEL_PROVIDER_DISABLED", "关联的模型供应商不可用或已停用")
        base_url = base_url or str(prov["base_url"] or "")
        enc_key = enc_key or str(prov["encrypted_api_key"] or "")
        raw_headers = prov["extra_headers"] or {}
        if isinstance(raw_headers, dict):
            extra_headers = {str(k): str(v) for k, v in raw_headers.items()}
    return ModelConfigRecord(
        id=int(row["id"]),
        organization_id=int(row["organization_id"]),
        provider_id=int(provider_id) if provider_id is not None else None,
        name=str(row["name"] or ""),
        provider=str(row["provider"] or ""),
        model_kind=str(row["model_kind"] or ""),
        base_url=base_url,
        model_id=str(row["model_id"] or ""),
        encrypted_api_key=enc_key,
        masked_api_key=str(row["masked_api_key"] or "未配置"),
        extra_headers=extra_headers,
        context_window=int(row["context_window"] or 8192),
        max_tokens=int(row["max_tokens"] or 2048),
        timeout_seconds=int(row["timeout_seconds"] or 30),
        max_retries=int(row["max_retries"] or 0),
        capability_probe_json=dict(row["capability_probe_json"] or {}),
        last_health_status=str(row["last_health_status"] or "unknown"),
        last_tested_at=row["last_tested_at"],
        is_default=bool(row["is_default"]),
        is_active=bool(row["is_active"]),
    )


def get_active_model_config(
    db: Session,
    *,
    organization_id: int,
    model_config_id: int,
    expected_kind: str | None = None,
) -> ModelConfigRecord | None:
    """按组织边界只读查询已启用的模型配置，可选强制校验 model_kind。"""
    stmt = sa.select(_model_configs_table).where(
        _model_configs_table.c.id == model_config_id,
        _model_configs_table.c.organization_id == organization_id,
    )
    row = db.execute(stmt).mappings().first()
    if row is None:
        return None
    if not bool(row["is_active"]):
        raise AppError(400, "MODEL_DISABLED", f"模型 [{row['name']}] 已停用")
    if expected_kind and str(row["model_kind"]) != expected_kind:
        raise AppError(
            400,
            "MODEL_KIND_MISMATCH",
            f"模型 [{row['name']}] 类型为 {row['model_kind']}，不能作为 {expected_kind} 模型使用",
        )
    if str(row["provider"]) == "test_double" and not is_test_environment():
        raise AppError(422, "TEST_PROVIDER_DISABLED", "test_double 测试模型仅在隔离测试环境中可用")
    return _hydrate_with_provider(db, row)


def get_org_default_model_config(
    db: Session, *, organization_id: int, model_kind: str
) -> ModelConfigRecord | None:
    """解析组织下指定类型的默认活跃模型（非测试环境自动排除 test_double）。"""
    stmt = sa.select(_model_configs_table).where(
        _model_configs_table.c.organization_id == organization_id,
        _model_configs_table.c.model_kind == model_kind,
        _model_configs_table.c.is_active.is_(True),
        _model_configs_table.c.is_default.is_(True),
    )
    if not is_test_environment():
        stmt = stmt.where(_model_configs_table.c.provider != "test_double")
    row = db.execute(stmt.order_by(_model_configs_table.c.id.desc()).limit(1)).mappings().first()
    if row is None:
        return None
    return _hydrate_with_provider(db, row)


def list_org_models_by_kind(
    db: Session, *, organization_id: int, model_kind: str | None = None
) -> list[ModelConfigRecord]:
    """只读列出组织内已启用的授权模型列表（不返回明文密钥）。"""
    stmt = sa.select(_model_configs_table).where(
        _model_configs_table.c.organization_id == organization_id,
        _model_configs_table.c.is_active.is_(True),
    )
    if model_kind:
        stmt = stmt.where(_model_configs_table.c.model_kind == model_kind)
    if not is_test_environment():
        stmt = stmt.where(_model_configs_table.c.provider != "test_double")
    rows = db.execute(
        stmt.order_by(_model_configs_table.c.is_default.desc(), _model_configs_table.c.id.desc())
    ).mappings().all()
    records: list[ModelConfigRecord] = []
    for row in rows:
        try:
            records.append(_hydrate_with_provider(db, row))
        except AppError:
            continue
    return records


def get_model_config_by_id(db: Session, model_config_id: int) -> ModelConfigRecord | None:
    """按主键只读查询模型配置（含供应商字段继承）。"""
    stmt = sa.select(_model_configs_table).where(_model_configs_table.c.id == model_config_id)
    row = db.execute(stmt).mappings().first()
    if row is None:
        return None
    return _hydrate_with_provider(db, row)


def compute_embedding_fingerprint(
    cfg: ModelConfigRecord,
    dimension: int,
    *,
    preprocessing_version: str = "rag-v2",
) -> str:
    """生成 Embedding 配置确定性指纹（区分同维度不同模型/端点/预处理版本，防止向量空间混用）。"""
    parsed = urlparse(cfg.base_url or "")
    endpoint_identity = f"{parsed.netloc.lower()}{parsed.path.rstrip('/')}" if parsed.netloc else cfg.provider
    raw = f"{cfg.provider}|{endpoint_identity}|{cfg.model_id}|{int(dimension)}|{preprocessing_version}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return f"emb:{digest}"
