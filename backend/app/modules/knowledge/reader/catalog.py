"""知识中心文档目录分页查询与受保护文档详情服务。"""
from __future__ import annotations

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.modules.knowledge.kb_ops import get_doc_or_404
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument, KnowledgeDocumentVersion
from app.modules.knowledge.reader.projection import ensure_document_projection
from app.modules.knowledge.reader.schemas import (
    CatalogDocumentItemOut,
    CatalogPageOut,
    DocumentDetailOut,
    SummaryStatusBriefOut,
)
from app.modules.knowledge.reader_models import KnowledgeSection, KnowledgeSummary


def to_summary_brief(summary: KnowledgeSummary | None) -> SummaryStatusBriefOut:
    """将 KnowledgeSummary ORM 记录转换为简要状态对象。"""
    if summary is None:
        return SummaryStatusBriefOut()
    return SummaryStatusBriefOut(
        summary_id=summary.id,
        generation_status=summary.generation_status,
        review_status=summary.review_status,
        revision_number=summary.revision_number,
        stale_reason=summary.stale_reason,
        summary_text=summary.summary_text,
        summary_json=dict(summary.summary_json or {}),
        coverage_processed=summary.coverage_processed,
        coverage_total=summary.coverage_total,
        updated_at=summary.updated_at,
    )


def _apply_catalog_filters(stmt: object, filters: dict[str, object]) -> object:
    if filters["knowledge_base_id"] is not None:
        stmt = stmt.where(KnowledgeDocument.knowledge_base_id == filters["knowledge_base_id"])
    if filters["category"]:
        stmt = stmt.where(KnowledgeDocument.category == filters["category"])
    if filters["source_type"]:
        stmt = stmt.where(KnowledgeDocument.source_type == filters["source_type"])
    if filters["parse_status"]:
        stmt = stmt.where(KnowledgeDocument.parse_status == filters["parse_status"])
    q = str(filters["q"] or "").strip()
    if q:
        pattern = f"%{q}%"
        stmt = stmt.where(
            or_(
                KnowledgeDocument.title.ilike(pattern),
                KnowledgeDocument.source_ref.ilike(pattern),
                KnowledgeDocument.category.ilike(pattern),
            )
        )
    summary_status = filters["summary_status"]
    if summary_status == "not_generated":
        stmt = stmt.where(or_(KnowledgeSummary.id.is_(None), KnowledgeSummary.generation_status == "not_generated"))
    elif summary_status:
        stmt = stmt.where(KnowledgeSummary.generation_status == summary_status)
    review_status = filters["review_status"]
    if review_status == "not_reviewed":
        stmt = stmt.where(or_(KnowledgeSummary.id.is_(None), KnowledgeSummary.review_status == "not_reviewed"))
    elif review_status:
        stmt = stmt.where(KnowledgeSummary.review_status == review_status)
    return stmt


def _load_catalog_enrichments(
    db: Session, rows: list[object]
) -> tuple[dict[int, str], dict[tuple[int, int], int]]:
    doc_ids = [r.id for r in rows]
    kb_ids = list({r.knowledge_base_id for r in rows if r.knowledge_base_id is not None})
    kb_map = (
        dict(db.execute(select(KnowledgeBase.id, KnowledgeBase.name).where(KnowledgeBase.id.in_(kb_ids))).all())
        if kb_ids
        else {}
    )
    sec_counts: dict[tuple[int, int], int] = {}
    if doc_ids:
        sec_rows = db.execute(
            select(KnowledgeSection.document_id, KnowledgeSection.document_version, func.count(KnowledgeSection.id))
            .where(KnowledgeSection.document_id.in_(doc_ids), KnowledgeSection.is_active.is_(True))
            .group_by(KnowledgeSection.document_id, KnowledgeSection.document_version)
        ).all()
        sec_counts = {(int(r[0]), int(r[1])): int(r[2]) for r in sec_rows}
    return kb_map, sec_counts


