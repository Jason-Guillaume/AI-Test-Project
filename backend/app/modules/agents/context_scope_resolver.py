"""多资产与目录级上下文作用域解析器（支持递归目录、排除项、筛选、去重、跨项目隔离与有界摘要）。

职责边界：
- 解析结构化 Scope 描述符（resource_type、project_id、ids、collection_id/folder_id、recursive、exclude_ids、filters、revision/digest）；
- 递归展开项目内 ApiCollection 与 TestSuite 目录树（BFS 防环），去重父子重叠选择并排除跨项目/已软删 ID；
- 生成确定性 selection_digest、大批量紧凑索引摘要（compact_index_summary）与有界截断提示（绝不静默丢弃）。
"""
from __future__ import annotations

import hashlib
import json
from collections import deque
from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.api_testing.collection_resolver import collect_descendant_collection_ids
from app.modules.api_testing.models import ApiCollection, ApiDefinition
from app.modules.test_management.models import TestCase, TestSuite

DEFAULT_MAX_CONTEXT_SCOPE = 200
LARGE_SELECTION_THRESHOLD = 20


def parse_int_id_list(raw: Any) -> list[int]:
    """无上限解析整数 ID 列表并保序去重（禁止旧版 [:50] 静默截断）。"""
    if isinstance(raw, int) and not isinstance(raw, bool):
        return [raw]
    if isinstance(raw, str) and raw.strip().isdigit():
        return [int(raw.strip())]
    if not isinstance(raw, (list, tuple, set)):
        return []
    out: list[int] = []
    for item in raw:
        if isinstance(item, int) and not isinstance(item, bool):
            out.append(item)
        elif isinstance(item, str) and item.strip().isdigit():
            out.append(int(item.strip()))
    return list(dict.fromkeys(out))


def _collect_descendant_suite_ids(db: Session, project_id: int, root_ids: list[int]) -> set[int]:
    """单次查询项目内未软删 TestSuite 父子关系，BFS 收集全部子孙套件 ID（含防环）。"""
    rows = db.execute(
        select(TestSuite.id, TestSuite.parent_id).where(
            TestSuite.project_id == project_id,
            TestSuite.deleted_at.is_(None),
        )
    ).all()
    valid_ids = {sid for sid, _ in rows}
    children_map: dict[int, list[int]] = {}
    for sid, pid in rows:
        if pid is not None:
            children_map.setdefault(pid, []).append(sid)

    visited: set[int] = set()
    queue: deque[int] = deque(sid for sid in root_ids if sid in valid_ids)
    while queue:
        cur = queue.popleft()
        if cur in visited:
            continue
        visited.add(cur)
        for child_id in children_map.get(cur, ()):
            if child_id not in visited:
                queue.append(child_id)
    return visited


def _expand_api_collections(
    db: Session,
    project_id: int,
    collection_ids: list[int],
    *,
    recursive: bool,
    exclude_collection_ids: list[int],
) -> tuple[list[int], list[dict[str, Any]]]:
    """校验并展开项目内接口目录 ID，返回 (匹配到的 API ID 列表, 越权/不存在目录拒绝列表)。"""
    valid_rows = db.scalars(
        select(ApiCollection.id).where(
            ApiCollection.project_id == project_id,
            ApiCollection.id.in_(collection_ids),
        )
    ).all()
    valid_set = set(valid_rows)
    rejected = [
        {"resource_type": "api_collection", "id": cid, "reason": "cross_project_or_not_found"}
        for cid in collection_ids
        if cid not in valid_set
    ]
    if not valid_set:
        return [], rejected

    target_cols: set[int] = set()
    for cid in collection_ids:
        if cid not in valid_set:
            continue
        if recursive:
            target_cols.update(collect_descendant_collection_ids(db, project_id, cid))
        else:
            target_cols.add(cid)

    if exclude_collection_ids:
        valid_excl = set(
            db.scalars(
                select(ApiCollection.id).where(
                    ApiCollection.project_id == project_id,
                    ApiCollection.id.in_(exclude_collection_ids),
                )
            ).all()
        )
        for ecid in valid_excl:
            if recursive:
                target_cols.difference_update(collect_descendant_collection_ids(db, project_id, ecid))
            else:
                target_cols.discard(ecid)

    if not target_cols:
        return [], rejected
    api_ids = list(
        db.scalars(
            select(ApiDefinition.id)
            .where(
                ApiDefinition.project_id == project_id,
                ApiDefinition.deleted_at.is_(None),
                ApiDefinition.collection_id.in_(target_cols),
            )
            .order_by(ApiDefinition.id.asc())
        ).all()
    )
    return api_ids, rejected


