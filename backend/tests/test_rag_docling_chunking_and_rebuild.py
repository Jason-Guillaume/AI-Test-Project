"""RAG-2/RAG-3 验收测试：Docling HybridChunker 适配与回退、Token 上限防截断、安全代际重建与回滚。"""
from __future__ import annotations

import http.server
import json
import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from tests.conftest import create_admin_and_login
from tests.helpers.knowledge_fixtures import (
    ControlledModelServer,
    build_docx_bytes,
    build_two_page_pdf_bytes,
    build_xlsx_bytes,
)


class _ControlledDoclingServer:
    """模拟 Docling Serve v1 `/v1/chunk/hybrid/file` 与 `/v1/convert/file` 协议。"""

    def __init__(self) -> None:
        self.fail = False
        self.calls: list[str] = []
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length:
                    self.rfile.read(length)
                parent.calls.append(self.path)
                if parent.fail:
                    self.send_response(503)
                    self.end_headers()
                    return
                if self.path.endswith("/v1/chunk/hybrid/file"):
                    body = {
                        "chunks": [
                            {
                                "text": "订单支付 SLA 99.99%，必须校验 RSA2 签名并启用幂等键防重。",
                                "headings": ["第1章 支付网关", "1.1 SLA 与幂等"],
                                "page_numbers": [1],
                                "num_tokens": 36,
                                "doc_items": [
                                    {"self_ref": "#/texts/1", "label": "text", "prov": [{"page_no": 1}]}
                                ],
                            },
                            {
                                "text": "| 规则编码 | 阈值 | 处置 |\n| --- | --- | --- |\n| RISK_001 | 50000元 | 冻结出金 |",
                                "headings": ["第2章 风控表格"],
                                "page_numbers": [2],
                                "num_tokens": 42,
                                "doc_items": [
                                    {"self_ref": "#/tables/0", "label": "table", "prov": [{"page_no": 2}]}
                                ],
                            },
                        ]
                    }
                    raw = json.dumps(body).encode("utf-8")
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

    def start(self) -> _ControlledDoclingServer:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()


