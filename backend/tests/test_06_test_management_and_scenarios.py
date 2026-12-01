"""测试管理、用例生成审核闭环与可编排业务场景全链路回归测试。

使用可控本地库存 HTTP 业务靶机与真实 PostgreSQL 测试库，覆盖：
1. 需求导入 -> 树形范围 -> 策略 -> 测试点生成草稿/审核/入库 -> 用例草稿/重复识别/审核/入库 -> 覆盖率追踪；
2. 真实库存业务场景（创建商品 -> 入库 -> 查询库存 -> 条件分支出库 -> 校验 -> 数据清理），含失败停止与清理保障、版本快照、幂等防重复提交；
3. 套件树、用例编排、测试计划多维范围执行、历史运行与重跑失败用例；
4. 用例版本回滚、复制、批量操作、统一软删除回收站与资源恢复；
5. CSV / Excel / XMind 三格式导入预览、字段映射、重复识别、失败明细、部分成功策略与导出；
6. 跨项目隔离与 viewer/tester/owner RBAC 权限校验。
"""
from __future__ import annotations

import http.server
import io
import json
import threading
from typing import Any

from fastapi.testclient import TestClient

from tests.conftest import register_and_login


class _InventoryState:
    """可控库存靶机内存状态，用于断言真实接口调用与数据清理效果。"""

    def __init__(self) -> None:
        self.products: dict[str, dict[str, Any]] = {}
        self.deleted_skus: list[str] = []


def _start_inventory_server() -> tuple[http.server.HTTPServer, int, _InventoryState]:
    state = _InventoryState()

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8") or "{}")

        def do_POST(self) -> None:  # noqa: N802
            data = self._read_json()
            if self.path == "/api/products":
                sku = str(data.get("sku") or f"SKU-{len(state.products) + 1}")
                state.products[sku] = {"sku": sku, "name": data.get("name", "未命名商品"), "qty": 0}
                self._send_json(201, {"ok": True, "product": state.products[sku]})
            elif self.path == "/api/inventory/in":
                sku = str(data.get("sku", ""))
                delta = int(data.get("qty", 0))
                if sku not in state.products:
                    self._send_json(404, {"ok": False, "error": "商品不存在"})
                    return
                state.products[sku]["qty"] += delta
                self._send_json(200, {"ok": True, "sku": sku, "qty": state.products[sku]["qty"]})
            elif self.path == "/api/inventory/out":
                sku = str(data.get("sku", ""))
                delta = int(data.get("qty", 0))
                if sku not in state.products:
                    self._send_json(404, {"ok": False, "error": "商品不存在"})
                    return
                if state.products[sku]["qty"] < delta:
                    self._send_json(400, {"ok": False, "error": "库存不足", "qty": state.products[sku]["qty"]})
                    return
                state.products[sku]["qty"] -= delta
                self._send_json(200, {"ok": True, "sku": sku, "qty": state.products[sku]["qty"]})
            else:
                self._send_json(404, {"ok": False, "error": "not found"})

        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/api/inventory/"):
                sku = self.path.split("/api/inventory/", 1)[1]
                prod = state.products.get(sku)
                if prod is None:
                    self._send_json(404, {"ok": False, "error": "商品不存在"})
                    return
                self._send_json(200, {"ok": True, "sku": sku, "qty": prod["qty"], "name": prod["name"]})
            elif self.path == "/api/health":
                self._send_json(200, {"status": "ok", "count": len(state.products)})
            else:
                self._send_json(404, {"ok": False})

        def do_DELETE(self) -> None:  # noqa: N802
            if self.path.startswith("/api/products/"):
                sku = self.path.split("/api/products/", 1)[1]
                state.products.pop(sku, None)
                state.deleted_skus.append(sku)
                self._send_json(200, {"ok": True, "deleted": sku})
            else:
                self._send_json(404, {"ok": False})

    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port, state


