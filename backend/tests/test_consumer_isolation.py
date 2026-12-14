"""使用真实 RQ 消费进程验证分队列执行、异常退出和不确定结果保护。"""
import os
import subprocess
import sys
import time
import uuid
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta

from redis import Redis
from rq import Queue

from app.core.config import settings
from app.core.database import SessionLocal
from app.modules.agents import dag_scheduler, task_orchestrator
from app.modules.agents.workspace_dispatch import _reserve_dispatch
from app.modules.execution.engine import execute_job_by_id
from app.modules.execution.job_recovery import recover_stale_job_records
from app.modules.execution.models import Job
from app.modules.execution.rq_dispatcher import (
    clear_redis_cancel_flag,
    is_redis_cancel_flagged,
    rq_job_key,
    set_redis_cancel_flag,
)
from app.modules.execution.rq_routes import LEGACY_QUEUE, QueueState, probe_claim, resolve_queue
from app.modules.projects.models import Project
from tests.helpers.consumer_jobs import _block_pipeline, _interrupt_after_write, _measure_node
from tests.helpers.execution_helpers import setup_execution_project
from tests.test_superagent_journeys import _bootstrap_workspace


def _redis_url():
    return os.getenv("TEST_REDIS_URL") or "redis://127.0.0.1:6380/14"


@contextmanager
def _consumer(queue):
    env = {**os.environ, "REDIS_URL": _redis_url(), "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES"}
    with subprocess.Popen(
        [sys.executable, "-m", "app.workers.rq_worker", "--queues", queue.name, "--burst", "--name", uuid.uuid4().hex],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ) as proc:
        try:
            yield proc
            assert proc.wait(timeout=65) == 0
        finally:
            if proc.poll() is None:
                proc.kill()


def _create_branches(client, monkeypatch):
    monkeypatch.setattr(dag_scheduler, "launch_dag_scheduler", lambda *_a, **_kw: None)
    monkeypatch.setattr(task_orchestrator, "launch_dag_scheduler", lambda *_a, **_kw: None)
    headers, _, org, project = _bootstrap_workspace(client, "isolate")
    for tag in ("fast_chat", "reasoning"):
        model = client.post(f"/api/v1/organizations/{org}/models", headers=headers, json={
            "name": tag, "model_id": tag, "provider": "test_double", "routing_tags": [tag], "is_default": tag == "fast_chat",
        })
        assert model.status_code == 201
    nodes = [
        {"node_key": name, "title": name, "role_template": "api_analyst",
         "inputs": {"skip_artifact": True, "work_delay_ms": 600}}
        for name in ("left", "right", "join")
    ]
    nodes[-1]["depends_on"] = ["left", "right"]
    response = client.post(f"/api/v1/projects/{project}/superagent/tasks", headers=headers, json={
        "goal": "队列隔离回归验证", "mode": "execute", "max_concurrency": 2, "nodes": nodes,
    })
    assert response.status_code == 201
    return response.json()["task"]["id"]


def test_agent_consumers_overlap_during_blocked_pipeline(client, monkeypatch):
    task = _create_branches(client, monkeypatch)
    key = uuid.uuid4().hex
    with Redis.from_url(_redis_url()) as redis, ExitStack() as stack:
        pipeline = Queue(resolve_queue("pipeline") + key, connection=redis)
        agents = Queue(resolve_queue("superagent_worker") + key, connection=redis)
        assert pipeline.name != agents.name
        blocked = pipeline.enqueue(_block_pipeline, key)
        stack.enter_context(_consumer(pipeline))
        try:
            deadline = time.monotonic() + 40
            while not redis.exists(key):
                assert time.monotonic() < deadline and not blocked.is_failed
                time.sleep(0.05)
            claims = _reserve_dispatch(task, agents)
            assert len(claims) == 2 and not _reserve_dispatch(task, agents)
            jobs = [agents.enqueue(_measure_node, jid, claim, key, job_id=claim) for jid, claim, _ in claims]
            with _consumer(agents), _consumer(agents):
                pass
            for job in jobs:
                job.refresh()
                assert job.is_finished
            results = [job.return_value() for job in jobs]
            assert jobs[0].worker_name != jobs[1].worker_name
            assert all(row[3] == "succeeded" for row in results)
            assert results[0][0] != results[1][0]
            overlap = min(row[2] for row in results) - max(row[1] for row in results)
            assert overlap > 0
            assert len(_reserve_dispatch(task, agents)) == 1
        finally:
            redis.rpush(key + ":release", "done")
            redis.expire(key + ":release", 90)
        stack.close()
        blocked.refresh()
        start, end = blocked.return_value()
        assert all(start < row[1] < row[2] < end for row in results)
        print(f"流水线={start,end}，分支={results}，重叠={overlap:.3f}秒")


