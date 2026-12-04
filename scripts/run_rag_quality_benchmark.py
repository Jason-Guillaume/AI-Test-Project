#!/usr/bin/env python3
"""运行 36 条中文领域标注检索基准，对比 Keyword / Vector / Hybrid / Hybrid+Rerank 指标与耗时。

输出 JSON 基准结果，供 docs/v2/rag-ecosystem/retrieval-quality.md 引用真实实测数据。
"""
from __future__ import annotations

import json
import math
import os
import statistics
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault(
    "DATABASE_URL",
    os.getenv("TEST_DATABASE_URL", "postgresql+psycopg://atp_v2:atp_v2_dev_pass@127.0.0.1:5433/testplatform_v2_test"),
)
os.environ["ENVIRONMENT"] = "test"
os.environ["SECRET_KEY"] = "test-v2-secret-key-at-least-32-characters-long"

from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from alembic import command  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.database import engine  # noqa: E402
from app.main import create_app  # noqa: E402
from tests.conftest import create_admin_and_login  # noqa: E402
from tests.helpers.knowledge_fixtures import ControlledModelServer  # noqa: E402
from tests.helpers.rag_benchmark_corpus import BENCHMARK_DOCS, BENCHMARK_QUERIES  # noqa: E402


def _dcg_at_k(rels: list[int], k: int) -> float:
    return sum((rel / math.log2(idx + 2)) for idx, rel in enumerate(rels[:k]) if rel > 0)


def _evaluate_query_hits(
    retrieved_keys: list[str], relevant: tuple[str, ...], k: int = 5
) -> tuple[float, float, float]:
    if not relevant:
        return 1.0, 1.0, 1.0
    rel_set = set(relevant)
    top_keys = retrieved_keys[:k]
    recall = len(set(top_keys) & rel_set) / len(rel_set)
    mrr = 0.0
    for idx, key in enumerate(top_keys, start=1):
        if key in rel_set:
            mrr = 1.0 / idx
            break
    rels = [1 if key in rel_set else 0 for key in top_keys]
    ideal = [1] * min(len(rel_set), k)
    ndcg = _dcg_at_k(rels, k) / _dcg_at_k(ideal, k) if ideal else 0.0
    return recall, mrr, ndcg


def _run_mode_eval(
    client: TestClient,
    headers: dict[str, str],
    pid: int,
    kb_id: int,
    title_to_key: dict[str, str],
    *,
    mode_name: str,
    retrieval_mode: str,
    rerank: bool,
) -> dict[str, Any]:
    recalls: list[float] = []
    mrrs: list[float] = []
    ndcgs: list[float] = []
    latencies: list[float] = []
    failures: list[dict[str, Any]] = []
    oos_top_scores: list[float] = []

    for q in BENCHMARK_QUERIES:
        resp = client.post(
            f"/api/v1/projects/{pid}/knowledge/search",
            headers=headers,
            json={
                "query": q.query,
                "knowledge_base_id": kb_id,
                "retrieval_mode": retrieval_mode,
                "rerank": rerank,
                "top_k": 5,
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        latencies.append(float(data["latency_ms"]))
        retrieved = [title_to_key.get(h["title"], "") for h in data["hits"]]
        if not q.relevant_doc_keys:
            oos_top_scores.append(float(data["hits"][0]["score"]) if data["hits"] else 0.0)
            continue
        r5, mrr5, ndcg5 = _evaluate_query_hits(retrieved, q.relevant_doc_keys, k=5)
        recalls.append(r5)
        mrrs.append(mrr5)
        ndcgs.append(ndcg5)
        if r5 < 1.0 or mrr5 < 1.0:
            failures.append(
                {
                    "query_id": q.query_id,
                    "bucket": q.bucket,
                    "query": q.query,
                    "expected": list(q.relevant_doc_keys),
                    "got_top3": retrieved[:3],
                    "recall_at_5": round(r5, 3),
                    "mrr_at_5": round(mrr5, 3),
                }
            )

    sorted_lat = sorted(latencies)
    p95_idx = min(len(sorted_lat) - 1, int(len(sorted_lat) * 0.95))
    return {
        "mode": mode_name,
        "scored_queries": len(recalls),
        "recall_at_5": round(statistics.mean(recalls), 4),
        "mrr_at_5": round(statistics.mean(mrrs), 4),
        "ndcg_at_5": round(statistics.mean(ndcgs), 4),
        "latency_p50_ms": round(statistics.median(sorted_lat), 2),
        "latency_p95_ms": round(sorted_lat[p95_idx], 2),
        "oos_avg_top_score": round(statistics.mean(oos_top_scores), 4) if oos_top_scores else 0.0,
        "failure_count": len(failures),
        "sample_failures": failures[:8],
    }


def main() -> int:
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")

    settings.OUTBOUND_ALLOWED_HOSTS = "127.0.0.1"
    srv = ControlledModelServer().start()
    try:
        client = TestClient(create_app())
        _, tok = create_admin_and_login(client, "bench_admin", "bench_admin@example.com")
        h = {"Authorization": f"Bearer {tok}"}
        org_id = client.post("/api/v1/organizations", headers=h, json={"name": "基准部", "slug": "rag-bench"}).json()["id"]
        pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "基准项目", "key": "BENCH"}).json()["id"]

        emb = client.post(
            f"/api/v1/organizations/{org_id}/models", headers=h,
            json={"name": "Benchmark Emb", "provider": "openai_compatible", "model_kind": "embedding", "base_url": f"http://127.0.0.1:{srv.port}/v1", "model_id": "controlled-bge-384", "api_key": "sk-bench"},
        ).json()
        rr = client.post(
            f"/api/v1/organizations/{org_id}/models", headers=h,
            json={"name": "Benchmark Rerank", "provider": "openai_compatible", "model_kind": "rerank", "base_url": f"http://127.0.0.1:{srv.port}/v1", "model_id": "controlled-rerank", "api_key": "sk-bench"},
        ).json()
        kb = client.post(
            f"/api/v1/projects/{pid}/knowledge/bases", headers=h,
            json={"name": "基准知识库", "embedding_model_id": emb["id"], "rerank_model_id": rr["id"], "is_default": True},
        ).json()

        title_to_key: dict[str, str] = {}
        for d in BENCHMARK_DOCS:
            title_to_key[d.title] = d.doc_key
            res = client.post(
                f"/api/v1/projects/{pid}/knowledge/documents", headers=h,
                json={"title": d.title, "content": d.content, "category": d.category, "knowledge_base_id": kb["id"]},
            )
            assert res.status_code == 201, res.text

        modes = (
            ("keyword_only", "keyword_only", False),
            ("vector_only", "vector_only", False),
            ("hybrid_rrf", "hybrid", False),
            ("hybrid_rrf+rerank", "hybrid", True),
        )
        results = [
            _run_mode_eval(client, h, pid, kb["id"], title_to_key, mode_name=m, retrieval_mode=rm, rerank=use_rr)
            for m, rm, use_rr in modes
        ]
        summary = {
            "corpus_documents": len(BENCHMARK_DOCS),
            "total_queries": len(BENCHMARK_QUERIES),
            "scored_positive_queries": sum(1 for q in BENCHMARK_QUERIES if q.relevant_doc_keys),
            "negative_oos_queries": sum(1 for q in BENCHMARK_QUERIES if not q.relevant_doc_keys),
            "encoder_note": "LOCAL CONTROLLED ENCODER FIXTURE (NOT REAL PRODUCTION MODEL QUALITY)",
            "results": results,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    finally:
        srv.stop()


if __name__ == "__main__":
    raise SystemExit(main())
