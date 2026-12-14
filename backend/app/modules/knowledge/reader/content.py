"""知识文档章节树、规范化原文分页、技术切片分页与历史版本阅读服务。"""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.knowledge.kb_ops import get_doc_or_404
from app.modules.knowledge.models import KnowledgeChunk, KnowledgeDocumentVersion
from app.modules.knowledge.reader.catalog import to_summary_brief
from app.modules.knowledge.reader.projection import ensure_document_projection
from app.modules.knowledge.reader.schemas import (
    ChunkPageItemOut,
    ChunkPageOut,
    DocumentContentBlockOut,
    DocumentContentPageOut,
    ReaderBlockOut,
    SectionDetailOut,
    SectionNodeOut,
    SectionPageOut,
    VersionDetailOut,
    VersionPageItemOut,
    VersionPageOut,
)
from app.modules.knowledge.reader_models import KnowledgeSection, KnowledgeSummary

MAX_CONTENT_BYTES = 65536


def _to_section_node(
    sec: KnowledgeSection,
    *,
    child_count: int = 0,
    summary_status: str = "not_generated",
    review_status: str = "not_reviewed",
) -> SectionNodeOut:
    return SectionNodeOut(
        id=sec.id, document_id=sec.document_id, document_version=sec.document_version,
        projection_revision=sec.projection_revision, parent_section_id=sec.parent_section_id,
        section_key=sec.section_key, title=sec.title, ordinal=sec.ordinal, depth=sec.depth,
        heading_path=sec.heading_path, is_synthetic=sec.is_synthetic,
        page_start=sec.page_start, page_end=sec.page_end,
        block_count=len(sec.blocks_json or []), char_count=len(sec.normalized_text or ""),
        content_hash=sec.content_hash, child_count=child_count,
        summary_status=summary_status, review_status=review_status,
    )


def _truncate_utf8(text: str, max_bytes: int) -> tuple[str, int, bool]:
    encoded = text.encode("utf-8")
    total_bytes = len(encoded)
    if total_bytes <= max_bytes:
        return text, total_bytes, False
    return encoded[:max_bytes].decode("utf-8", errors="ignore"), total_bytes, True


def _load_section_meta(
    db: Session, *, project_id: int, sec_ids: list[int]
) -> tuple[dict[int, int], dict[int, tuple[str, str]]]:
    if not sec_ids:
        return {}, {}
    child_rows = db.execute(
        select(KnowledgeSection.parent_section_id, func.count(KnowledgeSection.id))
        .where(KnowledgeSection.parent_section_id.in_(sec_ids), KnowledgeSection.is_active.is_(True))
        .group_by(KnowledgeSection.parent_section_id)
    ).all()
    child_counts = {int(r[0]): int(r[1]) for r in child_rows if r[0] is not None}

    sum_rows = db.execute(
        select(KnowledgeSummary.section_id, KnowledgeSummary.generation_status, KnowledgeSummary.review_status).where(
            KnowledgeSummary.project_id == project_id,
            KnowledgeSummary.scope_type == "section",
            KnowledgeSummary.section_id.in_(sec_ids),
            KnowledgeSummary.is_current.is_(True),
        )
    ).all()
    summary_map = {int(r[0]): (str(r[1]), str(r[2])) for r in sum_rows if r[0] is not None}
    return child_counts, summary_map


