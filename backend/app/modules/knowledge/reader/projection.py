"""知识文档阅读投影构建器（基于 ParsedBlock 确定性派生章节树与 Unicode 码点块坐标）。

严禁将重叠 RAG 切片拼叠为规范化原文；解析器或投影指纹变化时原子切换活跃投影版本。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.storage import resolve_artifact_path
from app.modules.execution.models import Artifact
from app.modules.knowledge.models import KnowledgeDocument, KnowledgeDocumentVersion
from app.modules.knowledge.parsers import ParsedBlock, parse_document
from app.modules.knowledge.reader_models import KnowledgeSection

PROJECTION_ALGO_VERSION = "proj-v1"
MAX_SECTION_DEPTH = 6
SYNTHETIC_SECTION_CHAR_LIMIT = 4000
_BINARY_SOURCE_TYPES = frozenset({"pdf", "docx", "xlsx"})


@dataclass
class _SectionDraft:
    """内存章节投影草稿（落库前用于计算确定性哈希与父子层级）。"""

    ordinal: int
    depth: int
    title: str
    heading_path: str
    section_key: str
    is_synthetic: bool
    parent_ordinal: int | None = None
    indexed_blocks: list[tuple[int, ParsedBlock]] = field(default_factory=list)
    normalized_text: str = ""
    blocks_json: list[dict[str, Any]] = field(default_factory=list)
    content_hash: str = ""
    source_block_start: int = 0
    source_block_end: int = 0
    page_start: int | None = None
    page_end: int | None = None


def compute_sha256(text: str) -> str:
    """计算 UTF-8 文本的 SHA-256 十六进制摘要。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normalize_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _split_heading_parts(section_path: str) -> list[str]:
    raw_parts = [p.strip() for p in section_path.split(" > ") if p.strip()]
    if len(raw_parts) <= MAX_SECTION_DEPTH:
        return raw_parts
    return [*raw_parts[: MAX_SECTION_DEPTH - 1], " / ".join(raw_parts[MAX_SECTION_DEPTH - 1 :])]


def _make_section_key(ordinal: int, heading_path: str, *, is_synthetic: bool) -> str:
    tag = "syn" if is_synthetic else "sec"
    return f"{tag}-{ordinal}-{compute_sha256(f'{tag}:{ordinal}:{heading_path}')[:12]}"


def _new_draft(
    drafts: list[_SectionDraft],
    *,
    depth: int,
    title: str,
    heading_path: str,
    parent_ordinal: int | None,
    is_synthetic: bool,
) -> _SectionDraft:
    ordinal = len(drafts)
    node = _SectionDraft(
        ordinal=ordinal,
        depth=min(depth, MAX_SECTION_DEPTH - 1),
        title=title[:300],
        heading_path=heading_path[:600],
        section_key=_make_section_key(ordinal, heading_path, is_synthetic=is_synthetic),
        is_synthetic=is_synthetic,
        parent_ordinal=parent_ordinal,
    )
    drafts.append(node)
    return node


def _build_synthetic_drafts(blocks: list[ParsedBlock], *, doc_title: str) -> list[_SectionDraft]:
    """针对无标题长文档生成确定性合成章节，按字符上限切分防止单节过大。"""
    if not blocks:
        title = (doc_title or "正文")[:300]
        return [_new_draft([], depth=0, title=title, heading_path=title, parent_ordinal=None, is_synthetic=True)]

    groups: list[list[tuple[int, ParsedBlock]]] = []
    cur: list[tuple[int, ParsedBlock]] = []
    cur_chars = 0
    for idx, blk in enumerate(blocks):
        blk_len = len(_normalize_text(blk.text))
        if cur and (cur_chars + blk_len + 2) > SYNTHETIC_SECTION_CHAR_LIMIT:
            groups.append(cur)
            cur, cur_chars = [], 0
        cur.append((idx, blk))
        cur_chars += blk_len + (2 if len(cur) > 1 else 0)
    if cur:
        groups.append(cur)

    drafts: list[_SectionDraft] = []
    single = len(groups) == 1
    for ord_idx, grp in enumerate(groups):
        title = (doc_title or "正文") if single else f"正文第 {ord_idx + 1} 节"
        node = _new_draft(drafts, depth=0, title=title, heading_path=title, parent_ordinal=None, is_synthetic=True)
        node.indexed_blocks = grp
    return drafts


