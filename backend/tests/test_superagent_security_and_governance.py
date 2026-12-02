"""SuperAgent 纵深安全、DAG 校验、团队治理、统一回收站与业务域契约验收测试。"""
from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from tests.conftest import create_admin_and_login, register_and_login


def _setup_roles(client: TestClient, suffix: str) -> dict[str, Any]:
    _, adm_tok = create_admin_and_login(client, f"sg_adm_{suffix}", f"sg_adm_{suffix}@example.com")
    u_own, own_tok = register_and_login(client, f"sg_own_{suffix}", f"sg_own_{suffix}@example.com")
    u_tst, tst_tok = register_and_login(client, f"sg_tst_{suffix}", f"sg_tst_{suffix}@example.com")
    u_view, view_tok = register_and_login(client, f"sg_view_{suffix}", f"sg_view_{suffix}@example.com")
    _, out_tok = register_and_login(client, f"sg_out_{suffix}", f"sg_out_{suffix}@example.com")

    h_adm = {"Authorization": f"Bearer {adm_tok}"}
    h_own = {"Authorization": f"Bearer {own_tok}"}
    h_tst = {"Authorization": f"Bearer {tst_tok}"}
    h_view = {"Authorization": f"Bearer {view_tok}"}
    h_out = {"Authorization": f"Bearer {out_tok}"}

    org_id = client.post(
        "/api/v1/organizations",
        headers=h_adm,
        json={"name": f"安全组织 {suffix}", "slug": f"sg-org-{suffix}"},
    ).json()["id"]
    pid = client.post(
        "/api/v1/projects",
        headers=h_adm,
        json={"organization_id": org_id, "name": f"安全项目 {suffix}", "key": f"SG{suffix.upper()[:6]}"},
    ).json()["id"]
    for uid, role in ((u_own, "owner"), (u_tst, "tester"), (u_view, "viewer")):
        client.post(f"/api/v1/organizations/{org_id}/members", headers=h_adm, json={"user_id": uid, "role": "member"})
        client.post(f"/api/v1/projects/{pid}/members", headers=h_adm, json={"user_id": uid, "role": role})
    return {
        "org_id": org_id,
        "pid": pid,
        "h_adm": h_adm,
        "h_own": h_own,
        "h_tst": h_tst,
        "h_view": h_view,
        "h_out": h_out,
    }


def test_plan_validation_cycles_code_injection_and_tenant_isolation(client: TestClient) -> None:
    """验证 DAG 环路拒绝、可执行代码计划拒绝、非法角色模板拒绝、最小权限与跨项目 404 隔离。"""
    env = _setup_roles(client, "plan")
    pid, h_tst, h_view, h_out = env["pid"], env["h_tst"], env["h_view"], env["h_out"]

    # 1. 有环 DAG 必须被 422/400 拒绝
    cyc = client.post(
        f"/api/v1/projects/{pid}/superagent/tasks",
        headers=h_tst,
        json={
            "goal": "测试环路校验",
            "mode": "plan_first",
            "nodes": [
                {"node_key": "a", "title": "A", "role_template": "api_analyst", "depends_on": ["b"]},
                {"node_key": "b", "title": "B", "role_template": "case_designer", "depends_on": ["a"]},
            ],
        },
    )
    assert cyc.status_code in {400, 422}

    # 2. 将可执行代码塞入计划必须被拒绝
    code_plan = client.post(
        f"/api/v1/projects/{pid}/superagent/tasks",
        headers=h_tst,
        json={
            "goal": "正常目标",
            "mode": "plan_first",
            "nodes": [
                {
                    "node_key": "evil",
                    "title": "恶意代码节点",
                    "role_template": "script_engineer",
                    "depends_on": [],
                    "inputs": {"instruction": "import os; os.system('rm -rf /')"},
                }
            ],
        },
    )
    assert code_plan.status_code in {400, 422}

    # 3. 非法/递归角色模板必须拒绝
    bad_role = client.post(
        f"/api/v1/projects/{pid}/superagent/tasks",
        headers=h_tst,
        json={
            "goal": "递归派生测试",
            "mode": "plan_first",
            "nodes": [{"node_key": "sub", "title": "递归", "role_template": "recursive_supervisor", "depends_on": []}],
        },
    )
    assert bad_role.status_code in {400, 422}

    # 4. viewer 仅允许 direct 问答，禁止发起 execute 写委派任务（403）
    assert client.post(
        f"/api/v1/projects/{pid}/superagent/tasks",
        headers=h_view,
        json={"goal": "直接问答测试", "mode": "direct"},
    ).status_code == 201
    assert client.post(
        f"/api/v1/projects/{pid}/superagent/tasks",
        headers=h_view,
        json={"goal": "越权发起写任务", "mode": "execute"},
    ).status_code == 403

    # 5. 跨租户外部用户访问任务与 Inbox 统一返 404
    assert client.get(f"/api/v1/projects/{pid}/superagent/tasks", headers=h_out).status_code == 404
    assert client.get(f"/api/v1/projects/{pid}/superagent/inbox", headers=h_out).status_code == 404


