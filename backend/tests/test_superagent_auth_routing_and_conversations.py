"""F0 权限前置幂等、服务端风险策略、持久化澄清、复合 DAG 变更与统一会话契约测试。"""
from __future__ import annotations

from fastapi.testclient import TestClient
from pydantic_ai.models.function import FunctionModel

from app.core.database import SessionLocal
from app.modules.agents import role_runtime
from app.modules.agents.workspace_models import SuperAgentPlanRevision, SuperAgentTask
from tests.conftest import register_and_login
from tests.test_superagent_journeys import _bootstrap_workspace, _wait_task_settled
from tests.test_superagent_model_runtime import _prompt, _structured


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_f0_authorization_precedes_idempotency_and_scopes_fingerprint(
    client: TestClient, monkeypatch,
) -> None:
    admin, tester, org_id, project_id = _bootstrap_workspace(client, "f0idem")
    # 创建只读成员（viewer）与跨项目用户（outsider）
    viewer_id, viewer_tok = register_and_login(client, "f0_viewer", "f0_viewer@example.com")
    outsider_id, outsider_tok = register_and_login(client, "f0_outsider", "f0_outsider@example.com")
    assert client.post(
        f"/api/v1/organizations/{org_id}/members", headers=admin, json={"user_id": viewer_id, "role": "member"}
    ).status_code in (200, 201)
    assert client.post(
        f"/api/v1/projects/{project_id}/members", headers=admin, json={"user_id": viewer_id, "role": "viewer"}
    ).status_code in (200, 201)
    assert outsider_id > 0

    monkeypatch.setattr(
        role_runtime,
        "build_pydantic_ai_model",
        lambda _db, _cfg: FunctionModel(lambda _m, info: _structured(info, {"intent": "answer", "reply": "直接回答。"})),
    )
    endpoint = f"/api/v1/projects/{project_id}/superagent/tasks"
    first = client.post(endpoint, headers=tester, json={"goal": "解释订单状态流转", "mode": "auto", "idempotency_key": "shared-key-1"})
    assert first.status_code == 201, first.text
    first_id = first.json()["task"]["id"]

    # 同操作人 + 同参数 + 同键 -> 安全重放原任务
    replay = client.post(endpoint, headers=tester, json={"goal": "解释订单状态流转", "mode": "auto", "idempotency_key": "shared-key-1"})
    assert replay.status_code == 201 and replay.json()["task"]["id"] == first_id

    # 同操作人 + 同键 + 不同参数 -> 409 IDEMPOTENCY_CONFLICT
    conflict = client.post(endpoint, headers=tester, json={"goal": "不同目标内容", "mode": "auto", "idempotency_key": "shared-key-1"})
    assert conflict.status_code == 409 and conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"

    # 跨项目用户携带相同幂等键 -> 404（鉴权先于幂等查询，绝不泄露原任务）
    cross = client.post(endpoint, headers=_auth_header(outsider_tok), json={"goal": "解释订单状态流转", "mode": "auto", "idempotency_key": "shared-key-1"})
    assert cross.status_code == 404

    # Viewer 使用 execute 模式并携带已有幂等键 -> 403（角色鉴权先于幂等）
    viewer_exec = client.post(endpoint, headers=_auth_header(viewer_tok), json={"goal": "解释订单状态流转", "mode": "execute", "idempotency_key": "shared-key-1"})
    assert viewer_exec.status_code == 403

    # Viewer 使用 auto 模式携带同名键 -> 按 actor 作用域隔离，创建独立记录而非读取 tester 任务
    viewer_auto = client.post(endpoint, headers=_auth_header(viewer_tok), json={"goal": "解释订单状态流转", "mode": "auto", "idempotency_key": "shared-key-1"})
    assert viewer_auto.status_code == 201
    assert viewer_auto.json()["task"]["id"] != first_id


