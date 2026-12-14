"""摘要结构化载荷（schema_version=1/2）与句级确定性校验器（K08）。

硬性门禁：
- 拒绝超长载荷、非法 JSON、版本不匹配的响应；
- 拒绝事实条款（abstract_clauses/facts/rules/constraints/terms/flows/conflicts）缺失证据引用；
- 拒绝任何不在输入证据清单（allowed_evidence_map）中的伪造或越界 `evidence_id`；
- 强制测试建议（test_suggestions）的 `kind == "inference"`；
- 执行确定性锚点完整性、数字保留、否定极性一致性与冲突披露检查，绝不声称语义蕴涵；
- 仅在结构校验与确定性基础检查全部通过且具备引证 `abstract_clauses` 时标记 `grounding_checked`。
"""
from __future__ import annotations

import json
import re
from typing import Any

from pydantic import ValidationError

from app.core.errors import AppError
from app.modules.knowledge.summaries.extractor import CANONICAL_COORD_SYSTEM, compute_excerpt_hash
from app.modules.knowledge.summaries.schemas import CoverageInfo, SummaryPayload

MAX_RAW_PAYLOAD_BYTES = 128 * 1024
_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL)
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?%?")
_CLAUSE_SPLIT_RE = re.compile(r"[^。！？!?\n;；,，]+[。！？!?;；,，]?")
_NEGATION_RE = re.compile(
    r"(不得|禁止|严禁|不允许|不可|不能|不应|无需|不准|勿|未允许|不超过|"
    r"不(?=[可允许得能应会是含支持返超])|"
    r"\bmust\s+not\b|\bshall\s+not\b|\bcannot\b|\bcan't\b|\bnever\b|\bprohibited\b|\bforbidden\b|\bnot\s+allowed\b)",
    re.IGNORECASE,
)


class SummaryValidationError(AppError):
    """摘要输出结构或证据引用校验失败异常。"""

    def __init__(self, message: str, *, errors: list[str] | None = None) -> None:
        super().__init__(422, "SUMMARY_VALIDATION_FAILED", message)
        self.failure_category = "validation_error"
        self.errors = errors or [message]


def _extract_json_text(raw_text: str) -> str:
    stripped = raw_text.strip()
    if not stripped:
        raise SummaryValidationError("模型返回空内容，无法解析结构化摘要")
    match = _CODE_FENCE_RE.match(stripped)
    if match:
        return match.group(1).strip()
    return stripped


def _check_evidence_ids(
    field_name: str,
    idx: int,
    evidence_ids: list[str],
    allowed_evidence_map: dict[str, dict[str, Any]],
    *,
    require_non_empty: bool,
    errors: list[str],
    cited_ids: set[str],
) -> None:
    if require_non_empty and not evidence_ids:
        errors.append(f"{field_name}[{idx}] 缺少必填的证据引用 evidence_ids")
        return
    for eid in evidence_ids:
        if eid not in allowed_evidence_map:
            errors.append(f"{field_name}[{idx}] 引用了未授权或伪造的证据编号：{eid}")
        else:
            cited_ids.add(eid)


def _validate_all_citations(
    payload: SummaryPayload,
    allowed_evidence_map: dict[str, dict[str, Any]],
) -> tuple[list[str], set[str]]:
    errors: list[str] = []
    cited_ids: set[str] = set()

    factual_groups: list[tuple[str, list[Any]]] = [
        ("abstract_clauses", payload.abstract_clauses),
        ("source_facts", payload.source_facts),
        ("source_rules", payload.source_rules),
        ("source_constraints", payload.source_constraints),
        ("terms", payload.terms),
        ("stated_flows", payload.stated_flows),
    ]
    for group_name, items in factual_groups:
        for idx, item in enumerate(items):
            _check_evidence_ids(
                group_name,
                idx,
                item.evidence_ids,
                allowed_evidence_map,
                require_non_empty=True,
                errors=errors,
                cited_ids=cited_ids,
            )

    for idx, suggestion in enumerate(payload.test_suggestions):
        if suggestion.kind != "inference":
            errors.append(f"test_suggestions[{idx}] 必须显式标注 kind='inference'")
        _check_evidence_ids(
            "test_suggestions",
            idx,
            suggestion.evidence_ids,
            allowed_evidence_map,
            require_non_empty=False,
            errors=errors,
            cited_ids=cited_ids,
        )

    for idx, conflict in enumerate(payload.conflicts):
        _check_evidence_ids(
            "conflicts.a",
            idx,
            conflict.evidence_ids_a,
            allowed_evidence_map,
            require_non_empty=True,
            errors=errors,
            cited_ids=cited_ids,
        )
        _check_evidence_ids(
            "conflicts.b",
            idx,
            conflict.evidence_ids_b,
            allowed_evidence_map,
            require_non_empty=True,
            errors=errors,
            cited_ids=cited_ids,
        )

    return errors, cited_ids