def _setup_project(
    client: TestClient, username: str, slug: str, key: str, base_url: str | None = None, port: int | None = None
) -> dict[str, Any]:
    uid, tok = register_and_login(client, username, f"{username}@example.com")
    headers = {"Authorization": f"Bearer {tok}"}
    org_id = client.post("/api/v1/organizations", headers=headers, json={"name": f"组织-{slug}", "slug": slug}).json()["id"]
    pid = client.post(
        "/api/v1/projects", headers=headers, json={"organization_id": org_id, "name": f"项目-{key}", "key": key}
    ).json()["id"]
    env_id = None
    if base_url and port:
        env_id = client.post(
            f"/api/v1/projects/{pid}/environments",
            headers=headers,
            json={"name": "staging", "base_url": base_url, "is_default": True, "is_production": False},
        ).json()["id"]
        client.post(
            f"/api/v1/projects/{pid}/targets",
            headers=headers,
            json={"scheme": "http", "host": "127.0.0.1", "port": port, "allow_active_scan": False, "note": "库存靶机"},
        )
    return {"user_id": uid, "headers": headers, "org_id": org_id, "project_id": pid, "env_id": env_id}


def test_full_test_asset_lifecycle_generation_review_and_coverage(client: TestClient) -> None:
    """验证需求导入 -> 范围树 -> 策略 -> 测试点草稿/审核/入库 -> 用例草稿/重复检测/审核/入库 -> 覆盖率追踪。"""
    ctx = _setup_project(client, "tm_owner_1", "tm-org-1", "TM1")
    h, pid = ctx["headers"], ctx["project_id"]

    # 1. 批量导入需求（含重复编号跳过验证）
    imp = client.post(
        f"/api/v1/projects/{pid}/test-requirements/import",
        headers=h,
        json={
            "duplicate_strategy": "skip",
            "items": [
                {"code": "REQ-INV-001", "title": "商品入库与库存累加", "priority": "P0", "knowledge_refs": [{"doc_id": 101, "title": "库存域规范"}]},
                {"code": "REQ-INV-002", "title": "商品出库与超卖拦截", "priority": "P0"},
            ],
        },
    )
    assert imp.status_code == 200, imp.text
    assert imp.json()["created"] == 2
    req1_id, req2_id = imp.json()["created_ids"]

    # 重复编号跳过
    imp_dup = client.post(
        f"/api/v1/projects/{pid}/test-requirements/import",
        headers=h,
        json={"duplicate_strategy": "skip", "items": [{"code": "REQ-INV-001", "title": "重复需求"}]},
    )
    assert imp_dup.status_code == 200 and imp_dup.json()["skipped"] == 1

    # 2. 树形测试范围 + 防循环引用校验
    root_scope = client.post(
        f"/api/v1/projects/{pid}/test-scopes",
        headers=h,
        json={"requirement_id": req1_id, "name": "库存中心", "in_scope": ["入库", "出库"], "out_of_scope": ["财务结算"]},
    )
    assert root_scope.status_code == 201
    root_scope_id = root_scope.json()["id"]

    child_scope = client.post(
        f"/api/v1/projects/{pid}/test-scopes",
        headers=h,
        json={"requirement_id": req1_id, "parent_id": root_scope_id, "name": "入库子域"},
    )
    assert child_scope.status_code == 201
    child_scope_id = child_scope.json()["id"]

    # 循环引用必须拦截
    cycle_resp = client.patch(
        f"/api/v1/projects/{pid}/test-scopes/{root_scope_id}",
        headers=h,
        json={"parent_id": child_scope_id},
    )
    assert cycle_resp.status_code == 400

    tree = client.get(f"/api/v1/projects/{pid}/test-scopes/tree", headers=h).json()
    assert len(tree) == 1 and len(tree[0]["children"]) == 1

    # 3. 测试策略
    strategy = client.post(
        f"/api/v1/projects/{pid}/test-strategies",
        headers=h,
        json={
            "requirement_id": req1_id,
            "scope_id": root_scope_id,
            "name": "库存核心回归策略",
            "test_types": ["api", "scenario"],
            "entry_criteria": ["接口契约冻结"],
            "exit_criteria": ["P0 用例 100% 通过"],
        },
    )
    assert strategy.status_code == 201
    strategy_id = strategy.json()["id"]

    # 4. 测试点生成批次 -> 人工审核（接受/修改/拒绝）-> 正式入库 -> 重复提交幂等保护
    pt_batch = client.post(
        f"/api/v1/projects/{pid}/generation-batches",
        headers=h,
        json={
            "requirement_id": req1_id,
            "scope_id": child_scope_id,
            "strategy_id": strategy_id,
            "target_type": "test_point",
            "source_type": "agent",
            "knowledge_refs": [{"doc_id": 101, "chunk": "入库数量必须大于0"}],
            "drafts": [
                {"title": "正常入库累加库存", "payload": {"priority": "P0", "category": "functional"}},
                {"title": "入库数量为负数拦截", "payload": {"priority": "P1", "category": "boundary"}},
                {"title": "无关噪音测试点", "payload": {"priority": "P3"}},
            ],
        },
    )
    assert pt_batch.status_code == 201, pt_batch.text
    pb_id = pt_batch.json()["id"]
    p_drafts = pt_batch.json()["drafts"]

    # 未审核前直接提交入库，必须 0 入库（Agent 绝不未经确认写入正式资产）
    unreviewed_commit = client.post(f"/api/v1/projects/{pid}/generation-batches/{pb_id}/commit", headers=h, json={})
    assert unreviewed_commit.status_code == 200 and unreviewed_commit.json()["committed_count"] == 0

    # 人工批量审核：接受第 1 条、修改后接受第 2 条、拒绝第 3 条
    rev_pt = client.post(
        f"/api/v1/projects/{pid}/generation-batches/{pb_id}/review",
        headers=h,
        json={
            "actions": [
                {"draft_id": p_drafts[0]["id"], "decision": "accepted", "comment": "核心路径"},
                {
                    "draft_id": p_drafts[1]["id"],
                    "decision": "modified",
                    "title": "入库数量小于等于零时拒绝入库",
                    "payload": {"priority": "P0"},
                    "comment": "补充边界条件 0",
                },
                {"draft_id": p_drafts[2]["id"], "decision": "rejected", "comment": "不在测试范围内"},
            ]
        },
    )
    assert rev_pt.status_code == 200
    assert rev_pt.json()["accepted_count"] == 2 and rev_pt.json()["rejected_count"] == 1

    # 正式入库
    commit_pt = client.post(f"/api/v1/projects/{pid}/generation-batches/{pb_id}/commit", headers=h, json={})
    assert commit_pt.status_code == 200
    assert commit_pt.json()["committed_count"] == 2
    point_ids = commit_pt.json()["created_point_ids"]

    # 重复提交入库必须幂等跳过
    commit_pt_again = client.post(f"/api/v1/projects/{pid}/generation-batches/{pb_id}/commit", headers=h, json={})
    assert commit_pt_again.status_code == 200 and commit_pt_again.json()["committed_count"] == 0

    # 5. 先手工创建一条正式用例，再提交用例生成批次验证重复识别与防覆盖
    existing_case = client.post(
        f"/api/v1/projects/{pid}/test-cases",
        headers=h,
        json={
            "requirement_id": req1_id,
            "scope_id": child_scope_id,
            "test_point_id": point_ids[0],
            "title": "正常入库累加库存校验",
            "case_type": "manual",
            "priority": "P0",
            "expected_result": "库存增加对应数量",
        },
    )
    assert existing_case.status_code == 201
    existing_case_id = existing_case.json()["id"]

    case_batch = client.post(
        f"/api/v1/projects/{pid}/generation-batches",
        headers=h,
        json={
            "requirement_id": req1_id,
            "scope_id": child_scope_id,
            "target_type": "test_case",
            "source_type": "agent",
            "knowledge_refs": [{"doc_id": 101}],
            "drafts": [
                {"title": "正常入库累加库存校验", "payload": {"test_point_id": point_ids[0], "priority": "P1"}},
                {"title": "入库数量为0或负数返回400错误", "payload": {"test_point_id": point_ids[1], "priority": "P0"}},
            ],
        },
    )
    assert case_batch.status_code == 201
    cb_id = case_batch.json()["id"]
    c_drafts = case_batch.json()["drafts"]
    # 第 1 条应被自动识别为与既有正式用例重复
    assert c_drafts[0]["duplicate_case_id"] == existing_case_id
    assert c_drafts[0]["similarity_score"] >= 0.85

    # 接受两条草稿，但入库时 skip_duplicates=True 跳过重复项，保证绝不覆盖既有正式用例
    client.post(
        f"/api/v1/projects/{pid}/generation-batches/{cb_id}/review",
        headers=h,
        json={
            "actions": [
                {"draft_id": c_drafts[0]["id"], "decision": "accepted"},
                {"draft_id": c_drafts[1]["id"], "decision": "accepted"},
            ]
        },
    )
    commit_case = client.post(
        f"/api/v1/projects/{pid}/generation-batches/{cb_id}/commit",
        headers=h,
        json={"skip_duplicates": True},
    )
    assert commit_case.status_code == 200
    assert commit_case.json()["committed_count"] == 1
    assert commit_case.json()["skipped_count"] == 1
    # 既有正式用例内容与优先级未被覆盖
    check_existing = client.get(f"/api/v1/projects/{pid}/test-cases/{existing_case_id}", headers=h).json()
    assert check_existing["priority"] == "P0"

    # 6. 验证需求覆盖率追踪矩阵
    cov = client.get(f"/api/v1/projects/{pid}/test-coverage", headers=h).json()
    assert cov["total_requirements"] == 2
    assert cov["covered_requirements"] == 1
    assert cov["total_points"] == 2
    assert cov["covered_points"] == 2
    assert cov["point_coverage_rate"] == 100.0
    req1_row = next(r for r in cov["rows"] if r["requirement_id"] == req1_id)
    assert req1_row["case_count"] == 2 and req1_row["point_coverage_rate"] == 100.0


