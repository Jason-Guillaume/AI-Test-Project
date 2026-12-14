"""知识中心 V2 加固（Track A：K01 / K03 / K08）证据标识、生命周期与句级校验测试。"""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from app.core.database import SessionLocal
from app.core.deps import AuthContext
from app.core.security import hash_password
from app.modules.knowledge.document_maintenance import batch_delete_documents, restore_documents
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reader.evidence import resolve_evidence
from app.modules.knowledge.reader_models import KnowledgeSection, KnowledgeSummary
from app.modules.knowledge.summaries.extractor import (
    EvidenceCollisionError,
    build_evidence_manifest_from_section,
    build_extractive_fallback,
    compute_canonical_evidence_id,
    compute_excerpt_hash,
    merge_child_payloads_deterministically,
    merge_evidence_anchors_safely,
    remap_payload_evidence_ids,
)
from app.modules.knowledge.summaries.schemas import CitedFactItem, ConflictItem, SummaryPayload
from app.modules.knowledge.summaries.validator import validate_summary_output
from app.modules.knowledge.summaries.visibility import filter_visible_summaries, is_summary_source_visible
from app.modules.projects.models import Project, ProjectMember
from app.modules.system.models import Organization, OrganizationMember, User
from scripts.repair_legacy_summaries import main as repair_cli_main
from scripts.repair_legacy_summaries import repair_legacy_summaries


def _seed_env(db: Any) -> dict[str, Any]:
    """构建隔离组织、项目、知识库、测试用户与两篇带章节投影的文档。"""
    tag = uuid.uuid4().hex[:8]
    org = Organization(name=f"V2证据组织-{tag}", slug=f"kc-v2-ev-{tag}")
    db.add(org)
    db.flush()
    user = User(
        username=f"kc_v2_u_{tag}", email=f"kc_v2_{tag}@example.com", full_name="证据测试工程师",
        password_hash=hash_password("Pass1234!"), is_active=True, is_admin=False,
    )
    db.add(user)
    db.flush()
    db.add(OrganizationMember(organization_id=org.id, user_id=user.id, role="member"))

    proj = Project(organization_id=org.id, name=f"V2证据项目-{tag}", key=f"KCV{tag[:5].upper()}")
    db.add(proj)
    db.flush()
    db.add(ProjectMember(project_id=proj.id, user_id=user.id, role="tester"))

    kb = KnowledgeBase(project_id=proj.id, name=f"V2知识库-{tag}", category="requirement")
    db.add(kb)
    db.flush()

    c1, c2 = "单次下单数量不得超过 99 件。系统必须校验库存余量。", "支付超时 15 分钟后自动取消订单。"
    doc1 = KnowledgeDocument(
        project_id=proj.id, knowledge_base_id=kb.id, title="订单下单规范", category="requirement",
        content=c1, content_hash=compute_excerpt_hash(c1), current_version=1, index_status="indexed", chunk_count=1,
    )
    doc2 = KnowledgeDocument(
        project_id=proj.id, knowledge_base_id=kb.id, title="订单超时规范", category="requirement",
        content=c2, content_hash=compute_excerpt_hash(c2), current_version=1, index_status="indexed", chunk_count=1,
    )
    db.add_all([doc1, doc2])
    db.flush()

    sec1 = KnowledgeSection(
        project_id=proj.id, knowledge_base_id=kb.id, document_id=doc1.id, document_version=1,
        projection_revision="proj:v1", section_key="s1", title="下单规则", ordinal=1, heading_path="订单 / 下单规则",
        normalized_text=c1,
        blocks_json=[{
            "block_id": "b-0", "text": c1, "start_offset": 0, "end_offset": len(c1),
            "page_number": 1, "excerpt_hash": compute_excerpt_hash(c1),
        }],
        content_hash=compute_excerpt_hash(c1), source_content_hash=doc1.content_hash, is_active=True,
    )
    db.add(sec1)
    db.commit()
    return {
        "project_id": proj.id, "kb_id": kb.id, "doc1_id": doc1.id, "doc2_id": doc2.id, "sec1_id": sec1.id,
        "auth": AuthContext(user_id=user.id, username=user.username, is_admin=False),
    }