def _check_anchor_integrity(verified_anchors: dict[str, dict[str, Any]]) -> list[str]:
    """校验已引用锚点的坐标系、块相对偏移范围与精确摘录哈希一致性。"""
    warnings: list[str] = []
    for eid, anchor in verified_anchors.items():
        coord = str(anchor.get("coord_system") or "")
        if coord != CANONICAL_COORD_SYSTEM:
            warnings.append(f"证据 {eid} 坐标系非 {CANONICAL_COORD_SYSTEM}：{coord}")
        start_off = anchor.get("start_offset", 0)
        end_off = anchor.get("end_offset", 0)
        if not isinstance(start_off, int) or not isinstance(end_off, int) or start_off < 0 or end_off < start_off:
            warnings.append(f"证据 {eid} 偏移范围非法：[{start_off}, {end_off}]")
            continue
        excerpt = str(anchor.get("excerpt") or "")
        expected_hash = str(anchor.get("excerpt_hash") or "").strip()
        if excerpt and expected_hash and len(excerpt) == (end_off - start_off):
            if compute_excerpt_hash(excerpt) != expected_hash:
                warnings.append(f"证据 {eid} 原文摘录哈希与偏移片段不匹配")
    return warnings


def _collect_cited_claims(payload: SummaryPayload) -> list[tuple[str, str, list[str]]]:
    """汇总全部需要执行确定性落地核验的引证断言 `(label, claim_text, evidence_ids)`。"""
    claims: list[tuple[str, str, list[str]]] = []
    for group_name, items in (
        ("abstract_clauses", payload.abstract_clauses),
        ("source_facts", payload.source_facts),
        ("source_rules", payload.source_rules),
        ("source_constraints", payload.source_constraints),
    ):
        for idx, item in enumerate(items):
            claims.append((f"{group_name}[{idx}]", item.text, item.evidence_ids))
    for idx, term in enumerate(payload.terms):
        claims.append((f"terms[{idx}]", f"{term.term}：{term.definition}", term.evidence_ids))
    for idx, flow in enumerate(payload.stated_flows):
        claims.append((f"stated_flows[{idx}]", f"{flow.name} {' '.join(flow.steps)}", flow.evidence_ids))
    return claims


def _best_matching_sentence(claim_text: str, source_text: str) -> str:
    clauses = [m.group(0).strip() for m in _CLAUSE_SPLIT_RE.finditer(source_text) if m.group(0).strip()]
    if len(clauses) <= 1:
        return source_text
    claim_chars = {ch for ch in claim_text if not ch.isspace()}
    return max(clauses, key=lambda clause: len(claim_chars & {ch for ch in clause if not ch.isspace()}))


def _check_claim_grounding(
    label: str,
    claim_text: str,
    source_excerpt: str,
) -> tuple[list[str], list[str]]:
    """对单条断言执行数字保留与否定极性一致性检查。"""
    numeric_warns: list[str] = []
    negation_warns: list[str] = []

    claim_numbers = _NUMBER_RE.findall(claim_text)
    if claim_numbers:
        source_numbers = set(_NUMBER_RE.findall(source_excerpt))
        missing_nums = [n for n in claim_numbers if n not in source_numbers]
        if missing_nums:
            numeric_warns.append(f"{label} 包含原文摘录中未出现的数值：{', '.join(missing_nums)}")

    claim_has_neg = bool(_NEGATION_RE.search(claim_text))
    source_has_neg = bool(_NEGATION_RE.search(source_excerpt))
    if claim_has_neg and not source_has_neg:
        negation_warns.append(f"{label} 引入了原文未出现的否定/禁止表述")
    elif source_has_neg and not claim_has_neg:
        matched_sent = _best_matching_sentence(claim_text, source_excerpt)
        if _NEGATION_RE.search(matched_sent):
            negation_warns.append(f"{label} 遗漏或反转了原文中的否定/禁止约束")

    return numeric_warns, negation_warns


