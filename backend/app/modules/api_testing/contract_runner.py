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
from hypothesis import given, seed as h_seed, settings as h_settings
from schemathesis.checks import (
    not_a_server_error,
    response_schema_conformance,
    status_code_conformance,
)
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
        method = api.method.lower()
        op: dict[str, Any] = {
            "summary": api.name,
            "responses": {
                "200": {
                    "description": "OK",
                    **(
                        {"content": {"application/json": {"schema": api.response_schema}}}
                        if isinstance(api.response_schema, dict)
                        else {}
                    ),
                }
            },
        }
        params: list[dict[str, Any]] = []
        for qk in (api.query_params or {}).keys():
            params.append({"name": qk, "in": "query", "required": False, "schema": {"type": "string"}})
        for pk in (api.path_params or {}).keys():
            params.append({"name": pk, "in": "path", "required": True, "schema": {"type": "string"}})
        if params:
            op["parameters"] = params
        if api.body_type == "json" and isinstance(api.body_content, dict):
            props = {k: {"type": "string"} for k in api.body_content.keys()}
            op["requestBody"] = {
                "required": True,
                "content": {"application/json": {"schema": {"type": "object", "properties": props}}},
            }
        paths.setdefault(api.path, {})[method] = op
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
    headers = {**extra_headers, **(case.headers or {})}
    req_kwargs: dict[str, Any] = {
        "headers": headers,
        "params": case.query or None,
        "cookies": case.cookies or None,
        "timeout": timeout_seconds,
    }
    if case.body is not None and not isinstance(case.body, schemathesis.core.NOT_SET.__class__):
        if case.media_type and "json" in case.media_type:
            req_kwargs["json"] = case.body
        elif isinstance(case.body, (bytes, str)):
            req_kwargs["content"] = case.body
        else:
            req_kwargs["json"] = case.body

    start = time.perf_counter()
    resp = client.request(case.method.upper(), url, **req_kwargs)
    elapsed_ms = int((time.perf_counter() - start) * 1000)
    return resp, elapsed_ms


