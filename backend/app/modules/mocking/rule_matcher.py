"""运行期 Mock 规则匹配与动态响应渲染引擎（全平台唯一正式运行期 Mock 规则体系）。"""
from __future__ import annotations

import json
import re
from typing import Any

from jsonpath_ng import parse as jsonpath_parse

from app.modules.data_factory.service import generate_value

DYNAMIC_TOKEN_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}")


def match_path_pattern(pattern: str, actual_path: str) -> tuple[bool, dict[str, str]]:
    """支持精确路径、路径参数模板（/orders/{id}）与通配符（/api/*）匹配。"""
    norm_pat = "/" + pattern.lstrip("/")
    norm_actual = "/" + actual_path.lstrip("/")
    if norm_pat == norm_actual:
        return True, {}

    # 将 {param} 转为命名捕获组，将 * 转为通配符
    regex_parts: list[str] = ["^"]
    idx = 0
    while idx < len(norm_pat):
        ch = norm_pat[idx]
        if ch == "{":
            end = norm_pat.find("}", idx)
            if end != -1:
                param_name = norm_pat[idx + 1 : end].strip()
                if param_name.isidentifier():
                    regex_parts.append(f"(?P<{param_name}>[^/]+)")
                    idx = end + 1
                    continue
        if ch == "*":
            regex_parts.append(".*")
        else:
            regex_parts.append(re.escape(ch))
        idx += 1
    regex_parts.append("$")
    m = re.match("".join(regex_parts), norm_actual)
    if not m:
        return False, {}
    return True, {k: str(v) for k, v in m.groupdict().items()}


def _match_value(expected: Any, actual: str | None) -> bool:
    if actual is None:
        return False
    exp_str = str(expected)
    if exp_str.startswith("contains:"):
        return exp_str[9:] in actual
    if exp_str.startswith("regex:"):
        pattern = exp_str[6:]
        return bool(re.search(pattern, actual)) if len(pattern) <= 200 else False
    return actual == exp_str


def match_headers(expected_headers: dict[str, Any], actual_headers: dict[str, str]) -> bool:
    """大小写不敏感请求头匹配（支持精确值、contains:、regex:）。"""
    if not expected_headers:
        return True
    lower_actual = {k.lower(): v for k, v in actual_headers.items()}
    for k, expected_val in expected_headers.items():
        if k.startswith("_"):
            continue
        if not _match_value(expected_val, lower_actual.get(k.lower())):
            return False
    return True


def match_query(expected_query: dict[str, Any], actual_query: dict[str, str]) -> bool:
    """Query 参数匹配（支持精确值、contains:、regex:）。"""
    if not expected_query:
        return True
    for k, expected_val in expected_query.items():
        if not _match_value(expected_val, actual_query.get(k)):
            return False
    return True


def _is_subset(expected: Any, actual: Any) -> bool:
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        return all(k in actual and _is_subset(v, actual[k]) for k, v in expected.items())
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(expected) > len(actual):
            return False
        return all(_is_subset(e, a) for e, a in zip(expected, actual))
    return expected == actual


def match_body(expected_body: Any, raw_body: str) -> bool:
    """请求体匹配：支持 JSON 子集匹配、JSONPath 断言匹配（{"jsonpath": "$.a", "equals": 1}）与字符串包含匹配。"""
    if expected_body is None or expected_body == "" or expected_body == {}:
        return True
    if isinstance(expected_body, str):
        if expected_body.startswith("contains:"):
            return expected_body[9:] in raw_body
        return expected_body in raw_body

    try:
        parsed_body = json.loads(raw_body) if raw_body else None
    except json.JSONDecodeError:
        return False

    if isinstance(expected_body, dict) and "jsonpath" in expected_body and "equals" in expected_body:
        try:
            expr = jsonpath_parse(str(expected_body["jsonpath"]))
            matches = [m.value for m in expr.find(parsed_body)]
            return bool(matches) and matches[0] == expected_body["equals"]
        except Exception:  # noqa: BLE001
            return False

    return _is_subset(expected_body, parsed_body)


def render_dynamic_response(
    template: Any,
    *,
    path_params: dict[str, str],
    query: dict[str, str],
    headers: dict[str, str],
    body_json: Any,
) -> Any:
    """渲染动态响应体：支持 {{faker.*}} 与 {{request.path/query/header/body.*}} 引用。"""
    lower_headers = {k.lower(): v for k, v in headers.items()}

    def _resolve_token(token: str) -> Any:
        if token.startswith("faker."):
            return generate_value(token[6:].strip())
        if token.startswith("request.path."):
            return path_params.get(token[13:], "")
        if token.startswith("request.query."):
            return query.get(token[14:], "")
        if token.startswith("request.header."):
            return lower_headers.get(token[15:].lower(), "")
        if token.startswith("request.body.") and isinstance(body_json, dict):
            return body_json.get(token[13:], "")
        return None

    if isinstance(template, str):
        stripped = template.strip()
        full_match = DYNAMIC_TOKEN_PATTERN.fullmatch(stripped)
        if full_match:
            val = _resolve_token(full_match.group(1))
            return val if val is not None else template

        def _repl(m: re.Match[str]) -> str:
            val = _resolve_token(m.group(1))
            return str(val) if val is not None else m.group(0)

        return DYNAMIC_TOKEN_PATTERN.sub(_repl, template)
    if isinstance(template, dict):
        return {
            k: render_dynamic_response(v, path_params=path_params, query=query, headers=headers, body_json=body_json)
            for k, v in template.items()
        }
    if isinstance(template, list):
        return [
            render_dynamic_response(v, path_params=path_params, query=query, headers=headers, body_json=body_json)
            for v in template
        ]
    return template