def _build_structured_drafts(blocks: list[ParsedBlock]) -> list[_SectionDraft]:
    """按解析块中的标题路径派生有序章节树，保留重复标题出现顺序并约束最大深度。"""
    drafts: list[_SectionDraft] = []
    stack: list[tuple[str, _SectionDraft]] = []
    preamble: _SectionDraft | None = None

    for idx, blk in enumerate(blocks):
        parts = _split_heading_parts(blk.section_path or "")
        if not parts:
            if not stack:
                if preamble is None:
                    preamble = _new_draft(
                        drafts, depth=0, title="导言", heading_path="导言", parent_ordinal=None, is_synthetic=True
                    )
                preamble.indexed_blocks.append((idx, blk))
            else:
                stack[-1][1].indexed_blocks.append((idx, blk))
            continue

        common = 0
        while common < len(stack) and common < len(parts) and stack[common][0] == parts[common]:
            common += 1
        if common == len(parts) and len(parts) < len(stack):
            common -= 1
        del stack[common:]

        for level in range(common, len(parts)):
            title = parts[level]
            hpath = " > ".join(parts[: level + 1])
            parent_ord = stack[-1][1].ordinal if stack else None
            node = _new_draft(
                drafts, depth=level, title=title, heading_path=hpath, parent_ordinal=parent_ord, is_synthetic=False
            )
            stack.append((title, node))
        stack[-1][1].indexed_blocks.append((idx, blk))
    return drafts


def _finalize_draft(draft: _SectionDraft) -> None:
    """构建章节规范化文本、blocks_json（unicode_codepoint_v1 码点偏移）与哈希。"""
    text_parts: list[str] = []
    blocks_payload: list[dict[str, Any]] = []
    pages: list[int] = []
    cursor = 0

    for local_idx, (_, blk) in enumerate(draft.indexed_blocks):
        norm = _normalize_text(blk.text)
        if local_idx > 0:
            cursor += 2
        start_off, end_off = cursor, cursor + len(norm)
        cursor = end_off
        text_parts.append(norm)
        if blk.page_number is not None:
            pages.append(blk.page_number)
        blocks_payload.append(
            {
                "block_id": f"b-{local_idx}",
                "block_type": blk.block_type or "text",
                "text": norm,
                "start_offset": start_off,
                "end_offset": end_off,
                "coord_system": "unicode_codepoint_v1",
                "page_number": blk.page_number,
                "excerpt_hash": compute_sha256(norm),
                "metadata": dict(blk.metadata or {}),
            }
        )

    draft.normalized_text = "\n\n".join(text_parts)
    draft.blocks_json = blocks_payload
    draft.content_hash = compute_sha256(draft.normalized_text)
    if draft.indexed_blocks:
        draft.source_block_start = draft.indexed_blocks[0][0]
        draft.source_block_end = draft.indexed_blocks[-1][0]
    draft.page_start = min(pages) if pages else None
    draft.page_end = max(pages) if pages else None


def _resolve_source_blocks(
    db: Session, doc: KnowledgeDocument, *, target_version: int, parsed_blocks: list[ParsedBlock] | None
) -> tuple[list[ParsedBlock], str, str]:
    """获取指定版本的解析块、源文本哈希与解析器名称。"""
    source_text, source_hash, artifact_id = doc.content or "", doc.content_hash or "", doc.artifact_id
    if target_version != doc.current_version:
        ver = db.scalar(
            select(KnowledgeDocumentVersion).where(
                KnowledgeDocumentVersion.document_id == doc.id,
                KnowledgeDocumentVersion.version_number == target_version,
            )
        )
        if ver is not None:
            source_text, source_hash, artifact_id = ver.content_snapshot or "", ver.content_hash or "", ver.artifact_id

    source_hash = source_hash or compute_sha256(source_text)
    if parsed_blocks is not None:
        return list(parsed_blocks), source_hash, doc.parser_used or "provided_blocks"

    raw_bytes: bytes | None = None
    filename = doc.source_ref or None
    if doc.source_type in _BINARY_SOURCE_TYPES and artifact_id:
        art = db.get(Artifact, artifact_id)
        if art is not None:
            path = resolve_artifact_path(art.storage_path)
            if path.exists():
                raw_bytes, filename = path.read_bytes(), art.name

    if raw_bytes is None and not source_text.strip():
        return [], source_hash, doc.parser_used or "empty"

    parsed = parse_document(
        raw_bytes=raw_bytes,
        raw_text=None if raw_bytes is not None else source_text,
        filename=filename,
        source_type=doc.source_type,
    )
    parser_name = str(parsed.metadata.get("parser") or doc.parser_used or f"builtin_{parsed.source_type}")
    return parsed.blocks, source_hash, parser_name


def _compute_projection_revision(
    *, parser_fingerprint: str, source_content_hash: str, drafts: list[_SectionDraft]
) -> str:
    manifest = {
        "parser_fingerprint": parser_fingerprint,
        "source_content_hash": source_content_hash,
        "sections": [
            {"key": d.section_key, "depth": d.depth, "path": d.heading_path, "hash": d.content_hash, "s": d.is_synthetic}
            for d in drafts
        ],
    }
    raw = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"proj:{compute_sha256(raw)[:16]}"


def _retire_active_sections(
    db: Session, *, doc_id: int, version: int, exclude_rev: str | None = None
) -> None:
    stmt = update(KnowledgeSection).where(
        KnowledgeSection.document_id == doc_id,
        KnowledgeSection.document_version == version,
        KnowledgeSection.is_active.is_(True),
    )
    if exclude_rev is not None:
        stmt = stmt.where(KnowledgeSection.projection_revision != exclude_rev)
    db.execute(stmt.values(is_active=False, retired_at=datetime.now(UTC)))


