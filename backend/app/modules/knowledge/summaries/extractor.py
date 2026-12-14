"""确定性原文证据清单构建、规范化证据标识与原文抽取兜底器。

职责边界：
- 基于块相对 Unicode 码点坐标（`unicode_codepoint_v1`）生成确定性规范证据编号 `ev2:<sha256[:32]>`；
- 提供碰撞即失败（fail-closed）的证据锚点归并器与全字段原子重映射器，严禁 `dict.update()` 静默覆盖；
- 当未配置对话模型或模型调用失败时，仅从真实原文中确定性抽取原句与真实块相对偏移锚点；
- 显式标记 `is_extractive_fallback=True` 与 `verification_status='unverified'`。
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any

from app.core.errors import AppError
from app.modules.knowledge.summaries.schemas import (
    CitedFactItem,
    ConflictItem,
    CoverageInfo,
    StatedFlowItem,
    SummaryPayload,
    TermItem,
    TestSuggestionItem,
)

_SENTENCE_SPLIT_RE = re.compile(r"[^。！？!?\n;；]+[。！？!?;；]?")
_RULE_HINT_RE = re.compile(r"(必须|应当|需要|保证|默认|支持|遵循|验证|校验|返回|允许)")
_CONSTRAINT_HINT_RE = re.compile(r"(不得|禁止|严禁|不可|不能|上限|下限|不超过|至少|最多|超时|限制|除外|仅限|必填)")
DEFAULT_SECTION_CHAR_BUDGET = 24_000
CANONICAL_COORD_SYSTEM = "unicode_codepoint_v1"
_REMAP_LIST_FIELDS = (
    "abstract_clauses", "source_facts", "source_rules", "source_constraints",
    "terms", "stated_flows", "test_suggestions",
)


class EvidenceCollisionError(AppError):
    """证据编号碰撞异常：同一证据编号指向不同原文锚点时必须 fail-closed 拒绝覆盖。"""

    def __init__(
        self, evidence_id: str, *, existing_anchor: dict[str, Any] | None = None, incoming_anchor: dict[str, Any] | None = None
    ) -> None:
        super().__init__(409, "EVIDENCE_ID_COLLISION", f"检测到证据编号碰撞（{evidence_id} 指向不同原文锚点），已拒绝静默覆盖")
        self.evidence_id = evidence_id
        self.existing_anchor = existing_anchor or {}
        self.incoming_anchor = incoming_anchor or {}


def compute_excerpt_hash(text: str) -> str:
    """计算原文摘录的确定性 UTF-8 SHA-256 哈希。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _anchor_identity_tuple(anchor: dict[str, Any]) -> tuple[Any, ...]:
    """提取用于规范化证据标识与碰撞比对的 11 元权威锚点身份元组。"""
    raw_pid, raw_sid = anchor.get("project_id"), anchor.get("section_id")
    return (
        int(raw_pid) if raw_pid is not None else None,
        int(anchor.get("document_id") or 0),
        int(anchor.get("document_version") or 1),
        str(anchor.get("content_hash") or ""),
        str(anchor.get("projection_revision") or ""),
        int(raw_sid) if raw_sid is not None else None,
        str(anchor.get("block_id") or ""),
        CANONICAL_COORD_SYSTEM,
        int(anchor.get("start_offset") or 0),
        int(anchor.get("end_offset") or 0),
        str(anchor.get("excerpt_hash") or ""),
    )


def compute_canonical_evidence_id(anchor: dict[str, Any]) -> str:
    """基于 11 元权威锚点身份计算全局唯一证据编号 `ev2:<sha256[:32]>`（长度 36 <= 64）。"""
    canonical_json = json.dumps(list(_anchor_identity_tuple(anchor)), ensure_ascii=False, separators=(",", ":"))
    return f"ev2:{hashlib.sha256(canonical_json.encode('utf-8')).hexdigest()[:32]}"


