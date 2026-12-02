"""测试数据工厂：安全工具调用与数据模板规则 CRUD 服务。"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.data_factory.encoding_crypto import (
    base64_decode,
    base64_encode,
    hash_text,
    hmac_sha256,
    json_format,
    string_case,
    url_decode,
    url_encode,
)
from app.modules.data_factory.generators import (
    generate_batch_records,
    generate_value,
    generate_with_polyfactory,
)
from app.modules.data_factory.models import DataTemplate
from app.modules.data_factory.schemas import DataTemplateFieldSummary, DataTemplatePreviewOut
from app.modules.system.service import record_audit


def _invoke_random_string(payload: dict[str, Any]) -> dict[str, Any]:
    length = min(max(int(payload.get("length", 12)), 1), 512)
    seed = payload.get("seed")
    return {"result": generate_value(f"string:{length}", seed=int(seed) if seed is not None else None)}


def _invoke_faker_batch(payload: dict[str, Any]) -> dict[str, Any]:
    fields = payload.get("fields") or {"name": "name", "phone": "phone", "email": "email", "id": "uuid"}
    count = min(max(int(payload.get("count", 1)), 1), 100)
    seed = payload.get("seed")
    mode = str(payload.get("mode", "normal"))
    rows = generate_batch_records(fields, count=count, seed=int(seed) if seed is not None else None, mode=mode)
    return {"count": len(rows), "seed": seed, "mode": mode, "records": rows}


def _invoke_polyfactory_batch(payload: dict[str, Any]) -> dict[str, Any]:
    field_types = payload.get("field_types") or {"order_no": "str", "amount": "float", "quantity": "int"}
    count = min(max(int(payload.get("count", 3)), 1), 100)
    seed = payload.get("seed")
    rows = generate_with_polyfactory(field_types, count=count, seed=int(seed) if seed is not None else None)
    return {"count": len(rows), "seed": seed, "records": rows}


_TOOL_DISPATCHERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "base64_encode": lambda p: base64_encode(str(p.get("text", ""))),
    "base64_decode": lambda p: base64_decode(str(p.get("text", ""))),
    "url_encode": lambda p: url_encode(str(p.get("text", ""))),
    "url_decode": lambda p: url_decode(str(p.get("text", ""))),
    "json_format": lambda p: json_format(str(p.get("text", "{}"))),
    "string_case": lambda p: string_case(str(p.get("text", ""))),
    "hash_text": lambda p: hash_text(str(p.get("text", "")), str(p.get("algorithm", "sha256"))),
    "hmac_sha256": lambda p: hmac_sha256(str(p.get("text", "")), str(p.get("secret", ""))),
    "random_string": _invoke_random_string,
    "faker_batch": _invoke_faker_batch,
    "polyfactory_batch": _invoke_polyfactory_batch,
}


def invoke_tool(tool_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    """白名单调用安全数据生成与编解码工具（禁止 eval/exec 与文件访问）。"""
    handler = _TOOL_DISPATCHERS.get(tool_name)
    if handler is None:
        raise AppError(400, "UNSUPPORTED_TOOL", f"不支持的数据工厂工具：{tool_name}")
    return handler(payload)


def list_templates(db: Session, auth: AuthContext, project_id: int) -> list[DataTemplate]:
    require_project_role(db, auth, project_id, min_role="viewer")
    return list(db.scalars(select(DataTemplate).where(DataTemplate.project_id == project_id).order_by(DataTemplate.id.desc())).all())


def create_template(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    name: str,
    description: str,
    schema_spec: dict[str, Any],
    cleanup_config: dict[str, Any],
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


def update_template(
    db: Session, auth: AuthContext, project_id: int, template_id: int, updates: dict[str, Any]
) -> DataTemplate:
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    tpl = db.scalar(select(DataTemplate).where(DataTemplate.id == template_id, DataTemplate.project_id == project_id))
    if tpl is None:
        raise AppError(404, "TEMPLATE_NOT_FOUND", "数据模板不存在")
    for k, v in updates.items():
        setattr(tpl, k, v)
    record_audit(
        db,
        action="data_factory.template.update",
        resource_type="data_template",
        resource_id=tpl.id,
        summary=f"更新数据模板：{tpl.name}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    db.refresh(tpl)
    return tpl


def delete_template(db: Session, auth: AuthContext, project_id: int, template_id: int) -> None:
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    tpl = db.scalar(select(DataTemplate).where(DataTemplate.id == template_id, DataTemplate.project_id == project_id))
    if tpl is None:
        raise AppError(404, "TEMPLATE_NOT_FOUND", "数据模板不存在")
    name = tpl.name
    db.delete(tpl)
    record_audit(
        db,
        action="data_factory.template.delete",
        resource_type="data_template",
        resource_id=template_id,
        summary=f"删除数据模板：{name}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()


def _summarize_field_rule(rule: Any) -> str:
    """提取单个字段规则的类型摘要供模板预览展示。"""
    if isinstance(rule, dict):
        return str(rule.get("type") or "custom_dict")
    if isinstance(rule, str):
        return rule.split(":", 1)[0].strip() or "string"
    return type(rule).__name__


def preview_template(
    db: Session,
    auth: AuthContext,
    project_id: int,
    template_id: int,
    *,
    count: int = 3,
    seed: int | None = None,
    mode: str = "normal",
    schema_override: dict[str, Any] | None = None,
) -> DataTemplatePreviewOut:
    """无副作用预览数据模板生成样例与字段规则摘要（不落库数据池、不触发外部写入）。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    tpl = db.scalar(select(DataTemplate).where(DataTemplate.id == template_id, DataTemplate.project_id == project_id))
    if tpl is None:
        raise AppError(404, "TEMPLATE_NOT_FOUND", "数据模板不存在")

    merged_spec: dict[str, Any] = {**(tpl.schema_spec or {}), **(schema_override or {})}
    if not merged_spec:
        merged_spec = {"id": "uuid", "name": "name", "phone": "phone", "email": "email"}

    safe_count = min(max(int(count), 1), 20)
    samples = generate_batch_records(merged_spec, count=safe_count, seed=seed, mode=mode)
    field_rules = [
        DataTemplateFieldSummary(field=str(field), rule_type=_summarize_field_rule(rule), rule=rule)
        for field, rule in merged_spec.items()
    ]
    return DataTemplatePreviewOut(
        template_id=tpl.id,
        template_name=tpl.name,
        mode=mode,
        seed=seed,
        count=len(samples),
        field_rules=field_rules,
        samples=samples,
    )
