"""持久化自动规划（Job/RQ）与孤儿评审屏障认领恢复服务。

核心保障：
- Auto 模式强规划不再使用请求进程内 daemon 线程，而是落盘为 `superagent_plan` 持久化 Job；
- 记录输入快照、plan_version、attempt_no、租约与 correlation_id，进程重启后通过调度器与 RQ 自动恢复且防重复物化；
- `review_pending` 节点具备持久化评审认领租约与孤儿巡检，避免进程崩溃后永久卡死，过期旧试次不可覆盖已接受产物。
"""
from __future__ import annotations

import logging
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from rq import Queue
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.core.deps import AuthContext, require_project_role
from app.modules.agents.event_store import emit_event
from app.modules.agents.review_recovery import dispatch_orphan_reviews, execute_durable_review_job  # noqa: F401
from app.modules.agents.workspace_models import SuperAgentPlanRevision, SuperAgentTask
from app.modules.execution.dispatch_capacity import has_concurrency_slot, lock_capacity, reserved_count
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import Job
from app.modules.execution.rq_routes import AGENT_QUEUE as RQ_QUEUE_NAME
from app.modules.execution.rq_routes import QueueState, probe_claim, redis_client
from app.modules.system.models import User

logger = logging.getLogger(__name__)
_PLAN_LOCK = 17422
PLAN_LEASE_SECONDS = 90


def _build_auth_for_user(db: Session, user_id: int) -> AuthContext | None:
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        return None
    return AuthContext(user_id=user.id, username=user.username, is_admin=user.is_admin)


def enqueue_durable_plan_job(
    db: Session,
    auth: AuthContext,
    task: SuperAgentTask,
    parent_job: Job | None,
    decision: dict[str, Any],
    reply: dict[str, Any],
) -> dict[str, Any]:
    """创建持久化 superagent_plan Job 并按运行模式交由 RQ 或受控测试执行器推进。"""
    target_ver = task.current_plan_version + 1
    idem_key = f"sa-plan:{task.id}:v{target_ver}"[:120]
    existing_job = db.scalar(select(Job).where(Job.idempotency_key == idem_key, Job.project_id == task.project_id))
    if existing_job is None:
        plan_job = Job(
            organization_id=task.organization_id,
            project_id=task.project_id,
            parent_job_id=task.parent_job_id,
            root_job_id=task.parent_job_id,
            job_type="superagent_plan",
            status="queued",
            phase="queued",
            role_name="planner",
            is_idempotent=True,
            max_retries=2,
            timeout_seconds=min(task.timeout_seconds, 300),
            idempotency_key=idem_key,
            effective_config_json={"correlation_id": task.correlation_id, "routing": decision},
            payload={
                "task_id": task.id,
                "target_plan_version": target_ver,
                "correlation_id": task.correlation_id,
                "input_snapshot": {
                    "goal": task.goal,
                    "page_context": task.page_context_json or {},
                    "routing": decision,
                },
            },
            triggered_by=auth.user_id,
        )
        db.add(plan_job)
        db.flush()
    else:
        plan_job = existing_job

    task.planning_job_id = plan_job.id
    task.planning_attempt_no = max(task.planning_attempt_no, 1)
    task.phase, task.status, task.status_reason = "planning", "running", "已提交持久化规划作业，等待 Planner 拆解"
    if parent_job is not None and getattr(parent_job, "id", None):
        parent_job.phase, parent_job.status = "planning", "running"
    emit_event(
        db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, job_id=plan_job.id,
        event_family="task.created", payload={"task_id": task.id, "planning_job_id": plan_job.id, "route": "plan"},
    )
    db.commit()

    if settings.ENVIRONMENT == "test":
        # 测试模式仍走相同的持久化 Job 认领与幂等状态机（不跳过 Job 租约和防重逻辑）
        claim = claim_plan_job(plan_job.id)
        if claim:
            auth_copy = AuthContext(user_id=auth.user_id, username=auth.username, is_admin=auth.is_admin)
            threading.Thread(
                target=execute_durable_plan_job,
                args=(plan_job.id, claim, auth_copy),
                name=f"sa-plan-job-{plan_job.id}",
                daemon=True,
            ).start()
    else:
        _try_enqueue_plan_to_rq(plan_job.id)
    return {"task": task, "plan": None, "supervisor_reply": reply, "planning_job_id": plan_job.id}


