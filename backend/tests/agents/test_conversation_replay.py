"""会话持久事件回放及分页边界回归。"""
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.agents.closure_models import SuperAgentIdempotencyRecord
from app.modules.agents.conversation_turns import turn_operation_name
from app.modules.agents.models import AgentSession
from app.modules.agents.workspace_models import SuperAgentEvent
from tests.agents.test_conversation_e0_e3 import _parse_sse
from tests.test_superagent_journeys import _bootstrap_workspace


def test_history_and_terminal_replay(client: TestClient) -> None:
    _, headers, _, project_id = _bootstrap_workspace(client, "replay")
    url = f"/api/v1/projects/{project_id}/superagent/conversations"
    sid = client.post(url, headers=headers, json={"title": "分页回放"}).json()["id"]
    url = f"{url}/{sid}"
    with SessionLocal() as db:
        actor = db.get(AgentSession, sid).user_id
        for i in range(101):
            turn = SuperAgentIdempotencyRecord(
                project_id=project_id, actor_user_id=actor, operation=turn_operation_name(sid),
                idempotency_key=f"turn-{i}", request_fingerprint=f"fp-{i}",
                resource_type="conversation_turn", resource_id=i+1, status="completed",
                expires_at=datetime.now(UTC) + timedelta(hours=24),
                response_json={"phase": "completed", "reply": "完整回复"},
            )
            db.add(turn)
        db.flush()
        tid = turn.id
        db.commit()
    page = client.get(f"{url}/events", headers=headers).json()
    assert len(page["turns"]) == 100 and page["turns"][-1]["turn_id"] == tid
    older = client.get(f"{url}/events", headers=headers, params={"before_turn_id": page["next_turn_cursor"]}).json()
    assert [t["client_message_id"] for t in older["turns"]] == ["turn-0"]
    assert older["next_turn_cursor"] is None
    events_url = f"{url}/turns/turn-100/events"
    ids = []
    for count in (0, 1, 499, 500, 501, 1200):
        with SessionLocal() as db:
            events = [
                SuperAgentEvent(project_id=project_id, session_id=sid, event_family="tool.started",
                                payload_json={"turn_id": tid, "call_id": str(i)})
                for i in range(len(ids), count)
            ]
            db.add_all(events)
            db.flush()
            ids.extend(ev.id for ev in events)
            db.commit()
        response = client.get(events_url, headers=headers, params={"limit": 500})
        assert response.status_code == 200
        result = response.json()
        assert result["history_available"] == bool(count)
        assert [ev["event_id"] for ev in result["items"]] == ids[:500]
        assert result["has_more"] == (count > 500)
        assert result["next_cursor"] == (ids[499] if count > 500 else None)
    # 验证 1200 事件正向完整翻页与 before_id 反向完整翻页无遗漏无重复
    forward_ids, next_cur = [], 0
    while True:
        page_res = client.get(events_url, headers=headers, params={"after_id": next_cur, "limit": 500}).json()
        forward_ids.extend(ev["event_id"] for ev in page_res["items"])
        if not page_res["has_more"]:
            assert page_res["next_cursor"] is None
            break
        next_cur = page_res["next_cursor"]
    assert forward_ids == ids
    backward_chunks, before_cur = [], ids[-1] + 1
    while True:
        page_res = client.get(events_url, headers=headers, params={"before_id": before_cur, "limit": 500}).json()
        backward_chunks.append([ev["event_id"] for ev in page_res["items"]])
        if not page_res["has_more"]:
            assert page_res["next_cursor"] is None
            break
        before_cur = page_res["next_cursor"]
    assert [eid for chunk in reversed(backward_chunks) for eid in chunk] == ids
    for cursor in (0, ids[499], ids[-1] + 10):
        resp = client.get(f"{events_url}/stream", headers=headers, params={"after_id": cursor})
        assert resp.status_code == 200
        frames = _parse_sse(resp.text)
        assert next(f for f in frames if f["event"] == "turn.snapshot")["id"] is None
        assert [int(f["id"]) for f in frames if f["data"].get("persisted")] == (ids[500:] if cursor == ids[499] else ids)
        assert frames[-1]["event"] == "done" and frames[-1]["data"]["reply"] == "完整回复"