def list_sections(
    db: Session,
    auth: AuthContext,
    project_id: int,
    document_id: int,
    *,
    version: int | None = None,
    parent_section_id: int | None = None,
    root_only: bool = False,
    page: int = 1,
    page_size: int = 50,
) -> SectionPageOut:
    """分页查询文档章节树节点，包含子节点数与当前章节摘要状态。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    doc = get_doc_or_404(db, project_id=project_id, document_id=document_id, include_deleted=False)
    target_version = version if version is not None else doc.current_version
    safe_page, safe_size = max(page, 1), min(max(page_size, 1), 100)

    all_active = ensure_document_projection(db, doc, version_number=target_version)
    stmt = select(KnowledgeSection).where(
        KnowledgeSection.project_id == project_id,
        KnowledgeSection.document_id == doc.id,
        KnowledgeSection.document_version == target_version,
        KnowledgeSection.is_active.is_(True),
    )
    if parent_section_id is not None:
        stmt = stmt.where(KnowledgeSection.parent_section_id == parent_section_id)
    elif root_only:
        stmt = stmt.where(KnowledgeSection.parent_section_id.is_(None))

    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    rows = list(
        db.scalars(
            stmt.order_by(KnowledgeSection.ordinal.asc(), KnowledgeSection.id.asc())
            .offset((safe_page - 1) * safe_size)
            .limit(safe_size)
        ).all()
    )
    child_counts, summary_map = _load_section_meta(db, project_id=project_id, sec_ids=[s.id for s in rows])
    items = [
        _to_section_node(
            sec,
            child_count=child_counts.get(sec.id, 0),
            summary_status=summary_map.get(sec.id, ("not_generated", "not_reviewed"))[0],
            review_status=summary_map.get(sec.id, ("not_generated", "not_reviewed"))[1],
        )
        for sec in rows
    ]
    return SectionPageOut(
        document_id=doc.id,
        document_version=target_version,
        projection_revision=all_active[0].projection_revision if all_active else "",
        items=items,
        page=safe_page,
        page_size=safe_size,
        total=total,
        has_more=(safe_page * safe_size) < total,
    )


def get_section_detail(
    db: Session, auth: AuthContext, project_id: int, document_id: int, section_id: int
) -> SectionDetailOut:
    """获取单章节详情、规范化原文块及当前章节摘要。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    doc = get_doc_or_404(db, project_id=project_id, document_id=document_id, include_deleted=False)
    sec = db.scalar(
        select(KnowledgeSection).where(
            KnowledgeSection.id == section_id,
            KnowledgeSection.document_id == doc.id,
            KnowledgeSection.project_id == project_id,
        )
    )
    if sec is None:
        raise AppError(404, "SECTION_NOT_FOUND", "文档章节不存在")

    child_count = int(
        db.scalar(
            select(func.count(KnowledgeSection.id)).where(
                KnowledgeSection.parent_section_id == sec.id, KnowledgeSection.is_active.is_(True)
            )
        )
        or 0
    )
    summary = db.scalar(
        select(KnowledgeSummary).where(
            KnowledgeSummary.project_id == project_id,
            KnowledgeSummary.scope_type == "section",
            KnowledgeSummary.section_id == sec.id,
            KnowledgeSummary.is_current.is_(True),
        )
    )
    brief = to_summary_brief(summary)
    return SectionDetailOut(
        section=_to_section_node(
            sec, child_count=child_count, summary_status=brief.generation_status, review_status=brief.review_status
        ),
        blocks=[ReaderBlockOut.model_validate(b) for b in (sec.blocks_json or [])],
        normalized_text=sec.normalized_text,
        current_summary=brief,
    )


def _flatten_section_blocks(sections: list[KnowledgeSection]) -> list[DocumentContentBlockOut]:
    flat: list[DocumentContentBlockOut] = []
    for sec in sections:
        for raw_blk in sec.blocks_json or []:
            flat.append(
                DocumentContentBlockOut(
                    section_id=sec.id,
                    section_title=sec.title,
                    heading_path=sec.heading_path,
                    block_id=str(raw_blk.get("block_id") or ""),
                    block_type=str(raw_blk.get("block_type") or "text"),
                    text=str(raw_blk.get("text") or ""),
                    start_offset=int(raw_blk.get("start_offset") or 0),
                    end_offset=int(raw_blk.get("end_offset") or 0),
                    coord_system=str(raw_blk.get("coord_system") or "unicode_codepoint_v1"),
                    page_number=raw_blk.get("page_number"),
                    excerpt_hash=str(raw_blk.get("excerpt_hash") or ""),
                    metadata=dict(raw_blk.get("metadata") or {}),
                )
            )
    return flat


