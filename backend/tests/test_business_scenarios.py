"""可编排业务场景执行、失败清理保障与测试计划重跑失败用例全链路回归测试。"""
from __future__ import annotations

import http.server
import json
import threading
from typing import Any

from fastapi.testclient import TestClient

from tests.conftest import create_admin_and_login
from tests.helpers.execution_helpers import wait_case_run


class _InventoryState:
    """可控库存靶机内存状态，用于断言真实接口调用与数据清理效果。"""

    def __init__(self) -> None:
        self.products: dict[str, dict[str, Any]] = {}
        self.deleted_skus: list[str] = []


class _InventoryHandler(http.server.BaseHTTPRequestHandler):
    state: _InventoryState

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
        state = self.state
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
        state = self.state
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
        state = self.state
        if self.path.startswith("/api/products/"):
            sku = self.path.split("/api/products/", 1)[1]
            state.products.pop(sku, None)
            state.deleted_skus.append(sku)
            self._send_json(200, {"ok": True, "deleted": sku})
        else:
            self._send_json(404, {"ok": False})


def _start_inventory_server() -> tuple[http.server.HTTPServer, int, _InventoryState]:
    state = _InventoryState()

    class _BoundHandler(_InventoryHandler):
        pass

    _BoundHandler.state = state
    srv = http.server.HTTPServer(("127.0.0.1", 0), _BoundHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port, state


def _setup_project(
    client: TestClient, username: str, slug: str, key: str, base_url: str | None = None, port: int | None = None
) -> dict[str, Any]:
    uid, tok = create_admin_and_login(client, username, f"{username}@example.com")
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

        # 测试计划已下线：用执行集引用目录后直接并行运行，再对失败用例发起重跑
        exec_set = client.post(
            f"/api/v1/projects/{pid}/execution-sets",
            headers=h,
            json={"name": "库存发版回归", "members": [{"suite_id": suite_id}]},
        ).json()
        assert exec_set["case_count"] == 2
        preview = client.post(
            f"/api/v1/projects/{pid}/case-runs/preview", headers=h,
            json={"execution_set_id": exec_set["id"], "environment_id": env_id, "execution_mode": "parallel", "max_concurrency": 2},
        ).json()
        assert preview["auto_count"] == 2 and preview["manual_count"] == 0
        started = client.post(
            f"/api/v1/projects/{pid}/case-runs",
            headers=h,
            json={
                "execution_set_id": exec_set["id"],
                "environment_id": env_id,
                "execution_mode": "parallel",
                "max_concurrency": 2,
                "preview_digest": preview["preview_digest"],
            },
        )
        assert started.status_code == 201, started.text
        p_run1 = wait_case_run(client, h, pid, started.json()["id"])
        assert p_run1["total_count"] == 2 and p_run1["passed_count"] == 1 and p_run1["failed_count"] == 1
        # 修复失败用例断言后重跑失败用例（D4：按最新版本重跑前先预览确认）
        client.patch(
            f"/api/v1/projects/{pid}/test-cases/{c_fail}",
            headers=h,
            json={"assertions": [{"type": "status_code", "expected": 200}], "change_note": "修正状态码断言"},
        )
        rerun_prev = client.post(
            f"/api/v1/projects/{pid}/case-runs/preview", headers=h,
            json={"case_ids": [c_fail], "environment_id": env_id},
        ).json()
        p_rerun = client.post(
            f"/api/v1/projects/{pid}/test-runs/{p_run1['id']}/rerun-failed",
            headers=h,
            json={"manifest_mode": "current_version", "preview_digest": rerun_prev["preview_digest"]},
        )
        assert p_rerun.status_code == 201, p_rerun.text
        rerun = wait_case_run(client, h, pid, p_rerun.json()["id"])
        assert rerun["total_count"] == 1 and rerun["passed_count"] == 1
        assert rerun["name"] == f"失败重跑：源运行 #{p_run1['id']}"
        case_runs = client.get(f"/api/v1/projects/{pid}/test-runs", headers=h, params={"run_type": "case_run"}).json()
        assert case_runs["total"] == 2
        assert c_pass != c_fail
    finally:
        srv.shutdown()
