"""任务心跳续期、租约过期恢复、队列抢占、所有权围栏校验与执行终态结算。"""
from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.redaction import redact_sensitive_text
from app.modules.execution.dispatch_capacity import has_concurrency_slot, lock_capacity, reserved_count
from app.modules.execution.engine_context import JobExecutionOutcome
from app.modules.execution.job_submission import record_job_event
from app.modules.execution.models import ExecutionOperationClaim, Job, TestResult, TestRun
from app.modules.execution.rq_dispatcher import (
    clear_redis_cancel_flag,
    is_rq_job_active,
    resolve_retry_delay_seconds,
    try_stop_rq_job,
)

_TERMINAL_HOOKS: dict[str, Callable[[Session, Job], None]] = {}


def register_terminal_hook(job_type: str, hook: Callable[[Session, Job], None]) -> None:
    """仅在所有权校验通过且不再重试时，同事务结算关联领域记录。"""
    _TERMINAL_HOOKS[job_type] = hook


PostRecoveryHook = Callable[[Session, int | None, datetime], Any]
_POST_RECOVERY_HOOKS: list[PostRecoveryHook] = []


def register_post_recovery_hook(hook: PostRecoveryHook) -> None:
    """注册租约恢复巡检后的领域收口钩子（避免 execution 反向依赖业务模块）。"""
    if hook not in _POST_RECOVERY_HOOKS:
        _POST_RECOVERY_HOOKS.append(hook)


def heartbeat_job_record(
    job_id: int, *, progress: int | None = None, pid: int | None = None, claim_token: str | None = None
) -> None:
    """更新运行中任务的心跳时间与租约过期时间；过期 claim_token 不允许续租。"""
    with SessionLocal() as db:
        job = db.scalar(select(Job).where(Job.id == job_id).with_for_update())
        if job is None or job.status != "running":
            return
        if claim_token and job.claim_token != claim_token:
            return
        now = datetime.now(UTC)
        job.heartbeat_at = now
        job.lease_expires_at = now + timedelta(seconds=job.lease_seconds)
        if progress is not None:
            job.progress = max(0, min(100, int(progress)))
        if pid is not None:
            job.pid = pid
        db.commit()


def _reconcile_dispatched_claims_on_recovery(session: Session, job: Job) -> bool:
    """租约恢复时扫描该任务的持久化派发记录，保护非幂等外部副作用免于盲目重放。"""
    claims = list(
        session.scalars(
            select(ExecutionOperationClaim).where(
                ExecutionOperationClaim.job_id == job.id,
                ExecutionOperationClaim.state.in_(["claimed", "dispatched"]),
            )
        ).all()
    )
    has_ambiguous = False
    for claim in claims:
        if claim.state == "dispatched" and not claim.is_idempotent:
            has_ambiguous = True
            claim.state = "ambiguous_unknown"
            claim.block_reason = "Worker 发出非幂等外部请求后失联，外部结果未知待人工对账（已阻断自动重放）"
        elif claim.state == "claimed":
            claim.state = "blocked"
            claim.block_reason = "Worker 在派发外部请求前失联，未发起外部请求"

    if job.job_type == "case_run" and isinstance(job.payload, dict) and job.payload.get("run_id"):
        _record_recovery_run_outcome(session, job, claims, has_ambiguous=has_ambiguous)
    return has_ambiguous


