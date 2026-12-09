"""流水线调度事件与通知投递记录的服务端分页：总数、页间不重叠、按流水线筛选与跨项目隔离。"""
from __future__ import annotations

import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import SessionLocal
from app.modules.automation.models import PipelineRun
from app.modules.automation.schedule_dispatcher import dispatch_scheduled_occurrence
from app.modules.notifications.models import NotificationDelivery
from tests.conftest import create_admin_and_login, register_and_login


def _setup(client: TestClient, tmpdir: str) -> tuple[dict[str, str], int, int]:
    _, token = create_admin_and_login(client, "pipe_pager", "pipe_pager@example.com")
    h = {"Authorization": f"Bearer {token}"}
    org = client.post("/api/v1/organizations", headers=h, json={"name": "流水线部", "slug": "pipe-pager-org"}).json()
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org["id"], "name": "分页", "key": "PIPEPAGE"}).json()["id"]
    lp = client.post(f"/api/v1/projects/{pid}/local-projects", headers=h, json={"name": "ws", "root_path": str(Path(tmpdir).resolve())}).json()
    resp = client.post(f"/api/v1/projects/{pid}/pipelines", headers=h, json={
        "name": "分页流水线", "local_project_id": lp["id"], "definition_format": "yaml",
        "definition_yaml": "steps:\n  - id: s1\n    command: echo ok\n",
        "schedule_cron": "0 9 * * *", "schedule_timezone": "UTC", "schedule_enabled": True, "schedule_overlap_policy": "queue",
    })
    assert resp.status_code == 201, resp.text
    pipe_id = resp.json()["id"]
    assert client.post(f"/api/v1/projects/{pid}/pipelines/{pipe_id}/publish", headers=h, json={}).status_code == 200
    return h, pid, pipe_id


def test_schedule_events_and_deliveries_paged(client: TestClient) -> None:
    with tempfile.TemporaryDirectory(prefix="atp_pipe_page_") as tmpdir:
        h, pid, pipe_id = _setup(client, tmpdir)
        base = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
        with SessionLocal() as db:
            for day in range(3):
                assert dispatch_scheduled_occurrence(db, pipe_id, scheduled_for_utc=base + timedelta(days=day)) is not None
            run_id = db.scalars(select(PipelineRun.id).where(PipelineRun.pipeline_id == pipe_id)).first()
            assert run_id is not None
            for i in range(12):
                db.add(NotificationDelivery(project_id=pid, pipeline_run_id=run_id, event_type="pipeline.finished", status="sent", business_message=f"m{i}"))
            db.commit()

        ev_url = f"/api/v1/projects/{pid}/pipelines/{pipe_id}/schedule-events/paged"
        p1 = client.get(ev_url, headers=h, params={"page": 1, "page_size": 2}).json()
        p2 = client.get(ev_url, headers=h, params={"page": 2, "page_size": 2}).json()
        assert p1["total"] == 3 and len(p1["items"]) == 2 and len(p2["items"]) == 1
        assert {e["id"] for e in p1["items"]}.isdisjoint({e["id"] for e in p2["items"]})
        assert p1["items"][0]["id"] > p1["items"][1]["id"] > p2["items"][0]["id"]

        dl_url = f"/api/v1/projects/{pid}/pipeline-deliveries/paged"
        d2 = client.get(dl_url, headers=h, params={"pipeline_id": pipe_id, "page": 2, "page_size": 5}).json()
        assert d2["total"] == 12 and len(d2["items"]) == 5
        other = client.get(dl_url, headers=h, params={"pipeline_id": pipe_id + 9999}).json()
        assert other["total"] == 0

        _, out_token = register_and_login(client, "pipe_outsider", "pipe_outsider@example.com")
        h_out = {"Authorization": f"Bearer {out_token}"}
        assert client.get(ev_url, headers=h_out).status_code == 404
        assert client.get(dl_url, headers=h_out).status_code == 404