def _make_anchor(*, project_id: int = 1, doc_id: int, text: str, evidence_id: str = "e1") -> dict[str, Any]:
    return {
        "evidence_id": evidence_id, "project_id": project_id, "document_id": doc_id, "document_version": 1,
        "content_hash": f"ch-{doc_id}", "projection_revision": "proj:v1", "section_id": doc_id * 10,
        "block_id": "b-0", "start_offset": 0, "end_offset": len(text), "coord_system": "unicode_codepoint_v1",
        "page_number": 1, "excerpt_hash": compute_excerpt_hash(text), "chunk_ids": [], "excerpt": text,
    }


def test_ac01_canonical_evidence_merge_and_collision_fail_closed() -> None:
    """AC01：两篇文档均含本地 e1 时经模型综合与抽取归并均升级为不同 ev2: 编号，碰撞时 fail-closed。"""
    t1 = "订单提交时必须校验库存余量，单次不得超过 99 件。"
    t2 = "退款审核通过后必须在 24 小时内原路退回。"
    a1 = _make_anchor(project_id=10, doc_id=101, text=t1, evidence_id="e1")
    a2 = _make_anchor(project_id=10, doc_id=202, text=t2, evidence_id="e1")

    cid1, cid2 = compute_canonical_evidence_id(a1), compute_canonical_evidence_id(a2)
    assert cid1.startswith("ev2:") and len(cid1) == 36 and cid2.startswith("ev2:") and cid1 != cid2

    # 1. 模型综合路径：安全归并 + 幂等去重 + 全字段原子重映射
    merged_anchors: dict[str, dict[str, Any]] = {}
    map1 = merge_evidence_anchors_safely(merged_anchors, {"e1": a1})
    map2 = merge_evidence_anchors_safely(merged_anchors, {"e1": a2})
    assert set(merged_anchors.keys()) == {cid1, cid2} and map1["e1"] == cid1 and map2["e1"] == cid2
    assert merge_evidence_anchors_safely(merged_anchors, {"e1": a1})["e1"] == cid1
    assert len(merged_anchors) == 2

    remapped1 = remap_payload_evidence_ids({
        "schema_version": 2, "abstract": "下单摘要",
        "abstract_clauses": [{"text": "单次下单不得超过 99 件。", "evidence_ids": ["e1"]}],
        "source_facts": [{"text": "必须校验库存余量。", "evidence_ids": ["e1"]}],
        "conflicts": [{"statement_a": "A", "evidence_ids_a": ["e1"], "statement_b": "B", "evidence_ids_b": ["e1"]}],
    }, map1)
    assert remapped1["abstract_clauses"][0]["evidence_ids"] == [cid1]
    assert remapped1["source_facts"][0]["evidence_ids"] == [cid1]
    assert remapped1["conflicts"][0]["evidence_ids_a"] == [cid1]
    assert remapped1["conflicts"][0]["evidence_ids_b"] == [cid1]

    synth_raw = json.dumps({
        "schema_version": 2, "abstract": "双文档综合摘要",
        "abstract_clauses": [
            {"text": "单次下单不得超过 99 件。", "evidence_ids": [cid1]},
            {"text": "退款必须在 24 小时内原路退回。", "evidence_ids": [cid2]},
        ],
        "source_facts": [
            {"text": "必须校验库存余量。", "evidence_ids": [cid1]},
            {"text": "退款在 24 小时内原路退回。", "evidence_ids": [cid2]},
        ],
    }, ensure_ascii=False)
    validated = validate_summary_output(synth_raw, merged_anchors, coverage_processed=2, coverage_total=2)
    assert set(validated.evidence_anchors.keys()) == {cid1, cid2}
    assert validated.verification_status == "grounding_checked"

    # 2. 确定性抽取兜底归并路径：两份含本地 e1 的子载荷合并为不同 ev2: 编号且零覆盖
    p1 = SummaryPayload(
        schema_version=1, abstract="文档1",
        abstract_clauses=[CitedFactItem(text="单次不得超过 99 件。", evidence_ids=["e1"])],
        source_constraints=[CitedFactItem(text="单次不得超过 99 件。", evidence_ids=["e1"])],
        conflicts=[ConflictItem(statement_a="规则A", evidence_ids_a=["e1"], statement_b="规则A复核", evidence_ids_b=["e1"])],
        evidence_anchors={"e1": a1},
    )
    p2 = SummaryPayload(
        schema_version=1, abstract="文档2",
        abstract_clauses=[CitedFactItem(text="24 小时内原路退回。", evidence_ids=["e1"])],
        source_rules=[CitedFactItem(text="24 小时内原路退回。", evidence_ids=["e1"])],
        evidence_anchors={"e1": a2},
    )
    merged_fb = merge_child_payloads_deterministically(
        "订单域合集", [p1, p2], coverage_processed=2, coverage_total=2, failed_units=[], is_extractive_fallback=True
    )
    assert set(merged_fb.evidence_anchors.keys()) == {cid1, cid2}
    assert merged_fb.source_constraints[0].evidence_ids == [cid1]
    assert merged_fb.source_rules[0].evidence_ids == [cid2]
    assert merged_fb.conflicts[0].evidence_ids_a == [cid1]
    assert merged_fb.verification_status == "unverified"

    # 3. 强制同 ID 不同锚点碰撞必须 fail-closed 抛出 EvidenceCollisionError
    with pytest.raises(EvidenceCollisionError):
        merge_evidence_anchors_safely({cid1: dict(a1)}, {cid1: a2})


