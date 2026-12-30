"""Track A 实时流式事件契约、统一信封、降级重置、独立心跳/租约续期、停止回复与 Track B7 服务端分页验收测试。"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from app.core.database import SessionLocal
from app.modules.agents import conversation_router, role_runtime
from app.modules.agents.conversation_stream_hub import TurnExecution
from app.modules.agents.event_envelope import build_event_envelope, resolve_event_family
from app.modules.agents.event_store import emit_event, serialize_event_envelope
from app.modules.agents.models import ModelConfig
from app.modules.agents.role_stream_runner import RoleStream, read_role_model_stream
from app.modules.agents.toolset_builder import is_session_cancelled
from app.modules.agents.workspace_models import SuperAgentEvent
from tests.test_superagent_journeys import _bootstrap_workspace
from tests.test_superagent_model_runtime import _model, _structured


@pytest.fixture(autouse=True)
def _clear_cancel_state() -> Iterator[None]:
    yield
    from app.modules.agents.conversation_recovery import _CANCELLED_TURNS
    from app.modules.agents.toolset_builder import _CANCELLED_SESSIONS

    _CANCELLED_SESSIONS.clear()
    _CANCELLED_TURNS.clear()


def _parse_sse_frames(body: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for block in body.strip().split("\n\n"):
        ev_name = "message"
        ev_id: str | None = None
        data_lines: list[str] = []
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


def test_unified_event_envelope_schema_redaction_and_bounding() -> None:
    """验证 schema_version=1.0 统一信封字段、家族归类、敏感脱敏与 <= 2KB 摘要裁剪。"""
    big_text = "x" * 5000
    env = build_event_envelope(
        event_type="tool.started",
        project_id=12,
        session_id=45,
        turn_id=89,
        task_id=31,
        worker_id=7,
        attempt_id="turn-89-att-1",
        sequence=142,
        event_id=142,
        correlation_id="corr_45_89",
        attempt_no=1,
        plan_version=2,
        trace_id="trace_abc",
        job_id=108,
        job_event_id=512,
        payload={
            "api_key": "sk-secret-value-123456",
            "args_summary": {"raw": big_text},
        },
    )
    assert env["schema_version"] == "1.0"
    assert env["event_id"] == 142 and env["id"] == 142 and env["sequence"] == 142
    assert env["worker_id"] == 7 and env["worker_run_id"] == 7
    assert env["attempt_id"] == "turn-89-att-1" and env["attempt_no"] == 1
    assert env["event_family"] == "tool" and env["event_type"] == "tool.started"
    assert env["plan_version"] == 2 and env["job_id"] == 108 and env["job_event_id"] == 512
    assert "sk-secret-value-123456" not in json.dumps(env, ensure_ascii=False)
    assert env["payload"]["args_summary"]["truncated"] is True
    assert len(json.dumps(env["payload"]["args_summary"], ensure_ascii=False).encode("utf-8")) <= 2048
    assert resolve_event_family("rag.retrieval.completed") == "context"
    assert resolve_event_family("model.fallback.triggered") == "model"
    assert resolve_event_family("worker.progress") == "delegation"
    assert resolve_event_family("cursor.expired") == "system"


def test_native_streaming_deltas_non_streaming_state_and_tool_dedup(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证原生 run_stream_events 真实增量块、非流式显式状态、零逐 Token 写库与工具去重。"""
    _admin, tester, _org, project_id = _bootstrap_workspace(client, "rtstream")
    conv_url = f"/api/v1/projects/{project_id}/superagent/conversations"
    conv_id = client.post(conv_url, headers=tester, json={"title": "原生流式测试"}).json()["id"]

    async def streaming_fn(_messages, info):
        out_name = info.output_tools[0].name
        yield {0: DeltaToolCall(name=out_name, json_args='{"reply": "第一段')}
        await asyncio.sleep(0)
        yield {0: DeltaToolCall(name=None, json_args='，第二段')}
        await asyncio.sleep(0)
        yield {0: DeltaToolCall(name=None, json_args='，结束。", "intent": "answer", "execution_path": "answer"}')}

    monkeypatch.setattr(
        role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(stream_function=streaming_fn)
    )
    resp = client.post(
        f"{conv_url}/{conv_id}/messages/stream",
        headers=tester,
        json={"message": "请分块流式回答", "mode": "direct", "client_message_id": "turn-delta-1"},
    )
    assert resp.status_code == 200, resp.text
    frames = _parse_sse_frames(resp.text)
    assert all(f["id"] is not None for f in frames)
    assert all(f["data"]["schema_version"] == "1.0" for f in frames)

    deltas = [f["data"] for f in frames if f["event"] == "session.message.delta"]
    assert len(deltas) == 3
    assert [d["payload"]["content_seq"] for d in deltas] == [0, 1, 2]
    assert all(d["payload"]["delivery_mode"] == "delta" for d in deltas)
    assert "".join(d["payload"]["delta_text"] for d in deltas) == "第一段，第二段，结束。"

    ev_types = {f["data"]["event_type"] for f in frames}
    assert {"turn.accepted", "context.resolved", "rag.retrieval.started", "skill.index.loaded", "model.attempt.started", "session.message.completed", "usage.updated", "stream.done"} <= ev_types
    completed = next(f["data"] for f in frames if f["event"] == "session.message.completed")
    assert completed["payload"]["delivery_mode"] == "snapshot"
    assert completed["payload"]["cumulative_text"] == "第一段，第二段，结束。"

    # 绝不逐 Token 写 PostgreSQL
    with SessionLocal() as db:
        assert db.query(SuperAgentEvent).filter_by(event_family="session.message.delta").count() == 0

    # 非流式模型（stream_function is None）必须发射 session.non_streaming 且不伪造增量块
    monkeypatch.setattr(
        role_runtime,
        "build_pydantic_ai_model",
        lambda _db, _cfg: FunctionModel(lambda _m, info: _structured(info, {"intent": "answer", "execution_path": "answer", "reply": "非流式完整回答。"})),
    )
    resp_ns = client.post(
        f"{conv_url}/{conv_id}/messages/stream",
        headers=tester,
        json={"message": "非流式测试", "mode": "direct", "client_message_id": "turn-nonstream-1"},
    )
    assert resp_ns.status_code == 200
    ns_frames = _parse_sse_frames(resp_ns.text)
    assert any(f["event"] == "session.non_streaming" and f["data"]["payload"]["reason"] == "model_capability_disabled" for f in ns_frames)
    attempt_ev = next(f["data"] for f in ns_frames if f["event"] == "model.attempt.started")
    assert attempt_ev["payload"]["streaming_supported"] is False
    assert not [f for f in ns_frames if f["event"] == "session.message.delta"]
    done_ns = next(f["data"] for f in ns_frames if f["event"] == "done")
    assert done_ns["reply"] == "非流式完整回答。"


