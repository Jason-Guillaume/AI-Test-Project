"""自动路由、评审门禁、预算预留和产物身份的行为测试。"""
from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.models.function import FunctionModel

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.errors import AppError
from app.modules.agents import role_runtime
from app.modules.agents.artifact_identity import commit_identity_action
from app.modules.agents.dag_scheduler import _select_next_wave
from app.modules.agents.generated_artifact import validate_script_body
from app.modules.agents.models import AgentApproval
from app.modules.agents.plan_validator import PlanNodeSpec
from app.modules.agents.review_barrier import arm_review_hold, predecessor_ready, release_review_hold
from app.modules.agents.tool_permission import mcp_tool_visible, resolve_platform_tools
from app.modules.agents.worker_continuation import claim_approval_once
from app.modules.automation.script_isolation import isolation_capability
from tests.test_superagent_journeys import _bootstrap_workspace, _wait_task_settled
from tests.test_superagent_model_runtime import _prompt, _structured


def test_hidden_true_assertion_is_not_behavior() -> None:
    with pytest.raises(ValueError, match="实际运行结果"):
        validate_script_body("def test_hidden():\n    ok = True\n    assert ok\n", "tests/test_hidden.py")
    with pytest.raises(ValueError, match="实际运行结果"):
        validate_script_body("def test_const_cmp():\n    status = 204\n    assert status == 204\n", "tests/test_const.py")
    validate_script_body(
        "def test_status(client):\n    resp = client.get('/api/v1/health')\n    assert resp.status_code == 204\n",
        "tests/test_status.py",
    )


def test_explicit_empty_tool_scope_allows_nothing() -> None:
    node = PlanNodeSpec(node_key="scope", title="空范围", role_template="api_analyst", tool_scope=[], tool_scope_explicit=True)
    deps = SimpleNamespace(user_project_role="tester", skill_scope=None, knowledge_base_ids=None)
    cfg = SimpleNamespace(allowed_tools=["query_project", "query_apis", "get_api_definition"])
    assert resolve_platform_tools(node, cfg, deps) == []


def test_cross_revision_commit_keeps_original_item() -> None:
    committed: dict = {}
    created = commit_identity_action(committed, 4, "item-a", {"title": "订单"}, set())
    committed[created["stable"]] = {"id": 9, "version": 1, "content_hash": created["content_hash"], "resource_type": "test_case"}
    again = commit_identity_action(committed, 4, "item-a", {"title": "订单"}, set())
    changed = commit_identity_action(committed, 4, "item-a", {"title": "订单已改"}, set())
    updated = commit_identity_action(committed, 4, "item-a", {"title": "订单已改", "expected_resource_version": 1}, {"item-a"})
    assert again["action"] == "reuse" and again["prior"]["id"] == 9
    assert changed["action"] == "locked"
    assert updated["action"] == "update" and updated["item"]["target_case_id"] == 9


def test_mcp_read_only_requires_annotation() -> None:
    assert mcp_tool_visible({"annotations": {"readOnlyHint": True}}, "read_only")
    assert not mcp_tool_visible({"annotations": {"readOnlyHint": False}}, "read_only")
    assert mcp_tool_visible({"name": "write"}, "all")


def test_approval_cannot_be_claimed_twice() -> None:
    approval = AgentApproval(args_hash="hash-1", status="approved", expires_at=datetime.now(UTC) + timedelta(minutes=5))
    claim_approval_once(approval, "hash-1")
    with pytest.raises(AppError) as replayed:
        claim_approval_once(approval, "hash-1")
    assert replayed.value.code == "APPROVAL_REPLAYED"
    changed = AgentApproval(args_hash="hash-1", status="approved", expires_at=datetime.now(UTC) + timedelta(minutes=5))
    with pytest.raises(AppError) as mismatch:
        claim_approval_once(changed, "other")
    assert mismatch.value.code == "APPROVAL_ARGS_CHANGED"


