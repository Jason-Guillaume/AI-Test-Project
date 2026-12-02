"""自动路由授权。模型只提出意图，团队、角色和预算由服务器决定。"""
from __future__ import annotations

import logging
import threading
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.agents.event_store import emit_event
from app.modules.agents.plan_validator import ROLE_TEMPLATES
from app.modules.agents.workspace_models import SuperAgentPlanRevision, SuperAgentTask, SuperAgentWorkerRun
from app.modules.execution.models import Job

logger = logging.getLogger(__name__)
_ROUTES = {"answer": "answer", "task_query": "answer", "clarify": "clarify", "delegate": "delegate", "plan": "plan", "task_control": "answer"}


def find_idempotent_task(db: Session, project_id: int, key: str | None) -> dict[str, Any] | None:
    if not key:
        return None
    job = db.scalar(select(Job).where(Job.idempotency_key == f"sa:{project_id}:{key}"[:120], Job.project_id == project_id))
    task = db.scalar(select(SuperAgentTask).where(SuperAgentTask.parent_job_id == job.id, SuperAgentTask.project_id == project_id)) if job else None
    if task is None:
        return None
    plan = db.scalar(select(SuperAgentPlanRevision).where(
        SuperAgentPlanRevision.task_id == task.id, SuperAgentPlanRevision.version_no == task.current_plan_version,
    ))
    return {"task": task, "plan": plan, "idempotent_reused": True}


def authorize_route(output: Any, *, user_role: str, stale: bool) -> dict[str, Any]:
    """把模型提案收成服务器可执行的路径。关键词不参与判断。"""
    proposed = output.execution_path or _ROUTES.get(output.intent, "clarify")
    role = output.candidate_role if output.candidate_role in ROLE_TEMPLATES else ""
    risk = output.risk if output.risk in {"low", "medium", "high"} else "medium"
    reason = "已按权限接受模型建议"
    if user_role == "viewer" and proposed in {"delegate", "plan"}:
        proposed, reason = "clarify", "当前角色只能获得说明，不能发起执行"
    elif stale and proposed in {"delegate", "plan"}:
        proposed, reason = "clarify", "所选资产已变化，请刷新后再执行"
    elif proposed == "delegate" and not role:
        proposed, reason = "clarify", "模型没有给出可授权的执行角色"
    elif proposed == "delegate" and risk == "high":
        proposed, reason = "plan", "高风险执行改为计划确认"
    return {
        "execution_path": proposed, "normalized_goal": (output.normalized_goal or "").strip(),
        "candidate_role": role, "risk": risk, "complexity": output.complexity or "low",
        "reason": reason, "model_intent": output.intent,
    }


