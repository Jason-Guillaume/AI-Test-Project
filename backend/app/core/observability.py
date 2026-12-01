"""统一 LLM/Agent 可观测能力封装（Langfuse 集成，未配置凭据时自动 no-op）。

只持久化业务关联 trace_id，不自研完整 Trace 存储系统。
"""
from __future__ import annotations

import os
import uuid
from typing import Any


class TraceRecorder:
    """单次 Agent/评测调用的轻量 Trace 关联器。"""

    def __init__(
        self,
        *,
        name: str,
        user_id: int | None = None,
        project_id: int | None = None,
        session_id: int | None = None,
        agent_id: int | None = None,
        job_id: int | None = None,
        run_id: int | None = None,
    ) -> None:
        self.trace_id = uuid.uuid4().hex
        self.name = name
        self.metadata = {
            "user_id": user_id,
            "project_id": project_id,
            "session_id": session_id,
            "agent_id": agent_id,
            "job_id": job_id,
            "run_id": run_id,
        }
        self._langfuse_client = None
        if os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY"):
            try:
                from langfuse import Langfuse

                self._langfuse_client = Langfuse()
            except Exception:  # noqa: BLE001
                self._langfuse_client = None

    def log_event(self, event_name: str, payload: dict[str, Any] | None = None) -> None:
        """上报观测事件（无 Langfuse 凭据时静默 no-op，不阻塞业务）。"""
        if self._langfuse_client is None:
            return
        try:
            if hasattr(self._langfuse_client, "create_event"):
                self._langfuse_client.create_event(
                    name=event_name,
                    metadata={**self.metadata, **(payload or {})},
                )
        except Exception:  # noqa: BLE001
            pass
