"""章节全量确定性有界分区器与分层 Map/Reduce 归并器（K02）。

职责边界：
- 消除 24,000 字符前缀截断：按原文顺序 100% 遍历全部块，绝不静默丢弃尾部内容；
- 超大单块在段落/换行/句子/词边界安全切分，严格保留块相对 Unicode 码点偏移与精确 `excerpt_hash`（互不重叠）；
- 为每个分片分配确定性 `partition_id = "part:<sha256[:16]>"`；
- 提供有界扇入（默认 6）分层归并器 `reduce_partition_payloads`，全程通过 `merge_evidence_anchors_safely` 保障无碰撞。
"""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.modules.knowledge.summaries.budget import estimate_text_tokens
from app.modules.knowledge.summaries.extractor import (
    CANONICAL_COORD_SYSTEM,
    compute_canonical_evidence_id,
    compute_excerpt_hash,
    merge_child_payloads_deterministically,
    merge_evidence_anchors_safely,
    remap_payload_evidence_ids,
)
from app.modules.knowledge.summaries.schemas import CoverageInfo, SummaryPayload

DEFAULT_MAX_INPUT_TOKENS = 12_000
DEFAULT_PROMPT_OVERHEAD_TOKENS = 800
DEFAULT_OUTPUT_RESERVE_TOKENS = 1_200
DEFAULT_REDUCE_FAN_IN = 6
_ENTRY_FRAMING_TOKENS = 48
_MIN_SAFE_SOURCE_TOKENS = 256
_SENTENCE_BREAK_CHARS = frozenset("。！？!?；;")
_SOFT_BREAK_CHARS = frozenset(" \t，,")


@dataclass(slots=True)
class SourcePartition:
    """单个确定性有界原文分区（供章节级 Map 阶段与断点续跑使用）。"""

    partition_id: str
    ordinal: int
    section_id: int | None
    entries: list[dict[str, Any]]
    allowed_map: dict[str, dict[str, Any]]
    char_count: int
    estimated_tokens: int
    block_range: tuple[str, str]
    offset_range: tuple[int, int]
    legacy_aliases: dict[str, str] = field(default_factory=dict)


def extract_section_blocks(section: Any) -> list[dict[str, Any]]:
    """从章节 ORM 或内存快照中提取有序正文块列表（无 `blocks_json` 时按行切分回退）。"""
    raw_blocks = getattr(section, "blocks_json", None) or []
    if isinstance(raw_blocks, list) and raw_blocks:
        normalized = [
            {
                "block_id": str(blk.get("block_id") or f"b-{idx}"),
                "text": str(blk.get("text") or blk.get("content") or ""),
                "page_number": blk.get("page_number"),
                "chunk_ids": [int(c) for c in (blk.get("chunk_ids") or []) if isinstance(c, int)],
            }
            for idx, blk in enumerate(raw_blocks)
            if isinstance(blk, dict) and str(blk.get("text") or blk.get("content") or "").strip()
        ]
        if normalized:
            return normalized
    full_text = str(getattr(section, "normalized_text", "") or "")
    if not full_text.strip():
        return []
    return [
        {"block_id": f"b-{idx}", "text": para, "page_number": getattr(section, "page_start", None), "chunk_ids": []}
        for idx, para in enumerate(full_text.split("\n"))
        if para.strip()
    ]


