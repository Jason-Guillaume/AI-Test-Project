"""人工介入待处理事项服务端分页：总数、筛选、关键词、未关联审批去重、过期标记与跨项目隔离。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.agents.models import AgentApproval, AgentSession
from app.modules.agents.workspace_models import SuperAgentHumanRequest, SuperAgentTask
from tests.conftest import create_admin_and_login, register_and_login


def _seed(client: TestClient) -> tuple[dict[str, str], int, dict[str, int]]:
    uid, token = create_admin_and_login(client, "inbox_pager", "inbox_pager@example.com")
    h = {"Authorization": f"Bearer {token}"}
    org_id = client.post("/api/v1/organizations", headers=h, json={"name": "收件箱部", "slug": "inbox-org"}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "收件箱", "key": "INBOX"}).json()["id"]
    now = datetime.now(UTC)
    with SessionLocal() as db:
        sess = AgentSession(project_id=pid, user_id=uid, title="收件箱会话")
        db.add(sess)
        db.flush()
        task = SuperAgentTask(organization_id=org_id, project_id=pid, session_id=sess.id, created_by=uid, title="T", goal="G", correlation_id="corr-inbox")
        db.add(task)
        db.flush()

        def approval(name: str, status: str, expires: datetime) -> AgentApproval:
            ap = AgentApproval(
                project_id=pid, session_id=sess.id, requested_by=uid, tool_name=name, operation_summary=f"执行 {name}",
                args_hash=name, status=status, expires_at=expires,
            )
            db.add(ap)
            db.flush()
            return ap

        linked = approval("linked_tool", "pending", now + timedelta(hours=1))
        approval("deploy_tool", "pending", now + timedelta(hours=1))
        approval("stale_tool", "pending", now - timedelta(minutes=1))
        approval("done_tool", "executed", now + timedelta(hours=1))
        # 25 条待处理 + 3 条已拒绝，超过单页大小以验证服务端分页与总数
        for i in range(28):
            db.add(SuperAgentHumanRequest(
                project_id=pid, task_id=task.id, request_type="missing_input" if i % 2 else "risk_approval",
                title=f"补充规则 {i}", prompt="请补充订单金额上限" if i == 7 else "请确认", status="rejected" if i >= 25 else "pending",
                approval_id=linked.id if i == 0 else None,
            ))
        db.commit()
    return h, pid, {"linked": linked.id}


def test_inbox_paged_totals_filters_and_keyword(client: TestClient) -> None:
    h, pid, _ = _seed(client)
    url = f"/api/v1/projects/{pid}/superagent/inbox/paged"
    first = client.get(url, headers=h, params={"status": "pending", "page": 1, "page_size": 10}).json()
    second = client.get(url, headers=h, params={"status": "pending", "page": 3, "page_size": 10}).json()
    assert first["total"] == 25 and len(first["items"]) == 10 and first["pending_total"] == 25
    assert len(second["items"]) == 5
    assert {i["id"] for i in first["items"]}.isdisjoint({i["id"] for i in second["items"]})
    typed = client.get(url, headers=h, params={"request_type": "missing_input"}).json()
    assert typed["total"] == 14 and all(i["request_type"] == "missing_input" for i in typed["items"])
    kw = client.get(url, headers=h, params={"keyword": "金额上限"}).json()
    assert kw["total"] == 1 and kw["items"][0]["title"] == "补充规则 7"
    # 通配符按字面量匹配，不放大检索范围
    assert client.get(url, headers=h, params={"keyword": "%"}).json()["total"] == 0


def test_unlinked_approvals_paged_excludes_linked_and_expires(client: TestClient) -> None:
    h, pid, ids = _seed(client)
    url = f"/api/v1/projects/{pid}/agent-approvals/paged"
    body = client.get(url, headers=h).json()
    names = {i["tool_name"] for i in body["items"]}
    assert ids["linked"] not in {i["id"] for i in body["items"]}
    assert names == {"deploy_tool", "stale_tool", "done_tool"} and body["total"] == 3
    assert body["pending_total"] == 1
    assert {i["status"] for i in body["items"] if i["tool_name"] == "stale_tool"} == {"expired"}
    approved = client.get(url, headers=h, params={"status": "approved"}).json()
    assert [i["tool_name"] for i in approved["items"]] == ["done_tool"]


def test_inbox_paged_rejects_non_member(client: TestClient) -> None:
    _, pid, _ = _seed(client)
    _, out_token = register_and_login(client, "inbox_outsider", "inbox_outsider@example.com")
    h_out = {"Authorization": f"Bearer {out_token}"}
    assert client.get(f"/api/v1/projects/{pid}/superagent/inbox/paged", headers=h_out).status_code == 404
    assert client.get(f"/api/v1/projects/{pid}/agent-approvals/paged", headers=h_out).status_code == 404
