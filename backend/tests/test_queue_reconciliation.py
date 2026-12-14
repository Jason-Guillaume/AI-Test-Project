"""隔离 Redis 与 PostgreSQL 的路由、恢复和跨项目游标验证。"""
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from redis import Redis
from rq import Queue
from rq.job import Job as RedisJob
from sqlalchemy import select

from app.core.database import SessionLocal
from app.core.errors import AppError
from app.modules.agents import workspace_dispatch
from app.modules.agents.models import AgentSession
from app.modules.agents.review_recovery import dispatch_orphan_reviews
from app.modules.agents.workspace_models import SuperAgentTask, SuperAgentWorkerRun
from app.modules.execution.engine import ExecutionEngine, JobExecutionOutcome, execute_job_by_id
from app.modules.execution.job_recovery import finalize_job_outcome, heartbeat_job_record, recover_stale_job_records
from app.modules.execution.models import Job, JobEvent
from app.modules.execution.rq_dispatcher import get_rq_job_status, rq_job_key
from app.modules.execution.rq_routes import QueueState, consumer_queues, probe_claim, resolve_queue
from app.modules.projects.models import Project
from app.modules.system.models import User
from tests.helpers.execution_helpers import setup_execution_project


def _redis_url():
    return os.getenv("TEST_REDIS_URL", "redis://127.0.0.1:6380/14")


def test_route_compatibility_and_unknown_ownership(client, monkeypatch):
    assert resolve_queue("superagent_plan") == resolve_queue("superagent_worker") == "atp_agent"
    assert resolve_queue("pipeline") == "atp_pipeline"
    assert resolve_queue("knowledge_rebuild") == "atp_background"
    assert "atp_execution" in consumer_queues()
    _, pid = setup_execution_project(client, "rq_owner")
    with SessionLocal() as db:
        job = Job(project_id=pid, organization_id=db.get(Project, pid).organization_id, job_type="pipeline",
                  status="running", is_idempotent=False, claim_token="fixture", cancel_requested=True,
                  lease_expires_at=datetime.now(UTC) - timedelta(seconds=10))
        db.add(job)
        db.commit()
        jid = job.id
    assert execute_job_by_id(jid, expected_claim="expired") == "stale_rejected"
    monkeypatch.setattr(workspace_dispatch.settings, "REDIS_URL", "redis://127.0.0.1:1/0")
    assert get_rq_job_status(jid, 1) == QueueState.UNKNOWN
    assert not any(recover_stale_job_records(check_rq=True, project_id=pid).values())
    with SessionLocal() as db:
        job = db.get(Job, jid)
        assert job.status == "running" and job.claim_token == "fixture" and job.cancel_requested
        assert job.lease_expires_at > datetime.now(UTC)
    monkeypatch.setattr(workspace_dispatch.settings, "REDIS_URL", _redis_url())
    with Redis.from_url(_redis_url()) as redis:
        probe_id = uuid.uuid4().int
        assert get_rq_job_status(probe_id, 1) == QueueState.NOT_FOUND
        queue = Queue(f"compat_{probe_id}", connection=redis)
        queued = queue.enqueue(execute_job_by_id, probe_id, job_id=rq_job_key(probe_id))
        try:
            assert get_rq_job_status(probe_id, 1) == QueueState.ACTIVE
            assert get_rq_job_status(probe_id, None) == QueueState.ACTIVE
            queued.cancel()
            assert get_rq_job_status(probe_id, 1) == QueueState.TERMINAL
        finally:
            queued.delete()


