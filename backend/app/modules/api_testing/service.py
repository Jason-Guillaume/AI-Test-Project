"""接口管理与唯一 API 自动化执行服务。

实现：
- 接口集合与接口定义（单一真相源）+ 哈希差异识别；
- curl 导入/导出、OpenAPI/Swagger YAML/JSON（safe_load）导入、Postman/Bruno 集合导入；
- 在线调试（走项目授权目标与 SSRF GuardedTransport，自动解析环境变量与集合变量）；
- 唯一 HTTP 执行、JSONPath 变量提取、状态码/JSONPath/字段/JSON Schema 断言与安全重试（非幂等不重试）。
"""
from __future__ import annotations

import hashlib
import json
import re
import shlex
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import httpx
import jsonschema
import yaml
from jsonpath_ng import parse as jsonpath_parse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.outbound_http import BlockedDestinationError, build_guarded_client
from app.core.pagination import PaginatedResponse
from app.modules.api_testing.models import ApiCollection, ApiDebugHistory, ApiDefinition
from app.modules.api_testing.schemas import (
    ApiCollectionCreate,
    ApiCollectionOut,
    ApiDebugHistoryOut,
    ApiDebugRequest,
    ApiDebugResponse,
    ApiDefinitionCreate,
    ApiDefinitionOut,
    ApiDefinitionUpdate,
    ApiImportRequest,
    ApiImportResult,
)
from app.modules.projects.models import AuthorizedTarget, Environment
from app.modules.system.service import record_audit

VAR_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}|\$\{\s*([a-zA-Z0-9_.-]+)\s*\}")