def _expand_test_suites(
    db: Session,
    project_id: int,
    suite_ids: list[int],
    *,
    recursive: bool,
    exclude_suite_ids: list[int],
) -> tuple[list[int], list[dict[str, Any]]]:
    """校验并展开项目内测试套件目录 ID，返回 (匹配到的用例 ID 列表, 越权/不存在目录拒绝列表)。"""
    valid_rows = db.scalars(
        select(TestSuite.id).where(
            TestSuite.project_id == project_id,
            TestSuite.deleted_at.is_(None),
            TestSuite.id.in_(suite_ids),
        )
    ).all()
    valid_set = set(valid_rows)
    rejected = [
        {"resource_type": "test_suite", "id": sid, "reason": "cross_project_or_not_found"}
        for sid in suite_ids
        if sid not in valid_set
    ]
    if not valid_set:
        return [], rejected

    target_suites = _collect_descendant_suite_ids(db, project_id, list(valid_set)) if recursive else set(valid_set)
    if exclude_suite_ids:
        excl_set = _collect_descendant_suite_ids(db, project_id, exclude_suite_ids) if recursive else set(exclude_suite_ids)
        target_suites.difference_update(excl_set)

    if not target_suites:
        return [], rejected
    case_ids = list(
        db.scalars(
            select(TestCase.id)
            .where(
                TestCase.project_id == project_id,
                TestCase.deleted_at.is_(None),
                TestCase.suite_id.in_(target_suites),
            )
            .order_by(TestCase.id.asc())
        ).all()
    )
    return case_ids, rejected


def _matches_filter(item: dict[str, Any], flt: dict[str, Any]) -> bool:
    """按结构化过滤条件筛选单条已鉴权资产。"""
    if not flt:
        return True
    kw = str(flt.get("keyword") or "").strip().lower()
    if kw:
        haystack = " ".join(str(item.get(k) or "") for k in ("title", "path", "code", "defect_key", "description")).lower()
        if kw not in haystack:
            return False
    for key in ("method", "case_type", "priority", "review_status", "status", "severity", "category"):
        expected = flt.get(key)
        if not expected:
            continue
        actual = str(item.get(key) or "").lower()
        if isinstance(expected, (list, tuple, set)):
            allowed = {str(v).lower() for v in expected if v is not None}
            if allowed and actual not in allowed:
                return False
        elif actual != str(expected).lower():
            return False
    return True


def _extract_scope_descriptors(raw_hint: dict[str, Any]) -> list[dict[str, Any]]:
    """从 PageContext Hint 中提取全部结构化 Scope 描述符（兼容顶层目录字段与 scopes 数组）。"""
    scopes: list[dict[str, Any]] = []
    if isinstance(raw_hint.get("scopes"), list):
        scopes.extend(item for item in raw_hint["scopes"] if isinstance(item, dict))
    if isinstance(raw_hint.get("scope"), dict):
        scopes.append(raw_hint["scope"])

    # 兼容顶层传入 collection_id / folder_id / suite_id / exclude_ids / filters
    top_folders = parse_int_id_list(raw_hint.get("collection_id")) + parse_int_id_list(raw_hint.get("collection_ids"))
    top_folders += parse_int_id_list(raw_hint.get("folder_id")) + parse_int_id_list(raw_hint.get("folder_ids"))
    top_suites = parse_int_id_list(raw_hint.get("suite_id")) + parse_int_id_list(raw_hint.get("suite_ids"))
    if top_folders or top_suites:
        rtype = str(raw_hint.get("resource_type") or ("test_case" if top_suites and not top_folders else "api_definition")).strip()
        scopes.append({
            "resource_type": rtype,
            "project_id": raw_hint.get("project_id"),
            "collection_ids": top_folders or top_suites,
            "recursive": raw_hint.get("recursive", True),
            "exclude_ids": raw_hint.get("exclude_ids") or raw_hint.get("excluded_ids") or [],
            "exclude_collection_ids": raw_hint.get("exclude_collection_ids") or raw_hint.get("excluded_collection_ids") or [],
            "filter": raw_hint.get("filter") or raw_hint.get("filters") or {},
            "revision": raw_hint.get("resource_revision"),
            "selection_digest": raw_hint.get("selection_digest") or raw_hint.get("digest"),
        })
    return scopes


