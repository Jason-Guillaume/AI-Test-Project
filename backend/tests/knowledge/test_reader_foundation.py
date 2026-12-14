"""知识中心阅读底座（Track A）单元测试与集成验证。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.core.deps import AuthContext
from app.core.errors import register_exception_handlers
from app.core.security import hash_password
from app.modules.knowledge.models import KnowledgeBase, KnowledgeChunk, KnowledgeDocument, KnowledgeDocumentVersion
from app.modules.knowledge.parsers import ParsedBlock
from app.modules.knowledge.reader.catalog import get_catalog, get_document_detail
from app.modules.knowledge.reader.compare import compare_document_versions
from app.modules.knowledge.reader.content import (
    get_document_content,
    get_section_detail,
    get_version_detail,
    list_chunk_page,
    list_sections,
    list_version_page,
)
from app.modules.knowledge.reader.evidence import resolve_evidence
from app.modules.knowledge.reader.overview import get_knowledge_overview
from app.modules.knowledge.reader.projection import (
    build_document_projection,
    compute_sha256,
    ensure_document_projection,
)
from app.modules.knowledge.reader.router import router as reader_router
from app.modules.knowledge.reader_models import KnowledgeSection, KnowledgeSummary
from app.modules.projects.models import Project, ProjectMember
from app.modules.system.models import Organization, OrganizationMember, User


def _seed_project_env(suffix: str = "a") -> tuple[AuthContext, int, int]:
    """初始化独立组织、项目、知识库与管理员上下文。"""
    with SessionLocal() as db:
        user = User(
            username=f"reader_u_{suffix}",
            email=f"reader_{suffix}@example.com",
            full_name="阅读底座测试用户",
            password_hash=hash_password("Pass123456!"),
            is_active=True,
            is_admin=False,
        )
        db.add(user)
        db.flush()

        org = Organization(name=f"知识组织-{suffix}", slug=f"kc-org-{suffix}")
        db.add(org)
        db.flush()
        db.add(OrganizationMember(organization_id=org.id, user_id=user.id, role="admin"))

        proj = Project(organization_id=org.id, name=f"知识项目-{suffix}", key=f"KC{suffix.upper()}")
        db.add(proj)
        db.flush()
        db.add(ProjectMember(project_id=proj.id, user_id=user.id, role="maintainer"))

        kb = KnowledgeBase(project_id=proj.id, name=f"默认知识库-{suffix}", category="general", is_default=True)
        db.add(kb)
        db.commit()
        auth = AuthContext(user_id=user.id, username=user.username, is_admin=False)
        return auth, proj.id, kb.id


def _create_doc_with_version(
    project_id: int,
    kb_id: int,
    *,
    title: str,
    content: str,
    category: str = "requirement",
    source_type: str = "markdown",
    parse_status: str = "parsed",
    index_status: str = "indexed",
    keyword_status: str = "indexed",
    vector_status: str = "pending",
    updated_at: datetime | None = None,
) -> int:
    ts = updated_at or datetime.now(UTC)
    chash = compute_sha256(content)
    with SessionLocal() as db:
        doc = KnowledgeDocument(
            project_id=project_id,
            knowledge_base_id=kb_id,
            title=title,
            category=category,
            source_type=source_type,
            source_origin="manual",
            source_ref=f"docs/{title}.md",
            content=content,
            content_hash=chash,
            current_version=1,
            index_status=index_status,
            parse_status=parse_status,
            keyword_status=keyword_status,
            vector_status=vector_status,
            created_at=ts,
            updated_at=ts,
        )
        db.add(doc)
        db.flush()
        db.add(
            KnowledgeDocumentVersion(
                document_id=doc.id,
                project_id=project_id,
                version_number=1,
                content_hash=chash,
                content_snapshot=content,
                change_note="初始版本",
                index_status=index_status,
            )
        )
        db.commit()
        return doc.id


def test_projection_repeated_headings_depth_cap_and_atomic_retirement() -> None:
    """验证重复标题保留、最大深度约束、码点偏移不变量及投影变更原子退役。"""
    _, pid, kb_id = _seed_project_env("proj1")
    md = (
        "# 概述\n\n第一段概述内容。\n\n"
        "## 细节\n\n细节说明 A。\n\n"
        "# 概述\n\n第二次出现的概述内容，包含中文与🚀表情。\n"
    )
    doc_id = _create_doc_with_version(pid, kb_id, title="重复标题规范", content=md)

    with SessionLocal() as db:
        doc = db.get(KnowledgeDocument, doc_id)
        assert doc is not None
        secs = build_document_projection(db, doc)
        db.commit()

        assert len(secs) == 3
        assert [s.title for s in secs] == ["概述", "细节", "概述"]
        assert secs[0].section_key != secs[2].section_key
        assert secs[1].parent_section_id == secs[0].id
        assert secs[2].parent_section_id is None
        first_rev = secs[0].projection_revision
        assert first_rev.startswith("proj:")

        for sec in secs:
            for blk in sec.blocks_json:
                assert blk["coord_system"] == "unicode_codepoint_v1"
                assert sec.normalized_text[blk["start_offset"] : blk["end_offset"]] == blk["text"]
                assert blk["excerpt_hash"] == compute_sha256(blk["text"])

        # 测试 8 层超深路径被截断在 depth <= 5，且旧投影被原子退役
        deep_blocks = [
            ParsedBlock(text="深层内容", block_type="text", section_path="L1 > L2 > L3 > L4 > L5 > L6 > L7 > L8", page_number=3)
        ]
        new_secs = build_document_projection(db, doc, parsed_blocks=deep_blocks, force_rebuild=True)
        db.commit()

        assert max(s.depth for s in new_secs) == 5
        assert new_secs[-1].page_start == 3 and new_secs[-1].page_end == 3
        assert new_secs[0].projection_revision != first_rev

        old_rows = db.query(KnowledgeSection).filter(KnowledgeSection.projection_revision == first_rev).all()
        assert len(old_rows) == 3
        assert all((not r.is_active) and (r.retired_at is not None) for r in old_rows)


def test_projection_zero_heading_long_doc_and_structured_formats() -> None:
    """验证无标题长文档确定性合成章节切分，以及 JSON/CSV 格式解析投影。"""
    _, pid, kb_id = _seed_project_env("syn1")
    long_paras = "\n\n".join(f"第{i}段：" + ("测试内容" * 260) for i in range(6))
    doc_id = _create_doc_with_version(pid, kb_id, title="无标题长文档", content=long_paras, source_type="txt")

    csv_text = "接口,方法,状态\n/api/login,POST,200\n/api/order,GET,200\n"
    csv_doc_id = _create_doc_with_version(pid, kb_id, title="接口清单", content=csv_text, source_type="csv")

    with SessionLocal() as db:
        doc = db.get(KnowledgeDocument, doc_id)
        assert doc is not None
        secs = ensure_document_projection(db, doc)
        assert len(secs) >= 2
        assert all(s.is_synthetic for s in secs)
        assert all(s.depth == 0 for s in secs)
        # 幂等再调用不重复生成
        secs_again = ensure_document_projection(db, doc)
        assert [s.id for s in secs_again] == [s.id for s in secs]

        csv_doc = db.get(KnowledgeDocument, csv_doc_id)
        assert csv_doc is not None
        csv_secs = ensure_document_projection(db, csv_doc)
        assert len(csv_secs) >= 1
        assert csv_secs[0].blocks_json[0]["block_type"] == "table"


def test_evidence_unicode_anchors_version_fencing_and_isolation() -> None:
    """验证 Unicode 码点切片、哈希校验、跨项目/软删隔离及绝不静默替换新版本。"""
    auth_a, pid_a, kb_a = _seed_project_env("evi1")
    auth_b, pid_b, _ = _seed_project_env("evi2")

    doc_id = _create_doc_with_version(pid_a, kb_a, title="证据锚点文档", content="# 规则\n\n前缀🚀核心规则A后缀")
    with SessionLocal() as db:
        doc = db.get(KnowledgeDocument, doc_id)
        assert doc is not None
        secs = ensure_document_projection(db, doc)
        sec_v1 = secs[0]

        # 精确切片 "🚀核心规则A" (索引 2..8)
        target_slice = "🚀核心规则A"
        ok = resolve_evidence(
            db,
            auth_a,
            pid_a,
            document_id=doc_id,
            document_version=1,
            section_id=sec_v1.id,
            block_id="b-0",
            start_offset=2,
            end_offset=8,
            excerpt_hash=compute_sha256(target_slice),
        )
        assert ok.status == "verified"
        assert ok.excerpt == target_slice
        assert ok.coord_system == "unicode_codepoint_v1"
        assert ok.page_number is None

        # 哈希不匹配 -> excerpt_mismatch
        bad_hash = resolve_evidence(
            db,
            auth_a,
            pid_a,
            document_id=doc_id,
            document_version=1,
            section_id=sec_v1.id,
            block_id="b-0",
            start_offset=2,
            end_offset=8,
            excerpt_hash="0" * 64,
        )
        assert bad_hash.status == "excerpt_mismatch"

        # 升级文档至 v2，仍按 v2 请求 v1 章节不得静默替换
        doc.current_version = 2
        doc.content = "# 规则\n\n新版内容"
        db.commit()
        wrong_ver = resolve_evidence(
            db,
            auth_a,
            pid_a,
            document_id=doc_id,
            document_version=2,
            section_id=sec_v1.id,
            block_id="b-0",
        )
        assert wrong_ver.status == "unavailable"

        # 跨项目隔离 -> unavailable
        cross = resolve_evidence(
            db,
            auth_b,
            pid_b,
            document_id=doc_id,
            document_version=1,
            section_id=sec_v1.id,
            block_id="b-0",
        )
        assert cross.status == "unavailable"

        # 软删后 -> unavailable
        doc.deleted_at = datetime.now(UTC)
        db.commit()
        deleted = resolve_evidence(
            db,
            auth_a,
            pid_a,
            document_id=doc_id,
            document_version=1,
            section_id=sec_v1.id,
            block_id="b-0",
        )
        assert deleted.status == "unavailable"


def test_version_compare_and_bounded_diff() -> None:
    """验证双版本有界 unified diff 与摘要变更元数据。"""
    auth, pid, kb_id = _seed_project_env("cmp1")
    v1_text = "\n".join(f"line-{i}" for i in range(1, 30))
    v2_text = "\n".join(f"line-{i}-updated" if i % 2 == 0 else f"line-{i}" for i in range(1, 30))
    doc_id = _create_doc_with_version(pid, kb_id, title="版本对比文档", content=v1_text)

    with SessionLocal() as db:
        doc = db.get(KnowledgeDocument, doc_id)
        assert doc is not None
        doc.current_version = 2
        doc.content = v2_text
        doc.content_hash = compute_sha256(v2_text)
        db.add(
            KnowledgeDocumentVersion(
                document_id=doc_id,
                project_id=pid,
                version_number=2,
                content_hash=doc.content_hash,
                content_snapshot=v2_text,
                change_note="更新偶数行",
                index_status="indexed",
            )
        )
        db.add(
            KnowledgeSummary(
                project_id=pid,
                knowledge_base_id=kb_id,
                scope_type="document",
                scope_key=f"doc:{doc_id}:v2",
                document_id=doc_id,
                document_version=2,
                revision_number=1,
                is_current=True,
                generation_status="ready",
                review_status="approved",
                summary_text="第二版摘要",
            )
        )
        db.commit()

        res = compare_document_versions(db, auth, pid, doc_id, from_version=1, to_version=2, max_lines=15)
        assert res.changed is True
        assert res.added_lines > 0 and res.removed_lines > 0
        assert res.truncated is True
        assert len(res.diff_lines) == 15
        assert res.summary_changed is True
        assert res.to_summary.generation_status == "ready"


def test_catalog_pagination_content_and_zero_denominator_overview() -> None:
    """验证目录分页、原文 64KB 字节边界、切片/版本分页及零分母概览返回 None。"""
    auth, pid, kb_id = _seed_project_env("ov1")
    with SessionLocal() as db:
        empty_ov = get_knowledge_overview(db, auth, pid)
        assert empty_ov.active_documents == 0
        assert empty_ov.keyword_coverage_ratio is None
        assert empty_ov.vector_coverage_ratio is None
        assert empty_ov.summary_coverage_ratio is None

    now = datetime.now(UTC)
    d1 = _create_doc_with_version(
        pid, kb_id, title="支付规范", content="# 支付\n\n" + ("规范条文。" * 400), category="requirement", updated_at=now - timedelta(minutes=2)
    )
    d2 = _create_doc_with_version(
        pid, kb_id, title="订单接口", content="# 订单\n\n创建订单接口说明。", category="api_doc", parse_status="failed", index_status="failed", updated_at=now - timedelta(minutes=1)
    )
    d3 = _create_doc_with_version(
        pid, kb_id, title="退款流程", content="# 退款\n\n退款审批流。", category="requirement", vector_status="indexed", updated_at=now
    )

    with SessionLocal() as db:
        db.add(
            KnowledgeChunk(
                document_id=d1,
                project_id=pid,
                knowledge_base_id=kb_id,
                version_number=1,
                chunk_index=0,
                content="切片内容",
                content_hash=compute_sha256("切片内容"),
                section_path="支付",
                chunk_type="text",
                is_active=True,
            )
        )
        db.add(
            KnowledgeSummary(
                project_id=pid,
                knowledge_base_id=kb_id,
                scope_type="document",
                scope_key=f"doc:{d3}:v1",
                document_id=d3,
                document_version=1,
                revision_number=1,
                is_current=True,
                generation_status="ready",
                review_status="not_reviewed",
                summary_text="退款流程摘要",
            )
        )
        kb = db.get(KnowledgeBase, kb_id)
        assert kb is not None
        kb.rebuild_required = True
        kb.rebuild_reason = "Embedding 变更"
        db.commit()

        page1 = get_catalog(db, auth, pid, page=1, page_size=2)
        assert page1.total == 3 and page1.has_more is True
        assert [item.id for item in page1.items] == [d3, d2]

        filtered = get_catalog(db, auth, pid, summary_status="ready")
        assert filtered.total == 1 and filtered.items[0].id == d3

        detail = get_document_detail(db, auth, pid, d1)
        assert detail.section_count == 1 and detail.version_count == 1

        sec_page = list_sections(db, auth, pid, d1)
        assert sec_page.total == 1
        sec_detail = get_section_detail(db, auth, pid, d1, sec_page.items[0].id)
        assert len(sec_detail.blocks) == 1

        content_page = get_document_content(db, auth, pid, d1, max_bytes=1024)
        assert content_page.is_chunk_fallback is False
        assert content_page.truncated_by_bytes is True
        assert content_page.returned_bytes <= 1024

        chunks = list_chunk_page(db, auth, pid, d1)
        assert chunks.total == 1 and chunks.items[0].has_embedding is False

        vers = list_version_page(db, auth, pid, d1)
        assert vers.total == 1
        v_detail = get_version_detail(db, auth, pid, d1, 1, max_bytes=1024)
        assert v_detail.truncated is True

        ov = get_knowledge_overview(db, auth, pid)
        assert ov.active_documents == 3
        assert ov.parsed_documents == 2
        assert ov.summarized_documents == 1
        assert ov.summary_coverage_ratio == round(1 / 3, 4)
        codes = {h.code for h in ov.health_items}
        assert {"failed_parse", "missing_summary", "pending_review", "rebuild_required"}.issubset(codes)


def test_reader_router_http_endpoints() -> None:
    """挂载 reader.router 验证 HTTP 路径、参数校验与响应序列化。"""
    auth, pid, kb_id = _seed_project_env("http1")
    doc_id = _create_doc_with_version(pid, kb_id, title="路由冒烟文档", content="# 标题\n\n正文内容")

    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(reader_router, prefix="/api/v1")

    from app.core.deps import get_auth_context

    app.dependency_overrides[get_auth_context] = lambda: auth
    tc = TestClient(app)

    assert tc.get(f"/api/v1/projects/{pid}/knowledge/overview").status_code == 200
    assert tc.get(f"/api/v1/projects/{pid}/knowledge/catalog?page=1&page_size=10").json()["total"] == 1
    assert tc.get(f"/api/v1/projects/{pid}/knowledge/documents/{doc_id}").status_code == 200
    secs = tc.get(f"/api/v1/projects/{pid}/knowledge/documents/{doc_id}/sections").json()
    assert secs["total"] == 1
    sec_id = secs["items"][0]["id"]
    assert tc.get(f"/api/v1/projects/{pid}/knowledge/documents/{doc_id}/sections/{sec_id}").status_code == 200
    assert tc.get(f"/api/v1/projects/{pid}/knowledge/documents/{doc_id}/content").json()["is_chunk_fallback"] is False
    ev = tc.get(
        f"/api/v1/projects/{pid}/knowledge/evidence/resolve"
        f"?document_id={doc_id}&document_version=1&section_id={sec_id}&block_id=b-0"
    )
    assert ev.status_code == 200 and ev.json()["status"] == "verified"
