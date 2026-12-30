"""SuperAgent 持久会话轮次 Redis 取消信号桥接与有界背压 SSE 观察者通道。

职责边界：
- 将轮次取消信号带 TTL 写入/查询/清理 Redis，支持跨进程快速感知并在 Redis 不可用时静默降级；
- 向 Redis PubSub 最佳努力广播轮次事件信封；
- 提供线程安全的有界背压观察者队列 `ObserverChannel`：队列满时优先淘汰临时 delta/心跳帧，里程碑溢出时通知观察者恢复持久回放。
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from redis import Redis

from app.core.config import settings

DEFAULT_OBSERVER_BUFFER_SIZE = 128
TURN_CANCEL_REDIS_TTL_SECONDS = 3600
_TURN_CANCEL_KEY_PREFIX = "superagent:turn:cancel:"
_TURN_EVENT_CHANNEL_PREFIX = "superagent:turn:events:"


def _open_redis() -> Redis | None:
    """获取短超时 Redis 客户端；Redis 不可用时静默降级返回 None。"""
    try:
        return Redis.from_url(
            settings.REDIS_URL,
            socket_connect_timeout=0.35,
            socket_timeout=0.35,
            decode_responses=True,
        )
    except Exception:  # noqa: BLE001
        return None


def write_turn_cancel_signal(turn_id: int, *, ttl_seconds: int = TURN_CANCEL_REDIS_TTL_SECONDS) -> bool:
    """将轮次取消信号带 TTL 写入 Redis，供跨进程执行器快速感知。"""
    client = _open_redis()
    if client is None:
        return False
    try:
        with client:
            client.setex(f"{_TURN_CANCEL_KEY_PREFIX}{int(turn_id)}", max(60, int(ttl_seconds)), "1")
        return True
    except Exception:  # noqa: BLE001
        return False


def clear_turn_cancel_signal(turn_id: int) -> None:
    """清理 Redis 中的轮次取消键。"""
    client = _open_redis()
    if client is None:
        return
    try:
        with client:
            client.delete(f"{_TURN_CANCEL_KEY_PREFIX}{int(turn_id)}")
    except Exception:  # noqa: BLE001
        return


def read_turn_cancel_signal(turn_id: int) -> bool | None:
    """查询 Redis 中的轮次取消键；Redis 不可达时返回 None 以便降级查库。"""
    client = _open_redis()
    if client is None:
        return None
    try:
        with client:
            return bool(client.exists(f"{_TURN_CANCEL_KEY_PREFIX}{int(turn_id)}"))
    except Exception:  # noqa: BLE001
        return None


def publish_turn_event_redis(turn_id: int, envelope: dict[str, Any]) -> None:
    """向 Redis PubSub 广播单轮事件（最佳努力，Redis 中断时绝不影响主链路）。"""
    client = _open_redis()
    if client is None:
        return
    try:
        with client:
            client.publish(
                f"{_TURN_EVENT_CHANNEL_PREFIX}{int(turn_id)}",
                json.dumps(envelope, ensure_ascii=False, default=str),
            )
    except Exception:  # noqa: BLE001
        return


@dataclass(frozen=True)
class LiveFrame:
    """实时流转的单帧 SSE 载体及持久化游标元信息。"""

    event_name: str
    event_type: str
    envelope: dict[str, Any]
    sse_text: str
    persisted_id: int | None
    is_ephemeral: bool
    is_terminal: bool


@dataclass
class TurnRuntimeFlags:
    """后台执行线程与独立租约续期线程共享的取消/租约失活标志。"""

    turn_id: int
    cancelled: bool = False
    lease_lost: bool = False

    def is_stopped(self) -> bool:
        from app.modules.agents.conversation_recovery import is_turn_cancelled

        return self.cancelled or is_turn_cancelled(self.turn_id)


class ObserverChannel:
    """有界背压 SSE 观察者通道：溢出时优先丢弃临时 delta/心跳，里程碑溢出时通知观察者恢复持久回放。"""

    def __init__(self, loop: asyncio.AbstractEventLoop, *, maxsize: int = DEFAULT_OBSERVER_BUFFER_SIZE) -> None:
        self._loop = loop
        self._maxsize = max(4, int(maxsize))
        self._buf: deque[LiveFrame] = deque()
        self._lock = threading.Lock()
        self._wake = asyncio.Event()
        self.dropped_ephemeral_count = 0
        self.needs_replay = False

    def _evict_for_space_locked(self, incoming: LiveFrame) -> bool:
        for idx, existing in enumerate(self._buf):
            if existing.is_ephemeral:
                del self._buf[idx]
                self.dropped_ephemeral_count += 1
                return True
        if incoming.is_ephemeral:
            self.dropped_ephemeral_count += 1
            return False
        for idx, existing in enumerate(self._buf):
            if not existing.is_terminal:
                self.needs_replay = True
                del self._buf[idx]
                return True
        return False

    def push(self, frame: LiveFrame) -> None:
        with self._lock:
            if len(self._buf) >= self._maxsize and not self._evict_for_space_locked(frame):
                return
            self._buf.append(frame)
        try:
            self._loop.call_soon_threadsafe(self._wake.set)
        except RuntimeError:
            return

    def pop_nowait(self) -> LiveFrame | None:
        with self._lock:
            return self._buf.popleft() if self._buf else None

    async def get(self, timeout: float) -> LiveFrame | None:
        deadline = time.monotonic() + max(0.01, float(timeout))
        while True:
            with self._lock:
                if self._buf:
                    return self._buf.popleft()
                self._wake.clear()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=remaining)
            except TimeoutError:
                return None