def _finish_remote_turn(pid: int, sid: int, tid: int) -> None:
    """在独立进程提交超过单轮轮询上限的事件与最终回复，然后退出。"""
    from app.main import app  # noqa: F401

    with SessionLocal() as db:
        rec = db.get(SuperAgentIdempotencyRecord, tid)
        assert rec.status == "running"
        db.add_all([
            SuperAgentEvent(project_id=pid, session_id=sid, event_family="tool.completed",
                            payload_json={"turn_id": tid, "call_id": str(i)})
            for i in range(601)
        ])
        rec.status = "completed"
        rec.response_json = {"phase": "completed", "reply": "跨进程回复"}
        db.commit()


def test_two_observers_after_writer_exit(client: TestClient) -> None:
    import asyncio
    import multiprocessing

    from fastapi.security import HTTPAuthorizationCredentials
    from sqlalchemy import select

    from app.modules.agents.conversation_turn_reconnect import stream_turn_reconnect_sse

    _, headers, _, pid = _bootstrap_workspace(client, "observer")
    url = f"/api/v1/projects/{pid}/superagent/conversations"
    sid = client.post(url, headers=headers, json={"title": "独立进程观察"}).json()["id"]
    with SessionLocal() as db:
        expires = datetime.now(UTC) + timedelta(hours=1)
        turn = SuperAgentIdempotencyRecord(
            project_id=pid, actor_user_id=db.get(AgentSession, sid).user_id, operation=turn_operation_name(sid),
            idempotency_key="observed", request_fingerprint="observer", resource_type="conversation_turn",
            resource_id=1, status="running", lease_expires_at=expires, expires_at=expires,
        )
        db.add(turn)
        db.commit()
        tid = turn.id
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=headers["Authorization"].split()[1])

    async def observe():
        streams = [stream_turn_reconnect_sse(pid, sid, tid, "observed", credentials=credentials, max_seconds=30)
                   for _ in range(2)]
        for stream in streams:
            assert "turn.snapshot" in await anext(stream)
        writer = multiprocessing.get_context("spawn").Process(target=_finish_remote_turn, args=(pid, sid, tid))
        writer.start()
        await asyncio.to_thread(writer.join, 45)
        if writer.is_alive():
            writer.terminate()
            writer.join()
        assert writer.exitcode == 0

        async def drain(stream):
            return _parse_sse("".join([item async for item in stream]))

        return await asyncio.gather(*(drain(stream) for stream in streams))

    observers = asyncio.run(observe())
    with SessionLocal() as db:
        ids = list(db.scalars(select(SuperAgentEvent.id).where(
            SuperAgentEvent.session_id == sid, SuperAgentEvent.event_family == "tool.completed",
        ).order_by(SuperAgentEvent.id)))
    assert len(ids) == 601
    for frames in observers:
        assert [int(f["id"]) for f in frames if f["data"].get("persisted")] == ids
        assert frames[-1]["event"] == "done" and frames[-1]["data"]["reply"] == "跨进程回复"