def _persist_drafts(
    db: Session,
    doc: KnowledgeDocument,
    *,
    target_version: int,
    proj_rev: str,
    source_hash: str,
    parser_fingerprint: str,
    drafts: list[_SectionDraft],
) -> list[KnowledgeSection]:
    ordinal_to_id: dict[int, int] = {}
    created: list[KnowledgeSection] = []
    for d in drafts:
        sec = KnowledgeSection(
            project_id=doc.project_id,
            knowledge_base_id=doc.knowledge_base_id,
            document_id=doc.id,
            document_version=target_version,
            projection_revision=proj_rev,
            parent_section_id=ordinal_to_id.get(d.parent_ordinal) if d.parent_ordinal is not None else None,
            section_key=d.section_key,
            title=d.title,
            ordinal=d.ordinal,
            depth=d.depth,
            heading_path=d.heading_path,
            is_synthetic=d.is_synthetic,
            source_block_start=d.source_block_start,
            source_block_end=d.source_block_end,
            page_start=d.page_start,
            page_end=d.page_end,
            normalized_text=d.normalized_text,
            blocks_json=d.blocks_json,
            content_hash=d.content_hash,
            source_content_hash=source_hash,
            parser_fingerprint=parser_fingerprint,
            is_active=True,
            retired_at=None,
        )
        db.add(sec)
        db.flush()
        ordinal_to_id[d.ordinal] = sec.id
        created.append(sec)
    return created


def build_document_projection(
    db: Session,
    doc: KnowledgeDocument,
    *,
    parsed_blocks: list[ParsedBlock] | None = None,
    version_number: int | None = None,
    force_rebuild: bool = False,
) -> list[KnowledgeSection]:
    """为指定文档版本构建确定性章节阅读投影，并在投影修订变更时原子退役旧投影。"""
    target_version = version_number if version_number is not None else doc.current_version
    blocks, source_hash, parser_name = _resolve_source_blocks(
        db, doc, target_version=target_version, parsed_blocks=parsed_blocks
    )
    parser_fingerprint = f"{PROJECTION_ALGO_VERSION}:{doc.source_type}:{parser_name}"[:128]
    has_headings = any(bool((b.section_path or "").strip()) for b in blocks)
    drafts = _build_structured_drafts(blocks) if has_headings else _build_synthetic_drafts(blocks, doc_title=doc.title)
    for draft in drafts:
        _finalize_draft(draft)

    proj_rev = _compute_projection_revision(
        parser_fingerprint=parser_fingerprint, source_content_hash=source_hash, drafts=drafts
    )
    existing_active = list(
        db.scalars(
            select(KnowledgeSection)
            .where(
                KnowledgeSection.document_id == doc.id,
                KnowledgeSection.document_version == target_version,
                KnowledgeSection.is_active.is_(True),
            )
            .order_by(KnowledgeSection.ordinal.asc(), KnowledgeSection.id.asc())
        ).all()
    )
    if existing_active and existing_active[0].projection_revision == proj_rev and not force_rebuild:
        return existing_active

    same_rev = list(
        db.scalars(
            select(KnowledgeSection)
            .where(
                KnowledgeSection.document_id == doc.id,
                KnowledgeSection.document_version == target_version,
                KnowledgeSection.projection_revision == proj_rev,
            )
            .order_by(KnowledgeSection.ordinal.asc(), KnowledgeSection.id.asc())
        ).all()
    )
    if same_rev:
        _retire_active_sections(db, doc_id=doc.id, version=target_version, exclude_rev=proj_rev)
        for row in same_rev:
            row.is_active, row.retired_at = True, None
        db.flush()
        return same_rev

    if existing_active:
        _retire_active_sections(db, doc_id=doc.id, version=target_version)
    return _persist_drafts(
        db,
        doc,
        target_version=target_version,
        proj_rev=proj_rev,
        source_hash=source_hash,
        parser_fingerprint=parser_fingerprint,
        drafts=drafts,
    )


def ensure_document_projection(
    db: Session, doc: KnowledgeDocument, *, version_number: int | None = None
) -> list[KnowledgeSection]:
    """懒加载保障文档指定版本存在活跃阅读投影（纯确定性解析，绝不调用大模型）。"""
    target_version = version_number if version_number is not None else doc.current_version
    existing = list(
        db.scalars(
            select(KnowledgeSection)
            .where(
                KnowledgeSection.document_id == doc.id,
                KnowledgeSection.document_version == target_version,
                KnowledgeSection.is_active.is_(True),
            )
            .order_by(KnowledgeSection.ordinal.asc(), KnowledgeSection.id.asc())
        ).all()
    )
    if existing:
        return existing
    sections = build_document_projection(db, doc, version_number=target_version)
    db.commit()
    return sections
