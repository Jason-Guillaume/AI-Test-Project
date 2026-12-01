"""Mock 管理服务（对接 WireMock Admin API 并提供受控项目级 Mock 路由与请求日志）。"""
from __future__ import annotations

import asyncio
import os
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.data_factory.service import generate_value
from app.modules.mocking.models import MockRequestLog, MockRule
from app.modules.system.service import record_audit

WIREMOCK_ADMIN_URL = os.getenv("WIREMOCK_ADMIN_URL", "").rstrip("/")
_SCENARIO_STATES: dict[tuple[int, str], str] = {}


def _sync_wiremock_stub(rule: MockRule) -> str | None:
    """若配置了外部 WireMock 容器（WIREMOCK_ADMIN_URL），同步创建/更新其 Stub 映射。"""
    if not WIREMOCK_ADMIN_URL:
        return None
    mapping = {
        "request": {"method": rule.method.upper(), "urlPath": f"/p/{rule.project_id}/{rule.path_pattern.lstrip('/')}"},
        "response": {
            "status": rule.response_status,
            "headers": rule.response_headers or {"Content-Type": "application/json"},
            "jsonBody": rule.response_body if isinstance(rule.response_body, (dict, list)) else None,
            "body": rule.response_body if isinstance(rule.response_body, str) else None,
            "fixedDelayMilliseconds": rule.delay_ms,
        },
    }
    try:
        with httpx.Client(timeout=5.0) as client:
            resp = client.post(f"{WIREMOCK_ADMIN_URL}/__admin/mappings", json=mapping)
            if resp.status_code < 400:
                return str(resp.json().get("id", ""))
    except Exception:  # noqa: BLE001
        return None
    return None


def _render_dynamic_body(body: Any) -> Any:
    if isinstance(body, str) and body.startswith("{{faker.") and body.endswith("}}"):
        return generate_value(body[8:-2].strip())
    if isinstance(body, dict):
        return {k: _render_dynamic_body(v) for k, v in body.items()}
    if isinstance(body, list):
        return [_render_dynamic_body(v) for v in body]
    return body


class MockingService:
    """Mock 规则、场景状态、WireMock 同步与请求记录服务。"""

    @staticmethod
    def list_rules(db: Session, auth: AuthContext, project_id: int) -> list[MockRule]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(db.scalars(select(MockRule).where(MockRule.project_id == project_id).order_by(MockRule.id.desc())).all())

    @staticmethod
    def create_rule(db: Session, auth: AuthContext, project_id: int, data: dict[str, Any]) -> MockRule:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        rule = MockRule(project_id=project_id, **data)
        rule.wiremock_stub_id = _sync_wiremock_stub(rule)
        db.add(rule)
        db.flush()
        record_audit(
            db,
            action="mock.rule.create",
            resource_type="mock_rule",
            resource_id=rule.id,
            summary=f"创建 Mock 规则：{rule.method} {rule.path_pattern}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(rule)
        return rule

    @staticmethod
    def toggle_rule(db: Session, auth: AuthContext, project_id: int, rule_id: int, enabled: bool) -> MockRule:
        require_project_role(db, auth, project_id, min_role="tester")
        rule = db.scalar(select(MockRule).where(MockRule.id == rule_id, MockRule.project_id == project_id))
        if rule is None:
            raise AppError(404, "MOCK_RULE_NOT_FOUND", "Mock 规则不存在")
        rule.enabled = enabled
        db.commit()
        db.refresh(rule)
        return rule

    @staticmethod
    def list_logs(db: Session, auth: AuthContext, project_id: int) -> list[MockRequestLog]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(
            db.scalars(select(MockRequestLog).where(MockRequestLog.project_id == project_id).order_by(MockRequestLog.id.desc()).limit(100)).all()
        )

    @staticmethod
    async def dispatch_mock_request(
        db: Session, *, project_id: int, method: str, path: str, headers: dict[str, str], query: dict[str, str], raw_body: str
    ) -> tuple[int, dict[str, str], Any]:
        norm_path = "/" + path.lstrip("/")
        rules = db.scalars(
            select(MockRule).where(MockRule.project_id == project_id, MockRule.enabled.is_(True), MockRule.method == method.upper())
        ).all()

        matched: MockRule | None = None
        for r in rules:
            if "/" + r.path_pattern.lstrip("/") != norm_path:
                continue
            if r.scenario_name and r.required_state:
                cur_state = _SCENARIO_STATES.get((project_id, r.scenario_name), "Started")
                if cur_state != r.required_state:
                    continue
            if any(query.get(k) != str(v) for k, v in (r.match_query or {}).items()):
                continue
            matched = r
            break

        if matched is None:
            db.add(MockRequestLog(project_id=project_id, method=method.upper(), path=norm_path, request_headers=headers, request_body=raw_body[:2000], response_status=404))
            db.commit()
            return 404, {"Content-Type": "application/json"}, {"code": "MOCK_NOT_MATCHED", "message": f"未匹配 Mock 规则：{method} {norm_path}"}

        if matched.delay_ms > 0:
            await asyncio.sleep(min(matched.delay_ms, 5000) / 1000.0)
        if matched.scenario_name and matched.next_state:
            _SCENARIO_STATES[(project_id, matched.scenario_name)] = matched.next_state

        rendered = _render_dynamic_body(matched.response_body)
        db.add(
            MockRequestLog(
                project_id=project_id,
                rule_id=matched.id,
                method=method.upper(),
                path=norm_path,
                request_headers=headers,
                request_body=raw_body[:2000],
                response_status=matched.response_status,
            )
        )
        db.commit()
        return matched.response_status, dict(matched.response_headers or {}), rendered
