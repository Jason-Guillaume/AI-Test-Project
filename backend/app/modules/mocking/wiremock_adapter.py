"""可选 WireMock Admin API 同步适配器。

当部署了外部独立 WireMock 服务（WIREMOCK_ADMIN_URL）时，将平台权威 MockRule 同步至 WireMock；
未配置外部 WireMock 时自动降级为 no-op，运行期由平台内置单一规则引擎提供项目隔离 Mock 服务。
"""
from __future__ import annotations

import os
from typing import Any

import httpx

from app.modules.mocking.models import MockRule


def get_wiremock_admin_url() -> str:
    return os.getenv("WIREMOCK_ADMIN_URL", "").rstrip("/")


def build_wiremock_mapping(rule: MockRule, *, match_headers: dict[str, str], match_body: Any) -> dict[str, Any]:
    """将平台 MockRule 转换为 WireMock Admin API Stub Mapping JSON。"""
    req_spec: dict[str, Any] = {
        "method": rule.method.upper(),
        "urlPath": f"/p/{rule.project_id}/{rule.path_pattern.lstrip('/')}",
    }
    if match_headers:
        req_spec["headers"] = {k: {"equalTo": str(v)} for k, v in match_headers.items()}
    if rule.match_query:
        req_spec["queryParameters"] = {k: {"equalTo": str(v)} for k, v in rule.match_query.items()}
    if match_body:
        if isinstance(match_body, dict):
            req_spec["bodyPatterns"] = [{"equalToJson": match_body, "ignoreExtraElements": True}]
        else:
            req_spec["bodyPatterns"] = [{"contains": str(match_body)}]

    resp_spec: dict[str, Any] = {
        "status": rule.response_status,
        "headers": rule.response_headers or {"Content-Type": "application/json"},
        "fixedDelayMilliseconds": rule.delay_ms,
    }
    if isinstance(rule.response_body, (dict, list)):
        resp_spec["jsonBody"] = rule.response_body
    elif isinstance(rule.response_body, str):
        resp_spec["body"] = rule.response_body

    mapping: dict[str, Any] = {"request": req_spec, "response": resp_spec}
    if rule.scenario_name:
        mapping["scenarioName"] = f"p{rule.project_id}:{rule.scenario_name}"
        if rule.required_state:
            mapping["requiredScenarioState"] = rule.required_state
        if rule.next_state:
            mapping["newScenarioState"] = rule.next_state
    return mapping


def sync_wiremock_stub(rule: MockRule, *, match_headers: dict[str, str], match_body: Any) -> str | None:
    """创建或更新外部 WireMock Stub；未配置 WIREMOCK_ADMIN_URL 时返回 None。"""
    admin_url = get_wiremock_admin_url()
    if not admin_url:
        return None
    mapping = build_wiremock_mapping(rule, match_headers=match_headers, match_body=match_body)
    try:
        with httpx.Client(timeout=5.0, trust_env=False) as client:
            if rule.wiremock_stub_id:
                resp = client.put(f"{admin_url}/__admin/mappings/{rule.wiremock_stub_id}", json=mapping)
            else:
                resp = client.post(f"{admin_url}/__admin/mappings", json=mapping)
            if resp.status_code < 400:
                return str(resp.json().get("id", rule.wiremock_stub_id or ""))
    except Exception:  # noqa: BLE001
        return rule.wiremock_stub_id
    return rule.wiremock_stub_id


def delete_wiremock_stub(stub_id: str | None) -> None:
    """删除外部 WireMock Stub（no-throw）。"""
    admin_url = get_wiremock_admin_url()
    if not admin_url or not stub_id:
        return
    try:
        with httpx.Client(timeout=5.0, trust_env=False) as client:
            client.delete(f"{admin_url}/__admin/mappings/{stub_id}")
    except Exception:  # noqa: BLE001
        return
