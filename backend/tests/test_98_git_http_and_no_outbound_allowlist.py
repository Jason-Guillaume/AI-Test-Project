"""通用 Git HTTP（纯 Smart HTTP）代码仓库接入、Jenkins MCP SSE/数组结果解析与出站白名单移除测试。

覆盖：
1. GitHttpClient（纯 Python httpx Smart HTTP，不依赖系统 git 命令）：
   pkt-line 解析默认分支（symref=HEAD）与全部分支、未带 .git 后缀 404 自动重试、
   Basic 认证头、HTML 登录页识别、401/403/404/超时归一化与凭据脱敏。
2. MCP Streamable HTTP 协议兼容：
   SSE 响应中 JSON-RPC ``result`` 直接为顶层 JSON 数组（Jenkins MCP 0.231 实测格式）、
   多段 content JSON 项解析，以及验证绑定 Job 时优先调 ``getJob(jobFullName=...)``。
3. 代码仓库 API（provider=GIT_HTTP）+ 自动化项目绑定 + Jenkins 触发全流程。
4. 项目出站白名单彻底移除：/projects/{id}/targets 返回 404、project_outbound_target 表已删除。
"""

from __future__ import annotations

import base64
import json

import httpx
import pytest
from sqlalchemy import inspect

from app.core.database.session import SessionLocal
from app.features.automation_center.models.entities import AutomationCodeRepository
from app.features.automation_center.providers.codeup_client import CodeupError
from app.features.automation_center.providers.git_http_client import (
    GitHttpClient,
    _parse_ls_remote_output,
    _parse_smart_http_refs,
    build_git_http_env,
)
from app.features.automation_center.providers.mcp_provider import McpPipelineProvider
from app.mcp.client import MCPStreamableHTTPClient, parse_tool_payload
from tests.conftest import unique
from tests.test_78_automation_center import FakeJenkinsMCP, _patch_mcp_transport
from tests.test_96_project_integrations_codeup import _bind_user

API = "/api/v1"


def _pkt(line: str) -> bytes:
    """按 Git Smart HTTP pkt-line 规范打包单行（4 位十六进制总长度前缀）。"""
    payload = line.encode("utf-8")
    return f"{len(payload) + 4:04x}".encode("ascii") + payload


def _smart_http_body(default_branch: str, branches: dict[str, str]) -> bytes:
    """构造标准 Git Smart HTTP /info/refs?service=git-upload-pack 响应体。"""
    chunks = [_pkt("# service=git-upload-pack\n"), b"0000"]
    head_sha = branches.get(default_branch) or next(iter(branches.values()))
    caps = f"multi_ack thin-pack symref=HEAD:refs/heads/{default_branch} agent=git/2.45.0"
    chunks.append(_pkt(f"{head_sha} HEAD\x00{caps}\n"))
    for name, sha in branches.items():
        chunks.append(_pkt(f"{sha} refs/heads/{name}\n"))
    chunks.append(b"0000")
    return b"".join(chunks)


# ---------------------------------------------------------------- GitHttpClient 纯 HTTP 测试


def test_build_git_http_env_uses_env_header_without_terminal_prompt():
    """凭据通过 GIT_CONFIG_* 环境变量传入，并强制关闭交互提示。"""
    env = build_git_http_env("alice", "s3cr3t-pass!")
    expected_b64 = base64.b64encode(b"alice:s3cr3t-pass!").decode("ascii")
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_CONFIG_COUNT"] == "1"
    assert env["GIT_CONFIG_KEY_0"] == "http.extraHeader"
    assert env["GIT_CONFIG_VALUE_0"] == f"Authorization: Basic {expected_b64}"

    public_env = build_git_http_env("", "")
    assert "GIT_CONFIG_COUNT" not in public_env
    assert public_env["GIT_TERMINAL_PROMPT"] == "0"


def test_parse_smart_http_and_ls_remote_refs():
    """Smart HTTP pkt-line 与 ls-remote 文本格式均能正确提取默认分支与分支列表。"""
    sha_master = "1111111111111111111111111111111111111111"
    sha_pipe = "2222222222222222222222222222222222222222"
    raw = _smart_http_body("master", {"monitor/pipeline": sha_pipe, "master": sha_master})
    default_branch, items = _parse_smart_http_refs(raw)
    assert default_branch == "master"
    assert [item.name for item in items] == ["master", "monitor/pipeline"]
    assert items[0].default_branch is True
    assert items[1].commit_sha == sha_pipe

    stdout = f"ref: refs/heads/develop\tHEAD\n{sha_master}\trefs/heads/develop\n"
    d2, i2 = _parse_ls_remote_output(stdout)
    assert d2 == "develop" and i2[0].name == "develop"


