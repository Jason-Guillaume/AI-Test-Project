"""Web UI 异步任务 Worker 执行器与僵尸运行收割钩子。

职责：
1. 在具备 Chromium 的 Worker 节点异步消费 job_type='web' 的统一调度任务；
2. 独立心跳线程每 30 秒续租（默认 90s 租约）并轮询协作式取消信号；
3. 最外层捕获 BaseException（含 RQ JobTimeoutException）兜底落库 failed/timed_out；
4. 注册 post_recovery_hook，租约过期回收后同步将僵尸 TestRun 标记为 failed（worker_lost）。
"""
from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.deps import AuthContext
from app.modules.execution.engine import ExecutionContext, JobExecutionOutcome, execution_engine
from app.modules.execution.job_recovery import register_post_recovery_hook
from app.modules.execution.models import Job, TestRun
from app.modules.web_testing.asset_service import load_auth_storage_state
from app.modules.web_testing.browser_runtime import request_cancel_run, run_browser_session

logger = logging.getLogger(__name__)

_HEARTBEAT_INTERVAL_SECONDS = 30.0
_CANCEL_POLL_INTERVAL_SECONDS = 0.5


def _start_lease_and_cancel_watchdog(
    ctx: ExecutionContext,
    run_id: int,
    stop_event: threading.Event,
) -> threading.Thread:
    """启动守护线程：每 30 秒续租并高频检测取消标记，命中后触发真实浏览器取消。"""

    def _watch() -> None:
        elapsed_hb = 0.0
        while not stop_event.wait(_CANCEL_POLL_INTERVAL_SECONDS):
            elapsed_hb += _CANCEL_POLL_INTERVAL_SECONDS
            if ctx.is_cancel_requested():
                request_cancel_run(run_id)
                return
            if elapsed_hb >= _HEARTBEAT_INTERVAL_SECONDS:
                try:
                    ctx.heartbeat()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Web 任务 #%s 续租失败: %s", ctx.job_id, exc)
                elapsed_hb = 0.0

    thread = threading.Thread(target=_watch, name=f"web-lease-{ctx.job_id}", daemon=True)
    thread.start()
    return thread


def _mark_run_failed_fallback(run_id: int, *, status: str, reason: str, failure_code: str) -> None:
    """当 Worker 发生未捕获异常或超时中断时，兜底将未终态 TestRun 落库为失败/取消。"""
    with SessionLocal() as db:
        run = db.get(TestRun, run_id)
        if run is None or run.finished_at is not None:
            return
        now = datetime.now(UTC)
        run.status = "cancelled" if status == "cancelled" else "failed"
        run.finished_at = now
        summary = dict(run.summary_json or {})
        summary.update({"failure_reason": failure_code, "error_message": reason})
        run.summary_json = summary
        db.commit()


def _worker_identity(payload: dict[str, Any]) -> tuple[AuthContext, set[tuple[str, str, int]]]:
    auth = AuthContext(
        user_id=int(payload.get("user_id") or 0),
        username=str(payload.get("username") or "worker"),
        is_admin=bool(payload.get("is_admin", False)),
    )
    authorized_endpoints = {
        (str(ep[0]), str(ep[1]), int(ep[2])) for ep in (payload.get("authorized_endpoints") or [])
    }
    return auth, authorized_endpoints