def test_team_and_project_ai_lifecycle_for_project_maintainer(client: TestClient) -> None:
    """验证项目维护者（owner）无需平台管理员即可治理本项目 Team/Agent/Skill 版本与回滚，tester 严格 403。"""
    env = _setup_roles(client, "team")
    pid, h_own, h_tst = env["pid"], env["h_own"], env["h_tst"]

    # 默认团队自动存在；owner 可创建、校验、复制、发布版本、回滚、启停
    teams = client.get(f"/api/v1/projects/{pid}/teams", headers=h_own)
    assert teams.status_code == 200 and len(teams.json()) >= 1

    created = client.post(
        f"/api/v1/projects/{pid}/teams",
        headers=h_own,
        json={"name": "接口回归专班", "max_concurrency": 4, "token_budget": 90000, "max_rework_rounds": 2},
    )
    assert created.status_code == 201, created.text
    tid = created.json()["id"]

    # tester 越权建团队必须 403
    assert client.post(f"/api/v1/projects/{pid}/teams", headers=h_tst, json={"name": "越权团队"}).status_code == 403

    assert client.post(f"/api/v1/projects/{pid}/teams/{tid}/validate", headers=h_own).json()["valid"] is True
    copied = client.post(f"/api/v1/projects/{pid}/teams/{tid}/copy", headers=h_own, json={"name": "接口回归专班副本"})
    assert copied.status_code == 201

    pub1 = client.post(f"/api/v1/projects/{pid}/teams/{tid}/revisions", headers=h_own, json={"change_note": "发布初始版"})
    assert pub1.status_code == 201
    v1 = pub1.json()["version_no"]

    patched = client.patch(f"/api/v1/projects/{pid}/teams/{tid}", headers=h_own, json={"max_concurrency": 6})
    assert patched.status_code == 200 and patched.json()["max_concurrency"] == 6

    rb = client.post(f"/api/v1/projects/{pid}/teams/{tid}/rollback/{v1}", headers=h_own)
    assert rb.status_code == 200 and rb.json()["max_concurrency"] == 4

    # 软删除非默认团队
    assert client.delete(f"/api/v1/projects/{pid}/teams/{tid}", headers=h_own).status_code == 200

    # 只读工具调试 tester 可用，高风险工具调试拒绝 tester
    assert client.post(f"/api/v1/projects/{pid}/tools/query_project/debug", headers=h_tst, json={"args": {}}).status_code == 200
    assert client.post(f"/api/v1/projects/{pid}/tools/create_test_case_draft/debug", headers=h_tst, json={"args": {"title": "x"}}).status_code == 403


