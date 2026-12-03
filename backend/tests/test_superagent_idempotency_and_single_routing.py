"""V1 消息级幂等、并发冲突、丢失响应恢复与 Auto 单次路由决策验收测试。"""
from __future__ import annotations

import json
import threading
import time

from fastapi.testclient import TestClient
from pydantic_ai.models.function import FunctionModel

from app.core.database import SessionLocal
from app.core.deps import AuthContext
from app.modules.agents import role_runtime
from app.modules.agents.conversation_turns import (
    ValidatedRouteHandoff,
    compute_context_fingerprint,
    compute_policy_fingerprint,
)
from app.modules.agents.models import AgentMessage
from app.modules.agents.task_orchestrator import TaskOrchestrator
from app.modules.agents.workspace_models import SuperAgentTask
from app.modules.system.models import User
from tests.test_superagent_journeys import _bootstrap_workspace, _wait_task_settled
from tests.test_superagent_model_runtime import _prompt, _structured


def _parse_sse_events(body: str) -> list[tuple[str, dict]]:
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


def test_v1_message_idempotency_conflict_lookup_and_concurrent_tabs(
    client: TestClient, monkeypatch,
) -> None:
    _admin, tester, _org, project_id = _bootstrap_workspace(client, "v1idem")
    conv = client.post(
        f"/api/v1/projects/{project_id}/superagent/conversations",
        headers=tester,
        json={"title": "V1 幂等测试会话"},
    ).json()
    conv_id = conv["id"]

    call_count = 0
    gate_started = threading.Event()
    gate_release = threading.Event()

    def slow_answer(_messages, info):
        nonlocal call_count
        call_count += 1
        gate_started.set()
        gate_release.wait(timeout=3.0)
        return _structured(info, {"intent": "answer", "execution_path": "answer", "reply": f"唯一持久回答 #{call_count}"})

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(slow_answer))

    # 1. 并发场景：标签页 A 发送 turn-concurrent-1 正在执行中
    holder: dict[str, object] = {}

    def tab_a_send() -> None:
        holder["resp"] = client.post(
            f"/api/v1/projects/{project_id}/superagent/conversations/{conv_id}/messages/stream",
            headers=tester,
            json={"message": "请解释测试幂等策略", "mode": "auto", "client_message_id": "turn-concurrent-1"},
        )

    thread_a = threading.Thread(target=tab_a_send, daemon=True)
    thread_a.start()
    assert gate_started.wait(timeout=5.0)

    # 标签页 B 在 A 运行期间用相同 client_message_id 重试 -> 返回 running 状态且不触发第二次模型调用
    dup_running = client.post(
        f"/api/v1/projects/{project_id}/superagent/conversations/{conv_id}/messages/stream",
        headers=tester,
        json={"message": "请解释测试幂等策略", "mode": "auto", "client_message_id": "turn-concurrent-1"},
    )
    assert dup_running.status_code == 200
    dup_events = _parse_sse_events(dup_running.text)
    done_running = next(payload for name, payload in dup_events if name == "done")
    assert done_running["idempotent_reused"] is True
    assert done_running["turn_phase"] == "running"

    # 标签页 C 在 A 运行期间发送不同消息 -> 返回 409 CONVERSATION_TURN_IN_PROGRESS
    conflict_tab = client.post(
        f"/api/v1/projects/{project_id}/superagent/conversations/{conv_id}/messages/stream",
        headers=tester,
        json={"message": "并发插队的另一条问题", "mode": "auto", "client_message_id": "turn-concurrent-other"},
    )
    assert conflict_tab.status_code == 409
    assert conflict_tab.json()["code"] == "CONVERSATION_TURN_IN_PROGRESS"

    gate_release.set()
    thread_a.join(timeout=8.0)
    resp_a = holder["resp"]
    assert resp_a.status_code == 200
    events_a = _parse_sse_events(resp_a.text)
    assert any(name == "accepted" for name, _ in events_a)
    done_a = next(payload for name, payload in events_a if name == "done")
    assert done_a["reply"] == "唯一持久回答 #1"
    assert done_a["client_message_id"] == "turn-concurrent-1"

    # 2. 完成后同键同内容重放（模拟双击或丢失 SSE 完成后重试） -> 直接返回原结果，零新模型调用、零重复用户消息
    replay = client.post(
        f"/api/v1/projects/{project_id}/superagent/conversations/{conv_id}/messages/stream",
        headers=tester,
        json={"message": "请解释测试幂等策略", "mode": "auto", "client_message_id": "turn-concurrent-1"},
    )
    assert replay.status_code == 200
    done_replay = next(payload for name, payload in _parse_sse_events(replay.text) if name == "done")
    assert done_replay["idempotent_reused"] is True
    assert done_replay["reply"] == "唯一持久回答 #1"
    assert call_count == 1

    # 3. 丢失 SSE 后通过 turns/{client_message_id} 查询快照恢复
    snap = client.get(
        f"/api/v1/projects/{project_id}/superagent/conversations/{conv_id}/turns/turn-concurrent-1",
        headers=tester,
    )
    assert snap.status_code == 200
    assert snap.json()["phase"] == "completed"
    assert snap.json()["reply"] == "唯一持久回答 #1"

    # 4. 同键不同内容 -> 409 IDEMPOTENCY_CONFLICT
    changed = client.post(
        f"/api/v1/projects/{project_id}/superagent/conversations/{conv_id}/messages/stream",
        headers=tester,
        json={"message": "被篡改的新问题内容", "mode": "auto", "client_message_id": "turn-concurrent-1"},
    )
    assert changed.status_code == 409
    assert changed.json()["code"] == "IDEMPOTENCY_CONFLICT"

    with SessionLocal() as db:
        user_msgs = db.query(AgentMessage).filter_by(session_id=conv_id, role="user").all()
        assert len(user_msgs) == 1
        assert db.query(SuperAgentTask).filter_by(project_id=project_id).count() == 0