def compute_partition_id(
    *,
    document_id: int,
    document_version: int,
    projection_revision: str,
    section_id: int | None,
    block_range: tuple[str, str],
    offset_range: tuple[int, int],
) -> str:
    """基于文档/投影/章节/块范围/偏移范围计算确定性分片标识 `part:<sha256[:16]>`。"""
    key_tuple = [
        int(document_id), int(document_version), str(projection_revision or ""),
        int(section_id) if section_id is not None else None,
        [str(block_range[0]), str(block_range[1])], [int(offset_range[0]), int(offset_range[1])],
    ]
    encoded = json.dumps(key_tuple, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return f"part:{hashlib.sha256(encoded).hexdigest()[:16]}"


def _find_safe_cut_point(text: str, start: int, max_len: int) -> int:
    """在 `[start, start + max_len]` 内优先按段落、换行、句子、词边界寻找安全切分点。"""
    total = len(text)
    limit = min(total, start + max_len)
    if limit >= total:
        return total
    min_cut = start + max(1, max_len // 2)
    window = text[start:limit]

    para_idx = window.rfind("\n\n")
    if para_idx != -1 and (start + para_idx + 2) >= min_cut and window[:para_idx].count("```") % 2 == 0:
        return start + para_idx + 2
    nl_idx = window.rfind("\n")
    if nl_idx != -1 and (start + nl_idx + 1) >= min_cut:
        return start + nl_idx + 1
    for pos in range(limit - 1, min_cut - 1, -1):
        ch = text[pos]
        if ch in _SENTENCE_BREAK_CHARS or (ch == "." and (pos + 1 >= total or text[pos + 1] in " \n\t")):
            return pos + 1
    for pos in range(limit - 1, min_cut - 1, -1):
        if text[pos] in _SOFT_BREAK_CHARS:
            return pos + 1
    return limit


def _split_oversized_block(block: dict[str, Any], *, max_span_chars: int) -> list[tuple[int, int, str]]:
    """将单个正文块切分为互不重叠、严格覆盖 `0..len(text)` 的块相对码点片段列表。"""
    text = str(block.get("text") or block.get("content") or "")
    if not text or not text.strip():
        return []
    safe_cap = max(64, int(max_span_chars))
    if len(text) <= safe_cap:
        return [(0, len(text), text)]
    spans: list[tuple[int, int, str]] = []
    cursor, total = 0, len(text)
    while cursor < total:
        cut = _find_safe_cut_point(text, cursor, safe_cap)
        if cut <= cursor:
            cut = min(total, cursor + safe_cap)
        spans.append((cursor, cut, text[cursor:cut]))
        cursor = cut
    return spans


def _build_evidence_entry(
    *,
    project_id: int | None,
    document_id: int,
    document_version: int,
    content_hash: str,
    projection_revision: str,
    section_id: int | None,
    block_id: str,
    start_offset: int,
    end_offset: int,
    excerpt: str,
    page_number: int | None,
    chunk_ids: list[int],
) -> dict[str, Any]:
    """构造带规范 `ev2:` 编号与精确块相对坐标的证据条目。"""
    entry: dict[str, Any] = {
        "project_id": int(project_id) if project_id is not None else None,
        "document_id": int(document_id), "document_version": int(document_version),
        "content_hash": str(content_hash or ""), "projection_revision": str(projection_revision or ""),
        "section_id": int(section_id) if section_id is not None else None,
        "block_id": str(block_id), "start_offset": int(start_offset), "end_offset": int(end_offset),
        "coord_system": CANONICAL_COORD_SYSTEM, "page_number": page_number,
        "excerpt_hash": compute_excerpt_hash(excerpt), "chunk_ids": list(chunk_ids),
        "excerpt": excerpt, "display_preview": excerpt[:300],
    }
    entry["evidence_id"] = compute_canonical_evidence_id(entry)
    return entry


def _finalize_partition(
    *,
    entries: list[dict[str, Any]],
    ordinal: int,
    document_id: int,
    document_version: int,
    projection_revision: str,
    section_id: int | None,
    estimated_tokens: int,
    legacy_aliases: dict[str, str],
) -> SourcePartition:
    first, last = entries[0], entries[-1]
    block_range = (str(first["block_id"]), str(last["block_id"]))
    offset_range = (int(first["start_offset"]), int(last["end_offset"]))
    part_id = compute_partition_id(
        document_id=document_id, document_version=document_version,
        projection_revision=projection_revision, section_id=section_id,
        block_range=block_range, offset_range=offset_range,
    )
    allowed_map: dict[str, dict[str, Any]] = {entry["evidence_id"]: entry for entry in entries}
    for alias_id, canonical_id in legacy_aliases.items():
        if alias_id not in allowed_map and canonical_id in allowed_map:
            alias_copy = dict(allowed_map[canonical_id])
            alias_copy["evidence_id"] = alias_id
            allowed_map[alias_id] = alias_copy
    return SourcePartition(
        partition_id=part_id, ordinal=ordinal, section_id=int(section_id) if section_id is not None else None,
        entries=entries, allowed_map=allowed_map, char_count=sum(len(str(e["excerpt"])) for e in entries),
        estimated_tokens=estimated_tokens, block_range=block_range, offset_range=offset_range,
        legacy_aliases=dict(legacy_aliases),
    )


def _expand_blocks_to_entries(
    section_blocks: list[dict[str, Any]],
    *,
    document_id: int,
    document_version: int,
    content_hash: str,
    projection_revision: str,
    section_id: int | None,
    project_id: int | None,
    max_span_chars: int,
    ratio: float,
    id_prefix: str,
) -> list[tuple[dict[str, Any], int, str]]:
    """展开全部章节块为有序、互不重叠的证据条目与估算 Token 元组列表。"""
    result: list[tuple[dict[str, Any], int, str]] = []
    seq = 0
    for blk_idx, raw_blk in enumerate(section_blocks):
        if not isinstance(raw_blk, dict):
            continue
        block_id = str(raw_blk.get("block_id") or f"b-{blk_idx}")
        page_num = raw_blk.get("page_number")
        chunk_ids = [int(c) for c in (raw_blk.get("chunk_ids") or []) if isinstance(c, int)]
        for start_off, end_off, slice_text in _split_oversized_block(raw_blk, max_span_chars=max_span_chars):
            seq += 1
            entry = _build_evidence_entry(
                project_id=project_id, document_id=document_id, document_version=document_version,
                content_hash=content_hash, projection_revision=projection_revision, section_id=section_id,
                block_id=block_id, start_offset=start_off, end_offset=end_off, excerpt=slice_text,
                page_number=page_num, chunk_ids=chunk_ids,
            )
            tokens = estimate_text_tokens(slice_text, chars_per_token=ratio) + _ENTRY_FRAMING_TOKENS
            result.append((entry, tokens, f"{id_prefix}{seq}" if id_prefix else ""))
    return result


def build_section_partitions(
    section_blocks: list[dict[str, Any]],
    *,
    document_id: int,
    document_version: int,
    content_hash: str,
    projection_revision: str,
    section_id: int | None,
    project_id: int | None,
    max_input_tokens: int = DEFAULT_MAX_INPUT_TOKENS,
    prompt_overhead_tokens: int = DEFAULT_PROMPT_OVERHEAD_TOKENS,
    output_reserve_tokens: int = DEFAULT_OUTPUT_RESERVE_TOKENS,
    chars_per_token: float = 2.0,
    id_prefix: str = "",
) -> list[SourcePartition]:
    """按原文顺序将全部章节块切分为互不重叠、严格满足 Token 上限的确定性分区列表。"""
    safe_source_tokens = max(
        _MIN_SAFE_SOURCE_TOKENS, int(max_input_tokens) - int(prompt_overhead_tokens) - int(output_reserve_tokens)
    )
    ratio = max(1.0, float(chars_per_token))
    max_span_chars = max(128, int(math.floor(max(64, safe_source_tokens - _ENTRY_FRAMING_TOKENS) * ratio)))
    all_entries = _expand_blocks_to_entries(
        section_blocks, document_id=document_id, document_version=document_version, content_hash=content_hash,
        projection_revision=projection_revision, section_id=section_id, project_id=project_id,
        max_span_chars=max_span_chars, ratio=ratio, id_prefix=id_prefix,
    )
    if not all_entries:
        return []

    partitions: list[SourcePartition] = []
    cur_entries: list[dict[str, Any]] = []
    cur_aliases: dict[str, str] = {}
    cur_tokens = 0
    for entry, entry_tokens, alias_id in all_entries:
        if cur_entries and (cur_tokens + entry_tokens > safe_source_tokens):
            partitions.append(_finalize_partition(
                entries=cur_entries, ordinal=len(partitions) + 1, document_id=document_id,
                document_version=document_version, projection_revision=projection_revision,
                section_id=section_id, estimated_tokens=cur_tokens, legacy_aliases=cur_aliases,
            ))
            cur_entries, cur_aliases, cur_tokens = [], {}, 0
        cur_entries.append(entry)
        if alias_id:
            cur_aliases[alias_id] = entry["evidence_id"]
        cur_tokens += entry_tokens
    if cur_entries:
        partitions.append(_finalize_partition(
            entries=cur_entries, ordinal=len(partitions) + 1, document_id=document_id,
            document_version=document_version, projection_revision=projection_revision,
            section_id=section_id, estimated_tokens=cur_tokens, legacy_aliases=cur_aliases,
        ))
    return partitions


def build_coverage_info(
    *,
    processed_units: int,
    total_units: int,
    failed_units: list[str] | None = None,
    skipped_units: int = 0,
    pending_units: int = 0,
    source_chars_total: int = 0,
    source_chars_processed: int = 0,
    fallback_mode: str = "none",
    limitations: list[str] | None = None,
    force_partial: bool = False,
) -> CoverageInfo:
    """构造完整的 V2 `CoverageInfo`（同步兼容 legacy `processed`/`total`/`failed_units` 字段）。"""
    failed_list = list(failed_units or [])
    proc, tot = max(0, int(processed_units)), max(0, int(total_units))
    skip, pend = max(0, int(skipped_units)), max(0, int(pending_units))
    chars_tot, chars_proc = max(0, int(source_chars_total)), max(0, int(source_chars_processed))
    is_partial = (
        bool(force_partial) or bool(failed_list) or skip > 0 or pend > 0
        or (0 < proc < tot) or (chars_tot > 0 and 0 < chars_proc < chars_tot)
    )
    return CoverageInfo(
        processed=proc, total=tot, is_partial=is_partial, failed_units=failed_list,
        total_units=tot, processed_units=proc, failed_units_count=len(failed_list),
        skipped_units=skip, pending_units=pend, source_chars_total=chars_tot,
        source_chars_processed=chars_proc, fallback_mode=fallback_mode, limitations=list(limitations or []),
    )


def merge_batch_anchors_collision_safe(
    batch: list[SummaryPayload],
) -> tuple[list[SummaryPayload], dict[str, dict[str, Any]], dict[str, str]]:
    """对一批子摘要执行碰撞安全锚点归并与引用重映射，返回 `(remapped_batch, canonical_anchors, unique_aliases)`。"""
    canonical_anchors: dict[str, dict[str, Any]] = {}
    remapped_batch: list[SummaryPayload] = []
    alias_targets: dict[str, set[str]] = {}
    for child in batch:
        id_map = merge_evidence_anchors_safely(canonical_anchors, child.evidence_anchors)
        for old_id, canonical_id in id_map.items():
            if old_id != canonical_id:
                alias_targets.setdefault(old_id, set()).add(canonical_id)
        remapped_batch.append(SummaryPayload.model_validate(remap_payload_evidence_ids(child.model_dump(), id_map)))
    unique_aliases = {
        old_id: next(iter(targets))
        for old_id, targets in alias_targets.items()
        if len(targets) == 1 and old_id not in canonical_anchors
    }
    return remapped_batch, canonical_anchors, unique_aliases


def reduce_partition_payloads(
    scope_title: str,
    payloads: list[SummaryPayload],
    *,
    fan_in: int = DEFAULT_REDUCE_FAN_IN,
    reduce_fn: Callable[[list[SummaryPayload], dict[str, dict[str, Any]], int, int], SummaryPayload] | None = None,
    coverage_processed: int | None = None,
    coverage_total: int | None = None,
    failed_units: list[str] | None = None,
    skipped_units: int = 0,
    pending_units: int = 0,
    source_chars_total: int = 0,
    source_chars_processed: int = 0,
    fallback_mode: str = "none",
    limitations: list[str] | None = None,
    force_partial: bool = False,
) -> SummaryPayload:
    """按有界扇入（默认 6）分层归并分片摘要，全程碰撞安全并保留完整覆盖度统计。"""
    if not payloads:
        raise ValueError("待归并的分片摘要列表不能为空")
    eff_fan_in, current_level, level = max(2, int(fan_in)), list(payloads), 1
    if len(current_level) == 1:
        final_payload = merge_batch_anchors_collision_safe(current_level)[0][0]
    else:
        while len(current_level) > 1:
            next_level: list[SummaryPayload] = []
            for batch_idx, start in enumerate(range(0, len(current_level), eff_fan_in), start=1):
                remapped_batch, batch_anchors, _ = merge_batch_anchors_collision_safe(
                    current_level[start : start + eff_fan_in]
                )
                if len(remapped_batch) == 1:
                    next_level.append(remapped_batch[0])
                elif reduce_fn is not None:
                    next_level.append(reduce_fn(remapped_batch, batch_anchors, level, batch_idx))
                else:
                    next_level.append(merge_child_payloads_deterministically(
                        scope_title, remapped_batch, coverage_processed=len(remapped_batch),
                        coverage_total=len(remapped_batch), failed_units=[],
                        is_extractive_fallback=all(p.is_extractive_fallback for p in remapped_batch),
                    ))
            current_level, level = next_level, level + 1
        final_payload = current_level[0]

    proc = len(payloads) if coverage_processed is None else coverage_processed
    tot = len(payloads) if coverage_total is None else coverage_total
    merged_limits = list(dict.fromkeys([*final_payload.limitations, *(limitations or [])]))
    cov = build_coverage_info(
        processed_units=proc, total_units=tot, failed_units=failed_units, skipped_units=skipped_units,
        pending_units=pending_units, source_chars_total=source_chars_total,
        source_chars_processed=source_chars_processed, fallback_mode=fallback_mode,
        limitations=merged_limits, force_partial=force_partial,
    )
    return final_payload.model_copy(update={"coverage": cov, "limitations": merged_limits})