def merge_evidence_anchors_safely(
    target_map: dict[str, dict[str, Any]],
    incoming_map: dict[str, dict[str, Any]],
) -> dict[str, str]:
    """碰撞安全地归并证据锚点映射，返回 `old_id -> canonical_id` 重映射表（碰撞即抛出异常）。"""
    id_map: dict[str, str] = {}
    for old_id, raw_anchor in incoming_map.items():
        anchor_copy = copy.deepcopy(raw_anchor)
        anchor_copy["coord_system"] = CANONICAL_COORD_SYSTEM
        canonical_id = compute_canonical_evidence_id(anchor_copy)
        target_id = old_id if isinstance(old_id, str) and old_id.startswith("ev2:") else canonical_id
        incoming_id = _anchor_identity_tuple(anchor_copy)

        if target_id in target_map:
            if _anchor_identity_tuple(target_map[target_id]) != incoming_id:
                raise EvidenceCollisionError(target_id, existing_anchor=target_map[target_id], incoming_anchor=anchor_copy)
            id_map[old_id] = target_id
            continue
        if canonical_id != target_id and canonical_id in target_map:
            if _anchor_identity_tuple(target_map[canonical_id]) != incoming_id:
                raise EvidenceCollisionError(
                    canonical_id, existing_anchor=target_map[canonical_id], incoming_anchor=anchor_copy
                )

        anchor_copy["evidence_id"] = target_id
        target_map[target_id] = anchor_copy
        id_map[old_id] = target_id
    return id_map


def _remap_id_list(ids: list[Any], id_map: dict[str, str]) -> list[str]:
    return list(dict.fromkeys(id_map.get(str(eid), str(eid)) for eid in ids))


def remap_payload_evidence_ids(payload_dict: dict[str, Any], id_map: dict[str, str]) -> dict[str, Any]:
    """原子重映射摘要载荷中全部字段（含 abstract_clauses 与 conflicts）的证据编号。"""
    result = copy.deepcopy(payload_dict)
    for field_name in _REMAP_LIST_FIELDS:
        items = result.get(field_name)
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and isinstance(item.get("evidence_ids"), list):
                    item["evidence_ids"] = _remap_id_list(item["evidence_ids"], id_map)

    conflicts = result.get("conflicts")
    if isinstance(conflicts, list):
        for conflict in conflicts:
            if isinstance(conflict, dict):
                if isinstance(conflict.get("evidence_ids_a"), list):
                    conflict["evidence_ids_a"] = _remap_id_list(conflict["evidence_ids_a"], id_map)
                if isinstance(conflict.get("evidence_ids_b"), list):
                    conflict["evidence_ids_b"] = _remap_id_list(conflict["evidence_ids_b"], id_map)

    raw_anchors = result.get("evidence_anchors")
    if isinstance(raw_anchors, dict):
        remapped_anchors: dict[str, dict[str, Any]] = {}
        for old_id, anchor in raw_anchors.items():
            new_id = id_map.get(old_id, old_id)
            copied = copy.deepcopy(anchor)
            if isinstance(copied, dict):
                copied["evidence_id"] = new_id
            remapped_anchors[new_id] = copied
        result["evidence_anchors"] = remapped_anchors
    return result


def _normalize_block_items(section: Any) -> list[dict[str, Any]]:
    """提取章节原文块并严格归一化为块相对 Unicode 码点偏移（0..len(block_text)）。"""
    raw_blocks = getattr(section, "blocks_json", None) or []
    if isinstance(raw_blocks, list) and raw_blocks:
        normalized: list[dict[str, Any]] = []
        for idx, blk in enumerate(raw_blocks):
            if not isinstance(blk, dict):
                continue
            text = str(blk.get("text") or blk.get("content") or "")
            if not text.strip():
                continue
            normalized.append({
                "block_id": str(blk.get("block_id") or f"b-{idx}"),
                "text": text,
                "start_offset": 0,
                "end_offset": len(text),
                "page_number": blk.get("page_number"),
                "excerpt_hash": compute_excerpt_hash(text),
                "chunk_ids": [int(c) for c in (blk.get("chunk_ids") or []) if isinstance(c, int)],
            })
        if normalized:
            return normalized

    full_text = str(getattr(section, "normalized_text", "") or "")
    if not full_text.strip():
        return []
    return [
        {
            "block_id": f"b-{idx}",
            "text": para,
            "start_offset": 0,
            "end_offset": len(para),
            "page_number": getattr(section, "page_start", None),
            "excerpt_hash": compute_excerpt_hash(para),
            "chunk_ids": [],
        }
        for idx, para in enumerate(full_text.split("\n"))
        if para.strip()
    ]