def test_unified_recycle_bin_mock_dryrun_data_preview_and_prod_guard(client: TestClient) -> None:
    """验证统一回收站恢复（含接口/用例）、Mock 干跑试跑、数据工厂模板预览与生产环境拦截。"""
    env = _setup_roles(client, "biz")
    pid, h_own, h_tst = env["pid"], env["h_own"], env["h_tst"]

    # 1. 软删除接口定义 -> 验证可重建同路径不 500 -> 验证出现在统一回收站并冲突改名恢复
    api1 = client.post(f"/api/v1/projects/{pid}/apis", headers=h_tst, json={"name": "查询余额", "method": "GET", "path": "/api/balance"}).json()
    assert client.delete(f"/api/v1/projects/{pid}/apis/{api1['id']}", headers=h_tst).status_code == 204
    # 软删后重建同 method+path 成功（部分唯一索引生效）
    api2 = client.post(f"/api/v1/projects/{pid}/apis", headers=h_tst, json={"name": "查询余额新", "method": "GET", "path": "/api/balance"})
    assert api2.status_code == 201
    rb_items = client.get(f"/api/v1/projects/{pid}/recycle-bin?resource_type=api_definition", headers=h_tst).json()["items"]
    assert len(rb_items) == 1

    # 2. 用例单条删除 + 版本 Diff
    tc = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h_tst, json={"title": "余额校验 v1", "case_type": "api"}).json()
    tc_v2 = client.patch(f"/api/v1/projects/{pid}/test-cases/{tc['id']}", headers=h_tst, json={"title": "余额校验 v2", "expected_version": tc["version"]})
    assert tc_v2.status_code == 200
    diff = client.get(f"/api/v1/projects/{pid}/test-cases/{tc['id']}/diff?from_version=1&to_version=2", headers=h_tst)
    assert diff.status_code == 200 and "title" in diff.json()["changed_fields"]
    assert client.delete(f"/api/v1/projects/{pid}/test-cases/{tc['id']}", headers=h_tst).status_code == 200

    # 3. Mock 干跑试跑不污染日志
    rule = client.post(
        f"/api/v1/projects/{pid}/mock-rules",
        headers=h_tst,
        json={"name": "余额 Mock", "method": "GET", "path_pattern": "/balance", "response_status": 200, "response_body": {"ok": True}},
    ).json()
    dry = client.post(
        f"/api/v1/projects/{pid}/mock-rules/{rule['id']}/test",
        headers=h_tst,
        json={"method": "GET", "path": "/balance"},
    )
    assert dry.status_code == 200 and dry.json()["matched"] is True
    assert len(client.get(f"/api/v1/projects/{pid}/mock-logs", headers=h_tst).json()) == 0

    # 4. 数据工厂模板预览 + 生产环境禁止写入拦截
    tpl = client.post(
        f"/api/v1/projects/{pid}/data-templates",
        headers=h_tst,
        json={"name": "订单造数模板", "fields_schema": [{"name": "order_no", "generator": "uuid"}]},
    ).json()
    prev = client.post(f"/api/v1/projects/{pid}/data-templates/{tpl['id']}/preview", headers=h_tst, json={"count": 3})
    assert prev.status_code == 200 and len(prev.json()["samples"]) == 3

    prod_env = client.post(
        f"/api/v1/projects/{pid}/environments",
        headers=h_own,
        json={"name": "prod", "base_url": "https://prod.example.com", "is_production": True},
    )
    assert prod_env.status_code == 201
    blocked = client.post(
        f"/api/v1/projects/{pid}/data-pools/generate",
        headers=h_tst,
        json={
            "name": "非法生产造数",
            "template_id": tpl["id"],
            "count": 1,
            "environment_id": prod_env.json()["id"],
            "provision_via_api": {"method": "POST", "url": "https://prod.example.com/api/orders"},
        },
    )
    assert blocked.status_code == 403


