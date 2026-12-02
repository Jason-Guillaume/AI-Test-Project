"""AI 资源统一不可变配置版本（team / agent / skill）与 Agent 复制/受控软删除服务。"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.agents.models import AgentConfig, AgentSkill
from app.modules.agents.service import AgentPlatformService
from app.modules.agents.workspace_models import AgentConfigRevision, AgentTeam
from app.modules.system.service import record_audit

TEAM_SNAPSHOT_FIELDS = (
    "name", "slug", "description", "supervisor_agent_id", "planner_agent_id",
    "reviewer_agent_id", "worker_agent_ids", "role_model_policies_json",
    "knowledge_base_ids", "approval_rules_json", "max_concurrency",
    "token_budget", "cost_budget_usd", "timeout_seconds", "max_nodes",
    "max_rework_rounds", "enabled", "is_default",
)

AGENT_SNAPSHOT_FIELDS = (
    "name", "slug", "role_type", "version", "description", "system_prompt",
    "default_model_id", "fallback_model_id", "allowed_tools", "allowed_skills",
    "allowed_mcp_ids", "knowledge_base_ids", "execution_policy_json",
    "max_model_calls", "max_tool_calls", "token_budget", "output_reserve_tokens",
    "timeout_seconds", "require_approval_for_side_effects", "enabled",
)

SKILL_SNAPSHOT_FIELDS = (
    "slug", "name", "description", "markdown_content", "resources_json",
    "version", "tags", "applicable_agents", "allowed_roles", "enabled",
)


def extract_snapshot(obj: Any, fields: tuple[str, ...]) -> dict[str, Any]:
    return {f: getattr(obj, f) for f in fields}


def write_config_revision(
    db: Session,
    *,
    project_id: int,
    resource_type: str,
    resource_id: int,
    snapshot: dict[str, Any],
    change_note: str,
    user_id: int | None,
) -> AgentConfigRevision:
    cur_max = db.scalar(
        select(func.max(AgentConfigRevision.version_no)).where(
            AgentConfigRevision.resource_type == resource_type,
            AgentConfigRevision.resource_id == resource_id,
        )
    )
    rev = AgentConfigRevision(
        project_id=project_id,
        resource_type=resource_type,
        resource_id=resource_id,
        version_no=int(cur_max or 0) + 1,
        snapshot_json=snapshot,
        change_note=change_note[:300],
        created_by=user_id,
    )
    db.add(rev)
    db.flush()
    return rev


def _load_resource(db: Session, project_id: int, resource_type: str, resource_id: int) -> tuple[Any, tuple[str, ...]]:
    if resource_type == "team":
        obj = db.scalar(select(AgentTeam).where(AgentTeam.id == resource_id, AgentTeam.project_id == project_id, AgentTeam.deleted_at.is_(None)))
        return obj, TEAM_SNAPSHOT_FIELDS
    if resource_type == "agent":
        obj = db.scalar(select(AgentConfig).where(AgentConfig.id == resource_id, AgentConfig.project_id == project_id, AgentConfig.deleted_at.is_(None)))
        return obj, AGENT_SNAPSHOT_FIELDS
    if resource_type == "skill":
        obj = db.scalar(select(AgentSkill).where(AgentSkill.id == resource_id, AgentSkill.project_id == project_id))
        return obj, SKILL_SNAPSHOT_FIELDS
    raise AppError(400, "INVALID_RESOURCE_TYPE", f"不支持的版本资源类型：{resource_type}")


def copy_agent(db: Session, auth: AuthContext, project_id: int, agent_id: int, new_name: str | None = None) -> AgentConfig:
    """复制项目内既有 Agent 配置并自动写入初始版本快照。"""
    require_project_role(db, auth, project_id, min_role="owner")
    src = db.scalar(select(AgentConfig).where(AgentConfig.id == agent_id, AgentConfig.project_id == project_id, AgentConfig.deleted_at.is_(None)))
    if src is None:
        raise AppError(404, "AGENT_NOT_FOUND", "Agent 配置不存在")
    snap = extract_snapshot(src, AGENT_SNAPSHOT_FIELDS)
    snap["name"] = (new_name or f"{src.name} 副本").strip()
    snap["slug"] = f"{src.slug}-copy-{uuid.uuid4().hex[:6]}"[:80]
    created = AgentPlatformService.create_agent(db, auth, project_id, snap)
    write_config_revision(
        db, project_id=project_id, resource_type="agent", resource_id=created.id,
        snapshot=extract_snapshot(created, AGENT_SNAPSHOT_FIELDS), change_note=f"复制自 Agent #{src.id}", user_id=auth.user_id,
    )
    db.commit()
    return created


def soft_delete_agent(db: Session, auth: AuthContext, project_id: int, agent_id: int) -> dict[str, Any]:
    """受控软删除 Agent：若正被启用中的团队引用则明确拒绝。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
    cfg = db.scalar(select(AgentConfig).where(AgentConfig.id == agent_id, AgentConfig.project_id == project_id, AgentConfig.deleted_at.is_(None)))
    if cfg is None:
        raise AppError(404, "AGENT_NOT_FOUND", "Agent 配置不存在")
    teams = db.scalars(select(AgentTeam).where(AgentTeam.project_id == project_id, AgentTeam.deleted_at.is_(None), AgentTeam.enabled.is_(True))).all()
    bound_names = [
        t.name for t in teams
        if cfg.id in {t.supervisor_agent_id, t.planner_agent_id, t.reviewer_agent_id} or cfg.id in (t.worker_agent_ids or [])
    ]
    if bound_names:
        raise AppError(409, "AGENT_IN_USE", f"Agent「{cfg.name}」正被启用团队（{', '.join(bound_names[:3])}）引用，请先解绑后再删除")
    cfg.deleted_at = datetime.now(UTC)
    cfg.enabled = False
    record_audit(
        db, action="agent_config.delete", resource_type="agent_config", resource_id=cfg.id,
        summary=f"软删除 Agent：{cfg.name}", actor_user_id=auth.user_id, actor_username=auth.username,
        organization_id=org_id, project_id=project_id,
    )
    db.commit()
    return {"deleted": True, "agent_id": cfg.id}


