"""AgentTeam、Agent/Skill 版本与增强治理、Tool 调试与 AI Trace 查询 REST 子路由。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context, require_project_role
from app.core.errors import AppError
from app.modules.agents.model_center import ModelCenterService
from app.modules.agents.models import AgentConfig, AgentSession, ToolExecutionLog
from app.modules.agents.runtime import run_agent_turn
from app.modules.agents.schemas import AgentConfigOut, AgentSkillOut
from app.modules.agents.team_service import TeamGovernanceService
from app.modules.agents.tool_registry import PLATFORM_TOOLS, execute_platform_tool
from app.modules.agents.workspace_models import SuperAgentEvent, SuperAgentWorkerRun
from app.modules.agents.workspace_schemas import (
    AgentDebugRequest,
    AgentTeamCreate,
    AgentTeamOut,
    AgentTeamUpdate,
    ConfigRevisionOut,
    CopyResourceRequest,
    PublishRevisionRequest,
    ToggleRequest,
    ToolDebugRequest,
)

team_router = APIRouter()


# ─── AgentTeam 治理 ──────────────────────────────────────────────────────────


@team_router.get("/projects/{project_id}/teams", response_model=list[AgentTeamOut])
def list_teams(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[AgentTeamOut]:
    return [AgentTeamOut.model_validate(t) for t in TeamGovernanceService.list_teams(db, auth, project_id)]


@team_router.post("/projects/{project_id}/teams", response_model=AgentTeamOut, status_code=status.HTTP_201_CREATED)
def create_team(
    project_id: int,
    body: AgentTeamCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AgentTeamOut:
    return AgentTeamOut.model_validate(TeamGovernanceService.create_team(db, auth, project_id, body.model_dump()))


@team_router.get("/projects/{project_id}/teams/{team_id}", response_model=AgentTeamOut)
def get_team(
    project_id: int, team_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> AgentTeamOut:
    return AgentTeamOut.model_validate(TeamGovernanceService.get_team(db, auth, project_id, team_id))


@team_router.patch("/projects/{project_id}/teams/{team_id}", response_model=AgentTeamOut)
def update_team(
    project_id: int,
    team_id: int,
    body: AgentTeamUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AgentTeamOut:
    return AgentTeamOut.model_validate(
        TeamGovernanceService.update_team(db, auth, project_id, team_id, body.model_dump(exclude_unset=True))
    )


@team_router.delete("/projects/{project_id}/teams/{team_id}")
def delete_team(
    project_id: int, team_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return TeamGovernanceService.soft_delete_team(db, auth, project_id, team_id)


@team_router.post("/projects/{project_id}/teams/{team_id}/copy", response_model=AgentTeamOut, status_code=status.HTTP_201_CREATED)
def copy_team(
    project_id: int,
    team_id: int,
    body: CopyResourceRequest | None = None,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AgentTeamOut:
    return AgentTeamOut.model_validate(
        TeamGovernanceService.copy_team(db, auth, project_id, team_id, new_name=body.name if body else None)
    )


@team_router.post("/projects/{project_id}/teams/{team_id}/toggle", response_model=AgentTeamOut)
def toggle_team(
    project_id: int,
    team_id: int,
    body: ToggleRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AgentTeamOut:
    return AgentTeamOut.model_validate(
        TeamGovernanceService.toggle_team(db, auth, project_id, team_id, enabled=body.enabled)
    )


@team_router.post("/projects/{project_id}/teams/{team_id}/validate")
def validate_team(
    project_id: int, team_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return TeamGovernanceService.validate_team(db, auth, project_id, team_id)


@team_router.get("/projects/{project_id}/teams/{team_id}/references")
def get_team_references(
    project_id: int, team_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return TeamGovernanceService.get_team_references(db, auth, project_id, team_id)


@team_router.get("/projects/{project_id}/teams/{team_id}/revisions", response_model=list[ConfigRevisionOut])
def list_team_revisions(
    project_id: int, team_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[ConfigRevisionOut]:
    return [ConfigRevisionOut.model_validate(r) for r in TeamGovernanceService.list_revisions(db, auth, project_id, team_id)]


@team_router.post("/projects/{project_id}/teams/{team_id}/revisions", response_model=ConfigRevisionOut, status_code=status.HTTP_201_CREATED)
def publish_team_revision(
    project_id: int,
    team_id: int,
    body: PublishRevisionRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ConfigRevisionOut:
    return ConfigRevisionOut.model_validate(
        TeamGovernanceService.publish_revision(db, auth, project_id, team_id, change_note=body.change_note)
    )


@team_router.post("/projects/{project_id}/teams/{team_id}/rollback/{rev}", response_model=AgentTeamOut)
def rollback_team(
    project_id: int,
    team_id: int,
    rev: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AgentTeamOut:
    return AgentTeamOut.model_validate(TeamGovernanceService.rollback_revision(db, auth, project_id, team_id, rev))


# ─── Agent / Skill / Tool / Trace 增强治理 ───────────────────────────────────


@team_router.post("/projects/{project_id}/agents/{agent_id}/copy", response_model=AgentConfigOut, status_code=status.HTTP_201_CREATED)
def copy_agent(
    project_id: int,
    agent_id: int,
    body: CopyResourceRequest | None = None,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AgentConfigOut:
    return AgentConfigOut.model_validate(
        TeamGovernanceService.copy_agent(db, auth, project_id, agent_id, new_name=body.name if body else None)
    )


@team_router.delete("/projects/{project_id}/agents/{agent_id}")
def delete_agent(
    project_id: int, agent_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return TeamGovernanceService.soft_delete_agent(db, auth, project_id, agent_id)


@team_router.get("/projects/{project_id}/agents/{agent_id}/references")
def get_agent_references(
    project_id: int, agent_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return TeamGovernanceService.get_agent_references(db, auth, project_id, agent_id)


@team_router.get("/projects/{project_id}/agents/{agent_id}/revisions", response_model=list[ConfigRevisionOut])
def list_agent_revisions(
    project_id: int, agent_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[ConfigRevisionOut]:
    rows = TeamGovernanceService.list_config_revisions(db, auth, project_id, "agent", agent_id)
    return [ConfigRevisionOut.model_validate(r) for r in rows]


@team_router.post("/projects/{project_id}/agents/{agent_id}/revisions", response_model=ConfigRevisionOut, status_code=status.HTTP_201_CREATED)
def publish_agent_revision(
    project_id: int,
    agent_id: int,
    body: PublishRevisionRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ConfigRevisionOut:
    rev = TeamGovernanceService.publish_config_revision(db, auth, project_id, "agent", agent_id, change_note=body.change_note)
    return ConfigRevisionOut.model_validate(rev)


@team_router.post("/projects/{project_id}/agents/{agent_id}/rollback/{rev}", response_model=AgentConfigOut)
def rollback_agent(
    project_id: int,
    agent_id: int,
    rev: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AgentConfigOut:
    return AgentConfigOut.model_validate(
        TeamGovernanceService.rollback_config_revision(db, auth, project_id, "agent", agent_id, rev)
    )


@team_router.get("/projects/{project_id}/skills/{skill_id}/revisions", response_model=list[ConfigRevisionOut])
def list_skill_revisions(
    project_id: int, skill_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[ConfigRevisionOut]:
    rows = TeamGovernanceService.list_config_revisions(db, auth, project_id, "skill", skill_id)
    return [ConfigRevisionOut.model_validate(r) for r in rows]


@team_router.post("/projects/{project_id}/skills/{skill_id}/revisions", response_model=ConfigRevisionOut, status_code=status.HTTP_201_CREATED)
def publish_skill_revision(
    project_id: int,
    skill_id: int,
    body: PublishRevisionRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ConfigRevisionOut:
    rev = TeamGovernanceService.publish_config_revision(db, auth, project_id, "skill", skill_id, change_note=body.change_note)
    return ConfigRevisionOut.model_validate(rev)


@team_router.post("/projects/{project_id}/skills/{skill_id}/rollback/{rev}", response_model=AgentSkillOut)
def rollback_skill(
    project_id: int,
    skill_id: int,
    rev: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AgentSkillOut:
    return AgentSkillOut.model_validate(
        TeamGovernanceService.rollback_config_revision(db, auth, project_id, "skill", skill_id, rev)
    )


@team_router.post("/projects/{project_id}/agents/{agent_id}/debug")
async def debug_agent(
    project_id: int,
    agent_id: int,
    body: AgentDebugRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """受控调试指定 Agent 配置（通过唯一 Pydantic AI Runtime 执行单轮沙箱对话）。"""
    org_id, role = require_project_role(db, auth, project_id, min_role="tester")
    cfg = db.scalar(
        select(AgentConfig).where(AgentConfig.id == agent_id, AgentConfig.project_id == project_id, AgentConfig.deleted_at.is_(None))
    )
    if cfg is None:
        raise AppError(404, "AGENT_NOT_FOUND", "Agent 配置不存在")
    sess = AgentSession(project_id=project_id, user_id=auth.user_id, agent_id=cfg.id, title=f"[调试] {cfg.name}")
    db.add(sess)
    db.flush()
    model_chain = ModelCenterService.resolve_model_chain(
        db, org_id, explicit_model_id=body.model_id, agent_default_model_id=cfg.default_model_id
    )
    res = await run_agent_turn(
        db, auth=auth, organization_id=org_id, project_id=project_id, user_project_role=role,
        session=sess, agent_cfg=cfg, model_chain=model_chain, user_message=body.message,
        load_skill_slugs=body.load_skill_slugs,
    )
    return {"agent_id": cfg.id, **res}


@team_router.post("/projects/{project_id}/tools/{tool_name}/debug")
def debug_tool(
    project_id: int,
    tool_name: str,
    body: ToolDebugRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """受控调试平台内置工具：只读工具 tester 可调试，有副作用工具仅限项目维护者/管理员。"""
    _, role = require_project_role(db, auth, project_id, min_role="tester")
    spec = PLATFORM_TOOLS.get(tool_name)
    if spec is None:
        raise AppError(404, "TOOL_NOT_FOUND", f"平台工具 {tool_name} 不存在")
    if spec.has_side_effects and role != "owner" and not auth.is_admin:
        raise AppError(403, "TOOL_DEBUG_SIDE_EFFECT_DENIED", f"工具 {tool_name} 具有副作用，仅项目维护者或平台管理员可直接调试")
    res = execute_platform_tool(db, auth, project_id, tool_name, body.args)
    db.commit()
    return {"tool_name": tool_name, "has_side_effects": spec.has_side_effects, "result": res}


@team_router.get("/projects/{project_id}/ai-traces")
def list_ai_traces(
    project_id: int,
    task_id: int | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """查询项目级 AI 执行 Trace、Worker 实际模型/Token/成本明细与工具审计日志。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    w_stmt = select(SuperAgentWorkerRun).where(SuperAgentWorkerRun.project_id == project_id)
    e_stmt = select(SuperAgentEvent).where(SuperAgentEvent.project_id == project_id)
    if task_id is not None:
        w_stmt = w_stmt.where(SuperAgentWorkerRun.task_id == task_id)
        e_stmt = e_stmt.where(SuperAgentEvent.task_id == task_id)
    workers = db.scalars(w_stmt.order_by(SuperAgentWorkerRun.id.desc()).limit(limit)).all()
    events = db.scalars(e_stmt.order_by(SuperAgentEvent.id.desc()).limit(limit)).all()
    tool_logs = db.scalars(
        select(ToolExecutionLog).where(ToolExecutionLog.project_id == project_id).order_by(ToolExecutionLog.id.desc()).limit(limit)
    ).all()
    return {
        "project_id": project_id,
        "workers": [
            {
                "worker_run_id": w.id, "task_id": w.task_id, "node_key": w.node_key,
                "role_template": w.role_template, "phase": w.phase, "attempt_no": w.attempt_no,
                "actual_model_name": w.actual_model_name, "actual_provider": w.actual_provider,
                "usage": w.usage_json, "tool_calls_count": w.tool_calls_count,
                "started_at": w.started_at.isoformat() if w.started_at else None,
                "finished_at": w.finished_at.isoformat() if w.finished_at else None,
            }
            for w in workers
        ],
        "events": [
            {"id": e.id, "task_id": e.task_id, "worker_run_id": e.worker_run_id, "event_family": e.event_family, "trace_id": e.trace_id, "payload": e.payload_json, "created_at": e.created_at.isoformat()}
            for e in events
        ],
        "tool_logs": [
            {"id": t.id, "tool_name": t.tool_name, "tool_source": t.tool_source, "status": t.status, "duration_ms": t.duration_ms, "trace_id": t.trace_id, "created_at": t.created_at.isoformat()}
            for t in tool_logs
        ],
    }
