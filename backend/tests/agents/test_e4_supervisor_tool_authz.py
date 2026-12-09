"""E4 Supervisor 工具四层白名单交集鉴权、调用期重校验、窄作用域覆盖率与不误建任务单测。"""
from __future__ import annotations

import json
import time
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy import func, select

from app.core.database import SessionLocal
from app.core.deps import AuthContext
from app.modules.agents import role_runtime
from app.modules.agents.conversation_paging import resolve_supervisor_readonly_toolsets
from app.modules.agents.models import AgentConfig, AgentSession
from app.modules.agents.supervisor_service import run_supervisor_turn
from app.modules.agents.supervisor_tools import (
    build_supervisor_readonly_toolset,
    resolve_effective_supervisor_tools,
)
from app.modules.agents.team_service import TeamGovernanceService, snapshot_team_config
from app.modules.agents.workspace_models import AgentTeam, SuperAgentTask
from app.modules.api_testing.models import ApiDefinition
from app.modules.projects.models import ProjectMember
from app.modules.system.models import OrganizationMember
from app.modules.test_management.models import (
    TestCase as TestCaseModel,
)
from app.modules.test_management.models import (
    TestPoint as TestPointModel,
)
from app.modules.test_management.models import (
    TestRequirement as TestRequirementModel,
)
from tests.conftest import create_admin_and_login, register_and_login


def _setup_env(client: TestClient, suffix: str) -> dict[str, Any]:
    admin_id, admin_tok = create_admin_and_login(client, f"sup_adm_{suffix}", f"sup_adm_{suffix}@example.com")
    viewer_id, _ = register_and_login(client, f"sup_vw_{suffix}", f"sup_vw_{suffix}@example.com")
    tester_id, _ = register_and_login(client, f"sup_ts_{suffix}", f"sup_ts_{suffix}@example.com")
    h = {"Authorization": f"Bearer {admin_tok}"}
    org_id = client.post("/api/v1/organizations", headers=h, json={"name": f"组织-{suffix}", "slug": f"sup-{suffix}"}).json()["id"]
    p1 = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "主项目", "key": f"S1{suffix[:4].upper()}"}).json()["id"]
    p2 = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "他项目", "key": f"S2{suffix[:4].upper()}"}).json()["id"]
    with SessionLocal() as db:
        db.add_all([
            OrganizationMember(organization_id=org_id, user_id=viewer_id, role="member"),
            OrganizationMember(organization_id=org_id, user_id=tester_id, role="member"),
            ProjectMember(project_id=p1, user_id=viewer_id, role="viewer"),
            ProjectMember(project_id=p1, user_id=tester_id, role="tester"),
        ])
        db.commit()
    return {
        "org_id": org_id, "p1": p1, "p2": p2,
        "admin": AuthContext(user_id=admin_id, username=f"sup_adm_{suffix}", is_admin=True),
        "viewer": AuthContext(user_id=viewer_id, username=f"sup_vw_{suffix}", is_admin=False),
        "tester": AuthContext(user_id=tester_id, username=f"sup_ts_{suffix}", is_admin=False),
    }


