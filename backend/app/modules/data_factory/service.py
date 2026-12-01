"""测试数据工厂服务（基于 Faker / Hypothesis / Polyfactory 替代原 GeniusQA 冗余工具集）。

核心能力与安全红线：
1. 基础随机数据、中文业务数据、正常/边界/异常数据、可复现随机种子与 Polyfactory 结构化造数；
2. 模板管理、测试数据集（DataPool）管理、JSON/CSV/Excel 导入导出、数据参数引用与生成历史；
3. 前置造数与后置清理优先调用项目授权业务接口（复用 api_testing.HttpExecutionKernel）；
4. 生产环境（environment.is_production=True）严禁造数写库与清理；
5. 严禁 eval / exec / 任意文件访问 / 未授权数据库直写。
"""
from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.api_testing.assertions import extract_variables
from app.modules.api_testing.http_executor import HttpExecutionKernel, HttpExecutionRequest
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
from app.modules.data_factory.io_codecs import export_records, import_records
from app.modules.data_factory.models import DataPool, DataTemplate
from app.modules.data_factory.schemas import DataHistoryOut
from app.modules.projects.models import Environment
from app.modules.system.models import AuditLog
from app.modules.system.service import record_audit

DATASET_REF_PATTERN = re.compile(r"(?:\{\{\s*dataset\.(\d+)\.(\d+)\.([a-zA-Z0-9_.-]+)\s*\}\}|\$\{\s*dataset\.(\d+)\.(\d+)\.([a-zA-Z0-9_.-]+)\s*\})")

__all__ = ["DataFactoryService", "generate_value", "generate_batch_records"]


def _guard_non_production(db: Session, project_id: int, environment_id: int | None) -> Environment | None:
    if not environment_id:
        return None
    env = db.scalar(select(Environment).where(Environment.id == environment_id, Environment.project_id == project_id))
    if env and env.is_production:
        raise AppError(403, "PRODUCTION_WRITE_FORBIDDEN", "生产环境禁止执行数据工厂造数与写入操作")
    return env