def test_docling_hybrid_chunker_provenance_token_cap_and_contracts(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 Docling Serve HybridChunker 溯源保留、不可达回退、OpenAPI/XLSX 契约保护及最大 Token 硬上限。"""
    docling_srv = _ControlledDoclingServer().start()
    try:
        monkeypatch.setattr(settings, "OUTBOUND_ALLOWED_HOSTS", "127.0.0.1")
        monkeypatch.setenv("DOCLING_SERVE_URL", f"http://127.0.0.1:{docling_srv.port}")

        _, tok = create_admin_and_login(client, "rag_docling", "rag_docling@example.com")
        h = {"Authorization": f"Bearer {tok}"}
        org_id = client.post("/api/v1/organizations", headers=h, json={"name": "解析分块部", "slug": "rag-parse"}).json()["id"]
        pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "解析项目", "key": "PARSE"}).json()["id"]

        kb = client.post(
            f"/api/v1/projects/{pid}/knowledge/bases", headers=h,
            json={
                "name": "Docling 结构知识库",
                "chunking_config": {
                    "strategy": "docling_hybrid",
                    "unit": "tokens",
                    "max_size": 96,
                    "overlap": 16,
                    "max_embedding_tokens": 96,
                    "tokenizer_name": "cl100k_base",
                    "include_metadata_prefix": True,
                },
            },
        ).json()

        # 1. PDF 走 Docling Serve HybridChunker：保留 headings、page_numbers、doc_item_refs 与 table 类型
        pdf_up = client.post(
            f"/api/v1/projects/{pid}/knowledge/documents/upload", headers=h,
            files={"file": ("payment_sla.pdf", build_two_page_pdf_bytes(), "application/pdf")},
            data={"knowledge_base_id": str(kb["id"]), "category": "business_doc"},
        )
        assert pdf_up.status_code == 201, pdf_up.text
        pdf_doc = pdf_up.json()
        assert pdf_doc["parser_used"] == "docling_serve"
        assert pdf_doc["chunker_used"] == "docling_hybrid"
        chunks = client.get(f"/api/v1/projects/{pid}/knowledge/documents/{pdf_doc['id']}/chunks", headers=h).json()
        assert len(chunks) == 2
        assert chunks[0]["section_path"] == "第1章 支付网关 > 1.1 SLA 与幂等"
        assert chunks[0]["page_number"] == 1 and chunks[0]["doc_item_refs"][0]["self_ref"] == "#/texts/1"
        assert chunks[1]["chunk_type"] == "table" and chunks[1]["page_number"] == 2

        # 2. Docling 宕机时 DOCX 自动回退 python-docx，保留标题与表格
        docling_srv.fail = True
        docx_up = client.post(
            f"/api/v1/projects/{pid}/knowledge/documents/upload", headers=h,
            files={"file": ("risk.docx", build_docx_bytes(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
            data={"knowledge_base_id": str(kb["id"])},
        )
        assert docx_up.status_code == 201
        assert docx_up.json()["parser_used"] == "python-docx"
        assert docx_up.json()["chunker_used"] == "structure_aware_fallback"

        # 3. OpenAPI 契约（含 requestBody 与 responses）与 XLSX 多工作表保持契约完整
        openapi_spec = {
            "openapi": "3.0.3",
            "info": {"title": "订单支付接口", "version": "2.0"},
            "paths": {
                "/api/v1/refunds": {
                    "post": {
                        "summary": "发起退款申请",
                        "requestBody": {
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["order_no", "amount"],
                                        "properties": {"order_no": {"type": "string"}, "amount": {"type": "number"}},
                                    }
                                }
                            }
                        },
                        "responses": {"200": {"description": "退款单已受理"}},
                    }
                }
            },
        }
        api_doc = client.post(
            f"/api/v1/projects/{pid}/knowledge/documents", headers=h,
            json={"title": "退款 OpenAPI", "content": json.dumps(openapi_spec), "source_type": "openapi", "knowledge_base_id": kb["id"]},
        ).json()
        assert api_doc["chunker_used"] == "structure_aware_contract"
        api_chunks = client.get(f"/api/v1/projects/{pid}/knowledge/documents/{api_doc['id']}/chunks", headers=h).json()
        assert any("order_no" in c["content"] and "退款单已受理" in c["content"] for c in api_chunks)

        xlsx_up = client.post(
            f"/api/v1/projects/{pid}/knowledge/documents/upload", headers=h,
            files={"file": ("errors.xlsx", build_xlsx_bytes(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"knowledge_base_id": str(kb["id"])},
        ).json()
        assert xlsx_up["parser_used"] == "openpyxl" and xlsx_up["chunker_used"] == "structure_aware_contract"

        # 4. 超长文本分块预览：含 `[section_path]` 前缀的所有切片严格 <= max_embedding_tokens (96)
        long_text = "# 长需求章节\n\n" + ("支付回调接口必须校验 RSA2 签名并保持幂等，避免重复入账造成资金损失。" * 30)
        preview = client.post(
            f"/api/v1/projects/{pid}/knowledge/bases/{kb['id']}/chunk-preview", headers=h,
            json={"title": "长需求", "content": long_text, "source_type": "markdown"},
        ).json()
        assert preview["estimated_chunks"] >= 4
        assert preview["max_token_count"] <= 96
        assert all(item["token_count"] <= 96 for item in preview["items"])
    finally:
        docling_srv.stop()


def test_safe_generation_rebuild_backfill_and_failure_rollback(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证仅关键词文档向量回填、未确认拦截、代际安全发布以及重建失败回滚保留旧索引在线。"""
    model_srv = ControlledModelServer().start()
    try:
        monkeypatch.setattr(settings, "OUTBOUND_ALLOWED_HOSTS", "127.0.0.1")
        _, tok = create_admin_and_login(client, "rag_rebuilder", "rag_rebuilder@example.com")
        h = {"Authorization": f"Bearer {tok}"}
        org_id = client.post("/api/v1/organizations", headers=h, json={"name": "重建治理部", "slug": "rag-reb"}).json()["id"]
        pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "重建项目", "key": "REBUILD"}).json()["id"]

        # 1. 先在无 Embedding 模型下入库 2 篇文档（仅关键词索引）
        kb = client.post(f"/api/v1/projects/{pid}/knowledge/bases", headers=h, json={"name": "待回填知识库", "is_default": True}).json()
        d1 = client.post(
            f"/api/v1/projects/{pid}/knowledge/documents", headers=h,
            json={"title": "文档一", "content": "用户申请退款后系统须在 3 个工作日内原路退回。", "knowledge_base_id": kb["id"]},
        ).json()
        d2 = client.post(
            f"/api/v1/projects/{pid}/knowledge/documents", headers=h,
            json={"title": "文档二", "content": "支付回调接口必须校验 RSA2 签名并保持幂等。", "knowledge_base_id": kb["id"]},
        ).json()
        assert d1["vector_status"] == "skipped_unconfigured" and d2["vector_status"] == "skipped_unconfigured"

        # 2. 注册并绑定 Embedding 模型 -> 健康检查发现 2 篇待回填文档
        emb = client.post(
            f"/api/v1/organizations/{org_id}/models", headers=h,
            json={"name": "BGE 向量", "provider": "openai_compatible", "model_kind": "embedding", "base_url": f"http://127.0.0.1:{model_srv.port}/v1", "model_id": "bge-small-zh", "api_key": "sk-1"},
        ).json()
        client.patch(f"/api/v1/projects/{pid}/knowledge/bases/{kb['id']}", headers=h, json={"embedding_model_id": emb["id"]})

        preview = client.get(f"/api/v1/projects/{pid}/knowledge/bases/{kb['id']}/rebuild-preview", headers=h).json()
        assert preview["affected_documents"] == 2 and preview["keyword_only_documents"] == 2
        assert preview["current_generation"] == 1 and preview["next_generation"] == 2

        # 未确认禁止批量重建
        unconf = client.post(
            f"/api/v1/projects/{pid}/knowledge/bases/{kb['id']}/rebuild", headers=h,
            json={"confirmed": False},
        )
        assert unconf.status_code == 400 and unconf.json()["code"] == "REBUILD_CONFIRMATION_REQUIRED"

        # 3. 确认执行代际安全重建（v1 -> v2）
        rebuilt = client.post(
            f"/api/v1/projects/{pid}/knowledge/bases/{kb['id']}/rebuild", headers=h,
            json={"confirmed": True, "force_reembed": True, "run_sync": True},
        ).json()
        assert rebuilt["status"] == "succeeded" and rebuilt["target_generation"] == 2

        health = client.get(f"/api/v1/projects/{pid}/knowledge/bases/{kb['id']}/health", headers=h).json()
        assert health["active_index_generation"] == 2
        assert health["vector_indexed_documents"] == 2
        assert health["vector_coverage_ratio"] == 1.0
        assert health["rebuild_required"] is False

        # 4. 故障注入：重建 v2 -> v3 期间 Embedding 503 失败 -> 自动回滚清理暂存 v3，旧 v2 全程可检索！
        model_srv.embed_fail = True
        failed_reb = client.post(
            f"/api/v1/projects/{pid}/knowledge/bases/{kb['id']}/rebuild", headers=h,
            json={"confirmed": True, "force_reembed": True, "run_sync": True},
        ).json()
        assert failed_reb["status"] == "failed"

        model_srv.embed_fail = False
        health_after_fail = client.get(f"/api/v1/projects/{pid}/knowledge/bases/{kb['id']}/health", headers=h).json()
        assert health_after_fail["active_index_generation"] == 2
        assert health_after_fail["vector_coverage_ratio"] == 1.0

        # 旧活跃代际 v2 语义检索依然命中！
        sem = client.post(
            f"/api/v1/projects/{pid}/knowledge/search", headers=h,
            json={"query": "撤单返款怎么处理", "knowledge_base_id": kb["id"], "retrieval_mode": "vector_only"},
        ).json()
        assert sem["total_hits"] >= 1 and sem["diagnostics"]["index_generations_queried"] == [2]
    finally:
        model_srv.stop()