def _to_catalog_item(
    row: object, kb_map: dict[int, str], sec_counts: dict[tuple[int, int], int]
) -> CatalogDocumentItemOut:
    return CatalogDocumentItemOut(
        id=row.id,
        project_id=row.project_id,
        knowledge_base_id=row.knowledge_base_id,
        knowledge_base_name=kb_map.get(row.knowledge_base_id, "") if row.knowledge_base_id else "",
        title=row.title,
        category=row.category,
        source_type=row.source_type,
        source_origin=row.source_origin,
        source_ref=row.source_ref,
        current_version=row.current_version,
        index_status=row.index_status,
        parse_status=row.parse_status,
        keyword_status=row.keyword_status,
        vector_status=row.vector_status,
        chunk_count=row.chunk_count,
        vector_chunk_count=row.vector_chunk_count,
        section_count=sec_counts.get((row.id, row.current_version), 0),
        summary_status=row.generation_status or "not_generated",
        review_status=row.review_status or "not_reviewed",
        content_hash=row.content_hash,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def get_catalog(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    knowledge_base_id: int | None = None,
    category: str | None = None,
    source_type: str | None = None,
    parse_status: str | None = None,
    summary_status: str | None = None,
    review_status: str | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> CatalogPageOut:
    """分页查询项目知识文档目录（按 updated_at DESC, id DESC 排序，不返回原文与向量）。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    safe_page, safe_size = max(page, 1), min(max(page_size, 1), 100)
    filters = {
        "knowledge_base_id": knowledge_base_id,
        "category": category,
        "source_type": source_type,
        "parse_status": parse_status,
        "summary_status": summary_status,
        "review_status": review_status,
        "q": q,
    }
    join_cond = and_(
        KnowledgeSummary.project_id == KnowledgeDocument.project_id,
        KnowledgeSummary.scope_type == "document",
        KnowledgeSummary.document_id == KnowledgeDocument.id,
        KnowledgeSummary.document_version == KnowledgeDocument.current_version,
        KnowledgeSummary.is_current.is_(True),
    )
    base_from = KnowledgeDocument.__table__.outerjoin(KnowledgeSummary.__table__, join_cond)
    base_where = (KnowledgeDocument.project_id == project_id, KnowledgeDocument.deleted_at.is_(None))

    count_stmt = _apply_catalog_filters(
        select(func.count(KnowledgeDocument.id)).select_from(base_from).where(*base_where), filters
    )
    total = int(db.scalar(count_stmt) or 0)

    cols = (
        KnowledgeDocument.id, KnowledgeDocument.project_id, KnowledgeDocument.knowledge_base_id,
        KnowledgeDocument.title, KnowledgeDocument.category, KnowledgeDocument.source_type,
        KnowledgeDocument.source_origin, KnowledgeDocument.source_ref, KnowledgeDocument.current_version,
        KnowledgeDocument.index_status, KnowledgeDocument.parse_status, KnowledgeDocument.keyword_status,
        KnowledgeDocument.vector_status, KnowledgeDocument.chunk_count, KnowledgeDocument.vector_chunk_count,
        KnowledgeDocument.content_hash, KnowledgeDocument.created_at, KnowledgeDocument.updated_at,
        KnowledgeSummary.generation_status, KnowledgeSummary.review_status,
    )
    data_stmt = _apply_catalog_filters(select(*cols).select_from(base_from).where(*base_where), filters)
    rows = list(
        db.execute(
            data_stmt.order_by(KnowledgeDocument.updated_at.desc(), KnowledgeDocument.id.desc())
            .offset((safe_page - 1) * safe_size)
            .limit(safe_size)
        ).all()
    )
    kb_map, sec_counts = _load_catalog_enrichments(db, rows)
    items = [_to_catalog_item(r, kb_map, sec_counts) for r in rows]
    return CatalogPageOut(
        items=items, page=safe_page, page_size=safe_size, total=total, has_more=(safe_page * safe_size) < total
    )


def get_document_detail(
    db: Session, auth: AuthContext, project_id: int, document_id: int, *, version: int | None = None
) -> DocumentDetailOut:
    """获取受保护文档详情（显式支持历史版本，严禁静默替换为新版内容）。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    doc = get_doc_or_404(db, project_id=project_id, document_id=document_id, include_deleted=False)
    target_version = version if version is not None else doc.current_version
    ver_row = db.scalar(
        select(KnowledgeDocumentVersion).where(
            KnowledgeDocumentVersion.document_id == doc.id,
            KnowledgeDocumentVersion.project_id == project_id,
            KnowledgeDocumentVersion.version_number == target_version,
        )
    )
    if version is not None and ver_row is None and target_version != doc.current_version:
        from app.core.errors import AppError

        raise AppError(404, "DOCUMENT_VERSION_NOT_FOUND", f"文档 #{document_id} 不存在版本 v{target_version}")
    sections = ensure_document_projection(db, doc, version_number=target_version)

    kb = db.get(KnowledgeBase, doc.knowledge_base_id) if doc.knowledge_base_id is not None else None
    version_count = int(
        db.scalar(
            select(func.count(KnowledgeDocumentVersion.id)).where(
                KnowledgeDocumentVersion.document_id == doc.id,
                KnowledgeDocumentVersion.project_id == project_id,
            )
        )
        or 0
    )
    summary = db.scalar(
        select(KnowledgeSummary).where(
            KnowledgeSummary.project_id == project_id,
            KnowledgeSummary.scope_type == "document",
            KnowledgeSummary.document_id == doc.id,
            KnowledgeSummary.document_version == target_version,
            KnowledgeSummary.is_current.is_(True),
        )
    )
    return DocumentDetailOut(
        id=doc.id,
        project_id=doc.project_id,
        knowledge_base_id=doc.knowledge_base_id,
        knowledge_base_name=kb.name if kb is not None else "",
        title=doc.title,
        category=doc.category,
        source_type=doc.source_type,
        source_origin=doc.source_origin,
        source_ref=doc.source_ref,
        artifact_id=doc.artifact_id,
        current_version=doc.current_version,
        viewing_version=target_version,
        is_historical_version=(target_version != doc.current_version),
        content_hash=ver_row.content_hash if ver_row is not None else doc.content_hash,
        index_status=ver_row.index_status if ver_row is not None else doc.index_status,
        parse_status=doc.parse_status,
        keyword_status=doc.keyword_status,
        vector_status=doc.vector_status,
        parser_used=doc.parser_used,
        chunker_used=doc.chunker_used,
        chunk_count=ver_row.chunk_count if ver_row is not None else doc.chunk_count,
        vector_chunk_count=doc.vector_chunk_count,
        section_count=len(sections),
        version_count=version_count,
        active_projection_revision=sections[0].projection_revision if sections else "",
        parser_fingerprint=sections[0].parser_fingerprint if sections else "",
        current_summary=to_summary_brief(summary),
        metadata_json=dict(doc.metadata_json or {}),
        index_error=doc.index_error,
        indexed_at=doc.indexed_at,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    )
