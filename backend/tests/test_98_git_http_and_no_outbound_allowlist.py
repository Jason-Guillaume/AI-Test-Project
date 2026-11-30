"""通用 Git HTTP 用户名/密码代码仓库接入与全项目出站白名单移除验证测试。

覆盖：
1. GitHttpClient：环境变量 Basic 鉴权（不入 argv）、ls-remote 解析默认分支与分支列表、
   分页/搜索、单分支查询、凭据脱敏与 401/403/404/超时归一化。
2. 代码仓库 API（provider=GIT_HTTP）：无需组织 ID / 仓库标识 / 个人访问令牌即可绑定、
   测试连接、拉取分支、清除凭据切公开仓库，以及参数校验。
3. 自动化项目绑定 GIT_HTTP 仓库并触发 Jenkins MCP 构建，验证分支解析与提交追溯打通。
4. 项目出站白名单彻底移除：/projects/{id}/targets 返回 404、project_outbound_target 表已删除、
   任意地址不再受出站白名单拦截。
"""

from __future__ import annotations

import base64
import json
import subprocess
from types import SimpleNamespace

import pytest
from sqlalchemy import inspect

from app.core.database.session import SessionLocal
from app.features.automation_center.models.entities import AutomationCodeRepository
from app.features.automation_center.providers.codeup_client import CodeupError
from app.features.automation_center.providers.git_http_client import (
    GitHttpClient,
    _parse_ls_remote_output,
    build_git_http_env,
)
from tests.conftest import unique
from tests.test_78_automation_center import FakeJenkinsMCP, _patch_mcp_transport
from tests.test_96_project_integrations_codeup import _bind_user

API = "/api/v1"


# ---------------------------------------------------------------- GitHttpClient 单元测试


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


def test_parse_ls_remote_output_extracts_default_branch_and_sorts():
    """解析 --symref 输出：识别远端默认分支并将其排在首位。"""
    stdout = "\n".join([
        "ref: refs/heads/develop\tHEAD",
        "1111111111111111111111111111111111111111\tHEAD",
        "2222222222222222222222222222222222222222\trefs/heads/release/1.0",
        "1111111111111111111111111111111111111111\trefs/heads/develop",
        "3333333333333333333333333333333333333333\trefs/heads/feature/login",
    ])
    default_branch, items = _parse_ls_remote_output(stdout)
    assert default_branch == "develop"
    assert [item.name for item in items] == ["develop", "feature/login", "release/1.0"]
    assert items[0].default_branch is True
    assert items[0].commit_sha == "1111111111111111111111111111111111111111"
    assert items[1].default_branch is False