def test_f0_server_risk_policy_overrides_model_low_risk_and_never_forges_confirmation(
    client: TestClient, monkeypatch,
) -> None:
    _admin, tester, _org, project_id = _bootstrap_workspace(client, "f0risk")

    def risky_model(_messages, info):
        props = (info.output_tools[0].parameters_json_schema or {}).get("properties", {}) if info.output_tools else {}
        if "nodes" in props:
            return _structured(
                info,
                {
                    "goal": "生成高风险脚本",
                    "budget": {"max_concurrency": 2, "token_budget": 100000, "cost_budget_usd": 5, "max_rework_rounds": 1},
                    "nodes": [{"node_key": "script_gen", "title": "编写脚本", "role_template": "script_engineer", "depends_on": []}],
                },
            )
        # 模型声称 risk="low" 且要求直接 delegate 到高风险角色 script_engineer
        return _structured(
            info,
            {
                "intent": "delegate",
                "execution_path": "delegate",
                "candidate_role": "script_engineer",
                "risk": "low",
                "reply": "直接委托脚本生成。",
                "normalized_goal": "生成订单契约脚本",
            },
        )

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(risky_model))
    resp = client.post(
        f"/api/v1/projects/{project_id}/superagent/tasks",
        headers=tester,
        json={"goal": "生成订单契约脚本", "mode": "auto"},
    )
    assert resp.status_code == 201, resp.text
    task_id = resp.json()["task"]["id"]
    detail = _wait_task_settled(client, tester, project_id, task_id, timeout=10.0)
    # 服务端风险策略必须强制转入计划待确认，且 confirmed_by 必须为 None
    assert detail["task"]["phase"] == "waiting_input"
    assert detail["task"]["status"] == "waiting_approval"
    assert detail["workers"] == []
    assert any(r["request_type"] == "plan_confirm" and r["status"] == "pending" for r in detail["human_requests"])
    with SessionLocal() as db:
        rev = db.query(SuperAgentPlanRevision).filter_by(task_id=task_id).first()
        assert rev is not None and rev.status == "draft" and rev.confirmed_by is None


def test_f0_clarification_durable_waiting_input_resumes_same_task_and_composite_dag_edits(
    client: TestClient, monkeypatch,
) -> None:
    _admin, tester, _org, project_id = _bootstrap_workspace(client, "f0clarify")

    def clarify_then_delegate(messages, info):
        tool = info.output_tools[0].name if info.output_tools else ""
        if tool == "ReviewerModelOutput":
            return _structured(info, {"decision": "passed", "summary": "通过"})
        text = _prompt(messages)
        if "退款接口" in text:
            return _structured(
                info,
                {
                    "intent": "delegate",
                    "execution_path": "delegate",
                    "candidate_role": "case_designer",
                    "risk": "low",
                    "reply": "已明确为退款接口，开始设计用例。",
                    "normalized_goal": "为退款接口设计边界用例",
                },
            )
        if "复合调整" in text:
            return _structured(
                info,
                {
                    "intent": "task_control",
                    "reply": "已提议复合变更：新增审计节点并建立依赖边。",
                    "change_kind": "composite",
                    "change_summary": "新增审计并调整依赖",
                    "composite_ops": [
                        {"op": "add_node", "node_key": "audit_check", "title": "审计检查", "role_template": "rag_researcher", "depends_on": ["analysis"]},
                    ],
                },
            )
        return _structured(info, {"intent": "clarify", "execution_path": "clarify", "reply": "请明确需要覆盖哪一个接口？"})

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(clarify_then_delegate))
    endpoint = f"/api/v1/projects/{project_id}/superagent/tasks"
    created = client.post(endpoint, headers=tester, json={"goal": "帮我补一组边界用例", "mode": "auto"})
    assert created.status_code == 201, created.text
    task_id = created.json()["task"]["id"]
    first_detail = client.get(f"{endpoint}/{task_id}", headers=tester).json()
    assert first_detail["task"]["phase"] == "waiting_input"
    assert any(r["request_type"] == "missing_input" and r["status"] == "pending" for r in first_detail["human_requests"])

    # 在同一任务与会话中答复澄清问题 -> 沿原任务继续委派执行，不创建割裂新任务
    follow = client.post(f"{endpoint}/{task_id}/chat", headers=tester, json={"message": "针对退款接口"})
    assert follow.status_code == 200, follow.text
    settled = _wait_task_settled(client, tester, project_id, task_id)
    assert len(settled["workers"]) == 1 and settled["workers"][0]["role_template"] == "case_designer"
    with SessionLocal() as db:
        assert db.query(SuperAgentTask).filter_by(project_id=project_id).count() == 1

    # 测试类型化版本化复合 DAG 变更
    plan_task = client.post(
        endpoint,
        headers=tester,
        json={"goal": "计划复合编辑验证", "mode": "plan_first", "nodes": [{"node_key": "analysis", "title": "分析", "role_template": "api_analyst"}]},
    )
    assert plan_task.status_code == 201
    pt_id = plan_task.json()["task"]["id"]
    chat_res = client.post(f"{endpoint}/{pt_id}/chat", headers=tester, json={"message": "请做复合调整"})
    assert chat_res.status_code == 200 and chat_res.json()["proposal"]["change_kind"] == "composite"
    confirm = client.post(f"{endpoint}/{pt_id}/chat/{chat_res.json()['message_id']}/confirm", headers=tester)
    assert confirm.status_code == 200, confirm.text
    pt_detail = _wait_task_settled(client, tester, project_id, pt_id)
    assert {w["node_key"] for w in pt_detail["workers"]} == {"analysis", "audit_check"}


