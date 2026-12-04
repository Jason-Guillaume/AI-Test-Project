"""RAG 知识库 pgvector + 全文混合检索全生命周期端到端验收测试。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.config import settings
from app.core.database import engine
from app.modules.agents.tools import PLATFORM_TOOLS
from tests.conftest import create_admin_and_login, register_and_login
from tests.helpers.knowledge_fixtures import (
    ControlledModelServer,
    build_docx_bytes,
    build_two_page_pdf_bytes,
    build_xlsx_bytes,
)


def test_knowledge_pgvector_hybrid_retrieval_full_lifecycle(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """端到端验收：pgvector + 全文混合检索、增量更新、多格式解析、业务资产同步、权限隔离与异常处理。"""
    monkeypatch.setattr(settings, "OUTBOUND_ALLOWED_HOSTS", "127.0.0.1")
    model_srv = ControlledModelServer().start()
    try:
        # 1. 初始化两个用户与两个隔离项目
        _, tok_owner = create_admin_and_login(client, "rag_owner", "rag_owner@example.com")
        _, tok_outsider = register_and_login(client, "rag_outsider", "rag_outsider@example.com")
        h = {"Authorization": f"Bearer {tok_owner}"}
        h_out = {"Authorization": f"Bearer {tok_outsider}"}

        org_id = client.post("/api/v1/organizations", headers=h, json={"name": "RAG 研发部", "slug": "rag-org"}).json()["id"]
        pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "支付测试项目", "key": "PAYRAG"}).json()["id"]
        pid_b = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "隔离对比项目", "key": "ISORAG"}).json()["id"]

        # 2. 在统一模型中心注册真实 HTTP Embedding 与 Rerank 模型配置（验证密钥脱敏与 model_kind 强绑定）
        emb_model = client.post(
            f"/api/v1/organizations/{org_id}/models",
            headers=h,
            json={
                "name": "BGE 中文向量模型",
                "provider": "openai_compatible",
                "model_kind": "embedding",
                "base_url": f"http://127.0.0.1:{model_srv.port}/v1",
                "model_id": "bge-small-zh-v1.5",
                "api_key": "sk-embed-secret-value-999",
            },
        )
        assert emb_model.status_code == 201 and "sk-embed-secret-value-999" not in emb_model.text
        emb_model_id = emb_model.json()["id"]

        rerank_model = client.post(
            f"/api/v1/organizations/{org_id}/models",
            headers=h,
            json={
                "name": "BGE 中文重排序模型",
                "provider": "openai_compatible",
                "model_kind": "rerank",
                "base_url": f"http://127.0.0.1:{model_srv.port}/v1",
                "model_id": "bge-reranker-v2-m3",
                "api_key": "sk-rerank-secret-value-888",
            },
        )
        assert rerank_model.status_code == 201 and "sk-rerank-secret-value-888" not in rerank_model.text
        rerank_model_id = rerank_model.json()["id"]

        # 3. 创建项目级知识库（绑定 Embedding/Rerank 模型 + 业务资产白名单）
        kb_resp = client.post(
            f"/api/v1/projects/{pid}/knowledge/bases",
            headers=h,
            json={
                "name": "支付核心业务知识库",
                "category": "business_doc",
                "description": "存放支付与退款规范、接口文档和历史缺陷",
                "embedding_model_id": emb_model_id,
                "rerank_model_id": rerank_model_id,
                "retrieval_config": {
                    "chunk_size": 300,
                    "chunk_overlap": 40,
                    "vector_weight": 0.6,
                    "keyword_weight": 0.4,
                    "rerank_enabled": True,
                    "embedding_dim": 384,
                },
                "authorized_asset_types": ["api_definition", "test_case", "defect"],
                "is_default": True,
            },
        )
        assert kb_resp.status_code == 201, kb_resp.text
        kb_id = kb_resp.json()["id"]

        # 4. 写入结构化 Markdown 文档（含多级标题与表格）并验证 pgvector 384 维向量落库
        md_content = (
            "# 逆向资金规则\n\n"
            "## 原路退回策略\n\n"
            "用户发起退款申请后，系统必须在 3 个工作日内完成原路退回至原支付渠道。\n\n"
            "| 渠道 | 最长时效 | 手续费策略 |\n"
            "| --- | --- | --- |\n"
            "| 微信支付 | 24小时 | 退还全额手续费 |\n"
            "| 银联快捷 | 72小时 | 不退还通道费 |\n\n"
            "# 支付回调规范\n\n"
            "支付回调接口必须校验 RSA2 签名并保持幂等，超时时间为 5 秒，失败后按指数退避重试。\n"
        )
        doc1 = client.post(
            f"/api/v1/projects/{pid}/knowledge/documents",
            headers=h,
            json={
                "title": "支付与退款核心规范",
                "content": md_content,
                "source_type": "markdown",
                "category": "requirement",
                "knowledge_base_id": kb_id,
                "metadata": {"domain": "payment", "owner": "qa"},
            },
        )
        assert doc1.status_code == 201, doc1.text
        doc1_data = doc1.json()
        assert doc1_data["index_status"] == "indexed"
        assert doc1_data["chunk_count"] >= 3
        assert doc1_data["last_job_id"] is not None

        # 验证 PostgreSQL 中确实写入了 384 维 pgvector 向量与 TSVECTOR
        with engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT count(*) AS cnt, min(embedding_dim) AS dim, "
                    "count(search_tsv) AS tsv_cnt "
                    "FROM knowledge_chunks WHERE document_id = :did"
                ),
                {"did": doc1_data["id"]},
            ).mappings().one()
            assert row["cnt"] >= 3
            assert row["dim"] == 384
            assert row["tsv_cnt"] == row["cnt"]

        # 5. 验证语义召回（字面不同："撤单返款" -> 召回 "原路退回"）与 Rerank 重排序
        sem_resp = client.post(
            f"/api/v1/projects/{pid}/knowledge/search",
            headers=h,
            json={
                "query": "撤单返款怎么处理",
                "knowledge_base_id": kb_id,
                "use_vector": True,
                "use_keyword": False,
                "rerank": True,
                "top_k": 3,
            },
        )
        assert sem_resp.status_code == 200, sem_resp.text
        sem_body = sem_resp.json()
        assert sem_body["retrieval_mode"] == "vector_only+rerank"
        assert sem_body["embedding_model"] == "bge-small-zh-v1.5"
        assert sem_body["rerank_model"] == "bge-reranker-v2-m3"
        assert len(sem_body["hits"]) >= 1
        assert "原路退回" in sem_body["hits"][0]["content"]
        assert sem_body["hits"][0]["vector_score"] > 0.7
        assert sem_body["hits"][0]["rerank_score"] is not None
        assert sem_body["hits"][0]["trust_level"] == "UNTRUSTED_KNOWLEDGE"
        assert sem_body["hits"][0]["citation"]["document_version"] == 1
        assert sem_body["hits"][0]["citation"]["section_path"] != ""

        # 6. 验证中文关键词召回 + RRF 混合召回 + 元数据过滤
        hyb_resp = client.post(
            f"/api/v1/projects/{pid}/knowledge/search",
            headers=h,
            json={
                "query": "支付回调 幂等 RSA2 签名",
                "knowledge_base_id": kb_id,
                "categories": ["requirement"],
                "metadata_filters": {"domain": "payment"},
                "use_vector": True,
                "use_keyword": True,
                "rerank": True,
                "top_k": 5,
            },
        )
        assert hyb_resp.status_code == 200
        hyb_body = hyb_resp.json()
        assert hyb_body["retrieval_mode"] == "hybrid_rrf+rerank"
        assert len(hyb_body["hits"]) >= 1
        top_hit = hyb_body["hits"][0]
        assert "幂等" in top_hit["content"]
        assert top_hit["keyword_score"] > 0
        assert top_hit["vector_score"] > 0
        assert top_hit["permission_scope"].startswith(f"project:{pid}:kb:{kb_id}")

        # 7. 验证增量更新：仅修改文档最后一段，未变化切片应直接复用已有 Embedding！
        calls_before_update = len(model_srv.embed_call_texts)
        updated_md = md_content + "\n## 补充告警\n\n回调连续失败 5 次自动触发飞书告警。\n"
        upd_resp = client.patch(
            f"/api/v1/projects/{pid}/knowledge/documents/{doc1_data['id']}",
            headers=h,
            json={"content": updated_md, "change_note": "补充回调失败告警条款"},
        )
        assert upd_resp.status_code == 200
        assert upd_resp.json()["current_version"] == 2
        new_embed_calls = len(model_srv.embed_call_texts) - calls_before_update
        # 原有切片被内容哈希复用，本次仅需向量化新增的 1 个切片（远小于总切片数）
        assert 1 <= new_embed_calls < upd_resp.json()["chunk_count"]

        versions = client.get(f"/api/v1/projects/{pid}/knowledge/documents/{doc1_data['id']}/versions", headers=h).json()
        assert [v["version_number"] for v in versions] == [2, 1]

        # 8. 多格式文件上传解析验证（PDF 页码 / DOCX 表格 / XLSX 工作表 / OpenAPI）
        pdf_up = client.post(
            f"/api/v1/projects/{pid}/knowledge/documents/upload",
            headers=h,
            files={"file": ("sla_guide.pdf", build_two_page_pdf_bytes(), "application/pdf")},
            data={"knowledge_base_id": str(kb_id), "category": "tech_doc"},
        )
        assert pdf_up.status_code == 201, pdf_up.text
        assert pdf_up.json()["source_type"] == "pdf" and pdf_up.json()["artifact_id"] is not None

        pdf_search = client.post(
            f"/api/v1/projects/{pid}/knowledge/search",
            headers=h,
            json={"query": "Refund Settlement Rule T+1", "knowledge_base_id": kb_id, "source_types": ["pdf"], "top_k": 3},
        ).json()
        assert len(pdf_search["hits"]) >= 1
        assert pdf_search["hits"][0]["page_number"] == 2
        assert pdf_search["hits"][0]["citation"]["page_number"] == 2

        docx_up = client.post(
            f"/api/v1/projects/{pid}/knowledge/documents/upload",
            headers=h,
            files={
                "file": (
                    "risk_rules.docx",
                    build_docx_bytes(),
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
            data={"knowledge_base_id": str(kb_id), "category": "business_doc"},
        )
        assert docx_up.status_code == 201 and docx_up.json()["source_type"] == "docx"
        docx_hit = client.post(
            f"/api/v1/projects/{pid}/knowledge/search",
            headers=h,
            json={"query": "RISK_001 冻结出金", "knowledge_base_id": kb_id, "source_types": ["docx"]},
        ).json()
        assert len(docx_hit["hits"]) >= 1 and "RISK_001" in docx_hit["hits"][0]["content"]

        xlsx_up = client.post(
            f"/api/v1/projects/{pid}/knowledge/documents/upload",
            headers=h,
            files={
                "file": (
                    "error_codes.xlsx",
                    build_xlsx_bytes(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
            data={"knowledge_base_id": str(kb_id), "category": "tech_doc"},
        )
        assert xlsx_up.status_code == 201 and xlsx_up.json()["source_type"] == "xlsx"
        xlsx_hit = client.post(
            f"/api/v1/projects/{pid}/knowledge/search",
            headers=h,
            json={"query": "ERR_PAY_409 幂等冲突", "knowledge_base_id": kb_id, "source_types": ["xlsx"]},
        ).json()
        assert len(xlsx_hit["hits"]) >= 1 and "ERR_PAY_409" in xlsx_hit["hits"][0]["content"]

        openapi_yaml = (
            "openapi: 3.0.3\n"
            "info:\n  title: 支付网关API\n  version: 1.0.0\n"
            "paths:\n  /v1/refunds:\n    post:\n      summary: 发起退款申请\n"
            "      description: 提交订单退款，强制幂等键校验\n"
            "      responses:\n        '200':\n          description: 退款受理成功\n"
        ).encode()
        oa_up = client.post(
            f"/api/v1/projects/{pid}/knowledge/documents/upload",
            headers=h,
            files={"file": ("payment_openapi.yaml", openapi_yaml, "application/yaml")},
            data={"knowledge_base_id": str(kb_id), "category": "api_doc"},
        )
        assert oa_up.status_code == 201 and oa_up.json()["source_type"] == "openapi"

        # 9. 项目业务资产授权同步（未授权拦截 403 -> 显式授权同步成功 -> 可混合检索）
        client.post(
            f"/api/v1/projects/{pid}/defects",
            headers=h,
            json={"title": "退款并发重放导致重复入账", "severity": "critical", "reproduction_steps": "并发发送两次退款请求"},
        )
        unauth_sync = client.post(
            f"/api/v1/projects/{pid}/knowledge/sync-business-assets",
            headers=h,
            json={"knowledge_base_id": kb_id, "asset_types": ["defect"], "authorized": False},
        )
        assert unauth_sync.status_code == 403

        not_wl_sync = client.post(
            f"/api/v1/projects/{pid}/knowledge/sync-business-assets",
            headers=h,
            json={"knowledge_base_id": kb_id, "asset_types": ["project_overview"], "authorized": True},
        )
        assert not_wl_sync.status_code == 403

        ok_sync = client.post(
            f"/api/v1/projects/{pid}/knowledge/sync-business-assets",
            headers=h,
            json={"knowledge_base_id": kb_id, "asset_types": ["defect"], "authorized": True},
        )
        assert ok_sync.status_code == 200 and ok_sync.json()["synced_count"] == 1
        # 再次同步未变化资产自动跳过
        ok_sync_again = client.post(
            f"/api/v1/projects/{pid}/knowledge/sync-business-assets",
            headers=h,
            json={"knowledge_base_id": kb_id, "asset_types": ["defect"], "authorized": True},
        )
        assert ok_sync_again.status_code == 200 and ok_sync_again.json()["skipped_unchanged"] == 1

        # 10. 批量软删除（立即从检索消失） -> 回收站恢复（重新可检） -> 物理硬删除（切片清空）
        del_resp = client.post(
            f"/api/v1/projects/{pid}/knowledge/documents/batch-delete",
            headers=h,
            json={"document_ids": [xlsx_up.json()["id"]], "hard_delete": False},
        )
        assert del_resp.status_code == 200 and del_resp.json()["affected_documents"] == 1
        after_del = client.post(
            f"/api/v1/projects/{pid}/knowledge/search",
            headers=h,
            json={"query": "ERR_PAY_409", "knowledge_base_id": kb_id, "source_types": ["xlsx"]},
        ).json()
        assert after_del["total_hits"] == 0

        restore_resp = client.post(
            f"/api/v1/projects/{pid}/knowledge/documents/restore",
            headers=h,
            json={"document_ids": [xlsx_up.json()["id"]]},
        )
        assert restore_resp.status_code == 200 and restore_resp.json()["restored_documents"] == 1
        after_restore = client.post(
            f"/api/v1/projects/{pid}/knowledge/search",
            headers=h,
            json={"query": "ERR_PAY_409", "knowledge_base_id": kb_id, "source_types": ["xlsx"]},
        ).json()
        assert after_restore["total_hits"] >= 1

        hard_del = client.post(
            f"/api/v1/projects/{pid}/knowledge/documents/batch-delete",
            headers=h,
            json={"document_ids": [xlsx_up.json()["id"]], "hard_delete": True},
        )
        assert hard_del.status_code == 200
        with engine.connect() as conn:
            left = conn.execute(
                text("SELECT count(*) FROM knowledge_chunks WHERE document_id = :did"),
                {"did": xlsx_up.json()["id"]},
            ).scalar_one()
            assert left == 0

        # 11. 权限隔离验证：非成员用户访问 404；隔离项目 B 查不到项目 A 知识
        assert client.post(f"/api/v1/projects/{pid}/knowledge/search", headers=h_out, json={"query": "支付回调"}).status_code == 404
        iso_res = client.post(f"/api/v1/projects/{pid_b}/knowledge/search", headers=h, json={"query": "支付回调幂等"}).json()
        assert iso_res["total_hits"] == 0

        # 12. 模型服务异常处理与失败重试恢复验证
        model_srv.embed_fail = True
        fail_doc = client.post(
            f"/api/v1/projects/{pid}/knowledge/documents",
            headers=h,
            json={"title": "容灾演练手册", "content": "主库宕机时应在 30 秒内切换备库。", "knowledge_base_id": kb_id},
        )
        assert fail_doc.status_code == 502 and fail_doc.json()["code"] == "EMBEDDING_SERVICE_ERROR"
        failed_docs = client.get(f"/api/v1/projects/{pid}/knowledge/documents?index_status=failed", headers=h).json()
        assert len(failed_docs) == 1 and failed_docs[0]["index_error"] != ""

        # 恢复 Embedding 服务后触发批量失败重试 -> 成功变为 indexed
        model_srv.embed_fail = False
        retry_res = client.post(f"/api/v1/projects/{pid}/knowledge/documents/retry-failed", headers=h)
        assert retry_res.status_code == 200 and len(retry_res.json()["succeeded_ids"]) == 1

        # Rerank 服务故障时安全降级回退 RRF 排序且不伪造 rerank_score
        model_srv.rerank_fail = True
        degraded = client.post(
            f"/api/v1/projects/{pid}/knowledge/search",
            headers=h,
            json={"query": "主库宕机切换备库", "knowledge_base_id": kb_id, "rerank": True},
        )
        assert degraded.status_code == 200
        assert degraded.json()["total_hits"] >= 1
        assert degraded.json()["hits"][0]["rerank_score"] is None
        model_srv.rerank_fail = False

        # 13. Agent 统一知识检索 Tool 接口验收（确认返回结构完整、不注入全文）
        assert "search_knowledge" in PLATFORM_TOOLS
        from app.core.database import SessionLocal
        from app.core.deps import AuthContext
        from app.modules.system.models import User

        with SessionLocal() as db:
            user = db.query(User).filter(User.username == "rag_owner").one()
            agent_auth = AuthContext(user_id=user.id, username=user.username, is_admin=False)
            tool_out = PLATFORM_TOOLS["search_knowledge"].handler(
                db,
                agent_auth,
                pid,
                {"query": "支付回调幂等", "knowledge_base_id": kb_id, "categories": ["requirement"], "top_k": 2},
            )
            assert tool_out["total_hits"] >= 1
            assert "UNTRUSTED_KNOWLEDGE" in tool_out["trust_boundary_notice"]
            first_hit = tool_out["hits"][0]
            for key in (
                "document_id",
                "document_version",
                "chunk_id",
                "source_ref",
                "page_number",
                "content",
                "recall_score",
                "rerank_score",
                "permission_scope",
                "citation",
            ):
                assert key in first_hit
    finally:
        model_srv.stop()
