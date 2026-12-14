"""知识中心摘要结构化校验器（Schema、伪造证据锚点与超长载荷）单元测试。"""
from __future__ import annotations

import json

import pytest

from app.modules.knowledge.summaries.validator import (
    MAX_RAW_PAYLOAD_BYTES,
    SummaryValidationError,
    validate_summary_output,
)


def test_validator_rejects_invented_anchors_and_malformed_payloads() -> None:
    """校验器必须拒绝伪造证据编号、缺失引用的事实条目、非法 JSON 与超长载荷。"""
    allowed = {
        "e1": {
            "evidence_id": "e1",
            "document_id": 1,
            "document_version": 1,
            "content_hash": "h1",
            "projection_revision": "proj:v1",
            "section_id": 10,
            "block_id": "b-0",
            "start_offset": 0,
            "end_offset": 12,
            "coord_system": "unicode_codepoint_v1",
            "page_number": 1,
            "excerpt_hash": "eh1",
            "chunk_ids": [],
        }
    }

    with pytest.raises(SummaryValidationError, match="不是合法 JSON"):
        validate_summary_output("{bad json", allowed, coverage_processed=1, coverage_total=1)

    with pytest.raises(SummaryValidationError, match="体积超限"):
        validate_summary_output("x" * (MAX_RAW_PAYLOAD_BYTES + 10), allowed, coverage_processed=1, coverage_total=1)

    invented = json.dumps(
        {
            "schema_version": 1,
            "abstract": "订单摘要",
            "source_facts": [{"text": "单次下单不超过99件", "evidence_ids": ["e999"]}],
        },
        ensure_ascii=False,
    )
    with pytest.raises(SummaryValidationError, match="未授权或伪造的证据编号"):
        validate_summary_output(invented, allowed, coverage_processed=1, coverage_total=1)

    missing_citation = json.dumps(
        {
            "schema_version": 1,
            "abstract": "订单摘要",
            "source_rules": [{"text": "必须校验库存", "evidence_ids": []}],
        },
        ensure_ascii=False,
    )
    with pytest.raises(SummaryValidationError, match="缺少必填的证据引用"):
        validate_summary_output(missing_citation, allowed, coverage_processed=1, coverage_total=1)

    valid = json.dumps(
        {
            "schema_version": 1,
            "abstract": "订单规则摘要",
            "source_facts": [{"text": "单次下单不超过99件", "evidence_ids": ["e1"]}],
            "test_suggestions": [
                {"kind": "inference", "title": "边界值99与100测试", "rationale": "验证上限约束", "evidence_ids": ["e1"]}
            ],
        },
        ensure_ascii=False,
    )
    parsed = validate_summary_output(valid, allowed, coverage_processed=1, coverage_total=1)
    assert parsed.schema_version == 1
    assert parsed.is_extractive_fallback is False
    assert list(parsed.evidence_anchors.keys()) == ["e1"]
    assert parsed.test_suggestions[0].kind == "inference"