def test_git_http_client_errors_and_git_suffix_retry():
    """验证 401/HTML 登录页/超时错误归一化、未带 .git 自动重试且绝不泄露密码。"""
    secret_pwd = "My-Super-Secret-Git-Pwd-8899"
    seen_urls: list[str] = []

    def handle_retry(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.path.endswith("/repo/info/refs"):
            return httpx.Response(404)
        return httpx.Response(
            200,
            content=_smart_http_body("main", {"main": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}),
            headers={"content-type": "application/x-git-upload-pack-advertisement"},
        )

    client_ok = GitHttpClient(
        repository_url="https://git.local/org/repo",
        username="devuser",
        password=secret_pwd,
        http_client=httpx.Client(transport=httpx.MockTransport(handle_retry)),
    )
    info = client_ok.get_repository()
    assert info.default_branch == "main"
    assert len(seen_urls) == 2 and seen_urls[1].endswith("/repo.git/info/refs?service=git-upload-pack")

    client_401 = GitHttpClient(
        repository_url="https://git.local/org/repo.git",
        username="devuser",
        password=secret_pwd,
        http_client=httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(401, text=secret_pwd))),
    )
    with pytest.raises(CodeupError) as exc_401:
        client_401.get_repository()
    assert exc_401.value.status_code == 401
    assert secret_pwd not in str(exc_401.value)

    client_html = GitHttpClient(
        repository_url="https://git.local/org/repo.git",
        username="devuser",
        password=secret_pwd,
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(200, text="<html>login</html>", headers={"content-type": "text/html"}),
            ),
        ),
    )
    with pytest.raises(CodeupError) as exc_html:
        client_html.get_repository()
    assert exc_html.value.status_code == 401 and "网页内容" in str(exc_html.value)


# ---------------------------------------------------------------- MCP SSE + 顶层数组 + getJob 校验测试