def test_worker_death_and_redis_unavailable_preserve_single_effect(client, monkeypatch):
    _, project = setup_execution_project(client, "consumer_failure")
    key = uuid.uuid4().hex
    with SessionLocal() as db:
        job = Job(project_id=project, organization_id=db.get(Project, project).organization_id,
                  job_type="pipeline", status="running", claim_token=key, attempt_no=1, is_idempotent=False,
                  max_retries=2, lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        db.add(job)
        db.commit()
        jid = job.id
    with Redis.from_url(_redis_url()) as redis:
        queue = Queue(resolve_queue("pipeline") + key, connection=redis)
        dead = queue.enqueue(_interrupt_after_write, key, job_id=rq_job_key(jid, 1))
        with _consumer(queue):
            pass
        dead.refresh()
        assert dead.is_failed and redis.get(key) == b"1"
        monkeypatch.setattr(settings, "REDIS_URL", "redis://127.0.0.1:1/0")
        assert not any(recover_stale_job_records(check_rq=True, project_id=project).values())
        with SessionLocal() as db:
            row = db.get(Job, jid)
            assert row.claim_token == key and row.status == "running" and row.lease_expires_at > datetime.now(UTC)
            row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
            db.commit()
        monkeypatch.setattr(settings, "REDIS_URL", _redis_url())
        assert probe_claim(redis, dead.id) == QueueState.TERMINAL
        assert recover_stale_job_records(check_rq=True, project_id=project)["failed"] == [jid]
        assert execute_job_by_id(jid, expected_claim=key) == "failed"
        assert not any(recover_stale_job_records(check_rq=True, project_id=project).values())
        with SessionLocal() as db:
            row = db.get(Job, jid)
            assert not row.claim_token and row.retry_count == 0 and row.status_reason == "worker_lost"
        assert redis.get(key) == b"1"
        dead.delete()


def test_legacy_and_new_queue_mixed_consumption_and_cancel_retry(client, monkeypatch):
    _, project = setup_execution_project(client, "consumer_mixed")
    monkeypatch.setattr(settings, "REDIS_URL", _redis_url())
    monkeypatch.setenv("EXECUTION_DISPATCH_MODE", "rq")
    key = uuid.uuid4().hex
    with Redis.from_url(_redis_url()) as redis:
        legacy_q = Queue(f"{LEGACY_QUEUE}_{key}", connection=redis)
        pipeline_q = Queue(f"{resolve_queue('pipeline')}_{key}", connection=redis)
        j_old = legacy_q.enqueue(_block_pipeline, key + ":old")
        j_new = pipeline_q.enqueue(_block_pipeline, key + ":new")
        redis.rpush(key + ":old:release", "ok")
        redis.rpush(key + ":new:release", "ok")
        redis.expire(key + ":old:release", 60)
        redis.expire(key + ":new:release", 60)
        env = {**os.environ, "REDIS_URL": _redis_url(), "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES"}
        with subprocess.Popen(
            [sys.executable, "-m", "app.workers.rq_worker", "--queues", f"{legacy_q.name},{pipeline_q.name}", "--burst", "--name", uuid.uuid4().hex],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ) as proc:
            assert proc.wait(timeout=65) == 0
        j_old.refresh()
        j_new.refresh()
        assert j_old.is_finished and j_new.is_finished

    with SessionLocal() as db:
        job = Job(
            project_id=project, organization_id=db.get(Project, project).organization_id,
            job_type="pipeline", status="running", claim_token=key, attempt_no=1, is_idempotent=True,
            max_retries=2, lease_expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
        db.add(job)
        db.commit()
        jid = job.id
    assert set_redis_cancel_flag(jid)
    assert is_redis_cancel_flagged(jid)
    clear_redis_cancel_flag(jid)
    assert not is_redis_cancel_flagged(jid)
    assert rq_job_key(jid, 1) != rq_job_key(jid, 2)
    assert recover_stale_job_records(check_rq=False, project_id=project)["requeued"] == [jid]
