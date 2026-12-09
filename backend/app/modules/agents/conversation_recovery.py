"""SuperAgent 会话轮次租约围栏、取消信号、检查点与崩溃恢复辅助模块。

确保以下崩溃窗口与并发竞态全部收敛为单一权威结果：
1. 助手消息落库前以 FOR UPDATE 校验 attempt_token 归属，过期尝试回滚丢弃，绝不写入重复助手消息；
2. 助手消息提交后或任务创建后、complete_conversation_turn 提交前进程崩溃时，
   重试直接从已提交的 SuperAgentTask / AgentMessage 与检查点恢复，绝不重复调用模型或重复建任务；
3. 恢复待交接路由时重新校验权限、上下文与团队策略，确保不越权、不沿用过期上下文；
4. 停止回复（Stop Reply）仅取消当前未完成轮次的模型/工具循环，绝不篡改已提交任务。
"""
from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.deps import AuthContext, resolve_project_context
from app.core.errors import AppError
from app.modules.agents.closure_models import SuperAgentIdempotencyRecord
from app.modules.agents.conversation_reconcile import (
    find_committed_turn_task as _find_committed_turn_task,
)
from app.modules.agents.conversation_reconcile import (
    reconcile_expired_turn_record,
)
from app.modules.agents.conversation_signal_bus import (
    clear_turn_cancel_signal,
    read_turn_cancel_signal,
    write_turn_cancel_signal,
)
from app.modules.agents.conversation_stream_hub import conversation_turn_hub
from app.modules.agents.conversation_turns import (
    ACTIVE_TURN_STATUSES,
    TURN_LEASE_SECONDS,
    ValidatedRouteHandoff,
    _serialize_turn_record,
    build_turn_task_idempotency_key,
    compute_context_fingerprint,
    compute_policy_fingerprint,
    turn_operation_name,
)
from app.modules.agents.event_store import emit_event
from app.modules.agents.models import AgentMessage, AgentSession
from app.modules.agents.task_orchestrator import TaskOrchestrator
from app.modules.agents.team_service import TeamGovernanceService, snapshot_team_config

_TURN_CANCEL_LOCK = threading.Lock()
_CANCELLED_TURNS: set[int] = set()
_LAST_DB_CANCEL_CHECK: dict[int, float] = {}


def mark_turn_cancelled(turn_id: int) -> None:
    """标记指定轮次已被用户停止回复，并同步写入带 TTL 的 Redis 取消信号。"""
    tid = int(turn_id)
    with _TURN_CANCEL_LOCK:
        _CANCELLED_TURNS.add(tid)
    write_turn_cancel_signal(tid)


def clear_turn_cancelled(turn_id: int) -> None:
    """清除指定轮次的停止回复内存与 Redis 标记。"""
    tid = int(turn_id)
    with _TURN_CANCEL_LOCK:
        _CANCELLED_TURNS.discard(tid)
        _LAST_DB_CANCEL_CHECK.pop(tid, None)
    clear_turn_cancel_signal(tid)


def is_turn_cancelled(turn_id: int) -> bool:
    """检查指定轮次是否已收到停止回复信号（内存 -> Redis -> 节流 DB 降级）。"""
    tid = int(turn_id)
    with _TURN_CANCEL_LOCK:
        if tid in _CANCELLED_TURNS:
            return True
    redis_flag = read_turn_cancel_signal(tid)
    if redis_flag is True:
        with _TURN_CANCEL_LOCK:
            _CANCELLED_TURNS.add(tid)
        return True
    if redis_flag is False:
        return False
    now_mono = time.monotonic()
    with _TURN_CANCEL_LOCK:
        last_chk = _LAST_DB_CANCEL_CHECK.get(tid, 0.0)
        if now_mono - last_chk < 0.5:
            return False
        _LAST_DB_CANCEL_CHECK[tid] = now_mono
    with SessionLocal() as side:
        status_val = side.scalar(select(SuperAgentIdempotencyRecord.status).where(SuperAgentIdempotencyRecord.id == tid))
    if status_val == "cancelled":
        with _TURN_CANCEL_LOCK:
            _CANCELLED_TURNS.add(tid)
        return True
    return False