def _reject_cross_project_scope(scope: dict[str, Any], rtype: str) -> list[dict[str, Any]]:
    rejected: list[dict[str, Any]] = []
    for rid in parse_int_id_list(scope.get("ids")) + parse_int_id_list(scope.get("resource_ids")):
        rejected.append({"resource_type": rtype, "id": rid, "reason": "cross_project_scope"})
    folders = (
        parse_int_id_list(scope.get("collection_id"))
        + parse_int_id_list(scope.get("collection_ids"))
        + parse_int_id_list(scope.get("folder_id"))
        + parse_int_id_list(scope.get("folder_ids"))
        + parse_int_id_list(scope.get("suite_id"))
        + parse_int_id_list(scope.get("suite_ids"))
    )
    folder_type = "test_suite" if rtype == "test_case" else "api_collection"
    for fid in list(dict.fromkeys(folders)):
        rejected.append({"resource_type": folder_type, "id": fid, "reason": "cross_project_scope"})
    if not rejected:
        rejected.append({"resource_type": rtype or "scope", "id": scope.get("project_id"), "reason": "cross_project_scope"})
    return rejected


def _resolve_single_scope(
    db: Session,
    project_id: int,
    scope: dict[str, Any],
    default_rtype: str,
    query_group: Callable[[Session, int, str, list[int]], tuple[list[dict[str, Any]], list[dict[str, Any]]]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], set[tuple[str, int]], dict[str, Any]]:
    """解析单个类型化 Scope 描述符，包含跨项目防护、目录展开、过滤与版本指纹校验。"""
    rtype = str(scope.get("resource_type") or default_rtype or "api_definition").strip()
    scope_pid = scope.get("project_id")
    if scope_pid is not None and str(scope_pid).isdigit() and int(scope_pid) != project_id:
        return [], _reject_cross_project_scope(scope, rtype), [], set(), {"resource_type": rtype, "rejected_cross_project": True, "matched": 0}

    recursive = bool(scope.get("recursive", True))
    explicit_ids = list(dict.fromkeys(parse_int_id_list(scope.get("ids")) + parse_int_id_list(scope.get("resource_ids"))))
    exclude_ids = set(parse_int_id_list(scope.get("exclude_ids")) + parse_int_id_list(scope.get("excluded_ids")))
    exclusions = {(rtype, ex_id) for ex_id in exclude_ids}

    folder_ids = list(dict.fromkeys(
        parse_int_id_list(scope.get("collection_id")) + parse_int_id_list(scope.get("collection_ids"))
        + parse_int_id_list(scope.get("folder_id")) + parse_int_id_list(scope.get("folder_ids"))
        + parse_int_id_list(scope.get("suite_id")) + parse_int_id_list(scope.get("suite_ids"))
    ))
    excl_folders = list(dict.fromkeys(
        parse_int_id_list(scope.get("exclude_collection_id")) + parse_int_id_list(scope.get("exclude_collection_ids"))
        + parse_int_id_list(scope.get("excluded_collection_ids")) + parse_int_id_list(scope.get("exclude_suite_ids"))
    ))

    expanded_ids: list[int] = []
    rejected: list[dict[str, Any]] = []
    if folder_ids:
        if rtype == "api_definition":
            expanded_ids, rej_cols = _expand_api_collections(db, project_id, folder_ids, recursive=recursive, exclude_collection_ids=excl_folders)
            rejected.extend(rej_cols)
        elif rtype == "test_case":
            expanded_ids, rej_suites = _expand_test_suites(db, project_id, folder_ids, recursive=recursive, exclude_suite_ids=excl_folders)
            rejected.extend(rej_suites)

    candidate_ids = [rid for rid in dict.fromkeys([*explicit_ids, *expanded_ids]) if rid not in exclude_ids]
    found, rej = query_group(db, project_id, rtype, candidate_ids) if candidate_ids else ([], [])
    rejected.extend(rej)

    flt = scope.get("filter") if isinstance(scope.get("filter"), dict) else (scope.get("filters") if isinstance(scope.get("filters"), dict) else {})
    filtered = [item for item in found if _matches_filter(item, flt)]
    stale = _collect_scope_stale_details(scope, rtype, filtered)
    scope_digest = compute_selection_digest(filtered)
    summary = {
        "resource_type": rtype, "recursive": recursive, "folder_ids": folder_ids,
        "excluded_count": len(exclude_ids), "matched": len(filtered), "selection_digest": scope_digest,
    }
    return filtered, rejected, stale, exclusions, summary


