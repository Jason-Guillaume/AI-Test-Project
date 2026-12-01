"""接口批量导入差异预览与确认落库服务。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.modules.api_testing.asset_service import diff_definition_fields, pack_auth_and_tags
from app.modules.api_testing.models import ApiDefinition
from app.modules.api_testing.parsers import compute_definition_hash, parse_import_source
from app.modules.api_testing.schemas import (
    ApiImportDiffItem,
    ApiImportPreviewResult,
    ApiImportRequest,
    ApiImportResult,
)
from app.modules.system.service import record_audit


def _find_existing_definition(db: Session, project_id: int, method: str, path: str) -> ApiDefinition | None:
    return db.scalar(
        select(ApiDefinition).where(
            ApiDefinition.project_id == project_id,
            ApiDefinition.method == method,
            ApiDefinition.path == path,
            ApiDefinition.deleted_at.is_(None),
        )
    )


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


def preview_import(db: Session, auth: AuthContext, project_id: int, body: ApiImportRequest) -> ApiImportPreviewResult:
    """批量导入差异预览与重复接口识别（只读，不落库）。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    parsed_items = parse_import_source(body.source_type, body.content)
    seen_keys: set[tuple[str, str]] = set()
    diffs: list[ApiImportDiffItem] = []
    to_create = to_update = unchanged = duplicates_in_batch = 0

    for item in parsed_items:
        key = (item["method"], item["path"])
        if key in seen_keys:
            duplicates_in_batch += 1
            diffs.append(
                ApiImportDiffItem(action="duplicate_in_batch", method=item["method"], path=item["path"], name=item["name"])
            )
            continue
        seen_keys.add(key)

        digest = _compute_item_digest(item)
        existing = _find_existing_definition(db, project_id, item["method"], item["path"])
        if existing is None:
            to_create += 1
            diffs.append(ApiImportDiffItem(action="create", method=item["method"], path=item["path"], name=item["name"]))
        elif existing.definition_hash != digest:
            to_update += 1
            diffs.append(
                ApiImportDiffItem(
                    action="update",
                    method=item["method"],
                    path=item["path"],
                    name=item["name"],
                    existing_api_id=existing.id,
                    version=existing.version + 1,
                    changed_fields=diff_definition_fields(existing, item),
                )
            )
        else:
            unchanged += 1
            diffs.append(
                ApiImportDiffItem(
                    action="unchanged",
                    method=item["method"],
                    path=item["path"],
                    name=item["name"],
                    existing_api_id=existing.id,
                    version=existing.version,
                )
            )

    return ApiImportPreviewResult(
        total_parsed=len(parsed_items),
        to_create=to_create,
        to_update=to_update,
        unchanged=unchanged,
        duplicates_in_batch=duplicates_in_batch,
        diffs=diffs,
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
    packed_auth = pack_auth_and_tags(item.get("auth_config"), item.get("tags"))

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

    existing.name = item["name"]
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
    """支持 OpenAPI/Swagger、curl、Postman、Bruno 集合确认导入及差异识别。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    parsed_items = parse_import_source(body.source_type, body.content)

    counts = {"created": 0, "updated": 0, "unchanged": 0, "skipped": 0}
    diffs: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()

    for item in parsed_items:
        key = (item["method"], item["path"])
        if key in seen_keys:
            counts["skipped"] += 1
            diffs.append({"action": "skipped", "reason": "duplicate_in_batch", "method": item["method"], "path": item["path"]})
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
            f"导入接口（{body.source_type}）：新增 {counts['created']}，"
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
        diffs=diffs,
    )
