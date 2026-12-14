"""知识文档提交后自动摘要幂等调度与持久化补偿器（IC04）。

职责边界：
- 投影写入与 `KnowledgeDocument.metadata_json["auto_summary_intent"]` 原子同事务提交；
- 仅在文档与阅读投影事务已提交后调度入队，绝不在文档入库/索引事务内发起任何网络或模型调用；
- 严格遵循知识库 `summary_config_json.auto_summarize`（默认关闭），对软删、解析失败、未变重索引或无可用模型显式阻断；
- 幂等键绑定 `(project_id, document_id, version, projection_revision, content_hash[:12], category)`；
- 调度失败仅记录 `dispatch_failed` 意图状态供补偿，绝不反向影响已提交的文档上传或索引成功结果。
"""
from __future__ import annotations

import inspect
import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.core.errors import AppError
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSection
from app.modules.knowledge.summaries.jobs import enqueue_summary_job
from app.modules.knowledge.summaries.model_binding import resolve_effective_summary_model
from app.modules.knowledge.summaries.schemas import SummaryJobCreateRequest
from app.modules.system.models import User

logger = logging.getLogger(__name__)

_INTENT_KEY = "auto_summary_intent"
_RECONCILABLE_STATES = ("pending", "dispatch_failed")


def _utc_iso() -> str:
    return datetime.now(UTC).isoformat()


def _is_kb_auto_summarize_enabled(kb: KnowledgeBase | None) -> bool:
    if kb is None or kb.deleted_at is not None:
        return False
    cfg = kb.summary_config_json if isinstance(kb.summary_config_json, dict) else {}
    return bool(cfg.get("auto_summarize", False))


def _update_intent_metadata(doc: KnowledgeDocument, intent: dict[str, Any]) -> None:
    meta = dict(doc.metadata_json) if isinstance(doc.metadata_json, dict) else {}
    meta[_INTENT_KEY] = intent
    doc.metadata_json = meta


def record_auto_summary_intent(
    db: Session,
    *,
    doc: KnowledgeDocument,
    projection_revision: str,
    trigger_event: str,
    source_or_scope_changed: bool = True,
) -> dict[str, Any] | None:
    """在投影提交前同事务原子记录待调度自动摘要意图（仅在开启自动摘要且内容/投影/分类变更时写入）。"""
    if doc.deleted_at is not None or doc.parse_status != "parsed":
        return None
    if trigger_event == "reindex_unchanged" or not source_or_scope_changed:
        return None
    kb = db.get(KnowledgeBase, doc.knowledge_base_id) if doc.knowledge_base_id else None
    if not _is_kb_auto_summarize_enabled(kb):
        return None
    intent = {
        "projection_revision": (projection_revision or "").strip(),
        "document_version": int(doc.current_version),
        "content_hash": doc.content_hash or "",
        "category": (doc.category or "").strip(),
        "trigger_event": trigger_event,
        "state": "pending",
        "updated_at": _utc_iso(),
    }
    _update_intent_metadata(doc, intent)
    return intent


def build_auto_summary_idempotency_key(
    doc: KnowledgeDocument,
    *,
    projection_revision: str = "",
) -> str:
    """构造绑定投影修订号的自动摘要确定性幂等键（同版本、同投影、同哈希、同分类严格去重）。"""
    proj_rev = (projection_revision or "").strip()
    if not proj_rev and isinstance(doc.metadata_json, dict):
        intent = doc.metadata_json.get(_INTENT_KEY)
        if isinstance(intent, dict):
            proj_rev = str(intent.get("projection_revision") or "").strip()
    proj_tag = proj_rev.replace("proj:", "")[:16] if proj_rev else "noproj"
    hash_prefix = (doc.content_hash or "")[:12]
    category = (doc.category or "general").strip() or "general"
    return f"auto-ksum:{doc.project_id}:{doc.id}:v{doc.current_version}:{proj_tag}:{hash_prefix}:{category}"[:120]


def _resolve_scheduler_auth(db: Session, user_id: int | None) -> AuthContext:
    """按触发用户解析项目级权限上下文；绝不伪造全局超级管理员身份。"""
    if user_id is not None:
        user = db.get(User, user_id)
        if user is not None:
            return AuthContext(user_id=user.id, username=user.username, is_admin=bool(user.is_admin))
    return AuthContext(user_id=int(user_id or 0), username="auto_summary_scheduler", is_admin=False)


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


def _resolve_active_projection_revision(db: Session, doc: KnowledgeDocument, provided: str = "") -> str:
    if provided.strip():
        return provided.strip()
    if isinstance(doc.metadata_json, dict):
        intent = doc.metadata_json.get(_INTENT_KEY)
        if isinstance(intent, dict) and intent.get("projection_revision"):
            return str(intent["projection_revision"]).strip()
    active_rev = db.scalar(
        select(KnowledgeSection.projection_revision)
        .where(
            KnowledgeSection.document_id == doc.id,
            KnowledgeSection.document_version == doc.current_version,
            KnowledgeSection.is_active.is_(True),
        )
        .limit(1)
    )
    return str(active_rev or "")