def render_template(value: Any, variables: dict[str, Any]) -> Any:
    """递归替换字符串/字典/列表中的 {{var}} 或 ${var} 变量占位符。"""
    if isinstance(value, str):
        def _repl(match: re.Match[str]) -> str:
            key = match.group(1) or match.group(2)
            return str(variables.get(key, match.group(0)))

        return VAR_PATTERN.sub(_repl, value)
    if isinstance(value, dict):
        return {k: render_template(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [render_template(v, variables) for v in value]
    return value


def compute_definition_hash(method: str, path: str, headers: dict, query: dict, body: Any) -> str:
    canonical = json.dumps(
        {"method": method.upper(), "path": path, "headers": headers, "query": query, "body": body},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def parse_curl_command(curl_str: str) -> dict[str, Any]:
    """解析标准 curl 命令为统一接口定义结构。"""
    tokens = shlex.split(curl_str.replace("\\\n", " "))
    method = "GET"
    url = ""
    headers: dict[str, str] = {}
    body_raw: str | None = None

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "curl":
            i += 1
            continue
        if tok in {"-X", "--request"} and i + 1 < len(tokens):
            method = tokens[i + 1].upper()
            i += 2
        elif tok in {"-H", "--header"} and i + 1 < len(tokens):
            if ":" in tokens[i + 1]:
                k, v = tokens[i + 1].split(":", 1)
                headers[k.strip()] = v.strip()
            i += 2
        elif tok in {"-d", "--data", "--data-raw", "--data-binary"} and i + 1 < len(tokens):
            body_raw = tokens[i + 1]
            if method == "GET":
                method = "POST"
            i += 2
        elif tok.startswith("http://") or tok.startswith("https://") or tok.startswith("/"):
            url = tok
            i += 1
        else:
            i += 1

    if not url:
        raise AppError(400, "INVALID_CURL", "无法从 curl 命令中解析目标 URL")
    parsed = urlparse(url)
    path = parsed.path or "/"
    body_type = "none"
    body_content: Any = None
    if body_raw is not None:
        try:
            body_content = json.loads(body_raw)
            body_type = "json"
        except json.JSONDecodeError:
            body_content = body_raw
            body_type = "raw"

    return {
        "name": f"{method} {path}",
        "method": method,
        "path": path,
        "headers": headers,
        "query_params": {},
        "body_type": body_type,
        "body_content": body_content,
    }


def export_to_curl(api: ApiDefinition, base_url: str = "") -> str:
    """将统一接口定义导出为标准 curl 命令。"""
    full_url = f"{base_url.rstrip('/')}/{api.path.lstrip('/')}" if base_url and not api.path.startswith("http") else api.path
    parts = [f"curl -X {api.method} '{full_url}'"]
    for k, v in (api.headers or {}).items():
        parts.append(f"-H '{k}: {v}'")
    if api.body_type == "json" and api.body_content is not None:
        parts.append(f"-H 'Content-Type: application/json' -d '{json.dumps(api.body_content, ensure_ascii=False)}'")
    elif api.body_type == "raw" and api.body_content:
        parts.append(f"-d '{api.body_content}'")
    return " \\\n  ".join(parts)


def evaluate_assertions(
    *,
    status_code: int,
    response_text: str,
    response_json: Any,
    assertions: list[dict[str, Any]],
) -> tuple[bool, list[dict[str, Any]]]:
    """执行统一断言（status_code / jsonpath / field_equals / contains / json_schema）。"""
    details: list[dict[str, Any]] = []
    all_passed = True
    for rule in assertions:
        rtype = rule.get("type", "")
        target = rule.get("target", "")
        expected = rule.get("expected")
        passed = False
        actual: Any = None
        msg = ""
        try:
            if rtype == "status_code":
                actual = status_code
                passed = int(status_code) == int(expected)
            elif rtype == "contains":
                actual = response_text[:200]
                passed = str(expected) in response_text
            elif rtype in {"jsonpath", "field_equals"}:
                expr = jsonpath_parse(target if target.startswith("$") else f"$.{target}")
                matches = [m.value for m in expr.find(response_json)]
                actual = matches[0] if len(matches) == 1 else matches
                passed = actual == expected if expected is not None else len(matches) > 0
            elif rtype == "json_schema":
                jsonschema.validate(instance=response_json, schema=expected)
                actual = "schema_valid"
                passed = True
            else:
                msg = f"不支持的断言类型: {rtype}"
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            passed = False

        if not passed:
            all_passed = False
        details.append({"type": rtype, "target": target, "expected": expected, "actual": actual, "passed": passed, "message": msg})
    return all_passed, details


def extract_variables(response_json: Any, extract_rules: list[dict[str, Any]]) -> dict[str, Any]:
    """基于 JSONPath 从响应提取变量到执行上下文。"""
    extracted: dict[str, Any] = {}
    if response_json is None:
        return extracted
    for rule in extract_rules:
        name = rule.get("name")
        jp = rule.get("jsonpath")
        if not name or not jp:
            continue
        try:
            expr = jsonpath_parse(jp if jp.startswith("$") else f"$.{jp}")
            matches = [m.value for m in expr.find(response_json)]
            if matches:
                extracted[name] = matches[0]
        except Exception:  # noqa: BLE001
            continue
    return extracted


def _is_url_authorized(db: Session, project_id: int, url: str) -> bool:
    """校验出站 URL 是否命中项目 authorized_targets（命中授权目标时允许访问本地/内网受控测试靶机）。"""
    parsed = urlparse(url)
    scheme = (parsed.scheme or "http").lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port or (443 if scheme == "https" else 80)
    match = db.scalar(
        select(AuthorizedTarget.id).where(
            AuthorizedTarget.project_id == project_id,
            AuthorizedTarget.scheme == scheme,
            AuthorizedTarget.host == host,
            AuthorizedTarget.port == port,
        )
    )
    return match is not None


def send_controlled_http_request(
    db: Session,
    *,
    project_id: int,
    method: str,
    url: str,
    headers: dict[str, str],
    params: dict[str, Any],
    body_type: str,
    body_content: Any,
    timeout_seconds: float = 15.0,
    is_idempotent: bool = True,
    max_retries: int = 0,
) -> tuple[int, dict[str, str], str, Any, int]:
    """平台唯一 HTTP 执行内核（集成授权目标校验、SSRF GuardedTransport 与幂等安全重试）。"""
    authorized = _is_url_authorized(db, project_id, url)
    # 幂等保护：非幂等方法（如 POST）或显式标记 is_idempotent=False 严禁自动重试
    safe_retries = max_retries if (is_idempotent and method.upper() in {"GET", "HEAD", "OPTIONS", "PUT", "DELETE"}) else 0

    req_kwargs: dict[str, Any] = {"headers": headers, "params": params}
    if body_type == "json" and body_content is not None:
        req_kwargs["json"] = body_content
    elif body_type == "form" and isinstance(body_content, dict):
        req_kwargs["data"] = body_content
    elif body_type == "raw" and body_content is not None:
        req_kwargs["content"] = str(body_content).encode("utf-8")

    last_exc: Exception | None = None
    for attempt in range(safe_retries + 1):
        start = time.perf_counter()
        try:
            # 命中项目显式授权目标时走直连（支持本机/内网受控靶机），否则强制走 GuardedTransport 防 SSRF
            client = (
                httpx.Client(timeout=timeout_seconds, follow_redirects=False, trust_env=False)
                if authorized
                else build_guarded_client(timeout=timeout_seconds)
            )
            with client:
                resp = client.request(method.upper(), url, **req_kwargs)
            elapsed = int((time.perf_counter() - start) * 1000)
            resp_json: Any = None
            try:
                resp_json = resp.json()
            except ValueError:
                pass
            return resp.status_code, dict(resp.headers), resp.text, resp_json, elapsed
        except BlockedDestinationError as exc:
            raise AppError(403, "SSRF_BLOCKED", str(exc)) from exc
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt >= safe_retries:
                raise AppError(502, "OUTBOUND_HTTP_ERROR", f"请求执行失败：{exc}") from exc
    raise AppError(502, "OUTBOUND_HTTP_ERROR", f"请求执行失败：{last_exc}")


class ApiTestingService:
    """接口目录、多格式导入、在线调试与历史管理服务。"""

    @staticmethod
    def list_collections(db: Session, auth: AuthContext, project_id: int) -> list[ApiCollectionOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(select(ApiCollection).where(ApiCollection.project_id == project_id).order_by(ApiCollection.id.asc())).all()
        return [ApiCollectionOut.model_validate(c) for c in rows]

    @staticmethod
    def create_collection(db: Session, auth: AuthContext, project_id: int, body: ApiCollectionCreate) -> ApiCollectionOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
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
    def list_definitions(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        page: int,
        page_size: int,
        collection_id: int | None = None,
        keyword: str | None = None,
    ) -> PaginatedResponse[ApiDefinitionOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(ApiDefinition).where(ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None))
        if collection_id is not None:
            stmt = stmt.where(ApiDefinition.collection_id == collection_id)
        if keyword:
            pattern = f"%{keyword.strip()}%"
            stmt = stmt.where(or_(ApiDefinition.name.ilike(pattern), ApiDefinition.path.ilike(pattern)))
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(stmt.order_by(ApiDefinition.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
        return PaginatedResponse(items=[ApiDefinitionOut.model_validate(a) for a in rows], total=total, page=page, page_size=page_size)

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
        digest = compute_definition_hash(body.method, body.path, body.headers, body.query_params, body.body_content)
        api = ApiDefinition(project_id=project_id, definition_hash=digest, **body.model_dump())
        db.add(api)
        db.flush()
        record_audit(
            db,
            action="api.create",
            resource_type="api_definition",
            resource_id=api.id,
            summary=f"新建接口：{api.method} {api.path}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(api)
        return ApiDefinitionOut.model_validate(api)

    @staticmethod
    def update_definition(db: Session, auth: AuthContext, project_id: int, api_id: int, body: ApiDefinitionUpdate) -> ApiDefinitionOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        api = db.scalar(
            select(ApiDefinition).where(ApiDefinition.id == api_id, ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None))
        )
        if api is None:
            raise AppError(404, "API_NOT_FOUND", "接口定义不存在")
        for k, v in body.model_dump(exclude_unset=True).items():
            setattr(api, k, v)
        new_hash = compute_definition_hash(api.method, api.path, api.headers, api.query_params, api.body_content)
        if new_hash != api.definition_hash:
            api.definition_hash = new_hash
            api.version += 1
        record_audit(
            db,
            action="api.update",
            resource_type="api_definition",
            resource_id=api.id,
            summary=f"更新接口：{api.method} {api.path} (v{api.version})",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(api)
        return ApiDefinitionOut.model_validate(api)

    @staticmethod
    def delete_definition(db: Session, auth: AuthContext, project_id: int, api_id: int) -> None:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        api = db.scalar(select(ApiDefinition).where(ApiDefinition.id == api_id, ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None)))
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
    def import_definitions(db: Session, auth: AuthContext, project_id: int, body: ApiImportRequest) -> ApiImportResult:
        """支持 OpenAPI/Swagger (YAML/JSON safe_load)、curl、Postman/Bruno 集合导入及差异识别。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        parsed_items: list[dict[str, Any]] = []

        if body.source_type == "curl":
            parsed_items.append(parse_curl_command(body.content))
        elif body.source_type == "openapi":
            spec = yaml.safe_load(body.content)
            if not isinstance(spec, dict) or "paths" not in spec:
                raise AppError(400, "INVALID_OPENAPI", "无效的 OpenAPI/Swagger 文档（缺少 paths）")
            for path, methods in (spec.get("paths") or {}).items():
                if not isinstance(methods, dict):
                    continue
                for method, op in methods.items():
                    if method.upper() not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}:
                        continue
                    op = op or {}
                    parsed_items.append(
                        {
                            "name": op.get("summary") or f"{method.upper()} {path}",
                            "method": method.upper(),
                            "path": path,
                            "description": op.get("description", ""),
                            "headers": {},
                            "query_params": {},
                            "body_type": "json" if op.get("requestBody") else "none",
                            "body_content": None,
                        }
                    )
        elif body.source_type in {"postman", "bruno"}:
            doc = json.loads(body.content)
            items = doc.get("item") or doc.get("items") or []
            for it in items:
                req = it.get("request") or {}
                raw_url = req.get("url")
                if isinstance(raw_url, dict):
                    raw_url = raw_url.get("raw", "/")
                parsed_url = urlparse(str(raw_url or "/"))
                method = str(req.get("method") or "GET").upper()
                parsed_items.append(
                    {
                        "name": it.get("name") or f"{method} {parsed_url.path or '/'}",
                        "method": method,
                        "path": parsed_url.path or "/",
                        "headers": {h["key"]: h.get("value", "") for h in req.get("header", []) if isinstance(h, dict) and h.get("key")},
                        "query_params": {},
                        "body_type": "json" if req.get("body") else "none",
                        "body_content": req.get("body"),
                    }
                )

        created = updated = unchanged = 0
        diffs: list[dict[str, Any]] = []
        for item in parsed_items:
            digest = compute_definition_hash(
                item["method"], item["path"], item.get("headers", {}), item.get("query_params", {}), item.get("body_content")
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
                        body_type=item.get("body_type", "none"),
                        body_content=item.get("body_content"),
                        definition_hash=digest,
                        source_type=body.source_type,
                    )
                )
                created += 1
                diffs.append({"action": "created", "method": item["method"], "path": item["path"]})
            elif existing.definition_hash != digest:
                existing.name = item["name"]
                existing.headers = item.get("headers", {})
                existing.query_params = item.get("query_params", {})
                existing.body_type = item.get("body_type", "none")
                existing.body_content = item.get("body_content")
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
            summary=f"导入接口（{body.source_type}）：新增 {created}，更新 {updated}，未变更 {unchanged}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        return ApiImportResult(created=created, updated=updated, unchanged=unchanged, diffs=diffs)

    @staticmethod
    def debug_api(db: Session, auth: AuthContext, project_id: int, api_id: int, body: ApiDebugRequest) -> ApiDebugResponse:
        require_project_role(db, auth, project_id, min_role="tester")
        api = db.scalar(select(ApiDefinition).where(ApiDefinition.id == api_id, ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None)))
        if api is None:
            raise AppError(404, "API_NOT_FOUND", "接口定义不存在")

        variables: dict[str, Any] = {}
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

        resolved_path = str(render_template(api.path, variables))
        resolved_url = (
            resolved_path
            if resolved_path.startswith(("http://", "https://"))
            else f"{base_url.rstrip('/')}/{resolved_path.lstrip('/')}"
        )
        merged_headers = render_template({**env_headers, **(api.headers or {}), **body.headers_override}, variables)
        merged_query = render_template({**(api.query_params or {}), **body.query_override}, variables)
        req_body = render_template(body.body_override if body.body_override is not None else api.body_content, variables)

        status_code: int | None = None
        resp_headers: dict[str, str] = {}
        resp_body = ""
        resp_json: Any = None
        duration_ms = 0
        error_message = ""
        try:
            status_code, resp_headers, resp_body, resp_json, duration_ms = send_controlled_http_request(
                db,
                project_id=project_id,
                method=api.method,
                url=resolved_url,
                headers=merged_headers,
                params=merged_query,
                body_type=api.body_type,
                body_content=req_body,
                timeout_seconds=body.timeout_seconds,
            )
        except AppError as exc:
            error_message = exc.message

        hist = ApiDebugHistory(
            project_id=project_id,
            api_id=api.id,
            environment_id=body.environment_id,
            method=api.method,
            resolved_url=resolved_url,
            request_snapshot={"headers": merged_headers, "query": merged_query, "body": req_body},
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
