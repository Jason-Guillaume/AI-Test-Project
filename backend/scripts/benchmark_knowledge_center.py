"""知识中心大规模文档（>=300 篇、>=2000 章节）性能与查询开销可复现基准脚本。

运行方式：
    cd backend && .venv/bin/python scripts/benchmark_knowledge_center.py
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import resource
import sys
import time
import uuid
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

DEFAULT_TEST_DB_URL = "postgresql+psycopg://atp_v2:atp_v2_dev_pass@127.0.0.1:5433/testplatform_v2_test"
os.environ.setdefault("DATABASE_URL", os.getenv("TEST_DATABASE_URL", DEFAULT_TEST_DB_URL))
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("SECRET_KEY", "bench-v2-secret-key-at-least-32-characters-long")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402

from app.core.database import SessionLocal, engine  # noqa: E402
from app.core.security import create_access_token, hash_password  # noqa: E402
from app.main import create_app  # noqa: E402
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument, KnowledgeDocumentVersion  # noqa: E402
from app.modules.knowledge.reader.projection import build_document_projection  # noqa: E402
from app.modules.knowledge.reader_models import KnowledgeSection  # noqa: E402
from app.modules.knowledge.summaries.jobs import set_summary_llm_adapter  # noqa: E402
from app.modules.projects.models import Project, ProjectMember  # noqa: E402
from app.modules.system.models import Organization, OrganizationMember, User  # noqa: E402

DOC_COUNT = 305
SECTIONS_PER_BULK_DOC = 7
WARM_ITERATIONS = 10


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _rss_mb() -> float:
    """获取当前进程峰值常驻内存（MB，兼容 macOS 字节与 Linux KB）。"""
    raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    divisor = (1024.0 * 1024.0) if sys.platform == "darwin" else 1024.0
    return round(raw / divisor, 2)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(len(ordered) * pct) - 1))
    return round(ordered[idx], 2)


def _build_special_docs(project_id: int, kb_id: int, user_id: int) -> list[KnowledgeDocument]:
    """构造 3 篇代表性边界文档：中英长文档、重复标题文档、无标题纯文本文档。"""
    long_content = "\n\n".join(
        f"# 第 {i} 章 订单风控模块 OrderRisk-{i}\n"
        f"定义 OrderRisk-{i} 限额、幂等键与熔断规则。单笔上限 {i * 1000} 元，不得绕过核验。\n"
        f"## 边界条件 EdgeCase-{i}\n并发超过 {i * 50} QPS 触发退避降级并保留审计日志。"
        for i in range(1, 11)
    )
    dup_content = "\n\n".join(
        [
            "## 概述\n第一段重复标题正文。",
            "## 约束\n第一段约束：禁止空密码。",
            "## 概述\n第二段重复标题正文。",
            "## 约束\n第二段约束：超时不得大于 30s。",
            "## 概述\n第三段重复标题正文。",
            "## 约束\n第三段约束：仅限测试环境启用。",
        ]
    )
    plain_content = "这是一篇完全没有标题结构的纯文本需求说明，用于验证合成章节投影与偏移锚点。" * 8
    specs = [
        ("中英混合超长技术规格书", "tech_doc", long_content),
        ("重复标题与边界约束文档", "requirement", dup_content),
        ("无标题纯文本业务说明", "general", plain_content),
    ]
    return [
        KnowledgeDocument(
            project_id=project_id,
            knowledge_base_id=kb_id,
            title=title,
            category=category,
            source_type="markdown",
            source_origin="manual",
            content=content,
            content_hash=_sha256(content),
            current_version=1,
            index_status="indexed",
            parse_status="parsed",
            keyword_status="indexed",
            vector_status="indexed",
            chunk_count=6,
            created_by=user_id,
        )
        for title, category, content in specs
    ]


def _seed_bulk_docs_and_sections(db, *, proj_id: int, kb_id: int, user_id: int, count: int) -> tuple[list[int], int]:
    """批量写入常规知识文档及其规范化章节投影。"""
    categories = ("requirement", "api_doc", "test_case", "tech_doc", "defect", "general")
    bulk_docs: list[KnowledgeDocument] = []
    for idx in range(count):
        body = f"# 模块文档 {idx}\n基准测试正文 {idx}，用于验证目录分页与大规模章节隔离检索。"
        bulk_docs.append(
            KnowledgeDocument(
                project_id=proj_id,
                knowledge_base_id=kb_id,
                title=f"基准知识文档-{idx:03d}",
                category=categories[idx % len(categories)],
                source_type="markdown",
                source_origin="manual",
                content=body,
                content_hash=_sha256(body),
                current_version=1,
                index_status="indexed",
                parse_status="parsed",
                keyword_status="indexed",
                vector_status="indexed",
                chunk_count=SECTIONS_PER_BULK_DOC,
                created_by=user_id,
            )
        )
    db.add_all(bulk_docs)
    db.flush()

    bulk_sections: list[KnowledgeSection] = []
    for doc in bulk_docs:
        for ord_idx in range(SECTIONS_PER_BULK_DOC):
            txt = f"文档 {doc.id} 第 {ord_idx + 1} 节规范化正文内容，含中文与 English 标识。"
            ehash = _sha256(txt)
            bulk_sections.append(
                KnowledgeSection(
                    project_id=proj_id,
                    knowledge_base_id=kb_id,
                    document_id=doc.id,
                    document_version=1,
                    projection_revision="proj:bench-v1",
                    section_key=f"sec-{ord_idx}",
                    title=f"章节 {ord_idx + 1}",
                    ordinal=ord_idx,
                    depth=1,
                    heading_path=f"章节 {ord_idx + 1}",
                    normalized_text=txt,
                    blocks_json=[
                        {
                            "block_id": f"b-{ord_idx}",
                            "block_type": "paragraph",
                            "text": txt,
                            "start_offset": 0,
                            "end_offset": len(txt),
                            "page_number": None,
                            "excerpt_hash": ehash,
                        }
                    ],
                    content_hash=ehash,
                    source_content_hash=doc.content_hash,
                    parser_fingerprint="bench-md-v1",
                    is_active=True,
                )
            )
    db.add_all(bulk_sections)
    return [d.id for d in bulk_docs[:25]], len(bulk_sections)


def _seed_benchmark_dataset(db) -> dict[str, Any]:
    """写入隔离组织/项目、305 篇文档及 >=2000 条阅读章节投影。"""
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"kc_bench_{suffix}",
        email=f"kc_bench_{suffix}@example.com",
        full_name="性能基准用户",
        password_hash=hash_password("BenchPass123!"),
        is_active=True,
        is_admin=False,
    )
    db.add(user)
    db.flush()

    org = Organization(name=f"基准组织-{suffix}", slug=f"kc-bench-org-{suffix}", created_by=user.id)
    db.add(org)
    db.flush()
    db.add(OrganizationMember(organization_id=org.id, user_id=user.id, role="member"))

    proj = Project(organization_id=org.id, name=f"基准项目-{suffix}", key=f"BK{suffix[:6]}", created_by=user.id)
    db.add(proj)
    db.flush()
    db.add(ProjectMember(project_id=proj.id, user_id=user.id, role="tester"))

    kb = KnowledgeBase(project_id=proj.id, name="基准知识库", category="tech_doc", is_default=True, created_by=user.id)
    db.add(kb)
    db.flush()

    special_docs = _build_special_docs(proj.id, kb.id, user.id)
    db.add_all(special_docs)
    db.flush()

    total_sections = 0
    for sdoc in special_docs:
        db.add(
            KnowledgeDocumentVersion(
                document_id=sdoc.id,
                project_id=proj.id,
                version_number=1,
                content_hash=sdoc.content_hash,
                content_snapshot=sdoc.content,
                change_note="基准初始化",
                chunk_count=sdoc.chunk_count,
                index_status="indexed",
                created_by=user.id,
            )
        )
        total_sections += len(build_document_projection(db, sdoc))

    batch_doc_ids, bulk_sec_cnt = _seed_bulk_docs_and_sections(
        db, proj_id=proj.id, kb_id=kb.id, user_id=user.id, count=DOC_COUNT - len(special_docs)
    )
    db.commit()
    token, _, _ = create_access_token(user_id=user.id, token_version=user.token_version)
    return {
        "user_id": user.id,
        "org_id": org.id,
        "project_id": proj.id,
        "kb_id": kb.id,
        "long_doc_id": special_docs[0].id,
        "batch_doc_ids": batch_doc_ids,
        "total_documents": DOC_COUNT,
        "total_sections": total_sections + bulk_sec_cnt,
        "headers": {"Authorization": f"Bearer {token}"},
    }


def _measure_endpoint(
    client: TestClient,
    method: str,
    url: str,
    headers: dict[str, str],
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    sql_counter: list[int],
) -> dict[str, Any]:
    """测量单个端点的冷启动耗时、热迭代 p50/p95/max、SQL 语句数与响应体积。"""
    def _once() -> tuple[float, int, int, Any]:
        sql_counter[0] = 0
        t0 = time.perf_counter()
        resp = client.request(method, url, headers=headers, params=params, json=json_body)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert resp.status_code == 200, f"{method} {url} 返回异常 {resp.status_code}: {resp.text[:300]}"
        return elapsed_ms, sql_counter[0], len(resp.content), resp.json()

    cold_ms, cold_sql, payload_bytes, first_body = _once()
    warm_latencies: list[float] = []
    warm_sql_counts: list[int] = []
    for _ in range(WARM_ITERATIONS):
        ms, qcnt, _, _ = _once()
        warm_latencies.append(ms)
        warm_sql_counts.append(qcnt)

    return {
        "cold_ms": round(cold_ms, 2),
        "warm_p50_ms": _percentile(warm_latencies, 0.50),
        "warm_p95_ms": _percentile(warm_latencies, 0.95),
        "warm_max_ms": round(max(warm_latencies), 2),
        "cold_sql_queries": cold_sql,
        "warm_sql_queries_avg": round(sum(warm_sql_counts) / len(warm_sql_counts), 2),
        "payload_bytes": payload_bytes,
        "_sample": first_body,
    }


def _run_benchmarks(client: TestClient, dataset: dict[str, Any], sql_counter: list[int]) -> dict[str, dict[str, Any]]:
    """依次压测知识中心 6 个核心只读与预览端点。"""
    pid, long_doc_id, headers = dataset["project_id"], dataset["long_doc_id"], dataset["headers"]
    endpoints: dict[str, dict[str, Any]] = {}
    endpoints["GET /overview"] = _measure_endpoint(
        client, "GET", f"/api/v1/projects/{pid}/knowledge/overview", headers, sql_counter=sql_counter
    )
    endpoints["GET /catalog"] = _measure_endpoint(
        client, "GET", f"/api/v1/projects/{pid}/knowledge/catalog", headers,
        params={"page": 1, "page_size": 20}, sql_counter=sql_counter,
    )
    sec_res = _measure_endpoint(
        client, "GET", f"/api/v1/projects/{pid}/knowledge/documents/{long_doc_id}/sections", headers,
        params={"page": 1, "page_size": 50}, sql_counter=sql_counter,
    )
    first_section_id = sec_res["_sample"]["items"][0]["id"]
    endpoints["GET /documents/{id}/sections"] = sec_res

    cnt_res = _measure_endpoint(
        client, "GET", f"/api/v1/projects/{pid}/knowledge/documents/{long_doc_id}/content", headers,
        params={"section_id": first_section_id}, sql_counter=sql_counter,
    )
    first_block = cnt_res["_sample"]["items"][0]
    endpoints["GET /documents/{id}/content"] = cnt_res

    endpoints["GET /evidence/resolve"] = _measure_endpoint(
        client,
        "GET",
        f"/api/v1/projects/{pid}/knowledge/evidence/resolve",
        headers,
        params={
            "document_id": long_doc_id,
            "document_version": 1,
            "section_id": first_section_id,
            "block_id": first_block["block_id"],
            "excerpt_hash": first_block["excerpt_hash"],
        },
        sql_counter=sql_counter,
    )
    prev_res = _measure_endpoint(
        client,
        "POST",
        f"/api/v1/projects/{pid}/knowledge/summary-jobs/preview",
        headers,
        json_body={"scope_type": "base", "knowledge_base_id": dataset["kb_id"], "document_ids": dataset["batch_doc_ids"]},
        sql_counter=sql_counter,
    )
    assert prev_res["_sample"]["document_count"] <= 20, "批量预览未遵守 <=20 篇上限"
    endpoints["POST /summary-jobs/preview"] = prev_res

    for metric in endpoints.values():
        metric.pop("_sample", None)
    return endpoints


def main() -> int:
    """执行知识中心性能基准测试，打印结构化 JSON 报告并在结束时清理测试数据。"""
    llm_calls = 0

    def _spy_llm(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal llm_calls
        llm_calls += 1
        raise RuntimeError("基准测试期间严禁触发 LLM 调用")

    sql_counter = [0]

    def _on_sql(*_args: Any) -> None:
        sql_counter[0] += 1

    set_summary_llm_adapter(_spy_llm)
    event.listen(engine, "before_cursor_execute", _on_sql)
    dataset: dict[str, Any] | None = None
    try:
        seed_t0 = time.perf_counter()
        with SessionLocal() as db:
            dataset = _seed_benchmark_dataset(db)
        seed_ms = round((time.perf_counter() - seed_t0) * 1000.0, 2)

        endpoints = _run_benchmarks(TestClient(create_app()), dataset, sql_counter)
        assert llm_calls == 0, f"检测到非法 LLM 调用次数: {llm_calls}"
        report = {
            "status": "PASS",
            "fixture": {
                "total_documents": dataset["total_documents"],
                "total_sections": dataset["total_sections"],
                "seed_ms": seed_ms,
                "warm_iterations": WARM_ITERATIONS,
            },
            "llm_calls": llm_calls,
            "peak_rss_mb": _rss_mb(),
            "endpoints": endpoints,
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    finally:
        event.remove(engine, "before_cursor_execute", _on_sql)
        set_summary_llm_adapter(None)
        if dataset is not None:
            with SessionLocal() as db:
                org = db.get(Organization, dataset["org_id"])
                if org is not None:
                    db.delete(org)
                user = db.get(User, dataset["user_id"])
                if user is not None:
                    db.delete(user)
                db.commit()


if __name__ == "__main__":
    raise SystemExit(main())