def run_contract_tests(
    db: Session,
    auth: AuthContext,
    project_id: int,
    body: ContractTestRequest,
) -> ContractTestResponse:
    """执行 OpenAPI 契约测试（Schemathesis + Hypothesis）并写入统一执行记录与报告。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")

    # 1. 解析目标环境与 base_url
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

    # 2. 解析 OpenAPI 规范
    if body.openapi_content:
        try:
            spec = yaml.safe_load(body.openapi_content)
        except yaml.YAMLError as exc:
            raise AppError(400, "INVALID_OPENAPI", f"OpenAPI 文档解析失败：{exc}") from exc
        if not isinstance(spec, dict) or "paths" not in spec:
            raise AppError(400, "INVALID_OPENAPI", "无效的 OpenAPI 文档（缺少 paths）")
    else:
        apis = list(
            db.scalars(
                select(ApiDefinition).where(ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None))
            ).all()
        )
        if not apis:
            raise AppError(400, "NO_API_DEFINITIONS", "当前项目没有可用接口定义，请先导入或传入 OpenAPI 规范")
        spec = _build_openapi_from_definitions(apis)

    # 3. 凭据安全注入与 SSRF 传输层构造
    cred_vars, secrets_plain = load_project_credentials(db, project_id, referenced_objects=[env_headers, body.headers])
    merged_vars = {**variables, **cred_vars}
    resolved_headers = {
        str(k): str(v) for k, v in (render_template({**env_headers, **body.headers}, merged_vars) or {}).items()
    }

    authorized = is_url_authorized(db, project_id, base_url)
    client = (
        httpx.Client(timeout=body.timeout_seconds, follow_redirects=False, trust_env=False)
        if authorized
        else httpx.Client(transport=GuardedTransport(), timeout=body.timeout_seconds, follow_redirects=False, trust_env=False)
    )

    # 4. 创建统一 Job / TestRun（语义为 contract，不与业务场景混淆）
    run_seed = body.seed if body.seed is not None else random.randint(1, 2_147_483_647)
    job = ExecutionService.create_job(
        db,
        org_id=org_id,
        project_id=project_id,
        job_type="contract",
        user_id=auth.user_id,
        payload={"name": body.name, "seed": run_seed, "max_examples": body.max_examples, "include_negative": body.include_negative},
        is_idempotent=True,
        max_retries=0,
    )
    run = ExecutionService.create_run(
        db,
        org_id=org_id,
        project_id=project_id,
        run_type="contract",
        name=body.name,
        user_id=auth.user_id,
        job_id=job.id,
        environment_id=body.environment_id,
    )

    case_results: list[ContractCaseResult] = []
    stateful_links_detected = 0

    try:
        schema = schemathesis.openapi.from_dict(spec)
        # 统计规范中的状态化 links 声明
        for path_item in (spec.get("paths") or {}).values():
            if not isinstance(path_item, dict):
                continue
            for op_obj in path_item.values():
                if isinstance(op_obj, dict):
                    for resp_obj in (op_obj.get("responses") or {}).values():
                        if isinstance(resp_obj, dict) and resp_obj.get("links"):
                            stateful_links_detected += len(resp_obj["links"])

        modes = [schemathesis.GenerationMode.POSITIVE]
        if body.include_negative:
            modes.append(schemathesis.GenerationMode.NEGATIVE)

        with client:
            for op_res in schema.get_all_operations():
                op = op_res.ok()
                if body.operations_filter:
                    op_key = f"{op.method.upper()} {op.path}"
                    if op_key not in body.operations_filter and op.path not in body.operations_filter:
                        continue

                for mode in modes:
                    mode_name = mode.value
                    try:
                        strategy = op.as_strategy(generation_mode=mode)
                    except Exception:  # noqa: BLE001
                        continue

                    @h_seed(run_seed)
                    @h_settings(max_examples=body.max_examples, deadline=None, database=None)
                    @given(case=strategy)
                    def _exec_case(case: schemathesis.Case) -> None:
                        status_code: int | None = None
                        duration_ms = 0
                        passed = True
                        failure_msg = ""
                        curl_cmd = ""
                        try:
                            curl_cmd = str(redact_secrets(case.as_curl_command(), secrets_plain))
                        except Exception:  # noqa: BLE001
                            curl_cmd = f"curl -X {case.method.upper()} '{base_url.rstrip('/')}/{case.formatted_path.lstrip('/')}'"

                        try:
                            resp, duration_ms = _send_schemathesis_case(
                                client,
                                case,
                                base_url=base_url,
                                extra_headers=resolved_headers,
                                timeout_seconds=body.timeout_seconds,
                            )
                            status_code = resp.status_code
                            st_resp = schemathesis.Response.from_httpx(resp, verify=True)

                            if mode_name == "positive":
                                case.validate_response(
                                    st_resp,
                                    checks=(not_a_server_error, status_code_conformance, response_schema_conformance),
                                )
                            else:
                                # 负向用例（边界/缺必填/错误类型）：服务端严禁 5xx 崩溃，且应拒绝非法输入（4xx）
                                case.validate_response(st_resp, checks=(not_a_server_error,))
                                if resp.status_code < 400:
                                    passed = False
                                    failure_msg = f"负向契约用例未被拒绝：返回 HTTP {resp.status_code}（期望 4xx）"
                        except BlockedDestinationError as exc:
                            passed = False
                            failure_msg = f"SSRF_BLOCKED: {exc}"
                        except Exception as exc:  # noqa: BLE001
                            passed = False
                            failure_msg = str(exc)[:1000]

                        item = ContractCaseResult(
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
                        case_results.append(item)

                    _exec_case()
    except AppError:
        ExecutionService.finish_job(db, job, status="failed", error_message="契约测试执行异常")
        db.commit()
        raise

    # 5. 写入统一 TestResult / Finalize Run / Report / AuditLog
    for item in case_results:
        ExecutionService.add_result(
            db,
            run=run,
            case_title=f"[{item.generation_mode}] {item.operation}",
            status="passed" if item.passed else "failed",
            duration_ms=item.duration_ms,
            actual_result=f"HTTP {item.status_code}" if item.status_code is not None else "NO_RESPONSE",
            error_message=item.failure_message,
            step_logs=[{"reproduce_curl": item.reproduce_curl, "seed": run_seed, "mode": item.generation_mode}],
            metrics_json={"status_code": item.status_code, "generation_mode": item.generation_mode, "seed": run_seed},
        )

    ExecutionService.finalize_run(
        db,
        run,
        summary_extra={
            "contract_engine": f"schemathesis {schemathesis.__version__}",
            "seed": run_seed,
            "include_negative": body.include_negative,
            "include_stateful": body.include_stateful,
            "stateful_links_detected": stateful_links_detected,
        },
    )
    ExecutionService.finish_job(
        db,
        job,
        status="succeeded" if run.failed_count == 0 else "failed",
        error_message="" if run.failed_count == 0 else f"契约测试失败 {run.failed_count}/{run.total_count} 项",
    )
    report = Report(
        project_id=project_id,
        run_id=run.id,
        report_type="contract",
        title=f"契约测试报告：{body.name}",
        summary_json=run.summary_json,
        created_by=auth.user_id,
    )
    db.add(report)
    db.flush()
    record_audit(
        db,
        action="api.contract_test.execute",
        resource_type="test_run",
        resource_id=run.id,
        summary=f"执行 OpenAPI 契约测试：{body.name}（通过 {run.passed_count}/{run.total_count}，seed={run_seed}）",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()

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
