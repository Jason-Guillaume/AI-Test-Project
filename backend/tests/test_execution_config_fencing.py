"""G2 / D1 验收测试：配置冻结、环境/凭据/生产标记/嵌套场景变更围栏与双模式重跑安全校验。"""
from __future__ import annotations

import http.server
import json
import threading
from typing import Any

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import Job
from tests.conftest import create_admin_and_login
from tests.helpers.execution_helpers import wait_case_run


class _FenceTarget(http.server.BaseHTTPRequestHandler):
    hits: list[dict[str, Any]] = []
    lock = threading.Lock()

    def _reply(self, method: str) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8", errors="replace") if length else ""
        with self.lock:
            type(self).hits.append({"method": method, "path": self.path, "headers": dict(self.headers.items()), "body": body})
        raw = json.dumps({"ok": True}).encode()
        self.send_response(200)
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
    _, tok = create_admin_and_login(client, f"d1_{slug}", f"d1_{slug}@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org = client.post("/api/v1/organizations", headers=h, json={"name": f"组织-{slug}", "slug": f"d1-{slug}"}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org, "name": f"项目-{slug}", "key": slug[:6].upper()}).json()["id"]
    env_id = client.post(
        f"/api/v1/projects/{pid}/environments", headers=h,
        json={"name": "staging", "base_url": f"http://127.0.0.1:{port}", "headers": {"X-Env": "v1"}, "variables": {"ver": "v1"}},
    ).json()["id"]
    client.post(
        f"/api/v1/projects/{pid}/targets", headers=h,
        json={"scheme": "http", "host": "127.0.0.1", "port": port, "allow_active_scan": False, "note": "d1靶机"},
    )
    return h, pid, env_id


def _queue_run(client: TestClient, h: dict[str, str], pid: int, case_id: int, env_id: int) -> int:
    prev = client.post(f"/api/v1/projects/{pid}/case-runs/preview", headers=h, json={"case_ids": [case_id], "environment_id": env_id}).json()
    resp = client.post(
        f"/api/v1/projects/{pid}/case-runs", headers=h,
        json={"case_ids": [case_id], "environment_id": env_id, "preview_digest": prev["preview_digest"]},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def test_env_header_variable_production_and_credential_mutations_block_with_zero_io(client: TestClient) -> None:
    """确认后修改环境头/变量/生产标记（URL 不变）或吊销凭据，Worker 必须阻断且零出站请求。"""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FenceTarget)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    orig_dispatch = execution_engine.dispatch_pending_jobs
    try:
        h, pid, env_id = _setup(client, "mut", srv.server_address[1])
        cred_id = client.post(
            f"/api/v1/projects/{pid}/credentials", headers=h,
            json={"name": "LIVE_KEY", "kind": "api_key", "secret_value": "orig-key-1"},
        ).json()["id"]
        api_id = client.post(
            f"/api/v1/projects/{pid}/apis", headers=h,
            json={
                "name": "受控接口", "method": "POST", "path": "/items/{{ver}}",
                "headers": {"X-Api-Key": "{{cred.LIVE_KEY}}", "X-Static": "v1-hdr"},
                "body_type": "json", "body_content": {"stage": "v1"},
            },
        ).json()["id"]
        cid = client.post(
            f"/api/v1/projects/{pid}/test-cases", headers=h,
            json={"title": "D1 围栏矩阵", "case_type": "api", "api_definition_id": api_id},
        ).json()["id"]

        # 1) 环境 headers 变更（URL 不变）→ 拦截 + 零出站请求
        _FenceTarget.hits = []
        execution_engine.dispatch_pending_jobs = lambda: []  # type: ignore[assignment]
        r1 = _queue_run(client, h, pid, cid, env_id)
        client.patch(f"/api/v1/projects/{pid}/environments/{env_id}", headers=h, json={"headers": {"X-Env": "tampered"}})
        execution_engine.dispatch_pending_jobs = orig_dispatch  # type: ignore[assignment]
        execution_engine.dispatch_pending_jobs()
        done1 = wait_case_run(client, h, pid, r1)
        assert done1["status"] == "failed" and len(_FenceTarget.hits) == 0
        res1 = client.get(f"/api/v1/projects/{pid}/test-runs/{r1}/results", headers=h).json()[0]
        assert res1["metrics_json"]["fenced_blocked"] is True
        assert res1["metrics_json"]["intended_config_version"] and res1["metrics_json"]["observed_config_version"]

        # 2) 环境 variables 变更（URL 不变）→ 拦截 + 零出站请求
        _FenceTarget.hits = []
        execution_engine.dispatch_pending_jobs = lambda: []  # type: ignore[assignment]
        r2 = _queue_run(client, h, pid, cid, env_id)
        client.patch(f"/api/v1/projects/{pid}/environments/{env_id}", headers=h, json={"variables": {"ver": "v2"}})
        execution_engine.dispatch_pending_jobs = orig_dispatch  # type: ignore[assignment]
        execution_engine.dispatch_pending_jobs()
        assert wait_case_run(client, h, pid, r2)["status"] == "failed" and len(_FenceTarget.hits) == 0

        # 3) 非生产环境在排队期间升级为生产环境（URL 不变）→ 必须拦截 + 零出站请求
        _FenceTarget.hits = []
        execution_engine.dispatch_pending_jobs = lambda: []  # type: ignore[assignment]
        r3 = _queue_run(client, h, pid, cid, env_id)
        client.patch(f"/api/v1/projects/{pid}/environments/{env_id}", headers=h, json={"is_production": True})
        execution_engine.dispatch_pending_jobs = orig_dispatch  # type: ignore[assignment]
        execution_engine.dispatch_pending_jobs()
        assert wait_case_run(client, h, pid, r3)["status"] == "failed" and len(_FenceTarget.hits) == 0
        res3 = client.get(f"/api/v1/projects/{pid}/test-runs/{r3}/results", headers=h).json()[0]
        assert "生产环境" in res3["error_message"]

        # 恢复为非生产环境后，测试 4) 排队期间修改接口体与请求头 → 执行精确批准快照（非篡改后的实时接口）
        client.patch(f"/api/v1/projects/{pid}/environments/{env_id}", headers=h, json={"is_production": False})
        _FenceTarget.hits = []
        execution_engine.dispatch_pending_jobs = lambda: []  # type: ignore[assignment]
        r4 = _queue_run(client, h, pid, cid, env_id)
        client.patch(
            f"/api/v1/projects/{pid}/apis/{api_id}", headers=h,
            json={"headers": {"X-Api-Key": "{{cred.LIVE_KEY}}", "X-Static": "v2-mutated"}, "body_content": {"stage": "v2"}},
        )
        execution_engine.dispatch_pending_jobs = orig_dispatch  # type: ignore[assignment]
        execution_engine.dispatch_pending_jobs()
        done4 = wait_case_run(client, h, pid, r4)
        assert done4["status"] == "passed" and len(_FenceTarget.hits) == 1
        assert _FenceTarget.hits[0]["headers"].get("X-Static") == "v1-hdr"
        assert '"v1"' in _FenceTarget.hits[0]["body"]

        # 5) 排队期间吊销/删除凭据 → 拦截 + 零出站请求
        _FenceTarget.hits = []
        execution_engine.dispatch_pending_jobs = lambda: []  # type: ignore[assignment]
        r5 = _queue_run(client, h, pid, cid, env_id)
        client.delete(f"/api/v1/projects/{pid}/credentials/{cred_id}", headers=h)
        execution_engine.dispatch_pending_jobs = orig_dispatch  # type: ignore[assignment]
        execution_engine.dispatch_pending_jobs()
        assert wait_case_run(client, h, pid, r5)["status"] == "failed" and len(_FenceTarget.hits) == 0
    finally:
        execution_engine.dispatch_pending_jobs = orig_dispatch  # type: ignore[assignment]
        srv.shutdown()


def test_nested_scenario_deletion_legacy_manifest_and_rerun_guards(client: TestClient) -> None:
    """嵌套场景子接口删除、无快照旧清单、以及原清单/当前版本重跑均遵循同等安全围栏。"""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FenceTarget)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    orig_dispatch = execution_engine.dispatch_pending_jobs
    try:
        h, pid, env_id = _setup(client, "scen", srv.server_address[1])
        api_setup = client.post(f"/api/v1/projects/{pid}/apis", headers=h, json={"name": "准备接口", "method": "GET", "path": "/setup"}).json()["id"]
        api_main = client.post(f"/api/v1/projects/{pid}/apis", headers=h, json={"name": "主接口", "method": "GET", "path": "/main"}).json()["id"]
        sc_id = client.post(
            f"/api/v1/projects/{pid}/scenarios", headers=h,
            json={
                "name": "两步场景",
                "setup_steps": [{"step_id": "s0", "name": "准备", "type": "api", "api_definition_id": api_setup}],
                "steps": [{"step_id": "s1", "name": "主流程", "type": "api", "api_definition_id": api_main}],
            },
        ).json()["id"]
        cid = client.post(
            f"/api/v1/projects/{pid}/test-cases", headers=h,
            json={"title": "场景围栏用例", "case_type": "api", "scenario_id": sc_id},
        ).json()["id"]

        # 1) 排队后删除场景内嵌接口 → 零出站请求
        _FenceTarget.hits = []
        execution_engine.dispatch_pending_jobs = lambda: []  # type: ignore[assignment]
        r_sc = _queue_run(client, h, pid, cid, env_id)
        client.delete(f"/api/v1/projects/{pid}/apis/{api_main}", headers=h)
        execution_engine.dispatch_pending_jobs = orig_dispatch  # type: ignore[assignment]
        execution_engine.dispatch_pending_jobs()
        done_sc = wait_case_run(client, h, pid, r_sc)
        assert done_sc["status"] == "failed" and len(_FenceTarget.hits) == 0

        # 2) 旧版无 snapshot_id 任务不得静默回退到可变对象，必须 fail-closed 拦截
        api_ok = client.post(f"/api/v1/projects/{pid}/apis", headers=h, json={"name": "单接口", "method": "GET", "path": "/ok"}).json()["id"]
        c_ok = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "旧清单拦截", "case_type": "api", "api_definition_id": api_ok}).json()["id"]
        _FenceTarget.hits = []
        execution_engine.dispatch_pending_jobs = lambda: []  # type: ignore[assignment]
        r_leg = _queue_run(client, h, pid, c_ok, env_id)
        with SessionLocal() as db:
            job = db.query(Job).filter(Job.payload["run_id"].astext == str(r_leg)).one()
            job.payload = {k: v for k, v in job.payload.items() if k != "snapshot_id"}
            db.commit()
        execution_engine.dispatch_pending_jobs = orig_dispatch  # type: ignore[assignment]
        execution_engine.dispatch_pending_jobs()
        done_leg = wait_case_run(client, h, pid, r_leg)
        assert done_leg["status"] == "failed" and len(_FenceTarget.hits) == 0

        # 3) 失败重跑：current_version 缺少 preview_digest 返回 422；original_manifest 环境漂移返回 409
        bad_api = client.post(f"/api/v1/projects/{pid}/apis", headers=h, json={"name": "断言失败接口", "method": "GET", "path": "/fail-assert"}).json()["id"]
        c_fail = client.post(
            f"/api/v1/projects/{pid}/test-cases", headers=h,
            json={"title": "失败重跑用例", "case_type": "api", "api_definition_id": bad_api, "assertions": [{"type": "status_code", "expected": 201}]},
        ).json()["id"]
        src_id = _queue_run(client, h, pid, c_fail, env_id)
        assert wait_case_run(client, h, pid, src_id)["status"] == "failed"

        no_prev = client.post(f"/api/v1/projects/{pid}/test-runs/{src_id}/rerun-failed", headers=h, json={"mode": "current_version"})
        assert no_prev.status_code == 422 and no_prev.json()["code"] == "PREVIEW_DIGEST_REQUIRED"

        fresh = no_prev.json()["details"]["fresh_preview"]["preview_digest"]
        ok_curr = client.post(
            f"/api/v1/projects/{pid}/test-runs/{src_id}/rerun-failed", headers=h,
            json={"mode": "current_version", "preview_digest": fresh},
        )
        assert ok_curr.status_code == 201
        wait_case_run(client, h, pid, ok_curr.json()["id"])

        # 环境漂移后 original_manifest 重跑必须拦截 409
        client.patch(f"/api/v1/projects/{pid}/environments/{env_id}", headers=h, json={"headers": {"X-Env": "drifted"}})
        drift_orig = client.post(f"/api/v1/projects/{pid}/test-runs/{src_id}/rerun-failed", headers=h, json={"mode": "original_manifest"})
        assert drift_orig.status_code == 409 and drift_orig.json()["code"] == "RERUN_ENV_CONFIG_DRIFT"
    finally:
        execution_engine.dispatch_pending_jobs = orig_dispatch  # type: ignore[assignment]
        srv.shutdown()