def test_supervisor_four_layer_allowlist_intersection_and_empty_stays_empty(client: TestClient) -> None:
    """验证 Agent ∩ Team ∩ 用户角色 ∩ 本地只读策略四层交集；空交集零暴露；写工具与危险工具绝不暴露。"""
    env = _setup_env(client, "inter")
    with SessionLocal() as db:
        team = TeamGovernanceService.ensure_default_team(db, env["admin"], env["p1"])
        sup_agent = db.get(AgentConfig, team.supervisor_agent_id)
        assert sup_agent is not None

        # 1. Agent allowlist 为空 -> 零工具暴露
        sup_agent.allowed_tools = []
        db.commit()
        snap_empty = snapshot_team_config(db, env["p1"], team)
        ts_empty = build_supervisor_readonly_toolset(
            db, env["p1"], env["admin"], agent_cfg=sup_agent, team_snapshot=snap_empty, missing_config_policy="deny_all"
        )
        assert ts_empty.tools == {}
        assert resolve_supervisor_readonly_toolsets(db, env["admin"], env["p1"]) == []

        # 2. Agent allowlist 仅含写操作/危险工具 -> 与本地只读策略取交集后仍为空
        sup_agent.allowed_tools = ["create_test_case_draft", "execute_local_pipeline", "debug_api", "run_shell", "raw_sql"]
        db.commit()
        ts_write_only = build_supervisor_readonly_toolset(
            db, env["p1"], env["admin"], agent_cfg=sup_agent, team_snapshot=snapshot_team_config(db, env["p1"], team),
            missing_config_policy="deny_all",
        )
        assert ts_write_only.tools == {}

        # 3. 四层交集：Agent 允许 [query_project, query_apis, get_project_coverage, create_test_case_draft]
        #    Team 限制 allowed_tools=[query_apis, get_project_coverage, query_defects] + denied_tools=[query_defects]
        #    + tool_min_roles={"get_project_coverage": "tester"}
        sup_agent.allowed_tools = ["query_project", "query_apis", "get_project_coverage", "create_test_case_draft"]
        team.approval_rules_json = {
            "allowed_tools": ["query_apis", "get_project_coverage", "query_defects"],
            "denied_tools": ["query_defects"],
            "tool_min_roles": {"get_project_coverage": "tester"},
        }
        db.commit()
        snap = snapshot_team_config(db, env["p1"], team)

        # viewer 被 tool_min_roles 过滤掉 get_project_coverage，仅剩 query_apis
        tools_viewer, _ = resolve_effective_supervisor_tools(
            db, env["viewer"], env["p1"], agent_cfg=sup_agent, team_snapshot=snap, missing_config_policy="deny_all"
        )
        assert tools_viewer == ["query_apis"]

        # tester 满足门槛，获得 {query_apis, get_project_coverage}
        tools_tester, _ = resolve_effective_supervisor_tools(
            db, env["tester"], env["p1"], agent_cfg=sup_agent, team_snapshot=snap, missing_config_policy="deny_all"
        )
        assert set(tools_tester) == {"query_apis", "get_project_coverage"}

        # Team 设空 allowed_tools -> 交集强制为空
        team.approval_rules_json = {"allowed_tools": []}
        db.commit()
        tools_team_empty, _ = resolve_effective_supervisor_tools(
            db, env["tester"], env["p1"], agent_cfg=sup_agent, team_snapshot=snap, missing_config_policy="deny_all"
        )
        assert tools_team_empty == []

        # missing_config_policy="deny_all" 时缺失配置不放行任何工具
        ts_deny = build_supervisor_readonly_toolset(db, env["p1"], env["admin"], missing_config_policy="deny_all")
        assert ts_deny.tools == {}