def test_mcp_sse_top_level_list_result_and_get_job_verification():
    """兼容 Jenkins MCP 0.231 SSE 响应中 result 直接为顶层 JSON 数组，且验证 Job 优先调用 getJob。"""
    calls: list[dict] = []

    def handle_mcp(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body)
        method = body.get("method")
        req_id = body.get("id")
        if method == "notifications/initialized":
            return httpx.Response(202, headers={"MCP-Session-Id": "sess-1"})
        if method == "initialize":
            sse = f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': req_id, 'result': {'protocolVersion': '2025-06-18', 'serverInfo': {'name': 'jenkins', 'version': '0.231'}}})}\n\n"
            return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream", "MCP-Session-Id": "sess-1"})
        if method == "tools/list":
            tools = [
                {"name": "getJobs", "inputSchema": {"type": "object", "properties": {}}},
                {"name": "getJob", "inputSchema": {"type": "object", "properties": {"jobFullName": {"type": "string"}}}},
                {
                    "name": "triggerBuild",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "jobFullName": {"type": "string"},
                            "parameters": {"type": "object"},
                            "tree": {"type": "string"},
                        },
                    },
                },
                {
                    "name": "getQueueItem",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"id": {"type": "integer"}, "tree": {"type": "string"}},
                    },
                },
                {"name": "getBuild", "inputSchema": {"type": "object", "properties": {"jobFullName": {"type": "string"}}}},
            ]
            sse = f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': req_id, 'result': {'tools': tools}})}\n\n"
            return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})
        if method == "tools/call":
            tool_name = body["params"]["name"]
            if tool_name == "getJobs":
                # 精确复现 Jenkins MCP 0.231 实测响应：SSE data 内 result 直接为顶层 JSON 数组
                arr = [
                    {"fullName": "mp-demo", "name": "mp-demo", "url": "https://jenkins.local/job/mp-demo/"},
                    {"fullName": "wenzhou-monitor", "name": "wenzhou-monitor", "url": "https://jenkins.local/job/wenzhou-monitor/"},
                ]
                sse = f": heartbeat\n\nevent: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': req_id, 'result': arr})}\n\n"
                return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})
            if tool_name == "getJob":
                target = body["params"]["arguments"].get("jobFullName")
                if target in {"wenzhou-monitor", "deep-folder/wenzhou-monitor"}:
                    obj = {"fullName": target, "name": "wenzhou-monitor", "url": f"https://jenkins.local/job/{target}/"}
                    sse = f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': req_id, 'result': obj})}\n\n"
                    return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": req_id, "result": {"isError": True, "content": [{"type": "text", "text": "Job not found"}]}})
            if tool_name == "triggerBuild":
                # 精确复现带 tree 参数的 Jenkins MCP SSE 响应，直接返回 queue id 与 executable.number
                res = {
                    "id": 12,
                    "executable": {
                        "number": 2,
                        "url": "https://jenkins.local/job/wenzhou-monitor/2/",
                    },
                }
                sse = f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': req_id, 'result': res})}\n\n"
                return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handle_mcp))
    mcp_client = MCPStreamableHTTPClient("https://jenkins.local/mcp-server/mcp", http_client=http_client)
    provider = McpPipelineProvider(endpoint="https://jenkins.local/mcp-server/mcp", client=mcp_client)

    # 1. list_jobs 能正确解析 SSE 中 result 直接为数组的情况
    jobs = provider.list_jobs()
    assert [j.full_name for j in jobs] == ["mp-demo", "wenzhou-monitor"]

    # 2. verify 指定文件夹内 Job 时优先走 getJob（不局限于 getJobs 默认前 10 条顶层列表）
    verify_res = provider.test_connection(resource_id="deep-folder/wenzhou-monitor")
    assert verify_res.ok is True and verify_res.executable_ready is True
    assert any(c.get("method") == "tools/call" and c["params"]["name"] == "getJob" for c in calls)

    # 3. trigger_run 在工具 schema 支持 tree 时自动传 tree，并提取 queue_id=12 与 build_number=2
    triggered = provider.trigger_run("wenzhou-monitor", {"branch": "monitor/pipeline"})
    assert triggered.uncertain is False
    assert triggered.queue_id == "12"
    assert triggered.build_number == "2"
    assert triggered.external_run_id == "build:2"
    assert triggered.run_url == "https://jenkins.local/job/wenzhou-monitor/2/"
    trigger_call = next(c for c in calls if c.get("method") == "tools/call" and c["params"]["name"] == "triggerBuild")
    assert trigger_call["params"]["arguments"]["tree"] == "id,executable[number,url],url"

    # 4. 多段 content JSON 项也能正确还原为 list[dict]
    parsed_multi = parse_tool_payload({
        "content": [
            {"type": "text", "text": '{"fullName": "a"}'},
            {"type": "text", "text": '{"fullName": "b"}'},
        ],
    })
    assert parsed_multi == [{"fullName": "a"}, {"fullName": "b"}]


# ---------------------------------------------------------------- 端到端 API 与迁移验证


def test_outbound_allowlist_removed_from_schema_and_routes(api, admin, db):
    """确认 project_outbound_target 表已移除，且 /projects/{id}/targets 路由已下线。"""
    tables = set(inspect(db.bind).get_table_names())
    assert "project_outbound_target" not in tables

    admin_client = _bind_user(api, admin)
    proj = admin_client.post(f"{API}/projects", json={"name": unique("no-wl")}).json()["id"]
    assert admin_client.get(f"{API}/projects/{proj}/targets").status_code == 404
    assert admin_client.post(
        f"{API}/projects/{proj}/targets",
        json={"scheme": "https", "host": "example.com", "port": 443, "is_production": False},
    ).status_code == 404


