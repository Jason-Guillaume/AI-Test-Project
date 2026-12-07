"""业务流程闭环验收：测试计划下线、追溯一致性、执行集多重引用、类型化绑定、手工登记、去重执行与有界并行。"""
from __future__ import annotations

import http.server
import json
import threading
import time
from datetime import datetime
from typing import Any

from fastapi.testclient import TestClient

from app.modules.agents.tool_registry import PLATFORM_TOOLS
from tests.conftest import create_admin_and_login
from tests.helpers.execution_helpers import wait_case_run


class _SlowTarget(http.server.BaseHTTPRequestHandler):
    hits: list[str] = []
    lock = threading.Lock()

    def do_GET(self) -> None:  # noqa: N802
        with self.lock:
            type(self).hits.append(self.path)
        time.sleep(0.3)
        raw = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args: Any) -> None:
        return


def _project(client: TestClient, name: str, port: int | None = None) -> tuple[dict[str, str], int, int | None]:
    _, tok = create_admin_and_login(client, name, f"{name}@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org = client.post("/api/v1/organizations", headers=h, json={"name": f"组织{name}", "slug": name.replace("_", "-")}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org, "name": f"项目{name}", "key": name[:6].upper()}).json()["id"]
    env_id = None
    if port:
        env_id = client.post(f"/api/v1/projects/{pid}/environments", headers=h,
                             json={"name": "staging", "base_url": f"http://127.0.0.1:{port}", "is_default": True}).json()["id"]
        client.post(f"/api/v1/projects/{pid}/targets", headers=h,
                    json={"scheme": "http", "host": "127.0.0.1", "port": port, "allow_active_scan": False, "note": "靶机"})
    return h, pid, env_id


def _case(client: TestClient, h: dict, pid: int, **body: Any) -> int:
    resp = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": body.pop("title", "用例"), **body})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def test_test_plans_are_retired(client: TestClient) -> None:
    h, pid, _ = _project(client, "plan_gone")
    assert client.get(f"/api/v1/projects/{pid}/test-plans", headers=h).status_code == 404
    assert client.post(f"/api/v1/projects/{pid}/test-plans", headers=h, json={"name": "x"}).status_code in {404, 405}
    assert "execute_test_plan" not in PLATFORM_TOOLS
    assert not any("test-plans" in p for p in client.get("/api/v1/openapi.json").json().get("paths", {}))


def test_traceability_is_optional_but_consistent(client: TestClient) -> None:
    h, pid, _ = _project(client, "trace_own")
    req_a = client.post(f"/api/v1/projects/{pid}/test-requirements", headers=h, json={"code": "REQ-A", "title": "下单"}).json()["id"]
    req_b = client.post(f"/api/v1/projects/{pid}/test-requirements", headers=h, json={"code": "REQ-B", "title": "退款"}).json()["id"]
    point = client.post(f"/api/v1/projects/{pid}/test-points", headers=h, json={"title": "库存不足", "requirement_id": req_a}).json()["id"]
    inherited = client.get(f"/api/v1/projects/{pid}/test-cases/{_case(client, h, pid, test_point_id=point)}", headers=h).json()
    assert inherited["requirement_id"] == req_a
    conflict = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h,
                           json={"title": "矛盾", "test_point_id": point, "requirement_id": req_b})
    assert conflict.status_code == 422 and conflict.json()["code"] == "TRACE_LINK_CONFLICT"
    direct = client.get(f"/api/v1/projects/{pid}/test-cases/{_case(client, h, pid, requirement_id=req_b)}", headers=h).json()
    assert direct["test_point_id"] is None and direct["is_idempotent"] is False and direct["case_type"] == "manual"


def test_execution_sets_reference_without_copying(client: TestClient) -> None:
    h, pid, _ = _project(client, "set_own")
    root = client.post(f"/api/v1/projects/{pid}/test-suites", headers=h, json={"name": "订单"}).json()["id"]
    child = client.post(f"/api/v1/projects/{pid}/test-suites", headers=h, json={"name": "退款", "parent_id": root}).json()["id"]
    c1, c2 = _case(client, h, pid, title="下单", suite_id=root), _case(client, h, pid, title="退款", suite_id=child)
    shallow = client.post(f"/api/v1/projects/{pid}/execution-sets", headers=h, json={"name": "仅本级", "members": [{"suite_id": root}]}).json()
    deep = client.post(f"/api/v1/projects/{pid}/execution-sets", headers=h,
                       json={"name": "含子目录", "members": [{"suite_id": root, "include_children": True}, {"case_id": c2}]}).json()
    assert shallow["case_count"] == 1 and deep["case_count"] == 2
    assert client.get(f"/api/v1/projects/{pid}/test-cases", headers=h).json()["total"] == 2
    stale = client.patch(f"/api/v1/projects/{pid}/execution-sets/{deep['id']}", headers=h, json={"name": "x", "expected_version": 99})
    assert stale.status_code == 409
    bad = client.post(f"/api/v1/projects/{pid}/execution-sets", headers=h, json={"name": "坏", "members": [{"case_id": 999999}]})
    assert bad.status_code == 422
    preview = client.post(f"/api/v1/projects/{pid}/case-runs/preview", headers=h, json={"execution_set_id": deep["id"], "case_ids": [c1]}).json()
    assert preview["case_count"] == 2 and preview["manual_count"] == 2