def execute_web_job(job_id: int, ctx: ExecutionContext) -> JobExecutionOutcome:
    """在具备 Playwright/Chromium 环境的 Worker 上异步执行 Web UI 测试任务。"""
    from app.modules.web_testing.execution_service import persist_web_execution_outcome

    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None:
            return JobExecutionOutcome(status="failed", error_message="任务记录不存在")
        payload: dict[str, Any] = dict(job.payload or {})
        run_id = int(payload["run_id"])
        project_id = int(payload["project_id"])
        org_id = int(payload["org_id"])
        auth_profile_id = payload.get("auth_profile_id")
        storage_state = load_auth_storage_state(db, project_id, auth_profile_id)
        run = db.get(TestRun, run_id)
        if run is not None and run.status == "queued":
            run.status = "running"
            db.commit()

    auth, authorized_endpoints = _worker_identity(payload)
    stop_event = threading.Event()
    ctx.register_cancel_hook(lambda: request_cancel_run(run_id))
    watchdog = _start_lease_and_cancel_watchdog(ctx, run_id, stop_event)
    try:
        outcome = run_browser_session(
            run_id=run_id,
            start_url=str(payload["start_url"]),
            steps=list(payload.get("rendered_steps") or []),
            authorized_endpoints=authorized_endpoints,
            page_objects=dict(payload.get("page_objects_map") or {}),
            browser_name=str(payload.get("browser") or "chromium"),
            headless=bool(payload.get("headless", True)),
            viewport=(int(payload.get("viewport_width") or 1280), int(payload.get("viewport_height") or 720)),
            storage_state=storage_state,
            extra_http_headers=payload.get("env_headers") or None,
            timeout_ms=int(payload.get("timeout_ms") or 15000),
            max_duration_seconds=int(payload.get("max_duration_seconds") or 120),
            record_trace=bool(payload.get("record_trace", True)),
            capture_auth_state=bool(payload.get("should_capture_auth", False)),
        )
        with SessionLocal() as db:
            run_obj = db.get(TestRun, run_id)
            if run_obj is not None:
                persist_web_execution_outcome(
                    db, auth, org_id, project_id,
                    run=run_obj,
                    case_id=payload.get("case_id"),
                    case_version=payload.get("case_version"),
                    asset_id=payload.get("asset_id"),
                    asset_version=payload.get("asset_version"),
                    allow_draft_debug=bool(payload.get("allow_draft_debug", False)),
                    run_title=str(payload.get("run_title") or run_obj.name),
                    browser=str(payload.get("browser") or "chromium"),
                    rendered_steps=list(payload.get("rendered_steps") or []),
                    save_auth_profile_name=payload.get("save_auth_profile_name"),
                    outcome=outcome,
                )
        job_status = {"passed": "succeeded", "cancelled": "cancelled", "timeout": "timed_out"}.get(
            outcome.status, "failed"
        )
        return JobExecutionOutcome(
            status=job_status,
            error_message=outcome.error_message,
            result_summary={"run_id": run_id, "execution_outcome": outcome.status},
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("Web UI 异步任务 #%s（run_id=%s）执行异常", job_id, run_id)
        _mark_run_failed_fallback(run_id, status="failed", reason=str(exc), failure_code="execution_error")
        return JobExecutionOutcome(status="failed", error_message=str(exc))
    except BaseException as exc:  # noqa: BLE001
        is_timeout = exc.__class__.__name__ == "JobTimeoutException" or isinstance(exc, TimeoutError)
        code = "job_timeout" if is_timeout else "worker_interrupted"
        _mark_run_failed_fallback(run_id, status="failed", reason=str(exc), failure_code=code)
        raise
    finally:
        stop_event.set()
        watchdog.join(timeout=2.0)
        ctx.unregister_cancel_hook()


def recover_stale_web_runs(session: Session, project_id: int | None, now: datetime) -> None:
    """租约过期收割钩子：将关联 Job 已失败（worker_lost）或取消的僵尸 Web TestRun 同步标记终态。"""
    stmt = (
        select(TestRun, Job)
        .join(Job, TestRun.job_id == Job.id)
        .where(
            TestRun.run_type == "web",
            TestRun.status.in_(["queued", "running"]),
            Job.status.in_(["failed", "cancelled", "timed_out"]),
        )
    )
    if project_id is not None:
        stmt = stmt.where(TestRun.project_id == project_id)
    for run, job in session.execute(stmt).all():
        run.status = "cancelled" if job.status == "cancelled" else "failed"
        run.finished_at = run.finished_at or now
        summary = dict(run.summary_json or {})
        summary["failure_reason"] = job.status_reason or ("cancelled" if job.status == "cancelled" else "worker_lost")
        if job.error_message:
            summary["error_message"] = job.error_message
        run.summary_json = summary


execution_engine.register_handler("web", execute_web_job)
register_post_recovery_hook(recover_stale_web_runs)
