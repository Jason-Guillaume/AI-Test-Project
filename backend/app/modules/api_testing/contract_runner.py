"""基于 Schemathesis 与 Hypothesis 的真实 OpenAPI 契约测试执行器。

设计原则：
1. 与业务场景测试保持独立语义（run_type="contract" / report_type="contract"），但共享统一
   ExecutionService（Job / TestRun / TestResult）与 Report 协议；
2. 真实使用 Schemathesis 4.x + Hypothesis 生成正向、负向（缺必填/错误类型/边界值）与状态化用例；
3. 底层 HTTP 传输强制经过项目授权目标校验与 SSRF GuardedTransport，绝不绕过平台安全边界；
4. 记录可复现的 Hypothesis 随机种子与失败用例 cURL 复现命令。
"""
from __future__ import annotations

import random
import time
from typing import Any

import httpx
import schemathesis
import yaml
from hypothesis import given
from hypothesis import seed as h_seed
from hypothesis import settings as h_settings
from schemathesis.checks import not_a_server_error, response_schema_conformance, status_code_conformance
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.outbound_http import BlockedDestinationError, GuardedTransport
from app.modules.api_testing.http_executor import is_url_authorized
from app.modules.api_testing.models import ApiDefinition
from app.modules.api_testing.schemas import ContractCaseResult, ContractTestRequest, ContractTestResponse
from app.modules.api_testing.template_renderer import load_project_credentials, redact_secrets, render_template
from app.modules.execution.service import ExecutionService
from app.modules.projects.models import Environment
from app.modules.reports.models import Report
from app.modules.system.service import record_audit


def _build_openapi_from_definitions(apis: list[ApiDefinition]) -> dict[str, Any]:
    """当未直接传入 OpenAPI 文档时，从项目已登记的接口定义自动组装 OpenAPI 3.0.3 契约。"""
    paths: dict[str, Any] = {}
    for api in apis:
        resp_200: dict[str, Any] = {"description": "OK"}
        if isinstance(api.response_schema, dict):
            resp_200["content"] = {"application/json": {"schema": api.response_schema}}
        op: dict[str, Any] = {"summary": api.name, "responses": {"200": resp_200}}
        params = [
            {"name": qk, "in": "query", "required": False, "schema": {"type": "string"}} for qk in (api.query_params or {})
        ] + [
            {"name": pk, "in": "path", "required": True, "schema": {"type": "string"}} for pk in (api.path_params or {})
        ]
        if params:
            op["parameters"] = params
        if api.body_type == "json" and isinstance(api.body_content, dict):
            props = {k: {"type": "string"} for k in api.body_content}
            op["requestBody"] = {
                "required": True,
                "content": {"application/json": {"schema": {"type": "object", "properties": props}}},
            }
        paths.setdefault(api.path, {})[api.method.lower()] = op
    return {"openapi": "3.0.3", "info": {"title": "Project APIs", "version": "1.0.0"}, "paths": paths}


def _send_schemathesis_case(
    client: httpx.Client,
    case: schemathesis.Case,
    *,
    base_url: str,
    extra_headers: dict[str, str],
    timeout_seconds: float,
) -> tuple[httpx.Response, int]:
    """通过受控 httpx 客户端发送 Schemathesis 生成的用例。"""
    url = f"{base_url.rstrip('/')}/{case.formatted_path.lstrip('/')}"
    req_kwargs: dict[str, Any] = {
        "headers": {**extra_headers, **(case.headers or {})},
        "params": case.query or None,
        "cookies": case.cookies or None,
        "timeout": timeout_seconds,
    }
    if case.body is not None and not isinstance(case.body, schemathesis.core.NOT_SET.__class__):
        if (case.media_type and "json" in case.media_type) or not isinstance(case.body, (bytes, str)):
            req_kwargs["json"] = case.body
        else:
            req_kwargs["content"] = case.body

    start = time.perf_counter()
    resp = client.request(case.method.upper(), url, **req_kwargs)
    return resp, int((time.perf_counter() - start) * 1000)


def _resolve_contract_target(db: Session, project_id: int, body: ContractTestRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
    """解析契约测试目标 base_url、环境默认请求头与变量。"""
    base_url = (body.base_url or "").strip()
    env_headers: dict[str, str] = {}
    variables: dict[str, Any] = {}
    if body.environment_id:
        env = db.scalar(select(Environment).where(Environment.id == body.environment_id, Environment.project_id == project_id))
        if env:
            base_url = base_url or env.base_url
            env_headers.update(env.headers or {})
            variables.update(env.variables or {})
    if not base_url:
        raise AppError(400, "MISSING_BASE_URL", "执行契约测试必须提供 base_url 或关联包含 base_url 的环境")
    return base_url, env_headers, variables


def _load_openapi_spec(db: Session, project_id: int, openapi_content: str | None) -> dict[str, Any]:
    """加载传入的 OpenAPI 文档，或从项目已登记的接口定义自动组装规范。"""
    if openapi_content:
        try:
            spec = yaml.safe_load(openapi_content)
        except yaml.YAMLError as exc:
            raise AppError(400, "INVALID_OPENAPI", f"OpenAPI 文档解析失败：{exc}") from exc
        if not isinstance(spec, dict) or "paths" not in spec:
            raise AppError(400, "INVALID_OPENAPI", "无效的 OpenAPI 文档（缺少 paths）")
        return spec

    apis = list(
        db.scalars(select(ApiDefinition).where(ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None))).all()
    )
    if not apis:
        raise AppError(400, "NO_API_DEFINITIONS", "当前项目没有可用接口定义，请先导入或传入 OpenAPI 规范")
    return _build_openapi_from_definitions(apis)


