"""不可变原文证据锚点解析服务（严格校验项目权限、未软删、精确版本与 excerpt_hash）。"""
from __future__ import annotations

from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.modules.knowledge.models import KnowledgeDocument
from app.modules.knowledge.reader.projection import compute_sha256
from app.modules.knowledge.reader.schemas import EvidenceResolveOut
from app.modules.knowledge.reader_models import KnowledgeSection


def _unavailable(
    *,
    document_id: int,
    document_version: int,
    section_id: int,
    block_id: str,
    start_offset: int | None,
    end_offset: int | None,
    excerpt_hash: str | None,
    reason: str,
) -> EvidenceResolveOut:
    return EvidenceResolveOut(
        status="unavailable",
        reason=reason,
        document_id=document_id,
        document_version=document_version,
        section_id=section_id,
        block_id=block_id,
        start_offset=start_offset,
        end_offset=end_offset,
        expected_excerpt_hash=excerpt_hash or "",
    )


def _build_resolved(
    *,
    status: Literal["verified", "excerpt_mismatch"],
    reason: str,
    doc: KnowledgeDocument,
    section: KnowledgeSection,
    block: dict,
    block_id: str,
    s_off: int,
    e_off: int,
    excerpt: str,
    expected_hash: str,
    actual_hash: str,
) -> EvidenceResolveOut:
    return EvidenceResolveOut(
        status=status,
        reason=reason,
        document_id=doc.id,
        document_version=section.document_version,
        document_title=doc.title,
        section_id=section.id,
        section_title=section.title,
        heading_path=section.heading_path,
        projection_revision=section.projection_revision,
        block_id=block_id,
        block_type=str(block.get("block_type") or "text"),
        start_offset=s_off,
        end_offset=e_off,
        page_number=block.get("page_number"),
        excerpt=excerpt,
        block_text=str(block.get("text") or ""),
        expected_excerpt_hash=expected_hash,
        actual_excerpt_hash=actual_hash,
        content_hash=section.content_hash,
    )


def resolve_evidence(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    document_id: int,
    document_version: int,
    section_id: int,
    block_id: str,
    start_offset: int | None = None,
    end_offset: int | None = None,
    excerpt_hash: str | None = None,
) -> EvidenceResolveOut:
    """按精确文档版本与章节块解析原文证据，绝不静默替换为更新版本。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    base_kwargs = dict(
        document_id=document_id, document_version=document_version, section_id=section_id,
        block_id=block_id, start_offset=start_offset, end_offset=end_offset, excerpt_hash=excerpt_hash,
    )

    doc = db.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == document_id,
            KnowledgeDocument.project_id == project_id,
            KnowledgeDocument.deleted_at.is_(None),
        )
    )
    if doc is None:
        return _unavailable(**base_kwargs, reason="文档不存在、已删除或无权访问")

    section = db.scalar(
        select(KnowledgeSection).where(
            KnowledgeSection.id == section_id,
            KnowledgeSection.document_id == doc.id,
            KnowledgeSection.project_id == project_id,
            KnowledgeSection.document_version == document_version,
        )
    )
    if section is None:
        return _unavailable(**base_kwargs, reason="指定文档版本或章节不存在")

    target_block = next(
        (b for b in (section.blocks_json or []) if str(b.get("block_id") or "") == block_id),
        None,
    )
    if target_block is None:
        return _unavailable(**base_kwargs, reason="指定原文块不存在")

    block_text = str(target_block.get("text") or "")
    s_off = 0 if start_offset is None else start_offset
    e_off = len(block_text) if end_offset is None else end_offset
    expected_hash = (excerpt_hash or "").strip()

    if s_off < 0 or e_off < s_off or e_off > len(block_text):
        res_status: Literal["verified", "excerpt_mismatch"] = "excerpt_mismatch"
        reason, excerpt, actual_hash = "偏移量超出原文块 Unicode 码点范围", "", ""
    else:
        excerpt = block_text[s_off:e_off]
        actual_hash = compute_sha256(excerpt)
        if expected_hash and expected_hash != actual_hash:
            res_status, reason = "excerpt_mismatch", "原文摘录哈希校验不匹配"
        else:
            res_status, reason = "verified", ""
            expected_hash = expected_hash or actual_hash

    return _build_resolved(
        status=res_status,
        reason=reason,
        doc=doc,
        section=section,
        block=target_block,
        block_id=block_id,
        s_off=s_off,
        e_off=e_off,
        excerpt=excerpt,
        expected_hash=expected_hash,
        actual_hash=actual_hash,
    )
