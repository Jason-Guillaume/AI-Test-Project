"""知识中心概览聚合服务（真实计数、零分母返回 None、主题卡片、最近更新与健康检查）。"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.modules.knowledge.kb_ops import resolve_kb
from app.modules.knowledge.models import KnowledgeBase, KnowledgeChunk, KnowledgeDocument
from app.modules.knowledge.reader.catalog import to_summary_brief
from app.modules.knowledge.reader.schemas import (
    HealthActionItemOut,
    KnowledgeOverviewOut,
    RecentUpdateOut,
    SummaryStatusBriefOut,
    TopicCardOut,
)
from app.modules.knowledge.reader_models import KnowledgeSection, KnowledgeSummary


def _safe_ratio(numerator: int, denominator: int) -> float | None:
    """分母为 0 时必须返回 None，严禁虚报 100% 或 0%。"""
    if denominator <= 0:
        return None
    return round(numerator / denominator, 4)


def _build_topic_cards(
    docs: list[KnowledgeDocument],
    kb_map: dict[int, str],
    summary_by_doc: dict[int, KnowledgeSummary],
) -> list[TopicCardOut]:
    grouped: dict[tuple[int | None, str], list[KnowledgeDocument]] = defaultdict(list)
    for d in docs:
        grouped[(d.knowledge_base_id, d.category)].append(d)

    cards: list[TopicCardOut] = []
    for (kb_id, category), group_docs in grouped.items():
        doc_count = len(group_docs)
        parsed_count = sum(1 for d in group_docs if d.parse_status == "parsed")
        summarized_count = sum(
            1
            for d in group_docs
            if d.id in summary_by_doc and summary_by_doc[d.id].generation_status in {"ready", "partial"}
        )
        latest_ts: datetime | None = max((d.updated_at for d in group_docs), default=None)
        cards.append(
            TopicCardOut(
                knowledge_base_id=kb_id,
                knowledge_base_name=kb_map.get(kb_id, "") if kb_id is not None else "",
                category=category,
                document_count=doc_count,
                parsed_count=parsed_count,
                summarized_count=summarized_count,
                summary_coverage_ratio=_safe_ratio(summarized_count, doc_count),
                latest_updated_at=latest_ts,
            )
        )
    cards.sort(key=lambda c: (-c.document_count, c.knowledge_base_id or 0, c.category))
    return cards


def _append_health(
    items: list[HealthActionItemOut],
    *,
    code: str,
    severity: Literal["info", "warning", "error"],
    title: str,
    detail: str,
    doc_ids: list[int],
    count: int | None = None,
) -> None:
    actual_count = len(doc_ids) if count is None else count
    if actual_count <= 0:
        return
    items.append(
        HealthActionItemOut(
            code=code, severity=severity, title=title, count=actual_count, detail=detail, document_ids=doc_ids[:10]
        )
    )


def _build_health_items(
    docs: list[KnowledgeDocument],
    kbs: list[KnowledgeBase],
    summary_by_doc: dict[int, KnowledgeSummary],
) -> list[HealthActionItemOut]:
    items: list[HealthActionItemOut] = []
    failed_ids = [d.id for d in docs if d.parse_status == "failed" or d.index_status == "failed"]
    _append_health(
        items,
        code="failed_parse",
        severity="error",
        title="存在解析或索引失败文档",
        detail=f"共 {len(failed_ids)} 篇文档解析/索引异常，建议检查格式并重试解析。",
        doc_ids=failed_ids,
    )
    stale_ids = [d.id for d in docs if d.id in summary_by_doc and summary_by_doc[d.id].generation_status == "stale"]
    _append_health(
        items,
        code="stale_summary",
        severity="warning",
        title="存在过期摘要需刷新",
        detail=f"共 {len(stale_ids)} 篇文档摘要已过期，建议重新生成以同步最新内容。",
        doc_ids=stale_ids,
    )
    missing_ids = [
        d.id
        for d in docs
        if d.parse_status == "parsed"
        and (d.id not in summary_by_doc or summary_by_doc[d.id].generation_status not in {"ready", "partial", "stale"})
    ]
    _append_health(
        items,
        code="missing_summary",
        severity="info",
        title="存在尚未生成摘要的已解析文档",
        detail=f"共 {len(missing_ids)} 篇已解析文档尚未生成可用摘要，可按需批量提交摘要任务。",
        doc_ids=missing_ids,
    )
    pending_ids = [
        d.id
        for d in docs
        if d.id in summary_by_doc
        and summary_by_doc[d.id].generation_status in {"ready", "partial"}
        and summary_by_doc[d.id].review_status == "not_reviewed"
    ]
    _append_health(
        items,
        code="pending_review",
        severity="info",
        title="存在待审核摘要",
        detail=f"共 {len(pending_ids)} 篇文档摘要已就绪但尚未人工审核确认。",
        doc_ids=pending_ids,
    )
    rebuild_kbs = [kb for kb in kbs if kb.rebuild_required]
    reasons = "；".join(kb.rebuild_reason or kb.name for kb in rebuild_kbs[:3])
    _append_health(
        items,
        code="rebuild_required",
        severity="warning",
        title="知识库索引待重建",
        detail=f"共 {len(rebuild_kbs)} 个知识库需要安全重建索引：{reasons}",
        doc_ids=[],
        count=len(rebuild_kbs),
    )
    return items


def _load_overview_aggregates(
    db: Session, *, project_id: int, docs: list[KnowledgeDocument]
) -> tuple[int, int, dict[int, KnowledgeSummary]]:
    active_doc_ids = [d.id for d in docs]
    if not active_doc_ids:
        return 0, 0, {}
    doc_ver_map = {d.id: d.current_version for d in docs}
    available_sections = int(
        db.scalar(
            select(func.count(KnowledgeSection.id)).where(
                KnowledgeSection.project_id == project_id,
                KnowledgeSection.document_id.in_(active_doc_ids),
                KnowledgeSection.is_active.is_(True),
            )
        )
        or 0
    )
    active_chunks = int(
        db.scalar(
            select(func.count(KnowledgeChunk.id)).where(
                KnowledgeChunk.project_id == project_id,
                KnowledgeChunk.document_id.in_(active_doc_ids),
                KnowledgeChunk.is_active.is_(True),
            )
        )
        or 0
    )
    sum_rows = list(
        db.scalars(
            select(KnowledgeSummary).where(
                KnowledgeSummary.project_id == project_id,
                KnowledgeSummary.scope_type == "document",
                KnowledgeSummary.document_id.in_(active_doc_ids),
                KnowledgeSummary.is_current.is_(True),
            )
        ).all()
    )
    summary_by_doc = {
        s.document_id: s
        for s in sum_rows
        if s.document_id is not None and s.document_version == doc_ver_map.get(s.document_id)
    }
    return available_sections, active_chunks, summary_by_doc


def _load_summary_preview(
    db: Session, *, project_id: int, knowledge_base_id: int | None
) -> SummaryStatusBriefOut | None:
    stmt = select(KnowledgeSummary).where(
        KnowledgeSummary.project_id == project_id,
        KnowledgeSummary.scope_type == "base",
        KnowledgeSummary.is_current.is_(True),
    )
    if knowledge_base_id is not None:
        stmt = stmt.where(KnowledgeSummary.knowledge_base_id == knowledge_base_id)
    summary = db.scalar(stmt.order_by(KnowledgeSummary.updated_at.desc(), KnowledgeSummary.id.desc()).limit(1))
    return to_summary_brief(summary) if summary is not None else None


def get_knowledge_overview(
    db: Session, auth: AuthContext, project_id: int, *, knowledge_base_id: int | None = None
) -> KnowledgeOverviewOut:
    """汇总项目/知识库概览指标、主题分布卡片、最近更新与可执行健康建议。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    if knowledge_base_id is not None:
        resolve_kb(db, project_id=project_id, kb_id=knowledge_base_id, user_id=auth.user_id)

    kb_stmt = select(KnowledgeBase).where(
        KnowledgeBase.project_id == project_id, KnowledgeBase.deleted_at.is_(None)
    )
    doc_stmt = select(KnowledgeDocument).where(
        KnowledgeDocument.project_id == project_id, KnowledgeDocument.deleted_at.is_(None)
    )
    if knowledge_base_id is not None:
        kb_stmt = kb_stmt.where(KnowledgeBase.id == knowledge_base_id)
        doc_stmt = doc_stmt.where(KnowledgeDocument.knowledge_base_id == knowledge_base_id)

    kbs = list(db.scalars(kb_stmt).all())
    docs = list(db.scalars(doc_stmt.order_by(KnowledgeDocument.updated_at.desc(), KnowledgeDocument.id.desc())).all())
    available_sections, active_chunks, summary_by_doc = _load_overview_aggregates(db, project_id=project_id, docs=docs)

    total_docs = len(docs)
    parsed_docs = sum(1 for d in docs if d.parse_status == "parsed")
    kw_docs = sum(1 for d in docs if d.keyword_status == "indexed")
    vec_docs = sum(1 for d in docs if d.vector_status == "indexed")
    summarized_docs = sum(
        1 for d in docs if d.id in summary_by_doc and summary_by_doc[d.id].generation_status in {"ready", "partial"}
    )
    recent_updates = [
        RecentUpdateOut(
            document_id=d.id,
            title=d.title,
            category=d.category,
            source_type=d.source_type,
            current_version=d.current_version,
            parse_status=d.parse_status,
            summary_status=summary_by_doc[d.id].generation_status if d.id in summary_by_doc else "not_generated",
            updated_at=d.updated_at,
        )
        for d in docs[:10]
    ]
    return KnowledgeOverviewOut(
        project_id=project_id,
        knowledge_base_id=knowledge_base_id,
        active_documents=total_docs,
        parsed_documents=parsed_docs,
        available_sections=available_sections,
        active_chunks=active_chunks,
        keyword_indexed_documents=kw_docs,
        vector_indexed_documents=vec_docs,
        summarized_documents=summarized_docs,
        keyword_coverage_ratio=_safe_ratio(kw_docs, total_docs),
        vector_coverage_ratio=_safe_ratio(vec_docs, total_docs),
        summary_coverage_ratio=_safe_ratio(summarized_docs, total_docs),
        topic_cards=_build_topic_cards(docs, {kb.id: kb.name for kb in kbs}, summary_by_doc),
        recent_updates=recent_updates,
        health_items=_build_health_items(docs, kbs, summary_by_doc),
        summary_preview=_load_summary_preview(db, project_id=project_id, knowledge_base_id=knowledge_base_id),
    )
