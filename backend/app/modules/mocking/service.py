"""Mock 管理服务（唯一运行期 Mock 规则体系 + 项目隔离 + 场景状态机 + 请求日志）。"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.mocking.models import MockRequestLog, MockRule
from app.modules.mocking.rule_matcher import (
    apply_fault_injection,
    dry_run_rule_response,
    match_body,
    match_headers,
    match_path_pattern,
    match_query,
    render_dynamic_response,
)
from app.modules.mocking.schemas import (
    MockRuleOut,
    MockRuleTestOut,
    MockRuleTestRequest,
    MockScenarioStateOut,
)
from app.modules.mocking.wiremock_adapter import delete_wiremock_stub, sync_wiremock_stub
from app.modules.system.service import record_audit

# 项目隔离的场景状态表：(project_id, scenario_name) -> current_state
_SCENARIO_STATES: dict[tuple[int, str], str] = {}


def _pack_match_meta(match_headers_dict: dict[str, str] | None, match_body_val: Any, fault_cfg: dict[str, Any] | None) -> dict[str, Any]:
    """在不新增未迁移物理列的前提下，于 match_headers JSONB 中托管 match_body 与 fault_config 元数据。"""
    packed: dict[str, Any] = {k: v for k, v in (match_headers_dict or {}).items() if not k.startswith("_")}
    if match_body_val is not None:
        packed["_match_body"] = match_body_val
    if fault_cfg and fault_cfg.get("type") not in (None, "none"):
        packed["_fault_config"] = fault_cfg
    return packed


def _unpack_match_meta(raw_match_headers: dict[str, Any] | None) -> tuple[dict[str, str], Any, dict[str, Any] | None]:
    raw = dict(raw_match_headers or {})
    m_body = raw.pop("_match_body", None)
    fault_cfg = raw.pop("_fault_config", None)
    clean_headers = {str(k): str(v) for k, v in raw.items() if not str(k).startswith("_")}
    return clean_headers, m_body, fault_cfg


def to_rule_out(rule: MockRule) -> MockRuleOut:
    clean_headers, m_body, fault_cfg = _unpack_match_meta(rule.match_headers)
    return MockRuleOut(
        id=rule.id,
        project_id=rule.project_id,
        environment_id=rule.environment_id,
        name=rule.name,
        method=rule.method,
        path_pattern=rule.path_pattern,
        match_headers=clean_headers,
        match_query=dict(rule.match_query or {}),
        match_body=m_body,
        response_status=rule.response_status,
        response_headers=dict(rule.response_headers or {}),
        response_body=rule.response_body,
        delay_ms=rule.delay_ms,
        fault_config=fault_cfg,
        scenario_name=rule.scenario_name,
        required_state=rule.required_state,
        next_state=rule.next_state,
        wiremock_stub_id=rule.wiremock_stub_id,
        enabled=rule.enabled,
        created_at=rule.created_at,
    )


def _find_matching_rule(
    rules: list[MockRule],
    *,
    project_id: int,
    norm_path: str,
    headers: dict[str, str],
    query: dict[str, str],
    raw_body: str,
) -> tuple[MockRule | None, dict[str, str], dict[str, Any] | None]:
    """按顺序匹配启用中的 Mock 规则，返回命中的规则、路径参数与故障配置。"""
    for rule in rules:
        ok_path, path_params = match_path_pattern(rule.path_pattern, norm_path)
        if not ok_path:
            continue
        if rule.scenario_name and rule.required_state:
            cur_state = _SCENARIO_STATES.get((project_id, rule.scenario_name), "Started")
            if cur_state != rule.required_state:
                continue
        clean_headers, m_body, fault_cfg = _unpack_match_meta(rule.match_headers)
        if not match_headers(clean_headers, headers):
            continue
        if not match_query(rule.match_query or {}, query):
            continue
        if not match_body(m_body, raw_body):
            continue
        return rule, path_params, fault_cfg
    return None, {}, None


def _record_mock_log(
    db: Session,
    *,
    project_id: int,
    rule_id: int | None,
    method: str,
    path: str,
    headers: dict[str, str],
    raw_body: str,
    response_status: int,
) -> None:
    """持久化单次 Mock 请求命中/未命中日志。"""
    db.add(
        MockRequestLog(
            project_id=project_id,
            rule_id=rule_id,
            method=method.upper(),
            path=path,
            request_headers=headers,
            request_body=raw_body[:2000],
            response_status=response_status,
        )
    )
    db.commit()


class MockingService:
    """Mock 规则 CRUD、启停、场景状态管理、运行期分发与请求日志服务。"""

    @staticmethod
    def list_rules(db: Session, auth: AuthContext, project_id: int) -> list[MockRuleOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(select(MockRule).where(MockRule.project_id == project_id).order_by(MockRule.id.desc())).all()
        return [to_rule_out(r) for r in rows]

    @staticmethod
    def create_rule(db: Session, auth: AuthContext, project_id: int, data: dict[str, Any]) -> MockRuleOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        payload = dict(data)
        m_body = payload.pop("match_body", None)
        fault_cfg = payload.pop("fault_config", None)
        clean_headers = payload.get("match_headers") or {}
        payload["match_headers"] = _pack_match_meta(clean_headers, m_body, fault_cfg)

        rule = MockRule(project_id=project_id, **payload)
        rule.wiremock_stub_id = sync_wiremock_stub(rule, match_headers=clean_headers, match_body=m_body)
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
        return to_rule_out(rule)

    @staticmethod
    def update_rule(db: Session, auth: AuthContext, project_id: int, rule_id: int, data: dict[str, Any]) -> MockRuleOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        rule = db.scalar(select(MockRule).where(MockRule.id == rule_id, MockRule.project_id == project_id))
        if rule is None:
            raise AppError(404, "MOCK_RULE_NOT_FOUND", "Mock 规则不存在")

        cur_headers, cur_body, cur_fault = _unpack_match_meta(rule.match_headers)
        updates = dict(data)
        has_meta_update = any(k in updates for k in ("match_headers", "match_body", "fault_config"))
        new_headers = updates.pop("match_headers", cur_headers)
        new_body = updates.pop("match_body", cur_body)
        new_fault = updates.pop("fault_config", cur_fault)
        if has_meta_update:
            rule.match_headers = _pack_match_meta(new_headers, new_body, new_fault)
        for k, v in updates.items():
            setattr(rule, k, v)

        rule.wiremock_stub_id = sync_wiremock_stub(rule, match_headers=new_headers, match_body=new_body)
        record_audit(
            db,
            action="mock.rule.update",
            resource_type="mock_rule",
            resource_id=rule.id,
            summary=f"更新 Mock 规则：{rule.method} {rule.path_pattern}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(rule)
        return to_rule_out(rule)

    @staticmethod
    def delete_rule(db: Session, auth: AuthContext, project_id: int, rule_id: int) -> None:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        rule = db.scalar(select(MockRule).where(MockRule.id == rule_id, MockRule.project_id == project_id))
        if rule is None:
            raise AppError(404, "MOCK_RULE_NOT_FOUND", "Mock 规则不存在")
        delete_wiremock_stub(rule.wiremock_stub_id)
        summary = f"删除 Mock 规则：{rule.method} {rule.path_pattern}"
        db.delete(rule)
        record_audit(
            db,
            action="mock.rule.delete",
            resource_type="mock_rule",
            resource_id=rule_id,
            summary=summary,
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()

    @staticmethod
    def toggle_rule(db: Session, auth: AuthContext, project_id: int, rule_id: int, enabled: bool) -> MockRuleOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        rule = db.scalar(select(MockRule).where(MockRule.id == rule_id, MockRule.project_id == project_id))
        if rule is None:
            raise AppError(404, "MOCK_RULE_NOT_FOUND", "Mock 规则不存在")
        rule.enabled = enabled
        clean_headers, m_body, _ = _unpack_match_meta(rule.match_headers)
        if enabled:
            rule.wiremock_stub_id = sync_wiremock_stub(rule, match_headers=clean_headers, match_body=m_body)
        else:
            delete_wiremock_stub(rule.wiremock_stub_id)
            rule.wiremock_stub_id = None
        record_audit(
            db,
            action="mock.rule.toggle",
            resource_type="mock_rule",
            resource_id=rule.id,
            summary=f"{'启用' if enabled else '停用'} Mock 规则：{rule.method} {rule.path_pattern}",
            detail={"enabled": enabled},
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(rule)
        return to_rule_out(rule)

    @staticmethod
    def test_rule(
        db: Session, auth: AuthContext, project_id: int, rule_id: int, body: MockRuleTestRequest
    ) -> MockRuleTestOut:
        """无副作用干跑试跑单条 Mock 规则（不写 MockRequestLog、不修改场景状态、不真实阻塞延迟）。"""
        require_project_role(db, auth, project_id, min_role="viewer")
        rule = db.scalar(select(MockRule).where(MockRule.id == rule_id, MockRule.project_id == project_id))
        if rule is None:
            raise AppError(404, "MOCK_RULE_NOT_FOUND", "Mock 规则不存在")
        clean_headers, m_body, fault_cfg = _unpack_match_meta(rule.match_headers)
        cur_state = (
            body.scenario_state
            if body.scenario_state is not None
            else (_SCENARIO_STATES.get((project_id, rule.scenario_name), "Started") if rule.scenario_name else None)
        )
        result = dry_run_rule_response(
            rule=rule,
            clean_headers=clean_headers,
            expected_body=m_body,
            fault_cfg=fault_cfg,
            current_scenario_state=cur_state,
            req_method=(body.method or rule.method),
            req_path=body.path,
            req_headers=body.headers,
            req_query=body.query,
            req_body=body.body,
        )
        return MockRuleTestOut.model_validate(result)

    @staticmethod
    def list_scenarios(db: Session, auth: AuthContext, project_id: int) -> list[MockScenarioStateOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        defined = {
            r.scenario_name
            for r in db.scalars(
                select(MockRule).where(MockRule.project_id == project_id, MockRule.scenario_name.is_not(None))
            ).all()
            if r.scenario_name
        }
        for pid, sname in _SCENARIO_STATES:
            if pid == project_id:
                defined.add(sname)
        return [
            MockScenarioStateOut(scenario_name=name, current_state=_SCENARIO_STATES.get((project_id, name), "Started"))
            for name in sorted(defined)
        ]

    @staticmethod
    def reset_scenarios(db: Session, auth: AuthContext, project_id: int, scenario_name: str | None = None) -> int:
        require_project_role(db, auth, project_id, min_role="tester")
        keys = [
            k for k in list(_SCENARIO_STATES.keys()) if k[0] == project_id and (scenario_name is None or k[1] == scenario_name)
        ]
        for k in keys:
            _SCENARIO_STATES.pop(k, None)
        return len(keys)

    @staticmethod
    def list_logs(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        rule_id: int | None = None,
        method: str | None = None,
        response_status: int | None = None,
    ) -> list[MockRequestLog]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(MockRequestLog).where(MockRequestLog.project_id == project_id)
        if rule_id is not None:
            stmt = stmt.where(MockRequestLog.rule_id == rule_id)
        if method:
            stmt = stmt.where(MockRequestLog.method == method.upper())
        if response_status is not None:
            stmt = stmt.where(MockRequestLog.response_status == response_status)
        return list(db.scalars(stmt.order_by(MockRequestLog.id.desc()).limit(100)).all())

    @staticmethod
    def clear_logs(db: Session, auth: AuthContext, project_id: int) -> int:
        require_project_role(db, auth, project_id, min_role="tester")
        res = db.execute(delete(MockRequestLog).where(MockRequestLog.project_id == project_id))
        db.commit()
        return int(res.rowcount or 0)

    @staticmethod
    async def dispatch_mock_request(
        db: Session,
        *,
        project_id: int,
        method: str,
        path: str,
        headers: dict[str, str],
        query: dict[str, str],
        raw_body: str,
    ) -> tuple[int, dict[str, str], Any]:
        """运行期项目级隔离 Mock 请求匹配与动态/延迟/异常响应分发。"""
        norm_path = "/" + path.lstrip("/")
        rules = list(
            db.scalars(
                select(MockRule)
                .where(MockRule.project_id == project_id, MockRule.enabled.is_(True), MockRule.method == method.upper())
                .order_by(MockRule.id.asc())
            ).all()
        )
        matched, matched_path_params, matched_fault = _find_matching_rule(
            rules, project_id=project_id, norm_path=norm_path, headers=headers, query=query, raw_body=raw_body
        )
        if matched is None:
            _record_mock_log(
                db, project_id=project_id, rule_id=None, method=method, path=norm_path, headers=headers, raw_body=raw_body, response_status=404
            )
            return 404, {"Content-Type": "application/json"}, {"code": "MOCK_NOT_MATCHED", "message": f"未匹配 Mock 规则：{method} {norm_path}"}

        total_delay = int(matched.delay_ms or 0) + int((matched_fault or {}).get("extra_delay_ms") or 0)
        if total_delay > 0:
            await asyncio.sleep(min(total_delay, 5000) / 1000.0)
        if matched.scenario_name and matched.next_state:
            _SCENARIO_STATES[(project_id, matched.scenario_name)] = matched.next_state

        try:
            body_json = json.loads(raw_body) if raw_body else None
        except json.JSONDecodeError:
            body_json = None

        rendered = render_dynamic_response(
            matched.response_body,
            path_params=matched_path_params,
            query=query,
            headers=headers,
            body_json=body_json,
        )
        resp_status, resp_headers, rendered = apply_fault_injection(
            matched_fault, matched.response_status, dict(matched.response_headers or {}), rendered
        )
        _record_mock_log(
            db, project_id=project_id, rule_id=matched.id, method=method, path=norm_path, headers=headers, raw_body=raw_body, response_status=resp_status
        )
        return resp_status, resp_headers, rendered
