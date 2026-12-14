"""摘要有界扇入层次综合、预算耗尽保底归并与用量累加模块（由 engine.py 委托调用）。"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.modules.knowledge.summaries import extractor as _ext
from app.modules.knowledge.summaries import model_binding as _mb
from app.modules.knowledge.summaries import partitioner as _part
from app.modules.knowledge.summaries.budget import SummaryBudgetExceededError, SummaryBudgetLedger
from app.modules.knowledge.summaries.schemas import SummaryPayload
from app.modules.knowledge.summaries.templates import build_synthesis_prompts
from app.modules.knowledge.summaries.validator import SummaryValidationError, validate_summary_output

BUDGET_CATEGORIES = frozenset({"budget_exceeded", "budget_exhausted"})
ABORT_PERSISTENCE_CATEGORIES = frozenset({"ownership_lost", "persistence_failed"})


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


def merge_usage(acc: dict[str, Any], delta: dict[str, Any]) -> dict[str, Any]:
    """累加两份模型用量字典。"""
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


def resolve_fallback_mode(payloads: list[SummaryPayload]) -> str:
    """归纳子摘要集合的兜底模式（none / mixed / extractive）。"""
    if not payloads:
        return "none"
    fb_flags = [bool(p.is_extractive_fallback or p.coverage.fallback_mode == "extractive") for p in payloads]
    if all(fb_flags):
        return "extractive"
    return "mixed" if (any(fb_flags) or any(p.coverage.fallback_mode == "mixed" for p in payloads)) else "none"


def propagate_verification_status(current: str, children: list[SummaryPayload], *, fallback_mode: str) -> str:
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


def _synthesize_batch_once(
    scope_type: str, scope_title: str, category: str | None, batch_payloads: list[SummaryPayload],
    binding: _mb.SummaryModelBinding, llm_adapter: _mb.SummaryLLMAdapter | None, allow_fallback: bool,
    ledger: SummaryBudgetLedger | None, usage_acc: dict[str, Any], require_budget_ledger: bool,
    cancel_check: Callable[[], bool] | None,
) -> tuple[SummaryPayload | None, dict[str, Any], bool, str, str]:
    """对单批子摘要执行碰撞安全综合（严格遵守 `allow_extractive_fallback=False` 与预算约束）。"""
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
        raw_text, syn_usage = _mb.call_summary_llm(
            binding, system_prompt=sys_p, user_prompt=usr_p, adapter=llm_adapter,
            budget_ledger=ledger, require_budget_ledger=require_budget_ledger, cancel_check=cancel_check,
        )
        usage_acc = merge_usage(usage_acc, syn_usage)
        payload = validate_summary_output(raw_text, allowed, coverage_processed=len(remapped), coverage_total=len(remapped))
        return payload, usage_acc, False, "", ""
    except SummaryBudgetExceededError as exc:
        if exc.limit_kind == "cancelled":
            return None, usage_acc, False, "cancelled", exc.message
        if exc.limit_kind in ABORT_PERSISTENCE_CATEGORIES:
            return None, usage_acc, False, exc.limit_kind, exc.message
        return None, usage_acc, False, "budget_exhausted", exc.message
    except (_mb.SummaryLLMError, SummaryValidationError) as exc:
        if getattr(exc, "failure_category", "") == "cancelled":
            return None, usage_acc, False, "cancelled", exc.message
        if allow_fallback:
            merged = _ext.merge_child_payloads_deterministically(
                scope_title, remapped, coverage_processed=len(remapped), coverage_total=len(remapped),
                failed_units=[], is_extractive_fallback=True, extra_limitation=f"综合阶段回退确定性归并：{exc.message}",
            )
            return merged, usage_acc, True, "", ""
        return None, usage_acc, False, getattr(exc, "failure_category", "synthesis_error"), exc.message


def build_budget_preserved_partial(
    *, scope_title: str, child_payloads: list[SummaryPayload], coverage_processed: int, coverage_total: int,
    failed_units: list[str], skipped_units: int, pending_units: int, source_chars_total: int,
    source_chars_processed: int, usage_acc: dict[str, Any], fail_msg: str, fan_in: int,
) -> SummaryRunResult:
    """预算耗尽时执行零模型调用的碰撞安全确定性归并，诚实保留已完成分片证据并标为 partial。"""
    fb_mode = resolve_fallback_mode(child_payloads)
    limit_note = f"预算耗尽（budget_exhausted）：{fail_msg or '已触发硬预算上限'}，已保留已完成分片证据。"
    reduced = _part.reduce_partition_payloads(
        scope_title, child_payloads, fan_in=fan_in, coverage_processed=coverage_processed,
        coverage_total=coverage_total, failed_units=failed_units, skipped_units=skipped_units,
        pending_units=pending_units, source_chars_total=source_chars_total,
        source_chars_processed=source_chars_processed, fallback_mode=fb_mode,
        limitations=[limit_note], force_partial=True,
    )
    return SummaryRunResult(
        status="partial", payload=reduced, summary_text=_ext.render_summary_text(reduced),
        coverage_processed=coverage_processed, coverage_total=coverage_total,
        failure_category="budget_exhausted", failure_message=fail_msg, usage=usage_acc,
    )


def synthesize_children(
    *, scope_type: str, scope_title: str, category: str | None, child_payloads: list[SummaryPayload],
    binding: _mb.SummaryModelBinding, coverage_processed: int, coverage_total: int, failed_units: list[str],
    llm_adapter: _mb.SummaryLLMAdapter | None, allow_extractive_fallback: bool, usage_acc: dict[str, Any],
    budget_ledger: SummaryBudgetLedger | None = None, skipped_units: int = 0, pending_units: int = 0,
    source_chars_total: int = 0, source_chars_processed: int = 0, child_is_partial: bool = False,
    fan_in: int = _part.DEFAULT_REDUCE_FAN_IN, require_budget_ledger: bool = False,
    cancel_check: Callable[[], bool] | None = None, budget_exhausted: bool = False, budget_msg: str = "",
) -> SummaryRunResult:
    """对子级摘要执行有界扇入层次综合，并如实向上传播覆盖度、兜底模式、预算耗尽与验证状态。"""
    if not child_payloads or coverage_processed <= 0:
        return SummaryRunResult(
            status="failed", coverage_processed=0, coverage_total=coverage_total,
            failure_category="budget_exhausted" if budget_exhausted else "all_partitions_failed",
            failure_message=budget_msg or "无可用子级摘要可用于综合", usage=usage_acc,
        )
    if budget_exhausted:
        return build_budget_preserved_partial(
            scope_title=scope_title, child_payloads=child_payloads, coverage_processed=coverage_processed,
            coverage_total=coverage_total, failed_units=failed_units, skipped_units=skipped_units,
            pending_units=pending_units, source_chars_total=source_chars_total,
            source_chars_processed=source_chars_processed, usage_acc=usage_acc, fail_msg=budget_msg, fan_in=fan_in,
        )
    eff_fan_in, current_level, used_syn_fb = max(2, int(fan_in)), list(child_payloads), False
    while True:
        next_level: list[SummaryPayload] = []
        for start in range(0, len(current_level), eff_fan_in):
            reduced, usage_acc, used_fb, fail_cat, fail_msg = _synthesize_batch_once(
                scope_type, scope_title, category, current_level[start : start + eff_fan_in],
                binding, llm_adapter, allow_extractive_fallback, budget_ledger, usage_acc,
                require_budget_ledger, cancel_check,
            )
            if reduced is None:
                if fail_cat == "cancelled":
                    return SummaryRunResult(status="cancelled", coverage_processed=coverage_processed, coverage_total=coverage_total, failure_category="cancelled", failure_message=fail_msg, usage=usage_acc)
                if fail_cat in ABORT_PERSISTENCE_CATEGORIES:
                    return SummaryRunResult(status="failed", coverage_processed=coverage_processed, coverage_total=coverage_total, failure_category=fail_cat, failure_message=fail_msg, usage=usage_acc)
                if fail_cat in BUDGET_CATEGORIES:
                    return build_budget_preserved_partial(
                        scope_title=scope_title, child_payloads=child_payloads, coverage_processed=coverage_processed,
                        coverage_total=coverage_total, failed_units=failed_units, skipped_units=skipped_units,
                        pending_units=pending_units, source_chars_total=source_chars_total,
                        source_chars_processed=source_chars_processed, usage_acc=usage_acc, fail_msg=fail_msg, fan_in=fan_in,
                    )
                return SummaryRunResult(status="failed", coverage_processed=coverage_processed, coverage_total=coverage_total, failure_category=fail_cat, failure_message=fail_msg, usage=usage_acc)
            used_syn_fb = used_syn_fb or used_fb
            next_level.append(reduced)
        current_level = next_level
        if len(current_level) == 1:
            break
    final_p, fb_mode = current_level[0], resolve_fallback_mode(child_payloads)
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
    ver_status = propagate_verification_status(final_p.verification_status, child_payloads, fallback_mode=fb_mode)
    final_p = final_p.model_copy(update={"coverage": cov, "limitations": all_limits, "is_extractive_fallback": fb_mode == "extractive", "verification_status": ver_status})
    return SummaryRunResult(
        status="partial" if cov.is_partial else "ready", payload=final_p, summary_text=_ext.render_summary_text(final_p),
        coverage_processed=coverage_processed, coverage_total=coverage_total, usage=usage_acc,
    )
