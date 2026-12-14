"""项目内递归目录树与执行集分页展开器（ApiCollection / TestSuite / TestExecutionSet）。

职责边界：
- 单次读取目录父子关系表执行防环 BFS，支持递归/非递归与目录级排除；
- 按主键单调游标（Keyset Pagination）分批拉取目录内资产 ID，避免超大结果集内存尖峰；
- 区分跨项目/不存在、已软删与已归档拒绝原因，严禁泄露他项目存在性。
"""
from __future__ import annotations

from collections import deque
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.api_testing.models import ApiCollection, ApiDefinition
from app.modules.test_management.asset_models import TestExecutionSet, TestExecutionSetMember
from app.modules.test_management.models import TestCase, TestSuite

DIR_SCAN_PAGE_SIZE = 500


def _bfs_descendants(children_map: dict[int, list[int]], valid_ids: set[int], root_ids: list[int]) -> set[int]:
    """基于邻接表执行防环 BFS，返回全部有效根节点及其子孙节点 ID 集合。"""
    visited: set[int] = set()
    queue: deque[int] = deque(rid for rid in root_ids if rid in valid_ids)
    while queue:
        cur = queue.popleft()
        if cur in visited:
            continue
        visited.add(cur)
        for child_id in children_map.get(cur, ()):
            if child_id not in visited:
                queue.append(child_id)
    return visited


def _load_collection_tree(db: Session, project_id: int) -> tuple[set[int], dict[int, list[int]]]:
    rows = db.execute(
        select(ApiCollection.id, ApiCollection.parent_id).where(ApiCollection.project_id == project_id)
    ).all()
    valid_ids = {int(cid) for cid, _ in rows}
    children_map: dict[int, list[int]] = {}
    for cid, pid in rows:
        if pid is not None:
            children_map.setdefault(int(pid), []).append(int(cid))
    return valid_ids, children_map


def _load_suite_tree(db: Session, project_id: int) -> tuple[set[int], dict[int, list[int]], set[int]]:
    rows = db.execute(
        select(TestSuite.id, TestSuite.parent_id, TestSuite.deleted_at).where(TestSuite.project_id == project_id)
    ).all()
    valid_ids: set[int] = set()
    deleted_ids: set[int] = set()
    children_map: dict[int, list[int]] = {}
    for sid, pid, deleted_at in rows:
        if deleted_at is not None:
            deleted_ids.add(int(sid))
            continue
        valid_ids.add(int(sid))
        if pid is not None:
            children_map.setdefault(int(pid), []).append(int(sid))
    return valid_ids, children_map, deleted_ids


def collect_descendant_suite_ids(db: Session, project_id: int, root_ids: list[int]) -> set[int]:
    """收集项目内未软删 TestSuite 及其全部子孙套件 ID（含防环）。"""
    valid_ids, children_map, _ = _load_suite_tree(db, project_id)
    return _bfs_descendants(children_map, valid_ids, root_ids)


def paged_select_ids(db: Session, id_col: Any, *criteria: Any, page_size: int = DIR_SCAN_PAGE_SIZE) -> list[int]:
    """按主键单调游标（Keyset Pagination）分批拉取全部匹配 ID。"""
    collected: list[int] = []
    last_id = 0
    while True:
        batch = list(
            db.scalars(
                select(id_col).where(*criteria, id_col > last_id).order_by(id_col.asc()).limit(page_size)
            ).all()
        )
        if not batch:
            break
        collected.extend(int(v) for v in batch)
        last_id = int(batch[-1])
        if len(batch) < page_size:
            break
    return collected


def expand_api_collections(
    db: Session,
    project_id: int,
    collection_ids: list[int],
    *,
    recursive: bool,
    exclude_collection_ids: list[int],
) -> tuple[list[int], list[dict[str, Any]], set[int]]:
    """分页展开项目内接口目录 ID，返回 (匹配 API ID 列表, 拒绝记录, 实际排除目录集合)。"""
    valid_ids, children_map = _load_collection_tree(db, project_id)
    rejected = [
        {"resource_type": "api_collection", "id": cid, "reason": "cross_project_or_not_found"}
        for cid in collection_ids
        if cid not in valid_ids
    ]
    valid_roots = [cid for cid in collection_ids if cid in valid_ids]
    if not valid_roots:
        return [], rejected, set()

    target_cols = _bfs_descendants(children_map, valid_ids, valid_roots) if recursive else set(valid_roots)
    excluded_cols: set[int] = set()
    if exclude_collection_ids:
        valid_excl = [cid for cid in exclude_collection_ids if cid in valid_ids]
        excluded_cols = _bfs_descendants(children_map, valid_ids, valid_excl) if recursive else set(valid_excl)
        target_cols.difference_update(excluded_cols)

    if not target_cols:
        return [], rejected, excluded_cols
    api_ids = paged_select_ids(
        db,
        ApiDefinition.id,
        ApiDefinition.project_id == project_id,
        ApiDefinition.deleted_at.is_(None),
        ApiDefinition.collection_id.in_(target_cols),
    )
    return api_ids, rejected, excluded_cols


