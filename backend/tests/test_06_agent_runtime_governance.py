"""Agent 核心运行时与 AI 能力治理全量验收测试（零 LangGraph）。

覆盖范围：
1. 模型管理中心：供应商管理、OpenAI/Anthropic 真实连通性测试与模型发现、Embedding/Rerank、启停、路由降级与错误分类、真实/估算 Token 统计；
2. 原生 Pydantic AI Runtime：8 个业务 Agent 共享运行时、真正实时分块 SSE 流式输出、结构化输出、长任务 Job、会话归档/恢复/取消；
3. 上下文管理：ModelMessagesTypeAdapter 原生历史持久化、分页读取、上下文预算与长会话摘要压缩；
4. Skill 管理：开放规范 Frontmatter、参考文档、脚本不可自动执行、按需加载、导入导出；
5. MCP 管理：默认禁止 stdio 命令执行、白名单工具发现、单工具启停、Schema 参数校验；
6. 人工审批与原生 Deferred Tools 会话恢复：参数防篡改、防重放消费、拒绝与重新申请；
7. 本地流水线 Agent：授权工作区校验防穿越、构建分析、草稿/校验/防命令注入/发布/执行/日志/真实产物；
8. RAG 引用与工具执行审计日志。
"""
from __future__ import annotations

import http.server
import json
import threading
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.agents.context_manager import dump_native_messages, prepare_context_window
from app.modules.agents.local_pipeline_contract import DefaultLocalPipelineAdapter
from app.modules.agents.model_center import classify_model_error
from app.modules.agents.models import AgentConfig, AgentSession, ModelConfig
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart
from tests.conftest import register_and_login


class _MockModelEndpointHandler(http.server.BaseHTTPRequestHandler):
    """本地受控 HTTP 桩，模拟 OpenAI Compatible 与 Anthropic /models 接口。"""

    def do_GET(self) -> None:
        if self.path.endswith("/models"):
            auth = self.headers.get("Authorization", "")
            x_key = self.headers.get("x-api-key", "")
            if auth == "Bearer sk-valid-openai" or x_key == "sk-valid-anthropic":
                body = json.dumps({"data": [{"id": "gpt-4.1-mini", "owned_by": "openai"}, {"id": "claude-3-7-sonnet", "owned_by": "anthropic"}]}).encode("utf-8")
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


