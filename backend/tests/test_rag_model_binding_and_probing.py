"""RAG-0/RAG-1 验收测试：模型类型强隔离、OpenAI/TEI 真实探针、默认继承、指纹冻结与安全拦截。"""
from __future__ import annotations

import http.server
import json
import math
import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from tests.conftest import create_admin_and_login, register_and_login


class _DualProtocolRagServer:
    """实现 OpenAI `/v1/embeddings` + `/v1/rerank` 与 TEI `/embed` + `/rerank` 协议及故障注入。"""

    def __init__(self, *, dim: int = 384, seed_offset: int = 0) -> None:
        self.dim = dim
        self.seed_offset = seed_offset
        self.mode = "ok"  # ok / auth_401 / rate_429 / nan_vec / dim_mismatch / partial_rerank / bad_index
        self.req_counter = 0
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _send(self, code: int, payload: Any) -> None:
                parent.req_counter += 1
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("X-Request-ID", f"req-rag-{parent.req_counter}")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                if parent.mode == "auth_401":
                    self._send(401, {"error": "invalid api key"})
                    return
                if parent.mode == "rate_429":
                    self._send(429, {"error": "rate limit exceeded"})
                    return

                if self.path.endswith("/embeddings") or self.path.endswith("/embed"):
                    inputs = body.get("inputs") if self.path.endswith("/embed") else body.get("input", [])
                    if isinstance(inputs, str):
                        inputs = [inputs]
                    vecs: list[list[float]] = []
                    for i, txt in enumerate(inputs):
                        d = parent.dim + (16 if parent.mode == "dim_mismatch" and i == 1 else 0)
                        vec = [0.0] * d
                        for ch in str(txt):
                            vec[(ord(ch) + parent.seed_offset) % d] += 1.0
                        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
                        vec = [round(v / norm, 6) for v in vec]
                        if parent.mode == "nan_vec":
                            vec[0] = float("nan")
                        vecs.append(vec)
                    if self.path.endswith("/embed"):
                        self._send(200, vecs)
                    else:
                        self._send(200, {"data": [{"index": idx, "embedding": v} for idx, v in enumerate(vecs)]})
                    return

                if self.path.endswith("/rerank"):
                    is_tei = "texts" in body
                    docs = body.get("texts") if is_tei else body.get("documents", [])
                    if parent.mode == "bad_index":
                        items = [{"index": 99, "score": 0.9}]
                    elif parent.mode == "partial_rerank":
                        items = [{"index": 0, "score": 0.91}] if docs else []
                    else:
                        items = [
                            {"index": idx, ("score" if is_tei else "relevance_score"): round(0.95 - idx * 0.2, 4)}
                            for idx in range(len(docs))
                        ]
                    self._send(200, items if is_tei else {"results": items})
                    return

                self._send(404, {"error": "not found"})

            def log_message(self, *args: Any) -> None:
                pass

        self._srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._srv.server_address[1]
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def start(self) -> _DualProtocolRagServer:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()