def get_document_content(
    db: Session,
    auth: AuthContext,
    project_id: int,
    document_id: int,
    *,
    version: int | None = None,
    section_id: int | None = None,
    page: int = 1,
    page_size: int = 50,
    max_bytes: int = MAX_CONTENT_BYTES,
) -> DocumentContentPageOut:
    """分页返回文档规范化原文块（按 64KB 字节上限截断，严禁降级拼叠重叠 RAG 切片）。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    doc = get_doc_or_404(db, project_id=project_id, document_id=document_id, include_deleted=False)
    target_version = version if version is not None else doc.current_version
    safe_page, safe_size = max(page, 1), min(max(page_size, 1), 100)
    safe_max = min(max(max_bytes, 1024), MAX_CONTENT_BYTES)

    sections = ensure_document_projection(db, doc, version_number=target_version)
    proj_rev = sections[0].projection_revision if sections else ""
    if section_id is not None:
        sections = [s for s in sections if s.id == section_id]
        if not sections:
            raise AppError(404, "SECTION_NOT_FOUND", "指定版本下不存在该章节")

    flat = _flatten_section_blocks(sections)
    start_idx = (safe_page - 1) * safe_size
    bounded: list[DocumentContentBlockOut] = []
    used_bytes, truncated_by_bytes = 0, False

    for blk in flat[start_idx : start_idx + safe_size]:
        blk_bytes = len(blk.text.encode("utf-8"))
        if bounded and (used_bytes + blk_bytes) > safe_max:
            truncated_by_bytes = True
            break
        if not bounded and blk_bytes > safe_max:
            cut_text, _, _ = _truncate_utf8(blk.text, safe_max)
            bounded.append(blk.model_copy(update={"text": cut_text}))
            used_bytes, truncated_by_bytes = len(cut_text.encode("utf-8")), True
            break
        bounded.append(blk)
        used_bytes += blk_bytes

    return DocumentContentPageOut(
        document_id=doc.id,
        document_version=target_version,
        projection_revision=proj_rev,
        is_chunk_fallback=False,
        items=bounded,
        page=safe_page,
        page_size=safe_size,
        total=len(flat),
        has_more=truncated_by_bytes or (start_idx + len(bounded) < len(flat)),
        returned_bytes=used_bytes,
        max_bytes=safe_max,
        truncated_by_bytes=truncated_by_bytes,
    )


def list_chunk_page(
    db: Session,
    auth: AuthContext,
    project_id: int,
    document_id: int,
    *,
    version: int | None = None,
    section_path: str | None = None,
    chunk_type: str | None = None,
    include_inactive: bool = False,
    page: int = 1,
    page_size: int = 20,
) -> ChunkPageOut:
    """分页查询文档技术切片（最大 100 条，不返回原始向量数组）。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    doc = get_doc_or_404(db, project_id=project_id, document_id=document_id, include_deleted=False)
    safe_page, safe_size = max(page, 1), min(max(page_size, 1), 100)

    stmt = select(KnowledgeChunk).where(
        KnowledgeChunk.project_id == project_id, KnowledgeChunk.document_id == doc.id
    )
    if version is not None:
        stmt = stmt.where(KnowledgeChunk.version_number == version)
    if section_path:
        stmt = stmt.where(KnowledgeChunk.section_path.ilike(f"%{section_path.strip()}%"))
    if chunk_type:
        stmt = stmt.where(KnowledgeChunk.chunk_type == chunk_type)
    if not include_inactive:
        stmt = stmt.where(KnowledgeChunk.is_active.is_(True))

    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    rows = list(
        db.scalars(
            stmt.order_by(
                KnowledgeChunk.index_generation.desc(), KnowledgeChunk.chunk_index.asc(), KnowledgeChunk.id.asc()
            )
            .offset((safe_page - 1) * safe_size)
            .limit(safe_size)
        ).all()
    )
    items = [
        ChunkPageItemOut(
            id=c.id, document_id=c.document_id, version_number=c.version_number,
            index_generation=c.index_generation, chunk_index=c.chunk_index,
            section_path=c.section_path, page_number=c.page_number, chunk_type=c.chunk_type,
            token_count=c.token_count, content=c.content, content_hash=c.content_hash,
            is_active=c.is_active, has_embedding=c.embedding is not None, created_at=c.created_at,
        )
        for c in rows
    ]
    return ChunkPageOut(
        document_id=doc.id, items=items, page=safe_page, page_size=safe_size, total=total, has_more=(safe_page * safe_size) < total
    )


def list_version_page(
    db: Session, auth: AuthContext, project_id: int, document_id: int, *, page: int = 1, page_size: int = 20
) -> VersionPageOut:
    """分页查询文档历史版本记录。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    doc = get_doc_or_404(db, project_id=project_id, document_id=document_id, include_deleted=False)
    safe_page, safe_size = max(page, 1), min(max(page_size, 1), 100)

    stmt = select(KnowledgeDocumentVersion).where(
        KnowledgeDocumentVersion.project_id == project_id, KnowledgeDocumentVersion.document_id == doc.id
    )
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    rows = list(
        db.scalars(
            stmt.order_by(KnowledgeDocumentVersion.version_number.desc())
            .offset((safe_page - 1) * safe_size)
            .limit(safe_size)
        ).all()
    )
    return VersionPageOut(
        document_id=doc.id,
        items=[VersionPageItemOut.model_validate(v) for v in rows],
        page=safe_page,
        page_size=safe_size,
        total=total,
        has_more=(safe_page * safe_size) < total,
    )


def get_version_detail(
    db: Session,
    auth: AuthContext,
    project_id: int,
    document_id: int,
    version_number: int,
    *,
    max_bytes: int = 32768,
) -> VersionDetailOut:
    """获取单版本元数据及有界内容预览。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    doc = get_doc_or_404(db, project_id=project_id, document_id=document_id, include_deleted=False)
    ver = db.scalar(
        select(KnowledgeDocumentVersion).where(
            KnowledgeDocumentVersion.project_id == project_id,
            KnowledgeDocumentVersion.document_id == doc.id,
            KnowledgeDocumentVersion.version_number == version_number,
        )
    )
    if ver is None:
        raise AppError(404, "VERSION_NOT_FOUND", f"文档版本 v{version_number} 不存在")

    preview, total_bytes, truncated = _truncate_utf8(ver.content_snapshot or "", min(max(max_bytes, 1024), MAX_CONTENT_BYTES))
    active_secs = list(
        db.scalars(
            select(KnowledgeSection).where(
                KnowledgeSection.document_id == doc.id,
                KnowledgeSection.document_version == version_number,
                KnowledgeSection.is_active.is_(True),
            )
        ).all()
    )
    return VersionDetailOut(
        id=ver.id, document_id=ver.document_id, version_number=ver.version_number,
        content_hash=ver.content_hash, change_note=ver.change_note, chunk_count=ver.chunk_count,
        index_status=ver.index_status, created_by=ver.created_by, created_at=ver.created_at,
        content_preview=preview, total_bytes=total_bytes, truncated=truncated,
        projection_revision=active_secs[0].projection_revision if active_secs else "",
        section_count=len(active_secs),
    )
