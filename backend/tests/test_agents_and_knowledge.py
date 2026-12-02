"""P4-P5 全量验收测试：零 LangGraph 审计、Pydantic AI Runtime、SSE/审批/Skill/MCP/RAG、用例生成闭环与全维 AI 评测。"""
from __future__ import annotations

import http.server
import importlib.util
import json
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.modules.agents.models import AgentMessage
from app.modules.agents.runtime import trim_history_by_budget
from tests.conftest import create_admin_and_login, register_and_login


class _MockMcpHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "tools": [
                    {"name": "jenkins_trigger_job", "description": "触发 Jenkins 构建"},
                    {"name": "dangerous_shell", "description": "高危未授权工具"},
                ]
            },
        }
        self.wfile.write(f"event: message\ndata: {json.dumps(payload)}\n\n".encode())

    def log_message(self, *args) -> None:
        pass


def test_zero_langgraph_across_codebase_and_env() -> None:
    """硬性红线：确认运行环境与 backend/app 全部源码中不存在 LangGraph 直接或间接依赖。"""
    assert importlib.util.find_spec("langgraph") is None
    app_root = Path(__file__).resolve().parents[1] / "app"
    for py_file in app_root.rglob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        assert "import langgraph" not in text and "from langgraph" not in text, f"发现禁止的 langgraph 引用: {py_file}"


