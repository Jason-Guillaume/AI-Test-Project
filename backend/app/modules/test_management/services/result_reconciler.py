"""Allure 2 与 JUnit XML 双流确定性对账引擎（C4）。

核心原则：
1. 在同一 (step_key, shard_id) 作用域内对账，不跨分片/跨运行误合并；
2. 优先按显式稳定标识（historyId）匹配，其次按经验证的规范框架标识（module.class::func + 归一化参数）匹配；
   严禁仅凭 display name 相同就合并无关测试；
3. 同时存在 Allure 与 JUnit 时：保留 Allure 标签（含 case_key）、参数与重试时间序，用 JUnit 补齐缺失路径/错误，不双计；
4. 存在状态冲突（Allure 与 JUnit 最终结论不同）或歧义匹配时：产出显式对账诊断并标记 reconciliation_conflict=True，
   阻止下游 C0 策略误判为完整通过；未匹配项保持独立留存并计入统计。
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from app.modules.test_management.services.automation_result_parser import ParsedAttempt, group_attempts

_QUOTE_RE = re.compile(r"^['\"](.*)['\"]$")


@dataclass(slots=True)
class ReconciliationOutcome:
    attempts: list[ParsedAttempt]
    logical_count: int
    attempt_count: int
    allure_logical_count: int
    junit_logical_count: int
    matched_count: int
    unmatched_allure_count: int
    unmatched_junit_count: int
    conflict_count: int
    diagnostics: list[dict[str, Any]] = field(default_factory=list)

    def to_summary(self) -> dict[str, Any]:
        return {
            "logical_count": self.logical_count,
            "attempt_count": self.attempt_count,
            "allure_logical_count": self.allure_logical_count,
            "junit_logical_count": self.junit_logical_count,
            "matched_count": self.matched_count,
            "unmatched_allure_count": self.unmatched_allure_count,
            "unmatched_junit_count": self.unmatched_junit_count,
            "conflict_count": self.conflict_count,
            "diagnostics": self.diagnostics[:100],
        }


def _strip_repr_quotes(val: str) -> str:
    s = val.strip()
    m = _QUOTE_RE.match(s)
    return m.group(1) if m else s


def _normalized_framework_id(canonical_key: str) -> str | None:
    """将 pytest Allure fullName（pkg.mod#fn）与 JUnit（pkg.mod::fn）归一化为可比对框架标识；无限定名返回 None。"""
    raw = (canonical_key or "").strip()
    if "#" in raw:
        mod, fn = raw.rsplit("#", 1)
        return f"{mod.strip()}::{fn.strip()}" if mod.strip() and fn.strip() else None
    if "::" in raw:
        mod, fn = raw.rsplit("::", 1)
        return f"{mod.strip()}::{fn.strip()}" if mod.strip() and fn.strip() else None
    return None


def _param_signature(a: ParsedAttempt) -> str:
    """将 Allure parameters 与 JUnit [param] 归一化为可比对值签名。"""
    if a.source_format == "allure":
        if a.raw_parameters:
            vals = [_strip_repr_quotes(str(p.get("value") or "")) for p in a.raw_parameters if not p.get("excluded")]
            return "|".join(sorted(vals))
        if a.parameter_key:
            vals = [_strip_repr_quotes(part.split("=", 1)[-1]) for part in a.parameter_key.split("|") if part]
            return "|".join(sorted(vals))
        return ""
    raw = (a.parameter_key or "").strip()
    if not raw:
        return ""
    # pytest JUnit 参数可能形如 "cn" 或 "cn-prod" 或 "region=cn|env=prod"
    if "|" in raw:
        vals = [_strip_repr_quotes(p.split("=", 1)[-1]) for p in raw.split("|") if p]
        return "|".join(sorted(vals))
    if "-" in raw and "=" not in raw:
        return "|".join(sorted(_strip_repr_quotes(p) for p in raw.split("-") if p))
    return _strip_repr_quotes(raw.split("=", 1)[-1])


def _match_keys(attempts: list[ParsedAttempt]) -> tuple[str | None, str | None]:
    """返回 (explicit_id_key, normalized_framework_key)；缺失限定符时绝不回退到纯 display_name。"""
    first = attempts[-1]
    explicit = f"hid:{first.history_id}" if first.history_id else None
    norm_id = _normalized_framework_id(first.canonical_key)
    norm_key = f"fid:{norm_id}::p:{_param_signature(first)}" if norm_id else None
    return explicit, norm_key