def _record_recovery_run_outcome(
    session: Session, job: Job, claims: list[ExecutionOperationClaim], *, has_ambiguous: bool
) -> None:
    run = session.scalar(select(TestRun).where(TestRun.id == int(job.payload["run_id"])).with_for_update())
    if run is None or run.finished_at is not None:
        return
    existing_auto = set(
        session.scalars(
            select(TestResult.case_id).where(TestResult.run_id == run.id, TestResult.is_final.is_(True))
        ).all()
    )
    targets = ((job.payload.get("execution_manifest") or {}).get("targets") or [])
    ambiguous_ops = {c.operation_key for c in claims if c.state == "ambiguous_unknown"}
    for t in targets:
        if t.get("mode") != "auto" or t.get("case_id") in existing_auto:
            continue
        op_key = f"run:{run.id}:op:{t.get('group_id') or t.get('dedupe_key') or t.get('case_id')}"
        is_amb = op_key in ambiguous_ops or (has_ambiguous and not bool(t.get("is_idempotent", False)))
        session.add(TestResult(
            run_id=run.id, project_id=run.project_id, case_id=t.get("case_id"), case_title=str(t.get("case_title") or ""),
            status="error", error_message="Worker 租约过期恢复中止",
            actual_result=(
                "Worker 派发外部请求后失联，结果未知待人工对账（未自动重放）" if is_amb else "Worker 在派发前失联，未发起外部请求"
            ),
            metrics_json={
                "mode": "auto", "case_key": t.get("case_key", ""), "case_version": t.get("case_version"),
                "outcome_certainty": "unknown" if is_amb else "not_dispatched",
                "requires_reconciliation": is_amb, "recovered_from_stale_lease": True,
            },
        ))
    session.flush()
    pending_manual = session.scalar(
        select(TestResult.id).where(
            TestResult.run_id == run.id, TestResult.status == "unexecuted", TestResult.metrics_json["mode"].astext == "manual",
        ).limit(1)
    )
    if pending_manual is None:
        from app.modules.execution.run_service import RunArtifactService

        RunArtifactService.finalize_run(
            session, run,
            summary_extra={
                **{k: v for k, v in (run.summary_json or {}).items() if k != "status"},
                "recovered_from_stale_lease": True, "requires_reconciliation": has_ambiguous,
            },
        )
        run.version = (run.version or 1) + 1


def _recover_single_stale_job(
    session: Session, job: Job, *, now: datetime, active: bool | None,
) -> str | None:
    """仅在 RQ 确认不活跃时回收，未知或仍在运行时延后核对。"""
    if active is not False:
        job.lease_expires_at = now + timedelta(seconds=30)
        return None
    if job.cancel_requested:
        job.status, job.claim_token, job.lease_expires_at, job.finished_at = "cancelled", "", None, now
        job.error_message = "Worker 失联或取消宽限期超时，任务已强制终止"
        record_job_event(session, job_id=job.id, project_id=job.project_id, event_type="job.recovered_cancelled", message=job.error_message)
        return "cancelled"

    has_ambiguous = _reconcile_dispatched_claims_on_recovery(session, job)
    if job.is_idempotent and not has_ambiguous and job.retry_count < job.max_retries:
        job.status, job.retry_count = "queued", job.retry_count + 1
        job.worker_id, job.claim_token, job.pid, job.heartbeat_at, job.lease_expires_at = "", "", None, None, None
        job.error_message = f"检测到执行租约过期，已自动恢复重入队（第 {job.retry_count} 次重试）"
        record_job_event(session, job_id=job.id, project_id=job.project_id, event_type="job.recovered_requeued",
                         message=job.error_message, data={"retry_count": job.retry_count})
        return "requeued"

    reason = (
        "检测到非幂等操作派发后 Worker 失联，外部结果未知待人工对账（已禁止盲目重试）"
        if has_ambiguous
        else ("任务非幂等，Worker 失联后禁止盲目自动重试" if not job.is_idempotent else f"Worker 失联且已达最大重试次数（{job.max_retries}）")
    )
    job.status, job.status_reason, job.claim_token, job.lease_expires_at, job.finished_at = "failed", "worker_lost", "", None, now
    job.error_message = reason
    record_job_event(session, job_id=job.id, project_id=job.project_id, event_type="job.recovered_failed",
                     message=reason, data={"requires_reconciliation": has_ambiguous, "reason": "worker_lost"})
    return "failed"


