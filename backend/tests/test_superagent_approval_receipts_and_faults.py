"""V2 审批消费、工具执行回执、不确定态与故障注入安全续跑验收测试。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from app.core.database import SessionLocal
from app.core.deps import AuthContext
from app.core.errors import AppError
from app.modules.agents import role_runtime, toolset_builder
from app.modules.agents.approval_execution import (
    claim_approval_for_execution,
    record_approval_execution_receipt,
)
from app.modules.agents.closure_models import SuperAgentWorkerContinuation
from app.modules.agents.models import AgentApproval, AgentConfig
from app.modules.agents.worker_continuation import prepare_worker_continuation
from app.modules.agents.workspace_models import SuperAgentHumanRequest, SuperAgentTask, SuperAgentWorkerRun
from app.modules.system.models import User
from tests.test_superagent_journeys import _bootstrap_workspace, _wait_task_settled
from tests.test_superagent_model_runtime import _model, _structured


def _enable_debug_api_on_project(client: TestClient, admin: dict[str, str], project_id: int) -> None:
    agents = client.get(f"/api/v1/projects/{project_id}/agents", headers=admin).json()
    for ag in agents:
        client.patch(
            f"/api/v1/projects/{project_id}/agents/{ag['id']}",
            headers=admin,
            json={"allowed_tools": list(set(ag.get("allowed_tools") or []) | {"debug_api"}), "require_approval_for_side_effects": True},
        )


def _create_approval_worker_task(
    client: TestClient, tester: dict[str, str], project_id: int, worker_model_id: int, goal: str
) -> tuple[int, dict]:
    resp = client.post(
        f"/api/v1/projects/{project_id}/superagent/tasks",
        headers=tester,
        json={
            "goal": goal,
            "mode": "execute",
            "role_model_ids": {"worker": worker_model_id},
            "nodes": [
                {
                    "node_key": "risky_tool_node",
                    "title": "受控高风险工具节点",
                    "role_template": "api_automator",
                    "tool_scope": ["debug_api"],
                    "inputs": {"skip_artifact": True},
                }
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    task_id = resp.json()["task"]["id"]
    detail = _wait_task_settled(client, tester, project_id, task_id, timeout=10.0)
    assert detail["workers"][0]["phase"] == "waiting_approval"
    return task_id, detail


def _build_deferred_debug_model():
    def _build(_db, _cfg):
        def respond(messages, info):
            props = (info.output_tools[0].parameters_json_schema or {}).get("properties", {}) if info.output_tools else {}
            if "decision" in props:
                return _structured(info, {"decision": "passed", "summary": "通过"})
            returns = [p for m in messages for p in m.parts if p.part_kind == "tool-return"]
            if not returns:
                return ModelResponse(parts=[ToolCallPart("debug_api", {"api_id": 1}, tool_call_id="call-v2-1")])
            tool_out = str(returns[-1].content)
            if "拒绝" in tool_out or "denied" in tool_out.lower() or "未执行成功" in tool_out:
                return _structured(info, {"summary": f"已按拒绝/失败回执安全收敛：{tool_out[:60]}"})
            return _structured(info, {"summary": f"已按持久化回执续跑完成：{tool_out[:80]}"})

        return FunctionModel(respond)

    return _build


def test_v2_claim_fencing_revoked_permission_and_terminal_task_guard(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, tester, org_id, project_id = _bootstrap_workspace(client, "v2guard")
    worker_model_id = _model(client, admin, org_id, "v2-worker-guard", ["coding", "reasoning"])
    _enable_debug_api_on_project(client, admin, project_id)
    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", _build_deferred_debug_model())

    task_id, detail = _create_approval_worker_task(client, tester, project_id, worker_model_id, "权限与状态守卫验证")
    req = next(r for r in detail["human_requests"] if r["request_type"] == "risk_approval" and r["status"] == "pending")
    approval_id = req["payload_json"]["approval_id"]

    # 1. 验证 claim_approval_for_execution 仅置 executing（非 executed），双次领取被拒，过期令牌写回执被拒
    with SessionLocal() as db:
        ap = db.get(AgentApproval, approval_id)
        assert ap is not None and ap.operation_id
        ap.status = "approved"
        op_id, claim_tok = claim_approval_for_execution(ap, expected_hash=ap.args_hash)
        assert ap.status == "executing" and ap.consumed_at is None
        with pytest.raises(AppError) as dup_exc:
            claim_approval_for_execution(ap, expected_hash=ap.args_hash)
        assert dup_exc.value.code == "APPROVAL_ALREADY_EXECUTING"
        db.commit()

    with pytest.raises(AppError) as stale_exc:
        record_approval_execution_receipt(approval_id, claim_token="wrong-token", outcome="executed", result={"ok": True})
    assert stale_exc.value.code == "APPROVAL_CLAIM_STALE"

    # 2. 撤销工具授权后，续跑必须 fail-closed 拒绝（403 APPROVAL_PERMISSION_REVOKED）
    with SessionLocal() as db:
        ap = db.get(AgentApproval, approval_id)
        cont = db.query(SuperAgentWorkerContinuation).filter_by(task_id=task_id).first()
        task = db.get(SuperAgentTask, task_id)
        worker = db.get(SuperAgentWorkerRun, cont.worker_run_id)
        user = db.get(User, task.created_by)
        assert ap and cont and task and worker and user
        ap.status, ap.claim_token = "approved", ""
        cont.status = "resuming"
        ag = db.query(AgentConfig).filter_by(project_id=project_id).first()
        ag.allowed_tools = []
        db.commit()
        with pytest.raises(AppError) as revoked_exc:
            prepare_worker_continuation(
                db, AuthContext(user_id=user.id, username=user.username, is_admin=user.is_admin), task, worker, agent_cfg=ag
            )
        assert revoked_exc.value.code == "APPROVAL_PERMISSION_REVOKED"

    # 3. 任务取消进入终态后，旧待审批请求不可复活任务（409 TASK_ALREADY_TERMINAL）
    cancel_resp = client.post(f"/api/v1/projects/{project_id}/superagent/tasks/{task_id}/cancel", headers=tester)
    assert cancel_resp.status_code == 200
    with SessionLocal() as db:
        ap = db.get(AgentApproval, approval_id)
        ap.status = "pending"
        db.commit()
    revive = client.post(
        f"/api/v1/projects/{project_id}/superagent/inbox/{req['id']}/respond",
        headers=tester,
        json={"decision": "approve", "comment": "尝试复活已取消任务"},
    )
    assert revive.status_code == 409
    assert revive.json()["code"] == "TASK_ALREADY_TERMINAL"


def test_v2_fault_injection_after_receipt_and_uncertain_non_idempotent_crash(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, tester, org_id, project_id = _bootstrap_workspace(client, "v2fault")
    worker_model_id = _model(client, admin, org_id, "v2-worker-fault", ["coding", "reasoning"])
    _enable_debug_api_on_project(client, admin, project_id)
    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", _build_deferred_debug_model())

    # 场景 A：远端执行超时（结果不确定） -> 落盘 uncertain、禁止自动重试，人工核对确认已完成 -> 沿原历史续跑且工具不二次执行
    exec_counter = {"calls": 0}

    def timeout_after_remote_effect(*_args, **_kwargs):
        exec_counter["calls"] += 1
        raise TimeoutError("remote gateway timed out after committing side effect")

    monkeypatch.setattr(toolset_builder, "execute_platform_tool", timeout_after_remote_effect)
    task_a, detail_a = _create_approval_worker_task(client, tester, project_id, worker_model_id, "远端超时不确定态对账")
    req_a = next(r for r in detail_a["human_requests"] if r["request_type"] == "risk_approval" and r["status"] == "pending")
    approval_a_id = req_a["payload_json"]["approval_id"]

    assert client.post(
        f"/api/v1/projects/{project_id}/superagent/inbox/{req_a['id']}/respond",
        headers=tester,
        json={"decision": "approve", "comment": "批准执行"},
    ).status_code == 200

    settled_uncertain = _wait_task_settled(client, tester, project_id, task_a, timeout=10.0)
    assert exec_counter["calls"] == 1
    assert settled_uncertain["workers"][0]["phase"] == "waiting_approval"
    uncertain_reqs = [
        r for r in settled_uncertain["human_requests"]
        if r["status"] == "pending" and (r.get("payload_json") or {}).get("outcome_uncertain") is True
    ]
    assert len(uncertain_reqs) == 1
    with SessionLocal() as db:
        ap_a = db.get(AgentApproval, approval_a_id)
        assert ap_a is not None and ap_a.status == "uncertain"

    # 人工核对远端已成功并提交对账 -> 续跑直接消费已确认回执，绝不再次调用工具！
    reconcile_resp = client.post(
        f"/api/v1/projects/{project_id}/superagent/inbox/{uncertain_reqs[0]['id']}/respond",
        headers=tester,
        json={
            "decision": "approve",
            "response_json": {"reconciliation": "confirmed_succeeded", "provider_receipt": {"tx_id": "tx-9981", "ok": True}},
            "comment": "已核对目标环境确认成功",
        },
    )
    assert reconcile_resp.status_code == 200, reconcile_resp.text
    settled_after_reconcile = _wait_task_settled(client, tester, project_id, task_a, timeout=10.0)
    assert settled_after_reconcile["workers"][0]["phase"] == "completed"
    assert exec_counter["calls"] == 1
    assert "tx-9981" in (settled_after_reconcile["workers"][0]["output_json"] or {}).get("summary", "")

    # 场景 B：崩溃发生在“已落回执、尚未模型续跑”之间 -> 续跑直接喂入已持久化回执，零重复工具调用
    exec_counter["calls"] = 0
    task_b, detail_b = _create_approval_worker_task(client, tester, project_id, worker_model_id, "回执落盘后崩溃恢复")
    req_b = next(r for r in detail_b["human_requests"] if r["request_type"] == "risk_approval" and r["status"] == "pending")
    approval_b_id = req_b["payload_json"]["approval_id"]
    with SessionLocal() as db:
        ap_b = db.get(AgentApproval, approval_b_id)
        cont_b = db.query(SuperAgentWorkerContinuation).filter_by(task_id=task_b).first()
        worker_b = db.get(SuperAgentWorkerRun, cont_b.worker_run_id)
        assert ap_b and cont_b and worker_b
        ap_b.status = "executed"
        ap_b.consumed_at = datetime.now(UTC)
        ap_b.execution_result = {"persisted_receipt": "receipt-before-crash-77"}
        ap_b.receipt_json = {"outcome": "executed", "result": ap_b.execution_result}
        cont_b.status = "resuming"
        worker_b.status, worker_b.phase = "queued", "queued"
        req_row = db.get(SuperAgentHumanRequest, req_b["id"])
        if req_row:
            req_row.status = "approved"
        db.commit()

    from app.modules.agents.dag_scheduler import launch_dag_scheduler

    with SessionLocal() as db:
        t_row = db.get(SuperAgentTask, task_b)
        u_row = db.get(User, t_row.created_by)
        launch_dag_scheduler(task_b, AuthContext(user_id=u_row.id, username=u_row.username, is_admin=u_row.is_admin))
    settled_b = _wait_task_settled(client, tester, project_id, task_b, timeout=10.0)
    assert settled_b["workers"][0]["phase"] == "completed"
    assert exec_counter["calls"] == 0
    assert "receipt-before-crash-77" in (settled_b["workers"][0]["output_json"] or {}).get("summary", "")

    # 场景 C：幂等工具在 executing 阶段租约过期崩溃 -> 使用同一 operation_id 安全重放且不重复产生副作用
    idempotent_ledger: dict[str, dict] = {}
    idem_calls = {"count": 0}

    def idempotent_remote_tool(_db, _auth, _pid, _name, _args, **kwargs):
        idem_calls["count"] += 1
        op_key = kwargs.get("operation_id") or "missing"
        if op_key not in idempotent_ledger:
            idempotent_ledger[op_key] = {"applied_once": True, "op": op_key}
        return idempotent_ledger[op_key]

    monkeypatch.setattr(toolset_builder, "execute_platform_tool", idempotent_remote_tool)
    task_c, detail_c = _create_approval_worker_task(client, tester, project_id, worker_model_id, "幂等工具崩溃后同 operation_id 安全重放")
    req_c = next(r for r in detail_c["human_requests"] if r["request_type"] == "risk_approval" and r["status"] == "pending")
    approval_c_id = req_c["payload_json"]["approval_id"]
    with SessionLocal() as db:
        ap_c = db.get(AgentApproval, approval_c_id)
        cont_c = db.query(SuperAgentWorkerContinuation).filter_by(task_id=task_c).first()
        worker_c = db.get(SuperAgentWorkerRun, cont_c.worker_run_id)
        original_op_id = ap_c.operation_id
        ap_c.status = "executing"
        ap_c.claim_token = "crashed-claim"
        ap_c.claim_expires_at = datetime.now(UTC) - timedelta(seconds=10)
        ap_c.receipt_json = {"supports_idempotency": True}
        cont_c.status = "resuming"
        worker_c.status, worker_c.phase = "queued", "queued"
        db.commit()

    with SessionLocal() as db:
        t_row = db.get(SuperAgentTask, task_c)
        u_row = db.get(User, t_row.created_by)
        launch_dag_scheduler(task_c, AuthContext(user_id=u_row.id, username=u_row.username, is_admin=u_row.is_admin))
    settled_c = _wait_task_settled(client, tester, project_id, task_c, timeout=10.0)
    assert settled_c["workers"][0]["phase"] == "completed"
    assert idem_calls["count"] == 1
    assert list(idempotent_ledger.keys()) == [original_op_id]