def _persist_intent_transition(
    db: Session,
    doc_id: int,
    *,
    state: str,
    job_id: int | None = None,
    idempotency_key: str = "",
    error: str = "",
) -> None:
    """在独立提交中更新文档的 auto_summary_intent 状态，避免吞掉或破坏业务事务。"""
    try:
        doc = db.get(KnowledgeDocument, doc_id)
        if doc is None:
            return
        meta = dict(doc.metadata_json) if isinstance(doc.metadata_json, dict) else {}
        existing = meta.get(_INTENT_KEY)
        intent = dict(existing) if isinstance(existing, dict) else {
            "document_version": int(doc.current_version),
            "content_hash": doc.content_hash or "",
            "category": (doc.category or "").strip(),
        }
        intent["state"] = state
        intent["updated_at"] = _utc_iso()
        if job_id is not None:
            intent["job_id"] = job_id
        if idempotency_key:
            intent["idempotency_key"] = idempotency_key
        if error:
            intent["error"] = error[:300]
        else:
            intent.pop("error", None)
        meta[_INTENT_KEY] = intent
        doc.metadata_json = meta
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.warning("更新文档 #%s auto_summary_intent 状态为 %s 失败", doc_id, state, exc_info=True)


def _call_enqueue_summary_job(
    db: Session,
    auth: AuthContext,
    project_id: int,
    req: SummaryJobCreateRequest,
    *,
    auto_dispatch: bool,
    internal_auto_summary: bool,
) -> Any:
    """兼容调用摘要入队接口：支持受限内部自动摘要上下文参数（零超级管理员伪造）。"""
    params = inspect.signature(enqueue_summary_job).parameters
    kwargs: dict[str, Any] = {"auto_dispatch": auto_dispatch}
    if "internal_auto_summary" in params:
        kwargs["internal_auto_summary"] = internal_auto_summary
    if "trigger_source" in params:
        kwargs["trigger_source"] = "auto_summary"
    return enqueue_summary_job(db, auth, project_id, req, **kwargs)


def schedule_auto_summary_after_commit(
    db: Session,
    *,
    doc: KnowledgeDocument,
    org_id: int,
    user_id: int | None,
    trigger_event: str,
    source_or_scope_changed: bool = True,
    projection_revision: str = "",
    auth: AuthContext | None = None,
    auto_dispatch: bool = True,
) -> dict[str, Any]:
    """在文档与投影事务提交后，按策略幂等入队自动摘要任务（失败仅记账，绝不抛出破坏文档提交）。"""
    kb = db.get(KnowledgeBase, doc.knowledge_base_id) if doc.knowledge_base_id else None
    if not _is_kb_auto_summarize_enabled(kb):
        return _skip_result("auto_summarize_disabled")

    if doc.deleted_at is not None or doc.parse_status != "parsed":
        return _skip_result("source_not_eligible")

    if trigger_event == "reindex_unchanged" or not source_or_scope_changed:
        return _skip_result("source_unchanged")

    try:
        binding = resolve_effective_summary_model(db, org_id, kb=kb)
    except AppError as exc:
        _persist_intent_transition(db, doc.id, state="dispatch_failed", error=exc.message)
        return _skip_result("model_unconfigured_blocked", detail=exc.message)

    if not binding.available:
        reason = binding.unavailable_reason or "未配置可用对话模型，自动摘要已阻断且零付费调用"
        _persist_intent_transition(db, doc.id, state="dispatch_failed", error=reason)
        return _skip_result("model_unconfigured_blocked", detail=reason)

    resolved_proj_rev = _resolve_active_projection_revision(db, doc, projection_revision)
    idem_key = build_auto_summary_idempotency_key(doc, projection_revision=resolved_proj_rev)
    req = SummaryJobCreateRequest(
        scope_type="document",
        knowledge_base_id=kb.id,
        document_id=doc.id,
        force_regenerate=False,
        allow_extractive_fallback=False,
        idempotency_key=idem_key,
    )
    effective_auth = auth or _resolve_scheduler_auth(db, user_id)
    try:
        job_out = _call_enqueue_summary_job(
            db,
            effective_auth,
            doc.project_id,
            req,
            auto_dispatch=auto_dispatch,
            internal_auto_summary=True,
        )
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        err_msg = getattr(exc, "message", None) or str(exc)
        logger.warning("文档 #%s 自动摘要入队失败（已记录待补偿）: %s", doc.id, err_msg)
        _persist_intent_transition(db, doc.id, state="dispatch_failed", idempotency_key=idem_key, error=err_msg)
        return _skip_result("dispatch_failed", detail=err_msg[:300])

    _persist_intent_transition(db, doc.id, state="dispatched", job_id=job_out.job_id, idempotency_key=idem_key)
    return {
        "scheduled": True,
        "reason": "deduplicated" if job_out.deduplicated else "enqueued",
        "job_id": job_out.job_id,
        "deduplicated": job_out.deduplicated,
        "idempotency_key": idem_key,
        "projection_revision": resolved_proj_rev,
        "trigger_event": trigger_event,
    }


