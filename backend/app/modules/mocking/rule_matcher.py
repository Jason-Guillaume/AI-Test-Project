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