def publish_config_revision(
    db: Session, auth: AuthContext, project_id: int, resource_type: str, resource_id: int, *, change_note: str = ""
) -> AgentConfigRevision:
    require_project_role(db, auth, project_id, min_role="owner")
    obj, fields = _load_resource(db, project_id, resource_type, resource_id)
    if obj is None:
        raise AppError(404, "RESOURCE_NOT_FOUND", f"目标 {resource_type} 资源不存在")
    rev = write_config_revision(
        db, project_id=project_id, resource_type=resource_type, resource_id=resource_id,
        snapshot=extract_snapshot(obj, fields), change_note=change_note or "发布配置版本", user_id=auth.user_id,
    )
    db.commit()
    db.refresh(rev)
    return rev


def list_config_revisions(
    db: Session, auth: AuthContext, project_id: int, resource_type: str, resource_id: int
) -> list[AgentConfigRevision]:
    require_project_role(db, auth, project_id, min_role="viewer")
    obj, _ = _load_resource(db, project_id, resource_type, resource_id)
    if obj is None:
        raise AppError(404, "RESOURCE_NOT_FOUND", f"目标 {resource_type} 资源不存在")
    return list(
        db.scalars(
            select(AgentConfigRevision)
            .where(
                AgentConfigRevision.project_id == project_id,
                AgentConfigRevision.resource_type == resource_type,
                AgentConfigRevision.resource_id == resource_id,
            )
            .order_by(AgentConfigRevision.version_no.desc())
        ).all()
    )


def rollback_config_revision(
    db: Session, auth: AuthContext, project_id: int, resource_type: str, resource_id: int, version_no: int
) -> Any:
    org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
    obj, fields = _load_resource(db, project_id, resource_type, resource_id)
    if obj is None:
        raise AppError(404, "RESOURCE_NOT_FOUND", f"目标 {resource_type} 资源不存在")
    target = db.scalar(
        select(AgentConfigRevision).where(
            AgentConfigRevision.project_id == project_id,
            AgentConfigRevision.resource_type == resource_type,
            AgentConfigRevision.resource_id == resource_id,
            AgentConfigRevision.version_no == version_no,
        )
    )
    if target is None:
        raise AppError(404, "REVISION_NOT_FOUND", f"未找到 {resource_type} 版本 v{version_no}")
    snap = target.snapshot_json or {}
    for f in fields:
        if f in snap and f != "slug":
            setattr(obj, f, snap[f])
    if resource_type == "team":
        obj.version += 1
    write_config_revision(
        db, project_id=project_id, resource_type=resource_type, resource_id=resource_id,
        snapshot=extract_snapshot(obj, fields), change_note=f"回滚至版本 v{version_no}", user_id=auth.user_id,
    )
    record_audit(
        db, action=f"{resource_type}.rollback", resource_type=resource_type, resource_id=resource_id,
        summary=f"回滚 {resource_type} #{resource_id} 至 v{version_no}", actor_user_id=auth.user_id,
        actor_username=auth.username, organization_id=org_id, project_id=project_id,
    )
    db.commit()
    db.refresh(obj)
    return obj