def _collect_scope_stale_details(scope: dict[str, Any], rtype: str, filtered: list[dict[str, Any]]) -> list[dict[str, Any]]:
    stale: list[dict[str, Any]] = []
    rev_map = scope.get("revisions") if isinstance(scope.get("revisions"), dict) else {}
    scalar_rev = scope.get("revision")
    for item in filtered:
        expected_rev = rev_map.get(str(item["id"]), rev_map.get(item["id"], scalar_rev))
        if expected_rev is not None and str(item.get("version")) != str(expected_rev):
            stale.append({"resource_type": rtype, "id": item["id"], "client_revision": expected_rev, "server_revision": item.get("version")})
    client_digest = scope.get("selection_digest") or scope.get("digest")
    scope_digest = compute_selection_digest(filtered)
    if client_digest and str(client_digest) != scope_digest:
        stale.append({"resource_type": rtype, "id": None, "reason": "selection_digest_mismatch", "client_revision": str(client_digest), "server_revision": scope_digest})
    return stale


def resolve_typed_scopes(
    db: Session,
    project_id: int,
    raw_hint: dict[str, Any],
    query_group: Callable[[Session, int, str, list[int]], tuple[list[dict[str, Any]], list[dict[str, Any]]]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], set[tuple[str, int]], list[dict[str, Any]]]:
    """解析全部结构化 Scope 描述符，返回 (匹配资产, 拒绝项, 陈旧项, 显式排除集合, 作用域摘要列表)。"""
    default_rtype = str(raw_hint.get("resource_type") or "api_definition")
    matched: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    stale: list[dict[str, Any]] = []
    global_exclusions: set[tuple[str, int]] = set()
    summaries: list[dict[str, Any]] = []
    for scope in _extract_scope_descriptors(raw_hint):
        f_items, f_rej, f_stale, f_excl, f_sum = _resolve_single_scope(db, project_id, scope, default_rtype, query_group)
        matched.extend(f_items)
        rejected.extend(f_rej)
        stale.extend(f_stale)
        global_exclusions.update(f_excl)
        summaries.append(f_sum)
    return matched, rejected, stale, global_exclusions, summaries


def compute_selection_digest(items: list[dict[str, Any]]) -> str:
    """基于已鉴权资产的 (resource_type, id, version) 计算确定性 SHA-256 选区指纹。"""
    canonical = sorted(
        (str(it.get("resource_type") or ""), int(it.get("id") or 0), str(it.get("version") or ""))
        for it in items
    )
    raw = json.dumps(canonical, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def build_compact_index_summary(
    *,
    all_matched: list[dict[str, Any]],
    kept_items: list[dict[str, Any]],
    rejected_count: int,
    stale_count: int,
    omitted_count: int,
    selection_digest: str,
) -> dict[str, Any]:
    """为大批量多资产选择构建紧凑索引摘要，避免上下文窗口爆炸同时保留精确计数。"""
    by_type: dict[str, int] = {}
    for item in all_matched:
        rt = str(item.get("resource_type") or "unknown")
        by_type[rt] = by_type.get(rt, 0) + 1
    compact_entries = [
        {
            "resource_type": it.get("resource_type"),
            "id": it.get("id"),
            "title": str(it.get("title") or "")[:120],
            **({"method": it["method"], "path": it["path"]} if it.get("resource_type") == "api_definition" else {}),
            "version": it.get("version"),
        }
        for it in kept_items[:60]
    ]
    return {
        "total_matched": len(all_matched),
        "included_count": len(kept_items),
        "omitted_count": omitted_count,
        "rejected_count": rejected_count,
        "stale_count": stale_count,
        "large_selection": len(all_matched) > LARGE_SELECTION_THRESHOLD,
        "by_resource_type": by_type,
        "selection_digest": selection_digest,
        "compact_entries": compact_entries,
    }