def test_cursor_expired_empty_and_lease_reconcile(client: TestClient) -> None:
    """验证空事件集/低于最早游标触发 cursor.expired 重置，以及写进程租约过期对账。"""
    _, headers, _, pid = _bootstrap_workspace(client, "expired")
    base = f"/api/v1/projects/{pid}/superagent/conversations"
    sid = client.post(base, headers=headers, json={"title": "游标与租约对账"}).json()["id"]
    with SessionLocal() as db:
        actor = db.get(AgentSession, sid).user_id
        now = datetime.now(UTC)
        empty_turn = SuperAgentIdempotencyRecord(
            project_id=pid, actor_user_id=actor, operation=turn_operation_name(sid),
            idempotency_key="empty-turn", request_fingerprint="fp-empty",
            resource_type="conversation_turn", resource_id=1, status="completed",
            expires_at=now + timedelta(hours=1), response_json={"phase": "completed", "reply": "空事件回复"},
        )
        pruned_turn = SuperAgentIdempotencyRecord(
            project_id=pid, actor_user_id=actor, operation=turn_operation_name(sid),
            idempotency_key="pruned-turn", request_fingerprint="fp-pruned",
            resource_type="conversation_turn", resource_id=2, status="completed",
            expires_at=now + timedelta(hours=1), response_json={"phase": "completed", "reply": "裁剪后回复"},
        )
        expired_lease_turn = SuperAgentIdempotencyRecord(
            project_id=pid, actor_user_id=actor, operation=turn_operation_name(sid),
            idempotency_key="crashed-turn", request_fingerprint="fp-crash",
            resource_type="conversation_turn", resource_id=3, status="running",
            lease_expires_at=now - timedelta(minutes=5), expires_at=now + timedelta(hours=1),
        )
        db.add_all([empty_turn, pruned_turn, expired_lease_turn])
        db.flush()
        # 先写入两条被裁剪/更早事件占用最小自增 ID，确保 pruned_ids[0] > 1。
        earlier = SuperAgentEvent(project_id=pid, session_id=sid, event_family="tool.completed",
                                  payload_json={"turn_id": pruned_turn.id, "call_id": "pruned-0"})
        db.add(earlier)
        db.flush()
        db.delete(earlier)
        evs = [
            SuperAgentEvent(project_id=pid, session_id=sid, event_family="tool.completed",
                            payload_json={"turn_id": pruned_turn.id, "call_id": f"c-{i}"})
            for i in range(3)
        ]
        db.add_all(evs)
        db.flush()
        pruned_ids = [ev.id for ev in evs]
        db.commit()

    # 1. 空事件集携带 after_id > 0 应触发 cursor.expired 与 reset=True
    empty_frames = _parse_sse(client.get(f"{base}/{sid}/turns/empty-turn/events/stream", headers=headers, params={"after_id": 5}).text)
    assert any(f["event"] == "cursor.expired" for f in empty_frames)
    assert next(f for f in empty_frames if f["event"] == "turn.snapshot")["data"]["payload"]["reset"] is True
    assert empty_frames[-1]["event"] == "done" and empty_frames[-1]["data"]["reply"] == "空事件回复"

    # 2. after_id < earliest（模拟保留窗口裁剪）触发 cursor.expired 并全量重放剩余事件
    pruned_frames = _parse_sse(
        client.get(f"{base}/{sid}/turns/pruned-turn/events/stream", headers=headers, params={"after_id": pruned_ids[0] - 1}).text
    )
    assert any(f["event"] == "cursor.expired" for f in pruned_frames)
    assert [int(f["id"]) for f in pruned_frames if f["data"].get("persisted")] == pruned_ids

    # 3. 写进程崩溃导致租约过期且无活执行器时，重连触发对账并安全返回终态 error 帧
    crash_frames = _parse_sse(client.get(f"{base}/{sid}/turns/crashed-turn/events/stream", headers=headers).text)
    assert next(f for f in crash_frames if f["event"] == "turn.snapshot")["data"]["payload"]["phase"] == "failed"
    assert crash_frames[-1]["event"] == "error"