def evaluate_rule_dry_run(
    *,
    rule_method: str,
    path_pattern: str,
    clean_headers: dict[str, str],
    expected_query: dict[str, Any],
    expected_body: Any,
    scenario_name: str | None,
    required_state: str | None,
    current_scenario_state: str | None,
    req_method: str,
    req_path: str,
    req_headers: dict[str, str],
    req_query: dict[str, str],
    req_body: Any,
) -> tuple[bool, dict[str, str], dict[str, Any]]:
    """对单条 Mock 规则执行无副作用干跑匹配，返回命中结论、路径参数与明细字典。"""
    norm_path = "/" + req_path.lstrip("/")
    raw_body = (
        json.dumps(req_body, ensure_ascii=False)
        if isinstance(req_body, (dict, list))
        else ("" if req_body is None else str(req_body))
    )

    method_ok = req_method.upper() == rule_method.upper()
    path_ok, path_params = match_path_pattern(path_pattern, norm_path)
    scenario_ok = True
    if scenario_name and required_state:
        scenario_ok = current_scenario_state == required_state
    headers_ok = match_headers(clean_headers, req_headers)
    query_ok = match_query(expected_query, req_query)
    body_ok = match_body(expected_body, raw_body)

    reasons: list[str] = []
    if not method_ok:
        reasons.append(f"HTTP 方法不匹配：期望 {rule_method.upper()}，实际 {req_method.upper()}")
    if not path_ok:
        reasons.append(f"路径不匹配：期望模式 {path_pattern}，实际 {norm_path}")
    if not scenario_ok:
        reasons.append(f"场景状态不匹配：期望 {required_state}，当前 {current_scenario_state}")
    if not headers_ok:
        reasons.append("请求头未满足规则匹配条件")
    if not query_ok:
        reasons.append("Query 参数未满足规则匹配条件")
    if not body_ok:
        reasons.append("请求体未满足规则匹配条件")

    matched = method_ok and path_ok and scenario_ok and headers_ok and query_ok and body_ok
    detail = {
        "method_matched": method_ok,
        "path_matched": path_ok,
        "path_params": path_params,
        "scenario_matched": scenario_ok,
        "current_scenario_state": current_scenario_state if scenario_name else None,
        "headers_matched": headers_ok,
        "query_matched": query_ok,
        "body_matched": body_ok,
        "failure_reasons": reasons,
    }
    return matched, path_params, detail


def apply_fault_injection(
    fault_cfg: dict[str, Any] | None,
    resp_status: int,
    resp_headers: dict[str, str],
    rendered: Any,
) -> tuple[int, dict[str, str], Any]:
    """按故障注入配置改写响应状态码、响应头或响应体。"""
    if not fault_cfg:
        return resp_status, resp_headers, rendered
    ftype = fault_cfg.get("type")
    if fault_cfg.get("status_code"):
        resp_status = int(fault_cfg["status_code"])
    if ftype == "malformed_json":
        resp_headers["Content-Type"] = "application/json"
        return resp_status, resp_headers, '{"broken": true,'
    if ftype == "empty_body":
        return resp_status, resp_headers, ""
    if ftype == "timeout_simulation":
        return int(fault_cfg.get("status_code") or 504), resp_headers, {"code": "MOCK_TIMEOUT", "message": "Mock 规则模拟上游超时"}
    return resp_status, resp_headers, rendered


def dry_run_rule_response(
    *,
    rule: Any,
    clean_headers: dict[str, str],
    expected_body: Any,
    fault_cfg: dict[str, Any] | None,
    current_scenario_state: str | None,
    req_method: str,
    req_path: str,
    req_headers: dict[str, str],
    req_query: dict[str, str],
    req_body: Any,
) -> dict[str, Any]:
    """执行无副作用 Mock 规则干跑试跑，返回渲染后的响应与匹配明细字典。"""
    matched, path_params, detail = evaluate_rule_dry_run(
        rule_method=rule.method,
        path_pattern=rule.path_pattern,
        clean_headers=clean_headers,
        expected_query=dict(rule.match_query or {}),
        expected_body=expected_body,
        scenario_name=rule.scenario_name,
        required_state=rule.required_state,
        current_scenario_state=current_scenario_state,
        req_method=req_method,
        req_path=req_path,
        req_headers=req_headers,
        req_query=req_query,
        req_body=req_body,
    )
    if not matched:
        return {"rule_id": rule.id, "matched": False, "match_detail": detail}

    body_json = req_body if isinstance(req_body, (dict, list)) else None
    if isinstance(req_body, str) and req_body.strip():
        try:
            body_json = json.loads(req_body)
        except json.JSONDecodeError:
            body_json = None
    rendered = render_dynamic_response(
        rule.response_body, path_params=path_params, query=req_query, headers=req_headers, body_json=body_json
    )
    resp_status, resp_headers, rendered = apply_fault_injection(
        fault_cfg, rule.response_status, dict(rule.response_headers or {}), rendered
    )
    total_delay = int(rule.delay_ms or 0) + int((fault_cfg or {}).get("extra_delay_ms") or 0)
    return {
        "rule_id": rule.id,
        "matched": True,
        "status": resp_status,
        "headers": resp_headers,
        "body": rendered,
        "delay_ms": total_delay,
        "match_detail": detail,
    }
