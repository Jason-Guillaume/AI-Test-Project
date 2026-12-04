"""接口批量导入差异预览（含自动目录识别与指纹防漂移）、确认落库与集合 OpenAPI 导出服务。"""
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
from app.modules.api_testing.collection_resolver import (
    ApiCollectionResolver,
    export_definitions_openapi,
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
        "auto_create_collections": body.auto_create_collections,
        "conflict_strategy": body.conflict_strategy,
        "tags": sorted({t.strip() for t in body.tags if t.strip()}),
        "content_sha256": hashlib.sha256(body.content.encode("utf-8")).hexdigest(),
        "revisions": sorted(revisions),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _resolve_item_folder_segments(body: ApiImportRequest, item: dict[str, Any]) -> list[str]:
    if not body.auto_create_collections:
        return []
    raw_folder = item.get("folder_path")
    if isinstance(raw_folder, list):
        return [str(x) for x in raw_folder if str(x).strip()]
    return []


def _classify_existing_item(
    existing: ApiDefinition,
    item: dict[str, Any],
    digest: str,
    body: ApiImportRequest,
    col_path: str,
    resolved_existing_col_id: int | None,
    merged_tags: list[str],
) -> tuple[str, ApiImportDiffItem]:
    """判定已存在接口的预览动作（无变更 / 跳过 / 覆盖更新，支持 overwrite 自动归位目录）。"""
    folder_moved = (
        body.conflict_strategy == "overwrite"
        and bool(col_path)
        and (resolved_existing_col_id is None or existing.collection_id != resolved_existing_col_id)
    )
    if existing.definition_hash == digest and not folder_moved:
        return "unchanged", ApiImportDiffItem(
            action="unchanged",
            method=item["method"],
            path=item["path"],
            name=item["name"],
            collection_path=col_path,
            existing_api_id=existing.id,
            existing_version=existing.version,
            version=existing.version,
            tags=merged_tags,
        )
    changed = diff_definition_fields(existing, item)
    if folder_moved and "collection_id" not in changed:
        changed.append("collection_id")
    if body.conflict_strategy == "skip":
        return "skip", ApiImportDiffItem(
            action="skip",
            method=item["method"],
            path=item["path"],
            name=item["name"],
            collection_path=col_path,
            existing_api_id=existing.id,
            existing_version=existing.version,
            version=existing.version,
            changed_fields=changed,
            tags=merged_tags,
        )
    return "update", ApiImportDiffItem(
        action="update",
        method=item["method"],
        path=item["path"],
        name=item["name"],
        collection_path=col_path,
        existing_api_id=existing.id,
        existing_version=existing.version,
        version=existing.version + 1,
        changed_fields=changed,
        tags=merged_tags,
    )


def _inspect_import_items(
    db: Session, project_id: int, body: ApiImportRequest, parsed_items: list[dict[str, Any]]
) -> tuple[list[ApiImportDiffItem], dict[str, int], list[dict[str, Any]], str, list[str]]:
    seen_keys: set[tuple[str, str]] = set()
    diffs: list[ApiImportDiffItem] = []
    errors: list[dict[str, Any]] = []
    revisions: list[tuple[str, str, int | None, int | None, str]] = []
    counts = {"create": 0, "update": 0, "skip": 0, "unchanged": 0, "dup": 0, "error": 0}
    resolver = ApiCollectionResolver(db, project_id)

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
        folder_segs = _resolve_item_folder_segments(body, item)
        should_plan_folder = existing is None or body.conflict_strategy == "overwrite"
        if should_plan_folder:
            col_path, existing_col_id = resolver.preview_path(folder_segs, body.collection_id)
        else:
            col_path = " / ".join(folder_segs)
            existing_col_id = body.collection_id

        if existing is None:
            counts["create"] += 1
            diffs.append(
                ApiImportDiffItem(
                    action="create", method=method, path=path, name=item["name"], collection_path=col_path, tags=merged_tags
                )
            )
        else:
            bucket, diff_item = _classify_existing_item(existing, item, digest, body, col_path, existing_col_id, merged_tags)
            counts[bucket] += 1
            diffs.append(diff_item)

    fingerprint = _compute_preview_fingerprint(project_id, body, revisions)
    return diffs, counts, errors, fingerprint, resolver.planned_paths


def preview_import(db: Session, auth: AuthContext, project_id: int, body: ApiImportRequest) -> ApiImportPreviewResult:
    """批量导入差异预览与重复接口识别（只读不落库，返回防漂移指纹与预计新建目录）。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    parsed_items = _validate_import_bounds(db, project_id, body)
    diffs, counts, errors, fingerprint, collections_to_create = _inspect_import_items(db, project_id, body, parsed_items)
    return ApiImportPreviewResult(
        total_parsed=len(parsed_items),
        to_create=counts["create"],
        to_update=counts["update"],
        to_skip=counts["skip"],
        unchanged=counts["unchanged"],
        duplicates_in_batch=counts["dup"],
        error_count=counts["error"],
        preview_fingerprint=fingerprint,
        collections_to_create=collections_to_create,
        diffs=diffs,
        errors=errors,
    )


def _apply_import_item(
    db: Session,
    project_id: int,
    body: ApiImportRequest,
    item: dict[str, Any],
    resolver: ApiCollectionResolver,
) -> tuple[str, dict[str, Any] | None]:
    """处理单条导入记录的新增、覆盖更新、跳过或无变更逻辑，并自动归属解析出的目录。"""
    digest = _compute_item_digest(item)
    existing = _find_existing_definition(db, project_id, item["method"], item["path"])
    merged_tags = _merge_item_tags(item.get("tags"), body.tags)
    packed_auth = pack_auth_and_tags(item.get("auth_config"), merged_tags)
    folder_segs = _resolve_item_folder_segments(body, item)

    if existing is None:
        target_col_id = resolver.resolve_or_create(folder_segs, body.collection_id)
        db.add(
            ApiDefinition(
                project_id=project_id,
                collection_id=target_col_id,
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

    if body.conflict_strategy == "skip":
        if existing.definition_hash == digest:
            return "unchanged", None
        return "skipped", {"action": "skipped", "reason": "conflict_skip", "method": item["method"], "path": item["path"]}

    target_col_id = resolver.resolve_or_create(folder_segs, body.collection_id) if folder_segs else body.collection_id
    folder_changed = target_col_id is not None and existing.collection_id != target_col_id
    if existing.definition_hash == digest and not folder_changed:
        return "unchanged", None

    if target_col_id is not None:
        existing.collection_id = target_col_id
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
    """支持 OpenAPI/Swagger、curl、Postman、Bruno 集合确认导入，自动识别建目录并校验预览指纹。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    parsed_items = _validate_import_bounds(db, project_id, body)
    _, _, errors, current_fingerprint, _ = _inspect_import_items(db, project_id, body, parsed_items)
    if body.preview_fingerprint and body.preview_fingerprint != current_fingerprint:
        raise AppError(
            409,
            "IMPORT_PREVIEW_STALE",
            "导入预览已过期（目标接口或导入选项已发生变化），请重新预览后再确认导入",
        )

    resolver = ApiCollectionResolver(db, project_id)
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

        outcome, diff_entry = _apply_import_item(db, project_id, body, item, resolver)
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
            f"更新 {counts['updated']}，未变更 {counts['unchanged']}，跳过 {counts['skipped']}，"
            f"新建目录 {len(resolver.created_paths)}"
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
        collections_created=len(resolver.created_paths),
        created_collection_names=resolver.created_paths,
        diffs=diffs,
        errors=errors,
    )


__all__ = ["export_definitions_openapi", "import_definitions", "preview_import"]
