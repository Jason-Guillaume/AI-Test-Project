"""不可变原文证据锚点解析服务（严格校验项目权限、未软删、精确版本、块相对码点偏移与 excerpt_hash）。"""
from __future__ import annotations

from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reader.projection import compute_sha256
from app.modules.knowledge.reader.schemas import EvidenceResolveOut
from app.modules.knowledge.reader_models import KnowledgeSection

CANONICAL_COORD_SYSTEM = "unicode_codepoint_v1"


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


def _verify_block_slice(
    block_text: str,
    *,
    start_offset: int | None,
    end_offset: int | None,
    excerpt_hash: str | None,
    coord_system: str,
) -> tuple[Literal["verified", "excerpt_mismatch"], str, int, int, str, str, str]:
    """按块相对 Unicode 码点坐标系校验偏移边界与原文摘录 SHA-256。"""
    s_off = 0 if start_offset is None else start_offset
    e_off = len(block_text) if end_offset is None else end_offset
    expected_hash = (excerpt_hash or "").strip()

    if coord_system != CANONICAL_COORD_SYSTEM:
        return (
            "excerpt_mismatch",
            f"不支持的证据坐标系：{coord_system}（仅允许 {CANONICAL_COORD_SYSTEM}）",
            s_off,
            e_off,
            "",
            expected_hash,
            "",
        )

    if isinstance(s_off, bool) or isinstance(e_off, bool) or s_off < 0 or e_off < s_off or e_off > len(block_text):
        return (
            "excerpt_mismatch",
            f"偏移量 [{s_off}, {e_off}] 超出原文块 Unicode 码点范围 [0, {len(block_text)}]",
            int(s_off),
            int(e_off),
            "",
            expected_hash,
            "",
        )

    excerpt = block_text[s_off:e_off]
    actual_hash = compute_sha256(excerpt)
    if expected_hash and expected_hash != actual_hash:
        return (
            "excerpt_mismatch",
            "原文摘录哈希校验不匹配",
            s_off,
            e_off,
            excerpt,
            expected_hash,
            actual_hash,
        )
    return "verified", "", s_off, e_off, excerpt, (expected_hash or actual_hash), actual_hash


def _load_active_doc_and_section(
    db: Session,
    project_id: int,
    *,
    document_id: int,
    document_version: int,
    section_id: int,
    projection_revision: str | None,
) -> tuple[KnowledgeDocument | None, KnowledgeSection | None, str]:
    """加载未软删的文档、活跃知识库与精确版本章节，失败时返回中文不可用原因。"""
    doc = db.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == document_id,
            KnowledgeDocument.project_id == project_id,
            KnowledgeDocument.deleted_at.is_(None),
        )
    )
    if doc is None:
        return None, None, "文档不存在、已删除或无权访问"

    if doc.knowledge_base_id is not None:
        active_kb = db.scalar(
            select(KnowledgeBase.id).where(
                KnowledgeBase.id == doc.knowledge_base_id,
                KnowledgeBase.project_id == project_id,
                KnowledgeBase.deleted_at.is_(None),
            )
        )
        if active_kb is None:
            return None, None, "所属知识库不存在或已删除"

    section = db.scalar(
        select(KnowledgeSection).where(
            KnowledgeSection.id == section_id,
            KnowledgeSection.document_id == doc.id,
            KnowledgeSection.project_id == project_id,
            KnowledgeSection.document_version == document_version,
        )
    )
    if section is None:
        return None, None, "指定文档版本或章节不存在"
    if projection_revision and section.projection_revision != projection_revision:
        return None, None, "章节投影版本不匹配，拒绝跨投影版本静默替换"
    return doc, section, ""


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
    projection_revision: str | None = None,
    coord_system: str = CANONICAL_COORD_SYSTEM,
) -> EvidenceResolveOut:
    """按精确文档版本与块相对 Unicode 码点坐标解析原文证据，绝不静默替换为其他版本。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    base_kwargs = dict(
        document_id=document_id, document_version=document_version, section_id=section_id,
        block_id=block_id, start_offset=start_offset, end_offset=end_offset, excerpt_hash=excerpt_hash,
    )
    doc, section, unavail_reason = _load_active_doc_and_section(
        db,
        project_id,
        document_id=document_id,
        document_version=document_version,
        section_id=section_id,
        projection_revision=projection_revision,
    )
    if doc is None or section is None:
        return _unavailable(**base_kwargs, reason=unavail_reason)

    target_block = next((b for b in (section.blocks_json or []) if str(b.get("block_id") or "") == block_id), None)
    if target_block is None:
        return _unavailable(**base_kwargs, reason="指定原文块不存在")

    block_text = str(target_block.get("text") or "")
    res_status, reason, s_off, e_off, excerpt, expected_hash, actual_hash = _verify_block_slice(
        block_text,
        start_offset=start_offset,
        end_offset=end_offset,
        excerpt_hash=excerpt_hash,
        coord_system=coord_system,
    )
    return _build_resolved(
        status=res_status, reason=reason, doc=doc, section=section, block=target_block,
        block_id=block_id, s_off=s_off, e_off=e_off, excerpt=excerpt,
        expected_hash=expected_hash, actual_hash=actual_hash,
    )