def test_rag_model_probing_kind_validation_and_default_inheritance(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 OpenAI/TEI 真实探针、错误类型/停用/跨组织拦截、组织默认继承与模型变更标记待重建。"""
    srv_a = _DualProtocolRagServer(dim=384, seed_offset=0).start()
    srv_b = _DualProtocolRagServer(dim=384, seed_offset=37).start()
    try:
        monkeypatch.setattr(settings, "OUTBOUND_ALLOWED_HOSTS", "127.0.0.1")
        _, tok = create_admin_and_login(client, "rag_m_admin", "rag_m_admin@example.com")
        h = {"Authorization": f"Bearer {tok}"}

        org_a = client.post("/api/v1/organizations", headers=h, json={"name": "模型治理A", "slug": "rag-org-a"}).json()["id"]
        org_b = client.post("/api/v1/organizations", headers=h, json={"name": "隔离组织B", "slug": "rag-org-b"}).json()["id"]
        pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org_a, "name": "模型项目", "key": "RAGMOD"}).json()["id"]

        # 1. 注册 chat / OpenAI embedding / TEI embedding / TEI rerank / 跨组织 embedding
        chat_m = client.post(
            f"/api/v1/organizations/{org_a}/models", headers=h,
            json={"name": "Chat 模型", "provider": "openai_compatible", "model_kind": "chat", "base_url": f"http://127.0.0.1:{srv_a.port}/v1", "model_id": "gpt-chat", "api_key": "sk-chat-1"},
        ).json()
        emb_default = client.post(
            f"/api/v1/organizations/{org_a}/models", headers=h,
            json={"name": "默认 OpenAI Embedding", "provider": "openai_compatible", "model_kind": "embedding", "base_url": f"http://127.0.0.1:{srv_a.port}/v1", "model_id": "BAAI/bge-m3", "api_key": "sk-emb-secret-1", "is_default": True},
        ).json()
        emb_tei = client.post(
            f"/api/v1/organizations/{org_a}/models", headers=h,
            json={"name": "TEI 向量服务", "provider": "tei", "model_kind": "embedding", "base_url": f"http://127.0.0.1:{srv_b.port}", "model_id": "BAAI/bge-m3-tei", "api_key": "sk-tei-secret-2"},
        ).json()
        rr_tei = client.post(
            f"/api/v1/organizations/{org_a}/models", headers=h,
            json={"name": "TEI 重排服务", "provider": "tei", "model_kind": "rerank", "base_url": f"http://127.0.0.1:{srv_a.port}", "model_id": "BAAI/bge-reranker-v2-m3", "api_key": "sk-rr-secret-3", "is_default": True},
        ).json()
        cross_org_emb = client.post(
            f"/api/v1/organizations/{org_b}/models", headers=h,
            json={"name": "外部组织模型", "provider": "openai_compatible", "model_kind": "embedding", "base_url": f"http://127.0.0.1:{srv_a.port}/v1", "model_id": "cross-emb", "api_key": "sk-cross"},
        ).json()

        # 2. 真实能力探针：校验 protocol、dimension、request_id、latency_ms 并落盘
        p_emb = client.post(f"/api/v1/organizations/{org_a}/models/{emb_default['id']}/test", headers=h).json()
        assert p_emb["ok"] is True and p_emb["dimension"] == 384 and p_emb["protocol"] == "openai_embeddings"
        assert p_emb["request_id"].startswith("req-rag-") and p_emb["fingerprint"].startswith("emb:")

        p_tei_emb = client.post(f"/api/v1/organizations/{org_a}/models/{emb_tei['id']}/test", headers=h).json()
        assert p_tei_emb["ok"] is True and p_tei_emb["protocol"] == "tei_embed" and p_tei_emb["dimension"] == 384
        assert p_tei_emb["fingerprint"] != p_emb["fingerprint"]

        p_tei_rr = client.post(f"/api/v1/organizations/{org_a}/models/{rr_tei['id']}/test", headers=h).json()
        assert p_tei_rr["ok"] is True and p_tei_rr["protocol"] == "tei_rerank" and p_tei_rr["rerank_probe"]["semantic_order_ok"] is True

        # 3. 故障注入探针：401 鉴权失败 / 429 限流 / 维度不一致 / 非法下标
        for mode_name, expected_cat, target_id in (
            ("auth_401", "auth_error", emb_default["id"]),
            ("rate_429", "rate_limit", emb_default["id"]),
            ("dim_mismatch", "dimension_mismatch", emb_default["id"]),
            ("bad_index", "protocol_error", rr_tei["id"]),
        ):
            srv_a.mode = mode_name
            r_fail = client.post(f"/api/v1/organizations/{org_a}/models/{target_id}/test", headers=h).json()
            assert r_fail["ok"] is False and r_fail["error_category"] == expected_cat
        srv_a.mode = "ok"

        # 4. 错误类型、跨组织与停用模型均拒绝绑定
        bad_kind = client.post(
            f"/api/v1/projects/{pid}/knowledge/bases", headers=h,
            json={"name": "错误类型库", "embedding_model_id": chat_m["id"]},
        )
        assert bad_kind.status_code == 400 and bad_kind.json()["code"] == "MODEL_KIND_MISMATCH"

        bad_cross = client.post(
            f"/api/v1/projects/{pid}/knowledge/bases", headers=h,
            json={"name": "跨组织库", "embedding_model_id": cross_org_emb["id"]},
        )
        assert bad_cross.status_code == 404

        client.post(f"/api/v1/organizations/{org_a}/models/{emb_tei['id']}/toggle?is_active=false", headers=h)
        bad_disabled = client.post(
            f"/api/v1/projects/{pid}/knowledge/bases", headers=h,
            json={"name": "停用模型库", "embedding_model_id": emb_tei["id"]},
        )
        assert bad_disabled.status_code == 400 and bad_disabled.json()["code"] == "MODEL_DISABLED"
        client.post(f"/api/v1/organizations/{org_a}/models/{emb_tei['id']}/toggle?is_active=true", headers=h)

        # 5. 默认继承 + 知识库内免密钥测试连接 + 变更模型仅标记待重建而不混用向量空间
        kb = client.post(f"/api/v1/projects/{pid}/knowledge/bases", headers=h, json={"name": "默认继承库", "is_default": True}).json()
        models_in_kb = client.get(f"/api/v1/projects/{pid}/knowledge/models", headers=h).json()
        assert len(models_in_kb) >= 3 and "sk-emb-secret-1" not in json.dumps(models_in_kb)

        inline_test = client.post(f"/api/v1/projects/{pid}/knowledge/models/{emb_default['id']}/test", headers=h).json()
        assert inline_test["ok"] is True and inline_test["dimension"] == 384

        doc = client.post(
            f"/api/v1/projects/{pid}/knowledge/documents", headers=h,
            json={"title": "退款说明", "content": "退款申请必须在 3 个工作日内完成原路退回。", "knowledge_base_id": kb["id"]},
        ).json()
        assert doc["vector_status"] == "indexed" and doc["embedding_fingerprint"] == p_emb["fingerprint"]

        health_before = client.get(f"/api/v1/projects/{pid}/knowledge/bases/{kb['id']}/health", headers=h).json()
        assert health_before["effective_embedding"]["source"] == "org_default"
        assert health_before["active_embedding_fingerprint"] == p_emb["fingerprint"]
        assert health_before["rebuild_required"] is False

        # 切换 KB 绑定到同维度但不同指纹的 TEI 模型 -> 必须标记 rebuild_required=True 且保留旧冻结指纹
        updated_kb = client.patch(
            f"/api/v1/projects/{pid}/knowledge/bases/{kb['id']}", headers=h,
            json={"embedding_model_id": emb_tei["id"]},
        ).json()
        assert updated_kb["rebuild_required"] is True
        assert updated_kb["active_embedding_fingerprint"] == p_emb["fingerprint"]

        # 6. 出站白名单关闭时拦截私网/回环 URL（防 SSRF）
        monkeypatch.setattr(settings, "OUTBOUND_ALLOWED_HOSTS", "")
        ssrf_probe = client.post(f"/api/v1/projects/{pid}/knowledge/models/{emb_default['id']}/test", headers=h).json()
        assert ssrf_probe["ok"] is False and ssrf_probe["error_category"] == "egress_blocked"
    finally:
        srv_a.stop()
        srv_b.stop()


def test_unconfigured_defaults_and_non_test_env_guards(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证未配置模型默认 keyword_only、未配置 Rerank 不伪装成功，以及非测试环境禁用 test_double。"""
    _, tok = create_admin_and_login(client, "rag_unconf", "rag_unconf@example.com")
    u_viewer, tok_viewer = register_and_login(client, "rag_viewer", "rag_viewer@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    h_viewer = {"Authorization": f"Bearer {tok_viewer}"}

    org_id = client.post("/api/v1/organizations", headers=h, json={"name": "未配置测试部", "slug": "rag-unconf"}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "纯词检索项目", "key": "KWONLY"}).json()["id"]
    client.post(f"/api/v1/organizations/{org_id}/members", headers=h, json={"user_id": u_viewer, "role": "member"})
    client.post(f"/api/v1/projects/{pid}/members", headers=h, json={"user_id": u_viewer, "role": "viewer"})

    doc = client.post(
        f"/api/v1/projects/{pid}/knowledge/documents", headers=h,
        json={"title": "错误码字典", "content": "错误码 ERR_AUTH_403 表示当前用户无权访问目标项目。"},
    ).json()
    assert doc["index_status"] == "indexed"
    assert doc["keyword_status"] == "indexed"
    assert doc["vector_status"] == "skipped_unconfigured"

    # 未配置模型时，hybrid + rerank 请求必须显式降级为 keyword_only 且 rerank_status=skipped_unconfigured
    res = client.post(
        f"/api/v1/projects/{pid}/knowledge/search", headers=h_viewer,
        json={"query": "ERR_AUTH_403", "rerank": True, "top_k": 5},
    ).json()
    assert res["vector_available"] is False
    assert res["diagnostics"]["vector_status"] == "unavailable"
    assert res["diagnostics"]["rerank_status"] == "skipped_unconfigured"
    assert res["rerank_model"] is None
    assert res["total_hits"] == 1

    # Viewer 不可修改知识库配置或触发模型测试（403）
    bases = client.get(f"/api/v1/projects/{pid}/knowledge/bases", headers=h_viewer).json()
    assert client.patch(f"/api/v1/projects/{pid}/knowledge/bases/{bases[0]['id']}", headers=h_viewer, json={"name": "越权修改"}).status_code == 403

    # 模拟 production 环境禁止注册 test_double
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    td = client.post(
        f"/api/v1/organizations/{org_id}/models", headers=h,
        json={"name": "禁止测试桩", "provider": "test_double", "model_kind": "embedding", "model_id": "td-emb"},
    )
    assert td.status_code == 422


class _DashScopeCompatServer:
    """模拟阿里云百炼 OpenAI 兼容对话（强校验 json 提示词）与重排双协议（compatible-api/v1/reranks + 原生 text-rerank）。"""

    def __init__(self) -> None:
        self.chat_mode = "json_object"  # json_object / json_schema_only / reject_400
        self.rerank_mode = "ok"  # ok / missing_404
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _send(self, code: int, payload: Any) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                if self.path.endswith("/models"):
                    self._send(200, {"data": [{"id": "qwen3.8-flash"}, {"id": "qwen4-max"}]})
                    return
                self._send(404, {"error": "not found"})

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                if self.path.endswith("/chat/completions"):
                    rf = body.get("response_format") or {}
                    rf_type = rf.get("type")
                    if rf_type:
                        text_all = " ".join(str(m.get("content", "")) for m in body.get("messages", []))
                        if parent.chat_mode == "reject_400":
                            self._send(400, {"error": {"message": "structured output disabled"}})
                            return
                        if rf_type == "json_object":
                            if parent.chat_mode == "json_schema_only":
                                self._send(400, {"error": {"message": "only json_schema supported"}})
                                return
                            if "json" not in text_all.lower():
                                self._send(400, {"error": {"message": "'messages' must contain the word 'json'"}})
                                return
                    self._send(200, {"choices": [{"message": {"role": "assistant", "content": '{"ok": true}'}}]})
                    return
                if parent.rerank_mode == "missing_404":
                    self._send(404, {"error": {"message": "route not found"}})
                    return
                if self.path == "/compatible-api/v1/reranks" or self.path == "/v1/reranks":
                    docs = body.get("documents", [])
                    items = [{"index": i, "relevance_score": round(0.95 - i * 0.3, 4)} for i in range(len(docs))]
                    self._send(200, {"results": items, "request_id": "req-ds-compat"})
                    return
                if self.path == "/api/v1/services/rerank/text-rerank/text-rerank":
                    docs = (body.get("input") or {}).get("documents", [])
                    items = [{"index": i, "relevance_score": round(0.92 - i * 0.25, 4)} for i in range(len(docs))]
                    self._send(200, {"output": {"results": items}, "request_id": "req-ds-native"})
                    return
                self._send(404, {"error": {"message": f"unknown path {self.path}"}})

            def log_message(self, *args: Any) -> None:
                pass

        self._srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._srv.server_address[1]
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def start(self) -> _DashScopeCompatServer:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()


def test_dashscope_structured_output_probe_and_rerank_protocols(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回归验证：结构化输出探针包含 json 词与 json_schema 回退；百炼重排路径适配及 404 精准分类。"""
    srv = _DashScopeCompatServer().start()
    try:
        monkeypatch.setattr(settings, "OUTBOUND_ALLOWED_HOSTS", "127.0.0.1")
        _, tok = create_admin_and_login(client, "ds_probe_admin", "ds_probe_admin@example.com")
        h = {"Authorization": f"Bearer {tok}"}
        org_id = client.post("/api/v1/organizations", headers=h, json={"name": "百炼适配组", "slug": "ds-probe"}).json()["id"]
        base_compat = f"http://127.0.0.1:{srv.port}/compatible-mode/v1"

        # 1) Chat 模型结构化输出探针：json_object（需含 json 词）、json_schema 回退、400 摘要透出
        m_chat = client.post(
            f"/api/v1/organizations/{org_id}/models", headers=h,
            json={"name": "Qwen3.8 Flash", "provider": "openai_compatible", "model_kind": "chat", "base_url": base_compat, "model_id": "qwen3.8-flash", "api_key": "sk-ds-1", "supports_structured_output": True},
        ).json()
        p1 = client.post(f"/api/v1/organizations/{org_id}/models/{m_chat['id']}/test", headers=h).json()
        assert p1["ok"] is True and p1["structured_output"]["ok"] is True and p1["structured_output"]["status_code"] == 200

        srv.chat_mode = "json_schema_only"
        p2 = client.post(f"/api/v1/organizations/{org_id}/models/{m_chat['id']}/test", headers=h).json()
        assert p2["structured_output"]["ok"] is True and p2["structured_output"]["status_code"] == 200

        srv.chat_mode = "reject_400"
        p3 = client.post(f"/api/v1/organizations/{org_id}/models/{m_chat['id']}/test", headers=h).json()
        assert p3["structured_output"]["ok"] is False and p3["structured_output"]["status_code"] == 400
        assert "structured output disabled" in p3["structured_output"]["detail"]

        # 2) 重排模型：继承 compatible-mode/v1、显式 compatible-api/v1/reranks、百炼原生 text-rerank 与 /v1/reranks 回退
        urls = [
            ("百炼继承兼容地址", base_compat, "standard_rerank"),
            ("百炼显式reranks", f"http://127.0.0.1:{srv.port}/compatible-api/v1/reranks", "standard_rerank"),
            ("百炼原生重排", f"http://127.0.0.1:{srv.port}/api/v1/services/rerank/text-rerank/text-rerank", "dashscope_rerank"),
            ("通用v1复数回退", f"http://127.0.0.1:{srv.port}/v1", "standard_rerank"),
        ]
        last_rr_id = 0
        for name, url, expected_proto in urls:
            rr = client.post(
                f"/api/v1/organizations/{org_id}/models", headers=h,
                json={"name": name, "provider": "openai_compatible", "model_kind": "rerank", "base_url": url, "model_id": "qwen3.7-text-rerank", "api_key": "sk-ds-rr"},
            ).json()
            last_rr_id = rr["id"]
            pr = client.post(f"/api/v1/organizations/{org_id}/models/{rr['id']}/test", headers=h).json()
            assert pr["ok"] is True and pr["protocol"] == expected_proto, pr

        # 3) 上游真实返回 404 时，绝不误标 upstream_5xx，必须归类 endpoint_not_found
        srv.rerank_mode = "missing_404"
        pr_404 = client.post(f"/api/v1/organizations/{org_id}/models/{last_rr_id}/test", headers=h).json()
        assert pr_404["ok"] is False and pr_404["error_category"] == "endpoint_not_found"
        assert "HTTP 404" in pr_404["detail"]
    finally:
        srv.stop()
