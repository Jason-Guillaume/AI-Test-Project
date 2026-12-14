"""确定性原文证据清单构建与无模型/故障场景原文抽取兜底器。

职责边界：
- 从阅读投影块（`KnowledgeSection.blocks_json` / `normalized_text`）构造严格的 `unicode_codepoint_v1` 证据清单；
- 当未配置对话模型或模型调用失败时，仅从真实原文中确定性抽取原句与真实偏移锚点；
- 显式标记 `is_extractive_fallback=True`，确保前端绝不会将抽取兜底误标为 AI 生成摘要。
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

from app.modules.knowledge.summaries.schemas import CitedFactItem, CoverageInfo, SummaryPayload

_SENTENCE_SPLIT_RE = re.compile(r"[^。！？!?\n;；]+[。！？!?;；]?")
_RULE_HINT_RE = re.compile(r"(必须|应当|需要|保证|默认|支持|遵循|验证|校验|返回|允许)")
_CONSTRAINT_HINT_RE = re.compile(r"(不得|禁止|严禁|不可|不能|上限|下限|不超过|至少|最多|超时|限制|除外|仅限|必填)")
DEFAULT_SECTION_CHAR_BUDGET = 24_000


def compute_excerpt_hash(text: str) -> str:
    """计算原文摘录的确定性 SHA-256 哈希。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normalize_block_items(section: Any) -> list[dict[str, Any]]:
    raw_blocks = getattr(section, "blocks_json", None) or []
    if isinstance(raw_blocks, list) and raw_blocks:
        normalized: list[dict[str, Any]] = []
        for idx, blk in enumerate(raw_blocks):
            if not isinstance(blk, dict):
                continue
            text = str(blk.get("text") or blk.get("content") or "")
            if not text.strip():
                continue
            start_off = int(blk.get("start_offset") or 0)
            end_off = int(blk.get("end_offset") or (start_off + len(text)))
            normalized.append(
                {
                    "block_id": str(blk.get("block_id") or f"b-{idx}"),
                    "text": text,
                    "start_offset": max(0, start_off),
                    "end_offset": max(start_off, end_off),
                    "page_number": blk.get("page_number"),
                    "excerpt_hash": str(blk.get("excerpt_hash") or compute_excerpt_hash(text)),
                    "chunk_ids": [int(c) for c in (blk.get("chunk_ids") or []) if isinstance(c, int)],
                }
            )
        if normalized:
            return normalized

    full_text = str(getattr(section, "normalized_text", "") or "")
    if not full_text.strip():
        return []
    blocks: list[dict[str, Any]] = []
    cursor = 0
    for idx, para in enumerate(full_text.split("\n")):
        start_off = cursor
        end_off = start_off + len(para)
        cursor = end_off + 1
        if not para.strip():
            continue
        blocks.append(
            {
                "block_id": f"b-{idx}",
                "text": para,
                "start_offset": start_off,
                "end_offset": end_off,
                "page_number": getattr(section, "page_start", None),
                "excerpt_hash": compute_excerpt_hash(para),
                "chunk_ids": [],
            }
        )
    return blocks


def build_evidence_manifest_from_section(
    section: Any,
    doc: Any,
    *,
    id_prefix: str = "e",
    max_chars: int = DEFAULT_SECTION_CHAR_BUDGET,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], bool]:
    """从单个章节构建有界证据清单，返回 `(entries, allowed_map, truncated)`。"""
    doc_id = int(getattr(doc, "id"))
    doc_ver = int(getattr(section, "document_version", getattr(doc, "current_version", 1)) or 1)
    content_hash = str(getattr(section, "source_content_hash", "") or getattr(doc, "content_hash", "") or "")
    proj_rev = str(getattr(section, "projection_revision", "") or "")
    section_id = getattr(section, "id", None)

    blocks = _normalize_block_items(section)
    entries: list[dict[str, Any]] = []
    allowed_map: dict[str, dict[str, Any]] = {}
    used_chars = 0
    truncated = False

    for idx, blk in enumerate(blocks, start=1):
        text = blk["text"]
        if used_chars > 0 and used_chars + len(text) > max_chars:
            truncated = True
            break
        used_chars += len(text)
        eid = f"{id_prefix}{idx}"
        entry = {
            "evidence_id": eid,
            "document_id": doc_id,
            "document_version": doc_ver,
            "content_hash": content_hash,
            "projection_revision": proj_rev,
            "section_id": int(section_id) if section_id is not None else None,
            "block_id": blk["block_id"],
            "start_offset": blk["start_offset"],
            "end_offset": blk["end_offset"],
            "coord_system": "unicode_codepoint_v1",
            "page_number": blk["page_number"],
            "excerpt_hash": blk["excerpt_hash"],
            "chunk_ids": blk["chunk_ids"],
            "excerpt": text,
        }
        entries.append(entry)
        allowed_map[eid] = entry

    return entries, allowed_map, truncated


