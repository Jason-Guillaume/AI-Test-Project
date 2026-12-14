"""验证 >200 活跃任务跨项目公平调度、双并发调度器防重派与普通队列防饿死。"""
import os
import uuid
from concurrent.futures import ThreadPoolExecutor

from redis import Redis
from rq import Queue
from sqlalchemy import select

from app.core.database import SessionLocal
from app.modules.agents import workspace_dispatch
from app.modules.agents.models import AgentSession
from app.modules.agents.workspace_models import SuperAgentTask, SuperAgentWorkerRun
from app.modules.execution.job_recovery import claim_pending_jobs
from app.modules.execution.models import Job, ProjectExecutionQuota
from app.modules.projects.models import Project
from app.modules.system.models import User
from tests.helpers.execution_helpers import setup_execution_project


def _redis_url() -> str:
    return os.getenv("TEST_REDIS_URL", "redis://127.0.0.1:6380/14")


def test_over_200_active_tasks_and_concurrent_schedulers_fairness(client, monkeypatch):
    _, pid_a = setup_execution_project(client, "fair_a")
    queue_name = f"fair_{uuid.uuid4().hex}"
    monkeypatch.setattr(workspace_dispatch, "RQ_QUEUE_NAME", queue_name)
    monkeypatch.setattr(workspace_dispatch.settings, "REDIS_URL", _redis_url())

    with SessionLocal() as db:
        org_id = db.get(Project, pid_a).organization_id
        proj_b = Project(organization_id=org_id, name="公平项目B", key=f"FB{uuid.uuid4().hex[:6].upper()}")
        db.add(proj_b)
        db.flush()
        pid_b = proj_b.id
        user_id = db.scalar(select(User.id))
        sess_a = AgentSession(project_id=pid_a, user_id=user_id)
        sess_b = AgentSession(project_id=pid_b, user_id=user_id)
        db.add_all([sess_a, sess_b])
        db.flush()

        # 项目 A 创建 205 个早期暂停/阻塞活跃任务，占用首页 200 槽。
        tasks_a = [
            SuperAgentTask(
                organization_id=org_id, project_id=pid_a, session_id=sess_a.id, created_by=user_id,
                title=f"阻塞任务-{idx}", current_plan_version=1, phase="pause_requested",
            )
            for idx in range(205)
        ]
        db.add_all(tasks_a)
        db.flush()

        # 项目 B 在第 206+ 位创建 2 个就绪任务并挂载可调度 Worker 节点。
        b_job_ids: list[int] = []
        b_task_ids: list[int] = []
        for idx in range(2):
            parent = Job(organization_id=org_id, project_id=pid_b, job_type="superagent_parent", status="running", phase="running")
            worker_job = Job(organization_id=org_id, project_id=pid_b, job_type="superagent_worker", status="queued", phase="queued")
            db.add_all([parent, worker_job])
            db.flush()
            task_b = SuperAgentTask(
                organization_id=org_id, project_id=pid_b, session_id=sess_b.id, created_by=user_id,
                parent_job_id=parent.id, title=f"就绪任务B-{idx}", current_plan_version=1, phase="running", max_concurrency=2,
            )
            db.add(task_b)
            db.flush()
            db.add(SuperAgentWorkerRun(
                task_id=task_b.id, project_id=pid_b, job_id=worker_job.id, plan_version=1,
                node_key=f"node_{idx}", role_template="api_analyst", title=f"节点{idx}", phase="queued", status="queued",
            ))
            b_job_ids.append(worker_job.id)
            b_task_ids.append(task_b.id)
        db.commit()

    with SessionLocal() as db:
        before = workspace_dispatch.collect_workspace_scheduling_metrics(db)
        assert before["active_tasks"] >= 207 and before["queued_workers"] >= 2 and before["projects_with_backlog"] >= 1

    with Redis.from_url(_redis_url()) as redis:
        queue = Queue(queue_name, connection=redis)
        # 第一页覆盖前 200 个阻塞任务，第二页必须触达项目 B 并并发安全派发且无重复。
        page1 = workspace_dispatch._task_page(redis)
        assert len(page1) == 200
        page2 = workspace_dispatch._task_page(redis)
        assert all(tid in page2 for tid in b_task_ids)

        def _dispatch_target(tid: int) -> list[int]:
            return [jid for jid, _, _ in workspace_dispatch._reserve_dispatch(tid, queue)]

        claimed: list[int] = []
        for tid in b_task_ids:
            with ThreadPoolExecutor(max_workers=2) as pool:
                futs = [pool.submit(_dispatch_target, tid) for _ in range(2)]
                claimed.extend(jid for f in futs for jid in f.result())
        assert len(claimed) == len(set(claimed))
        assert sorted(claimed) == sorted(b_job_ids)

    with SessionLocal() as db:
        after = workspace_dispatch.collect_workspace_scheduling_metrics(db)
        assert after["dispatched_workers"] >= 2


def test_claim_pending_jobs_skips_over_50_saturated_project_jobs(client):
    _, pid_a = setup_execution_project(client, "sat_a")
    with SessionLocal() as db:
        org_id = db.get(Project, pid_a).organization_id
        proj_b = Project(organization_id=org_id, name="不饿死项目B", key=f"SB{uuid.uuid4().hex[:6].upper()}")
        db.add(proj_b)
        db.flush()
        pid_b = proj_b.id
        db.add_all([
            ProjectExecutionQuota(project_id=pid_a, max_concurrent_jobs=1, max_daily_jobs=500),
            ProjectExecutionQuota(project_id=pid_b, max_concurrent_jobs=2, max_daily_jobs=500),
        ])
        # 项目 A 已占满配额 1，且有 60 条高优先级排队任务。
        db.add(Job(organization_id=org_id, project_id=pid_a, job_type="pipeline", status="running", phase="running"))
        db.add_all([
            Job(organization_id=org_id, project_id=pid_a, job_type="pipeline", status="queued", priority=80)
            for _ in range(60)
        ])
        b_jobs = [
            Job(organization_id=org_id, project_id=pid_b, job_type="pipeline", status="queued", priority=50)
            for _ in range(2)
        ]
        db.add_all(b_jobs)
        db.commit()
        b_ids = [j.id for j in b_jobs]

    claimed = claim_pending_jobs(worker_id="fair-worker", max_workers=5, has_handler_fn=lambda jt: jt == "pipeline")
    assert sorted(claimed) == sorted(b_ids)
    with SessionLocal() as db:
        for jid in b_ids:
            row = db.get(Job, jid)
            assert row.status == "running" and row.phase == "dispatched"
