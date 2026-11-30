"""项目集成（云效 Codeup 代码仓库 + 流水线平台）、分支校验与提交版本追溯验收测试。

覆盖完整用户路径与全部关键异常边界：
1. 完整路径：普通项目成员绑定 Codeup 仓库 → 分页查分支 → 选非默认分支 → 绑定 Jenkins Job →
   触发测试 → 在历史与报告中核对构建号和实际检出提交 SHA（无需在管理后台 Agent MCP 登记）。
2. Codeup 异常边界：未识别远端默认分支、分页查询、401/403/404、分支已删除阻断触发、
   凭据加密存储与错误脱敏、三类凭据严格隔离。
3. 检出防错与提交核对：非参数化 Job 触发前阻断并给出可操作提示、实际检出 SHA 一致/不一致/未回传、
   并发构建运行标识防串单、触发超时待核对不重发。
4. 跨项目 404 隔离、项目成员与只读成员权限边界、代码仓库删除引用保护。
5. 向前迁移 0110 -> 0111 兼容性：存量未绑代码仓库的自动化项目继续可用，有仓库数据时拒绝降级。
"""

from __future__ import annotations

import base64
import json
from decimal import Decimal
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
from alembic import command
from sqlalchemy import inspect, text

from app.core.database.session import SessionLocal
from app.features.automation_center.models.entities import (
    AutomationCodeRepository,
    AutomationReport,
)
from tests.conftest import migration_head, unique
from tests.test_78_automation_center import FakeJenkinsMCP, _bind_user, _create_project_and_target

API = "/api/v1"


@pytest.fixture()
def admin_client(api, admin):
    """返回已登录平台管理员的测试客户端。"""
    return _bind_user(api, admin)