def reconcile_pending_auto_summaries(
    db: Session,
    project_id: int,
    *,
    org_id: int,
    knowledge_base_id: int | None = None,
    limit: int = 50,
    auto_dispatch: bool = True,
) -> dict[str, Any]:
    """补偿调度处于 pending/dispatch_failed 意图的文档（严禁回填无意图的历史存量文档）。"""
    kb_stmt = select(KnowledgeBase).where(
        KnowledgeBase.project_id == project_id,
        KnowledgeBase.deleted_at.is_(None),
    )
    if knowledge_base_id is not None:
        kb_stmt = kb_stmt.where(KnowledgeBase.id == knowledge_base_id)
    enabled_kb_ids = [kb.id for kb in db.scalars(kb_stmt).all() if _is_kb_auto_summarize_enabled(kb)]
    if not enabled_kb_ids:
        return {"scanned": 0, "dispatched": 0, "deduplicated": 0, "failed": 0, "skipped": 0, "items": []}

    bounded_limit = max(1, min(int(limit), 200))
    docs = list(
        db.scalars(
            select(KnowledgeDocument)
            .where(
                KnowledgeDocument.project_id == project_id,
                KnowledgeDocument.knowledge_base_id.in_(enabled_kb_ids),
                KnowledgeDocument.deleted_at.is_(None),
                KnowledgeDocument.parse_status == "parsed",
                KnowledgeDocument.metadata_json[_INTENT_KEY]["state"].astext.in_(_RECONCILABLE_STATES),
            )
            .order_by(KnowledgeDocument.id.asc())
            .limit(bounded_limit)
        ).all()
    )

    counts = {"scanned": len(docs), "dispatched": 0, "deduplicated": 0, "failed": 0, "skipped": 0}
    items: list[dict[str, Any]] = []
    for doc in docs:
        intent = (doc.metadata_json or {}).get(_INTENT_KEY) or {}
        intent_ver = intent.get("document_version")
        if intent_ver is not None and int(intent_ver) != int(doc.current_version):
            _persist_intent_transition(db, doc.id, state="superseded")
            counts["skipped"] += 1
            items.append({"document_id": doc.id, "status": "superseded"})
            continue
        res = schedule_auto_summary_after_commit(
            db,
            doc=doc,
            org_id=org_id,
            user_id=doc.created_by,
            trigger_event=str(intent.get("trigger_event") or "reconcile"),
            source_or_scope_changed=True,
            projection_revision=str(intent.get("projection_revision") or ""),
            auto_dispatch=auto_dispatch,
        )
        if res["scheduled"]:
            counts["deduplicated" if res["deduplicated"] else "dispatched"] += 1
        elif res["reason"] in ("dispatch_failed", "model_unconfigured_blocked"):
            counts["failed"] += 1
        else:
            counts["skipped"] += 1
        items.append({"document_id": doc.id, **res})
    return {**counts, "items": items}


def reconcile_all_pending_auto_summaries(limit_per_project: int = 20) -> dict[str, int]:
    """全量巡检所有启用自动摘要的活跃项目，按项目隔离异常补偿待调度文档（F06 定时入口）。"""
    from app.core.database import SessionLocal
    from app.modules.projects.models import Project

    totals = {"projects": 0, "scanned": 0, "dispatched": 0, "deduplicated": 0, "failed": 0, "skipped": 0, "errors": 0}
    with SessionLocal() as db:
        rows = db.execute(
            select(Project.id, Project.organization_id, KnowledgeBase.summary_config_json)
            .join(KnowledgeBase, KnowledgeBase.project_id == Project.id)
            .where(
                Project.deleted_at.is_(None),
                Project.archived_at.is_(None),
                KnowledgeBase.deleted_at.is_(None),
            )
        ).all()
        project_orgs: dict[int, int] = {}
        for pid, oid, cfg in rows:
            if isinstance(cfg, dict) and bool(cfg.get("auto_summarize", False)):
                project_orgs[int(pid)] = int(oid)

    for pid, oid in sorted(project_orgs.items()):
        totals["projects"] += 1
        try:
            with SessionLocal() as pdb:
                res = reconcile_pending_auto_summaries(pdb, pid, org_id=oid, limit=limit_per_project)
            for key in ("scanned", "dispatched", "deduplicated", "failed", "skipped"):
                totals[key] += int(res.get(key) or 0)
        except Exception:  # noqa: BLE001
            totals["errors"] += 1
            logger.warning("自动摘要定时补偿项目 #%s 失败", pid, exc_info=True)
    return totals
