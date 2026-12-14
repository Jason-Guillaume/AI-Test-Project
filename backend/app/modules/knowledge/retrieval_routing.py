"""可选层级摘要路由提示与温和加权模块（默认关闭，绝不替代原文混合检索）。

核心约束：
1. 严禁将任何生成摘要写入 `knowledge_chunks` 或当作权威原始引用；
2. 仅基于当前项目内活跃、未软删、且满足信任策略的 `KnowledgeSummary` 计算确定性词法/元数据路由提示，零大模型调用；
3. 路由结果仅对已授权的原始混合检索候选施加温和 RRF 加权（默认 +0.05），绝不硬过滤掉无摘要的长尾文档。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSection, KnowledgeSummary
from app.modules.knowledge.schemas_search import SummaryRoutingHintOut
from app.modules.knowledge.text_processing import tokenize_chinese_and_code

SummaryTrustPolicy = Literal["approved_only", "verified_or_approved"]

DEFAULT_SUMMARY_BOOST = 0.05
MAX_ROUTING_HINTS = 8
MAX_CANDIDATE_IDS = 20

_TRUSTED_VERIFICATION_STATES = ("grounding_checked", "structurally_valid")
_MEANINGFUL_TOKEN_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")
_SCOPE_LABELS: dict[str, str] = {
    "section": "章节摘要",
    "document": "文档摘要",
    "topic": "主题摘要",
    "base": "知识库摘要",
}


@dataclass(frozen=True)
class SummaryRoutingResult:
    """单次查询的摘要路由计算结果（与原始检索命中严格隔离）。"""

    hint_document_ids: tuple[int, ...]
    hint_section_ids: tuple[int, ...]
    hints: tuple[SummaryRoutingHintOut, ...]
    eligible_summary_count: int
    fallback_used: bool
    routing_ms: float


def _extract_manifest_doc_ids(manifest: dict[str, Any] | None) -> list[int]:
    """从聚合摘要的 source_manifest_json 中提取所有成员文档 ID。"""
    if not isinstance(manifest, dict):
        return []
    found: list[int] = []
    seen: set[int] = set()
    for key in ("document_ids", "doc_ids", "documents", "members", "sources"):
        raw = manifest.get(key)
        if not isinstance(raw, list):
            continue
        for entry in raw:
            doc_id: int | None = None
            if isinstance(entry, int):
                doc_id = entry
            elif isinstance(entry, dict):
                val = entry.get("document_id") or entry.get("id")
                if isinstance(val, int):
                    doc_id = val
            if doc_id is not None and doc_id not in seen:
                seen.add(doc_id)
                found.append(doc_id)
    return found


def _collect_summary_searchable_text(summary: KnowledgeSummary) -> str:
    """提取摘要正文与结构化字段中的可检索词法文本（纯本地确定性处理）。"""
    parts: list[str] = []
    if summary.summary_text:
        parts.append(summary.summary_text)
    payload = summary.summary_json if isinstance(summary.summary_json, dict) else {}
    for key in ("title", "abstract", "overview"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val)
    for list_key in (
        "abstract_clauses",
        "source_facts",
        "source_rules",
        "source_constraints",
        "terms",
        "stated_flows",
        "keywords",
    ):
        items = payload.get(list_key)
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                for field in ("text", "statement", "term", "definition", "name", "rule", "description"):
                    fval = item.get(field)
                    if isinstance(fval, str) and fval.strip():
                        parts.append(fval)
    return " ".join(parts)


def _is_summary_source_visible(
    summary: KnowledgeSummary,
    *,
    active_kb_ids: set[int],
    active_docs: dict[int, tuple[int | None, int]],
    active_section_ids: set[int],
) -> tuple[bool, list[int]]:
    """校验摘要底层知识库、文档、版本与活跃章节是否全部可见，防止泄露已删或陈旧内容。"""
    if summary.knowledge_base_id is not None and summary.knowledge_base_id not in active_kb_ids:
        return False, []

    if summary.scope_type in ("document", "section"):
        if summary.document_id is None or summary.document_id not in active_docs:
            return False, []
        doc_kb_id, current_ver = active_docs[summary.document_id]
        if doc_kb_id is not None and doc_kb_id not in active_kb_ids:
            return False, []
        if summary.document_version is not None and summary.document_version != current_ver:
            return False, []
        if summary.scope_type == "section" and summary.section_id is not None:
            if summary.section_id not in active_section_ids:
                return False, []
        return True, [summary.document_id]

    member_doc_ids = _extract_manifest_doc_ids(summary.source_manifest_json)
    if summary.document_id is not None and summary.document_id not in member_doc_ids:
        member_doc_ids.append(summary.document_id)
    if member_doc_ids:
        for did in member_doc_ids:
            if did not in active_docs:
                return False, []
            doc_kb_id, _ = active_docs[did]
            if doc_kb_id is not None and doc_kb_id not in active_kb_ids:
                return False, []
    return True, member_doc_ids


def _meaningful_tokens(text: str) -> list[str]:
    """过滤纯符号词元（如独立下划线/连字符），仅保留含中英文或数字的有效检索词元。"""
    return [tok for tok in tokenize_chinese_and_code(text) if _MEANINGFUL_TOKEN_RE.search(tok)]


def _score_summary_against_query(
    summary: KnowledgeSummary,
    *,
    query_tokens: list[str],
    query_token_set: set[str],
    raw_query_lower: str,
) -> float:
    """使用确定性词法重叠与信任元数据进行打分（零大模型调用）。"""
    if not query_token_set:
        return 0.0
    searchable = _collect_summary_searchable_text(summary)
    if not searchable.strip():
        return 0.0
    doc_tokens = set(_meaningful_tokens(searchable))
    overlap = query_token_set & doc_tokens
    if not overlap:
        searchable_lower = searchable.lower()
        exact_hits = sum(1 for tok in query_token_set if len(tok) >= 2 and tok in searchable_lower)
        if exact_hits == 0:
            return 0.0
        lexical_score = exact_hits / len(query_token_set) * 0.6
    else:
        coverage = len(overlap) / len(query_token_set)
        ordered_bonus = 0.15 if raw_query_lower and raw_query_lower in searchable.lower() else 0.0
        # 保留较长专业词/错误码命中的区分度
        long_token_bonus = min(0.15, sum(0.05 for tok in overlap if len(tok) >= 4))
        lexical_score = min(1.0, coverage * 0.75 + ordered_bonus + long_token_bonus)

    trust_tiebreak = 0.0
    if summary.review_status == "approved":
        trust_tiebreak += 0.05
    elif summary.verification_status == "grounding_checked":
        trust_tiebreak += 0.02
    if summary.generation_status == "partial":
        trust_tiebreak -= 0.02

    return round(max(0.001, min(1.0, lexical_score + trust_tiebreak)), 6)


def _format_hint_label(summary: KnowledgeSummary) -> str:
    """构造带版本号、作用域、审核/校验状态及部分覆盖标记的中文提示标签。"""
    scope_label = _SCOPE_LABELS.get(summary.scope_type, summary.scope_type)
    status_label = "已审核" if summary.review_status == "approved" else f"已校验:{summary.verification_status}"
    partial_tag = "·部分覆盖" if summary.generation_status == "partial" else ""
    return f"摘要#{summary.id} r{summary.revision_number}（{scope_label}·{status_label}{partial_tag}）"


def _load_active_source_maps(
    db: Session,
    project_id: int,
    raw_summaries: list[KnowledgeSummary],
) -> tuple[set[int], dict[int, tuple[int | None, int]], set[int]]:
    """批量加载当前项目内活跃知识库、未软删文档及活跃章节集合，避免 N+1 查询。"""
    active_kb_ids = set(
        db.scalars(
            select(KnowledgeBase.id).where(
                KnowledgeBase.project_id == project_id,
                KnowledgeBase.deleted_at.is_(None),
            )
        ).all()
    )
    active_docs = {
        int(doc_id): (kb_id, int(cur_ver))
        for doc_id, kb_id, cur_ver in db.execute(
            select(
                KnowledgeDocument.id,
                KnowledgeDocument.knowledge_base_id,
                KnowledgeDocument.current_version,
            ).where(
                KnowledgeDocument.project_id == project_id,
                KnowledgeDocument.deleted_at.is_(None),
            )
        ).all()
    }
    needed_sec_ids = {s.section_id for s in raw_summaries if s.section_id is not None}
    active_section_ids = (
        set(
            db.scalars(
                select(KnowledgeSection.id).where(
                    KnowledgeSection.project_id == project_id,
                    KnowledgeSection.id.in_(needed_sec_ids),
                    KnowledgeSection.is_active.is_(True),
                    KnowledgeSection.retired_at.is_(None),
                )
            ).all()
        )
        if needed_sec_ids
        else set()
    )
    return active_kb_ids, active_docs, active_section_ids


def _assemble_routing_hints(
    top_scored: list[tuple[float, KnowledgeSummary, list[int]]],
) -> tuple[tuple[SummaryRoutingHintOut, ...], tuple[int, ...], tuple[int, ...]]:
    """组装有界摘要提示列表与去重后的候选文档/章节 ID 集合。"""
    hints: list[SummaryRoutingHintOut] = []
    doc_ids: list[int] = []
    sec_ids: list[int] = []
    seen_docs: set[int] = set()
    seen_secs: set[int] = set()

    for score, summary, member_doc_ids in top_scored:
        hints.append(
            SummaryRoutingHintOut(
                summary_id=summary.id,
                revision_number=summary.revision_number,
                scope_type=summary.scope_type,
                scope_key=summary.scope_key,
                document_id=summary.document_id,
                section_id=summary.section_id,
                review_status=summary.review_status,
                verification_status=summary.verification_status,
                is_partial=(summary.generation_status == "partial"),
                score=score,
                label=_format_hint_label(summary),
            )
        )
        for did in member_doc_ids:
            if did not in seen_docs and len(doc_ids) < MAX_CANDIDATE_IDS:
                seen_docs.add(did)
                doc_ids.append(did)
        if summary.section_id is not None and summary.section_id not in seen_secs and len(sec_ids) < MAX_CANDIDATE_IDS:
            seen_secs.add(summary.section_id)
            sec_ids.append(summary.section_id)
    return tuple(hints), tuple(doc_ids), tuple(sec_ids)


def compute_summary_routing_hints(
    db: Session,
    project_id: int,
    query: str,
    *,
    knowledge_base_ids: list[int] | None = None,
    trust_policy: SummaryTrustPolicy = "approved_only",
    max_hints: int = MAX_ROUTING_HINTS,
) -> SummaryRoutingResult:
    """基于当前项目内可见且可信的摘要计算确定性候选路由提示（绝不调用 LLM）。"""
    t0 = time.perf_counter()
    stmt = select(KnowledgeSummary).where(
        KnowledgeSummary.project_id == project_id,
        KnowledgeSummary.is_current.is_(True),
        KnowledgeSummary.generation_status.in_(("ready", "partial")),
        KnowledgeSummary.review_status != "rejected",
        KnowledgeSummary.verification_status != "ambiguous_legacy",
    )
    if knowledge_base_ids:
        stmt = stmt.where(KnowledgeSummary.knowledge_base_id.in_(knowledge_base_ids))
    if trust_policy == "approved_only":
        stmt = stmt.where(KnowledgeSummary.review_status == "approved")
    else:
        stmt = stmt.where(
            or_(
                KnowledgeSummary.review_status == "approved",
                KnowledgeSummary.verification_status.in_(_TRUSTED_VERIFICATION_STATES),
            )
        )

    raw_summaries = list(db.scalars(stmt).all())
    if not raw_summaries:
        return SummaryRoutingResult((), (), (), 0, True, round((time.perf_counter() - t0) * 1000, 2))

    active_kb_ids, active_docs, active_section_ids = _load_active_source_maps(db, project_id, raw_summaries)
    query_tokens = _meaningful_tokens(query)
    query_token_set = set(query_tokens)
    raw_query_lower = query.strip().lower()

    eligible_count = 0
    scored: list[tuple[float, KnowledgeSummary, list[int]]] = []
    for summary in raw_summaries:
        visible, member_doc_ids = _is_summary_source_visible(
            summary,
            active_kb_ids=active_kb_ids,
            active_docs=active_docs,
            active_section_ids=active_section_ids,
        )
        if not visible:
            continue
        eligible_count += 1
        score = _score_summary_against_query(
            summary,
            query_tokens=query_tokens,
            query_token_set=query_token_set,
            raw_query_lower=raw_query_lower,
        )
        if score > 0.0:
            scored.append((score, summary, member_doc_ids))

    scored.sort(key=lambda item: (item[0], item[1].revision_number, item[1].id), reverse=True)
    hints, doc_ids, sec_ids = _assemble_routing_hints(scored[: max(1, max_hints)])
    elapsed = round((time.perf_counter() - t0) * 1000, 2)
    return SummaryRoutingResult(
        hint_document_ids=doc_ids,
        hint_section_ids=sec_ids,
        hints=hints,
        eligible_summary_count=eligible_count,
        fallback_used=(len(hints) == 0),
        routing_ms=elapsed,
    )


def apply_summary_routing_boost(
    fused: list[dict[str, Any]],
    *,
    hint_document_ids: tuple[int, ...],
    boost_delta: float = DEFAULT_SUMMARY_BOOST,
) -> tuple[list[dict[str, Any]], int]:
    """对命中摘要路由候选文档的已授权原始切片施加温和分数加权，绝不裁剪任何原始候选。"""
    if not fused or not hint_document_ids or boost_delta <= 0.0:
        return fused, 0
    doc_id_set = set(hint_document_ids)
    boosted_count = 0
    for item in fused:
        if int(item["document_id"]) in doc_id_set:
            item["rrf_score"] = round(min(1.0, float(item["rrf_score"]) + boost_delta), 6)
            item["recall_score"] = round(min(1.0, float(item["recall_score"]) + boost_delta), 6)
            item["final_score"] = round(min(1.0, float(item["final_score"]) + boost_delta), 6)
            boosted_count += 1
    if boosted_count > 0:
        fused.sort(
            key=lambda x: (x["rrf_score"], x["recall_score"], x["vector_score"], x["keyword_score"]),
            reverse=True,
        )
    return fused, boosted_count