def test_dependency_waits_for_accepted_review() -> None:
    waiting = SimpleNamespace(phase="review_pending")
    job = SimpleNamespace(status="waiting_approval")
    done = SimpleNamespace(phase="completed")
    succeeded = SimpleNamespace(status="succeeded")
    assert not predecessor_ready(waiting, job)
    assert predecessor_ready(done, succeeded)


def test_script_execution_stays_closed_without_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "SCRIPT_ISOLATION_BACKEND", "")
    assert isolation_capability()["enabled"] is False


def test_auto_routes_follow_model_intent_for_both_languages(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _admin, tester, _org, project = _bootstrap_workspace(client, "route")
    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(_route_model))
    endpoint = f"/api/v1/projects/{project}/superagent/tasks"
    explain = client.post(endpoint, headers=tester, json={"goal": "Explain the current interface contract.", "mode": "auto"})
    chinese = client.post(endpoint, headers=tester, json={"goal": "解释当前接口契约。", "mode": "auto", "idempotency_key": "same-answer"})
    repeated = client.post(endpoint, headers=tester, json={"goal": "解释当前接口契约。", "mode": "auto", "idempotency_key": "same-answer"})
    keyword = client.post(endpoint, headers=tester, json={"goal": "请立即执行全部检查并生成用例", "mode": "auto"})
    boundary = client.post(endpoint, headers=tester, json={"goal": "Generate boundary cases for the selected API.", "mode": "auto"})
    chinese_boundary = client.post(endpoint, headers=tester, json={"goal": "为选中的接口生成边界用例。", "mode": "auto"})
    clarify = client.post(endpoint, headers=tester, json={"goal": "Which API should be covered?", "mode": "auto"})
    assert explain.status_code == 201, explain.text
    explain_detail = client.get(f"{endpoint}/{explain.json()['task']['id']}", headers=tester).json()
    assert explain_detail["task"]["phase"] == "completed" and explain_detail["workers"] == []
    assert chinese.json()["task"]["phase"] == "completed"
    assert repeated.json()["task"]["id"] == chinese.json()["task"]["id"]
    keyword_detail = client.get(f"{endpoint}/{keyword.json()['task']['id']}", headers=tester).json()
    assert keyword_detail["workers"] == []
    for response in (boundary, chinese_boundary):
        detail = _wait_task_settled(client, tester, project, response.json()["task"]["id"])
        assert len(detail["workers"]) == 1
        assert detail["workers"][0]["role_template"] == "case_designer"
    clarify_detail = client.get(f"{endpoint}/{clarify.json()['task']['id']}", headers=tester).json()
    assert clarify_detail["workers"] == [] and "澄清" in clarify_detail["task"]["status_reason"]


def test_review_gate_blocks_downstream_until_acceptance(client: TestClient) -> None:
    _admin, tester, _org, project = _bootstrap_workspace(client, "gate")
    hold = arm_review_hold()
    try:
        created = client.post(f"/api/v1/projects/{project}/superagent/tasks", headers=tester, json={
            "goal": "先分析接口，再生成用例", "mode": "execute",
            "nodes": [
                {"node_key": "analysis", "title": "接口分析", "role_template": "api_analyst"},
                {"node_key": "cases", "title": "用例", "role_template": "case_designer", "depends_on": ["analysis"]},
            ],
        })
        assert created.status_code == 201, created.text
        task_id = created.json()["task"]["id"]
        deadline = time.monotonic() + 8
        upstream = {}
        while time.monotonic() < deadline:
            detail = client.get(f"/api/v1/projects/{project}/superagent/tasks/{task_id}", headers=tester).json()
            upstream = next(item for item in detail["workers"] if item["node_key"] == "analysis")
            if upstream["phase"] == "review_pending":
                break
            time.sleep(0.05)
        assert upstream["phase"] == "review_pending"
        with SessionLocal() as db:
            assert _select_next_wave(db, task_id) == ([], 0)
        during = client.get(f"/api/v1/projects/{project}/superagent/tasks/{task_id}", headers=tester).json()
        downstream = next(item for item in during["workers"] if item["node_key"] == "cases")
        assert downstream["phase"] == "queued" and downstream["started_at"] is None
        assert during["task"]["phase"] == "running"
    finally:
        release_review_hold()
        hold.set()
    detail = _wait_task_settled(client, tester, project, task_id)
    workers = {item["node_key"]: item for item in detail["workers"]}
    assert workers["analysis"]["phase"] == "completed"
    assert workers["cases"]["phase"] == "completed" and workers["cases"]["attempt_no"] == 1


