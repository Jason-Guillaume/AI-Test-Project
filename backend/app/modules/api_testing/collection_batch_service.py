"""接口集合树统计、防环校验、接口复制与批量移动/软删服务。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.api_testing.asset_service import delete_definition, to_definition_out
from app.modules.api_testing.models import ApiCollection, ApiDefinition
from app.modules.api_testing.parsers import compute_definition_hash
from app.modules.api_testing.schemas import (
    ApiBatchDeleteRequest,
    ApiBatchMoveRequest,
    ApiBatchOutcome,
    ApiCollectionTreeNode,
    ApiDefinitionOut,
    ApiHistoryOut,
    ApiLinkedTestCaseOut,
)
from app.modules.api_testing.soft_delete_handler import TEST_CASES_LIGHT_TABLE as _TEST_CASES_TABLE
from app.modules.system.models import AuditLog
from app.modules.system.service import record_audit


def validate_collection_parent(db: Session, project_id: int, collection_id: int, parent_id: int | None) -> None:
    """校验父集合归属当前项目且不形成循环引用。"""
    if parent_id is None:
        return
    if parent_id == collection_id:
        raise AppError(400, "INVALID_PARENT_COLLECTION", "不能将集合自身设为父集合")
    rows = db.execute(
        select(ApiCollection.id, ApiCollection.parent_id).where(ApiCollection.project_id == project_id)
    ).all()
    parent_map = {cid: pid for cid, pid in rows}
    if parent_id not in parent_map:
        raise AppError(404, "COLLECTION_NOT_FOUND", "父级接口集合不存在")
    cur: int | None = parent_id
    visited: set[int] = set()
    while cur is not None and cur not in visited:
        if cur == collection_id:
            raise AppError(400, "COLLECTION_CYCLE_DETECTED", "目录移动会形成循环嵌套，已拦截")
        visited.add(cur)
        cur = parent_map.get(cur)


def _would_create_cycle(attached_parent: dict[int, int | None], child_id: int, parent_id: int) -> bool:
    """判断将 child_id 挂载到 parent_id 下是否会在内存树中形成闭环。"""
    cur: int | None = parent_id
    visited: set[int] = set()
    while cur is not None and cur not in visited:
        if cur == child_id:
            return True
        visited.add(cur)
        cur = attached_parent.get(cur)
    return False


def _aggregate_tree_counts(node: ApiCollectionTreeNode, visited: set[int]) -> int:
    """后序遍历目录树汇总直属与子孙接口数量，含防环守卫。"""
    if node.id in visited:
        return 0
    visited.add(node.id)
    children_total = sum(_aggregate_tree_counts(child, visited) for child in node.children)
    node.api_count = node.direct_api_count + children_total
    return node.api_count


def get_collection_tree(db: Session, auth: AuthContext, project_id: int) -> list[ApiCollectionTreeNode]:
    """返回含递归接口计数的嵌套接口目录树（单次 GROUP BY 聚合，零 N+1 查询，含防环保护）。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    collections = list(
        db.scalars(select(ApiCollection).where(ApiCollection.project_id == project_id).order_by(ApiCollection.id.asc())).all()
    )
    count_rows = db.execute(
        select(ApiDefinition.collection_id, func.count(ApiDefinition.id))
        .where(ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None))
        .group_by(ApiDefinition.collection_id)
    ).all()
    counts = {cid: int(cnt) for cid, cnt in count_rows if cid is not None}

    nodes = {
        c.id: ApiCollectionTreeNode(
            id=c.id,
            project_id=c.project_id,
            parent_id=c.parent_id,
            name=c.name,
            description=c.description,
            direct_api_count=counts.get(c.id, 0),
            api_count=counts.get(c.id, 0),
            children=[],
        )
        for c in collections
    }
    roots: list[ApiCollectionTreeNode] = []
    attached_parent: dict[int, int | None] = {}
    for c in collections:
        node = nodes[c.id]
        pid = c.parent_id
        if pid and pid in nodes and pid != c.id and not _would_create_cycle(attached_parent, c.id, pid):
            nodes[pid].children.append(node)
            attached_parent[c.id] = pid
        else:
            roots.append(node)
            attached_parent[c.id] = None

    visited: set[int] = set()
    for root in roots:
        _aggregate_tree_counts(root, visited)
    return roots


