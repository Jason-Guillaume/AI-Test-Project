"""平台运营看板验收：图表数据与夹具记录逐项核对、角色边界、未知健康状态不冒充正常、组织筛选。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.execution.models import Job
from tests.conftest import create_admin_and_login, register_and_login


def _seed(org_id: int, pid: int) -> None:
    now = datetime.now(UTC)
    rows = [("pipeline", "succeeded", 0), ("pipeline", "failed", 0), ("pipeline", "cancelled", 1),
            ("superagent_parent", "succeeded", 1), ("knowledge_index", "succeeded", 2), ("pipeline", "succeeded", 40)]
    with SessionLocal() as db:
        for job_type, status, age in rows:
            db.add(Job(organization_id=org_id, project_id=pid, job_type=job_type, status=status, created_at=now - timedelta(days=age)))
        db.commit()


def test_dashboard_reconciles_with_fixture_records(client: TestClient) -> None:
    _, tok = create_admin_and_login(client, "dash_admin", "dash_admin@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org = client.post("/api/v1/organizations", headers=h, json={"name": "看板部", "slug": "dash-org"}).json()["id"]
    org2 = client.post("/api/v1/organizations", headers=h, json={"name": "其他部", "slug": "dash-org2"}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org, "name": "看板项目", "key": "DASH"}).json()["id"]
    pid2 = client.post("/api/v1/projects", headers=h, json={"organization_id": org2, "name": "其他项目", "key": "DASH2"}).json()["id"]
    _seed(org, pid)
    _seed(org2, pid2)
    data = client.get("/api/v1/admin/platform-dashboard", headers=h, params={"days": 14, "organization_id": org}).json()
    # 40 天前的记录不在 14 天窗口内；其他组织的记录被筛选排除
    assert data["kpis"] == {"pipeline_runs": 3, "agent_jobs": 1, "agent_tasks": 0, "other_jobs": 1}
    assert data["status_distribution"]["pipeline"] == {"succeeded": 1, "failed": 1, "cancelled": 1}
    assert len(data["daily"]) == 14 and data["range"]["timezone"] == "UTC"
    today = data["daily"][-1]
    assert today["date"] == datetime.now(UTC).date().isoformat() and today["pipeline"] == 2
    assert sum(d["pipeline"] for d in data["daily"]) == 3 and sum(d["other"] for d in data["daily"]) == 1
    all_orgs = client.get("/api/v1/admin/platform-dashboard", headers=h).json()
    assert all_orgs["kpis"]["pipeline_runs"] == 6
    health = data["health"]
    assert health["database"]["status"] == "ok"
    assert health["redis"]["status"] in {"ok", "unavailable"}
    if health["redis"]["status"] != "ok":
        assert health["queue_depth"] is None and health["scheduler"]["status"] == "unknown"


def test_dashboard_requires_platform_admin(client: TestClient) -> None:
    _, tok = register_and_login(client, "dash_user", "dash_user@example.com")
    assert client.get("/api/v1/admin/platform-dashboard", headers={"Authorization": f"Bearer {tok}"}).status_code == 403
    assert client.get("/api/v1/admin/platform-dashboard").status_code == 401
