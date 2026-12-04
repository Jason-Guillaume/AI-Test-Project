"""接口批量导入差异预览（含指纹防漂移）、确认落库与集合 OpenAPI 导出服务。"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.api_testing.asset_service import (
    diff_definition_fields,
    pack_auth_and_tags,
)
from app.modules.api_testing.models import ApiCollection, ApiDefinition
from app.modules.api_testing.parsers import compute_definition_hash, parse_import_source
from app.modules.api_testing.schemas import (
    ApiImportDiffItem,
    ApiImportPreviewResult,
    ApiImportRequest,
    ApiImportResult,
)
from app.modules.system.service import record_audit

MAX_API_IMPORT_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_API_IMPORT_ITEMS = 1000


def _validate_import_bounds(db: Session, project_id: int, body: ApiImportRequest) -> list[dict[str, Any]]:
    raw_bytes = body.content.encode("utf-8")
    if len(raw_bytes) > MAX_API_IMPORT_BYTES:
        raise AppError(413, "IMPORT_PAYLOAD_TOO_LARGE", "导入内容超过 5MB 上限，请拆分后重试")
    if body.collection_id is not None:
        exists = db.scalar(
            select(ApiCollection.id).where(
                ApiCollection.id == body.collection_id,
                ApiCollection.project_id == project_id,
            )
        )
        if exists is None:
            raise AppError(404, "COLLECTION_NOT_FOUND", "目标接口目录不存在")
    parsed_items = parse_import_source(body.source_type, body.content)
    if len(parsed_items) > MAX_API_IMPORT_ITEMS:
        raise AppError(400, "IMPORT_ITEM_LIMIT_EXCEEDED", f"单次导入接口数量超过 {MAX_API_IMPORT_ITEMS} 条上限")
    return parsed_items


def _find_existing_definition(db: Session, project_id: int, method: str, path: str) -> ApiDefinition | None:
    return db.scalar(
        select(ApiDefinition).where(
            ApiDefinition.project_id == project_id,
            ApiDefinition.method == method,
            ApiDefinition.path == path,
            ApiDefinition.deleted_at.is_(None),
        )
    )


def _merge_item_tags(item_tags: list[str] | None, extra_tags: list[str]) -> list[str]:
    merged: list[str] = []
    for tag in [*(item_tags or []), *extra_tags]:
        cleaned = str(tag).strip()
        if cleaned and cleaned not in merged:
            merged.append(cleaned)
    return merged


def _compute_item_digest(item: dict[str, Any]) -> str:
    return compute_definition_hash(
        item["method"],
        item["path"],
        item.get("headers"),
        item.get("query_params"),
        item.get("body_content"),
        item.get("path_params"),
        item.get("auth_config"),
    )


def _compute_preview_fingerprint(
    project_id: int,
    body: ApiImportRequest,
    revisions: list[tuple[str, str, int | None, int | None, str]],
) -> str:
    payload = {
        "project_id": project_id,
        "source_type": body.source_type,
        "collection_id": body.collection_id,
        "conflict_strategy": body.conflict_strategy,
        "tags": sorted({t.strip() for t in body.tags if t.strip()}),
        "content_sha256": hashlib.sha256(body.content.encode("utf-8")).hexdigest(),
        "revisions": sorted(revisions),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _inspect_import_items(
    db: Session, project_id: int, body: ApiImportRequest, parsed_items: list[dict[str, Any]]
) -> tuple[list[ApiImportDiffItem], dict[str, int], list[dict[str, Any]], str]:
    seen_keys: set[tuple[str, str]] = set()
    diffs: list[ApiImportDiffItem] = []
    errors: list[dict[str, Any]] = []
    revisions: list[tuple[str, str, int | None, int | None, str]] = []
    counts = {"create": 0, "update": 0, "skip": 0, "unchanged": 0, "dup": 0, "error": 0}

    for idx, item in enumerate(parsed_items, start=1):
        method = str(item.get("method") or "").upper()
        path = str(item.get("path") or "").strip()
        if not method or not path:
            counts["error"] += 1
            msg = f"第 {idx} 条缺少合法的请求方法或路径"
            errors.append({"index": idx, "method": method, "path": path, "message": msg})
            diffs.append(ApiImportDiffItem(action="error", method=method or "?", path=path or "?", name=item.get("name", ""), error=msg))
            continue
        key = (method, path)
        if key in seen_keys:
            counts["dup"] += 1
            diffs.append(ApiImportDiffItem(action="duplicate_in_batch", method=method, path=path, name=item.get("name", "")))
            continue
        seen_keys.add(key)
        merged_tags = _merge_item_tags(item.get("tags"), body.tags)
        digest = _compute_item_digest(item)
        existing = _find_existing_definition(db, project_id, method, path)
        revisions.append(
            (method, path, existing.id if existing else None, existing.version if existing else None, existing.definition_hash if existing else "")
        )
        if existing is None:
            counts["create"] += 1
            diffs.append(ApiImportDiffItem(action="create", method=method, path=path, name=item["name"], tags=merged_tags))
        elif existing.definition_hash == digest:
            counts["unchanged"] += 1
            diffs.append(
                ApiImportDiffItem(
                    action="unchanged", method=method, path=path, name=item["name"],
                    existing_api_id=existing.id, existing_version=existing.version, version=existing.version, tags=merged_tags,
                )
            )
        elif body.conflict_strategy == "skip":
            counts["skip"] += 1
            diffs.append(
                ApiImportDiffItem(
                    action="skip", method=method, path=path, name=item["name"],
                    existing_api_id=existing.id, existing_version=existing.version, version=existing.version,
                    changed_fields=diff_definition_fields(existing, item), tags=merged_tags,
                )
            )
        else:
            counts["update"] += 1
            diffs.append(
                ApiImportDiffItem(
                    action="update", method=method, path=path, name=item["name"],
                    existing_api_id=existing.id, existing_version=existing.version, version=existing.version + 1,
                    changed_fields=diff_definition_fields(existing, item), tags=merged_tags,
                )
            )

    fingerprint = _compute_preview_fingerprint(project_id, body, revisions)
    return diffs, counts, errors, fingerprint


def preview_import(db: Session, auth: AuthContext, project_id: int, body: ApiImportRequest) -> ApiImportPreviewResult:
    """批量导入差异预览与重复接口识别（只读不落库，返回防漂移指纹）。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    parsed_items = _validate_import_bounds(db, project_id, body)
    diffs, counts, errors, fingerprint = _inspect_import_items(db, project_id, body, parsed_items)
    return ApiImportPreviewResult(
        total_parsed=len(parsed_items),
        to_create=counts["create"],
        to_update=counts["update"],
        to_skip=counts["skip"],
        unchanged=counts["unchanged"],
        duplicates_in_batch=counts["dup"],
        error_count=counts["error"],
        preview_fingerprint=fingerprint,
        diffs=diffs,
        errors=errors,
    )


