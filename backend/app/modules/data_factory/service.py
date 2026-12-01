"""数据工厂服务（复用 GeniusQA Ntesterc_data_factory/tools 7 模块 + Faker 白名单）。

安全红线：
- 禁止 eval / exec / 任意 Python 代码执行 / 任意 SQL 写入；
- 生产环境（environment.is_production=True）禁止造数写库与清理；
- 批量造数记录数据池并支持一键清理。
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from faker import Faker
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.data_factory.models import DataPool, DataTemplate
from app.modules.data_factory.tools.encoding_tools import EncodingTools
from app.modules.data_factory.tools.encryption_tools import EncryptionTools
from app.modules.data_factory.tools.json_tools import JsonTools
from app.modules.data_factory.tools.random_tools import RandomTools
from app.modules.data_factory.tools.string_tools import StringTools
from app.modules.projects.models import Environment
from app.modules.system.service import record_audit

_faker_zh = Faker("zh_CN")

# 严格白名单生成器（不执行任意代码）
ALLOWED_GENERATORS = {
    "uuid": lambda: str(uuid.uuid4()),
    "name": lambda: _faker_zh.name(),
    "phone": lambda: _faker_zh.phone_number(),
    "email": lambda: _faker_zh.email(),
    "address": lambda: _faker_zh.address(),
    "company": lambda: _faker_zh.company(),
    "date": lambda: _faker_zh.date(),
    "datetime": lambda: datetime.now(UTC).isoformat(),
    "int": lambda: _faker_zh.random_int(min=1, max=99999),
    "text": lambda: _faker_zh.sentence(),
}


def generate_value(rule: str) -> Any:
    if rule in ALLOWED_GENERATORS:
        return ALLOWED_GENERATORS[rule]()
    if rule.startswith("const:"):
        return rule[6:]
    if rule.startswith("base64:"):
        res = EncodingTools.base64_encode(rule[7:])
        return res.get("result", "")
    if rule.startswith("sha256:"):
        res = EncryptionTools.hash_text(rule[7:], "sha256")
        return res.get("result") or res.get("hash") or ""
    return _faker_zh.word()


class DataFactoryService:
    """数据工厂：独立工具调用、模板管理、批量造数数据池与受控清理。"""

    @staticmethod
    def invoke_tool(tool_name: str, payload: dict[str, Any]) -> dict[str, Any]:
        """白名单调用复用自 GeniusQA 的纯 Python 数据工具函数。"""
        if tool_name == "base64_encode":
            return EncodingTools.base64_encode(str(payload.get("text", "")))
        if tool_name == "base64_decode":
            return EncodingTools.base64_decode(str(payload.get("text", "")))
        if tool_name == "json_format":
            return JsonTools.format_json(str(payload.get("text", "{}")))
        if tool_name == "random_string":
            return RandomTools.generate_string(length=int(payload.get("length", 12)))
        if tool_name == "string_case":
            return StringTools.convert_case(str(payload.get("text", "")))
        if tool_name == "faker_batch":
            fields = payload.get("fields") or {"name": "name", "phone": "phone", "email": "email", "id": "uuid"}
            count = min(max(int(payload.get("count", 1)), 1), 100)
            rows = [{k: generate_value(str(v)) for k, v in fields.items()} for _ in range(count)]
            return {"count": len(rows), "records": rows}
        raise AppError(400, "UNSUPPORTED_TOOL", f"不支持的数据工厂工具：{tool_name}")

    @staticmethod
    def list_templates(db: Session, auth: AuthContext, project_id: int) -> list[DataTemplate]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(db.scalars(select(DataTemplate).where(DataTemplate.project_id == project_id).order_by(DataTemplate.id.desc())).all())

    @staticmethod
    def create_template(
        db: Session, auth: AuthContext, project_id: int, *, name: str, description: str, schema_spec: dict, cleanup_config: dict
    ) -> DataTemplate:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        tpl = DataTemplate(
            project_id=project_id,
            name=name.strip(),
            description=description.strip(),
            schema_spec=schema_spec,
            cleanup_config=cleanup_config,
            created_by=auth.user_id,
        )
        db.add(tpl)
        db.flush()
        record_audit(
            db,
            action="data_factory.template.create",
            resource_type="data_template",
            resource_id=tpl.id,
            summary=f"创建数据模板：{tpl.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(tpl)
        return tpl

    @staticmethod
    def generate_pool(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        name: str,
        template_id: int | None,
        environment_id: int | None,
        count: int,
        schema_override: dict[str, str] | None = None,
    ) -> DataPool:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        if environment_id:
            env = db.scalar(select(Environment).where(Environment.id == environment_id, Environment.project_id == project_id))
            if env and env.is_production:
                raise AppError(403, "PRODUCTION_WRITE_FORBIDDEN", "生产环境禁止执行数据工厂批量造数")

        schema_spec = schema_override or {}
        if template_id:
            tpl = db.scalar(select(DataTemplate).where(DataTemplate.id == template_id, DataTemplate.project_id == project_id))
            if tpl is None:
                raise AppError(404, "TEMPLATE_NOT_FOUND", "数据模板不存在")
            schema_spec = {**(tpl.schema_spec or {}), **schema_spec}
        if not schema_spec:
            schema_spec = {"id": "uuid", "name": "name", "phone": "phone", "email": "email"}

        safe_count = min(max(count, 1), 200)
        records = [{k: generate_value(str(v)) for k, v in schema_spec.items()} for _ in range(safe_count)]
        pool = DataPool(
            project_id=project_id,
            environment_id=environment_id,
            template_id=template_id,
            name=name.strip(),
            records_json=records,
            status="ready",
        )
        db.add(pool)
        db.flush()
        record_audit(
            db,
            action="data_factory.pool.generate",
            resource_type="data_pool",
            resource_id=pool.id,
            summary=f"批量造数：{pool.name}（{len(records)} 条）",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(pool)
        return pool

    @staticmethod
    def list_pools(db: Session, auth: AuthContext, project_id: int) -> list[DataPool]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(db.scalars(select(DataPool).where(DataPool.project_id == project_id).order_by(DataPool.id.desc())).all())

    @staticmethod
    def cleanup_pool(db: Session, auth: AuthContext, project_id: int, pool_id: int) -> DataPool:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        pool = db.scalar(select(DataPool).where(DataPool.id == pool_id, DataPool.project_id == project_id))
        if pool is None:
            raise AppError(404, "POOL_NOT_FOUND", "数据池不存在")
        pool.records_json = []
        pool.status = "cleaned"
        pool.cleaned_at = datetime.now(UTC)
        record_audit(
            db,
            action="data_factory.pool.cleanup",
            resource_type="data_pool",
            resource_id=pool.id,
            summary=f"清理测试数据池：{pool.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(pool)
        return pool
