"""C1 不可变执行意图、预览摘要防漂移、作用域幂等与 Worker 版本围栏回归测试。"""
from __future__ import annotations

import http.server
import json
import threading
from typing import Any

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import Job, TestRun
from tests.conftest import create_admin_and_login
from tests.helpers.execution_helpers import wait_case_run


class _CaptureTarget(http.server.BaseHTTPRequestHandler):
    requests: list[tuple[str, str, str]] = []
    lock = threading.Lock()

    def _reply(self, method: str) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8", errors="replace") if length else ""
        with self.lock:
            type(self).requests.append((method, self.path, body))
        if self.path == "/v2-new-path":
            raw = json.dumps({"version": "v2"}).encode()
            code = 200
        elif self.path == "/v1-path":
            raw = json.dumps({"version": "v1"}).encode()
            code = 200
        else:
            raw = json.dumps({"ok": True, "path": self.path, "body": body}).encode()
            code = 200
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        self._reply("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._reply("POST")

    def log_message(self, *args: Any) -> None:
        return


def _setup(client: TestClient, slug: str, port: int) -> tuple[dict[str, str], int, int]:
    _, tok = create_admin_and_login(client, f"u_{slug}", f"u_{slug}@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org = client.post("/api/v1/organizations", headers=h, json={"name": f"组织-{slug}", "slug": slug}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org, "name": f"项目-{slug}", "key": slug[:6].upper()}).json()["id"]
    env_id = client.post(
        f"/api/v1/projects/{pid}/environments",
        headers=h,
        json={"name": "staging", "base_url": f"http://127.0.0.1:{port}", "is_default": True},
    ).json()["id"]
    client.post(
        f"/api/v1/projects/{pid}/targets",
        headers=h,
        json={"scheme": "http", "host": "127.0.0.1", "port": port, "allow_active_scan": False, "note": "c1靶机"},
    )
    return h, pid, env_id


def test_preview_drift_returns_409_with_fresh_preview_and_zero_http_calls(client: TestClient) -> None:
    _CaptureTarget.requests = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _CaptureTarget)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        h, pid, env_id = _setup(client, "c1drift", srv.server_address[1])
        api_id = client.post(
            f"/api/v1/projects/{pid}/apis",
            headers=h,
            json={"name": "查询订单", "method": "GET", "path": "/v1-path", "headers": {"X-Api-Token": "top-secret-999"}},
        ).json()["id"]
        cid = client.post(
            f"/api/v1/projects/{pid}/test-cases",
            headers=h,
            json={"title": "订单查询", "case_type": "api", "api_definition_id": api_id, "assertions": [{"type": "status_code", "expected": 200}]},
        ).json()["id"]
        eset_id = client.post(
            f"/api/v1/projects/{pid}/execution-sets", headers=h, json={"name": "核心集", "members": [{"case_id": cid}]}
        ).json()["id"]

        preview = client.post(
            f"/api/v1/projects/{pid}/case-runs/preview",
            headers=h,
            json={"execution_set_id": eset_id, "environment_id": env_id},
        ).json()
        digest = preview["preview_digest"]
        assert digest and len(digest) == 64

        # 1) 预览后修改用例断言 → 409 PREVIEW_STALE_CONFLICT 且零外部请求
        client.patch(f"/api/v1/projects/{pid}/test-cases/{cid}", headers=h, json={"title": "订单查询-已改"})
        stale_case = client.post(
            f"/api/v1/projects/{pid}/case-runs",
            headers=h,
            json={"execution_set_id": eset_id, "environment_id": env_id, "preview_digest": digest},
        )
        assert stale_case.status_code == 409 and stale_case.json()["code"] == "PREVIEW_STALE_CONFLICT"
        fresh_digest = stale_case.json()["details"]["fresh_preview"]["preview_digest"]
        assert fresh_digest != digest and len(_CaptureTarget.requests) == 0

        # 2) 修改接口定义 → 409
        client.patch(f"/api/v1/projects/{pid}/apis/{api_id}", headers=h, json={"path": "/v2-new-path"})
        stale_api = client.post(
            f"/api/v1/projects/{pid}/case-runs",
            headers=h,
            json={"execution_set_id": eset_id, "environment_id": env_id, "preview_digest": fresh_digest},
        )
        assert stale_api.status_code == 409 and len(_CaptureTarget.requests) == 0
        fresh_digest = stale_api.json()["details"]["fresh_preview"]["preview_digest"]

        # 3) 修改执行集版本 → 409
        client.patch(f"/api/v1/projects/{pid}/execution-sets/{eset_id}", headers=h, json={"name": "核心集-v2"})
        stale_set = client.post(
            f"/api/v1/projects/{pid}/case-runs",
            headers=h,
            json={"execution_set_id": eset_id, "environment_id": env_id, "preview_digest": fresh_digest},
        )
        assert stale_set.status_code == 409 and len(_CaptureTarget.requests) == 0
        fresh_digest = stale_set.json()["details"]["fresh_preview"]["preview_digest"]

        # 4) 修改环境配置 → 409
        client.patch(f"/api/v1/projects/{pid}/environments/{env_id}", headers=h, json={"variables": {"k": "changed"}})
        stale_env = client.post(
            f"/api/v1/projects/{pid}/case-runs",
            headers=h,
            json={"execution_set_id": eset_id, "environment_id": env_id, "preview_digest": fresh_digest},
        )
        assert stale_env.status_code == 409 and len(_CaptureTarget.requests) == 0
        final_digest = stale_env.json()["details"]["fresh_preview"]["preview_digest"]

        # 5) 使用最新 digest 成功启动并校验密钥不落入 job.payload / run.summary_json
        started = client.post(
            f"/api/v1/projects/{pid}/case-runs",
            headers=h,
            json={"execution_set_id": eset_id, "environment_id": env_id, "preview_digest": final_digest, "idempotency_key": "k-1"},
        )
        assert started.status_code == 201, started.text
        run = wait_case_run(client, h, pid, started.json()["id"])
        assert run["status"] == "passed"
        assert "top-secret-999" not in json.dumps(run["summary_json"])
        with SessionLocal() as db:
            job = db.get(Job, run["job_id"])
            assert job is not None and "top-secret-999" not in json.dumps(job.payload)

        # 6) 同键同意图重放返回原运行；同键不同载荷返回 409
        replay = client.post(
            f"/api/v1/projects/{pid}/case-runs",
            headers=h,
            json={"execution_set_id": eset_id, "environment_id": env_id, "preview_digest": final_digest, "idempotency_key": "k-1"},
        )
        assert replay.status_code == 201 and replay.json()["id"] == run["id"]
        conflict = client.post(
            f"/api/v1/projects/{pid}/case-runs",
            headers=h,
            json={"execution_set_id": eset_id, "environment_id": env_id, "preview_digest": final_digest, "idempotency_key": "k-1", "name": "不同意图"},
        )
        assert conflict.status_code == 409 and conflict.json()["code"] == "IDEMPOTENCY_KEY_CONFLICT"
    finally:
        srv.shutdown()


def test_worker_executes_frozen_snapshot_and_fences_env_drift(client: TestClient) -> None:
    _CaptureTarget.requests = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _CaptureTarget)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    orig_dispatch = execution_engine.dispatch_pending_jobs
    try:
        h, pid, env_id = _setup(client, "c1queue", srv.server_address[1])
        api_id = client.post(f"/api/v1/projects/{pid}/apis", headers=h, json={"name": "v1接口", "method": "GET", "path": "/v1-path"}).json()["id"]
        cid = client.post(
            f"/api/v1/projects/{pid}/test-cases",
            headers=h,
            json={"title": "快照校验", "case_type": "api", "api_definition_id": api_id, "assertions": [{"type": "status_code", "expected": 200}]},
        ).json()["id"]

        # 暂停派发模拟排队延迟：排队后修改接口路径为 /v2-new-path，Worker 必须仍执行快照中的 /v1-path
        p1 = client.post(f"/api/v1/projects/{pid}/case-runs/preview", headers=h, json={"case_ids": [cid], "environment_id": env_id}).json()
        execution_engine.dispatch_pending_jobs = lambda: []  # type: ignore[assignment]
        run_id = client.post(
            f"/api/v1/projects/{pid}/case-runs", headers=h,
            json={"case_ids": [cid], "environment_id": env_id, "preview_digest": p1["preview_digest"]},
        ).json()["id"]
        client.patch(f"/api/v1/projects/{pid}/apis/{api_id}", headers=h, json={"path": "/v2-new-path"})

        execution_engine.dispatch_pending_jobs = orig_dispatch  # type: ignore[assignment]
        execution_engine.dispatch_pending_jobs()
        done = wait_case_run(client, h, pid, run_id)
        assert done["status"] == "passed"
        assert [p for _, p, _ in _CaptureTarget.requests] == ["/v1-path"]

        # 排队后篡改环境 base_url → Worker 围栏拦截，零外部请求
        _CaptureTarget.requests = []
        p2 = client.post(f"/api/v1/projects/{pid}/case-runs/preview", headers=h, json={"case_ids": [cid], "environment_id": env_id}).json()
        execution_engine.dispatch_pending_jobs = lambda: []  # type: ignore[assignment]
        run2_id = client.post(
            f"/api/v1/projects/{pid}/case-runs", headers=h,
            json={"case_ids": [cid], "environment_id": env_id, "preview_digest": p2["preview_digest"]},
        ).json()["id"]
        client.patch(f"/api/v1/projects/{pid}/environments/{env_id}", headers=h, json={"base_url": f"http://127.0.0.1:{srv.server_address[1]}/hijacked"})
        execution_engine.dispatch_pending_jobs = orig_dispatch  # type: ignore[assignment]
        execution_engine.dispatch_pending_jobs()
        fenced = wait_case_run(client, h, pid, run2_id)
        assert fenced["status"] == "failed" and len(_CaptureTarget.requests) == 0
        res2 = client.get(f"/api/v1/projects/{pid}/test-runs/{run2_id}/results", headers=h).json()[0]
        assert res2["metrics_json"].get("fenced_blocked") is True
    finally:
        execution_engine.dispatch_pending_jobs = orig_dispatch  # type: ignore[assignment]
        srv.shutdown()


