"""SuperAgent 持久会话轮次后台执行中心、独立租约续期与多观察者扇出管理。

设计不变量（E0 / E3）：
- 命令受理、后台执行所有权与 SSE 观察者订阅严格解耦：SSE 断连仅释放自身订阅，绝不取消轮次或停止租约续期；
- 独立后台租约续期线程仅受轮次执行生命周期与显式取消控制，不受模型静默期或客户端在线状态影响；
- 关键里程碑事件经脱敏与体积裁剪后实时持久化至 `superagent_events`，并赋予真实单调数据库游标。
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from app.core.database import SessionLocal
from app.core.deps import AuthContext
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_text
from app.modules.agents.conversation_signal_bus import (
    DEFAULT_OBSERVER_BUFFER_SIZE,
    LiveFrame,
    ObserverChannel,
    TurnRuntimeFlags,
    publish_turn_event_redis,
)
from app.modules.agents.event_envelope import (
    EPHEMERAL_EVENT_TYPES,
    SUPPRESSED_EVENT_TYPES,
    build_event_envelope,
    format_sse_event,
)
from app.modules.agents.event_store import emit_live_milestone_event
from app.modules.agents.role_stream_runner import RoleStream

logger = logging.getLogger(__name__)

MAX_RECENT_FRAMES = 256
MAX_RETAINED_FINISHED_EXECUTIONS = 64


class TurnExecution:
    """单个 `(turn_id, attempt_token)` 的持久后台执行上下文与多观察者扇出中心。"""

    def __init__(
        self,
        *,
        project_id: int,
        session_id: int,
        turn_id: int,
        client_message_id: str,
        user_message_id: int,
        attempt_token: str,
    ) -> None:
        self.project_id = project_id
        self.session_id = session_id
        self.turn_id = turn_id
        self.client_message_id = client_message_id
        self.user_message_id = user_message_id
        self.attempt_token = attempt_token
        self.correlation_id = f"corr_{session_id}_{turn_id}"
        self.phase = "running"
        self.partial_text = ""
        self.last_persisted_id = 0
        self.seq = 0
        self.done_result: dict[str, Any] | None = None
        self.error_payload: dict[str, Any] | None = None
        self.finished = threading.Event()
        self.flags = TurnRuntimeFlags(turn_id=turn_id)
        self._lock = threading.Lock()
        self._subscribers: set[ObserverChannel] = set()
        self._recent: deque[LiveFrame] = deque(maxlen=MAX_RECENT_FRAMES)
        self.worker_thread: threading.Thread | None = None
        self.lease_thread: threading.Thread | None = None

    def _update_partial_state(self, event_type: str, data: dict[str, Any]) -> None:
        if event_type == "session.message.delta":
            if data.get("delivery_mode") == "cumulative":
                self.partial_text = str(data.get("cumulative_text") or "")
            else:
                self.partial_text += str(data.get("delta_text") or "")
        elif event_type == "model.fallback.triggered" and data.get("reset_partial_output"):
            self.partial_text = ""
        elif event_type == "session.message.completed" and isinstance(data.get("cumulative_text"), str):
            self.partial_text = data["cumulative_text"]

    def _persist_if_milestone(
        self,
        event_name: str,
        event_type: str,
        data: dict[str, Any],
        *,
        task_id: int | None,
        attempt_id: str | None,
        call_id: str | None,
        persist: bool,
    ) -> int | None:
        if not persist or event_type in EPHEMERAL_EVENT_TYPES or event_name == "done":
            return None
        try:
            with SessionLocal() as db:
                ev = emit_live_milestone_event(
                    db,
                    project_id=self.project_id,
                    session_id=self.session_id,
                    task_id=task_id,
                    turn_id=self.turn_id,
                    client_message_id=self.client_message_id,
                    attempt_id=attempt_id,
                    call_id=call_id,
                    correlation_id=self.correlation_id,
                    event_family=event_type,
                    payload=data,
                )
                return int(ev.id) if ev is not None else None
        except Exception:  # noqa: BLE001
            logger.exception("持久化会话轮次事件 %s 失败（turn_id=%s）", event_type, self.turn_id)
            return None

    def publish(
        self,
        event_name: str,
        event_type: str,
        data: dict[str, Any],
        compat: dict[str, Any] | None = None,
        *,
        persist: bool = True,
    ) -> LiveFrame | None:
        if event_type in SUPPRESSED_EVENT_TYPES:
            return None
        payload = {"turn_id": self.turn_id, "client_message_id": self.client_message_id, **dict(data or {})}
        task_id = payload.get("task_id") if isinstance(payload.get("task_id"), int) else None
        attempt_id = payload.get("attempt_id") if isinstance(payload.get("attempt_id"), str) else None
        call_id = payload.get("call_id") if isinstance(payload.get("call_id"), str) else None
        persisted_id = self._persist_if_milestone(
            event_name, event_type, payload, task_id=task_id, attempt_id=attempt_id, call_id=call_id, persist=persist
        )
        is_terminal = event_name in {"done", "error"}
        is_ephemeral = event_type in EPHEMERAL_EVENT_TYPES
        with self._lock:
            self.seq += 1
            self._update_partial_state(event_type, payload)
            if persisted_id is not None:
                self.last_persisted_id = max(self.last_persisted_id, persisted_id)
            if event_name == "done":
                self.phase = str(payload.get("phase") or "completed")
                self.done_result = dict(compat) if isinstance(compat, dict) else dict(payload)
                payload.setdefault("last_event_id", self.last_persisted_id or self.seq)
            elif event_name == "error":
                self.phase = "cancelled" if payload.get("code") == "SESSION_CANCELLED" else "failed"
                self.error_payload = dict(payload)
            sse_id = persisted_id if persisted_id is not None else (self.last_persisted_id or self.seq)
            envelope = build_event_envelope(
                event_type=event_type, project_id=self.project_id, session_id=self.session_id,
                turn_id=self.turn_id, task_id=task_id,
                sequence=persisted_id if persisted_id is not None else self.seq,
                event_id=persisted_id, cursor=persisted_id, persisted=persisted_id is not None,
                attempt_id=attempt_id, call_id=call_id, correlation_id=self.correlation_id,
                payload=payload, compat_fields=compat,
            )
            frame = LiveFrame(
                event_name=event_name, event_type=event_type, envelope=envelope,
                sse_text=format_sse_event(event_name, envelope, event_id=sse_id),
                persisted_id=persisted_id, is_ephemeral=is_ephemeral, is_terminal=is_terminal,
            )
            self._recent.append(frame)
            targets = list(self._subscribers)
        for sub in targets:
            sub.push(frame)
        if persisted_id is not None or is_terminal:
            publish_turn_event_redis(self.turn_id, envelope)
        return frame

    def subscribe(
        self, loop: asyncio.AbstractEventLoop, *, replay_recent: bool = True, maxsize: int = DEFAULT_OBSERVER_BUFFER_SIZE
    ) -> ObserverChannel:
        channel = ObserverChannel(loop, maxsize=maxsize)
        with self._lock:
            if replay_recent:
                for frame in self._recent:
                    channel.push(frame)
            if not self.finished.is_set():
                self._subscribers.add(channel)
        return channel

    def unsubscribe(self, channel: ObserverChannel) -> None:
        with self._lock:
            self._subscribers.discard(channel)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "turn_id": self.turn_id, "client_message_id": self.client_message_id,
                "user_message_id": self.user_message_id, "phase": self.phase,
                "partial_text": self.partial_text, "last_persisted_id": self.last_persisted_id,
                "finished": self.finished.is_set(),
                "done_result": dict(self.done_result) if self.done_result else None,
                "error_payload": dict(self.error_payload) if self.error_payload else None,
            }


def _run_background_turn(execution: TurnExecution, auth: AuthContext, payload: dict[str, Any]) -> None:
    """在独立后台线程中完成单轮对话执行，与所有 SSE 客户端连接完全解耦。"""
    from app.modules.agents.conversation_recovery import is_turn_cancelled
    from app.modules.agents.conversation_service import send_conversation_message

    accepted_turn = (execution.turn_id, execution.client_message_id, execution.user_message_id, execution.attempt_token)
    stream = RoleStream(
        on_reply=lambda text: execution.publish(
            "session.message.delta", "session.message.delta",
            {"delivery_mode": "cumulative", "delta_text": "", "cumulative_text": text, "part_index": 0, "content_seq": 0},
            persist=False,
        ),
        cancelled=execution.flags.is_stopped,
        on_event=lambda ev_type, ev_payload: execution.publish(ev_type, ev_type, ev_payload),
        on_delta=lambda delta_payload: execution.publish("session.message.delta", "session.message.delta", delta_payload, persist=False),
        turn_id=execution.turn_id,
        attempt_prefix=f"turn-{execution.turn_id}",
    )
    try:
        with SessionLocal() as db:
            result = send_conversation_message(
                db, auth, execution.project_id, execution.session_id, payload=payload, stream=stream, accepted_turn=accepted_turn
            )
        execution.finished.set()
        if execution.lease_thread is not None and execution.lease_thread.is_alive():
            execution.lease_thread.join(timeout=1.0)
        if result.get("task_created") and result.get("task_id"):
            task_info = {"task_id": result["task_id"], "task_phase": result.get("task_phase")}
            execution.publish("task_created", "task.created", task_info, task_info)
        execution.publish(
            "done", "stream.done",
            {"turn_id": execution.turn_id, "task_id": result.get("task_id"), "phase": result.get("turn_phase", "completed")},
            result, persist=False,
        )
    except AppError as exc:
        execution.finished.set()
        if execution.lease_thread is not None and execution.lease_thread.is_alive():
            execution.lease_thread.join(timeout=1.0)
        if execution.flags.lease_lost and exc.code == "SESSION_CANCELLED" and not is_turn_cancelled(execution.turn_id):
            err = {"code": "CONVERSATION_TURN_STALE", "message": "本轮执行租约已失效并被新请求接管，已终止过期计算", "recoverable": False}
        else:
            err = {"code": exc.code, "message": exc.message, "recoverable": exc.status_code >= 500}
        execution.publish("error", "stream.error", err, err, persist=err["code"] != "CONVERSATION_TURN_STALE")
    except Exception as exc:  # noqa: BLE001
        execution.finished.set()
        if execution.lease_thread is not None and execution.lease_thread.is_alive():
            execution.lease_thread.join(timeout=1.0)
        err = {"code": "CONVERSATION_STREAM_FAILED", "message": redact_sensitive_text(str(exc))[:500], "recoverable": True}
        execution.publish("error", "stream.error", err, err)
    finally:
        execution.finished.set()


def _run_background_lease_renewal(
    execution: TurnExecution, *, interval_seconds: float, renew_lease_fn: Callable[[int, str], bool]
) -> None:
    """独立后台租约续期循环：完全脱离 SSE 连接与模型增量输出持续续期。"""
    from app.modules.agents.conversation_recovery import is_turn_cancelled

    if not execution.attempt_token:
        return
    step = max(0.01, float(interval_seconds))
    while not execution.finished.wait(timeout=step):
        if execution.flags.is_stopped():
            return
        try:
            ok = bool(renew_lease_fn(execution.turn_id, execution.attempt_token))
        except Exception:  # noqa: BLE001
            logger.exception("轮次租约续期异常（turn_id=%s）", execution.turn_id)
            ok = False
        if not ok:
            if not is_turn_cancelled(execution.turn_id):
                execution.flags.lease_lost = True
            execution.flags.cancelled = True
            return


class ConversationTurnHub:
    """进程内持久会话轮次执行注册表，支持多观察者订阅、断线重连与测试排空。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_token: dict[tuple[int, str], TurnExecution] = {}
        self._latest_by_turn: dict[int, TurnExecution] = {}
        self._finished_order: deque[tuple[int, str]] = deque()

    def _prune_finished_locked(self) -> None:
        while len(self._finished_order) > MAX_RETAINED_FINISHED_EXECUTIONS:
            old_key = self._finished_order.popleft()
            old_exec = self._by_token.get(old_key)
            if old_exec is not None and old_exec.finished.is_set():
                self._by_token.pop(old_key, None)
                if self._latest_by_turn.get(old_key[0]) is old_exec:
                    self._latest_by_turn.pop(old_key[0], None)

    def ensure_started(
        self,
        auth: AuthContext,
        project_id: int,
        session_id: int,
        payload: dict[str, Any],
        accepted_turn: tuple[int, str, int, str],
        *,
        lease_renew_interval: float,
        renew_lease_fn: Callable[[int, str], bool],
    ) -> TurnExecution:
        from app.modules.agents.conversation_recovery import clear_turn_cancelled

        turn_id, client_msg_id, user_msg_id, attempt_token = accepted_turn
        key = (turn_id, attempt_token)
        with self._lock:
            existing = self._by_token.get(key)
            if existing is not None:
                return existing
            execution = TurnExecution(
                project_id=project_id, session_id=session_id, turn_id=turn_id,
                client_message_id=client_msg_id, user_message_id=user_msg_id, attempt_token=attempt_token,
            )
            self._by_token[key] = execution
            self._latest_by_turn[turn_id] = execution
            self._finished_order.append(key)
            self._prune_finished_locked()

        clear_turn_cancelled(turn_id)
        accepted_data = {
            "turn_id": turn_id, "client_message_id": client_msg_id,
            "user_message_id": user_msg_id, "phase": "running", "idempotent_reused": False,
        }
        execution.publish("accepted", "turn.accepted", accepted_data, accepted_data)
        worker = threading.Thread(
            target=_run_background_turn, args=(execution, auth, dict(payload)),
            name=f"sa-turn-{turn_id}", daemon=True,
        )
        lease = threading.Thread(
            target=_run_background_lease_renewal, args=(execution,),
            kwargs={"interval_seconds": lease_renew_interval, "renew_lease_fn": renew_lease_fn},
            name=f"sa-turn-lease-{turn_id}", daemon=True,
        )
        execution.worker_thread, execution.lease_thread = worker, lease
        worker.start()
        lease.start()
        return execution

    def get_latest(self, turn_id: int) -> TurnExecution | None:
        with self._lock:
            return self._latest_by_turn.get(int(turn_id))

    def is_actively_running(self, turn_id: int) -> bool:
        execution = self.get_latest(turn_id)
        return execution is not None and not execution.finished.is_set()

    def notify_cancelled(self, turn_id: int) -> None:
        execution = self.get_latest(turn_id)
        if execution is not None and not execution.finished.is_set():
            execution.flags.cancelled = True

    def wait_all_idle(self, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        with self._lock:
            execs = list(self._by_token.values())
        for ex in execs:
            rem = max(0.0, deadline - time.monotonic())
            if ex.worker_thread is not None and ex.worker_thread.is_alive():
                ex.worker_thread.join(timeout=rem)
            rem = max(0.0, deadline - time.monotonic())
            if ex.lease_thread is not None and ex.lease_thread.is_alive():
                ex.lease_thread.join(timeout=rem)


conversation_turn_hub = ConversationTurnHub()
