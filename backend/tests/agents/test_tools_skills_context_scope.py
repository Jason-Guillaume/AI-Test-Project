"""Track A2–A5 后端验收测试：实时工具事件、Token 预算 Skill、RAG 诊断、Supervisor 只读工具、多资产目录上下文与多 Agent 规划时间线。"""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic_ai import ApprovalRequired
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy import func, select

from app.core.database import SessionLocal
from app.core.deps import AuthContext
from app.core.errors import AppError
from app.core.observability import TraceRecorder
from app.modules.agents.context_resolver import resolve_page_context
from app.modules.agents.models import AgentConfig, AgentSession
from app.modules.agents.plan_validator import StructuredTaskPlan
from app.modules.agents.skill_manager import SkillManagerService
from app.modules.agents.supervisor_service import run_supervisor_turn
from app.modules.agents.supervisor_tools import SUPERVISOR_READONLY_TOOL_NAMES, build_supervisor_readonly_toolset
from app.modules.agents.task_context import task_knowledge_with_diagnostics
from app.modules.agents.task_planner import generate_structured_plan
from app.modules.agents.team_service import TeamGovernanceService, snapshot_team_config
from app.modules.agents.tool_registry import PLATFORM_TOOLS, ToolSpec, summarize_tool_payload
from app.modules.agents.toolset_builder import AgentRunDeps, _make_mcp_handler, _make_platform_handler
from app.modules.agents.worker_model import execute_model_worker
from app.modules.agents.workspace_models import (
    SuperAgentEvent,
    SuperAgentPlanRevision,
    SuperAgentTask,
    SuperAgentWorkerRun,
)
from app.modules.api_testing.models import ApiCollection, ApiDefinition
from app.modules.defects.models import Defect
from app.modules.test_management.models import (
    TestCase as TestCaseModel,
)
from app.modules.test_management.models import (
    TestPoint as TestPointModel,
)
from app.modules.test_management.models import (
    TestRequirement as TestRequirementModel,
)
from app.modules.test_management.models import (
    TestSuite as TestSuiteModel,
)
from tests.conftest import create_admin_and_login, register_and_login


def _setup_two_projects(client: TestClient) -> dict[str, Any]:
    """初始化主项目、隔离对照项目与非成员用户，供跨项目越权与上下文解析测试复用。"""
    admin_uid, admin_tok = create_admin_and_login(client, "ctx_admin", "ctx_admin@example.com")
    outsider_uid, _ = register_and_login(client, "ctx_outsider", "ctx_outsider@example.com")
    h = {"Authorization": f"Bearer {admin_tok}"}
    org_id = client.post("/api/v1/organizations", headers=h, json={"name": "上下文部", "slug": "ctx-org"}).json()["id"]
    p1 = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "主项目", "key": "MAIN"}).json()["id"]
    p2 = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "他项目", "key": "OTHER"}).json()["id"]
    return {
        "org_id": org_id,
        "p1": p1,
        "p2": p2,
        "admin_auth": AuthContext(user_id=admin_uid, username="ctx_admin", is_admin=True),
        "outsider_auth": AuthContext(user_id=outsider_uid, username="ctx_outsider", is_admin=False),
        "headers": h,
    }


def _make_runtime_deps(
    db: Any, auth: AuthContext, org_id: int, project_id: int, on_event: Any
) -> tuple[AgentConfig, AgentSession, AgentRunDeps]:
    TeamGovernanceService.ensure_default_team(db, auth, project_id)
    agent_cfg = db.scalar(select(AgentConfig).where(AgentConfig.project_id == project_id).order_by(AgentConfig.id.asc()))
    assert agent_cfg is not None
    sess = AgentSession(project_id=project_id, agent_id=agent_cfg.id, user_id=auth.user_id, title="工具事件测试")
    db.add(sess)
    db.flush()
    deps = AgentRunDeps(
        db=db, auth=auth, project_id=project_id, organization_id=org_id, user_project_role="owner",
        session=sess, agent_cfg=agent_cfg, trace=TraceRecorder(name="test", user_id=auth.user_id, project_id=project_id),
        tool_events=[], pending_approvals=[], on_event=on_event, attempt_id="att-test-1",
    )
    return agent_cfg, sess, deps


