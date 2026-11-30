"""流水线 MCP 接入改造端到端与迁移验收测试。

覆盖：
1. 云效 Flow / Dagu 入口移除与旧数据向前迁移（0109 -> 0110），保留历史运行、报告及附件，旧项目标为待重新绑定。
2. 同项目多连接管理、项目出站白名单校验、跨项目 404 隔离、凭据加密与编辑留空沿用。
3. Jenkins MCP 认证失败、权限不足、工具缺失（连接成功但不可执行）、连接测试绝不触发构建。
4. 并发触发同一 Job 按本次提交的队列/构建标识精确关联、触发超时/缺标识标记待核对绝不重发。
5. 工具返回错误、外部构建失败、成功完成、可选日志/取消工具与自定义工具映射扩展。
"""

from __future__ import annotations

import base64
import io
import json
import zipfile
from decimal import Decimal
from typing import Any

import httpx
import pytest
from alembic import command
from sqlalchemy import inspect, text

from app.core.database.session import SessionLocal
from app.core.security.crypto import encrypt_secret
from app.features.automation_center.models.entities import (
    AutomationArtifact,
    AutomationExecution,
    AutomationIntegrationConfig,
    AutomationPipeline,
    AutomationProject,
    AutomationReport,
)
from app.features.automation_center.services import storage
from app.features.automation_center.services.center_service import AutomationCenterService
from app.features.automation_center.services.stats import pass_rate
from app.features.automation_center.services.storage import safe_extract
from app.mcp import client as mcp_client_module
from tests.conftest import migration_head, unique

API = "/api/v1"


class FakeJenkinsMCP:
    """模拟 Jenkins MCP Server Streamable HTTP 服务端，精确记录每次 JSON-RPC 调用。"""

    def __init__(
        self,
        *,
        expected_auth: str | None = None,
        status_override: int | None = None,
        tools: list[dict[str, Any]] | None = None,
        jobs: list[dict[str, Any]] | None = None,
        queue_items: dict[str, dict[str, Any]] | None = None,
        builds: dict[tuple[str, str], dict[str, Any]] | None = None,
        logs: dict[tuple[str, str], str] | None = None,
        trigger_handler=None,
    ) -> None:
        self.expected_auth = expected_auth
        self.status_override = status_override
        self.tools = tools if tools is not None else [
            {"name": "getJobs", "description": "列出 Jenkins Job"},
            {
                "name": "triggerBuild",
                "description": "触发参数化构建",
                "inputSchema": {"type": "object", "properties": {"jobFullName": {}, "parameters": {}}},
            },
            {"name": "getQueueItem", "description": "查询队列项"},
            {"name": "getBuild", "description": "查询构建详情"},
            {"name": "getBuildLog", "description": "读取构建日志"},
            {"name": "stopBuild", "description": "停止构建"},
        ]
        self.jobs = jobs if jobs is not None else [
            {"fullName": "qa/api-regression", "name": "api-regression", "url": "https://jenkins.local/job/qa/job/api-regression/", "buildable": True},
            {"fullName": "qa/smoke", "name": "smoke", "url": "https://jenkins.local/job/qa/job/smoke/", "buildable": True},
        ]
        self.queue_items = queue_items if queue_items is not None else {}
        self.builds = builds if builds is not None else {}
        self.logs = logs if logs is not None else {}
        self.trigger_handler = trigger_handler
        self.calls: list[dict[str, Any]] = []
        self.stopped: list[tuple[str, str]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        """处理单次 MCP Streamable HTTP POST 请求。"""
        if self.status_override is not None:
            return httpx.Response(self.status_override, json={"error": "denied"})
        if self.expected_auth and request.headers.get("authorization") != self.expected_auth:
            return httpx.Response(401, json={"error": "unauthorized"})

        body = json.loads(request.content.decode("utf-8"))
        method = body.get("method")
        req_id = body.get("id")
        self.calls.append({"method": method, "params": body.get("params") or {}, "url": str(request.url)})

        if method == "initialize":
            return httpx.Response(
                200,
                headers={"MCP-Session-Id": "sess-jenkins-1"},
                json={
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": "2025-11-25",
                        "serverInfo": {"name": "jenkins-mcp-server", "version": "0.14.0"},
                        "capabilities": {"tools": {}},
                    },
                },
            )
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "tools/list":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": req_id, "result": {"tools": self.tools}})
        if method == "tools/call":
            params = body.get("params") or {}
            tool_name = params.get("name")
            args = params.get("arguments") or {}
            return self._handle_tool(req_id, tool_name, args)
        return httpx.Response(400, json={"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "unknown"}})

    def _ok(self, req_id: Any, data: Any, *, is_error: bool = False) -> httpx.Response:
        text_payload = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": text_payload}], "isError": is_error},
            },
        )

    def _handle_tool(self, req_id: Any, tool_name: str, args: dict[str, Any]) -> httpx.Response:
        if tool_name in {"getJobs", "listJobs", "companyListPipelines"}:
            return self._ok(req_id, {"jobs": self.jobs})
        if tool_name in {"triggerBuild", "companyRunPipeline"}:
            if self.trigger_handler is not None:
                res = self.trigger_handler(args)
                if isinstance(res, Exception):
                    raise res
                if isinstance(res, tuple):
                    payload, is_err = res
                    return self._ok(req_id, payload, is_error=is_err)
                return self._ok(req_id, res)
            return self._ok(req_id, {"queueId": 101, "url": "https://jenkins.local/queue/item/101/"})
        if tool_name in {"getQueueItem", "companyQueue"}:
            qid = str(args.get("id") or args.get("queueId") or args.get("queue_id"))
            return self._ok(req_id, self.queue_items.get(qid, {"id": int(qid) if qid.isdigit() else qid, "why": "等待执行节点"}))
        if tool_name in {"getBuild", "companyBuild"}:
            job = str(args.get("jobFullName") or args.get("jobName") or args.get("job") or args.get("pipeline"))
            num = str(args.get("buildNumber") or args.get("number") or args.get("runId"))
            return self._ok(req_id, self.builds.get((job, num), {"number": int(num), "building": True, "result": None}))
        if tool_name == "getBuildLog":
            job = str(args.get("jobFullName") or args.get("jobName"))
            num = str(args.get("buildNumber") or args.get("number"))
            return self._ok(req_id, self.logs.get((job, num), f"console log for {job} #{num}"))
        if tool_name == "stopBuild":
            job = str(args.get("jobFullName") or args.get("jobName"))
            num = str(args.get("buildNumber") or args.get("number"))
            self.stopped.append((job, num))
            return self._ok(req_id, {"stopped": True})
        return self._ok(req_id, f"unknown tool {tool_name}", is_error=True)