def cancel_conversation_turn(
    db: Session,
    auth: AuthContext,
    project_id: int,
    session_id: int,
    client_message_id: str,
) -> dict[str, Any]:
    """停止指定会话轮次的回复：中止进行中的模型/工具循环，绝不篡改已完成或已提交的任务。"""
    resolve_project_context(db, auth, project_id, min_role="viewer")
    sess = db.scalar(
        select(AgentSession).where(
            AgentSession.id == session_id,
            AgentSession.project_id == project_id,
            AgentSession.user_id == auth.user_id,
        )
    )
    if sess is None:
        raise AppError(404, "CONVERSATION_NOT_FOUND", "对话不存在或不属于当前项目")
    rec = db.scalar(
        select(SuperAgentIdempotencyRecord)
        .where(
            SuperAgentIdempotencyRecord.project_id == project_id,
            SuperAgentIdempotencyRecord.actor_user_id == auth.user_id,
            SuperAgentIdempotencyRecord.operation == turn_operation_name(session_id),
            SuperAgentIdempotencyRecord.idempotency_key == client_message_id.strip()[:120],
        )
        .with_for_update()
    )
    if rec is None:
        raise AppError(404, "CONVERSATION_TURN_NOT_FOUND", "未找到对应的消息轮次记录")
    if rec.status == "completed":
        return {**_serialize_turn_record(rec, session_id), "cancelled": False, "already_completed": True}
    if rec.status in ACTIVE_TURN_STATUSES:
        snap = dict(rec.response_json or {})
        snap.update({
            "phase": "cancelled", "error_code": "SESSION_CANCELLED",
            "error_message": "用户已停止当前回复", "cancelled_at": datetime.now(UTC).isoformat(),
        })
        rec.status, rec.lease_expires_at, rec.response_json = "cancelled", None, snap
        emit_event(
            db, project_id=project_id, session_id=session_id, turn_id=rec.id,
            client_message_id=rec.idempotency_key, correlation_id=f"corr_{session_id}_{rec.id}",
            event_family="turn.cancelled",
            payload={
                "turn_id": rec.id, "client_message_id": rec.idempotency_key,
                "phase": "cancelled", "reason": "explicit_user_cancel", "message": "用户已停止当前回复",
            },
        )
        db.commit()
        db.refresh(rec)
        mark_turn_cancelled(rec.id)
        conversation_turn_hub.notify_cancelled(rec.id)
        return {**_serialize_turn_record(rec, session_id), "cancelled": True, "already_completed": False}
    return {
        **_serialize_turn_record(rec, session_id),
        "cancelled": rec.status == "cancelled",
        "already_completed": False,
    }


def renew_conversation_turn_lease(
    record_id: int,
    attempt_token: str,
    *,
    extend_seconds: int = TURN_LEASE_SECONDS,
) -> bool:
    """仅对当前活跃且 attempt_token 匹配的运行中轮次续期，过期或已被接管返回 False。"""
    if not attempt_token:
        return False
    now = datetime.now(UTC)
    with SessionLocal() as side:
        rec = side.scalar(
            select(SuperAgentIdempotencyRecord).where(SuperAgentIdempotencyRecord.id == record_id).with_for_update()
        )
        if rec is None or rec.status not in ACTIVE_TURN_STATUSES:
            return False
        snap = dict(rec.response_json or {})
        if snap.get("attempt_token") != attempt_token:
            return False
        if rec.lease_expires_at is not None and rec.lease_expires_at <= now:
            return False
        rec.status = "running"
        rec.lease_expires_at = now + timedelta(seconds=extend_seconds)
        side.commit()
        return True


def checkpoint_conversation_turn(
    db: Session,
    record_id: int,
    *,
    attempt_token: str | None = None,
    updates: dict[str, Any],
) -> bool:
    """在调用方事务内以行锁校验轮次归属并合并恢复检查点，租约失效时返回 False。"""
    rec = db.scalar(
        select(SuperAgentIdempotencyRecord).where(SuperAgentIdempotencyRecord.id == record_id).with_for_update()
    )
    if rec is None or rec.status not in ACTIVE_TURN_STATUSES:
        return False
    snap = dict(rec.response_json or {})
    if attempt_token and snap.get("attempt_token") != attempt_token:
        return False
    snap.update(updates)
    rec.response_json = snap
    db.flush()
    return True


def assert_and_checkpoint_turn(
    db: Session,
    turn_id: int | None,
    attempt_token: str | None,
    *,
    updates: dict[str, Any],
) -> None:
    """在提交业务记录前以行锁校验当前尝试仍持有轮次租约并同事务写入恢复检查点。"""
    if turn_id is None:
        return
    ok = checkpoint_conversation_turn(db, turn_id, attempt_token=attempt_token, updates=updates)
    if not ok:
        db.rollback()
        if is_turn_cancelled(turn_id):
            raise AppError(409, "SESSION_CANCELLED", "用户已停止当前回复")
        raise AppError(409, "CONVERSATION_TURN_STALE", "本轮执行租约已失效并被新请求接管，已丢弃过期执行结果")


