"""平台原生统一任务调度引擎（PostgreSQL 唯一权威状态机 + RQ / 测试环境本地 Worker）。

职责边界：
1. 任务提交、幂等去重、非幂等禁止重试、项目级配额校验；
2. 优先级排序、项目并发限制、互斥 concurrency_key、前置依赖校验与级联失败；
3. 心跳与租约续期、真实任务取消（含进程树终止回调）、超时处理；
4. 服务重启或 Worker 失联后的租约恢复；
5. 正式环境严格走 RQ 队列分发（禁止静默降级本地线程池），测试环境可显式使用 local_worker。
"""
from __future__ import annotations

import logging
import os
import socket
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.modules.execution.engine_context import ExecutionContext, JobExecutionOutcome, JobHandler
from app.modules.execution.job_recovery import (
    check_job_dependencies,
    claim_pending_jobs,
    finalize_job_outcome,
    heartbeat_job_record,
    recover_stale_job_records,
)
from app.modules.execution.job_submission import (
    decide_job_approval,
    get_or_default_quota,
    mark_orphan_running_cancelled,
    prepare_cancel_job,
    record_job_event,
    submit_job_record,
)
from app.modules.execution.models import Job, JobEvent, ProjectExecutionQuota
from app.modules.execution.rq_dispatcher import (
    enqueue_rq_job,
    resolve_dispatch_mode,
    rollback_unscheduled_job,
    set_redis_cancel_flag,
    try_stop_rq_job,
)

logger = logging.getLogger(__name__)

__all__ = [
    "ExecutionContext",
    "ExecutionEngine",
    "JobExecutionOutcome",
    "JobHandler",
    "execute_job_by_id",
    "execution_engine",
]


def execute_job_by_id(job_id: int, expected_claim: str | None = None) -> str:
    """供 RQ Worker 或本地工作线程调用的顶层可导入任务入口。"""
    return execution_engine.run_claimed_job(job_id, expected_claim=expected_claim)


