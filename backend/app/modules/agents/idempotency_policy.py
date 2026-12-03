"""F0 作用域化幂等、服务端风险决策与版本化复合 DAG 变更校验。

确保所有幂等查找发生在组织/项目/角色/资产鉴权之后，幂等键绑定 actor + operation + 请求指纹，
模型意图与风险标签仅作参考，由服务端依据角色、资产、工具作用域和环境强制裁决。
"""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.modules.agents.closure_models import SuperAgentIdempotencyRecord
from app.modules.agents.plan_change_ops import apply_composite_dag_operations  # noqa: F401
from app.modules.agents.plan_validator import ROLE_TEMPLATES
from app.modules.agents.tool_registry import PLATFORM_TOOLS
from app.modules.agents.workspace_models import SuperAgentPlanRevision, SuperAgentTask

_RISK_ORDER = {"low": 0, "medium": 1, "high": 2}
_HIGH_RISK_ROLES = {"script_engineer", "pipeline_engineer", "web_ui_engineer", "security_auditor"}
_MEDIUM_RISK_ROLES = {"api_automator", "mock_data_engineer"}
_HIGH_RISK_ENVS = {"prod", "production", "staging", "preprod", "live"}
_ROUTES = {
    "answer": "answer",
    "task_query": "answer",
    "clarify": "clarify",
    "delegate": "delegate",
    "plan": "plan",
    "task_control": "answer",
}


def compute_request_fingerprint(operation: str, payload: dict[str, Any]) -> str:
    """计算规范化请求指纹（排除易变幂等键本身，覆盖所有影响执行语义的字段）。"""
    canonical = {
        "operation": operation,
        "goal": str(payload.get("goal") or payload.get("title") or "").strip(),
        "title": str(payload.get("title") or "").strip(),
        "mode": str(payload.get("mode") or "auto"),
        "team_id": payload.get("team_id"),
        "session_id": payload.get("session_id"),
        "nodes": payload.get("nodes") or [],
        "edges": payload.get("edges") or [],
        "page_context": payload.get("page_context") or {},
        "role_model_ids": payload.get("role_model_ids") or {},
        "max_concurrency": payload.get("max_concurrency"),
        "token_budget": payload.get("token_budget"),
        "cost_budget_usd": payload.get("cost_budget_usd"),
        "timeout_seconds": payload.get("timeout_seconds"),
    }
    raw = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def lookup_scoped_idempotent_task(
    db: Session,
    *,
    project_id: int,
    actor_user_id: int,
    operation: str,
    key: str | None,
    fingerprint: str,
) -> dict[str, Any] | None:
    """在鉴权完成后按 (project, actor, operation, key) 查找幂等记录并校验请求指纹。"""
    if not key or not key.strip():
        return None
    normalized_key = key.strip()[:120]
    now = datetime.now(UTC)
    record = db.scalar(
        select(SuperAgentIdempotencyRecord).where(
            SuperAgentIdempotencyRecord.project_id == project_id,
            SuperAgentIdempotencyRecord.actor_user_id == actor_user_id,
            SuperAgentIdempotencyRecord.operation == operation,
            SuperAgentIdempotencyRecord.idempotency_key == normalized_key,
            SuperAgentIdempotencyRecord.expires_at > now,
        )
    )
    if record is None:
        return None
    if record.request_fingerprint != fingerprint:
        raise AppError(409, "IDEMPOTENCY_CONFLICT", "同一幂等键不能用于不同参数或操作请求")
    task = db.scalar(
        select(SuperAgentTask).where(
            SuperAgentTask.id == record.resource_id,
            SuperAgentTask.project_id == project_id,
        )
    )
    if task is None:
        return None
    plan = db.scalar(
        select(SuperAgentPlanRevision).where(
            SuperAgentPlanRevision.task_id == task.id,
            SuperAgentPlanRevision.version_no == task.current_plan_version,
        )
    )
    return {"task": task, "plan": plan, "idempotent_reused": True}


def save_scoped_idempotency(
    db: Session,
    *,
    project_id: int,
    actor_user_id: int,
    operation: str,
    key: str | None,
    fingerprint: str,
    resource_type: str,
    resource_id: int,
    ttl_hours: int = 24,
) -> None:
    """保存作用域化幂等记录；并发冲突时校验指纹一致性。"""
    if not key or not key.strip():
        return
    normalized_key = key.strip()[:120]
    rec = SuperAgentIdempotencyRecord(
        project_id=project_id,
        actor_user_id=actor_user_id,
        operation=operation,
        idempotency_key=normalized_key,
        request_fingerprint=fingerprint,
        resource_type=resource_type,
        resource_id=resource_id,
        expires_at=datetime.now(UTC) + timedelta(hours=ttl_hours),
    )
    try:
        with db.begin_nested():
            db.add(rec)
            db.flush()
    except IntegrityError as exc:
        existing = db.scalar(
            select(SuperAgentIdempotencyRecord).where(
                SuperAgentIdempotencyRecord.project_id == project_id,
                SuperAgentIdempotencyRecord.actor_user_id == actor_user_id,
                SuperAgentIdempotencyRecord.operation == operation,
                SuperAgentIdempotencyRecord.idempotency_key == normalized_key,
            )
        )
        if existing and existing.request_fingerprint != fingerprint:
            raise AppError(409, "IDEMPOTENCY_CONFLICT", "并发提交复用了不同参数的幂等键") from exc


