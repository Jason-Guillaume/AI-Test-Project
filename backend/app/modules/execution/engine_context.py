"""统一任务执行上下文与结果协议（含 Worker 所有权围栏令牌与尝试序号）。"""
from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.modules.execution.models import Job
from app.modules.execution.rq_dispatcher import is_redis_cancel_flagged

if TYPE_CHECKING:
    from app.modules.execution.engine import ExecutionEngine


@dataclass(slots=True)
class JobExecutionOutcome:
    """任务执行器返回的标准结果协议。"""

    status: str  # succeeded / failed / cancelled / timed_out
    error_message: str = ""
    result_summary: dict[str, Any] | None = None


JobHandler = Callable[[int, "ExecutionContext"], JobExecutionOutcome]


class ExecutionContext:
    """注入给具体任务执行器的受控上下文（心跳、进度、事件、所有权围栏、取消感知与进程终止钩子）。"""

    def __init__(
        self,
        engine: ExecutionEngine,
        job_id: int,
        project_id: int,
        timeout_seconds: int,
        lease_seconds: int,
        *,
        claim_token: str = "",
        attempt_no: int = 1,
        worker_id: str = "",
    ) -> None:
        self._engine = engine
        self.job_id = job_id
        self.project_id = project_id
        self.timeout_seconds = timeout_seconds
        self.lease_seconds = lease_seconds
        self.claim_token = claim_token
        self.attempt_no = attempt_no
        self.worker_id = worker_id
        self._cancel_event = threading.Event()

    def verify_ownership(self, db: Session) -> bool:
        """校验当前 Worker 仍持有该任务的最新租约与有效执行权，拦截过期/失联 Worker 写入。"""
        job = db.get(Job, self.job_id)
        if job is None or job.status != "running" or job.cancel_requested:
            return False
        if self.claim_token and job.claim_token != self.claim_token:
            return False
        return not (self.attempt_no and job.attempt_no != self.attempt_no)

    def is_cancel_requested(self) -> bool:
        if self._cancel_event.is_set():
            return True
        if is_redis_cancel_flagged(self.job_id):
            self._cancel_event.set()
            return True
        with SessionLocal() as db:
            job = db.get(Job, self.job_id)
            if job is None or job.cancel_requested or job.status == "cancelled":
                self._cancel_event.set()
                return True
            if self.claim_token and job.claim_token != self.claim_token:
                self._cancel_event.set()
                return True
        return False

    def mark_cancelled_locally(self) -> None:
        self._cancel_event.set()

    def heartbeat(self, *, progress: int | None = None, pid: int | None = None) -> None:
        self._engine.heartbeat_job(self.job_id, progress=progress, pid=pid, claim_token=self.claim_token)

    def emit_event(
        self,
        event_type: str,
        message: str = "",
        *,
        progress: int | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        with SessionLocal() as db:
            if not self.verify_ownership(db):
                return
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