def test_side_effectful_post_and_distinct_data_are_not_deduped(client: TestClient) -> None:
    _CaptureTarget.requests = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _CaptureTarget)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        h, pid, env_id = _setup(client, "c1dedupe", srv.server_address[1])
        post_api = client.post(
            f"/api/v1/projects/{pid}/apis",
            headers=h,
            json={"name": "创建订单", "method": "POST", "path": "/orders", "body_type": "json"},
        ).json()["id"]
        get_api = client.post(
            f"/api/v1/projects/{pid}/apis",
            headers=h,
            json={"name": "查商品", "method": "GET", "path": "/items/{{sku}}"},
        ).json()["id"]

        # 两条非幂等 POST 用例即使数据相同也不得共享去重（避免吞掉副作用）
        p1 = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "下单1", "case_type": "api", "api_definition_id": post_api, "is_idempotent": False}).json()["id"]
        p2 = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "下单2", "case_type": "api", "api_definition_id": post_api, "is_idempotent": False}).json()["id"]
        # 两条 GET 用例参数不同也不得去重
        g1 = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "查A", "case_type": "api", "api_definition_id": get_api, "test_data": {"sku": "A"}}).json()["id"]
        g2 = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "查B", "case_type": "api", "api_definition_id": get_api, "test_data": {"sku": "B"}}).json()["id"]

        preview = client.post(
            f"/api/v1/projects/{pid}/case-runs/preview",
            headers=h,
            json={"case_ids": [p1, p2, g1, g2], "environment_id": env_id},
        ).json()
        assert preview["auto_count"] == 4 and preview["unique_auto_target_count"] == 4

        run = wait_case_run(
            client, h, pid,
            client.post(
                f"/api/v1/projects/{pid}/case-runs", headers=h,
                json={"case_ids": [p1, p2, g1, g2], "environment_id": env_id, "preview_digest": preview["preview_digest"]},
            ).json()["id"],
        )
        assert run["status"] == "passed" and len(_CaptureTarget.requests) == 4
        with SessionLocal() as db:
            run_row = db.get(TestRun, run["id"])
            assert run_row is not None and run_row.summary_json.get("manifest_digest")
    finally:
        srv.shutdown()
