"""RAG-4 / RAG-6 验收测试：检索回归、同维异模型隔离、部分/畸形重排、Agent 上下文装配与 Langfuse 脱敏。"""
from __future__ import annotations

import http.server
import json
import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.observability import TraceRecorder
from app.modules.agents.platform_tool_handlers import handle_search_knowledge
from tests.conftest import create_admin_and_login, register_and_login
from tests.helpers.knowledge_fixtures import ControlledModelServer


class _MalformedRerankServer(ControlledModelServer):
    """在 ControlledModelServer 基础上扩展部分返回、越界下标与超时仿真。"""

    def __init__(self, *, shift: int = 0) -> None:
        super().__init__()
        self.shift = shift
        self.partial_rerank = False
        self.malformed_rerank = False
        self._srv.server_close()
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _json(self, code: int, data: Any) -> None:
                raw = json.dumps(data).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                if self.path.endswith("/embeddings"):
                    if parent.embed_fail:
                        self._json(503, {"error": "down"})
                        return
                    inputs = body.get("input", [])
                    if isinstance(inputs, str):
                        inputs = [inputs]
                    parent.embed_call_texts.extend(inputs)
                    data = [{"index": i, "embedding": parent.encode(t)} for i, t in enumerate(inputs)]
                    self._json(200, {"data": data})
                    return
                if self.path.endswith("/rerank"):
                    parent.rerank_calls += 1
                    if parent.rerank_fail:
                        self._json(502, {"error": "timeout"})
                        return
                    docs = body.get("documents", [])
                    if parent.malformed_rerank:
                        self._json(200, {"results": [{"index": 999, "relevance_score": 0.9}]})
                        return
                    if parent.partial_rerank:
                        # 仅返回最后一条文档得分，验证尾部保留 RRF 相对顺序且不混比分数
                        idx = len(docs) - 1 if docs else 0
                        self._json(200, {"results": [{"index": idx, "relevance_score": 0.92}] if docs else []})
                        return
                    query = str(body.get("query", ""))
                    res = []
                    for idx, doc in enumerate(docs):
                        qv, dv = parent.encode(query), parent.encode(doc)
                        sim = sum(a * b for a, b in zip(qv, dv))
                        res.append({"index": idx, "relevance_score": round(max(0.01, (sim + 1.0) / 2.0), 6)})
                    self._json(200, {"results": res})
                    return
                self._json(404, {"error": "not found"})

            def log_message(self, *args: Any) -> None:
                pass

        self._srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._srv.server_address[1]
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def encode(self, text_val: str) -> list[float]:
        base = super().encode(text_val)
        if self.shift == 0:
            return base
        return base[self.shift :] + base[: self.shift]