def _recover_pending_handoff(
    db: Session,
    auth: AuthContext,
    project_id: int,
    sess: AgentSession,
    msg_row: AgentMessage,
    *,
    turn_id: int,
    client_message_id: str,
    user_message_id: int,
    attempt_token: str | None,
    effective_role: str,
    organization_id: int,
    page_ctx: dict[str, Any],
    payload: dict[str, Any],
    message: str,
    snap: dict[str, Any],
    detail: dict[str, Any],
) -> dict[str, Any]:
    """在助手消息已提交、任务尚未创建的崩溃窗口中，重验权限与上下文策略后安全续接任务创建。"""
    routing = dict(detail.get("routing") or snap.get("checkpoint_routing") or {})
    team = (
        TeamGovernanceService.get_team(db, auth, project_id, int(payload["team_id"]))
        if payload.get("team_id")
        else TeamGovernanceService.ensure_default_team(db, auth, project_id)
    )
    team_snap = {**snapshot_team_config(db, project_id, team), "organization_id": organization_id}
    assert_and_checkpoint_turn(db, turn_id, attempt_token, updates={"checkpoint_kind": "handoff"})
    handoff = ValidatedRouteHandoff(
        actor_user_id=auth.user_id,
        project_id=project_id,
        session_id=sess.id,
        user_message_id=user_message_id,
        client_message_id=client_message_id,
        context_revision=sess.revision,
        context_fingerprint=compute_context_fingerprint(page_ctx),
        team_id=team.id,
        team_version=int(team_snap.get("team_version") or team.version),
        policy_fingerprint=compute_policy_fingerprint(team_snap, effective_role),
        decision=routing,
        supervisor_reply={"message_id": msg_row.id, "reply": msg_row.content, **detail},
    )
    task_body = {
        "goal": routing.get("normalized_goal") or message,
        "mode": "auto",
        "session_id": sess.id,
        "team_id": payload.get("team_id"),
        "role_model_ids": payload.get("role_model_ids") or {},
        "page_context": payload.get("page_context") or sess.pinned_context_json,
        "max_concurrency": payload.get("max_concurrency"),
        "token_budget": payload.get("token_budget"),
        "cost_budget_usd": payload.get("cost_budget_usd"),
        "idempotency_key": build_turn_task_idempotency_key(sess.id, client_message_id),
    }
    created = TaskOrchestrator.create_task(db, auth, project_id, task_body, validated_route=handoff)
    task = created["task"]
    return {
        "session_id": sess.id,
        "task_id": task.id,
        "task_phase": task.phase,
        "task_created": True,
        "message_id": msg_row.id,
        "reply": msg_row.content,
        **detail,
        "recovered_from_checkpoint": True,
    }


def recover_committed_turn_outcome(
    db: Session,
    auth: AuthContext,
    project_id: int,
    sess: AgentSession,
    *,
    turn_id: int,
    client_message_id: str,
    user_message_id: int,
    attempt_token: str | None,
    effective_role: str,
    organization_id: int,
    page_ctx: dict[str, Any],
    payload: dict[str, Any],
    message: str,
) -> dict[str, Any] | None:
    """重试时先检查是否已有崩溃前提交的任务或助手消息；若存在则零重复调用直接恢复。"""
    rec = db.get(SuperAgentIdempotencyRecord, turn_id)
    snap = dict(rec.response_json or {}) if rec is not None else {}

    existing_task = _find_committed_turn_task(
        db,
        project_id=project_id,
        actor_user_id=auth.user_id,
        session_id=sess.id,
        client_message_id=client_message_id,
    )
    if existing_task is not None:
        reply_text = str(snap.get("checkpoint_reply") or snap.get("reply") or "")
        assistant_id = snap.get("assistant_message_id")
        if not reply_text and assistant_id:
            msg_row = db.get(AgentMessage, int(assistant_id))
            if msg_row is not None and msg_row.session_id == sess.id:
                reply_text = msg_row.content
        return {
            "session_id": sess.id,
            "task_id": existing_task.id,
            "task_phase": existing_task.phase,
            "task_created": True,
            "message_id": assistant_id,
            "reply": reply_text or f"已恢复协作任务「{existing_task.title}」，请在右侧工作区查看进展。",
            "recovered_from_checkpoint": True,
        }

    assistant_id = snap.get("assistant_message_id")
    if not assistant_id:
        return None
    msg_row = db.scalar(
        select(AgentMessage).where(
            AgentMessage.id == int(assistant_id),
            AgentMessage.session_id == sess.id,
            AgentMessage.role == "assistant",
        )
    )
    if msg_row is None:
        return None

    detail = dict(msg_row.structured_output or {})
    kind = str(snap.get("checkpoint_kind") or "")
    if kind in {"answer", "clarify"}:
        out: dict[str, Any] = {
            "session_id": sess.id,
            "task_id": sess.active_task_id,
            "task_created": False,
            "message_id": msg_row.id,
            "reply": msg_row.content,
            **detail,
            "recovered_from_checkpoint": True,
        }
        if kind == "clarify":
            out["clarification_pending"] = True
        return out
    if kind == "handoff":
        return _recover_pending_handoff(
            db, auth, project_id, sess, msg_row,
            turn_id=turn_id, client_message_id=client_message_id, user_message_id=user_message_id,
            attempt_token=attempt_token, effective_role=effective_role, organization_id=organization_id,
            page_ctx=page_ctx, payload=payload, message=message, snap=snap, detail=detail,
        )
    return None


__all__ = [
    "assert_and_checkpoint_turn",
    "cancel_conversation_turn",
    "checkpoint_conversation_turn",
    "clear_turn_cancelled",
    "is_turn_cancelled",
    "mark_turn_cancelled",
    "reconcile_expired_turn_record",
    "recover_committed_turn_outcome",
    "renew_conversation_turn_lease",
]