def test_stale_started_job_with_naive_heartbeat_recovers_as_not_found(monkeypatch):
    monkeypatch.setattr(workspace_dispatch.settings, "REDIS_URL", _redis_url())
    key = f"atp-stale-{uuid.uuid4().hex}"
    worker_name = f"dead-worker-{uuid.uuid4().hex}"
    with Redis.from_url(_redis_url()) as redis:
        job = RedisJob.create(execute_job_by_id, args=(999999,), id=key, timeout=30, connection=redis)
        job.set_status("started")
        # 故意写入 naive UTC 过期心跳，验证 probe_claim 兼容时区并识别为僵尸作业。
        expired_naive = (datetime.now(UTC) - timedelta(seconds=300)).replace(tzinfo=None)
        job.started_at = expired_naive
        job.last_heartbeat = expired_naive
        job.worker_name = worker_name
        job.save()
        try:
            assert probe_claim(redis, key) == QueueState.NOT_FOUND
            redis.hset(f"rq:worker:{worker_name}", mapping={"state": "busy"})
            redis.expire(f"rq:worker:{worker_name}", 30)
            assert probe_claim(redis, key) == QueueState.ACTIVE
        finally:
            redis.delete(f"rq:worker:{worker_name}")
            job.delete()


def test_concurrent_recovery_and_stale_claim_fencing(client):
    _, pid = setup_execution_project(client, "rq_fence")
    with SessionLocal() as db:
        org_id = db.get(Project, pid).organization_id
        job = Job(
            project_id=pid, organization_id=org_id, job_type="pipeline", status="running", phase="running",
            is_idempotent=True, max_retries=2, attempt_no=1, claim_token="old-claim",
            lease_expires_at=datetime.now(UTC) - timedelta(seconds=30),
        )
        db.add(job)
        db.commit()
        jid = job.id

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(recover_stale_job_records, check_rq=False, project_id=pid)
        f2 = pool.submit(recover_stale_job_records, check_rq=False, project_id=pid)
        res1, res2 = f1.result(), f2.result()

    assert sorted(res1["requeued"] + res2["requeued"]) == [jid]
    with SessionLocal() as db:
        events = db.scalars(select(JobEvent).where(JobEvent.job_id == jid, JobEvent.event_type == "job.recovered_requeued")).all()
        assert len(events) == 1
        row = db.get(Job, jid)
        row.status, row.phase, row.claim_token, row.attempt_no = "running", "running", "new-claim", 2
        row.heartbeat_at = None
        db.commit()

    heartbeat_job_record(jid, progress=88, claim_token="old-claim")
    assert finalize_job_outcome(jid, JobExecutionOutcome(status="succeeded"), claim_token="old-claim", attempt_no=1) == "stale_rejected"
    assert finalize_job_outcome(jid, JobExecutionOutcome(status="succeeded"), claim_token="new-claim", attempt_no=1) == "stale_rejected"
    with SessionLocal() as db:
        row = db.get(Job, jid)
        assert row.status == "running" and row.progress != 88 and row.claim_token == "new-claim"


def test_dispatch_pending_jobs_isolates_single_rq_error(client, monkeypatch):
    _, pid = setup_execution_project(client, "rq_batch")
    with SessionLocal() as db:
        org_id = db.get(Project, pid).organization_id
        j1 = Job(project_id=pid, organization_id=org_id, job_type="pipeline", status="queued", priority=90)
        j2 = Job(project_id=pid, organization_id=org_id, job_type="pipeline", status="queued", priority=80)
        db.add_all([j1, j2])
        db.commit()
        id1, id2 = j1.id, j2.id

    eng = ExecutionEngine(max_workers=4)
    eng.dispatch_mode = "rq"
    eng.register_handler("pipeline", lambda _jid, _ctx: JobExecutionOutcome(status="succeeded"))
    attempted: list[int] = []

    def _flaky_enqueue(jid: int) -> None:
        attempted.append(jid)
        if jid == id1:
            raise AppError(503, "RQ_UNAVAILABLE", "模拟首条入队失败")

    monkeypatch.setattr(eng, "_enqueue_claimed_job", _flaky_enqueue)
    claimed = eng.dispatch_pending_jobs()
    assert id1 in claimed and id2 in claimed
    assert attempted == [id1, id2]
    with SessionLocal() as db:
        assert db.get(Job, id2).phase == "dispatched"
        claim2 = db.get(Job, id2).claim_token
    assert eng.run_claimed_job(id2, expected_claim=claim2) == "succeeded"


