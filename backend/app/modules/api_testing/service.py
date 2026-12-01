"""接口资产管理与在线调试编排服务。

职责严格收敛为：
- 接口集合 CRUD 与层级分组；
- 接口定义 CRUD、标签、版本变更历史（AuditLog）与关联测试用例查询；
- 批量导入差异预览（dry-run）、重复接口识别与确认导入；
- 在线接口调试（委托给统一 HttpExecutionKernel + assertions + extract_variables）与调试历史。

底层解析、模板渲染、断言提取、HTTP 执行与契约测试已分别拆分至独立模块：
- parsers.py / template_renderer.py / assertions.py / http_executor.py / contract_runner.py
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.api_testing.assertions import evaluate_assertions, extract_variables
from app.modules.api_testing.http_executor import (
    HttpExecutionKernel,
    HttpExecutionRequest,
    send_controlled_http_request,
)
from app.modules.api_testing.models import ApiCollection, ApiDebugHistory, ApiDefinition
from app.modules.api_testing.parsers import (
    compute_definition_hash,
    export_to_curl,
    parse_curl_command,
    parse_import_source,
)
from app.modules.api_testing.schemas import (
    ApiCollectionCreate,
    ApiCollectionOut,
    ApiCollectionUpdate,
    ApiDebugHistoryOut,
    ApiDebugRequest,
    ApiDebugResponse,
    ApiDefinitionCreate,
    ApiDefinitionOut,
    ApiDefinitionUpdate,
    ApiHistoryOut,
    ApiImportDiffItem,
    ApiImportPreviewResult,
    ApiImportRequest,
    ApiImportResult,
    ApiLinkedTestCaseOut,
)
from app.modules.api_testing.template_renderer import render_template
from app.modules.projects.models import Environment
from app.modules.system.models import AuditLog
from app.modules.system.service import record_audit

# 向后兼容 re-export（供 test_management 等上游模块无感复用）
__all__ = [
    "ApiTestingService",
    "compute_definition_hash",
    "evaluate_assertions",
    "export_to_curl",
    "extract_variables",
    "parse_curl_command",
    "render_template",
    "send_controlled_http_request",
]


def _pack_auth_and_tags(auth_config: dict[str, Any] | None, tags: list[str] | None) -> dict[str, Any]:
    """在不新增未迁移物理列的前提下，于 auth_config JSONB 中托管规范化标签元数据。"""
    packed = {k: v for k, v in (auth_config or {}).items() if k != "_tags"}
    clean_tags = sorted({str(t).strip() for t in (tags or []) if str(t).strip()})
    if clean_tags:
        packed["_tags"] = clean_tags
    return packed


def _to_definition_out(api: ApiDefinition) -> ApiDefinitionOut:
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


def _diff_fields(existing: ApiDefinition, incoming: dict[str, Any]) -> list[str]:
    changed: list[str] = []
    for field in ("name", "headers", "query_params", "path_params", "cookies", "body_type", "body_content", "response_schema"):
        if getattr(existing, field) != incoming.get(field):
            changed.append(field)
    return changed


class ApiTestingService:
    """接口资产、集合分组、多格式导入预览/确认、在线调试与历史管理服务。"""

    # ── 接口集合管理 ──────────────────────────────────────────────────────────

    @staticmethod
    def list_collections(db: Session, auth: AuthContext, project_id: int) -> list[ApiCollectionOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(ApiCollection).where(ApiCollection.project_id == project_id).order_by(ApiCollection.id.asc())
        ).all()
        return [ApiCollectionOut.model_validate(c) for c in rows]

    @staticmethod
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

    @staticmethod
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

    @staticmethod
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

    # ── 接口定义 CRUD、标签、版本历史与关联用例 ───────────────────────────────

    @staticmethod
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
        outs = [_to_definition_out(a) for a in rows]
        if tag:
            target_tag = tag.strip()
            outs = [o for o in outs if target_tag in o.tags]
        total = len(outs)
        sliced = outs[(page - 1) * page_size : page * page_size]
        return PaginatedResponse(items=sliced, total=total, page=page, page_size=page_size)

    @staticmethod
    def get_definition(db: Session, auth: AuthContext, project_id: int, api_id: int) -> ApiDefinitionOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        api = db.scalar(
            select(ApiDefinition).where(
                ApiDefinition.id == api_id, ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None)
            )
        )
        if api is None:
            raise AppError(404, "API_NOT_FOUND", "接口定义不存在")
        return _to_definition_out(api)

    @staticmethod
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
        payload["auth_config"] = _pack_auth_and_tags(body.auth_config, body.tags)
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
        return _to_definition_out(api)

    @staticmethod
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
            api.auth_config = _pack_auth_and_tags(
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
        return _to_definition_out(api)

    @staticmethod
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

    @staticmethod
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

    @staticmethod
    def list_linked_test_cases(db: Session, auth: AuthContext, project_id: int, api_id: int) -> list[ApiLinkedTestCaseOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        api = db.scalar(select(ApiDefinition.id).where(ApiDefinition.id == api_id, ApiDefinition.project_id == project_id))
        if api is None:
            raise AppError(404, "API_NOT_FOUND", "接口定义不存在")
        from app.modules.test_management.models import TestCase

        rows = db.scalars(
            select(TestCase)
            .where(
                TestCase.project_id == project_id,
                TestCase.api_definition_id == api_id,
                TestCase.deleted_at.is_(None),
            )
            .order_by(TestCase.id.desc())
        ).all()
        return [
            ApiLinkedTestCaseOut(
                id=c.id,
                suite_id=c.suite_id,
                title=c.title,
                case_type=c.case_type,
                priority=c.priority,
                review_status=c.review_status,
            )
            for c in rows
        ]

    # ── 批量导入差异预览与确认 ────────────────────────────────────────────────

    @staticmethod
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

            digest = compute_definition_hash(
                item["method"],
                item["path"],
                item.get("headers"),
                item.get("query_params"),
                item.get("body_content"),
                item.get("path_params"),
                item.get("auth_config"),
            )
            existing = db.scalar(
                select(ApiDefinition).where(
                    ApiDefinition.project_id == project_id,
                    ApiDefinition.method == item["method"],
                    ApiDefinition.path == item["path"],
                    ApiDefinition.deleted_at.is_(None),
                )
            )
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
                        changed_fields=_diff_fields(existing, item),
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

    @staticmethod
    def import_definitions(db: Session, auth: AuthContext, project_id: int, body: ApiImportRequest) -> ApiImportResult:
        """支持 OpenAPI/Swagger、curl、Postman、Bruno 集合确认导入及差异识别。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        parsed_items = parse_import_source(body.source_type, body.content)

        created = updated = unchanged = skipped = 0
        diffs: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str]] = set()

        for item in parsed_items:
            key = (item["method"], item["path"])
            if key in seen_keys:
                skipped += 1
                diffs.append({"action": "skipped", "reason": "duplicate_in_batch", "method": item["method"], "path": item["path"]})
                continue
            seen_keys.add(key)

            digest = compute_definition_hash(
                item["method"],
                item["path"],
                item.get("headers"),
                item.get("query_params"),
                item.get("body_content"),
                item.get("path_params"),
                item.get("auth_config"),
            )
            existing = db.scalar(
                select(ApiDefinition).where(
                    ApiDefinition.project_id == project_id,
                    ApiDefinition.method == item["method"],
                    ApiDefinition.path == item["path"],
                    ApiDefinition.deleted_at.is_(None),
                )
            )
            packed_auth = _pack_auth_and_tags(item.get("auth_config"), item.get("tags"))
            if existing is None:
                api = ApiDefinition(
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
                db.add(api)
                created += 1
                diffs.append({"action": "created", "method": item["method"], "path": item["path"]})
            elif existing.definition_hash != digest:
                if body.conflict_strategy == "skip":
                    skipped += 1
                    diffs.append({"action": "skipped", "reason": "conflict_skip", "method": item["method"], "path": item["path"]})
                    continue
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
                updated += 1
                diffs.append({"action": "updated", "method": item["method"], "path": item["path"], "version": existing.version})
            else:
                unchanged += 1

        record_audit(
            db,
            action="api.import",
            resource_type="api_definition",
            resource_id=project_id,
            summary=f"导入接口（{body.source_type}）：新增 {created}，更新 {updated}，未变更 {unchanged}，跳过 {skipped}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        return ApiImportResult(created=created, updated=updated, unchanged=unchanged, skipped=skipped, diffs=diffs)

    # ── 在线接口调试与调试历史 ────────────────────────────────────────────────

    @staticmethod
    def debug_api(db: Session, auth: AuthContext, project_id: int, api_id: int, body: ApiDebugRequest) -> ApiDebugResponse:
        require_project_role(db, auth, project_id, min_role="tester")
        api = db.scalar(
            select(ApiDefinition).where(
                ApiDefinition.id == api_id, ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None)
            )
        )
        if api is None:
            raise AppError(404, "API_NOT_FOUND", "接口定义不存在")

        # 变量优先级：全局变量 < 环境变量 < 集合变量 < 本次调试覆盖变量
        variables: dict[str, Any] = dict(body.global_variables or {})
        base_url = body.base_url_override or ""
        env_headers: dict[str, str] = {}
        if body.environment_id:
            env = db.scalar(select(Environment).where(Environment.id == body.environment_id, Environment.project_id == project_id))
            if env:
                base_url = base_url or env.base_url
                variables.update(env.variables or {})
                env_headers.update(env.headers or {})
        if api.collection_id:
            col = db.get(ApiCollection, api.collection_id)
            if col:
                variables.update(col.variables or {})
        variables.update(body.variables)

        raw_url = (
            api.path
            if api.path.startswith(("http://", "https://"))
            else f"{base_url.rstrip('/')}/{api.path.lstrip('/')}"
        )
        merged_headers = {**env_headers, **(api.headers or {}), **body.headers_override}
        merged_query = {**(api.query_params or {}), **body.query_override}
        merged_path_params = {**(api.path_params or {}), **body.path_params_override}
        merged_cookies = {**(api.cookies or {}), **body.cookies_override}
        clean_auth = {k: v for k, v in (api.auth_config or {}).items() if k != "_tags"}
        body_type = body.body_type_override or api.body_type
        req_body = body.body_override if body.body_override is not None else api.body_content

        status_code: int | None = None
        resp_headers: dict[str, str] = {}
        resp_body = ""
        resp_json: Any = None
        duration_ms = 0
        attempts = 1
        resolved_url = raw_url
        request_snapshot: dict[str, Any] = {}
        execution_logs: list[dict[str, Any]] = []
        error_code = ""
        error_message = ""
        assertions_passed: bool | None = None
        assertion_results: list[dict[str, Any]] = []
        extracted: dict[str, Any] = {}

        try:
            exec_res = HttpExecutionKernel.execute(
                db,
                HttpExecutionRequest(
                    project_id=project_id,
                    method=api.method,
                    url=raw_url,
                    headers=merged_headers,
                    query_params=merged_query,
                    path_params=merged_path_params,
                    cookies=merged_cookies,
                    auth_config=clean_auth,
                    body_type=body_type,
                    body_content=req_body,
                    files=[f.model_dump() for f in body.files],
                    variables=variables,
                    timeout_seconds=body.timeout_seconds,
                    is_idempotent=body.is_idempotent,
                    max_retries=body.max_retries,
                ),
            )
            status_code = exec_res.status_code
            resp_headers = exec_res.headers
            resp_body = exec_res.text
            resp_json = exec_res.json_body
            duration_ms = exec_res.duration_ms
            attempts = exec_res.attempts
            resolved_url = exec_res.resolved_url
            request_snapshot = exec_res.request_snapshot
            execution_logs = exec_res.execution_logs

            if body.assertions:
                assertions_passed, assertion_results = evaluate_assertions(
                    status_code=status_code,
                    response_text=resp_body,
                    response_json=resp_json,
                    assertions=[a.model_dump() for a in body.assertions],
                    response_headers=resp_headers,
                    duration_ms=duration_ms,
                )
            if body.extract_rules:
                extracted = extract_variables(
                    resp_json,
                    [r.model_dump() for r in body.extract_rules],
                    response_headers=resp_headers,
                    status_code=status_code,
                    response_text=resp_body,
                )
        except AppError as exc:
            error_code = exc.code
            error_message = exc.message

        hist = ApiDebugHistory(
            project_id=project_id,
            api_id=api.id,
            environment_id=body.environment_id,
            method=api.method,
            resolved_url=resolved_url[:1000],
            request_snapshot=request_snapshot,
            response_status=status_code,
            response_headers=resp_headers,
            response_body=resp_body[:20000],
            duration_ms=duration_ms,
            error_message=error_message,
            created_by=auth.user_id,
        )
        db.add(hist)
        db.commit()
        db.refresh(hist)
        return ApiDebugResponse(
            history_id=hist.id,
            method=api.method,
            resolved_url=resolved_url,
            response_status=status_code,
            response_headers=resp_headers,
            response_body=resp_body[:20000],
            response_json=resp_json,
            duration_ms=duration_ms,
            attempts=attempts,
            assertions_passed=assertions_passed,
            assertion_results=assertion_results,
            extracted_variables=extracted,
            execution_logs=execution_logs,
            error_code=error_code,
            error_message=error_message,
        )

    @staticmethod
    def list_debug_history(db: Session, auth: AuthContext, project_id: int, api_id: int | None = None) -> list[ApiDebugHistoryOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(ApiDebugHistory).where(ApiDebugHistory.project_id == project_id)
        if api_id is not None:
            stmt = stmt.where(ApiDebugHistory.api_id == api_id)
        rows = db.scalars(stmt.order_by(ApiDebugHistory.id.desc()).limit(50)).all()
        return [ApiDebugHistoryOut.model_validate(h) for h in rows]
