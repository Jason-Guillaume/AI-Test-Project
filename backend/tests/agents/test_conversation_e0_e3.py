"""E0 持久会话轮次断线重连、E2 跨角色事件流脱敏与 E3 关键事件持久化重放验收单测。"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.messages import (
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    ThinkingPart,
    ThinkingPartDelta,
)
from pydantic_ai.models.function import DeltaThinkingPart, DeltaToolCall, FunctionModel

from app.core.database import SessionLocal
from app.core.deps import AuthContext
from app.modules.agents import conversation_router, role_runtime
from app.modules.agents.closure_models import SuperAgentIdempotencyRecord
from app.modules.agents.conversation_signal_bus import LiveFrame, ObserverChannel
from app.modules.agents.conversation_stream_hub import conversation_turn_hub
from app.modules.agents.conversation_turns import turn_operation_name
from app.modules.agents.models import AgentMessage, ModelConfig
from app.modules.agents.reviewer_service import ReviewerService
from app.modules.agents.role_stream_runner import RoleStream, read_role_model_stream
from app.modules.agents.workspace_models import (
    SuperAgentArtifact,
    SuperAgentArtifactRevision,
    SuperAgentEvent,
    SuperAgentTask,
)
from tests.conftest import register_and_login
from tests.test_superagent_journeys import _bootstrap_workspace
from tests.test_superagent_model_runtime import _structured


@pytest.fixture(autouse=True)
def _cleanup_turn_runtime() -> Iterator[None]:
    yield
    conversation_turn_hub.wait_all_idle(timeout=5.0)
    from app.modules.agents.conversation_recovery import _CANCELLED_TURNS

    _CANCELLED_TURNS.clear()


def _parse_sse(body: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for block in body.strip().split("\n\n"):
        ev_name, ev_id, data_lines = "message", None, []
        for line in block.splitlines():
            if line.startswith("event:"):
                ev_name = line.split(":", 1)[1].strip()
            elif line.startswith("id:"):
                ev_id = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].strip())
        if data_lines:
            frames.append({"event": ev_name, "id": ev_id, "data": json.loads("\n".join(data_lines))})
    return frames


def test_e0_sse_disconnect_does_not_cancel_turn_and_reconnect_replays(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E0: SSE 观察者断连仅释放订阅，后台轮次与租约续期继续执行，断线后可按游标重连获取完整结果。"""
    _admin, tester, _org, project_id = _bootstrap_workspace(client, "e0disc")
    conv_url = f"/api/v1/projects/{project_id}/superagent/conversations"
    conv_id = client.post(conv_url, headers=tester, json={"title": "断线续跑验证"}).json()["id"]

    model_started = threading.Event()
    allow_finish = threading.Event()
    model_calls = {"n": 0}
    renew_calls: list[int] = []
    orig_renew = conversation_router.renew_conversation_turn_lease

    def spy_renew(turn_id: int, token: str) -> bool:
        renew_calls.append(turn_id)
        return orig_renew(turn_id, token)

    monkeypatch.setattr(conversation_router, "CONVERSATION_HEARTBEAT_SECONDS", 0.05)
    monkeypatch.setattr(conversation_router, "CONVERSATION_LEASE_RENEW_INTERVAL_SECONDS", 0.04)
    monkeypatch.setattr(conversation_router, "renew_conversation_turn_lease", spy_renew)

    async def slow_stream(_messages, info):
        model_calls["n"] += 1
        out_name = info.output_tools[0].name
        model_started.set()
        yield {0: DeltaToolCall(name=out_name, json_args='{"reply": "前段内容，')}
        await asyncio.to_thread(allow_finish.wait, 5.0)
        yield {0: DeltaToolCall(name=None, json_args='断线后继续完成。", "intent": "answer", "execution_path": "answer"}')}

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(stream_function=slow_stream))

    # 1. 模拟观察者 1 受理并读取 turn.accepted 后立即断开 SSE 连接
    with SessionLocal() as db:
        from app.modules.system.models import User

        user = db.query(User).filter(User.username.like("sa_tester_e0disc%")).one()
        auth = AuthContext(user_id=user.id, username=user.username, is_admin=False)
        payload = {"message": "断线继续执行测试", "mode": "direct", "client_message_id": "turn-disconnect-1"}
        turn_id, client_msg_id, user_msg_id, tok, replayed = conversation_router.accept_conversation_turn_with_lease(
            db, auth, project_id, conv_id, payload=payload
        )
        assert replayed is None

    async def disconnect_after_accepted() -> str:
        gen = conversation_router._stream_conversation_reply(
            auth, project_id, conv_id, payload, accepted_turn=(turn_id, client_msg_id, user_msg_id, tok), replayed=None
        )
        first = await gen.__anext__()
        await gen.aclose()
        return first

    first_frame = _parse_sse(asyncio.run(disconnect_after_accepted()))[0]
    assert first_frame["event"] == "accepted"
    accepted_cursor = int(first_frame["id"])
    assert accepted_cursor > 0
    assert model_started.wait(timeout=5.0)

    # 断连后租约续期仍在后台运行
    time.sleep(0.15)
    assert len(renew_calls) >= 2

    # 2. 观察者 2 在执行期间通过重连端点接入并放行模型完成
    holder: dict[str, Any] = {}

    def run_observer_2() -> None:
        holder["resp"] = client.get(
            f"{conv_url}/{conv_id}/turns/turn-disconnect-1/events/stream",
            headers={**tester, "Last-Event-ID": str(accepted_cursor)},
        )

    obs2 = threading.Thread(target=run_observer_2, daemon=True)
    obs2.start()
    time.sleep(0.08)
    allow_finish.set()
    obs2.join(timeout=8.0)
    conversation_turn_hub.wait_all_idle(timeout=5.0)

    assert holder["resp"].status_code == 200
    obs2_frames = _parse_sse(holder["resp"].text)
    assert any(f["event"] == "turn.snapshot" for f in obs2_frames)
    done_frame = next(f["data"] for f in obs2_frames if f["event"] == "done")
    assert done_frame["reply"] == "前段内容，断线后继续完成。"
    assert model_calls["n"] == 1

    # 3. 验证 1 条用户消息、1 条助手消息、1 个完成态轮次，无重复
    with SessionLocal() as db:
        assert db.query(AgentMessage).filter_by(session_id=conv_id, role="user").count() == 1
        assert db.query(AgentMessage).filter_by(session_id=conv_id, role="assistant").count() == 1
        rec = db.get(SuperAgentIdempotencyRecord, turn_id)
        assert rec is not None and rec.status == "completed"