def claim_plan_job(job_id: int) -> str | None:
    """原子认领处于 queued 状态的 superagent_plan 作业并授予租约。"""
    now = datetime.now(UTC)
    with SessionLocal() as db:
        job = db.scalar(select(Job).where(Job.id == job_id).with_for_update(skip_locked=True))
        if job is None or job.job_type != "superagent_plan" or job.status != "queued":
            return None
        if not lock_capacity(db) or reserved_count(db) >= execution_engine.max_workers or not has_concurrency_slot(db, job):
            return None
        claim = f"sa-plan-{job.id}-{uuid.uuid4().hex}"
        job.worker_id = claim
        job.status, job.phase = "running", "dispatched"
        job.started_at = job.started_at or now
        job.heartbeat_at = now
        job.lease_expires_at = now + timedelta(seconds=PLAN_LEASE_SECONDS)
        db.commit()
        return claim


def _try_enqueue_plan_to_rq(job_id: int) -> bool:
    claim = claim_plan_job(job_id)
    if not claim:
        return False
    try:
        with redis_client() as redis:
            queue = Queue(RQ_QUEUE_NAME, connection=redis)
            queue.enqueue(execute_durable_plan_job, job_id, claim, job_id=claim, job_timeout=360)
        return True
    except Exception:  # noqa: BLE001
        logger.warning("规划作业 #%s 立即投递 RQ 失败，交由调度器租约恢复", job_id)
        return False


def recover_expired_plan_claims(
    db: Session,
    now: datetime,
    queue: Queue | None = None,
    *,
    pre_probed: dict[tuple[int, str], QueueState] | None = None,
) -> list[int]:
    """回收租约已过期的 superagent_plan 作业，超限则同步置失败。"""
    recovered: list[int] = []
    stmt = (
        select(Job).where(
            Job.job_type == "superagent_plan", Job.status == "running",
            Job.lease_expires_at.is_not(None), Job.lease_expires_at <= now,
        ).order_by(Job.lease_expires_at, Job.id).limit(100)
    )
    states = pre_probed
    if queue is not None and states is None:
        pairs = db.execute(stmt.with_only_columns(Job.id, Job.worker_id)).all()
        states = {(int(jid), str(claim)): probe_claim(queue.connection, str(claim)) for jid, claim in pairs}
    for job in db.scalars(stmt.with_for_update(skip_locked=True).execution_options(populate_existing=True)).all():
        if queue is not None and states is not None:
            key = (job.id, job.worker_id)
            if key not in states or states[key] in {QueueState.ACTIVE, QueueState.UNKNOWN}:
                job.lease_expires_at = now + timedelta(seconds=PLAN_LEASE_SECONDS)
                continue
        if not db.scalar(select(func.pg_try_advisory_xact_lock(_PLAN_LOCK, job.id))):
            continue
        task_id = int((job.payload or {}).get("task_id") or 0)
        task = db.get(SuperAgentTask, task_id) if task_id else None
        if job.cancel_requested or (task and task.phase == "cancelled"):
            job.status, job.phase, job.finished_at = "cancelled", "cancelled", now
            continue
        if job.retry_count < job.max_retries:
            job.retry_count += 1
            job.attempt_no = job.retry_count + 1
            job.status, job.phase, job.worker_id, job.lease_expires_at = "queued", "queued", "", None
            if task is not None:
                task.planning_attempt_no = job.attempt_no
            recovered.append(job.id)
        else:
            _fail_plan_and_task(db, job, task, "规划作业租约过期且重试耗尽", now)
    return recovered


