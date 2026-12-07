"""接口导入目录路径提取与多级 ApiCollection 幂等建树解析器。"""
from __future__ import annotations

import json
import re
from collections import deque
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.modules.api_testing.models import ApiCollection, ApiDefinition

_GENERIC_PATH_PREFIXES = frozenset({"api", "apis", "rest", "open", "internal", "public", "service", "services"})
_VERSION_SEG_RE = re.compile(r"^v\d+(\.\d+)?$", re.IGNORECASE)
_MAX_SEGMENT_LEN = 120


def normalize_folder_segments(raw_segments: list[str]) -> list[str]:
    """清洗并展开可能包含斜杠的目录层级段，保证每段非空且不超过数据库长度上限。"""
    cleaned: list[str] = []
    for raw in raw_segments:
        for part in str(raw or "").replace("\\", "/").split("/"):
            seg = part.strip()
            if seg:
                cleaned.append(seg[:_MAX_SEGMENT_LEN])
    return cleaned


def extract_folder_path_from_openapi(op: dict[str, Any], path: str) -> list[str]:
    """按优先级提取 OpenAPI/Swagger 接口目录：x-apifox-folder > tags[0] > 路径业务模块前缀。"""
    apifox_folder = op.get("x-apifox-folder")
    if isinstance(apifox_folder, str) and apifox_folder.strip():
        segs = normalize_folder_segments([apifox_folder])
        if segs:
            return segs

    tags = [str(t).strip() for t in (op.get("tags") or []) if str(t).strip()]
    if tags:
        segs = normalize_folder_segments([tags[0]])
        if segs:
            return segs

    # 无 tags/x-apifox-folder 时，按路径首段有意义的业务模块自动归类（跳过 /api/v1 等通用前缀）
    parts = [p.strip() for p in str(path or "").split("/") if p.strip()]
    meaningful = [
        p
        for p in parts
        if p.lower() not in _GENERIC_PATH_PREFIXES
        and not _VERSION_SEG_RE.match(p)
        and not (p.startswith("{") and p.endswith("}"))
        and not p.startswith(":")
    ]
    if len(meaningful) >= 2:
        return [meaningful[0][:_MAX_SEGMENT_LEN]]
    if len(meaningful) == 1 and len(parts) >= 2:
        return [meaningful[0][:_MAX_SEGMENT_LEN]]
    return []


def build_collection_path_map(db: Session, project_id: int) -> dict[int, str]:
    """构建项目内 collection_id -> '父目录/子目录' 路径映射，用于 OpenAPI 导出还原目录层级。"""
    rows = list(db.scalars(select(ApiCollection).where(ApiCollection.project_id == project_id)).all())
    by_id = {c.id: c for c in rows}
    cache: dict[int, str] = {}

    def _resolve(cid: int, seen: set[int]) -> str:
        if cid in cache:
            return cache[cid]
        node = by_id.get(cid)
        if node is None or cid in seen:
            return ""
        seen.add(cid)
        parent_path = _resolve(node.parent_id, seen) if node.parent_id else ""
        full = f"{parent_path}/{node.name}" if parent_path else node.name
        cache[cid] = full
        return full

    for cid in by_id:
        _resolve(cid, set())
    return cache


class ApiCollectionResolver:
    """支持只读预览与幂等创建的多级接口目录解析器（批量导入全程无 N+1 查询）。"""

    def __init__(self, db: Session, project_id: int) -> None:
        self.db = db
        self.project_id = project_id
        rows = list(db.scalars(select(ApiCollection).where(ApiCollection.project_id == project_id)).all())
        self._by_id: dict[int, ApiCollection] = {c.id: c for c in rows}
        self._by_parent_name: dict[tuple[int | None, str], ApiCollection] = {
            (c.parent_id, c.name.strip().lower()): c for c in rows
        }
        self._planned_new: set[tuple[int | None, str]] = set()
        self.planned_paths: list[str] = []
        self.created_paths: list[str] = []

    def _parent_prefix(self, base_parent_id: int | None) -> list[str]:
        segs: list[str] = []
        cur = base_parent_id
        seen: set[int] = set()
        while cur is not None and cur not in seen:
            seen.add(cur)
            node = self._by_id.get(cur)
            if node is None:
                break
            segs.append(node.name)
            cur = node.parent_id
        segs.reverse()
        return segs

    def preview_path(self, folder_path: list[str], base_parent_id: int | None) -> tuple[str, int | None]:
        """只读预演目录解析：返回展示路径与已存在的目标目录 ID（若需新建则为 None），不写入数据库。"""
        segs = normalize_folder_segments(folder_path)
        prefix = self._parent_prefix(base_parent_id)
        if not segs:
            return " / ".join(prefix), base_parent_id

        cur_parent: int | None = base_parent_id
        existing_chain = True
        acc_names = list(prefix)
        virtual_parent_key: int | str | None = base_parent_id
        for seg in segs:
            acc_names.append(seg)
            if existing_chain:
                found = self._by_parent_name.get((cur_parent, seg.lower()))
                if found is not None:
                    cur_parent = found.id
                    virtual_parent_key = found.id
                    continue
                existing_chain = False
            plan_key = (None if isinstance(virtual_parent_key, str) else virtual_parent_key, "/".join(acc_names).lower())
            if plan_key not in self._planned_new:
                self._planned_new.add(plan_key)
                self.planned_paths.append(" / ".join(acc_names))
            virtual_parent_key = "/".join(acc_names)
        return " / ".join(acc_names), (cur_parent if existing_chain else None)

    def resolve_or_create(self, folder_path: list[str], base_parent_id: int | None) -> int | None:
        """幂等查找或逐级创建 ApiCollection 目录树，返回叶节点 collection_id。"""
        segs = normalize_folder_segments(folder_path)
        if not segs:
            return base_parent_id
        cur_parent = base_parent_id
        acc_names = self._parent_prefix(base_parent_id)
        for seg in segs:
            acc_names.append(seg)
            key = (cur_parent, seg.lower())
            found = self._by_parent_name.get(key)
            if found is None:
                found = ApiCollection(project_id=self.project_id, parent_id=cur_parent, name=seg, description="")
                self.db.add(found)
                self.db.flush()
                self._by_id[found.id] = found
                self._by_parent_name[key] = found
                self.created_paths.append(" / ".join(acc_names))
            cur_parent = found.id
        return cur_parent


