"""统一任务执行上下文与结果协议。"""
from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from app.core.database import SessionLocal
from app.modules.execution.models import Job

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
    """注入给具体任务执行器的受控上下文（心跳、进度、事件、取消感知与进程终止钩子）。"""

    def __init__(
        self,
        engine: ExecutionEngine,
        job_id: int,
        project_id: int,
        timeout_seconds: int,
        lease_seconds: int,
    ) -> None:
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