def test_retrieval_fingerprint_isolation_multi_kb_and_rerank_edge_cases(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """覆盖同维度不同模型隔离、多库异构分组单次向量化、部分/畸形重排响应、版本陈旧与跨项目隔离。"""
    srv_a = _MalformedRerankServer(shift=0).start()
    srv_b = _MalformedRerankServer(shift=24).start()
    try:
        monkeypatch.setattr(settings, "OUTBOUND_ALLOWED_HOSTS", "127.0.0.1")
        _, tok = create_admin_and_login(client, "rag_ret", "rag_ret@example.com")
        _, tok_other = register_and_login(client, "rag_other_u", "rag_other_u@example.com")
        h = {"Authorization": f"Bearer {tok}"}
        h_other = {"Authorization": f"Bearer {tok_other}"}

        org_id = client.post("/api/v1/organizations", headers=h, json={"name": "检索回归部", "slug": "rag-ret-org"}).json()["id"]
        pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "检索回归项目", "key": "RAGRET"}).json()["id"]
        pid_b = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "隔离项目B", "key": "ISOB"}).json()["id"]

        # 两个同为 384 维但不同模型标识与端点的 Embedding + 1 个 Rerank
        emb_a = client.post(
            f"/api/v1/organizations/{org_id}/models", headers=h,
            json={"name": "模型A-384", "provider": "openai_compatible", "model_kind": "embedding", "base_url": f"http://127.0.0.1:{srv_a.port}/v1", "model_id": "bge-a-384", "api_key": "sk-a"},
        ).json()
        emb_b = client.post(
            f"/api/v1/organizations/{org_id}/models", headers=h,
            json={"name": "模型B-384", "provider": "openai_compatible", "model_kind": "embedding", "base_url": f"http://127.0.0.1:{srv_b.port}/v1", "model_id": "bge-b-384", "api_key": "sk-b"},
        ).json()
        rr_a = client.post(
            f"/api/v1/organizations/{org_id}/models", headers=h,
            json={"name": "重排A", "provider": "openai_compatible", "model_kind": "rerank", "base_url": f"http://127.0.0.1:{srv_a.port}/v1", "model_id": "bge-rerank-a", "api_key": "sk-r"},
        ).json()

        kb_a = client.post(
            f"/api/v1/projects/{pid}/knowledge/bases", headers=h,
            json={"name": "支付库A", "embedding_model_id": emb_a["id"], "rerank_model_id": rr_a["id"], "retrieval_config": {"top_k": 3, "rerank_enabled": True}},
        ).json()
        kb_b = client.post(
            f"/api/v1/projects/{pid}/knowledge/bases", headers=h,
            json={"name": "鉴权库B", "embedding_model_id": emb_b["id"], "retrieval_config": {"top_k": 4}},
        ).json()

        # 入库文档（含精确错误码、中文同义语义、多版本更新验证旧版本下线）
        doc_a = client.post(
            f"/api/v1/projects/{pid}/knowledge/documents", headers=h,
            json={"title": "支付退款规范", "content": "旧版标识 LEGACY_OBSOLETE_V1 已废弃。\n\n退款申请须在 3 个工作日内完成原路退回。", "knowledge_base_id": kb_a["id"]},
        ).json()
        client.patch(
            f"/api/v1/projects/{pid}/knowledge/documents/{doc_a['id']}", headers=h,
            json={"content": "错误码 ERR_PAY_409 表示支付回调幂等冲突。\n\n用户发起退款申请后必须在 3 个工作日内原路退回。", "change_note": "移除旧错误码"},
        )
        client.post(
            f"/api/v1/projects/{pid}/knowledge/documents", headers=h,
            json={"title": "鉴权安全规范", "content": "越权访问必须返回 404 隐藏资源存在性，JWT 令牌过期后拒绝刷新。", "knowledge_base_id": kb_b["id"]},
        )

        # 1. 同维度不兼容模型覆盖检索 -> 必须识别 fingerprint_mismatch，严禁混比向量
        mismatch = client.post(
            f"/api/v1/projects/{pid}/knowledge/search", headers=h,
            json={"query": "撤单返款", "knowledge_base_id": kb_a["id"], "embedding_model_id": emb_b["id"], "retrieval_mode": "vector_only"},
        ).json()
        assert mismatch["diagnostics"]["vector_status"] == "fingerprint_mismatch"
        assert mismatch["total_hits"] == 0

        # 2. 陈旧版本文本（LEGACY_OBSOLETE_V1）不再被召回；新版本精确错误码 ERR_PAY_409 首位命中
        stale = client.post(
            f"/api/v1/projects/{pid}/knowledge/search", headers=h,
            json={"query": "LEGACY_OBSOLETE_V1", "knowledge_base_id": kb_a["id"], "retrieval_mode": "keyword_only"},
        ).json()
        assert stale["total_hits"] == 0

        exact = client.post(
            f"/api/v1/projects/{pid}/knowledge/search", headers=h,
            json={"query": "ERR_PAY_409", "knowledge_base_id": kb_a["id"], "retrieval_mode": "hybrid", "rerank": True},
        ).json()
        assert exact["total_hits"] >= 1 and "ERR_PAY_409" in exact["hits"][0]["content"]
        assert exact["diagnostics"]["stage_timings_ms"]["total_ms"] >= 0

        # 3. 多库异构分组检索：同时检索 kb_a (emb_a) 与 kb_b (emb_b)，各自仅调用 1 次 query embedding 且均召回
        srv_a.embed_call_texts.clear()
        srv_b.embed_call_texts.clear()
        multi = client.post(
            f"/api/v1/projects/{pid}/knowledge/search", headers=h,
            json={"query": "撤单返款与越权令牌校验", "knowledge_base_ids": [kb_a["id"], kb_b["id"]], "top_k": 5, "rerank": False},
        ).json()
        assert len(srv_a.embed_call_texts) == 1 and len(srv_b.embed_call_texts) == 1
        found_kbs = {hit["knowledge_base_id"] for hit in multi["hits"]}
        assert kb_a["id"] in found_kbs and kb_b["id"] in found_kbs

        # 4. 部分 Rerank 响应：degrade 保留尾部（rerank_score=None 排在重排项之后）；strict 模式拒绝部分响应
        srv_a.partial_rerank = True
        client.post(
            f"/api/v1/projects/{pid}/knowledge/documents", headers=h,
            json={"title": "退款补充", "content": "退款手续费按渠道原路退回，银联通道不退手续费。", "knowledge_base_id": kb_a["id"]},
        )
        part_deg = client.post(
            f"/api/v1/projects/{pid}/knowledge/search", headers=h,
            json={"query": "退款", "knowledge_base_id": kb_a["id"], "rerank": True, "rerank_failure_policy": "degrade", "top_k": 5},
        ).json()
        assert part_deg["diagnostics"]["rerank_partial"] is True
        assert part_deg["hits"][0]["rerank_score"] is not None
        if len(part_deg["hits"]) > 1:
            assert part_deg["hits"][-1]["rerank_score"] is None

        part_strict = client.post(
            f"/api/v1/projects/{pid}/knowledge/search", headers=h,
            json={"query": "退款", "knowledge_base_id": kb_a["id"], "rerank": True, "rerank_failure_policy": "strict", "top_k": 5},
        )
        assert part_strict.status_code == 502
        srv_a.partial_rerank = False

        # 5. 畸形 Rerank 响应（越界下标）：degrade 降级回 RRF 并明确记录 rerank_status=failed_degraded
        srv_a.malformed_rerank = True
        bad_rr = client.post(
            f"/api/v1/projects/{pid}/knowledge/search", headers=h,
            json={"query": "退款", "knowledge_base_id": kb_a["id"], "rerank": True, "rerank_failure_policy": "degrade"},
        ).json()
        assert bad_rr["diagnostics"]["rerank_status"] == "failed_degraded"
        assert bad_rr["degraded_reason"] == "rerank_failed_degraded"
        srv_a.malformed_rerank = False

        # 6. 跨项目隔离与越权 404
        assert client.post(f"/api/v1/projects/{pid_b}/knowledge/search", headers=h, json={"query": "ERR_PAY_409"}).json()["total_hits"] == 0
        assert client.post(f"/api/v1/projects/{pid}/knowledge/search", headers=h_other, json={"query": "ERR_PAY_409"}).status_code == 404
    finally:
        srv_a.stop()
        srv_b.stop()


