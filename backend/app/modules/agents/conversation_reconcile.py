"""SuperAgent 过期会话轮次单次对账服务（E0 租约过期防重放写工具）。

核心不变量：
- Worker 宕机或租约过期时优先采纳已提交的任务或助手消息，收敛为单一完成态；
- 对存在不确定副作用或已完成单次对账的轮次绝不盲目重放写操作工具，而是显式标记 `TURN_LEASE_EXPIRED_RECONCILED`。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.agents.closure_models import SuperAgentIdempotencyRecord
from app.modules.agents.conversation_turns import build_turn_task_idempotency_key
from app.modules.agents.event_store import emit_event
from app.modules.agents.models import AgentMessage
from app.modules.agents.workspace_models import SuperAgentTask


def find_committed_turn_task(
    db: Session,
    *,
    project_id: int,
    actor_user_id: int,
    session_id: int,
    client_message_id: str,
) -> SuperAgentTask | None:
    """按会话作用域化的确定性任务幂等键查找已提交任务（用于崩溃与租约过期恢复）。"""
    task_key = build_turn_task_idempotency_key(session_id, client_message_id)
    idem = db.scalar(
        select(SuperAgentIdempotencyRecord).where(
            SuperAgentIdempotencyRecord.project_id == project_id,
            SuperAgentIdempotencyRecord.actor_user_id == actor_user_id,
            SuperAgentIdempotencyRecord.operation == "superagent.task.create",
            SuperAgentIdempotencyRecord.idempotency_key == task_key,
        )
    )
    if idem is None:
        return None
    return db.scalar(
        select(SuperAgentTask).where(
            SuperAgentTask.id == idem.resource_id,
            SuperAgentTask.project_id == project_id,
            SuperAgentTask.session_id == session_id,
        )
    )


def _reconcile_committed_task(
    db: Session,
    rec: SuperAgentIdempotencyRecord,
    snap: dict[str, Any],
    *,
    session_id: int,
    user_msg_id: int,
    existing_task: SuperAgentTask,
) -> dict[str, Any]:
    reply_text = str(snap.get("checkpoint_reply") or snap.get("reply") or "")
    assistant_id = snap.get("assistant_message_id")
    if not reply_text and assistant_id:
        msg_row = db.get(AgentMessage, int(assistant_id))
        if msg_row is not None and msg_row.session_id == session_id:
            reply_text = msg_row.content
    result = {
        "session_id": session_id, "client_message_id": rec.idempotency_key, "user_message_id": user_msg_id,
        "task_id": existing_task.id, "task_phase": existing_task.phase, "task_created": True,
        "message_id": assistant_id,
        "reply": reply_text or f"已恢复协作任务「{existing_task.title}」，请在右侧工作区查看进展。",
        "turn_phase": "completed", "idempotent_reused": True, "recovered_from_checkpoint": True,
    }
    snap.update({
        "phase": "completed", "task_id": existing_task.id, "task_phase": existing_task.phase,
        "task_created": True, "reply": result["reply"], "result": result, "reconciled": True,
    })
    rec.status, rec.lease_expires_at, rec.response_json = "completed", None, snap
    db.commit()
    return result


def _reconcile_committed_message(
    db: Session,
    rec: SuperAgentIdempotencyRecord,
    snap: dict[str, Any],
    *,
    session_id: int,
    user_msg_id: int,
) -> dict[str, Any] | None:
    assistant_id = snap.get("assistant_message_id")
    kind = str(snap.get("checkpoint_kind") or "")
    if not assistant_id or kind not in {"answer", "clarify"}:
        return None
    msg_row = db.scalar(
        select(AgentMessage).where(
            AgentMessage.id == int(assistant_id),
            AgentMessage.session_id == session_id,
            AgentMessage.role == "assistant",
        )
    )
    if msg_row is None:
        return None
    detail = dict(msg_row.structured_output or {})
    result: dict[str, Any] = {
        "session_id": session_id, "client_message_id": rec.idempotency_key, "user_message_id": user_msg_id,
        "task_id": snap.get("task_id"), "task_created": False, "message_id": msg_row.id,
        "reply": msg_row.content, **detail, "turn_phase": "completed",
        "idempotent_reused": True, "recovered_from_checkpoint": True,
    }
    if kind == "clarify":
        result["clarification_pending"] = True
    snap.update({"phase": "completed", "reply": msg_row.content, "result": result, "reconciled": True})
    rec.status, rec.lease_expires_at, rec.response_json = "completed", None, snap
    db.commit()
    return result


def reconcile_expired_turn_record(
    db: Session,
    rec: SuperAgentIdempotencyRecord,
    *,
    session_id: int,
    allow_single_takeover: bool = True,
) -> dict[str, Any] | None:
    """租约过期单次对账：优先采纳已提交任务/消息，绝不盲目重放写操作工具。"""
    snap = dict(rec.response_json or {})
    user_msg_id = int(snap.get("user_message_id") or rec.resource_id)
    existing_task = find_committed_turn_task(
        db,
        project_id=rec.project_id,
        actor_user_id=rec.actor_user_id,
        session_id=session_id,
        client_message_id=rec.idempotency_key,
    )
    if existing_task is not None:
        return _reconcile_committed_task(db, rec, snap, session_id=session_id, user_msg_id=user_msg_id, existing_task=existing_task)

    reconciled_msg = _reconcile_committed_message(db, rec, snap, session_id=session_id, user_msg_id=user_msg_id)
    if reconciled_msg is not None:
        return reconciled_msg

    prior_reconciles = int(snap.get("reconciliation_count") or 0)
    if snap.get("has_uncertain_side_effect") or prior_reconciles >= 1 or not allow_single_takeover:
        err_msg = "执行租约已过期且已完成单次对账，为避免重复写操作已中止自动重放，请确认状态后发起新消息"
        snap.update({
            "phase": "failed", "error_code": "TURN_LEASE_EXPIRED_RECONCILED", "error_message": err_msg,
            "reconciled": True, "reconciliation_count": max(1, prior_reconciles),
        })
        rec.status, rec.lease_expires_at, rec.response_json = "failed", None, snap
        emit_event(
            db, project_id=rec.project_id, session_id=session_id, turn_id=rec.id,
            client_message_id=rec.idempotency_key, correlation_id=f"corr_{session_id}_{rec.id}",
            event_family="stream.error",
            payload={"code": "TURN_LEASE_EXPIRED_RECONCILED", "message": err_msg, "recoverable": False},
        )
        db.commit()
        return {
            "session_id": session_id, "client_message_id": rec.idempotency_key, "user_message_id": user_msg_id,
            "turn_id": rec.id, "turn_phase": "failed", "idempotent_reused": True,
            "error_code": "TURN_LEASE_EXPIRED_RECONCILED", "error_message": err_msg, "reconciled": True,
        }
    return None