def test_supervisor_invocation_time_recheck_member_removal_policy_tighten_and_bounds(
    client: TestClient,
) -> None:
    """验证调用阶段实时复核：成员被移除、allowlist 动态收紧、跨项目用例隔离、脱敏与调用/时间上限。"""
    env = _setup_env(client, "rechk")
    with SessionLocal() as db:
        team = TeamGovernanceService.ensure_default_team(db, env["admin"], env["p1"])
        sup_agent = db.get(AgentConfig, team.supervisor_agent_id)
        assert sup_agent is not None
        sup_agent.allowed_tools = ["query_project", "query_test_cases", "get_test_case_detail"]
        c1 = TestCaseModel(
            project_id=env["p1"], title="含密钥的测试", preconditions="Authorization: Bearer sk-live-secret-888",
            expected_result="ok", case_type="api", priority="P0",
        )
        c2 = TestCaseModel(project_id=env["p2"], title="他项目机密用例", case_type="api", priority="P0")
        db.add_all([c1, c2])
        db.commit()
        snap = snapshot_team_config(db, env["p1"], team)

        events: list[tuple[str, dict[str, Any]]] = []
        toolset = build_supervisor_readonly_toolset(
            db, env["p1"], env["viewer"], on_event=lambda e, p: events.append((e, p)),
            agent_cfg=sup_agent, team_snapshot=snap, max_tool_calls=5, missing_config_policy="deny_all",
        )
        assert set(toolset.tools.keys()) == {"query_project", "query_test_cases", "get_test_case_detail"}

        # 1. 合法读取本项用例，脱敏敏感 token；跨项目 case_id 被严格拒绝
        detail = json.loads(toolset.tools["get_test_case_detail"].function(SimpleNamespace(tool_call_id="c1"), case_id=c1.id))
        assert detail["id"] == c1.id and "sk-live-secret-888" not in json.dumps(detail, ensure_ascii=False)
        cross = json.loads(toolset.tools["get_test_case_detail"].function(SimpleNamespace(tool_call_id="c2"), case_id=c2.id))
        assert "error" in cross

        # 2. 运行期管理员收紧 AgentConfig.allowed_tools（移除 get_test_case_detail）-> 再次调用立即拦截
        sup_agent.allowed_tools = ["query_project"]
        db.commit()
        revoked_tool = json.loads(toolset.tools["get_test_case_detail"].function(SimpleNamespace(tool_call_id="c3"), case_id=c1.id))
        assert revoked_tool["error_code"] == "TOOL_NOT_ALLOWED"

        # 3. 运行期将 viewer 移出项目 -> 连原本允许的 query_project 也立即拦截
        db.query(ProjectMember).filter_by(project_id=env["p1"], user_id=env["viewer"].user_id).delete()
        db.commit()
        removed = json.loads(toolset.tools["query_project"].function(SimpleNamespace(tool_call_id="c4")))
        assert removed["error_code"] in {"PROJECT_NOT_FOUND", "FORBIDDEN", "TOOL_NOT_ALLOWED"}
        assert any(e == "tool.failed" and p["call_id"] == "c4" for e, p in events)

        # 4. 调用次数上限与时间上限校验
        sup_agent.allowed_tools = ["query_project"]
        db.commit()
        capped = build_supervisor_readonly_toolset(
            db, env["p1"], env["admin"], agent_cfg=sup_agent, team_snapshot=snapshot_team_config(db, env["p1"], team),
            max_tool_calls=1, missing_config_policy="deny_all",
        )
        assert "project" in json.loads(capped.tools["query_project"].function(SimpleNamespace(tool_call_id="lim1")))
        second = json.loads(capped.tools["query_project"].function(SimpleNamespace(tool_call_id="lim2")))
        assert second["error_code"] == "READONLY_TOOL_LIMIT"

        timed = build_supervisor_readonly_toolset(
            db, env["p1"], env["admin"], agent_cfg=sup_agent, team_snapshot=snapshot_team_config(db, env["p1"], team),
            max_duration_seconds=1.0, missing_config_policy="deny_all",
        )
        # 构造过期 deadline 验证超时熔断
        orig_mono = time.monotonic
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("app.modules.agents.supervisor_tools.time.monotonic", lambda: orig_mono() + 5.0)
            to_res = json.loads(timed.tools["query_project"].function(SimpleNamespace(tool_call_id="to1")))
            assert to_res["error_code"] == "READONLY_TOOL_TIMEOUT"


def _seed_coverage_turn(db: Any, env: dict[str, Any], allowed_tools: list[str]) -> tuple[AgentConfig, AgentTeam, SuperAgentTask]:
    api1 = ApiDefinition(project_id=env["p1"], name="下单", method="POST", path="/v1/orders")
    api2 = ApiDefinition(project_id=env["p1"], name="取消", method="POST", path="/v1/orders/cancel")
    api_other = ApiDefinition(project_id=env["p2"], name="他项目", method="GET", path="/v1/other")
    req1 = TestRequirementModel(project_id=env["p1"], code="REQ-1", title="订单核心需求")
    req2 = TestRequirementModel(project_id=env["p1"], code="REQ-2", title="未覆盖需求")
    db.add_all([api1, api2, api_other, req1, req2])
    db.flush()
    tp1 = TestPointModel(project_id=env["p1"], requirement_id=req1.id, title="正常下单")
    db.add(tp1)
    db.flush()
    db.add(TestCaseModel(
        project_id=env["p1"], requirement_id=req1.id, test_point_id=tp1.id,
        api_definition_id=api1.id, title="正常下单用例", case_type="api", priority="P0", review_status="approved",
    ))
    db.commit()
    team = TeamGovernanceService.ensure_default_team(db, env["admin"], env["p1"])
    sup_agent = db.get(AgentConfig, team.supervisor_agent_id)
    assert sup_agent is not None
    sup_agent.allowed_tools = allowed_tools
    db.commit()
    snap = {**snapshot_team_config(db, env["p1"], team), "organization_id": env["org_id"]}
    sess = AgentSession(project_id=env["p1"], agent_id=sup_agent.id, user_id=env["admin"].user_id, title="覆盖率问答")
    db.add(sess)
    db.flush()
    task = SuperAgentTask(
        organization_id=env["org_id"], project_id=env["p1"], session_id=sess.id, created_by=env["admin"].user_id,
        title="直聊覆盖率", goal="统计项目覆盖率", mode="direct", effective_team_snapshot_json=snap,
    )
    db.add(task)
    db.commit()
    return sup_agent, team, task