def test_role_stream_runner_forwards_live_tools_and_deduplicates_wrapper_events() -> None:
    """验证 run_stream_events 转发 FunctionToolCall/Result 且在外部包装器已上报时不重复发射。"""
    class _Out(BaseModel):
        reply: str

    agent = Agent(output_type=_Out)

    @agent.tool_plain
    def lookup(item: str) -> str:
        return f"found:{item}"

    async def tool_then_reply(messages, info):
        has_ret = any(getattr(p, "part_kind", "") == "tool-return" for m in messages for p in m.parts)
        if not has_ret:
            yield {0: DeltaToolCall(name="lookup", json_args='{"item": "order"}', tool_call_id="call_live_1")}
            return
        yield {0: DeltaToolCall(name=info.output_tools[0].name, json_args='{"reply": "已查到订单"}')}

    captured: list[tuple[str, dict[str, Any]]] = []
    stream = RoleStream(
        on_reply=lambda _t: None,
        cancelled=lambda: False,
        on_event=lambda t, p: captured.append((t, p)),
        on_delta=lambda p: captured.append(("session.message.delta", p)),
    )
    asyncio.run(
        read_role_model_stream(
            agent, "查订单", {"model": FunctionModel(stream_function=tool_then_reply)},
            stream=stream, cfg=None, role="supervisor", attempt_id="att-1", attempt_no=1, started=time.monotonic(),
        )
    )
    tool_starts = [p for t, p in captured if t == "tool.started"]
    tool_ends = [p for t, p in captured if t == "tool.completed"]
    assert len(tool_starts) == 1 and tool_starts[0]["call_id"] == "call_live_1"
    assert len(tool_ends) == 1 and tool_ends[0]["call_id"] == "call_live_1"

    # 若 deps 已挂载 on_event（toolset_builder 包装器），不得重复转发工具事件
    class _DepsWithSink:
        on_event = staticmethod(lambda _t, _p: None)

    captured_dedup: list[tuple[str, dict[str, Any]]] = []
    stream2 = RoleStream(
        on_reply=lambda _t: None,
        cancelled=lambda: False,
        on_event=lambda t, p: captured_dedup.append((t, p)),
        on_delta=lambda p: captured_dedup.append(("session.message.delta", p)),
    )
    asyncio.run(
        read_role_model_stream(
            agent, "查订单", {"model": FunctionModel(stream_function=tool_then_reply), "deps": _DepsWithSink()},
            stream=stream2, cfg=None, role="supervisor", attempt_id="att-2", attempt_no=1, started=time.monotonic(),
        )
    )
    assert not [t for t, _ in captured_dedup if t in {"tool.started", "tool.completed"}]


