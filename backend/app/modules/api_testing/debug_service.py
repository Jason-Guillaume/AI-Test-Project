"""接口在线调试执行与调试历史服务。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.api_testing.assertions import evaluate_assertions, extract_variables
from app.modules.api_testing.http_executor import HttpExecutionKernel, HttpExecutionRequest
from app.modules.api_testing.models import ApiCollection, ApiDebugHistory, ApiDefinition
from app.modules.api_testing.schemas import ApiDebugHistoryOut, ApiDebugRequest, ApiDebugResponse
from app.modules.projects.models import Environment


def _build_debug_http_request(
    db: Session,
    project_id: int,
    api: ApiDefinition,
    body: ApiDebugRequest,
) -> HttpExecutionRequest:
    """合并全局/环境/集合/本次覆盖变量与请求参数，构造统一 HTTP 执行请求。"""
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
        chain: list[ApiCollection] = []
        seen_cids: set[int] = set()
        cur_cid: int | None = api.collection_id
        while cur_cid is not None and cur_cid not in seen_cids:
            seen_cids.add(cur_cid)
            col = db.get(ApiCollection, cur_cid)
            if col is None:
                break
            chain.append(col)
            cur_cid = col.parent_id
        for col in reversed(chain):
            variables.update(col.variables or {})
    variables.update(body.variables)

    raw_url = (
        api.path
        if api.path.startswith(("http://", "https://"))
        else f"{base_url.rstrip('/')}/{api.path.lstrip('/')}"
    )
    clean_auth = {k: v for k, v in (api.auth_config or {}).items() if k != "_tags"}
    return HttpExecutionRequest(
        project_id=project_id,
        method=api.method,
        url=raw_url,
        headers={**env_headers, **(api.headers or {}), **body.headers_override},
        query_params={**(api.query_params or {}), **body.query_override},
        path_params={**(api.path_params or {}), **body.path_params_override},
        cookies={**(api.cookies or {}), **body.cookies_override},
        auth_config=clean_auth,
        body_type=body.body_type_override or api.body_type,
        body_content=body.body_override if body.body_override is not None else api.body_content,
        files=[f.model_dump() for f in body.files],
        variables=variables,
        timeout_seconds=body.timeout_seconds,
        is_idempotent=body.is_idempotent,
        max_retries=body.max_retries,
    )


def _execute_debug_call(
    db: Session,
    http_req: HttpExecutionRequest,
    body: ApiDebugRequest,
) -> dict[str, Any]:
    """执行在线调试请求并完成响应断言与变量提取。"""
    outcome: dict[str, Any] = {
        "status_code": None,
        "resp_headers": {},
        "resp_body": "",
        "resp_json": None,
        "duration_ms": 0,
        "attempts": 1,
        "resolved_url": http_req.url,
        "request_snapshot": {},
        "execution_logs": [],
        "error_code": "",
        "error_message": "",
        "assertions_passed": None,
        "assertion_results": [],
        "extracted": {},
    }
    try:
        exec_res = HttpExecutionKernel.execute(db, http_req)
        outcome.update(
            {
                "status_code": exec_res.status_code,
                "resp_headers": exec_res.headers,
                "resp_body": exec_res.text,
                "resp_json": exec_res.json_body,
                "duration_ms": exec_res.duration_ms,
                "attempts": exec_res.attempts,
                "resolved_url": exec_res.resolved_url,
                "request_snapshot": exec_res.request_snapshot,
                "execution_logs": exec_res.execution_logs,
            }
        )
        if body.assertions:
            passed, results = evaluate_assertions(
                status_code=exec_res.status_code,
                response_text=exec_res.text,
                response_json=exec_res.json_body,
                assertions=[a.model_dump() for a in body.assertions],
                response_headers=exec_res.headers,
                duration_ms=exec_res.duration_ms,
            )
            outcome["assertions_passed"] = passed
            outcome["assertion_results"] = results
        if body.extract_rules:
            outcome["extracted"] = extract_variables(
                exec_res.json_body,
                [r.model_dump() for r in body.extract_rules],
                response_headers=exec_res.headers,
                status_code=exec_res.status_code,
                response_text=exec_res.text,
            )
    except AppError as exc:
        outcome["error_code"] = exc.code
        outcome["error_message"] = exc.message
    return outcome


def debug_api(db: Session, auth: AuthContext, project_id: int, api_id: int, body: ApiDebugRequest) -> ApiDebugResponse:
    """执行单接口在线调试并持久化调试历史记录。"""
    require_project_role(db, auth, project_id, min_role="tester")
    api = db.scalar(
        select(ApiDefinition).where(
            ApiDefinition.id == api_id, ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None)
        )
    )
    if api is None:
        raise AppError(404, "API_NOT_FOUND", "接口定义不存在")

    http_req = _build_debug_http_request(db, project_id, api, body)
    outcome = _execute_debug_call(db, http_req, body)

    hist = ApiDebugHistory(
        project_id=project_id,
        api_id=api.id,
        environment_id=body.environment_id,
        method=api.method,
        resolved_url=outcome["resolved_url"][:1000],
        request_snapshot=outcome["request_snapshot"],
        response_status=outcome["status_code"],
        response_headers=outcome["resp_headers"],
        response_body=outcome["resp_body"][:20000],
        duration_ms=outcome["duration_ms"],
        error_message=outcome["error_message"],
        created_by=auth.user_id,
    )
    db.add(hist)
    db.commit()
    db.refresh(hist)
    return ApiDebugResponse(
        history_id=hist.id,
        method=api.method,
        resolved_url=outcome["resolved_url"],
        response_status=outcome["status_code"],
        response_headers=outcome["resp_headers"],
        response_body=outcome["resp_body"][:20000],
        response_json=outcome["resp_json"],
        duration_ms=outcome["duration_ms"],
        attempts=outcome["attempts"],
        assertions_passed=outcome["assertions_passed"],
        assertion_results=outcome["assertion_results"],
        extracted_variables=outcome["extracted"],
        execution_logs=outcome["execution_logs"],
        error_code=outcome["error_code"],
        error_message=outcome["error_message"],
    )


def list_debug_history(db: Session, auth: AuthContext, project_id: int, api_id: int | None = None) -> list[ApiDebugHistoryOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    stmt = select(ApiDebugHistory).where(ApiDebugHistory.project_id == project_id)
    if api_id is not None:
        stmt = stmt.where(ApiDebugHistory.api_id == api_id)
    rows = db.scalars(stmt.order_by(ApiDebugHistory.id.desc()).limit(50)).all()
    return [ApiDebugHistoryOut.model_validate(h) for h in rows]