def test_replay_to_live_high_freq_delta_and_needs_replay(client: TestClient) -> None:
    """验证回放期新事件到达叠加高频瞬态 delta 及通道溢出（needs_replay）时不活锁且无损保序。"""
    import asyncio

    from fastapi.security import HTTPAuthorizationCredentials

    from app.modules.agents.conversation_stream_hub import TurnExecution, conversation_turn_hub
    from app.modules.agents.conversation_turn_reconnect import stream_turn_reconnect_sse

    _, headers, _, pid = _bootstrap_workspace(client, "live-overflow")
    base = f"/api/v1/projects/{pid}/superagent/conversations"
    sid = client.post(base, headers=headers, json={"title": "高频delta溢出回放"}).json()["id"]
    with SessionLocal() as db:
        expires = datetime.now(UTC) + timedelta(hours=1)
        turn = SuperAgentIdempotencyRecord(
            project_id=pid, actor_user_id=db.get(AgentSession, sid).user_id, operation=turn_operation_name(sid),
            idempotency_key="live-delta", request_fingerprint="fp-live", resource_type="conversation_turn",
            resource_id=1, status="running", lease_expires_at=expires, expires_at=expires,
        )
        db.add(turn)
        db.flush()
        tid = turn.id
        first_ev = SuperAgentEvent(project_id=pid, session_id=sid, event_family="tool.started",
                                   payload_json={"turn_id": tid, "call_id": "init-0"})
        db.add(first_ev)
        db.flush()
        expected_ids = [first_ev.id]
        db.commit()

    exec_obj = TurnExecution(
        project_id=pid, session_id=sid, turn_id=tid,
        client_message_id="live-delta", user_message_id=1, attempt_token="tok-1",
    )
    with conversation_turn_hub._lock:  # noqa: SLF001
        conversation_turn_hub._by_token[(tid, "tok-1")] = exec_obj  # noqa: SLF001
        conversation_turn_hub._latest_by_turn[tid] = exec_obj  # noqa: SLF001
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=headers["Authorization"].split()[1])

    async def run_scenario() -> list[dict]:
        stream = stream_turn_reconnect_sse(pid, sid, tid, "live-delta", credentials=credentials, max_seconds=10)
        assert "turn.snapshot" in await anext(stream)
        # 模拟回放期间并发写入新持久事件 + 触发通道里程碑溢出标志 + 连续高频瞬态 delta
        with SessionLocal() as db:
            new_evs = [
                SuperAgentEvent(project_id=pid, session_id=sid, event_family="tool.completed",
                                payload_json={"turn_id": tid, "call_id": f"live-{i}"})
                for i in range(5)
            ]
            db.add_all(new_evs)
            db.flush()
            expected_ids.extend(ev.id for ev in new_evs)
            rec = db.get(SuperAgentIdempotencyRecord, tid)
            rec.status = "completed"
            rec.response_json = {"phase": "completed", "reply": "高频delta最终回复"}
            db.commit()
        for sub_ch in list(exec_obj._subscribers):  # noqa: SLF001
            sub_ch.needs_replay = True
        for i in range(6):
            exec_obj.publish("session.message.delta", "session.message.delta",
                             {"delivery_mode": "delta", "delta_text": f"片{i}"}, persist=False)
        exec_obj.finished.set()
        exec_obj.publish("done", "stream.done", {"turn_id": tid, "phase": "completed"},
                         {"reply": "高频delta最终回复"}, persist=False)
        return _parse_sse("".join([item async for item in stream]))

    try:
        frames = asyncio.run(run_scenario())
    finally:
        with conversation_turn_hub._lock:  # noqa: SLF001
            conversation_turn_hub._by_token.pop((tid, "tok-1"), None)  # noqa: SLF001
            if conversation_turn_hub._latest_by_turn.get(tid) is exec_obj:  # noqa: SLF001
                conversation_turn_hub._latest_by_turn.pop(tid, None)  # noqa: SLF001

    assert [int(f["id"]) for f in frames if f["data"].get("persisted")] == expected_ids
    assert frames[-1]["event"] == "done" and frames[-1]["data"]["reply"] == "高频delta最终回复"


def test_unauthorized_cross_project_and_cross_user_rejected(client: TestClient) -> None:
    """AC-15：跨项目、同项目跨用户访问历史事件与重连流必须全部拒绝。"""
    admin_headers, owner_headers, _, pid = _bootstrap_workspace(client, "authz-a")
    _, other_headers, _, other_pid = _bootstrap_workspace(client, "authz-b")
    base = f"/api/v1/projects/{pid}/superagent/conversations"
    sid = client.post(base, headers=owner_headers, json={"title": "隔离会话"}).json()["id"]
    with SessionLocal() as db:
        turn = SuperAgentIdempotencyRecord(
            project_id=pid, actor_user_id=db.get(AgentSession, sid).user_id, operation=turn_operation_name(sid),
            idempotency_key="secret-turn", request_fingerprint="fp-sec", resource_type="conversation_turn",
            resource_id=1, status="completed", expires_at=datetime.now(UTC) + timedelta(hours=1),
            response_json={"phase": "completed", "reply": "仅本人可见"},
        )
        db.add(turn)
        db.commit()

    endpoints = [
        f"{base}/{sid}/events",
        f"{base}/{sid}/turns/secret-turn/events",
        f"{base}/{sid}/turns/secret-turn/events/stream",
    ]
    # 1. 同项目其他成员（admin）不可读他人私有会话与重连流
    for ep in endpoints:
        assert client.get(ep, headers=admin_headers).status_code in (403, 404)
    # 2. 跨项目其他用户不可访问
    for ep in endpoints:
        assert client.get(ep, headers=other_headers).status_code in (403, 404)
    # 3. 篡改 project_id 跨项目探测会话 ID 必须拒绝
    assert client.get(
        f"/api/v1/projects/{other_pid}/superagent/conversations/{sid}/events", headers=other_headers
    ).status_code in (403, 404)