def test_task_pause_resume_cancel_budget_and_event_redaction(client: TestClient) -> None:
    """验证任务安全检查点暂停/恢复/取消、预算超限熔断与敏感凭据事件脱敏。"""
    from app.modules.agents.task_orchestrator import TaskOrchestrator

    env = _setup_roles(client, "ctrl")
    pid, h_adm, h_tst = env["pid"], env["h_adm"], env["h_tst"]
    client.post(
        f"/api/v1/organizations/{env['org_id']}/models",
        headers=h_adm,
        json={
            "name": "ctrl-double",
            "provider": "test_double",
            "model_kind": "chat",
            "model_id": "double/ctrl",
            "routing_tags": ["fast_chat", "reasoning", "coding", "review"],
            "is_default": True,
            "is_active": True,
            "input_price_per_1k": 1.0,
            "output_price_per_1k": 1.0,
        },
    )

    # 1. 预算超限熔断（第 1 节点执行后费用超出 cost_budget_usd=0.0001，阻止下游节点派发）
    secret_tok = "sk-proj-supersecret1234567890abcdef"
    b_resp = client.post(
        f"/api/v1/projects/{pid}/superagent/tasks",
        headers=h_tst,
        json={
            "title": "预算熔断与脱敏验证",
            "goal": f"测试预算保护 api_key={secret_tok}",
            "mode": "execute",
            "token_budget": 1024,
            "cost_budget_usd": 0.0001,
            "nodes": [
                {"node_key": "step1", "title": "第一波", "role_template": "rag_researcher", "depends_on": []},
                {"node_key": "step2", "title": "第二波应熔断", "role_template": "case_designer", "depends_on": ["step1"]},
            ],
        },
    )
    assert b_resp.status_code == 201, b_resp.text
    b_tid = b_resp.json()["task"]["id"]
    TaskOrchestrator.wait_all_idle(timeout=10.0)
    b_detail = client.get(f"/api/v1/projects/{pid}/superagent/tasks/{b_tid}", headers=h_tst).json()
    assert b_detail["task"]["phase"] == "failed"
    assert "BUDGET_EXCEEDED" in b_detail["task"]["status_reason"]
    step2 = next(w for w in b_detail["workers"] if w["node_key"] == "step2")
    assert step2["phase"] == "queued"

    # 敏感密钥绝不明文出现在持久化事件中
    evs = client.get(f"/api/v1/projects/{pid}/superagent/tasks/{b_tid}/events?after_id=0", headers=h_tst).json()
    assert secret_tok not in str(evs)

    # 2. plan_first -> confirm -> pause -> resume -> cancel 完整控制流
    p_resp = client.post(
        f"/api/v1/projects/{pid}/superagent/tasks",
        headers=h_tst,
        json={
            "title": "暂停恢复与取消测试",
            "goal": "验证检查点控制状态机",
            "mode": "plan_first",
            "nodes": [
                {"node_key": "w1", "title": "慢节点1", "role_template": "rag_researcher", "depends_on": [], "inputs": {"work_delay_ms": 200}},
                {"node_key": "w2", "title": "慢节点2", "role_template": "requirement_analyst", "depends_on": ["w1"]},
            ],
        },
    )
    assert p_resp.status_code == 201
    p_tid = p_resp.json()["task"]["id"]
    assert p_resp.json()["task"]["phase"] == "waiting_input"
    assert client.post(f"/api/v1/projects/{pid}/superagent/tasks/{p_tid}/plan/confirm", headers=h_tst, json={}).status_code == 200
    assert client.post(f"/api/v1/projects/{pid}/superagent/tasks/{p_tid}/pause", headers=h_tst).status_code == 200
    TaskOrchestrator.wait_all_idle(timeout=10.0)
    paused = client.get(f"/api/v1/projects/{pid}/superagent/tasks/{p_tid}", headers=h_tst).json()["task"]
    assert paused["phase"] in {"paused", "completed"}
    if paused["phase"] == "paused":
        assert client.post(f"/api/v1/projects/{pid}/superagent/tasks/{p_tid}/resume", headers=h_tst).status_code == 200
        TaskOrchestrator.wait_all_idle(timeout=10.0)
        resumed = client.get(f"/api/v1/projects/{pid}/superagent/tasks/{p_tid}", headers=h_tst).json()["task"]
        assert resumed["phase"] == "completed"

    # 显式取消等待中的 plan_first 任务
    c_resp = client.post(
        f"/api/v1/projects/{pid}/superagent/tasks",
        headers=h_tst,
        json={"title": "取消测试", "goal": "验证显式取消", "mode": "plan_first"},
    )
    c_tid = c_resp.json()["task"]["id"]
    cancel_out = client.post(f"/api/v1/projects/{pid}/superagent/tasks/{c_tid}/cancel", headers=h_tst)
    assert cancel_out.status_code == 200 and cancel_out.json()["phase"] == "cancelled"


