"""Track B1 Admin AI 生命周期与 Track B4–B6 运营后端补齐集成测试。"""
from __future__ import annotations

import http.server
import io
import json
import threading
import zipfile
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.database import SessionLocal
from app.modules.agents.models import AgentApproval, AgentSession, ToolExecutionLog
from app.modules.agents.workspace_models import SuperAgentTask
from app.modules.web_testing.asset_service import load_auth_storage_state
from tests.conftest import create_admin_and_login, register_and_login


class _StubServer(http.server.BaseHTTPRequestHandler):
    mcp_tools = [
        {"name": "read_docs", "description": "只读查询", "annotations": {"readOnlyHint": True}, "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}},
        {"name": "trigger_build", "description": "触发构建", "annotations": {"destructiveHint": True}, "inputSchema": {"type": "object", "properties": {"env": {"type": "string"}}, "required": ["env"]}},
    ]

    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"data": [{"id": "gpt-4.1-mini"}]}).encode())

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
        payload = json.loads(raw or "{}")
        if self.path.endswith("/chat/completions"):
            if payload.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n')
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"choices": [{"message": {"role": "assistant", "content": '{"ok": true}'}}]}).encode())
            return
        if self.path.endswith("/mcp"):
            method = payload.get("method")
            res = {"tools": self.mcp_tools} if method == "tools/list" else {"content": [{"type": "text", "text": f"called:{payload.get('params', {}).get('name')}"}]}
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': 1, 'result': res})}\n\n".encode())
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, *args) -> None:
        pass