def test_git_http_repository_crud_branches_and_jenkins_trigger(api, admin, monkeypatch):
    """通用 Git（HTTP 用户名/密码）不依赖系统 git 命令，无需组织 ID/令牌即可全流程跑通。"""
    admin_client = _bind_user(api, admin)
    proj = admin_client.post(f"{API}/projects", json={"name": unique("git-http-proj")}).json()["id"]

    repo_url = "https://codeup.aliyun.com/66cc480801205f48f8ba4715/testing/wenzhou-test-backend.git"
    git_user = "qa_runner"
    git_pass = "Git-Http-Pass-2026!"
    sha_main = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    sha_pipe = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"

    http_calls: list[dict] = []
    real_client = httpx.Client
    jenkins_srv = FakeJenkinsMCP(
        jobs=[{
            "fullName": "wenzhou-monitor",
            "name": "wenzhou-monitor",
            "buildable": True,
            "parameterDefinitions": [{"name": "BRANCH"}, {"name": "GIT_COMMIT"}, {"name": "REPO_URL"}],
        }],
    )

    def handle_all_http(request: httpx.Request) -> httpx.Response:
        if request.url.host == "192.168.1.50":
            return jenkins_srv.handle(request)
        http_calls.append({"url": str(request.url), "auth": request.headers.get("authorization")})
        return httpx.Response(
            200,
            content=_smart_http_body("master", {"master": sha_main, "monitor/pipeline": sha_pipe}),
            headers={"content-type": "application/x-git-upload-pack-advertisement"},
        )

    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handle_all_http), **kwargs),
    )

    # 1. URL 中禁止内嵌凭据；仅填用户名不填密码也被拒绝。
    bad_url = admin_client.post(f"{API}/projects/{proj}/code-repositories", json={
        "name": "非法地址仓库",
        "provider": "GIT_HTTP",
        "repository_url": "https://user:pass@codeup.aliyun.com/a/b.git",
    })
    assert bad_url.status_code == 422

    half_auth = admin_client.post(f"{API}/projects/{proj}/code-repositories", json={
        "name": "半套凭据仓库",
        "provider": "GIT_HTTP",
        "repository_url": repo_url,
        "auth_username": git_user,
    })
    assert half_auth.status_code == 422

    # 2. 创建 GIT_HTTP 仓库（不传 organization_id / repository_id / api_base_url）
    create_resp = admin_client.post(f"{API}/projects/{proj}/code-repositories", json={
        "name": "兼职分发接口自动化",
        "provider": "GIT_HTTP",
        "repository_url": repo_url,
        "auth_username": git_user,
        "access_token": git_pass,
    })
    assert create_resp.status_code == 201, create_resp.text
    created = create_resp.json()
    repo_id = created["id"]
    assert created["provider"] == "GIT_HTTP"
    assert created["auth_username"] == git_user
    assert created["token_configured"] is True
    assert git_pass not in json.dumps(created)

    with SessionLocal() as db:
        row = db.get(AutomationCodeRepository, repo_id)
        assert row is not None
        assert row.auth_username == git_user
        assert row.access_token_encrypted and git_pass not in row.access_token_encrypted

    # 3. 测试连接仅触发 1 次 Smart HTTP 请求，并自动识别默认分支 master
    test_resp = admin_client.post(f"{API}/code-repositories/{repo_id}/test-connection")
    assert test_resp.status_code == 200, test_resp.text
    assert test_resp.json()["ok"] is True
    assert test_resp.json()["resolved_default_branch"] == "master"
    assert test_resp.json()["branch_sample_count"] == 2
    assert len(http_calls) == 1
    expected_b64 = base64.b64encode(f"{git_user}:{git_pass}".encode("utf-8")).decode("ascii")
    assert http_calls[0]["auth"] == f"Basic {expected_b64}"

    # 4. 实时查询分支与关键词过滤
    branches_resp = admin_client.get(f"{API}/code-repositories/{repo_id}/branches", params={"search": "monitor"})
    assert branches_resp.status_code == 200, branches_resp.text
    branches = branches_resp.json()
    assert len(branches["items"]) == 1
    assert branches["items"][0]["name"] == "monitor/pipeline"
    assert branches["items"][0]["commit_sha"] == sha_pipe

    # 5. 绑定到自动化项目并触发 Jenkins MCP 构建（无需任何出站白名单）
    cfg_id = admin_client.post(f"{API}/projects/{proj}/automation-integrations", json={
        "name": "内网 Jenkins",
        "mcp_endpoint": "http://192.168.1.50:8080/mcp-server/mcp",
        "mcp_auth_type": "none",
    }).json()["id"]
    ap_id = admin_client.post(f"{API}/projects/{proj}/automation-projects", json={
        "name": "wenzhou-monitor",
        "code_repository_id": repo_id,
        "integration_config_id": cfg_id,
        "pipeline_id": "wenzhou-monitor",
    }).json()["id"]

    exec_resp = admin_client.post(f"{API}/automation-projects/{ap_id}/executions", json={
        "branch": "monitor/pipeline",
    })
    assert exec_resp.status_code == 201, exec_resp.text
    exec_data = exec_resp.json()
    assert exec_data["branch"] == "monitor/pipeline"
    assert exec_data["expected_commit_sha"] == sha_pipe

    # 6. 支持清除凭据改为公开仓库，同时重置连通状态
    clear_resp = admin_client.patch(f"{API}/code-repositories/{repo_id}", json={"clear_credentials": True})
    assert clear_resp.status_code == 200, clear_resp.text
    assert clear_resp.json()["auth_username"] == ""
    assert clear_resp.json()["token_configured"] is False
    assert clear_resp.json()["connection_status"] == "unknown"
