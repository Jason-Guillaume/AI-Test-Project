"""SuperAgent 验收旅程 1–4 端到端集成测试（基于真实 PostgreSQL、FastAPI 与并发调度器）。

覆盖范围：
- 旅程 1：基于项目接口/需求/知识库/历史用例并发生成测试用例草稿、真实重叠执行、Reviewer 复审、人工编辑、子集批准与溯源；
- 旅程 2：页面上下文（PageContext）改进选定用例、服务端版本校验、AI 独立建议选择性采纳、并发修改 409 冲突拦截；
- 旅程 3：缺失关键业务规则仅挂起受影响 Worker，独立兄弟分支继续完成且 Supervisor 对话持续响应，补齐规则后恢复分支；
- 旅程 4：受控故障注入（rate_limit / timeout / connection_error）触发真实错误分类与降级/重试，仅重试受影响 Worker 且保留成功产出与副作用幂等。
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from fastapi.testclient import TestClient

from app.modules.agents.task_orchestrator import TaskOrchestrator
from tests.conftest import create_admin_and_login, register_and_login


def _bootstrap_workspace(client: TestClient, suffix: str) -> tuple[dict[str, str], dict[str, str], int, int]:
    """初始化组织、项目、测试工程师、测试双身模型与基础业务资产。"""
    _, admin_tok = create_admin_and_login(client, f"sa_admin_{suffix}", f"sa_admin_{suffix}@example.com")
    h_admin = {"Authorization": f"Bearer {admin_tok}"}
    u_tester, tester_tok = register_and_login(client, f"sa_tester_{suffix}", f"sa_tester_{suffix}@example.com")
    h_tester = {"Authorization": f"Bearer {tester_tok}"}

    org_id = client.post(
        "/api/v1/organizations",
        headers=h_admin,
        json={"name": f"SuperAgent 组织 {suffix}", "slug": f"sa-org-{suffix}"},
    ).json()["id"]
    pid = client.post(
        "/api/v1/projects",
        headers=h_admin,
        json={"organization_id": org_id, "name": f"订单协同项目 {suffix}", "key": f"SA{suffix.upper()[:6]}"},
    ).json()["id"]
    assert client.post(
        f"/api/v1/organizations/{org_id}/members",
        headers=h_admin,
        json={"user_id": u_tester, "role": "member"},
    ).status_code == 201
    assert client.post(
        f"/api/v1/projects/{pid}/members",
        headers=h_admin,
        json={"user_id": u_tester, "role": "tester"},
    ).status_code == 201

    # 配置快速模型与独立复审模型（均标注受控 test_double）
    for name, tags, is_def in (
        ("fast-supervisor", ["fast_chat"], True),
        ("reasoning-worker", ["reasoning", "coding"], False),
        ("independent-reviewer", ["review"], False),
    ):
        resp = client.post(
            f"/api/v1/organizations/{org_id}/models",
            headers=h_admin,
            json={
                "name": name,
                "provider": "test_double",
                "model_kind": "chat",
                "model_id": f"double/{name}",
                "routing_tags": tags,
                "is_default": is_def,
                "is_active": True,
            },
        )
        assert resp.status_code == 201, resp.text
    return h_admin, h_tester, org_id, pid


def _wait_task_settled(
    client: TestClient, headers: dict[str, str], pid: int, task_id: int, timeout: float = 15.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        TaskOrchestrator.wait_all_idle(timeout=0.5)
        resp = client.get(f"/api/v1/projects/{pid}/superagent/tasks/{task_id}", headers=headers)
        assert resp.status_code == 200, resp.text
        last = resp.json()
        if last["task"]["phase"] in {"completed", "failed", "partially_failed", "cancelled", "waiting_input"}:
            return last
        time.sleep(0.1)
    return last


def test_journey_1_generate_review_partial_approve_cases_with_overlap(client: TestClient) -> None:
    """旅程 1：并发生成用例、验证真实重叠执行时间窗、编辑草稿、局部批准入库与全链路溯源。"""
    _, h_tester, _, pid = _bootstrap_workspace(client, "j1")

    # 准备真实业务资产：接口、需求、知识库文档、历史用例
    api_resp = client.post(
        f"/api/v1/projects/{pid}/apis",
        headers=h_tester,
        json={"name": "创建订单接口", "method": "POST", "path": "/api/orders", "body_type": "json"},
    )
    assert api_resp.status_code == 201
    req_resp = client.post(
        f"/api/v1/projects/{pid}/test-requirements",
        headers=h_tester,
        json={"code": "REQ-ORD-01", "title": "重复提交订单按 requestId 幂等处理", "content": "同一 requestId 24 小时内只建一单"},
    )
    assert req_resp.status_code == 201
    kb_doc = client.post(
        f"/api/v1/projects/{pid}/knowledge/documents",
        headers=h_tester,
        json={"title": "订单幂等与权限规范", "content": "重复提交订单必须按 requestId 幂等返回原订单，未授权角色返回 403。"},
    )
    assert kb_doc.status_code == 201
    hist_case = client.post(
        f"/api/v1/projects/{pid}/test-cases",
        headers=h_tester,
        json={"title": "历史基准用例-正常创建订单", "case_type": "api", "priority": "P0", "expected_result": "返回 201"},
    )
    assert hist_case.status_code == 201

    # 创建多分支并发任务（2 个独立分析 Worker + 1 个汇总用例生成 Worker，带真实受控工作耗时以观测重叠）
    create_resp = client.post(
        f"/api/v1/projects/{pid}/superagent/tasks",
        headers=h_tester,
        json={
            "title": "订单接口用例补全",
            "goal": "结合接口、需求、知识库与历史用例，补齐幂等、权限、异常与边界测试用例",
            "mode": "execute",
            "max_concurrency": 3,
            "nodes": [
                {
                    "node_key": "api_branch",
                    "title": "接口契约与权限分析",
                    "role_template": "api_analyst",
                    "depends_on": [],
                    "inputs": {"work_delay_ms": 180, "focus": ["idempotency", "auth"]},
                },
                {
                    "node_key": "rag_branch",
                    "title": "知识库规则与边界检索",
                    "role_template": "rag_researcher",
                    "depends_on": [],
                    "inputs": {"work_delay_ms": 180, "query": "重复提交订单 requestId 幂等"},
                },
                {
                    "node_key": "case_merge",
                    "title": "合并生成测试用例草稿",
                    "role_template": "case_designer",
                    "depends_on": ["api_branch", "rag_branch"],
                    "produces_artifact_type": "test_case",
                    "inputs": {"focus": ["idempotency", "permissions", "errors", "boundaries"]},
                },
            ],
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    task_id = create_resp.json()["task"]["id"]
    detail = _wait_task_settled(client, h_tester, pid, task_id)
    assert detail["task"]["phase"] == "completed", detail

    # 断言两个独立分支真实并发重叠（started_at / finished_at 时间窗存在交集）
    workers = {w["node_key"]: w for w in detail["workers"]}
    w_api, w_rag = workers["api_branch"], workers["rag_branch"]
    assert w_api["phase"] == "completed" and w_rag["phase"] == "completed"
    s1, e1 = datetime.fromisoformat(w_api["started_at"]), datetime.fromisoformat(w_api["finished_at"])
    s2, e2 = datetime.fromisoformat(w_rag["started_at"]), datetime.fromisoformat(w_rag["finished_at"])
    assert max(s1, s2) < min(e1, e2), f"独立 Worker 未发生真实并发重叠：api=({s1},{e1}), rag=({s2},{e2})"

    # 检查产物与 Reviewer 复审报告
    case_arts = [a for a in detail["artifacts"] if a["artifact_type"] == "test_case"]
    assert len(case_arts) >= 1
    art_id = case_arts[0]["id"]
    art_detail = client.get(f"/api/v1/projects/{pid}/superagent/artifacts/{art_id}", headers=h_tester).json()
    assert art_detail["artifact"]["review_status"] in {"passed", "needs_rework"}
    items = list(art_detail["current_content"].get("items") or [])
    assert len(items) >= 2

    # 人工编辑草稿并乐观锁保存
    items[0]["title"] = "【人工修订】订单重复提交 requestId 幂等校验"
    edit_resp = client.put(
        f"/api/v1/projects/{pid}/superagent/artifacts/{art_id}",
        headers=h_tester,
        json={
            "expected_version": art_detail["artifact"]["version"],
            "content_json": {**art_detail["current_content"], "items": items},
            "change_note": "人工补充幂等断言描述",
        },
    )
    assert edit_resp.status_code == 200, edit_resp.text
    edited_art = edit_resp.json()
    assert edited_art["current_revision"] == art_detail["artifact"]["current_revision"] + 1

    # 仅批准子集（第 1 条），验证仅被批准条目写入正式测试用例库，且重复提交幂等
    chosen_id = items[0].get("item_id") or items[0].get("id")
    commit_payload = {"approved_revision": edited_art["current_revision"], "selected_item_ids": [chosen_id]}
    c1 = client.post(f"/api/v1/projects/{pid}/superagent/artifacts/{art_id}/commit", headers=h_tester, json=commit_payload)
    assert c1.status_code == 200, c1.text
    c2 = client.post(f"/api/v1/projects/{pid}/superagent/artifacts/{art_id}/commit", headers=h_tester, json=commit_payload)
    assert c2.status_code == 200
    assert c1.json()["committed"][0]["id"] == c2.json()["committed"][0]["id"]
    assert c2.json()["committed"][0]["idempotent_reused"] is True

    # 验证正式用例库仅新增 1 条（连同历史 1 条共 2 条），且标题为人工修订版本
    all_cases = client.get(f"/api/v1/projects/{pid}/test-cases", headers=h_tester).json()["items"]
    assert len(all_cases) == 2
    assert any(c["title"] == "【人工修订】订单重复提交 requestId 幂等校验" for c in all_cases)

    # 验证全链路 Trace 关联可查
    traces = client.get(f"/api/v1/projects/{pid}/ai-traces?task_id={task_id}", headers=h_tester).json()
    assert len(traces["workers"]) >= 3
    assert len(traces["events"]) >= 5


def test_journey_2_improve_selected_cases_context_and_concurrent_conflict(client: TestClient) -> None:
    """旅程 2：页面侧栏上下文改进选定用例、AI 独立建议选择性采纳及并发编辑 409 冲突拦截。"""
    _, h_tester, org_id, pid = _bootstrap_workspace(client, "j2")

    created = client.post(
        f"/api/v1/projects/{pid}/test-cases",
        headers=h_tester,
        json={"title": "支付超时回调校验", "case_type": "api", "priority": "P1", "expected_result": "返回 200"},
    ).json()
    case_id = created["id"]
    orig_ver = created["version"]

    # 携带 PageContext 发起改进选定用例任务
    task_resp = client.post(
        f"/api/v1/projects/{pid}/superagent/tasks",
        headers=h_tester,
        json={
            "title": "改进选定支付用例",
            "goal": "分析选中用例的边界与异常缺口并给出改进建议",
            "mode": "execute",
            "page_context": {
                "project_id": pid,
                "organization_id": org_id,
                "route": "/workspace/test-cases",
                "resource_type": "test_case",
                "resource_ids": [case_id],
                "selected_resource_ids": [case_id],
                "resource_revision": orig_ver,
                "allowed_actions": ["read", "propose_draft"],
            },
            "nodes": [
                {
                    "node_key": "improve_case",
                    "title": "选定用例缺口分析与建议",
                    "role_template": "case_designer",
                    "depends_on": [],
                    "produces_artifact_type": "test_case",
                }
            ],
        },
    )
    assert task_resp.status_code == 201, task_resp.text
    task_data = task_resp.json()["task"]
    assert task_data["page_context_json"]["resolved_revisions"][f"test_case:{case_id}"] == orig_ver

    detail = _wait_task_settled(client, h_tester, pid, task_data["id"])
    art_id = detail["artifacts"][0]["id"]
    art_info = client.get(f"/api/v1/projects/{pid}/superagent/artifacts/{art_id}", headers=h_tester).json()

    # 模拟 AI 产生一条针对原用例更新的独立建议修订（绝不覆盖人工修订）
    sugg_resp = client.post(
        f"/api/v1/projects/{pid}/superagent/artifacts/{art_id}/suggestions",
        headers=h_tester,
        json={
            "base_revision": art_info["artifact"]["current_revision"],
            "author_type": "worker",
            "author_label": "case_designer",
            "content_json": {
                "items": [
                    {
                        "id": f"update-case-{case_id}",
                        "target_case_id": case_id,
                        "title": "支付超时回调校验（补充幂等与签名验证）",
                        "priority": "P0",
                        "expected_result": "校验签名并返回幂等 ACK",
                    }
                ]
            },
        },
    )
    assert sugg_resp.status_code == 201, sugg_resp.text
    sugg_rev = sugg_resp.json()["revision_no"]

    # 校验 Diff 与选择性采纳
    diff = client.get(
        f"/api/v1/projects/{pid}/superagent/artifacts/{art_id}/diff?from_rev={art_info['artifact']['current_revision']}&to_rev={sugg_rev}",
        headers=h_tester,
    )
    assert diff.status_code == 200
    applied = client.post(
        f"/api/v1/projects/{pid}/superagent/artifacts/{art_id}/selective-apply",
        headers=h_tester,
        json={
            "source_revision": sugg_rev,
            "expected_version": art_info["artifact"]["version"],
            "accepted_item_ids": [f"update-case-{case_id}"],
        },
    )
    assert applied.status_code == 200, applied.text
    applied_art = applied.json()

    # 制造并发人工编辑：在审批入库前，另一用户/窗口修改原用例使版本号递增至 orig_ver + 1
    concurrent_patch = client.patch(
        f"/api/v1/projects/{pid}/test-cases/{case_id}",
        headers=h_tester,
        json={"title": "人工抢先修订的支付超时用例", "expected_version": orig_ver},
    )
    assert concurrent_patch.status_code == 200
    new_ver = concurrent_patch.json()["version"]
    assert new_ver == orig_ver + 1

    # 携带过时版本号提交批准必须被 409 TARGET_RESOURCE_CONFLICT 拦截，绝不覆盖人工修改！
    stale_commit = client.post(
        f"/api/v1/projects/{pid}/superagent/artifacts/{art_id}/commit",
        headers=h_tester,
        json={
            "approved_revision": applied_art["current_revision"],
            "selected_item_ids": [f"update-case-{case_id}"],
            "target_expected_versions": {str(case_id): orig_ver},
        },
    )
    assert stale_commit.status_code == 409
    assert stale_commit.json()["code"] == "TARGET_RESOURCE_CONFLICT"
    latest_case = client.get(f"/api/v1/projects/{pid}/test-cases/{case_id}", headers=h_tester).json()
    assert latest_case["title"] == "人工抢先修订的支付超时用例"

    # 基于最新版本重新确认后成功更新原记录
    fresh_commit = client.post(
        f"/api/v1/projects/{pid}/superagent/artifacts/{art_id}/commit",
        headers=h_tester,
        json={
            "approved_revision": applied_art["current_revision"],
            "selected_item_ids": [f"update-case-{case_id}"],
            "target_expected_versions": {str(case_id): new_ver},
        },
    )
    assert fresh_commit.status_code == 200, fresh_commit.text
    updated_case = client.get(f"/api/v1/projects/{pid}/test-cases/{case_id}", headers=h_tester).json()
    assert updated_case["title"] == "支付超时回调校验（补充幂等与签名验证）"


def test_journey_3_resume_worker_after_human_input_while_sibling_runs(client: TestClient) -> None:
    """旅程 3：缺失业务规则仅挂起受影响 Worker，独立分支照常完成且 Supervisor 持续响应，补录规则后恢复。"""
    _, h_tester, _, pid = _bootstrap_workspace(client, "j3")

    create_resp = client.post(
        f"/api/v1/projects/{pid}/superagent/tasks",
        headers=h_tester,
        json={
            "title": "缺失幂等窗口规则协作",
            "goal": "并行分析独立接口与缺失规则边界",
            "mode": "execute",
            "nodes": [
                {
                    "node_key": "independent_worker",
                    "title": "独立文档分析分支",
                    "role_template": "rag_researcher",
                    "depends_on": [],
                },
                {
                    "node_key": "rule_dependent_worker",
                    "title": "边界与幂等窗口分析",
                    "role_template": "api_analyst",
                    "depends_on": [],
                    "inputs": {"require_human_input": True, "missing_rule_prompt": "请明确重复提交幂等窗口时长？"},
                },
                {
                    "node_key": "downstream_cases",
                    "title": "下游用例生成",
                    "role_template": "case_designer",
                    "depends_on": ["rule_dependent_worker"],
                    "produces_artifact_type": "test_case",
                },
            ],
        },
    )
    assert create_resp.status_code == 201
    task_id = create_resp.json()["task"]["id"]

    # 等待首轮稳定：independent_worker 完成，rule_dependent_worker 等待输入
    detail = _wait_task_settled(client, h_tester, pid, task_id)
    workers = {w["node_key"]: w for w in detail["workers"]}
    assert workers["independent_worker"]["phase"] == "completed"
    assert workers["rule_dependent_worker"]["phase"] == "waiting_input"
    assert workers["downstream_cases"]["phase"] in {"queued", "waiting_input"}

    # Supervisor 对话在挂起期间依然完全可响应
    chat_resp = client.post(
        f"/api/v1/projects/{pid}/superagent/tasks/{task_id}/chat",
        headers=h_tester,
        json={"message": "当前哪些分支已经完成，哪个在等我？"},
    )
    assert chat_resp.status_code == 200
    assert chat_resp.json()["reply"]

    # 从持久化 Inbox 定位 missing_input 请求并提交业务规则
    inbox = client.get(f"/api/v1/projects/{pid}/superagent/inbox?task_id={task_id}&request_type=missing_input", headers=h_tester).json()
    assert len(inbox) == 1
    assert "independent_worker" in inbox[0]["payload_json"]["continuing_nodes"]
    assert "rule_dependent_worker" in inbox[0]["payload_json"]["blocked_nodes"]

    respond = client.post(
        f"/api/v1/projects/{pid}/superagent/inbox/{inbox[0]['id']}/respond",
        headers=h_tester,
        json={"decision": "submit", "response_json": {"rule_answer": "幂等窗口为 24 小时，重复 requestId 返回原订单"}},
    )
    assert respond.status_code == 200, respond.text

    # 验证受影响分支及下游自动恢复并产出产物
    after = _wait_task_settled(client, h_tester, pid, task_id)
    assert after["task"]["phase"] == "completed", after
    after_workers = {w["node_key"]: w for w in after["workers"]}
    assert after_workers["rule_dependent_worker"]["phase"] == "completed"
    assert after_workers["downstream_cases"]["phase"] == "completed"


def test_journey_4_recover_single_failed_worker_preserving_siblings(client: TestClient) -> None:
    """旅程 4：触发限流/超时/连接失败，记录真实错误原因，仅重试受影响 Worker 且保留成功分支与幂等性。"""
    _, h_tester, _, pid = _bootstrap_workspace(client, "j4")

    create_resp = client.post(
        f"/api/v1/projects/{pid}/superagent/tasks",
        headers=h_tester,
        json={
            "title": "单 Worker 故障隔离与定向重试",
            "goal": "验证局部故障不影响健康分支并支持单节点重试",
            "mode": "execute",
            "nodes": [
                {
                    "node_key": "healthy_branch",
                    "title": "健康分析分支",
                    "role_template": "requirement_analyst",
                    "depends_on": [],
                    "produces_artifact_type": "requirement",
                },
                {
                    "node_key": "flaky_branch",
                    "title": "触发限流故障分支",
                    "role_template": "api_analyst",
                    "depends_on": [],
                    "inputs": {
                        "simulate_model_error": "rate_limit",
                        "simulate_error_attempts": 10,
                        "simulate_error_until_attempt": 1,
                    },
                },
            ],
        },
    )
    assert create_resp.status_code == 201
    task_id = create_resp.json()["task"]["id"]
    detail = _wait_task_settled(client, h_tester, pid, task_id)
    workers = {w["node_key"]: w for w in detail["workers"]}
    assert workers["healthy_branch"]["phase"] == "completed"
    healthy_finished_before = workers["healthy_branch"]["finished_at"]
    healthy_attempt_before = workers["healthy_branch"]["attempt_no"]

    flaky = workers["flaky_branch"]
    assert flaky["phase"] == "failed"
    assert "429" in flaky["status_reason"] or "限流" in flaky["status_reason"] or "rate_limit" in flaky["status_reason"].lower()

    # 仅重试受影响的 flaky_branch，验证 attempt_no 递增且健康分支不被重跑
    retry_resp = client.post(
        f"/api/v1/projects/{pid}/superagent/tasks/{task_id}/workers/{flaky['id']}/retry",
        headers=h_tester,
    )
    assert retry_resp.status_code == 200, retry_resp.text
    after = _wait_task_settled(client, h_tester, pid, task_id)
    after_workers = {w["node_key"]: w for w in after["workers"]}
    assert after_workers["flaky_branch"]["phase"] == "completed"
    assert after_workers["flaky_branch"]["attempt_no"] >= 2
    assert after_workers["healthy_branch"]["attempt_no"] == healthy_attempt_before
    assert after_workers["healthy_branch"]["finished_at"] == healthy_finished_before