def test_ac02_unicode_codepoint_block_relative_round_trip() -> None:
    """AC02：含 CJK、Emoji 与组合附加符的多块章节在抽取与解析端严格执行块相对码点与 SHA-256 闭环。"""
    blk0_text = "前置段落用于制造非零章节偏移，避免掩盖章节相对偏移缺陷。"
    blk1_text = "前缀🚀e\u0301中文校验。关键规则🔥cafe\u0301不得超过 10 次！"

    with SessionLocal() as db:
        env = _seed_env(db)
        doc = db.get(KnowledgeDocument, env["doc1_id"])
        assert doc is not None
        sec = KnowledgeSection(
            project_id=env["project_id"], knowledge_base_id=env["kb_id"], document_id=doc.id, document_version=1,
            projection_revision="proj:unicode-v1", section_key="s-unicode", title="Unicode 边界测试",
            ordinal=9, heading_path="测试 / Unicode", normalized_text=f"{blk0_text}\n\n{blk1_text}",
            blocks_json=[
                {"block_id": "b-0", "text": blk0_text, "start_offset": 0, "end_offset": len(blk0_text),
                 "page_number": 1, "excerpt_hash": compute_excerpt_hash(blk0_text)},
                {"block_id": "b-1", "text": blk1_text, "start_offset": len(blk0_text) + 2,
                 "end_offset": len(blk0_text) + 2 + len(blk1_text), "page_number": 1,
                 "excerpt_hash": compute_excerpt_hash(blk1_text)},
            ],
            content_hash=compute_excerpt_hash(f"{blk0_text}\n\n{blk1_text}"),
            source_content_hash=doc.content_hash, is_active=True,
        )
        db.add(sec)
        db.commit()

        entries, _, _ = build_evidence_manifest_from_section(sec, doc)
        b1_entry = next(e for e in entries if e["block_id"] == "b-1")
        assert b1_entry["start_offset"] == 0 and b1_entry["end_offset"] == len(blk1_text)
        assert b1_entry["excerpt_hash"] == compute_excerpt_hash(blk1_text)

        fallback = build_extractive_fallback([b1_entry], title=sec.title, max_facts=4)
        assert len(fallback.evidence_anchors) == 2
        for eid, anchor in fallback.evidence_anchors.items():
            assert eid.startswith("ev2:")
            s_off, e_off = anchor["start_offset"], anchor["end_offset"]
            assert 0 <= s_off < e_off <= len(blk1_text)
            assert anchor["excerpt_hash"] == compute_excerpt_hash(blk1_text[s_off:e_off])

            resolved = resolve_evidence(
                db, env["auth"], env["project_id"], document_id=doc.id, document_version=1,
                section_id=sec.id, block_id="b-1", start_offset=s_off, end_offset=e_off,
                excerpt_hash=anchor["excerpt_hash"], projection_revision="proj:unicode-v1",
            )
            assert resolved.status == "verified"
            assert resolved.excerpt == blk1_text[s_off:e_off]

        first = next(iter(fallback.evidence_anchors.values()))
        bad_hash = resolve_evidence(
            db, env["auth"], env["project_id"], document_id=doc.id, document_version=1, section_id=sec.id,
            block_id="b-1", start_offset=first["start_offset"], end_offset=first["end_offset"], excerpt_hash="0" * 64,
        )
        assert bad_hash.status == "excerpt_mismatch"

        wrong_ver = resolve_evidence(
            db, env["auth"], env["project_id"], document_id=doc.id, document_version=99, section_id=sec.id,
            block_id="b-1", start_offset=first["start_offset"], end_offset=first["end_offset"],
            excerpt_hash=first["excerpt_hash"],
        )
        assert wrong_ver.status == "unavailable"