def test_concurrent_budget_admits_only_one_reservation(client: TestClient) -> None:
    _admin, tester, _org, project = _bootstrap_workspace(client, "budget")
    created = client.post(f"/api/v1/projects/{project}/superagent/tasks", headers=tester, json={
        "goal": "并发占用同一笔剩余预算", "mode": "execute", "token_budget": 5000, "max_concurrency": 3,
        "nodes": [
            {"node_key": key, "title": key, "role_template": "rag_researcher", "inputs": {"budget_reserve_tokens": 4000, "budget_hold_ms": 400, "skip_artifact": True}}
            for key in ("one", "two", "three")
        ],
    })
    assert created.status_code == 201, created.text
    detail = _wait_task_settled(client, tester, project, created.json()["task"]["id"])
    summary = [(item["node_key"], item["phase"], item["status_reason"], detail["task"]["phase"]) for item in detail["workers"]]
    succeeded = [item for item in detail["workers"] if item["phase"] == "completed"]
    denied = [item for item in detail["workers"] if "剩余预算不足" in item["status_reason"]]
    assert len(succeeded) == 1 and len(denied) == 2, summary


def test_stale_plan_change_is_rejected(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _admin, tester, _org, project = _bootstrap_workspace(client, "change")
    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(_route_model))
    created = client.post(f"/api/v1/projects/{project}/superagent/tasks", headers=tester, json={
        "goal": "准备一个可确认的计划", "mode": "plan_first",
        "nodes": [{"node_key": "analysis", "title": "分析", "role_template": "api_analyst"}],
    })
    assert created.status_code == 201, created.text
    task_id = created.json()["task"]["id"]
    chat = client.post(f"/api/v1/projects/{project}/superagent/tasks/{task_id}/chat", headers=tester, json={"message": "增加支付分析"})
    assert chat.status_code == 200, chat.text
    assert chat.json()["proposal"]["kind"] == "plan_change"
    confirm = f"/api/v1/projects/{project}/superagent/tasks/{task_id}/chat/{chat.json()['message_id']}/confirm"
    assert client.post(confirm, headers=tester).status_code == 200
    rejected = client.post(confirm, headers=tester)
    assert rejected.status_code == 409 and rejected.json()["code"] == "ACTION_PROPOSAL_STALE"


def _route_model(messages, info):
    tool = info.output_tools[0].name if info.output_tools else ""
    if tool == "ReviewerModelOutput":
        return _structured(info, {"decision": "passed", "summary": "静态检查通过，执行证据仍未验证"})
    if tool == "StructuredTaskPlan":
        return _structured(info, {
            "goal": "计划", "budget": {"max_concurrency": 3, "token_budget": 120000, "cost_budget_usd": 5, "max_rework_rounds": 2},
            "nodes": [{"node_key": "research", "title": "检索", "role_template": "rag_researcher", "inputs": {"skip_artifact": True}, "token_budget": 8000, "timeout_seconds": 120}],
        })
    text = _prompt(messages)
    if "增加支付" in text:
        return _structured(info, {
            "intent": "task_control", "reply": "可以增加支付分析，已完成节点保持不变。", "change_kind": "add_node",
            "change_summary": "增加支付分析", "target_node_key": "payment", "candidate_role": "api_analyst",
        })
    lowered = text.lower()
    if "boundary" in lowered or "边界" in text:
        return _structured(info, {"intent": "delegate", "reply": "交给用例设计。", "candidate_role": "case_designer", "normalized_goal": "生成边界用例"})
    if "which api" in lowered or "哪个接口" in text:
        return _structured(info, {"intent": "clarify", "reply": "请先指定接口。"})
    return _structured(info, {"intent": "answer", "reply": "当前接口契约以已授权的定义为准。"})
