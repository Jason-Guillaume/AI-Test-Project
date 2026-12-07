"""测试管理与业务场景公共领域辅助函数。"""
from __future__ import annotations

from difflib import SequenceMatcher
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.redaction import collect_potential_secrets, redact_sensitive_data, redact_sensitive_text, redact_url
from app.modules.api_testing.models import ApiDefinition
from app.modules.api_testing.service import (
    evaluate_assertions,
    extract_variables,
    render_template,
    send_controlled_http_request,
)
from app.modules.projects.models import Environment
from app.modules.test_management.models import BusinessScenario, TestCase


def resolve_env_context(
    db: Session,
    project_id: int,
    environment_id: int | None,
    extra_vars: dict[str, Any],
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """解析项目环境的基础地址、默认请求头和初始上下文变量。"""
    base_url = ""
    env_headers: dict[str, str] = {}
    variables: dict[str, Any] = {}
    if environment_id is not None:
        env = db.scalar(
            select(Environment).where(
                Environment.id == environment_id,
                Environment.project_id == project_id,
            )
        )
        if env is None:
            raise AppError(404, "ENVIRONMENT_NOT_FOUND", "项目环境不存在")
        base_url = env.base_url
        env_headers.update(env.headers or {})
        variables.update(env.variables or {})
    variables.update(extra_vars or {})
    return base_url, env_headers, variables


def execute_api_step(
    db: Session, *, project_id: int, api: ApiDefinition, base_url: str, env_headers: dict[str, str],
    context_vars: dict[str, Any], assertions: list[dict[str, Any]], extract_rules: list[dict[str, Any]],
    body_override: Any = None, headers_override: dict[str, Any] | None = None,
    params_override: dict[str, Any] | None = None, timeout_seconds: float = 15.0,
    is_idempotent: bool = True, max_retries: int = 0,
) -> tuple[bool, int, dict[str, Any], str]:
    """复用 api_testing 唯一受控 HTTP 执行内核执行单步接口调用，并对返回日志与错误做全链路脱敏。"""
    resolved_path = str(render_template(api.path, context_vars))
    resolved_url = (
        resolved_path
        if resolved_path.startswith(("http://", "https://"))
        else f"{base_url.rstrip('/')}/{resolved_path.lstrip('/')}"
    )
    headers = render_template({**env_headers, **(api.headers or {}), **(headers_override or {})}, context_vars)
    params = render_template({**(api.query_params or {}), **(params_override or {})}, context_vars)
    path_params, cookies, auth_config = getattr(api, "path_params", None) or {}, getattr(api, "cookies", None) or {}, getattr(api, "auth_config", None) or {}
    body = render_template(body_override if body_override is not None else api.body_content, context_vars)
    known_secrets = collect_potential_secrets(
        [resolved_url, headers, params, cookies, auth_config, body, context_vars], strict_header_mode=True
    )
    safe_url = redact_sensitive_text(redact_url(resolved_url), known_secrets=known_secrets)

    try:
        status_code, _, resp_text, resp_json, elapsed = send_controlled_http_request(
            db, project_id=project_id, method=api.method, url=resolved_url, headers=headers, params=params,
            body_type=api.body_type, body_content=body, timeout_seconds=timeout_seconds,
            is_idempotent=is_idempotent, max_retries=max_retries, path_params=path_params,
            cookies=cookies, auth_config=auth_config,
        )
    except AppError as exc:
        safe_err = redact_sensitive_text(exc.message, known_secrets=known_secrets)
        return False, 0, {"api_id": api.id, "method": api.method, "url": safe_url, "error": safe_err}, safe_err

    normalized_extract = [
        {"name": r.get("name"), "jsonpath": r.get("jsonpath") or r.get("path")}
        for r in (extract_rules or [])
        if isinstance(r, dict)
    ]
    extracted = extract_variables(resp_json, normalized_extract)
    context_vars.update(extracted)
    passed, assertion_details = evaluate_assertions(
        status_code=status_code, response_text=resp_text, response_json=resp_json,
        assertions=assertions or [{"type": "status_code", "expected": 200}],
    )
    safe_assertions = redact_sensitive_data(assertion_details, known_secrets=known_secrets)
    safe_extracted = redact_sensitive_data(extracted, known_secrets=known_secrets, strict_header_mode=True)
    log = {
        "api_id": api.id, "method": api.method, "url": safe_url, "status_code": status_code,
        "duration_ms": elapsed, "extracted": safe_extracted, "assertions": safe_assertions,
    }
    err_msg = "" if passed else "; ".join(
        f"{a['type']}({a['target']}): 期望 {a['expected']} 实际 {a['actual']}"
        for a in safe_assertions if not a["passed"]
    )
    return passed, elapsed, log, redact_sensitive_text(err_msg, known_secrets=known_secrets)


def _lookup_var(context_vars: dict[str, Any], key: str) -> tuple[bool, Any]:
    """支持点路径从上下文字典读取变量。"""
    if key in context_vars:
        return True, context_vars[key]
    current: Any = context_vars
    for part in key.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return False, None
    return True, current


def evaluate_condition(condition: dict[str, Any] | None, context_vars: dict[str, Any]) -> tuple[bool, str]:
    """求值结构化条件分支表达式（禁用 eval，仅支持白名单比较算子）。"""
    if not condition:
        return True, "无条件限制"
    var_name = str(condition.get("var") or condition.get("target") or "").strip()
    operator = str(condition.get("operator") or condition.get("op") or "eq").strip().lower()
    expected = render_template(condition.get("expected"), context_vars) if "expected" in condition else None
    exists, actual = _lookup_var(context_vars, var_name)

    if operator == "exists":
        matched = exists and actual is not None and actual != ""
    elif operator == "not_exists":
        matched = (not exists) or actual is None or actual == ""
    elif operator == "eq":
        matched = exists and (actual == expected or str(actual) == str(expected))
    elif operator == "ne":
        matched = (not exists) or (actual != expected and str(actual) != str(expected))
    elif operator in {"gt", "gte", "lt", "lte"}:
        if not exists or actual is None or expected is None:
            matched = False
        else:
            try:
                lhs, rhs = float(actual), float(expected)
                matched = {
                    "gt": lhs > rhs,
                    "gte": lhs >= rhs,
                    "lt": lhs < rhs,
                    "lte": lhs <= rhs,
                }[operator]
            except (TypeError, ValueError):
                matched = False
    elif operator == "contains":
        matched = exists and actual is not None and str(expected) in str(actual)
    elif operator == "in":
        matched = exists and isinstance(expected, (list, tuple, set)) and actual in expected
    else:
        raise AppError(400, "UNSUPPORTED_CONDITION_OPERATOR", f"不支持的条件算子：{operator}")

    return matched, f"{var_name} {operator} {expected!r} (实际={actual!r}) -> {matched}"


def build_case_snapshot(case: TestCase) -> dict[str, Any]:
    """构造完整的测试用例版本快照。"""
    return {
        "suite_id": case.suite_id,
        "requirement_id": case.requirement_id,
        "scope_id": case.scope_id,
        "test_point_id": case.test_point_id,
        "api_definition_id": case.api_definition_id,
        "scenario_id": case.scenario_id,
        "external_id": case.external_id,
        "title": case.title,
        "category": case.category,
        "case_type": case.case_type,
        "priority": case.priority,
        "review_status": case.review_status,
        "preconditions": case.preconditions,
        "steps": case.steps or [],
        "test_data": case.test_data or {},
        "expected_result": case.expected_result,
        "assertions": case.assertions or [],
        "tags": case.tags or [],
        "knowledge_refs": case.knowledge_refs or [],
        "is_idempotent": case.is_idempotent,
    }


def build_scenario_snapshot(sc: BusinessScenario) -> dict[str, Any]:
    """构造完整的业务场景版本快照。"""
    return {
        "name": sc.name,
        "description": sc.description,
        "preconditions": sc.preconditions,
        "input_params": sc.input_params or {},
        "setup_steps": sc.setup_steps or [],
        "steps": sc.steps or [],
        "teardown_steps": sc.teardown_steps or [],
        "assertions": sc.assertions or [],
        "tags": sc.tags or [],
        "stop_on_failure": sc.stop_on_failure,
        "version": sc.version,
    }


def text_similarity(a: str, b: str) -> float:
    """计算两段标题文本的归一化相似度（0.0 ~ 1.0）。"""
    na = "".join((a or "").strip().lower().split())
    nb = "".join((b or "").strip().lower().split())
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return round(SequenceMatcher(None, na, nb).ratio(), 4)
