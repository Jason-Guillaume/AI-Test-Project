"""流水线清单与生命周期验收：≥3 条流水线（含禁用/从未运行/失败）、服务端汇总、按 ID 隔离历史、复制禁用草稿、归档拒绝触发、恢复保持禁用定时。"""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.automation.models import Pipeline
from tests.helpers.execution_helpers import setup_execution_project, wait_pipeline_run


def _pipeline(client: TestClient, h: dict, pid: int, lp: int, name: str, command: str, **extra: object) -> dict:
    resp = client.post(f"/api/v1/projects/{pid}/pipelines", headers=h, json={
        "name": name, "local_project_id": lp, "definition_format": "yaml",
        "definition_yaml": f"steps:\n  - id: s1\n    name: 步骤\n    command: \"{command}\"\n", **extra,
    })
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_inventory_isolation_duplicate_archive_restore(client: TestClient) -> None:
    h, pid = setup_execution_project(client, "pipe_life")
    py = sys.executable
    with tempfile.TemporaryDirectory(prefix="atp_pipe_life_") as tmp:
        ws = Path(tmp).resolve()
        (ws / "README.md").write_text("demo\n", encoding="utf-8")
        for cmd in (["git", "init", "-b", "main"], ["git", "-c", "user.email=qa@example.com", "-c", "user.name=QA", "commit",
                    "--allow-empty", "-m", "init"]):
            subprocess.run(cmd, cwd=str(ws), check=True, capture_output=True)
        lp = client.post(f"/api/v1/projects/{pid}/local-projects", headers=h, json={"name": "life", "root_path": str(ws)}).json()["id"]
        ok = _pipeline(client, h, pid, lp, "通过流水线", f"{py} -c 'print(1)'", notify_webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/secret-token")
        bad = _pipeline(client, h, pid, lp, "失败流水线", f"{py} -c 'import sys; sys.exit(3)'")
        idle = _pipeline(client, h, pid, lp, "从未运行", f"{py} -c 'print(2)'")
        assert client.post(f"/api/v1/projects/{pid}/pipelines/{ok['id']}/publish", headers=h, json={"change_note": "发布"}).status_code == 200
        ok_run = client.post(f"/api/v1/projects/{pid}/pipelines/{ok['id']}/trigger", headers=h, json={}).json()
        bad_run = client.post(f"/api/v1/projects/{pid}/pipelines/{bad['id']}/trigger", headers=h, json={"use_draft": True}).json()
        ok_done = wait_pipeline_run(client, h, pid, ok_run["id"])
        assert ok_done["status"] == "succeeded", ok_done.get("error_message")
        assert wait_pipeline_run(client, h, pid, bad_run["id"])["status"] == "failed"

        inv = client.get(f"/api/v1/projects/{pid}/pipelines/inventory", headers=h, params={"page_size": 2}).json()
        assert inv["total"] == 3 and len(inv["items"]) == 2 and inv["summary"]["total"] == 3
        assert inv["summary"]["recent_failures"] == 1 and inv["summary"]["running"] == 0
        found = client.get(f"/api/v1/projects/{pid}/pipelines/inventory", headers=h, params={"keyword": "从未"}).json()["items"]
        assert [i["id"] for i in found] == [idle["id"]] and found[0]["latest_run"] is None
        by_id = {i["id"]: i for i in client.get(f"/api/v1/projects/{pid}/pipelines/inventory", headers=h).json()["items"]}
        assert by_id[bad["id"]]["latest_run"]["status"] == "failed" and by_id[ok["id"]]["latest_run"]["id"] == ok_run["id"]
        runs_ok = client.get(f"/api/v1/projects/{pid}/pipeline-runs", headers=h, params={"pipeline_id": ok["id"]}).json()
        assert [r["id"] for r in runs_ok] == [ok_run["id"]]

        dup = client.post(f"/api/v1/projects/{pid}/pipelines/{ok['id']}/duplicate", headers=h).json()
        assert dup["status"] == "draft" and dup["schedule_enabled"] is False and dup["published_version"] is None
        assert dup["local_project_id"] == lp
        with SessionLocal() as db:
            assert db.get(Pipeline, ok["id"]).notify_webhook_url.endswith("secret-token")
            assert db.get(Pipeline, dup["id"]).notify_webhook_url == "", "复制不得带出 Webhook 密钥地址"

        archived = client.post(f"/api/v1/projects/{pid}/pipelines/{ok['id']}/archive", headers=h).json()
        assert archived["pipeline"]["status"] == "archived" and archived["pipeline"]["schedule_enabled"] is False
        rejected = client.post(f"/api/v1/projects/{pid}/pipelines/{ok['id']}/trigger", headers=h, json={})
        assert rejected.status_code == 409 and rejected.json()["code"] == "PIPELINE_ARCHIVED"
        assert client.patch(f"/api/v1/projects/{pid}/pipelines/{ok['id']}", headers=h, json={"schedule_enabled": True}).status_code == 409
        assert client.get(f"/api/v1/projects/{pid}/pipeline-runs/{ok_run['id']}", headers=h).status_code == 200
        inv_after = client.get(f"/api/v1/projects/{pid}/pipelines/inventory", headers=h).json()
        assert inv_after["total"] == 3 and inv_after["summary"]["archived"] == 1

        restored = client.post(f"/api/v1/projects/{pid}/pipelines/{ok['id']}/restore", headers=h).json()
        assert restored["status"] == "published" and restored["schedule_enabled"] is False
        assert client.post(f"/api/v1/projects/{pid}/pipelines/{ok['id']}/restore", headers=h).status_code == 409