def _patch_mcp_transport(monkeypatch, routes: dict[str, FakeJenkinsMCP]) -> None:
    """用内存 httpx.MockTransport 拦截 MCP HTTP 请求，完整走完 MCPStreamableHTTPClient。"""
    def dispatch(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        for prefix, server in routes.items():
            if url.startswith(prefix):
                return server.handle(request)
        return httpx.Response(404, json={"error": "unmatched test endpoint"})

    real_client = httpx.Client

    def make_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(dispatch)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(mcp_client_module.httpx, "Client", make_client)


def _bind_user(api, username: str):
    """封装固定身份的请求客户端，复用 ApiClient 的令牌缓存。"""
    class _Client:
        def get(self, path, **kwargs):
            return api.client.get(path, headers=api.headers(username), **kwargs)

        def post(self, path, **kwargs):
            return api.client.post(path, headers=api.headers(username), **kwargs)

        def patch(self, path, **kwargs):
            return api.client.patch(path, headers=api.headers(username), **kwargs)

        def delete(self, path, **kwargs):
            return api.client.delete(path, headers=api.headers(username), **kwargs)

    return _Client()


@pytest.fixture()
def admin_client(api, admin):
    """返回已登录平台管理员的测试客户端。"""
    return _bind_user(api, admin)


@pytest.fixture()
def user_client(api):
    """注册并登录一个独立的普通测试用户客户端，用于验证跨项目隔离。"""
    username = unique("mcp_other")
    reg = api.register(username)
    assert reg.status_code == 201, reg.text
    api.login(username)
    return _bind_user(api, username)


def _create_project_and_target(client, *, host: str = "jenkins.local", scheme: str = "https", port: int = 443) -> int:
    """创建业务项目并授权指定 MCP 主机进入项目出站白名单。"""
    project = client.post(f"{API}/projects", json={"name": unique("mcp-proj")})
    assert project.status_code == 201, project.text
    project_id = project.json()["id"]
    target = client.post(
        f"{API}/projects/{project_id}/targets",
        json={"scheme": scheme, "host": host, "port": port, "enabled": True},
    )
    assert target.status_code == 201, target.text
    return project_id


def test_pass_rate_excludes_skipped_cases():
    """跳过用例不进入分母，也不能把整份报告判成失败。"""
    assert pass_rate(passed=0, failed=0, broken=0, skipped=4, unknown=0) == Decimal("100.00")
    assert pass_rate(passed=1, failed=1, broken=0, skipped=2, unknown=0) == Decimal("50.00")
    assert pass_rate(passed=1, failed=0, broken=1, skipped=0, unknown=0) == Decimal("50.00")


def test_zip_slip_is_rejected(tmp_path):
    """压缩包中的父目录条目不能写到目标目录之外。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../escape.txt", "bad")
    with pytest.raises(Exception):
        safe_extract(buf.getvalue(), tmp_path / "html")


def test_legacy_yunxiao_dagu_and_callback_routes_removed(admin_client):
    """云效 Flow、Dagu 接入创建及回调、DAG 发现端点均已移除。"""
    project_id = _create_project_and_target(admin_client)
    for provider in ("YUNXIAO", "DAGU"):
        resp = admin_client.post(
            f"{API}/projects/{project_id}/automation-integrations",
            json={
                "provider_type": provider,
                "name": unique("old"),
                "mcp_endpoint": "https://jenkins.local/mcp-server/mcp",
                "mcp_auth_type": "none",
            },
        )
        assert resp.status_code == 422

    assert admin_client.post(f"{API}/automation-callbacks/any-key", json={}).status_code == 404
    assert admin_client.get(f"{API}/automation-callbacks/any-key/history", params={"automation_project_id": 1}).status_code == 404
    assert admin_client.get(f"{API}/automation-integrations/1/dags").status_code == 404
    assert admin_client.post(f"{API}/automation-integrations/1/rotate-callback-key").status_code == 404


def test_migration_0110_archives_legacy_keeps_history_and_rebinds(isolated_migration_database):
    """0109 -> 0110 升级：旧连接归档、旧项目标为待重新绑定、在途记录停同步并保留历史报告关联。"""
    config, engine = isolated_migration_database
    command.downgrade(config, "0109")
    with engine.begin() as conn:
        user_id = conn.execute(text(
            "INSERT INTO \"user\" (username, role, is_active, token_version) "
            "VALUES ('mig0110-user', 'admin', true, 0) RETURNING id"
        )).scalar_one()
        proj_id = conn.execute(text(
            "INSERT INTO project (name, owner_id) VALUES ('mig0110-project', :u) RETURNING id"
        ), {"u": user_id}).scalar_one()
        yx_cfg = conn.execute(text(
            "INSERT INTO automation_integration_config ("
            "project_id, name, provider_type, enabled, api_base_url, access_token_encrypted, "
            "callback_key, callback_secret_encrypted"
            ") VALUES (:p, 'old-yunxiao', 'YUNXIAO', true, 'https://openapi-rdc.aliyuncs.com', 'cipher', 'cb-yx', 'cipher') RETURNING id"
        ), {"p": proj_id}).scalar_one()
        dagu_cfg = conn.execute(text(
            "INSERT INTO automation_integration_config ("
            "project_id, name, provider_type, enabled, api_base_url, access_token_encrypted, "
            "callback_key, callback_secret_encrypted, dagu_base_url, dagu_api_key_configured"
            ") VALUES (:p, 'old-dagu', 'DAGU', true, '', '', 'cb-dg', 'cipher', 'https://dagu.local', true) RETURNING id"
        ), {"p": proj_id}).scalar_one()
        ap_yx = conn.execute(text(
            "INSERT INTO automation_project (project_id, integration_config_id, name, enabled) "
            "VALUES (:p, :c, 'yx-auto', true) RETURNING id"
        ), {"p": proj_id, "c": yx_cfg}).scalar_one()
        ap_dg = conn.execute(text(
            "INSERT INTO automation_project (project_id, integration_config_id, name, enabled) "
            "VALUES (:p, :c, 'dg-auto', true) RETURNING id"
        ), {"p": proj_id, "c": dagu_cfg}).scalar_one()
        conn.execute(text(
            "INSERT INTO automation_pipeline (automation_project_id, name, pipeline_id, is_default) "
            "VALUES (:ap1, 'yx-pipe', 'pipe-001', true), (:ap2, 'dg-dag', 'automation-pytest-allure', true)"
        ), {"ap1": ap_yx, "ap2": ap_dg})
        ex_done = conn.execute(text(
            "INSERT INTO automation_execution ("
            "project_id, automation_project_id, integration_config_id, provider_type, "
            "external_pipeline_id, pipeline_run_id, status"
            ") VALUES (:p, :ap, :c, 'YUNXIAO', 'pipe-001', 'yx-run-99', 'SUCCESS') RETURNING id"
        ), {"p": proj_id, "ap": ap_yx, "c": yx_cfg}).scalar_one()
        ex_inflight = conn.execute(text(
            "INSERT INTO automation_execution ("
            "project_id, automation_project_id, integration_config_id, provider_type, "
            "external_pipeline_id, pipeline_run_id, status"
            ") VALUES (:p, :ap, :c, 'DAGU', 'automation-pytest-allure', 'automation-88', 'RUNNING') RETURNING id"
        ), {"p": proj_id, "ap": ap_dg, "c": dagu_cfg}).scalar_one()
        rep_id = conn.execute(text(
            "INSERT INTO automation_report ("
            "execution_id, project_id, automation_project_id, storage_dir, total_cases, passed_cases, pass_rate"
            ") VALUES (:e, :p, :ap, '1/1/html', 10, 10, 100.00) RETURNING id"
        ), {"e": ex_done, "p": proj_id, "ap": ap_yx}).scalar_one()
        conn.execute(text(
            "INSERT INTO automation_artifact (execution_id, report_id, kind, relative_path) "
            "VALUES (:e, :r, 'ALLURE_HTML_ZIP', '1/1/report.zip')"
        ), {"e": ex_done, "r": rep_id})

    command.upgrade(config, "head")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == migration_head()
        inspector = inspect(conn)
        assert {"mcp_endpoint", "mcp_auth_type", "mcp_secret_encrypted", "executable_ready"} <= {
            c["name"] for c in inspector.get_columns("automation_integration_config")
        }
        # 旧连接全部停用并归档，保留原平台名
        cfgs = conn.execute(text(
            "SELECT provider_type, enabled, connection_status, executable_ready "
            "FROM automation_integration_config ORDER BY id"
        )).all()
        assert cfgs == [("YUNXIAO", False, "archived", False), ("DAGU", False, "archived", False)]
        # 旧项目标记待重新绑定且不自动指向新连接
        aps = conn.execute(text(
            "SELECT binding_status, legacy_provider_type, enabled FROM automation_project ORDER BY id"
        )).all()
        assert aps == [("REBIND_REQUIRED", "YUNXIAO", False), ("REBIND_REQUIRED", "DAGU", False)]
        # 历史运行保留原状态、原平台名、运行 ID；在途运行保留 RUNNING 并标记已停止同步
        ex_rows = conn.execute(text(
            "SELECT provider_type, legacy_provider_type, pipeline_run_id, status, sync_stopped, error_message "
            "FROM automation_execution ORDER BY id"
        )).all()
        assert ex_rows[0][:5] == ("YUNXIAO", "YUNXIAO", "yx-run-99", "SUCCESS", True)
        assert ex_rows[1][:5] == ("DAGU", "DAGU", "automation-88", "RUNNING", True)
        assert "已停止同步" in ex_rows[1][5]
        # 历史报告和附件关联完整保留
        assert conn.execute(text("SELECT count(*) FROM automation_report WHERE id = :r"), {"r": rep_id}).scalar_one() == 1
        assert conn.execute(text("SELECT count(*) FROM automation_artifact WHERE report_id = :r"), {"r": rep_id}).scalar_one() == 1


def test_multi_connection_and_cross_project_isolation(admin_client, user_client, monkeypatch):
    """同项目可配置两个 MCP 连接独立检测绑定；跨项目用户不能读取、调用或修改连接（404）。"""
    srv_a = FakeJenkinsMCP(
        expected_auth="Basic " + base64.b64encode(b"alice:token-secret-1").decode("ascii"),
        jobs=[{"fullName": "personal/job-a", "name": "job-a", "buildable": True}],
    )
    srv_b = FakeJenkinsMCP(
        expected_auth="Bearer bearer-secret-2",
        jobs=[{"fullName": "team/job-b", "name": "job-b", "buildable": True}],
    )
    _patch_mcp_transport(monkeypatch, {
        "https://jenkins-a.local/mcp-server/mcp": srv_a,
        "https://jenkins-b.local/mcp-server/mcp": srv_b,
    })

    proj_a = _create_project_and_target(admin_client, host="jenkins-a.local")
    assert admin_client.post(
        f"{API}/projects/{proj_a}/targets",
        json={"scheme": "https", "host": "jenkins-b.local", "port": 443, "enabled": True},
    ).status_code == 201

    c1 = admin_client.post(f"{API}/projects/{proj_a}/automation-integrations", json={
        "name": "个人 Jenkins",
        "mcp_endpoint": "https://jenkins-a.local/mcp-server/mcp",
        "mcp_auth_type": "basic",
        "mcp_username": "alice",
        "mcp_secret": "token-secret-1",
    })
    assert c1.status_code == 201, c1.text
    c1_data = c1.json()
    assert c1_data["secret_configured"] is True
    assert "token-secret-1" not in c1.text

    c2 = admin_client.post(f"{API}/projects/{proj_a}/automation-integrations", json={
        "name": "备用 MCP",
        "mcp_endpoint": "https://jenkins-b.local/mcp-server/mcp",
        "mcp_auth_type": "bearer",
        "mcp_secret": "bearer-secret-2",
    })
    assert c2.status_code == 201, c2.text
    c2_id = c2.json()["id"]

    # 独立测试连接，且测试连接绝不触发 triggerBuild
    t1 = admin_client.post(f"{API}/automation-integrations/{c1_data['id']}/test-connection")
    assert t1.status_code == 200 and t1.json()["ok"] is True and t1.json()["executable_ready"] is True
    assert not any(c["method"] == "tools/call" for c in srv_a.calls)

    t2 = admin_client.post(f"{API}/automation-integrations/{c2_id}/test-connection")
    assert t2.status_code == 200 and t2.json()["ok"] is True and t2.json()["executable_ready"] is True

    # 编辑留空凭据沿用原加密值
    upd = admin_client.patch(f"{API}/automation-integrations/{c1_data['id']}", json={"name": "个人 Jenkins 主服"})
    assert upd.status_code == 200 and upd.json()["secret_configured"] is True
    assert admin_client.get(f"{API}/automation-integrations/{c1_data['id']}/jobs").json()["items"][0]["full_name"] == "personal/job-a"
    assert admin_client.get(f"{API}/automation-integrations/{c2_id}/jobs").json()["items"][0]["full_name"] == "team/job-b"

    # 跨项目访问隔离：user_client 无 proj_a 权限，猜测连接 ID 全部返回 404
    other_proj = _create_project_and_target(user_client, host="jenkins-a.local")
    assert user_client.post(f"{API}/automation-integrations/{c1_data['id']}/test-connection").status_code == 404
    assert user_client.get(f"{API}/automation-integrations/{c1_data['id']}/jobs").status_code == 404
    assert user_client.patch(f"{API}/automation-integrations/{c1_data['id']}", json={"name": "hijack"}).status_code == 404
    assert user_client.delete(f"{API}/automation-integrations/{c1_data['id']}").status_code == 404
    # 也不能在自己的项目里通过猜测 connection ID 绑定 proj_a 的连接
    assert user_client.post(f"{API}/projects/{other_proj}/automation-projects", json={
        "integration_config_id": c1_data["id"],
        "name": "stolen",
        "pipeline_id": "personal/job-a",
    }).status_code == 404


def test_auth_error_missing_tools_and_outbound_policy(admin_client, monkeypatch):
    """认证失败、权限不足、缺少必需工具、出站未授权均给出准确原因，响应不含凭据。"""
    bad_auth = FakeJenkinsMCP(expected_auth="Basic correct-only")
    forbidden_srv = FakeJenkinsMCP(status_override=403)
    partial_tools_srv = FakeJenkinsMCP(tools=[{"name": "getJobs", "description": "仅只读列出 Job"}])
    _patch_mcp_transport(monkeypatch, {
        "https://jenkins-auth.local/mcp-server/mcp": bad_auth,
        "https://jenkins-403.local/mcp-server/mcp": forbidden_srv,
        "https://jenkins-partial.local/mcp-server/mcp": partial_tools_srv,
    })

    proj = _create_project_and_target(admin_client, host="jenkins-auth.local")
    for host in ("jenkins-403.local", "jenkins-partial.local"):
        assert admin_client.post(
            f"{API}/projects/{proj}/targets",
            json={"scheme": "https", "host": host, "port": 443, "enabled": True},
        ).status_code == 201

    # 未加入出站白名单的地址被拒绝
    unlisted = admin_client.post(f"{API}/projects/{proj}/automation-integrations", json={
        "name": "未授权内网",
        "mcp_endpoint": "http://192.168.10.20:8080/mcp-server/mcp",
        "mcp_auth_type": "none",
    }).json()["id"]
    r_unlisted = admin_client.post(f"{API}/automation-integrations/{unlisted}/test-connection")
    assert r_unlisted.status_code == 400 and "出站授权" in r_unlisted.json()["message"]

    # 认证失败（401），错误信息不含明文 token
    secret_val = "my-super-secret-jenkins-token-999"
    c_auth = admin_client.post(f"{API}/projects/{proj}/automation-integrations", json={
        "name": "错误凭据",
        "mcp_endpoint": "https://jenkins-auth.local/mcp-server/mcp",
        "mcp_auth_type": "basic",
        "mcp_username": "bob",
        "mcp_secret": secret_val,
    }).json()["id"]
    r_auth = admin_client.post(f"{API}/automation-integrations/{c_auth}/test-connection")
    assert r_auth.status_code == 400
    assert "认证失败" in r_auth.json()["message"]
    assert secret_val not in r_auth.text

    # 权限不足（403）
    c_403 = admin_client.post(f"{API}/projects/{proj}/automation-integrations", json={
        "name": "无权限",
        "mcp_endpoint": "https://jenkins-403.local/mcp-server/mcp",
        "mcp_auth_type": "none",
    }).json()["id"]
    r_403 = admin_client.post(f"{API}/automation-integrations/{c_403}/test-connection")
    assert r_403.status_code == 400 and "权限不足" in r_403.json()["message"]

    # 工具缺失：连接成功但 executable_ready=False，列明缺项
    c_partial = admin_client.post(f"{API}/projects/{proj}/automation-integrations", json={
        "name": "工具不全",
        "mcp_endpoint": "https://jenkins-partial.local/mcp-server/mcp",
        "mcp_auth_type": "none",
    }).json()["id"]
    r_partial = admin_client.post(f"{API}/automation-integrations/{c_partial}/test-connection")
    assert r_partial.status_code == 200
    data = r_partial.json()
    assert data["ok"] is True
    assert data["executable_ready"] is False
    assert len(data["missing_required_tools"]) == 3
    assert any("triggerBuild" in item for item in data["missing_required_tools"])


def test_concurrent_triggers_timeout_tool_error_and_rebind(admin_client, monkeypatch, tmp_path):
    """并发触发同 Job 精确关联队列与构建号；超时记待核对不重发；工具失败与终态可追溯；旧项目可重绑且历史报告可读。"""
    queue_seq = iter([
        {"queueId": 201, "url": "https://jenkins.local/queue/item/201/"},
        {"queueId": 202, "url": "https://jenkins.local/queue/item/202/"},
        httpx.ReadTimeout("timed out"),
        ({"message": "Job is disabled"}, True),
    ])

    srv = FakeJenkinsMCP(
        expected_auth="Basic " + base64.b64encode(b"ci:tok-concurrent").decode("ascii"),
        trigger_handler=lambda _args: next(queue_seq),
        queue_items={
            "201": {"id": 201, "executable": {"number": 51, "url": "https://jenkins.local/job/qa/api-regression/51/"}},
            "202": {"id": 202, "executable": {"number": 52, "url": "https://jenkins.local/job/qa/api-regression/52/"}},
        },
        builds={
            ("qa/api-regression", "51"): {"number": 51, "building": False, "result": "SUCCESS", "duration": 12000, "url": "https://jenkins.local/job/qa/api-regression/51/"},
            ("qa/api-regression", "52"): {"number": 52, "building": False, "result": "FAILURE", "duration": 8000, "url": "https://jenkins.local/job/qa/api-regression/52/"},
        },
        logs={
            ("qa/api-regression", "51"): "pytest passed; secret=should-be-redacted tok-concurrent",
        },
    )
    _patch_mcp_transport(monkeypatch, {"https://jenkins.local/mcp-server/mcp": srv})
    monkeypatch.setattr(storage.settings, "AUTOMATION_REPORT_DIR", str(tmp_path))

    proj = _create_project_and_target(admin_client, host="jenkins.local")
    cfg = admin_client.post(f"{API}/projects/{proj}/automation-integrations", json={
        "name": "主 Jenkins",
        "mcp_endpoint": "https://jenkins.local/mcp-server/mcp",
        "mcp_auth_type": "basic",
        "mcp_username": "ci",
        "mcp_secret": "tok-concurrent",
    }).json()["id"]
    assert admin_client.post(f"{API}/automation-integrations/{cfg}/test-connection").status_code == 200

    ap = admin_client.post(f"{API}/projects/{proj}/automation-projects", json={
        "integration_config_id": cfg,
        "name": "接口回归",
        "pipeline_id": "qa/api-regression",
        "default_branch": "develop",
        "default_environment": "staging",
    })
    assert ap.status_code == 201, ap.text
    ap_id = ap.json()["id"]

    # 1. 并发触发同一 Job 两次
    e1 = admin_client.post(f"{API}/automation-projects/{ap_id}/executions", json={"branch": "feat-1", "idempotency_key": "idem-concurrent-001"}).json()
    e2 = admin_client.post(f"{API}/automation-projects/{ap_id}/executions", json={"branch": "feat-2", "idempotency_key": "idem-concurrent-002"}).json()
    assert e1["external_queue_id"] == "201" and e2["external_queue_id"] == "202"

    # 分别同步，精确关联到各自构建号与终态（#51 SUCCESS，#52 FAILURE）
    s1 = admin_client.post(f"{API}/automation-executions/{e1['id']}/sync").json()
    s2 = admin_client.post(f"{API}/automation-executions/{e2['id']}/sync").json()
    assert s1["external_build_number"] == "51" and s1["status"] == "SUCCESS"
    assert s2["external_build_number"] == "52" and s2["status"] == "FAILED"

    # 日志读取脱敏（不含 API Token 和 secret=）
    log_resp = admin_client.get(f"{API}/automation-executions/{e1['id']}/console-log")
    assert log_resp.status_code == 200
    assert "tok-concurrent" not in log_resp.json()["content"]
    assert "should-be-redacted" not in log_resp.json()["content"]

    # 2. 触发超时：记录为 UNVERIFIED（待核对），不自动重发，轮询不再次投递
    trigger_calls_before = sum(1 for c in srv.calls if c["method"] == "tools/call" and c["params"].get("name") == "triggerBuild")
    e_timeout = admin_client.post(
        f"{API}/automation-projects/{ap_id}/executions",
        json={"branch": "timeout-branch", "idempotency_key": "idem-timeout-003"},
    )
    assert e_timeout.status_code == 201
    t_data = e_timeout.json()
    assert t_data["status"] == "UNVERIFIED"
    assert t_data["dispatch_state"] == "UNVERIFIED"
    assert t_data["sync_stopped"] is True
    # 幂等重放返回同一待核对记录，不再发 triggerBuild
    e_timeout_replay = admin_client.post(
        f"{API}/automation-projects/{ap_id}/executions",
        json={"branch": "timeout-branch", "idempotency_key": "idem-timeout-003"},
    )
    assert e_timeout_replay.status_code == 201 and e_timeout_replay.json()["id"] == t_data["id"]
    with SessionLocal() as db:
        AutomationCenterService().poll(db)
    trigger_calls_after = sum(1 for c in srv.calls if c["method"] == "tools/call" and c["params"].get("name") == "triggerBuild")
    assert trigger_calls_after == trigger_calls_before + 1

    # 3. 工具返回失败：API 返回 400 且历史记录保留 FAILED / TOOL_ERROR 可追溯
    r_tool_err = admin_client.post(
        f"{API}/automation-projects/{ap_id}/executions",
        json={"branch": "broken-job"},
    )
    assert r_tool_err.status_code == 400 and "Job is disabled" in r_tool_err.json()["message"]
    history = admin_client.get(f"{API}/projects/{proj}/automation-executions").json()["items"]
    tool_err_row = next(item for item in history if item["branch"] == "broken-job")
    assert tool_err_row["status"] == "FAILED" and tool_err_row["external_status"] == "TOOL_ERROR"

    # 4. 模拟历史归档项目（待重新绑定）+ 历史报告：不能直接执行，历史报告可读，重新绑定后可执行
    with SessionLocal() as db:
        old_cfg = AutomationIntegrationConfig(
            project_id=proj,
            name="已归档云效",
            provider_type="YUNXIAO",
            enabled=False,
            connection_status="archived",
            executable_ready=False,
            api_base_url="",
            callback_key=unique("cb"),
            access_token_encrypted=encrypt_secret("legacy-secret"),
            callback_secret_encrypted=encrypt_secret("legacy-cb"),
        )
        db.add(old_cfg)
        db.flush()
        old_ap = AutomationProject(
            project_id=proj,
            integration_config_id=old_cfg.id,
            binding_status="REBIND_REQUIRED",
            legacy_provider_type="YUNXIAO",
            name="历史云效项目",
            enabled=False,
        )
        db.add(old_ap)
        db.flush()
        db.add(AutomationPipeline(
            automation_project_id=old_ap.id,
            integration_config_id=old_cfg.id,
            name="old-pipe",
            pipeline_id="old-pipe-1",
            is_default=True,
        ))
        old_ex = AutomationExecution(
            project_id=proj,
            automation_project_id=old_ap.id,
            integration_config_id=old_cfg.id,
            provider_type="YUNXIAO",
            legacy_provider_type="YUNXIAO",
            external_pipeline_id="old-pipe-1",
            pipeline_run_id="yx-1001",
            status="SUCCESS",
            sync_stopped=True,
        )
        db.add(old_ex)
        db.flush()
        html_dir = storage.execution_dir(proj, old_ex.id) / "html"
        html_dir.mkdir(parents=True, exist_ok=True)
        (html_dir / "index.html").write_text("<html>historical allure</html>", encoding="utf-8")
        rep = AutomationReport(
            execution_id=old_ex.id,
            project_id=proj,
            automation_project_id=old_ap.id,
            storage_dir=f"{proj}/{old_ex.id}/html",
            status="READY",
            total_cases=5,
            passed_cases=5,
            pass_rate=Decimal("100.00"),
        )
        db.add(rep)
        db.flush()
        db.commit()
        old_ap_id, old_ex_id, rep_id = old_ap.id, old_ex.id, rep.id

    # 待重新绑定项目禁止触发，历史执行与历史报告可读
    assert admin_client.post(f"{API}/automation-projects/{old_ap_id}/executions", json={}).status_code == 400
    assert admin_client.get(f"{API}/automation-executions/{old_ex_id}").json()["provider_type"] == "YUNXIAO"
    assert admin_client.get(f"{API}/automation-reports/{rep_id}").json()["total_cases"] == 5
    grant = admin_client.post(f"{API}/automation-reports/{rep_id}/view-grant")
    assert grant.status_code == 200
    assert "historical allure" in admin_client.get(grant.json()["index_url"]).text

    # 显式重新绑定到新的 MCP 连接与远端 Job
    rebind = admin_client.patch(f"{API}/automation-projects/{old_ap_id}", json={
        "integration_config_id": cfg,
        "pipeline_id": "qa/smoke",
    })
    assert rebind.status_code == 200
    assert rebind.json()["binding_status"] == "BOUND"
    assert rebind.json()["enabled"] is True
    assert rebind.json()["pipeline_id"] == "qa/smoke"


def test_custom_tool_mapping_extensibility(admin_client, monkeypatch):
    """自定义工具映射可适配未来公司平台的非标准工具名与参数名。"""
    custom_srv = FakeJenkinsMCP(
        tools=[
            {"name": "companyListPipelines", "description": "公司平台列出流水线"},
            {"name": "companyRunPipeline", "description": "公司平台触发流水线"},
            {"name": "companyQueue", "description": "公司平台队列查询"},
            {"name": "companyBuild", "description": "公司平台构建查询"},
        ],
        jobs=[{"fullName": "corp/order-e2e", "name": "order-e2e", "buildable": True}],
        trigger_handler=lambda args: {"queueId": 9001} if args.get("pipeline") == "corp/order-e2e" else ({"err": "bad"}, True),
        queue_items={"9001": {"id": 9001, "executable": {"number": 7}}},
        builds={("corp/order-e2e", "7"): {"number": 7, "building": False, "result": "SUCCESS"}},
    )
    _patch_mcp_transport(monkeypatch, {"https://corp-mcp.local/mcp": custom_srv})
    proj = _create_project_and_target(admin_client, host="corp-mcp.local")

    cfg = admin_client.post(f"{API}/projects/{proj}/automation-integrations", json={
        "name": "公司平台预留连接",
        "mcp_server_profile": "custom",
        "mcp_endpoint": "https://corp-mcp.local/mcp",
        "mcp_auth_type": "none",
        "mcp_tool_mapping": {
            "list_jobs": {"tool": "companyListPipelines"},
            "trigger_build": {"tool": "companyRunPipeline", "params": {"job": "pipeline"}},
            "get_queue_item": {"tool": "companyQueue", "params": {"queue_id": "queue_id"}},
            "get_build": {"tool": "companyBuild", "params": {"job": "pipeline", "build_number": "runId"}},
        },
    }).json()["id"]

    tested = admin_client.post(f"{API}/automation-integrations/{cfg}/test-connection").json()
    assert tested["ok"] is True and tested["executable_ready"] is True
    ap_id = admin_client.post(f"{API}/projects/{proj}/automation-projects", json={
        "integration_config_id": cfg,
        "name": "公司订单回归",
        "pipeline_id": "corp/order-e2e",
    }).json()["id"]
    ex = admin_client.post(f"{API}/automation-projects/{ap_id}/executions", json={}).json()
    assert ex["external_queue_id"] == "9001"
    synced = admin_client.post(f"{API}/automation-executions/{ex['id']}/sync").json()
    assert synced["external_build_number"] == "7" and synced["status"] == "SUCCESS"