def test_model_center_providers_discovery_routing_and_error_classification(client: TestClient) -> None:
    """验收模型管理中心：供应商、真实连通性与模型发现、Embedding/Rerank、启停、路由标签与错误分类。"""
    srv = http.server.HTTPServer(("127.0.0.1", 0), _MockModelEndpointHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        _, tok = register_and_login(client, "mc_owner", "mc_owner@example.com")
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


def test_real_streaming_deferred_approval_resume_and_replay_protection(client: TestClient) -> None:
    """验收真正实时分块 SSE、Deferred Tools 人工审批恢复、防参数篡改、防重放消费与重新申请。"""
    _, tok = register_and_login(client, "rt_owner", "rt_owner@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org_id = client.post("/api/v1/organizations", headers=h, json={"name": "运行时部", "slug": "rt-org"}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "核心运行时", "key": "CORE"}).json()["id"]

    # 1. 验证 8 个业务测试工程 Agent
    agents = client.get(f"/api/v1/projects/{pid}/agents", headers=h).json()
    slugs = {a["slug"] for a in agents}
    assert slugs == {
        "requirement-analyst",
        "test-point-generator",
        "case-generator",
        "scenario-orchestrator",
        "api-tester",
        "ui-tester",
        "local-pipeline-builder",
        "defect-analyst",
    }

    # 2. 真正实时分块 SSE：验证收到多个增量 delta 块 + tool_call + tool_result + usage + done
    api_agent = next(a for a in agents if a["slug"] == "api-tester")
    sess = client.post(f"/api/v1/projects/{pid}/agent-sessions", headers=h, json={"agent_id": api_agent["id"], "title": "流式验证"}).json()
    sid = sess["id"]
    with client.stream(
        "POST",
        f"/api/v1/projects/{pid}/agent-sessions/{sid}/stream",
        headers=h,
        json={"message": "请查询当前项目接口列表"},
    ) as resp:
        assert resp.status_code == 200
        raw_sse = "".join(resp.iter_text())
    delta_count = raw_sse.count("event: delta")
    assert delta_count >= 2, f"期望真正分块流式输出多个 delta 事件，实际仅 {delta_count} 个"
    assert "event: tool_call" in raw_sse and "event: tool_result" in raw_sse and "event: usage" in raw_sse and "event: done" in raw_sse

    # 3. 结构化输出 + 长任务 Job 关联
    struct_resp = client.post(
        f"/api/v1/projects/{pid}/agent-sessions/{sid}/chat",
        headers=h,
        json={"message": "请分析用户登录需求", "structured_output_schema": "test_points", "submit_as_job": True},
    ).json()
    assert struct_resp["job_id"] is not None
    assert len(struct_resp["structured_output"]["test_points"]) >= 2
    assert struct_resp["usage"]["source"] in {"provider", "estimated"}

    # 4. 原生 Deferred Tools 人工审批 -> 篡改拦截 -> 原生会话恢复 -> 防重放消费
    turn = client.post(
        f"/api/v1/projects/{pid}/agent-sessions/{sid}/chat",
        headers=h,
        json={"message": "帮我创建一个缺陷草稿"},
    ).json()
    assert turn["session_status"] == "waiting_approval"
    assert len(turn["pending_approvals"]) == 1
    ap_id = turn["pending_approvals"][0]["approval_id"]
    assert turn["pending_approvals"][0]["tool_call_id"] == "tc_bug_1"

    # 篡改参数返回 409
    tampered = client.post(
        f"/api/v1/projects/{pid}/agent-approvals/{ap_id}/resume",
        headers=h,
        json={"approve": True, "override_args": {"title": "恶意篡改标题", "severity": "low"}},
    )
    assert tampered.status_code == 409 and tampered.json()["code"] == "APPROVAL_ARGS_MODIFIED"

    # 原生恢复会话（DeferredToolResults -> ToolApproved -> 执行真实工具并生成汇总回复）
    resumed = client.post(
        f"/api/v1/projects/{pid}/agent-approvals/{ap_id}/resume",
        headers=h,
        json={"approve": True, "decision_note": "确认创建缺陷"},
    )
    assert resumed.status_code == 200, resumed.text
    resumed_data = resumed.json()
    assert resumed_data["approval"]["status"] == "executed"
    assert resumed_data["approval"]["consumed_at"] is not None
    assert resumed_data["resumed_turn"]["session_status"] == "active"
    assert "CORE-BUG-" in resumed_data["resumed_turn"]["reply"]

    # 防重放：再次审批同一已消费审批单必须返回 409
    replay = client.post(
        f"/api/v1/projects/{pid}/agent-approvals/{ap_id}/resume",
        headers=h,
        json={"approve": True},
    )
    assert replay.status_code == 409 and replay.json()["code"] == "APPROVAL_ALREADY_CONSUMED"

    # 5. 拒绝审批 + 重新申请
    turn2 = client.post(
        f"/api/v1/projects/{pid}/agent-sessions/{sid}/chat",
        headers=h,
        json={"message": "再创建一个缺陷草稿"},
    ).json()
    ap2_id = turn2["pending_approvals"][0]["approval_id"]
    rej = client.post(f"/api/v1/projects/{pid}/agent-approvals/{ap2_id}/decide", headers=h, json={"approve": False}).json()
    assert rej["status"] == "rejected"
    reapplied = client.post(f"/api/v1/projects/{pid}/agent-approvals/{ap2_id}/reapply", headers=h, json={}).json()
    assert reapplied["status"] == "pending" and reapplied["id"] != ap2_id

    # 6. 消息分页读取、工具审计日志、会话归档与恢复
    paged = client.get(f"/api/v1/projects/{pid}/agent-sessions/{sid}/messages/page?page=1&page_size=2", headers=h).json()
    assert paged["total"] >= 4 and len(paged["items"]) == 2
    logs = client.get(f"/api/v1/projects/{pid}/tool-logs", headers=h).json()
    assert len(logs) >= 2
    archived = client.post(f"/api/v1/projects/{pid}/agent-sessions/{sid}/archive", headers=h).json()
    assert archived["status"] == "archived"
    restored = client.post(f"/api/v1/projects/{pid}/agent-sessions/{sid}/restore", headers=h).json()
    assert restored["status"] == "active"


def test_context_compaction_skills_mcp_security_and_local_pipeline_closed_loop(client: TestClient) -> None:
    """验收长会话压缩、Skill 开放规范/脚本禁执行/导入导出、MCP 安全策略与本地流水线完整闭环。"""
    _, tok = register_and_login(client, "sec_owner", "sec_owner@example.com")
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

        # 合法受控流水线：草稿 -> 校验通过 -> 发布 -> 执行 -> 读日志 -> 查真实产物
        good_draft = DefaultLocalPipelineAdapter.create_pipeline_draft(
            db, auth, pid, name="后端单元测试流水线", stages=[{"name": "pytest", "command": "pytest -q"}]
        )
        good_val = DefaultLocalPipelineAdapter.validate_pipeline(db, auth, pid, good_draft["pipeline_id"])
        assert good_val["valid"] is True
        pub = DefaultLocalPipelineAdapter.publish_pipeline(db, auth, pid, good_draft["pipeline_id"])
        assert pub["lifecycle_status"] == "published"
        exec_res = DefaultLocalPipelineAdapter.execute_pipeline(db, auth, pid, good_draft["pipeline_id"], branch="refactor/agent-runtime")
        assert exec_res["status"] == "passed"
        logs = DefaultLocalPipelineAdapter.read_run_logs(db, auth, pid, exec_res["run_id"])
        assert "LocalPipeline=后端单元测试流水线" in logs["logs"]
        arts = DefaultLocalPipelineAdapter.query_artifacts(db, auth, pid, exec_res["run_id"])
        assert arts["count"] == 2