def test_ac03_legacy_repair_script_dry_run_and_apply_idempotent(capsys: Any) -> None:
    """AC03：历史非规范摘要修复脚本默认 dry-run 不改库，--apply 零模型调用幂等标记 ambiguous_legacy。"""
    with SessionLocal() as db:
        env = _seed_env(db)
        legacy_a = _make_anchor(project_id=env["project_id"], doc_id=env["doc1_id"], text="旧摘要片段", evidence_id="e1")
        valid_a = _make_anchor(project_id=env["project_id"], doc_id=env["doc2_id"], text="规范摘要片段", evidence_id="e1")
        valid_cid = compute_canonical_evidence_id(valid_a)
        valid_a["evidence_id"] = valid_cid

        legacy_row = KnowledgeSummary(
            project_id=env["project_id"], knowledge_base_id=env["kb_id"], scope_type="document",
            scope_key=f"doc:{env['doc1_id']}:v1", document_id=env["doc1_id"], document_version=1,
            revision_number=1, is_current=True, generation_status="ready", verification_status="structurally_valid",
            summary_json={"abstract": "旧摘要", "evidence_anchors": {"e1": legacy_a}},
        )
        valid_row = KnowledgeSummary(
            project_id=env["project_id"], knowledge_base_id=env["kb_id"], scope_type="document",
            scope_key=f"doc:{env['doc2_id']}:v1", document_id=env["doc2_id"], document_version=1,
            revision_number=1, is_current=True, generation_status="ready", verification_status="grounding_checked",
            summary_json={"abstract": "新摘要", "evidence_anchors": {valid_cid: valid_a}},
        )
        db.add_all([legacy_row, valid_row])
        db.commit()
        legacy_id, valid_id = legacy_row.id, valid_row.id

        dry_report = repair_legacy_summaries(db, apply=False, project_id=env["project_id"])
        assert dry_report["dry_run"] is True and dry_report["ambiguous_detected"] == 1
        assert dry_report["updated"] == 0 and dry_report["affected_ids"] == [legacy_id]
        db.expire_all()
        assert db.get(KnowledgeSummary, legacy_id).is_current is True

        assert repair_cli_main(["--apply", "--project-id", str(env["project_id"])]) == 0
        cli_json = json.loads(capsys.readouterr().out)
        assert cli_json["dry_run"] is False and cli_json["updated"] == 1 and cli_json["affected_ids"] == [legacy_id]

        db.expire_all()
        repaired, untouched = db.get(KnowledgeSummary, legacy_id), db.get(KnowledgeSummary, valid_id)
        assert repaired is not None and untouched is not None
        assert repaired.verification_status == "ambiguous_legacy"
        assert repaired.generation_status == "stale" and repaired.is_current is False
        assert untouched.verification_status == "grounding_checked" and untouched.is_current is True

        second = repair_legacy_summaries(db, apply=True, project_id=env["project_id"])
        assert second["updated"] == 0 and second["skipped_already_repaired"] == 1


