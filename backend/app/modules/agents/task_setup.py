"""SuperAgent 任务初始化、会话绑定与版本化计划修订落库辅助模块。"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, resolve_project_context
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_text
from app.modules.agents.context_resolver import resolve_page_context
from app.modules.agents.event_store import emit_event
from app.modules.agents.idempotency_policy import compute_request_fingerprint, save_scoped_idempotency
from app.modules.agents.models import AgentSession
from app.modules.agents.plan_validator import StructuredTaskPlan
from app.modules.agents.role_runtime import validate_role_model_overrides
from app.modules.agents.service import AgentPlatformService
from app.modules.agents.team_service import TeamGovernanceService, snapshot_team_config
from app.modules.agents.workspace_models import AgentTeam, SuperAgentPlanRevision, SuperAgentTask
from app.modules.execution.models import Job


def create_plan_revision(
    db: Session,
    *,
    task: SuperAgentTask,
    plan: StructuredTaskPlan,
    status: str,
    created_by_role: str,
    confirmed_by: int | None = None,
    planning_job_id: int | None = None,
    attempt_no: int = 1,
    input_snapshot: dict[str, Any] | None = None,
) -> SuperAgentPlanRevision:
    next_ver = task.current_plan_version + 1
    rev = SuperAgentPlanRevision(
        task_id=task.id,
        project_id=task.project_id,
        version_no=next_ver,
        goal=plan.goal,
        status=status,
        nodes_json=[n.model_dump(mode="json") for n in plan.nodes],
        edges_json=[e.model_dump(mode="json") for e in plan.edges],
        created_by_role=created_by_role,
        confirmed_by=confirmed_by,
        confirmed_at=datetime.now(UTC) if confirmed_by else None,
        correlation_id=task.correlation_id or "",
        planning_job_id=planning_job_id,
        attempt_no=attempt_no,
        input_snapshot_json=input_snapshot or {},
    )
    db.add(rev)
    db.flush()
    task.current_plan_version = next_ver
    return rev


def _resolve_or_create_session(
    db: Session, auth: AuthContext, project_id: int, team: AgentTeam, body: dict[str, Any], goal: str, page_ctx: dict[str, Any]
) -> AgentSession:
    session_id = body.get("session_id")
    if session_id:
        sess = db.scalar(
            select(AgentSession).where(
                AgentSession.id == int(session_id), AgentSession.project_id == project_id, AgentSession.user_id == auth.user_id,
            )
        )
        if sess is None:
            raise AppError(404, "SESSION_NOT_FOUND", "关联会话不存在")
        return sess
    agents = AgentPlatformService.list_agents(db, auth, project_id)
    sess = AgentSession(
        project_id=project_id, user_id=auth.user_id,
        agent_id=team.supervisor_agent_id or (agents[0].id if agents else None),
        title=redact_sensitive_text(str(body.get("title") or goal))[:200], page_context_json=page_ctx,
    )
    db.add(sess)
    db.flush()
    return sess


def setup_task_and_session(
    db: Session, auth: AuthContext, project_id: int, body: dict[str, Any]
) -> tuple[SuperAgentTask, Job, dict[str, Any], str]:
    mode = str(body.get("mode") or "execute")
    ctx = resolve_project_context(db, auth, project_id, min_role="viewer" if mode in {"direct", "auto"} else "tester")
    team_id = body.get("team_id")
    team: AgentTeam = (
        TeamGovernanceService.get_team(db, auth, project_id, int(team_id))
        if team_id else TeamGovernanceService.ensure_default_team(db, auth, project_id)
    )
    if not team.enabled:
        raise AppError(409, "TEAM_DISABLED", "所选协作团队已停用")
    team_snap = snapshot_team_config(db, project_id, team)
    team_snap["requested_role_model_ids"] = validate_role_model_overrides(db, auth, project_id, body.get("role_model_ids") or {})
    if body.get("cost_budget_usd") is not None or bool((team.approval_rules_json or {}).get("strict_cost_limit")):
        team_snap["strict_cost_limit"] = True
    page_ctx = resolve_page_context(db, auth, project_id, body.get("page_context"))
    if page_ctx["stale_warning"] and mode not in {"direct", "auto"}:
        raise AppError(409, "TASK_CONTEXT_STALE", "所选资产版本已变化，请刷新后重新选择")
    goal = redact_sensitive_text(str(body.get("goal") or body.get("title") or "").strip())
    if not goal:
        raise AppError(422, "TASK_GOAL_REQUIRED", "任务目标不能为空")

    sess = _resolve_or_create_session(db, auth, project_id, team, body, goal, page_ctx)
    correlation_id = uuid.uuid4().hex
    parent_job = Job(
        organization_id=ctx.organization_id, project_id=project_id, job_type="superagent_parent",
        status="running", phase="planning", role_name="supervisor",
        effective_config_json={"team_id": team.id, "team_version": team.version, "mode": mode, "correlation_id": correlation_id},
        payload={"goal": goal[:400], "mode": mode, "correlation_id": correlation_id},
        triggered_by=auth.user_id, started_at=datetime.now(UTC),
    )
    db.add(parent_job)
    db.flush()

    task = SuperAgentTask(
        organization_id=ctx.organization_id, project_id=project_id, session_id=sess.id, parent_job_id=parent_job.id,
        team_id=team.id, created_by=auth.user_id, title=redact_sensitive_text(str(body.get("title") or goal))[:240],
        goal=goal, mode=mode, status="running", phase="planning", correlation_id=correlation_id,
        max_concurrency=min(int(body["max_concurrency"]), team.max_concurrency) if body.get("max_concurrency") is not None else team.max_concurrency,
        token_budget=min(int(body["token_budget"]), team.token_budget) if body.get("token_budget") is not None else team.token_budget,
        cost_budget_usd=min(float(body["cost_budget_usd"]), team.cost_budget_usd) if body.get("cost_budget_usd") is not None else team.cost_budget_usd,
        timeout_seconds=min(int(body["timeout_seconds"]), team.timeout_seconds) if body.get("timeout_seconds") is not None else team.timeout_seconds,
        max_rework_rounds=int(team.max_rework_rounds), page_context_json=page_ctx,
        context_refs_json=page_ctx.get("resolved_resources", []), effective_team_snapshot_json=team_snap,
    )
    db.add(task)
    db.flush()
    if body.get("idempotency_key"):
        save_scoped_idempotency(
            db, project_id=project_id, actor_user_id=auth.user_id, operation="superagent.task.create",
            key=body.get("idempotency_key"), fingerprint=compute_request_fingerprint("superagent.task.create", body),
            resource_type="task", resource_id=task.id,
        )
    sess.active_task_id = task.id
    emit_event(
        db, project_id=project_id, task_id=task.id, session_id=sess.id, job_id=parent_job.id,
        event_family="task.created", payload={"task_id": task.id, "title": task.title, "mode": mode, "phase": task.phase},
    )
    return task, parent_job, page_ctx, ctx.effective_role
