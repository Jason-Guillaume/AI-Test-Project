"""V0 长会话最新页加载、游标分页边界、并发插入与跨租户/跨用户隔离测试。"""
from __future__ import annotations

from fastapi.testclient import TestClient
from pydantic_ai.models.function import FunctionModel

from app.core.database import SessionLocal
from app.modules.agents import role_runtime
from app.modules.agents.models import AgentMessage
from tests.conftest import register_and_login
from tests.test_superagent_journeys import _bootstrap_workspace
from tests.test_superagent_model_runtime import _prompt, _structured


def _seed_messages(session_id: int, count: int, *, prefix: str = "历史消息") -> list[int]:
    ids: list[int] = []
    with SessionLocal() as db:
        for idx in range(1, count + 1):
            msg = AgentMessage(
                session_id=session_id,
                role="user" if idx % 2 == 1 else "assistant",
                content=f"{prefix} #{idx:03d}",
                message_parts_json=[{"kind": "text", "content": f"{prefix} #{idx:03d}"}],
                token_count=8,
                usage_source="estimated",
            )
            db.add(msg)
            db.flush()
            ids.append(msg.id)
        db.commit()
    return ids


def test_v0_long_conversation_latest_first_cursor_paging_and_concurrent_inserts(
    client: TestClient, monkeypatch,
) -> None:
    admin, tester, org_id, project_id = _bootstrap_workspace(client, "v0page")
    created = client.post(
        f"/api/v1/projects/{project_id}/superagent/conversations",
        headers=tester,
        json={"title": "250+ 长会话分页测试"},
    )
    assert created.status_code == 201, created.text
    conv_id = created.json()["id"]

    seeded_ids = _seed_messages(conv_id, 260)
    assert len(seeded_ids) == 260

    # 1. 默认加载最新 50 条（按时间正序展示，第 260 条必在末尾）
    detail = client.get(f"/api/v1/projects/{project_id}/superagent/conversations/{conv_id}", headers=tester)
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert len(body["messages"]) == 50
    assert body["has_more"] is True
    assert body["next_before_cursor"]
    assert body["messages"][0]["content"] == "历史消息 #211"
    assert body["messages"][-1]["content"] == "历史消息 #260"

    # 2. 翻页过程中并发插入 3 条新消息，向后游标遍历仍必须完整覆盖 1..260 无缺漏无重复
    collected_ids = [m["id"] for m in body["messages"]]
    cursor = body["next_before_cursor"]
    new_ids_inserted = False
    pages_fetched = 1
    while cursor:
        if not new_ids_inserted:
            _seed_messages(conv_id, 3, prefix="实时新消息")
            new_ids_inserted = True
        page_resp = client.get(
            f"/api/v1/projects/{project_id}/superagent/conversations/{conv_id}/messages",
            headers=tester,
            params={"before": cursor, "limit": 50},
        )
        assert page_resp.status_code == 200, page_resp.text
        page = page_resp.json()
        page_ids = [m["id"] for m in page["messages"]]
        assert page_ids == sorted(page_ids)
        collected_ids = page_ids + collected_ids
        cursor = page["next_before_cursor"]
        pages_fetched += 1
        if not page["has_more"]:
            assert cursor is None

    assert pages_fetched == 6
    assert collected_ids == seeded_ids
    assert len(set(collected_ids)) == 260

    # 3. 重新拉取最新页可看到并发插入的 3 条新消息
    refreshed = client.get(f"/api/v1/projects/{project_id}/superagent/conversations/{conv_id}", headers=tester).json()
    assert refreshed["messages"][-1]["content"] == "实时新消息 #003"
    assert refreshed["messages"][-3]["content"] == "实时新消息 #001"

    # 4. 非法游标返回 422
    bad_cursor = client.get(
        f"/api/v1/projects/{project_id}/superagent/conversations/{conv_id}/messages",
        headers=tester,
        params={"before": "not-a-valid-cursor!!"},
    )
    assert bad_cursor.status_code == 422 and bad_cursor.json()["code"] == "INVALID_CURSOR"

    # 5. 跨项目与同项目其他用户严格隔离（404）
    other_uid, other_tok = register_and_login(client, "v0_other_member", "v0_other@example.com")
    assert client.post(f"/api/v1/organizations/{org_id}/members", headers=admin, json={"user_id": other_uid, "role": "member"}).status_code in (200, 201)
    assert client.post(f"/api/v1/projects/{project_id}/members", headers=admin, json={"user_id": other_uid, "role": "tester"}).status_code in (200, 201)
    other_headers = {"Authorization": f"Bearer {other_tok}"}
    assert client.get(f"/api/v1/projects/{project_id}/superagent/conversations/{conv_id}", headers=other_headers).status_code == 404
    assert client.get(f"/api/v1/projects/{project_id}/superagent/conversations/{conv_id}/messages", headers=other_headers).status_code == 404

    proj_b = client.post("/api/v1/projects", headers=admin, json={"name": "V0隔离B", "key": "V0ISOB", "organization_id": org_id})
    assert proj_b.status_code in (200, 201)
    proj_b_id = proj_b.json()["id"]
    assert client.get(f"/api/v1/projects/{proj_b_id}/superagent/conversations/{conv_id}/messages", headers=tester).status_code == 404

    # 6. 模型推理上下文窗口独立于 260+ 全量展示历史（不把 260 条全部喂给模型）
    observed_prompts: list[str] = []

    def inspect_prompt(messages, info):
        observed_prompts.append(_prompt(messages))
        return _structured(info, {"intent": "answer", "execution_path": "answer", "reply": "仅读取近期窗口完成回答。"})

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(inspect_prompt))
    resp = client.post(
        f"/api/v1/projects/{project_id}/superagent/conversations/{conv_id}/messages/stream",
        headers=tester,
        json={"message": "总结最近讨论", "mode": "auto"},
    )
    assert resp.status_code == 200
    assert "event: done" in resp.text
    assert observed_prompts
    assert "历史消息 #001" not in observed_prompts[0]
    assert "实时新消息 #003" in observed_prompts[0]
