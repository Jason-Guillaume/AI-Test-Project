"""P4 SuperAgent 轮次租约围栏、崩溃检查点恢复、跨会话幂等键与预算/审批故障注入验收测试。"""
from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.models.function import FunctionModel

from app.core.database import SessionLocal
from app.modules.agents import conversation_service, role_runtime
from app.modules.agents.budget_ledger import (
    reconcile_task_budget,
    renew_budget_lease,
    reserve_task_budget,
)
from app.modules.agents.closure_models import SuperAgentBudgetReservation, SuperAgentIdempotencyRecord
from app.modules.agents.conversation_recovery import renew_conversation_turn_lease
from app.modules.agents.conversation_turns import (
    build_turn_task_idempotency_key,
    fail_conversation_turn,
)
from app.modules.agents.models import AgentMessage, ModelConfig
from app.modules.agents.workspace_models import SuperAgentTask
from tests.test_superagent_journeys import _bootstrap_workspace, _wait_task_settled
from tests.test_superagent_model_runtime import _model, _structured


def _parse_sse(body: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for chunk in body.strip().split("\n\n"):
        ev_name = "message"
        data_lines: list[str] = []
        for line in chunk.splitlines():
            if line.startswith("event:"):
                ev_name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].strip())
        if data_lines:
            events.append((ev_name, json.loads("\n".join(data_lines))))
    return events


