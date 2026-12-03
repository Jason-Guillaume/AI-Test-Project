"""确认 Supervisor 提出的任务控制或计划变更。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.core.errors import AppError
from app.modules.agents.intent_router import apply_plan_change
from app.modules.agents.models import AgentMessage
from app.modules.agents.supervisor_service import validate_proposal
from app.modules.agents.workspace_models import SuperAgentWorkerRun


def confirm_chat_proposal(db: Session, auth: AuthContext, project_id: int, task_id: int, message_id: int) -> dict[str, Any]:
    from app.modules.agents.task_control_service import _load_task_checked
    from app.modules.agents.task_orchestrator import TaskOrchestrator

    task = _load_task_checked(db, auth, project_id, task_id, min_role="tester")
    db.refresh(task, with_for_update={"key_share": True})
    message = _load_proposal_message(db, task, message_id)
    detail = message.structured_output or {}
    proposal = detail.get("proposal") or {}
    if not proposal:
        raise AppError(404, "ACTION_PROPOSAL_NOT_FOUND", "当前任务的操作提案不存在")
    if _proposal_is_stale(detail, proposal, message.created_at, task.current_plan_version, task.version):
        raise AppError(409, "ACTION_PROPOSAL_STALE", "提案已处理或当前计划已变化")
    message.structured_output = {**detail, "action_confirmed": True}
    if proposal.get("kind") == "plan_change":
        return apply_plan_change(db, auth, project_id, task, proposal)
    return _apply_control(db, auth, project_id, task_id, task, proposal, TaskOrchestrator)


def _load_proposal_message(db: Session, task: Any, message_id: int) -> AgentMessage:
    message = db.scalar(select(AgentMessage).where(
        AgentMessage.id == message_id, AgentMessage.session_id == task.session_id,
        AgentMessage.job_id == task.parent_job_id, AgentMessage.role == "assistant",
    ).with_for_update())
    if message is None:
        raise AppError(404, "ACTION_PROPOSAL_NOT_FOUND", "当前任务的操作提案不存在")
    return message


def _proposal_is_stale(
    detail: dict[str, Any], proposal: dict[str, Any], created_at: datetime, plan_version: int, task_version: int | None = None
) -> bool:
    expired = created_at + timedelta(minutes=15) <= datetime.now(UTC)
    expected_task_ver = proposal.get("task_version")
    task_ver_stale = expected_task_ver is not None and task_version is not None and expected_task_ver != task_version
    return bool(detail.get("action_confirmed") or proposal.get("plan_version") != plan_version or task_ver_stale or expired)


def _apply_control(db: Session, auth: AuthContext, project_id: int, task_id: int, task: Any, proposal: dict[str, Any], orchestrator: Any) -> dict[str, Any]:
    action = proposal.get("action")
    target = proposal.get("worker_id")
    worker = db.get(SuperAgentWorkerRun, target) if target is not None else None
    if worker and (worker.task_id != task.id or worker.plan_version != task.current_plan_version):
        raise AppError(409, "ACTION_PROPOSAL_STALE", "提案节点已不属于当前计划")
    snapshot = {"phase": task.phase, "plan_version": task.current_plan_version, "workers": [{"id": worker.id, "phase": worker.phase}] if worker else []}
    if action not in {"pause", "resume", "cancel", "retry"} or not validate_proposal(action, target, snapshot):
        raise AppError(409, "ACTION_PROPOSAL_STALE", "任务或节点状态已变化，请重新提议操作")
    if target is not None:
        result = orchestrator.control_worker(db, auth, project_id, task_id, target, action=action)
    else:
        controls = {"pause": orchestrator.pause_task, "resume": orchestrator.resume_task, "cancel": orchestrator.cancel_task}
        result = controls[action](db, auth, project_id, task_id)
    return {"action": action, "worker_id": target, "phase": result.phase}