def recover_stale_job_records(
    db: Session | None = None,
    *,
    check_rq: bool = False,
    project_id: int | None = None,
    cancel_grace_seconds: int = 15,
) -> dict[str, list[int]]:
    """扫描租约过期或取消宽限期超时的 running 任务，安全恢复或兜底强杀。"""
    owns_session = db is None
    session = db or SessionLocal()
    buckets: dict[str, list[int]] = {"requeued": [], "failed": [], "cancelled": []}
    try:
        now = datetime.now(UTC)
        cancel_deadline = now - timedelta(seconds=max(5, cancel_grace_seconds))
        stmt = select(Job).where(
            Job.status == "running",
            Job.job_type.not_in(("superagent_worker", "superagent_plan", "superagent_parent")),
            or_(
                and_(Job.lease_expires_at.is_not(None), Job.lease_expires_at < now),
                and_(Job.cancel_requested.is_(True), Job.cancel_requested_at.is_not(None), Job.cancel_requested_at < cancel_deadline),
            ),
        )
        if project_id is not None:
            stmt = stmt.where(Job.project_id == project_id)
        # 先读候选并核对外部状态，再加锁复查租约和试次，避免网络超时占用行锁。
        candidates = session.execute(stmt.with_only_columns(Job.id, Job.claim_token, Job.attempt_no)
                                     .order_by(Job.updated_at, Job.id).limit(100)).all()
        states = {(jid, token, attempt): is_rq_job_active(jid, attempt) if check_rq else False
                  for jid, token, attempt in candidates}
        locked = stmt.where(Job.id.in_([row.id for row in candidates])).with_for_update(skip_locked=True)
        stop = []
        for job in session.scalars(locked.execution_options(populate_existing=True)):
            key = (job.id, job.claim_token, job.attempt_no)
            if key not in states:
                continue
            if states[key] and job.cancel_requested:
                stop.append((job.id, job.attempt_no))
            bucket = _recover_single_stale_job(session, job, now=now, active=states[key])
            if bucket is not None:
                buckets[bucket].append(job.id)
        for hook in _POST_RECOVERY_HOOKS:
            hook(session, project_id, now)
        session.commit()
        for jid, attempt in stop:
            try_stop_rq_job(jid, attempt)
        for jid in buckets["cancelled"]:
            clear_redis_cancel_flag(jid)
    finally:
        if owns_session:
            session.close()
    return buckets


def check_job_dependencies(db: Session, job: Job) -> str:
    """检查任务前置依赖状态：ready / waiting / failed。"""
    dep_ids = job.depends_on_job_ids or []
    if not dep_ids:
        return "ready"
    deps = db.scalars(select(Job).where(Job.id.in_(dep_ids))).all()
    dep_map = {d.id: d for d in deps}
    for dep_id in dep_ids:
        dep = dep_map.get(dep_id)
        if dep is None or dep.status in {"failed", "cancelled", "timed_out"}:
            return "failed"
        if dep.status != "succeeded":
            return "waiting"
    return "ready"


def _claim_single_job(db: Session, job: Job, *, worker_id: str) -> None:
    now = datetime.now(UTC)
    claim_token = uuid.uuid4().hex
    job.status = "running"
    job.phase = "dispatched"
    job.worker_id = worker_id
    job.claim_token = claim_token
    job.attempt_no = max(1, (job.retry_count or 0) + 1)
    job.next_retry_at = None
    job.started_at = now
    job.heartbeat_at = now
    job.lease_expires_at = now + timedelta(seconds=job.lease_seconds)
    record_job_event(
        db, job_id=job.id, project_id=job.project_id, event_type="job.started",
        message=f"Worker {worker_id} 开始执行任务（尝试 #{job.attempt_no}）",
        progress=job.progress, data={"worker_id": worker_id, "priority": job.priority, "attempt_no": job.attempt_no},
    )


def _fetch_pending_batch(db: Session, *, ready_cond: Any, excluded_projects: set[int], seen_ids: set[int]) -> list[Job]:
    stmt = select(Job).where(ready_cond, Job.job_type.not_in(("superagent_worker", "superagent_plan", "superagent_parent")))
    if excluded_projects:
        stmt = stmt.where(Job.project_id.not_in(excluded_projects))
    if seen_ids:
        stmt = stmt.where(Job.id.not_in(seen_ids))
    return list(db.scalars(stmt.order_by(Job.priority.desc(), Job.id.asc()).limit(50).with_for_update(skip_locked=True)).all())


def _try_claim_candidate(
    db: Session, job: Job, *, worker_id: str, has_handler_fn: Callable[[str], bool], saturated_projects: set[int],
) -> bool:
    if not has_handler_fn(job.job_type):
        return False
    dep_state = check_job_dependencies(db, job)
    if dep_state == "failed":
        job.status, job.finished_at = "failed", datetime.now(UTC)
        job.error_message = "前置依赖任务失败、取消或超时，级联终止当前任务"
        record_job_event(db, job_id=job.id, project_id=job.project_id, event_type="job.dependency_failed",
                         message=job.error_message, data={"depends_on": job.depends_on_job_ids})
        return False
    if dep_state == "waiting":
        return False
    if not has_concurrency_slot(db, job):
        if not job.concurrency_key:
            saturated_projects.add(job.project_id)
        return False
    _claim_single_job(db, job, worker_id=worker_id)
    db.flush()
    return True