def build_evidence_manifest_from_section(
    section: Any,
    doc: Any,
    *,
    id_prefix: str = "e",
    max_chars: int = DEFAULT_SECTION_CHAR_BUDGET,
    use_canonical_ids: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], bool]:
    """从单个章节构建有界证据清单，返回 `(entries, allowed_map, truncated)`。"""
    project_id = getattr(doc, "project_id", getattr(section, "project_id", None))
    doc_id = int(getattr(doc, "id"))
    doc_ver = int(getattr(section, "document_version", getattr(doc, "current_version", 1)) or 1)
    content_hash = str(getattr(section, "source_content_hash", "") or getattr(doc, "content_hash", "") or "")
    proj_rev = str(getattr(section, "projection_revision", "") or "")
    section_id = getattr(section, "id", None)

    entries: list[dict[str, Any]] = []
    allowed_map: dict[str, dict[str, Any]] = {}
    used_chars, truncated = 0, False

    for idx, blk in enumerate(_normalize_block_items(section), start=1):
        text = blk["text"]
        if used_chars > 0 and used_chars + len(text) > max_chars:
            truncated = True
            break
        used_chars += len(text)
        entry: dict[str, Any] = {
            "project_id": int(project_id) if project_id is not None else None,
            "document_id": doc_id, "document_version": doc_ver, "content_hash": content_hash,
            "projection_revision": proj_rev, "section_id": int(section_id) if section_id is not None else None,
            "block_id": blk["block_id"], "start_offset": 0, "end_offset": len(text),
            "coord_system": CANONICAL_COORD_SYSTEM, "page_number": blk["page_number"],
            "excerpt_hash": compute_excerpt_hash(text), "chunk_ids": blk["chunk_ids"],
            "excerpt": text, "display_preview": text[:300],
        }
        eid = compute_canonical_evidence_id(entry) if use_canonical_ids else f"{id_prefix}{idx}"
        entry["evidence_id"] = eid
        entries.append(entry)
        allowed_map[eid] = entry
    return entries, allowed_map, truncated