def test_manual_run_records_steps_and_never_passes_unexecuted(client: TestClient) -> None:
    h, pid, _ = _project(client, "man_own")
    cid = _case(client, h, pid, title="退款审批", steps=[{"action": "提交退款", "expected": "进入待审批"}, {"action": "审批", "expected": "退款成功"}])
    idle = client.post(f"/api/v1/projects/{pid}/case-runs", headers=h, json={"case_ids": [cid]}).json()
    completed = client.post(f"/api/v1/projects/{pid}/case-runs/{idle['id']}/complete", headers=h).json()
    assert completed["status"] == "incomplete" and completed["unexecuted_count"] == 1
    run = client.post(f"/api/v1/projects/{pid}/case-runs", headers=h, json={"case_ids": [cid], "idempotency_key": "m-1"}).json()
    assert client.post(f"/api/v1/projects/{pid}/case-runs", headers=h, json={"case_ids": [cid], "idempotency_key": "m-1"}).json()["id"] == run["id"]
    result = client.get(f"/api/v1/projects/{pid}/test-runs/{run['id']}/results", headers=h).json()[0]
    recorded = client.patch(f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{result['id']}", headers=h, json={
        "status": "failed", "actual_result": "审批后仍待处理", "comment": "退款未到账",
        "step_results": [{"index": 0, "status": "passed"}, {"index": 1, "status": "failed", "actual": "仍待处理"}],
    }).json()
    assert recorded["step_logs"][1]["expected"] == "退款成功" and recorded["executed_by"] is not None
    done = client.post(f"/api/v1/projects/{pid}/case-runs/{run['id']}/complete", headers=h).json()
    assert done["status"] == "failed"
    locked = client.patch(f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{result['id']}", headers=h, json={"status": "passed"})
    assert locked.status_code == 409
    defect = client.post(f"/api/v1/projects/{pid}/defects", headers=h, json={
        "title": "退款未到账", "linked_case_id": cid, "linked_run_id": run["id"], "linked_result_id": result["id"]})
    assert defect.status_code == 201
    history = client.get(f"/api/v1/projects/{pid}/test-cases/{cid}/execution-history", headers=h).json()
    assert history["derived_status"] == "failed" and len(history["results"]) == 2


def test_bindings_dedupe_parallelism_and_unsupported_types(client: TestClient) -> None:
    _SlowTarget.hits = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SlowTarget)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        h, pid, env_id = _project(client, "bind_own", srv.server_address[1])
        apis = [client.post(f"/api/v1/projects/{pid}/apis", headers=h, json={"name": f"a{i}", "method": "GET", "path": f"/p{i}"}).json()["id"]
                for i in range(3)]
        same = {"case_type": "api", "assertions": [{"type": "status_code", "expected": 200}]}
        twins = [_case(client, h, pid, title=f"共享{i}", api_definition_id=apis[0], **same) for i in range(2)]
        others = [_case(client, h, pid, title=f"并行{i}", api_definition_id=apis[i], **same) for i in (1, 2)]
        multi = _case(client, h, pid, title="多绑定", api_definition_id=apis[1], **same)
        extra = client.post(f"/api/v1/projects/{pid}/test-cases/{multi}/execution-links", headers=h, json={"asset_type": "api_definition", "asset_id": apis[2]})
        assert extra.status_code == 201
        dup = client.post(f"/api/v1/projects/{pid}/test-cases/{multi}/execution-links", headers=h, json={"asset_type": "api_definition", "asset_id": apis[2]})
        assert dup.status_code == 409
        ghost = client.post(f"/api/v1/projects/{pid}/test-cases/{multi}/execution-links", headers=h, json={"asset_type": "pipeline", "asset_id": 424242})
        assert ghost.status_code == 404
        ambiguous = client.post(f"/api/v1/projects/{pid}/case-runs", headers=h, json={"case_ids": [multi]})
        assert ambiguous.status_code == 422 and ambiguous.json()["code"] == "RUN_BINDING_AMBIGUOUS"
        body = {"case_ids": [*twins, *others], "environment_id": env_id, "execution_mode": "parallel", "max_concurrency": 3}
        preview = client.post(f"/api/v1/projects/{pid}/case-runs/preview", headers=h, json=body).json()
        assert preview["auto_count"] == 4 and preview["unique_auto_target_count"] == 3
        run = wait_case_run(
            client, h, pid,
            client.post(f"/api/v1/projects/{pid}/case-runs", headers=h, json={**body, "preview_digest": preview["preview_digest"]}).json()["id"],
        )
        assert run["status"] == "passed" and run["total_count"] == 4 and len(_SlowTarget.hits) == 3
        windows = [(datetime.fromisoformat(r["metrics_json"]["started_at"]), datetime.fromisoformat(r["metrics_json"]["finished_at"]))
                   for r in client.get(f"/api/v1/projects/{pid}/test-runs/{run['id']}/results", headers=h).json()]
        assert max(s for s, _ in windows) < min(e for _, e in windows), "并行模式下各目标执行窗口应重叠"
        _SlowTarget.hits = []
        serial_body = {**body, "execution_mode": "serial"}
        serial_preview = client.post(f"/api/v1/projects/{pid}/case-runs/preview", headers=h, json=serial_body).json()
        serial = wait_case_run(
            client, h, pid,
            client.post(f"/api/v1/projects/{pid}/case-runs", headers=h, json={**serial_body, "preview_digest": serial_preview["preview_digest"]}).json()["id"],
        )
        rows = client.get(f"/api/v1/projects/{pid}/test-runs/{serial['id']}/results", headers=h).json()
        spans = sorted((r["metrics_json"]["started_at"], r["metrics_json"]["finished_at"]) for r in rows if not r["metrics_json"].get("shared_execution"))
        assert all(spans[i][1] <= spans[i + 1][0] for i in range(len(spans) - 1)), "串行模式不得重叠"
    finally:
        srv.shutdown()