def _run_deterministic_grounding_checks(
    payload: SummaryPayload,
    verified_anchors: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], list[str], bool]:
    """执行确定性引证落地核验，返回 `(grounding_checks, all_warnings, anchor_ok)`。"""
    anchor_warns = _check_anchor_integrity(verified_anchors)
    numeric_warns: list[str] = []
    negation_warns: list[str] = []
    checked_claims = 0

    for label, claim_text, eids in _collect_cited_claims(payload):
        excerpts = [str(verified_anchors[eid].get("excerpt") or "") for eid in eids if eid in verified_anchors]
        combined_source = "\n".join(e for e in excerpts if e)
        if not combined_source:
            continue
        checked_claims += 1
        num_w, neg_w = _check_claim_grounding(label, claim_text, combined_source)
        numeric_warns.extend(num_w)
        negation_warns.extend(neg_w)

    all_warnings = [*anchor_warns, *numeric_warns, *negation_warns]
    checks = {
        "method": "deterministic_lexical_v1",
        "claims_semantic_entailment": False,
        "has_abstract_clauses": bool(payload.abstract_clauses),
        "anchor_integrity_ok": not anchor_warns,
        "numeric_preservation_ok": not numeric_warns,
        "negation_preservation_ok": not negation_warns,
        "conflicts_count": len(payload.conflicts),
        "checked_claims_count": checked_claims,
        "warnings": all_warnings,
    }
    return checks, all_warnings, not anchor_warns


def _resolve_verification_status(
    *,
    is_extractive_fallback: bool,
    has_abstract_clauses: bool,
    anchor_ok: bool,
    warnings: list[str],
) -> str:
    if is_extractive_fallback or not anchor_ok:
        return "unverified"
    if has_abstract_clauses and not warnings:
        return "grounding_checked"
    return "structurally_valid"


def validate_summary_output(
    raw_text: str,
    allowed_evidence_map: dict[str, dict[str, Any]],
    *,
    coverage_processed: int,
    coverage_total: int,
    failed_units: list[str] | None = None,
    is_extractive_fallback: bool = False,
) -> SummaryPayload:
    """严格解析并校验模型原始输出，返回含可信证据锚点与确定性校验结果的 `SummaryPayload`。"""
    raw_bytes = raw_text.encode("utf-8")
    if len(raw_bytes) > MAX_RAW_PAYLOAD_BYTES:
        raise SummaryValidationError(
            f"摘要输出体积超限（{len(raw_bytes)} 字节，上限 {MAX_RAW_PAYLOAD_BYTES} 字节）"
        )

    json_text = _extract_json_text(raw_text)
    try:
        parsed = json.loads(json_text)
    except ValueError as exc:
        raise SummaryValidationError("摘要输出不是合法 JSON 格式") from exc

    if not isinstance(parsed, dict):
        raise SummaryValidationError("摘要输出顶层必须是 JSON 对象")

    if parsed.get("schema_version") not in (1, 2):
        raise SummaryValidationError(f"不支持的摘要 schema_version：{parsed.get('schema_version')!r}")

    # 覆盖系统可信元信息，防止模型伪造覆盖度、兜底标记或自声明验证状态
    failed_list = list(failed_units or [])
    parsed["is_extractive_fallback"] = bool(is_extractive_fallback)
    parsed["verification_status"] = "unverified"
    parsed["grounding_checks"] = {}
    parsed["coverage"] = CoverageInfo(
        processed=max(0, int(coverage_processed)),
        total=max(0, int(coverage_total)),
        is_partial=bool(failed_list) or (0 < coverage_processed < coverage_total),
        failed_units=failed_list,
    ).model_dump()
    parsed["evidence_anchors"] = {}

    try:
        payload = SummaryPayload.model_validate(parsed)
    except ValidationError as exc:
        detail_msgs = [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:8]]
        raise SummaryValidationError(
            "摘要载荷不符合摘要载荷契约：" + "；".join(detail_msgs),
            errors=detail_msgs,
        ) from exc

    citation_errors, cited_ids = _validate_all_citations(payload, allowed_evidence_map)
    if citation_errors:
        raise SummaryValidationError(
            "摘要证据引用校验未通过：" + "；".join(citation_errors[:6]),
            errors=citation_errors,
        )

    verified_anchors = {eid: dict(allowed_evidence_map[eid]) for eid in sorted(cited_ids)}
    grounding_checks, warnings, anchor_ok = _run_deterministic_grounding_checks(payload, verified_anchors)
    verification_status = _resolve_verification_status(
        is_extractive_fallback=bool(is_extractive_fallback),
        has_abstract_clauses=bool(payload.abstract_clauses),
        anchor_ok=anchor_ok,
        warnings=warnings,
    )
    return payload.model_copy(
        update={
            "evidence_anchors": verified_anchors,
            "verification_status": verification_status,
            "grounding_checks": grounding_checks,
        }
    )
