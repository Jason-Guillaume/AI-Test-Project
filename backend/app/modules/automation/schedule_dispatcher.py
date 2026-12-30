"""流水线定时触发原子派发服务（CI-2）。

核心保障：
1. 持久化 Occurrence Identity：`sched:p{project_id}:pl{pipeline_id}:rev{rev}:at{utc_iso}`，跨主节点故障切换原子去重；
2. 默认重叠策略 skip：存在 queued/running/waiting_approval 活跃任务时记录 skipped_overlap 与原因；
3. 严格项目级服务身份鉴权：校验指定服务用户（或创建人）仍为有效活跃成员且具备 tester+ 权限，绝不隐式提权为管理员。
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime

from croniter import croniter
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.automation.models import Pipeline, PipelineRun, PipelineScheduleEvent, PipelineStepRun
from app.modules.automation.scheduler import resolve_timezone
from app.modules.automation.schemas import PipelineTriggerRequest
from app.modules.execution.job_recovery import register_post_recovery_hook, register_terminal_hook
from app.modules.execution.models import Job, TestRun
from app.modules.execution.run_service import RunArtifactService
from app.modules.system.models import User

logger = logging.getLogger(__name__)

ACTIVE_RUN_STATUSES = ("queued", "running", "waiting_approval")
TERMINAL_JOB_STATUSES = ("succeeded", "failed", "cancelled", "timed_out")


def build_occurrence_key(project_id: int, pipeline_id: int, schedule_revision: int, scheduled_for_utc: datetime) -> str:
    """构造全局唯一的定时触发发生键（UTC 精确到分钟）。"""
    utc_dt = scheduled_for_utc.astimezone(UTC).replace(second=0, microsecond=0)
    return f"sched:p{project_id}:pl{pipeline_id}:rev{schedule_revision}:at{utc_dt.strftime('%Y%m%dT%H%M%SZ')}"


def resolve_scheduled_instant(pipe: Pipeline, now_utc: datetime | None = None) -> datetime:
    """将当前触发时刻对齐到最近的计划 Cron 触发 UTC 时刻，防止毫秒级抖动产生重复 occurrence key。"""
    anchor = (now_utc or datetime.now(UTC)).astimezone(UTC)
    if not pipe.schedule_cron or not pipe.schedule_cron.strip():
        return anchor.replace(second=0, microsecond=0)
    tz = resolve_timezone(pipe.schedule_timezone or "UTC")
    # croniter get_prev 从 anchor+1s 回推最近一次 <= anchor 的计划点
    local_anchor = anchor.astimezone(tz)
    prev_dt = croniter(pipe.schedule_cron.strip(), local_anchor.replace(second=59, microsecond=0)).get_prev(datetime)
    if prev_dt.tzinfo is None:
        prev_dt = prev_dt.replace(tzinfo=tz)
    return prev_dt.astimezone(UTC).replace(second=0, microsecond=0)


def _record_schedule_event(
    db: Session,
    *,
    pipe: Pipeline,
    occurrence_key: str,
    scheduled_for: datetime,
    outcome: str,
    reason: str = "",
    pipeline_run_id: int | None = None,
) -> PipelineScheduleEvent:
    existing = db.scalar(
        select(PipelineScheduleEvent).where(PipelineScheduleEvent.occurrence_key == occurrence_key)
    )
    if existing is not None:
        return existing
    evt = PipelineScheduleEvent(
        project_id=pipe.project_id,
        pipeline_id=pipe.id,
        occurrence_key=occurrence_key,
        scheduled_for=scheduled_for,
        outcome=outcome,
        reason=reason[:1000],
        pipeline_run_id=pipeline_run_id,
    )
    db.add(evt)
    if outcome.startswith("skipped_") or outcome == "missed":
        pipe.schedule_last_skip_reason = reason[:1000]
    elif outcome == "triggered":
        pipe.schedule_last_triggered_at = datetime.now(UTC)
        pipe.schedule_last_skip_reason = ""
    try:
        db.commit()
        db.refresh(evt)
        return evt
    except IntegrityError:
        db.rollback()
        existing = db.scalar(
            select(PipelineScheduleEvent).where(PipelineScheduleEvent.occurrence_key == occurrence_key)
        )
        assert existing is not None
        return existing


def _resolve_service_auth(db: Session, pipe: Pipeline) -> tuple[AuthContext | None, str]:
    actor_id = pipe.schedule_service_user_id or pipe.created_by
    if not actor_id:
        return None, "流水线未指定定时调度服务账号（schedule_service_user_id / created_by）"
    user = db.get(User, actor_id)
    if user is None or not user.is_active:
        return None, f"定时调度服务账号 #{actor_id} 不存在或已停用"
    auth = AuthContext(user_id=user.id, username=user.username, is_admin=bool(user.is_admin))
    try:
        require_project_role(db, auth, pipe.project_id, min_role="tester")
    except AppError as exc:
        return None, f"定时调度服务账号 {user.username} 权限校验未通过：{exc.message}"
    return auth, ""


def _calc_duration_ms(started_at: datetime | None, finished_at: datetime) -> int | None:
    if started_at is None:
        return None
    start_utc = started_at if started_at.tzinfo is not None else started_at.replace(tzinfo=UTC)
    end_utc = finished_at if finished_at.tzinfo is not None else finished_at.replace(tzinfo=UTC)
    return max(1, int((end_utc - start_utc).total_seconds() * 1000))


def resolve_test_run_override_status(terminal_status: str) -> str | None:
    """统一将流水线/Job 终态映射为 TestRun.finalize_run 的 override_status。"""
    if terminal_status == "succeeded":
        return None
    if terminal_status in {"incomplete", "cancelled"}:
        return terminal_status
    return "failed"


def _reconcile_pipeline_step_runs(
    db: Session, *, pipeline_run_id: int, terminal_status: str, reason: str, finished_at: datetime
) -> bool:
    steps = db.scalars(select(PipelineStepRun).where(PipelineStepRun.pipeline_run_id == pipeline_run_id).with_for_update()).all()
    has_incomplete = False
    for step in steps:
        if step.status == "running":
            step.status = "incomplete" if terminal_status == "succeeded" else terminal_status
            if step.status == "incomplete":
                has_incomplete = True
            if step.attempts and step.attempts[-1]["status"] == "running":
                step.attempts = [*step.attempts[:-1], {
                    **step.attempts[-1], "status": "interrupted", "finished_at": finished_at.isoformat(),
                    "error_message": reason or "缺少执行结束记录",
                }]
            step.error_message = step.error_message or reason
            step.finished_at = step.finished_at or finished_at
            if not step.duration_ms:
                step_ms = _calc_duration_ms(step.started_at, step.finished_at)
                if step_ms is not None:
                    step.duration_ms = step_ms
        elif step.status == "queued":
            step.status = "skipped"
            step.error_message = step.error_message or "关联任务已结束，未执行步骤已跳过"
            step.finished_at = step.finished_at or finished_at
    return has_incomplete


def reconcile_pipeline_run_with_terminal_job(
    db: Session,
    run: PipelineRun,
    job: Job | None,
    *,
    now: datetime | None = None,
) -> bool:
    """当底层 Job 已终态或缺失时，同步收口 PipelineRun、PipelineStepRun 与关联 TestRun。"""
    if job is not None and (job.project_id != run.project_id or job.id != run.job_id):
        return False
    db.refresh(run, with_for_update=True)
    if run.status not in ACTIVE_RUN_STATUSES:
        return False
    if job is not None and job.status not in TERMINAL_JOB_STATUSES:
        return False

    terminal_status = job.status if job is not None else "incomplete"
    finished_at = (job.finished_at if job is not None and job.finished_at is not None else None) or now or datetime.now(UTC)
    reason = run.error_message or (job.error_message if job else "找不到关联执行任务")
    if not reason and terminal_status != "succeeded":
        reason = {"cancelled": "执行已取消", "timed_out": "执行超时"}.get(terminal_status, "执行失败")

    run.status = terminal_status
    run.error_message = reason
    run.finished_at = run.finished_at or finished_at
    if not run.duration_ms:
        calc_ms = _calc_duration_ms(run.started_at, run.finished_at)
        if calc_ms is not None:
            run.duration_ms = calc_ms

    has_incomplete_step = _reconcile_pipeline_step_runs(
        db, pipeline_run_id=run.id, terminal_status=terminal_status, reason=reason, finished_at=finished_at
    )

    test_run_incomplete = False
    if run.test_run_id:
        test_run = db.get(TestRun, run.test_run_id, with_for_update=True)
        if (test_run is not None and test_run.project_id == run.project_id
                and test_run.finished_at is None and test_run.status in ACTIVE_RUN_STATUSES):
            override = resolve_test_run_override_status(terminal_status)
            test_run.finished_at = finished_at
            duration = test_run.duration_ms or _calc_duration_ms(test_run.started_at, finished_at)
            existing = dict(test_run.summary_json or {})
            RunArtifactService.finalize_run(
                db, test_run, override_status=override, override_duration_ms=duration, preserve_finished_at=True,
            )
            summary = {**existing, **test_run.summary_json, "reconciled_from_job": True}
            if reason or test_run.status == "incomplete":
                summary["error_message"] = existing.get("error_message") or reason or "缺少测试结算证据，需核对报告"
            test_run.summary_json = summary
            test_run.version = (test_run.version or 1) + 1
            test_run_incomplete = test_run.status == "incomplete"

    if terminal_status == "succeeded" and (has_incomplete_step or test_run_incomplete):
        run.status = "incomplete"
        run.error_message = run.error_message or "关联任务已结束，但缺少完整步骤或测试结算证据"
    return True


def reconcile_orphan_pipeline_runs(
    db: Session,
    project_id: int | None = None,
    now: datetime | None = None,
) -> int:
    """扫描并收口底层 Job 已终态但自身仍停留在活跃态的孤儿 PipelineRun。"""
    stmt = (
        select(PipelineRun, Job).outerjoin(Job, Job.id == PipelineRun.job_id)
        .where(PipelineRun.status.in_(ACTIVE_RUN_STATUSES),
               or_(Job.id.is_(None), Job.status.in_(TERMINAL_JOB_STATUSES)))
        .order_by(PipelineRun.id).limit(100).with_for_update(of=PipelineRun, skip_locked=True)
    )
    if project_id is not None:
        stmt = stmt.where(PipelineRun.project_id == project_id)
    count = 0
    for run, job in db.execute(stmt):
        if reconcile_pipeline_run_with_terminal_job(db, run, job, now=now):
            count += 1
    return count


def _settle_pipeline_job(db: Session, job: Job) -> None:
    run = db.scalar(select(PipelineRun).where(
        PipelineRun.job_id == job.id, PipelineRun.project_id == job.project_id,
        PipelineRun.status.in_(ACTIVE_RUN_STATUSES),
    ))
    if run is not None:
        reconcile_pipeline_run_with_terminal_job(db, run, job)


register_terminal_hook("pipeline", _settle_pipeline_job)
register_post_recovery_hook(reconcile_orphan_pipeline_runs)


def _find_truly_active_run(db: Session, pipeline_id: int) -> PipelineRun | None:
    """查找仍处于活跃态的运行记录；若底层 Job 已终态（如 Worker 重启中断），自动同步收口防永久阻塞。"""
    candidates = db.scalars(
        select(PipelineRun)
        .where(PipelineRun.pipeline_id == pipeline_id, PipelineRun.status.in_(ACTIVE_RUN_STATUSES))
        .order_by(PipelineRun.id.desc())
    ).all()
    reconciled = False
    active: PipelineRun | None = None
    for run in candidates:
        job = db.get(Job, run.job_id)
        if reconcile_pipeline_run_with_terminal_job(db, run, job):
            reconciled = True
            continue
        if active is None:
            active = run
    if reconciled:
        db.commit()
    return active


def _check_schedule_preconditions(
    db: Session, pipe: Pipeline, occ_key: str, scheduled_for: datetime
) -> tuple[AuthContext | None, PipelineScheduleEvent | None]:
    if pipe.status != "published" or not pipe.published_version:
        return None, _record_schedule_event(
            db, pipe=pipe, occurrence_key=occ_key, scheduled_for=scheduled_for,
            outcome="skipped_unpublished", reason="流水线未处于已发布状态，跳过定时触发",
        )
    auth, auth_err = _resolve_service_auth(db, pipe)
    if auth is None:
        return None, _record_schedule_event(
            db, pipe=pipe, occurrence_key=occ_key, scheduled_for=scheduled_for,
            outcome="skipped_unauthorized", reason=auth_err,
        )
    if (pipe.schedule_overlap_policy or "skip").strip().lower() != "queue":
        active_run = _find_truly_active_run(db, pipe.id)
        if active_run is not None:
            return None, _record_schedule_event(
                db, pipe=pipe, occurrence_key=occ_key, scheduled_for=scheduled_for,
                outcome="skipped_overlap",
                reason=f"已有活跃执行 Run #{active_run.id}（状态={active_run.status}），按 skip 策略跳过本次定时触发",
            )
    return auth, None


def dispatch_scheduled_occurrence(
    db: Session,
    pipeline_id: int,
    *,
    scheduled_for_utc: datetime | None = None,
) -> PipelineScheduleEvent | None:
    """原子执行单次定时触发：校验发布态、服务身份、防重叠策略与去重键。"""
    from app.modules.automation.pipeline_run_service import PipelineRunService

    pipe = db.get(Pipeline, pipeline_id)
    if pipe is None or not pipe.schedule_enabled:
        return None

    scheduled_for = (scheduled_for_utc or resolve_scheduled_instant(pipe)).astimezone(UTC)
    occ_key = build_occurrence_key(pipe.project_id, pipe.id, pipe.schedule_revision, scheduled_for)
    existing_evt = db.scalar(select(PipelineScheduleEvent).where(PipelineScheduleEvent.occurrence_key == occ_key))
    if existing_evt is not None:
        return existing_evt

    auth, skip_evt = _check_schedule_preconditions(db, pipe, occ_key, scheduled_for)
    if skip_evt is not None or auth is None:
        return skip_evt

    req = PipelineTriggerRequest(
        branch=pipe.schedule_branch or "",
        environment_id=pipe.schedule_environment_id,
        params=dict(pipe.default_params or {}),
        trigger_source="schedule",
        idempotency_key=occ_key,
        schedule_occurrence_key=occ_key,
        scheduled_for=scheduled_for,
        use_draft=False,
    )
    try:
        run_out = PipelineRunService.trigger_pipeline_run(db, auth, pipe.project_id, pipe.id, req)
        return _record_schedule_event(
            db, pipe=pipe, occurrence_key=occ_key, scheduled_for=scheduled_for,
            outcome="triggered", reason=f"已触发运行 Run #{run_out.id}", pipeline_run_id=run_out.id,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("定时触发流水线 #%s 失败：%s", pipe.id, exc)
        db.rollback()
        pipe = db.get(Pipeline, pipeline_id)
        if pipe is None:
            return None
        return _record_schedule_event(
            db, pipe=pipe, occurrence_key=occ_key, scheduled_for=scheduled_for,
            outcome="failed", reason=f"定时触发失败：{exc}",
        )