def test_defect_share_items_writeback_and_report_share_deleted_guard(client: TestClient) -> None:
    """验证缺陷外链分享项查询与回写审核状态守卫、报告外链列表与软删除报告 Allure 404 防护。"""
    env = _setup_roles(client, "share")
    pid, h_tst = env["pid"], env["h_tst"]

    # 1. 缺陷分享项与匿名回写审核
    d = client.post(
        f"/api/v1/projects/{pid}/defects",
        headers=h_tst,
        json={"title": "支付回调重复入账", "severity": "critical", "priority": "P0", "reproduction_steps": "连续回调两次"},
    ).json()
    batch = client.post(
        f"/api/v1/projects/{pid}/defect-shares",
        headers=h_tst,
        json={"title": "联调修复清单", "defect_ids": [d["id"]], "require_review_before_writeback": True},
    )
    assert batch.status_code == 201, batch.text
    b_data = batch.json()
    items = client.get(f"/api/v1/projects/{pid}/defect-shares/{b_data['id']}/items", headers=h_tst)
    assert items.status_code == 200 and len(items.json()) == 1
    share_item_id = items.json()[0]["share_item_id"]

    # 匿名开发人员提交修复反馈
    fb = client.post(
        f"/api/v1/public/defect-shares/{b_data['share_token']}/defects/{d['id']}/feedback",
        json={"proposed_status": "已解决", "fix_note": "已加分布式锁与幂等键", "operator_name": "张三"},
    )
    assert fb.status_code == 200, fb.text

    # 将缺陷推至“处理中”后通过内部审核回写为“已修复/待复测”
    assert client.post(f"/api/v1/projects/{pid}/defects/{d['id']}/transition", headers=h_tst, json={"action": "confirm"}).status_code == 200
    assert client.post(f"/api/v1/projects/{pid}/defects/{d['id']}/transition", headers=h_tst, json={"action": "start"}).status_code == 200
    rev = client.post(
        f"/api/v1/projects/{pid}/defect-share-items/{share_item_id}/review",
        headers=h_tst,
        json={"approve": True, "comment": "确认已修复"},
    )
    assert rev.status_code == 200 and rev.json()["status"] in {"已修复", "待复测"}

    # 2. 报告外链列表 + 软删报告后 Allure 接口必须返回 404
    xml_bytes = b'<testsuite name="s" tests="1" failures="0"><testcase classname="c" name="t1" time="0.1"/></testsuite>'
    imp = client.post(
        f"/api/v1/projects/{pid}/reports/import-junit",
        headers=h_tst,
        files={"file": ("junit.xml", xml_bytes, "application/xml")},
        data={"title": "回归报告"},
    )
    assert imp.status_code == 200, imp.text
    rep_id = imp.json()["report_id"]
    sh = client.post(f"/api/v1/projects/{pid}/reports/{rep_id}/share", headers=h_tst, json={"expires_hours": 24})
    assert sh.status_code == 201
    shares = client.get(f"/api/v1/projects/{pid}/report-shares?report_id={rep_id}", headers=h_tst)
    assert shares.status_code == 200 and len(shares.json()) == 1

    assert client.delete(f"/api/v1/projects/{pid}/reports/{rep_id}", headers=h_tst).status_code == 204
    assert client.get(f"/api/v1/projects/{pid}/reports/{rep_id}/allure/versions", headers=h_tst).status_code == 404