def _apply_import_item(
    db: Session,
    project_id: int,
    body: ApiImportRequest,
    item: dict[str, Any],
) -> tuple[str, dict[str, Any] | None]:
    """处理单条导入记录的新增、覆盖更新、跳过或无变更逻辑。"""
    digest = _compute_item_digest(item)
    existing = _find_existing_definition(db, project_id, item["method"], item["path"])
    merged_tags = _merge_item_tags(item.get("tags"), body.tags)
    packed_auth = pack_auth_and_tags(item.get("auth_config"), merged_tags)

    if existing is None:
        db.add(
            ApiDefinition(
                project_id=project_id,
                collection_id=body.collection_id,
                name=item["name"],
                method=item["method"],
                path=item["path"],
                description=item.get("description", ""),
                headers=item.get("headers", {}),
                query_params=item.get("query_params", {}),
                path_params=item.get("path_params", {}),
                cookies=item.get("cookies", {}),
                auth_config=packed_auth,
                body_type=item.get("body_type", "none"),
                body_content=item.get("body_content"),
                response_schema=item.get("response_schema"),
                definition_hash=digest,
                source_type=body.source_type,
            )
        )
        return "created", {"action": "created", "method": item["method"], "path": item["path"]}

    if existing.definition_hash == digest:
        return "unchanged", None

    if body.conflict_strategy == "skip":
        return "skipped", {"action": "skipped", "reason": "conflict_skip", "method": item["method"], "path": item["path"]}

    if body.collection_id is not None:
        existing.collection_id = body.collection_id
    existing.name = item["name"]
    existing.description = item.get("description", existing.description)
    existing.headers = item.get("headers", {})
    existing.query_params = item.get("query_params", {})
    existing.path_params = item.get("path_params", {})
    existing.cookies = item.get("cookies", {})
    existing.auth_config = packed_auth
    existing.body_type = item.get("body_type", "none")
    existing.body_content = item.get("body_content")
    existing.response_schema = item.get("response_schema")
    existing.definition_hash = digest
    existing.version += 1
    return "updated", {"action": "updated", "method": item["method"], "path": item["path"], "version": existing.version}


