"""F2 Worker 延迟工具审批持久化续跑模块。

核心契约：
- 挂起时将 Worker 原始 Pydantic AI ModelMessage 历史与精确调用参数 Fernet 加密落库，
  并绑定 tool_call_id、参数哈希、计划版本、试次、模型配置快照、工具版本与授权上下文；
- 同步生成 SuperAgentHumanRequest(request_type="risk_approval") 供工作台与 Inbox 审阅；
- 批准或拒绝均唤醒原 Worker 沿同一条历史以 Pydantic AI DeferredToolResults 续跑，
  批准路径通过事务性 claim_approval_once 保证单次消费、防重放与幂等。
"""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic_ai import DeferredToolRequests, DeferredToolResults, ToolApproved, ToolDenied
from pydantic_ai.messages import ModelMessagesTypeAdapter
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.deps import AuthContext, resolve_project_context
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_data, redact_sensitive_text
from app.modules.agents.approval_execution import (
    UncertainToolOutcomeError,
    check_tool_supports_idempotency,
    claim_approval_for_execution,
    revalidate_approval_authorization,
)
from app.modules.agents.closure_models import SuperAgentWorkerContinuation
from app.modules.agents.event_store import TERMINAL_TASK_PHASES, emit_event
from app.modules.agents.models import AgentApproval, AgentConfig
from app.modules.agents.role_runtime import RoleResult
from app.modules.agents.run_persistence import persist_deferred_approvals
from app.modules.agents.tool_registry import PLATFORM_TOOLS
from app.modules.agents.toolset_builder import AgentRunDeps
from app.modules.agents.workspace_models import SuperAgentHumanRequest, SuperAgentTask, SuperAgentWorkerRun
from app.modules.execution.models import Job

MAX_CONTINUATION_ROUNDS = 4


def _serialize_encrypted_messages(messages: list[Any]) -> str:
    if not messages:
        return ""
    raw = ModelMessagesTypeAdapter.dump_json(messages).decode("utf-8")
    return encrypt_secret(raw)


def _deserialize_encrypted_messages(blob: str) -> list[Any]:
    if not blob:
        return []
    raw = decrypt_secret(blob)
    return list(ModelMessagesTypeAdapter.validate_json(raw))


def _resolve_tool_metadata(tool_name: str, deferred: DeferredToolRequests, call_id: str) -> tuple[str, int | None, str]:
    meta = (getattr(deferred, "metadata", None) or {}).get(call_id) or {}
    source = str(meta.get("tool_source") or ("mcp" if tool_name.startswith("mcp_") else "platform"))
    mcp_id = meta.get("mcp_server_id")
    if source == "platform" and tool_name in PLATFORM_TOOLS:
        version = str(getattr(PLATFORM_TOOLS[tool_name], "version", "1.0"))
    else:
        version = str(meta.get("tool_version") or "1.0")
    return source, int(mcp_id) if mcp_id is not None else None, version


