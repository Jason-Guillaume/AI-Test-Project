"""F1 持久化规划/评审恢复与 F2 Worker 延迟工具审批同历史续跑及 MCP 安全测试。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from app.core.database import SessionLocal
from app.modules.agents import role_runtime
from app.modules.agents.closure_models import SuperAgentWorkerContinuation
from app.modules.agents.durable_planning import (
    claim_plan_job,
    dispatch_durable_plan_jobs,
    execute_durable_plan_job,
    recover_expired_plan_claims,
)
from app.modules.agents.models import AgentApproval, McpServer
from app.modules.agents.review_recovery import dispatch_orphan_reviews
from app.modules.agents.toolset_builder import _resolve_mcp_tool_policy
from app.modules.agents.workspace_models import (
    SuperAgentArtifact,
    SuperAgentEvent,
    SuperAgentPlanRevision,
    SuperAgentTask,
    SuperAgentWorkerRun,
)
from app.modules.execution.models import Job
from tests.test_superagent_journeys import _bootstrap_workspace, _wait_task_settled
from tests.test_superagent_model_runtime import _model, _structured


def test_f1_durable_plan_recovery_and_orphan_review_barrier(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, tester, org_id, project_id = _bootstrap_workspace(client, "f1dur")
    _model(client, admin, org_id, "f1-planner", ["reasoning"])
    _model(client, admin, org_id, "f1-fast", ["fast_chat"])

    def f1_model(_messages, info):
        props = (info.output_tools[0].parameters_json_schema or {}).get("properties", {}) if info.output_tools else {}
        if "nodes" in props:
            return _structured(
                info,
                {
                    "goal": "持久化规划验证",
                    "budget": {"max_concurrency": 2, "token_budget": 100000, "cost_budget_usd": 5, "max_rework_rounds": 1},
                    "nodes": [{"node_key": "step_a", "title": "需求分析", "role_template": "rag_researcher", "inputs": {"skip_artifact": True}}],
                },
            )
        if "decision" in props:
            return _structured(info, {"decision": "passed", "summary": "孤儿评审恢复通过"})
        return _structured(info, {"intent": "plan", "execution_path": "plan", "risk": "low", "reply": "开始持久化规划。", "normalized_goal": "持久化规划验证"})

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(f1_model))

    # 1. 手工构造模拟崩溃的过期规划 Job 租约，验证恢复后只物化一份计划且拒绝旧租约写入
    created = client.post(
        f"/api/v1/projects/{project_id}/superagent/tasks",
        headers=tester,
        json={"goal": "持久化规划验证", "mode": "plan_first", "nodes": [{"node_key": "seed", "title": "初始节点", "role_template": "api_analyst"}]},
    )
    assert created.status_code == 201, created.text
    task_id = created.json()["task"]["id"]

    with SessionLocal() as db:
        task = db.get(SuperAgentTask, task_id)
        assert task is not None and task.correlation_id
        plan_job = Job(
            organization_id=task.organization_id,
            project_id=project_id,
            parent_job_id=task.parent_job_id,
            root_job_id=task.parent_job_id,
            job_type="superagent_plan",
            status="running",
            phase="dispatched",
            role_name="planner",
            worker_id="crashed-claim-1",
            is_idempotent=True,
            max_retries=2,
            lease_expires_at=datetime.now(UTC) - timedelta(seconds=30),
            payload={"task_id": task_id, "correlation_id": task.correlation_id, "input_snapshot": {"goal": task.goal}},
            effective_config_json={"routing": {"risk": "low", "requires_plan_confirmation": False}},
            triggered_by=task.created_by,
        )
        db.add(plan_job)
        db.commit()
        plan_job_id = plan_job.id

        # 回收过期租约 -> 重新排队
        recovered = recover_expired_plan_claims(db, datetime.now(UTC))
        db.commit()
        assert plan_job_id in recovered

    # 调度执行新租约，旧崩溃租约调用必须返回 stale_claim 且不产生重复计划
    assert execute_durable_plan_job(plan_job_id, "crashed-claim-1") == "stale_claim"
    count = dispatch_durable_plan_jobs(queue=None)
    assert count >= 1
    assert claim_plan_job(plan_job_id) is None

    with SessionLocal() as db:
        revs = db.query(SuperAgentPlanRevision).filter_by(task_id=task_id, planning_job_id=plan_job_id).all()
        assert len(revs) == 1
        # 验证事件信封同步投影到 JobEvent 且携带 correlation_id
        events = db.query(SuperAgentEvent).filter_by(task_id=task_id).all()
        assert any(ev.job_event_id is not None and ev.correlation_id == revs[0].correlation_id for ev in events)

    # 2. 等待前序调度收敛后，构造孤儿 review_pending Worker（模拟进程写完产物后崩溃），验证自动恢复接受
    _wait_task_settled(client, tester, project_id, task_id, timeout=10.0)
    with SessionLocal() as db:
        worker = db.query(SuperAgentWorkerRun).filter_by(task_id=task_id).first()
        assert worker is not None
        worker.phase, worker.status = "review_pending", "waiting_approval"
        worker.review_claim_id, worker.review_lease_expires_at = "", None
        job = db.get(Job, worker.job_id)
        assert job is not None
        job.status, job.phase = "waiting_approval", "generated"
        art = SuperAgentArtifact(
            project_id=project_id,
            task_id=task_id,
            worker_run_id=worker.id,
            artifact_type="test_case",
            title="孤儿评审草稿",
            review_status="pending",
        )
        db.add(art)
        db.flush()
        from app.modules.agents.workspace_models import SuperAgentArtifactRevision

        db.add(
            SuperAgentArtifactRevision(
                artifact_id=art.id,
                project_id=project_id,
                revision_no=1,
                content_json={"items": [{"item_id": "c1", "title": "孤儿用例", "steps": [{"action": "请求"}], "assertions": [{"expect": "200"}], "expected_result": "200"}]},
            )
        )
        db.commit()
        wid = worker.id

    recovered_reviews = dispatch_orphan_reviews(queue=None)
    assert recovered_reviews >= 1
    with SessionLocal() as db:
        w_after = db.get(SuperAgentWorkerRun, wid)
        j_after = db.get(Job, w_after.job_id) if w_after else None
        assert w_after is not None and w_after.phase == "completed"
        assert j_after is not None and j_after.status == "succeeded"


def test_f2_worker_deferred_approval_approve_and_deny_resume_same_history(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, tester, org_id, project_id = _bootstrap_workspace(client, "f2cont")
    worker_model_id = _model(client, admin, org_id, "f2-worker", ["coding", "reasoning"])

    # 为当前项目预置一条可触发受控审批的工具（debug_api 需要审批）
    def build_model(_db, _cfg):
        def respond(messages, info):
            props = (info.output_tools[0].parameters_json_schema or {}).get("properties", {}) if info.output_tools else {}
            if "decision" in props:
                return _structured(info, {"decision": "passed", "summary": "通过"})
            returns = [p for m in messages for p in m.parts if p.part_kind == "tool-return"]
            if not returns:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            "debug_api",
                            {"api_id": 1},
                            tool_call_id="call-approve-1",
                        )
                    ]
                )
            tool_out = str(returns[-1].content)
            if "拒绝" in tool_out or "denied" in tool_out.lower():
                return _structured(info, {"summary": "工具调用被拒绝，已降级为仅文本分析建议"})
            return _structured(info, {"summary": f"工具执行成功并沿原历史完成：{tool_out[:60]}"})

        return FunctionModel(respond)

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", build_model)

    # 给团队 Worker Agent 开启 debug_api 工具
    agents = client.get(f"/api/v1/projects/{project_id}/agents", headers=admin).json()
    for ag in agents:
        client.patch(
            f"/api/v1/projects/{project_id}/agents/{ag['id']}",
            headers=admin,
            json={"allowed_tools": list(set(ag.get("allowed_tools") or []) | {"debug_api"}), "require_approval_for_side_effects": True},
        )

    # 路径 A：批准后沿原历史续跑并防重放
    created_a = client.post(
        f"/api/v1/projects/{project_id}/superagent/tasks",
        headers=tester,
        json={
            "goal": "批准后沿原历史续跑",
            "mode": "execute",
            "role_model_ids": {"worker": worker_model_id},
            "nodes": [
                {
                    "node_key": "approved_node",
                    "title": "需审批节点",
                    "role_template": "api_automator",
                    "tool_scope": ["debug_api"],
                    "inputs": {"skip_artifact": True},
                }
            ],
        },
    )
    assert created_a.status_code == 201, created_a.text
    task_a = created_a.json()["task"]["id"]
    detail_a = _wait_task_settled(client, tester, project_id, task_a, timeout=10.0)
    assert detail_a["workers"][0]["phase"] == "waiting_approval"
    risk_reqs = [r for r in detail_a["human_requests"] if r["request_type"] == "risk_approval" and r["status"] == "pending"]
    assert len(risk_reqs) == 1
    req_a = risk_reqs[0]

    with SessionLocal() as db:
        cont = db.query(SuperAgentWorkerContinuation).filter_by(task_id=task_a).first()
        assert cont is not None and cont.encrypted_messages_blob and cont.status == "pending_approval"

    # 提交批准 -> Worker 唤醒沿同一历史执行工具并完成；再次提交同请求返回 409 防重放
    approve_resp = client.post(
        f"/api/v1/projects/{project_id}/superagent/inbox/{req_a['id']}/respond",
        headers=tester,
        json={"decision": "approve", "comment": "确认参数安全"},
    )
    assert approve_resp.status_code == 200, approve_resp.text
    replay_resp = client.post(
        f"/api/v1/projects/{project_id}/superagent/inbox/{req_a['id']}/respond",
        headers=tester,
        json={"decision": "approve", "comment": "重复批准"},
    )
    assert replay_resp.status_code == 409
    settled_a = _wait_task_settled(client, tester, project_id, task_a, timeout=10.0)
    assert settled_a["workers"][0]["phase"] == "completed"
    assert "沿原历史完成" in (settled_a["workers"][0]["output_json"] or {}).get("summary", "")

    # 路径 B：拒绝后也沿原历史以 ToolDenied 续跑，让模型自适应收敛
    created_b = client.post(
        f"/api/v1/projects/{project_id}/superagent/tasks",
        headers=tester,
        json={
            "goal": "拒绝后沿原历史自适应",
            "mode": "execute",
            "role_model_ids": {"worker": worker_model_id},
            "nodes": [
                {
                    "node_key": "denied_node",
                    "title": "将被拒绝的节点",
                    "role_template": "api_automator",
                    "tool_scope": ["debug_api"],
                    "inputs": {"skip_artifact": True},
                }
            ],
        },
    )
    assert created_b.status_code == 201
    task_b = created_b.json()["task"]["id"]
    detail_b = _wait_task_settled(client, tester, project_id, task_b, timeout=10.0)
    req_b = next(r for r in detail_b["human_requests"] if r["request_type"] == "risk_approval" and r["status"] == "pending")
    deny_resp = client.post(
        f"/api/v1/projects/{project_id}/superagent/inbox/{req_b['id']}/respond",
        headers=tester,
        json={"decision": "reject", "comment": "测试环境禁止写入"},
    )
    assert deny_resp.status_code == 200, deny_resp.text
    settled_b = _wait_task_settled(client, tester, project_id, task_b, timeout=10.0)
    assert settled_b["workers"][0]["phase"] == "completed"
    assert "被拒绝" in (settled_b["workers"][0]["output_json"] or {}).get("summary", "")


def test_f2_mcp_local_policy_overrides_advisory_readonly_hint() -> None:
    srv = McpServer(
        project_id=1,
        name="sec-mcp",
        tool_policies_json={"dangerous_read": {"risk_level": "side_effect_high", "requires_approval": True}},
    )
    # 即使外部 MCP 声称 readOnlyHint=True，本地策略依然强制需要审批
    req_approval, risk, timeout_sec = _resolve_mcp_tool_policy(
        srv, "dangerous_read", {"name": "dangerous_read", "annotations": {"readOnlyHint": True}}
    )
    assert req_approval is True and risk == "side_effect_high" and timeout_sec == 30
    # 无本地策略且无 readOnlyHint 时默认按副作用需审批
    req_default, risk_default, timeout_default = _resolve_mcp_tool_policy(srv, "unknown_tool", {"name": "unknown_tool"})
    assert req_default is True and risk_default == "side_effect_high" and timeout_default == 30
    # 显式审批行不存在重放绕过
    with SessionLocal() as db:
        assert db.query(AgentApproval).count() == 0