def test_e0_bounded_observer_backpressure_never_drops_milestones_or_terminal() -> None:
    """E0: 观察者有界队列发生背压时仅丢弃临时 delta，绝不丢弃里程碑与终态事件。"""
    async def _run() -> tuple[list[str], int]:
        loop = asyncio.get_running_loop()
        ch = ObserverChannel(loop, maxsize=6)
        for idx in range(25):
            ch.push(
                LiveFrame(
                    event_name="session.message.delta", event_type="session.message.delta",
                    envelope={"idx": idx}, sse_text=f"delta-{idx}", persisted_id=None,
                    is_ephemeral=True, is_terminal=False,
                )
            )
        ch.push(
            LiveFrame(
                event_name="session.message.completed", event_type="session.message.completed",
                envelope={"ok": True}, sse_text="completed", persisted_id=101,
                is_ephemeral=False, is_terminal=False,
            )
        )
        ch.push(
            LiveFrame(
                event_name="done", event_type="stream.done",
                envelope={"phase": "completed"}, sse_text="done", persisted_id=None,
                is_ephemeral=False, is_terminal=True,
            )
        )
        drained: list[str] = []
        while True:
            item = await ch.get(timeout=0.05)
            if item is None:
                break
            drained.append(item.event_name)
        return drained, ch.dropped_ephemeral_count

    names, dropped = asyncio.run(_run())
    assert dropped >= 20
    assert "session.message.completed" in names
    assert names[-1] == "done"