def test_turn_lease_expiry_fences_stale_completion_and_late_failure(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P4-A: 验证过期租约被新尝试接管后，迟到旧尝试被围栏拦截，不写重复消息且不覆盖已提交结果。"""
    _admin, tester, _org, pid = _bootstrap_workspace(client, "p4fence")
    conv_id = client.post(
        f"/api/v1/projects/{pid}/superagent/conversations", headers=tester, json={"title": "租约围栏会话"}
    ).json()["id"]

    started = threading.Event()
    release = threading.Event()
    calls = {"n": 0}

    def slow_then_fast(_messages, info):
        calls["n"] += 1
        my_n = calls["n"]
        if my_n == 1:
            started.set()
            release.wait(timeout=5.0)
            return _structured(info, {"intent": "answer", "execution_path": "answer", "reply": "STALE_ATTEMPT_1_REPLY"})
        return _structured(info, {"intent": "answer", "execution_path": "answer", "reply": "AUTHORITATIVE_ATTEMPT_2_REPLY"})

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(slow_then_fast))

    holder: dict[str, object] = {}

    def run_attempt_1() -> None:
        holder["resp"] = client.post(
            f"/api/v1/projects/{pid}/superagent/conversations/{conv_id}/messages/stream",
            headers=tester,
            json={"message": "测试租约竞争与围栏", "mode": "auto", "client_message_id": "turn-fence-1"},
        )

    t1 = threading.Thread(target=run_attempt_1, daemon=True)
    t1.start()
    assert started.wait(timeout=5.0)

    # 活跃租约可被合法 attempt_token 续期，错误令牌被拒
    with SessionLocal() as db:
        rec = db.query(SuperAgentIdempotencyRecord).filter_by(idempotency_key="turn-fence-1").first()
        assert rec is not None
        rec_id = rec.id
        tok1 = (rec.response_json or {}).get("attempt_token")
        assert tok1
        assert renew_conversation_turn_lease(rec_id, tok1) is True
        assert renew_conversation_turn_lease(rec_id, "wrong-token") is False
        # 模拟 180 秒租约超时
        rec.lease_expires_at = datetime.now(UTC) - timedelta(seconds=10)
        db.commit()
        assert renew_conversation_turn_lease(rec_id, tok1) is False

    # 新尝试接管并提交权威完成态
    r2 = client.post(
        f"/api/v1/projects/{pid}/superagent/conversations/{conv_id}/messages/stream",
        headers=tester,
        json={"message": "测试租约竞争与围栏", "mode": "auto", "client_message_id": "turn-fence-1"},
    )
    assert r2.status_code == 200
    done2 = next(payload for name, payload in _parse_sse(r2.text) if name == "done")
    assert done2["reply"] == "AUTHORITATIVE_ATTEMPT_2_REPLY"

    # 放行迟到的旧尝试 1 -> 必须被围栏拦截（返回 error CONVERSATION_TURN_STALE），零重复消息、零覆盖
    release.set()
    t1.join(timeout=8.0)
    resp1 = holder["resp"]
    assert resp1.status_code == 200
    err1 = next(payload for name, payload in _parse_sse(resp1.text) if name == "error")
    assert err1["code"] == "CONVERSATION_TURN_STALE"

    with SessionLocal() as db:
        # 迟到的失败写入也不能覆写已完成记录
        assert (
            fail_conversation_turn(db, rec_id, phase="failed", code="LATE_FAIL", message="late", attempt_token=tok1)
            is False
        )
        rec = db.get(SuperAgentIdempotencyRecord, rec_id)
        assert rec is not None
        assert rec.status == "completed"
        assert (rec.response_json or {}).get("reply") == "AUTHORITATIVE_ATTEMPT_2_REPLY"
        assert (rec.response_json or {}).get("attempt_epoch") == 2
        user_msgs = db.query(AgentMessage).filter_by(session_id=conv_id, role="user").all()
        assistant_msgs = db.query(AgentMessage).filter_by(session_id=conv_id, role="assistant").all()
        assert len(user_msgs) == 1
        assert len(assistant_msgs) == 1
        assert assistant_msgs[0].content == "AUTHORITATIVE_ATTEMPT_2_REPLY"


def test_cross_session_task_key_isolation_and_crash_checkpoint_recovery(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P4-B: 验证跨会话与超长 client_message_id 无碰撞，以及助手消息落库/建任务后崩溃零重复恢复。"""
    # 1. 验证派生任务幂等键的会话隔离性与抗截断碰撞
    long_prefix = "c" * 95
    k_a1 = build_turn_task_idempotency_key(101, long_prefix + "_alpha")
    k_a2 = build_turn_task_idempotency_key(101, long_prefix + "_beta")
    k_b1 = build_turn_task_idempotency_key(202, long_prefix + "_alpha")
    assert len(k_a1) <= 80 and len(k_a2) <= 80 and len(k_b1) <= 80
    assert len({k_a1, k_a2, k_b1}) == 3

    _admin, tester, _org, pid = _bootstrap_workspace(client, "p4recov")
    conv1 = client.post(f"/api/v1/projects/{pid}/superagent/conversations", headers=tester, json={"title": "S1"}).json()["id"]
    conv2 = client.post(f"/api/v1/projects/{pid}/superagent/conversations", headers=tester, json={"title": "S2"}).json()["id"]

    # 2. 两不同会话使用相同 client_message_id 发起任务，互不冲突且各生成 1 个独立任务
    def delegate_model(_messages, info):
        props = (info.output_tools[0].parameters_json_schema or {}).get("properties", {}) if info.output_tools else {}
        if "execution_path" in props:
            return _structured(
                info,
                {
                    "intent": "delegate",
                    "execution_path": "delegate",
                    "candidate_role": "case_designer",
                    "risk": "low",
                    "normalized_goal": "生成接口边界测试草案",
                    "reply": "已为你启动用例设计节点。",
                },
            )
        if "items" in props:
            return _structured(
                info,
                {
                    "summary": "生成完成",
                    "items": [
                        {
                            "item_id": "p4-item-1",
                            "title": "边界测试",
                            "case_type": "api",
                            "priority": "P1",
                            "steps": [{"step": "调用接口", "expected": "返回 200"}],
                            "expected_result": "通过",
                        }
                    ],
                },
            )
        if "passed" in props:
            return _structured(info, {"passed": True, "score": 96, "summary": "通过", "issues": []})
        return _structured(info, {"summary": "分析完成", "findings": ["ok"]})

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(delegate_model))

    r_s1 = client.post(
        f"/api/v1/projects/{pid}/superagent/conversations/{conv1}/messages/stream",
        headers=tester,
        json={"message": "为会话一生成用例", "mode": "auto", "client_message_id": "same-key-cross-session"},
    )
    r_s2 = client.post(
        f"/api/v1/projects/{pid}/superagent/conversations/{conv2}/messages/stream",
        headers=tester,
        json={"message": "为会话二生成用例", "mode": "auto", "client_message_id": "same-key-cross-session"},
    )
    done_s1 = next(p for n, p in _parse_sse(r_s1.text) if n == "done")
    done_s2 = next(p for n, p in _parse_sse(r_s2.text) if n == "done")
    assert done_s1["task_id"] and done_s2["task_id"] and done_s1["task_id"] != done_s2["task_id"]
    _wait_task_settled(client, tester, pid, done_s1["task_id"], timeout=10.0)
    _wait_task_settled(client, tester, pid, done_s2["task_id"], timeout=10.0)

    # 3. 崩溃窗口一：助手消息提交后、complete_conversation_turn 前崩溃 -> 重试零重复 LLM、零重复消息
    conv3 = client.post(f"/api/v1/projects/{pid}/superagent/conversations", headers=tester, json={"title": "S3"}).json()["id"]
    ans_calls = {"n": 0}

    def answer_once(_messages, info):
        ans_calls["n"] += 1
        return _structured(info, {"intent": "answer", "execution_path": "answer", "reply": f"唯一回答#{ans_calls['n']}"})

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(answer_once))
    orig_complete = conversation_service.complete_conversation_turn
    monkeypatch.setattr(
        conversation_service,
        "complete_conversation_turn",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("SIMULATED_CRASH_AFTER_MSG")),
    )
    crashed = client.post(
        f"/api/v1/projects/{pid}/superagent/conversations/{conv3}/messages/stream",
        headers=tester,
        json={"message": "崩溃后重试回复", "mode": "auto", "client_message_id": "turn-crash-ans"},
    )
    assert any(n == "error" for n, _ in _parse_sse(crashed.text))

    monkeypatch.setattr(conversation_service, "complete_conversation_turn", orig_complete)
    recovered = client.post(
        f"/api/v1/projects/{pid}/superagent/conversations/{conv3}/messages/stream",
        headers=tester,
        json={"message": "崩溃后重试回复", "mode": "auto", "client_message_id": "turn-crash-ans"},
    )
    done_rec = next(p for n, p in _parse_sse(recovered.text) if n == "done")
    assert done_rec["reply"] == "唯一回答#1"
    assert done_rec.get("recovered_from_checkpoint") is True
    assert ans_calls["n"] == 1

    # 4. 崩溃窗口二：任务创建提交后、complete_conversation_turn 前崩溃 -> 重试零重复建任务、零重复路由
    conv4 = client.post(f"/api/v1/projects/{pid}/superagent/conversations", headers=tester, json={"title": "S4"}).json()["id"]
    sup_calls = {"n": 0}

    def counted_delegate(messages, info):
        props = (info.output_tools[0].parameters_json_schema or {}).get("properties", {}) if info.output_tools else {}
        if "execution_path" in props:
            sup_calls["n"] += 1
        return delegate_model(messages, info)

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(counted_delegate))
    monkeypatch.setattr(
        conversation_service,
        "complete_conversation_turn",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("SIMULATED_CRASH_AFTER_TASK")),
    )
    crashed_t = client.post(
        f"/api/v1/projects/{pid}/superagent/conversations/{conv4}/messages/stream",
        headers=tester,
        json={"message": "创建任务后崩溃恢复", "mode": "auto", "client_message_id": "turn-crash-task"},
    )
    assert any(n == "error" for n, _ in _parse_sse(crashed_t.text))

    monkeypatch.setattr(conversation_service, "complete_conversation_turn", orig_complete)
    rec_t = client.post(
        f"/api/v1/projects/{pid}/superagent/conversations/{conv4}/messages/stream",
        headers=tester,
        json={"message": "创建任务后崩溃恢复", "mode": "auto", "client_message_id": "turn-crash-task"},
    )
    done_rec_t = next(p for n, p in _parse_sse(rec_t.text) if n == "done")
    assert done_rec_t["task_created"] is True
    assert done_rec_t.get("recovered_from_checkpoint") is True
    assert sup_calls["n"] == 1
    _wait_task_settled(client, tester, pid, done_rec_t["task_id"], timeout=10.0)
    with SessionLocal() as db:
        assert db.query(SuperAgentTask).filter_by(session_id=conv4).count() == 1
        assert db.query(AgentMessage).filter_by(session_id=conv4, role="assistant").count() == 1