def test_inventory_business_scenario_and_plan_rerun_failed(client: TestClient) -> None:
    """验证真实库存业务场景（串联、变量传递、条件分支、失败停止、数据清理、版本快照、幂等）及计划重跑失败用例。"""
    srv, port, state = _start_inventory_server()
    base_url = f"http://127.0.0.1:{port}"
    try:
        ctx = _setup_project(client, "sc_owner", "sc-org", "SC1", base_url=base_url, port=port)
        h, pid, env_id = ctx["headers"], ctx["project_id"], ctx["env_id"]

        # 注册库存域 5 个真实接口定义
        def _reg_api(name: str, method: str, path: str, body: dict | None = None) -> int:
            r = client.post(
                f"/api/v1/projects/{pid}/apis",
                headers=h,
                json={"name": name, "method": method, "path": path, "body_type": "json" if body is not None else "none", "body_content": body},
            )
            assert r.status_code == 201, r.text
            return r.json()["id"]

        api_create = _reg_api("创建商品", "POST", "/api/products", {"sku": "{{sku}}", "name": "{{product_name}}"})
        api_in = _reg_api("商品入库", "POST", "/api/inventory/in", {"sku": "{{sku}}", "qty": 100})
        api_query = _reg_api("查询库存", "GET", "/api/inventory/{{sku}}")
        api_out = _reg_api("商品出库", "POST", "/api/inventory/out", {"sku": "{{sku}}", "qty": 30})
        api_del = _reg_api("删除商品", "DELETE", "/api/products/{{sku}}")
        api_health = _reg_api("健康检查", "GET", "/api/health")

        # 创建完整库存业务场景：准备 -> 创建商品 -> 入库100 -> 查询 -> 条件分支出库30 -> 跳过的分支 -> 校验70 -> 清理
        sc_resp = client.post(
            f"/api/v1/projects/{pid}/scenarios",
            headers=h,
            json={
                "name": "库存全生命周期业务场景",
                "preconditions": "库存服务在线",
                "input_params": {"product_name": "工业机械臂"},
                "setup_steps": [
                    {"step_id": "prep", "name": "准备商品编号", "type": "set_vars", "set_vars": {"sku": "SKU-ARM-001"}},
                ],
                "steps": [
                    {
                        "step_id": "s_create",
                        "name": "创建商品",
                        "type": "api",
                        "api_definition_id": api_create,
                        "assertions": [{"type": "status_code", "expected": 201}],
                        "extract": [{"name": "created_sku", "source": "json", "path": "$.product.sku"}],
                    },
                    {
                        "step_id": "s_in",
                        "name": "入库100件",
                        "type": "api",
                        "depends_on": ["s_create"],
                        "api_definition_id": api_in,
                        "assertions": [{"type": "status_code", "expected": 200}, {"type": "jsonpath", "target": "$.qty", "expected": 100}],
                        "extract": [{"name": "current_qty", "source": "json", "path": "$.qty"}],
                    },
                    {
                        "step_id": "s_out_hit",
                        "name": "库存充足时出库30件",
                        "type": "api",
                        "depends_on": ["s_in"],
                        "condition": {"var": "current_qty", "operator": "gte", "expected": 50},
                        "api_definition_id": api_out,
                        "assertions": [{"type": "status_code", "expected": 200}],
                        "extract": [{"name": "after_out_qty", "source": "json", "path": "$.qty"}],
                    },
                    {
                        "step_id": "s_out_skip",
                        "name": "库存超过999才执行的分支",
                        "type": "api",
                        "depends_on": ["s_in"],
                        "condition": {"var": "current_qty", "operator": "gt", "expected": 999},
                        "api_definition_id": api_out,
                    },
                    {
                        "step_id": "s_verify",
                        "name": "查询最终库存为70",
                        "type": "api",
                        "depends_on": ["s_out_hit"],
                        "api_definition_id": api_query,
                        "assertions": [{"type": "status_code", "expected": 200}, {"type": "jsonpath", "target": "$.qty", "expected": 70}],
                        "extract": [{"name": "final_qty", "source": "json", "path": "$.qty"}],
                    },
                ],
                "assertions": [{"name": "最终库存等于70", "var": "final_qty", "operator": "eq", "expected": 70}],
                "teardown_steps": [
                    {"step_id": "cleanup", "name": "清理测试商品", "type": "api", "api_definition_id": api_del, "assertions": [{"type": "status_code", "expected": 200}]}
                ],
                "stop_on_failure": True,
            },
        )
        assert sc_resp.status_code == 201, sc_resp.text
        sc_id = sc_resp.json()["id"]

        # 更新场景一次验证版本快照递增
        sc_upd = client.patch(
            f"/api/v1/projects/{pid}/scenarios/{sc_id}",
            headers=h,
            json={"description": "补充库存校验说明", "change_note": "完善描述"},
        )
        assert sc_upd.status_code == 200 and sc_upd.json()["version"] == 2
        revs = client.get(f"/api/v1/projects/{pid}/scenarios/{sc_id}/revisions", headers=h).json()
        assert len(revs) == 2 and revs[0]["version"] == 2

        # 执行场景（带幂等键）
        run1 = client.post(
            f"/api/v1/projects/{pid}/scenarios/{sc_id}/execute",
            headers=h,
            json={"environment_id": env_id, "idempotency_key": "idem-inv-run-001"},
        )
        assert run1.status_code == 200, run1.text
        assert run1.json()["status"] == "passed"
        assert run1.json()["summary_json"]["scenario_version"] == 2
        # 验证清理步骤真实执行，靶机中商品已被清除
        assert "SKU-ARM-001" not in state.products
        assert "SKU-ARM-001" in state.deleted_skus

        # 查看详细步骤日志：确认 s_out_skip 被条件跳过，s_verify 通过，cleanup 执行
        res_list = client.get(f"/api/v1/projects/{pid}/test-runs/{run1.json()['id']}/results", headers=h).json()
        logs_by_id = {item["step_id"]: item for item in res_list[0]["step_logs"]}
        assert logs_by_id["s_out_hit"]["status"] == "passed"
        assert logs_by_id["s_out_skip"]["status"] == "skipped"
        assert logs_by_id["s_verify"]["status"] == "passed"
        assert logs_by_id["cleanup"]["status"] == "passed"

        # 相同幂等键重复提交必须返回同一运行记录，不重复执行
        run1_dup = client.post(
            f"/api/v1/projects/{pid}/scenarios/{sc_id}/execute",
            headers=h,
            json={"environment_id": env_id, "idempotency_key": "idem-inv-run-001"},
        )
        assert run1_dup.status_code == 200 and run1_dup.json()["id"] == run1.json()["id"]

        # 验证执行失败时：stop_on_failure=True 立即中止后续主步骤，但 teardown_steps 仍被保障执行！
        sc_fail = client.post(
            f"/api/v1/projects/{pid}/scenarios",
            headers=h,
            json={
                "name": "超额出库失败停止与清理场景",
                "setup_steps": [{"step_id": "p1", "name": "设SKU", "type": "set_vars", "set_vars": {"sku": "SKU-FAIL-001"}}],
                "steps": [
                    {"step_id": "c1", "name": "建商品", "type": "api", "api_definition_id": api_create, "assertions": [{"type": "status_code", "expected": 201}]},
                    {"step_id": "out_fail", "name": "超额出库触发失败", "type": "api", "api_definition_id": api_out, "body_override": {"sku": "{{sku}}", "qty": 500}, "assertions": [{"type": "status_code", "expected": 200}]},
                    {"step_id": "never_run", "name": "失败后不应执行", "type": "api", "api_definition_id": api_query},
                ],
                "teardown_steps": [{"step_id": "td1", "name": "失败后仍清理商品", "type": "api", "api_definition_id": api_del}],
                "stop_on_failure": True,
            },
        ).json()
        run_fail = client.post(f"/api/v1/projects/{pid}/scenarios/{sc_fail['id']}/execute", headers=h, json={"environment_id": env_id})
        assert run_fail.status_code == 200 and run_fail.json()["status"] == "failed"
        fail_logs = client.get(f"/api/v1/projects/{pid}/test-runs/{run_fail.json()['id']}/results", headers=h).json()[0]["step_logs"]
        fail_ids = [x["step_id"] for x in fail_logs]
        assert "never_run" not in fail_ids
        assert "td1" in fail_ids
        assert "SKU-FAIL-001" not in state.products

        # ── 测试套件与计划：运行 + 历史查询 + 重跑失败用例 ────────────────────────
        suite_id = client.post(f"/api/v1/projects/{pid}/test-suites", headers=h, json={"name": "库存接口套件"}).json()["id"]
        c_pass = client.post(
            f"/api/v1/projects/{pid}/test-cases",
            headers=h,
            json={
                "suite_id": suite_id,
                "api_definition_id": api_health,
                "title": "库存服务健康检查",
                "case_type": "api",
                "assertions": [{"type": "status_code", "expected": 200}],
            },
        ).json()["id"]
        c_fail = client.post(
            f"/api/v1/projects/{pid}/test-cases",
            headers=h,
            json={
                "suite_id": suite_id,
                "api_definition_id": api_health,
                "title": "故意断言失败的用例",
                "case_type": "api",
                "assertions": [{"type": "status_code", "expected": 201}],
            },
        ).json()["id"]

        plan = client.post(
            f"/api/v1/projects/{pid}/test-plans",
            headers=h,
            json={
                "name": "库存发版计划",
                "version_name": "v2.1.0",
                "environment_id": env_id,
                "execution_mode": "parallel",
                "max_concurrency": 2,
                "suite_ids": [suite_id],
            },
        ).json()
        plan_id = plan["id"]

        p_run1 = client.post(f"/api/v1/projects/{pid}/test-plans/{plan_id}/execute", headers=h, json={})
        assert p_run1.status_code == 200
        assert p_run1.json()["total_count"] == 2 and p_run1.json()["passed_count"] == 1 and p_run1.json()["failed_count"] == 1

        # 修复失败用例断言后重跑失败用例
        client.patch(
            f"/api/v1/projects/{pid}/test-cases/{c_fail}",
            headers=h,
            json={"assertions": [{"type": "status_code", "expected": 200}], "change_note": "修正状态码断言"},
        )
        p_rerun = client.post(
            f"/api/v1/projects/{pid}/test-plans/{plan_id}/runs/{p_run1.json()['id']}/rerun-failed",
            headers=h,
            json={},
        )
        assert p_rerun.status_code == 200
        assert p_rerun.json()["total_count"] == 1 and p_rerun.json()["passed_count"] == 1
        assert p_rerun.json()["summary_json"]["rerun_of_run_id"] == p_run1.json()["id"]

        plan_runs = client.get(f"/api/v1/projects/{pid}/test-plans/{plan_id}/runs", headers=h).json()
        assert len(plan_runs) == 2
        assert c_pass != c_fail
    finally:
        srv.shutdown()