def test_supervisor_coverage_tool_and_no_spurious_task_creation(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证窄作用域只读覆盖率工具复用权威统计服务，普通统计问答不误建后台任务，且空 allowlist 零工具暴露。"""
    env = _setup_env(client, "cov")
    with SessionLocal() as db:
        sup_agent, team, task = _seed_coverage_turn(db, env, ["query_project", "get_project_coverage"])
        captured_cov: dict[str, Any] = {}
        seen_tools_run1: list[str] = []

        def _cov_model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            seen_tools_run1[:] = sorted(t.name for t in info.function_tools)
            tool_returns = [p for m in messages for p in m.parts if getattr(p, "part_kind", "") == "tool-return"]
            if not tool_returns:
                return ModelResponse(parts=[ToolCallPart(tool_name="get_project_coverage", args={"days": 30}, tool_call_id="cov_call_1")])
            captured_cov.update(json.loads(str(tool_returns[-1].content)))
            return ModelResponse(parts=[ToolCallPart(
                tool_name=info.output_tools[0].name,
                args={"reply": "接口覆盖率 50%，需求覆盖率 50%。", "intent": "answer", "execution_path": "answer"},
                tool_call_id="cov_out_1",
            )])

        monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda *_a, **_kw: FunctionModel(_cov_model_fn))
        before_tasks = int(db.scalar(select(func.count(SuperAgentTask.id)).where(SuperAgentTask.project_id == env["p1"])) or 0)
        events: list[tuple[str, dict[str, Any]]] = []
        turn_out = run_supervisor_turn(
            db, env["admin"], task, {"resolved_resources": [], "knowledge_retrieval": "off"},
            "请统计当前项目的接口和需求覆盖率", on_event=lambda e, p: events.append((e, p)),
        )
        after_tasks = int(db.scalar(select(func.count(SuperAgentTask.id)).where(SuperAgentTask.project_id == env["p1"])) or 0)
        assert seen_tools_run1 == ["get_project_coverage", "query_project"]
        assert after_tasks == before_tasks and turn_out["intent"] == "answer"
        assert captured_cov["api_coverage"] == {"total_apis": 2, "covered_apis": 1, "api_case_coverage_rate": 50.0}
        assert captured_cov["requirement_coverage"]["total_requirements"] == 2
        assert captured_cov["requirement_coverage"]["covered_requirements"] == 1
        assert captured_cov["execution_coverage"]["total_cases"] == 1
        assert any(e == "tool.completed" and p["tool_name"] == "get_project_coverage" for e, p in events)

        # 空 allowlist 运行 Supervisor 时，模型可见工具列表必须严格为空
        sup_agent.allowed_tools = []
        db.commit()
        team_row = db.get(AgentTeam, team.id)
        assert team_row is not None
        task.effective_team_snapshot_json = {**snapshot_team_config(db, env["p1"], team_row), "organization_id": env["org_id"]}
        db.commit()

        seen_tools_empty: list[str] = ["sentinel"]

        def _empty_model_fn(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            seen_tools_empty[:] = [t.name for t in info.function_tools]
            return ModelResponse(parts=[ToolCallPart(
                tool_name=info.output_tools[0].name,
                args={"reply": "当前未授权查询工具。", "intent": "answer", "execution_path": "answer"},
                tool_call_id="empty_out_1",
            )])

        monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda *_a, **_kw: FunctionModel(_empty_model_fn))
        run_supervisor_turn(db, env["admin"], task, {"resolved_resources": [], "knowledge_retrieval": "off"}, "再查一次覆盖率")
        assert seen_tools_empty == []
