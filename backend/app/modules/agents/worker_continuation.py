"""把 Worker 的延迟工具调用暂停到同一条历史，不在审批前伪造结果。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic_ai import DeferredToolRequests
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.modules.agents.event_store import emit_event
from app.modules.agents.models import AgentApproval
from app.modules.agents.role_runtime import RoleResult
from app.modules.agents.run_persistence import persist_deferred_approvals
from app.modules.agents.toolset_builder import AgentRunDeps
from app.modules.agents.workspace_models import SuperAgentTask, SuperAgentWorkerRun
from app.modules.execution.models import Job


def suspend_worker_for_approval(
    db: Session, task: SuperAgentTask, worker: SuperAgentWorkerRun, deferred: DeferredToolRequests, deps: AgentRunDeps, model: RoleResult,
) -> dict[str, Any]:
    """持久化待审批调用并释放当前执行，独立节点可以继续。"""
    created = persist_deferred_approvals(deps, deferred)
    for item in created:
        approval = db.get(AgentApproval, item["approval_id"])
        if approval is not None:
            approval.task_id = task.id
            approval.worker_run_id = worker.id
            approval.job_id = worker.job_id
            approval.scope_version = worker.plan_version
    continuation = {
        "call_ids": [item["tool_call_id"] for item in created],
        "args_hashes": {item["tool_call_id"]: item["args_hash"] for item in created},
        "plan_version": worker.plan_version,
        "attempt_no": worker.attempt_no,
    }
    worker.input_json = {**(worker.input_json or {}), "continuation": continuation}
    worker.status, worker.phase = "waiting_approval", "waiting_approval"
    worker.usage_json = _usage(model)
    job = db.get(Job, worker.job_id) if worker.job_id else None
    if job is not None:
        job.status, job.phase = "waiting_approval", "waiting_approval"
    emit_event(
        db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, worker_run_id=worker.id, job_id=worker.job_id,
        event_family="approval.required", payload={"worker_run_id": worker.id, "approvals": created},
    )
    db.commit()
    return {"suspended": True, "worker_run_id": worker.id, "status": "waiting_approval", "phase": "waiting_approval", "approvals": created, "usage": worker.usage_json}


def claim_approval_once(approval: AgentApproval, expected_hash: str) -> None:
    """同一审批只能领取一次。参数变化、过期和重放都拒绝。"""
    if approval.args_hash != expected_hash:
        raise AppError(409, "APPROVAL_ARGS_CHANGED", "工具参数已变化，需要重新审批")
    if approval.consumed_at is not None or approval.status in {"executed", "rejected", "expired"}:
        raise AppError(409, "APPROVAL_REPLAYED", "该审批已经处理，不能重复执行")
    expires_at = approval.expires_at
    if expires_at is not None and expires_at <= datetime.now(UTC):
        approval.status = "expired"
        raise AppError(409, "APPROVAL_EXPIRED", "审批已过期")
    if approval.status != "approved":
        raise AppError(409, "APPROVAL_NOT_GRANTED", "工具调用尚未获批")
    approval.consumed_at = datetime.now(UTC)
    approval.status = "executed"


def _usage(model: RoleResult) -> dict[str, Any]:
    return {
        "input_tokens": model.input_tokens, "output_tokens": model.output_tokens,
        "total_tokens": model.input_tokens + model.output_tokens, "usage_source": model.usage_source,
    }