def _bind_continuation_approvals(
    db: Session,
    *,
    task: SuperAgentTask,
    worker: SuperAgentWorkerRun,
    continuation: SuperAgentWorkerContinuation,
    deferred: DeferredToolRequests,
    created: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    summary: list[dict[str, Any]] = []
    for item in created:
        approval = db.get(AgentApproval, item["approval_id"])
        if approval is None:
            continue
        source, mcp_id, tool_ver = _resolve_tool_metadata(approval.tool_name, deferred, approval.tool_call_id)
        approval.task_id = task.id
        approval.worker_run_id = worker.id
        approval.job_id = worker.job_id
        approval.scope_version = worker.plan_version
        approval.attempt_no = worker.attempt_no
        approval.operation_id = approval.operation_id or f"op-{approval.id}-{uuid.uuid4().hex[:12]}"
        approval.continuation_id = continuation.id
        approval.tool_source = source
        approval.mcp_server_id = mcp_id
        approval.tool_version = tool_ver
        supports_idem = check_tool_supports_idempotency(db, approval)

        req = SuperAgentHumanRequest(
            project_id=task.project_id,
            task_id=task.id,
            worker_run_id=worker.id,
            approval_id=approval.id,
            request_type="risk_approval",
            title=f"审批高风险工具调用：{approval.tool_name}"[:240],
            prompt=(
                f"节点「{worker.title}」请求调用工具 {approval.tool_name}"
                f"（风险等级：{approval.risk_level}），请确认参数与影响范围后批准或拒绝。"
            ),
            payload_json={
                "approval_id": approval.id,
                "continuation_id": continuation.id,
                "operation_id": approval.operation_id,
                "tool_call_id": approval.tool_call_id,
                "tool_name": approval.tool_name,
                "tool_source": source,
                "mcp_server_id": mcp_id,
                "supports_idempotency": supports_idem,
                "approval_status": "pending",
                "args_redacted": redact_sensitive_data(approval.actual_args or {}),
                "args_hash": approval.args_hash,
                "expires_at": approval.expires_at.isoformat() if approval.expires_at else None,
            },
            bound_revision=worker.plan_version,
            impact_summary=approval.impact_summary,
            risk_level="high" if "high" in approval.risk_level else "medium",
            status="pending",
            requested_by_worker=worker.node_key,
        )
        db.add(req)
        db.flush()
        approval.human_request_id = req.id
        summary.append(
            {
                "approval_id": approval.id,
                "human_request_id": req.id,
                "operation_id": approval.operation_id,
                "tool_call_id": approval.tool_call_id,
                "tool_name": approval.tool_name,
                "tool_source": source,
                "tool_version": tool_ver,
                "supports_idempotency": supports_idem,
                "args_hash": approval.args_hash,
                "args_redacted": redact_sensitive_data(approval.actual_args or {}),
            }
        )
    return summary


def _collect_exact_args(deferred: DeferredToolRequests) -> dict[str, dict[str, Any]]:
    exact: dict[str, dict[str, Any]] = {}
    for call in getattr(deferred, "approvals", None) or []:
        cid = str(getattr(call, "tool_call_id", "") or "")
        exact[cid] = call.args_as_dict() if hasattr(call, "args_as_dict") else (call.args if isinstance(call.args, dict) else {})
    return exact


def suspend_worker_for_approval(
    db: Session, task: SuperAgentTask, worker: SuperAgentWorkerRun, deferred: DeferredToolRequests,
    deps: AgentRunDeps, model: RoleResult, *, prior_loop_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """持久化加密续跑快照、审批单与 Inbox 事项，并释放当前执行槽位让兄弟节点继续推进。"""
    loop_prev = prior_loop_state or {}
    next_round = int(loop_prev.get("continuation_round") or 0) + 1
    if next_round > MAX_CONTINUATION_ROUNDS:
        raise AppError(409, "CONTINUATION_LIMIT_EXCEEDED", f"单节点延迟审批续跑轮次已超过上限（{MAX_CONTINUATION_ROUNDS}）")

    created = persist_deferred_approvals(deps, deferred)
    continuation = SuperAgentWorkerContinuation(
        project_id=task.project_id, task_id=task.id, worker_run_id=worker.id, job_id=worker.job_id,
        plan_version=worker.plan_version, attempt_no=worker.attempt_no, status="pending_approval",
        encrypted_messages_blob=_serialize_encrypted_messages(model.all_messages),
        encrypted_args_blob=encrypt_secret(json.dumps(_collect_exact_args(deferred), ensure_ascii=False, default=str)),
        deferred_calls_json=[],
        model_snapshot_json={"model_config_id": model.model.id if model.model else None, "model_id": model.metadata()["model_id"], "provider": model.metadata()["provider"]},
        auth_context_json={"actor_user_id": deps.auth.user_id, "user_project_role": deps.user_project_role, "project_id": deps.project_id, "organization_id": deps.organization_id},
        loop_state_json={
            "continuation_round": next_round, "max_rounds": MAX_CONTINUATION_ROUNDS,
            "cumulative_tool_calls": int(loop_prev.get("cumulative_tool_calls") or 0) + deps.tool_call_count,
            "cumulative_model_calls": int(loop_prev.get("cumulative_model_calls") or 0) + 1,
        },
        expires_at=datetime.now(UTC) + timedelta(minutes=30),
    )
    db.add(continuation)
    db.flush()
    deferred_calls_summary = _bind_continuation_approvals(db, task=task, worker=worker, continuation=continuation, deferred=deferred, created=created)
    continuation.deferred_calls_json = deferred_calls_summary
    worker.input_json = {
        **(worker.input_json or {}),
        "continuation": {
            "continuation_id": continuation.id, "call_ids": [item["tool_call_id"] for item in created],
            "args_hashes": {item["tool_call_id"]: item["args_hash"] for item in created},
            "plan_version": worker.plan_version, "attempt_no": worker.attempt_no,
        },
    }
    worker.status, worker.phase, worker.status_reason = "waiting_approval", "waiting_approval", "等待人工审批受控工具调用（独立兄弟节点继续执行）"
    worker.usage_json = _usage(model)
    if worker.job_id and (job := db.get(Job, worker.job_id)) is not None:
        job.status, job.phase = "waiting_approval", "waiting_approval"
    emit_event(
        db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, worker_run_id=worker.id, job_id=worker.job_id,
        event_family="approval.required", payload={"worker_run_id": worker.id, "continuation_id": continuation.id, "approvals": deferred_calls_summary},
    )
    emit_event(
        db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, worker_run_id=worker.id, job_id=worker.job_id,
        event_family="human.input.required", payload={"request_type": "risk_approval", "worker_run_id": worker.id, "continuation_id": continuation.id},
    )
    db.commit()
    return {
        "suspended": True, "worker_run_id": worker.id, "continuation_id": continuation.id,
        "status": "waiting_approval", "phase": "waiting_approval", "approvals": deferred_calls_summary, "usage": worker.usage_json,
    }


def decide_worker_approval(
    db: Session, auth: AuthContext, project_id: int, approval_id: int, *,
    approve: bool, decision_note: str = "", idempotency_key: str | None = None,
) -> dict[str, Any]:
    """裁决 Worker 工具审批并唤醒原历史续跑（批准与拒绝均回归同一 Worker 历史）。"""
    resolve_project_context(db, auth, project_id, min_role="tester")
    approval = db.scalar(select(AgentApproval).where(AgentApproval.id == approval_id, AgentApproval.project_id == project_id).with_for_update())
    if approval is None:
        raise AppError(404, "APPROVAL_NOT_FOUND", "审批记录不存在")
    if idempotency_key and approval.idempotency_key == idempotency_key and approval.status != "pending":
        return {"approval_id": approval.id, "status": approval.status, "should_schedule": False, "idempotent_reused": True}
    if approval.status != "pending":
        raise AppError(409, "APPROVAL_REPLAYED", f"该审批已处于 {approval.status} 状态，禁止重复裁决")
    now = datetime.now(UTC)
    if approval.expires_at is not None and approval.expires_at <= now:
        approval.status = "expired"
        db.flush()
        raise AppError(409, "APPROVAL_EXPIRED", "审批已过期，请重新发起")
    if approval.task_id and (linked_task := db.get(SuperAgentTask, approval.task_id)) is not None:
        if linked_task.phase in TERMINAL_TASK_PHASES or linked_task.status in {"cancelled", "timeout", "failed", "succeeded"}:
            raise AppError(409, "TASK_ALREADY_TERMINAL", f"任务已处于终态（{linked_task.phase}），无法通过审批恢复执行")

    approval.status = "approved" if approve else "rejected"
    approval.decided_by, approval.decided_at = auth.user_id, now
    approval.decision_note = redact_sensitive_text(decision_note or "")[:500]
    if idempotency_key:
        approval.idempotency_key = idempotency_key[:120]
    if approval.human_request_id and (req := db.get(SuperAgentHumanRequest, approval.human_request_id)) and req.status == "pending":
        req.status, req.decided_by, req.decided_at = approval.status, auth.user_id, now
        req.response_json = {"decision": approval.status, "comment": approval.decision_note}
    emit_event(
        db, project_id=project_id, task_id=approval.task_id, session_id=approval.session_id,
        worker_run_id=approval.worker_run_id, job_id=approval.job_id,
        event_family="approval.approved" if approve else "approval.rejected",
        payload={"approval_id": approval.id, "tool_name": approval.tool_name, "tool_call_id": approval.tool_call_id},
    )

    should_schedule = False
    if approval.continuation_id:
        cont = db.scalar(select(SuperAgentWorkerContinuation).where(SuperAgentWorkerContinuation.id == approval.continuation_id).with_for_update())
        siblings = list(db.scalars(select(AgentApproval).where(AgentApproval.continuation_id == approval.continuation_id)).all())
        if cont is not None and all(item.status != "pending" for item in siblings):
            cont.status = "resuming"
            worker = db.get(SuperAgentWorkerRun, cont.worker_run_id)
            if worker is not None and worker.phase == "waiting_approval":
                worker.status, worker.phase, worker.status_reason = "queued", "queued", "审批裁决完成，准备沿原对话历史续跑"
                if worker.job_id and (child_job := db.get(Job, worker.job_id)):
                    child_job.status, child_job.phase, child_job.worker_id = "queued", "queued", ""
                if (task := db.get(SuperAgentTask, cont.task_id)) is not None and task.phase not in TERMINAL_TASK_PHASES:
                    task.phase, task.status = "running", "running"
                    if task.parent_job_id and (parent := db.get(Job, task.parent_job_id)):
                        parent.phase, parent.status = "running", "running"
                    should_schedule = True
    return {"approval_id": approval.id, "status": approval.status, "should_schedule": should_schedule}


def _resolve_approval_for_continuation(
    db: Session,
    *,
    auth: AuthContext,
    task: SuperAgentTask,
    worker: SuperAgentWorkerRun,
    cont: SuperAgentWorkerContinuation,
    row: AgentApproval,
    exact_args_map: dict[str, dict[str, Any]],
    agent_cfg: AgentConfig | None,
    deferred_decisions: dict[str, Any],
    deferred_calls: dict[str, Any],
    deferred_metadata: dict[str, dict[str, Any]],
) -> None:
    call_meta = next((c for c in (cont.deferred_calls_json or []) if c.get("tool_call_id") == row.tool_call_id), {})
    expected_hash = str(call_meta.get("args_hash") or row.args_hash)
    supports_idem = bool(call_meta.get("supports_idempotency")) or check_tool_supports_idempotency(db, row)

    if row.status in {"rejected", "expired", "failed"}:
        if row.status == "expired":
            reason = "工具调用已被拒绝：审批已过期"
        elif row.status == "failed":
            reason = f"工具调用未执行成功：{row.decision_note}" if row.decision_note else "工具调用未执行成功：已确认失败"
        else:
            reason = f"工具调用已被拒绝：{row.decision_note}" if row.decision_note else "工具调用已被拒绝：人工已拒绝该工具调用"
        deferred_decisions[row.tool_call_id] = ToolDenied(message=reason)
        return

    revalidate_approval_authorization(db, auth, task, worker, cont, row, agent_cfg=agent_cfg)
    if row.status == "executed":
        persisted = row.execution_result if row.execution_result is not None else (row.receipt_json or {}).get("result") or {"reused_receipt": True}
        deferred_calls[row.tool_call_id] = json.dumps(persisted, ensure_ascii=False)[:6000]
        return
    if row.status == "uncertain":
        diag = str((row.receipt_json or {}).get("diagnostics") or (row.receipt_json or {}).get("error") or "外部工具结果不确定")
        raise UncertainToolOutcomeError(row.id, row.operation_id, diag, continuation_id=cont.id)
    if row.status == "executing":
        if not supports_idem:
            row.status, row.claim_expires_at = "uncertain", None
            row.consumed_at = row.consumed_at or datetime.now(UTC)
            diag = "上次执行在写入结果回执前中断，且工具不支持幂等键，外部副作用结果不确定"
            row.receipt_json = {**(row.receipt_json or {}), "outcome": "uncertain", "diagnostics": diag}
            db.commit()
            raise UncertainToolOutcomeError(row.id, row.operation_id, diag, continuation_id=cont.id)
        op_id, claim_tok = claim_approval_for_execution(row, expected_hash=expected_hash, allow_idempotent_reclaim=True)
    else:
        op_id, claim_tok = claim_approval_for_execution(row, expected_hash=expected_hash)

    deferred_decisions[row.tool_call_id] = ToolApproved(override_args=exact_args_map.get(row.tool_call_id))
    deferred_metadata[row.tool_call_id] = {
        "approval_id": row.id, "operation_id": op_id, "claim_token": claim_tok, "supports_idempotency": supports_idem,
    }


def prepare_worker_continuation(
    db: Session,
    auth: AuthContext,
    task: SuperAgentTask,
    worker: SuperAgentWorkerRun,
    *,
    agent_cfg: AgentConfig | None = None,
) -> tuple[SuperAgentWorkerContinuation, list[Any], DeferredToolResults, dict[str, Any]] | None:
    """加载待续跑快照：重验权限/版本/试次/非终态，认领 executing 租约或复用已持久化回执构造 DeferredToolResults。"""
    cont = db.scalar(
        select(SuperAgentWorkerContinuation)
        .where(
            SuperAgentWorkerContinuation.worker_run_id == worker.id,
            SuperAgentWorkerContinuation.status == "resuming",
        )
        .order_by(SuperAgentWorkerContinuation.id.desc())
        .with_for_update()
    )
    if cont is None:
        return None
    if cont.plan_version != worker.plan_version or cont.project_id != task.project_id or cont.attempt_no != worker.attempt_no:
        cont.status = "expired"
        db.commit()
        raise AppError(409, "CONTINUATION_STALE", "续跑快照所属计划版本、试次或项目已变更，拒绝恢复")
    resolve_project_context(db, auth, task.project_id, min_role="tester")

    messages = _deserialize_encrypted_messages(cont.encrypted_messages_blob)
    exact_args_map: dict[str, dict[str, Any]] = json.loads(decrypt_secret(cont.encrypted_args_blob)) if cont.encrypted_args_blob else {}
    approvals_rows = list(
        db.scalars(
            select(AgentApproval)
            .where(AgentApproval.continuation_id == cont.id)
            .order_by(AgentApproval.id.asc())
            .with_for_update()
        ).all()
    )
    deferred_decisions: dict[str, Any] = {}
    deferred_calls: dict[str, Any] = {}
    deferred_metadata: dict[str, dict[str, Any]] = {}
    for row in approvals_rows:
        _resolve_approval_for_continuation(
            db, auth=auth, task=task, worker=worker, cont=cont, row=row, exact_args_map=exact_args_map,
            agent_cfg=agent_cfg, deferred_decisions=deferred_decisions, deferred_calls=deferred_calls,
            deferred_metadata=deferred_metadata,
        )

    # 在触发外部工具调用前提交 executing 租约，确保崩溃可观测且围栏生效
    db.commit()
    return (
        cont,
        messages,
        DeferredToolResults(calls=deferred_calls, approvals=deferred_decisions, metadata=deferred_metadata),
        dict(cont.loop_state_json or {}),
    )


def claim_approval_once(approval: AgentApproval, expected_hash: str) -> tuple[str, str]:
    """兼容入口：将审批原子转入 executing（重复领取保持 APPROVAL_REPLAYED 兼容错误码）。"""
    try:
        return claim_approval_for_execution(approval, expected_hash=expected_hash)
    except AppError as exc:
        if exc.code == "APPROVAL_ALREADY_EXECUTING":
            raise AppError(409, "APPROVAL_REPLAYED", exc.message) from exc
        raise


def _usage(model: RoleResult) -> dict[str, Any]:
    return {
        "input_tokens": model.input_tokens,
        "output_tokens": model.output_tokens,
        "total_tokens": model.input_tokens + model.output_tokens,
        "usage_source": model.usage_source,
        "actual_billed_cost_usd": model.actual_billed_cost,
        "actual_cost_usd": float(model.actual_billed_cost) if model.actual_billed_cost is not None else 0.0,
        "estimated_cost_usd": float(model.estimated_cost),
    }