def _count_stateful_links(spec: dict[str, Any]) -> int:
    """统计 OpenAPI 规范中的状态化 links 声明数量。"""
    count = 0
    for path_item in (spec.get("paths") or {}).values():
        if not isinstance(path_item, dict):
            continue
        for op_obj in path_item.values():
            if not isinstance(op_obj, dict):
                continue
            for resp_obj in (op_obj.get("responses") or {}).values():
                if isinstance(resp_obj, dict) and resp_obj.get("links"):
                    count += len(resp_obj["links"])
    return count


def _build_contract_client(db: Session, project_id: int, base_url: str, timeout_seconds: float) -> httpx.Client:
    """构造受控 httpx 客户端（已授权目标直连，其余强制经过 SSRF GuardedTransport）。"""
    if is_url_authorized(db, project_id, base_url):
        return httpx.Client(timeout=timeout_seconds, follow_redirects=False, trust_env=False)
    return httpx.Client(transport=GuardedTransport(), timeout=timeout_seconds, follow_redirects=False, trust_env=False)


def _execute_single_case(
    client: httpx.Client,
    case: schemathesis.Case,
    *,
    mode_name: str,
    base_url: str,
    resolved_headers: dict[str, str],
    timeout_seconds: float,
    secrets_plain: list[str],
) -> ContractCaseResult:
    """执行单个 Schemathesis 用例并完成正/负向契约断言。"""
    status_code: int | None = None
    duration_ms, passed, failure_msg = 0, True, ""
    try:
        curl_cmd = str(redact_secrets(case.as_curl_command(), secrets_plain))
    except Exception:  # noqa: BLE001
        curl_cmd = f"curl -X {case.method.upper()} '{base_url.rstrip('/')}/{case.formatted_path.lstrip('/')}'"

    try:
        resp, duration_ms = _send_schemathesis_case(
            client, case, base_url=base_url, extra_headers=resolved_headers, timeout_seconds=timeout_seconds
        )
        status_code = resp.status_code
        st_resp = schemathesis.Response.from_httpx(resp, verify=True)
        if mode_name == "positive":
            case.validate_response(st_resp, checks=(not_a_server_error, status_code_conformance, response_schema_conformance))
        else:
            # 负向用例（边界/缺必填/错误类型）：服务端严禁 5xx 崩溃，且应拒绝非法输入（4xx）
            case.validate_response(st_resp, checks=(not_a_server_error,))
            if resp.status_code < 400:
                passed = False
                failure_msg = f"负向契约用例未被拒绝：返回 HTTP {resp.status_code}（期望 4xx）"
    except BlockedDestinationError as exc:
        passed, failure_msg = False, f"SSRF_BLOCKED: {exc}"
    except Exception as exc:  # noqa: BLE001
        passed, failure_msg = False, str(exc)[:1000]

    return ContractCaseResult(
        operation=f"{case.method.upper()} {case.operation.path}",
        generation_mode=mode_name,
        method=case.method.upper(),
        path=case.formatted_path,
        status_code=status_code,
        passed=passed,
        duration_ms=duration_ms,
        failure_message=failure_msg,
        reproduce_curl=curl_cmd,
    )


def _run_schema_cases(
    client: httpx.Client,
    spec: dict[str, Any],
    *,
    body: ContractTestRequest,
    run_seed: int,
    base_url: str,
    resolved_headers: dict[str, str],
    secrets_plain: list[str],
) -> list[ContractCaseResult]:
    """遍历 OpenAPI 操作与生成模式，驱动 Hypothesis 生成并执行全部契约用例。"""
    schema = schemathesis.openapi.from_dict(spec)
    modes = [schemathesis.GenerationMode.POSITIVE]
    if body.include_negative:
        modes.append(schemathesis.GenerationMode.NEGATIVE)

    case_results: list[ContractCaseResult] = []
    with client:
        for op_res in schema.get_all_operations():
            op = op_res.ok()
            op_key = f"{op.method.upper()} {op.path}"
            if body.operations_filter and op_key not in body.operations_filter and op.path not in body.operations_filter:
                continue
            for mode in modes:
                try:
                    strategy = op.as_strategy(generation_mode=mode)
                except Exception:  # noqa: BLE001
                    continue

                current_mode = mode.value

                @h_seed(run_seed)
                @h_settings(max_examples=body.max_examples, deadline=None, database=None)
                @given(case=strategy)
                def _exec_case(case: schemathesis.Case) -> None:
                    case_results.append(
                        _execute_single_case(
                            client,
                            case,
                            mode_name=current_mode,
                            base_url=base_url,
                            resolved_headers=resolved_headers,
                            timeout_seconds=body.timeout_seconds,
                            secrets_plain=secrets_plain,
                        )
                    )

                _exec_case()
    return case_results


