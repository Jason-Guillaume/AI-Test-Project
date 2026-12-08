"""AgentTeam 全生命周期、运行期不可变团队快照与受控软删除服务。

Agent/Skill 复制、删除与统一三类资源版本快照委托 config_revision_service 并在本模块向后兼容导出。
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.agents.config_revision_service import (
    TEAM_SNAPSHOT_FIELDS,
    copy_agent,
    extract_snapshot,
    list_config_revisions,
    publish_config_revision,
    rollback_config_revision,
    soft_delete_agent,
    write_config_revision,
)
from app.modules.agents.event_store import TERMINAL_TASK_PHASES
from app.modules.agents.model_center import ModelCenterService
from app.modules.agents.models import AgentConfig, AgentSession, AgentSkill, McpServer, ModelConfig
from app.modules.agents.service import AgentPlatformService
from app.modules.agents.tool_registry import PLATFORM_TOOLS
from app.modules.agents.workspace_models import AgentConfigRevision, AgentTeam, SuperAgentTask, SuperAgentWorkerRun
from app.modules.knowledge.models import KnowledgeBase
from app.modules.system.service import record_audit


def _clear_default_teams(db: Session, project_id: int, exclude_id: int | None = None) -> None:
    stmt = select(AgentTeam).where(
        AgentTeam.project_id == project_id, AgentTeam.deleted_at.is_(None), AgentTeam.is_default.is_(True)
    )
    if exclude_id is not None:
        stmt = stmt.where(AgentTeam.id != exclude_id)
    for item in db.scalars(stmt).all():
        item.is_default = False


def snapshot_team_config(db: Session, project_id: int, team: AgentTeam) -> dict[str, Any]:
    """生成运行期不可变团队快照，绑定至 SuperAgentTask.effective_team_snapshot_json。"""
    snap = extract_snapshot(team, TEAM_SNAPSHOT_FIELDS)
    snap["team_id"] = team.id
    snap["team_version"] = team.version
    agent_ids = {
        aid for aid in [team.supervisor_agent_id, team.planner_agent_id, team.reviewer_agent_id, *(team.worker_agent_ids or [])]
        if isinstance(aid, int)
    }
    agents_map: dict[str, dict[str, Any]] = {}
    if agent_ids:
        rows = db.scalars(
            select(AgentConfig).where(
                AgentConfig.project_id == project_id, AgentConfig.id.in_(agent_ids), AgentConfig.deleted_at.is_(None)
            )
        ).all()
        for a in rows:
            agents_map[str(a.id)] = {
                "id": a.id, "slug": a.slug, "name": a.name, "role_type": a.role_type,
                "default_model_id": a.default_model_id, "fallback_model_id": a.fallback_model_id,
                "allowed_tools": list(a.allowed_tools or []), "allowed_skills": list(a.allowed_skills or []),
                "allowed_mcp_ids": list(a.allowed_mcp_ids or []), "enabled": a.enabled,
            }
    snap["agents"] = agents_map
    return snap


class TeamGovernanceService:
    """项目级 AgentTeam 与 AI 资源不可变版本治理服务。"""

    copy_agent = staticmethod(copy_agent)
    soft_delete_agent = staticmethod(soft_delete_agent)
    publish_config_revision = staticmethod(publish_config_revision)
    list_config_revisions = staticmethod(list_config_revisions)
    rollback_config_revision = staticmethod(rollback_config_revision)

    @staticmethod
    def ensure_default_team(db: Session, auth: AuthContext, project_id: int) -> AgentTeam:
        """幂等初始化当前项目默认 AgentTeam（关联预置 Agent 并生成 v1 快照）。"""
        require_project_role(db, auth, project_id, min_role="viewer")
        existing = db.scalar(
            select(AgentTeam).where(
                AgentTeam.project_id == project_id, AgentTeam.deleted_at.is_(None), AgentTeam.is_default.is_(True)
            )
        )
        if existing is not None:
            return existing
        any_active = db.scalar(
            select(AgentTeam).where(AgentTeam.project_id == project_id, AgentTeam.deleted_at.is_(None)).order_by(AgentTeam.id.asc())
        )
        if any_active is not None:
            return any_active

        agents = AgentPlatformService.list_agents(db, auth, project_id)
        team = AgentTeam(
            project_id=project_id,
            name="默认 QA 协作团队",
            slug=f"default-qa-team-{project_id}",
            description="预置多角色协作测试团队，包含 Supervisor、按需 Planner、专业 Worker 池与独立 Reviewer。",
            supervisor_agent_id=agents[0].id if agents else None,
            planner_agent_id=agents[0].id if agents else None,
            reviewer_agent_id=agents[-1].id if agents else None,
            worker_agent_ids=[a.id for a in agents],
            role_model_policies_json={
                "supervisor": {"routing_tag": "fast_chat"},
                "planner": {"routing_tag": "reasoning"},
                "reviewer": {"routing_tag": "review"},
            },
            approval_rules_json={"require_approval_for_side_effects": True, "allow_viewer_write": False},
            is_default=True,
            enabled=True,
        )
        db.add(team)
        db.flush()
        write_config_revision(
            db, project_id=project_id, resource_type="team", resource_id=team.id,
            snapshot=extract_snapshot(team, TEAM_SNAPSHOT_FIELDS), change_note="初始化默认协作团队", user_id=auth.user_id,
        )
        db.commit()
        db.refresh(team)
        return team

    @staticmethod
    def list_teams(db: Session, auth: AuthContext, project_id: int) -> list[AgentTeam]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = list(
            db.scalars(
                select(AgentTeam).where(AgentTeam.project_id == project_id, AgentTeam.deleted_at.is_(None)).order_by(AgentTeam.is_default.desc(), AgentTeam.id.asc())
            ).all()
        )
        if not rows:
            TeamGovernanceService.ensure_default_team(db, auth, project_id)
            rows = list(
                db.scalars(
                    select(AgentTeam).where(AgentTeam.project_id == project_id, AgentTeam.deleted_at.is_(None)).order_by(AgentTeam.is_default.desc(), AgentTeam.id.asc())
                ).all()
            )
        return rows

    @staticmethod
    def get_team(db: Session, auth: AuthContext, project_id: int, team_id: int) -> AgentTeam:
        require_project_role(db, auth, project_id, min_role="viewer")
        team = db.scalar(select(AgentTeam).where(AgentTeam.id == team_id, AgentTeam.project_id == project_id, AgentTeam.deleted_at.is_(None)))
        if team is None:
            raise AppError(404, "TEAM_NOT_FOUND", "Agent 团队不存在")
        return team

    @staticmethod
    def create_team(db: Session, auth: AuthContext, project_id: int, data: dict[str, Any]) -> AgentTeam:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        slug = str(data.get("slug") or f"team-{uuid.uuid4().hex[:8]}").strip()
        dup = db.scalar(select(AgentTeam.id).where(AgentTeam.project_id == project_id, AgentTeam.slug == slug))
        if dup is not None:
            raise AppError(409, "TEAM_SLUG_EXISTS", f"团队标识 {slug} 已存在")
        if data.get("is_default"):
            _clear_default_teams(db, project_id)
        team = AgentTeam(project_id=project_id, **{**data, "slug": slug})
        db.add(team)
        db.flush()
        write_config_revision(
            db, project_id=project_id, resource_type="team", resource_id=team.id,
            snapshot=extract_snapshot(team, TEAM_SNAPSHOT_FIELDS), change_note="初始创建团队", user_id=auth.user_id,
        )
        record_audit(
            db, action="agent_team.create", resource_type="agent_team", resource_id=team.id,
            summary=f"创建 Agent 团队：{team.name}", actor_user_id=auth.user_id, actor_username=auth.username,
            organization_id=org_id, project_id=project_id,
        )
        db.commit()
        db.refresh(team)
        return team

    @staticmethod
    def update_team(db: Session, auth: AuthContext, project_id: int, team_id: int, data: dict[str, Any]) -> AgentTeam:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        team = TeamGovernanceService.get_team(db, auth, project_id, team_id)
        change_note = str(data.pop("change_note", "") or "更新团队配置")
        if data.get("is_default"):
            _clear_default_teams(db, project_id, exclude_id=team.id)
        for k, v in data.items():
            if v is not None and hasattr(team, k):
                setattr(team, k, v)
        team.version += 1
        write_config_revision(
            db, project_id=project_id, resource_type="team", resource_id=team.id,
            snapshot=extract_snapshot(team, TEAM_SNAPSHOT_FIELDS), change_note=change_note, user_id=auth.user_id,
        )
        record_audit(
            db, action="agent_team.update", resource_type="agent_team", resource_id=team.id,
            summary=f"更新 Agent 团队：{team.name} (v{team.version})", actor_user_id=auth.user_id,
            actor_username=auth.username, organization_id=org_id, project_id=project_id,
        )
        db.commit()
        db.refresh(team)
        return team

    @staticmethod
    def copy_team(db: Session, auth: AuthContext, project_id: int, team_id: int, new_name: str | None = None) -> AgentTeam:
        require_project_role(db, auth, project_id, min_role="owner")
        src = TeamGovernanceService.get_team(db, auth, project_id, team_id)
        snap = extract_snapshot(src, TEAM_SNAPSHOT_FIELDS)
        snap["name"] = (new_name or f"{src.name} 副本").strip()
        snap["slug"] = f"{src.slug}-copy-{uuid.uuid4().hex[:6]}"[:100]
        snap["is_default"] = False
        return TeamGovernanceService.create_team(db, auth, project_id, snap)

    @staticmethod
    def toggle_team(db: Session, auth: AuthContext, project_id: int, team_id: int, *, enabled: bool) -> AgentTeam:
        return TeamGovernanceService.update_team(
            db, auth, project_id, team_id, {"enabled": enabled, "change_note": "启用团队" if enabled else "停用团队"}
        )

    @staticmethod
    def validate_team(db: Session, auth: AuthContext, project_id: int, team_id: int) -> dict[str, Any]:
        """校验团队绑定的 Agent、角色模型路由、知识库与预算上限合法性。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="viewer")
        team = TeamGovernanceService.get_team(db, auth, project_id, team_id)
        errors: list[str] = []
        warnings: list[str] = []

        ref_agents = [aid for aid in [team.supervisor_agent_id, team.planner_agent_id, team.reviewer_agent_id, *(team.worker_agent_ids or [])] if isinstance(aid, int)]
        if ref_agents:
            found_ids = set(db.scalars(select(AgentConfig.id).where(AgentConfig.project_id == project_id, AgentConfig.id.in_(ref_agents), AgentConfig.deleted_at.is_(None))).all())
            missing = sorted(set(ref_agents) - found_ids)
            if missing:
                errors.append(f"引用的 Agent 配置不存在或已删除：{missing}")
        if team.knowledge_base_ids:
            kb_ids = [int(k) for k in team.knowledge_base_ids if isinstance(k, int)]
            found_kbs = set(db.scalars(select(KnowledgeBase.id).where(KnowledgeBase.project_id == project_id, KnowledgeBase.id.in_(kb_ids), KnowledgeBase.deleted_at.is_(None))).all())
            if set(kb_ids) - found_kbs:
                errors.append(f"引用的知识库不属于当前项目或已删除：{sorted(set(kb_ids) - found_kbs)}")
        for role_name, policy in (team.role_model_policies_json or {}).items():
            mid = policy.get("model_id") if isinstance(policy, dict) else (policy if isinstance(policy, int) else None)
            if isinstance(mid, int):
                m = db.scalar(select(ModelConfig).where(ModelConfig.id == mid, ModelConfig.organization_id == org_id))
                if m is None or not m.is_active:
                    errors.append(f"角色 {role_name} 绑定的模型 #{mid} 不存在或已停用")
        if team.max_concurrency < 1 or team.max_concurrency > 16:
            errors.append("最大并发数必须在 1~16 之间")
        if team.max_nodes < 1 or team.max_nodes > 50:
            errors.append("计划最大节点数必须在 1~50 之间")
        if not team.worker_agent_ids:
            warnings.append("团队未显式绑定 Worker Agent，将按角色模板自动匹配")
        return {"team_id": team.id, "valid": len(errors) == 0, "errors": errors, "warnings": warnings}

    @staticmethod
    def publish_revision(db: Session, auth: AuthContext, project_id: int, team_id: int, change_note: str = "") -> AgentConfigRevision:
        return publish_config_revision(db, auth, project_id, "team", team_id, change_note=change_note)

    @staticmethod
    def list_revisions(db: Session, auth: AuthContext, project_id: int, team_id: int) -> list[AgentConfigRevision]:
        return list_config_revisions(db, auth, project_id, "team", team_id)

    @staticmethod
    def rollback_revision(db: Session, auth: AuthContext, project_id: int, team_id: int, version_no: int) -> AgentTeam:
        return rollback_config_revision(db, auth, project_id, "team", team_id, version_no)

    @staticmethod
    def soft_delete_team(db: Session, auth: AuthContext, project_id: int, team_id: int) -> dict[str, Any]:
        """受控软删除团队：若存在活跃协作任务引用则明确拦截并返回中文说明。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        team = TeamGovernanceService.get_team(db, auth, project_id, team_id)
        active_tasks = db.scalar(
            select(func.count(SuperAgentTask.id)).where(
                SuperAgentTask.project_id == project_id,
                SuperAgentTask.team_id == team.id,
                SuperAgentTask.phase.notin_(list(TERMINAL_TASK_PHASES)),
            )
        ) or 0
        if active_tasks > 0:
            raise AppError(409, "TEAM_IN_USE", f"团队「{team.name}」正被 {active_tasks} 个活跃任务引用，请先完成或取消相关任务后再删除")
        team.deleted_at = datetime.now(UTC)
        team.enabled = False
        team.is_default = False
        record_audit(
            db, action="agent_team.delete", resource_type="agent_team", resource_id=team.id,
            summary=f"软删除 Agent 团队：{team.name}", actor_user_id=auth.user_id, actor_username=auth.username,
            organization_id=org_id, project_id=project_id,
        )
        db.commit()
        return {"deleted": True, "team_id": team.id}

    @staticmethod
    def get_agent_references(db: Session, auth: AuthContext, project_id: int, agent_id: int) -> dict[str, Any]:
        """查询 Agent 依赖引用、删除/停用前置影响与模型/Skill/工具/MCP 健康诊断。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="viewer")
        cfg = db.scalar(select(AgentConfig).where(AgentConfig.id == agent_id, AgentConfig.project_id == project_id, AgentConfig.deleted_at.is_(None)))
        if cfg is None:
            raise AppError(404, "AGENT_NOT_FOUND", "Agent 配置不存在")
        teams = db.scalars(select(AgentTeam).where(AgentTeam.project_id == project_id, AgentTeam.deleted_at.is_(None))).all()
        team_refs: list[dict[str, Any]] = []
        for t in teams:
            roles = [r for r, aid in (("supervisor", t.supervisor_agent_id), ("planner", t.planner_agent_id), ("reviewer", t.reviewer_agent_id)) if aid == cfg.id]
            if cfg.id in (t.worker_agent_ids or []):
                roles.append("worker")
            if roles:
                team_refs.append({"id": t.id, "name": t.name, "enabled": t.enabled, "is_default": t.is_default, "roles": roles})
        active_sessions = int(db.scalar(select(func.count(AgentSession.id)).where(AgentSession.project_id == project_id, AgentSession.agent_id == cfg.id, AgentSession.status.in_(["active", "waiting_approval"]))) or 0)
        total_sessions = int(db.scalar(select(func.count(AgentSession.id)).where(AgentSession.project_id == project_id, AgentSession.agent_id == cfg.id)) or 0)
        active_workers = int(db.scalar(select(func.count(SuperAgentWorkerRun.id)).where(SuperAgentWorkerRun.project_id == project_id, SuperAgentWorkerRun.agent_config_id == cfg.id, SuperAgentWorkerRun.status.in_(["queued", "running", "waiting_approval"]))) or 0)

        errors, warnings = [], []
        needs_tools = bool((cfg.allowed_tools or []) or (cfg.allowed_mcp_ids or []))
        model_diag: dict[str, Any] = {}
        for key, mid in (("default_model", cfg.default_model_id), ("fallback_model", cfg.fallback_model_id)):
            if mid is None:
                model_diag[key] = None
                continue
            m = db.scalar(select(ModelConfig).where(ModelConfig.id == mid, ModelConfig.organization_id == org_id))
            if m is None or not m.is_active:
                errors.append(f"{key} 绑定的模型 #{mid} 不存在或已停用")
                model_diag[key] = {"id": mid, "healthy": False, "is_active": False}
            else:
                if needs_tools and not m.supports_tool_calling:
                    warnings.append(f"模型「{m.name}」不支持 Tool Calling，但 Agent 配置了工具/MCP")
                model_diag[key] = {"id": m.id, "name": m.name, "is_active": m.is_active, "last_health_status": m.last_health_status, "supports_tool_calling": m.supports_tool_calling}
        skills_map = {s.slug: s for s in db.scalars(select(AgentSkill).where(AgentSkill.project_id == project_id)).all()}
        missing_skills = [s for s in (cfg.allowed_skills or []) if s not in skills_map]
        disabled_skills = [s for s in (cfg.allowed_skills or []) if s in skills_map and not skills_map[s].enabled]
        if missing_skills:
            errors.append(f"引用的 Skill 不存在：{missing_skills}")
        if disabled_skills:
            warnings.append(f"引用的 Skill 已停用：{disabled_skills}")
        unknown_tools = [t for t in (cfg.allowed_tools or []) if t not in PLATFORM_TOOLS]
        if unknown_tools:
            errors.append(f"引用的平台工具不存在：{unknown_tools}")
        mcp_map = {m.id: m for m in db.scalars(select(McpServer).where(McpServer.project_id == project_id)).all()}
        missing_mcps = [mid for mid in (cfg.allowed_mcp_ids or []) if mid not in mcp_map]
        disabled_mcps = [mcp_map[mid].name for mid in (cfg.allowed_mcp_ids or []) if mid in mcp_map and not mcp_map[mid].enabled]
        if missing_mcps:
            errors.append(f"引用的 MCP Server 不存在：{missing_mcps}")
        if disabled_mcps:
            warnings.append(f"引用的 MCP Server 已停用：{disabled_mcps}")

        blocking = [f"正被启用团队「{t['name']}」引用" for t in team_refs if t["enabled"]]
        if active_workers > 0:
            blocking.append(f"存在 {active_workers} 个活跃 Worker 执行实例")
        return {
            "agent_id": cfg.id, "name": cfg.name, "slug": cfg.slug, "enabled": cfg.enabled,
            "teams": {"count": len(team_refs), "items": team_refs},
            "active_sessions_count": active_sessions, "total_sessions_count": total_sessions, "active_worker_runs_count": active_workers,
            "can_delete": not blocking, "can_disable": not blocking, "blocking_reasons": blocking,
            "diagnostics": {"healthy": not errors, "errors": errors, "warnings": warnings, "models": model_diag, "skills": {"bound": list(cfg.allowed_skills or []), "missing": missing_skills, "disabled": disabled_skills}, "tools": {"bound": list(cfg.allowed_tools or []), "unknown": unknown_tools}, "mcp_servers": {"bound": list(cfg.allowed_mcp_ids or []), "missing": missing_mcps, "disabled": disabled_mcps}},
        }

    @staticmethod
    def get_team_references(db: Session, auth: AuthContext, project_id: int, team_id: int) -> dict[str, Any]:
        """查询 Team 依赖引用、删除/停用前置影响与角色模型链健康诊断。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="viewer")
        team = TeamGovernanceService.get_team(db, auth, project_id, team_id)
        active_tasks = db.scalars(select(SuperAgentTask).where(SuperAgentTask.project_id == project_id, SuperAgentTask.team_id == team.id, SuperAgentTask.phase.notin_(list(TERMINAL_TASK_PHASES))).order_by(SuperAgentTask.id.desc())).all()
        total_tasks = int(db.scalar(select(func.count(SuperAgentTask.id)).where(SuperAgentTask.project_id == project_id, SuperAgentTask.team_id == team.id)) or 0)
        sessions_cnt = int(db.scalar(select(func.count(func.distinct(SuperAgentTask.session_id))).where(SuperAgentTask.project_id == project_id, SuperAgentTask.team_id == team.id)) or 0)
        val = TeamGovernanceService.validate_team(db, auth, project_id, team_id)
        snap = snapshot_team_config(db, project_id, team)
        role_chains: dict[str, Any] = {}
        for role in ("supervisor", "planner", "reviewer", "worker"):
            try:
                chain = ModelCenterService.resolve_role_model_chain(db, org_id, role=role, team_snapshot=snap)
                role_chains[role] = [{"id": m.id, "name": m.name, "model_id": m.model_id, "last_health_status": m.last_health_status} for m in chain]
            except AppError as exc:
                role_chains[role] = []
                val["errors"].append(f"角色 {role} 模型链解析失败：{exc.message}")
        blocking = [f"存在 {len(active_tasks)} 个活跃协作任务"] if active_tasks else []
        disable_blocking = [*blocking, *(["当前团队为项目默认团队"] if team.is_default else [])]
        return {
            "team_id": team.id, "name": team.name, "enabled": team.enabled, "is_default": team.is_default,
            "active_tasks": {"count": len(active_tasks), "items": [{"id": t.id, "title": t.title, "phase": t.phase, "status": t.status} for t in active_tasks[:10]]},
            "total_tasks_count": total_tasks, "sessions_count": sessions_cnt,
            "can_delete": not blocking, "can_disable": not disable_blocking, "blocking_reasons": blocking,
            "diagnostics": {"healthy": len(val["errors"]) == 0, "errors": val["errors"], "warnings": val["warnings"], "role_model_chains": role_chains, "bound_agents_count": len(snap.get("agents") or {})},
        }


# 模块级便捷导出
ensure_default_team = TeamGovernanceService.ensure_default_team
list_teams = TeamGovernanceService.list_teams
create_team = TeamGovernanceService.create_team
update_team = TeamGovernanceService.update_team
copy_team = TeamGovernanceService.copy_team
toggle_team = TeamGovernanceService.toggle_team
validate_team = TeamGovernanceService.validate_team
publish_revision = TeamGovernanceService.publish_revision
list_revisions = TeamGovernanceService.list_revisions
rollback_revision = TeamGovernanceService.rollback_revision
soft_delete_team = TeamGovernanceService.soft_delete_team