def claim_pending_jobs(
    *, worker_id: str, max_workers: int, has_handler_fn: Callable[[str], bool]
) -> list[int]:
    """有界分批扫描可运行队列，跳过满配额项目与等待依赖任务，避免单批 50 条造成跨项目饿死。"""
    claimed_ids: list[int] = []
    now = datetime.now(UTC)
    with SessionLocal() as db:
        if not lock_capacity(db):
            return []
        global_running = reserved_count(db)
        ready_cond = or_(
            Job.status == "queued",
            and_(Job.status == "retry_pending", or_(Job.next_retry_at.is_(None), Job.next_retry_at <= now)),
        )
        saturated_projects: set[int] = set()
        seen_ids: set[int] = set()
        for _ in range(10):
            if global_running >= max_workers:
                break
            candidates = _fetch_pending_batch(db, ready_cond=ready_cond, excluded_projects=saturated_projects, seen_ids=seen_ids)
            if not candidates:
                break
            for job in candidates:
                seen_ids.add(job.id)
                if global_running >= max_workers:
                    break
                if _try_claim_candidate(db, job, worker_id=worker_id, has_handler_fn=has_handler_fn, saturated_projects=saturated_projects):
                    global_running += 1
                    claimed_ids.append(job.id)
        db.commit()
    return claimed_ids


def finalize_job_outcome(
    job_id: int,
    outcome: JobExecutionOutcome,
    *,
    claim_token: str | None = None,
    attempt_no: int | None = None,
) -> str:
    """持久化任务终态（强制校验 Worker 所有权围栏），或按幂等策略自动重入队。"""
    with SessionLocal() as db:
        job = db.scalar(select(Job).where(Job.id == job_id).with_for_update())
        if job is None:
            return "missing"
        if job.status != "running":
            return "stale_rejected"
        if claim_token and job.claim_token != claim_token:
            return "stale_rejected"
        if attempt_no is not None and job.attempt_no != attempt_no:
            return "stale_rejected"

        now = datetime.now(UTC)
        safe_err = redact_sensitive_text(outcome.error_message or "")
        status_val = "cancelled" if (job.cancel_requested and outcome.status != "succeeded") else outcome.status

        if (
            status_val in {"failed", "timed_out"}
            and job.is_idempotent
            and not job.cancel_requested
            and job.retry_count < job.max_retries
        ):
            retry_delay = resolve_retry_delay_seconds()
            job.retry_count += 1
            job.status = "retry_pending"
            job.next_retry_at = now + timedelta(seconds=retry_delay)
            job.worker_id = ""
            job.claim_token = ""
            job.pid = None
            job.heartbeat_at = None
            job.lease_expires_at = None
            job.error_message = f"第 {job.retry_count} 次自动重试（上次原因：{safe_err}）"
            record_job_event(
                db, job_id=job.id, project_id=job.project_id,
                event_type="job.retrying", message=job.error_message,
                progress=0, data={"retry_count": job.retry_count, "last_status": status_val, "next_retry_at": job.next_retry_at.isoformat()},
            )
            db.commit()
            return "retry_pending"

        clear_redis_cancel_flag(job.id)
        job.status = status_val
        job.claim_token = ""
        job.next_retry_at = None
        job.error_message = safe_err
        if outcome.result_summary is not None:
            job.result_summary = outcome.result_summary
        job.progress = 100 if status_val == "succeeded" else job.progress
        job.finished_at = now
        job.lease_expires_at = None
        record_job_event(
            db, job_id=job.id, project_id=job.project_id,
            event_type=f"job.{status_val}",
            message=safe_err or f"任务执行结束：{status_val}",
            progress=job.progress, data={"status": status_val, "result_summary": job.result_summary},
        )
        if hook := _TERMINAL_HOOKS.get(job.job_type):
            hook(db, job)
        db.commit()
        return status_val
