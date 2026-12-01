"""平台原生统一任务调度引擎（PostgreSQL 唯一权威状态机 + RQ / 本地后台 Worker 调度）。

职责边界：
1. 任务提交、幂等去重、非幂等禁止重试、项目级配额校验；
2. 优先级排序、项目并发限制、互斥 concurrency_key、前置依赖校验与级联失败；
3. 心跳与租约续期、真实任务取消（含进程树终止回调）、超时处理；
4. 服务重启或 Worker 失联后的租约恢复；
5. 统一事件流记录（job_events）与后台异步分发（绝不阻塞 FastAPI 请求线程）。
"""
from __future__ import annotations

import logging
import os
import socket
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.errors import AppError
from app.modules.execution.models import (
    TERMINAL_JOB_STATUSES,
    Job,
    JobEvent,
    ProjectExecutionQuota,
)

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class JobExecutionOutcome:
    """任务执行器返回的标准结果协议。"""

    status: str  # succeeded / failed / cancelled / timed_out
    error_message: str = ""
    result_summary: dict[str, Any] | None = None


JobHandler = Callable[[int, "ExecutionContext"], JobExecutionOutcome]


class ExecutionContext:
    """注入给具体任务执行器的受控上下文（心跳、进度、事件、取消感知与进程终止钩子）。"""

    def __init__(self, engine: "ExecutionEngine", job_id: int, project_id: int, timeout_seconds: int, lease_seconds: int) -> None:
        self._engine = engine
        self.job_id = job_id
        self.project_id = project_id
        self.timeout_seconds = timeout_seconds
        self.lease_seconds = lease_seconds
        self._cancel_event = threading.Event()

    def is_cancel_requested(self) -> bool:
        if self._cancel_event.is_set():
            return True
        with SessionLocal() as db:
            job = db.get(Job, self.job_id)
            if job is None or job.cancel_requested or job.status == "cancelled":
                self._cancel_event.set()
                return True
        return False

    def mark_cancelled_locally(self) -> None:
        self._cancel_event.set()

    def heartbeat(self, *, progress: int | None = None, pid: int | None = None) -> None:
        self._engine.heartbeat_job(self.job_id, progress=progress, pid=pid)

    def emit_event(
        self,
        event_type: str,
        message: str = "",
        *,
        progress: int | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        with SessionLocal() as db:
            self._engine.record_event(
                db,
                job_id=self.job_id,
                project_id=self.project_id,
                event_type=event_type,
                message=message,
                progress=progress,
                data=data,
            )
            if progress is not None:
                job = db.get(Job, self.job_id)
                if job is not None:
                    job.progress = max(0, min(100, int(progress)))
            db.commit()

    def register_cancel_hook(self, hook: Callable[[], None]) -> None:
        self._engine.register_cancel_hook(self.job_id, hook)

    def unregister_cancel_hook(self) -> None:
        self._engine.unregister_cancel_hook(self.job_id)


def execute_job_by_id(job_id: int) -> str:
    """供 RQ Worker 或本地工作线程调用的顶层可导入任务入口。"""
    return execution_engine.run_claimed_job(job_id)


class ExecutionEngine:
    """全平台唯一任务调度与执行协调引擎。"""

    def __init__(self, max_workers: int | None = None) -> None:
        self.worker_id = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.max_workers = max_workers or int(os.getenv("EXECUTION_MAX_WORKERS", "8"))
        self.dispatch_mode = os.getenv("EXECUTION_DISPATCH_MODE", "local_worker")  # local_worker | rq
        self._handlers: dict[str, JobHandler] = {}
        self._cancel_hooks: dict[int, Callable[[], None]] = {}
        self._active_contexts: dict[int, ExecutionContext] = {}
        self._lock = threading.RLock()
        self._pool = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="atp-exec")

    # ─── Handler & 取消钩子注册 ───────────────────────────────────────────────

    def register_handler(self, job_type: str, handler: JobHandler) -> None:
        """按 job_type 注册异步任务执行器（如 pipeline / api / web / security）。"""
        with self._lock:
            self._handlers[job_type] = handler

    def has_handler(self, job_type: str) -> bool:
        with self._lock:
            return job_type in self._handlers

    def register_cancel_hook(self, job_id: int, hook: Callable[[], None]) -> None:
        with self._lock:
            self._cancel_hooks[job_id] = hook

    def unregister_cancel_hook(self, job_id: int) -> None:
        with self._lock:
            self._cancel_hooks.pop(job_id, None)

    # ─── 配额与事件工具 ──────────────────────────────────────────────────────

    @staticmethod
    def get_or_default_quota(db: Session, project_id: int) -> ProjectExecutionQuota:
        quota = db.scalar(select(ProjectExecutionQuota).where(ProjectExecutionQuota.project_id == project_id))
        if quota is not None:
            return quota
        return ProjectExecutionQuota(
            project_id=project_id,
            max_concurrent_jobs=4,
            max_daily_jobs=500,
            max_timeout_seconds=3600,
            max_memory_mb=2048,
            max_cpu_seconds=1800,
        )

    @staticmethod
    def record_event(
        db: Session,
        *,
        job_id: int,
        project_id: int,
        event_type: str,
        message: str = "",
        progress: int | None = None,
        data: dict[str, Any] | None = None,
    ) -> JobEvent:
        ev = JobEvent(
            job_id=job_id,
            project_id=project_id,
            event_type=event_type,
            message=message,
            progress=progress,
            data_json=data or {},
        )
        db.add(ev)
        db.flush()
        return ev

    # ─── 任务提交、审批与取消 ────────────────────────────────────────────────

    def submit_job(
        self,
        db: Session,
        *,
        org_id: int,
        project_id: int,
        job_type: str,
        user_id: int | None,
        payload: dict[str, Any] | None = None,
        priority: int = 50,
        concurrency_key: str = "",
        depends_on_job_ids: list[int] | None = None,
        idempotency_key: str | None = None,
        is_idempotent: bool = True,
        max_retries: int = 0,
        timeout_seconds: int = 300,
        lease_seconds: int = 60,
        require_approval: bool = False,
        auto_dispatch: bool = True,
    ) -> tuple[Job, bool]:
        """提交任务入队；返回 (job, deduplicated)。"""
        if idempotency_key:
            existing = db.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
            if existing is not None:
                return existing, True

        quota = self.get_or_default_quota(db, project_id)
        today_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        today_count = (
            db.scalar(
                select(func.count())
                .select_from(Job)
                .where(Job.project_id == project_id, Job.created_at >= today_start)
            )
            or 0
        )
        if today_count >= quota.max_daily_jobs:
            raise AppError(429, "PROJECT_QUOTA_EXCEEDED", f"项目今日任务数已达上限（{quota.max_daily_jobs}）")

        dep_ids = [int(i) for i in (depends_on_job_ids or [])]
        if dep_ids:
            found_ids = set(
                db.scalars(select(Job.id).where(Job.id.in_(dep_ids), Job.project_id == project_id)).all()
            )
            missing = [d for d in dep_ids if d not in found_ids]
            if missing:
                raise AppError(400, "INVALID_JOB_DEPENDENCY", f"前置依赖任务不存在：{missing}")

        # 非幂等任务禁止自动重试，防止产生不可逆副作用
        safe_retries = max(0, max_retries) if is_idempotent else 0
        clamped_timeout = max(1, min(timeout_seconds, quota.max_timeout_seconds))
        initial_status = "waiting_approval" if require_approval else "queued"

        job = Job(
            organization_id=org_id,
            project_id=project_id,
            job_type=job_type,
            status=initial_status,
            priority=max(1, min(100, priority)),
            concurrency_key=concurrency_key.strip(),
            depends_on_job_ids=dep_ids,
            idempotency_key=idempotency_key,
            is_idempotent=is_idempotent,
            max_retries=safe_retries,
            timeout_seconds=clamped_timeout,
            lease_seconds=max(5, lease_seconds),
            require_approval=require_approval,
            approval_status="pending" if require_approval else "none",
            payload=payload or {},
            progress=0,
            triggered_by=user_id,
        )
        db.add(job)
        db.flush()
        self.record_event(
            db,
            job_id=job.id,
            project_id=project_id,
            event_type="job.waiting_approval" if require_approval else "job.queued",
            message="任务已提交，等待人工审批" if require_approval else "任务已入队等待调度",
            progress=0,
            data={"priority": job.priority, "depends_on": dep_ids, "is_idempotent": is_idempotent},
        )
        db.commit()
        db.refresh(job)

        if auto_dispatch and initial_status == "queued":
            self.dispatch_pending_jobs()
        return job, False

    def decide_approval(
        self,
        db: Session,
        *,
        project_id: int,
        job_id: int,
        approver_id: int,
        decision: str,
        comment: str = "",
        auto_dispatch: bool = True,
    ) -> Job:
        """审批 waiting_approval 状态的任务；通过后进入 queued 并立即触发调度。"""
        job = db.scalar(select(Job).where(Job.id == job_id, Job.project_id == project_id))
        if job is None:
            raise AppError(404, "JOB_NOT_FOUND", "任务不存在")
        if job.status != "waiting_approval":
            raise AppError(400, "JOB_NOT_WAITING_APPROVAL", f"当前任务状态为 {job.status}，无法审批")

        now = datetime.now(UTC)
        job.approved_by = approver_id
        job.approved_at = now
        job.approval_comment = comment

        if decision == "approve":
            job.approval_status = "approved"
            job.status = "queued"
            self.record_event(
                db,
                job_id=job.id,
                project_id=project_id,
                event_type="job.approved",
                message=f"人工审批通过：{comment or '允许执行'}",
                progress=0,
                data={"approver_id": approver_id},
            )
            db.commit()
            db.refresh(job)
            if auto_dispatch:
                self.dispatch_pending_jobs()
            return job

        job.approval_status = "rejected"
        job.status = "cancelled"
        job.finished_at = now
        job.error_message = f"人工审批拒绝：{comment}" if comment else "人工审批拒绝"
        self.record_event(
            db,
            job_id=job.id,
            project_id=project_id,
            event_type="job.rejected",
            message=job.error_message,
            progress=100,
            data={"approver_id": approver_id},
        )
        db.commit()
        db.refresh(job)
        return job

    def request_cancel_job(self, db: Session, *, project_id: int, job_id: int, reason: str = "用户主动取消") -> Job:
        """真实取消任务：排队/审批态直接终止；运行态触发进程树终止回调。"""
        job = db.scalar(select(Job).where(Job.id == job_id, Job.project_id == project_id))
        if job is None:
            raise AppError(404, "JOB_NOT_FOUND", "任务不存在")
        if job.status in TERMINAL_JOB_STATUSES:
            raise AppError(400, "JOB_ALREADY_FINISHED", "已结束的任务无法取消")

        now = datetime.now(UTC)
        job.cancel_requested = True
        if job.status in {"queued", "waiting_approval"}:
            job.status = "cancelled"
            job.finished_at = now
            job.error_message = reason
            self.record_event(
                db,
                job_id=job.id,
                project_id=project_id,
                event_type="job.cancelled",
                message=reason,
                progress=job.progress,
            )
            db.commit()
            db.refresh(job)
            # 级联检查依赖此任务的下游任务
            self.dispatch_pending_jobs()
            return job

        # running 状态：先标记 cancel_requested，再立即触发活跃进程树终止钩子
        self.record_event(
            db,
            job_id=job.id,
            project_id=project_id,
            event_type="job.cancel_requested",
            message=f"已发出真实取消指令：{reason}",
            progress=job.progress,
        )
        db.commit()

        with self._lock:
            ctx = self._active_contexts.get(job.id)
            if ctx is not None:
                ctx.mark_cancelled_locally()
            hook = self._cancel_hooks.get(job.id)
        if hook is not None:
            try:
                hook()
            except Exception as exc:  # noqa: BLE001
                logger.warning("执行任务 #%s 取消钩子异常: %s", job.id, exc)
        elif self.dispatch_mode == "rq":
            self._try_stop_rq_job(job.id)
        else:
            # 无活跃本地钩子（例如非后台任务或历史遗留 running 任务）直接落终态
            job.status = "cancelled"
            job.finished_at = now
            job.error_message = reason
            self.record_event(
                db,
                job_id=job.id,
                project_id=project_id,
                event_type="job.cancelled",
                message=reason,
                progress=job.progress,
            )
            db.commit()

        db.refresh(job)
        return job

    # ─── 调度、依赖检查、租约心跳与崩溃恢复 ──────────────────────────────────

    def heartbeat_job(self, job_id: int, *, progress: int | None = None, pid: int | None = None) -> None:
        with SessionLocal() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return
            now = datetime.now(UTC)
            job.heartbeat_at = now
            job.lease_expires_at = now + timedelta(seconds=job.lease_seconds)
            if progress is not None:
                job.progress = max(0, min(100, int(progress)))
            if pid is not None:
                job.pid = pid
            db.commit()

    def recover_stale_jobs(self, db: Session | None = None, *, auto_dispatch: bool = True) -> dict[str, list[int]]:
        """服务重启或定期巡检恢复：扫描租约过期的 running 任务，按幂等策略安全恢复或标失败。"""
        owns_session = db is None
        session = db or SessionLocal()
        requeued: list[int] = []
        failed: list[int] = []
        cancelled: list[int] = []
        try:
            now = datetime.now(UTC)
            stale_jobs = session.scalars(
                select(Job)
                .where(
                    Job.status == "running",
                    Job.lease_expires_at.is_not(None),
                    Job.lease_expires_at < now,
                )
                .with_for_update(skip_locked=True)
            ).all()

            for job in stale_jobs:
                if job.cancel_requested:
                    job.status = "cancelled"
                    job.finished_at = now
                    job.error_message = "Worker 失联且任务已被请求取消"
                    self.record_event(
                        session,
                        job_id=job.id,
                        project_id=job.project_id,
                        event_type="job.recovered_cancelled",
                        message=job.error_message,
                    )
                    cancelled.append(job.id)
                elif job.is_idempotent and job.retry_count < job.max_retries:
                    job.status = "queued"
                    job.retry_count += 1
                    job.worker_id = ""
                    job.pid = None
                    job.heartbeat_at = None
                    job.lease_expires_at = None
                    job.error_message = f"检测到执行租约过期，已自动恢复重入队（第 {job.retry_count} 次重试）"
                    self.record_event(
                        session,
                        job_id=job.id,
                        project_id=job.project_id,
                        event_type="job.recovered_requeued",
                        message=job.error_message,
                        data={"retry_count": job.retry_count},
                    )
                    requeued.append(job.id)
                else:
                    reason = (
                        "任务非幂等，Worker 失联后禁止盲目自动重试"
                        if not job.is_idempotent
                        else f"Worker 失联且已达最大重试次数（{job.max_retries}）"
                    )
                    job.status = "failed"
                    job.finished_at = now
                    job.error_message = reason
                    self.record_event(
                        session,
                        job_id=job.id,
                        project_id=job.project_id,
                        event_type="job.recovered_failed",
                        message=reason,
                    )
                    failed.append(job.id)

            session.commit()
        finally:
            if owns_session:
                session.close()

        if auto_dispatch and (requeued or failed or cancelled):
            self.dispatch_pending_jobs()
        return {"requeued": requeued, "failed": failed, "cancelled": cancelled}

    def dispatch_pending_jobs(self) -> list[int]:
        """扫描可运行队列：处理依赖失败级联、校验并发配额、抢占并异步分发至 Worker。"""
        claimed_ids: list[int] = []
        with SessionLocal() as db:
            # 1. 全局运行数统计
            global_running = (
                db.scalar(select(func.count()).select_from(Job).where(Job.status == "running")) or 0
            )
            candidates = db.scalars(
                select(Job)
                .where(Job.status == "queued")
                .order_by(Job.priority.desc(), Job.id.asc())
                .limit(50)
                .with_for_update(skip_locked=True)
            ).all()

            for job in candidates:
                # 仅调度已注册异步 handler 的任务类型
                if not self.has_handler(job.job_type):
                    continue

                # 2. 检查前置依赖任务状态
                dep_state = self._check_dependencies(db, job)
                if dep_state == "failed":
                    now = datetime.now(UTC)
                    job.status = "failed"
                    job.finished_at = now
                    job.error_message = "前置依赖任务失败、取消或超时，级联终止当前任务"
                    self.record_event(
                        db,
                        job_id=job.id,
                        project_id=job.project_id,
                        event_type="job.dependency_failed",
                        message=job.error_message,
                        data={"depends_on": job.depends_on_job_ids},
                    )
                    continue
                if dep_state == "waiting":
                    continue

                # 3. 检查全局并发与项目级配额并发
                if global_running >= self.max_workers:
                    break
                quota = self.get_or_default_quota(db, job.project_id)
                project_running = (
                    db.scalar(
                        select(func.count())
                        .select_from(Job)
                        .where(Job.project_id == job.project_id, Job.status == "running")
                    )
                    or 0
                )
                if project_running >= quota.max_concurrent_jobs:
                    continue

                # 4. 检查互斥 concurrency_key
                if job.concurrency_key:
                    key_running = (
                        db.scalar(
                            select(func.count())
                            .select_from(Job)
                            .where(
                                Job.project_id == job.project_id,
                                Job.concurrency_key == job.concurrency_key,
                                Job.status == "running",
                            )
                        )
                        or 0
                    )
                    if key_running > 0:
                        continue

                # 5. 原子抢占任务并签发运行租约
                now = datetime.now(UTC)
                job.status = "running"
                job.worker_id = self.worker_id
                job.started_at = now
                job.heartbeat_at = now
                job.lease_expires_at = now + timedelta(seconds=job.lease_seconds)
                self.record_event(
                    db,
                    job_id=job.id,
                    project_id=job.project_id,
                    event_type="job.started",
                    message=f"Worker {self.worker_id} 开始执行任务",
                    progress=job.progress,
                    data={"worker_id": self.worker_id, "priority": job.priority},
                )
                global_running += 1
                claimed_ids.append(job.id)

            db.commit()

        for jid in claimed_ids:
            self._enqueue_claimed_job(jid)
        return claimed_ids

    @staticmethod
    def _check_dependencies(db: Session, job: Job) -> str:
        """检查任务依赖：ready / waiting / failed。"""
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

    def _enqueue_claimed_job(self, job_id: int) -> None:
        """分发已抢占的任务：优先按模式走 RQ 或本地异步 Worker 池，绝不阻塞 HTTP 线程。"""
        if self.dispatch_mode == "rq":
            try:
                from redis import Redis
                from rq import Queue

                conn = Redis.from_url(settings.REDIS_URL)
                q = Queue("atp_execution", connection=conn)
                q.enqueue(execute_job_by_id, job_id, job_id=f"atp-job-{job_id}")
                return
            except Exception as exc:  # noqa: BLE001
                logger.warning("RQ 队列入队失败，降级至本地异步 Worker 池: %s", exc)
        self._pool.submit(self.run_claimed_job, job_id)

    @staticmethod
    def _try_stop_rq_job(job_id: int) -> None:
        try:
            from redis import Redis
            from rq.command import send_stop_job_command

            conn = Redis.from_url(settings.REDIS_URL)
            send_stop_job_command(conn, f"atp-job-{job_id}")
        except Exception:  # noqa: BLE001
            pass

    def run_claimed_job(self, job_id: int) -> str:
        """在后台 Worker 线程中执行已抢占的任务，并处理重试、超时、取消与下游唤醒。"""
        with SessionLocal() as db:
            job = db.get(Job, job_id)
            if job is None:
                return "missing"
            if job.status != "running":
                return job.status
            job_type = job.job_type
            project_id = job.project_id
            timeout_seconds = job.timeout_seconds
            lease_seconds = job.lease_seconds

        with self._lock:
            handler = self._handlers.get(job_type)
        if handler is None:
            return "no_handler"

        ctx = ExecutionContext(self, job_id, project_id, timeout_seconds, lease_seconds)
        with self._lock:
            self._active_contexts[job_id] = ctx

        outcome: JobExecutionOutcome
        try:
            outcome = handler(job_id, ctx)
        except Exception as exc:  # noqa: BLE001
            logger.exception("执行任务 #%s 抛出未捕获异常", job_id)
            outcome = JobExecutionOutcome(status="failed", error_message=str(exc))
        finally:
            ctx.unregister_cancel_hook()
            with self._lock:
                self._active_contexts.pop(job_id, None)

        final_status = self._finalize_outcome(job_id, outcome)
        # 唤醒等待并发槽位或依赖本任务的后续任务
        self.dispatch_pending_jobs()
        return final_status

    def _finalize_outcome(self, job_id: int, outcome: JobExecutionOutcome) -> str:
        with SessionLocal() as db:
            job = db.get(Job, job_id)
            if job is None:
                return "missing"

            now = datetime.now(UTC)
            status_val = outcome.status
            if job.cancel_requested and status_val != "succeeded":
                status_val = "cancelled"

            # 安全自动重试：仅允许幂等任务在非取消失败/超时时重试
            if (
                status_val in {"failed", "timed_out"}
                and job.is_idempotent
                and not job.cancel_requested
                and job.retry_count < job.max_retries
            ):
                job.retry_count += 1
                job.status = "queued"
                job.worker_id = ""
                job.pid = None
                job.heartbeat_at = None
                job.lease_expires_at = None
                job.error_message = f"第 {job.retry_count} 次自动重试（上次原因：{outcome.error_message}）"
                self.record_event(
                    db,
                    job_id=job.id,
                    project_id=job.project_id,
                    event_type="job.retrying",
                    message=job.error_message,
                    progress=0,
                    data={"retry_count": job.retry_count, "last_status": status_val},
                )
                db.commit()
                return "queued"

            job.status = status_val
            job.error_message = outcome.error_message
            if outcome.result_summary is not None:
                job.result_summary = outcome.result_summary
            job.progress = 100 if status_val == "succeeded" else job.progress
            job.finished_at = now
            job.lease_expires_at = None
            self.record_event(
                db,
                job_id=job.id,
                project_id=job.project_id,
                event_type=f"job.{status_val}",
                message=outcome.error_message or f"任务执行结束：{status_val}",
                progress=job.progress,
                data={"status": status_val, "result_summary": job.result_summary},
            )
            db.commit()
            return status_val


# 全局唯一执行引擎实例
execution_engine = ExecutionEngine()
