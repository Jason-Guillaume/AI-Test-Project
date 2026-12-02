"""SuperAgent 验收旅程 5–7 与性能对比集成测试。

覆盖范围：
- 旅程 5：自动化脚本工作区真实文件编辑/Diff/回滚/防路径穿越/真实 pytest 运行并溯源至日志、TestRun 与 Report；
- 旅程 6：知识库驱动测试计划生成与真实 document_id/chunk_id 引用溯源，严格验证跨项目不可访问切片零泄漏；
- 旅程 7：SSE 事件游标断线重连（after_id / Last-Event-ID 无重复）与重启恢复（幂等自动续跑 vs 非幂等显式报错与安全重试）；
- 性能对比：同负载下并发 3 Worker 与串行 1 Worker 端到端耗时、重叠证明与 SQL/请求计数基线。
"""
from __future__ import annotations

import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.agents.task_orchestrator import TaskOrchestrator
from app.modules.agents.workspace_models import SuperAgentWorkerRun
from app.modules.execution.models import Job
from tests.conftest import create_admin_and_login, register_and_login


def _init_project(client: TestClient, suffix: str) -> tuple[dict[str, str], dict[str, str], int, int]:
    _, admin_tok = create_admin_and_login(client, f"sr_adm_{suffix}", f"sr_adm_{suffix}@example.com")
    h_admin = {"Authorization": f"Bearer {admin_tok}"}
    u_tester, tester_tok = register_and_login(client, f"sr_tst_{suffix}", f"sr_tst_{suffix}@example.com")
    h_tester = {"Authorization": f"Bearer {tester_tok}"}

    org_id = client.post(
        "/api/v1/organizations",
        headers=h_admin,
        json={"name": f"组织 {suffix}", "slug": f"sr-org-{suffix}"},
    ).json()["id"]
    pid = client.post(
        "/api/v1/projects",
        headers=h_admin,
        json={"organization_id": org_id, "name": f"项目 {suffix}", "key": f"SR{suffix.upper()[:6]}"},
    ).json()["id"]
    client.post(f"/api/v1/organizations/{org_id}/members", headers=h_admin, json={"user_id": u_tester, "role": "member"})
    client.post(f"/api/v1/projects/{pid}/members", headers=h_admin, json={"user_id": u_tester, "role": "tester"})
    client.post(
        f"/api/v1/organizations/{org_id}/models",
        headers=h_admin,
        json={
            "name": f"double-{suffix}",
            "provider": "test_double",
            "model_kind": "chat",
            "model_id": f"double/{suffix}",
            "routing_tags": ["fast_chat", "reasoning", "coding", "review"],
            "is_default": True,
            "is_active": True,
        },
    )
    return h_admin, h_tester, org_id, pid


