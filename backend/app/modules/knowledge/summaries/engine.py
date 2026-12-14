"""统一层次化证据摘要编排引擎与版本失效器（IC01/IC05）。

- 单一编排入口：`summarize_section` / `summarize_document` / `summarize_aggregate` 统一承担全量分区、检查点复用、预算强约束、取消感知与分层归并；
- 预算耗尽立即短路退出分片/章节循环，以诚实 `partial`/`failed` + `budget_exhausted` 保留已完成证据；
- 保留 `partial` 章节与文档的有效证据，严格向上传播覆盖度、验证态与累计用量。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.modules.knowledge.reader_models import KnowledgeSummary
from app.modules.knowledge.summaries import extractor as _ext
from app.modules.knowledge.summaries import model_binding as _mb
from app.modules.knowledge.summaries import partitioner as _part
from app.modules.knowledge.summaries.budget import SummaryBudgetExceededError, SummaryBudgetLedger
from app.modules.knowledge.summaries.schemas import SummaryPayload
from app.modules.knowledge.summaries.synthesis import (
    ABORT_PERSISTENCE_CATEGORIES,
    BUDGET_CATEGORIES,
    SummaryRunResult,
    merge_usage,
    resolve_fallback_mode,
    synthesize_children,
)
from app.modules.knowledge.summaries.templates import build_section_prompts
from app.modules.knowledge.summaries.validator import SummaryValidationError, validate_summary_output

__all__ = [
    "SummaryRunResult",
    "mark_aggregate_summaries_stale",
    "mark_document_summaries_stale",
    "merge_usage",
    "summarize_aggregate",
    "summarize_document",
    "summarize_section",
]


def _execute_single_partition(
    part: _part.SourcePartition, sec_title: str, doc: Any, section: Any, binding: _mb.SummaryModelBinding,
    llm_adapter: _mb.SummaryLLMAdapter | None, allow_fallback: bool, ledger: SummaryBudgetLedger | None,
    require_budget_ledger: bool, cancel_check: Callable[[], bool] | None,
) -> tuple[SummaryPayload | None, dict[str, Any], str, str]:
    """执行单个原文分区的模型摘要或受控抽取兜底。"""
    if not binding.available:
        reason = binding.unavailable_reason or "未配置可用对话模型（chat）"
        if allow_fallback:
            return _ext.build_extractive_fallback(part.entries, title=sec_title, fallback_reason=reason), {"mode": "extractive_fallback", "calls": 0}, "", ""
        return None, {}, "model_unavailable", reason
    sys_p, usr_p = build_section_prompts(
        category=getattr(doc, "category", "general"), document_title=str(getattr(doc, "title", "")),
        section_title=sec_title, heading_path=str(getattr(section, "heading_path", "")), evidence_entries=part.entries,
    )
    try:
        raw_text, usage = _mb.call_summary_llm(
            binding, system_prompt=sys_p, user_prompt=usr_p, adapter=llm_adapter,
            budget_ledger=ledger, require_budget_ledger=require_budget_ledger, cancel_check=cancel_check,
        )
        return validate_summary_output(raw_text, part.allowed_map, coverage_processed=1, coverage_total=1), usage, "", ""
    except SummaryBudgetExceededError as exc:
        if exc.limit_kind == "cancelled":
            return None, {}, "cancelled", exc.message
        if exc.limit_kind in ABORT_PERSISTENCE_CATEGORIES:
            return None, {}, exc.limit_kind, exc.message
        return None, {}, "budget_exhausted", exc.message
    except (_mb.SummaryLLMError, SummaryValidationError) as exc:
        if getattr(exc, "failure_category", "") == "cancelled":
            return None, {}, "cancelled", exc.message
        if isinstance(exc, _mb.SummaryLLMError) and allow_fallback:
            fb = _ext.build_extractive_fallback(part.entries, title=sec_title, fallback_reason=f"模型调用失败（{exc.failure_category}），已回退原文抽取兜底")
            return fb, {"mode": "extractive_fallback", "calls": 1}, "", ""
        return None, {}, getattr(exc, "failure_category", "summary_error"), exc.message


def _run_section_partitions(
    partitions: list[_part.SourcePartition], sec_title: str, doc: Any, section: Any, binding: _mb.SummaryModelBinding,
    llm_adapter: _mb.SummaryLLMAdapter | None, allow_fallback: bool, checkpoint_map: dict[str, dict[str, Any]] | None,
    on_partition_done: Callable[[str, dict[str, Any]], None] | None, ledger: SummaryBudgetLedger | None,
    cancel_check: Callable[[], bool] | None, heartbeat_cb: Callable[[], None] | None, require_budget_ledger: bool,
) -> tuple[list[SummaryPayload], list[str], int, int, dict[str, Any], bool, bool, str, str]:
    """按序执行全部章节分区（命中检查点复用，遇取消或预算耗尽立即短路退出）。"""
    part_payloads: list[SummaryPayload] = []
    failed_units: list[str] = []
    chars_proc, pending_cnt, usage_acc, last_cat, last_msg = 0, 0, {}, "", ""
    budget_hit = False
    for idx, part in enumerate(partitions):
        if cancel_check is not None and cancel_check():
            return part_payloads, failed_units, chars_proc, len(partitions) - idx, usage_acc, True, False, "cancelled", "任务在章节分片处理期间被取消"
        if checkpoint_map and part.partition_id in checkpoint_map:
            part_payloads.append(SummaryPayload.model_validate(checkpoint_map[part.partition_id]))
            chars_proc += part.char_count
            continue
        payload, part_usage, fail_cat, fail_msg = _execute_single_partition(
            part, sec_title, doc, section, binding, llm_adapter, allow_fallback, ledger, require_budget_ledger, cancel_check,
        )
        usage_acc = merge_usage(usage_acc, part_usage)
        if fail_cat == "cancelled":
            return part_payloads, failed_units, chars_proc, len(partitions) - idx, usage_acc, True, False, "cancelled", fail_msg
        if fail_cat in ABORT_PERSISTENCE_CATEGORIES:
            return part_payloads, failed_units, chars_proc, len(partitions) - idx, usage_acc, False, False, fail_cat, fail_msg
        if fail_cat in BUDGET_CATEGORIES:
            budget_hit, pending_cnt, last_cat, last_msg = True, len(partitions) - idx, "budget_exhausted", fail_msg
            break
        if payload is not None:
            part_payloads.append(payload)
            chars_proc += part.char_count
            if on_partition_done is not None:
                on_partition_done(part.partition_id, payload.model_dump(mode="json"))
        else:
            failed_units.append(part.partition_id)
            last_cat, last_msg = fail_cat, fail_msg
        if heartbeat_cb is not None:
            heartbeat_cb()
    return part_payloads, failed_units, chars_proc, pending_cnt, usage_acc, False, budget_hit, last_cat, last_msg


def summarize_section(
    section: Any, doc: Any, binding: _mb.SummaryModelBinding, *,
    llm_adapter: _mb.SummaryLLMAdapter | None = None, allow_extractive_fallback: bool = True, id_prefix: str = "e",
    max_input_tokens: int = _part.DEFAULT_MAX_INPUT_TOKENS, prompt_overhead_tokens: int = _part.DEFAULT_PROMPT_OVERHEAD_TOKENS,
    output_reserve_tokens: int = _part.DEFAULT_OUTPUT_RESERVE_TOKENS, fan_in: int = _part.DEFAULT_REDUCE_FAN_IN,
    checkpoint_map: dict[str, dict[str, Any]] | None = None,
    on_partition_done: Callable[[str, dict[str, Any]], None] | None = None,
    budget_ledger: SummaryBudgetLedger | None = None, cancel_check: Callable[[], bool] | None = None,
    heartbeat_cb: Callable[[], None] | None = None, require_budget_ledger: bool = False,
) -> SummaryRunResult:
    """100% 遍历章节全部确定性有界分区生成摘要，支持断点续跑、预算账本短路与分层归并。"""
    sec_title = str(getattr(section, "title", "") or "未命名章节")
    partitions = _part.build_section_partitions(
        _part.extract_section_blocks(section), document_id=int(getattr(doc, "id")),
        document_version=int(getattr(section, "document_version", getattr(doc, "current_version", 1)) or 1),
        content_hash=str(getattr(section, "source_content_hash", "") or getattr(doc, "content_hash", "") or ""),
        projection_revision=str(getattr(section, "projection_revision", "") or ""),
        section_id=getattr(section, "id", None), project_id=getattr(doc, "project_id", getattr(section, "project_id", None)),
        max_input_tokens=max_input_tokens, prompt_overhead_tokens=prompt_overhead_tokens,
        output_reserve_tokens=output_reserve_tokens, id_prefix=id_prefix,
    )
    if not partitions:
        return SummaryRunResult(status="failed", coverage_total=1, failure_category="empty_source", failure_message=f"章节 [{sec_title}] 无正文块")
    total_units, chars_total = len(partitions), sum(p.char_count for p in partitions)
    if not binding.available and not allow_extractive_fallback:
        return SummaryRunResult(status="failed", coverage_processed=0, coverage_total=total_units, failure_category="model_unavailable", failure_message=binding.unavailable_reason or "未配置可用对话模型（chat），且已禁用原文抽取兜底")
    part_payloads, failed_units, chars_proc, pending_cnt, usage_acc, cancelled, budget_hit, last_cat, last_msg = _run_section_partitions(
        partitions, sec_title, doc, section, binding, llm_adapter, allow_extractive_fallback,
        checkpoint_map, on_partition_done, budget_ledger, cancel_check, heartbeat_cb, require_budget_ledger,
    )
    if cancelled:
        return SummaryRunResult(status="cancelled", coverage_processed=len(part_payloads), coverage_total=total_units, failure_category="cancelled", failure_message=last_msg, usage=usage_acc)
    if last_cat in ABORT_PERSISTENCE_CATEGORIES:
        return SummaryRunResult(status="failed", coverage_processed=len(part_payloads), coverage_total=total_units, failure_category=last_cat, failure_message=last_msg, usage=usage_acc)
    if not part_payloads:
        return SummaryRunResult(status="failed", coverage_processed=0, coverage_total=total_units, failure_category=last_cat or "all_partitions_failed", failure_message=last_msg or f"章节 [{sec_title}] 全部分区摘要均生成失败", usage=usage_acc)
    fb_mode = resolve_fallback_mode(part_payloads)
    if len(part_payloads) == 1:
        only = part_payloads[0]
        extra = [
            *([f"章节存在 {len(failed_units)} 个分区失败，当前仅为部分覆盖。"] if failed_units else []),
            *([f"预算耗尽（budget_exhausted）：{last_msg}，尚有 {pending_cnt} 个分区未处理。"] if budget_hit else []),
        ]
        limits = list(dict.fromkeys([*only.limitations, *extra]))
        cov = _part.build_coverage_info(
            processed_units=1, total_units=total_units, failed_units=failed_units, pending_units=pending_cnt,
            source_chars_total=chars_total, source_chars_processed=chars_proc, fallback_mode=fb_mode,
            limitations=limits, force_partial=budget_hit,
        )
        final_p = only.model_copy(update={"coverage": cov, "limitations": limits})
        return SummaryRunResult(
            status="partial" if cov.is_partial else "ready", payload=final_p, summary_text=_ext.render_summary_text(final_p),
            coverage_processed=1, coverage_total=total_units,
            failure_category="budget_exhausted" if budget_hit else "", failure_message=last_msg if budget_hit else "", usage=usage_acc,
        )
    if binding.available and fb_mode != "extractive":
        return synthesize_children(
            scope_type="section", scope_title=sec_title, category=getattr(doc, "category", "general"),
            child_payloads=part_payloads, binding=binding, coverage_processed=len(part_payloads),
            coverage_total=total_units, failed_units=failed_units, llm_adapter=llm_adapter,
            allow_extractive_fallback=allow_extractive_fallback, usage_acc=usage_acc, budget_ledger=budget_ledger,
            pending_units=pending_cnt, source_chars_total=chars_total, source_chars_processed=chars_proc,
            fan_in=fan_in, require_budget_ledger=require_budget_ledger, cancel_check=cancel_check,
            budget_exhausted=budget_hit, budget_msg=last_msg,
        )
    reduced = _part.reduce_partition_payloads(
        sec_title, part_payloads, fan_in=fan_in, coverage_processed=len(part_payloads), coverage_total=total_units,
        failed_units=failed_units, pending_units=pending_cnt, source_chars_total=chars_total,
        source_chars_processed=chars_proc, fallback_mode=fb_mode, force_partial=budget_hit,
    )
    return SummaryRunResult(
        status="partial" if reduced.coverage.is_partial else "ready", payload=reduced, summary_text=_ext.render_summary_text(reduced),
        coverage_processed=len(part_payloads), coverage_total=total_units,
        failure_category="budget_exhausted" if budget_hit else "", failure_message=last_msg if budget_hit else "", usage=usage_acc,
    )


def summarize_document(
    doc: Any, sections: list[Any], binding: _mb.SummaryModelBinding, *,
    llm_adapter: _mb.SummaryLLMAdapter | None = None, allow_extractive_fallback: bool = True,
    cancel_check: Callable[[], bool] | None = None, progress_cb: Callable[[int, int], None] | None = None,
    max_input_tokens: int = _part.DEFAULT_MAX_INPUT_TOKENS, checkpoint_map: dict[str, dict[str, Any]] | None = None,
    on_partition_done: Callable[[str, dict[str, Any]], None] | None = None,
    on_section_done: Callable[[str, dict[str, Any], dict[str, Any]], None] | None = None,
    budget_ledger: SummaryBudgetLedger | None = None, fan_in: int = _part.DEFAULT_REDUCE_FAN_IN,
    heartbeat_cb: Callable[[], None] | None = None, require_budget_ledger: bool = False,
) -> SummaryRunResult:
    """对文档全部活跃章节执行确定性全量分区摘要并综合为文档级摘要（保留 partial 章节证据并短路预算耗尽）。"""
    ordered = sorted(sections, key=lambda s: (int(getattr(s, "ordinal", 0)), int(getattr(s, "id", 0))))
    total = len(ordered)
    if total == 0:
        return SummaryRunResult(status="failed", failure_category="empty_source", failure_message="文档缺少活跃阅读章节投影")
    child_payloads: list[SummaryPayload] = []
    failed_units: list[str] = []
    usage_acc, total_chars, processed_chars, pending_secs = {}, 0, 0, 0
    any_child_partial, budget_hit, budget_msg = False, False, ""
    for idx, sec in enumerate(ordered, start=1):
        if cancel_check is not None and cancel_check():
            return SummaryRunResult(status="cancelled", coverage_processed=len(child_payloads), coverage_total=total, failure_category="cancelled", failure_message="任务在分片处理期间被取消", usage=usage_acc)
        sec_key = getattr(sec, "section_key", getattr(sec, "id", idx))
        sec_label = f"section:{sec_key}"
        sec_cp_key = f"doc:{getattr(doc, 'id', 0)}:sec:{getattr(sec, 'id', idx)}:{sec_key}"
        sec_chars = sum(len(str(b.get("text") or "")) for b in _part.extract_section_blocks(sec))
        if checkpoint_map and sec_cp_key in checkpoint_map:
            cached = SummaryPayload.model_validate(checkpoint_map[sec_cp_key])
            child_payloads.append(cached)
            total_chars += cached.coverage.source_chars_total or sec_chars
            processed_chars += cached.coverage.source_chars_processed or sec_chars
            any_child_partial = any_child_partial or bool(cached.coverage.is_partial)
            if progress_cb:
                progress_cb(idx, total)
            continue
        sec_res = summarize_section(
            sec, doc, binding, llm_adapter=llm_adapter, allow_extractive_fallback=allow_extractive_fallback,
            id_prefix=f"s{idx}-e", max_input_tokens=max_input_tokens, checkpoint_map=checkpoint_map,
            on_partition_done=on_partition_done, budget_ledger=budget_ledger, cancel_check=cancel_check,
            fan_in=fan_in, heartbeat_cb=heartbeat_cb, require_budget_ledger=require_budget_ledger,
        )
        usage_acc = merge_usage(usage_acc, sec_res.usage)
        if sec_res.status == "cancelled" or sec_res.failure_category in ABORT_PERSISTENCE_CATEGORIES:
            is_c = sec_res.status == "cancelled"
            return SummaryRunResult(status="cancelled" if is_c else "failed", coverage_processed=len(child_payloads), coverage_total=total, failure_category="cancelled" if is_c else sec_res.failure_category, failure_message="任务在章节分片处理期间被取消" if is_c else sec_res.failure_message, usage=usage_acc)
        if sec_res.status in ("ready", "partial") and sec_res.payload is not None:
            child_payloads.append(sec_res.payload)
            cov = sec_res.payload.coverage
            total_chars += cov.source_chars_total or sec_chars
            processed_chars += cov.source_chars_processed or sec_chars
            if sec_res.status == "partial" or cov.is_partial:
                any_child_partial = True
                failed_units.extend(f"{sec_label}/{u}" for u in cov.failed_units)
            elif on_section_done:
                on_section_done(sec_cp_key, sec_res.payload.model_dump(mode="json"), sec_res.usage)
            if sec_res.failure_category in BUDGET_CATEGORIES:
                budget_hit, budget_msg, pending_secs = True, sec_res.failure_message, total - idx
                break
        elif sec_res.failure_category in BUDGET_CATEGORIES:
            total_chars += sec_chars
            budget_hit, budget_msg, pending_secs = True, sec_res.failure_message, total - idx + 1
            break
        else:
            total_chars += sec_chars
            failed_units.append(sec_label)
        if progress_cb:
            progress_cb(idx, total)
    if not child_payloads:
        return SummaryRunResult(status="failed", coverage_processed=0, coverage_total=total, failure_category="budget_exhausted" if budget_hit else "all_partitions_failed", failure_message=budget_msg or "文档全部章节摘要均生成失败", usage=usage_acc)
    if total == 1 and not failed_units and not any_child_partial and not budget_hit:
        return SummaryRunResult(status="ready", payload=child_payloads[0], summary_text=_ext.render_summary_text(child_payloads[0]), coverage_processed=1, coverage_total=1, usage=usage_acc)
    return synthesize_children(
        scope_type="document", scope_title=str(getattr(doc, "title", "")), category=getattr(doc, "category", "general"),
        child_payloads=child_payloads, binding=binding, coverage_processed=len(child_payloads), coverage_total=total,
        failed_units=failed_units, llm_adapter=llm_adapter, allow_extractive_fallback=allow_extractive_fallback,
        usage_acc=usage_acc, budget_ledger=budget_ledger, pending_units=pending_secs, source_chars_total=total_chars,
        source_chars_processed=processed_chars, child_is_partial=any_child_partial or budget_hit, fan_in=fan_in,
        require_budget_ledger=require_budget_ledger, cancel_check=cancel_check, budget_exhausted=budget_hit, budget_msg=budget_msg,
    )


def summarize_aggregate(
    *, scope_type: str, scope_title: str, doc_payloads: list[SummaryPayload], total_documents: int,
    failed_units: list[str], binding: _mb.SummaryModelBinding, category: str | None = "general",
    llm_adapter: _mb.SummaryLLMAdapter | None = None, allow_extractive_fallback: bool = True,
    budget_ledger: SummaryBudgetLedger | None = None, skipped_units: int = 0, pending_units: int = 0,
    fan_in: int = _part.DEFAULT_REDUCE_FAN_IN, usage_acc: dict[str, Any] | None = None,
    cancel_check: Callable[[], bool] | None = None, require_budget_ledger: bool = False,
    budget_exhausted: bool = False, budget_msg: str = "",
) -> SummaryRunResult:
    """从授权且未软删的文档级摘要综合生成主题级（topic）或知识库级（base）摘要。"""
    acc = dict(usage_acc or {})
    if not doc_payloads:
        return SummaryRunResult(
            status="failed", coverage_processed=0, coverage_total=total_documents,
            failure_category="budget_exhausted" if budget_exhausted else "empty_source",
            failure_message=budget_msg or f"{scope_type} 范围内暂无可用文档摘要，无法执行跨文档综合", usage=acc,
        )
    eff_total = max(int(total_documents), len(doc_payloads))
    eff_pending = max(int(pending_units), eff_total - len(doc_payloads) - len(failed_units) - int(skipped_units))
    return synthesize_children(
        scope_type=scope_type, scope_title=scope_title, category=category, child_payloads=doc_payloads,
        binding=binding, coverage_processed=len(doc_payloads), coverage_total=eff_total, failed_units=failed_units,
        llm_adapter=llm_adapter, allow_extractive_fallback=allow_extractive_fallback, usage_acc=acc,
        budget_ledger=budget_ledger, skipped_units=skipped_units, pending_units=eff_pending,
        source_chars_total=sum(int(p.coverage.source_chars_total or 0) for p in doc_payloads),
        source_chars_processed=sum(int(p.coverage.source_chars_processed or 0) for p in doc_payloads),
        child_is_partial=any(bool(p.coverage.is_partial) for p in doc_payloads) or budget_exhausted, fan_in=fan_in,
        require_budget_ledger=require_budget_ledger, cancel_check=cancel_check,
        budget_exhausted=budget_exhausted, budget_msg=budget_msg,
    )


def mark_document_summaries_stale(db: Session, project_id: int, document_id: int, reason: str) -> int:
    """将指定文档（含章节与文档级）当前有效摘要标为 stale（纯向量重建严禁调用）。"""
    stmt = update(KnowledgeSummary).where(
        KnowledgeSummary.project_id == project_id, KnowledgeSummary.document_id == document_id,
        KnowledgeSummary.is_current.is_(True), KnowledgeSummary.generation_status.in_(("ready", "partial")),
    ).values(generation_status="stale", stale_reason=reason[:200])
    return int(db.execute(stmt).rowcount or 0)


def mark_aggregate_summaries_stale(db: Session, project_id: int, knowledge_base_id: int | None, reason: str) -> int:
    """将项目/知识库下受影响的聚合摘要（topic/base）当前修订标为 stale（文档增删/恢复时调用）。"""
    stmt = update(KnowledgeSummary).where(
        KnowledgeSummary.project_id == project_id, KnowledgeSummary.scope_type.in_(("topic", "base")),
        KnowledgeSummary.is_current.is_(True), KnowledgeSummary.generation_status.in_(("ready", "partial")),
    )
    if knowledge_base_id is not None:
        stmt = stmt.where((KnowledgeSummary.knowledge_base_id == knowledge_base_id) | (KnowledgeSummary.knowledge_base_id.is_(None)))
    return int(db.execute(stmt.values(generation_status="stale", stale_reason=reason[:200])).rowcount or 0)
