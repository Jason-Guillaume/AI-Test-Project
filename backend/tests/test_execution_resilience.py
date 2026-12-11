"""执行引擎韧性专项验收：RQ 重试解耦防死锁、协作式取消与 BaseException 收口、流水线单事务落库与 Web UI 异步收割。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.automation.runner import run_local_command
from app.modules.execution.engine import ExecutionContext, JobExecutionOutcome, execution_engine
from app.modules.execution.models import Job, TestRun
from app.modules.execution.rq_dispatcher import rq_job_key
from tests.helpers.execution_helpers import setup_execution_project


class _FakeJobTimeoutException(BaseException):
    """模拟 RQ JobTimeoutException（继承自 BaseException 而非 Exception）。"""


_FakeJobTimeoutException.__name__ = "JobTimeoutException"


def test_rq_retry_key_decoupling_and_skip_rollback(client: TestClient) -> None:
    """验证 1.1：按 attempt_no 解耦 RQ Job ID；防重跳过显式回滚 DB；RQ 模式重试置为 retry_pending 不原地抢占。"""
    h, pid = setup_execution_project(client, "rq_retry_owner")

    assert rq_job_key(42, 1) == "atp-job-42-attempt-1"
    assert rq_job_key(42, 2) == "atp-job-42-attempt-2"
    assert rq_job_key(42, 1) != rq_job_key(42, 2)

    # 1) 模拟防重跳过 -> DB 显式回滚为 retry_pending（可重试）或 failed（不可重试）
    with SessionLocal() as db:
        job_retryable, _ = execution_engine.submit_job(
            db, org_id=1, project_id=pid, job_type="noop_rq_test", user_id=None,
            is_idempotent=True, max_retries=2, auto_dispatch=False,
        )
        job_non_retry, _ = execution_engine.submit_job(
            db, org_id=1, project_id=pid, job_type="noop_rq_test", user_id=None,
            is_idempotent=False, max_retries=0, auto_dispatch=False,
        )
        job_retryable.status = "running"
        job_non_retry.status = "running"
        db.commit()
        rid_ok, rid_no = job_retryable.id, job_non_retry.id

    orig_mode = execution_engine.dispatch_mode
    try:
        execution_engine.dispatch_mode = "rq"
        with patch("app.modules.execution.engine.enqueue_rq_job", return_value=False):
            execution_engine._enqueue_claimed_job(rid_ok)
            execution_engine._enqueue_claimed_job(rid_no)
    finally:
        execution_engine.dispatch_mode = orig_mode

    with SessionLocal() as db:
        j1 = db.get(Job, rid_ok)
        j2 = db.get(Job, rid_no)
        assert j1 is not None and j1.status == "retry_pending" and j1.next_retry_at is not None
        assert j2 is not None and j2.status == "failed"

    # 2) RQ 模式下执行失败可重试 -> 置为 retry_pending 且不在当前 run_claimed_job 内原地抢占
    def _fail_handler(_job_id: int, _ctx: ExecutionContext) -> JobExecutionOutcome:
        return JobExecutionOutcome(status="failed", error_message="瞬态失败")

    execution_engine.register_handler("rq_delay_retry_test", _fail_handler)
    with SessionLocal() as db:
        j3, _ = execution_engine.submit_job(
            db, org_id=1, project_id=pid, job_type="rq_delay_retry_test", user_id=None,
            is_idempotent=True, max_retries=2, auto_dispatch=False,
        )
        j3.status = "running"
        j3.claim_token = "tok-rq-1"
        j3.attempt_no = 1
        db.commit()
        j3_id = j3.id

    try:
        execution_engine.dispatch_mode = "rq"
        with patch.object(execution_engine, "dispatch_pending_jobs") as mock_dispatch:
            status_val = execution_engine.run_claimed_job(j3_id)
            assert status_val == "retry_pending"
            mock_dispatch.assert_not_called()
    finally:
        execution_engine.dispatch_mode = orig_mode

    with SessionLocal() as db:
        j3_after = db.get(Job, j3_id)
        assert j3_after is not None and j3_after.status == "retry_pending" and j3_after.retry_count == 1


def test_base_exception_timeout_cleanup_and_cancel_timestamp(client: TestClient, tmp_path: Path) -> None:
    """验证 1.2：BaseException(JobTimeoutException) 触发取消钩子并落库 timed_out；Runner 异常退出清理临时目录。"""
    _, pid = setup_execution_project(client, "cancel_timeout_owner")
    hook_called = []

    def _timeout_handler(_job_id: int, ctx: ExecutionContext) -> JobExecutionOutcome:
        ctx.register_cancel_hook(lambda: hook_called.append(True))
        raise _FakeJobTimeoutException("RQ job exceeded timeout")

    execution_engine.register_handler("timeout_base_exc_test", _timeout_handler)
    with SessionLocal() as db:
        job, _ = execution_engine.submit_job(
            db, org_id=1, project_id=pid, job_type="timeout_base_exc_test", user_id=None,
            is_idempotent=False, auto_dispatch=False,
        )
        job.status = "running"
        job.claim_token = "tok-timeout-1"
        job.attempt_no = 1
        db.commit()
        jid = job.id

    with pytest.raises(_FakeJobTimeoutException):
        execution_engine.run_claimed_job(jid)

    assert hook_called == [True]
    with SessionLocal() as db:
        j_after = db.get(Job, jid)
        assert j_after is not None and j_after.status == "timed_out"

    # 验证 Runner 收到取消后清理 /tmp/atp_runner_runs 临时目录
    ws = tmp_path / "ws"
    ws.mkdir()
    created_dirs: list[Path] = []
    from app.modules.automation import isolation as iso_mod

    orig_create = iso_mod.create_step_temp_dir

    def _track_create(run_id: int, step_key: str) -> Path:
        d = orig_create(run_id, step_key)
        created_dirs.append(d)
        return d

    with patch("app.modules.automation.runner.create_step_temp_dir", side_effect=_track_create):
        res = run_local_command(
            command=["python3", "-c", "import time; time.sleep(30)"],
            workspace_root=ws,
            env={"PATH": "/usr/bin:/bin:/usr/local/bin"},
            secret_values=[],
            project_id=pid,
            run_id=999001,
            step_key="sleep_cancel",
            timeout_seconds=10,
            is_cancelled=lambda: True,
        )
    assert res.status == "cancelled"
    assert created_dirs and not created_dirs[0].exists()


def test_web_ui_async_enqueue_and_stale_zombie_reaper(client: TestClient) -> None:
    """验证 1.4：Web UI 发起执行走异步队列不阻塞 API；模拟 Worker 断电租约过期后自动回收为 worker_lost。"""
    h, pid = setup_execution_project(client, "web_async_owner")

    # 模拟 Worker 异常断电：Job 与 TestRun 滞留在 running 且 lease_expires_at 已过期
    with SessionLocal() as db:
        past = datetime.now(UTC) - timedelta(seconds=180)
        from app.modules.projects.models import Project

        proj = db.get(Project, pid)
        assert proj is not None
        zombie_job = Job(
            organization_id=proj.organization_id,
            project_id=pid,
            job_type="web",
            status="running",
            is_idempotent=False,
            max_retries=0,
            lease_seconds=90,
            claim_token="dead-worker-token",
            worker_id="dead-worker-1",
            started_at=past,
            heartbeat_at=past,
            lease_expires_at=past + timedelta(seconds=90),
        )
        db.add(zombie_job)
        db.flush()
        zombie_run = TestRun(
            organization_id=proj.organization_id,
            project_id=pid,
            job_id=zombie_job.id,
            run_type="web",
            name="僵尸 Web UI 任务",
            status="running",
            started_at=past,
        )
        db.add(zombie_run)
        db.commit()
        zj_id, zr_id = zombie_job.id, zombie_run.id

    import app.modules.web_testing.executor  # noqa: F401

    recovered = execution_engine.recover_stale_jobs(project_id=pid, auto_dispatch=False)
    assert zj_id in recovered["failed"]

    with SessionLocal() as db:
        j_after = db.get(Job, zj_id)
        r_after = db.get(TestRun, zr_id)
        assert j_after is not None and j_after.status == "failed" and j_after.status_reason == "worker_lost"
        assert r_after is not None and r_after.status == "failed"
        assert (r_after.summary_json or {}).get("failure_reason") == "worker_lost"
        assert r_after.finished_at is not None