def collect_descendant_collection_ids(db: Session, project_id: int, collection_id: int) -> list[int]:
    """单次查询目录父子关系并基于 BFS（含防环）收集当前目录及其全部子孙目录 ID。"""
    rows = db.execute(
        select(ApiCollection.id, ApiCollection.parent_id).where(ApiCollection.project_id == project_id)
    ).all()
    children_map: dict[int, list[int]] = {}
    for cid, pid in rows:
        if pid is not None:
            children_map.setdefault(pid, []).append(cid)

    result: list[int] = []
    visited: set[int] = {collection_id}
    queue: deque[int] = deque([collection_id])
    while queue:
        current = queue.popleft()
        result.append(current)
        for child_id in children_map.get(current, ()):
            if child_id not in visited:
                visited.add(child_id)
                queue.append(child_id)
    return result


def export_definitions_openapi(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    collection_id: int | None = None,
    uncategorized: bool = False,
    api_ids: list[int] | None = None,
) -> tuple[bytes, str, str]:
    """将项目/目录/未分类/选中接口导出为标准 OpenAPI 3.0.3 JSON 集合（保留目录结构且不导出明文凭据）。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    stmt = select(ApiDefinition).where(ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None))
    if uncategorized:
        stmt = stmt.where(ApiDefinition.collection_id.is_(None))
    elif collection_id is not None:
        descendant_ids = collect_descendant_collection_ids(db, project_id, collection_id)
        stmt = stmt.where(ApiDefinition.collection_id.in_(descendant_ids))
    if api_ids:
        stmt = stmt.where(ApiDefinition.id.in_(api_ids))
    apis = list(db.scalars(stmt.order_by(ApiDefinition.id.asc())).all())
    col_path_map = build_collection_path_map(db, project_id)

    paths: dict[str, dict[str, Any]] = {}
    for api in apis:
        tags = [str(t) for t in ((api.auth_config or {}).get("_tags") or [])]
        folder_str = col_path_map.get(api.collection_id, "") if api.collection_id else ""
        if folder_str and not tags:
            tags = [folder_str]
        params: list[dict[str, Any]] = [
            {"name": k, "in": "query", "required": False, "schema": {"type": "string"}, "example": v}
            for k, v in (api.query_params or {}).items()
        ]
        params.extend(
            {"name": k, "in": "header", "required": False, "schema": {"type": "string"}, "example": v}
            for k, v in (api.headers or {}).items()
            if k.lower() not in {"authorization", "cookie", "x-api-key"}
        )
        op: dict[str, Any] = {
            "summary": api.name,
            "description": api.description or "",
            "tags": tags,
            "parameters": params,
            "responses": {"200": {"description": "OK"}},
        }
        if folder_str:
            op["x-apifox-folder"] = folder_str
        if api.body_type == "json" and api.body_content is not None:
            op["requestBody"] = {"content": {"application/json": {"example": api.body_content}}}
        paths.setdefault(api.path, {})[api.method.lower()] = op

    spec = {"openapi": "3.0.3", "info": {"title": f"Project {project_id} APIs", "version": "1.0.0"}, "paths": paths}
    raw = json.dumps(spec, ensure_ascii=False, indent=2).encode("utf-8")
    return raw, "application/json; charset=utf-8", f"project_{project_id}_apis_openapi.json"
