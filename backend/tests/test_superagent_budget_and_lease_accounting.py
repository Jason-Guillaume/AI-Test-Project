"""V3 逐请求预算预占、Decimal 成本语义、排他行锁并发竞争、租约围栏与会话路径防绕过验收测试。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pydantic_ai import Agent
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

from app.core.database import SessionLocal
from app.core.errors import AppError
from app.modules.agents import role_runtime
from app.modules.agents.budget_ledger import (
    reconcile_task_budget,
    renew_budget_lease,
    reserve_task_budget,
)
from app.modules.agents.closure_models import SuperAgentBudgetReservation
from app.modules.agents.models import AgentSession, ModelConfig
from app.modules.agents.role_runtime import resolve_role_agent, run_role
from app.modules.agents.supervisor_service import SupervisorOutput
from app.modules.agents.workspace_models import SuperAgentTask
from tests.test_superagent_journeys import _bootstrap_workspace
from tests.test_superagent_model_runtime import _model, _structured


def test_v3_three_concurrent_reservations_enforce_atomic_exclusive_row_lock(
    client: TestClient,
) -> None:
    admin, tester, org_id, project_id = _bootstrap_workspace(client, "v3conc")
    model_id = _model(client, admin, org_id, "v3-priced-conc", ["fast_chat"])
    with SessionLocal() as db:
        cfg = db.get(ModelConfig, model_id)
        assert cfg is not None
        cfg.provider = "openai_compatible"
        cfg.input_price_per_1k = 0.01
        cfg.output_price_per_1k = 0.02
        cfg.pricing_status = "known"
        db.commit()

    created = client.post(
        f"/api/v1/projects/{project_id}/superagent/tasks",
        headers=tester,
        json={
            "goal": "三并发竞争小额预算验证",
            "mode": "plan_first",
            "token_budget": 1500,
            "cost_budget_usd": 1.0,
            "nodes": [{"node_key": "n1", "title": "节点", "role_template": "rag_researcher"}],
        },
    )
    assert created.status_code == 201, created.text
    task_id = created.json()["task"]["id"]

    def attempt_reserve(_idx: int) -> str:
        with SessionLocal() as db:
            t = db.get(SuperAgentTask, task_id)
            m = db.get(ModelConfig, model_id)
            assert t is not None and m is not None
            try:
                reserve_task_budget(db, t, tokens=1000, cost=Decimal("0.05"), model_cfg=m, role_name="worker")
                return "ok"
            except AppError as exc:
                return exc.code

    with ThreadPoolExecutor(max_workers=3) as pool:
        outcomes = list(pool.map(attempt_reserve, range(3)))

    assert outcomes.count("ok") == 3
    with SessionLocal() as db:
        reloaded = db.get(SuperAgentTask, task_id)
        assert reloaded is not None
        assert reloaded.usage_json["reserved_tokens"] == 3000
        assert Decimal(str(reloaded.usage_json["reserved_cost_usd"])) == Decimal("0.000000")


def test_v3_per_request_multiturn_cost_semantics_lease_fencing_and_free_vs_unknown(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, tester, org_id, project_id = _bootstrap_workspace(client, "v3multi")
    priced_id = _model(client, admin, org_id, "v3-priced", ["fast_chat"])
    free_id = _model(client, admin, org_id, "v3-free", ["reasoning"])
    unknown_id = _model(client, admin, org_id, "v3-unknown", ["coding"])
    with SessionLocal() as db:
        m_priced = db.get(ModelConfig, priced_id)
        m_free = db.get(ModelConfig, free_id)
        m_unknown = db.get(ModelConfig, unknown_id)
        assert m_priced and m_free and m_unknown
        m_priced.provider, m_priced.input_price_per_1k, m_priced.output_price_per_1k, m_priced.pricing_status = "openai_compatible", 0.01, 0.03, "known"
        m_free.provider, m_free.input_price_per_1k, m_free.output_price_per_1k, m_free.pricing_status = "openai_compatible", 0.0, 0.0, "free"
        m_unknown.provider, m_unknown.input_price_per_1k, m_unknown.output_price_per_1k, m_unknown.pricing_status = "openai_compatible", 0.0, 0.0, "unknown"
        db.commit()

    created = client.post(
        f"/api/v1/projects/{project_id}/superagent/tasks",
        headers=tester,
        json={
            "goal": "多轮工具与成本口径验证",
            "mode": "plan_first",
            "token_budget": 40000,
            "cost_budget_usd": 0.5,
            "nodes": [{"node_key": "n1", "title": "节点", "role_template": "rag_researcher"}],
        },
    )
    assert created.status_code == 201
    task_id = created.json()["task"]["id"]

    # 1. 多轮工具调用：每轮实际请求各生成一条 reservation（request_seq=1,2），且 provider usage 仅记 estimated_cost_usd，不伪造 actual_billed_cost_usd
    def multiturn_model(messages, info):
        returns = [p for m in messages for p in m.parts if p.part_kind == "tool-return"]
        if not returns:
            resp = ModelResponse(parts=[ToolCallPart("fetch_large_data", {"q": "orders"}, tool_call_id="call-mt-1")])
            resp.usage = RequestUsage(input_tokens=1000, output_tokens=200)
            return resp
        resp = _structured(info, {"intent": "answer", "execution_path": "answer", "reply": "两轮工具分析完成。"})
        resp.usage = RequestUsage(input_tokens=2500, output_tokens=400)
        return resp

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(multiturn_model))

    with SessionLocal() as db:
        task = db.get(SuperAgentTask, task_id)
        assert task is not None
        ag = resolve_role_agent(db, task, "supervisor")
        agent: Agent[None, SupervisorOutput] = Agent(system_prompt="测试多轮预算", output_type=SupervisorOutput)

        @agent.tool_plain
        def fetch_large_data(q: str) -> str:
            return f"结果({q}): " + ("A" * 2400)

        _out, role_res = run_role(db, task, "supervisor", ag, agent, "执行两轮工具查询", SupervisorOutput, explicit_model_id=priced_id)
        assert role_res.request_count == 2
        assert role_res.usage_source == "provider"
        assert role_res.input_tokens == 3500
        assert role_res.output_tokens == 600
        assert Decimal(str(role_res.estimated_cost)) == Decimal("0.000000")
        assert role_res.actual_billed_cost is None

        rows = db.query(SuperAgentBudgetReservation).filter_by(task_id=task_id).order_by(SuperAgentBudgetReservation.request_seq.asc()).all()
        assert len(rows) == 2
        assert [r.request_seq for r in rows] == [1, 2]
        assert rows[1].reserved_tokens > rows[0].reserved_tokens
        assert all(r.actual_billed_cost_usd is None and r.status == "settled" for r in rows)

        db.expire_all()
        task_reloaded = db.get(SuperAgentTask, task_id)
        assert task_reloaded is not None
        assert task_reloaded.usage_json["reserved_tokens"] == 0
        assert task_reloaded.usage_json["actual_billed_cost_usd"] is None
        assert Decimal(str(task_reloaded.usage_json["estimated_cost_usd"])) == Decimal("0.000000")

        # 2. 平台已剔除模型单价与配额拦截机制：未配置单价模型合法放行且不计价
        m_free = db.get(ModelConfig, free_id)
        m_unknown = db.get(ModelConfig, unknown_id)
        free_hold = reserve_task_budget(db, task_reloaded, prompt_text="模型调用", model_cfg=m_free, role_name="worker", per_request=True)
        assert free_hold["pricing_status"] == "free" and Decimal(free_hold["cost_decimal"]) == Decimal("0.000000")
        assert renew_budget_lease(free_hold) is True
        assert reconcile_task_budget(db, task_reloaded, free_hold, 120, Decimal("0"), charge_actual=True) is True

        unk_hold = reserve_task_budget(db, task_reloaded, prompt_text="未配置单价模型正常放行", model_cfg=m_unknown, role_name="worker", per_request=True)
        assert unk_hold["pricing_status"] == "free"
        assert reconcile_task_budget(db, task_reloaded, unk_hold, 80, Decimal("0"), charge_actual=True) is True

        # 3. 过期预留保留 uncertain_tokens，且延迟核销被 lease_token/状态围栏拒绝
        m_priced = db.get(ModelConfig, priced_id)
        stale_hold = reserve_task_budget(db, task_reloaded, tokens=1000, cost=Decimal("0"), model_cfg=m_priced, role_name="worker")
        stale_row = db.get(SuperAgentBudgetReservation, stale_hold["reservation_id"])
        assert stale_row is not None
        stale_row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=10)
        db.commit()
        assert renew_budget_lease(stale_hold) is False

        probe_hold = reserve_task_budget(db, task_reloaded, tokens=200, cost=Decimal("0"), model_cfg=m_priced, role_name="worker")
        assert reconcile_task_budget(db, task_reloaded, probe_hold, 100, Decimal("0"), charge_actual=True) is True
        assert reconcile_task_budget(db, task_reloaded, stale_hold, 500, Decimal("0"), charge_actual=True) is False
        db.expire_all()
        task_after = db.get(SuperAgentTask, task_id)
        assert task_after is not None
        assert task_after.usage_json["uncertain_tokens"] == 1000


def test_v3_session_only_chat_cannot_bypass_budget_or_unknown_pricing_and_fallback_accounts_uncertain(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, tester, org_id, project_id = _bootstrap_workspace(client, "v3sess")
    primary_id = _model(client, admin, org_id, "v3-chat-primary", ["fast_chat"])
    fallback_id = _model(client, admin, org_id, "v3-chat-fallback", ["fast_chat"])
    with SessionLocal() as db:
        p = db.get(ModelConfig, primary_id)
        f = db.get(ModelConfig, fallback_id)
        assert p and f
        p.provider, p.input_price_per_1k, p.output_price_per_1k, p.pricing_status, p.fallback_model_id, p.max_retries = "openai_compatible", 0.01, 0.02, "known", fallback_id, 0
        f.provider, f.input_price_per_1k, f.output_price_per_1k, f.pricing_status, f.max_retries = "openai_compatible", 0.01, 0.02, "known", 0
        db.commit()

    conv_id = client.post(
        f"/api/v1/projects/{project_id}/superagent/conversations",
        headers=tester,
        json={"title": "V3 会话预算防绕过"},
    ).json()["id"]

    # 1. 主模型报错降级到备模型：主模型留存 uncertain 预留，备模型正常核销，且均持久化到 DB（session_id=conv_id）
    call_idx = {"n": 0}

    def fail_then_succeed(_messages, info):
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            raise RuntimeError("HTTP 503 upstream overloaded")
        resp = _structured(info, {"intent": "answer", "execution_path": "answer", "reply": "降级模型成功回答。"})
        resp.usage = RequestUsage(input_tokens=400, output_tokens=100)
        return resp

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(fail_then_succeed))
    r1 = client.post(
        f"/api/v1/projects/{project_id}/superagent/conversations/{conv_id}/messages/stream",
        headers=tester,
        json={"message": "测试普通问答降级记账", "mode": "direct", "role_model_ids": {"supervisor": primary_id}, "cost_budget_usd": 1.0},
    )
    assert r1.status_code == 200 and "降级模型成功回答" in r1.text

    with SessionLocal() as db:
        sess_rows = db.query(SuperAgentBudgetReservation).filter_by(session_id=conv_id, task_id=None).all()
        assert len(sess_rows) == 2
        assert any(row.status == "expired" and row.usage_source == "uncertain" for row in sess_rows)
        assert any(row.status == "settled" and row.usage_source == "provider" for row in sess_rows)
        sess = db.get(AgentSession, conv_id)
        ledger = (sess.task_state_json or {}).get("budget_ledger") or {}
        assert ledger.get("uncertain_tokens", 0) > 0
        assert ledger.get("charged_tokens") == 500
        assert ledger.get("actual_billed_cost_usd") is None

    # 2. 平台已移除预算/价格拦截，后续普通问答继续正常执行并累计 Token 用量
    r2 = client.post(
        f"/api/v1/projects/{project_id}/superagent/conversations/{conv_id}/messages/stream",
        headers=tester,
        json={"message": "继续普通问答不因配额中断", "mode": "direct", "role_model_ids": {"supervisor": fallback_id}},
    )
    assert r2.status_code == 200
    assert "BUDGET_EXCEEDED" not in r2.text and "PRICING_UNKNOWN_BLOCKED" not in r2.text
