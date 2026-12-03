"""V2 审批消费、工具执行回执、不确定态与安全续跑状态机。

核心不变量：
- 区分 Approved -> Executing (operation_id + claim_token) -> Executed / Failed / Uncertain -> Resumed；
- 绝不在外部工具执行前将审批标记为 executed；
- 续跑前强制重验任务非终态、当前用户角色、团队与 Agent 启用态、工具/MCP 授权与版本、计划版本与试次；
- 工具执行结果或确认失败必须先持久化回执再返回模型续跑；进程崩溃后已落回执的调用直接喂入原历史，绝不重复执行；
- 外部副作用处于不确定态时显式挂起并要求对账或人工升级，绝不盲目重试。
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.deps import PROJECT_ROLE_RANK, AuthContext, resolve_project_context
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_data, redact_sensitive_text
from app.modules.agents.closure_models import SuperAgentWorkerContinuation
from app.modules.agents.event_store import TERMINAL_TASK_PHASES, emit_event
from app.modules.agents.models import AgentApproval, AgentConfig, McpServer
from app.modules.agents.tool_registry import PLATFORM_TOOLS
from app.modules.agents.workspace_models import (
    AgentTeam,
    SuperAgentHumanRequest,
    SuperAgentTask,
    SuperAgentWorkerRun,
)
from app.modules.execution.models import Job

APPROVAL_CLAIM_LEASE_SECONDS = 180


class UncertainToolOutcomeError(Exception):
    """受控外部副作用执行结果不确定异常：禁止模型自动重试或降级，必须进入人工对账。"""

    def __init__(self, approval_id: int, operation_id: str, diagnostics: str, continuation_id: int | None = None):
        super().__init__(diagnostics)
        self.approval_id = approval_id
        self.operation_id = operation_id
        self.diagnostics = redact_sensitive_text(diagnostics)[:1000]
        self.continuation_id = continuation_id


def check_tool_supports_idempotency(db: Session, approval: AgentApproval) -> bool:
    """判断审批对应的工具是否声明支持基于 operation_id 的合作幂等重放。"""
    if isinstance(approval.receipt_json, dict) and "supports_idempotency" in approval.receipt_json:
        return bool(approval.receipt_json["supports_idempotency"])
    if approval.tool_source == "mcp" and approval.mcp_server_id:
        srv = db.get(McpServer, approval.mcp_server_id)
        if srv is not None:
            raw_name = approval.tool_name.removeprefix(f"mcp_{srv.id}_")
            policy = (srv.tool_policies_json or {}).get(raw_name)
            if isinstance(policy, dict) and "supports_idempotency" in policy:
                return bool(policy["supports_idempotency"])
        return False
    spec = PLATFORM_TOOLS.get(approval.tool_name)
    return bool(getattr(spec, "supports_idempotency", False)) if spec is not None else False


def _revalidate_mcp_approval(
    db: Session, task: SuperAgentTask, approval: AgentApproval, agent_cfg: AgentConfig | None, *, user_rank: int, effective_role: str
) -> None:
    srv = db.get(McpServer, approval.mcp_server_id) if approval.mcp_server_id else None
    if srv is None or not srv.enabled or srv.project_id != task.project_id:
        raise AppError(403, "MCP_PERMISSION_REVOKED", "目标 MCP Server 已停用或不可用，拒绝恢复执行")
    if user_rank < PROJECT_ROLE_RANK.get(srv.required_role, 99):
        raise AppError(403, "APPROVAL_PERMISSION_REVOKED", f"当前角色 ({effective_role}) 无权执行 MCP 工具")
    if agent_cfg is not None and srv.id not in {int(x) for x in (agent_cfg.allowed_mcp_ids or []) if str(x).isdigit()}:
        raise AppError(403, "MCP_PERMISSION_REVOKED", "Agent 已移除该 MCP Server 授权，拒绝恢复执行")
    raw_name = approval.tool_name.removeprefix(f"mcp_{srv.id}_")
    if raw_name in set(srv.disabled_tools or []):
        raise AppError(403, "MCP_TOOL_DISABLED", f"MCP 工具 {raw_name} 已被禁用，拒绝恢复执行")
    policy = (srv.tool_policies_json or {}).get(raw_name)
    if isinstance(policy, dict) and policy.get("enabled") is False:
        raise AppError(403, "MCP_TOOL_DISABLED", f"MCP 工具 {raw_name} 已被本地策略禁用")


def _revalidate_platform_approval(
    approval: AgentApproval, agent_cfg: AgentConfig | None, *, user_rank: int, effective_role: str
) -> None:
    spec = PLATFORM_TOOLS.get(approval.tool_name)
    if spec is None:
        raise AppError(403, "TOOL_REVOKED", f"工具 {approval.tool_name} 已下线，拒绝恢复执行")
    if user_rank < PROJECT_ROLE_RANK.get(spec.permission, 99):
        raise AppError(403, "APPROVAL_PERMISSION_REVOKED", f"当前角色 ({effective_role}) 无权执行工具 {approval.tool_name}")
    if agent_cfg is not None and approval.tool_name not in set(agent_cfg.allowed_tools or []):
        raise AppError(403, "APPROVAL_PERMISSION_REVOKED", f"Agent 已移除工具 {approval.tool_name} 授权，拒绝恢复执行")
    current_ver = str(getattr(spec, "version", "1.0"))
    if approval.tool_version and approval.tool_version != current_ver:
        raise AppError(409, "APPROVAL_TOOL_VERSION_CHANGED", f"工具 {approval.tool_name} 版本已变更，需要重新审批")


def revalidate_approval_authorization(
    db: Session,
    auth: AuthContext,
    task: SuperAgentTask,
    worker: SuperAgentWorkerRun,
    cont: SuperAgentWorkerContinuation,
    approval: AgentApproval,
    agent_cfg: AgentConfig | None = None,
) -> None:
    """续跑前强制重验用户/团队/Agent/工具/MCP 授权、版本、试次与任务状态，任一失效 fail-closed。"""
    if task.phase in TERMINAL_TASK_PHASES or task.status in {"cancelled", "timeout", "failed", "succeeded"}:
        raise AppError(409, "TASK_ALREADY_TERMINAL", f"任务已处于终态（{task.phase}），禁止通过审批恢复执行")
    if cont.plan_version != worker.plan_version or cont.project_id != task.project_id:
        raise AppError(409, "CONTINUATION_STALE", "续跑快照所属计划版本或项目已变更，拒绝恢复")
    if cont.attempt_no != worker.attempt_no or approval.attempt_no != worker.attempt_no:
        raise AppError(409, "APPROVAL_ATTEMPT_STALE", "审批绑定的执行试次已过期，需要重新审批")

    ctx = resolve_project_context(db, auth, task.project_id, min_role="tester")
    user_rank = PROJECT_ROLE_RANK.get(ctx.effective_role, 0)
    if task.team_id:
        team = db.get(AgentTeam, task.team_id)
        if team is None or not team.enabled:
            raise AppError(403, "TEAM_DISABLED", "关联协作团队已停用，拒绝恢复审批执行")
    if agent_cfg is not None and (not agent_cfg.enabled or agent_cfg.deleted_at is not None):
        raise AppError(403, "AGENT_DISABLED", "关联 Worker Agent 已停用或删除，拒绝恢复审批执行")

    if approval.tool_source == "mcp":
        _revalidate_mcp_approval(db, task, approval, agent_cfg, user_rank=user_rank, effective_role=ctx.effective_role)
        return
    _revalidate_platform_approval(approval, agent_cfg, user_rank=user_rank, effective_role=ctx.effective_role)


def claim_approval_for_execution(
    approval: AgentApproval,
    *,
    expected_hash: str,
    allow_idempotent_reclaim: bool = False,
    lease_seconds: int = APPROVAL_CLAIM_LEASE_SECONDS,
) -> tuple[str, str]:
    """将已批准审批原子转入 executing 并颁发 operation_id 与 fencing claim_token（不提前标 executed）。"""
    if approval.args_hash != expected_hash:
        raise AppError(409, "APPROVAL_ARGS_CHANGED", "工具参数已变化，需要重新审批")
    now = datetime.now(UTC)
    if approval.expires_at is not None and approval.expires_at <= now:
        approval.status = "expired"
        raise AppError(409, "APPROVAL_EXPIRED", "审批已过期")
    if approval.status in {"executed", "rejected", "expired", "failed", "uncertain"} or approval.consumed_at is not None:
        raise AppError(409, "APPROVAL_REPLAYED", f"审批已处于终态/已消费（{approval.status}），禁止重复领取")
    if approval.status == "executing":
        if not allow_idempotent_reclaim:
            raise AppError(409, "APPROVAL_ALREADY_EXECUTING", "审批已在执行中，禁止重复并发领取")
        if approval.claim_expires_at is not None and approval.claim_expires_at > now:
            raise AppError(409, "APPROVAL_LEASE_ACTIVE", "审批执行租约仍有效，禁止并发重入")
    elif approval.status != "approved":
        raise AppError(409, "APPROVAL_NOT_GRANTED", "工具调用尚未获批")

    if not approval.operation_id:
        approval.operation_id = f"op-{approval.id}-{uuid.uuid4().hex[:12]}"
    approval.claim_token = uuid.uuid4().hex
    approval.claim_expires_at = now + timedelta(seconds=lease_seconds)
    approval.status = "executing"
    return approval.operation_id, approval.claim_token


def read_persisted_approval_receipt(approval_id: int) -> dict[str, Any] | None:
    """读取已持久化的终态执行回执（executed / failed / uncertain）。"""
    with SessionLocal() as side:
        ap = side.get(AgentApproval, approval_id)
        if ap is None:
            return None
        if ap.status in {"executed", "failed", "uncertain"}:
            return {
                "status": ap.status,
                "operation_id": ap.operation_id,
                "execution_result": ap.execution_result,
                "receipt": dict(ap.receipt_json or {}),
            }
        return None


def _write_receipt_in_session(
    side: Session,
    approval_id: int,
    *,
    claim_token: str,
    outcome: Literal["executed", "failed", "uncertain"],
    safe_result: Any,
    safe_error: str,
    safe_provider: Any,
    supports_idempotency: bool,
    now: datetime,
) -> dict[str, Any]:
    ap = side.scalar(select(AgentApproval).where(AgentApproval.id == approval_id).with_for_update())
    if ap is None:
        raise AppError(404, "APPROVAL_NOT_FOUND", "审批记录不存在")
    if ap.status in {"executed", "failed", "uncertain"}:
        return dict(ap.receipt_json or {})
    if claim_token and ap.claim_token and ap.claim_token != claim_token:
        raise AppError(409, "APPROVAL_CLAIM_STALE", "审批执行租约令牌已失效，拒绝写入过期回执")
    ap.status = outcome
    ap.consumed_at = now
    ap.claim_expires_at = None
    if safe_result is not None:
        ap.execution_result = safe_result
    receipt = {
        "operation_id": ap.operation_id,
        "outcome": outcome,
        "supports_idempotency": supports_idempotency,
        "result": safe_result,
        "error": safe_error,
        "provider_receipt": safe_provider,
        "recorded_at": now.isoformat(),
    }
    ap.receipt_json = receipt
    side.commit()
    return receipt


def record_approval_execution_receipt(
    approval_id: int,
    *,
    claim_token: str,
    outcome: Literal["executed", "failed", "uncertain"],
    result: dict[str, Any] | None = None,
    error: str = "",
    provider_receipt: dict[str, Any] | None = None,
    supports_idempotency: bool = False,
    db: Session | None = None,
) -> dict[str, Any]:
    """按 claim_token 围栏校验并原子持久化真实工具执行回执（先于模型续跑提交）。"""
    now = datetime.now(UTC)
    safe_result = redact_sensitive_data(result, max_depth=20) if result is not None else None
    safe_error = redact_sensitive_text(error)[:1000] if error else ""
    safe_provider = redact_sensitive_data(provider_receipt or {}, max_depth=12)

    if db is not None:
        return _write_receipt_in_session(
            db, approval_id, claim_token=claim_token, outcome=outcome,
            safe_result=safe_result, safe_error=safe_error, safe_provider=safe_provider,
            supports_idempotency=supports_idempotency, now=now,
        )
    with SessionLocal() as side:
        return _write_receipt_in_session(
            side, approval_id, claim_token=claim_token, outcome=outcome,
            safe_result=safe_result, safe_error=safe_error, safe_provider=safe_provider,
            supports_idempotency=supports_idempotency, now=now,
        )


def suspend_for_uncertain_outcome(
    db: Session,
    *,
    task: SuperAgentTask,
    worker: SuperAgentWorkerRun,
    cont: SuperAgentWorkerContinuation | None,
    approval_id: int,
    operation_id: str,
    diagnostics: str,
) -> dict[str, Any]:
    """将不确定副作用结果显式挂起并生成人工对账事项，绝不盲目重试。"""
    now = datetime.now(UTC)
    safe_diag = redact_sensitive_text(diagnostics)[:1000]
    ap = db.scalar(select(AgentApproval).where(AgentApproval.id == approval_id).with_for_update())
    if ap is not None:
        if ap.status != "uncertain":
            ap.status = "uncertain"
            ap.consumed_at = ap.consumed_at or now
            ap.claim_expires_at = None
        receipt = dict(ap.receipt_json or {})
        receipt.update({"operation_id": operation_id or ap.operation_id, "outcome": "uncertain", "diagnostics": safe_diag, "updated_at": now.isoformat()})
        ap.receipt_json = receipt

    if cont is not None:
        cont.status = "pending_approval"

    req = SuperAgentHumanRequest(
        project_id=task.project_id,
        task_id=task.id,
        worker_run_id=worker.id,
        approval_id=approval_id,
        request_type="risk_approval",
        title=f"工具执行结果不确定，需人工核对：{ap.tool_name if ap else '外部工具'}"[:240],
        prompt=f"操作 {operation_id or (ap.operation_id if ap else '')} 远端副作用可能已发生（{safe_diag}）。请核对目标系统后再确认已完成或升级处理，切勿直接重复执行。",
        payload_json={
            "approval_id": approval_id,
            "continuation_id": cont.id if cont else None,
            "operation_id": operation_id or (ap.operation_id if ap else ""),
            "tool_name": ap.tool_name if ap else "",
            "tool_source": ap.tool_source if ap else "platform",
            "args_redacted": redact_sensitive_data(ap.actual_args or {}) if ap else {},
            "approval_status": "uncertain",
            "outcome_uncertain": True,
            "diagnostics": safe_diag,
            "allowed_actions": ["confirmed_succeeded", "confirmed_failed", "escalated"],
        },
        bound_revision=worker.plan_version,
        impact_summary="外部效果不确定，已暂停当前分支以防重复副作用（其余独立分支不受影响）",
        risk_level="high",
        status="pending",
        requested_by_worker=worker.node_key,
    )
    db.add(req)
    db.flush()
    if ap is not None:
        ap.human_request_id = req.id

    worker.status, worker.phase = "waiting_approval", "waiting_approval"
    worker.status_reason = "外部工具执行结果不确定，等待人工核对（禁止盲目重试）"
    if worker.job_id and (job := db.get(Job, worker.job_id)) is not None:
        job.status, job.phase = "waiting_approval", "waiting_approval"

    emit_event(
        db, project_id=task.project_id, task_id=task.id, session_id=task.session_id,
        worker_run_id=worker.id, job_id=worker.job_id,
        event_family="approval.uncertain",
        payload={"approval_id": approval_id, "operation_id": operation_id, "human_request_id": req.id, "diagnostics": safe_diag},
    )
    db.commit()
    return {
        "suspended": True,
        "uncertain": True,
        "worker_run_id": worker.id,
        "approval_id": approval_id,
        "operation_id": operation_id,
        "human_request_id": req.id,
        "status": "waiting_approval",
        "phase": "waiting_approval",
    }


def reconcile_uncertain_approval(
    db: Session,
    auth: AuthContext,
    project_id: int,
    approval_id: int,
    *,
    reconciliation: str,
    note: str = "",
    provider_receipt: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """人工或供应商对账收敛不确定审批：绝不重放已发生副作用，直接将确认结果或拒绝喂回原历史。"""
    resolve_project_context(db, auth, project_id, min_role="tester")
    ap = db.scalar(select(AgentApproval).where(AgentApproval.id == approval_id, AgentApproval.project_id == project_id).with_for_update())
    if ap is None:
        raise AppError(404, "APPROVAL_NOT_FOUND", "审批记录不存在")
    if ap.status != "uncertain":
        raise AppError(409, "APPROVAL_NOT_UNCERTAIN", f"审批当前状态为 {ap.status}，无需不确定态对账")

    now = datetime.now(UTC)
    safe_note = redact_sensitive_text(note)[:500]
    receipt = dict(ap.receipt_json or {})
    if reconciliation == "confirmed_succeeded":
        ap.status = "executed"
        ap.execution_result = redact_sensitive_data(provider_receipt or {"reconciled": True, "note": safe_note or "人工核对确认远端执行成功"})
        receipt.update({"outcome": "executed", "reconciled": "confirmed_succeeded", "reconciled_by": auth.user_id, "reconciled_at": now.isoformat(), "result": ap.execution_result})
    else:
        ap.status = "failed"
        ap.decision_note = safe_note or "人工核对确认失败或升级终止，未重复执行"
        receipt.update({"outcome": "failed", "reconciled": reconciliation, "reconciled_by": auth.user_id, "reconciled_at": now.isoformat(), "error": ap.decision_note})
    ap.receipt_json = receipt

    should_schedule = False
    if ap.continuation_id:
        cont = db.scalar(select(SuperAgentWorkerContinuation).where(SuperAgentWorkerContinuation.id == ap.continuation_id).with_for_update())
        task = db.get(SuperAgentTask, cont.task_id) if cont else None
        if task is not None and task.phase in TERMINAL_TASK_PHASES:
            raise AppError(409, "TASK_ALREADY_TERMINAL", f"任务已处于终态（{task.phase}），无法恢复执行")
        if cont is not None:
            cont.status = "resuming"
            worker = db.get(SuperAgentWorkerRun, cont.worker_run_id)
            if worker is not None and worker.phase == "waiting_approval":
                worker.status, worker.phase, worker.status_reason = "queued", "queued", "不确定态已完成对账，准备携带已确认回执续跑"
                if worker.job_id and (child_job := db.get(Job, worker.job_id)):
                    child_job.status, child_job.phase, child_job.worker_id = "queued", "queued", ""
                if task is not None:
                    task.phase, task.status = "running", "running"
                should_schedule = True
    emit_event(
        db, project_id=project_id, task_id=ap.task_id, session_id=ap.session_id,
        worker_run_id=ap.worker_run_id, job_id=ap.job_id,
        event_family="approval.reconciled",
        payload={"approval_id": ap.id, "operation_id": ap.operation_id, "reconciliation": reconciliation, "status": ap.status},
    )
    return {"approval_id": ap.id, "status": ap.status, "should_schedule": should_schedule}