def expand_test_suites(
    db: Session,
    project_id: int,
    suite_ids: list[int],
    *,
    recursive: bool,
    exclude_suite_ids: list[int],
) -> tuple[list[int], list[dict[str, Any]], set[int]]:
    """分页展开项目内测试套件目录 ID，返回 (匹配用例 ID 列表, 拒绝记录, 实际排除套件集合)。"""
    valid_ids, children_map, deleted_ids = _load_suite_tree(db, project_id)
    rejected: list[dict[str, Any]] = []
    for sid in suite_ids:
        if sid in valid_ids:
            continue
        reason = "soft_deleted" if sid in deleted_ids else "cross_project_or_not_found"
        rejected.append({"resource_type": "test_suite", "id": sid, "reason": reason})

    valid_roots = [sid for sid in suite_ids if sid in valid_ids]
    if not valid_roots:
        return [], rejected, set()

    target_suites = _bfs_descendants(children_map, valid_ids, valid_roots) if recursive else set(valid_roots)
    excluded_suites: set[int] = set()
    if exclude_suite_ids:
        valid_excl = [sid for sid in exclude_suite_ids if sid in valid_ids]
        excluded_suites = _bfs_descendants(children_map, valid_ids, valid_excl) if recursive else set(valid_excl)
        target_suites.difference_update(excluded_suites)

    if not target_suites:
        return [], rejected, excluded_suites
    case_ids = paged_select_ids(
        db,
        TestCase.id,
        TestCase.project_id == project_id,
        TestCase.deleted_at.is_(None),
        TestCase.archived_at.is_(None),
        TestCase.suite_id.in_(target_suites),
    )
    return case_ids, rejected, excluded_suites


def expand_execution_sets(
    db: Session,
    project_id: int,
    execution_set_ids: list[int],
    *,
    recursive: bool,
    exclude_suite_ids: list[int],
) -> tuple[list[int], list[dict[str, Any]]]:
    """分页展开项目内可复用执行集（TestExecutionSet），合并直属用例与目录成员。"""
    rows = db.execute(
        select(TestExecutionSet.id, TestExecutionSet.archived_at).where(
            TestExecutionSet.project_id == project_id,
            TestExecutionSet.id.in_(execution_set_ids),
        )
    ).all()
    by_id = {int(sid): archived_at for sid, archived_at in rows}
    valid_set_ids: list[int] = []
    rejected: list[dict[str, Any]] = []
    for sid in execution_set_ids:
        if sid not in by_id:
            rejected.append({"resource_type": "execution_set", "id": sid, "reason": "cross_project_or_not_found"})
        elif by_id[sid] is not None:
            rejected.append({"resource_type": "execution_set", "id": sid, "reason": "archived"})
        else:
            valid_set_ids.append(sid)
    if not valid_set_ids:
        return [], rejected

    direct_cases, rec_suites, flat_suites = _scan_execution_set_members(db, valid_set_ids, recursive=recursive)
    expanded: list[int] = list(direct_cases)
    if rec_suites:
        ids_rec, rej_rec, _ = expand_test_suites(
            db, project_id, list(dict.fromkeys(rec_suites)), recursive=True, exclude_suite_ids=exclude_suite_ids
        )
        expanded.extend(ids_rec)
        rejected.extend(rej_rec)
    if flat_suites:
        ids_flat, rej_flat, _ = expand_test_suites(
            db, project_id, list(dict.fromkeys(flat_suites)), recursive=False, exclude_suite_ids=exclude_suite_ids
        )
        expanded.extend(ids_flat)
        rejected.extend(rej_flat)
    return list(dict.fromkeys(expanded)), rejected


def _scan_execution_set_members(
    db: Session, valid_set_ids: list[int], *, recursive: bool
) -> tuple[list[int], list[int], list[int]]:
    direct_cases: list[int] = []
    rec_suites: list[int] = []
    flat_suites: list[int] = []
    last_mid = 0
    while True:
        members = list(
            db.scalars(
                select(TestExecutionSetMember)
                .where(TestExecutionSetMember.set_id.in_(valid_set_ids), TestExecutionSetMember.id > last_mid)
                .order_by(TestExecutionSetMember.id.asc())
                .limit(DIR_SCAN_PAGE_SIZE)
            ).all()
        )
        if not members:
            break
        for mem in members:
            if mem.case_id is not None:
                direct_cases.append(int(mem.case_id))
            elif mem.suite_id is not None:
                (rec_suites if (mem.include_children and recursive) else flat_suites).append(int(mem.suite_id))
        last_mid = int(members[-1].id)
        if len(members) < DIR_SCAN_PAGE_SIZE:
            break
    return direct_cases, rec_suites, flat_suites
