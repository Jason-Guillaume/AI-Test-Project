"""SuperAgent 协作任务编排总控门面（创建、规划确认、动态修订、Supervisor 对话与调度控制）。

底层并发 DAG 波次调度委托 dag_scheduler.py，状态控制与恢复委托 task_control_service.py。
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role, resolve_project_context
from app.core.errors import AppError
from app.modules.agents.context_resolver import resolve_page_context
from app.modules.agents.dag_scheduler import launch_dag_scheduler, wait_all_tasks_idle
from app.modules.agents.event_store import emit_event
from app.modules.agents.models import AgentMessage, AgentSession
from app.modules.agents.plan_validator import StructuredTaskPlan, validate_plan_revision
from app.modules.agents.service import AgentPlatformService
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
from app.modules.agents.task_planner import (
    build_supervisor_status_reply,
    generate_structured_plan,
    run_supervisor_direct_reply,
)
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
) -> tuple[SuperAgentTask, Job, dict[str, Any], dict[str, Any], str]:
    mode = str(body.get("mode") or "execute")
    ctx = resolve_project_context(db, auth, project_id, min_role="viewer" if mode == "direct" else "tester")
    team_id = body.get("team_id")
    team: AgentTeam = (
        TeamGovernanceService.get_team(db, auth, project_id, int(team_id))
        if team_id
        else TeamGovernanceService.ensure_default_team(db, auth, project_id)
    )
    team_snap = snapshot_team_config(db, project_id, team)
    page_ctx = resolve_page_context(db, auth, project_id, body.get("page_context"))
    goal = str(body.get("goal") or body.get("title") or "").strip()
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
            title=str(body.get("title") or goal)[:200], page_context_json=page_ctx,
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
        title=str(body.get("title") or goal)[:240], goal=goal, mode=mode,
        status="running", phase="planning",
        max_concurrency=int(body.get("max_concurrency") or team.max_concurrency),
        token_budget=int(body.get("token_budget") or team.token_budget),
        cost_budget_usd=float(body.get("cost_budget_usd") or team.cost_budget_usd),
        timeout_seconds=int(body.get("timeout_seconds") or team.timeout_seconds),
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
    return task, parent_job, page_ctx, team_snap, ctx.effective_role


class TaskOrchestrator:
    """SuperAgent 协作任务创建、规划确认、动态修订、并发调度与人工协同总控服务。"""

    wait_all_idle = staticmethod(wait_all_tasks_idle)

    @staticmethod
    def create_task(db: Session, auth: AuthContext, project_id: int, body: dict[str, Any]) -> dict[str, Any]:
        task, parent_job, page_ctx, team_snap, eff_role = _setup_task_and_session(db, auth, project_id, body)
        if task.mode == "direct":
            reply = run_supervisor_direct_reply(db, auth, task, page_ctx, task.goal)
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

        plan = generate_structured_plan(
            goal=task.goal, page_context=page_ctx, team_snapshot=team_snap, user_role=eff_role,
            custom_nodes=body.get("nodes"), custom_edges=body.get("edges"),
        )
        if task.mode == "plan_first":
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
        db: Session, auth: AuthContext, project_id: int, task_id: int, *, message: str, page_context: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """后台 Worker 运行期间始终保持非阻塞可对话：汇报真实进度或补充上下文。"""
        task = _load_task_checked(db, auth, project_id, task_id, min_role="viewer")
        if page_context:
            task.page_context_json = resolve_page_context(db, auth, project_id, page_context)
        workers = list(db.scalars(select(SuperAgentWorkerRun).where(SuperAgentWorkerRun.task_id == task.id, SuperAgentWorkerRun.plan_version == task.current_plan_version)).all())
        pending = list(db.scalars(select(SuperAgentHumanRequest).where(SuperAgentHumanRequest.task_id == task.id, SuperAgentHumanRequest.status == "pending")).all())
        artifacts = list(db.scalars(select(SuperAgentArtifact).where(SuperAgentArtifact.task_id == task.id)).all())

        reply = build_supervisor_status_reply(task, workers, pending, artifacts, message)
        db.add(AgentMessage(session_id=task.session_id, role="user", content=message, message_parts_json=[{"kind": "user_prompt", "content": message}]))
        a_msg = AgentMessage(session_id=task.session_id, role="assistant", content=reply, message_parts_json=[{"kind": "text", "content": reply}])
        db.add(a_msg)
        db.flush()
        emit_event(
            db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=task.parent_job_id,
            event_family="session.message.completed", payload={"session_id": task.session_id, "message_id": a_msg.id, "role": "assistant", "content": reply},
        )
        db.commit()
        return {"task_id": task.id, "session_id": task.session_id, "message_id": a_msg.id, "reply": reply, "task_phase": task.phase}

    @staticmethod
    def confirm_plan(
        db: Session, auth: AuthContext, project_id: int, task_id: int, *, plan_version: int | None = None, edited_nodes: list[dict[str, Any]] | None = None, edited_edges: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        task = _load_task_checked(db, auth, project_id, task_id, min_role="tester")
        _, role = require_project_role(db, auth, project_id, min_role="tester")
        target_ver = plan_version or task.current_plan_version
        plan_rev = db.scalar(select(SuperAgentPlanRevision).where(SuperAgentPlanRevision.task_id == task.id, SuperAgentPlanRevision.version_no == target_ver))
        if plan_rev is None:
            raise AppError(404, "PLAN_NOT_FOUND", f"未找到计划版本 v{target_ver}")
        if edited_nodes is not None:
            plan = generate_structured_plan(goal=plan_rev.goal, page_context=task.page_context_json or {}, team_snapshot=task.effective_team_snapshot_json or {}, user_role=role, custom_nodes=edited_nodes, custom_edges=edited_edges)
            plan_rev.status = "superseded"
            plan_rev = _create_plan_revision(db, task=task, plan=plan, status="confirmed", created_by_role="human", confirmed_by=auth.user_id)
        else:
            plan = StructuredTaskPlan(goal=plan_rev.goal, nodes=plan_rev.nodes_json, edges=plan_rev.edges_json)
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
        db: Session, auth: AuthContext, project_id: int, task_id: int, *, goal: str | None = None, nodes: list[dict[str, Any]], edges: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        """生成 v+1 修订计划：校验已开始/已完成节点不可原地篡改，并仅更新/新增未启动节点。"""
        task = _load_task_checked(db, auth, project_id, task_id, min_role="tester")
        _, role = require_project_role(db, auth, project_id, min_role="tester")
        new_plan = generate_structured_plan(
            goal=goal or task.goal, page_context=task.page_context_json or {},
            team_snapshot=task.effective_team_snapshot_json or {}, user_role=role, custom_nodes=nodes, custom_edges=edges,
        )
        existing_workers = list(db.scalars(select(SuperAgentWorkerRun).where(SuperAgentWorkerRun.task_id == task.id, SuperAgentWorkerRun.plan_version == task.current_plan_version)).all())
        rev_check = validate_plan_revision(existing_workers, new_plan)
        if not rev_check["valid"]:
            raise AppError(409, "PLAN_REVISION_INVALID", f"修订计划被拒绝：{'；'.join(rev_check['errors'])}")

        old_rev = db.scalar(select(SuperAgentPlanRevision).where(SuperAgentPlanRevision.task_id == task.id, SuperAgentPlanRevision.version_no == task.current_plan_version))
        if old_rev is not None:
            old_rev.status = "superseded"
        new_rev = _create_plan_revision(db, task=task, plan=new_plan, status="confirmed", created_by_role="human", confirmed_by=auth.user_id)
        materialize_plan_workers(db, task=task, plan_rev=new_rev, plan=new_plan, user_id=auth.user_id)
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
