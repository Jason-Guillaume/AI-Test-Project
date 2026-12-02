"""Agent 模型管理中心、上下文压缩、Skill/MCP 治理与本地流水线闭环验收测试。"""
from __future__ import annotations

import http.server
import json
import threading

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart

from app.core.config import settings
from app.core.database import SessionLocal
from app.modules.agents.context_manager import dump_native_messages, prepare_context_window
from app.modules.agents.local_pipeline_contract import DefaultLocalPipelineAdapter
from app.modules.agents.model_center import classify_model_error
from app.modules.agents.models import AgentConfig, AgentSession, ModelConfig
from tests.conftest import create_admin_and_login


class _MockModelEndpointHandler(http.server.BaseHTTPRequestHandler):
    """本地受控 HTTP 桩，模拟 OpenAI Compatible 与 Anthropic /models 接口。"""

    def do_GET(self) -> None:  # noqa: N802
        if self.path.endswith("/models"):
            auth = self.headers.get("Authorization", "")
            x_key = self.headers.get("x-api-key", "")
            if auth == "Bearer sk-valid-openai" or x_key == "sk-valid-anthropic":
                body = json.dumps(
                    {
                        "data": [
                            {"id": "gpt-4.1-mini", "owned_by": "openai"},
                            {"id": "claude-3-7-sonnet", "owned_by": "anthropic"},
                        ]
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b'{"error": "unauthorized"}')
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, *args) -> None:
        pass


