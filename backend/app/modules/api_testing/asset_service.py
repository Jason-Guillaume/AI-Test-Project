"""接口集合与接口定义资产管理服务（CRUD、标签、版本变更历史、关联用例查询）。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.api_testing.models import ApiCollection, ApiDefinition
from app.modules.api_testing.parsers import compute_definition_hash
from app.modules.api_testing.schemas import (
    ApiCollectionCreate,
    ApiCollectionOut,
    ApiCollectionUpdate,
    ApiDefinitionCreate,
    ApiDefinitionOut,
    ApiDefinitionUpdate,
    ApiHistoryOut,
    ApiLinkedTestCaseOut,
)
from app.modules.api_testing.soft_delete_handler import TEST_CASES_LIGHT_TABLE as _TEST_CASES_TABLE
from app.modules.recycle_bin.recycle_service import RecycleBinService
from app.modules.system.models import AuditLog
from app.modules.system.service import record_audit


def pack_auth_and_tags(auth_config: dict[str, Any] | None, tags: list[str] | None) -> dict[str, Any]:
    """在不新增未迁移物理列的前提下，于 auth_config JSONB 中托管规范化标签元数据。"""
    packed = {k: v for k, v in (auth_config or {}).items() if k != "_tags"}
    clean_tags = sorted({str(t).strip() for t in (tags or []) if str(t).strip()})
    if clean_tags:
        packed["_tags"] = clean_tags
    return packed


def to_definition_out(api: ApiDefinition) -> ApiDefinitionOut:
    """将 ApiDefinition ORM 对象转换为对外响应 Schema。"""
    raw_auth = dict(api.auth_config or {})
    tags = [str(t) for t in (raw_auth.pop("_tags", None) or [])]
    return ApiDefinitionOut(
        id=api.id,
        project_id=api.project_id,
        collection_id=api.collection_id,
        name=api.name,
        method=api.method,
        path=api.path,
        description=api.description,
        headers=api.headers or {},
        query_params=api.query_params or {},
        path_params=api.path_params or {},
        cookies=api.cookies or {},
        auth_config=raw_auth,
        body_type=api.body_type,
        body_content=api.body_content,
        response_schema=api.response_schema,
        tags=tags,
        definition_hash=api.definition_hash,
        version=api.version,
        source_type=api.source_type,
        created_at=api.created_at,
        updated_at=api.updated_at,
    )


def diff_definition_fields(existing: ApiDefinition, incoming: dict[str, Any]) -> list[str]:
    """比较现有接口定义与待导入数据的字段差异。"""
    fields = ("name", "headers", "query_params", "path_params", "cookies", "body_type", "body_content", "response_schema")
    return [field for field in fields if getattr(existing, field) != incoming.get(field)]


def list_collections(db: Session, auth: AuthContext, project_id: int) -> list[ApiCollectionOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    rows = db.scalars(
        select(ApiCollection).where(ApiCollection.project_id == project_id).order_by(ApiCollection.id.asc())
    ).all()
    return [ApiCollectionOut.model_validate(c) for c in rows]


def create_collection(db: Session, auth: AuthContext, project_id: int, body: ApiCollectionCreate) -> ApiCollectionOut:
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    if body.parent_id is not None:
        parent = db.scalar(
            select(ApiCollection.id).where(ApiCollection.id == body.parent_id, ApiCollection.project_id == project_id)
        )
        if parent is None:
            raise AppError(404, "COLLECTION_NOT_FOUND", "父级接口集合不存在")
    col = ApiCollection(project_id=project_id, **body.model_dump())
    db.add(col)
    db.flush()
    record_audit(
        db,
        action="api_collection.create",
        resource_type="api_collection",
        resource_id=col.id,
        summary=f"创建接口集合：{col.name}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    db.refresh(col)
    return ApiCollectionOut.model_validate(col)


def update_collection(
    db: Session, auth: AuthContext, project_id: int, collection_id: int, body: ApiCollectionUpdate
) -> ApiCollectionOut:
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    col = db.scalar(
        select(ApiCollection).where(ApiCollection.id == collection_id, ApiCollection.project_id == project_id)
    )
    if col is None:
        raise AppError(404, "COLLECTION_NOT_FOUND", "接口集合不存在")
    data = body.model_dump(exclude_unset=True)
    if data.get("parent_id") == collection_id:
        raise AppError(400, "INVALID_PARENT_COLLECTION", "不能将集合自身设为父集合")
    for k, v in data.items():
        setattr(col, k, v)
    record_audit(
        db,
        action="api_collection.update",
        resource_type="api_collection",
        resource_id=col.id,
        summary=f"更新接口集合：{col.name}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    db.refresh(col)
    return ApiCollectionOut.model_validate(col)


def delete_collection(db: Session, auth: AuthContext, project_id: int, collection_id: int) -> None:
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    col = db.scalar(
        select(ApiCollection).where(ApiCollection.id == collection_id, ApiCollection.project_id == project_id)
    )
    if col is None:
        raise AppError(404, "COLLECTION_NOT_FOUND", "接口集合不存在")
    name = col.name
    db.delete(col)
    record_audit(
        db,
        action="api_collection.delete",
        resource_type="api_collection",
        resource_id=collection_id,
        summary=f"删除接口集合：{name}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()


def list_definitions(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    page: int,
    page_size: int,
    collection_id: int | None = None,
    keyword: str | None = None,
    tag: str | None = None,
) -> PaginatedResponse[ApiDefinitionOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    stmt = select(ApiDefinition).where(ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None))
    if collection_id is not None:
        stmt = stmt.where(ApiDefinition.collection_id == collection_id)
    if keyword:
        pattern = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(ApiDefinition.name.ilike(pattern), ApiDefinition.path.ilike(pattern)))
    rows = list(db.scalars(stmt.order_by(ApiDefinition.id.desc())).all())
    outs = [to_definition_out(a) for a in rows]
    if tag:
        target_tag = tag.strip()
        outs = [o for o in outs if target_tag in o.tags]
    total = len(outs)
    sliced = outs[(page - 1) * page_size : page * page_size]
    return PaginatedResponse(items=sliced, total=total, page=page, page_size=page_size)


def get_definition(db: Session, auth: AuthContext, project_id: int, api_id: int) -> ApiDefinitionOut:
    require_project_role(db, auth, project_id, min_role="viewer")
    api = db.scalar(
        select(ApiDefinition).where(
            ApiDefinition.id == api_id, ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None)
        )
    )
    if api is None:
        raise AppError(404, "API_NOT_FOUND", "接口定义不存在")
    return to_definition_out(api)


def create_definition(db: Session, auth: AuthContext, project_id: int, body: ApiDefinitionCreate) -> ApiDefinitionOut:
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    dup = db.scalar(
        select(ApiDefinition.id).where(
            ApiDefinition.project_id == project_id,
            ApiDefinition.method == body.method,
            ApiDefinition.path == body.path,
            ApiDefinition.deleted_at.is_(None),
        )
    )
    if dup is not None:
        raise AppError(409, "API_ALREADY_EXISTS", f"接口 {body.method} {body.path} 已存在")
    payload = body.model_dump(exclude={"tags"})
    payload["auth_config"] = pack_auth_and_tags(body.auth_config, body.tags)
    digest = compute_definition_hash(
        body.method, body.path, body.headers, body.query_params, body.body_content, body.path_params, body.auth_config
    )
    api = ApiDefinition(project_id=project_id, definition_hash=digest, **payload)
    db.add(api)
    db.flush()
    record_audit(
        db,
        action="api.create",
        resource_type="api_definition",
        resource_id=api.id,
        summary=f"新建接口：{api.method} {api.path} (v1)",
        detail={"version": 1, "method": api.method, "path": api.path, "tags": body.tags, "definition_hash": digest},
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    db.refresh(api)
    return to_definition_out(api)


def update_definition(
    db: Session, auth: AuthContext, project_id: int, api_id: int, body: ApiDefinitionUpdate
) -> ApiDefinitionOut:
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    api = db.scalar(
        select(ApiDefinition).where(
            ApiDefinition.id == api_id, ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None)
        )
    )
    if api is None:
        raise AppError(404, "API_NOT_FOUND", "接口定义不存在")

    existing_tags = list((api.auth_config or {}).get("_tags") or [])
    existing_auth = {k: v for k, v in (api.auth_config or {}).items() if k != "_tags"}
    changes = body.model_dump(exclude_unset=True)
    new_tags = changes.pop("tags", None)
    new_auth = changes.pop("auth_config", None)
    for k, v in changes.items():
        setattr(api, k, v)
    if new_auth is not None or new_tags is not None:
        api.auth_config = pack_auth_and_tags(
            new_auth if new_auth is not None else existing_auth,
            new_tags if new_tags is not None else existing_tags,
        )

    clean_auth = {k: v for k, v in (api.auth_config or {}).items() if k != "_tags"}
    new_hash = compute_definition_hash(
        api.method, api.path, api.headers, api.query_params, api.body_content, api.path_params, clean_auth
    )
    if new_hash != api.definition_hash:
        api.definition_hash = new_hash
        api.version += 1

    record_audit(
        db,
        action="api.update",
        resource_type="api_definition",
        resource_id=api.id,
        summary=f"更新接口：{api.method} {api.path} (v{api.version})",
        detail={
            "version": api.version,
            "changed_fields": list(body.model_dump(exclude_unset=True).keys()),
            "definition_hash": api.definition_hash,
        },
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    db.refresh(api)
    return to_definition_out(api)


def delete_definition(db: Session, auth: AuthContext, project_id: int, api_id: int) -> None:
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    api = db.scalar(
        select(ApiDefinition).where(
            ApiDefinition.id == api_id, ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None)
        )
    )
    if api is None:
        raise AppError(404, "API_NOT_FOUND", "接口定义不存在")
    api.deleted_at = datetime.now(UTC)
    RecycleBinService.record_soft_delete(
        db,
        organization_id=org_id,
        project_id=project_id,
        resource_type="api_definition",
        resource_id=api.id,
        resource_key=f"{api.method} {api.path}",
        resource_name=api.name,
        deleted_by=auth.user_id,
        deleted_by_name=auth.username,
        delete_source="api_definition_delete",
        snapshot_json={"method": api.method, "path": api.path, "version": api.version},
    )
    record_audit(
        db,
        action="api.delete",
        resource_type="api_definition",
        resource_id=api.id,
        summary=f"删除接口：{api.method} {api.path}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()


def list_definition_history(db: Session, auth: AuthContext, project_id: int, api_id: int) -> list[ApiHistoryOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    api = db.scalar(select(ApiDefinition.id).where(ApiDefinition.id == api_id, ApiDefinition.project_id == project_id))
    if api is None:
        raise AppError(404, "API_NOT_FOUND", "接口定义不存在")
    rows = db.scalars(
        select(AuditLog)
        .where(
            AuditLog.project_id == project_id,
            AuditLog.resource_type == "api_definition",
            AuditLog.resource_id == str(api_id),
        )
        .order_by(AuditLog.id.desc())
        .limit(50)
    ).all()
    return [
        ApiHistoryOut(
            id=r.id,
            action=r.action,
            actor_username=r.actor_username,
            summary=r.summary,
            detail=r.detail,
            created_at=r.created_at,
        )
        for r in rows
    ]


def list_linked_test_cases(db: Session, auth: AuthContext, project_id: int, api_id: int) -> list[ApiLinkedTestCaseOut]:
    """通过 SQLAlchemy Core 只读查询关联测试用例，避免跨模块 ORM 循环依赖。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    api = db.scalar(select(ApiDefinition.id).where(ApiDefinition.id == api_id, ApiDefinition.project_id == project_id))
    if api is None:
        raise AppError(404, "API_NOT_FOUND", "接口定义不存在")

    stmt = (
        sa.select(
            _TEST_CASES_TABLE.c.id,
            _TEST_CASES_TABLE.c.suite_id,
            _TEST_CASES_TABLE.c.title,
            _TEST_CASES_TABLE.c.case_type,
            _TEST_CASES_TABLE.c.priority,
            _TEST_CASES_TABLE.c.review_status,
        )
        .where(
            _TEST_CASES_TABLE.c.project_id == project_id,
            _TEST_CASES_TABLE.c.api_definition_id == api_id,
            _TEST_CASES_TABLE.c.deleted_at.is_(None),
        )
        .order_by(_TEST_CASES_TABLE.c.id.desc())
    )
    rows = db.execute(stmt).mappings().all()
    return [
        ApiLinkedTestCaseOut(
            id=r["id"],
            suite_id=r["suite_id"],
            title=r["title"],
            case_type=r["case_type"],
            priority=r["priority"],
            review_status=r["review_status"],
        )
        for r in rows
    ]