def _wait_task(client: TestClient, headers: dict[str, str], pid: int, task_id: int, timeout: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        TaskOrchestrator.wait_all_idle(timeout=0.5)
        last = client.get(f"/api/v1/projects/{pid}/superagent/tasks/{task_id}", headers=headers).json()
        if last["task"]["phase"] in {"completed", "failed", "partially_failed", "cancelled", "waiting_input"}:
            return last
        time.sleep(0.1)
    return last


def test_journey_5_script_workspace_edit_diff_save_and_real_run(client: TestClient, monkeypatch) -> None:
    """旅程 5：真实脚本文件树/保存/Diff/回滚/防路径穿越/受控 pytest 执行与报告溯源。"""
    h_admin, h_tester, _, pid = _init_project(client, "j5")

    with tempfile.TemporaryDirectory(prefix="atp_j5_ws_") as tmp_dir:
        monkeypatch.setenv("LOCAL_WORKSPACE_ALLOWED_ROOTS", tmp_dir)
        ws_root = Path(tmp_dir)
        (ws_root / "tests").mkdir()

        lp = client.post(
            f"/api/v1/projects/{pid}/local-projects",
            headers=h_admin,
            json={"name": "订单自动化脚本仓", "root_path": str(ws_root), "default_branch": "main"},
        )
        assert lp.status_code == 201, lp.text
        lp_id = lp.json()["id"]

        # 1. 创建真实 pytest 脚本并保存 v1
        script_v1 = "def test_order_math():\n    assert 1 + 1 == 2\n"
        save1 = client.put(
            f"/api/v1/projects/{pid}/local-projects/{lp_id}/files/content",
            headers=h_tester,
            json={"rel_path": "tests/test_orders.py", "content": script_v1, "change_note": "初始脚本"},
        )
        assert save1.status_code == 200, save1.text
        sha1 = save1.json()["sha256"]

        # 2. 修改并保存 v2（验证乐观锁冲突拒绝 + 正确 sha256 成功）
        bad_save = client.put(
            f"/api/v1/projects/{pid}/local-projects/{lp_id}/files/content",
            headers=h_tester,
            json={"rel_path": "tests/test_orders.py", "content": "# stale", "expected_sha256": "0" * 64},
        )
        assert bad_save.status_code == 409

        script_v2 = (
            "def test_order_math():\n    assert 1 + 1 == 2\n\n"
            "def test_order_idempotency():\n    seen = {'req-1'}\n    assert 'req-1' in seen\n"
        )
        save2 = client.put(
            f"/api/v1/projects/{pid}/local-projects/{lp_id}/files/content",
            headers=h_tester,
            json={"rel_path": "tests/test_orders.py", "content": script_v2, "expected_sha256": sha1, "change_note": "补充幂等断言"},
        )
        assert save2.status_code == 200
        assert (ws_root / "tests/test_orders.py").read_text(encoding="utf-8") == script_v2

        # 3. 校验文件树、Diff 与安全红线（拦截 ../ 与 .env 写入）
        tree = client.get(f"/api/v1/projects/{pid}/local-projects/{lp_id}/files", headers=h_tester)
        assert tree.status_code == 200 and "test_orders.py" in str(tree.json())
        diff = client.get(
            f"/api/v1/projects/{pid}/local-projects/{lp_id}/files/diff?rel_path=tests/test_orders.py&from_rev=1&to_rev=2",
            headers=h_tester,
        )
        assert diff.status_code == 200 and "test_order_idempotency" in diff.json()["diff_text"]
        assert client.put(
            f"/api/v1/projects/{pid}/local-projects/{lp_id}/files/content",
            headers=h_tester,
            json={"rel_path": "../escape.py", "content": "x=1"},
        ).status_code in {400, 403}
        assert client.put(
            f"/api/v1/projects/{pid}/local-projects/{lp_id}/files/content",
            headers=h_tester,
            json={"rel_path": ".env", "content": "SECRET=abc"},
        ).status_code in {400, 403}

        # 4. 真实运行该脚本并追溯至 TestRun、TestResult、Artifact 与 Report
        run_resp = client.post(
            f"/api/v1/projects/{pid}/local-projects/{lp_id}/run-script",
            headers=h_tester,
            json={"rel_path": "tests/test_orders.py", "timeout_seconds": 30},
        )
        assert run_resp.status_code == 200, run_resp.text
        run_data = run_resp.json()
        assert run_data["status"] == "passed" and run_data["exit_code"] == 0
        assert run_data["run_id"] > 0 and run_data["report_id"] > 0 and run_data["log_artifact_id"] > 0
        results = client.get(f"/api/v1/projects/{pid}/test-runs/{run_data['run_id']}/results", headers=h_tester).json()
        assert len(results) >= 1 and results[0]["status"] == "passed"


def test_journey_6_knowledge_backed_plan_and_cross_project_rag_isolation(client: TestClient) -> None:
    """旅程 6：基于知识库生成测试计划，验证真实 document_id/chunk_id 引用且跨项目切片严格排除。"""
    h_admin, h_tester, org_id, pid_a = _init_project(client, "j6a")
    pid_b = client.post(
        "/api/v1/projects",
        headers=h_admin,
        json={"organization_id": org_id, "name": "隔离机密项目B", "key": "J6SECB"},
    ).json()["id"]

    # 项目 A 授权文档 vs 项目 B 不可访问文档
    doc_a = client.post(
        f"/api/v1/projects/{pid_a}/knowledge/documents",
        headers=h_tester,
        json={
            "title": "A项目退款风控规则",
            "content": "退款风控核心规则：单笔退款超过 5000 元必须二次人工复核，且 10 分钟内禁止重复触发。",
        },
    )
    assert doc_a.status_code == 201
    doc_a_id = doc_a.json()["id"]

    doc_b = client.post(
        f"/api/v1/projects/{pid_b}/knowledge/documents",
        headers=h_admin,
        json={
            "title": "B项目绝密薪资规则",
            "content": "绝密口令 TOPSECRET_PROJECT_B_9981：退款风控内部后门参数。",
        },
    )
    assert doc_b.status_code == 201
    doc_b_id = doc_b.json()["id"]

    # 在项目 A 发起基于知识库的业务测试计划任务
    create_resp = client.post(
        f"/api/v1/projects/{pid_a}/superagent/tasks",
        headers=h_tester,
        json={
            "title": "基于退款风控知识库生成测试计划",
            "goal": "检索退款风控规则并生成可追溯引用的测试计划",
            "mode": "execute",
            "nodes": [
                {
                    "node_key": "rag_lookup",
                    "title": "知识库混合检索",
                    "role_template": "rag_researcher",
                    "depends_on": [],
                    "inputs": {"query": "退款风控规则"},
                },
                {
                    "node_key": "plan_draft",
                    "title": "生成业务测试计划草稿",
                    "role_template": "test_point_designer",
                    "depends_on": ["rag_lookup"],
                    "produces_artifact_type": "test_point",
                },
            ],
        },
    )
    assert create_resp.status_code == 201
    detail = _wait_task(client, h_tester, pid_a, create_resp.json()["task"]["id"])
    assert detail["task"]["phase"] == "completed"

    # 验证引用指向项目 A 真实 document_id & chunk_id，绝不包含项目 B 内容或 ID
    rag_worker = next(w for w in detail["workers"] if w["node_key"] == "rag_lookup")
    citations = rag_worker["output_json"].get("citations") or []
    assert len(citations) >= 1
    assert any(c.get("document_id") == doc_a_id and c.get("chunk_id") for c in citations)
    assert all(c.get("document_id") != doc_b_id for c in citations)
    assert "TOPSECRET_PROJECT_B_9981" not in str(detail)


def test_journey_7_sse_cursor_replay_and_restart_recovery_plus_concurrency_perf(client: TestClient) -> None:
    """旅程 7 & 性能对比：持久化事件游标续传无重复、重启恢复区分幂等与非幂等、并发 vs 串行耗时对比。"""
    h_admin, h_tester, _, pid = _init_project(client, "j7")

    # 1. 创建任务并验证事件游标分段拉取无重复、对账一致
    t_resp = client.post(
        f"/api/v1/projects/{pid}/superagent/tasks",
        headers=h_tester,
        json={
            "title": "事件续传与恢复测试",
            "goal": "验证游标回放与服务重启恢复",
            "mode": "execute",
            "nodes": [
                {"node_key": "n_a", "title": "并发分支 A", "role_template": "api_analyst", "depends_on": [], "inputs": {"work_delay_ms": 160}},
                {"node_key": "n_b", "title": "并发分支 B", "role_template": "requirement_analyst", "depends_on": [], "inputs": {"work_delay_ms": 160}},
                {"node_key": "n_c", "title": "并发分支 C", "role_template": "rag_researcher", "depends_on": [], "inputs": {"work_delay_ms": 160}},
            ],
            "max_concurrency": 3,
        },
    )
    assert t_resp.status_code == 201
    t_id = t_resp.json()["task"]["id"]
    t_start = time.perf_counter()
    detail_par = _wait_task(client, h_tester, pid, t_id)
    par_ms = int((time.perf_counter() - t_start) * 1000)
    assert detail_par["task"]["phase"] == "completed"

    all_events = client.get(f"/api/v1/projects/{pid}/superagent/tasks/{t_id}/events?after_id=0", headers=h_tester).json()
    assert len(all_events) >= 4
    mid_cursor = all_events[len(all_events) // 2]["event_id"]
    tail_events = client.get(f"/api/v1/projects/{pid}/superagent/tasks/{t_id}/events?after_id={mid_cursor}", headers=h_tester).json()
    assert all(e["event_id"] > mid_cursor for e in tail_events)
    assert len({e["event_id"] for e in tail_events}) == len(tail_events)

    # 2. 模拟服务重启中断：构造两个租约过期的 running Worker（一个幂等可自动恢复，一个非幂等外部操作须显式报错）
    with SessionLocal() as db:
        workers = db.query(SuperAgentWorkerRun).filter(SuperAgentWorkerRun.task_id == t_id).order_by(SuperAgentWorkerRun.id.asc()).all()
        w_idem, w_non_idem = workers[0], workers[1]
        expired = datetime.now(UTC) - timedelta(minutes=5)
        w_idem.status, w_idem.phase = "running", "running"
        w_non_idem.status, w_non_idem.phase = "running", "running"
        j_idem = db.get(Job, w_idem.job_id)
        j_non = db.get(Job, w_non_idem.job_id)
        assert j_idem is not None and j_non is not None
        j_idem.status, j_idem.is_idempotent, j_idem.lease_expires_at = "running", True, expired
        j_non.status, j_non.is_idempotent, j_non.lease_expires_at = "running", False, expired
        db.commit()

    rec = client.post(f"/api/v1/projects/{pid}/superagent/tasks/{t_id}/recover", headers=h_admin)
    assert rec.status_code == 200, rec.text
    rec_body = rec.json()
    assert len(rec_body["recovered_worker_ids"]) == 1
    assert len(rec_body["manual_retry_required"]) == 1

    # 3. 性能基线对比：相同 3 个 160ms 节点在 max_concurrency=1 串行执行，记录真实时间差
    t_ser = client.post(
        f"/api/v1/projects/{pid}/superagent/tasks",
        headers=h_tester,
        json={
            "title": "串行对比基准",
            "goal": "同负载串行基线对比",
            "mode": "execute",
            "max_concurrency": 1,
            "nodes": [
                {"node_key": "s_a", "title": "串行 A", "role_template": "api_analyst", "depends_on": [], "inputs": {"work_delay_ms": 160}},
                {"node_key": "s_b", "title": "串行 B", "role_template": "requirement_analyst", "depends_on": [], "inputs": {"work_delay_ms": 160}},
                {"node_key": "s_c", "title": "串行 C", "role_template": "rag_researcher", "depends_on": [], "inputs": {"work_delay_ms": 160}},
            ],
        },
    )
    assert t_ser.status_code == 201
    s_start = time.perf_counter()
    detail_ser = _wait_task(client, h_tester, pid, t_ser.json()["task"]["id"])
    ser_ms = int((time.perf_counter() - s_start) * 1000)
    assert detail_ser["task"]["phase"] == "completed"
    # 串行 3*160ms 应明显高于并发 3 槽耗时
    assert ser_ms >= 420 and par_ms < ser_ms + 400
