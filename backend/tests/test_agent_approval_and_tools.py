"""Agent 实时 SSE 流式输出、Deferred Tools 人工审批恢复与工具审计日志验收测试。"""
from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import create_admin_and_login


def test_real_streaming_deferred_approval_resume_and_replay_protection(client: TestClient) -> None:
    """验收真正实时分块 SSE、Deferred Tools 人工审批恢复、防参数篡改、防重放消费与重新申请。"""
    _, tok = create_admin_and_login(client, "rt_owner", "rt_owner@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org_id = client.post("/api/v1/organizations", headers=h, json={"name": "运行时部", "slug": "rt-org"}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "核心运行时", "key": "CORE"}).json()["id"]

    # 1. 验证 8 个业务测试工程 Agent
    agents = client.get(f"/api/v1/projects/{pid}/agents", headers=h).json()
    slugs = {a["slug"] for a in agents}
    assert slugs == {
        "requirement-analyst",
        "test-point-generator",
        "case-generator",
        "scenario-orchestrator",
        "api-tester",
        "ui-tester",
        "local-pipeline-builder",
        "defect-analyst",
    }

    # 2. 真正实时分块 SSE：验证收到多个增量 delta 块 + tool_call + tool_result + usage + done
    api_agent = next(a for a in agents if a["slug"] == "api-tester")
    sess = client.post(f"/api/v1/projects/{pid}/agent-sessions", headers=h, json={"agent_id": api_agent["id"], "title": "流式验证"}).json()
    sid = sess["id"]
    with client.stream(
        "POST",
        f"/api/v1/projects/{pid}/agent-sessions/{sid}/stream",
        headers=h,
        json={"message": "请查询当前项目接口列表"},
    ) as resp:
        assert resp.status_code == 200
        raw_sse = "".join(resp.iter_text())
    delta_count = raw_sse.count("event: delta")
    assert delta_count >= 2, f"期望真正分块流式输出多个 delta 事件，实际仅 {delta_count} 个"
    assert "event: tool_call" in raw_sse and "event: tool_result" in raw_sse and "event: usage" in raw_sse and "event: done" in raw_sse

    # 3. 结构化输出 + 长任务 Job 关联
    struct_resp = client.post(
        f"/api/v1/projects/{pid}/agent-sessions/{sid}/chat",
        headers=h,
        json={"message": "请分析用户登录需求", "structured_output_schema": "test_points", "submit_as_job": True},
    ).json()
    assert struct_resp["job_id"] is not None
    assert len(struct_resp["structured_output"]["test_points"]) >= 2
    assert struct_resp["usage"]["source"] in {"provider", "estimated"}

    # 4. 原生 Deferred Tools 人工审批 -> 篡改拦截 -> 原生会话恢复 -> 防重放消费
    turn = client.post(
        f"/api/v1/projects/{pid}/agent-sessions/{sid}/chat",
        headers=h,
        json={"message": "帮我创建一个缺陷草稿"},
    ).json()
    assert turn["session_status"] == "waiting_approval"
    assert len(turn["pending_approvals"]) == 1
    ap_id = turn["pending_approvals"][0]["approval_id"]
    assert turn["pending_approvals"][0]["tool_call_id"] == "tc_bug_1"

    # 篡改参数返回 409
    tampered = client.post(
        f"/api/v1/projects/{pid}/agent-approvals/{ap_id}/resume",
        headers=h,
        json={"approve": True, "override_args": {"title": "恶意篡改标题", "severity": "low"}},
    )
    assert tampered.status_code == 409 and tampered.json()["code"] == "APPROVAL_ARGS_MODIFIED"

    # 原生恢复会话（DeferredToolResults -> ToolApproved -> 执行真实工具并生成汇总回复）
    resumed = client.post(
        f"/api/v1/projects/{pid}/agent-approvals/{ap_id}/resume",
        headers=h,
        json={"approve": True, "decision_note": "确认创建缺陷"},
    )
    assert resumed.status_code == 200, resumed.text
    resumed_data = resumed.json()
    assert resumed_data["approval"]["status"] == "executed"
    assert resumed_data["approval"]["consumed_at"] is not None
    assert resumed_data["resumed_turn"]["session_status"] == "active"
    assert "CORE-BUG-" in resumed_data["resumed_turn"]["reply"]

    # 防重放：再次审批同一已消费审批单必须返回 409
    replay = client.post(
        f"/api/v1/projects/{pid}/agent-approvals/{ap_id}/resume",
        headers=h,
        json={"approve": True},
    )
    assert replay.status_code == 409 and replay.json()["code"] == "APPROVAL_ALREADY_CONSUMED"

    # 5. 拒绝审批 + 重新申请
    turn2 = client.post(
        f"/api/v1/projects/{pid}/agent-sessions/{sid}/chat",
        headers=h,
        json={"message": "再创建一个缺陷草稿"},
    ).json()
    ap2_id = turn2["pending_approvals"][0]["approval_id"]
    rej = client.post(f"/api/v1/projects/{pid}/agent-approvals/{ap2_id}/decide", headers=h, json={"approve": False}).json()
    assert rej["status"] == "rejected"
    reapplied = client.post(f"/api/v1/projects/{pid}/agent-approvals/{ap2_id}/reapply", headers=h, json={}).json()
    assert reapplied["status"] == "pending" and reapplied["id"] != ap2_id

    # 6. 消息分页读取、工具审计日志、会话归档与恢复
    paged = client.get(f"/api/v1/projects/{pid}/agent-sessions/{sid}/messages/page?page=1&page_size=2", headers=h).json()
    assert paged["total"] >= 4 and len(paged["items"]) == 2
    logs = client.get(f"/api/v1/projects/{pid}/tool-logs", headers=h).json()
    assert len(logs) >= 2
    archived = client.post(f"/api/v1/projects/{pid}/agent-sessions/{sid}/archive", headers=h).json()
    assert archived["status"] == "archived"
    restored = client.post(f"/api/v1/projects/{pid}/agent-sessions/{sid}/restore", headers=h).json()
    assert restored["status"] == "active"