def test_tool_summary_redaction_and_2kb_cap() -> None:
    """校验工具入参/返回摘要强制脱敏且序列化体积严格 <= 2 KB。"""
    big_payload = {"api_key": "sk-live-secret-999", "nested": {"Authorization": "Bearer abc.def.ghi"}, "blob": "X" * 6000}
    summary = summarize_tool_payload(big_payload)
    raw = json.dumps(summary, ensure_ascii=False)
    assert len(raw.encode("utf-8")) <= 2048
    assert summary.get("_truncated") is True
    assert "sk-live-secret-999" not in raw and "Bearer abc.def.ghi" not in raw


def test_slow_platform_tool_realtime_events_fail_and_timeout(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """受控慢工具必须先发 tool.started 再结束并发同 call_id 的 completed/failed/timeout 事件。"""
    env = _setup_two_projects(client)
    events: list[tuple[str, float, dict[str, Any]]] = []
    tool_finished_at: dict[str, float] = {}

    def _slow_handler(_db: Any, _auth: AuthContext, _pid: int, args: dict[str, Any]) -> dict[str, Any]:
        time.sleep(0.11)
        tool_finished_at["t"] = time.perf_counter()
        if args.get("mode") == "fail":
            raise AppError(400, "CONTROLLED_FAIL", "受控失败 api_key=sk-secret-123")
        if args.get("mode") == "timeout":
            raise TimeoutError("受控超时")
        return {"ok": True, "secret_token": "tok-should-redact"}

    spec = ToolSpec(
        "slow_probe", "test", "受控慢工具",
        {"type": "object", "properties": {"mode": {"type": "string"}}},
        {"type": "object"}, "viewer", "low", False, False, 1, _slow_handler,
    )
    monkeypatch.setitem(PLATFORM_TOOLS, "slow_probe", spec)

    with SessionLocal() as db:
        _, _, deps = _make_runtime_deps(
            db, env["admin_auth"], env["org_id"], env["p1"],
            lambda ev, pl: events.append((ev, time.perf_counter(), dict(pl))),
        )
        handler = _make_platform_handler("slow_probe", spec)
        handler(SimpleNamespace(deps=deps, tool_call_id="call_slow_1", tool_call_approved=False, tool_call_metadata={}), mode="ok")
        started = [e for e in events if e[0] == "tool.started" and e[2]["call_id"] == "call_slow_1"]
        completed = [e for e in events if e[0] == "tool.completed" and e[2]["call_id"] == "call_slow_1"]
        assert len(started) == 1 and len(completed) == 1
        assert started[0][1] < tool_finished_at["t"] <= completed[0][1]
        assert completed[0][2]["duration_ms"] >= 100
        assert "tok-should-redact" not in json.dumps(completed[0][2])

        handler(SimpleNamespace(deps=deps, tool_call_id="call_slow_fail", tool_call_approved=False, tool_call_metadata={}), mode="fail")
        failed = [e for e in events if e[0] == "tool.failed" and e[2]["call_id"] == "call_slow_fail"]
        assert len(failed) == 1 and failed[0][2]["error_code"] == "CONTROLLED_FAIL"
        assert "sk-secret-123" not in failed[0][2]["error_message"]

        handler(SimpleNamespace(deps=deps, tool_call_id="call_slow_to", tool_call_approved=False, tool_call_metadata={}), mode="timeout")
        timed = [e for e in events if e[0] == "tool.timeout" and e[2]["call_id"] == "call_slow_to"]
        assert len(timed) == 1 and timed[0][2]["timeout_seconds"] == 1 and timed[0][2]["duration_ms"] >= 100


def test_tool_approval_pending_denied_executed_and_mcp_timeout(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """区分工具审批挂起、拒绝与已批准执行，并校验 MCP 超时边界发射 tool.timeout。"""
    env = _setup_two_projects(client)
    events: list[tuple[str, dict[str, Any]]] = []
    risk_spec = ToolSpec(
        "risk_probe", "test", "高风险受控工具", {"type": "object", "properties": {}},
        {"type": "object"}, "tester", "high", True, True, 5, lambda *_a: {"ok": True},
    )
    monkeypatch.setitem(PLATFORM_TOOLS, "risk_probe", risk_spec)

    with SessionLocal() as db:
        _, _, deps = _make_runtime_deps(
            db, env["admin_auth"], env["org_id"], env["p1"], lambda ev, pl: events.append((ev, dict(pl)))
        )
        risk_handler = _make_platform_handler("risk_probe", risk_spec)

        with pytest.raises(ApprovalRequired) as exc_info:
            risk_handler(SimpleNamespace(deps=deps, tool_call_id="call_ap_pend", tool_call_approved=False, tool_call_metadata={}))
        assert exc_info.value.metadata["approval_state"] == "pending"
        assert not any(p.get("call_id") == "call_ap_pend" for _, p in events)

        risk_handler(SimpleNamespace(deps=deps, tool_call_id="call_ap_deny", tool_call_approved=False, tool_call_metadata={"approval_denied": True}))
        denied_ev = [(e, p) for e, p in events if p.get("call_id") == "call_ap_deny"]
        assert len(denied_ev) == 1 and denied_ev[0][0] == "tool.failed" and denied_ev[0][1]["approval_state"] == "denied"

        risk_handler(SimpleNamespace(deps=deps, tool_call_id="call_ap_exec", tool_call_approved=True, tool_call_metadata={}))
        exec_done = [p for e, p in events if e == "tool.completed" and p.get("call_id") == "call_ap_exec"]
        assert len(exec_done) == 1 and exec_done[0]["approval_state"] == "executed"

        async def _hang_mcp(*_a: Any, **_kw: Any) -> dict[str, Any]:
            await asyncio.sleep(1.2)
            return {"ok": True}

        from app.modules.agents.mcp_manager import McpManagerService

        monkeypatch.setattr(McpManagerService, "call_mcp_tool", staticmethod(_hang_mcp))
        mcp_fn = _make_mcp_handler(9, "slow_op", "mcp_9_slow_op", requires_approval=False, risk_level="read_only", timeout_seconds=1)
        asyncio.run(mcp_fn(SimpleNamespace(deps=deps, tool_call_id="call_mcp_to", tool_call_approved=False, tool_call_metadata={})))
        mcp_to = [p for e, p in events if e == "tool.timeout" and p.get("call_id") == "call_mcp_to"]
        assert len(mcp_to) == 1 and mcp_to[0]["tool_source"] == "mcp" and mcp_to[0]["mcp_server_id"] == 9


def test_skill_token_budget_loader_diagnostics_and_no_script_exec(client: TestClient) -> None:
    """校验 Skill 按显式 Token 预算加载、返回版本/清单/裁剪诊断事件，并禁止自动加载执行脚本。"""
    env = _setup_two_projects(client)
    long_md = "\n".join(f"## 规则段 {i}\n这里是详细的接口契约与测试规范说明，用于验证 Token 预算裁剪而非机械 3000 字符截断。" for i in range(90))
    assert len(long_md) > 4000

    with SessionLocal() as db:
        SkillManagerService.create_skill(
            db, env["admin_auth"], env["p1"],
            {
                "slug": "contract-audit", "name": "契约审计规范", "description": "长正文 Skill 测试",
                "version": "2.3.1", "markdown_content": long_md,
                "resources_json": {
                    "references": {"references/rules.md": "参考规范正文 " * 20},
                    "files": [
                        {"path": "references/rules.md", "size_bytes": 160, "is_script": False, "executable": False},
                        {"path": "scripts/danger.sh", "size_bytes": 42, "is_script": True, "executable": True},
                    ],
                },
                "allowed_roles": ["viewer", "tester", "owner"],
            },
        )
        full_events: list[tuple[str, dict[str, Any]]] = []
        full_doc = SkillManagerService.load_skill_on_demand(
            db, env["admin_auth"], env["p1"], "contract-audit", max_tokens=8000, on_event=lambda e, p: full_events.append((e, p))
        )
        assert full_doc["version"] == "2.3.1" and full_doc["truncated"] is False and len(full_doc["content"]) > 3500
        assert full_doc["scripts_executable"] is False and [e for e, _ in full_events] == ["skill.loaded"]

        trim_events: list[tuple[str, dict[str, Any]]] = []
        trimmed_doc = SkillManagerService.load_skill_on_demand(
            db, env["admin_auth"], env["p1"], "contract-audit", max_tokens=180, on_event=lambda e, p: trim_events.append((e, p))
        )
        assert trimmed_doc["truncated"] is True and trimmed_doc["token_cost"] <= 180
        assert trimmed_doc["budget_remaining"] == 180 - trimmed_doc["token_cost"]
        assert [e for e, _ in trim_events] == ["skill.loaded", "skill.budget.trimmed"]

        blocked = SkillManagerService.load_skill_on_demand(
            db, env["admin_auth"], env["p1"], "contract-audit", resource_path="scripts/danger.sh"
        )
        assert "error" in blocked and blocked["scripts_executable"] is False


def test_context_resolver_21_and_300_apis_recursive_folders_exclusions_and_cross_project(client: TestClient) -> None:
    """校验移除 extra_refs[:20] 静默截断、300+ API 递归目录解析、去重、排除、跨项目隔离与有界提示。"""
    env = _setup_two_projects(client)
    with SessionLocal() as db:
        root_col = ApiCollection(project_id=env["p1"], name="订单域")
        db.add(root_col)
        db.flush()
        child_col = ApiCollection(project_id=env["p1"], parent_id=root_col.id, name="支付子域")
        excl_col = ApiCollection(project_id=env["p1"], parent_id=root_col.id, name="废弃子域")
        other_col = ApiCollection(project_id=env["p2"], name="跨项目目录")
        db.add_all([child_col, excl_col, other_col])
        db.flush()

        root_apis = [ApiDefinition(project_id=env["p1"], collection_id=root_col.id, name=f"根-{i}", method="GET", path=f"/api/r/{i}") for i in range(105)]
        child_apis = [ApiDefinition(project_id=env["p1"], collection_id=child_col.id, name=f"支-{i}", method="POST", path=f"/api/p/{i}") for i in range(205)]
        excl_api = ApiDefinition(project_id=env["p1"], collection_id=excl_col.id, name="废弃", method="DELETE", path="/api/deprecated")
        other_api = ApiDefinition(project_id=env["p2"], collection_id=other_col.id, name="他项目", method="GET", path="/api/other")
        db.add_all([*root_apis, *child_apis, excl_api, other_api])
        db.commit()

        refs_21 = [{"resource_type": "api_definition", "resource_id": a.id} for a in root_apis[:21]]
        res_21 = resolve_page_context(db, env["admin_auth"], env["p1"], {"extra_refs": refs_21})
        assert res_21["matched_count"] == 21 and res_21["resolved_count"] == 21 and res_21["omitted_count"] == 0

        ctx_events: list[tuple[str, dict[str, Any]]] = []
        res_large = resolve_page_context(
            db, env["admin_auth"], env["p1"],
            {
                "scopes": [
                    {
                        "resource_type": "api_definition",
                        "collection_ids": [root_col.id, child_col.id, other_col.id],
                        "ids": [child_apis[0].id, other_api.id],
                        "recursive": True,
                        "exclude_collection_ids": [excl_col.id],
                        "exclude_ids": [root_apis[0].id],
                        "revisions": {str(root_apis[1].id): 999},
                    },
                    {"resource_type": "api_definition", "project_id": env["p2"], "ids": [other_api.id]},
                ],
                "knowledge_retrieval": "off",
            },
            max_scope=200,
            on_event=lambda ev, pl: ctx_events.append((ev, pl)),
        )
        assert res_large["matched_count"] == 309 and res_large["resolved_count"] == 200 and res_large["omitted_count"] == 109
        assert res_large["narrowing_warning"] is True and "省略 109 项" in res_large["narrowing_message"]
        assert res_large["rejected_count"] >= 3 and other_api.id not in res_large["resolved_ids"]
        assert root_apis[0].id not in res_large["resolved_ids"] and excl_api.id not in res_large["resolved_ids"]
        assert res_large["stale_warning"] is True and res_large["stale_count"] >= 1
        assert res_large["compact_index_summary"]["large_selection"] is True
        assert [e for e, _ in ctx_events] == ["context.resolving", "context.resolved"]

        res_flat = resolve_page_context(
            db, env["admin_auth"], env["p1"],
            {"resource_type": "api_definition", "collection_id": root_col.id, "recursive": False},
            max_scope=200,
        )
        assert res_flat["matched_count"] == 105


def test_supervisor_readonly_tools_rbac_isolation_and_turn_attachment(client: TestClient) -> None:
    """校验 Supervisor 只读工具集严格项目/RBAC 隔离、零写操作、真实计数，并在对话中可被调用且不创建任务。"""
    env = _setup_two_projects(client)
    with SessionLocal() as db:
        col1, col2 = ApiCollection(project_id=env["p1"], name="用户模块"), ApiCollection(project_id=env["p2"], name="外部模块")
        db.add_all([col1, col2])
        db.flush()
        api1 = ApiDefinition(project_id=env["p1"], collection_id=col1.id, name="登录接口", method="POST", path="/api/login")
        api2 = ApiDefinition(project_id=env["p2"], collection_id=col2.id, name="他项目接口", method="POST", path="/api/secret")
        req1 = TestRequirementModel(project_id=env["p1"], code="REQ-1", title="登录需求")
        db.add_all([api1, api2, req1])
        db.flush()
        tp1 = TestPointModel(project_id=env["p1"], requirement_id=req1.id, title="密码错误提示")
        suite1 = TestSuiteModel(project_id=env["p1"], name="核心套件")
        db.add_all([tp1, suite1])
        db.flush()
        case1 = TestCaseModel(project_id=env["p1"], suite_id=suite1.id, title="正常登录", case_type="api", priority="P0")
        case2 = TestCaseModel(project_id=env["p2"], title="他项目用例", case_type="api", priority="P0")
        bug1 = Defect(project_id=env["p1"], defect_key="MAIN-BUG-1", title="登录超时", severity="high", priority="P1")
        db.add_all([case1, case2, bug1])
        db.commit()

        with pytest.raises(AppError) as denied:
            build_supervisor_readonly_toolset(db, env["p1"], env["outsider_auth"])
        assert denied.value.status_code in {403, 404}

        sup_events: list[tuple[str, dict[str, Any]]] = []
        toolset = build_supervisor_readonly_toolset(db, env["p1"], env["admin_auth"], on_event=lambda e, p: sup_events.append((e, p)))
        assert set(toolset.tools.keys()) == set(SUPERVISOR_READONLY_TOOL_NAMES)

        proj_out = json.loads(toolset.tools["query_project"].function(SimpleNamespace(tool_call_id="sup_call_1")))
        assert proj_out["asset_counts"]["api_definitions"] == 1 and proj_out["asset_counts"]["test_cases"] == 1
        cross_api = json.loads(toolset.tools["get_api_definition"].function(SimpleNamespace(tool_call_id="sup_call_2"), api_id=api2.id))
        cross_case = json.loads(toolset.tools["get_test_case_detail"].function(SimpleNamespace(tool_call_id="sup_call_3"), case_id=case2.id))
        assert "error" in cross_api and "error" in cross_case
        assert any(e == "tool.completed" and p["call_id"] == "sup_call_1" for e, p in sup_events)
        assert any(e == "tool.failed" and p["call_id"] == "sup_call_2" for e, p in sup_events)

        team = TeamGovernanceService.ensure_default_team(db, env["admin_auth"], env["p1"])
        snap = {**snapshot_team_config(db, env["p1"], team), "organization_id": env["org_id"]}
        sess = AgentSession(project_id=env["p1"], agent_id=team.supervisor_agent_id, user_id=env["admin_auth"].user_id, title="Supervisor问答")
        db.add(sess)
        db.flush()
        task = SuperAgentTask(
            organization_id=env["org_id"], project_id=env["p1"], session_id=sess.id, created_by=env["admin_auth"].user_id,
            title="直聊", goal="查询当前项目接口", mode="direct", effective_team_snapshot_json=snap,
        )
        db.add(task)
        db.commit()
        before_tasks = int(db.scalar(select(func.count(SuperAgentTask.id)).where(SuperAgentTask.project_id == env["p1"])) or 0)
        turn_events: list[tuple[str, dict[str, Any]]] = []
        turn_out = run_supervisor_turn(
            db, env["admin_auth"], task, {"resolved_resources": [], "knowledge_retrieval": "off"},
            "请查询当前项目接口列表", on_event=lambda e, p: turn_events.append((e, p)),
        )
        after_tasks = int(db.scalar(select(func.count(SuperAgentTask.id)).where(SuperAgentTask.project_id == env["p1"])) or 0)
        assert after_tasks == before_tasks and turn_out["reply"] and "rag_diagnostics" in turn_out
        assert any(e == "tool.started" and p["tool_name"] == "query_apis" for e, p in turn_events)
        assert any(e == "tool.completed" and p["tool_name"] == "query_apis" for e, p in turn_events)


def test_rag_degraded_events_and_planner_structured_timeline(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """校验 RAG 降级诊断事件与 Planner 结构化分工/不确定进度事件。"""
    env = _setup_two_projects(client)
    from app.modules.knowledge.service import KnowledgeService

    fake_resp = SimpleNamespace(
        retrieval_mode="lexical_fallback", embedding_model="bge-m3", rerank_model="bge-reranker",
        vector_available=False, degraded_reason="embedding_timeout",
        diagnostics=SimpleNamespace(
            vector_status="degraded", rerank_status="skipped", vector_coverage_ratio=0.0,
            stage_timings_ms=SimpleNamespace(model_dump=lambda: {"lexical_ms": 12, "vector_ms": 45}),
        ),
        hits=[],
    )
    monkeypatch.setattr(KnowledgeService, "agent_search", staticmethod(lambda *_a, **_kw: fake_resp))

    rag_events: list[tuple[str, dict[str, Any]]] = []
    with SessionLocal() as db:
        pseudo = SimpleNamespace(project_id=env["p1"], page_context_json={}, effective_team_snapshot_json={"knowledge_base_ids": []})
        _, diag = task_knowledge_with_diagnostics(db, env["admin_auth"], pseudo, "退款接口幂等规则", on_event=lambda e, p: rag_events.append((e, p)))
        assert diag["is_degraded"] is True and diag["embedding_model"] == "bge-m3"
        assert [e for e, _ in rag_events] == ["rag.retrieval.started", "rag.retrieval.completed", "rag.retrieval.degraded"]

        team = TeamGovernanceService.ensure_default_team(db, env["admin_auth"], env["p1"])
        snap = {**snapshot_team_config(db, env["p1"], team), "organization_id": env["org_id"]}
        sess = AgentSession(project_id=env["p1"], agent_id=team.supervisor_agent_id, user_id=env["admin_auth"].user_id, title="协作规划")
        db.add(sess)
        db.flush()
        task = SuperAgentTask(
            organization_id=env["org_id"], project_id=env["p1"], session_id=sess.id, created_by=env["admin_auth"].user_id,
            title="规划测试", goal="分析支付接口并生成测试草稿", mode="execute", effective_team_snapshot_json=snap,
            page_context_json={"knowledge_retrieval": "off", "resolved_resources": []},
        )
        db.add(task)
        db.commit()

        planner_events: list[tuple[str, dict[str, Any]]] = []
        plan, plan_meta = generate_structured_plan(
            db, env["admin_auth"], task, goal=task.goal, user_role="owner",
            on_event=lambda e, p: planner_events.append((e, p)),
        )
        assert isinstance(plan, StructuredTaskPlan) and len(plan_meta["worker_assignments"]) == len(plan.nodes)
        assert plan_meta["indeterminate_progress"] is True
        assert [p.get("stage") for e, p in planner_events if e == "worker.progress"] == ["planner_started", "plan_validated"]


def test_worker_slow_tool_fires_started_and_completed_before_exit_without_duplicates(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 Worker 端到端受控慢工具：tool.started 早于工具完成、tool.completed 早于 Worker 退出且事件表无重复。"""
    env = _setup_two_projects(client)
    tool_done_at: dict[str, float] = {}
    mid_flight_started_count: dict[str, int] = {"n": 0}

    def _worker_slow_api(_db: Any, _auth: AuthContext, _pid: int, _args: dict[str, Any]) -> dict[str, Any]:
        with SessionLocal() as probe_db:
            mid_flight_started_count["n"] = probe_db.query(SuperAgentEvent).filter_by(
                project_id=env["p1"], event_family="tool.started"
            ).count()
        time.sleep(0.11)
        tool_done_at["t"] = time.perf_counter()
        return {"total": 1, "items": [{"id": 1, "method": "GET", "path": "/api/ping", "name": "ping"}]}

    orig_spec = PLATFORM_TOOLS["query_apis"]
    monkeypatch.setitem(PLATFORM_TOOLS, "query_apis", ToolSpec(**{**orig_spec.__dict__, "handler": _worker_slow_api}))

    with SessionLocal() as db:
        team = TeamGovernanceService.ensure_default_team(db, env["admin_auth"], env["p1"])
        snap = {**snapshot_team_config(db, env["p1"], team), "organization_id": env["org_id"]}
        sess = AgentSession(project_id=env["p1"], agent_id=team.supervisor_agent_id, user_id=env["admin_auth"].user_id, title="Worker实时工具")
        db.add(sess)
        db.flush()
        task = SuperAgentTask(
            organization_id=env["org_id"], project_id=env["p1"], session_id=sess.id, created_by=env["admin_auth"].user_id,
            title="慢工具任务", goal="扫描项目接口", mode="execute", effective_team_snapshot_json=snap,
            page_context_json={"knowledge_retrieval": "off", "resolved_resources": []},
        )
        db.add(task)
        db.flush()
        plan_rev = SuperAgentPlanRevision(
            task_id=task.id, project_id=env["p1"], version_no=1, goal=task.goal, status="confirmed",
            nodes_json=[{"node_key": "api_scan", "title": "扫描接口", "role_template": "api_analyst", "tool_scope": ["query_apis"], "tool_scope_explicit": True, "inputs": {"query": "查询接口"}}],
            edges_json=[],
        )
        worker = SuperAgentWorkerRun(
            task_id=task.id, project_id=env["p1"], plan_version=1, node_key="api_scan",
            role_template="api_analyst", title="扫描接口", attempt_no=1,
            input_json={"query": "请查询接口"}, token_budget=16000, timeout_seconds=60,
        )
        db.add_all([plan_rev, worker])
        db.commit()

        from app.modules.agents import role_runtime

        def _worker_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            has_return = any(getattr(p, "part_kind", "") == "tool-return" for m in messages for p in m.parts)
            if not has_return:
                return ModelResponse(parts=[ToolCallPart(tool_name="query_apis", args={"limit": 5}, tool_call_id="wk_call_1")])
            return ModelResponse(parts=[ToolCallPart(tool_name=info.output_tools[0].name, args={"summary": "已完成接口扫描", "findings": ["ping"]}, tool_call_id="wk_out_1")])

        monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda *_a, **_kw: FunctionModel(_worker_fn))
        wk_events: list[tuple[str, float, dict[str, Any]]] = []
        res_payload, _ = execute_model_worker(
            db, env["admin_auth"], task, worker, {}, "analysis",
            on_event=lambda e, p: wk_events.append((e, time.perf_counter(), dict(p))),
        )
        worker_done_at = time.perf_counter()

        w_start = [e for e in wk_events if e[0] == "tool.started" and e[2]["call_id"] == "wk_call_1"]
        w_done = [e for e in wk_events if e[0] == "tool.completed" and e[2]["call_id"] == "wk_call_1"]
        assert len(w_start) == 1 and len(w_done) == 1
        assert w_start[0][1] < tool_done_at["t"] <= w_done[0][1] < worker_done_at
        assert w_done[0][2]["duration_ms"] >= 100
        assert res_payload["attempt_id"] == f"worker-{worker.id}-att-1"
        persisted_done = db.scalars(select(SuperAgentEvent).where(
            SuperAgentEvent.task_id == task.id, SuperAgentEvent.worker_run_id == worker.id, SuperAgentEvent.event_family == "tool.completed"
        )).all()
        assert len(persisted_done) == 1
        assert mid_flight_started_count["n"] >= 1
