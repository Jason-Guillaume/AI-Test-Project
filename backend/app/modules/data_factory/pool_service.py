"""测试数据工厂：数据池批量造数、导入导出、前置/后置接口造数清理与参数引用解析服务。"""
from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.api_testing.assertions import extract_variables
from app.modules.api_testing.http_executor import HttpExecutionKernel, HttpExecutionRequest
from app.modules.data_factory.generators import generate_batch_records
from app.modules.data_factory.io_codecs import export_records, import_records
from app.modules.data_factory.models import DataPool, DataTemplate
from app.modules.data_factory.schemas import DataHistoryOut
from app.modules.projects.models import Environment
from app.modules.system.models import AuditLog
from app.modules.system.service import record_audit

DATASET_REF_PATTERN = re.compile(
    r"(?:\{\{\s*dataset\.(\d+)\.(\d+)\.([a-zA-Z0-9_.-]+)\s*\}\}|\$\{\s*dataset\.(\d+)\.(\d+)\.([a-zA-Z0-9_.-]+)\s*\})"
)


def _guard_non_production(
    db: Session,
    project_id: int,
    environment_id: int | None,
    *,
    provision_via_api: bool = False,
) -> Environment | None:
    """强制校验非生产环境写保护：指定环境不存在返 404，生产环境返 403，接口造数必须绑定非生产环境。"""
    if environment_id is None:
        if provision_via_api:
            raise AppError(400, "ENVIRONMENT_REQUIRED", "启用外部接口造数时必须显式指定非生产测试环境")
        return None
    env = db.scalar(select(Environment).where(Environment.id == environment_id, Environment.project_id == project_id))
    if env is None:
        raise AppError(404, "ENV_NOT_FOUND", "指定环境不存在或不属于当前项目")
    if env.is_production:
        raise AppError(403, "PRODUCTION_WRITE_FORBIDDEN", "生产环境禁止执行数据工厂造数与写入操作")
    return env


def _guard_url_not_production(db: Session, project_id: int, full_url: str) -> None:
    """二次防线：禁止通过绝对 URL 直接向项目内任何标记为 is_production=True 的环境域名写入。"""
    parsed = urlparse(full_url.strip())
    host = (parsed.hostname or "").lower()
    if not host:
        return
    port = parsed.port or (443 if (parsed.scheme or "").lower() == "https" else 80)
    prod_envs = db.scalars(
        select(Environment).where(Environment.project_id == project_id, Environment.is_production.is_(True))
    ).all()
    for prod in prod_envs:
        if not prod.base_url:
            continue
        pp = urlparse(prod.base_url.strip())
        phost = (pp.hostname or "").lower()
        pport = pp.port or (443 if (pp.scheme or "").lower() == "https" else 80)
        if phost and phost == host and pport == port:
            raise AppError(403, "PRODUCTION_WRITE_FORBIDDEN", f"目标地址命中生产环境「{prod.name}」，禁止造数写入")


def _provision_records_via_api(
    db: Session,
    project_id: int,
    env: Environment | None,
    provision_via_api: dict[str, Any],
    records: list[dict[str, Any]],
) -> None:
    """通过项目授权业务接口执行前置造数，并回填响应状态码与提取 ID。"""
    prov_method = str(provision_via_api.get("method") or "POST").upper()
    raw_url = str(provision_via_api["url"])
    base_url = env.base_url if env else ""
    full_url = raw_url if raw_url.startswith(("http://", "https://")) else f"{base_url.rstrip('/')}/{raw_url.lstrip('/')}"
    if raw_url.startswith(("http://", "https://")):
        _guard_url_not_production(db, project_id, full_url)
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
    """按模板或自定义规则批量造数并写入数据池（支持前置接口造数）。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    has_api_provision = bool(provision_via_api and provision_via_api.get("url"))
    env = _guard_non_production(db, project_id, environment_id, provision_via_api=has_api_provision)

    schema_spec: dict[str, Any] = dict(schema_override or {})
    if template_id:
        tpl = db.scalar(select(DataTemplate).where(DataTemplate.id == template_id, DataTemplate.project_id == project_id))
        if tpl is None:
            raise AppError(404, "TEMPLATE_NOT_FOUND", "数据模板不存在")
        schema_spec = {**(tpl.schema_spec or {}), **schema_spec}
    if not schema_spec:
        schema_spec = {"id": "uuid", "name": "name", "phone": "phone", "email": "email"}

    records = generate_batch_records(schema_spec, count=count, seed=seed, mode=mode)
    if provision_via_api and provision_via_api.get("url"):
        _provision_records_via_api(db, project_id, env, provision_via_api, records)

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


def export_pool(db: Session, auth: AuthContext, project_id: int, pool_id: int, fmt: str) -> tuple[bytes, str, str]:
    require_project_role(db, auth, project_id, min_role="viewer")
    pool = db.scalar(select(DataPool).where(DataPool.id == pool_id, DataPool.project_id == project_id))
    if pool is None:
        raise AppError(404, "POOL_NOT_FOUND", "数据池不存在")
    return export_records(fmt, list(pool.records_json or []))


def list_pools(db: Session, auth: AuthContext, project_id: int) -> list[DataPool]:
    require_project_role(db, auth, project_id, min_role="viewer")
    return list(db.scalars(select(DataPool).where(DataPool.project_id == project_id).order_by(DataPool.id.desc())).all())


def _cleanup_via_template_api(db: Session, project_id: int, pool: DataPool, env: Environment | None) -> int:
    """若数据池关联模板配置了清理接口，则逐条调用授权接口执行清理。"""
    if not pool.template_id:
        return 0
    tpl = db.get(DataTemplate, pool.template_id)
    cleanup_cfg = (tpl.cleanup_config or {}) if tpl else {}
    if not cleanup_cfg.get("api_url"):
        return 0
    c_method = str(cleanup_cfg.get("method") or "DELETE").upper()
    base_url = env.base_url if env else ""
    raw_url = str(cleanup_cfg["api_url"])
    target_url = raw_url if raw_url.startswith(("http://", "https://")) else f"{base_url.rstrip('/')}/{raw_url.lstrip('/')}"
    cleaned = 0
    for rec in pool.records_json or []:
        if not isinstance(rec, dict):
            continue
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
        cleaned += 1
    return cleaned


def cleanup_pool(db: Session, auth: AuthContext, project_id: int, pool_id: int) -> DataPool:
    """后置清理：若模板配置了授权清理接口则先调用接口清理，再清空数据池并标记 cleaned。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    pool = db.scalar(select(DataPool).where(DataPool.id == pool_id, DataPool.project_id == project_id))
    if pool is None:
        raise AppError(404, "POOL_NOT_FOUND", "数据池不存在")
    env = _guard_non_production(db, project_id, pool.environment_id)
    cleaned_via_api = _cleanup_via_template_api(db, project_id, pool, env)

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