def test_version_consistency_batch_ops_recycle_bin_and_multi_format_import_export(client: TestClient) -> None:
    """验证用例版本回滚、复制、批量操作、统一回收站恢复、CSV/Excel/XMind 导入导出及异常策略。"""
    ctx = _setup_project(client, "ie_owner", "ie-org", "IE1")
    h, pid = ctx["headers"], ctx["project_id"]

    # 1. 版本一致性：创建 v1 -> 更新 v2 -> 回滚至 v1 生成 v3
    c1 = client.post(
        f"/api/v1/projects/{pid}/test-cases",
        headers=h,
        json={"title": "登录初始标题", "priority": "P1", "expected_result": "登录成功"},
    ).json()
    cid = c1["id"]
    c1_v2 = client.patch(
        f"/api/v1/projects/{pid}/test-cases/{cid}",
        headers=h,
        json={"title": "登录修改后标题", "priority": "P0", "change_note": "提升优先级"},
    ).json()
    assert c1_v2["version"] == 2
    c1_v3 = client.post(f"/api/v1/projects/{pid}/test-cases/{cid}/rollback/1", headers=h).json()
    assert c1_v3["version"] == 3 and c1_v3["title"] == "登录初始标题" and c1_v3["priority"] == "P1"
    revs = client.get(f"/api/v1/projects/{pid}/test-cases/{cid}/revisions", headers=h).json()
    assert len(revs) == 3

    # 2. 用例复制 + 批量更新 + 软删除 + 统一回收站恢复
    c2 = client.post(f"/api/v1/projects/{pid}/test-cases/{cid}/clone", headers=h, json={"title": "登录副本"}).json()
    assert c2["id"] != cid and c2["title"] == "登录副本"

    bu = client.post(
        f"/api/v1/projects/{pid}/test-cases/batch-update",
        headers=h,
        json={"case_ids": [cid, c2["id"]], "priority": "P0", "tags": ["smoke", "auth"]},
    )
    assert bu.status_code == 200 and bu.json()["updated"] == 2

    bd = client.post(f"/api/v1/projects/{pid}/test-cases/batch-delete", headers=h, json={"case_ids": [c2["id"]]})
    assert bd.status_code == 200 and bd.json()["deleted"] == 1

    # 回收站应能查到被删用例并恢复
    rb = client.get(f"/api/v1/projects/{pid}/test-recycle-bin?resource_type=test_case", headers=h).json()
    assert any(it["resource_id"] == c2["id"] for it in rb)
    restored = client.post(
        f"/api/v1/projects/{pid}/test-recycle-bin/restore",
        headers=h,
        json={"resource_type": "test_case", "resource_ids": [c2["id"]]},
    )
    assert restored.status_code == 200 and restored.json()["affected"] == 1
    assert client.get(f"/api/v1/projects/{pid}/test-cases/{c2['id']}", headers=h).status_code == 200

    # 3. CSV 导入预览（自定义字段映射 + 重复识别 + 校验失败明细）与部分成功策略
    csv_content = (
        "模块路径,用例名,级别,用例类型,测试步骤,结果预期\n"
        "订单域/下单,正常创建订单,P0,api,提交订单,返回201\n"
        "订单域/下单,登录初始标题,P1,manual,重复标题,应被识别重复\n"
        "订单域/异常,非法优先级用例,P9,manual,触发校验失败,应报错\n"
    ).encode("utf-8")
    mapping = json.dumps({"模块路径": "suite_path", "用例名": "title", "级别": "priority", "结果预期": "expected_result"})

    prev = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/preview",
        headers=h,
        files={"file": ("orders.csv", io.BytesIO(csv_content), "text/csv")},
        data={"file_format": "csv", "field_mapping": mapping},
    )
    assert prev.status_code == 200, prev.text
    p_data = prev.json()
    assert p_data["total_rows"] == 3 and p_data["valid_rows"] == 2 and p_data["invalid_rows"] == 1 and p_data["duplicate_rows"] == 1

    # 非部分成功模式（partial_success=false）存在非法行必须整体拒绝
    strict_imp = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/confirm",
        headers=h,
        files={"file": ("orders.csv", io.BytesIO(csv_content), "text/csv")},
        data={"file_format": "csv", "field_mapping": mapping, "partial_success": "false"},
    )
    assert strict_imp.status_code == 400

    # 部分成功模式（partial_success=true, duplicate_strategy=skip）：1 条新建、1 条跳过重复、1 条失败明细，并自动建二级套件树
    part_imp = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/confirm",
        headers=h,
        files={"file": ("orders.csv", io.BytesIO(csv_content), "text/csv")},
        data={"file_format": "csv", "field_mapping": mapping, "duplicate_strategy": "skip", "partial_success": "true"},
    )
    assert part_imp.status_code == 200, part_imp.text
    c_data = part_imp.json()
    assert c_data["created"] == 1 and c_data["skipped"] == 1 and c_data["failed"] == 1 and c_data["suites_created"] == 2

    # 4. Excel / CSV / XMind 三格式导出 + XMind/Excel 回环预览导入
    exp_xlsx = client.get(f"/api/v1/projects/{pid}/test-cases/export?format=xlsx", headers=h)
    exp_csv = client.get(f"/api/v1/projects/{pid}/test-cases/export?format=csv", headers=h)
    exp_xmind = client.get(f"/api/v1/projects/{pid}/test-cases/export?format=xmind", headers=h)
    assert exp_xlsx.status_code == 200 and len(exp_xlsx.content) > 100
    assert exp_csv.status_code == 200 and "正常创建订单" in exp_csv.content.decode("utf-8-sig")
    assert exp_xmind.status_code == 200 and len(exp_xmind.content) > 100

    # 将导出的 XMind 预览导入（所有条目标题均已存在，应全部识别为重复）
    xmind_prev = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/preview",
        headers=h,
        files={"file": ("export.xmind", io.BytesIO(exp_xmind.content), "application/octet-stream")},
        data={"file_format": "xmind"},
    )
    assert xmind_prev.status_code == 200, xmind_prev.text
    assert xmind_prev.json()["total_rows"] >= 3
    assert xmind_prev.json()["duplicate_rows"] >= 3


