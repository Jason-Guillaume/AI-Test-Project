"""统一接口断言与响应变量提取引擎（基于 jsonschema 与 jsonpath-ng）。"""
from __future__ import annotations

import re
from typing import Any

import jsonschema
from jsonpath_ng import parse as jsonpath_parse


def evaluate_assertions(
    *,
    status_code: int,
    response_text: str,
    response_json: Any,
    assertions: list[dict[str, Any]],
    response_headers: dict[str, str] | None = None,
    duration_ms: int | None = None,
) -> tuple[bool, list[dict[str, Any]]]:
    """执行统一断言（状态码、JSONPath、字段相等、包含、JSON Schema、响应头、响应耗时）。"""
    details: list[dict[str, Any]] = []
    all_passed = True
    lower_headers = {k.lower(): v for k, v in (response_headers or {}).items()}

    for rule in assertions:
        rtype = str(rule.get("type", "")).strip()
        target = str(rule.get("target", "")).strip()
        expected = rule.get("expected")
        passed = False
        actual: Any = None
        msg = ""
        try:
            if rtype == "status_code":
                actual = status_code
                if isinstance(expected, list):
                    passed = int(status_code) in [int(x) for x in expected]
                else:
                    passed = int(status_code) == int(expected)
            elif rtype == "contains":
                actual = response_text[:200]
                passed = str(expected) in response_text
            elif rtype in {"jsonpath", "field_equals"}:
                if response_json is None:
                    msg = "响应体不是有效 JSON"
                else:
                    expr = jsonpath_parse(target if target.startswith("$") else f"$.{target}")
                    matches = [m.value for m in expr.find(response_json)]
                    actual = matches[0] if len(matches) == 1 else matches
                    passed = actual == expected if expected is not None else len(matches) > 0
            elif rtype == "json_schema":
                if response_json is None:
                    msg = "响应体不是有效 JSON，无法进行 JSON Schema 校验"
                else:
                    jsonschema.validate(instance=response_json, schema=expected)
                    actual = "schema_valid"
                    passed = True
            elif rtype == "header_equals":
                actual = lower_headers.get(target.lower())
                passed = actual == str(expected)
            elif rtype == "header_contains":
                actual = lower_headers.get(target.lower(), "")
                passed = str(expected) in str(actual)
            elif rtype == "response_time_ms":
                actual = duration_ms if duration_ms is not None else 0
                passed = int(actual) <= int(expected)
            else:
                msg = f"不支持的断言类型: {rtype}"
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            passed = False

        if not passed:
            all_passed = False
        details.append(
            {
                "type": rtype,
                "target": target,
                "expected": expected,
                "actual": actual,
                "passed": passed,
                "message": msg,
            }
        )
    return all_passed, details


def extract_variables(
    response_json: Any,
    extract_rules: list[dict[str, Any]],
    *,
    response_headers: dict[str, str] | None = None,
    status_code: int | None = None,
    response_text: str = "",
) -> dict[str, Any]:
    """从响应 JSON / Header / 状态码 / 正则提取变量到执行上下文。"""
    extracted: dict[str, Any] = {}
    lower_headers = {k.lower(): v for k, v in (response_headers or {}).items()}

    for rule in extract_rules:
        name = rule.get("name")
        if not name:
            continue
        source = str(rule.get("source") or "jsonpath").lower()
        try:
            if source == "header":
                hdr_name = str(rule.get("header") or rule.get("jsonpath") or "").lower()
                if hdr_name in lower_headers:
                    extracted[name] = lower_headers[hdr_name]
            elif source == "status_code":
                if status_code is not None:
                    extracted[name] = status_code
            elif source == "regex":
                pattern = str(rule.get("regex") or rule.get("jsonpath") or "")
                if pattern and len(pattern) <= 200:
                    m = re.search(pattern, response_text[:50000])
                    if m:
                        extracted[name] = m.group(1) if m.groups() else m.group(0)
            else:
                jp = rule.get("jsonpath")
                if response_json is None or not jp:
                    continue
                expr = jsonpath_parse(jp if str(jp).startswith("$") else f"$.{jp}")
                matches = [m.value for m in expr.find(response_json)]
                if matches:
                    extracted[name] = matches[0]
        except Exception:  # noqa: BLE001
            continue
    return extracted
