"""V1 会话消息级幂等状态机与服务端单次路由交接契约。

设计不变量：
- 基于 SuperAgentIdempotencyRecord 唯一约束 (project_id, actor_user_id, operation, idempotency_key)
  在模型调用之前原子落盘用户消息与轮次状态（pending/running/completed/failed/cancelled）；
- 同键不同内容返回 409 IDEMPOTENCY_CONFLICT；同键同内容已完成直接重放原结果，运行中返回当前执行态；
- 同会话存在另一未过期 running 轮次时返回 409 CONVERSATION_TURN_IN_PROGRESS，保证跨标签页有序性；
- ValidatedRouteHandoff 仅为服务端内部类型化契约，绝不接受客户端传入路由授权决策。
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, resolve_project_context
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_text
from app.modules.agents.closure_models import SuperAgentIdempotencyRecord
from app.modules.agents.context_manager import estimate_tokens_marked
from app.modules.agents.models import AgentMessage, AgentSession

TURN_LEASE_SECONDS = 180
TURN_TTL_HOURS = 24
ACTIVE_TURN_STATUSES: frozenset[str] = frozenset({"accepted", "queued", "running", "pending", "waiting_approval"})
TERMINAL_TURN_STATUSES: frozenset[str] = frozenset({"completed", "failed", "cancelled"})


@dataclass(frozen=True)
class ValidatedRouteHandoff:
    """服务端校验后的单次路由交接契约（仅限内部 Python 传递，绝不从 HTTP 入参反序列化）。"""

    actor_user_id: int
    project_id: int
    session_id: int
    user_message_id: int
    client_message_id: str
    context_revision: int
    context_fingerprint: str
    team_id: int
    team_version: int
    policy_fingerprint: str
    decision: dict[str, Any]
    supervisor_reply: dict[str, Any]


def turn_operation_name(session_id: int) -> str:
    return f"superagent.conv.msg:{session_id}"


def build_turn_task_idempotency_key(session_id: int, client_message_id: str) -> str:
    """构造绑定会话作用域且抗截断碰撞的任务派生幂等键（总长 <= 64 字符）。"""
    digest = hashlib.sha256(f"{session_id}:{client_message_id}".encode()).hexdigest()[:40]
    return f"turn:s{session_id}:{digest}"[:80]


def compute_turn_fingerprint(session_id: int, payload: dict[str, Any]) -> str:
    """规范化消息请求摘要（覆盖消息正文、模式、上下文引用与预算/团队设置）。"""
    canonical = {
        "session_id": session_id,
        "message": redact_sensitive_text(str(payload.get("message") or "").strip()),
        "mode": str(payload.get("mode") or "auto"),
        "page_context": payload.get("page_context") or {},
        "team_id": payload.get("team_id"),
        "role_model_ids": payload.get("role_model_ids") or {},
        "max_concurrency": payload.get("max_concurrency"),
        "token_budget": payload.get("token_budget"),
        "cost_budget_usd": payload.get("cost_budget_usd"),
    }
    raw = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def compute_context_fingerprint(page_ctx: dict[str, Any]) -> str:
    canonical = {
        "effective_role": page_ctx.get("effective_role"),
        "resolved_revisions": page_ctx.get("resolved_revisions") or {},
        "target_env": page_ctx.get("target_env") or page_ctx.get("environment") or "",
        "stale_warning": bool(page_ctx.get("stale_warning")),
    }
    raw = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def compute_policy_fingerprint(team_snap: dict[str, Any], user_role: str) -> str:
    canonical = {
        "user_role": user_role,
        "team_id": team_snap.get("team_id"),
        "team_version": team_snap.get("team_version"),
        "approval_rules": team_snap.get("approval_rules_json") or team_snap.get("approval_rules") or {},
        "requested_role_model_ids": team_snap.get("requested_role_model_ids") or {},
    }
    raw = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def validate_route_handoff_binding(
    handoff: ValidatedRouteHandoff,
    *,
    actor_user_id: int,
    project_id: int,
    session_id: int,
    team_id: int | None,
    team_snap: dict[str, Any],
    page_context: dict[str, Any],
    user_role: str,
) -> str | None:
    """校验服务端路由交接契约与当前权限、上下文及团队策略是否一致；不一致时返回重评原因。"""
    if handoff.actor_user_id != actor_user_id or handoff.project_id != project_id or handoff.session_id != session_id:
        return "actor_or_session_changed"
    if page_context.get("stale_warning"):
        return "context_stale"
    if compute_context_fingerprint(page_context) != handoff.context_fingerprint:
        return "context_changed"
    if handoff.team_id != team_id or handoff.team_version != team_snap.get("team_version"):
        return "team_snapshot_changed"
    if compute_policy_fingerprint(team_snap, user_role) != handoff.policy_fingerprint:
        return "policy_changed"
    return None


def _serialize_turn_record(
    rec: SuperAgentIdempotencyRecord,
    session_id: int,
    *,
    latest_event_id: int | None = None,
    history_available: bool | None = None,
) -> dict[str, Any]:
    snap = dict(rec.response_json or {})
    out: dict[str, Any] = {
        "turn_id": rec.id, "client_message_id": rec.idempotency_key, "session_id": session_id,
        "phase": rec.status, "attempt_epoch": int(snap.get("attempt_epoch") or 1),
        "user_message_id": snap.get("user_message_id") or rec.resource_id,
        "assistant_message_id": snap.get("assistant_message_id"),
        "task_id": snap.get("task_id"), "task_phase": snap.get("task_phase"),
        "task_created": bool(snap.get("task_created")), "reply": snap.get("reply"),
        "error_code": snap.get("error_code"), "error_message": snap.get("error_message"),
        "result": snap.get("result"),
    }
    if latest_event_id is not None:
        out["latest_event_id"] = latest_event_id
    if history_available is not None:
        out["history_available"] = history_available
    return out


def _handle_existing_turn(
    db: Session,
    rec: SuperAgentIdempotencyRecord,
    *,
    session_id: int,
    fingerprint: str,
    now: datetime,
) -> tuple[SuperAgentIdempotencyRecord, dict[str, Any] | None]:
    if rec.request_fingerprint != fingerprint:
        raise AppError(409, "IDEMPOTENCY_CONFLICT", "同一 client_message_id 不能用于不同消息内容或设置")
    snap = dict(rec.response_json or {})
    if rec.status == "completed" and snap.get("result"):
        return rec, {**snap["result"], "turn_id": rec.id, "client_message_id": rec.idempotency_key, "turn_phase": "completed", "idempotent_reused": True}
    if rec.status in ACTIVE_TURN_STATUSES and rec.lease_expires_at and rec.lease_expires_at > now:
        return rec, {
            "turn_id": rec.id, "session_id": session_id, "client_message_id": rec.idempotency_key,
            "turn_phase": rec.status, "idempotent_reused": True,
            "user_message_id": snap.get("user_message_id") or rec.resource_id,
            "task_id": snap.get("task_id"), "reply": snap.get("reply") or "",
        }
    if rec.status in ACTIVE_TURN_STATUSES:
        from app.modules.agents.conversation_recovery import reconcile_expired_turn_record

        reconciled = reconcile_expired_turn_record(db, rec, session_id=session_id, allow_single_takeover=True)
        if reconciled is not None:
            return rec, reconciled
    elif rec.status == "failed" and snap.get("error_code") == "TURN_LEASE_EXPIRED_RECONCILED":
        return rec, {
            "turn_id": rec.id, "session_id": session_id, "client_message_id": rec.idempotency_key,
            "turn_phase": "failed", "idempotent_reused": True, "reconciled": True,
            "user_message_id": snap.get("user_message_id") or rec.resource_id,
            "error_code": snap.get("error_code"), "error_message": snap.get("error_message"),
        }
    # 失败、取消或首次过期租约轮次：原子递增 attempt_epoch 并颁发新围栏令牌，保留检查点以便恢复
    rec.status = "running"
    rec.lease_expires_at = now + timedelta(seconds=TURN_LEASE_SECONDS)
    rec.expires_at = now + timedelta(hours=TURN_TTL_HOURS)
    snap.update({
        "phase": "running",
        "attempt_epoch": int(snap.get("attempt_epoch") or 0) + 1,
        "attempt_token": uuid.uuid4().hex,
        "reconciliation_count": int(snap.get("reconciliation_count") or 0) + (1 if snap.get("phase") in ACTIVE_TURN_STATUSES else 0),
        "error_code": None, "error_message": None,
    })
    rec.response_json = snap
    db.commit()
    return rec, None


def _create_turn_record_and_message(
    db: Session,
    *,
    sess: AgentSession,
    project_id: int,
    actor_user_id: int,
    op: str,
    client_msg_id: str,
    fingerprint: str,
    message: str,
    now: datetime,
) -> tuple[SuperAgentIdempotencyRecord, dict[str, Any] | None]:
    user_msg = AgentMessage(
        session_id=sess.id,
        role="user",
        content=message,
        message_parts_json=[{"kind": "user_prompt", "content": message}],
        token_count=estimate_tokens_marked(message),
        usage_source="estimated",
    )
    db.add(user_msg)
    db.flush()
    if sess.title in {"新对话", ""}:
        sess.title = message[:60] or "新对话"
    sess.last_activity_at = now
    rec = SuperAgentIdempotencyRecord(
        project_id=project_id,
        actor_user_id=actor_user_id,
        operation=op,
        idempotency_key=client_msg_id,
        request_fingerprint=fingerprint,
        resource_type="conversation_turn",
        resource_id=user_msg.id,
        status="running",
        lease_expires_at=now + timedelta(seconds=TURN_LEASE_SECONDS),
        expires_at=now + timedelta(hours=TURN_TTL_HOURS),
        response_json={
            "phase": "running",
            "session_id": sess.id,
            "client_message_id": client_msg_id,
            "user_message_id": user_msg.id,
            "attempt_epoch": 1,
            "attempt_token": uuid.uuid4().hex,
        },
    )
    try:
        db.add(rec)
        db.commit()
        db.refresh(rec)
        return rec, None
    except IntegrityError:
        db.rollback()
        race_rec = db.scalar(
            select(SuperAgentIdempotencyRecord).where(
                SuperAgentIdempotencyRecord.project_id == project_id,
                SuperAgentIdempotencyRecord.actor_user_id == actor_user_id,
                SuperAgentIdempotencyRecord.operation == op,
                SuperAgentIdempotencyRecord.idempotency_key == client_msg_id,
            )
        )
        if race_rec is None:
            raise
        return _handle_existing_turn(db, race_rec, session_id=sess.id, fingerprint=fingerprint, now=datetime.now(UTC))


def begin_conversation_turn(
    db: Session,
    *,
    project_id: int,
    actor_user_id: int,
    session_id: int,
    message: str,
    payload: dict[str, Any],
) -> tuple[SuperAgentIdempotencyRecord, dict[str, Any] | None]:
    """在模型调用之前原子落盘用户消息与轮次幂等状态；重放/进行中直接返回快照。"""
    raw_key = str(payload.get("client_message_id") or payload.get("idempotency_key") or "").strip()
    client_msg_id = raw_key[:120] if raw_key else f"srv-{uuid.uuid4().hex}"
    op = turn_operation_name(session_id)
    fingerprint = compute_turn_fingerprint(session_id, payload)
    now = datetime.now(UTC)

    sess = db.scalar(
        select(AgentSession)
        .where(AgentSession.id == session_id, AgentSession.project_id == project_id, AgentSession.user_id == actor_user_id)
        .with_for_update()
    )
    if sess is None:
        raise AppError(404, "CONVERSATION_NOT_FOUND", "对话不存在或不属于当前项目")

    existing = db.scalar(
        select(SuperAgentIdempotencyRecord)
        .where(
            SuperAgentIdempotencyRecord.project_id == project_id,
            SuperAgentIdempotencyRecord.actor_user_id == actor_user_id,
            SuperAgentIdempotencyRecord.operation == op,
            SuperAgentIdempotencyRecord.idempotency_key == client_msg_id,
        )
        .with_for_update()
    )
    if existing is not None:
        return _handle_existing_turn(db, existing, session_id=session_id, fingerprint=fingerprint, now=now)

    active_other = db.scalar(
        select(SuperAgentIdempotencyRecord).where(
            SuperAgentIdempotencyRecord.project_id == project_id,
            SuperAgentIdempotencyRecord.operation == op,
            SuperAgentIdempotencyRecord.status.in_(ACTIVE_TURN_STATUSES),
            SuperAgentIdempotencyRecord.lease_expires_at > now,
        )
    )
    if active_other is not None:
        raise AppError(409, "CONVERSATION_TURN_IN_PROGRESS", "当前会话有正在进行的回复，请稍候完成后再发送")

    return _create_turn_record_and_message(
        db,
        sess=sess,
        project_id=project_id,
        actor_user_id=actor_user_id,
        op=op,
        client_msg_id=client_msg_id,
        fingerprint=fingerprint,
        message=message,
        now=now,
    )


def complete_conversation_turn(
    db: Session, record_id: int, result: dict[str, Any], *, attempt_token: str | None = None
) -> bool:
    """基于行锁与 attempt_token 执行 CAS 完结，拒绝迟到写入并保护已提交结果。"""
    rec = db.scalar(select(SuperAgentIdempotencyRecord).where(SuperAgentIdempotencyRecord.id == record_id).with_for_update())
    if rec is None or rec.status == "completed":
        return False
    snap = dict(rec.response_json or {})
    if attempt_token and snap.get("attempt_token") != attempt_token:
        return False
    snap.update({
        "phase": "completed",
        "assistant_message_id": result.get("message_id") or snap.get("assistant_message_id"),
        "task_id": result.get("task_id") or snap.get("task_id"),
        "task_phase": result.get("task_phase"),
        "task_created": bool(result.get("task_created")),
        "reply": result.get("reply"),
        "result": result,
        "error_code": None,
        "error_message": None,
    })
    rec.status, rec.lease_expires_at, rec.response_json = "completed", None, snap
    db.commit()
    return True


def fail_conversation_turn(
    db: Session, record_id: int, *, phase: str, code: str, message: str, attempt_token: str | None = None
) -> bool:
    """基于行锁与 attempt_token 记录失败/取消态，绝不覆盖已提交完成态或新尝试。"""
    rec = db.scalar(select(SuperAgentIdempotencyRecord).where(SuperAgentIdempotencyRecord.id == record_id).with_for_update())
    if rec is None or rec.status == "completed":
        return False
    snap = dict(rec.response_json or {})
    if attempt_token and snap.get("attempt_token") != attempt_token:
        return False
    snap.update({"phase": phase, "error_code": code, "error_message": redact_sensitive_text(message)[:500]})
    rec.status, rec.lease_expires_at, rec.response_json = phase, None, snap
    db.commit()
    return True


def get_conversation_turn_status(
    db: Session, auth: AuthContext, project_id: int, session_id: int, client_message_id: str
) -> dict[str, Any]:
    """按 client_message_id 查询轮次执行态或已完成快照（支持断线重连恢复而不重复发送）。"""
    resolve_project_context(db, auth, project_id, min_role="viewer")
    sess = db.scalar(
        select(AgentSession).where(
            AgentSession.id == session_id, AgentSession.project_id == project_id, AgentSession.user_id == auth.user_id
        )
    )
    if sess is None:
        raise AppError(404, "CONVERSATION_NOT_FOUND", "对话不存在或不属于当前项目")
    rec = db.scalar(
        select(SuperAgentIdempotencyRecord).where(
            SuperAgentIdempotencyRecord.project_id == project_id,
            SuperAgentIdempotencyRecord.actor_user_id == auth.user_id,
            SuperAgentIdempotencyRecord.operation == turn_operation_name(session_id),
            SuperAgentIdempotencyRecord.idempotency_key == client_message_id.strip()[:120],
        )
    )
    if rec is None:
        raise AppError(404, "CONVERSATION_TURN_NOT_FOUND", "未找到对应的消息轮次记录")
    from app.modules.agents.conversation_event_history import summarize_turn_event_history

    latest_id, history_available = summarize_turn_event_history(db, project_id=project_id, session_id=session_id, turn_id=rec.id)
    return _serialize_turn_record(rec, session_id, latest_event_id=latest_id, history_available=history_available)
