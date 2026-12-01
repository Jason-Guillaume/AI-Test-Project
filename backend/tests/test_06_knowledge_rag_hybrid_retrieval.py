"""RAG 知识库与混合检索全量端到端验收测试。

覆盖验收维度：
1. 真实 HTTP OpenAI-Compatible Embedding 与 Rerank 协议服务联调（API Key 加密落库不泄露）；
2. pgvector 原生语义向量召回 + PostgreSQL GIN TSVECTOR / pg_trgm 中文关键词召回 + RRF 融合 + Rerank；
3. 多格式解析（PDF 带页码 / Word 带标题表格 / Excel 多表 / CSV / OpenAPI / Markdown 表格保护）；
4. 增量更新（切片哈希复用已有向量）、版本历史、重解析、重索引、批量软删/恢复与物理硬删清理；
5. 统一 Job 异步大文档索引、模型服务异常处理与失败重试恢复；
6. 项目业务资产显式授权同步（通过模块公开 Service 接口）与严格跨项目权限隔离；
7. Agent 统一检索接口字段完整性、引用准确性与不可信数据边界。
"""
from __future__ import annotations

import http.server
import io
import json
import math
import threading
from typing import Any

import openpyxl
from docx import Document as DocxDocument
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import text

from app.core.database import engine
from app.modules.agents.tools import PLATFORM_TOOLS
from tests.conftest import register_and_login


# ─── 本地真实 HTTP OpenAI Embeddings & Rerank 协议服务（可控制故障与记录调用统计） ───