def import_definitions(db: Session, auth: AuthContext, project_id: int, body: ApiImportRequest) -> ApiImportResult:
    """支持 OpenAPI/Swagger、curl、Postman、Bruno 集合确认导入，校验预览指纹与冲突策略。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    parsed_items = _validate_import_bounds(db, project_id, body)
    _, _, errors, current_fingerprint = _inspect_import_items(db, project_id, body, parsed_items)
    if body.preview_fingerprint and body.preview_fingerprint != current_fingerprint:
        raise AppError(
            409,
            "IMPORT_PREVIEW_STALE",
            "导入预览已过期（目标接口或导入选项已发生变化），请重新预览后再确认导入",
        )

    counts = {"created": 0, "updated": 0, "unchanged": 0, "skipped": 0, "failed": 0}
    diffs: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()

    for item in parsed_items:
        method = str(item.get("method") or "").upper()
        path = str(item.get("path") or "").strip()
        if not method or not path:
            counts["failed"] += 1
            continue
        key = (method, path)
        if key in seen_keys:
            counts["skipped"] += 1
            diffs.append({"action": "skipped", "reason": "duplicate_in_batch", "method": method, "path": path})
            continue
        seen_keys.add(key)

        outcome, diff_entry = _apply_import_item(db, project_id, body, item)
        counts[outcome] += 1
        if diff_entry is not None:
            diffs.append(diff_entry)

    record_audit(
        db,
        action="api.import",
        resource_type="api_definition",
        resource_id=project_id,
        summary=(
            f"导入接口（{body.source_type}/{body.conflict_strategy}）：新增 {counts['created']}，"
            f"更新 {counts['updated']}，未变更 {counts['unchanged']}，跳过 {counts['skipped']}"
        ),
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    return ApiImportResult(
        created=counts["created"],
        updated=counts["updated"],
        unchanged=counts["unchanged"],
        skipped=counts["skipped"],
        failed=counts["failed"],
        diffs=diffs,
        errors=errors,
    )


def export_definitions_openapi(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    collection_id: int | None = None,
    api_ids: list[int] | None = None,
) -> tuple[bytes, str, str]:
    """将项目/目录/选中接口导出为标准 OpenAPI 3.0.3 JSON 集合（不导出明文凭据）。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    stmt = select(ApiDefinition).where(ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None))
    if collection_id is not None:
        stmt = stmt.where(ApiDefinition.collection_id == collection_id)
    if api_ids:
        stmt = stmt.where(ApiDefinition.id.in_(api_ids))
    apis = list(db.scalars(stmt.order_by(ApiDefinition.id.asc())).all())

    paths: dict[str, dict[str, Any]] = {}
    for api in apis:
        tags = [str(t) for t in ((api.auth_config or {}).get("_tags") or [])]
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
        if api.body_type == "json" and api.body_content is not None:
            op["requestBody"] = {
                "content": {"application/json": {"example": api.body_content}},
            }
        paths.setdefault(api.path, {})[api.method.lower()] = op

    spec = {
        "openapi": "3.0.3",
        "info": {"title": f"Project {project_id} APIs", "version": "1.0.0"},
        "paths": paths,
    }
    raw = json.dumps(spec, ensure_ascii=False, indent=2).encode("utf-8")
    return raw, "application/json; charset=utf-8", f"project_{project_id}_apis_openapi.json"