def _setup_org_project(client: TestClient, username: str = "b_owner") -> tuple[dict[str, str], int, int, int]:
    uid, tok = create_admin_and_login(client, username, f"{username}@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    slug = f"{username.replace('_', '-')}-org"
    key = username.replace("_", "")[:6].upper()
    org_resp = client.post("/api/v1/organizations", headers=h, json={"name": f"{username} Org", "slug": slug})
    assert org_resp.status_code == 201, org_resp.text
    org_id = org_resp.json()["id"]
    proj_resp = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": f"{username} Proj", "key": key})
    assert proj_resp.status_code == 201, proj_resp.text
    return h, org_id, proj_resp.json()["id"], uid


def test_models_lifecycle_key_rotation_probes_refs_and_safe_delete(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "OUTBOUND_ALLOWED_HOSTS", "127.0.0.1")
    srv = http.server.HTTPServer(("127.0.0.1", 0), _StubServer)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        h, org_id, pid, _ = _setup_org_project(client, "mdl_admin")
        prov = client.post(f"/api/v1/organizations/{org_id}/model-providers", headers=h, json={"name": "P1", "provider_type": "openai_compatible", "base_url": f"http://127.0.0.1:{port}/v1", "api_key": "sk-prov-secret-1111"}).json()
        assert prov["has_api_key"] is True and "sk-prov-secret-1111" not in json.dumps(prov)
        rot_p = client.post(f"/api/v1/organizations/{org_id}/model-providers/{prov['id']}/rotate-key", headers=h, json={"api_key": "sk-prov-rotated-9999"}).json()
        assert rot_p["has_api_key"] is True and rot_p["api_key_masked"] != prov["api_key_masked"]

        m1 = client.post(f"/api/v1/organizations/{org_id}/models", headers=h, json={"provider_id": prov["id"], "name": "主对话模型", "model_kind": "chat", "model_id": "gpt-4.1-mini", "api_key": "sk-m1-secret-1234"}).json()
        m2 = client.post(f"/api/v1/organizations/{org_id}/models", headers=h, json={"provider_id": prov["id"], "name": "替代模型", "model_kind": "chat", "model_id": "gpt-4.1-mini", "api_key": "sk-m2-secret-5678"}).json()
        assert m1["has_api_key"] is True and "sk-m1-secret-1234" not in json.dumps(m1)

        # 留空 api_key 编辑不得清空已有密钥
        patched = client.patch(f"/api/v1/organizations/{org_id}/models/{m1['id']}", headers=h, json={"name": "主对话模型-已编辑", "api_key": ""}).json()
        assert patched["name"] == "主对话模型-已编辑" and patched["has_api_key"] is True and patched["api_key_masked"] == m1["api_key_masked"]

        rotated = client.post(f"/api/v1/organizations/{org_id}/models/{m1['id']}/rotate-key", headers=h, json={"api_key": "sk-new-secret-abcd"}).json()
        assert rotated["has_api_key"] is True and rotated["api_key_masked"] != m1["api_key_masked"] and "sk-new-secret-abcd" not in json.dumps(rotated)

        # 分项探针
        for mode in ("connectivity", "streaming", "tool_calling", "structured_output", "all"):
            r = client.post(f"/api/v1/organizations/{org_id}/models/{m1['id']}/test", headers=h, json={"probe_mode": mode})
            assert r.status_code == 200 and r.json()["ok"] is True and r.json()["probe_mode"] == mode
            if mode != "all":
                assert r.json()[mode]["ok"] is True

        # 绑定至 Agent、Team 与 KB，校验引用影响与 409 安全删除拦截
        ag = client.post(f"/api/v1/projects/{pid}/agents", headers=h, json={"name": "测试Agent", "slug": "test-ag", "default_model_id": m1["id"]}).json()
        tm = client.post(f"/api/v1/projects/{pid}/teams", headers=h, json={"name": "测试团队", "role_model_policies_json": {"supervisor": {"model_id": m1["id"]}}}).json()
        emb1 = client.post(f"/api/v1/organizations/{org_id}/models", headers=h, json={"provider_id": prov["id"], "name": "向量1", "model_kind": "embedding", "model_id": "emb-1", "api_key": "sk-e1"}).json()
        kb = client.post(f"/api/v1/projects/{pid}/knowledge/bases", headers=h, json={"name": "测试KB", "embedding_model_id": emb1["id"]}).json()

        refs = client.get(f"/api/v1/organizations/{org_id}/models/{m1['id']}/references", headers=h).json()
        assert refs["agents"]["count"] == 1 and refs["teams"]["count"] == 1 and refs["has_active_references"] is True
        emb_refs = client.get(f"/api/v1/organizations/{org_id}/models/{emb1['id']}/references", headers=h).json()
        assert emb_refs["knowledge_bases"]["count"] == 1 and emb_refs["knowledge_bases"]["items"][0]["id"] == kb["id"]

        blocked = client.delete(f"/api/v1/organizations/{org_id}/models/{m1['id']}", headers=h)
        assert blocked.status_code == 409 and blocked.json()["details"]["agents"]["count"] == 1

        # 指定替代模型迁移并删除
        deleted = client.delete(f"/api/v1/organizations/{org_id}/models/{m1['id']}?replacement_model_id={m2['id']}", headers=h)
        assert deleted.status_code == 200 and deleted.json()["deleted"] is True and deleted.json()["replaced_by"] == m2["id"]
        agents_after = client.get(f"/api/v1/projects/{pid}/agents", headers=h).json()
        assert next(a for a in agents_after if a["id"] == ag["id"])["default_model_id"] == m2["id"]
        team_after = client.get(f"/api/v1/projects/{pid}/teams/{tm['id']}", headers=h).json()
        assert team_after["role_model_policies_json"]["supervisor"]["model_id"] == m2["id"]

        # 供应商引用拦截与强删
        assert client.delete(f"/api/v1/organizations/{org_id}/model-providers/{prov['id']}", headers=h).status_code == 409
        assert client.delete(f"/api/v1/organizations/{org_id}/model-providers/{prov['id']}?force=true", headers=h).status_code == 200
    finally:
        srv.shutdown()


def test_mcp_diff_debug_policy_and_delete_refs(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "OUTBOUND_ALLOWED_HOSTS", "127.0.0.1")
    _StubServer.mcp_tools = [
        {"name": "read_docs", "description": "只读查询", "annotations": {"readOnlyHint": True}, "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}},
        {"name": "trigger_build", "description": "触发构建", "annotations": {"destructiveHint": True}, "inputSchema": {"type": "object", "properties": {"env": {"type": "string"}}, "required": ["env"]}},
    ]
    srv = http.server.HTTPServer(("127.0.0.1", 0), _StubServer)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        h, org_id, pid, _ = _setup_org_project(client, "mcp_owner")
        t_uid, t_tok = register_and_login(client, "mcp_tester", "mcp_tester@example.com")
        client.post(f"/api/v1/organizations/{org_id}/members", headers=h, json={"user_id": t_uid, "role": "member"})
        client.post(f"/api/v1/projects/{pid}/members", headers=h, json={"user_id": t_uid, "role": "tester"})
        h_tester = {"Authorization": f"Bearer {t_tok}"}

        mcp = client.post(f"/api/v1/projects/{pid}/mcp-servers", headers=h, json={"name": "CI MCP", "transport": "sse", "endpoint_url": f"http://127.0.0.1:{port}/mcp", "required_role": "tester"}).json()
        assert "tool_policies_json" in mcp and "env_keys_json" in mcp
        d1 = client.post(f"/api/v1/projects/{pid}/mcp-servers/{mcp['id']}/discover", headers=h).json()
        assert d1["ok"] is True and set(d1["added_tools"]) == {"read_docs", "trigger_build"} and d1["removed_tools"] == []

        # 第二次发现变更：移除 trigger_build，新增 list_jobs
        _StubServer.mcp_tools = [
            {"name": "read_docs", "description": "只读查询", "annotations": {"readOnlyHint": True}, "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}},
            {"name": "list_jobs", "description": "只读列表", "annotations": {"readOnlyHint": True}, "inputSchema": {"type": "object", "properties": {}}},
            {"name": "trigger_build", "description": "触发构建", "annotations": {"destructiveHint": True}, "inputSchema": {"type": "object", "properties": {"env": {"type": "string"}}, "required": ["env"]}},
        ]
        d2 = client.post(f"/api/v1/projects/{pid}/mcp-servers/{mcp['id']}/discover", headers=h).json()
        assert d2["added_tools"] == ["list_jobs"] and d2["unchanged_tools"] == ["read_docs", "trigger_build"]

        _StubServer.mcp_tools = _StubServer.mcp_tools[:2]
        d3 = client.post(f"/api/v1/projects/{pid}/mcp-servers/{mcp['id']}/discover", headers=h).json()
        assert d3["removed_tools"] == ["trigger_build"]

        # 恢复含 destructiveHint 的工具用于调试权限测试
        _StubServer.mcp_tools.append({"name": "trigger_build", "description": "触发构建", "annotations": {"destructiveHint": True}, "inputSchema": {"type": "object", "properties": {"env": {"type": "string"}}, "required": ["env"]}})
        client.post(f"/api/v1/projects/{pid}/mcp-servers/{mcp['id']}/discover", headers=h)

        # Schema 校验拦截 + 只读工具放行 + 破坏性工具拦截/确认
        bad_args = client.post(f"/api/v1/projects/{pid}/mcp-servers/{mcp['id']}/tools/read_docs/debug", headers=h_tester, json={"arguments": {}})
        assert bad_args.status_code == 422 and bad_args.json()["code"] == "MCP_INVALID_ARGS"
        ok_ro = client.post(f"/api/v1/projects/{pid}/mcp-servers/{mcp['id']}/tools/read_docs/debug", headers=h_tester, json={"arguments": {"q": "api"}})
        assert ok_ro.status_code == 200 and ok_ro.json()["read_only"] is True
        denied_rw = client.post(f"/api/v1/projects/{pid}/mcp-servers/{mcp['id']}/tools/trigger_build/debug", headers=h_tester, json={"arguments": {"env": "qa"}})
        assert denied_rw.status_code == 403
        need_confirm = client.post(f"/api/v1/projects/{pid}/mcp-servers/{mcp['id']}/tools/trigger_build/debug", headers=h, json={"arguments": {"env": "qa"}})
        assert need_confirm.status_code == 403 and need_confirm.json()["code"] == "MCP_DEBUG_APPROVAL_REQUIRED"
        ok_rw = client.post(f"/api/v1/projects/{pid}/mcp-servers/{mcp['id']}/tools/trigger_build/debug", headers=h, json={"arguments": {"env": "qa"}, "confirm_side_effect": True})
        assert ok_rw.status_code == 200 and ok_rw.json()["result"]["content"][0]["text"] == "called:trigger_build"

        # 本地 tool_policies_json 覆盖外部 readOnlyHint、enabled=False 拦截与 mcp_{id}_{name} 审批单校验
        patched_mcp = client.patch(f"/api/v1/projects/{pid}/mcp-servers/{mcp['id']}", headers=h, json={"tool_policies_json": {"read_docs": {"risk_level": "side_effect_high"}}}).json()
        assert patched_mcp["tool_policies_json"]["read_docs"]["risk_level"] == "side_effect_high"
        assert client.post(f"/api/v1/projects/{pid}/mcp-servers/{mcp['id']}/tools/read_docs/debug", headers=h_tester, json={"arguments": {"q": "api"}}).status_code == 403
        client.patch(f"/api/v1/projects/{pid}/mcp-servers/{mcp['id']}", headers=h, json={"tool_policies_json": {"read_docs": {"enabled": False}}})
        disabled_resp = client.post(f"/api/v1/projects/{pid}/mcp-servers/{mcp['id']}/tools/read_docs/debug", headers=h, json={"arguments": {"q": "api"}})
        assert disabled_resp.status_code == 403 and disabled_resp.json()["code"] == "MCP_TOOL_DISABLED"
        with SessionLocal() as db:
            sess = AgentSession(project_id=pid, user_id=t_uid, title="MCP审批调试")
            db.add(sess)
            db.flush()
            ap = AgentApproval(
                project_id=pid, session_id=sess.id, requested_by=t_uid, mcp_server_id=mcp["id"],
                tool_source="mcp", tool_name=f"mcp_{mcp['id']}_trigger_build", operation_summary="触发构建",
                args_hash="mcp_debug_hash", expires_at=datetime.now(UTC) + timedelta(hours=1), status="approved",
            )
            db.add(ap)
            db.commit()
            ap_id = ap.id
        ok_ap = client.post(f"/api/v1/projects/{pid}/mcp-servers/{mcp['id']}/tools/trigger_build/debug", headers=h_tester, json={"arguments": {"env": "qa"}, "approval_id": ap_id})
        assert ok_ap.status_code == 200 and ok_ap.json()["result"]["content"][0]["text"] == "called:trigger_build"

        # 绑定 Agent 拦截删除 + force 删除
        client.post(f"/api/v1/projects/{pid}/agents", headers=h, json={"name": "MCP绑定Agent", "slug": "mcp-ag", "allowed_mcp_ids": [mcp["id"]]})
        assert client.delete(f"/api/v1/projects/{pid}/mcp-servers/{mcp['id']}", headers=h).status_code == 409
        assert client.delete(f"/api/v1/projects/{pid}/mcp-servers/{mcp['id']}?force=true", headers=h).json()["deleted"] is True
    finally:
        srv.shutdown()


def test_skills_preview_conflicts_revisions_refs_and_tool_logs_paged(client: TestClient) -> None:
    h, org_id, pid, uid = _setup_org_project(client, "sk_owner")
    # 1. 不安全路径预览拦截
    unsafe = client.post(f"/api/v1/projects/{pid}/skills/import/preview", headers=h, json={"skills": [{"slug": "bad", "resources_json": {"files": [{"path": "../etc/passwd"}]}}]})
    assert unsafe.status_code == 200 and unsafe.json()["valid"] is False
    # 2. 未授权可执行脚本预览拦截
    unauth_exec = client.post(f"/api/v1/projects/{pid}/skills/import/preview", headers=h, json={"skills": [{"slug": "exec", "resources_json": {"scripts_executable": True, "files": [{"path": "scripts/run.sh", "executable": True}]}}]})
    assert unauth_exec.status_code == 200 and unauth_exec.json()["valid"] is False and len(unauth_exec.json()["unauthorized_scripts"]) >= 1
    # 3. 体积上限拦截
    oversized = client.post(f"/api/v1/projects/{pid}/skills/import/preview", headers=h, json={"skills": [{"slug": "big", "markdown_content": "x" * 2048}], "max_archive_bytes": 1024})
    assert oversized.status_code == 200 and oversized.json()["valid"] is False

    # 4. Zip 导入（含冲突 skip / overwrite）
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("demo-skill/SKILL.md", "---\nname: Demo Skill\nversion: 1.0.0\n---\n# Body")
        zf.writestr("demo-skill/scripts/helper.py", "print(1)")
    zip_bytes = buf.getvalue()
    prev_new = client.post(f"/api/v1/projects/{pid}/skills/import/preview", headers=h, files={"file": ("demo.zip", zip_bytes, "application/zip")}, data={"conflict_strategy": "skip"}).json()
    assert prev_new["valid"] is True and prev_new["summary"]["create_count"] == 1 and len(prev_new["detected_scripts"]) == 1

    imported = client.post(f"/api/v1/projects/{pid}/skills/import", headers=h, files={"file": ("demo.zip", zip_bytes, "application/zip")}, data={"conflict_strategy": "overwrite"}).json()
    sk_id = next(s["id"] for s in imported if s["slug"] == "demo-skill")

    prev_skip = client.post(f"/api/v1/projects/{pid}/skills/import/preview", headers=h, json={"skills": [{"slug": "demo-skill", "version": "2.0.0"}], "conflict_strategy": "skip"}).json()
    assert prev_skip["summary"]["skip_count"] == 1 and prev_skip["items"][0]["action"] == "skip"
    client.post(f"/api/v1/projects/{pid}/skills/import", headers=h, json={"skills": [{"slug": "demo-skill", "version": "2.0.0"}], "conflict_strategy": "skip"})
    assert next(s for s in client.get(f"/api/v1/projects/{pid}/skills", headers=h).json() if s["id"] == sk_id)["version"] == "1.0.0"

    # 5. 发布版本、引用及真实使用历史、安全删除
    rev = client.post(f"/api/v1/projects/{pid}/skills/{sk_id}/revisions", headers=h, json={"change_note": "发布 v1"})
    assert rev.status_code == 201 and rev.json()["version_no"] == 1
    ag = client.post(f"/api/v1/projects/{pid}/agents", headers=h, json={"name": "Skill Agent", "slug": "sk-ag", "allowed_skills": ["demo-skill"]}).json()
    tm = client.post(f"/api/v1/projects/{pid}/teams", headers=h, json={"name": "Skill Team", "supervisor_agent_id": ag["id"]}).json()

    with SessionLocal() as db:
        sess = AgentSession(project_id=pid, user_id=uid, agent_id=ag["id"], title="测试会话", loaded_skills=["demo-skill"])
        db.add(sess)
        db.flush()
        task = SuperAgentTask(organization_id=org_id, project_id=pid, session_id=sess.id, team_id=tm["id"], created_by=uid, title="T1", goal="G1", correlation_id="corr-t1")
        db.add(task)
        now = datetime.now(UTC)
        db.add(ToolExecutionLog(project_id=pid, session_id=sess.id, tool_name="load_skill_content", args_summary={"slug": "demo-skill"}, status="succeeded", tool_source="platform", trace_id="corr-t1", created_at=now - timedelta(minutes=5)))
        db.add(ToolExecutionLog(project_id=pid, tool_name="query_apis", args_summary={}, status="failed", tool_source="mcp", trace_id="tr-other", created_at=now))
        db.commit()
        tid = task.id

    sk_refs = client.get(f"/api/v1/projects/{pid}/skills/{sk_id}/references", headers=h).json()
    assert sk_refs["agents"]["count"] == 1 and sk_refs["usage_summary"]["sessions_loaded_count"] == 1 and sk_refs["usage_summary"]["tool_invocation_count"] == 1
    assert client.delete(f"/api/v1/projects/{pid}/skills/{sk_id}", headers=h).status_code == 409
    assert client.delete(f"/api/v1/projects/{pid}/skills/{sk_id}?force=true", headers=h).json()["deleted"] is True

    # 6. Agent / Team 依赖诊断与 Tool Logs 服务端分页
    ag_refs = client.get(f"/api/v1/projects/{pid}/agents/{ag['id']}/references", headers=h).json()
    assert ag_refs["teams"]["count"] == 1 and ag_refs["can_delete"] is False
    tm_refs = client.get(f"/api/v1/projects/{pid}/teams/{tm['id']}/references", headers=h).json()
    assert tm_refs["active_tasks"]["count"] == 1 and tm_refs["can_delete"] is False

    paged = client.get(f"/api/v1/projects/{pid}/tool-logs/paged?page=1&page_size=1&task_id={tid}&status=succeeded", headers=h).json()
    assert paged["total"] == 1 and len(paged["items"]) == 1 and paged["items"][0]["tool_name"] == "load_skill_content"


def test_operational_routers_b4_to_b6(client: TestClient) -> None:
    h, _, pid, _ = _setup_org_project(client, "ops_owner")
    # Web Testing: Auth Profile Edit（加密态保护）+ Page Object Clone
    auth_prof = client.post(f"/api/v1/projects/{pid}/web-auth-profiles", headers=h, json={"name": "SSO态", "storage_state": {"cookies": [{"name": "sid", "value": "secret-cookie"}], "origins": []}}).json()
    assert "secret-cookie" not in json.dumps(auth_prof)
    renamed = client.patch(f"/api/v1/projects/{pid}/web-auth-profiles/{auth_prof['id']}", headers=h, json={"name": "SSO态-更新"}).json()
    assert renamed["name"] == "SSO态-更新" and renamed["masked_summary"] == auth_prof["masked_summary"]
    with SessionLocal() as db:
        assert load_auth_storage_state(db, pid, auth_prof["id"])["cookies"][0]["value"] == "secret-cookie"
    rekeyed = client.patch(f"/api/v1/projects/{pid}/web-auth-profiles/{auth_prof['id']}", headers=h, json={"storage_state": {"cookies": [{"name": "a", "value": "1"}, {"name": "b", "value": "2"}], "origins": []}}).json()
    assert "cookies=2" in rekeyed["masked_summary"] and "secret" not in json.dumps(rekeyed)

    page = client.post(f"/api/v1/projects/{pid}/web-pages", headers=h, json={"name": "登录页", "url_path": "/login", "locators": {"btn": {"strategy": "test_id", "value": "submit"}}}).json()
    page_clone = client.post(f"/api/v1/projects/{pid}/web-pages/{page['id']}/clone", headers=h).json()
    assert page_clone["id"] != page["id"] and page_clone["url_path"] == "/login"

    # Mocking: 规则重叠/优先级检查 + 日志服务端分页
    r_wild = client.post(f"/api/v1/projects/{pid}/mock-rules", headers=h, json={"name": "宽泛规则", "method": "GET", "path_pattern": "/users/*", "response_status": 200}).json()
    r_exact = client.post(f"/api/v1/projects/{pid}/mock-rules", headers=h, json={"name": "精确规则", "method": "GET", "path_pattern": "/users/{id}", "response_status": 200}).json()
    ov = client.post(f"/api/v1/projects/{pid}/mock-rules/check-overlap", headers=h, json={"rule_id": r_exact["id"], "method": "GET", "path_pattern": "/users/{id}"}).json()
    assert ov["has_overlap"] is True and ov["is_shadowed"] is True and ov["shadowed_by"][0]["rule_id"] == r_wild["id"]
    prec = client.get(f"/api/v1/projects/{pid}/mock-rules/precedence", headers=h).json()
    assert prec[1]["rule_id"] == r_exact["id"] and r_wild["id"] in prec[1]["shadowed_by_rule_ids"]

    client.get(f"/api/v1/mock/{pid}/users/42")
    client.post(f"/api/v1/mock/{pid}/orders/99")
    mlogs = client.get(f"/api/v1/projects/{pid}/mock-logs/paged?page=1&page_size=1&method=GET&path=/users", headers=h).json()
    assert mlogs["total"] == 1 and mlogs["items"][0]["path"] == "/users/42"

    # Data Factory: 模板克隆
    tpl = client.post(f"/api/v1/projects/{pid}/data-templates", headers=h, json={"name": "用户模板", "schema_spec": {"name": "name"}, "cleanup_config": {"mode": "none"}}).json()
    tpl_clone = client.post(f"/api/v1/projects/{pid}/data-templates/{tpl['id']}/clone", headers=h, json={"name": "用户模板V2"}).json()
    assert tpl_clone["name"] == "用户模板V2" and tpl_clone["schema_spec"] == {"name": "name"}

    # Security Testing: 扫描配置克隆（保留授权范围、剥离历史主动审批）
    tgt = client.post(f"/api/v1/projects/{pid}/targets", headers=h, json={"scheme": "http", "host": "127.0.0.1", "port": 8080, "allow_active_scan": True, "note": "测试靶场"}).json()
    sc = client.post(f"/api/v1/projects/{pid}/security-scans", headers=h, json={"target_id": tgt["id"], "name": "主动扫描", "scan_mode": "active"}).json()
    client.post(f"/api/v1/projects/{pid}/security-scans/{sc['id']}/approve-active", headers=h, json={"approved": True, "approval_note": "已批准窗口"})
    sc_clone = client.post(f"/api/v1/projects/{pid}/security-scans/{sc['id']}/clone", headers=h).json()
    assert sc_clone["id"] != sc["id"] and sc_clone["target_id"] == tgt["id"] and "active_scan_approval" not in sc_clone["options"]
