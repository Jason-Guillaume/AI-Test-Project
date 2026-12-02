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
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.automation.models import Pipeline, PipelineRun, PipelineScheduleEvent
from app.modules.automation.scheduler import resolve_timezone
from app.modules.automation.schemas import PipelineTriggerRequest
from app.modules.execution.models import Job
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
        if job is None or job.status in TERMINAL_JOB_STATUSES:
            run.status = job.status if job is not None else "failed"
            run.error_message = run.error_message or (job.error_message if job and job.error_message else "Worker 重启中断，状态已自动同步")
            run.finished_at = run.finished_at or datetime.now(UTC)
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