class ExecutionEngine:
    """全平台唯一任务调度与执行协调引擎。"""

    def __init__(self, max_workers: int | None = None) -> None:
        self.worker_id = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.max_workers = max_workers or int(os.getenv("EXECUTION_MAX_WORKERS", "8"))
        self.dispatch_mode = resolve_dispatch_mode()  # 正式环境默认 rq，测试环境默认 local_worker
        self._handlers: dict[str, JobHandler] = {}
        self._cancel_hooks: dict[int, Callable[[], None]] = {}
        self._active_contexts: dict[int, ExecutionContext] = {}
        self._pending_futures: set[Any] = set()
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

    def list_registered_handlers(self) -> list[str]:
        with self._lock:
            return sorted(self._handlers.keys())

    def register_cancel_hook(self, job_id: int, hook: Callable[[], None]) -> None:
        with self._lock:
            self._cancel_hooks[job_id] = hook

    def unregister_cancel_hook(self, job_id: int) -> None:
        with self._lock:
            self._cancel_hooks.pop(job_id, None)

    # ─── 配额与事件工具（向后兼容静态方法） ──────────────────────────────────

    @staticmethod
    def get_or_default_quota(db: Session, project_id: int) -> ProjectExecutionQuota:
        return get_or_default_quota(db, project_id)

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
        return record_job_event(
            db,
            job_id=job_id,
            project_id=project_id,
            event_type=event_type,
            message=message,
            progress=progress,
            data=data,
        )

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
        commit: bool = True,
        initial_status: str | None = None,
    ) -> tuple[Job, bool]:
        """提交任务入队；返回 (job, deduplicated)。"""
        job, deduplicated = submit_job_record(
            db,
            org_id=org_id,
            project_id=project_id,
            job_type=job_type,
            user_id=user_id,
            payload=payload,
            priority=priority,
            concurrency_key=concurrency_key,
            depends_on_job_ids=depends_on_job_ids,
            idempotency_key=idempotency_key,
            is_idempotent=is_idempotent,
            max_retries=max_retries,
            timeout_seconds=timeout_seconds,
            lease_seconds=lease_seconds,
            require_approval=require_approval,
            commit=commit,
            initial_status=initial_status,
        )
        if commit and not deduplicated and auto_dispatch and job.status == "queued":
            self.dispatch_pending_jobs()
        return job, deduplicated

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
        job, should_dispatch = decide_job_approval(
            db,
            project_id=project_id,
            job_id=job_id,
            approver_id=approver_id,
            decision=decision,
            comment=comment,
        )
        if auto_dispatch and should_dispatch:
            self.dispatch_pending_jobs()
        return job

    def request_cancel_job(self, db: Session, *, project_id: int, job_id: int, reason: str = "用户主动取消") -> Job:
        """真实取消任务：排队/审批态直接终止；运行态触发进程树终止回调或 RQ 停止指令。"""
        job, finished = prepare_cancel_job(db, project_id=project_id, job_id=job_id, reason=reason)
        if finished:
            self.dispatch_pending_jobs()
            return job

        with self._lock:
            ctx = self._active_contexts.get(job.id)
            if ctx is not None:
                ctx.mark_cancelled_locally()
            hook = self._cancel_hooks.get(job.id)

        if self.dispatch_mode == "rq":
            # 协作式取消：先写 DB cancel_requested_at 与 Redis 取消标记，由 Worker 优雅终止进程组并清理临时目录；
            # 超过宽限期仍未退出时再由后台恢复巡检兜底发送 send_stop_job_command。
            set_redis_cancel_flag(job.id)

        if hook is not None:
            try:
                hook()
            except Exception as exc:  # noqa: BLE001
                logger.warning("执行任务 #%s 取消钩子异常: %s", job.id, exc)
        elif self.dispatch_mode != "rq":
            mark_orphan_running_cancelled(db, job, reason=reason)

        db.refresh(job)
        return job

    # ─── 心跳、恢复、调度与执行 ──────────────────────────────────────────────

    def heartbeat_job(
        self, job_id: int, *, progress: int | None = None, pid: int | None = None, claim_token: str | None = None
    ) -> None:
        heartbeat_job_record(job_id, progress=progress, pid=pid, claim_token=claim_token)

    def recover_stale_jobs(
        self,
        db: Session | None = None,
        *,
        auto_dispatch: bool = True,
        project_id: int | None = None,
    ) -> dict[str, list[int]]:
        """扫描租约过期的 running 任务，按幂等策略安全恢复或标失败（支持按项目隔离）。"""
        result = recover_stale_job_records(
            db, check_rq=(self.dispatch_mode == "rq"), project_id=project_id
        )
        if auto_dispatch and (result["requeued"] or result["failed"] or result["cancelled"]):
            self.dispatch_pending_jobs()
        return result

    def dispatch_pending_jobs(self) -> list[int]:
        """扫描可运行队列、原子抢占任务并按模式分发（RQ 模式下严禁静默降级）。"""
        claimed_ids = claim_pending_jobs(
            worker_id=self.worker_id,
            max_workers=self.max_workers,
            has_handler_fn=self.has_handler,
        )
        for jid in claimed_ids:
            try:
                self._enqueue_claimed_job(jid)
            except Exception as exc:  # noqa: BLE001
                logger.warning("任务 #%s 分发异常，保留租约等待巡检核对：%s", jid, exc)
        return claimed_ids

    @staticmethod
    def _check_dependencies(db: Session, job: Job) -> str:
        return check_job_dependencies(db, job)

    def _enqueue_claimed_job(self, job_id: int) -> None:
        """分发已抢占的任务：rq 模式防重跳过必须显式回滚 DB，入队失败严禁静默降级本地线程池。"""
        if self.dispatch_mode == "rq":
            enqueued = enqueue_rq_job(execute_job_by_id, job_id)
            if not enqueued:
                rollback_unscheduled_job(
                    job_id,
                    "RQ 入队因防重校验跳过，已回滚任务状态避免滞留 running",
                    allow_retry=True,
                )
            return
        fut = self._pool.submit(self.run_claimed_job, job_id)
        with self._lock:
            self._pending_futures.add(fut)
        fut.add_done_callback(lambda f: self._discard_future(f))

    def _discard_future(self, fut: Any) -> None:
        with self._lock:
            self._pending_futures.discard(fut)

    def wait_idle(self, timeout: float = 10.0) -> None:
        """等待本地线程池中的后台作业完成，供测试夹具在清表前排空避免锁冲突。"""
        from concurrent.futures import wait as wait_futures

        with self._lock:
            pending = list(self._pending_futures)
        if pending:
            wait_futures(pending, timeout=timeout)

    @staticmethod
    def _try_stop_rq_job(job_id: int) -> None:
        try_stop_rq_job(job_id)

    def _trigger_cancel_hook_safe(self, job_id: int) -> None:
        with self._lock:
            hook = self._cancel_hooks.get(job_id)
        if hook is not None:
            try:
                hook()
            except Exception as hook_exc:  # noqa: BLE001
                logger.warning("任务 #%s 异常收口触发取消钩子失败: %s", job_id, hook_exc)

    def run_claimed_job(self, job_id: int, *, expected_claim: str | None = None) -> str:
        """在后台 Worker 中执行已抢占的任务，并处理重试、超时、取消、BaseException 收口与下游唤醒。"""
        with SessionLocal() as db:
            job = db.get(Job, job_id)
            if job is None:
                return "missing"
            if job.status != "running":
                return job.status
            if expected_claim is not None and job.claim_token != expected_claim:
                return "stale_rejected"
            if job.phase == "dispatched":
                job.phase = "running"
                db.commit()
            job_type = job.job_type
            project_id = job.project_id
            timeout_seconds = job.timeout_seconds
            lease_seconds = job.lease_seconds
            claim_token = job.claim_token
            attempt_no = job.attempt_no
            worker_id = job.worker_id

        with self._lock:
            handler = self._handlers.get(job_type)
        if handler is None:
            return "no_handler"

        ctx = ExecutionContext(
            self,
            job_id,
            project_id,
            timeout_seconds,
            lease_seconds,
            claim_token=claim_token,
            attempt_no=attempt_no,
            worker_id=worker_id,
        )
        with self._lock:
            self._active_contexts[job_id] = ctx

        rethrow_base_exc: BaseException | None = None
        try:
            outcome = handler(job_id, ctx)
        except Exception as exc:  # noqa: BLE001
            logger.exception("执行任务 #%s 抛出未捕获异常", job_id)
            outcome = JobExecutionOutcome(status="failed", error_message=str(exc))
        except BaseException as exc:  # noqa: BLE001
            logger.error("执行任务 #%s 捕获中断/超时信号（%s）: %s", job_id, exc.__class__.__name__, exc)
            self._trigger_cancel_hook_safe(job_id)
            is_timeout = exc.__class__.__name__ == "JobTimeoutException" or isinstance(exc, TimeoutError)
            outcome = JobExecutionOutcome(
                status="timed_out" if is_timeout else "failed",
                error_message=f"任务执行超时被中断：{exc}" if is_timeout else f"任务执行被系统信号中断：{exc}",
            )
            rethrow_base_exc = exc
        finally:
            ctx.unregister_cancel_hook()
            with self._lock:
                self._active_contexts.pop(job_id, None)

        final_status = finalize_job_outcome(job_id, outcome, claim_token=claim_token, attempt_no=attempt_no)
        if rethrow_base_exc is not None:
            raise rethrow_base_exc
        # RQ 模式下重试任务置为 retry_pending + next_retry_at，由调度器延迟捞取，避免旧 Job 未退时原地抢占
        if not (self.dispatch_mode == "rq" and final_status == "retry_pending"):
            self.dispatch_pending_jobs()
        return final_status


# 全局唯一执行引擎实例
execution_engine = ExecutionEngine()