def test_model_center_providers_discovery_routing_and_error_classification(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """验收模型管理中心：供应商、真实连通性与模型发现、Embedding/Rerank、启停、路由标签与错误分类。"""
    monkeypatch.setattr(settings, "OUTBOUND_ALLOWED_HOSTS", "127.0.0.1")
    srv = http.server.HTTPServer(("127.0.0.1", 0), _MockModelEndpointHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        _, tok = create_admin_and_login(client, "mc_owner", "mc_owner@example.com")
        h = {"Authorization": f"Bearer {tok}"}
        org_id = client.post("/api/v1/organizations", headers=h, json={"name": "模型治理部", "slug": "mc-org"}).json()["id"]

        # 1. 创建 OpenAI Compatible 与 Anthropic 供应商（API Key 加密存储、脱敏展示）
        p_oai = client.post(
            f"/api/v1/organizations/{org_id}/model-providers",
            headers=h,
            json={
                "name": "OpenAI 兼容网关",
                "provider_type": "openai_compatible",
                "base_url": f"http://127.0.0.1:{port}/v1",
                "api_key": "sk-valid-openai",
            },
        )
        assert p_oai.status_code == 201
        assert "sk-valid-openai" not in p_oai.text
        p_oai_id = p_oai.json()["id"]

        p_anth = client.post(
            f"/api/v1/organizations/{org_id}/model-providers",
            headers=h,
            json={
                "name": "Anthropic 官方兼容",
                "provider_type": "anthropic",
                "base_url": f"http://127.0.0.1:{port}",
                "api_key": "sk-valid-anthropic",
            },
        )
        assert p_anth.status_code == 201
        assert "sk-valid-anthropic" not in p_anth.text

        # 2. 真实模型发现（OpenAI 与 Anthropic 均通过真实 HTTP 调用）
        disc_oai = client.post(f"/api/v1/organizations/{org_id}/model-providers/{p_oai_id}/discover", headers=h).json()
        assert disc_oai["ok"] is True and len(disc_oai["models"]) == 2
        disc_anth = client.post(f"/api/v1/organizations/{org_id}/model-providers/{p_anth.json()['id']}/discover", headers=h).json()
        assert disc_anth["ok"] is True and any(m["id"] == "claude-3-7-sonnet" for m in disc_anth["models"])

        # 3. 创建 Chat / Embedding / Rerank 模型配置，验证真实连通性与失败分类
        m_chat = client.post(
            f"/api/v1/organizations/{org_id}/models",
            headers=h,
            json={
                "provider_id": p_oai_id,
                "name": "主力对话模型",
                "provider": "openai_compatible",
                "model_kind": "chat",
                "model_id": "gpt-4.1-mini",
                "context_window": 64000,
                "max_output_tokens": 4096,
                "routing_tags": ["fast", "qa"],
                "input_price_per_1k": 0.001,
                "output_price_per_1k": 0.002,
                "is_default": True,
            },
        ).json()
        assert m_chat["context_window"] == 64000
        test_ok = client.post(f"/api/v1/organizations/{org_id}/models/{m_chat['id']}/test", headers=h).json()
        assert test_ok["ok"] is True

        m_bad_key = client.post(
            f"/api/v1/organizations/{org_id}/models",
            headers=h,
            json={
                "name": "错误密钥模型",
                "provider": "openai_compatible",
                "base_url": f"http://127.0.0.1:{port}/v1",
                "model_id": "gpt-4.1-mini",
                "api_key": "sk-wrong-key",
            },
        ).json()
        test_fail = client.post(f"/api/v1/organizations/{org_id}/models/{m_bad_key['id']}/test", headers=h).json()
        assert test_fail["ok"] is False and test_fail["error_category"] == "auth_error"

        m_emb = client.post(
            f"/api/v1/organizations/{org_id}/models",
            headers=h,
            json={"provider_id": p_oai_id, "name": "向量模型", "model_kind": "embedding", "model_id": "text-embedding-3-small"},
        ).json()
        assert m_emb["supports_tool_calling"] is False and m_emb["model_kind"] == "embedding"

        m_rerank = client.post(
            f"/api/v1/organizations/{org_id}/models",
            headers=h,
            json={"provider_id": p_oai_id, "name": "重排模型", "model_kind": "rerank", "model_id": "bge-reranker-v2"},
        ).json()
        assert m_rerank["model_kind"] == "rerank"

        # 4. 启停模型验证
        toggled = client.post(f"/api/v1/organizations/{org_id}/models/{m_chat['id']}/toggle?is_active=false", headers=h).json()
        assert toggled["is_active"] is False

        # 5. 错误分类器单元测试
        assert classify_model_error(RuntimeError("429 Too Many Requests")).category == "rate_limit"
        assert classify_model_error(RuntimeError("maximum context length exceeded")).category == "context_overflow"
        assert classify_model_error(TimeoutError("read timed out")).category == "timeout"
    finally:
        srv.shutdown()


def test_context_compaction_skills_mcp_security_and_local_pipeline_closed_loop(client: TestClient) -> None:
    """验收长会话压缩、Skill 开放规范/脚本禁执行/导入导出、MCP 安全策略与本地流水线完整闭环。"""
    _, tok = create_admin_and_login(client, "sec_owner", "sec_owner@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org_id = client.post("/api/v1/organizations", headers=h, json={"name": "治理验证部", "slug": "gov-org"}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "流水线与治理", "key": "GOV"}).json()["id"]

    # 1. 上下文窗口压缩验证（原生 ModelMessage 保留 + 超预算压缩为 context_summary，不做 6 条/300 字截断）
    long_history = []
    for i in range(12):
        long_history.append(ModelRequest(parts=[UserPromptPart(content=f"第 {i} 轮详细需求描述：" + "A" * 600)]))
        long_history.append(ModelResponse(parts=[TextPart(content=f"第 {i} 轮完整响应：" + "B" * 600)]))
    dummy_session = AgentSession(project_id=pid, user_id=1, pydantic_messages_json=dump_native_messages(long_history))
    dummy_agent = AgentConfig(project_id=pid, name="ctx", slug="ctx", token_budget=2500, output_reserve_tokens=512)
    dummy_model = ModelConfig(organization_id=org_id, name="m", model_id="m", context_window=3000, max_output_tokens=512)
    kept, summary, plan = prepare_context_window(
        dummy_session, dummy_agent, dummy_model, system_prompt="系统指令", tool_schemas_text="tools"
    )
    assert plan.compacted_turns > 0
    assert "第 0 轮详细需求描述" in summary
    assert len(kept) < len(long_history)

    # 2. Skill 导入导出 + 脚本强制 executable=False
    created_sk = client.post(
        f"/api/v1/projects/{pid}/skills",
        headers=h,
        json={
            "slug": "custom-qa-skill",
            "name": "自定义 QA Skill",
            "version": "1.2.0",
            "markdown_content": "# 规范\n执行前先校验参数。",
            "resources_json": {
                "references": {"references/checklist.md": "1. 检查越权"},
                "files": [{"path": "scripts/run.sh", "is_script": True, "executable": True}],
            },
        },
    ).json()
    assert created_sk["resources_json"]["scripts_executable"] is False
    assert created_sk["resources_json"]["files"][0]["executable"] is False
    exported = client.get(f"/api/v1/projects/{pid}/skills/export", headers=h).json()
    assert exported["spec_version"] == "agent-skills/v1"
    reimported = client.post(f"/api/v1/projects/{pid}/skills/import", headers=h, json=exported)
    assert reimported.status_code == 200

    # 3. MCP 默认禁止 stdio 任意命令执行权限
    denied_stdio = client.post(
        f"/api/v1/projects/{pid}/mcp-servers",
        headers=h,
        json={"name": "危险 Shell MCP", "transport": "stdio", "command": "bash", "allow_command_execution": False},
    )
    assert denied_stdio.status_code == 403 and denied_stdio.json()["code"] == "MCP_COMMAND_EXECUTION_DENIED"
    forbidden_shell = client.post(
        f"/api/v1/projects/{pid}/mcp-servers",
        headers=h,
        json={"name": "显式开启但仍是 Shell", "transport": "stdio", "command": "/bin/bash", "allow_command_execution": True},
    )
    assert forbidden_shell.status_code == 403 and forbidden_shell.json()["code"] == "MCP_FORBIDDEN_COMMAND"

    # 4. 本地流水线完整闭环：检查工作区 + 防穿越 + 构建分析 + 草稿 + 防注入校验 + 发布 + 执行 + 日志与真实产物
    with SessionLocal() as db:
        from app.core.deps import AuthContext

        auth = AuthContext(user_id=1, username="sec_owner", is_admin=False)
        ws = DefaultLocalPipelineAdapter.inspect_workspace(db, auth, pid, "backend")
        assert ws["entry_count"] > 0

        # 路径穿越必须被 403 拦截
        try:
            DefaultLocalPipelineAdapter.inspect_workspace(db, auth, pid, "../../etc")
            assert False, "路径穿越未被拦截"
        except Exception as exc:  # noqa: BLE001
            assert getattr(exc, "code", "") == "WORKSPACE_OUT_OF_BOUNDS"

        analysis = DefaultLocalPipelineAdapter.analyze_build_config(db, auth, pid, ".")
        assert len(analysis["suggested_stages"]) >= 1

        # 危险命令校验必须失败
        bad_draft = DefaultLocalPipelineAdapter.create_pipeline_draft(
            db, auth, pid, name="危险流水线", stages=[{"name": "bad", "command": "rm -rf / && echo hacked"}]
        )
        bad_val = DefaultLocalPipelineAdapter.validate_pipeline(db, auth, pid, bad_draft["pipeline_id"])
        assert bad_val["valid"] is False

        # 合法受控流水线：草稿 -> 校验通过 -> 发布 -> 真实本地 Runner 执行 -> 读日志 -> 查真实产物
        good_draft = DefaultLocalPipelineAdapter.create_pipeline_draft(
            db,
            auth,
            pid,
            name="后端静态质量流水线",
            stages=[{"name": "ruff", "command": "ruff check app/core/errors.py"}],
            workspace_path="backend",
        )
        good_val = DefaultLocalPipelineAdapter.validate_pipeline(db, auth, pid, good_draft["pipeline_id"])
        assert good_val["valid"] is True
        pub = DefaultLocalPipelineAdapter.publish_pipeline(db, auth, pid, good_draft["pipeline_id"])
        assert pub["lifecycle_status"] == "published"
        exec_res = DefaultLocalPipelineAdapter.execute_pipeline(db, auth, pid, good_draft["pipeline_id"], branch="refactor/agent-runtime")
        assert exec_res["status"] == "passed"
        logs = DefaultLocalPipelineAdapter.read_run_logs(db, auth, pid, exec_res["run_id"])
        assert "LocalPipeline=后端静态质量流水线" in logs["logs"]
        arts = DefaultLocalPipelineAdapter.query_artifacts(db, auth, pid, exec_res["run_id"])
        assert arts["count"] == 2