def test_review_recovery_respects_active_or_unknown_rq_claim(client, monkeypatch):
    _, pid = setup_execution_project(client, "rq_rev")
    monkeypatch.setattr(workspace_dispatch.settings, "REDIS_URL", _redis_url())
    claim_active = f"sa-rev-active-{uuid.uuid4().hex}"
    claim_missing = f"sa-rev-missing-{uuid.uuid4().hex}"
    with SessionLocal() as db:
        org_id = db.get(Project, pid).organization_id
        user_id = db.scalar(select(User.id))
        session = AgentSession(project_id=pid, user_id=user_id)
        db.add(session)
        db.flush()
        task = SuperAgentTask(organization_id=org_id, project_id=pid, session_id=session.id, created_by=user_id, title="评审核对", phase="running")
        db.add(task)
        db.flush()
        expired = datetime.now(UTC) - timedelta(seconds=30)
        w_active = SuperAgentWorkerRun(
            task_id=task.id, project_id=pid, plan_version=1, node_key="n1", role_template="api_analyst",
            title="n1", phase="review_pending", review_claim_id=claim_active,
            review_lease_expires_at=expired, review_attempt_no=1,
        )
        w_missing = SuperAgentWorkerRun(
            task_id=task.id, project_id=pid, plan_version=1, node_key="n2", role_template="api_analyst",
            title="n2", phase="review_pending", review_claim_id=claim_missing,
            review_lease_expires_at=expired, review_attempt_no=1,
        )
        db.add_all([w_active, w_missing])
        db.commit()
        id_active, id_missing = w_active.id, w_missing.id

    with Redis.from_url(_redis_url()) as redis:
        queue = Queue(f"rev_{uuid.uuid4().hex}", connection=redis)
        enq = queue.enqueue(execute_job_by_id, 0, job_id=claim_active)
        try:
            dispatched = dispatch_orphan_reviews(queue)
            assert dispatched == 1
            with SessionLocal() as db:
                row_a = db.get(SuperAgentWorkerRun, id_active)
                row_m = db.get(SuperAgentWorkerRun, id_missing)
                assert row_a.review_claim_id == claim_active and row_a.review_attempt_no == 1
                assert row_a.review_lease_expires_at > datetime.now(UTC)
                assert row_m.review_claim_id != claim_missing and row_m.review_attempt_no == 2
        finally:
            enq.delete()
            queue.empty()


def test_cyclic_scan_reaches_later_projects(client, monkeypatch):
    _, pid = setup_execution_project(client, "rq_fair")
    monkeypatch.setattr(workspace_dispatch, "RQ_QUEUE_NAME", uuid.uuid4().hex)
    with SessionLocal() as db:
        org = db.get(Project, pid).organization_id
        other = Project(organization_id=org, name="另一项目", key="OTHER")
        db.add(other)
        db.flush()
        user = db.scalar(select(User.id))
        tasks = []
        for project, count in ((pid, 200), (other.id, 1)):
            session = AgentSession(project_id=project, user_id=user)
            db.add(session)
            db.flush()
            tasks.extend(SuperAgentTask(organization_id=org, project_id=project, session_id=session.id, created_by=user,
                                        title="巡检", current_plan_version=1, phase="running") for _ in range(count))
        db.add_all(tasks)
        db.commit()
    with Redis.from_url(_redis_url()) as redis:
        assert workspace_dispatch._task_page(redis) == [task.id for task in tasks[:200]]
        assert workspace_dispatch._task_page(redis) == [tasks[-1].id]
        assert workspace_dispatch._task_page(redis) == [task.id for task in tasks[:200]]
        assert workspace_dispatch._task_page(redis) == [tasks[-1].id]