def test_project_isolation_and_rbac_permissions(client: TestClient) -> None:
    """验证跨项目严格隔离与 viewer/tester/owner RBAC 权限控制。"""
    proj_a = _setup_project(client, "iso_owner_a", "iso-a", "ISOA")
    proj_b = _setup_project(client, "iso_owner_b", "iso-b", "ISOB")
    h_a, pid_a, org_a = proj_a["headers"], proj_a["project_id"], proj_a["org_id"]
    h_b = proj_b["headers"]

    # 在项目 A 创建需求、用例与场景
    req_a = client.post(
        f"/api/v1/projects/{pid_a}/test-requirements", headers=h_a, json={"code": "REQ-A-1", "title": "项目A机密需求"}
    ).json()
    case_a = client.post(f"/api/v1/projects/{pid_a}/test-cases", headers=h_a, json={"title": "项目A机密用例"}).json()

    # 项目 B 用户访问项目 A 的任何测试管理资源一律被拒（403/404）
    assert client.get(f"/api/v1/projects/{pid_a}/test-requirements", headers=h_b).status_code in {403, 404}
    assert client.get(f"/api/v1/projects/{pid_a}/test-cases/{case_a['id']}", headers=h_b).status_code in {403, 404}
    assert client.get(f"/api/v1/projects/{pid_a}/test-coverage", headers=h_b).status_code in {403, 404}
    assert client.get(f"/api/v1/projects/{pid_a}/test-recycle-bin", headers=h_b).status_code in {403, 404}

    # 为项目 A 添加 viewer 与 tester 成员
    viewer_id, viewer_tok = register_and_login(client, "iso_viewer", "iso_viewer@example.com")
    tester_id, tester_tok = register_and_login(client, "iso_tester", "iso_tester@example.com")
    h_viewer = {"Authorization": f"Bearer {viewer_tok}"}
    h_tester = {"Authorization": f"Bearer {tester_tok}"}

    client.post(f"/api/v1/organizations/{org_a}/members", headers=h_a, json={"user_id": viewer_id, "role": "member"})
    client.post(f"/api/v1/organizations/{org_a}/members", headers=h_a, json={"user_id": tester_id, "role": "member"})
    client.post(f"/api/v1/projects/{pid_a}/members", headers=h_a, json={"user_id": viewer_id, "role": "viewer"})
    client.post(f"/api/v1/projects/{pid_a}/members", headers=h_a, json={"user_id": tester_id, "role": "tester"})

    # viewer 可读，禁止写
    assert client.get(f"/api/v1/projects/{pid_a}/test-requirements", headers=h_viewer).status_code == 200
    assert client.get(f"/api/v1/projects/{pid_a}/test-coverage", headers=h_viewer).status_code == 200
    assert (
        client.post(f"/api/v1/projects/{pid_a}/test-requirements", headers=h_viewer, json={"code": "REQ-V", "title": "越权写入"}).status_code
        == 403
    )

    # tester 可软删除需求，但不能彻底物理清理（purge 仅 owner 可执行）
    assert client.delete(f"/api/v1/projects/{pid_a}/test-requirements/{req_a['id']}", headers=h_tester).status_code == 200
    assert (
        client.post(
            f"/api/v1/projects/{pid_a}/test-recycle-bin/purge",
            headers=h_tester,
            json={"resource_type": "requirement", "resource_ids": [req_a["id"]]},
        ).status_code
        == 403
    )
    # owner 可以执行彻底清理
    purge_ok = client.post(
        f"/api/v1/projects/{pid_a}/test-recycle-bin/purge",
        headers=h_a,
        json={"resource_type": "requirement", "resource_ids": [req_a["id"]]},
    )
    assert purge_ok.status_code == 200 and purge_ok.json()["affected"] == 1
