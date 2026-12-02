"""SuperAgent 协作任务编排总控门面（创建、规划确认、动态修订、Supervisor 对话与调度控制）。

底层并发 DAG 波次调度委托 dag_scheduler.py，状态控制与恢复委托 task_control_service.py。
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role, resolve_project_context
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_text
from app.modules.agents.context_resolver import resolve_page_context
from app.modules.agents.dag_scheduler import launch_dag_scheduler, wait_all_tasks_idle
from app.modules.agents.event_store import emit_event
from app.modules.agents.models import AgentMessage, AgentSession
from app.modules.agents.plan_validator import StructuredTaskPlan, validate_plan_revision
from app.modules.agents.role_runtime import RoleStream, validate_role_model_overrides
from app.modules.agents.service import AgentPlatformService
from app.modules.agents.supervisor_service import run_supervisor_turn, validate_proposal
from app.modules.agents.task_control_service import (
    _load_task_checked,
    cancel_task_state,
    control_worker_state,
    materialize_plan_workers,
    pause_task_state,
    recover_interrupted_tasks_state,
    resume_task_state,
    submit_human_request_state,
)
from app.modules.agents.task_planner import generate_structured_plan
from app.modules.agents.team_service import TeamGovernanceService, snapshot_team_config
from app.modules.agents.workspace_models import (
    AgentTeam,
    SuperAgentArtifact,
    SuperAgentHumanRequest,
    SuperAgentPlanRevision,
    SuperAgentTask,
    SuperAgentWorkerRun,
)
from app.modules.execution.models import Job


def _create_plan_revision(
    db: Session, *, task: SuperAgentTask, plan: StructuredTaskPlan, status: str, created_by_role: str, confirmed_by: int | None = None
) -> SuperAgentPlanRevision:
    next_ver = task.current_plan_version + 1
    rev = SuperAgentPlanRevision(
        task_id=task.id, project_id=task.project_id, version_no=next_ver, goal=plan.goal, status=status,
        nodes_json=[n.model_dump(mode="json") for n in plan.nodes],
        edges_json=[e.model_dump(mode="json") for e in plan.edges],
        created_by_role=created_by_role, confirmed_by=confirmed_by,
        confirmed_at=datetime.now(UTC) if confirmed_by else None,
    )
    db.add(rev)
    db.flush()
    task.current_plan_version = next_ver
    return rev


def _setup_task_and_session(
    db: Session, auth: AuthContext, project_id: int, body: dict[str, Any]
) -> tuple[SuperAgentTask, Job, dict[str, Any], str]:
    mode = str(body.get("mode") or "execute")
    ctx = resolve_project_context(db, auth, project_id, min_role="viewer" if mode == "direct" else "tester")
    team_id = body.get("team_id")
    team: AgentTeam = (
        TeamGovernanceService.get_team(db, auth, project_id, int(team_id))
        if team_id
        else TeamGovernanceService.ensure_default_team(db, auth, project_id)
    )
    if not team.enabled:
        raise AppError(409, "TEAM_DISABLED", "所选协作团队已停用")
    team_snap = snapshot_team_config(db, project_id, team)
    team_snap["requested_role_model_ids"] = validate_role_model_overrides(db, auth, project_id, body.get("role_model_ids") or {})
    page_ctx = resolve_page_context(db, auth, project_id, body.get("page_context"))
    if page_ctx["stale_warning"] and mode != "direct":
        raise AppError(409, "TASK_CONTEXT_STALE", "所选资产版本已变化，请刷新后重新选择")
    goal = redact_sensitive_text(str(body.get("goal") or body.get("title") or "").strip())
    if not goal:
        raise AppError(422, "TASK_GOAL_REQUIRED", "任务目标不能为空")

    session_id = body.get("session_id")
    if session_id:
        sess = db.scalar(select(AgentSession).where(AgentSession.id == int(session_id), AgentSession.project_id == project_id, AgentSession.user_id == auth.user_id))
        if sess is None:
            raise AppError(404, "SESSION_NOT_FOUND", "关联会话不存在")
    else:
        agents = AgentPlatformService.list_agents(db, auth, project_id)
        sess = AgentSession(
            project_id=project_id, user_id=auth.user_id,
            agent_id=team.supervisor_agent_id or (agents[0].id if agents else None),
            title=redact_sensitive_text(str(body.get("title") or goal))[:200], page_context_json=page_ctx,
        )
        db.add(sess)
        db.flush()

    parent_job = Job(
        organization_id=ctx.organization_id, project_id=project_id, job_type="superagent_parent",
        status="running", phase="planning", role_name="supervisor",
        effective_config_json={"team_id": team.id, "team_version": team.version, "mode": mode},
        payload={"goal": goal[:400], "mode": mode}, triggered_by=auth.user_id, started_at=datetime.now(UTC),
    )
    db.add(parent_job)
    db.flush()

    task = SuperAgentTask(
        organization_id=ctx.organization_id, project_id=project_id, session_id=sess.id,
        parent_job_id=parent_job.id, team_id=team.id, created_by=auth.user_id,
        title=redact_sensitive_text(str(body.get("title") or goal))[:240], goal=goal, mode=mode,
        status="running", phase="planning",
        max_concurrency=min(int(body["max_concurrency"]), team.max_concurrency) if body.get("max_concurrency") is not None else team.max_concurrency,
        token_budget=min(int(body["token_budget"]), team.token_budget) if body.get("token_budget") is not None else team.token_budget,
        cost_budget_usd=min(float(body["cost_budget_usd"]), team.cost_budget_usd) if body.get("cost_budget_usd") is not None else team.cost_budget_usd,
        timeout_seconds=min(int(body["timeout_seconds"]), team.timeout_seconds) if body.get("timeout_seconds") is not None else team.timeout_seconds,
        max_rework_rounds=int(team.max_rework_rounds),
        page_context_json=page_ctx, context_refs_json=page_ctx.get("resolved_resources", []),
        effective_team_snapshot_json=team_snap,
    )
    db.add(task)
    db.flush()
    sess.active_task_id = task.id
    emit_event(
        db, project_id=project_id, task_id=task.id, session_id=sess.id, job_id=parent_job.id,
        event_family="task.created", payload={"task_id": task.id, "title": task.title, "mode": mode, "phase": task.phase},
    )
    return task, parent_job, page_ctx, ctx.effective_role


class TaskOrchestrator:
    """SuperAgent 协作任务创建、规划确认、动态修订、并发调度与人工协同总控服务。"""

    wait_all_idle = staticmethod(wait_all_tasks_idle)

    @staticmethod
    def create_task(db: Session, auth: AuthContext, project_id: int, body: dict[str, Any]) -> dict[str, Any]:
        task, parent_job, page_ctx, eff_role = _setup_task_and_session(db, auth, project_id, body)
        if task.mode == "direct":
            reply = run_supervisor_turn(db, auth, task, page_ctx, task.goal)
            task.phase, task.status, task.status_reason = "completed", "succeeded", "Supervisor 直聊完成"
            parent_job.phase, parent_job.status, parent_job.progress, parent_job.finished_at = "completed", "succeeded", 100, datetime.now(UTC)
            emit_event(
                db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=parent_job.id,
                event_family="session.message.completed", payload={"session_id": task.session_id, "message_id": reply["message_id"], "role": "assistant", "content": reply["reply"]},
            )
            emit_event(
                db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=parent_job.id,
                event_family="task.completed", payload={"task_id": task.id, "phase": "completed", "completed_nodes": 0, "total_nodes": 0},
            )
            db.commit()
            return {"task": task, "supervisor_reply": reply, "plan": None}

        plan, planning = generate_structured_plan(
            db, auth, task, goal=task.goal, user_role=eff_role,
            custom_nodes=body.get("nodes"), custom_edges=body.get("edges"),
        )
        task.effective_team_snapshot_json = {**task.effective_team_snapshot_json, "planning": planning}
        if task.mode == "plan_first" or any(node.requires_confirmation for node in plan.nodes):
            plan_rev = _create_plan_revision(db, task=task, plan=plan, status="draft", created_by_role="planner")
            req = SuperAgentHumanRequest(
                project_id=project_id, task_id=task.id, request_type="plan_confirm",
                title=f"请确认执行计划 v{plan_rev.version_no}：{task.title}",
                prompt="请审阅拆解后的执行节点、依赖关系与预算上限，确认后开始并发执行。",
                payload_json={"plan_version": plan_rev.version_no, "nodes": plan_rev.nodes_json, "edges": plan_rev.edges_json},
                bound_revision=plan_rev.version_no, risk_level="low", status="pending", requested_by_worker="planner",
            )
            db.add(req)
            db.flush()
            task.phase, task.status, task.status_reason = "waiting_input", "waiting_approval", "等待人工确认执行计划 v1"
            parent_job.phase, parent_job.status = "waiting_input", "waiting_approval"
            emit_event(db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=parent_job.id, event_family="task.plan.generated", payload={"task_id": task.id, "plan_version": plan_rev.version_no, "node_count": len(plan.nodes)})
            emit_event(db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=parent_job.id, event_family="human.input.required", payload={"request_id": req.id, "request_type": "plan_confirm", "title": req.title})
            db.commit()
            return {"task": task, "plan": plan_rev, "human_request_id": req.id}

        plan_rev = _create_plan_revision(db, task=task, plan=plan, status="confirmed", created_by_role="planner", confirmed_by=auth.user_id)
        materialize_plan_workers(db, task=task, plan_rev=plan_rev, plan=plan, user_id=auth.user_id)
        task.phase, task.status, task.status_reason = "running", "running", "计划已确认，后台并发调度启动"
        parent_job.phase, parent_job.status = "running", "running"
        emit_event(db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=parent_job.id, event_family="task.plan.generated", payload={"task_id": task.id, "plan_version": plan_rev.version_no, "node_count": len(plan.nodes)})
        emit_event(db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=parent_job.id, event_family="task.started", payload={"task_id": task.id, "plan_version": plan_rev.version_no, "phase": "running", "total_nodes": len(plan.nodes)})
        db.commit()
        launch_dag_scheduler(task.id, auth)
        return {"task": task, "plan": plan_rev}

    @staticmethod
    def list_tasks(db: Session, auth: AuthContext, project_id: int, *, phase: str | None = None, limit: int = 50) -> list[SuperAgentTask]:
        _, role = require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(SuperAgentTask).where(SuperAgentTask.project_id == project_id)
        if role != "owner" and not auth.is_admin:
            stmt = stmt.where(SuperAgentTask.created_by == auth.user_id)
        if phase:
            stmt = stmt.where(SuperAgentTask.phase == phase)
        return list(db.scalars(stmt.order_by(SuperAgentTask.id.desc()).limit(min(max(limit, 1), 200))).all())

    @staticmethod
    def get_task_detail(db: Session, auth: AuthContext, project_id: int, task_id: int) -> dict[str, Any]:
        task = _load_task_checked(db, auth, project_id, task_id, min_role="viewer")
        plans = list(db.scalars(select(SuperAgentPlanRevision).where(SuperAgentPlanRevision.task_id == task.id).order_by(SuperAgentPlanRevision.version_no.desc())).all())
        workers = list(db.scalars(select(SuperAgentWorkerRun).where(SuperAgentWorkerRun.task_id == task.id).order_by(SuperAgentWorkerRun.id.asc())).all())
        reqs = list(db.scalars(select(SuperAgentHumanRequest).where(SuperAgentHumanRequest.task_id == task.id).order_by(SuperAgentHumanRequest.id.desc())).all())
        artifacts = list(db.scalars(select(SuperAgentArtifact).where(SuperAgentArtifact.task_id == task.id).order_by(SuperAgentArtifact.id.desc())).all())
        return {"task": task, "plans": plans, "workers": workers, "human_requests": reqs, "artifacts": artifacts}

    @staticmethod
    def chat_with_supervisor(
        db: Session, auth: AuthContext, project_id: int, task_id: int, *, message: str, page_context: dict[str, Any] | None = None, stream: RoleStream | None = None,
    ) -> dict[str, Any]:
        """后台 Worker 运行期间始终保持非阻塞可对话：汇报真实进度或补充上下文。"""
        task = _load_task_checked(db, auth, project_id, task_id, min_role="viewer")
        selected = resolve_page_context(db, auth, project_id, page_context) if page_context else task.page_context_json or {}
        workers = db.scalars(select(SuperAgentWorkerRun).where(
            SuperAgentWorkerRun.task_id == task.id, SuperAgentWorkerRun.plan_version == task.current_plan_version,
        )).all()
        snapshot = {
            "task_id": task.id, "title": task.title, "plan_version": task.current_plan_version,
            "phase": task.phase, "status": task.status,
            "workers": [{"id": row.id, "node_key": row.node_key, "title": row.title, "phase": row.phase} for row in workers],
        }
        reply = run_supervisor_turn(db, auth, task, selected, message, snapshot=snapshot, stream=stream)
        emit_event(
            db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=task.parent_job_id,
            event_family="session.message.completed",
            payload={"session_id": task.session_id, "role": "assistant", "content": reply["reply"], **reply},
        )
        db.commit()
        return {"task_id": task.id, "session_id": task.session_id, "task_phase": task.phase, **reply}

    @staticmethod
    def confirm_chat_action(db: Session, auth: AuthContext, project_id: int, task_id: int, message_id: int) -> dict[str, Any]:
        task = _load_task_checked(db, auth, project_id, task_id, min_role="tester")
        db.refresh(task, with_for_update={"key_share": True})
        message = db.scalar(select(AgentMessage).where(
            AgentMessage.id == message_id, AgentMessage.session_id == task.session_id,
            AgentMessage.job_id == task.parent_job_id, AgentMessage.role == "assistant",
        ).with_for_update())
        detail = (message.structured_output or {}) if message else {}
        if not message or not (proposal := detail.get("proposal")) or task.created_by != auth.user_id:
            raise AppError(404, "ACTION_PROPOSAL_NOT_FOUND", "当前任务的操作提案不存在")
        if (detail.get("action_confirmed") or proposal["plan_version"] != task.current_plan_version
                or message.created_at + timedelta(minutes=15) <= datetime.now(UTC)):
            raise AppError(409, "ACTION_PROPOSAL_STALE", "提案已处理或当前计划已变化")
        action = proposal["action"]
        target = proposal.get("worker_id")
        worker = db.get(SuperAgentWorkerRun, target) if target is not None else None
        if worker and (worker.task_id != task.id or worker.plan_version != task.current_plan_version):
            raise AppError(409, "ACTION_PROPOSAL_STALE", "提案节点已不属于当前计划")
        snapshot = {
            "phase": task.phase, "plan_version": task.current_plan_version,
            "workers": [{"id": worker.id, "phase": worker.phase}] if worker else [],
        }
        if not validate_proposal(action, target, snapshot):
            raise AppError(409, "ACTION_PROPOSAL_STALE", "任务或节点状态已变化，请重新提议操作")
        message.structured_output = {**detail, "action_confirmed": True}
        if target is not None:
            result = TaskOrchestrator.control_worker(db, auth, project_id, task_id, target, action=action)
        else:
            controls = {"pause": TaskOrchestrator.pause_task, "resume": TaskOrchestrator.resume_task, "cancel": TaskOrchestrator.cancel_task}
            result = controls[action](db, auth, project_id, task_id)
        return {"action": action, "worker_id": target, "phase": result.phase}

    @staticmethod
    def confirm_plan(
        db: Session, auth: AuthContext, project_id: int, task_id: int, *, plan_version: int | None = None, edited_nodes: list[dict[str, Any]] | None = None, edited_edges: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        task = _load_task_checked(db, auth, project_id, task_id, min_role="tester")
        db.refresh(task, with_for_update={"key_share": True})
        _, role = require_project_role(db, auth, project_id, min_role="tester")
        target_ver = plan_version or task.current_plan_version
        plan_rev = db.scalar(select(SuperAgentPlanRevision).where(SuperAgentPlanRevision.task_id == task.id, SuperAgentPlanRevision.version_no == target_ver))
        if plan_rev is None:
            raise AppError(404, "PLAN_NOT_FOUND", f"未找到计划版本 v{target_ver}")
        if target_ver != task.current_plan_version:
            raise AppError(409, "PLAN_VERSION_CONFLICT", "计划版本已变化，请刷新后重新确认")
        if plan_rev.status == "confirmed" and edited_nodes is None:
            return {"task": task, "plan": plan_rev}
        if plan_rev.status != "draft" or task.status != "waiting_approval":
            raise AppError(409, "PLAN_NOT_CONFIRMABLE", "当前任务没有可确认的计划")
        if edited_nodes is not None:
            plan, _ = generate_structured_plan(db, auth, task, goal=plan_rev.goal, user_role=role, custom_nodes=edited_nodes, custom_edges=edited_edges)
            plan_rev.status = "superseded"
            plan_rev = _create_plan_revision(db, task=task, plan=plan, status="confirmed", created_by_role="human", confirmed_by=auth.user_id)
        else:
            plan, _ = generate_structured_plan(
                db, auth, task, goal=plan_rev.goal, user_role=role,
                custom_nodes=plan_rev.nodes_json, custom_edges=plan_rev.edges_json,
            )
            plan_rev.status, plan_rev.confirmed_by, plan_rev.confirmed_at = "confirmed", auth.user_id, datetime.now(UTC)

        for req in db.scalars(select(SuperAgentHumanRequest).where(SuperAgentHumanRequest.task_id == task.id, SuperAgentHumanRequest.request_type == "plan_confirm", SuperAgentHumanRequest.status == "pending")).all():
            req.status, req.decided_by, req.decided_at = "approved", auth.user_id, datetime.now(UTC)

        materialize_plan_workers(db, task=task, plan_rev=plan_rev, plan=plan, user_id=auth.user_id)
        task.phase, task.status, task.status_reason = "running", "running", f"计划 v{plan_rev.version_no} 已确认并启动调度"
        if task.parent_job_id:
            pj = db.get(Job, task.parent_job_id)
            if pj:
                pj.phase, pj.status = "running", "running"
        emit_event(db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=task.parent_job_id, event_family="task.started", payload={"task_id": task.id, "plan_version": plan_rev.version_no, "phase": "running", "total_nodes": len(plan.nodes)})
        db.commit()
        launch_dag_scheduler(task.id, auth)
        return {"task": task, "plan": plan_rev}

    @staticmethod
    def revise_plan(
        db: Session, auth: AuthContext, project_id: int, task_id: int, *, goal: str | None = None, nodes: list[dict[str, Any]], edges: list[dict[str, Any]] | None = None, expected_version: int | None = None
    ) -> dict[str, Any]:
        """生成 v+1 修订计划：校验已开始/已完成节点不可原地篡改，并仅更新/新增未启动节点。"""
        task = _load_task_checked(db, auth, project_id, task_id, min_role="tester")
        db.refresh(task, with_for_update={"key_share": True})
        _, role = require_project_role(db, auth, project_id, min_role="tester")
        if expected_version is not None and expected_version != task.current_plan_version:
            raise AppError(409, "PLAN_VERSION_CONFLICT", "计划修订基于过期版本，请先刷新")
        new_plan, _ = generate_structured_plan(
            db, auth, task, goal=goal or task.goal, user_role=role, custom_nodes=nodes, custom_edges=edges,
        )
        existing_workers = list(db.scalars(select(SuperAgentWorkerRun).where(SuperAgentWorkerRun.task_id == task.id, SuperAgentWorkerRun.plan_version == task.current_plan_version)).all())
        rev_check = validate_plan_revision(existing_workers, new_plan)
        if not rev_check["valid"]:
            raise AppError(409, "PLAN_REVISION_INVALID", f"修订计划被拒绝：{'；'.join(rev_check['errors'])}")

        old_rev = db.scalar(select(SuperAgentPlanRevision).where(SuperAgentPlanRevision.task_id == task.id, SuperAgentPlanRevision.version_no == task.current_plan_version))
        if old_rev is not None:
            old_rev.status = "superseded"
        new_rev = _create_plan_revision(db, task=task, plan=new_plan, status="confirmed", created_by_role="human", confirmed_by=auth.user_id)
        materialize_plan_workers(db, task=task, plan_rev=new_rev, plan=new_plan, user_id=auth.user_id, previous_version=old_rev.version_no if old_rev else None)
        if task.phase in {"completed", "partially_failed", "waiting_input"}:
            task.phase, task.status = "running", "running"
        emit_event(db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=task.parent_job_id, event_family="task.plan.updated", payload={"task_id": task.id, "plan_version": new_rev.version_no, **rev_check})
        db.commit()
        if task.phase == "running":
            launch_dag_scheduler(task.id, auth)
        return {"task": task, "plan": new_rev, "revision_impact": rev_check}

    @staticmethod
    def pause_task(db: Session, auth: AuthContext, project_id: int, task_id: int) -> SuperAgentTask:
        return pause_task_state(db, auth, project_id, task_id)

    @staticmethod
    def resume_task(db: Session, auth: AuthContext, project_id: int, task_id: int) -> SuperAgentTask:
        task, should_sched = resume_task_state(db, auth, project_id, task_id)
        if should_sched:
            launch_dag_scheduler(task.id, auth)
        return task

    @staticmethod
    def cancel_task(db: Session, auth: AuthContext, project_id: int, task_id: int) -> SuperAgentTask:
        return cancel_task_state(db, auth, project_id, task_id)

    @staticmethod
    def control_worker(db: Session, auth: AuthContext, project_id: int, task_id: int, worker_id: int, *, action: str) -> SuperAgentWorkerRun:
        worker, should_sched = control_worker_state(db, auth, project_id, task_id, worker_id, action=action)
        if should_sched:
            launch_dag_scheduler(task_id, auth)
        return worker

    @staticmethod
    def list_inbox(
        db: Session, auth: AuthContext, project_id: int, *, task_id: int | None = None, status: str | None = None, request_type: str | None = None
    ) -> list[SuperAgentHumanRequest]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(SuperAgentHumanRequest).where(SuperAgentHumanRequest.project_id == project_id)
        if task_id is not None:
            stmt = stmt.where(SuperAgentHumanRequest.task_id == task_id)
        if status:
            stmt = stmt.where(SuperAgentHumanRequest.status == status)
        if request_type:
            stmt = stmt.where(SuperAgentHumanRequest.request_type == request_type)
        return list(db.scalars(stmt.order_by(SuperAgentHumanRequest.id.desc()).limit(200)).all())

    @staticmethod
    def submit_human_request(
        db: Session, auth: AuthContext, project_id: int, request_id: int, *, decision: str, response_json: dict[str, Any] | None = None, comment: str = ""
    ) -> SuperAgentHumanRequest:
        res = submit_human_request_state(db, auth, project_id, request_id, decision=decision, response_json=response_json, comment=comment)
        if res.get("trigger_confirm_plan"):
            TaskOrchestrator.confirm_plan(db, auth, project_id, res["task_id"], edited_nodes=res.get("edited_nodes"))
        elif res.get("should_schedule"):
            launch_dag_scheduler(res["task_id"], auth)
        return res["request"]

    @staticmethod
    def recover_interrupted_tasks(db: Session, auth: AuthContext, project_id: int, *, task_id: int | None = None) -> dict[str, Any]:
        res = recover_interrupted_tasks_state(db, auth, project_id, task_id=task_id)
        for tid in res.get("tasks_to_schedule", []):
            launch_dag_scheduler(tid, auth)
        return res