def _merge_pair(
    a_items: list[ParsedAttempt], j_items: list[ParsedAttempt], diagnostics: list[dict[str, Any]]
) -> tuple[list[ParsedAttempt], int]:
    """合并已确认等价的 Allure 与 JUnit 尝试序列，保留 Allure 标签与完整重试并检测冲突。"""
    a_final = a_items[-1]
    j_final = j_items[-1]
    conflicts = 0
    conflict_note = ""
    if a_final.status != j_final.status:
        conflicts += 1
        conflict_note = f"状态冲突：Allure={a_final.status}，JUnit={j_final.status}"
        diagnostics.append({
            "kind": "status_conflict",
            "canonical_key": a_final.canonical_key,
            "parameter_key": a_final.parameter_key,
            "allure_status": a_final.status,
            "junit_status": j_final.status,
            "message": conflict_note,
        })
    if len(a_items) != len(j_items):
        diagnostics.append({
            "kind": "attempt_count_mismatch",
            "canonical_key": a_final.canonical_key,
            "parameter_key": a_final.parameter_key,
            "allure_attempts": len(a_items),
            "junit_attempts": len(j_items),
            "message": f"尝试次数不一致：Allure={len(a_items)}，JUnit={len(j_items)}（保留 Allure 尝试序）",
        })

    merged_keys = sorted({*a_final.case_keys, *j_final.case_keys})
    merged: list[ParsedAttempt] = []
    for idx, item in enumerate(a_items):
        is_last = idx == len(a_items) - 1
        merged.append(
            ParsedAttempt(
                canonical_key=item.canonical_key,
                parameter_key=item.parameter_key,
                display_name=item.display_name,
                framework=item.framework,
                status=item.status,
                duration_ms=item.duration_ms or (j_final.duration_ms if is_last else 0),
                error_message=item.error_message or (j_final.error_message if is_last else ""),
                source_path=item.source_path or j_final.source_path,
                order_key=item.order_key,
                attempt_ref=item.attempt_ref,
                labels={**j_final.labels, **item.labels},
                case_keys=sorted({*item.case_keys, *merged_keys}) if is_last else list(item.case_keys),
                source_format="reconciled",
                step_key=item.step_key,
                shard_id=item.shard_id,
                source_file=item.source_file,
                history_id=item.history_id or j_final.history_id,
                raw_parameters=item.raw_parameters,
                reconciliation_conflict=bool(conflicts) if is_last else False,
                reconciliation_note=conflict_note if is_last else "",
            )
        )
    return merged, conflicts


def _reconcile_scope(
    allure_groups: dict[tuple[str, str], list[ParsedAttempt]],
    junit_groups: dict[tuple[str, str], list[ParsedAttempt]],
    diagnostics: list[dict[str, Any]],
) -> tuple[list[ParsedAttempt], int, int, int, int]:
    """在同一 (step_key, shard_id) 作用域内对账 Allure 与 JUnit 分组。"""
    if not allure_groups:
        return [a for items in junit_groups.values() for a in items], 0, 0, len(junit_groups), 0
    if not junit_groups:
        return [a for items in allure_groups.values() for a in items], 0, len(allure_groups), 0, 0

    j_by_exp: dict[str, list[tuple[str, str]]] = defaultdict(list)
    j_by_norm: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for jk, jitems in junit_groups.items():
        exp, norm = _match_keys(jitems)
        if exp:
            j_by_exp[exp].append(jk)
        if norm:
            j_by_norm[norm].append(jk)

    used_junit: set[tuple[str, str]] = set()
    out: list[ParsedAttempt] = []
    matched, unmatched_a, conflicts = 0, 0, 0

    for ak, aitems in allure_groups.items():
        exp, norm = _match_keys(aitems)
        cands = [k for k in (j_by_exp.get(exp, []) if exp else []) if k not in used_junit]
        if not cands and norm:
            cands = [k for k in j_by_norm.get(norm, []) if k not in used_junit]

        if len(cands) == 1:
            jk = cands[0]
            used_junit.add(jk)
            merged, c_cnt = _merge_pair(aitems, junit_groups[jk], diagnostics)
            out.extend(merged)
            matched += 1
            conflicts += c_cnt
        elif len(cands) > 1:
            conflicts += 1
            unmatched_a += 1
            diagnostics.append({
                "kind": "ambiguous_match",
                "canonical_key": ak[0],
                "parameter_key": ak[1],
                "candidates": [f"{k[0]}[{k[1]}]" for k in cands[:5]],
                "message": "存在多个候选 JUnit 匹配项，已拒绝静默合并并隔离保留",
            })
            aitems[-1].reconciliation_conflict = True
            aitems[-1].reconciliation_note = "存在歧义的跨格式匹配候选，需人工核对"
            out.extend(aitems)
        else:
            unmatched_a += 1
            out.extend(aitems)

    unmatched_j = 0
    for jk, jitems in junit_groups.items():
        if jk not in used_junit:
            unmatched_j += 1
            out.extend(jitems)
    return out, matched, unmatched_a, unmatched_j, conflicts


def reconcile_attempts(
    attempts: list[ParsedAttempt], *, initial_diagnostics: list[dict[str, Any]] | None = None
) -> ReconciliationOutcome:
    """对单次运行采集到的 Allure 与 JUnit 尝试流执行确定性对账。"""
    diagnostics = list(initial_diagnostics or [])
    by_scope: dict[tuple[str, str], dict[str, list[ParsedAttempt]]] = defaultdict(lambda: {"allure": [], "junit": []})
    for a in attempts:
        fmt = "junit" if a.source_format == "junit" else "allure"
        by_scope[(a.step_key, a.shard_id)][fmt].append(a)

    reconciled: list[ParsedAttempt] = []
    allure_logical, junit_logical, matched, unmatched_a, unmatched_j, conflicts = 0, 0, 0, 0, 0, 0
    for _, buckets in by_scope.items():
        ag = group_attempts(buckets["allure"])
        jg = group_attempts(buckets["junit"])
        allure_logical += len(ag)
        junit_logical += len(jg)
        items, m, ua, uj, c = _reconcile_scope(ag, jg, diagnostics)
        reconciled.extend(items)
        matched += m
        unmatched_a += ua
        unmatched_j += uj
        conflicts += c

    final_groups = group_attempts(reconciled)
    return ReconciliationOutcome(
        attempts=reconciled,
        logical_count=len(final_groups),
        attempt_count=len(reconciled),
        allure_logical_count=allure_logical,
        junit_logical_count=junit_logical,
        matched_count=matched,
        unmatched_allure_count=unmatched_a,
        unmatched_junit_count=unmatched_j,
        conflict_count=conflicts,
        diagnostics=diagnostics,
    )
