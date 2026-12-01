"""安全测试授权范围、扫描配置管理与主动扫描人工审批服务。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.projects.models import AuthorizedTarget, Environment
from app.modules.security_testing.code_checks import inspect_local_code_engines
from app.modules.security_testing.guardrails import (
    list_active_security_run_ids,
    validate_active_scan_boundary,
)
from app.modules.security_testing.models import SecurityScanConfig
from app.modules.security_testing.schemas import (
    ActiveScanApprovalRequest,
    SecurityEnginesStatusOut,
    SecurityScanConfigUpdate,
)
from app.modules.security_testing.zap_client import validate_local_zap_url
from app.modules.system.service import record_audit


def load_config_and_target(
    db: Session, project_id: int, config_id: int
) -> tuple[SecurityScanConfig, AuthorizedTarget, bool]:
    """加载安全扫描配置、校验授权目标归属与关联环境是否为生产环境。"""
    cfg = db.scalar(
        select(SecurityScanConfig).where(
            SecurityScanConfig.id == config_id, SecurityScanConfig.project_id == project_id
        )
    )
    if cfg is None:
        raise AppError(404, "SCAN_CONFIG_NOT_FOUND", "安全扫描配置不存在")
    target = db.get(AuthorizedTarget, cfg.target_id)
    if target is None or target.project_id != project_id:
        raise AppError(403, "TARGET_NOT_AUTHORIZED", "目标未授权")
    env_is_prod = False
    if cfg.environment_id:
        env = db.get(Environment, cfg.environment_id)
        env_is_prod = bool(env and env.is_production)
    return cfg, target, env_is_prod


def _check_env_is_production(db: Session, project_id: int, environment_id: int | None) -> bool:
    if not environment_id:
        return False
    env = db.scalar(select(Environment).where(Environment.id == environment_id, Environment.project_id == project_id))
    if env is None:
        raise AppError(404, "ENVIRONMENT_NOT_FOUND", "关联环境不存在")
    return bool(env.is_production)


def get_engines_status(db: Session, auth: AuthContext, project_id: int) -> SecurityEnginesStatusOut:
    require_project_role(db, auth, project_id, min_role="viewer")
    engines = inspect_local_code_engines()
    engines["builtin_web_checks"] = {"installed": True, "path": "in-process"}
    engines["owasp_zap"] = {"installed": True, "path": "http-adapter (requires local ZAP daemon)"}
    return SecurityEnginesStatusOut(engines=engines, active_runs=list_active_security_run_ids())


def list_configs(db: Session, auth: AuthContext, project_id: int) -> list[SecurityScanConfig]:
    require_project_role(db, auth, project_id, min_role="viewer")
    return list(
        db.scalars(
            select(SecurityScanConfig)
            .where(SecurityScanConfig.project_id == project_id)
            .order_by(SecurityScanConfig.id.desc())
        ).all()
    )


def create_config(db: Session, auth: AuthContext, project_id: int, data: dict[str, Any]) -> SecurityScanConfig:
    org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
    target = db.scalar(
        select(AuthorizedTarget).where(
            AuthorizedTarget.id == data["target_id"], AuthorizedTarget.project_id == project_id
        )
    )
    if target is None:
        raise AppError(404, "TARGET_NOT_FOUND", "授权目标不存在，禁止配置未授权安全扫描")

    env_is_prod = _check_env_is_production(db, project_id, data.get("environment_id"))
    validate_active_scan_boundary(
        scan_mode=str(data.get("scan_mode") or "passive"),
        target_allow_active=bool(target.allow_active_scan),
        env_is_production=env_is_prod,
        options=data.get("options") or {},
        require_approval=False,  # 创建时校验授权与非生产，执行前必须经过人工审批
    )
    if data.get("zap_api_url"):
        data["zap_api_url"] = validate_local_zap_url(str(data["zap_api_url"]))

    cfg = SecurityScanConfig(project_id=project_id, **data)
    db.add(cfg)
    db.flush()
    record_audit(
        db,
        action="security.config.create",
        resource_type="security_scan_config",
        resource_id=cfg.id,
        summary=f"创建安全扫描配置：{cfg.name}（{cfg.scan_mode}）",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    db.refresh(cfg)
    return cfg


def update_config(
    db: Session, auth: AuthContext, project_id: int, config_id: int, body: SecurityScanConfigUpdate
) -> SecurityScanConfig:
    org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
    cfg, target, _ = load_config_and_target(db, project_id, config_id)

    updates = body.model_dump(exclude_unset=True)
    new_mode = str(updates.get("scan_mode", cfg.scan_mode))
    new_env_id = updates.get("environment_id", cfg.environment_id)
    env_is_prod = _check_env_is_production(db, project_id, new_env_id)

    validate_active_scan_boundary(
        scan_mode=new_mode,
        target_allow_active=bool(target.allow_active_scan),
        env_is_production=env_is_prod,
        options=updates.get("options", cfg.options or {}),
        require_approval=False,
    )
    if updates.get("zap_api_url"):
        updates["zap_api_url"] = validate_local_zap_url(str(updates["zap_api_url"]))

    for k, v in updates.items():
        setattr(cfg, k, v)
    record_audit(
        db,
        action="security.config.update",
        resource_type="security_scan_config",
        resource_id=cfg.id,
        summary=f"更新安全扫描配置：{cfg.name}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    db.refresh(cfg)
    return cfg


def delete_config(db: Session, auth: AuthContext, project_id: int, config_id: int) -> None:
    org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
    cfg = db.scalar(
        select(SecurityScanConfig).where(
            SecurityScanConfig.id == config_id, SecurityScanConfig.project_id == project_id
        )
    )
    if cfg is None:
        raise AppError(404, "SCAN_CONFIG_NOT_FOUND", "安全扫描配置不存在")
    record_audit(
        db,
        action="security.config.delete",
        resource_type="security_scan_config",
        resource_id=cfg.id,
        summary=f"删除安全扫描配置：{cfg.name}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.delete(cfg)
    db.commit()


def approve_active_scan(
    db: Session, auth: AuthContext, project_id: int, config_id: int, body: ActiveScanApprovalRequest
) -> SecurityScanConfig:
    """为主动安全测试配置登记人工审批记录（项目负责人权限）。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
    cfg, target, env_is_prod = load_config_and_target(db, project_id, config_id)

    validate_active_scan_boundary(
        scan_mode="active",
        target_allow_active=bool(target.allow_active_scan),
        env_is_production=env_is_prod,
        options=cfg.options or {},
        require_approval=False,
    )
    opts = dict(cfg.options or {})
    opts["active_scan_approval"] = {
        "approved": body.approved,
        "approved_by": auth.username,
        "approved_user_id": auth.user_id,
        "approved_at": datetime.now(UTC).isoformat(),
        "approval_note": body.approval_note,
    }
    cfg.options = opts
    record_audit(
        db,
        action="security.active_scan.approve",
        resource_type="security_scan_config",
        resource_id=cfg.id,
        summary=f"主动安全扫描审批（approved={body.approved}）：{cfg.name} - {body.approval_note}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    db.refresh(cfg)
    return cfg
