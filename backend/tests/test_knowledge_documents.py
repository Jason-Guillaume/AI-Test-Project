"""知识库异步文档索引、重解析/重索引、关键词检索策略与 PostgreSQL 索引计划验收测试。"""
from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.database import engine
from tests.conftest import create_admin_and_login


def test_knowledge_async_job_reparse_reindex_and_pg_index_plans(client: TestClient) -> None:
    """验证大文档异步统一 Job、reparse/reindex、阈值/去重/关键词策略以及 PG HNSW/GIN 索引计划。"""
    _, tok = create_admin_and_login(client, "rag_ops", "rag_ops@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org_id = client.post("/api/v1/organizations", headers=h, json={"name": "索引治理部", "slug": "rag-ops-org"}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "检索治理项目", "key": "RAGOPS"}).json()["id"]

    # 1. 异步后台索引（TestClient 会在响应结束后同步执行 BackgroundTasks，完整覆盖后台 Session 链路）
    async_doc = client.post(
        f"/api/v1/projects/{pid}/knowledge/documents",
        headers=h,
        json={
            "title": "接口自动化测试规范",
            "content": "# 第一章 契约规范\n\n接口变更必须先通过 OpenAPI 契约测试。\n\n# 第二章 灰度发布\n\n核心支付接口发布前需完成回归测试与压测。",
            "category": "test_standard",
            "async_index": True,
        },
    )
    assert async_doc.status_code == 201
    doc_id = async_doc.json()["id"]
    job_id = async_doc.json()["last_job_id"]
    assert job_id is not None

    docs = client.get(f"/api/v1/projects/{pid}/knowledge/documents", headers=h).json()
    target = next(d for d in docs if d["id"] == doc_id)
    assert target["index_status"] == "indexed" and target["chunk_count"] >= 2

    jobs = client.get(f"/api/v1/projects/{pid}/jobs", headers=h).json()["items"]
    idx_job = next(j for j in jobs if j["id"] == job_id)
    assert idx_job["job_type"] == "knowledge_index" and idx_job["status"] == "succeeded"

    # 2. reparse 与 reindex 验证
    rp = client.post(f"/api/v1/projects/{pid}/knowledge/documents/{doc_id}/reparse", headers=h)
    assert rp.status_code == 200 and rp.json()["index_status"] == "indexed"
    ri = client.post(f"/api/v1/projects/{pid}/knowledge/documents/{doc_id}/reindex", headers=h)
    assert ri.status_code == 200 and ri.json()["index_status"] == "indexed"

    # 3. 验证 keyword_strategy (fts_only / trgm_only)、deduplicate_by_document 与 score_threshold
    fts_res = client.post(
        f"/api/v1/projects/{pid}/knowledge/search",
        headers=h,
        json={
            "query": "OpenAPI 契约测试 灰度发布",
            "use_vector": False,
            "use_keyword": True,
            "keyword_strategy": "fts_only",
            "deduplicate_by_document": True,
            "top_k": 5,
        },
    ).json()
    assert fts_res["total_hits"] == 1

    trgm_res = client.post(
        f"/api/v1/projects/{pid}/knowledge/search",
        headers=h,
        json={
            "query": "灰度发布 回归测试",
            "use_vector": False,
            "use_keyword": True,
            "keyword_strategy": "trgm_only",
            "top_k": 5,
        },
    ).json()
    assert trgm_res["total_hits"] >= 1

    high_thresh = client.post(
        f"/api/v1/projects/{pid}/knowledge/search",
        headers=h,
        json={"query": "OpenAPI", "score_threshold": 0.99999, "top_k": 5},
    ).json()
    assert high_thresh["total_hits"] == 0

    # 4. PostgreSQL EXPLAIN 验证 HNSW 256 维向量索引与 GIN TSVECTOR 索引均真实生效
    zero_vec = "[" + ",".join(["0.0625"] * 256) + "]"
    with engine.connect() as conn:
        conn.execute(text("SET LOCAL enable_seqscan = off;"))
        hnsw_plan = "\n".join(
            conn.execute(
                text(
                    "EXPLAIN SELECT id FROM knowledge_chunks "
                    "WHERE embedding_dim = 256 AND is_active = true "
                    "ORDER BY (embedding::vector(256)) <=> CAST(:q AS vector(256)) LIMIT 5"
                ),
                {"q": zero_vec},
            ).scalars().all()
        )
        assert "ix_kchunk_emb_hnsw_256" in hnsw_plan

        gin_plan = "\n".join(
            conn.execute(
                text(
                    "EXPLAIN SELECT id FROM knowledge_chunks "
                    "WHERE search_tsv @@ to_tsquery('simple', 'openapi | 灰度发布')"
                )
            ).scalars().all()
        )
        assert "ix_kchunk_search_tsv_gin" in gin_plan