def test_fallback_emits_reset_partial_output_with_fresh_attempt_id(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """主模型流式输出半截后发生 503 降级时，发射 model.fallback.triggered(reset_partial_output=True) 与新 attempt_id。"""
    admin, tester, org_id, project_id = _bootstrap_workspace(client, "rtfb")
    primary_id = _model(client, admin, org_id, "fb-primary", ["fast_chat"])
    fallback_id = _model(client, admin, org_id, "fb-secondary", ["fast_chat"])
    with SessionLocal() as db:
        p_cfg = db.get(ModelConfig, primary_id)
        f_cfg = db.get(ModelConfig, fallback_id)
        assert p_cfg and f_cfg
        p_cfg.provider, p_cfg.max_retries = "openai_compatible", 0
        f_cfg.provider, f_cfg.max_retries = "openai_compatible", 0
        p_cfg.fallback_model_id = fallback_id
        db.commit()

    conv_url = f"/api/v1/projects/{project_id}/superagent/conversations"
    conv_id = client.post(conv_url, headers=tester, json={"title": "降级重置测试"}).json()["id"]

    call_no = {"n": 0}

    def build_model(_db, _cfg):
        call_no["n"] += 1
        cur = call_no["n"]

        async def _sf(_messages, info):
            out_name = info.output_tools[0].name
            if cur == 1:
                yield {0: DeltaToolCall(name=out_name, json_args='{"reply": "错误半截内容')}
                await asyncio.sleep(0)
                raise RuntimeError("HTTP 503 upstream overloaded")
            yield {0: DeltaToolCall(name=out_name, json_args='{"reply": "降级后的正确回答", "intent": "answer", "execution_path": "answer"}')}

        return FunctionModel(stream_function=_sf)

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", build_model)
    resp = client.post(
        f"{conv_url}/{conv_id}/messages/stream",
        headers=tester,
        json={"message": "测试降级重置", "mode": "direct", "role_model_ids": {"supervisor": primary_id}},
    )
    assert resp.status_code == 200, resp.text
    frames = _parse_sse_frames(resp.text)
    fb = next(f["data"] for f in frames if f["event"] == "model.fallback.triggered")
    assert fb["payload"]["reset_partial_output"] is True
    assert fb["payload"]["previous_attempt_id"] != fb["payload"]["new_attempt_id"]
    deltas = [f["data"] for f in frames if f["event"] == "session.message.delta"]
    assert len(deltas) == 2
    assert deltas[0]["attempt_id"] == fb["payload"]["previous_attempt_id"]
    assert deltas[1]["attempt_id"] == fb["payload"]["new_attempt_id"]
    assert deltas[1]["payload"]["delta_text"] == "降级后的正确回答"
    done = next(f["data"] for f in frames if f["event"] == "done")
    assert done["reply"] == "降级后的正确回答"


def test_independent_heartbeat_lease_renewal_and_stop_reply_cancel(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证静默调用期间独立心跳与后台租约续期生效，以及停止回复取消不篡改已提交任务。"""
    _admin, tester, _org, project_id = _bootstrap_workspace(client, "rthb")
    conv_url = f"/api/v1/projects/{project_id}/superagent/conversations"
    conv_id = client.post(conv_url, headers=tester, json={"title": "心跳租约与停止回复"}).json()["id"]

    # 终态帧入队前不得通知观察者退出，否则心跳超时会丢失完成或取消消息。
    terminal_states: list[tuple[str, bool]] = []
    original_publish = TurnExecution.publish

    def observe_publish(self, event_name, *args, **kwargs):
        if event_name in {"done", "error"}:
            terminal_states.append((event_name, self.finished.is_set()))
        return original_publish(self, event_name, *args, **kwargs)

    monkeypatch.setattr(TurnExecution, "publish", observe_publish)

    # 1. 静默模型阻塞期间验证独立心跳 + 独立租约续期
    renew_calls: list[tuple[int, str]] = []
    orig_renew = conversation_router.renew_conversation_turn_lease

    def spy_renew(turn_id: int, token: str) -> bool:
        renew_calls.append((turn_id, token))
        return orig_renew(turn_id, token)

    monkeypatch.setattr(conversation_router, "CONVERSATION_HEARTBEAT_SECONDS", 0.05)
    monkeypatch.setattr(conversation_router, "CONVERSATION_LEASE_RENEW_INTERVAL_SECONDS", 0.06)
    monkeypatch.setattr(conversation_router, "renew_conversation_turn_lease", spy_renew)

    def silent_slow(_messages, info):
        time.sleep(0.25)
        return _structured(info, {"intent": "answer", "execution_path": "answer", "reply": "静默推理完成。"})

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(silent_slow))
    resp = client.post(
        f"{conv_url}/{conv_id}/messages/stream",
        headers=tester,
        json={"message": "静默推理测试", "mode": "direct", "client_message_id": "turn-hb-1"},
    )
    assert resp.status_code == 200
    hb_frames = [f for f in _parse_sse_frames(resp.text) if f["event"] == "stream.heartbeat"]
    assert len(hb_frames) >= 2
    assert len(renew_calls) >= 2
    assert terminal_states == [("done", False)]

    # 2. 对已完成轮次调用 /cancel 不覆盖状态、不篡改已提交任务
    cancel_done = client.post(f"{conv_url}/{conv_id}/turns/turn-hb-1/cancel", headers=tester)
    assert cancel_done.status_code == 200
    assert cancel_done.json()["already_completed"] is True and cancel_done.json()["cancelled"] is False

    # 3. 对运行中轮次调用 /cancel 立即停止模型调用并标记 cancelled
    started = threading.Event()

    async def hanging_stream(_messages, info):
        started.set()
        for _ in range(50):
            await asyncio.sleep(0.05)
        yield {0: DeltaToolCall(name=info.output_tools[0].name, json_args='{"reply": "不应完成"}')}

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(stream_function=hanging_stream))
    holder: dict[str, Any] = {}

    def run_stream() -> None:
        holder["resp"] = client.post(
            f"{conv_url}/{conv_id}/messages/stream",
            headers=tester,
            json={"message": "等待被取消的回答", "mode": "direct", "client_message_id": "turn-stop-1"},
        )

    th = threading.Thread(target=run_stream, daemon=True)
    th.start()
    assert started.wait(timeout=5.0)

    cancel_resp = client.post(f"{conv_url}/{conv_id}/turns/turn-stop-1/cancel", headers=tester)
    assert cancel_resp.status_code == 200, cancel_resp.text
    assert cancel_resp.json()["cancelled"] is True and cancel_resp.json()["phase"] == "cancelled"
    th.join(timeout=5.0)
    assert holder["resp"].status_code == 200
    err_frames = [f["data"] for f in _parse_sse_frames(holder["resp"].text) if f["event"] == "error"]
    assert err_frames and err_frames[0]["code"] == "SESSION_CANCELLED"
    assert terminal_states == [("done", False), ("error", False)]
    assert not is_session_cancelled(conv_id)


def test_supervisor_readonly_tool_no_duplicate_and_task_chat_stream(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 Supervisor 只读工具在会话流无重复事件，且任务 chat/stream 接收实时工具事件。"""
    _admin, tester, _org, project_id = _bootstrap_workspace(client, "rtsup")
    conv_url = f"/api/v1/projects/{project_id}/superagent/conversations"
    conv_id = client.post(conv_url, headers=tester, json={"title": "只读工具去重"}).json()["id"]

    async def sup_tool_stream(messages, info):
        has_ret = any(getattr(p, "part_kind", "") == "tool-return" for m in messages for p in m.parts)
        if not has_ret:
            yield {0: DeltaToolCall(name="query_project", json_args="{}", tool_call_id="sup_live_1")}
            return
        yield {0: DeltaToolCall(name=info.output_tools[0].name, json_args='{"reply": "项目资产已统计", "intent": "answer", "execution_path": "answer"}')}

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(stream_function=sup_tool_stream))
    r1 = client.post(f"{conv_url}/{conv_id}/messages/stream", headers=tester, json={"message": "统计项目资产", "mode": "direct", "client_message_id": "sup-dedup-1"})
    assert r1.status_code == 200
    f1 = _parse_sse_frames(r1.text)
    assert len([f for f in f1 if f["event"] == "tool.started" and f["data"]["payload"].get("call_id") == "sup_live_1"]) == 1
    assert len([f for f in f1 if f["event"] == "tool.completed" and f["data"]["payload"].get("call_id") == "sup_live_1"]) == 1

    task_id = client.post(f"/api/v1/projects/{project_id}/superagent/tasks", headers=tester, json={"goal": "任务对话流", "mode": "plan_first", "nodes": [{"node_key": "n1", "title": "分析", "role_template": "api_analyst"}]}).json()["task"]["id"]
    r2 = client.post(f"/api/v1/projects/{project_id}/superagent/tasks/{task_id}/chat/stream", headers=tester, json={"message": "查询当前项目接口数量"})
    assert r2.status_code == 200
    f2 = _parse_sse_frames(r2.text)
    assert len([f for f in f2 if f["event"] == "tool.started" and f["data"]["payload"].get("call_id") == "sup_live_1"]) == 1
    assert len([f for f in f2 if f["event"] == "tool.completed" and f["data"]["payload"].get("call_id") == "sup_live_1"]) == 1


def test_task_events_tail_before_pagination_and_cursor_expired(client: TestClient) -> None:
    """验证任务事件 tail/before_id 倒序翻页、Last-Event-ID 续传与 cursor.expired 快照重置。"""
    _admin, tester, _org, project_id = _bootstrap_workspace(client, "rtevt")
    created = client.post(
        f"/api/v1/projects/{project_id}/superagent/tasks",
        headers=tester,
        json={"goal": "事件分页与过期游标测试", "mode": "direct"},
    )
    assert created.status_code == 201
    task_id = created.json()["task"]["id"]

    seeded_ids: list[int] = []
    with SessionLocal() as db:
        for i in range(1, 16):
            ev = emit_event(
                db,
                project_id=project_id,
                task_id=task_id,
                event_family="worker.progress",
                payload={"step": i, "token": "sk-live-secret"},
            )
            seeded_ids.append(ev.id)
        db.commit()
        serialized = serialize_event_envelope(db.get(SuperAgentEvent, seeded_ids[-1]))
        assert serialized["schema_version"] == "1.0"
        assert serialized["event_family"] == "delegation" and serialized["event_type"] == "worker.progress"
        assert "sk-live-secret" not in json.dumps(serialized, ensure_ascii=False)

    # 1. tail=true&limit=5 返回最新 5 条（按 id 升序）
    tail_resp = client.get(
        f"/api/v1/projects/{project_id}/superagent/tasks/{task_id}/events",
        headers=tester,
        params={"tail": True, "limit": 5},
    )
    assert tail_resp.status_code == 200
    tail_ids = [e["event_id"] for e in tail_resp.json()]
    assert tail_ids == seeded_ids[-5:]

    # 2. before_id 向前翻页无重叠无漏条
    older_resp = client.get(
        f"/api/v1/projects/{project_id}/superagent/tasks/{task_id}/events",
        headers=tester,
        params={"before_id": tail_ids[0], "limit": 5},
    )
    assert older_resp.status_code == 200
    older_ids = [e["event_id"] for e in older_resp.json()]
    assert older_ids == seeded_ids[-10:-5]

    # 3. 游标超出最新事件 ID -> 发射 cursor.expired(action="snapshot_reset")
    exp_high = client.get(
        f"/api/v1/projects/{project_id}/superagent/tasks/{task_id}/events/stream",
        headers={**tester, "Last-Event-ID": "999999"},
    )
    assert exp_high.status_code == 200
    high_frames = _parse_sse_frames(exp_high.text)
    exp_ev = next(f["data"] for f in high_frames if f["event"] == "cursor.expired")
    assert exp_ev["payload"]["action"] == "snapshot_reset"
    assert exp_ev["payload"]["requested_after_id"] == 999999
    assert exp_ev["payload"]["latest_event_id"] == seeded_ids[-1]

    # 4. 游标落后于最早保留事件（模拟历史清理） -> 发射 cursor.expired
    with SessionLocal() as db:
        earliest_all = [r.id for r in db.query(SuperAgentEvent).filter_by(task_id=task_id).order_by(SuperAgentEvent.id.asc()).all()]
        drop_id = earliest_all[0]
        db.query(SuperAgentEvent).filter(SuperAgentEvent.id <= earliest_all[2]).delete()
        db.commit()
    exp_low = client.get(
        f"/api/v1/projects/{project_id}/superagent/tasks/{task_id}/events/stream",
        headers=tester,
        params={"after_id": drop_id},
    )
    assert exp_low.status_code == 200
    low_frames = _parse_sse_frames(exp_low.text)
    low_exp = next(f["data"] for f in low_frames if f["event"] == "cursor.expired")
    assert low_exp["payload"]["requested_after_id"] == drop_id
    assert low_exp["payload"]["earliest_available_id"] > drop_id


def test_track_b7_server_pagination_for_conversations_and_tasks(client: TestClient) -> None:
    """验证 SuperAgent 历史对话与任务列表的服务端分页、关键词筛选、排序与旧接口兼容性。"""
    _admin, tester, _org, project_id = _bootstrap_workspace(client, "rtpage")
    conv_url = f"/api/v1/projects/{project_id}/superagent/conversations"
    for title in ["支付链路分析A", "支付链路分析B", "订单归档分析C", "支付链路分析D"]:
        assert client.post(conv_url, headers=tester, json={"title": title}).status_code == 201

    p1 = client.get(f"{conv_url}/paged", headers=tester, params={"page": 1, "page_size": 2, "keyword": "支付"}).json()
    p2 = client.get(f"{conv_url}/paged", headers=tester, params={"page": 2, "page_size": 2, "keyword": "支付"}).json()
    assert p1["total"] == 3 and len(p1["items"]) == 2 and p1["page"] == 1 and p1["page_size"] == 2
    assert p2["total"] == 3 and len(p2["items"]) == 1
    assert {it["id"] for it in p1["items"]}.isdisjoint({it["id"] for it in p2["items"]})
    # 旧 /conversations 端点保持数组返回兼容
    assert isinstance(client.get(conv_url, headers=tester).json(), list)

    task_url = f"/api/v1/projects/{project_id}/superagent/tasks"
    for idx in range(3):
        res = client.post(task_url, headers=tester, json={"goal": f"分页任务目标-{idx}", "mode": "direct"})
        assert res.status_code == 201
    plan_res = client.post(
        task_url,
        headers=tester,
        json={"goal": "分页执行计划目标", "mode": "plan_first", "nodes": [{"node_key": "n1", "title": "分析", "role_template": "api_analyst"}]},
    )
    assert plan_res.status_code == 201

    tp1 = client.get(
        f"{task_url}/paged",
        headers=tester,
        params={"page": 1, "page_size": 2, "keyword": "分页", "mine": True, "sort_by": "id", "sort_order": "asc"},
    ).json()
    assert tp1["total"] == 4 and len(tp1["items"]) == 2
    assert tp1["items"][0]["id"] < tp1["items"][1]["id"]

    exec_only = client.get(
        f"{task_url}/paged",
        headers=tester,
        params={"page": 1, "page_size": 10, "execution_only": True, "phase": "waiting_input"},
    ).json()
    assert exec_only["total"] == 1 and exec_only["items"][0]["id"] == plan_res.json()["task"]["id"]
    # 旧 /tasks 端点保持数组返回兼容
    assert isinstance(client.get(task_url, headers=tester).json(), list)