class DataFactoryService:
    """数据工厂：安全工具调用、模板、数据集、批量造数、导入导出、参数引用与受控清理。"""

    @staticmethod
    def invoke_tool(tool_name: str, payload: dict[str, Any]) -> dict[str, Any]:
        """白名单调用安全数据生成与编解码工具（禁止 eval/exec 与文件访问）。"""
        if tool_name == "base64_encode":
            return base64_encode(str(payload.get("text", "")))
        if tool_name == "base64_decode":
            return base64_decode(str(payload.get("text", "")))
        if tool_name == "url_encode":
            return url_encode(str(payload.get("text", "")))
        if tool_name == "url_decode":
            return url_decode(str(payload.get("text", "")))
        if tool_name == "json_format":
            return json_format(str(payload.get("text", "{}")))
        if tool_name == "string_case":
            return string_case(str(payload.get("text", "")))
        if tool_name == "hash_text":
            return hash_text(str(payload.get("text", "")), str(payload.get("algorithm", "sha256")))
        if tool_name == "hmac_sha256":
            return hmac_sha256(str(payload.get("text", "")), str(payload.get("secret", "")))
        if tool_name == "random_string":
            length = min(max(int(payload.get("length", 12)), 1), 512)
            seed = payload.get("seed")
            return {"result": generate_value(f"string:{length}", seed=int(seed) if seed is not None else None)}
        if tool_name == "faker_batch":
            fields = payload.get("fields") or {"name": "name", "phone": "phone", "email": "email", "id": "uuid"}
            count = min(max(int(payload.get("count", 1)), 1), 100)
            seed = payload.get("seed")
            mode = str(payload.get("mode", "normal"))
            rows = generate_batch_records(fields, count=count, seed=int(seed) if seed is not None else None, mode=mode)
            return {"count": len(rows), "seed": seed, "mode": mode, "records": rows}
        if tool_name == "polyfactory_batch":
            field_types = payload.get("field_types") or {"order_no": "str", "amount": "float", "quantity": "int"}
            count = min(max(int(payload.get("count", 3)), 1), 100)
            seed = payload.get("seed")
            rows = generate_with_polyfactory(field_types, count=count, seed=int(seed) if seed is not None else None)
            return {"count": len(rows), "seed": seed, "records": rows}
        raise AppError(400, "UNSUPPORTED_TOOL", f"不支持的数据工厂工具：{tool_name}")

    # ── 数据模板 CRUD ─────────────────────────────────────────────────────────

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

    @staticmethod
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

    # ── 批量造数、前置接口造数、数据集管理与后置清理 ──────────────────────────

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
        schema_override: dict[str, Any] | None = None,
        seed: int | None = None,
        mode: str = "normal",
        provision_via_api: dict[str, Any] | None = None,
    ) -> DataPool:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        env = _guard_non_production(db, project_id, environment_id)

        schema_spec: dict[str, Any] = dict(schema_override or {})
        tpl: DataTemplate | None = None
        if template_id:
            tpl = db.scalar(select(DataTemplate).where(DataTemplate.id == template_id, DataTemplate.project_id == project_id))
            if tpl is None:
                raise AppError(404, "TEMPLATE_NOT_FOUND", "数据模板不存在")
            schema_spec = {**(tpl.schema_spec or {}), **schema_spec}
        if not schema_spec:
            schema_spec = {"id": "uuid", "name": "name", "phone": "phone", "email": "email"}

        records = generate_batch_records(schema_spec, count=count, seed=seed, mode=mode)

        # 前置业务造数：优先调用项目授权业务接口（复用统一 HttpExecutionKernel）
        if provision_via_api and provision_via_api.get("url"):
            prov_method = str(provision_via_api.get("method") or "POST").upper()
            raw_url = str(provision_via_api["url"])
            base_url = env.base_url if env else ""
            full_url = raw_url if raw_url.startswith(("http://", "https://")) else f"{base_url.rstrip('/')}/{raw_url.lstrip('/')}"
            extract_jp = str(provision_via_api.get("extract_id_jsonpath") or "$.id")
            prov_headers = dict(provision_via_api.get("headers") or {})
            for rec in records:
                res = HttpExecutionKernel.execute(
                    db,
                    HttpExecutionRequest(
                        project_id=project_id,
                        method=prov_method,
                        url=full_url,
                        headers=prov_headers,
                        body_type="json",
                        body_content=rec,
                        is_idempotent=False,
                        max_retries=0,
                    ),
                )
                ext = extract_variables(res.json_body, [{"name": "created_id", "jsonpath": extract_jp}])
                rec["_provisioned_status"] = res.status_code
                if "created_id" in ext:
                    rec["_provisioned_id"] = ext["created_id"]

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
            summary=f"批量造数：{pool.name}（{len(records)} 条，mode={mode}，seed={seed}）",
            detail={"count": len(records), "mode": mode, "seed": seed, "template_id": template_id},
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(pool)
        return pool

    @staticmethod
    def import_pool(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        name: str,
        environment_id: int | None,
        fmt: str,
        content: str,
        is_base64: bool = False,
    ) -> DataPool:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        _guard_non_production(db, project_id, environment_id)
        records = import_records(fmt, content, is_base64=is_base64)
        pool = DataPool(
            project_id=project_id,
            environment_id=environment_id,
            name=name.strip(),
            records_json=records,
            status="ready",
        )
        db.add(pool)
        db.flush()
        record_audit(
            db,
            action="data_factory.pool.import",
            resource_type="data_pool",
            resource_id=pool.id,
            summary=f"导入数据集（{fmt}）：{pool.name}（{len(records)} 条）",
            detail={"format": fmt, "count": len(records)},
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(pool)
        return pool

    @staticmethod
    def export_pool(db: Session, auth: AuthContext, project_id: int, pool_id: int, fmt: str) -> tuple[bytes, str, str]:
        require_project_role(db, auth, project_id, min_role="viewer")
        pool = db.scalar(select(DataPool).where(DataPool.id == pool_id, DataPool.project_id == project_id))
        if pool is None:
            raise AppError(404, "POOL_NOT_FOUND", "数据池不存在")
        return export_records(fmt, list(pool.records_json or []))

    @staticmethod
    def list_pools(db: Session, auth: AuthContext, project_id: int) -> list[DataPool]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(db.scalars(select(DataPool).where(DataPool.project_id == project_id).order_by(DataPool.id.desc())).all())

    @staticmethod
    def cleanup_pool(db: Session, auth: AuthContext, project_id: int, pool_id: int) -> DataPool:
        """后置清理：若模板配置了授权清理接口则先调用接口清理，再清空数据池并标记 cleaned。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        pool = db.scalar(select(DataPool).where(DataPool.id == pool_id, DataPool.project_id == project_id))
        if pool is None:
            raise AppError(404, "POOL_NOT_FOUND", "数据池不存在")
        env = _guard_non_production(db, project_id, pool.environment_id)

        cleaned_via_api = 0
        if pool.template_id:
            tpl = db.get(DataTemplate, pool.template_id)
            cleanup_cfg = (tpl.cleanup_config or {}) if tpl else {}
            if cleanup_cfg.get("api_url"):
                c_method = str(cleanup_cfg.get("method") or "DELETE").upper()
                base_url = env.base_url if env else ""
                raw_url = str(cleanup_cfg["api_url"])
                for rec in pool.records_json or []:
                    if not isinstance(rec, dict):
                        continue
                    target_url = raw_url if raw_url.startswith(("http://", "https://")) else f"{base_url.rstrip('/')}/{raw_url.lstrip('/')}"
                    HttpExecutionKernel.execute(
                        db,
                        HttpExecutionRequest(
                            project_id=project_id,
                            method=c_method,
                            url=target_url,
                            path_params={k: str(v) for k, v in rec.items() if v is not None},
                            variables=rec,
                            is_idempotent=True,
                            max_retries=0,
                        ),
                    )
                    cleaned_via_api += 1

        pool.records_json = []
        pool.status = "cleaned"
        pool.cleaned_at = datetime.now(UTC)
        record_audit(
            db,
            action="data_factory.pool.cleanup",
            resource_type="data_pool",
            resource_id=pool.id,
            summary=f"清理测试数据池：{pool.name}（接口清理 {cleaned_via_api} 条）",
            detail={"cleaned_via_api": cleaned_via_api},
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(pool)
        return pool

    @staticmethod
    def resolve_dataset_references(db: Session, auth: AuthContext, project_id: int, payload: Any) -> Any:
        """解析测试数据参数引用占位符：${dataset.<pool_id>.<index>.<field>} 或 {{dataset.<pool_id>.<index>.<field>}}。"""
        require_project_role(db, auth, project_id, min_role="viewer")
        cache: dict[int, list[dict[str, Any]]] = {}

        def _get_pool_records(pid: int) -> list[dict[str, Any]]:
            if pid not in cache:
                pool = db.scalar(select(DataPool).where(DataPool.id == pid, DataPool.project_id == project_id))
                cache[pid] = list(pool.records_json or []) if pool else []
            return cache[pid]

        def _resolve(obj: Any) -> Any:
            if isinstance(obj, str):
                def _repl(m: re.Match[str]) -> str:
                    pool_id = int(m.group(1) or m.group(4))
                    idx = int(m.group(2) or m.group(5))
                    field = m.group(3) or m.group(6)
                    recs = _get_pool_records(pool_id)
                    if 0 <= idx < len(recs) and isinstance(recs[idx], dict) and field in recs[idx]:
                        return str(recs[idx][field])
                    return m.group(0)

                return DATASET_REF_PATTERN.sub(_repl, obj)
            if isinstance(obj, dict):
                return {k: _resolve(v) for k, v in obj.items()}
            if isinstance(obj, list):
                return [_resolve(v) for v in obj]
            return obj

        return _resolve(payload)

    @staticmethod
    def list_history(db: Session, auth: AuthContext, project_id: int) -> list[DataHistoryOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(AuditLog)
            .where(AuditLog.project_id == project_id, AuditLog.resource_type.in_(["data_pool", "data_template"]))
            .order_by(AuditLog.id.desc())
            .limit(50)
        ).all()
        return [
            DataHistoryOut(
                id=r.id,
                action=r.action,
                actor_username=r.actor_username,
                summary=r.summary,
                detail=r.detail,
                created_at=r.created_at,
            )
            for r in rows
        ]
