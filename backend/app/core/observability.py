"""统一 LLM/Agent/RAG 可观测能力封装（Langfuse 集成，未配置凭据时自动 no-op）。

安全治理要求：
- 所有上报元数据强制经 `redact_sensitive_data` 脱敏，严禁外泄密钥、个人数据或原始知识库正文；
- 只持久化业务关联 trace_id 与阶段耗时/计数/状态，不自研完整 Trace 存储系统。
"""
from __future__ import annotations

import os
import uuid
from typing import Any

from app.core.redaction import redact_sensitive_data

# 默认禁止外发原文内容字段至外部观测系统，除非显式通过策略开关授权
_SENSITIVE_CONTENT_KEYS = frozenset({"content", "raw_text", "chunk_text", "document_content", "api_key", "secret"})


def _sanitize_observability_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    if not payload:
        return {}
    allow_raw = os.getenv("OBSERVABILITY_ALLOW_RAW_CONTENT", "false").strip().lower() == "true"
    cleaned: dict[str, Any] = {}
    for key, val in payload.items():
        if not allow_raw and key.lower() in _SENSITIVE_CONTENT_KEYS:
            cleaned[key] = "<REDACTED_BY_POLICY>"
        else:
            cleaned[key] = val
    redacted = redact_sensitive_data(cleaned)
    return redacted if isinstance(redacted, dict) else {"value": redacted}


class TraceRecorder:
    """单次 Agent / RAG 检索调用的轻量 Trace 关联器。"""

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
            "trace_id": self.trace_id,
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
        """上报脱敏后的观测事件（无 Langfuse 凭据时静默 no-op，不阻塞业务）。"""
        if self._langfuse_client is None:
            return
        safe_meta = {**self.metadata, **_sanitize_observability_payload(payload)}
        try:
            if hasattr(self._langfuse_client, "create_event"):
                self._langfuse_client.create_event(name=event_name, metadata=safe_meta)
        except Exception:  # noqa: BLE001
            pass

    def log_stage_span(self, span_name: str, *, duration_ms: float, attributes: dict[str, Any] | None = None) -> None:
        """上报阶段耗时 Span（如 query_embedding / vector_recall / keyword_recall / rerank）。"""
        self.log_event(span_name, {"duration_ms": round(float(duration_ms), 2), **(attributes or {})})
