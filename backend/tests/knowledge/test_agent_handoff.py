"""知识中心关联业务资产、智能体安全交接预览与 knowledge_section 上下文解析测试。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.core.deps import AuthContext
from app.core.errors import AppError
from app.main import create_app
from app.modules.agents.context.asset_queries import query_resource_group
from app.modules.api_testing.models import ApiDefinition
from app.modules.defects.models import Defect
from app.modules.knowledge.integrations.handoff import HANDOFF_ACTION_PRESETS, preview_agent_handoff
from app.modules.knowledge.integrations.related_assets import list_document_related_assets
from app.modules.knowledge.integrations.router import router as integrations_router
from app.modules.knowledge.integrations.schemas import AgentHandoffPreviewRequest, ExcerptAnchor
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSection
from app.modules.projects.models import Project, ProjectMember
from app.modules.system.models import Organization, OrganizationMember, User
from app.modules.test_management.models import TestCase as TestCaseModel


def _seed_workspace() -> dict[str, Any]:
    """初始化组织、双项目（A/B）、不同角色用户（viewer/tester）与知识文档/章节。"""
    with SessionLocal() as db:
        viewer = User(username="kc_viewer", email="v@test.local", full_name="只读成员", password_hash="x", is_active=True)
        tester = User(username="kc_tester", email="t@test.local", full_name="测试成员", password_hash="x", is_active=True)
        other_user = User(username="kc_other", email="o@test.local", full_name="项目B成员", password_hash="x", is_active=True)
        db.add_all([viewer, tester, other_user])
        db.flush()

        org = Organization(name="知识测试组织", slug="kc-org")
        db.add(org)
        db.flush()
        db.add_all([
            OrganizationMember(organization_id=org.id, user_id=viewer.id, role="member"),
            OrganizationMember(organization_id=org.id, user_id=tester.id, role="member"),
            OrganizationMember(organization_id=org.id, user_id=other_user.id, role="member"),
        ])

        proj_a = Project(organization_id=org.id, name="项目A", key="PROJA", created_by=tester.id)
        proj_b = Project(organization_id=org.id, name="项目B", key="PROJB", created_by=other_user.id)
        db.add_all([proj_a, proj_b])
        db.flush()
        db.add_all([
            ProjectMember(project_id=proj_a.id, user_id=viewer.id, role="viewer"),
            ProjectMember(project_id=proj_a.id, user_id=tester.id, role="tester"),
            ProjectMember(project_id=proj_b.id, user_id=other_user.id, role="tester"),
        ])

        kb_a = KnowledgeBase(project_id=proj_a.id, name="项目A默认知识库", category="requirement", is_default=True)
        kb_b = KnowledgeBase(project_id=proj_b.id, name="项目B默认知识库", category="requirement", is_default=True)
        db.add_all([kb_a, kb_b])
        db.flush()

        doc_a = KnowledgeDocument(
            project_id=proj_a.id, knowledge_base_id=kb_a.id, title="支付回调幂等规范", category="requirement",
            source_type="markdown", source_origin="manual", content_hash="a" * 64, current_version=2, index_status="indexed",
            content="# 支付回调\n\n必须使用 out_trade_no 做幂等校验，签名失败返回 401。",
        )
        doc_b = KnowledgeDocument(
            project_id=proj_b.id, knowledge_base_id=kb_b.id, title="项目B内部机密文档", category="requirement",
            source_type="markdown", source_origin="manual", content_hash="b" * 64, current_version=1, index_status="indexed",
            content="项目B机密业务规则",
        )
        db.add_all([doc_a, doc_b])
        db.flush()

        sec_a1 = KnowledgeSection(
            project_id=proj_a.id, knowledge_base_id=kb_a.id, document_id=doc_a.id, document_version=2,
            projection_revision="proj:v2-abc", section_key="s-1", title="幂等与验签规则", ordinal=1, depth=1,
            heading_path="支付回调 > 幂等与验签规则", page_start=3, page_end=4, is_active=True,
            normalized_text="必须校验回调签名与 out_trade_no 幂等性，严禁透传 sk-secret1234567890abcdef。",
        )
        sec_a_retired = KnowledgeSection(
            project_id=proj_a.id, knowledge_base_id=kb_a.id, document_id=doc_a.id, document_version=1,
            projection_revision="proj:v1-old", section_key="s-1", title="旧版幂等规则", ordinal=1, depth=1,
            heading_path="支付回调 > 旧版幂等规则", normalized_text="旧版规则", is_active=False,
        )
        sec_b1 = KnowledgeSection(
            project_id=proj_b.id, knowledge_base_id=kb_b.id, document_id=doc_b.id, document_version=1,
            projection_revision="proj:b1", section_key="s-1", title="项目B章节", ordinal=1, depth=1,
            heading_path="项目B > 章节1", normalized_text="项目B专属内容", is_active=True,
        )
        db.add_all([sec_a1, sec_a_retired, sec_b1])
        db.commit()

        return {
            "viewer_auth": AuthContext(user_id=viewer.id, username=viewer.username, is_admin=False),
            "tester_auth": AuthContext(user_id=tester.id, username=tester.username, is_admin=False),
            "other_auth": AuthContext(user_id=other_user.id, username=other_user.username, is_admin=False),
            "project_a_id": proj_a.id,
            "project_b_id": proj_b.id,
            "kb_a_id": kb_a.id,
            "doc_a_id": doc_a.id,
            "doc_b_id": doc_b.id,
            "sec_a1_id": sec_a1.id,
            "sec_a_retired_id": sec_a_retired.id,
            "sec_b1_id": sec_b1.id,
        }


def test_handoff_all_six_presets_and_role_boundaries() -> None:
    """验证 6 个中文动作预设完整可用，且 viewer 仅能执行只读动作、tester 可执行全部 6 个动作。"""
    seed = _seed_workspace()
    expected_labels = {
        "extract_test_points": "提取测试点",
        "generate_test_cases": "生成测试用例",
        "analyze_security_risks": "分析安全风险",
        "analyze_version_diff": "分析版本差异",
        "check_test_coverage": "检查测试覆盖",
        "knowledge_qa": "针对知识问答",
    }
    assert {p.action_key: p.label for p in HANDOFF_ACTION_PRESETS} == expected_labels

    read_only_keys = {"knowledge_qa", "analyze_version_diff", "check_test_coverage"}
    draft_keys = {"extract_test_points", "generate_test_cases", "analyze_security_risks"}

    with SessionLocal() as db:
        for key in expected_labels:
            req = AgentHandoffPreviewRequest(
                action_key=key,  # type: ignore[arg-type]
                document_id=seed["doc_a_id"],
                section_ids=[seed["sec_a1_id"]],
                compare_version=1 if key == "analyze_version_diff" else None,
            )
            res = preview_agent_handoff(db, seed["tester_auth"], seed["project_a_id"], req)
            assert res.action_label == expected_labels[key]
            assert set(res.allowed_actions) == set(expected_labels.keys())
            assert res.manifest_digest.startswith("kc-handoff.v1:")
            assert len(res.manifest_digest.split(":", 1)[1]) == 24
            assert res.requires_user_confirmation is True
            assert res.estimated_tokens > 0
            assert expected_labels[key] in res.prefilled_prompt
            assert any(ref.resource_type == "knowledge_section" for ref in res.context_refs)

        for key in read_only_keys:
            res = preview_agent_handoff(
                db,
                seed["viewer_auth"],
                seed["project_a_id"],
                AgentHandoffPreviewRequest(
                    action_key=key,  # type: ignore[arg-type]
                    document_id=seed["doc_a_id"],
                    section_ids=[seed["sec_a1_id"]],
                ),
            )
            assert set(res.allowed_actions) == read_only_keys

        for key in draft_keys:
            with pytest.raises(AppError) as exc_info:
                preview_agent_handoff(
                    db,
                    seed["viewer_auth"],
                    seed["project_a_id"],
                    AgentHandoffPreviewRequest(
                        action_key=key,  # type: ignore[arg-type]
                        document_id=seed["doc_a_id"],
                        section_ids=[seed["sec_a1_id"]],
                    ),
                )
            assert exc_info.value.status_code == 403
            assert exc_info.value.code == "HANDOFF_ACTION_FORBIDDEN"


def test_handoff_rejects_whole_kb_and_detects_scope_drift() -> None:
    """验证拒绝整库交接，并在版本或投影修订变化时返回 scope_drifted=True 及清晰中文告警。"""
    seed = _seed_workspace()
    with SessionLocal() as db:
        with pytest.raises(AppError) as exc_info:
            preview_agent_handoff(
                db,
                seed["tester_auth"],
                seed["project_a_id"],
                AgentHandoffPreviewRequest(action_key="knowledge_qa", knowledge_base_id=seed["kb_a_id"]),
            )
        assert exc_info.value.status_code == 422
        assert exc_info.value.code == "HANDOFF_SCOPE_UNBOUNDED"

        res = preview_agent_handoff(
            db,
            seed["tester_auth"],
            seed["project_a_id"],
            AgentHandoffPreviewRequest(
                action_key="knowledge_qa",
                document_id=seed["doc_a_id"],
                excerpt_anchor=ExcerptAnchor(
                    block_id="b-1",
                    start_offset=0,
                    end_offset=18,
                    excerpt_text="必须校验回调签名与幂等性",
                    page_number=3,
                ),
                expected_document_version=1,
                expected_projection_revision="proj:v1-stale",
            ),
        )
        assert res.scope_drifted is True
        assert len(res.drift_warnings) == 2
        assert "文档版本已漂移" in res.drift_warnings[0]
        assert "阅读投影修订已漂移" in res.drift_warnings[1]
        assert res.has_excerpt_anchor is True
        assert res.pinned_sections == []


def test_handoff_cross_project_isolation() -> None:
    """验证跨项目文档、跨项目章节及已退役章节均被严格拦截。"""
    seed = _seed_workspace()
    with SessionLocal() as db:
        with pytest.raises(AppError) as doc_exc:
            preview_agent_handoff(
                db,
                seed["tester_auth"],
                seed["project_a_id"],
                AgentHandoffPreviewRequest(action_key="knowledge_qa", document_id=seed["doc_b_id"]),
            )
        assert doc_exc.value.status_code == 404

        for bad_section_id in (seed["sec_b1_id"], seed["sec_a_retired_id"]):
            with pytest.raises(AppError) as sec_exc:
                preview_agent_handoff(
                    db,
                    seed["tester_auth"],
                    seed["project_a_id"],
                    AgentHandoffPreviewRequest(
                        action_key="knowledge_qa",
                        document_id=seed["doc_a_id"],
                        section_ids=[bad_section_id],
                    ),
                )
            assert sec_exc.value.status_code == 422
            assert sec_exc.value.code == "HANDOFF_INVALID_SECTIONS"


def test_related_assets_verified_vs_empty_and_deleted() -> None:
    """验证仅返回经核验的真实 business_sync 关联资产，手工文档或已删/跨项目资产诚实返回空列表。"""
    seed = _seed_workspace()
    with SessionLocal() as db:
        # 1. 手工文档 -> total=0
        manual_res = list_document_related_assets(db, seed["viewer_auth"], seed["project_a_id"], seed["doc_a_id"])
        assert manual_res.total == 0
        assert manual_res.items == []
        assert "并非由项目业务资产同步生成" in manual_res.notice

        # 2. 真实业务资产同步文档（ApiDefinition + TestCase + Defect）
        api = ApiDefinition(project_id=seed["project_a_id"], name="创建支付单", method="POST", path="/api/pay/orders")
        tc = TestCaseModel(project_id=seed["project_a_id"], title="支付回调幂等校验", case_type="functional", priority="P0")
        bug = Defect(project_id=seed["project_a_id"], defect_key="BUG-101", title="重复回调导致双扣", severity="high")
        cross_api = ApiDefinition(project_id=seed["project_b_id"], name="项目B接口", method="GET", path="/b/secret")
        db.add_all([api, tc, bug, cross_api])
        db.flush()

        doc_api = KnowledgeDocument(
            project_id=seed["project_a_id"],
            knowledge_base_id=seed["kb_a_id"],
            title="[接口文档] POST /api/pay/orders",
            source_type="business_asset",
            source_origin="business_sync",
            source_ref=f"api_definition:{api.id}",
            metadata_json={"asset_type": "api_definition", "asset_id": api.id},
        )
        doc_cross = KnowledgeDocument(
            project_id=seed["project_a_id"],
            knowledge_base_id=seed["kb_a_id"],
            title="伪造跨项目引用",
            source_type="business_asset",
            source_origin="business_sync",
            source_ref=f"api_definition:{cross_api.id}",
            metadata_json={"asset_type": "api_definition", "asset_id": cross_api.id},
        )
        doc_deleted_target = KnowledgeDocument(
            project_id=seed["project_a_id"],
            knowledge_base_id=seed["kb_a_id"],
            title="已删用例同步文档",
            source_type="business_asset",
            source_origin="business_sync",
            source_ref=f"test_case:{tc.id}",
            metadata_json={"asset_type": "test_case", "asset_id": tc.id},
        )
        doc_defect = KnowledgeDocument(
            project_id=seed["project_a_id"],
            knowledge_base_id=seed["kb_a_id"],
            title="缺陷同步文档",
            source_type="business_asset",
            source_origin="business_sync",
            source_ref=f"defect:{bug.id}",
            metadata_json={"asset_type": "defect", "asset_id": bug.id},
        )
        db.add_all([doc_api, doc_cross, doc_deleted_target, doc_defect])
        tc.deleted_at = datetime.now(UTC)
        db.commit()

        res_api = list_document_related_assets(db, seed["viewer_auth"], seed["project_a_id"], doc_api.id)
        assert res_api.total == 1
        assert res_api.items[0].verified is True
        assert res_api.items[0].provenance == "business_sync"
        assert res_api.items[0].asset_type == "api_definition"
        assert res_api.items[0].asset_id == api.id

        res_defect = list_document_related_assets(db, seed["viewer_auth"], seed["project_a_id"], doc_defect.id)
        assert res_defect.total == 1
        assert res_defect.items[0].asset_type == "defect"
        assert "BUG-101" in res_defect.items[0].title

        # 跨项目目标资产或已软删目标资产 -> 诚实返回 0
        res_cross = list_document_related_assets(db, seed["viewer_auth"], seed["project_a_id"], doc_cross.id)
        assert res_cross.total == 0
        assert res_cross.items == []

        res_deleted = list_document_related_assets(db, seed["viewer_auth"], seed["project_a_id"], doc_deleted_target.id)
        assert res_deleted.total == 0
        assert res_deleted.items == []


def test_asset_queries_knowledge_section_isolation_and_redaction() -> None:
    """验证 asset_queries 解析 knowledge_section 的项目隔离、软删/退役拦截与敏感凭据脱敏。"""
    seed = _seed_workspace()
    with SessionLocal() as db:
        # 新增一篇已软删文档下的章节，验证不会被泄露
        deleted_doc = KnowledgeDocument(
            project_id=seed["project_a_id"],
            knowledge_base_id=seed["kb_a_id"],
            title="已删除文档",
            content="敏感历史内容",
            deleted_at=datetime.now(UTC),
        )
        db.add(deleted_doc)
        db.flush()
        sec_deleted_doc = KnowledgeSection(
            project_id=seed["project_a_id"],
            knowledge_base_id=seed["kb_a_id"],
            document_id=deleted_doc.id,
            document_version=1,
            projection_revision="proj:del",
            section_key="s-del",
            title="已删文档章节",
            ordinal=1,
            depth=1,
            heading_path="已删文档 > 章节",
            normalized_text="绝不能返回",
            is_active=True,
        )
        db.add(sec_deleted_doc)
        db.commit()

        found, rejected = query_resource_group(
            db,
            seed["project_a_id"],
            "knowledge_section",
            [seed["sec_a1_id"], seed["sec_a_retired_id"], sec_deleted_doc.id, seed["sec_b1_id"]],
        )
        assert len(found) == 1
        item = found[0]
        assert item["resource_type"] == "knowledge_section"
        assert item["id"] == seed["sec_a1_id"]
        assert item["heading_path"] == "支付回调 > 幂等与验签规则"
        assert item["document_version"] == 2
        assert item["projection_revision"] == "proj:v2-abc"
        assert "sk-secret1234567890abcdef" not in item["excerpt"]
        assert "***REDACTED***" in item["excerpt"]
        assert item["untrusted_data"] is True

        rej_map = {r["id"]: r["reason"] for r in rejected}
        assert rej_map[seed["sec_a_retired_id"]] == "archived"
        assert rej_map[sec_deleted_doc.id] == "soft_deleted"
        assert rej_map[seed["sec_b1_id"]] == "cross_project_or_not_found"


def test_integrations_router_endpoints_registered() -> None:
    """验证 integrations 路由挂载后接口路径与未认证拦截正常生效。"""
    app = create_app()
    app.include_router(integrations_router, prefix="/api/v1")
    http_client = TestClient(app)
    r1 = http_client.get("/api/v1/projects/1/knowledge/documents/1/related-assets")
    r2 = http_client.post("/api/v1/projects/1/knowledge/handoff/preview", json={"action_key": "knowledge_qa"})
    assert r1.status_code == 401
    assert r2.status_code == 401
