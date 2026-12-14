"""层次化证据摘要编排引擎与版本失效器。

支持四级摘要编排（section / document / topic / base）与精准版本失效：
- `document` 对全部活跃章节做确定性分区（严禁静默 top-k 丢弃），任意分片失败时标为 `partial` 并披露覆盖度；
- `mark_document_summaries_stale` 仅在内容更新/重解析时调用，纯向量重建严禁触发；
- `mark_aggregate_summaries_stale` 在文档增删或恢复时调用。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.modules.knowledge.reader_models import KnowledgeSummary
from app.modules.knowledge.summaries.extractor import (
    build_evidence_manifest_from_section,
    build_extractive_fallback,
    merge_child_payloads_deterministically,
    render_summary_text,
)
from app.modules.knowledge.summaries.model_binding import (
    SummaryLLMAdapter,
    SummaryLLMError,
    SummaryModelBinding,
    call_summary_llm,
)
from app.modules.knowledge.summaries.schemas import SummaryPayload
from app.modules.knowledge.summaries.templates import build_section_prompts, build_synthesis_prompts
from app.modules.knowledge.summaries.validator import SummaryValidationError, validate_summary_output


@dataclass(slots=True)
class SummaryRunResult:
    """单次摘要编排运行结果（纯内存结果，不持有数据库会话）。"""

    status: str  # ready / partial / failed / cancelled
    payload: SummaryPayload | None = None
    summary_text: str = ""
    coverage_processed: int = 0
    coverage_total: int = 0
    failure_category: str = ""
    failure_message: str = ""
    usage: dict[str, Any] = field(default_factory=dict)


def _merge_usage(acc: dict[str, Any], delta: dict[str, Any]) -> dict[str, Any]:
    return {
        "prompt_tokens": int(acc.get("prompt_tokens", 0)) + int(delta.get("prompt_tokens", 0)),
        "completion_tokens": int(acc.get("completion_tokens", 0)) + int(delta.get("completion_tokens", 0)),
        "total_tokens": int(acc.get("total_tokens", 0)) + int(delta.get("total_tokens", 0)),
        "calls": int(acc.get("calls", 0)) + (1 if delta else 0),
        "model_id": delta.get("model_id") or acc.get("model_id", ""),
        "provider": delta.get("provider") or acc.get("provider", ""),
    }


def _fallback_section_result(entries: list[dict[str, Any]], title: str, reason: str, calls: int) -> SummaryRunResult:
    payload = build_extractive_fallback(entries, title=title, coverage_processed=1, coverage_total=1, fallback_reason=reason)
    return SummaryRunResult(
        status="ready",
        payload=payload,
        summary_text=render_summary_text(payload),
        coverage_processed=1,
        coverage_total=1,
        usage={"mode": "extractive_fallback", "calls": calls},
    )


def summarize_section(
    section: Any,
    doc: Any,
    binding: SummaryModelBinding,
    *,
    llm_adapter: SummaryLLMAdapter | None = None,
    allow_extractive_fallback: bool = True,
    id_prefix: str = "e",
) -> SummaryRunResult:
    """生成单个章节的结构化证据摘要，模型不可用或调用失败时按策略切换确定性抽取兜底。"""
    entries, allowed_map, truncated = build_evidence_manifest_from_section(section, doc, id_prefix=id_prefix)
    sec_title = str(getattr(section, "title", "") or "未命名章节")
    if not entries:
        return SummaryRunResult(
            status="failed",
            coverage_total=1,
            failure_category="empty_source",
            failure_message=f"章节 [{sec_title}] 不包含可摘要的正文块",
        )
    if not binding.available:
        reason = binding.unavailable_reason or "未配置可用对话模型（chat）"
        if allow_extractive_fallback:
            return _fallback_section_result(entries, sec_title, reason, calls=0)
        return SummaryRunResult(status="failed", coverage_total=1, failure_category="model_unavailable", failure_message=reason)

    sys_prompt, usr_prompt = build_section_prompts(
        category=getattr(doc, "category", "general"),
        document_title=str(getattr(doc, "title", "")),
        section_title=sec_title,
        heading_path=str(getattr(section, "heading_path", "")),
        evidence_entries=entries,
    )
    try:
        raw_text, usage = call_summary_llm(binding, system_prompt=sys_prompt, user_prompt=usr_prompt, adapter=llm_adapter)
        payload = validate_summary_output(raw_text, allowed_map, coverage_processed=1, coverage_total=1)
    except (SummaryLLMError, SummaryValidationError) as exc:
        if isinstance(exc, SummaryLLMError) and allow_extractive_fallback:
            return _fallback_section_result(entries, sec_title, f"模型调用失败（{exc.failure_category}），已回退原文抽取兜底", calls=1)
        return SummaryRunResult(
            status="failed",
            coverage_total=1,
            failure_category=getattr(exc, "failure_category", "summary_error"),
            failure_message=exc.message,
        )

    if truncated:
        payload = payload.model_copy(
            update={"limitations": [*payload.limitations, "单章节内容超出单窗口预算，已按有界块窗口截断处理。"]}
        )
    return SummaryRunResult(
        status="ready",
        payload=payload,
        summary_text=render_summary_text(payload),
        coverage_processed=1,
        coverage_total=1,
        usage=usage,
    )


def _build_child_briefs(child_payloads: list[SummaryPayload]) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    allowed_anchors: dict[str, dict[str, Any]] = {}
    briefs: list[dict[str, Any]] = []
    for idx, child in enumerate(child_payloads, start=1):
        allowed_anchors.update(child.evidence_anchors)
        briefs.append(
            {
                "unit": idx,
                "abstract": child.abstract,
                "source_facts": [f.model_dump() for f in child.source_facts],
                "source_rules": [r.model_dump() for r in child.source_rules],
                "source_constraints": [c.model_dump() for c in child.source_constraints],
            }
        )
    return allowed_anchors, briefs


def _fallback_merge(
    scope_title: str,
    child_payloads: list[SummaryPayload],
    *,
    status: str,
    processed: int,
    total: int,
    failed_units: list[str],
    limitation: str,
    usage_acc: dict[str, Any],
) -> SummaryRunResult:
    merged = merge_child_payloads_deterministically(
        scope_title, child_payloads, coverage_processed=processed, coverage_total=total,
        failed_units=failed_units, is_extractive_fallback=True, extra_limitation=limitation,
    )
    return SummaryRunResult(
        status=status, payload=merged, summary_text=render_summary_text(merged),
        coverage_processed=processed, coverage_total=total, usage=usage_acc,
    )


def _synthesize_children(
    *,
    scope_type: str,
    scope_title: str,
    category: str | None,
    child_payloads: list[SummaryPayload],
    binding: SummaryModelBinding,
    coverage_processed: int,
    coverage_total: int,
    failed_units: list[str],
    llm_adapter: SummaryLLMAdapter | None,
    allow_extractive_fallback: bool,
    usage_acc: dict[str, Any],
) -> SummaryRunResult:
    allowed_anchors, child_briefs = _build_child_briefs(child_payloads)
    final_status = "partial" if failed_units else "ready"
    if not binding.available or all(p.is_extractive_fallback for p in child_payloads):
        return _fallback_merge(
            scope_title,
            child_payloads,
            status=final_status,
            processed=coverage_processed,
            total=coverage_total,
            failed_units=failed_units,
            limitation="当前未启用对话模型综合，已采用确定性分片原文归并兜底。",
            usage_acc=usage_acc,
        )

    sys_prompt, usr_prompt = build_synthesis_prompts(
        scope_type=scope_type,
        scope_title=scope_title,
        category=category,
        child_summaries=child_briefs,
        allowed_evidence_map=allowed_anchors,
    )
    try:
        raw_text, syn_usage = call_summary_llm(binding, system_prompt=sys_prompt, user_prompt=usr_prompt, adapter=llm_adapter)
        usage_acc = _merge_usage(usage_acc, syn_usage)
        payload = validate_summary_output(
            raw_text,
            allowed_anchors,
            coverage_processed=coverage_processed,
            coverage_total=coverage_total,
            failed_units=failed_units,
        )
    except (SummaryLLMError, SummaryValidationError) as exc:
        if allow_extractive_fallback:
            return _fallback_merge(
                scope_title,
                child_payloads,
                status="partial",
                processed=coverage_processed,
                total=coverage_total,
                failed_units=failed_units,
                limitation=f"综合阶段回退确定性归并：{exc.message}",
                usage_acc=usage_acc,
            )
        return SummaryRunResult(
            status="failed",
            coverage_processed=coverage_processed,
            coverage_total=coverage_total,
            failure_category=getattr(exc, "failure_category", "synthesis_error"),
            failure_message=exc.message,
            usage=usage_acc,
        )

    if failed_units:
        extra = f"部分分片处理失败（已完成 {coverage_processed}/{coverage_total}），请结合失败分片核对。"
        payload = payload.model_copy(update={"limitations": [*payload.limitations, extra]})
    return SummaryRunResult(
        status=final_status,
        payload=payload,
        summary_text=render_summary_text(payload),
        coverage_processed=coverage_processed,
        coverage_total=coverage_total,
        usage=usage_acc,
    )


def summarize_document(
    doc: Any,
    sections: list[Any],
    binding: SummaryModelBinding,
    *,
    llm_adapter: SummaryLLMAdapter | None = None,
    allow_extractive_fallback: bool = True,
    cancel_check: Callable[[], bool] | None = None,
    progress_cb: Callable[[int, int], None] | None = None,
) -> SummaryRunResult:
    """对文档全部活跃章节执行确定性分区摘要并综合为文档级摘要（严禁静默丢弃章节）。"""
    ordered = sorted(sections, key=lambda s: (int(getattr(s, "ordinal", 0)), int(getattr(s, "id", 0))))
    total = len(ordered)
    if total == 0:
        return SummaryRunResult(
            status="failed",
            failure_category="empty_source",
            failure_message="文档缺少活跃的阅读章节投影，请先完成文档解析与投影构建",
        )

    child_payloads: list[SummaryPayload] = []
    failed_units: list[str] = []
    usage_acc: dict[str, Any] = {}
    for idx, sec in enumerate(ordered, start=1):
        if cancel_check is not None and cancel_check():
            return SummaryRunResult(
                status="cancelled",
                coverage_processed=len(child_payloads),
                coverage_total=total,
                failure_category="cancelled",
                failure_message="任务在分片处理期间被取消",
                usage=usage_acc,
            )
        sec_res = summarize_section(
            sec,
            doc,
            binding,
            llm_adapter=llm_adapter,
            allow_extractive_fallback=allow_extractive_fallback,
            id_prefix=f"s{idx}-e",
        )
        if sec_res.usage:
            usage_acc = _merge_usage(usage_acc, sec_res.usage)
        if sec_res.status == "ready" and sec_res.payload is not None:
            child_payloads.append(sec_res.payload)
        else:
            failed_units.append(f"section:{getattr(sec, 'section_key', getattr(sec, 'id', idx))}")
        if progress_cb is not None:
            progress_cb(idx, total)

    if not child_payloads:
        return SummaryRunResult(
            status="failed", coverage_total=total, failure_category="all_partitions_failed",
            failure_message="文档全部章节摘要均生成失败", usage=usage_acc,
        )
    if total == 1 and not failed_units:
        only = child_payloads[0]
        return SummaryRunResult(
            status="ready", payload=only, summary_text=render_summary_text(only),
            coverage_processed=1, coverage_total=1, usage=usage_acc,
        )
    return _synthesize_children(
        scope_type="document", scope_title=str(getattr(doc, "title", "")),
        category=getattr(doc, "category", "general"), child_payloads=child_payloads,
        binding=binding, coverage_processed=len(child_payloads), coverage_total=total,
        failed_units=failed_units, llm_adapter=llm_adapter,
        allow_extractive_fallback=allow_extractive_fallback, usage_acc=usage_acc,
    )


def summarize_aggregate(
    *,
    scope_type: str,
    scope_title: str,
    doc_payloads: list[SummaryPayload],
    total_documents: int,
    failed_units: list[str],
    binding: SummaryModelBinding,
    category: str | None = "general",
    llm_adapter: SummaryLLMAdapter | None = None,
    allow_extractive_fallback: bool = True,
) -> SummaryRunResult:
    """从授权且未软删的文档级摘要综合生成主题级（topic）或知识库级（base）摘要。"""
    if not doc_payloads:
        return SummaryRunResult(
            status="failed",
            coverage_total=total_documents,
            failure_category="empty_source",
            failure_message=f"{scope_type} 范围内暂无可用文档摘要，无法执行跨文档综合",
        )
    return _synthesize_children(
        scope_type=scope_type,
        scope_title=scope_title,
        category=category,
        child_payloads=doc_payloads,
        binding=binding,
        coverage_processed=len(doc_payloads),
        coverage_total=max(total_documents, len(doc_payloads)),
        failed_units=failed_units,
        llm_adapter=llm_adapter,
        allow_extractive_fallback=allow_extractive_fallback,
        usage_acc={},
    )


def mark_document_summaries_stale(db: Session, project_id: int, document_id: int, reason: str) -> int:
    """将指定文档（含章节与文档级）当前有效摘要标为 stale（纯向量重建严禁调用）。"""
    stmt = (
        update(KnowledgeSummary)
        .where(
            KnowledgeSummary.project_id == project_id,
            KnowledgeSummary.document_id == document_id,
            KnowledgeSummary.is_current.is_(True),
            KnowledgeSummary.generation_status.in_(("ready", "partial")),
        )
        .values(generation_status="stale", stale_reason=reason[:200])
    )
    return int(db.execute(stmt).rowcount or 0)


def mark_aggregate_summaries_stale(
    db: Session,
    project_id: int,
    knowledge_base_id: int | None,
    reason: str,
) -> int:
    """将项目/知识库下受影响的聚合摘要（topic/base）当前修订标为 stale（文档增删/恢复时调用）。"""
    stmt = update(KnowledgeSummary).where(
        KnowledgeSummary.project_id == project_id,
        KnowledgeSummary.scope_type.in_(("topic", "base")),
        KnowledgeSummary.is_current.is_(True),
        KnowledgeSummary.generation_status.in_(("ready", "partial")),
    )
    if knowledge_base_id is not None:
        stmt = stmt.where(
            (KnowledgeSummary.knowledge_base_id == knowledge_base_id)
            | (KnowledgeSummary.knowledge_base_id.is_(None))
        )
    return int(db.execute(stmt.values(generation_status="stale", stale_reason=reason[:200])).rowcount or 0)