def _extract_verbatim_sentences(
    evidence_entries: list[dict[str, Any]],
    *,
    max_sentences: int,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """从证据块中确定性提取真实原句，并计算精确的 Unicode 码点偏移与摘录哈希。"""
    extracted: list[dict[str, Any]] = []
    anchors: dict[str, dict[str, Any]] = {}
    seen_texts: set[str] = set()

    for entry in evidence_entries:
        block_text = str(entry.get("excerpt") or "")
        base_start = int(entry.get("start_offset") or 0)
        for match in _SENTENCE_SPLIT_RE.finditer(block_text):
            raw_seg = match.group(0)
            trimmed = raw_seg.strip()
            if len(trimmed) < 6 or trimmed in seen_texts:
                continue
            seen_texts.add(trimmed)
            lead_spaces = len(raw_seg) - len(raw_seg.lstrip())
            rel_start = match.start() + lead_spaces
            rel_end = rel_start + len(trimmed)
            sent_eid = f"{entry['evidence_id']}-s{len(extracted) + 1}"
            anchor = {
                "evidence_id": sent_eid,
                "document_id": entry["document_id"],
                "document_version": entry["document_version"],
                "content_hash": entry["content_hash"],
                "projection_revision": entry["projection_revision"],
                "section_id": entry.get("section_id"),
                "block_id": entry["block_id"],
                "start_offset": base_start + rel_start,
                "end_offset": base_start + rel_end,
                "coord_system": "unicode_codepoint_v1",
                "page_number": entry.get("page_number"),
                "excerpt_hash": compute_excerpt_hash(trimmed),
                "chunk_ids": list(entry.get("chunk_ids") or []),
                "excerpt": trimmed[:300],
            }
            anchors[sent_eid] = anchor
            extracted.append({"text": trimmed[:500], "evidence_id": sent_eid})
            if len(extracted) >= max_sentences:
                return extracted, anchors
    return extracted, anchors


def build_extractive_fallback(
    evidence_entries: list[dict[str, Any]],
    *,
    title: str = "",
    max_facts: int = 8,
    coverage_processed: int = 1,
    coverage_total: int = 1,
    failed_units: list[str] | None = None,
    fallback_reason: str = "未配置可用对话模型或模型调用失败，已启用确定性原文抽取兜底（非 AI 生成）",
) -> SummaryPayload:
    """构建确定性原文抽取兜底摘要（严格保留真实原文锚点并标记 is_extractive_fallback=True）。"""
    sentences, anchors = _extract_verbatim_sentences(evidence_entries, max_sentences=max_facts)
    source_facts: list[CitedFactItem] = []
    source_rules: list[CitedFactItem] = []
    source_constraints: list[CitedFactItem] = []

    for item in sentences:
        text = item["text"]
        cited = CitedFactItem(text=text, evidence_ids=[item["evidence_id"]])
        if _CONSTRAINT_HINT_RE.search(text):
            source_constraints.append(cited)
        elif _RULE_HINT_RE.search(text):
            source_rules.append(cited)
        else:
            source_facts.append(cited)

    if sentences:
        abstract_parts = [s["text"] for s in sentences[:2]]
        prefix = f"【原文抽取】{title}：" if title else "【原文抽取】"
        abstract = (prefix + " ".join(abstract_parts))[:480]
    else:
        abstract = f"【原文抽取】{title or '当前范围'} 暂无可抽取的规范化正文句子。"

    failed_list = list(failed_units or [])
    return SummaryPayload(
        schema_version=1,
        abstract=abstract,
        source_facts=source_facts,
        source_rules=source_rules,
        source_constraints=source_constraints,
        terms=[],
        stated_flows=[],
        test_suggestions=[],
        unknowns=[],
        limitations=[fallback_reason],
        coverage=CoverageInfo(
            processed=max(0, int(coverage_processed)),
            total=max(0, int(coverage_total)),
            is_partial=bool(failed_list) or (0 < coverage_processed < coverage_total),
            failed_units=failed_list,
        ),
        is_extractive_fallback=True,
        evidence_anchors=anchors,
    )


def merge_child_payloads_deterministically(
    scope_title: str,
    child_payloads: list[SummaryPayload],
    *,
    coverage_processed: int,
    coverage_total: int,
    failed_units: list[str],
    is_extractive_fallback: bool,
    extra_limitation: str = "",
) -> SummaryPayload:
    """在无对话模型或综合步失败时，确定性归并子级摘要并严格保留原始证据锚点。"""
    facts: list[CitedFactItem] = []
    rules: list[CitedFactItem] = []
    constraints: list[CitedFactItem] = []
    anchors: dict[str, dict[str, Any]] = {}
    abstracts: list[str] = []

    for child in child_payloads:
        if child.abstract:
            abstracts.append(child.abstract)
        anchors.update(child.evidence_anchors)
        facts.extend(child.source_facts[:3])
        rules.extend(child.source_rules[:3])
        constraints.extend(child.source_constraints[:3])

    limitations: list[str] = []
    if failed_units:
        limitations.append(f"共 {len(failed_units)} 个分片生成失败，已跳过并在覆盖度中披露。")
    if extra_limitation:
        limitations.append(extra_limitation)

    abstract = f"{scope_title}：" + " ".join(abstracts[:3])
    return SummaryPayload(
        schema_version=1,
        abstract=abstract[:2800],
        source_facts=facts[:16],
        source_rules=rules[:16],
        source_constraints=constraints[:16],
        terms=[],
        stated_flows=[],
        test_suggestions=[],
        unknowns=[],
        limitations=limitations,
        coverage=CoverageInfo(
            processed=coverage_processed,
            total=coverage_total,
            is_partial=bool(failed_units) or (0 < coverage_processed < coverage_total),
            failed_units=list(failed_units),
        ),
        is_extractive_fallback=is_extractive_fallback,
        evidence_anchors=anchors,
    )


def render_summary_text(payload: SummaryPayload) -> str:
    """将结构化摘要渲染为可读中文纯文本（仅作阅读展示，严禁写入 RAG 向量切片）。"""
    lines: list[str] = [payload.abstract]
    if payload.source_facts:
        lines.append("【核心事实】" + "；".join(item.text for item in payload.source_facts[:6]))
    if payload.source_rules:
        lines.append("【业务规则】" + "；".join(item.text for item in payload.source_rules[:6]))
    if payload.source_constraints:
        lines.append("【限制约束】" + "；".join(item.text for item in payload.source_constraints[:6]))
    if payload.limitations:
        lines.append("【覆盖与局限】" + "；".join(payload.limitations[:3]))
    return "\n".join(lines)
