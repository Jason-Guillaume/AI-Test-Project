"""Docling HybridChunker 适配与 Token 预算感知结构分块器。

特性：
- 优先为结构丰富的 PDF/DOCX 接入 Docling Serve 官方 `HybridChunker`（保留标题路径、页码与 doc_items 溯源）；
- 为 Markdown/TXT/OpenAPI/Excel 保留结构感知分块（表格自动保留表头、接口契约块整体保护）；
- 结合 `tiktoken` 精确计量 Token，强制限制（含 `[section_path]` 元信息前缀）不超过 Embedding 模型最大输入 Token 上限。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.modules.knowledge.docling_adapter import (
    DOCLING_SUPPORTED_TYPES,
    DoclingChunkItem,
    count_text_tokens,
    try_docling_hybrid_chunk,
)
from app.modules.knowledge.parsers import ParsedBlock, ParsedDocument
from app.modules.knowledge.text_processing import (
    DOMAIN_TERMS,
    build_search_tokens_text,
    clean_text,
    compute_content_hash,
    tokenize_chinese_and_code,
)

__all__ = [
    "DOMAIN_TERMS",
    "ChunkDraft",
    "ChunkingOutcome",
    "build_search_tokens_text",
    "chunk_parsed_document",
    "clean_text",
    "compute_content_hash",
    "run_chunking_pipeline",
    "tokenize_chinese_and_code",
]

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？；.!?;])\s*")


@dataclass
class ChunkDraft:
    """分块器输出的待索引切片（含精确 Token 计数与 Docling 节点溯源引用）。"""

    chunk_index: int
    content: str
    content_hash: str
    section_path: str
    page_number: int | None
    chunk_type: str
    token_count: int
    search_tokens: str
    doc_item_refs: list[dict[str, Any]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ChunkingOutcome:
    """一次分块流水线完整输出（记录实际解析器/分块器与回退原因）。"""

    drafts: list[ChunkDraft]
    parser_used: str
    chunker_used: str
    fallback_reason: str = ""


def _measure(text: str, *, unit: str, tokenizer_name: str) -> int:
    return count_text_tokens(text, tokenizer_name) if unit == "tokens" else len(text)


def _split_text_hard_by_tokens(text: str, max_tokens: int, tokenizer_name: str) -> list[str]:
    """二分步长硬切分，确保任意片段严格不超过 max_tokens，避免 Embedding 静默截断。"""
    if count_text_tokens(text, tokenizer_name) <= max_tokens:
        return [text]
    pieces: list[str] = []
    remaining = text.strip()
    while remaining:
        if count_text_tokens(remaining, tokenizer_name) <= max_tokens:
            pieces.append(remaining)
            break
        lo, hi = 1, len(remaining)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if count_text_tokens(remaining[:mid], tokenizer_name) <= max_tokens:
                lo = mid
            else:
                hi = mid - 1
        cut = max(1, lo)
        pieces.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    return [p for p in pieces if p]


def _split_long_paragraph(
    text: str, max_size: int, overlap: int, *, unit: str = "chars", tokenizer_name: str = "cl100k_base"
) -> list[str]:
    """在句子边界拆分超长段落，支持字符或 Token 预算及重叠窗口。"""
    if _measure(text, unit=unit, tokenizer_name=tokenizer_name) <= max_size:
        return [text]
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(text) if s.strip()]
    if len(sentences) <= 1:
        if unit == "tokens":
            return _split_text_hard_by_tokens(text, max_size, tokenizer_name)
        pieces: list[str] = []
        start, step = 0, max(max_size - overlap, 1)
        while start < len(text):
            end = min(start + max_size, len(text))
            pieces.append(text[start:end].strip())
            if end >= len(text):
                break
            start += step
        return [p for p in pieces if p]

    chunks: list[str] = []
    cur = ""
    for sent in sentences:
        if _measure(sent, unit=unit, tokenizer_name=tokenizer_name) > max_size:
            if cur:
                chunks.append(cur)
                cur = ""
            sub = (
                _split_text_hard_by_tokens(sent, max_size, tokenizer_name)
                if unit == "tokens"
                else _split_long_paragraph(sent, max_size, overlap, unit="chars")
            )
            chunks.extend(sub)
            continue
        candidate = f"{cur} {sent}".strip() if cur else sent
        if _measure(candidate, unit=unit, tokenizer_name=tokenizer_name) <= max_size:
            cur = candidate
        else:
            chunks.append(cur)
            tail_chars = overlap if unit == "chars" else overlap * 2
            tail = cur[-tail_chars:].strip() if tail_chars > 0 and len(cur) > tail_chars else ""
            cand_with_tail = f"{tail} {sent}".strip() if tail else sent
            cur = cand_with_tail if _measure(cand_with_tail, unit=unit, tokenizer_name=tokenizer_name) <= max_size else sent
    if cur:
        chunks.append(cur)
    return chunks


def _split_large_table(
    table_md: str, max_size: int, *, unit: str = "chars", tokenizer_name: str = "cl100k_base"
) -> list[str]:
    """表格超限时按行分组并自动保留表头与分隔线。"""
    if _measure(table_md, unit=unit, tokenizer_name=tokenizer_name) <= max_size:
        return [table_md]
    lines = [ln for ln in table_md.split("\n") if ln.strip()]
    if len(lines) <= 2:
        return [table_md]
    header_text = "\n".join(lines[:2])
    chunks: list[str] = []
    cur_rows: list[str] = []
    for row in lines[2:]:
        candidate = header_text + "\n" + "\n".join(cur_rows + [row])
        if cur_rows and _measure(candidate, unit=unit, tokenizer_name=tokenizer_name) > max_size:
            chunks.append(header_text + "\n" + "\n".join(cur_rows))
            cur_rows = [row]
        else:
            cur_rows.append(row)
    if cur_rows:
        chunks.append(header_text + "\n" + "\n".join(cur_rows))
    return chunks


def _build_chunk_drafts_with_token_cap(
    *,
    start_index: int,
    title: str,
    body: str,
    section_path: str,
    page_number: int | None,
    chunk_type: str,
    max_embedding_tokens: int,
    tokenizer_name: str,
    include_metadata_prefix: bool,
    doc_item_refs: list[dict[str, Any]] | None = None,
    extra_meta: dict[str, Any] | None = None,
) -> list[ChunkDraft]:
    """构造切片并强制校验含 `[section_path]` 前缀的总 Token 数不超过 max_embedding_tokens。"""
    cleaned = clean_text(body)
    if not cleaned:
        return []
    prefix = f"[{section_path}]\n" if (include_metadata_prefix and section_path and not cleaned.startswith(f"[{section_path}]")) else ""
    prefix_tokens = count_text_tokens(prefix, tokenizer_name) if prefix else 0
    body_budget = max(32, max_embedding_tokens - prefix_tokens)

    if count_text_tokens(cleaned, tokenizer_name) > body_budget:
        sub_pieces = (
            _split_large_table(cleaned, body_budget, unit="tokens", tokenizer_name=tokenizer_name)
            if chunk_type == "table"
            else _split_long_paragraph(cleaned, body_budget, overlap=0, unit="tokens", tokenizer_name=tokenizer_name)
        )
        bounded_pieces: list[str] = []
        for sp in sub_pieces:
            if count_text_tokens(sp, tokenizer_name) > body_budget:
                bounded_pieces.extend(_split_text_hard_by_tokens(sp, body_budget, tokenizer_name))
            else:
                bounded_pieces.append(sp)
    else:
        bounded_pieces = [cleaned]

    out: list[ChunkDraft] = []
    for offset, piece in enumerate(bounded_pieces):
        contextual = f"{prefix}{piece}" if prefix else piece
        out.append(
            ChunkDraft(
                chunk_index=start_index + offset,
                content=contextual,
                content_hash=compute_content_hash(contextual),
                section_path=section_path,
                page_number=page_number,
                chunk_type=chunk_type,
                token_count=count_text_tokens(contextual, tokenizer_name),
                search_tokens=build_search_tokens_text(title, section_path, piece),
                doc_item_refs=list(doc_item_refs or []),
                metadata={
                    "title": title,
                    "section_path": section_path,
                    "page_number": page_number,
                    "chunk_type": chunk_type,
                    **(extra_meta or {}),
                },
            )
        )
    return out


def _convert_docling_items(
    items: list[DoclingChunkItem],
    *,
    title: str,
    max_embedding_tokens: int,
    tokenizer_name: str,
    include_metadata_prefix: bool,
) -> list[ChunkDraft]:
    drafts: list[ChunkDraft] = []
    for item in items:
        drafts.extend(
            _build_chunk_drafts_with_token_cap(
                start_index=len(drafts),
                title=title,
                body=item.text,
                section_path=item.section_path,
                page_number=item.page_number,
                chunk_type=item.chunk_type,
                max_embedding_tokens=max_embedding_tokens,
                tokenizer_name=tokenizer_name,
                include_metadata_prefix=include_metadata_prefix,
                doc_item_refs=item.doc_item_refs,
                extra_meta={"chunker": "docling_hybrid"},
            )
        )
    return drafts


def chunk_parsed_document(
    parsed: ParsedDocument,
    *,
    title: str,
    chunk_size: int = 600,
    chunk_overlap: int = 80,
    unit: str = "chars",
    max_embedding_tokens: int = 512,
    tokenizer_name: str = "cl100k_base",
    include_metadata_prefix: bool = True,
) -> list[ChunkDraft]:
    """按标题、段落、表格与接口契约边界将解析产物切分为受 Token 上限保护的切片。"""
    blocks = parsed.blocks or ([ParsedBlock(text=parsed.plain_text, block_type="text")] if parsed.plain_text.strip() else [])
    drafts: list[ChunkDraft] = []
    pending_text: list[str] = []
    pending_section = ""
    pending_page: int | None = None

    def append_drafts(body: str, *, section_path: str, page_number: int | None, chunk_type: str, extra_meta: dict[str, Any] | None = None) -> None:
        drafts.extend(
            _build_chunk_drafts_with_token_cap(
                start_index=len(drafts),
                title=title,
                body=body,
                section_path=section_path,
                page_number=page_number,
                chunk_type=chunk_type,
                max_embedding_tokens=max_embedding_tokens,
                tokenizer_name=tokenizer_name,
                include_metadata_prefix=include_metadata_prefix,
                extra_meta=extra_meta,
            )
        )

    def flush_pending() -> None:
        if not pending_text:
            return
        merged = "\n\n".join(pending_text)
        for piece in _split_long_paragraph(merged, chunk_size, chunk_overlap, unit=unit, tokenizer_name=tokenizer_name):
            append_drafts(piece, section_path=pending_section, page_number=pending_page, chunk_type="text")
        pending_text.clear()

    struct_limit = max(chunk_size, 900 if unit == "chars" else max_embedding_tokens)
    for blk in blocks:
        cleaned = clean_text(blk.text)
        if not cleaned:
            continue
        if blk.block_type in {"table", "code", "endpoint"}:
            flush_pending()
            pieces = (
                _split_large_table(cleaned, struct_limit, unit=unit, tokenizer_name=tokenizer_name)
                if blk.block_type == "table"
                else _split_long_paragraph(cleaned, struct_limit, chunk_overlap, unit=unit, tokenizer_name=tokenizer_name)
            )
            for piece in pieces:
                append_drafts(piece, section_path=blk.section_path, page_number=blk.page_number, chunk_type=blk.block_type, extra_meta=blk.metadata)
            continue

        if pending_text and (blk.section_path != pending_section or blk.page_number != pending_page):
            flush_pending()
        candidate = "\n\n".join(pending_text + [cleaned]) if pending_text else cleaned
        if pending_text and _measure(candidate, unit=unit, tokenizer_name=tokenizer_name) > chunk_size:
            flush_pending()
        pending_section, pending_page = blk.section_path, blk.page_number
        pending_text.append(cleaned)

    flush_pending()
    return drafts


def run_chunking_pipeline(
    *,
    parsed: ParsedDocument,
    title: str,
    raw_bytes: bytes | None = None,
    filename: str = "",
    strategy: str = "docling_hybrid",
    unit: str = "chars",
    max_size: int = 600,
    overlap: int = 80,
    max_embedding_tokens: int = 512,
    tokenizer_name: str = "cl100k_base",
    include_metadata_prefix: bool = True,
) -> ChunkingOutcome:
    """统一分块策略执行入口：支持 Docling HybridChunker 优先与结构感知安全回退。"""
    fallback_reason = str(parsed.metadata.get("docling_fallback_reason") or "")
    parser_used = str(parsed.metadata.get("parser") or parsed.source_type)

    if strategy == "docling_hybrid" and raw_bytes is not None and parsed.source_type in DOCLING_SUPPORTED_TYPES:
        target_tokens = min(max_size if unit == "tokens" else max_embedding_tokens, max_embedding_tokens)
        docling_res = try_docling_hybrid_chunk(
            raw_bytes=raw_bytes,
            filename=filename or f"document.{parsed.source_type}",
            source_type=parsed.source_type,
            max_tokens=target_tokens,
            tokenizer_name=tokenizer_name,
        )
        if docling_res.used:
            drafts = _convert_docling_items(
                docling_res.chunks,
                title=title,
                max_embedding_tokens=max_embedding_tokens,
                tokenizer_name=tokenizer_name,
                include_metadata_prefix=include_metadata_prefix,
            )
            return ChunkingOutcome(drafts=drafts, parser_used=docling_res.parser_used, chunker_used=docling_res.chunker_used)
        fallback_reason = docling_res.fallback_reason

    drafts = chunk_parsed_document(
        parsed,
        title=title,
        chunk_size=max_size,
        chunk_overlap=overlap,
        unit=unit,
        max_embedding_tokens=max_embedding_tokens,
        tokenizer_name=tokenizer_name,
        include_metadata_prefix=include_metadata_prefix,
    )
    chunker_label = "structure_aware_contract" if parsed.source_type in {"openapi", "xlsx", "csv"} else "structure_aware_fallback"
    return ChunkingOutcome(
        drafts=drafts,
        parser_used=parser_used,
        chunker_used=chunker_label,
        fallback_reason=fallback_reason,
    )