def build_change_proposal(output: Any, snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
    if output.change_kind == "none" or not snapshot:
        return None
    summary = output.change_summary or output.reply[:240]
    return {
        "kind": "plan_change", "change_kind": output.change_kind, "action": output.action,
        "worker_id": output.worker_id, "target_node_key": output.target_node_key, "summary": summary,
        "plan_version": snapshot["plan_version"], "candidate_role": output.candidate_role, "risk": output.risk,
        "requires_confirmation": True, "preview": {"summary": summary, "risk": output.risk, "target_node_key": output.target_node_key},
    }


def dispatch_auto_task(
    db: Session, auth: AuthContext, task: SuperAgentTask, parent_job: Job, page_context: dict[str, Any], user_role: str,
) -> dict[str, Any]:
    """先保存本轮路由，再按授权结果回答、委派或后台规划。"""
    from app.modules.agents.supervisor_service import run_supervisor_turn

    reply = run_supervisor_turn(db, auth, task, page_context, task.goal)
    decision = reply["routing"]
    _store_route(task, parent_job, decision)
    if decision["execution_path"] == "delegate":
        return _delegate(db, auth, task, parent_job, decision, reply)
    if decision["execution_path"] == "plan":
        return _schedule_plan(db, auth, task, parent_job, reply)
    return _finish_conversation(db, task, parent_job, reply, decision)


def apply_plan_change(db: Session, auth: AuthContext, project_id: int, task: SuperAgentTask, proposal: dict[str, Any]) -> dict[str, Any]:
    """确认后的计划变更只追加或修改未完成节点。"""
    from app.modules.agents.dag_scheduler import launch_dag_scheduler
    from app.modules.agents.task_control_service import materialize_plan_workers
    from app.modules.agents.task_orchestrator import _create_plan_revision
    from app.modules.agents.task_planner import generate_structured_plan

    revision = _load_revision(db, task)
    nodes = _changed_nodes(db, task, revision, proposal)
    _, role = require_project_role(db, auth, project_id, min_role="tester")
    if proposal["change_kind"] == "revise_goal" and proposal.get("summary"):
        task.goal = str(proposal["summary"])[:4000]
    plan, _ = generate_structured_plan(
        db, auth, task, goal=task.goal, user_role=role, custom_nodes=nodes, custom_edges=list(revision.edges_json or []),
    )
    revision.status = "superseded"
    created = _create_plan_revision(db, task=task, plan=plan, status="confirmed", created_by_role="human", confirmed_by=auth.user_id)
    materialize_plan_workers(db, task=task, plan_rev=created, plan=plan, user_id=auth.user_id, previous_version=revision.version_no)
    task.phase, task.status, task.status_reason = "running", "running", "已确认计划变更"
    emit_event(db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=task.parent_job_id,
               event_family="task.plan.updated", payload={"task_id": task.id, "plan_version": created.version_no, "change_kind": proposal["change_kind"]})
    db.commit()
    launch_dag_scheduler(task.id, auth)
    return {"action": proposal["change_kind"], "worker_id": proposal.get("worker_id"), "phase": task.phase, "plan_version": created.version_no}


def _store_route(task: SuperAgentTask, parent_job: Job, decision: dict[str, Any]) -> None:
    snapshot = dict(task.effective_team_snapshot_json or {})
    snapshot["routing"] = decision
    task.effective_team_snapshot_json = snapshot
    task.status_reason = decision["reason"]
    parent_job.effective_config_json = {**(parent_job.effective_config_json or {}), "routing": decision}


def _finish_conversation(db: Session, task: SuperAgentTask, parent_job: Job, reply: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any]:
    from datetime import UTC, datetime

    task.phase, task.status = "completed", "succeeded"
    task.status_reason = "已澄清问题，未创建执行节点" if decision["execution_path"] == "clarify" else "已直接回答，未创建执行节点"
    parent_job.phase, parent_job.status, parent_job.progress, parent_job.finished_at = "completed", "succeeded", 100, datetime.now(UTC)
    emit_event(db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, job_id=parent_job.id,
               event_family="task.completed", payload={"task_id": task.id, "phase": "completed", "route": decision["execution_path"]})
    db.commit()
    return {"task": task, "plan": None, "supervisor_reply": reply}


def _delegate(db: Session, auth: AuthContext, task: SuperAgentTask, parent_job: Job, decision: dict[str, Any], reply: dict[str, Any]) -> dict[str, Any]:
    from app.modules.agents.dag_scheduler import launch_dag_scheduler
    from app.modules.agents.task_control_service import materialize_plan_workers
    from app.modules.agents.task_orchestrator import _create_plan_revision
    from app.modules.agents.task_planner import generate_structured_plan

    spec = ROLE_TEMPLATES[decision["candidate_role"]]
    _, role = require_project_role(db, auth, task.project_id, min_role="tester")
    node = {"node_key": "delegate", "title": (decision["normalized_goal"] or task.title)[:80], "role_template": spec.key,
            "produces_artifact_type": spec.default_artifact_type, "inputs": {"instruction": task.goal}}
    plan, _ = generate_structured_plan(db, auth, task, goal=task.goal, user_role=role, custom_nodes=[node])
    created = _create_plan_revision(db, task=task, plan=plan, status="confirmed", created_by_role="supervisor", confirmed_by=auth.user_id)
    materialize_plan_workers(db, task=task, plan_rev=created, plan=plan, user_id=auth.user_id)
    task.phase, task.status, task.status_reason = "running", "running", "已委派一个执行节点"
    parent_job.phase, parent_job.status = "running", "running"
    db.commit()
    launch_dag_scheduler(task.id, auth)
    return {"task": task, "plan": created, "supervisor_reply": reply}


def _schedule_plan(db: Session, auth: AuthContext, task: SuperAgentTask, parent_job: Job, reply: dict[str, Any]) -> dict[str, Any]:
    task.phase, task.status, task.status_reason = "planning", "running", "已接受目标，正在后台规划"
    parent_job.phase, parent_job.status = "planning", "running"
    emit_event(db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, job_id=parent_job.id,
               event_family="task.created", payload={"task_id": task.id, "route": "plan"})
    db.commit()
    auth_copy = AuthContext(user_id=auth.user_id, username=auth.username, is_admin=auth.is_admin)
    threading.Thread(target=continue_auto_plan, args=(task.id, auth_copy), name=f"sa-plan-{task.id}", daemon=True).start()
    return {"task": task, "plan": None, "supervisor_reply": reply}


def continue_auto_plan(task_id: int, auth: AuthContext) -> None:
    """强规划在请求返回后运行，失败会留下可观察状态。"""
    from app.modules.agents.dag_scheduler import launch_dag_scheduler
    from app.modules.agents.task_control_service import materialize_plan_workers
    from app.modules.agents.task_orchestrator import _create_plan_revision
    from app.modules.agents.task_planner import generate_structured_plan

    with SessionLocal() as db:
        task = db.get(SuperAgentTask, task_id)
        if task is None:
            return
        try:
            _, role = require_project_role(db, auth, task.project_id, min_role="tester")
            plan, _ = generate_structured_plan(db, auth, task, goal=task.goal, user_role=role)
            created = _create_plan_revision(db, task=task, plan=plan, status="confirmed", created_by_role="planner", confirmed_by=auth.user_id)
            materialize_plan_workers(db, task=task, plan_rev=created, plan=plan, user_id=auth.user_id)
            task.phase, task.status = "running", "running"
            db.commit()
            launch_dag_scheduler(task.id, auth)
        except Exception as exc:  # noqa: BLE001
            logger.exception("自动规划失败")
            db.rollback()
            failed = db.get(SuperAgentTask, task_id)
            if failed is not None:
                failed.phase, failed.status, failed.status_reason = "failed", "failed", f"自动规划失败：{exc}"[:500]
                db.commit()


def _load_revision(db: Session, task: SuperAgentTask) -> SuperAgentPlanRevision:
    revision = db.scalar(select(SuperAgentPlanRevision).where(
        SuperAgentPlanRevision.task_id == task.id, SuperAgentPlanRevision.version_no == task.current_plan_version,
    ))
    if revision is None:
        raise AppError(409, "PLAN_NOT_FOUND", "当前没有可变更的计划")
    return revision


def _changed_nodes(db: Session, task: SuperAgentTask, revision: SuperAgentPlanRevision, proposal: dict[str, Any]) -> list[dict[str, Any]]:
    nodes = [dict(item) for item in revision.nodes_json or []]
    if proposal["change_kind"] == "revise_goal":
        return nodes
    role = proposal.get("candidate_role")
    if role not in ROLE_TEMPLATES:
        raise AppError(422, "PLAN_CHANGE_INVALID", "变更提案没有可授权的角色")
    key = str(proposal.get("target_node_key") or "added_analysis")
    completed = set(db.scalars(select(SuperAgentWorkerRun.node_key).where(
        SuperAgentWorkerRun.task_id == task.id, SuperAgentWorkerRun.plan_version == task.current_plan_version,
        SuperAgentWorkerRun.phase == "completed",
    )).all())
    if key in completed:
        raise AppError(409, "PLAN_CHANGE_CONFLICT", "不能改写已完成节点")
    if proposal["change_kind"] == "update_pending_node":
        if not any(node.get("node_key") == key for node in nodes):
            raise AppError(404, "PLAN_NODE_NOT_FOUND", "待更新节点不存在")
        return [{**node, "title": str(proposal.get("summary") or node["title"])[:200]} if node.get("node_key") == key else node for node in nodes]
    if any(node.get("node_key") == key for node in nodes):
        raise AppError(409, "PLAN_CHANGE_CONFLICT", "目标节点已存在")
    nodes.append({"node_key": key, "title": str(proposal.get("summary") or "新增分析")[:80], "role_template": role, "depends_on": []})
    return nodes