def test_ac04_soft_delete_retirement_visibility_and_restore_revalidation() -> None:
    """AC04：软删同事务退役单篇与混合聚合摘要；可见性断言过滤删文档/删库；恢复不盲目重激活。"""
    with SessionLocal() as db:
        env = _seed_env(db)
        pid, kb_id, d1, d2, s1 = env["project_id"], env["kb_id"], env["doc1_id"], env["doc2_id"], env["sec1_id"]

        doc1_sum = KnowledgeSummary(
            project_id=pid, knowledge_base_id=kb_id, scope_type="document", scope_key=f"doc:{d1}:v1",
            document_id=d1, document_version=1, revision_number=1, is_current=True, generation_status="ready",
            source_manifest_json={"documents": [{"document_id": d1}]},
        )
        sec1_sum = KnowledgeSummary(
            project_id=pid, knowledge_base_id=kb_id, scope_type="section", scope_key=f"doc:{d1}:v1:sec:{s1}",
            document_id=d1, document_version=1, section_id=s1, revision_number=1, is_current=True,
            generation_status="ready", source_manifest_json={"documents": [{"document_id": d1}]},
        )
        doc2_sum = KnowledgeSummary(
            project_id=pid, knowledge_base_id=kb_id, scope_type="document", scope_key=f"doc:{d2}:v1",
            document_id=d2, document_version=1, revision_number=1, is_current=True, generation_status="ready",
            source_manifest_json={"documents": [{"document_id": d2}]},
        )
        mixed_sum = KnowledgeSummary(
            project_id=pid, knowledge_base_id=kb_id, scope_type="topic", scope_key=f"topic:{kb_id}:requirement",
            revision_number=1, is_current=True, generation_status="ready",
            source_manifest_json={"documents": [{"document_id": d1}, {"document_id": d2}]},
        )
        db.add_all([doc1_sum, sec1_sum, doc2_sum, mixed_sum])
        db.commit()
        assert is_summary_source_visible(db, doc1_sum, pid) is True
        assert is_summary_source_visible(db, mixed_sum, pid) is True

        assert batch_delete_documents(db, env["auth"], pid, document_ids=[d1], hard_delete=False)["affected_documents"] == 1
        db.expire_all()
        doc1_sum = db.get(KnowledgeSummary, doc1_sum.id)
        sec1_sum = db.get(KnowledgeSummary, sec1_sum.id)
        doc2_sum = db.get(KnowledgeSummary, doc2_sum.id)
        mixed_sum = db.get(KnowledgeSummary, mixed_sum.id)
        assert doc1_sum is not None and doc1_sum.is_current is False and doc1_sum.generation_status == "stale"
        assert sec1_sum is not None and sec1_sum.is_current is False and sec1_sum.generation_status == "stale"
        assert mixed_sum is not None and mixed_sum.is_current is False and mixed_sum.generation_status == "stale"
        assert doc2_sum is not None and doc2_sum.is_current is True and doc2_sum.generation_status == "ready"

        assert is_summary_source_visible(db, doc1_sum, pid) is False
        assert is_summary_source_visible(db, mixed_sum, pid) is False
        assert [s.id for s in filter_visible_summaries(db, pid, [doc1_sum, sec1_sum, doc2_sum, mixed_sum])] == [doc2_sum.id]

        assert restore_documents(db, env["auth"], pid, document_ids=[d1])["restored_documents"] == 1
        db.expire_all()
        doc1_sum = db.get(KnowledgeSummary, doc1_sum.id)
        mixed_sum = db.get(KnowledgeSummary, mixed_sum.id)
        assert doc1_sum is not None and doc1_sum.is_current is False and doc1_sum.generation_status == "stale"
        assert mixed_sum is not None and mixed_sum.is_current is False

        kb = db.get(KnowledgeBase, kb_id)
        assert kb is not None
        kb.deleted_at = datetime.now(UTC)
        db.commit()
        assert is_summary_source_visible(db, doc2_sum, pid) is False


