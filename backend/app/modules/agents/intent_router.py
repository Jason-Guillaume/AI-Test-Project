"""自动路由授权、持久化澄清态与版本化计划变更执行。

模型仅提出意图与风险建议，服务端独立按权限、资产、工具与环境策略裁决；
高风险或策略受控路径强制进入人工计划确认，绝不伪造 confirmed_by。
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.agents.event_store import emit_event
from app.modules.agents.idempotency_policy import (
    apply_composite_dag_operations,
    compute_request_fingerprint,
    evaluate_server_route_policy,
    lookup_scoped_idempotent_task,
)
from app.modules.agents.plan_validator import ROLE_TEMPLATES, validate_plan_revision
from app.modules.agents.workspace_models import (
    SuperAgentHumanRequest,
    SuperAgentPlanRevision,
    SuperAgentTask,
    SuperAgentWorkerRun,
)
from app.modules.execution.models import Job

logger = logging.getLogger(__name__)


def find_idempotent_task(
    db: Session, project_id: int, key: str | None, *, actor_user_id: int, operation: str, payload: dict[str, Any]
) -> dict[str, Any] | None:
    """在鉴权完成后按 actor + operation + 请求指纹查找并复用幂等任务。"""
    fingerprint = compute_request_fingerprint(operation, payload)
    return lookup_scoped_idempotent_task(
        db, project_id=project_id, actor_user_id=actor_user_id, operation=operation, key=key, fingerprint=fingerprint
    )


def authorize_route(
    output: Any, *, user_role: str, stale: bool, page_context: dict[str, Any] | None = None,
    team_snapshot: dict[str, Any] | None = None, tool_scopes: list[str] | None = None,
) -> dict[str, Any]:
    """把模型提案收成服务端可授权的执行路径。"""
    return evaluate_server_route_policy(
        output, user_role=user_role, stale=stale, page_context=page_context, team_snapshot=team_snapshot, tool_scopes=tool_scopes
    )


def build_change_proposal(output: Any, snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
    if output.change_kind == "none" or not snapshot:
        return None
    summary = output.change_summary or output.reply[:240]
    ops = [op.model_dump(mode="json") for op in (getattr(output, "composite_ops", None) or [])]
    return {
        "kind": "plan_change", "change_kind": output.change_kind, "action": output.action,
        "worker_id": output.worker_id, "target_node_key": output.target_node_key, "summary": summary,
        "plan_version": snapshot["plan_version"], "task_version": snapshot.get("task_version"),
        "candidate_role": output.candidate_role, "risk": output.risk, "composite_ops": ops, "requires_confirmation": True,
        "preview": {"summary": summary, "risk": output.risk, "target_node_key": output.target_node_key, "operations_count": len(ops) if ops else 1},
    }


def dispatch_auto_task(
    db: Session,
    auth: AuthContext,
    task: SuperAgentTask,
    parent_job: Job,
    page_context: dict[str, Any],
    user_role: str,
) -> dict[str, Any]:
    """保存本轮服务端裁决，并按授权结果回答、进入持久化澄清、委派或后台规划。"""
    from app.modules.agents.supervisor_service import run_supervisor_turn

    reply = run_supervisor_turn(db, auth, task, page_context, task.goal)
    decision = reply["routing"]
    _store_route(task, parent_job, decision)
    if decision["execution_path"] == "delegate":
        return _delegate(db, auth, task, parent_job, decision, reply)
    if decision["execution_path"] == "plan":
        return _schedule_plan(db, auth, task, parent_job, decision, reply)
    if decision["execution_path"] == "clarify":
        return _clarify_task(db, task, parent_job, reply, decision)
    return _finish_conversation(db, task, parent_job, reply, decision)


def resume_clarified_task(
    db: Session,
    auth: AuthContext,
    task: SuperAgentTask,
    answer_text: str,
    page_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """接收澄清答复后沿原任务与原会话继续路由，绝不新开割裂任务。"""
    clarification = dict(task.clarification_state_json or {})
    original_goal = str(clarification.get("original_goal") or task.goal).strip()
    combined_goal = f"{original_goal}\n补充信息：{answer_text.strip()}"[:4000]
    task.goal = combined_goal
    clarification.update({"pending": False, "last_answer": answer_text.strip(), "resolved_at": datetime.now(UTC).isoformat()})
    task.clarification_state_json = clarification
    task.phase, task.status, task.status_reason = "planning", "running", "已收到补充澄清，继续路由执行"
    task.version += 1

    for req in db.scalars(
        select(SuperAgentHumanRequest).where(
            SuperAgentHumanRequest.task_id == task.id,
            SuperAgentHumanRequest.request_type == "missing_input",
            SuperAgentHumanRequest.worker_run_id.is_(None),
            SuperAgentHumanRequest.status == "pending",
        )
    ).all():
        req.status = "approved"
        req.decided_by = auth.user_id
        req.decided_at = datetime.now(UTC)
        req.response_json = {"answer": answer_text.strip()}

    parent_job = db.get(Job, task.parent_job_id) if task.parent_job_id else None
    if parent_job is not None:
        parent_job.phase, parent_job.status = "planning", "running"
    _, role = require_project_role(db, auth, task.project_id, min_role="viewer")
    effective_ctx = page_context or task.page_context_json or {}
    return dispatch_auto_task(db, auth, task, parent_job or Job(id=0), effective_ctx, role)


def apply_plan_change(
    db: Session,
    auth: AuthContext,
    project_id: int,
    task: SuperAgentTask,
    proposal: dict[str, Any],
) -> dict[str, Any]:
    """确认后的计划变更：校验版本号、复合操作、依赖拓扑与不可变节点后生成 v+1 计划。"""
    from app.modules.agents.dag_scheduler import launch_dag_scheduler
    from app.modules.agents.task_control_service import materialize_plan_workers
    from app.modules.agents.task_orchestrator import _create_plan_revision
    from app.modules.agents.task_planner import generate_structured_plan

    revision = _load_revision(db, task)
    if proposal.get("plan_version") is not None and int(proposal["plan_version"]) != task.current_plan_version:
        raise AppError(409, "PLAN_VERSION_CONFLICT", "计划版本已变化，请刷新后再确认变更")
    nodes, edges = apply_composite_dag_operations(db, task=task, revision=revision, proposal=proposal)
    _, role = require_project_role(db, auth, project_id, min_role="tester")
    if proposal["change_kind"] == "revise_goal" and proposal.get("summary"):
        task.goal = str(proposal["summary"])[:4000]
    plan, _ = generate_structured_plan(
        db, auth, task, goal=task.goal, user_role=role, custom_nodes=nodes, custom_edges=edges,
    )
    existing_workers = list(
        db.scalars(
            select(SuperAgentWorkerRun).where(
                SuperAgentWorkerRun.task_id == task.id,
                SuperAgentWorkerRun.plan_version == task.current_plan_version,
            )
        ).all()
    )
    rev_check = validate_plan_revision(existing_workers, plan)
    if not rev_check["valid"]:
        raise AppError(409, "PLAN_REVISION_INVALID", f"计划变更被拒绝：{'；'.join(rev_check['errors'])}")

    revision.status = "superseded"
    created = _create_plan_revision(
        db, task=task, plan=plan, status="confirmed", created_by_role="human", confirmed_by=auth.user_id,
    )
    materialize_plan_workers(
        db, task=task, plan_rev=created, plan=plan, user_id=auth.user_id, previous_version=revision.version_no,
    )
    task.phase, task.status, task.status_reason = "running", "running", "已确认计划变更"
    task.version += 1
    if task.parent_job_id and (parent_job := db.get(Job, task.parent_job_id)):
        parent_job.phase, parent_job.status = "running", "running"
    emit_event(
        db,
        project_id=project_id,
        task_id=task.id,
        session_id=task.session_id,
        job_id=task.parent_job_id,
        event_family="task.plan.updated",
        payload={"task_id": task.id, "plan_version": created.version_no, "change_kind": proposal["change_kind"]},
    )
    db.commit()
    launch_dag_scheduler(task.id, auth)
    return {
        "action": proposal["change_kind"],
        "worker_id": proposal.get("worker_id"),
        "phase": task.phase,
        "plan_version": created.version_no,
    }


def _store_route(task: SuperAgentTask, parent_job: Job, decision: dict[str, Any]) -> None:
    snapshot = dict(task.effective_team_snapshot_json or {})
    snapshot["routing"] = decision
    task.effective_team_snapshot_json = snapshot
    task.status_reason = decision["reason"]
    if parent_job and getattr(parent_job, "id", None):
        parent_job.effective_config_json = {**(parent_job.effective_config_json or {}), "routing": decision}


def _clarify_task(
    db: Session,
    task: SuperAgentTask,
    parent_job: Job,
    reply: dict[str, Any],
    decision: dict[str, Any],
) -> dict[str, Any]:
    """进入持久化 waiting_input 澄清态，等待用户在同一任务和会话中继续补充。"""
    task.phase, task.status = "waiting_input", "waiting_approval"
    task.status_reason = f"等待补充澄清信息：{decision['reason']}"[:500]
    task.clarification_state_json = {
        "pending": True,
        "original_goal": task.goal,
        "question": reply["reply"][:1000],
        "reason": decision["reason"],
        "turn": int((task.clarification_state_json or {}).get("turn") or 0) + 1,
    }
    if parent_job and getattr(parent_job, "id", None):
        parent_job.phase, parent_job.status = "waiting_input", "waiting_approval"
    req = SuperAgentHumanRequest(
        project_id=task.project_id,
        task_id=task.id,
        request_type="missing_input",
        title=f"需要补充澄清信息：{task.title}"[:240],
        prompt=reply["reply"][:2000],
        payload_json={"clarification": True, "reason": decision["reason"]},
        bound_revision=max(task.current_plan_version, 1),
        risk_level="low",
        status="pending",
        requested_by_worker="supervisor",
    )
    db.add(req)
    db.flush()
    emit_event(
        db,
        project_id=task.project_id,
        task_id=task.id,
        session_id=task.session_id,
        job_id=task.parent_job_id,
        event_family="human.input.required",
        payload={"request_id": req.id, "request_type": "missing_input", "title": req.title, "clarification": True},
    )
    db.commit()
    return {"task": task, "plan": None, "supervisor_reply": reply, "human_request_id": req.id}


def _finish_conversation(
    db: Session, task: SuperAgentTask, parent_job: Job, reply: dict[str, Any], decision: dict[str, Any]
) -> dict[str, Any]:
    task.phase, task.status = "completed", "succeeded"
    task.status_reason = "已直接回答，未创建执行节点"
    if parent_job and getattr(parent_job, "id", None):
        parent_job.phase, parent_job.status, parent_job.progress, parent_job.finished_at = (
            "completed",
            "succeeded",
            100,
            datetime.now(UTC),
        )
    emit_event(
        db,
        project_id=task.project_id,
        task_id=task.id,
        session_id=task.session_id,
        job_id=task.parent_job_id,
        event_family="task.completed",
        payload={"task_id": task.id, "phase": "completed", "route": decision["execution_path"]},
    )
    db.commit()
    return {"task": task, "plan": None, "supervisor_reply": reply}


def _enter_pending_plan_confirmation(
    db: Session, *, task: SuperAgentTask, parent_job: Job | None, plan: Any, created_by_role: str, reason: str, risk_level: str
) -> tuple[SuperAgentPlanRevision, SuperAgentHumanRequest]:
    from app.modules.agents.task_orchestrator import _create_plan_revision

    plan_rev = _create_plan_revision(
        db, task=task, plan=plan, status="draft", created_by_role=created_by_role, confirmed_by=None,
    )
    req = SuperAgentHumanRequest(
        project_id=task.project_id, task_id=task.id, request_type="plan_confirm",
        title=f"请确认高风险/受控执行计划 v{plan_rev.version_no}：{task.title}"[:240],
        prompt=f"{reason}。请审阅节点、工具范围与预算后决定批准或拒绝。",
        payload_json={"plan_version": plan_rev.version_no, "nodes": plan_rev.nodes_json, "edges": plan_rev.edges_json},
        bound_revision=plan_rev.version_no, risk_level=risk_level, status="pending", requested_by_worker=created_by_role,
    )
    db.add(req)
    db.flush()
    task.phase, task.status, task.status_reason = "waiting_input", "waiting_approval", f"等待人工确认计划 v{plan_rev.version_no}"
    if parent_job is not None:
        parent_job.phase, parent_job.status = "waiting_input", "waiting_approval"
    emit_event(
        db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, job_id=task.parent_job_id,
        event_family="task.plan.generated",
        payload={"task_id": task.id, "plan_version": plan_rev.version_no, "node_count": len(plan.nodes), "requires_confirmation": True},
    )
    emit_event(
        db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, job_id=task.parent_job_id,
        event_family="human.input.required",
        payload={"request_id": req.id, "request_type": "plan_confirm", "title": req.title, "risk_level": risk_level},
    )
    return plan_rev, req


def _delegate(
    db: Session,
    auth: AuthContext,
    task: SuperAgentTask,
    parent_job: Job,
    decision: dict[str, Any],
    reply: dict[str, Any],
) -> dict[str, Any]:
    from app.modules.agents.dag_scheduler import launch_dag_scheduler
    from app.modules.agents.task_control_service import materialize_plan_workers
    from app.modules.agents.task_orchestrator import _create_plan_revision
    from app.modules.agents.task_planner import generate_structured_plan

    spec = ROLE_TEMPLATES[decision["candidate_role"]]
    _, role = require_project_role(db, auth, task.project_id, min_role="tester")
    node = {
        "node_key": "delegate",
        "title": (decision["normalized_goal"] or task.title)[:80],
        "role_template": spec.key,
        "produces_artifact_type": spec.default_artifact_type,
        "inputs": {"instruction": task.goal},
    }
    plan, _ = generate_structured_plan(db, auth, task, goal=task.goal, user_role=role, custom_nodes=[node])
    if decision.get("requires_plan_confirmation") or any(n.requires_confirmation for n in plan.nodes):
        plan_rev, req = _enter_pending_plan_confirmation(
            db,
            task=task,
            parent_job=parent_job if getattr(parent_job, "id", None) else None,
            plan=plan,
            created_by_role="supervisor",
            reason=decision["reason"],
            risk_level=decision["risk"],
        )
        db.commit()
        return {"task": task, "plan": plan_rev, "supervisor_reply": reply, "human_request_id": req.id}
    created = _create_plan_revision(
        db, task=task, plan=plan, status="confirmed", created_by_role="supervisor", confirmed_by=None,
    )
    materialize_plan_workers(db, task=task, plan_rev=created, plan=plan, user_id=auth.user_id)
    task.phase, task.status, task.status_reason = "running", "running", "已委派一个执行节点"
    if parent_job and getattr(parent_job, "id", None):
        parent_job.phase, parent_job.status = "running", "running"
    db.commit()
    launch_dag_scheduler(task.id, auth)
    return {"task": task, "plan": created, "supervisor_reply": reply}


def _schedule_plan(
    db: Session,
    auth: AuthContext,
    task: SuperAgentTask,
    parent_job: Job,
    decision: dict[str, Any],
    reply: dict[str, Any],
) -> dict[str, Any]:
    """持久化规划作业调度入口（在 F1 接入 Job/RQ 队列，此处先保留安全策略与挂起状态）。"""
    from app.modules.agents.durable_planning import enqueue_durable_plan_job

    return enqueue_durable_plan_job(db, auth, task, parent_job, decision, reply)


def continue_auto_plan(task_id: int, auth: AuthContext) -> None:
    """兼容旧入口：委托给持久化规划执行器。"""
    from app.modules.agents.durable_planning import execute_durable_plan_for_task

    execute_durable_plan_for_task(task_id, auth)


def _load_revision(db: Session, task: SuperAgentTask) -> SuperAgentPlanRevision:
    revision = db.scalar(
        select(SuperAgentPlanRevision).where(
            SuperAgentPlanRevision.task_id == task.id,
            SuperAgentPlanRevision.version_no == task.current_plan_version,
        )
    )
    if revision is None:
        raise AppError(409, "PLAN_NOT_FOUND", "当前没有可变更的计划")
    return revision