def test_agent_kb_policy_respect_and_langfuse_redaction(client: TestClient) -> None:
    """验证 search_knowledge 工具遵循 KB 配置的 top_k 策略，且 Langfuse Trace 脱敏不外泄原文与密钥。"""
    from app.core.database import SessionLocal
    from app.core.deps import AuthContext

    _, tok = create_admin_and_login(client, "rag_ag", "rag_ag@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org_id = client.post("/api/v1/organizations", headers=h, json={"name": "Agent集成部", "slug": "rag-ag"}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "Agent项目", "key": "RAGAGT"}).json()["id"]

    # 配置 KB 默认 top_k=2
    kb = client.post(
        f"/api/v1/projects/{pid}/knowledge/bases", headers=h,
        json={"name": "策略测试库", "is_default": True, "retrieval_config": {"top_k": 2}},
    ).json()
    for i in range(4):
        client.post(
            f"/api/v1/projects/{pid}/knowledge/documents", headers=h,
            json={"title": f"幂等规则-{i}", "content": f"第 {i} 条支付回调幂等验签规则。", "knowledge_base_id": kb["id"]},
        )

    # 未显式传 top_k 时，handle_search_knowledge 遵循 KB 配置的 top_k=2（不再硬编码 top_k=5）
    with SessionLocal() as db:
        me = client.get("/api/v1/auth/me", headers=h).json()
        auth = AuthContext(user_id=me["id"], username=me["username"], is_admin=True)
        tool_out = handle_search_knowledge(db, auth, pid, {"query": "支付回调幂等验签规则", "knowledge_base_id": kb["id"]})
    assert len(tool_out["hits"]) == 2
    assert len(tool_out["citations"]) == 2
    assert "diagnostics" in tool_out and tool_out["diagnostics"]["stage_timings_ms"]["total_ms"] >= 0

    # 验证 TraceRecorder 默认脱敏原文与密钥字段
    captured: list[dict[str, Any]] = []

    class _FakeLangfuse:
        def create_event(self, *, name: str, metadata: dict[str, Any]) -> None:
            captured.append({"name": name, "metadata": metadata})

    rec = TraceRecorder(name="rag.test", project_id=pid)
    rec._langfuse_client = _FakeLangfuse()
    rec.log_event("rag.search.completed", {"content": "绝密订单正文", "api_key": "sk-secret-999", "retrieval_mode": "hybrid_rrf"})
    assert len(captured) == 1
    meta = captured[0]["metadata"]
    assert meta["content"] == "<REDACTED_BY_POLICY>"
    assert "sk-secret-999" not in json.dumps(meta)
    assert meta["retrieval_mode"] == "hybrid_rrf"
