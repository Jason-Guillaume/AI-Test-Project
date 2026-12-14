"""摘要结构化载荷（schema_version=1）与证据引用严格校验器。

硬性门禁：
- 拒绝超长载荷、非法 JSON、版本不匹配的响应；
- 拒绝事实条款（facts/rules/constraints/terms/flows）缺失证据引用；
- 拒绝任何不在输入证据清单（allowed_evidence_map）中的伪造或越界 `evidence_id`；
- 强制测试建议（test_suggestions）的 `kind == "inference"`；
- 绝不将校验失败的输出静默标为 `ready`。
"""
from __future__ import annotations

import json
import re
from typing import Any

from pydantic import ValidationError

from app.core.errors import AppError
from app.modules.knowledge.summaries.schemas import CoverageInfo, SummaryPayload

MAX_RAW_PAYLOAD_BYTES = 128 * 1024
_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL)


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

    return errors, cited_ids


def validate_summary_output(
    raw_text: str,
    allowed_evidence_map: dict[str, dict[str, Any]],
    *,
    coverage_processed: int,
    coverage_total: int,
    failed_units: list[str] | None = None,
    is_extractive_fallback: bool = False,
) -> SummaryPayload:
    """严格解析并校验模型原始输出，返回含可信证据锚点映射的 `SummaryPayload`。"""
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

    if parsed.get("schema_version") != 1:
        raise SummaryValidationError(f"不支持的摘要 schema_version：{parsed.get('schema_version')!r}")

    # 覆盖系统可信元信息，防止模型伪造覆盖度或覆盖兜底标记
    failed_list = list(failed_units or [])
    parsed["is_extractive_fallback"] = bool(is_extractive_fallback)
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
            "摘要载荷不符合 schema_version=1 契约：" + "；".join(detail_msgs),
            errors=detail_msgs,
        ) from exc

    citation_errors, cited_ids = _validate_all_citations(payload, allowed_evidence_map)
    if citation_errors:
        raise SummaryValidationError(
            "摘要证据引用校验未通过：" + "；".join(citation_errors[:6]),
            errors=citation_errors,
        )

    verified_anchors = {eid: dict(allowed_evidence_map[eid]) for eid in sorted(cited_ids)}
    return payload.model_copy(update={"evidence_anchors": verified_anchors})
