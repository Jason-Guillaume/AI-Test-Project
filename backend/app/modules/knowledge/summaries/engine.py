"""层次化证据摘要编排引擎与版本失效器（K02 加固）。

- `summarize_section` 100% 遍历全部确定性有界分区（无 24,000 字符截断），支持断点续跑与预算账本；
- `summarize_document` / `summarize_aggregate` 全程碰撞安全归并（严禁 `dict.update()`）并诚实传播覆盖度；
- 严格遵守 `allow_extractive_fallback=False`，`mark_document_summaries_stale` 严禁在纯向量重建时触发。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.modules.knowledge.reader_models import KnowledgeSummary
from app.modules.knowledge.summaries import extractor as _ext
from app.modules.knowledge.summaries import model_binding as _mb
from app.modules.knowledge.summaries import partitioner as _part
from app.modules.knowledge.summaries.budget import SummaryBudgetExceededError, SummaryBudgetLedger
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
    if not delta:
        return dict(acc)
    return {
        "prompt_tokens": int(acc.get("prompt_tokens", 0)) + int(delta.get("prompt_tokens", 0)),
        "completion_tokens": int(acc.get("completion_tokens", 0)) + int(delta.get("completion_tokens", 0)),
        "total_tokens": int(acc.get("total_tokens", 0)) + int(delta.get("total_tokens", 0)),
        "calls": int(acc.get("calls", 0)) + max(0, int(delta.get("calls", 1))),
        "model_id": delta.get("model_id") or acc.get("model_id", ""),
        "provider": delta.get("provider") or acc.get("provider", ""),
    }


def _resolve_fallback_mode(payloads: list[SummaryPayload]) -> str:
    if not payloads:
        return "none"
    fb_flags = [bool(p.is_extractive_fallback or p.coverage.fallback_mode == "extractive") for p in payloads]
    if all(fb_flags):
        return "extractive"
    return "mixed" if (any(fb_flags) or any(p.coverage.fallback_mode == "mixed" for p in payloads)) else "none"


def _propagate_verification_status(current: str, children: list[SummaryPayload], *, fallback_mode: str) -> str:
    """向上传播验证状态：存在兜底/未验证或遗留歧义子级时，绝不虚报更高验证等级。"""
    if fallback_mode == "extractive":
        return "unverified"
    child_statuses = {str(p.verification_status or "unverified") for p in children}
    if "ambiguous_legacy" in child_statuses:
        return "ambiguous_legacy"
    if current == "grounding_checked" and ("unverified" in child_statuses or fallback_mode == "mixed"):
        return "structurally_valid"
    return current


def _build_child_briefs_safe(
    child_payloads: list[SummaryPayload],
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], list[SummaryPayload]]:
    """碰撞安全地归并子级证据锚点并构造综合输入（严禁 `dict.update()`）。"""
    remapped, canonical_anchors, unique_aliases = _part.merge_batch_anchors_collision_safe(child_payloads)
    allowed: dict[str, dict[str, Any]] = dict(canonical_anchors)
    for alias_id, canonical_id in unique_aliases.items():
        if alias_id not in allowed and canonical_id in canonical_anchors:
            allowed[alias_id] = {**canonical_anchors[canonical_id], "evidence_id": alias_id}
    briefs = [
        {
            "unit": idx, "abstract": c.abstract,
            "source_facts": [f.model_dump() for f in c.source_facts],
            "source_rules": [r.model_dump() for r in c.source_rules],
            "source_constraints": [k.model_dump() for k in c.source_constraints],
        }
        for idx, c in enumerate(remapped, start=1)
    ]
    return allowed, briefs, remapped


def _execute_single_partition(
    part: _part.SourcePartition, sec_title: str, doc: Any, section: Any, binding: _mb.SummaryModelBinding,
    llm_adapter: _mb.SummaryLLMAdapter | None, allow_fallback: bool, ledger: SummaryBudgetLedger | None,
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
        raw_text, usage = _mb.call_summary_llm(binding, system_prompt=sys_p, user_prompt=usr_p, adapter=llm_adapter, budget_ledger=ledger)
        return validate_summary_output(raw_text, part.allowed_map, coverage_processed=1, coverage_total=1), usage, "", ""
    except (_mb.SummaryLLMError, SummaryValidationError, SummaryBudgetExceededError) as exc:
        if isinstance(exc, _mb.SummaryLLMError) and allow_fallback:
            fb = _ext.build_extractive_fallback(part.entries, title=sec_title, fallback_reason=f"模型调用失败（{exc.failure_category}），已回退原文抽取兜底")
            return fb, {"mode": "extractive_fallback", "calls": 1}, "", ""
        return None, {}, getattr(exc, "failure_category", "summary_error"), exc.message


def _synthesize_batch_once(
    scope_type: str, scope_title: str, category: str | None, batch_payloads: list[SummaryPayload],
    binding: _mb.SummaryModelBinding, llm_adapter: _mb.SummaryLLMAdapter | None, allow_fallback: bool,
    ledger: SummaryBudgetLedger | None, usage_acc: dict[str, Any],
) -> tuple[SummaryPayload | None, dict[str, Any], bool, str, str]:
    """对单批子摘要执行碰撞安全综合（严格遵守 `allow_extractive_fallback=False`）。"""
    allowed, child_briefs, remapped = _build_child_briefs_safe(batch_payloads)
    if not binding.available or all(p.is_extractive_fallback for p in remapped):
        if not binding.available and not allow_fallback:
            return None, usage_acc, False, "model_unavailable", binding.unavailable_reason or "未配置可用对话模型，且已禁用兜底"
        merged = _ext.merge_child_payloads_deterministically(
            scope_title, remapped, coverage_processed=len(remapped), coverage_total=len(remapped),
            failed_units=[], is_extractive_fallback=True, extra_limitation="未启用对话模型综合，已采用确定性分片原文归并兜底。",
        )
        return merged, usage_acc, True, "", ""
    sys_p, usr_p = build_synthesis_prompts(
        scope_type=scope_type, scope_title=scope_title, category=category, child_summaries=child_briefs, allowed_evidence_map=allowed,
    )
    try:
        raw_text, syn_usage = _mb.call_summary_llm(binding, system_prompt=sys_p, user_prompt=usr_p, adapter=llm_adapter, budget_ledger=ledger)
        usage_acc = _merge_usage(usage_acc, syn_usage)
        payload = validate_summary_output(raw_text, allowed, coverage_processed=len(remapped), coverage_total=len(remapped))
        return payload, usage_acc, False, "", ""
    except (_mb.SummaryLLMError, SummaryValidationError, SummaryBudgetExceededError) as exc:
        if allow_fallback and not isinstance(exc, SummaryBudgetExceededError):
            merged = _ext.merge_child_payloads_deterministically(
                scope_title, remapped, coverage_processed=len(remapped), coverage_total=len(remapped),
                failed_units=[], is_extractive_fallback=True, extra_limitation=f"综合阶段回退确定性归并：{exc.message}",
            )
            return merged, usage_acc, True, "", ""
        return None, usage_acc, False, getattr(exc, "failure_category", "synthesis_error"), exc.message


def _synthesize_children(
    *,
    scope_type: str, scope_title: str, category: str | None, child_payloads: list[SummaryPayload],
    binding: _mb.SummaryModelBinding, coverage_processed: int, coverage_total: int, failed_units: list[str],
    llm_adapter: _mb.SummaryLLMAdapter | None, allow_extractive_fallback: bool, usage_acc: dict[str, Any],
    budget_ledger: SummaryBudgetLedger | None = None, skipped_units: int = 0, pending_units: int = 0,
    source_chars_total: int = 0, source_chars_processed: int = 0, child_is_partial: bool = False,
    fan_in: int = _part.DEFAULT_REDUCE_FAN_IN,
) -> SummaryRunResult:
    """对子级摘要执行有界扇入层次综合，并如实向上传播覆盖度、兜底模式与验证状态。"""
    if not child_payloads or coverage_processed <= 0:
        return SummaryRunResult(
            status="failed", coverage_processed=0, coverage_total=coverage_total,
            failure_category="all_partitions_failed", failure_message="无可用子级摘要可用于综合", usage=usage_acc,
        )
    eff_fan_in, current_level, used_syn_fb = max(2, int(fan_in)), list(child_payloads), False
    while True:
        next_level: list[SummaryPayload] = []
        for start in range(0, len(current_level), eff_fan_in):
            reduced, usage_acc, used_fb, fail_cat, fail_msg = _synthesize_batch_once(
                scope_type, scope_title, category, current_level[start : start + eff_fan_in],
                binding, llm_adapter, allow_extractive_fallback, budget_ledger, usage_acc,
            )
            if reduced is None:
                return SummaryRunResult(
                    status="failed", coverage_processed=coverage_processed, coverage_total=coverage_total,
                    failure_category=fail_cat, failure_message=fail_msg, usage=usage_acc,
                )
            used_syn_fb = used_syn_fb or used_fb
            next_level.append(reduced)
        current_level = next_level
        if len(current_level) == 1:
            break
    final_p, fb_mode = current_level[0], _resolve_fallback_mode(child_payloads)
    if used_syn_fb and fb_mode == "none":
        fb_mode = "mixed"
    extra_limits = [
        *([f"部分分片处理失败（已完成 {coverage_processed}/{coverage_total}），请结合失败分片核对。"] if failed_units else []),
        *([f"尚有 {pending_units} 个授权单元未纳入本批次，当前仅为部分覆盖。"] if pending_units > 0 else []),
    ]
    all_limits = list(dict.fromkeys([*final_p.limitations, *extra_limits]))
    cov = _part.build_coverage_info(
        processed_units=coverage_processed, total_units=coverage_total, failed_units=failed_units,
        skipped_units=skipped_units, pending_units=pending_units, source_chars_total=source_chars_total,
        source_chars_processed=source_chars_processed, fallback_mode=fb_mode, limitations=all_limits,
        force_partial=child_is_partial,
    )
    ver_status = _propagate_verification_status(final_p.verification_status, child_payloads, fallback_mode=fb_mode)
    final_p = final_p.model_copy(update={
        "coverage": cov, "limitations": all_limits,
        "is_extractive_fallback": fb_mode == "extractive", "verification_status": ver_status,
    })
    return SummaryRunResult(
        status="partial" if cov.is_partial else "ready", payload=final_p, summary_text=_ext.render_summary_text(final_p),
        coverage_processed=coverage_processed, coverage_total=coverage_total, usage=usage_acc,
    )


def _run_section_partitions(
    partitions: list[_part.SourcePartition], sec_title: str, doc: Any, section: Any, binding: _mb.SummaryModelBinding,
    llm_adapter: _mb.SummaryLLMAdapter | None, allow_fallback: bool, checkpoint_map: dict[str, dict[str, Any]] | None,
    on_partition_done: Callable[[str, dict[str, Any]], None] | None, ledger: SummaryBudgetLedger | None,
    cancel_check: Callable[[], bool] | None,
) -> tuple[list[SummaryPayload], list[str], int, dict[str, Any], bool, str, str]:
    """按序执行全部章节分区（命中 checkpoint 时直接复用不重复调用模型）。"""
    part_payloads: list[SummaryPayload] = []
    failed_units: list[str] = []
    chars_proc, usage_acc, last_cat, last_msg = 0, {}, "", ""
    for part in partitions:
        if cancel_check is not None and cancel_check():
            return part_payloads, failed_units, chars_proc, usage_acc, True, "cancelled", "任务在章节分片处理期间被取消"
        if checkpoint_map and part.partition_id in checkpoint_map:
            part_payloads.append(SummaryPayload.model_validate(checkpoint_map[part.partition_id]))
            chars_proc += part.char_count
            continue
        payload, part_usage, fail_cat, fail_msg = _execute_single_partition(
            part, sec_title, doc, section, binding, llm_adapter, allow_fallback, ledger
        )
        usage_acc = _merge_usage(usage_acc, part_usage)
        if payload is not None:
            part_payloads.append(payload)
            chars_proc += part.char_count
            if on_partition_done is not None:
                on_partition_done(part.partition_id, payload.model_dump(mode="json"))
        else:
            failed_units.append(part.partition_id)
            last_cat, last_msg = fail_cat, fail_msg
    return part_payloads, failed_units, chars_proc, usage_acc, False, last_cat, last_msg


def summarize_section(
    section: Any, doc: Any, binding: _mb.SummaryModelBinding, *,
    llm_adapter: _mb.SummaryLLMAdapter | None = None, allow_extractive_fallback: bool = True, id_prefix: str = "e",
    max_input_tokens: int = _part.DEFAULT_MAX_INPUT_TOKENS, prompt_overhead_tokens: int = _part.DEFAULT_PROMPT_OVERHEAD_TOKENS,
    output_reserve_tokens: int = _part.DEFAULT_OUTPUT_RESERVE_TOKENS, fan_in: int = _part.DEFAULT_REDUCE_FAN_IN,
    checkpoint_map: dict[str, dict[str, Any]] | None = None,
    on_partition_done: Callable[[str, dict[str, Any]], None] | None = None,
    budget_ledger: SummaryBudgetLedger | None = None, cancel_check: Callable[[], bool] | None = None,
) -> SummaryRunResult:
    """100% 遍历章节全部确定性有界分区生成摘要，支持断点续跑、预算账本与分层归并。"""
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
        return SummaryRunResult(
            status="failed", coverage_processed=0, coverage_total=total_units, failure_category="model_unavailable",
            failure_message=binding.unavailable_reason or "未配置可用对话模型（chat），且已禁用原文抽取兜底",
        )
    part_payloads, failed_units, chars_proc, usage_acc, cancelled, last_cat, last_msg = _run_section_partitions(
        partitions, sec_title, doc, section, binding, llm_adapter, allow_extractive_fallback,
        checkpoint_map, on_partition_done, budget_ledger, cancel_check,
    )
    if cancelled:
        return SummaryRunResult(status="cancelled", coverage_processed=len(part_payloads), coverage_total=total_units, failure_category="cancelled", failure_message=last_msg, usage=usage_acc)
    if not part_payloads:
        return SummaryRunResult(status="failed", coverage_processed=0, coverage_total=total_units, failure_category=last_cat or "all_partitions_failed", failure_message=last_msg or f"章节 [{sec_title}] 全部分区摘要均生成失败", usage=usage_acc)
    fb_mode = _resolve_fallback_mode(part_payloads)
    if len(part_payloads) == 1:
        only = part_payloads[0]
        limits = list(dict.fromkeys([*only.limitations, *([f"章节存在 {len(failed_units)} 个分区失败，当前仅为部分覆盖。"] if failed_units else [])]))
        cov = _part.build_coverage_info(processed_units=1, total_units=total_units, failed_units=failed_units, source_chars_total=chars_total, source_chars_processed=chars_proc, fallback_mode=fb_mode, limitations=limits)
        final_p = only.model_copy(update={"coverage": cov, "limitations": limits})
        return SummaryRunResult(status="partial" if cov.is_partial else "ready", payload=final_p, summary_text=_ext.render_summary_text(final_p), coverage_processed=1, coverage_total=total_units, usage=usage_acc)
    if binding.available and fb_mode != "extractive":
        return _synthesize_children(
            scope_type="section", scope_title=sec_title, category=getattr(doc, "category", "general"),
            child_payloads=part_payloads, binding=binding, coverage_processed=len(part_payloads),
            coverage_total=total_units, failed_units=failed_units, llm_adapter=llm_adapter,
            allow_extractive_fallback=allow_extractive_fallback, usage_acc=usage_acc, budget_ledger=budget_ledger,
            source_chars_total=chars_total, source_chars_processed=chars_proc, fan_in=fan_in,
        )
    reduced = _part.reduce_partition_payloads(
        sec_title, part_payloads, fan_in=fan_in, coverage_processed=len(part_payloads), coverage_total=total_units,
        failed_units=failed_units, source_chars_total=chars_total, source_chars_processed=chars_proc, fallback_mode=fb_mode,
    )
    return SummaryRunResult(status="partial" if reduced.coverage.is_partial else "ready", payload=reduced, summary_text=_ext.render_summary_text(reduced), coverage_processed=len(part_payloads), coverage_total=total_units, usage=usage_acc)


def summarize_document(
    doc: Any, sections: list[Any], binding: _mb.SummaryModelBinding, *,
    llm_adapter: _mb.SummaryLLMAdapter | None = None, allow_extractive_fallback: bool = True,
    cancel_check: Callable[[], bool] | None = None, progress_cb: Callable[[int, int], None] | None = None,
    max_input_tokens: int = _part.DEFAULT_MAX_INPUT_TOKENS, checkpoint_map: dict[str, dict[str, Any]] | None = None,
    on_partition_done: Callable[[str, dict[str, Any]], None] | None = None,
    budget_ledger: SummaryBudgetLedger | None = None, fan_in: int = _part.DEFAULT_REDUCE_FAN_IN,
) -> SummaryRunResult:
    """对文档全部活跃章节执行确定性全量分区摘要并综合为文档级摘要（严禁静默丢弃章节）。"""
    ordered = sorted(sections, key=lambda s: (int(getattr(s, "ordinal", 0)), int(getattr(s, "id", 0))))
    total = len(ordered)
    if total == 0:
        return SummaryRunResult(status="failed", failure_category="empty_source", failure_message="文档缺少活跃阅读章节投影")
    child_payloads: list[SummaryPayload] = []
    failed_units: list[str] = []
    usage_acc, total_chars, processed_chars, any_child_partial = {}, 0, 0, False
    for idx, sec in enumerate(ordered, start=1):
        if cancel_check is not None and cancel_check():
            return SummaryRunResult(status="cancelled", coverage_processed=len(child_payloads), coverage_total=total, failure_category="cancelled", failure_message="任务在分片处理期间被取消", usage=usage_acc)
        sec_chars = sum(len(str(b.get("text") or "")) for b in _part.extract_section_blocks(sec))
        sec_res = summarize_section(
            sec, doc, binding, llm_adapter=llm_adapter, allow_extractive_fallback=allow_extractive_fallback,
            id_prefix=f"s{idx}-e", max_input_tokens=max_input_tokens, checkpoint_map=checkpoint_map,
            on_partition_done=on_partition_done, budget_ledger=budget_ledger, cancel_check=cancel_check, fan_in=fan_in,
        )
        usage_acc = _merge_usage(usage_acc, sec_res.usage)
        if sec_res.status == "cancelled":
            return SummaryRunResult(status="cancelled", coverage_processed=len(child_payloads), coverage_total=total, failure_category="cancelled", failure_message="任务在章节分片处理期间被取消", usage=usage_acc)
        sec_label = f"section:{getattr(sec, 'section_key', getattr(sec, 'id', idx))}"
        if sec_res.status in ("ready", "partial") and sec_res.payload is not None:
            child_payloads.append(sec_res.payload)
            cov = sec_res.payload.coverage
            total_chars += cov.source_chars_total or sec_chars
            processed_chars += cov.source_chars_processed or sec_chars
            if sec_res.status == "partial" or cov.is_partial:
                any_child_partial = True
                failed_units.extend(f"{sec_label}/{u}" for u in cov.failed_units)
        else:
            total_chars += sec_chars
            failed_units.append(sec_label)
        if progress_cb is not None:
            progress_cb(idx, total)
    if not child_payloads:
        return SummaryRunResult(status="failed", coverage_processed=0, coverage_total=total, failure_category="all_partitions_failed", failure_message="文档全部章节摘要均生成失败", usage=usage_acc)
    if total == 1 and not failed_units and not any_child_partial:
        only = child_payloads[0]
        return SummaryRunResult(status="ready", payload=only, summary_text=_ext.render_summary_text(only), coverage_processed=1, coverage_total=1, usage=usage_acc)
    return _synthesize_children(
        scope_type="document", scope_title=str(getattr(doc, "title", "")), category=getattr(doc, "category", "general"),
        child_payloads=child_payloads, binding=binding, coverage_processed=len(child_payloads), coverage_total=total,
        failed_units=failed_units, llm_adapter=llm_adapter, allow_extractive_fallback=allow_extractive_fallback,
        usage_acc=usage_acc, budget_ledger=budget_ledger, source_chars_total=total_chars,
        source_chars_processed=processed_chars, child_is_partial=any_child_partial, fan_in=fan_in,
    )


def summarize_aggregate(
    *,
    scope_type: str, scope_title: str, doc_payloads: list[SummaryPayload], total_documents: int,
    failed_units: list[str], binding: _mb.SummaryModelBinding, category: str | None = "general",
    llm_adapter: _mb.SummaryLLMAdapter | None = None, allow_extractive_fallback: bool = True,
    budget_ledger: SummaryBudgetLedger | None = None, skipped_units: int = 0, pending_units: int = 0,
    fan_in: int = _part.DEFAULT_REDUCE_FAN_IN,
) -> SummaryRunResult:
    """从授权且未软删的文档级摘要综合生成主题级（topic）或知识库级（base）摘要。"""
    if not doc_payloads:
        return SummaryRunResult(status="failed", coverage_processed=0, coverage_total=total_documents, failure_category="empty_source", failure_message=f"{scope_type} 范围内暂无可用文档摘要，无法执行跨文档综合")
    eff_total = max(int(total_documents), len(doc_payloads))
    eff_pending = max(int(pending_units), eff_total - len(doc_payloads) - len(failed_units) - int(skipped_units))
    return _synthesize_children(
        scope_type=scope_type, scope_title=scope_title, category=category, child_payloads=doc_payloads,
        binding=binding, coverage_processed=len(doc_payloads), coverage_total=eff_total, failed_units=failed_units,
        llm_adapter=llm_adapter, allow_extractive_fallback=allow_extractive_fallback, usage_acc={},
        budget_ledger=budget_ledger, skipped_units=skipped_units, pending_units=eff_pending,
        source_chars_total=sum(int(p.coverage.source_chars_total or 0) for p in doc_payloads),
        source_chars_processed=sum(int(p.coverage.source_chars_processed or 0) for p in doc_payloads),
        child_is_partial=any(bool(p.coverage.is_partial) for p in doc_payloads), fan_in=fan_in,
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