def test_e0_cancel_scope_redis_signal_and_single_reconciliation_no_blind_replay(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E0: 显式取消精确作用域到轮次、写入 Redis 信号、不影响已委派任务；过期不确定副作用仅对账一次不盲目重放。"""
    _admin, tester, _org, project_id = _bootstrap_workspace(client, "e0cancel")
    conv_url = f"/api/v1/projects/{project_id}/superagent/conversations"
    conv_id = client.post(conv_url, headers=tester, json={"title": "取消与对账测试"}).json()["id"]

    # 先创建一个处于 waiting_input 的关联任务，验证取消新轮次绝不隐式取消已委派任务
    task_resp = client.post(
        f"/api/v1/projects/{project_id}/superagent/tasks",
        headers=tester,
        json={
            "goal": "已委派任务不受取消影响",
            "mode": "plan_first",
            "session_id": conv_id,
            "nodes": [{"node_key": "n1", "title": "分析", "role_template": "api_analyst"}],
        },
    )
    assert task_resp.status_code == 201
    delegated_task_id = task_resp.json()["task"]["id"]

    redis_writes: list[int] = []
    from app.modules.agents import conversation_recovery

    monkeypatch.setattr(conversation_recovery, "write_turn_cancel_signal", lambda tid, **_kw: redis_writes.append(tid) or True)

    # 构造一条运行中轮次并显式取消（带鉴权与幂等性校验）
    with SessionLocal() as db:
        from app.modules.system.models import User

        user = db.query(User).filter(User.username.like("sa_tester_e0cancel%")).one()
        rec = SuperAgentIdempotencyRecord(
            project_id=project_id, actor_user_id=user.id, operation=turn_operation_name(conv_id),
            idempotency_key="turn-cancel-scoped", request_fingerprint="fp-cancel-1",
            resource_type="conversation_turn", resource_id=1, status="running",
            lease_expires_at=datetime.now(UTC) + timedelta(seconds=120),
            expires_at=datetime.now(UTC) + timedelta(hours=24),
            response_json={"phase": "running", "user_message_id": 1, "attempt_epoch": 1, "attempt_token": "tok-c1"},
        )
        db.add(rec)
        db.commit()
        cancel_turn_id = rec.id

    c1 = client.post(f"{conv_url}/{conv_id}/turns/turn-cancel-scoped/cancel", headers=tester)
    assert c1.status_code == 200 and c1.json()["cancelled"] is True and c1.json()["phase"] == "cancelled"
    assert cancel_turn_id in redis_writes
    # 重复取消幂等
    c2 = client.post(f"{conv_url}/{conv_id}/turns/turn-cancel-scoped/cancel", headers=tester)
    assert c2.status_code == 200 and c2.json()["cancelled"] is True

    # 已委派任务未被取消，且 turn.cancelled 事件已落库
    with SessionLocal() as db:
        task_after = db.get(SuperAgentTask, delegated_task_id)
        assert task_after is not None and task_after.phase != "cancelled"
        assert db.query(SuperAgentEvent).filter_by(session_id=conv_id, event_family="turn.cancelled").count() == 1

    # 过期租约 + 不确定副作用标记 -> 仅对账一次标记 failed(TURN_LEASE_EXPIRED_RECONCILED)，零模型重放
    llm_calls = {"n": 0}
    monkeypatch.setattr(
        role_runtime,
        "build_pydantic_ai_model",
        lambda _db, _cfg: FunctionModel(lambda _m, info: (llm_calls.__setitem__("n", llm_calls["n"] + 1) or _structured(info, {"intent": "answer", "execution_path": "answer", "reply": "不应重放"}))),
    )
    payload_unc = {"message": "执行写工具后宕机", "mode": "direct", "client_message_id": "turn-uncertain-1"}
    from app.modules.agents.conversation_turns import compute_turn_fingerprint

    with SessionLocal() as db:
        from app.modules.system.models import User

        user = db.query(User).filter(User.username.like("sa_tester_e0cancel%")).one()
        rec_u = SuperAgentIdempotencyRecord(
            project_id=project_id, actor_user_id=user.id, operation=turn_operation_name(conv_id),
            idempotency_key="turn-uncertain-1",
            request_fingerprint=compute_turn_fingerprint(conv_id, payload_unc),
            resource_type="conversation_turn", resource_id=2, status="running",
            lease_expires_at=datetime.now(UTC) - timedelta(seconds=30),
            expires_at=datetime.now(UTC) + timedelta(hours=24),
            response_json={
                "phase": "running", "user_message_id": 2, "attempt_epoch": 1,
                "attempt_token": "tok-u1", "has_uncertain_side_effect": True,
            },
        )
        db.add(rec_u)
        db.commit()

    r_rec = client.post(f"{conv_url}/{conv_id}/messages/stream", headers=tester, json=payload_unc)
    assert r_rec.status_code == 200
    done_u = next(f["data"] for f in _parse_sse(r_rec.text) if f["event"] == "done")
    assert done_u["turn_phase"] == "failed" and done_u["error_code"] == "TURN_LEASE_EXPIRED_RECONCILED"
    assert llm_calls["n"] == 0


def test_e2_thinking_suppressed_json_guarded_and_reviewer_event_sink(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E2: 彻底屏蔽 ThinkingPart/Delta 与半截结构化 JSON，Reviewer 与结构化角色走共享脱敏事件槽。"""
    class _Out(BaseModel):
        reply: str

    # 1. ThinkingPart/Delta 绝不发射，TextPart 中的半截 JSON 不透传原始结构
    captured: list[tuple[str, dict[str, Any]]] = []
    deltas: list[dict[str, Any]] = []
    stream = RoleStream(
        on_reply=lambda _t: None,
        cancelled=lambda: False,
        on_event=lambda t, p: captured.append((t, p)),
        on_delta=lambda p: deltas.append(p),
        emit_text_deltas=True,
    )

    async def thinking_and_json_stream(_messages, info):
        yield {0: DeltaThinkingPart(content="SECRET_CHAIN_OF_THOUGHT")}
        yield {1: DeltaToolCall(name=info.output_tools[0].name, json_args='{"reply": "脱敏安全回复"}')}

    agent = Agent(output_type=_Out)
    asyncio.run(
        read_role_model_stream(
            agent, "hi", {"model": FunctionModel(stream_function=thinking_and_json_stream)},
            stream=stream, cfg=None, role="supervisor", attempt_id="e2-att-1", attempt_no=1, started=time.monotonic(),
        )
    )
    assert not any(t == "model.thinking.delta" for t, _ in captured)
    assert "SECRET_CHAIN_OF_THOUGHT" not in json.dumps(captured + [("delta", d) for d in deltas], ensure_ascii=False)
    assert "".join(d["delta_text"] for d in deltas) == "脱敏安全回复"

    # 验证直接传入 TextPart JSON 前缀不会泄露 '{' 或 '"intent"'，且 emit_text_deltas=False 零 delta
    from app.modules.agents.role_stream_runner import _AttemptStreamState, _handle_part_delta, _handle_part_start

    json_deltas: list[dict[str, Any]] = []
    s_json = RoleStream(on_reply=lambda _t: None, cancelled=lambda: False, on_delta=json_deltas.append, emit_text_deltas=True)
    st_json = _AttemptStreamState(attempt_id="a1", started=time.monotonic())
    _handle_part_start(PartStartEvent(index=0, part=ThinkingPart(content="RAW_THINK")), s_json, st_json, set())
    _handle_part_delta(PartDeltaEvent(index=0, delta=ThinkingPartDelta(content_delta="MORE_THINK")), s_json, st_json)
    _handle_part_start(PartStartEvent(index=1, part=TextPart(content='{"intent": "answer", ')), s_json, st_json, set())
    _handle_part_delta(PartDeltaEvent(index=1, delta=TextPartDelta(content_delta='"reply": "干净正文"}')), s_json, st_json)
    assert "".join(d["delta_text"] for d in json_deltas) == "干净正文"
    assert not any("{" in d["delta_text"] or "intent" in d["delta_text"] for d in json_deltas)

    struct_deltas: list[dict[str, Any]] = []
    s_struct = RoleStream(on_reply=lambda _t: None, cancelled=lambda: False, on_delta=struct_deltas.append, emit_text_deltas=False)
    st_struct = _AttemptStreamState(attempt_id="a2", started=time.monotonic())
    _handle_part_start(PartStartEvent(index=0, part=TextPart(content="不应该发给客户端")), s_struct, st_struct, set())
    assert struct_deltas == []

    # 2. Reviewer 共享脱敏事件槽发射生命周期、模型尝试与复审事件，绝不落库 delta/thinking
    admin, tester, org_id, project_id = _bootstrap_workspace(client, "e2rev")
    task_id = client.post(
        f"/api/v1/projects/{project_id}/superagent/tasks",
        headers=tester,
        json={"goal": "复审事件槽测试", "mode": "direct"},
    ).json()["task"]["id"]

    with SessionLocal() as db:
        model_row = db.query(ModelConfig).filter_by(organization_id=org_id).first()
        if model_row is not None:
            model_row.provider = "openai_compatible"
            db.commit()

    monkeypatch.setattr(
        role_runtime,
        "build_pydantic_ai_model",
        lambda _db, _cfg: FunctionModel(
            lambda _m, info: _structured(info, {"decision": "passed", "score": 92, "summary": "断言充分", "issues": [], "suggestions": []})
        ),
    )
    rev_live_events: list[tuple[str, dict[str, Any]]] = []
    with SessionLocal() as db:
        task = db.get(SuperAgentTask, task_id)
        assert task is not None
        art = SuperAgentArtifact(
            project_id=project_id, task_id=task.id, artifact_type="test_case",
            title="订单用例草稿", status="draft", current_revision=1,
        )
        db.add(art)
        db.flush()
        db.add(
            SuperAgentArtifactRevision(
                artifact_id=art.id, project_id=project_id, revision_no=1,
                content_json={"items": [{"title": "订单幂等边界权限测试", "expected_result": "返回 200", "assertions": ["status==200"]}]},
            )
        )
        db.commit()
        res = ReviewerService.review_artifact(db, task=task, artifact=art, on_event=lambda t, p: rev_live_events.append((t, p)))
        db.commit()
        assert res["decision"] == "passed"
        persisted_types = {e.event_family for e in db.query(SuperAgentEvent).filter_by(task_id=task.id).all()}

    live_types = {t for t, _ in rev_live_events}
    assert {"worker.progress", "model.attempt.started", "session.non_streaming", "usage.updated"} <= live_types
    assert "model.thinking.delta" not in live_types
    assert {"worker.progress", "model.attempt.started", "artifact.reviewed", "human.input.required"} <= persisted_types
    assert "session.non_streaming" not in persisted_types
    assert "session.message.delta" not in persisted_types


def test_e3_event_persistence_cursor_reset_legacy_unavailable_and_isolation(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E3: 持久化事件关联字段、游标过期重置、旧轮次 history_available=false 与跨项目/跨轮次隔离。"""
    admin, tester, _org, project_a = _bootstrap_workspace(client, "e3hist")
    conv_url = f"/api/v1/projects/{project_a}/superagent/conversations"
    conv1 = client.post(conv_url, headers=tester, json={"title": "历史事件会话1"}).json()["id"]
    conv2 = client.post(conv_url, headers=tester, json={"title": "历史事件会话2"}).json()["id"]

    async def tool_and_reply(messages, info):
        has_ret = any(getattr(p, "part_kind", "") == "tool-return" for m in messages for p in m.parts)
        if not has_ret:
            yield {0: DeltaToolCall(name="query_project", json_args="{}", tool_call_id="call_e3_1")}
            return
        yield {0: DeltaToolCall(name=info.output_tools[0].name, json_args='{"reply": "历史查询已完成", "intent": "answer", "execution_path": "answer"}')}

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(stream_function=tool_and_reply))
    r = client.post(
        f"{conv_url}/{conv1}/messages/stream",
        headers=tester,
        json={"message": "统计项目情况", "mode": "direct", "client_message_id": "turn-e3-1"},
    )
    assert r.status_code == 200

    # 1. 轮次历史查询返回持久化事件、关联字段完整、绝无瞬态 delta
    hist = client.get(f"{conv_url}/{conv1}/turns/turn-e3-1/events", headers=tester)
    assert hist.status_code == 200
    hdata = hist.json()
    assert hdata["history_available"] is True
    assert hdata["earliest_event_id"] > 0 and hdata["latest_event_id"] >= hdata["earliest_event_id"]
    ev_types = {it["event_type"] for it in hdata["items"]}
    assert {"turn.accepted", "context.resolved", "model.attempt.started", "tool.started", "tool.completed", "session.message.completed", "usage.updated"} <= ev_types
    assert "session.message.delta" not in ev_types
    tool_ev = next(it for it in hdata["items"] if it["event_type"] == "tool.started")
    assert tool_ev["persisted"] is True and tool_ev["cursor"] == tool_ev["event_id"]
    assert tool_ev["turn_id"] == hdata["turn_id"] and tool_ev["call_id"] == "call_e3_1"

    # 2. 游标过期（超出最新 ID）触发 cursor.expired + turn.snapshot(reset=True)
    exp_resp = client.get(
        f"{conv_url}/{conv1}/turns/turn-e3-1/events/stream",
        headers={**tester, "Last-Event-ID": "999999"},
    )
    assert exp_resp.status_code == 200
    exp_frames = _parse_sse(exp_resp.text)
    assert any(f["event"] == "cursor.expired" and f["data"]["payload"]["action"] == "snapshot_reset" for f in exp_frames)
    assert any(f["event"] == "turn.snapshot" and f["data"]["payload"]["reset"] is True for f in exp_frames)
    assert any(f["event"] == "done" and f["data"]["reply"] == "历史查询已完成" for f in exp_frames)

    # 3. 缺少持久化事件的旧轮次明确返回 history_available=False，绝不伪造活动
    with SessionLocal() as db:
        from app.modules.system.models import User

        user = db.query(User).filter(User.username.like("sa_tester_e3hist%")).one()
        legacy = SuperAgentIdempotencyRecord(
            project_id=project_a, actor_user_id=user.id, operation=turn_operation_name(conv1),
            idempotency_key="turn-legacy-no-events", request_fingerprint="fp-legacy",
            resource_type="conversation_turn", resource_id=1, status="completed",
            expires_at=datetime.now(UTC) + timedelta(hours=24),
            response_json={"phase": "completed", "reply": "历史旧回复"},
        )
        db.add(legacy)
        db.commit()

    leg_resp = client.get(f"{conv_url}/{conv1}/turns/turn-legacy-no-events/events", headers=tester)
    assert leg_resp.status_code == 200
    assert leg_resp.json()["history_available"] is False
    assert leg_resp.json()["items"] == []

    # 会话级 /events 投影中同时区分新旧轮次
    sess_hist = client.get(f"{conv_url}/{conv1}/events", headers=tester).json()
    turns_by_key = {t["client_message_id"]: t for t in sess_hist["turns"]}
    assert turns_by_key["turn-e3-1"]["history_available"] is True
    assert turns_by_key["turn-legacy-no-events"]["history_available"] is False

    # 4. 跨轮次/跨会话、跨用户、跨项目隔离校验均返回 404
    assert client.get(f"{conv_url}/{conv2}/events", headers=tester, params={"turn_id": hdata["turn_id"]}).status_code == 404
    _, outsider_tok = register_and_login(client, "outsider_e3", "outsider_e3@example.com")
    outsider = {"Authorization": f"Bearer {outsider_tok}"}
    assert client.get(f"{conv_url}/{conv1}/events", headers=outsider).status_code in {403, 404}
    assert client.get(f"{conv_url}/{conv1}/turns/turn-e3-1/events/stream", headers=outsider).status_code in {403, 404}
    assert client.get(f"{conv_url}/{conv1}/turns/turn-e3-1/events", headers=admin).status_code == 404