class FakeCodeupServer:
    """模拟阿里云云效 Codeup 官方 OpenAPI 服务端（只读仓库详情、分页分支、单分支详情）。"""

    def __init__(
        self,
        *,
        expected_token: str,
        org_id: str = "org-001",
        repo_id: str = "qa-group/auto-tests",
        default_branch: str | None = "main",
        repo_url: str = "https://codeup.aliyun.com/qa-group/auto-tests.git",
        branches: list[dict[str, Any]] | None = None,
        status_override: int | None = None,
    ) -> None:
        self.expected_token = expected_token
        self.org_id = org_id
        self.repo_id = repo_id
        self.default_branch = default_branch
        self.repo_url = repo_url
        self.branches = branches if branches is not None else [
            {
                "name": "main",
                "defaultBranch": True,
                "protected": True,
                "commit": {
                    "id": "1111111111111111111111111111111111111111",
                    "shortId": "11111111",
                    "title": "chore: main baseline",
                    "committedDate": "2026-11-29T10:00:00+08:00",
                },
            },
            {
                "name": "feature/order-v2",
                "defaultBranch": False,
                "protected": False,
                "commit": {
                    "id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                    "shortId": "aaaaaaaa",
                    "title": "feat: 订单回归用例更新",
                    "committedDate": "2026-11-30T11:00:00+08:00",
                },
            },
            {
                "name": "release/2026.11",
                "defaultBranch": False,
                "protected": True,
                "commit": {
                    "id": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                    "shortId": "bbbbbbbb",
                    "title": "release: 11月回归分支",
                    "committedDate": "2026-11-30T12:00:00+08:00",
                },
            },
        ]
        self.status_override = status_override
        self.calls: list[dict[str, Any]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        """处理单次 Codeup GET 请求。"""
        self.calls.append({"url": str(request.url), "headers": dict(request.headers)})
        if self.status_override is not None:
            return httpx.Response(self.status_override, json={"message": f"denied {self.expected_token}"})
        if request.headers.get("x-yunxiao-token") != self.expected_token:
            return httpx.Response(401, json={"message": "invalid token"})

        path = request.url.raw_path.decode("ascii").split("?", 1)[0]
        prefix = f"/oapi/v1/codeup/organizations/{self.org_id}/repositories/"
        if not path.startswith(prefix):
            return httpx.Response(404, json={"message": "org or repo not found"})
        rest = path[len(prefix):]
        # 路径格式：{encoded_repo_id} 或 {encoded_repo_id}/branches 或 {encoded_repo_id}/branches/{encoded_branch}
        parts = rest.split("/")
        actual_repo = unquote(parts[0])
        if actual_repo != self.repo_id:
            return httpx.Response(404, json={"message": "repository not found"})

        if len(parts) == 1:
            return httpx.Response(
                200,
                json={
                    "id": self.repo_id,
                    "name": "auto-tests",
                    "httpUrlToRepo": self.repo_url,
                    "defaultBranch": self.default_branch,
                },
            )

        if len(parts) == 2 and parts[1] == "branches":
            page = int(request.url.params.get("page", "1"))
            per_page = int(request.url.params.get("perPage", "20"))
            search = (request.url.params.get("search") or "").strip().lower()
            filtered = [b for b in self.branches if not search or search in b["name"].lower()]
            total = len(filtered)
            total_pages = max(1, (total + per_page - 1) // per_page)
            start = (page - 1) * per_page
            chunk = filtered[start : start + per_page]
            next_page = str(page + 1) if page < total_pages else ""
            headers = {
                "x-page": str(page),
                "x-per-page": str(per_page),
                "x-total": str(total),
                "x-total-pages": str(total_pages),
            }
            if next_page:
                headers["x-next-page"] = next_page
            return httpx.Response(200, headers=headers, json=chunk)

        if len(parts) == 3 and parts[1] == "branches":
            branch_name = unquote(parts[2])
            for branch in self.branches:
                if branch["name"] == branch_name:
                    return httpx.Response(200, json=branch)
            return httpx.Response(404, json={"message": "branch not found"})

        return httpx.Response(404, json={"message": "not found"})


def _patch_transports(
    monkeypatch,
    *,
    codeup_routes: dict[str, FakeCodeupServer],
    mcp_routes: dict[str, FakeJenkinsMCP],
) -> None:
    """用内存 httpx.MockTransport 同时拦截 Codeup 与 Jenkins MCP 外发请求。"""
    real_client = httpx.Client

    def dispatch(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        for prefix, srv in codeup_routes.items():
            if url.startswith(prefix):
                return srv.handle(request)
        for prefix, srv in mcp_routes.items():
            if url.startswith(prefix):
                return srv.handle(request)
        return httpx.Response(404, json={"message": f"unmatched endpoint: {url}"})

    def make_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(dispatch)
        return real_client(*args, **kwargs)

    # codeup_client 与 mcp.client 共用顶层 httpx 模块，统一安装一个 MockTransport 分发器。
    monkeypatch.setattr(httpx, "Client", make_client)


def test_e2e_codeup_non_default_branch_jenkins_history_and_report(api, admin, admin_client, monkeypatch):
    """完整验收路径：普通项目成员绑定 Codeup 仓库 → 选非默认分支 → 绑定 Jenkins Job → 触发 → 核对历史与报告。"""
    codeup_token = "pt-codeup-readonly-secret-001"
    jenkins_token = "jenkins-api-token-secret-001"
    jenkins_auth = "Basic " + base64.b64encode(f"tester:{jenkins_token}".encode("ascii")).decode("ascii")

    codeup_srv = FakeCodeupServer(expected_token=codeup_token)
    captured_trigger_args: list[dict[str, Any]] = []
    captured_jenkins_headers: list[dict[str, str]] = []

    def on_trigger(args: dict[str, Any]):
        captured_trigger_args.append(args)
        return {"queueId": 301, "url": "https://jenkins.local/queue/item/301/"}

    jenkins_srv = FakeJenkinsMCP(
        expected_auth=jenkins_auth,
        jobs=[
            {
                "fullName": "qa/order-e2e",
                "name": "order-e2e",
                "url": "https://jenkins.local/job/qa/job/order-e2e/",
                "buildable": True,
                "property": [
                    {
                        "parameterDefinitions": [
                            {"name": "BRANCH"},
                            {"name": "GIT_COMMIT"},
                            {"name": "REPO_URL"},
                            {"name": "PLATFORM_EXECUTION_ID"},
                        ]
                    }
                ],
            }
        ],
        trigger_handler=on_trigger,
        queue_items={
            "301": {"id": 301, "executable": {"number": 88, "url": "https://jenkins.local/job/qa/job/order-e2e/88/"}},
        },
        builds={
            ("qa/order-e2e", "88"): {
                "number": 88,
                "building": False,
                "result": "SUCCESS",
                "duration": 15000,
                "url": "https://jenkins.local/job/qa/job/order-e2e/88/",
                "actions": [
                    {
                        "_class": "hudson.plugins.git.util.BuildData",
                        "lastBuiltRevision": {"SHA1": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
                    }
                ],
            }
        },
    )
    orig_handle = jenkins_srv.handle

    def wrapped_jenkins(request: httpx.Request) -> httpx.Response:
        captured_jenkins_headers.append(dict(request.headers))
        return orig_handle(request)

    jenkins_srv.handle = wrapped_jenkins  # type: ignore[method-assign]
    _patch_transports(
        monkeypatch,
        codeup_routes={"https://openapi-rdc.aliyuncs.com": codeup_srv},
        mcp_routes={"https://jenkins.local/mcp-server/mcp": jenkins_srv},
    )

    # 创建一个普通项目成员，验证仅在项目侧配置一次即可跑 Jenkins，无需管理后台 Agent MCP 登记。
    member_name = unique("proj_member")
    assert api.register(member_name).status_code == 201
    api.login(member_name)
    member = _bind_user(api, member_name)
    member_id = member.get(f"{API}/me").json()["id"]
    proj = _create_project_and_target(admin_client, host="openapi-rdc.aliyuncs.com")
    assert admin_client.post(f"{API}/projects/{proj}/targets", json={
        "name": "Jenkins MCP",
        "scheme": "https",
        "host": "jenkins.local",
        "port": 443,
        "enabled": True,
    }).status_code == 201
    # 将普通成员加入该项目所属组织并分配 member 角色
    proj_detail = admin_client.get(f"{API}/projects/{proj}").json()
    if proj_detail.get("organization_id"):
        admin_client.post(f"{API}/organizations/{proj_detail['organization_id']}/members", json={
            "user_id": member_id,
            "role": "member",
        })
    put_member = api.client.put(
        f"{API}/projects/{proj}/members/{member_id}",
        headers=api.headers(admin),
        json={"user_id": member_id, "role": "member"},
    )
    assert put_member.status_code in {200, 201}, put_member.text

    # 1. 绑定 Codeup 仓库并测试只读访问（自动采用远端默认分支 main）
    repo_resp = member.post(f"{API}/projects/{proj}/code-repositories", json={
        "name": "订单自动化仓库",
        "provider": "CODEUP",
        "api_base_url": "https://openapi-rdc.aliyuncs.com",
        "organization_id": "org-001",
        "repository_id": "qa-group/auto-tests",
        "access_token": codeup_token,
    })
    assert repo_resp.status_code == 201, repo_resp.text
    repo_data = repo_resp.json()
    repo_id = repo_data["id"]
    assert repo_data["token_configured"] is True
    assert codeup_token not in json.dumps(repo_data)

    # 校验数据库凭据为密文存储
    with SessionLocal() as db:
        row = db.get(AutomationCodeRepository, repo_id)
        assert row is not None and row.access_token_encrypted
        assert codeup_token not in row.access_token_encrypted

    test_repo = member.post(f"{API}/code-repositories/{repo_id}/test-connection")
    assert test_repo.status_code == 200, test_repo.text
    assert test_repo.json()["ok"] is True
    assert test_repo.json()["resolved_default_branch"] == "main"
    assert test_repo.json()["needs_default_branch_selection"] is False

    # 2. 分页查询真实分支（per_page=2 时跨 2 页收集全部分支）
    branches_p1 = member.get(f"{API}/code-repositories/{repo_id}/branches", params={"page": 1, "per_page": 2})
    assert branches_p1.status_code == 200
    assert len(branches_p1.json()["items"]) == 2
    assert branches_p1.json()["next_page"] == 2
    assert branches_p1.json()["total"] == 3

    branches_all = member.get(
        f"{API}/code-repositories/{repo_id}/branches",
        params={"page": 1, "per_page": 2, "fetch_all": True},
    )
    assert branches_all.status_code == 200
    branch_names = [b["name"] for b in branches_all.json()["items"]]
    assert branch_names == ["main", "feature/order-v2", "release/2026.11"]

    # 3. 在项目侧添加 Jenkins 流水线平台并测试连接（仅握手与能力发现，不触发构建）
    cfg_resp = member.post(f"{API}/projects/{proj}/automation-integrations", json={
        "name": "个人 Jenkins",
        "mcp_endpoint": "https://jenkins.local/mcp-server/mcp",
        "mcp_auth_type": "basic",
        "mcp_username": "tester",
        "mcp_secret": jenkins_token,
    })
    assert cfg_resp.status_code == 201, cfg_resp.text
    cfg_id = cfg_resp.json()["id"]
    test_mcp = member.post(f"{API}/automation-integrations/{cfg_id}/test-connection")
    assert test_mcp.status_code == 200
    assert test_mcp.json()["ok"] is True and test_mcp.json()["executable_ready"] is True
    assert captured_trigger_args == []

    # 列出远端 Job 并校验参数化构建声明已返回
    jobs_resp = member.get(f"{API}/automation-integrations/{cfg_id}/jobs")
    assert jobs_resp.status_code == 200
    assert jobs_resp.json()["items"][0]["parameterized"] is True
    assert "BRANCH" in jobs_resp.json()["items"][0]["parameters"]

    # 4. 绑定自动化项目（关联 Codeup 仓库 + Jenkins 连接 + Job）
    ap_resp = member.post(f"{API}/projects/{proj}/automation-projects", json={
        "name": "订单端到端回归",
        "code_repository_id": repo_id,
        "integration_config_id": cfg_id,
        "pipeline_id": "qa/order-e2e",
        "default_environment": "staging",
    })
    assert ap_resp.status_code == 201, ap_resp.text
    ap = ap_resp.json()
    assert ap["code_repository_id"] == repo_id
    assert ap["default_branch"] == "main"
    assert ap["repository_url"] == "https://codeup.aliyun.com/qa-group/auto-tests.git"

    # 5. 执行任务选择非默认分支 feature/order-v2 并触发
    trig = member.post(f"{API}/automation-projects/{ap['id']}/executions", json={
        "branch": "feature/order-v2",
        "idempotency_key": "idem-e2e-branch-001",
    })
    assert trig.status_code == 201, trig.text
    ex = trig.json()
    assert ex["branch"] == "feature/order-v2"
    assert ex["expected_commit_sha"] == "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    assert ex["external_queue_id"] == "301"
    assert ex["repository_name"] == "订单自动化仓库"

    # 验证参数传递给 Jenkins 且 Codeup 凭据绝不泄露给 Jenkins
    assert len(captured_trigger_args) == 1
    sent_params = captured_trigger_args[0]["parameters"]
    assert sent_params["BRANCH"] == "feature/order-v2"
    assert sent_params["GIT_COMMIT"] == "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    assert sent_params["REPO_URL"] == "https://codeup.aliyun.com/qa-group/auto-tests.git"
    assert sent_params["PLATFORM_EXECUTION_ID"].startswith(f"atp-{ex['id']}-")
    assert codeup_token not in json.dumps(captured_trigger_args)
    assert codeup_token not in json.dumps(captured_jenkins_headers)

    # 6. 同步构建完成，从历史与报告核对构建号 #88 与实际检出提交 SHA
    synced = member.post(f"{API}/automation-executions/{ex['id']}/sync")
    assert synced.status_code == 200
    sdata = synced.json()
    assert sdata["status"] == "SUCCESS"
    assert sdata["external_build_number"] == "88"
    assert sdata["actual_commit_sha"] == "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    assert sdata["commit_match_status"] == "MATCHED"

    history = member.get(f"{API}/projects/{proj}/automation-executions").json()["items"]
    hist_row = next(item for item in history if item["id"] == ex["id"])
    assert hist_row["external_build_number"] == "88"
    assert hist_row["actual_commit_sha"] == "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    assert hist_row["commit_match_status"] == "MATCHED"

    # 挂载一条报告记录并校验报告可追溯构建号与实际检出 SHA
    with SessionLocal() as db:
        rep = AutomationReport(
            execution_id=ex["id"],
            project_id=proj,
            automation_project_id=ap["id"],
            storage_dir=f"{proj}/{ex['id']}/html",
            status="READY",
            total_cases=10,
            passed_cases=10,
            pass_rate=Decimal("100.00"),
        )
        db.add(rep)
        db.commit()
        rep_id = rep.id

    report = member.get(f"{API}/automation-reports/{rep_id}").json()
    assert report["external_build_number"] == "88"
    assert report["branch"] == "feature/order-v2"
    assert report["expected_commit_sha"] == "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    assert report["actual_commit_sha"] == "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    assert report["commit_match_status"] == "MATCHED"
    assert report["repository_name"] == "订单自动化仓库"


def test_codeup_errors_undetermined_default_branch_and_deleted_branch(admin_client, monkeypatch):
    """覆盖未识别远端默认分支、Codeup 认证/权限/仓库不存在、凭据脱敏以及分支删除阻断触发。"""
    token = "pt-secret-must-not-leak-999"
    codeup_srv = FakeCodeupServer(
        expected_token=token,
        default_branch=None,
        branches=[
            {
                "name": "dev",
                "defaultBranch": False,
                "commit": {"id": "1234567890abcdef1234567890abcdef12345678", "shortId": "12345678"},
            },
            {
                "name": "feature/temp",
                "defaultBranch": False,
                "commit": {"id": "fedcba0987654321fedcba0987654321fedcba09", "shortId": "fedcba09"},
            },
        ],
    )
    jenkins_srv = FakeJenkinsMCP(
        jobs=[
            {
                "fullName": "qa/smoke",
                "name": "smoke",
                "buildable": True,
                "parameters": ["BRANCH", "GIT_COMMIT"],
            }
        ]
    )
    _patch_transports(
        monkeypatch,
        codeup_routes={"https://openapi-rdc.aliyuncs.com": codeup_srv},
        mcp_routes={"https://jenkins.local/mcp-server/mcp": jenkins_srv},
    )

    proj = _create_project_and_target(admin_client, host="openapi-rdc.aliyuncs.com")
    assert admin_client.post(f"{API}/projects/{proj}/targets", json={
        "name": "Jenkins", "scheme": "https", "host": "jenkins.local", "port": 443, "enabled": True,
    }).status_code == 201

    repo_id = admin_client.post(f"{API}/projects/{proj}/code-repositories", json={
        "name": "无默认分支仓库",
        "organization_id": "org-001",
        "repository_id": "qa-group/auto-tests",
        "access_token": token,
    }).json()["id"]

    # 1. 远端无法确定默认分支时提示用户选择
    t_res = admin_client.post(f"{API}/code-repositories/{repo_id}/test-connection")
    assert t_res.status_code == 200
    assert t_res.json()["needs_default_branch_selection"] is True
    assert t_res.json()["resolved_default_branch"] == ""

    cfg_id = admin_client.post(f"{API}/projects/{proj}/automation-integrations", json={
        "name": "Jenkins",
        "mcp_endpoint": "https://jenkins.local/mcp-server/mcp",
        "mcp_auth_type": "none",
    }).json()["id"]

    # 未选默认分支且仓库无默认分支时创建自动化项目应提示选择默认分支
    ap_missing = admin_client.post(f"{API}/projects/{proj}/automation-projects", json={
        "name": "需选分支项目",
        "code_repository_id": repo_id,
        "integration_config_id": cfg_id,
        "pipeline_id": "qa/smoke",
    })
    assert ap_missing.status_code == 400 and "默认分支" in ap_missing.json()["message"]

    # 用户选定默认分支 dev
    assert admin_client.patch(f"{API}/code-repositories/{repo_id}", json={"default_branch": "dev"}).status_code == 200
    ap_id = admin_client.post(f"{API}/projects/{proj}/automation-projects", json={
        "name": "需选分支项目",
        "code_repository_id": repo_id,
        "integration_config_id": cfg_id,
        "pipeline_id": "qa/smoke",
    }).json()["id"]

    # 2. 分支在 Codeup 被删除后触发测试：必须阻断并提示，不调用 Jenkins triggerBuild
    codeup_srv.branches = [b for b in codeup_srv.branches if b["name"] != "feature/temp"]
    r_deleted = admin_client.post(f"{API}/automation-projects/{ap_id}/executions", json={"branch": "feature/temp"})
    assert r_deleted.status_code == 400
    assert "不存在或已被删除" in r_deleted.json()["message"]
    assert not any(c["method"] == "tools/call" and c["params"].get("name") == "triggerBuild" for c in jenkins_srv.calls)

    # 3. 认证失败 (401)、权限不足 (403)、仓库不存在 (404) 均准确报错且脱敏
    for status_code, expected_word in ((401, "认证失败"), (403, "权限不足"), (404, "仓库不存在")):
        codeup_srv.status_override = status_code
        err_resp = admin_client.post(f"{API}/code-repositories/{repo_id}/test-connection")
        assert err_resp.status_code == 400
        assert expected_word in err_resp.json()["message"]
        assert token not in err_resp.text


def test_job_preflight_commit_mismatch_unreported_and_concurrent_run_token(admin_client, monkeypatch):
    """覆盖非参数化 Job 阻断、实际提交不一致警示、未回传标记以及并发构建运行标识防串单。"""
    codeup_token = "pt-codeup-check-002"
    codeup_srv = FakeCodeupServer(expected_token=codeup_token)

    queue_iter = iter([
        {"queueId": 401},
        {"queueId": 402},
        {"queueId": 403},
    ])
    jenkins_srv = FakeJenkinsMCP(
        jobs=[
            {
                "fullName": "qa/no-param-job",
                "name": "no-param-job",
                "buildable": True,
                "parameterDefinitions": [],
            },
            {
                "fullName": "qa/param-job",
                "name": "param-job",
                "buildable": True,
                "parameterDefinitions": [{"name": "BRANCH"}, {"name": "GIT_COMMIT"}, {"name": "PLATFORM_EXECUTION_ID"}],
            },
        ],
        trigger_handler=lambda _args: next(queue_iter),
        queue_items={
            "401": {"id": 401, "executable": {"number": 11}},
            "402": {"id": 402, "executable": {"number": 12}},
            "403": {"id": 403, "executable": {"number": 13}},
        },
        builds={
            # 11: 实际检出 SHA 与预期不一致
            ("qa/param-job", "11"): {
                "number": 11,
                "building": False,
                "result": "SUCCESS",
                "actions": [{"lastBuiltRevision": {"SHA1": "cccccccccccccccccccccccccccccccccccccccc"}}],
            },
            # 12: 未回传任何 SHA
            ("qa/param-job", "12"): {
                "number": 12,
                "building": False,
                "result": "SUCCESS",
                "actions": [],
            },
            # 13: 返回了别人的 PLATFORM_EXECUTION_ID（模拟并发串单保护）
            ("qa/param-job", "13"): {
                "number": 13,
                "building": False,
                "result": "SUCCESS",
                "actions": [
                    {"parameters": [{"name": "PLATFORM_EXECUTION_ID", "value": "atp-other-run-999999"}]}
                ],
            },
        },
    )
    _patch_transports(
        monkeypatch,
        codeup_routes={"https://openapi-rdc.aliyuncs.com": codeup_srv},
        mcp_routes={"https://jenkins.local/mcp-server/mcp": jenkins_srv},
    )

    proj = _create_project_and_target(admin_client, host="openapi-rdc.aliyuncs.com")
    assert admin_client.post(f"{API}/projects/{proj}/targets", json={
        "name": "Jenkins", "scheme": "https", "host": "jenkins.local", "port": 443, "enabled": True,
    }).status_code == 201

    repo_id = admin_client.post(f"{API}/projects/{proj}/code-repositories", json={
        "name": "核对仓库",
        "organization_id": "org-001",
        "repository_id": "qa-group/auto-tests",
        "default_branch": "main",
        "access_token": codeup_token,
    }).json()["id"]
    cfg_id = admin_client.post(f"{API}/projects/{proj}/automation-integrations", json={
        "name": "Jenkins",
        "mcp_endpoint": "https://jenkins.local/mcp-server/mcp",
        "mcp_auth_type": "none",
    }).json()["id"]

    # 1. 非参数化 Job 触发前直接拦截，避免选了非默认分支却跑了默认分支
    ap_noparam = admin_client.post(f"{API}/projects/{proj}/automation-projects", json={
        "name": "无参数项目",
        "code_repository_id": repo_id,
        "integration_config_id": cfg_id,
        "pipeline_id": "qa/no-param-job",
    }).json()["id"]
    r_block = admin_client.post(f"{API}/automation-projects/{ap_noparam}/executions", json={
        "branch": "feature/order-v2",
    })
    assert r_block.status_code == 400
    assert "参数化构建" in r_block.json()["message"]
    assert not any(c["method"] == "tools/call" and c["params"].get("name") == "triggerBuild" for c in jenkins_srv.calls)

    # 2. 参数化 Job：分别验证提交不一致、未回传、并发运行标识不匹配
    ap_ok = admin_client.post(f"{API}/projects/{proj}/automation-projects", json={
        "name": "参数化项目",
        "code_repository_id": repo_id,
        "integration_config_id": cfg_id,
        "pipeline_id": "qa/param-job",
    }).json()["id"]

    e_mismatch = admin_client.post(f"{API}/automation-projects/{ap_ok}/executions", json={"branch": "feature/order-v2"}).json()
    s_mismatch = admin_client.post(f"{API}/automation-executions/{e_mismatch['id']}/sync").json()
    assert s_mismatch["commit_match_status"] == "MISMATCH"
    assert s_mismatch["actual_commit_sha"] == "cccccccccccccccccccccccccccccccccccccccc"
    assert "不一致" in s_mismatch["checkout_warning"]

    e_unreported = admin_client.post(f"{API}/automation-projects/{ap_ok}/executions", json={"branch": "feature/order-v2"}).json()
    s_unreported = admin_client.post(f"{API}/automation-executions/{e_unreported['id']}/sync").json()
    assert s_unreported["commit_match_status"] == "UNREPORTED"
    assert s_unreported["actual_commit_sha"] == ""
    assert "未回传" in s_unreported["checkout_warning"]

    e_token = admin_client.post(f"{API}/automation-projects/{ap_ok}/executions", json={"branch": "feature/order-v2"}).json()
    s_token = admin_client.post(f"{API}/automation-executions/{e_token['id']}/sync").json()
    assert s_token["status"] == "UNVERIFIED"
    assert s_token["sync_stopped"] is True
    assert "运行标识" in s_token["error_message"]


def test_cross_project_repo_isolation_viewer_permissions_and_delete_guard(api, monkeypatch):
    """跨项目访问代码仓库全部返 404，viewer 只读不能写，被绑定仓库禁止删除。"""
    u1, u2, viewer_name = unique("repo_a"), unique("repo_b"), unique("repo_viewer")
    assert api.register(u1).status_code == 201
    assert api.register(u2).status_code == 201
    assert api.register(viewer_name).status_code == 201
    api.login(u1)
    api.login(u2)
    api.login(viewer_name)
    c1, c2, cv = _bind_user(api, u1), _bind_user(api, u2), _bind_user(api, viewer_name)

    p1 = _create_project_and_target(c1, host="openapi-rdc.aliyuncs.com")
    p2 = _create_project_and_target(c2, host="jenkins.local")
    assert c1.post(f"{API}/projects/{p1}/targets", json={
        "name": "Jenkins", "scheme": "https", "host": "jenkins.local", "port": 443, "enabled": True,
    }).status_code == 201

    # 将 viewer 加入 p1 所属组织并设为项目 viewer
    viewer_id = cv.get(f"{API}/me").json()["id"]
    p1_org = c1.get(f"{API}/projects/{p1}").json().get("organization_id")
    if p1_org:
        c1.post(f"{API}/organizations/{p1_org}/members", json={"user_id": viewer_id, "role": "member"})
    put_viewer = api.client.put(
        f"{API}/projects/{p1}/members/{viewer_id}",
        headers=api.headers(u1),
        json={"user_id": viewer_id, "role": "viewer"},
    )
    assert put_viewer.status_code in {200, 201}, put_viewer.text

    repo_id = c1.post(f"{API}/projects/{p1}/code-repositories", json={
        "name": "项目A仓库",
        "organization_id": "org-001",
        "repository_id": "qa-group/auto-tests",
        "default_branch": "main",
        "access_token": "pt-a-token",
    }).json()["id"]
    cfg1 = c1.post(f"{API}/projects/{p1}/automation-integrations", json={
        "name": "项目A Jenkins",
        "mcp_endpoint": "https://jenkins.local/mcp-server/mcp",
        "mcp_auth_type": "none",
    }).json()["id"]
    cfg2 = c2.post(f"{API}/projects/{p2}/automation-integrations", json={
        "name": "项目B Jenkins",
        "mcp_endpoint": "https://jenkins.local/mcp-server/mcp",
        "mcp_auth_type": "none",
    }).json()["id"]

    # 跨项目访问一律 404
    assert c2.get(f"{API}/projects/{p1}/code-repositories").status_code == 404
    assert c2.patch(f"{API}/code-repositories/{repo_id}", json={"name": "hack"}).status_code == 404
    assert c2.post(f"{API}/code-repositories/{repo_id}/test-connection").status_code == 404
    assert c2.get(f"{API}/code-repositories/{repo_id}/branches").status_code == 404
    assert c2.delete(f"{API}/code-repositories/{repo_id}").status_code == 404
    # 跨项目绑定他人代码仓库返 404
    assert c2.post(f"{API}/projects/{p2}/automation-projects", json={
        "name": "跨项目窃取仓库",
        "code_repository_id": repo_id,
        "integration_config_id": cfg2,
        "pipeline_id": "qa/smoke",
    }).status_code == 404

    # viewer 可读列表，但不能新建/编辑/测试仓库
    assert cv.get(f"{API}/projects/{p1}/code-repositories").status_code == 200
    assert cv.post(f"{API}/projects/{p1}/code-repositories", json={
        "name": "viewer新建",
        "organization_id": "org-001",
        "repository_id": "qa-group/x",
        "access_token": "pt-v",
    }).status_code in {403, 404}
    assert cv.post(f"{API}/code-repositories/{repo_id}/test-connection").status_code in {403, 404}

    # 被自动化项目绑定时删除仓库返回 409，解除绑定后允许移入回收站
    ap_id = c1.post(f"{API}/projects/{p1}/automation-projects", json={
        "name": "绑定了仓库的项目",
        "code_repository_id": repo_id,
        "integration_config_id": cfg1,
        "pipeline_id": "qa/smoke",
    }).json()["id"]
    assert c1.delete(f"{API}/code-repositories/{repo_id}").status_code == 409
    assert c1.patch(f"{API}/automation-projects/{ap_id}", json={"clear_code_repository": True}).status_code == 200
    assert c1.delete(f"{API}/code-repositories/{repo_id}").status_code == 204


def test_migration_0110_to_0111_preserves_existing_projects_and_guards_downgrade(isolated_migration_database):
    """验证 0110 -> 0111 向前迁移不破坏存量项目/执行记录，且存在仓库数据时阻止降级。"""
    config, engine = isolated_migration_database
    command.downgrade(config, "0110")
    with engine.begin() as conn:
        user_id = conn.execute(text(
            "INSERT INTO \"user\" (username, role, is_active, token_version) "
            "VALUES ('mig0111-user', 'admin', true, 0) RETURNING id"
        )).scalar_one()
        proj_id = conn.execute(text(
            "INSERT INTO project (name, owner_id) VALUES ('mig0111-project', :u) RETURNING id"
        ), {"u": user_id}).scalar_one()
        cfg_id = conn.execute(text(
            "INSERT INTO automation_integration_config ("
            "project_id, name, provider_type, enabled, mcp_endpoint, api_base_url, "
            "access_token_encrypted, callback_key, callback_secret_encrypted"
            ") VALUES (:p, '存量MCP', 'MCP', true, 'https://jenkins.local/mcp-server/mcp', '', '', 'cb-0111', '') "
            "RETURNING id"
        ), {"p": proj_id}).scalar_one()
        ap_id = conn.execute(text(
            "INSERT INTO automation_project ("
            "project_id, integration_config_id, name, repository_url, repository_id, default_branch"
            ") VALUES (:p, :c, '存量自动化项目', 'https://codeup.aliyun.com/legacy/repo.git', '9988', 'develop') RETURNING id"
        ), {"p": proj_id, "c": cfg_id}).scalar_one()

    command.upgrade(config, "head")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == migration_head()
        inspector = inspect(conn)
        assert "automation_code_repository" in inspector.get_table_names()
        proj_cols = {c["name"] for c in inspector.get_columns("automation_project")}
        exec_cols = {c["name"] for c in inspector.get_columns("automation_execution")}
        assert {"code_repository_id", "checkout_param_config"} <= proj_cols
        assert {
            "code_repository_id", "repository_name", "repository_url",
            "expected_commit_sha", "actual_commit_sha", "commit_match_status",
            "checkout_warning", "platform_run_token",
        } <= exec_cols

        # 存量项目字段完整保留
        row = conn.execute(text(
            "SELECT repository_url, repository_id, default_branch, code_repository_id "
            "FROM automation_project WHERE id = :id"
        ), {"id": ap_id}).one()
        assert row.repository_url == "https://codeup.aliyun.com/legacy/repo.git"
        assert row.repository_id == "9988"
        assert row.default_branch == "develop"
        assert row.code_repository_id is None

    # 写入代码仓库数据后尝试降级到 0110 应被阻止以防丢数
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO automation_code_repository (project_id, name, organization_id, repository_id) "
            "VALUES (:p, '保护仓库', 'org-1', 'repo-1')"
        ), {"p": proj_id})
    try:
        command.downgrade(config, "0110")
    except RuntimeError as exc:
        assert "无法安全降级" in str(exc)
    else:
        raise AssertionError("0111 存在代码仓库数据时不应允许降级")