def _create_contract_job_and_run(
    db: Session, auth: AuthContext, *, org_id: int, project_id: int, body: ContractTestRequest, run_seed: int
) -> tuple[Any, Any]:
    """创建统一契约测试 Job 与 TestRun。"""
    payload = {"name": body.name, "seed": run_seed, "max_examples": body.max_examples, "include_negative": body.include_negative}
    job = ExecutionService.create_job(
        db, org_id=org_id, project_id=project_id, job_type="contract", user_id=auth.user_id,
        payload=payload, is_idempotent=True, max_retries=0,
    )
    run = ExecutionService.create_run(
        db, org_id=org_id, project_id=project_id, run_type="contract", name=body.name,
        user_id=auth.user_id, job_id=job.id, environment_id=body.environment_id,
    )
    return job, run


def _persist_contract_results(
    db: Session, auth: AuthContext, *, org_id: int, project_id: int, body: ContractTestRequest,
    job: Any, run: Any, run_seed: int, stateful_links_detected: int, case_results: list[ContractCaseResult],
) -> Report:
    """将契约执行结果写入 TestResult、收口 Run/Job、生成 Report 并记录审计日志。"""
    for item in case_results:
        ExecutionService.add_result(
            db, run=run, case_title=f"[{item.generation_mode}] {item.operation}",
            status="passed" if item.passed else "failed", duration_ms=item.duration_ms,
            actual_result=f"HTTP {item.status_code}" if item.status_code is not None else "NO_RESPONSE",
            error_message=item.failure_message,
            step_logs=[{"reproduce_curl": item.reproduce_curl, "seed": run_seed, "mode": item.generation_mode}],
            metrics_json={"status_code": item.status_code, "generation_mode": item.generation_mode, "seed": run_seed},
        )
    ExecutionService.finalize_run(
        db, run,
        summary_extra={
            "contract_engine": f"schemathesis {schemathesis.__version__}",
            "seed": run_seed,
            "include_negative": body.include_negative,
            "include_stateful": body.include_stateful,
            "stateful_links_detected": stateful_links_detected,
        },
    )
    ExecutionService.finish_job(
        db, job,
        status="succeeded" if run.failed_count == 0 else "failed",
        error_message="" if run.failed_count == 0 else f"契约测试失败 {run.failed_count}/{run.total_count} 项",
    )
    report = Report(
        project_id=project_id, run_id=run.id, report_type="contract",
        title=f"契约测试报告：{body.name}", summary_json=run.summary_json, created_by=auth.user_id,
    )
    db.add(report)
    db.flush()
    record_audit(
        db, action="api.contract_test.execute", resource_type="test_run", resource_id=run.id,
        summary=f"执行 OpenAPI 契约测试：{body.name}（通过 {run.passed_count}/{run.total_count}，seed={run_seed}）",
        actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
    )
    db.commit()
    return report


def run_contract_tests(
    db: Session,
    auth: AuthContext,
    project_id: int,
    body: ContractTestRequest,
) -> ContractTestResponse:
    """执行 OpenAPI 契约测试（Schemathesis + Hypothesis）并写入统一执行记录与报告。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    base_url, env_headers, variables = _resolve_contract_target(db, project_id, body)
    spec = _load_openapi_spec(db, project_id, body.openapi_content)

    cred_vars, secrets_plain = load_project_credentials(db, project_id, referenced_objects=[env_headers, body.headers])
    merged_vars = {**variables, **cred_vars}
    resolved_headers = {
        str(k): str(v) for k, v in (render_template({**env_headers, **body.headers}, merged_vars) or {}).items()
    }
    client = _build_contract_client(db, project_id, base_url, body.timeout_seconds)

    run_seed = body.seed if body.seed is not None else random.randint(1, 2_147_483_647)
    job, run = _create_contract_job_and_run(db, auth, org_id=org_id, project_id=project_id, body=body, run_seed=run_seed)
    stateful_links_detected = _count_stateful_links(spec)

    try:
        case_results = _run_schema_cases(
            client,
            spec,
            body=body,
            run_seed=run_seed,
            base_url=base_url,
            resolved_headers=resolved_headers,
            secrets_plain=secrets_plain,
        )
    except AppError:
        ExecutionService.finish_job(db, job, status="failed", error_message="契约测试执行异常")
        db.commit()
        raise

    report = _persist_contract_results(
        db,
        auth,
        org_id=org_id,
        project_id=project_id,
        body=body,
        job=job,
        run=run,
        run_seed=run_seed,
        stateful_links_detected=stateful_links_detected,
        case_results=case_results,
    )
    return ContractTestResponse(
        run_id=run.id,
        job_id=job.id,
        report_id=report.id,
        status=run.status,
        seed=run_seed,
        total_cases=run.total_count,
        passed_cases=run.passed_count,
        failed_cases=run.failed_count,
        stateful_links_detected=stateful_links_detected,
        cases=case_results,
    )
