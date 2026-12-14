"""知识文档提交后自动摘要幂等调度器（K10）。

职责边界：
- 仅在文档与阅读投影事务已提交后调用，绝不在文档入库/索引事务内发起任何网络或模型调用；
- 严格遵循知识库 `summary_config_json.auto_summarize`（默认关闭）；
- 对软删除文档、解析失败文档、纯未变更重索引或无有效对话模型的场景显式阻断，零付费调用；
- 基于 `(project_id, document_id, version, content_hash[:16], category)` 构造确定性幂等键，
  保证相同事件重试严格去重为单条持久化 `knowledge_summary` 任务。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.core.errors import AppError
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.summaries.jobs import enqueue_summary_job
from app.modules.knowledge.summaries.model_binding import resolve_effective_summary_model
from app.modules.knowledge.summaries.schemas import SummaryJobCreateRequest
from app.modules.system.models import User


def build_auto_summary_idempotency_key(doc: KnowledgeDocument) -> str:
    """构造自动摘要确定性幂等键（同版本、同内容哈希、同分类严格去重）。"""
    hash_prefix = (doc.content_hash or "")[:16]
    category = (doc.category or "general").strip() or "general"
    return f"auto-ksum:{doc.project_id}:{doc.id}:v{doc.current_version}:{hash_prefix}:{category}"[:120]


def _resolve_scheduler_auth(db: Session, user_id: int | None) -> AuthContext:
    """按触发用户解析调度权限上下文；缺失用户时使用系统内部上下文。"""
    if user_id is not None:
        user = db.get(User, user_id)
        if user is not None:
            return AuthContext(user_id=user.id, username=user.username, is_admin=bool(user.is_admin))
    return AuthContext(user_id=int(user_id or 0), username="auto_summary_scheduler", is_admin=True)


def _skip_result(reason: str, *, detail: str = "") -> dict[str, Any]:
    res: dict[str, Any] = {
        "scheduled": False,
        "reason": reason,
        "job_id": None,
        "deduplicated": False,
    }
    if detail:
        res["detail"] = detail
    return res


def schedule_auto_summary_after_commit(
    db: Session,
    *,
    doc: KnowledgeDocument,
    org_id: int,
    user_id: int | None,
    trigger_event: str,
    source_or_scope_changed: bool = True,
    auth: AuthContext | None = None,
    auto_dispatch: bool = True,
) -> dict[str, Any]:
    """在文档与投影事务提交后，按策略决定是否幂等入队自动摘要任务。"""
    kb = db.get(KnowledgeBase, doc.knowledge_base_id) if doc.knowledge_base_id else None
    summary_cfg = kb.summary_config_json if (kb is not None and isinstance(kb.summary_config_json, dict)) else {}
    if kb is None or kb.deleted_at is not None or not bool(summary_cfg.get("auto_summarize", False)):
        return _skip_result("auto_summarize_disabled")

    if doc.deleted_at is not None or doc.parse_status != "parsed":
        return _skip_result("source_not_eligible")

    if trigger_event == "reindex_unchanged" or not source_or_scope_changed:
        return _skip_result("source_unchanged")

    try:
        binding = resolve_effective_summary_model(db, org_id, kb=kb)
    except AppError as exc:
        return _skip_result("model_unconfigured_blocked", detail=exc.message)

    if not binding.available:
        return _skip_result(
            "model_unconfigured_blocked",
            detail=binding.unavailable_reason or "未配置可用对话模型，自动摘要已阻断且零付费调用",
        )

    idem_key = build_auto_summary_idempotency_key(doc)
    req = SummaryJobCreateRequest(
        scope_type="document",
        knowledge_base_id=kb.id,
        document_id=doc.id,
        force_regenerate=False,
        allow_extractive_fallback=False,
        idempotency_key=idem_key,
    )
    effective_auth = auth or _resolve_scheduler_auth(db, user_id)
    job_out = enqueue_summary_job(
        db,
        effective_auth,
        doc.project_id,
        req,
        auto_dispatch=auto_dispatch,
    )
    return {
        "scheduled": True,
        "reason": "deduplicated" if job_out.deduplicated else "enqueued",
        "job_id": job_out.job_id,
        "deduplicated": job_out.deduplicated,
        "idempotency_key": idem_key,
        "trigger_event": trigger_event,
    }