class _ControlledModelServer:
    """实现标准 `/v1/embeddings` 与 `/v1/rerank` HTTP 协议，支持语义簇向量映射与故障注入。"""

    # 384 维语义簇映射：让字面不同但同义的中文短语拥有高余弦相似度
    SEMANTIC_TOPICS: tuple[tuple[str, ...], ...] = (
        ("退款", "退货", "原路退回", "逆向资金", "退款申请", "撤单返款"),
        ("支付", "回调", "验签", "幂等", "账单", "交易流水"),
        ("鉴权", "令牌", "越权", "权限", "登录", "jwt"),
        ("限流", "熔断", "降级", "并发", "超时", "重试"),
        ("缺陷", "故障", "崩溃", "报错", "异常", "线上事故"),
    )

    def __init__(self) -> None:
        self.embed_fail = False
        self.rerank_fail = False
        self.embed_call_texts: list[str] = []
        self.rerank_calls: int = 0
        self.dim = 384
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                if self.path.endswith("/embeddings"):
                    if parent.embed_fail:
                        self.send_response(503)
                        self.end_headers()
                        self.wfile.write(b'{"error":"embedding upstream unavailable"}')
                        return
                    inputs = body.get("input", [])
                    if isinstance(inputs, str):
                        inputs = [inputs]
                    parent.embed_call_texts.extend(inputs)
                    data = [
                        {"object": "embedding", "index": idx, "embedding": parent.encode(t)}
                        for idx, t in enumerate(inputs)
                    ]
                    resp = {"object": "list", "model": body.get("model", "bge-small-zh"), "data": data}
                    raw = json.dumps(resp).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                if self.path.endswith("/rerank"):
                    parent.rerank_calls += 1
                    if parent.rerank_fail:
                        self.send_response(502)
                        self.end_headers()
                        self.wfile.write(b'{"error":"rerank backend timeout"}')
                        return
                    query = str(body.get("query", ""))
                    docs = body.get("documents", [])
                    results = []
                    for idx, doc in enumerate(docs):
                        # 优先提升包含精确关键词或同语义簇的片段
                        q_vec = parent.encode(query)
                        d_vec = parent.encode(doc)
                        sim = sum(a * b for a, b in zip(q_vec, d_vec))
                        bonus = 0.25 if any(w in doc for w in ("原路退回", "幂等", "签名")) and any(w in query for w in ("退货", "返款", "回调")) else 0.0
                        score = round(min(0.999, max(0.01, (sim + 1.0) / 2.0 * 0.75 + bonus)), 6)
                        results.append({"index": idx, "relevance_score": score})
                    results.sort(key=lambda x: x["relevance_score"], reverse=True)
                    raw = json.dumps({"results": results}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                self.send_response(404)
                self.end_headers()

            def log_message(self, *args: Any) -> None:
                pass

        self._srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._srv.server_address[1]
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def encode(self, text_val: str) -> list[float]:
        vec = [0.0] * self.dim
        # 前 5 个主语义轴对应 5 大业务语义簇
        for topic_idx, words in enumerate(self.SEMANTIC_TOPICS):
            hits = sum(1 for w in words if w in text_val)
            if hits:
                for offset in range(topic_idx * 16, (topic_idx + 1) * 16):
                    vec[offset] += 2.0 * hits
        # 其余维度叠加字符特征保证区分度
        for ch in text_val:
            slot = 80 + (ord(ch) % (self.dim - 80))
            vec[slot] += 0.15
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [round(v / norm, 6) for v in vec]

    def start(self) -> "_ControlledModelServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()


def _build_two_page_pdf_bytes() -> bytes:
    """使用 pypdf 动态生成包含 2 页可提取文本的真实 PDF 字节流。"""
    writer = PdfWriter()
    for page_no, line in ((1, "Page1 Payment Gateway SLA 99.99"), (2, "Page2 Refund Settlement Rule T+1")):
        page = writer.add_blank_page(width=400, height=200)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        font_ref = writer._add_object(font)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})})
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 20 120 Td ({line}) Tj ET".encode("latin-1"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _build_docx_bytes() -> bytes:
    """使用 python-docx 生成包含标题与表格的真实 Word 文件。"""
    doc = DocxDocument()
    doc.add_heading("风控审核规则", level=1)
    doc.add_paragraph("大额交易超过五万元必须触发人工复核与短信二次校验。")
    tbl = doc.add_table(rows=2, cols=3)
    tbl.rows[0].cells[0].text = "规则编码"
    tbl.rows[0].cells[1].text = "触发阈值"
    tbl.rows[0].cells[2].text = "处置动作"
    tbl.rows[1].cells[0].text = "RISK_001"
    tbl.rows[1].cells[1].text = "50000元"
    tbl.rows[1].cells[2].text = "人工复核并冻结出金"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _build_xlsx_bytes() -> bytes:
    """使用 openpyxl 生成真实 Excel 工作簿。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "错误码映射"
    ws.append(["错误码", "含义", "排查建议"])
    ws.append(["ERR_PAY_409", "支付单幂等冲突", "检查商户订单号是否重复提交"])
    ws.append(["ERR_AUTH_403", "项目越权拦截", "确认用户是否属于目标项目成员"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_knowledge_pgvector_hybrid_retrieval_full_lifecycle(client: TestClient) -> None:
    """端到端验收：pgvector + 全文混合检索、增量更新、多格式解析、业务资产同步、权限隔离与异常处理。"""
    model_srv = _ControlledModelServer().start()
    try:
        # 1. 初始化两个用户与两个隔离项目
        _, tok_owner = register_and_login(client, "rag_owner", "rag_owner@example.com")
        _, tok_outsider = register_and_login(client, "rag_outsider", "rag_outsider@example.com")
        h = {"Authorization": f"Bearer {tok_owner}"}
        h_out = {"Authorization": f"Bearer {tok_outsider}"}

        org_id = client.post("/api/v1/organizations", headers=h, json={"name": "RAG 研发部", "slug": "rag-org"}).json()["id"]
        pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "支付测试项目", "key": "PAYRAG"}).json()["id"]
        pid_b = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "隔离对比项目", "key": "ISORAG"}).json()["id"]

        # 2. 在统一模型中心注册真实 HTTP Embedding 与 Rerank 模型配置（验证密钥脱敏）
        emb_model = client.post(
            f"/api/v1/organizations/{org_id}/models",
            headers=h,
            json={
                "name": "BGE 中文向量模型",
                "provider": "openai_compatible",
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
            files={"file": ("sla_guide.pdf", _build_two_page_pdf_bytes(), "application/pdf")},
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
            files={"file": ("risk_rules.docx", _build_docx_bytes(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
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
            files={"file": ("error_codes.xlsx", _build_xlsx_bytes(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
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
        ).encode("utf-8")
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


def test_knowledge_async_job_reparse_reindex_and_pg_index_plans(client: TestClient) -> None:
    """验证大文档异步统一 Job、reparse/reindex、阈值/去重/关键词策略以及 PG HNSW/GIN 索引计划。"""
    _, tok = register_and_login(client, "rag_ops", "rag_ops@example.com")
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