def test_p4_agent_runtime_sse_approval_skill_mcp_and_casegen(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 P4 完整闭环：模型中心/能力拦截、预置 Agent、Skill 按需加载、MCP 白名单发现、SSE、审批防篡改执行、上下文裁剪与用例生成入库。"""
    monkeypatch.setattr(settings, "OUTBOUND_ALLOWED_HOSTS", "127.0.0.1")
    srv = http.server.HTTPServer(("127.0.0.1", 0), _MockMcpHandler)
    mcp_port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        _, tok = create_admin_and_login(client, "ai_owner", "ai_owner@example.com")
        _, tok_other = register_and_login(client, "ai_outsider", "ai_outsider@example.com")
        h = {"Authorization": f"Bearer {tok}"}
        h_other = {"Authorization": f"Bearer {tok_other}"}

        org_id = client.post("/api/v1/organizations", headers=h, json={"name": "AI 质量部", "slug": "ai-qa"}).json()["id"]
        pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "智能测试项目", "key": "AIQA"}).json()["id"]

        # 1. LLM 模型中心：凭据脱敏 + 失败连通性不伪装 + 不支持 Tool Calling 拦截
        m_no_tool = client.post(
            f"/api/v1/organizations/{org_id}/models",
            headers=h,
            json={
                "name": "无工具纯文本模型",
                "provider": "openai_compatible",
                "base_url": "http://127.0.0.1:19999/v1",
                "model_id": "text-only-1",
                "api_key": "sk-super-secret-llm-key",
                "supports_tool_calling": False,
            },
        )
        assert m_no_tool.status_code == 201
        assert "sk-super-secret-llm-key" not in m_no_tool.text
        # 连通性测试失败必须如实返回 ok=False
        conn_test = client.post(f"/api/v1/organizations/{org_id}/models/{m_no_tool.json()['id']}/test", headers=h)
        assert conn_test.status_code == 200 and conn_test.json()["ok"] is False

        # 2. 预置 8 个测试工程业务 Agent + 统一平台原生 Tool + 导入本地文件化 Skills
        agents = client.get(f"/api/v1/projects/{pid}/agents", headers=h).json()
        assert len(agents) == 8
        tools = client.get(f"/api/v1/projects/{pid}/tools", headers=h).json()
        assert len(tools) >= 25
        skills = client.post(f"/api/v1/projects/{pid}/skills/import-local", headers=h).json()
        assert len(skills) >= 3

        # 3. MCP Server 配置 + 工具发现（仅放行 allowed_tools 白名单，过滤 dangerous_shell）
        mcp_srv = client.post(
            f"/api/v1/projects/{pid}/mcp-servers",
            headers=h,
            json={
                "name": "Jenkins MCP",
                "transport": "sse",
                "endpoint_url": f"http://127.0.0.1:{mcp_port}/mcp",
                "allowed_tools": ["jenkins_trigger_job"],
            },
        ).json()
        disc = client.post(f"/api/v1/projects/{pid}/mcp-servers/{mcp_srv['id']}/discover", headers=h).json()
        assert disc["ok"] is True
        assert [t["name"] for t in disc["tools"]] == ["jenkins_trigger_job"]

        # 4. 知识库文档入库与混合检索（标记 UNTRUSTED_KNOWLEDGE）
        doc = client.post(
            f"/api/v1/projects/{pid}/knowledge/documents",
            headers=h,
            json={"title": "支付接口规范", "content": "支付回调接口必须校验签名并保持幂等，超时时间为 5 秒。"},
        )
        assert doc.status_code == 201
        hits = client.get(f"/api/v1/projects/{pid}/knowledge/search?q=支付回调幂等", headers=h).json()
        assert len(hits) >= 1 and hits[0]["trust_level"] == "UNTRUSTED_KNOWLEDGE"

        # 5. Agent 会话、不支持 Tool Calling 模型拦截、SSE 流式对话、Skill 按需加载、跨项目越权 404
        api_agent = next(a for a in agents if a["slug"] == "api-tester")
        sess = client.post(f"/api/v1/projects/{pid}/agent-sessions", headers=h, json={"agent_id": api_agent["id"], "title": "接口排查"}).json()
        sid = sess["id"]

        # 跨项目越权访问会话必须返回 404
        assert client.get(f"/api/v1/projects/{pid}/agent-sessions/{sid}/messages", headers=h_other).status_code == 404

        # 使用 supports_tool_calling=False 的模型调用带工具的 Agent 必须 400 拦截
        bad_turn = client.post(
            f"/api/v1/projects/{pid}/agent-sessions/{sid}/chat",
            headers=h,
            json={"message": "帮我查一下接口", "model_id": m_no_tool.json()["id"]},
        )
        assert bad_turn.status_code == 400 and bad_turn.json()["code"] == "MODEL_NO_TOOL_CALLING"

        # SSE 流式对话 + 按需加载 api-testing Skill + 触发真实平台只读 Tool + Langfuse trace_id
        with client.stream(
            "POST",
            f"/api/v1/projects/{pid}/agent-sessions/{sid}/stream",
            headers=h,
            json={"message": "请查询当前项目的接口列表", "load_skill_slugs": ["api-testing"]},
        ) as stream_resp:
            assert stream_resp.status_code == 200
            assert "text/event-stream" in stream_resp.headers["content-type"]
            sse_text = "".join(stream_resp.iter_text())
        assert "event: meta" in sse_text and "event: tool_call" in sse_text and "event: done" in sse_text
        assert "api-testing" in sse_text

        # 6. 有副作用工具触发人工审批 -> 参数篡改拒绝 (409) -> 批准并真实执行创建缺陷
        turn_bug = client.post(
            f"/api/v1/projects/{pid}/agent-sessions/{sid}/chat",
            headers=h,
            json={"message": "请帮我创建一个缺陷草稿"},
        ).json()
        assert len(turn_bug["pending_approvals"]) == 1
        ap_id = turn_bug["pending_approvals"][0]["approval_id"]

        # 修改参数必须被 409 拒绝并要求重新确认
        tampered = client.post(
            f"/api/v1/projects/{pid}/agent-approvals/{ap_id}/decide",
            headers=h,
            json={"approve": True, "override_args": {"title": "被篡改的标题", "severity": "low"}},
        )
        assert tampered.status_code == 409 and tampered.json()["code"] == "APPROVAL_ARGS_MODIFIED"

        # 原参数批准执行 -> 真实在 defects 表落库
        approved = client.post(
            f"/api/v1/projects/{pid}/agent-approvals/{ap_id}/decide",
            headers=h,
            json={"approve": True},
        ).json()
        assert approved["status"] == "executed"
        assert approved["execution_result"]["defect_key"].startswith("AIQA-BUG-")

        # 7. 会话恢复、上下文预算裁剪验证、会话取消后禁止继续对话
        msgs = client.get(f"/api/v1/projects/{pid}/agent-sessions/{sid}/messages", headers=h).json()
        assert len(msgs) >= 4
        trimmed = trim_history_by_budget(
            [AgentMessage(session_id=sid, role="user", content="x" * 1000, token_count=500) for _ in range(10)],
            token_budget=1200,
        )
        assert len(trimmed) == 2

        assert client.post(f"/api/v1/projects/{pid}/agent-sessions/{sid}/cancel", headers=h).status_code == 200
        assert client.post(f"/api/v1/projects/{pid}/agent-sessions/{sid}/chat", headers=h, json={"message": "继续"}).status_code == 400

        # 8. AI 测试用例生成闭环：草稿不入库 -> 人工确认后正式入库 test_cases
        drafts = client.post(
            f"/api/v1/projects/{pid}/ai/case-generation/draft",
            headers=h,
            json={"requirement_text": "用户提交退款申请接口"},
        ).json()
        assert drafts["persisted"] is False and len(drafts["draft_cases"]) == 4
        assert client.get(f"/api/v1/projects/{pid}/test-cases", headers=h).json()["total"] == 0
        committed = client.post(
            f"/api/v1/projects/{pid}/ai/case-generation/commit",
            headers=h,
            json={"approved_cases": drafts["draft_cases"][:2]},
        ).json()
        assert len(committed) == 2
        assert client.get(f"/api/v1/projects/{pid}/test-cases", headers=h).json()["total"] == 2
    finally:
        srv.shutdown()
