"""持久化孤儿评审屏障认领与跨进程恢复服务。"""
from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from rq import Queue
from sqlalchemy import func, select

from app.core.database import SessionLocal, engine
from app.modules.agents.workspace_models import SuperAgentArtifact, SuperAgentWorkerRun
from app.modules.execution.rq_routes import QueueState, probe_claim

logger = logging.getLogger(__name__)
_REVIEW_LOCK = 17423
REVIEW_LEASE_SECONDS = 90


def dispatch_orphan_reviews(queue: Queue | None = None) -> int:
    """巡检未认领或评审租约过期的 review_pending Worker 并原子认领执行，锁外核对 RQ 状态防重复入队。"""
    now = datetime.now(UTC)
    base_stmt = (
        select(SuperAgentWorkerRun)
        .where(
            SuperAgentWorkerRun.phase == "review_pending",
            (SuperAgentWorkerRun.review_lease_expires_at.is_(None))
            | (SuperAgentWorkerRun.review_lease_expires_at <= now),
        )
        .order_by(SuperAgentWorkerRun.id.asc())
        .limit(100)
    )
    states: dict[tuple[int, str], QueueState] = {}
    if queue is not None:
        with SessionLocal() as read_db:
            pairs = read_db.execute(base_stmt.with_only_columns(SuperAgentWorkerRun.id, SuperAgentWorkerRun.review_claim_id)).all()
        for wid, existing_claim in pairs:
            if existing_claim:
                states[(int(wid), str(existing_claim))] = probe_claim(queue.connection, str(existing_claim))

    claimed: list[tuple[int, str, int]] = []
    with SessionLocal() as db:
        for worker in db.scalars(base_stmt.with_for_update(skip_locked=True).execution_options(populate_existing=True)).all():
            if queue is not None and worker.review_claim_id:
                key = (worker.id, worker.review_claim_id)
                if key not in states or states[key] in {QueueState.ACTIVE, QueueState.UNKNOWN}:
                    worker.review_lease_expires_at = now + timedelta(seconds=REVIEW_LEASE_SECONDS)
                    continue
            claim = f"sa-rev-{worker.id}-{uuid.uuid4().hex}"
            worker.review_claim_id = claim
            worker.review_lease_expires_at = now + timedelta(seconds=REVIEW_LEASE_SECONDS)
            worker.review_attempt_no += 1
            claimed.append((worker.id, claim, worker.attempt_no))
        db.commit()

    dispatched = 0
    for worker_id, claim, attempt_no in claimed:
        if queue is not None:
            try:
                queue.enqueue(execute_durable_review_job, worker_id, claim, attempt_no, job_id=claim, job_timeout=180)
                dispatched += 1
            except Exception:  # noqa: BLE001
                logger.exception("评审任务 worker=%s 投递 RQ 失败，等待租约过期重试", worker_id)
        else:
            execute_durable_review_job(worker_id, claim, attempt_no)
            dispatched += 1
    return dispatched


def execute_durable_review_job(worker_id: int, claim: str, expected_attempt_no: int) -> str:
    """带租约与试次护栏执行单个 review_pending 节点的复审门禁。"""
    from app.modules.agents.review_barrier import settle_worker_review

    with engine.connect() as guard:
        if not guard.scalar(select(func.pg_try_advisory_lock(_REVIEW_LOCK, worker_id))):
            return "already_running"
        try:
            with SessionLocal() as db:
                worker = db.get(SuperAgentWorkerRun, worker_id)
                if (
                    worker is None
                    or worker.phase != "review_pending"
                    or worker.review_claim_id != claim
                    or worker.attempt_no != expected_attempt_no
                ):
                    return "stale_claim"
                art = db.scalar(
                    select(SuperAgentArtifact)
                    .where(SuperAgentArtifact.worker_run_id == worker.id)
                    .order_by(SuperAgentArtifact.id.desc())
                )
                artifact_id = art.id if art is not None else 0
                outcome = settle_worker_review(
                    db, worker.task_id, worker.id, artifact_id, expected_attempt_no, review_claim_id=claim
                )
                return str(outcome.get("status") or "done")
        finally:
            guard.execute(select(func.pg_advisory_unlock(_REVIEW_LOCK, worker_id)))