def _max_risk(a: str, b: str) -> str:
    return a if _RISK_ORDER.get(a, 1) >= _RISK_ORDER.get(b, 1) else b


def compute_server_risk(
    *,
    candidate_role: str,
    page_context: dict[str, Any] | None = None,
    team_snapshot: dict[str, Any] | None = None,
    tool_scopes: list[str] | None = None,
) -> tuple[str, bool, str]:
    """服务端独立评估风险等级与是否必须人工确认计划，绝不轻信模型风险标签。"""
    risk = "low"
    reasons: list[str] = []
    requires_confirm = False

    ctx = page_context or {}
    env_label = str(ctx.get("target_env") or ctx.get("environment") or "").strip().lower()
    if env_label in _HIGH_RISK_ENVS:
        risk = _max_risk(risk, "high")
        requires_confirm = True
        reasons.append(f"目标环境 {env_label} 属于高风险受控环境")

    for ref in ctx.get("resolved_resources") or []:
        ref_env = str((ref or {}).get("environment") or (ref or {}).get("target_env") or "").strip().lower()
        if ref_env in _HIGH_RISK_ENVS:
            risk = _max_risk(risk, "high")
            requires_confirm = True
            reasons.append("所选资源关联生产/预发环境")
            break

    if candidate_role in _HIGH_RISK_ROLES:
        risk = _max_risk(risk, "high")
        requires_confirm = True
        reasons.append(f"执行角色 {candidate_role} 涉及代码/脚本或外部执行副作用")
    elif candidate_role in _MEDIUM_RISK_ROLES:
        risk = _max_risk(risk, "medium")

    spec = ROLE_TEMPLATES.get(candidate_role)
    tools_to_check = list(tool_scopes or (spec.default_tools if spec else []))
    for tool_name in tools_to_check:
        meta = PLATFORM_TOOLS.get(tool_name)
        if meta and getattr(meta, "risk_level", "read_only") in {"side_effect_high", "side_effect_low"}:
            risk = _max_risk(risk, "high" if meta.risk_level == "side_effect_high" else "medium")
            if meta.risk_level == "side_effect_high":
                requires_confirm = True
                reasons.append(f"工具 {tool_name} 具有高风险副作用")

    rules = (team_snapshot or {}).get("approval_rules_json") or (team_snapshot or {}).get("approval_rules") or {}
    if isinstance(rules, dict):
        if rules.get("require_plan_confirmation") or rules.get("auto_plan_requires_confirmation"):
            requires_confirm = True
            reasons.append("团队策略要求计划进入人工确认")
        if candidate_role and candidate_role in (rules.get("high_risk_roles") or []):
            risk = _max_risk(risk, "high")
            requires_confirm = True
            reasons.append(f"团队策略将角色 {candidate_role} 标记为高风险")

    return risk, requires_confirm, "；".join(reasons)


def evaluate_server_route_policy(
    output: Any,
    *,
    user_role: str,
    stale: bool,
    page_context: dict[str, Any] | None = None,
    team_snapshot: dict[str, Any] | None = None,
    tool_scopes: list[str] | None = None,
) -> dict[str, Any]:
    """服务端最终裁决路由路径、有效风险等级与计划确认门禁。"""
    proposed = output.execution_path or _ROUTES.get(output.intent, "clarify")
    role = output.candidate_role if output.candidate_role in ROLE_TEMPLATES else ""
    model_risk = output.risk if output.risk in _RISK_ORDER else "medium"
    server_risk, policy_confirm, policy_reason = compute_server_risk(
        candidate_role=role,
        page_context=page_context,
        team_snapshot=team_snapshot,
        tool_scopes=tool_scopes,
    )
    effective_risk = _max_risk(model_risk, server_risk)
    requires_plan_confirmation = bool(policy_confirm or effective_risk == "high")
    reason = policy_reason or "已按服务端权限与风险策略裁决执行路径"

    if user_role == "viewer" and proposed in {"delegate", "plan"}:
        proposed, reason = "clarify", "当前角色（只读访客）无权发起执行，已降级为澄清说明"
        requires_plan_confirmation = False
    elif stale and proposed in {"delegate", "plan"}:
        proposed, reason = "clarify", "所选资产版本已变更，请刷新确认后再发起执行"
        requires_plan_confirmation = False
    elif proposed == "delegate" and not role:
        proposed, reason = "clarify", "模型未给出可授权的执行角色，需要补充澄清"
        requires_plan_confirmation = False
    elif proposed == "delegate" and (effective_risk == "high" or requires_plan_confirmation):
        proposed = "plan"
        requires_plan_confirmation = True
        reason = f"高风险或策略受控操作转为计划待确认（{policy_reason or '高风险策略'}）"

    return {
        "execution_path": proposed,
        "normalized_goal": (output.normalized_goal or "").strip(),
        "candidate_role": role,
        "risk": effective_risk,
        "model_risk": model_risk,
        "server_risk": server_risk,
        "requires_plan_confirmation": requires_plan_confirmation,
        "complexity": output.complexity or "low",
        "reason": reason,
        "model_intent": output.intent,
    }
