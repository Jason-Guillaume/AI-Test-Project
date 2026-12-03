"""SuperAgent 人工 Inbox 响应处理与重启后项目隔离任务恢复服务。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.agents.artifact_service import ArtifactService
from app.modules.agents.event_store import emit_event
from app.modules.agents.workspace_dispatch import reconcile_project_workspace_jobs
from app.modules.agents.workspace_models import (
    SuperAgentHumanRequest,
    SuperAgentTask,
    SuperAgentWorkerRun,
)
from app.modules.execution.models import Job


def _handle_missing_input_response(
    db: Session,
    auth: AuthContext,
    req: SuperAgentHumanRequest,
    *,
    project_id: int,
    approved: bool,
    response_json: dict[str, Any] | None,
    comment: str,
) -> bool:
    should_schedule = False
    task = db.get(SuperAgentTask, req.task_id)
    if req.worker_run_id and approved:
        worker = db.get(SuperAgentWorkerRun, req.worker_run_id)
        if worker is not None:
            updated_inputs = dict(worker.input_json or {})
            updated_inputs["human_input_response"] = response_json or {"comment": comment}
            updated_inputs["human_input_resolved"] = True
            worker.input_json = updated_inputs
            worker.status, worker.phase, worker.status_reason = "queued", "queued", "已收到人工补充规则，重新入队"
            if worker.job_id and (child_job := db.get(Job, worker.job_id)):
                child_job.status, child_job.phase, child_job.worker_id = "queued", "queued", ""
            if task is not None:
                task.phase, task.status = "running", "running"
                if task.parent_job_id and (parent := db.get(Job, task.parent_job_id)):
                    parent.phase, parent.status = "running", "running"
            should_schedule = True
    elif req.worker_run_id is None and approved and task is not None and (task.clarification_state_json or {}).get("pending"):
        from app.modules.agents.intent_router import resume_clarified_task

        answer_text = str((response_json or {}).get("answer") or comment or (response_json or {}).get("comment") or "").strip()
        if answer_text:
            resume_clarified_task(db, auth, task, answer_text)
    emit_event(
        db, project_id=project_id, task_id=req.task_id, worker_run_id=req.worker_run_id,
        event_family="human.input.submitted",
        payload={"request_id": req.id, "request_type": req.request_type, "worker_run_id": req.worker_run_id, "decision": req.status},
    )
    return should_schedule


def submit_human_request_state(
    db: Session,
    auth: AuthContext,
    project_id: int,
    request_id: int,
    *,
    decision: str,
    response_json: dict[str, Any] | None = None,
    comment: str = "",
) -> dict[str, Any]:
    """行锁防重放处理人工介入事项（plan_confirm / missing_input / risk_approval / artifact_review）。"""
    require_project_role(db, auth, project_id, min_role="tester")
    req = db.scalar(
        select(SuperAgentHumanRequest)
        .where(SuperAgentHumanRequest.id == request_id, SuperAgentHumanRequest.project_id == project_id)
        .with_for_update()
    )
    if req is None:
        raise AppError(404, "HUMAN_REQUEST_NOT_FOUND", "待处理人工介入事项不存在")
    if req.status != "pending":
        raise AppError(409, "REQUEST_ALREADY_DECIDED", f"该待处理事项已处理（当前状态：{req.status}），禁止重复提交")

    approved = decision in {"approve", "approved", "submit", "submitted"}
    req.status = "approved" if approved else "rejected"
    req.decided_by = auth.user_id
    req.decided_at = datetime.now(UTC)
    req.response_json = {"decision": decision, "comment": comment, **(response_json or {})}

    should_schedule = False
    trigger_confirm_plan = False
    if req.request_type == "missing_input":
        should_schedule = _handle_missing_input_response(
            db, auth, req, project_id=project_id, approved=approved, response_json=response_json, comment=comment
        )
    elif req.request_type == "plan_confirm":
        trigger_confirm_plan = approved
        if not approved:
            task = db.get(SuperAgentTask, req.task_id)
            if task is not None:
                task.phase, task.status, task.status_reason = "cancelled", "cancelled", comment or "人工拒绝执行计划"
                if task.parent_job_id and (parent := db.get(Job, task.parent_job_id)):
                    parent.phase, parent.status, parent.finished_at = "cancelled", "cancelled", datetime.now(UTC)
    elif req.request_type == "risk_approval" and req.approval_id:
        reconciliation = str((response_json or {}).get("reconciliation") or "").strip()
        if reconciliation:
            from app.modules.agents.approval_execution import reconcile_uncertain_approval

            res = reconcile_uncertain_approval(
                db,
                auth,
                project_id,
                req.approval_id,
                reconciliation=reconciliation,
                note=comment,
                provider_receipt=(response_json or {}).get("provider_receipt"),
            )
            should_schedule = bool(res.get("should_schedule"))
        else:
            from app.modules.agents.worker_continuation import decide_worker_approval

            res = decide_worker_approval(
                db, auth, project_id, req.approval_id, approve=approved, decision_note=comment
            )
            should_schedule = bool(res.get("should_schedule"))
    elif req.request_type == "artifact_review" and req.artifact_id and not approved:
        ArtifactService.request_rework(db, auth, project_id, req.artifact_id, feedback=comment or "人工审核退回返修")

    db.commit()
    db.refresh(req)
    return {
        "request": req,
        "task_id": req.task_id,
        "should_schedule": should_schedule,
        "trigger_confirm_plan": trigger_confirm_plan,
        "edited_nodes": (response_json or {}).get("nodes"),
    }


def _mark_non_idempotent_interrupted(
    db: Session, project_id: int, w: SuperAgentWorkerRun, job: Job | None
) -> dict[str, Any]:
    now = datetime.now(UTC)
    reason = "INTERRUPTED_NON_IDEMPOTENT_REQUIRES_MANUAL_RETRY"
    w.status, w.phase, w.status_reason, w.finished_at = "failed", "failed", reason, now
    if job is not None:
        job.status, job.phase, job.error_message, job.finished_at = "failed", "failed", reason, now
    emit_event(
        db, project_id=project_id, task_id=w.task_id, worker_run_id=w.id, job_id=w.job_id,
        event_family="worker.failed", payload={"worker_run_id": w.id, "node_key": w.node_key, "status_reason": reason},
    )
    task = db.get(SuperAgentTask, w.task_id)
    if task is not None:
        task.phase, task.status = "partially_failed", "failed"
        task.status_reason = f"节点 {w.node_key} 属非幂等外部操作且在重启前中断，请人工核查后安全重试"
    return {
        "task_id": w.task_id,
        "worker_run_id": w.id,
        "node_key": w.node_key,
        "reason": reason,
        "manual_retry_path": f"/api/v1/projects/{project_id}/superagent/tasks/{w.task_id}/workers/{w.id}/retry",
    }


def recover_interrupted_tasks_state(
    db: Session, auth: AuthContext, project_id: int, *, task_id: int | None = None
) -> dict[str, Any]:
    """重启后严格按项目隔离恢复中断任务：幂等 Worker 安全重入队，非幂等明确标记失败原因与手动重试路径。"""
    require_project_role(db, auth, project_id, min_role="owner")
    if settings.ENVIRONMENT != "test":
        return reconcile_project_workspace_jobs(db, project_id, task_id)
    stmt = select(SuperAgentWorkerRun).where(
        SuperAgentWorkerRun.project_id == project_id, SuperAgentWorkerRun.phase == "running"
    )
    if task_id is not None:
        stmt = stmt.where(SuperAgentWorkerRun.task_id == task_id)
    interrupted = list(db.scalars(stmt).all())

    recovered_worker_ids: list[int] = []
    manual_retry_required: list[dict[str, Any]] = []
    tasks_to_schedule: set[int] = set()

    for w in interrupted:
        job = db.get(Job, w.job_id) if w.job_id else None
        if job is None or bool(job.is_idempotent):
            w.attempt_no += 1
            w.status, w.phase = "queued", "queued"
            w.status_reason = "进程中断后安全恢复重入队（保留已完成兄弟节点）"
            if job is not None:
                job.attempt_no, job.status, job.phase = w.attempt_no, "queued", "queued"
            emit_event(
                db, project_id=project_id, task_id=w.task_id, worker_run_id=w.id, job_id=w.job_id,
                event_family="worker.retrying",
                payload={"worker_run_id": w.id, "node_key": w.node_key, "attempt_no": w.attempt_no, "decision": "restart_recovery"},
            )
            recovered_worker_ids.append(w.id)
            tasks_to_schedule.add(w.task_id)
        else:
            manual_retry_required.append(_mark_non_idempotent_interrupted(db, project_id, w, job))

    db.commit()
    return {
        "project_id": project_id,
        "recovered_worker_ids": recovered_worker_ids,
        "manual_retry_required": manual_retry_required,
        "tasks_to_schedule": sorted(tasks_to_schedule),
    }