def dispatch_durable_plan_jobs(queue: Queue | None = None) -> int:
    """扫描待执行或租约过期的规划作业并可靠投递到 RQ。"""
    now = datetime.now(UTC)
    pre_probed: dict[tuple[int, str], QueueState] | None = None
    if queue is not None:
        with SessionLocal() as read_db:
            pairs = read_db.execute(select(Job.id, Job.worker_id).where(
                Job.job_type == "superagent_plan", Job.status == "running",
                Job.lease_expires_at.is_not(None), Job.lease_expires_at <= now,
            ).order_by(Job.lease_expires_at, Job.id).limit(100)).all()
        pre_probed = {(int(jid), str(claim)): probe_claim(queue.connection, str(claim)) for jid, claim in pairs}
    with SessionLocal() as db:
        recover_expired_plan_claims(db, now, queue, pre_probed=pre_probed)
        queued_ids = list(db.scalars(
            select(Job.id).where(Job.job_type == "superagent_plan", Job.status == "queued").order_by(Job.id.asc()).limit(100)
        ).all())
        db.commit()

    enqueued = 0
    for job_id in queued_ids:
        claim = claim_plan_job(job_id)
        if not claim:
            continue
        if queue is not None:
            try:
                queue.enqueue(execute_durable_plan_job, job_id, claim, job_id=claim, job_timeout=360)
                enqueued += 1
            except Exception:  # noqa: BLE001
                logger.exception("规划作业 #%s 投递 RQ 失败，等待租约巡检重试", job_id)
        else:
            execute_durable_plan_job(job_id, claim)
            enqueued += 1
    return enqueued


def execute_durable_plan_for_task(task_id: int, auth: AuthContext) -> None:
    """按任务 ID 兼容触发持久化规划执行（用于历史测试或恢复路径）。"""
    with SessionLocal() as db:
        task = db.get(SuperAgentTask, task_id)
        if task is None or not task.planning_job_id:
            return
        job_id = task.planning_job_id
    claim = claim_plan_job(job_id)
    if claim:
        execute_durable_plan_job(job_id, claim, auth)


def _finalize_generated_plan(
    db: Session,
    *,
    job: Job,
    task: SuperAgentTask,
    actor: AuthContext,
    plan: Any,
    planning: dict[str, Any],
) -> tuple[str, bool]:
    from app.modules.agents.intent_router import _enter_pending_plan_confirmation
    from app.modules.agents.task_control_service import materialize_plan_workers
    from app.modules.agents.task_orchestrator import _create_plan_revision

    task.effective_team_snapshot_json = {**(task.effective_team_snapshot_json or {}), "planning": planning}
    routing = (job.effective_config_json or {}).get("routing") or {}
    needs_confirm = bool(
        routing.get("requires_plan_confirmation")
        or routing.get("risk") == "high"
        or any(n.requires_confirmation for n in plan.nodes)
    )
    parent_job = db.get(Job, task.parent_job_id) if task.parent_job_id else None
    snapshot = dict((job.payload or {}).get("input_snapshot") or {})
    if needs_confirm:
        rev, _ = _enter_pending_plan_confirmation(
            db,
            task=task,
            parent_job=parent_job,
            plan=plan,
            created_by_role="planner",
            reason=str(routing.get("reason") or "高风险或策略受控计划需要人工确认"),
            risk_level=str(routing.get("risk") or "high"),
        )
        rev.planning_job_id = job.id
        rev.attempt_no = job.attempt_no
        rev.input_snapshot_json = snapshot
        job.status, job.phase, job.progress, job.finished_at = "succeeded", "completed", 100, datetime.now(UTC)
        db.commit()
        return "waiting_confirmation", False

    created = _create_plan_revision(
        db,
        task=task,
        plan=plan,
        status="confirmed",
        created_by_role="planner",
        confirmed_by=None,
        planning_job_id=job.id,
        attempt_no=job.attempt_no,
        input_snapshot=snapshot,
    )
    materialize_plan_workers(db, task=task, plan_rev=created, plan=plan, user_id=actor.user_id)
    task.phase, task.status, task.status_reason = "running", "running", f"计划 v{created.version_no} 已生成并开始执行"
    if parent_job is not None:
        parent_job.phase, parent_job.status = "running", "running"
    job.status, job.phase, job.progress, job.finished_at = "succeeded", "completed", 100, datetime.now(UTC)
    emit_event(
        db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, job_id=task.parent_job_id,
        event_family="task.plan.generated", payload={"task_id": task.id, "plan_version": created.version_no, "node_count": len(plan.nodes)},
    )
    emit_event(
        db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, job_id=task.parent_job_id,
        event_family="task.started", payload={"task_id": task.id, "plan_version": created.version_no, "total_nodes": len(plan.nodes)},
    )
    db.commit()
    return "succeeded", True