def clone_definition(
    db: Session, auth: AuthContext, project_id: int, api_id: int, *, target_collection_id: int | None = None
) -> ApiDefinitionOut:
    """复制已有接口定义并生成唯一路径副本。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    src = db.scalar(
        select(ApiDefinition).where(
            ApiDefinition.id == api_id, ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None)
        )
    )
    if src is None:
        raise AppError(404, "API_NOT_FOUND", "接口定义不存在")
    col_id = target_collection_id if target_collection_id is not None else src.collection_id
    if col_id is not None and not db.scalar(
        select(ApiCollection.id).where(ApiCollection.id == col_id, ApiCollection.project_id == project_id)
    ):
        raise AppError(404, "COLLECTION_NOT_FOUND", "目标接口集合不存在")

    suffix = 1
    candidate_path = f"{src.path}-copy"
    while db.scalar(
        select(ApiDefinition.id).where(
            ApiDefinition.project_id == project_id,
            ApiDefinition.method == src.method,
            ApiDefinition.path == candidate_path,
            ApiDefinition.deleted_at.is_(None),
        )
    ):
        suffix += 1
        candidate_path = f"{src.path}-copy-{suffix}"

    digest = compute_definition_hash(
        src.method, candidate_path, src.headers, src.query_params, src.body_content, src.path_params, src.auth_config
    )
    cloned = ApiDefinition(
        project_id=project_id,
        collection_id=col_id,
        name=f"{src.name} (副本)",
        method=src.method,
        path=candidate_path,
        description=src.description,
        headers=dict(src.headers or {}),
        query_params=dict(src.query_params or {}),
        path_params=dict(src.path_params or {}),
        cookies=dict(src.cookies or {}),
        auth_config=dict(src.auth_config or {}),
        body_type=src.body_type,
        body_content=src.body_content,
        response_schema=src.response_schema,
        definition_hash=digest,
        source_type=src.source_type,
    )
    db.add(cloned)
    db.flush()
    record_audit(
        db,
        action="api.clone",
        resource_type="api_definition",
        resource_id=cloned.id,
        summary=f"复制接口 #{src.id} -> {cloned.method} {cloned.path}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    db.refresh(cloned)
    return to_definition_out(cloned)


def batch_move_definitions(
    db: Session, auth: AuthContext, project_id: int, body: ApiBatchMoveRequest
) -> ApiBatchOutcome:
    """批量移动接口到指定目录并回报逐项真实结果。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    if body.collection_id is not None and not db.scalar(
        select(ApiCollection.id).where(ApiCollection.id == body.collection_id, ApiCollection.project_id == project_id)
    ):
        raise AppError(404, "COLLECTION_NOT_FOUND", "目标接口集合不存在")

    unique_ids = list(dict.fromkeys(body.api_ids))
    rows = {
        row.id: row
        for row in db.scalars(
            select(ApiDefinition).where(
                ApiDefinition.project_id == project_id,
                ApiDefinition.id.in_(unique_ids),
                ApiDefinition.deleted_at.is_(None),
            )
        ).all()
    }
    succeeded = 0
    errors: list[dict[str, Any]] = []
    now = datetime.now(UTC)
    for aid in unique_ids:
        item = rows.get(aid)
        if item is None:
            errors.append({"id": aid, "message": "接口不存在或无权限操作"})
            continue
        item.collection_id = body.collection_id
        item.updated_at = now
        succeeded += 1

    record_audit(
        db,
        action="api.batch_move",
        resource_type="api_definition",
        resource_id=project_id,
        summary=f"批量移动接口：成功 {succeeded}/{len(unique_ids)}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    return ApiBatchOutcome(
        requested=len(unique_ids), succeeded=succeeded, failed=len(errors), errors=errors
    )


def batch_delete_definitions(
    db: Session, auth: AuthContext, project_id: int, body: ApiBatchDeleteRequest
) -> ApiBatchOutcome:
    """批量软删除接口并逐项回报真实结果（复用软删与回收站契约）。"""
    require_project_role(db, auth, project_id, min_role="tester")
    unique_ids = list(dict.fromkeys(body.api_ids))
    succeeded = 0
    errors: list[dict[str, Any]] = []
    for aid in unique_ids:
        try:
            delete_definition(db, auth, project_id, aid)
            succeeded += 1
        except AppError as exc:
            errors.append({"id": aid, "message": exc.message})
    return ApiBatchOutcome(requested=len(unique_ids), succeeded=succeeded, failed=len(errors), errors=errors)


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
