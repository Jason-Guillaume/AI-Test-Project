"""原生任务调度执行引擎并发配额、优先级、依赖级联、审批与重启恢复验收测试。"""
from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.execution.engine import ExecutionContext, JobExecutionOutcome, execution_engine
from app.modules.execution.models import Job
from tests.helpers.execution_helpers import setup_execution_project, wait_job_status


def test_execution_engine_concurrency_priority_dependency_approval_and_recovery(client: TestClient) -> None:
    """验证统一执行引擎：并发配额、优先级、依赖级联失败、幂等去重、人工审批、重启恢复与 SSE 事件流。"""
    h, pid = setup_execution_project(client, "eng_owner")

    # 设置项目级并发配额为 1，确保串行受控执行
    q_resp = client.put(
        f"/api/v1/projects/{pid}/execution-quota",
        headers=h,
        json={
            "max_concurrent_jobs": 1,
            "max_daily_jobs": 100,
            "max_timeout_seconds": 600,
            "max_memory_mb": 1024,
            "max_cpu_seconds": 300,
        },
    )
    assert q_resp.status_code == 200 and q_resp.json()["max_concurrent_jobs"] == 1

    execution_order: list[str] = []
    order_lock = threading.Lock()
    flaky_attempts: dict[str, int] = {}

    def _mock_handler(job_id: int, ctx: ExecutionContext) -> JobExecutionOutcome:
        with SessionLocal() as db:
            job = db.get(Job, job_id)
            assert job is not None
            mode = (job.payload or {}).get("mode", "ok")
            tag = (job.payload or {}).get("tag", str(job_id))
        ctx.heartbeat(progress=30)
        ctx.emit_event("custom.working", f"执行 {tag}", progress=50)
        if mode == "slow":
            time.sleep(0.35)
        elif mode == "fail":
            return JobExecutionOutcome(status="failed", error_message=f"模拟失败 {tag}")
        elif mode == "flaky_once":
            cnt = flaky_attempts.get(tag, 0) + 1
            flaky_attempts[tag] = cnt
            if cnt == 1:
                return JobExecutionOutcome(status="failed", error_message="首次瞬态失败")
        with order_lock:
            execution_order.append(tag)
        return JobExecutionOutcome(status="succeeded", result_summary={"tag": tag})

    execution_engine.register_handler("unit_test_job", _mock_handler)

    # 1. 幂等键去重验证
    r1 = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "idempotency_key": "idem-key-001", "payload": {"mode": "ok", "tag": "idem"}},
    )
    r2 = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "idempotency_key": "idem-key-001", "payload": {"mode": "ok", "tag": "idem"}},
    )
    assert r1.status_code == 201 and r2.status_code == 201
    assert r1.json()["id"] == r2.json()["id"]
    j_idem = wait_job_status(client, h, pid, r1.json()["id"])
    assert j_idem["status"] == "succeeded"

    # 2. 并发配额=1 下的优先级调度（先占槽位，再同时提交低优和高优，验证高优先于低优）
    j_block = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "priority": 50, "payload": {"mode": "slow", "tag": "blocker"}},
    ).json()
    j_low = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "priority": 10, "payload": {"mode": "ok", "tag": "low"}},
    ).json()
    j_high = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "priority": 90, "payload": {"mode": "ok", "tag": "high"}},
    ).json()
    assert wait_job_status(client, h, pid, j_block["id"])["status"] == "succeeded"
    assert wait_job_status(client, h, pid, j_high["id"])["status"] == "succeeded"
    assert wait_job_status(client, h, pid, j_low["id"])["status"] == "succeeded"
    assert execution_order.index("high") < execution_order.index("low"), f"优先级顺序异常: {execution_order}"

    # 3. 依赖失败级联终止（B 依赖 A，A 失败 -> B 自动 failed）
    j_a = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "payload": {"mode": "fail", "tag": "dep_a"}},
    ).json()
    j_b = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "depends_on_job_ids": [j_a["id"]], "payload": {"mode": "ok", "tag": "dep_b"}},
    ).json()
    assert wait_job_status(client, h, pid, j_a["id"])["status"] == "failed"
    j_b_final = wait_job_status(client, h, pid, j_b["id"])
    assert j_b_final["status"] == "failed"
    assert "前置依赖任务" in j_b_final["error_message"]

    # 4. 幂等任务安全自动重试 vs 非幂等任务禁止盲目重试
    j_flaky = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "is_idempotent": True, "max_retries": 2, "payload": {"mode": "flaky_once", "tag": "flaky"}},
    ).json()
    j_flaky_done = wait_job_status(client, h, pid, j_flaky["id"])
    assert j_flaky_done["status"] == "succeeded" and j_flaky_done["retry_count"] == 1

    j_non_idem = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "is_idempotent": False, "max_retries": 3, "payload": {"mode": "fail", "tag": "no_retry"}},
    ).json()
    assert j_non_idem["max_retries"] == 0
    j_non_idem_done = wait_job_status(client, h, pid, j_non_idem["id"])
    assert j_non_idem_done["status"] == "failed" and j_non_idem_done["retry_count"] == 0

    # 5. 人工审批后继续执行
    j_wait = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "require_approval": True, "payload": {"mode": "ok", "tag": "approved_task"}},
    ).json()
    assert j_wait["status"] == "waiting_approval"
    r_appr = client.post(
        f"/api/v1/projects/{pid}/jobs/{j_wait['id']}/approval",
        headers=h,
        json={"decision": "approve", "comment": "确认安全放行"},
    )
    assert r_appr.status_code == 200
    j_wait_done = wait_job_status(client, h, pid, j_wait["id"])
    assert j_wait_done["status"] == "succeeded" and j_wait_done["approval_status"] == "approved"

    # 6. 验证事件列表与实时 SSE 事件流
    events = client.get(f"/api/v1/projects/{pid}/jobs/{j_wait['id']}/events", headers=h).json()
    ev_types = [e["event_type"] for e in events]
    assert "job.waiting_approval" in ev_types and "job.approved" in ev_types and "job.succeeded" in ev_types
    sse_resp = client.get(f"/api/v1/projects/{pid}/jobs/{j_wait['id']}/events/stream", headers=h)
    assert sse_resp.status_code == 200 and "event: done" in sse_resp.text

    # 7. 服务重启恢复（模拟两个租约过期的 running 任务：幂等重入队成功，非幂等直接标失败）
    with SessionLocal() as db:
        past = datetime.now(UTC) - timedelta(seconds=120)
        org_id = db.get(Job, j_wait["id"]).organization_id
        stale_idem = Job(
            organization_id=org_id,
            project_id=pid,
            job_type="unit_test_job",
            status="running",
            is_idempotent=True,
            max_retries=2,
            lease_expires_at=past,
            worker_id="crashed-worker-1",
            payload={"mode": "ok", "tag": "recovered_idem"},
        )
        stale_non_idem = Job(
            organization_id=org_id,
            project_id=pid,
            job_type="unit_test_job",
            status="running",
            is_idempotent=False,
            max_retries=0,
            lease_expires_at=past,
            worker_id="crashed-worker-2",
            payload={"mode": "ok", "tag": "recovered_non_idem"},
        )
        db.add_all([stale_idem, stale_non_idem])
        db.commit()
        stale_idem_id = stale_idem.id
        stale_non_idem_id = stale_non_idem.id

    rec = client.post(f"/api/v1/projects/{pid}/jobs/recover", headers=h)
    assert rec.status_code == 200
    assert stale_idem_id in rec.json()["requeued"]
    assert stale_non_idem_id in rec.json()["failed"]
    assert wait_job_status(client, h, pid, stale_idem_id)["status"] == "succeeded"
    assert wait_job_status(client, h, pid, stale_non_idem_id)["status"] == "failed"