def test_budget_lease_renewal_delayed_settlement_and_billed_cost_separation(
    client: TestClient,
) -> None:
    """P4-C: 验证预算租约续期、过期后延迟核销防错账及价目估算成本与权威账单成本严格隔离。"""
    admin, tester, org_id, pid = _bootstrap_workspace(client, "p4bud")
    model_id = _model(client, admin, org_id, "p4-priced-model", ["fast_chat"])
    with SessionLocal() as db:
        cfg = db.get(ModelConfig, model_id)
        assert cfg is not None
        cfg.provider, cfg.input_price_per_1k, cfg.output_price_per_1k, cfg.pricing_status = (
            "openai_compatible", 0.01, 0.02, "known"
        )
        db.commit()

    task_id = client.post(
        f"/api/v1/projects/{pid}/superagent/tasks",
        headers=tester,
        json={
            "goal": "预算租约与延迟核销围栏验证",
            "mode": "plan_first",
            "token_budget": 10000,
            "cost_budget_usd": 1.0,
            "nodes": [{"node_key": "n1", "title": "节点", "role_template": "rag_researcher"}],
        },
    ).json()["task"]["id"]

    with SessionLocal() as db:
        task = db.get(SuperAgentTask, task_id)
        cfg = db.get(ModelConfig, model_id)
        assert task and cfg
        hold1 = reserve_task_budget(db, task, tokens=2000, cost=Decimal("0.04"), model_cfg=cfg, role_name="worker")
        assert renew_budget_lease(hold1, extend_seconds=120) is True
        assert renew_budget_lease({**hold1, "lease_token": "bad-tok"}) is False

        # 强制租约过期，并触发新预留回收过期预留至 uncertain
        res_row = db.get(SuperAgentBudgetReservation, hold1["reservation_id"])
        assert res_row is not None
        res_row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)
        db.commit()

        hold2 = reserve_task_budget(db, task, tokens=1000, cost=Decimal("0.02"), model_cfg=cfg, role_name="worker")
        # 迟到的 hold1 核销必须被拒绝（返回 False），绝不重复扣减 reserved 或覆盖 uncertain
        assert reconcile_task_budget(db, task, hold1, 1500, Decimal("0.03"), charge_actual=True) is False
        # hold2 正常核销：无供应商权威账单时 actual_billed_cost_usd 保持 None，绝不将估算值伪装为实际账单
        assert reconcile_task_budget(db, task, hold2, 800, Decimal("0.015"), charge_actual=True, billed_cost_usd=None) is True

    with SessionLocal() as db:
        reloaded = db.get(SuperAgentTask, task_id)
        assert reloaded is not None
        usage = reloaded.usage_json
        assert usage["uncertain_tokens"] == 2000
        assert Decimal(str(usage["uncertain_cost_usd"])) == Decimal("0.000000")
        assert usage["reserved_tokens"] == 0
        assert Decimal(str(usage["estimated_cost_usd"])) == Decimal("0.000000")
        assert usage["actual_billed_cost_usd"] is None