def _extract_verbatim_sentences(
    evidence_entries: list[dict[str, Any]],
    *,
    max_sentences: int,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """从证据块中确定性提取真实原句，计算块相对 Unicode 码点偏移与规范 `ev2:` 锚点。"""
    extracted: list[dict[str, Any]] = []
    anchors: dict[str, dict[str, Any]] = {}
    seen_texts: set[str] = set()

    for entry in evidence_entries:
        block_text = str(entry.get("excerpt") or "")
        for match in _SENTENCE_SPLIT_RE.finditer(block_text):
            raw_seg = match.group(0)
            trimmed = raw_seg.strip()
            if len(trimmed) < 6 or trimmed in seen_texts:
                continue
            seen_texts.add(trimmed)
            rel_start = match.start() + (len(raw_seg) - len(raw_seg.lstrip()))
            rel_end = rel_start + len(trimmed)
            exact_slice = block_text[rel_start:rel_end]
            anchor: dict[str, Any] = {
                "project_id": entry.get("project_id"), "document_id": entry["document_id"],
                "document_version": entry["document_version"], "content_hash": entry["content_hash"],
                "projection_revision": entry["projection_revision"], "section_id": entry.get("section_id"),
                "block_id": entry["block_id"], "start_offset": rel_start, "end_offset": rel_end,
                "coord_system": CANONICAL_COORD_SYSTEM, "page_number": entry.get("page_number"),
                "excerpt_hash": compute_excerpt_hash(exact_slice), "chunk_ids": list(entry.get("chunk_ids") or []),
                "excerpt": exact_slice, "display_preview": exact_slice[:300],
            }
            sent_eid = compute_canonical_evidence_id(anchor)
            anchor["evidence_id"] = sent_eid
            anchors[sent_eid] = anchor
            extracted.append({"text": exact_slice[:500], "evidence_id": sent_eid})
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
    """构建确定性原文抽取兜底摘要（保留真实块相对锚点并显式标记 unverified）。"""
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
        prefix = f"【原文抽取】{title}：" if title else "【原文抽取】"
        abstract = (prefix + " ".join(s["text"] for s in sentences[:2]))[:480]
    else:
        abstract = f"【原文抽取】{title or '当前范围'} 暂无可抽取的规范化正文句子。"

    failed_list = list(failed_units or [])
    return SummaryPayload(
        schema_version=1,
        abstract=abstract,
        abstract_clauses=[CitedFactItem(text=s["text"], evidence_ids=[s["evidence_id"]]) for s in sentences[:2]],
        source_facts=source_facts,
        source_rules=source_rules,
        source_constraints=source_constraints,
        limitations=[fallback_reason],
        coverage=CoverageInfo(
            processed=max(0, int(coverage_processed)),
            total=max(0, int(coverage_total)),
            is_partial=bool(failed_list) or (0 < coverage_processed < coverage_total),
            failed_units=failed_list,
        ),
        is_extractive_fallback=True,
        verification_status="unverified",
        grounding_checks={"method": "extractive_fallback", "claims_semantic_entailment": False},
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
    """确定性归并子级摘要：强制升级为规范 `ev2:` 编号并执行碰撞安全合并。"""
    abstract_clauses: list[CitedFactItem] = []
    facts: list[CitedFactItem] = []
    rules: list[CitedFactItem] = []
    constraints: list[CitedFactItem] = []
    terms: list[TermItem] = []
    flows: list[StatedFlowItem] = []
    suggestions: list[TestSuggestionItem] = []
    conflicts: list[ConflictItem] = []
    anchors: dict[str, dict[str, Any]] = {}
    abstracts: list[str] = []

    for child in child_payloads:
        id_map = merge_evidence_anchors_safely(anchors, child.evidence_anchors)
        remapped = SummaryPayload.model_validate(remap_payload_evidence_ids(child.model_dump(), id_map))
        if remapped.abstract:
            abstracts.append(remapped.abstract)
        abstract_clauses.extend(remapped.abstract_clauses[:2])
        facts.extend(remapped.source_facts[:3])
        rules.extend(remapped.source_rules[:3])
        constraints.extend(remapped.source_constraints[:3])
        terms.extend(remapped.terms[:3])
        flows.extend(remapped.stated_flows[:3])
        suggestions.extend(remapped.test_suggestions[:3])
        conflicts.extend(remapped.conflicts[:4])

    limitations: list[str] = []
    if failed_units:
        limitations.append(f"共 {len(failed_units)} 个分片生成失败，已跳过并在覆盖度中披露。")
    if extra_limitation:
        limitations.append(extra_limitation)

    return SummaryPayload(
        schema_version=1,
        abstract=(f"{scope_title}：" + " ".join(abstracts[:3]))[:2800],
        abstract_clauses=abstract_clauses[:8],
        source_facts=facts[:16],
        source_rules=rules[:16],
        source_constraints=constraints[:16],
        terms=terms[:16],
        stated_flows=flows[:12],
        test_suggestions=suggestions[:12],
        conflicts=conflicts[:12],
        limitations=limitations,
        coverage=CoverageInfo(
            processed=coverage_processed,
            total=coverage_total,
            is_partial=bool(failed_units) or (0 < coverage_processed < coverage_total),
            failed_units=list(failed_units),
        ),
        is_extractive_fallback=is_extractive_fallback,
        verification_status="unverified" if is_extractive_fallback else "structurally_valid",
        grounding_checks={"method": "deterministic_merge", "claims_semantic_entailment": False},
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