def test_ac18_deterministic_grounding_numeric_negation_abstract_and_conflicts() -> None:
    """AC18：数字不匹配/否定反转阻断 grounding_checked；无引证旧 abstract 封顶；冲突保留。"""
    src_a, src_b = "单次下单数量不得超过 99 件，严禁返回明文密码。", "批量导入单次上限为 500 条。"
    anchor_a = _make_anchor(project_id=1, doc_id=1, text=src_a, evidence_id="e1")
    anchor_b = _make_anchor(project_id=1, doc_id=2, text=src_b, evidence_id="e2")
    cid_a, cid_b = compute_canonical_evidence_id(anchor_a), compute_canonical_evidence_id(anchor_b)
    anchor_a["evidence_id"], anchor_b["evidence_id"] = cid_a, cid_b
    allowed = {cid_a: anchor_a, cid_b: anchor_b}

    good = json.dumps({
        "schema_version": 2, "abstract": "下单与导入限制摘要",
        "abstract_clauses": [{"text": "单次下单不得超过 99 件。", "evidence_ids": [cid_a]}],
        "source_constraints": [{"text": "系统严禁返回明文密码。", "evidence_ids": [cid_a]}],
        "conflicts": [{
            "statement_a": "单次下单上限 99 件", "evidence_ids_a": [cid_a],
            "statement_b": "批量导入上限 500 条", "evidence_ids_b": [cid_b], "note": "不同入口上限不同",
        }],
        "verification_status": "human_approved",
    }, ensure_ascii=False)
    ok_payload = validate_summary_output(good, allowed, coverage_processed=1, coverage_total=1)
    assert ok_payload.verification_status == "grounding_checked"
    assert ok_payload.grounding_checks["claims_semantic_entailment"] is False
    assert ok_payload.grounding_checks["conflicts_count"] == 1 and ok_payload.grounding_checks["warnings"] == []

    num_bad = json.dumps({
        "schema_version": 2, "abstract": "下单摘要",
        "abstract_clauses": [{"text": "单次下单不得超过 199 件。", "evidence_ids": [cid_a]}],
    }, ensure_ascii=False)
    num_payload = validate_summary_output(num_bad, allowed, coverage_processed=1, coverage_total=1)
    assert num_payload.verification_status == "structurally_valid"
    assert num_payload.grounding_checks["numeric_preservation_ok"] is False
    assert any("199" in w for w in num_payload.grounding_checks["warnings"])

    neg_bad = json.dumps({
        "schema_version": 2, "abstract": "安全摘要",
        "abstract_clauses": [{"text": "系统允许返回明文密码。", "evidence_ids": [cid_a]}],
    }, ensure_ascii=False)
    neg_payload = validate_summary_output(neg_bad, allowed, coverage_processed=1, coverage_total=1)
    assert neg_payload.verification_status == "structurally_valid"
    assert neg_payload.grounding_checks["negation_preservation_ok"] is False
    assert any("否定" in w for w in neg_payload.grounding_checks["warnings"])

    legacy_uncited = json.dumps({
        "schema_version": 1, "abstract": "一段没有句级引证的旧版摘要",
        "source_constraints": [{"text": "单次下单不得超过 99 件。", "evidence_ids": [cid_a]}],
    }, ensure_ascii=False)
    legacy_payload = validate_summary_output(legacy_uncited, allowed, coverage_processed=1, coverage_total=1)
    assert legacy_payload.verification_status == "structurally_valid"
    assert legacy_payload.grounding_checks["has_abstract_clauses"] is False