def _run_plan_job_in_session(job_id: int, claim: str, auth: AuthContext | None) -> tuple[str, int | None, AuthContext | None]:
    from app.modules.agents.task_planner import generate_structured_plan

    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None or job.worker_id != claim or job.status != "running":
            return "stale_claim", None, None
        task_id = int((job.payload or {}).get("task_id") or 0)
        task = db.get(SuperAgentTask, task_id)
        if task is None or task.phase == "cancelled":
            job.status, job.phase, job.finished_at = "cancelled", "cancelled", datetime.now(UTC)
            db.commit()
            return "cancelled", None, None
        existing_rev = db.scalar(
            select(SuperAgentPlanRevision).where(
                SuperAgentPlanRevision.task_id == task.id,
                SuperAgentPlanRevision.planning_job_id == job.id,
            )
        )
        if existing_rev is not None:
            job.status, job.phase, job.progress, job.finished_at = "succeeded", "completed", 100, datetime.now(UTC)
            db.commit()
            return "already_materialized", None, None

        actor = auth or _build_auth_for_user(db, task.created_by)
        if actor is None:
            _fail_plan_and_task(db, job, task, "任务发起人账号不可用", datetime.now(UTC))
            db.commit()
            return "failed", None, None

        try:
            _, role = require_project_role(db, actor, task.project_id, min_role="tester")
            plan, planning = generate_structured_plan(db, actor, task, goal=task.goal, user_role=role)
            db.refresh(job)
            if job.worker_id != claim:
                db.rollback()
                return "stale_claim", None, None
            outcome, should_schedule = _finalize_generated_plan(
                db, job=job, task=task, actor=actor, plan=plan, planning=planning
            )
            return outcome, (task.id if should_schedule else None), actor
        except Exception as exc:  # noqa: BLE001
            logger.exception("持久化规划作业 #%s 执行失败", job_id)
            db.rollback()
            job_failed = db.get(Job, job_id)
            task_failed = db.get(SuperAgentTask, task_id)
            if job_failed is not None:
                _fail_plan_and_task(db, job_failed, task_failed, f"自动规划失败：{exc}"[:500], datetime.now(UTC))
                db.commit()
            return "failed", None, None


def execute_durable_plan_job(job_id: int, claim: str, auth: AuthContext | None = None) -> str:
    """在独立 RQ Worker 内以租约隔离和幂等防重方式执行 Planner，并按风险策略落盘确认门禁。"""
    from app.modules.agents.dag_scheduler import launch_dag_scheduler

    with engine.connect() as guard:
        if not guard.scalar(select(func.pg_try_advisory_lock(_PLAN_LOCK, job_id))):
            return "already_running"
        try:
            outcome, schedule_task_id, actor = _run_plan_job_in_session(job_id, claim, auth)
            if schedule_task_id is not None and actor is not None and settings.ENVIRONMENT == "test":
                launch_dag_scheduler(schedule_task_id, actor)
            return outcome
        finally:
            guard.execute(select(func.pg_advisory_unlock(_PLAN_LOCK, job_id)))


def _fail_plan_and_task(db: Session, plan_job: Job, task: SuperAgentTask | None, reason: str, now: datetime) -> None:
    plan_job.status, plan_job.phase, plan_job.finished_at, plan_job.error_message = "failed", "failed", now, reason
    if task is not None:
        task.phase, task.status, task.status_reason = "failed", "failed", reason
        if task.parent_job_id and (parent := db.get(Job, task.parent_job_id)):
            parent.phase, parent.status, parent.finished_at, parent.error_message = "failed", "failed", now, reason
        emit_event(
            db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, job_id=task.parent_job_id,
            event_family="task.failed", payload={"task_id": task.id, "status_reason": reason, "planning_job_id": plan_job.id},
        )