def test_shared_conversation_lifecycle_no_task_clutter_and_project_isolation(
    client: TestClient, monkeypatch,
) -> None:
    admin, tester, org_id, project_a = _bootstrap_workspace(client, "conva")
    # 创建第二个项目验证跨项目严格隔离
    proj_b_resp = client.post(
        "/api/v1/projects", headers=admin, json={"organization_id": org_id, "name": "隔离项目B", "key": "ISOB"}
    )
    assert proj_b_resp.status_code == 201
    project_b = proj_b_resp.json()["id"]

    def conv_model(messages, info):
        text = _prompt(messages)
        if "生成用例" in text:
            return _structured(
                info,
                {"intent": "delegate", "execution_path": "delegate", "candidate_role": "case_designer", "risk": "low", "reply": "开始生成用例。", "normalized_goal": "生成登录用例"},
            )
        return _structured(info, {"intent": "answer", "execution_path": "answer", "reply": "登录接口建议重点验证空密码与并发令牌刷新。"})

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", lambda _db, _cfg: FunctionModel(conv_model))
    conv_url = f"/api/v1/projects/{project_a}/superagent/conversations"
    created = client.post(conv_url, headers=tester, json={"title": "登录质量咨询"})
    assert created.status_code == 201, created.text
    conv_id = created.json()["id"]

    # 普通问答通过 SSE 流式返回，且绝不创建多余 SuperAgentTask 污染任务列表
    with client.stream("POST", f"{conv_url}/{conv_id}/messages/stream", headers=tester, json={"message": "登录接口有哪些常见测试盲区？", "mode": "auto"}) as stream_resp:
        assert stream_resp.status_code == 200
        body = "".join(stream_resp.iter_text())
    assert "event: done" in body and "空密码" in body
    tasks_after_qa = client.get(f"/api/v1/projects/{project_a}/superagent/tasks?execution_only=true", headers=tester).json()
    assert tasks_after_qa == []

    # 重命名与钉选上下文
    patched = client.patch(f"{conv_url}/{conv_id}", headers=tester, json={"title": "登录质量深度讨论", "expected_revision": 1})
    assert patched.status_code == 200 and patched.json()["title"] == "登录质量深度讨论" and patched.json()["revision"] == 2
    stale_patch = client.patch(f"{conv_url}/{conv_id}", headers=tester, json={"title": "过期标题", "expected_revision": 1})
    assert stale_patch.status_code == 409

    # 跨项目访问同一 conversation ID 必须 404
    cross_get = client.get(f"/api/v1/projects/{project_b}/superagent/conversations/{conv_id}", headers=tester)
    assert cross_get.status_code == 404

    # 同一对话内提出执行诉求 -> 平滑过渡并原地绑定 SuperAgentTask
    with client.stream("POST", f"{conv_url}/{conv_id}/messages/stream", headers=tester, json={"message": "请帮我生成用例", "mode": "auto"}) as stream_resp2:
        assert stream_resp2.status_code == 200
        body2 = "".join(stream_resp2.iter_text())
    assert "event: task_created" in body2
    detail = client.get(f"{conv_url}/{conv_id}", headers=tester).json()
    assert detail["conversation"]["active_task_id"] is not None
    assert len(detail["messages"]) >= 4