def test_v1_auto_single_routing_clarification_continuity_and_policy_revalidation(
    client: TestClient, monkeypatch,
) -> None:
    _admin, tester, _org, project_id = _bootstrap_workspace(client, "v1route")
    conv_id = client.post(
        f"/api/v1/projects/{project_id}/superagent/conversations",
        headers=tester,
        json={"title": "V1 单次路由测试"},
    ).json()["id"]

    supervisor_calls: list[str] = []

    def instrumented_model(messages, info):
        props = (info.output_tools[0].parameters_json_schema or {}).get("properties", {}) if info.output_tools else {}
        text = _prompt(messages)
        if "execution_path" in props:
            supervisor_calls.append(text)
            if "补充信息" not in text and "明确范围" not in text:
                return _structured(
                    info,
                    {"intent": "clarify", "execution_path": "clarify", "reply": "请补充目标模块名称。"},
                )
            return _structured(
                info,
                {
                    "intent": "delegate",
                    "execution_path": "delegate",
                    "candidate_role": "case_designer",
                    "risk": "low",
                    "normalized_goal": "为订单支付模块生成边界测试用例",
                    "reply": "信息已齐备，正在为你启动用例设计任务。",
                },
            )
        if "items" in props:
            return _structured(
                info,
                {
                    "summary": "已生成订单支付用例草稿",
                    "items": [
                        {
                            "item_id": "case-v1-1",
                            "title": "订单支付超时幂等验证",
                            "case_type": "api",
                            "priority": "P0",
                            "steps": [{"step": "重复提交支付", "expected": "返回幂等结果"}],
                            "expected_result": "不重复扣款",
                        }
                    ],
                },
            )
        if "passed" in props:
            return _structured(info, {"passed": True, "score": 95, "summary": "通过", "issues": []})
        return _structured(info, {"summary": "分析完成", "findings": ["ok"]})

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(instrumented_model))

    # 1. 首轮进入澄清（不创建任务，Supervisor 调用 1 次）
    turn1 = client.post(
        f"/api/v1/projects/{project_id}/superagent/conversations/{conv_id}/messages/stream",
        headers=tester,
        json={"message": "帮我生成边界测试用例", "mode": "auto", "client_message_id": "turn-clarify-1"},
    )
    assert turn1.status_code == 200
    done1 = next(payload for name, payload in _parse_sse_events(turn1.text) if name == "done")
    assert done1["clarification_pending"] is True
    assert done1["task_created"] is False
    assert len(supervisor_calls) == 1

    # 2. 第二轮补充澄清 -> 延续原目标，仅触发 1 次 Supervisor 路由决策（总计 2 次，而非 3 次！）并创建 1 个任务
    turn2 = client.post(
        f"/api/v1/projects/{project_id}/superagent/conversations/{conv_id}/messages/stream",
        headers=tester,
        json={"message": "订单支付模块", "mode": "auto", "client_message_id": "turn-clarify-2"},
    )
    assert turn2.status_code == 200
    done2 = next(payload for name, payload in _parse_sse_events(turn2.text) if name == "done")
    assert done2["task_created"] is True
    task_id = done2["task_id"]
    assert task_id is not None
    assert len(supervisor_calls) == 2
    assert "帮我生成边界测试用例" in supervisor_calls[1] and "订单支付模块" in supervisor_calls[1]

    _wait_task_settled(client, tester, project_id, task_id, timeout=10.0)
    with SessionLocal() as db:
        task = db.get(SuperAgentTask, task_id)
        assert task is not None
        assert task.session_id == conv_id
        routing = (task.effective_team_snapshot_json or {}).get("routing") or {}
        assert routing.get("reused_from_conversation") is True
        assert routing.get("revalidated_reason") is None
        user_msgs = db.query(AgentMessage).filter_by(session_id=conv_id, role="user").all()
        assert len(user_msgs) == 2

    # 3. 策略变化时必须重评并记录原因
    with SessionLocal() as db:
        user = db.get(User, task.created_by)
        assert user is not None
        auth = AuthContext(user_id=user.id, username=user.username, is_admin=user.is_admin)
        stale_handoff = ValidatedRouteHandoff(
            actor_user_id=user.id,
            project_id=project_id,
            session_id=conv_id,
            user_message_id=1,
            client_message_id="turn-stale-policy",
            context_revision=1,
            context_fingerprint=compute_context_fingerprint(task.page_context_json or {}),
            team_id=task.team_id or 1,
            team_version=1,
            policy_fingerprint=compute_policy_fingerprint({"team_id": 999, "team_version": 999}, "tester"),
            decision={"execution_path": "delegate", "candidate_role": "case_designer", "risk": "low", "reason": "old"},
            supervisor_reply={"reply": "old"},
        )
        before_calls = len(supervisor_calls)
        res = TaskOrchestrator.create_task(
            db, auth, project_id,
            {"goal": "明确范围：重新验证策略变更", "mode": "auto", "session_id": conv_id},
            validated_route=stale_handoff,
        )
        assert len(supervisor_calls) == before_calls + 1
        reval_routing = (res["task"].effective_team_snapshot_json or {}).get("routing") or {}
        assert reval_routing.get("reused_from_conversation") is False
        assert reval_routing.get("revalidated_reason") == "policy_changed"
        time.sleep(0.05)
