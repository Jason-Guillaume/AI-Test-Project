"""用本地 PostgreSQL 和 Redis/RQ 验证协作节点的持久化投递与防重。"""
from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from redis import Redis
from rq import Queue, SimpleWorker

from app.core.database import SessionLocal
from app.modules.agents import task_orchestrator, workspace_dispatch
from app.modules.execution.models import Job
from tests.test_superagent_journeys import _bootstrap_workspace


def test_lost_dispatch_recovers_and_duplicate_attempt_is_fenced(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, tester, _, project = _bootstrap_workspace(client, "durable")
    name = f"test_superagent_{uuid.uuid4().hex}"
    test_redis_url = os.getenv("TEST_REDIS_URL", "redis://127.0.0.1:6380/14")
    monkeypatch.setattr(workspace_dispatch.settings, "REDIS_URL", test_redis_url)
    monkeypatch.setattr(workspace_dispatch, "RQ_QUEUE_NAME", name)
    monkeypatch.setattr(task_orchestrator, "launch_dag_scheduler", lambda *_args: None)
    endpoint = f"/api/v1/projects/{project}/superagent/tasks"
    created = client.post(endpoint, headers=tester, json={
        "goal": "核查并发投递", "max_concurrency": 1,
        "nodes": [
            {"node_key": "first", "title": "分析库存", "role_template": "rag_researcher", "inputs": {"skip_artifact": True}},
            {"node_key": "next", "title": "汇总结果", "role_template": "rag_researcher", "depends_on": ["first"], "inputs": {"skip_artifact": True}},
        ],
    })
    assert created.status_code == 201, created.text
    task_id = created.json()["task"]["id"]
    [(job_id, lost_claim, _)] = workspace_dispatch._reserve_dispatch(task_id)
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        job.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()

    with Redis.from_url(test_redis_url) as redis:
        queue = Queue(name, connection=redis)
        try:
            assert workspace_dispatch.dispatch_workspace_jobs() == 1
            assert workspace_dispatch.dispatch_workspace_jobs() == 0
            [first_claim] = queue.job_ids
            assert first_claim != lost_claim
            assert workspace_dispatch.execute_workspace_job(job_id, lost_claim) == "stale_claim"
            worker = SimpleWorker([queue], connection=redis, name=name)
            assert worker.work(burst=True)
            assert workspace_dispatch.execute_workspace_job(job_id, first_claim) == "stale_claim"
            assert workspace_dispatch.dispatch_workspace_jobs() == 1
            assert worker.work(burst=True)
            assert workspace_dispatch.dispatch_workspace_jobs() == 0
        finally:
            queue.empty()
    detail = client.get(f"{endpoint}/{task_id}", headers=tester).json()
    assert detail["task"]["phase"] == "completed"
    assert all(row["attempt_no"] == 1 and row["phase"] == "completed" for row in detail["workers"])