def test_git_http_client_scrubs_password_and_classifies_errors(monkeypatch):
    """认证失败与超时均返回中文脱敏错误，不泄露明文密码或 Base64 凭据。"""
    secret_pwd = "My-Super-Secret-Git-Pwd-8899"
    encoded = base64.b64encode(f"devuser:{secret_pwd}".encode("utf-8")).decode("ascii")

    def fake_auth_fail(cmd, **kwargs):
        # 确认命令行参数绝对不包含明文密码或 Authorization 头。
        assert all(secret_pwd not in part and encoded not in part for part in cmd)
        return SimpleNamespace(
            returncode=128,
            stdout="",
            stderr=f"fatal: Authentication failed for 'https://git.local/repo.git' Authorization: Basic {encoded} ({secret_pwd})",
        )

    monkeypatch.setattr(subprocess, "run", fake_auth_fail)
    client = GitHttpClient(
        repository_url="https://git.local/repo.git",
        username="devuser",
        password=secret_pwd,
    )
    with pytest.raises(CodeupError) as exc_info:
        client.get_repository()
    assert exc_info.value.status_code == 401
    assert "认证失败" in str(exc_info.value)
    assert secret_pwd not in str(exc_info.value)
    assert encoded not in str(exc_info.value)

    def fake_timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=15)

    monkeypatch.setattr(subprocess, "run", fake_timeout)
    with pytest.raises(CodeupError) as timeout_exc:
        client.get_branch("main")
    assert timeout_exc.value.is_timeout is True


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
    """通用 Git（HTTP 用户名/密码）无需组织 ID / 仓库标识 / 个人令牌即可全流程跑通。"""
    admin_client = _bind_user(api, admin)
    proj = admin_client.post(f"{API}/projects", json={"name": unique("git-http-proj")}).json()["id"]

    repo_url = "https://codeup.aliyun.com/66cc480801205f48f8ba4715/testing/wenzhou-test-backend.git"
    git_user = "qa_runner"
    git_pass = "Git-Http-Pass-2026!"
    sha_main = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    sha_feat = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"

    git_calls: list[dict] = []

    def fake_git_run(cmd, *, env=None, **kwargs):
        git_calls.append({"cmd": list(cmd), "env": dict(env or {})})
        refs = cmd[cmd.index("--") + 2:]
        if refs == ["refs/heads/feature/api-v2"]:
            return SimpleNamespace(returncode=0, stdout=f"{sha_feat}\trefs/heads/feature/api-v2\n", stderr="")
        if refs == ["refs/heads/non-existent"]:
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(
            returncode=0,
            stdout="\n".join([
                "ref: refs/heads/master\tHEAD",
                f"{sha_main}\tHEAD",
                f"{sha_main}\trefs/heads/master",
                f"{sha_feat}\trefs/heads/feature/api-v2",
            ]) + "\n",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_git_run)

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

    # 3. 测试连接仅触发 1 次 ls-remote（单会话内缓存），并自动识别默认分支 master
    test_resp = admin_client.post(f"{API}/code-repositories/{repo_id}/test-connection")
    assert test_resp.status_code == 200, test_resp.text
    assert test_resp.json()["ok"] is True
    assert test_resp.json()["resolved_default_branch"] == "master"
    assert test_resp.json()["branch_sample_count"] == 2
    assert len(git_calls) == 1
    expected_b64 = base64.b64encode(f"{git_user}:{git_pass}".encode("utf-8")).decode("ascii")
    assert git_calls[0]["env"]["GIT_CONFIG_VALUE_0"] == f"Authorization: Basic {expected_b64}"

    # 4. 实时查询分支与关键词过滤
    branches_resp = admin_client.get(f"{API}/code-repositories/{repo_id}/branches", params={"search": "feature"})
    assert branches_resp.status_code == 200, branches_resp.text
    branches = branches_resp.json()
    assert len(branches["items"]) == 1
    assert branches["items"][0]["name"] == "feature/api-v2"
    assert branches["items"][0]["commit_sha"] == sha_feat

    # 5. 绑定到自动化项目并触发 Jenkins MCP 构建（无需任何出站白名单）
    jenkins_srv = FakeJenkinsMCP(
        jobs=[{
            "fullName": "qa/parttime-api",
            "name": "parttime-api",
            "buildable": True,
            "parameterDefinitions": [{"name": "BRANCH"}, {"name": "GIT_COMMIT"}, {"name": "REPO_URL"}],
        }],
    )
    _patch_mcp_transport(monkeypatch, {"http://192.168.1.50:8080/mcp-server/mcp": jenkins_srv})

    cfg_id = admin_client.post(f"{API}/projects/{proj}/automation-integrations", json={
        "name": "内网 Jenkins",
        "mcp_endpoint": "http://192.168.1.50:8080/mcp-server/mcp",
        "mcp_auth_type": "none",
    }).json()["id"]
    ap_id = admin_client.post(f"{API}/projects/{proj}/automation-projects", json={
        "name": "兼职分发自动化",
        "code_repository_id": repo_id,
        "integration_config_id": cfg_id,
        "pipeline_id": "qa/parttime-api",
    }).json()["id"]

    exec_resp = admin_client.post(f"{API}/automation-projects/{ap_id}/executions", json={
        "branch": "feature/api-v2",
    })
    assert exec_resp.status_code == 201, exec_resp.text
    exec_data = exec_resp.json()
    assert exec_data["branch"] == "feature/api-v2"
    assert exec_data["expected_commit_sha"] == sha_feat

    # 6. 支持清除凭据改为公开仓库，同时重置连通状态
    clear_resp = admin_client.patch(f"{API}/code-repositories/{repo_id}", json={"clear_credentials": True})
    assert clear_resp.status_code == 200, clear_resp.text
    assert clear_resp.json()["auth_username"] == ""
    assert clear_resp.json()["token_configured"] is False
    assert clear_resp.json()["connection_status"] == "unknown"
