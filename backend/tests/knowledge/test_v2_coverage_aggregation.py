"""知识中心 V2 加固测试：全量有界分区、诚实覆盖度传播与全范围聚合契约（AC06~AC09）。"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.database import SessionLocal
from app.core.errors import AppError
from app.modules.knowledge.model_lookup import ModelConfigRecord
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSection, KnowledgeSummary
from app.modules.knowledge.summaries.budget import estimate_text_tokens
from app.modules.knowledge.summaries.engine import (
    summarize_aggregate,
    summarize_document,
    summarize_section,
)
from app.modules.knowledge.summaries.extractor import compute_excerpt_hash
from app.modules.knowledge.summaries.manifest import (
    build_scope_preview_snapshot,
    canonicalize_scope_key,
    compute_live_manifest_hash,
    load_reusable_document_payloads,
    resolve_scope_plan,
)
from app.modules.knowledge.summaries.model_binding import SummaryLLMError, SummaryModelBinding
from app.modules.knowledge.summaries.partitioner import (
    build_section_partitions,
    reduce_partition_payloads,
)
from app.modules.knowledge.summaries.schemas import (
    CitedFactItem,
    SummaryJobPreviewRequest,
    SummaryPayload,
)
from app.modules.projects.models import Project
from app.modules.system.models import Organization

_EID_RE = re.compile(r"\[evidence_id=(ev2:[0-9a-f]{32})\]")


def _dummy_binding() -> SummaryModelBinding:
    cfg = ModelConfigRecord(
        id=99, organization_id=1, name="测试对话模型", provider="test_double",
        model_kind="chat", base_url="https://llm.example.test/v1", model_id="chat-v2",
        encrypted_api_key="", timeout_seconds=30, max_retries=0, is_active=True,
        extra_headers={}, context_window=32000, max_tokens=2048,
        capability_probe_json={}, is_default=True,
    )
    return SummaryModelBinding(available=True, source="override", config=cfg, fingerprint="chat:testv2")


def _make_citation_echo_adapter(
    *,
    seen_prompts: list[str] | None = None,
    fail_on_substring: str | None = None,
    sentinel: str | None = None,
) -> Any:
    """确定性适配器：从提示词中提取真实 `ev2:` 编号，并可选携带尾部哨兵或按条件故障。"""

    def _adapter(_b: SummaryModelBinding, _sys: str, usr: str, _mt: int, _to: float) -> tuple[str, dict[str, Any]]:
        if seen_prompts is not None:
            seen_prompts.append(usr)
        if fail_on_substring and fail_on_substring in usr:
            raise SummaryLLMError("模拟分片调用超时", failure_category="timeout")
        eids = list(dict.fromkeys(_EID_RE.findall(usr)))
        first_eid = eids[0] if eids else ""
        tail_eid = eids[-1] if eids else first_eid
        facts = [{"text": "原文记录了核心业务规则。", "evidence_ids": [first_eid]}] if first_eid else []
        if sentinel and sentinel in usr and tail_eid:
            facts.append({"text": f"尾部哨兵条款：{sentinel}", "evidence_ids": [tail_eid]})
        body = {
            "schema_version": 2,
            "abstract": f"已覆盖尾部哨兵 {sentinel}" if (sentinel and sentinel in usr) else "分片结构化摘要",
            "abstract_clauses": facts[:1],
            "source_facts": facts,
        }
        return json.dumps(body, ensure_ascii=False), {"prompt_tokens": 100, "completion_tokens": 40, "total_tokens": 140}

    return _adapter


def _seed_kb_project(db: Any, *, slug: str, doc_count: int = 2) -> dict[str, Any]:
    org = Organization(name=f"测试组织-{slug}", slug=slug)
    db.add(org)
    db.flush()
    project = Project(organization_id=org.id, name=f"项目-{slug}", key=f"K{org.id}")
    db.add(project)
    db.flush()
    kb1 = KnowledgeBase(project_id=project.id, name="主知识库", category="requirement")
    kb2 = KnowledgeBase(project_id=project.id, name="隔离知识库", category="tech_doc")
    db.add_all([kb1, kb2])
    db.flush()

    docs: list[KnowledgeDocument] = []
    for idx in range(1, doc_count + 1):
        body = f"文档 {idx} 核心规则：单次操作不得超过 {idx + 10} 次。"
        docs.append(
            KnowledgeDocument(
                project_id=project.id,
                knowledge_base_id=kb1.id,
                title=f"业务规则文档-{idx:03d}",
                category="requirement" if idx % 2 == 1 else "api_doc",
                content=body,
                content_hash=hashlib.sha256(body.encode("utf-8")).hexdigest(),
                current_version=1,
            )
        )
    db.add_all(docs)
    db.flush()
    db.commit()
    return {"org_id": org.id, "project_id": project.id, "kb1_id": kb1.id, "kb2_id": kb2.id, "doc_ids": [d.id for d in docs]}


def test_ac06_full_partition_coverage_65k_section_and_30k_oversized_block() -> None:
    """AC06：65,000 字符章节与 30,000 字符超大单块全量切分、零超窗、尾部哨兵完整落地且支持断点续跑。"""
    sentinel = "TAIL_SENTINEL_9981"
    # 构造 35,000 字符多块前缀 + 30,000 字符单个超大块（尾部包含唯一哨兵）= 65,000+ 字符
    prefix_blocks = [
        {"block_id": f"b-{i}", "text": f"段落 {i}：" + ("业务规则校验说明。" * 380), "page_number": i + 1, "chunk_ids": [i]}
        for i in range(10)
    ]
    oversized_text = ("超大块正文条款需要完整保留。" * 2300) + f" 最终强制约束：{sentinel}。"
    assert len(oversized_text) >= 30_000
    all_blocks = [*prefix_blocks, {"block_id": "b-oversized", "text": oversized_text, "page_number": 99, "chunk_ids": [99]}]
    expected_total_chars = sum(len(b["text"]) for b in all_blocks)
    assert expected_total_chars >= 65_000

    # 1. 验证分区确定性、无重叠块相对坐标、精确 excerpt_hash 与严格 Token 上限
    max_in_tokens = 4_000
    parts_a = build_section_partitions(
        all_blocks, document_id=10, document_version=2, content_hash="ch-65k",
        projection_revision="proj:v2", section_id=501, project_id=7, max_input_tokens=max_in_tokens,
    )
    parts_b = build_section_partitions(
        all_blocks, document_id=10, document_version=2, content_hash="ch-65k",
        projection_revision="proj:v2", section_id=501, project_id=7, max_input_tokens=max_in_tokens,
    )
    assert len(parts_a) > 10
    assert [p.partition_id for p in parts_a] == [p.partition_id for p in parts_b]
    assert all(p.partition_id.startswith("part:") for p in parts_a)
    assert sum(p.char_count for p in parts_a) == expected_total_chars

    oversized_spans = [e for p in parts_a for e in p.entries if e["block_id"] == "b-oversized"]
    assert len(oversized_spans) >= 4
    cursor = 0
    for span in oversized_spans:
        assert span["start_offset"] == cursor
        assert span["end_offset"] > span["start_offset"]
        raw_slice = oversized_text[span["start_offset"] : span["end_offset"]]
        assert span["excerpt"] == raw_slice
        assert span["excerpt_hash"] == compute_excerpt_hash(raw_slice)
        assert span["evidence_id"].startswith("ev2:")
        cursor = span["end_offset"]
    assert cursor == len(oversized_text)
    assert sentinel in oversized_spans[-1]["excerpt"]

    # 2. 端到端执行 summarize_section：零超窗、尾部哨兵进入证据锚点、100% 字符覆盖
    doc = SimpleNamespace(id=10, project_id=7, title="超长规格文档", category="requirement", current_version=2, content_hash="ch-65k")
    sec = SimpleNamespace(
        id=501, project_id=7, document_version=2, projection_revision="proj:v2", section_key="s-long",
        title="超长全量章节", ordinal=1, heading_path="规格 / 全量", page_start=1,
        normalized_text="", blocks_json=all_blocks, source_content_hash="ch-65k",
    )
    seen_prompts: list[str] = []
    checkpoints: dict[str, dict[str, Any]] = {}
    res = summarize_section(
        sec, doc, _dummy_binding(),
        llm_adapter=_make_citation_echo_adapter(seen_prompts=seen_prompts, sentinel=sentinel),
        allow_extractive_fallback=False,
        max_input_tokens=max_in_tokens,
        on_partition_done=lambda pid, data: checkpoints.__setitem__(pid, data),
    )
    assert res.status == "ready"
    assert res.payload is not None
    assert res.payload.coverage.source_chars_total == expected_total_chars
    assert res.payload.coverage.source_chars_processed == expected_total_chars
    assert res.payload.coverage.processed_units == len(parts_a)
    assert res.payload.coverage.total_units == len(parts_a)
    assert res.payload.coverage.is_partial is False
    assert any(sentinel in p for p in seen_prompts)
    assert any(sentinel in str(a.get("excerpt", "")) for a in res.payload.evidence_anchors.values())
    # 验证每个分片请求均未超过 max_input_tokens 上限
    for prompt in seen_prompts[: len(parts_a)]:
        assert estimate_text_tokens(prompt) <= max_in_tokens

    # 3. 验证 checkpoint_map 断点续跑不再重调已完成分区，且有界扇入归并无碰撞
    assert len(checkpoints) == len(parts_a)
    resume_prompts: list[str] = []
    resumed = summarize_section(
        sec, doc, _dummy_binding(),
        llm_adapter=_make_citation_echo_adapter(seen_prompts=resume_prompts, sentinel=sentinel),
        allow_extractive_fallback=False,
        max_input_tokens=max_in_tokens,
        checkpoint_map=checkpoints,
    )
    assert resumed.status == "ready"
    # 仅触发综合归并调用，Map 阶段的分区调用全部命中检查点被跳过
    assert len(resume_prompts) < len(parts_a)

    # 4. 验证 reduce_partition_payloads 分层有界归并（fan_in=6）
    part_models = [SummaryPayload.model_validate(checkpoints[p.partition_id]) for p in parts_a]
    reduced = reduce_partition_payloads("超长全量章节", part_models, fan_in=6, source_chars_total=expected_total_chars, source_chars_processed=expected_total_chars)
    assert reduced.coverage.total_units == len(parts_a)
    assert reduced.coverage.processed_units == len(parts_a)
    assert all(eid.startswith("ev2:") for eid in reduced.evidence_anchors)


def test_ac07_partial_failure_propagation_zero_processed_and_strict_no_fallback() -> None:
    """AC07：分片部分失败向上传播至文档级；0 覆盖恒为 failed；allow_extractive_fallback=False 严禁静默回退。"""
    doc = SimpleNamespace(id=20, project_id=7, title="支付文档", category="requirement", current_version=1, content_hash="ch-20")
    block_ok = {"block_id": "b-ok", "text": "正常分支：订单金额必须大于 0 元。" * 90, "page_number": 1, "chunk_ids": []}
    block_fail = {"block_id": "b-fail", "text": "FAULT_TRIGGER_BLOCK " + ("故障分支：超时自动回滚。" * 90), "page_number": 2, "chunk_ids": []}
    sec1 = SimpleNamespace(
        id=601, project_id=7, document_version=1, projection_revision="proj:v1", section_key="s-multi",
        title="多分区章节", ordinal=1, heading_path="支付 / 多分区", page_start=1,
        normalized_text="", blocks_json=[block_ok, block_fail], source_content_hash="ch-20",
    )
    sec2 = SimpleNamespace(
        id=602, project_id=7, document_version=1, projection_revision="proj:v1", section_key="s-clean",
        title="正常章节", ordinal=2, heading_path="支付 / 正常", page_start=3,
        normalized_text="", blocks_json=[{"block_id": "b-clean", "text": "退款必须在 24 小时内原路退回。", "page_number": 3, "chunk_ids": []}],
        source_content_hash="ch-20",
    )

    # 1. 章节内部分分区失败 -> is_partial=True, failed_units_count=1, status="partial"
    sec_res = summarize_section(
        sec1, doc, _dummy_binding(),
        llm_adapter=_make_citation_echo_adapter(fail_on_substring="FAULT_TRIGGER_BLOCK"),
        allow_extractive_fallback=False,
        max_input_tokens=3_000,
    )
    assert sec_res.status == "partial"
    assert sec_res.payload is not None
    assert sec_res.payload.coverage.is_partial is True
    assert sec_res.payload.coverage.failed_units_count == 1
    assert sec_res.payload.coverage.source_chars_processed < sec_res.payload.coverage.source_chars_total

    # 2. 向上传播至文档级 -> 文档级也必须是 partial 且携带 failed_units_count >= 1
    doc_res = summarize_document(
        doc, [sec1, sec2], _dummy_binding(),
        llm_adapter=_make_citation_echo_adapter(fail_on_substring="FAULT_TRIGGER_BLOCK"),
        allow_extractive_fallback=False,
        max_input_tokens=3_000,
    )
    assert doc_res.status == "partial"
    assert doc_res.payload is not None
    assert doc_res.payload.coverage.is_partial is True
    assert doc_res.payload.coverage.failed_units_count == 1
    assert doc_res.payload.coverage.source_chars_processed < doc_res.payload.coverage.source_chars_total

    # 3. 全部处理失败（processed_units == 0）-> 必须返回 failed，绝不返回 ready
    all_fail = summarize_section(
        sec2, doc, _dummy_binding(),
        llm_adapter=_make_citation_echo_adapter(fail_on_substring="退款"),
        allow_extractive_fallback=False,
    )
    assert all_fail.status == "failed"
    assert all_fail.coverage_processed == 0
    assert all_fail.coverage_total == 1
    assert all_fail.payload is None

    # 4. 模型不可用且 allow_extractive_fallback=False -> 必须显式失败，严禁静默回退
    unavail = SummaryModelBinding(available=False, source="unavailable", unavailable_reason="未配置对话模型")
    no_fb = summarize_section(sec2, doc, unavail, allow_extractive_fallback=False)
    assert no_fb.status == "failed"
    assert no_fb.failure_category == "model_unavailable"
    assert no_fb.payload is None


def test_ac08_305_doc_kb_full_scope_denominator_vs_batch_cap() -> None:
    """AC08：305 篇文档知识库在 batch_size=20 时如实汇报 305/20/285 与 continuation_available=True。"""
    with SessionLocal() as db:
        seeded = _seed_kb_project(db, slug="ac08-305-kb", doc_count=305)
        req = SummaryJobPreviewRequest(scope_type="base", knowledge_base_id=seeded["kb1_id"], max_batch_documents=20)
        plan = resolve_scope_plan(db, seeded["project_id"], req)
        snap = build_scope_preview_snapshot(plan)

        assert plan.total_authorized == 305
        assert plan.selected_count == 20
        assert plan.remaining_count == 285
        assert plan.batch_size == 20
        assert plan.scope_mode == "full_scope"
        assert plan.continuation_available is True
        assert len(plan.docs) == 20
        assert len(plan.all_members) == 305
        assert snap["total_authorized"] == 305
        assert snap["selected_count"] == 20
        assert snap["remaining_count"] == 285
        assert snap["continuation_available"] is True

    # 验证 summarize_aggregate 绝不将 20/305 标为 100% ready
    sample_payloads = [
        SummaryPayload(
            schema_version=2,
            abstract=f"文档 {i} 摘要",
            abstract_clauses=[CitedFactItem(text=f"事实 {i}", evidence_ids=[f"ev2:{i:032x}"])],
            source_facts=[CitedFactItem(text=f"事实 {i}", evidence_ids=[f"ev2:{i:032x}"])],
            evidence_anchors={
                f"ev2:{i:032x}": {
                    "evidence_id": f"ev2:{i:032x}", "document_id": i, "document_version": 1,
                    "content_hash": f"h{i}", "projection_revision": "p1", "section_id": i,
                    "block_id": "b-0", "start_offset": 0, "end_offset": 4,
                    "coord_system": "unicode_codepoint_v1", "excerpt_hash": compute_excerpt_hash(f"事实 {i}"),
                    "excerpt": f"事实 {i}",
                }
            },
        )
        for i in range(1, 21)
    ]
    agg_res = summarize_aggregate(
        scope_type="base", scope_title="305 文档知识库", doc_payloads=sample_payloads,
        total_documents=305, failed_units=[], binding=_dummy_binding(),
        llm_adapter=_make_citation_echo_adapter(), allow_extractive_fallback=False,
    )
    assert agg_res.status == "partial"
    assert agg_res.payload is not None
    assert agg_res.payload.coverage.is_partial is True
    assert agg_res.payload.coverage.processed_units == 20
    assert agg_res.payload.coverage.total_units == 305
    assert agg_res.payload.coverage.pending_units == 285


def test_ac09_manifest_invalidation_scope_mismatch_canonical_key_and_child_reuse_guard() -> None:
    """AC09：成员增删改类刷新全量清单哈希、跨库归属 422、scope_key 抗别名伪造、拒绝复用已驳回子摘要。"""
    with SessionLocal() as db:
        seeded = _seed_kb_project(db, slug="ac09-guard-kb", doc_count=25)
        project_id, kb1_id, kb2_id = seeded["project_id"], seeded["kb1_id"], seeded["kb2_id"]
        tail_doc_id = seeded["doc_ids"][-1]  # 第 25 篇（超出单批 20 篇上限）

        # 1. 基线全量清单哈希（batch=20, total=25）
        req_base = SummaryJobPreviewRequest(scope_type="base", knowledge_base_id=kb1_id, max_batch_documents=20)
        plan_v1 = resolve_scope_plan(db, project_id, req_base)
        hash_v1 = plan_v1.full_manifest_hash

        # 持久化一条 base 摘要用于测试 compute_live_manifest_hash 实时漂移检测
        base_summary = KnowledgeSummary(
            project_id=project_id, knowledge_base_id=kb1_id, scope_type="base", scope_key=plan_v1.scope_key,
            revision_number=1, is_current=True, input_manifest_hash=hash_v1,
            source_manifest_json=plan_v1.full_manifest, generation_status="ready", review_status="not_reviewed",
        )
        db.add(base_summary)
        db.flush()

        # 2. 变更第 25 篇（批外成员）分类 -> 全量 input_manifest_hash 与 live hash 必须立即变化
        tail_doc = db.get(KnowledgeDocument, tail_doc_id)
        assert tail_doc is not None
        tail_doc.category = "defect"
        db.flush()
        hash_after_recat = resolve_scope_plan(db, project_id, req_base).full_manifest_hash
        live_after_recat, _ = compute_live_manifest_hash(db, base_summary)
        assert hash_after_recat != hash_v1
        assert live_after_recat == hash_after_recat

        # 3. 新增第 26 篇文档 -> 全量哈希再次变化
        extra_doc = KnowledgeDocument(
            project_id=project_id, knowledge_base_id=kb1_id, title="新增成员文档", category="requirement",
            content="新增成员规则", content_hash=compute_excerpt_hash("新增成员规则"), current_version=1,
        )
        db.add(extra_doc)
        db.flush()
        hash_after_add = resolve_scope_plan(db, project_id, req_base).full_manifest_hash
        assert hash_after_add != hash_after_recat

        # 4. 软删除第 25 篇文档 -> 全量哈希再次变化
        tail_doc.deleted_at = datetime.now(UTC)
        db.flush()
        hash_after_del = resolve_scope_plan(db, project_id, req_base).full_manifest_hash
        assert hash_after_del != hash_after_add

        # 5. 跨库归属不匹配 -> 抛出 422 SCOPE_MISMATCH
        first_doc = db.get(KnowledgeDocument, seeded["doc_ids"][0])
        assert first_doc is not None
        with pytest.raises(AppError) as doc_mismatch:
            resolve_scope_plan(
                db, project_id,
                SummaryJobPreviewRequest(scope_type="document", knowledge_base_id=kb2_id, document_id=first_doc.id),
            )
        assert doc_mismatch.value.status_code == 422
        assert doc_mismatch.value.code == "SCOPE_MISMATCH"

        sec = KnowledgeSection(
            project_id=project_id, knowledge_base_id=kb1_id, document_id=first_doc.id, document_version=1,
            projection_revision="proj:v1", section_key="s1", title="章节1", ordinal=1, heading_path="1",
            normalized_text="正文", blocks_json=[], content_hash="h", source_content_hash=first_doc.content_hash, is_active=True,
        )
        db.add(sec)
        db.flush()
        with pytest.raises(AppError) as sec_mismatch:
            resolve_scope_plan(
                db, project_id,
                SummaryJobPreviewRequest(scope_type="section", knowledge_base_id=kb2_id, section_id=sec.id),
            )
        assert sec_mismatch.value.status_code == 422
        assert sec_mismatch.value.code == "SCOPE_MISMATCH"

        # 6. canonical scope_key 严格由 (kb_id, category, filter_digest) 决定，不受伪造 topic_key 污染
        plan_t1 = resolve_scope_plan(
            db, project_id,
            SummaryJobPreviewRequest(scope_type="topic", knowledge_base_id=kb1_id, category="requirement", topic_key="spoofed"),
        )
        plan_t2 = resolve_scope_plan(
            db, project_id,
            SummaryJobPreviewRequest(scope_type="topic", knowledge_base_id=kb1_id, category="api_doc", topic_key="spoofed"),
        )
        plan_t1_same = resolve_scope_plan(
            db, project_id,
            SummaryJobPreviewRequest(scope_type="topic", knowledge_base_id=kb1_id, category="requirement", topic_key="other"),
        )
        assert plan_t1.scope_key != plan_t2.scope_key
        assert plan_t1.scope_key == plan_t1_same.scope_key
        assert plan_t1.scope_key == canonicalize_scope_key("topic", kb_id=kb1_id, category="requirement")

        # 7. 子级文档摘要复用守卫：拒绝复用 rejected / stale / ambiguous_legacy 子摘要
        d_ok, d_rej, d_legacy = (
            db.get(KnowledgeDocument, seeded["doc_ids"][0]),
            db.get(KnowledgeDocument, seeded["doc_ids"][1]),
            db.get(KnowledgeDocument, seeded["doc_ids"][2]),
        )
        assert d_ok and d_rej and d_legacy
        valid_json = SummaryPayload(schema_version=2, abstract="有效子摘要").model_dump(mode="json")
        db.add_all([
            KnowledgeSummary(
                project_id=project_id, knowledge_base_id=kb1_id, scope_type="document", scope_key=f"doc:{d_ok.id}:v1",
                document_id=d_ok.id, document_version=1, revision_number=1, is_current=True,
                input_manifest_hash="h-ok", source_manifest_json={"documents": [{"document_id": d_ok.id}]},
                generation_status="ready", review_status="approved", verification_status="grounding_checked",
                summary_json=valid_json,
            ),
            KnowledgeSummary(
                project_id=project_id, knowledge_base_id=kb1_id, scope_type="document", scope_key=f"doc:{d_rej.id}:v1",
                document_id=d_rej.id, document_version=1, revision_number=1, is_current=True,
                input_manifest_hash="h-rej", source_manifest_json={"documents": [{"document_id": d_rej.id}]},
                generation_status="ready", review_status="rejected", verification_status="grounding_checked",
                summary_json=valid_json,
            ),
            KnowledgeSummary(
                project_id=project_id, knowledge_base_id=kb1_id, scope_type="document", scope_key=f"doc:{d_legacy.id}:v1",
                document_id=d_legacy.id, document_version=1, revision_number=1, is_current=True,
                input_manifest_hash="h-leg", source_manifest_json={"documents": [{"document_id": d_legacy.id}]},
                generation_status="ready", review_status="not_reviewed", verification_status="ambiguous_legacy",
                summary_json=valid_json,
            ),
        ])
        db.commit()

        reusable, failed_units = load_reusable_document_payloads(db, project_id, [d_ok, d_rej, d_legacy])
        assert len(reusable) == 1
        assert failed_units == [f"document:{d_rej.id}", f"document:{d_legacy.id}"]
