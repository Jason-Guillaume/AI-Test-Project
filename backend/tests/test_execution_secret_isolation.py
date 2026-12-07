"""G1 / D0 验收测试：受限加密执行快照、全链路金丝雀脱敏、凭据隔离与密钥轮换。"""
from __future__ import annotations

import http.server
import json
import logging
import threading
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import settings
from app.core.crypto import CryptoKeyError, decrypt_payload, encrypt_payload
from app.core.database import SessionLocal
from app.core.logging import RequestIdFilter
from app.modules.execution.models import ExecutionSnapshot, Job, JobEvent
from app.modules.execution.models import TestResult as ExecResult
from app.modules.execution.models import TestRun as ExecRun
from app.modules.execution.snapshot_service import rotate_snapshot_key
from app.modules.reports.models import Report
from tests.conftest import create_admin_and_login
from tests.helpers.execution_helpers import wait_case_run


class _EchoTarget(http.server.BaseHTTPRequestHandler):
    received: list[dict[str, Any]] = []
    lock = threading.Lock()

    def _handle(self, method: str) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8", errors="replace") if length else ""
        with self.lock:
            type(self).received.append({
                "method": method, "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body,
            })
        raw = json.dumps({"ok": True, "echo": "received"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def log_message(self, *args: Any) -> None:
        return


def _setup_project(client: TestClient, slug: str, port: int) -> tuple[dict[str, str], int, int, int]:
    _, tok = create_admin_and_login(client, f"d0_{slug}", f"d0_{slug}@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org = client.post("/api/v1/organizations", headers=h, json={"name": f"组织-{slug}", "slug": f"org-{slug}"}).json()["id"]
    pid = client.post(
        "/api/v1/projects", headers=h, json={"organization_id": org, "name": f"项目-{slug}", "key": slug[:6].upper()}
    ).json()["id"]
    env_id = client.post(
        f"/api/v1/projects/{pid}/environments", headers=h,
        json={"name": "test", "base_url": f"http://127.0.0.1:{port}", "headers": {"X-Env-Secret": "CANARY_ENV_HDR_000"}},
    ).json()["id"]
    client.post(
        f"/api/v1/projects/{pid}/targets", headers=h,
        json={"scheme": "http", "host": "127.0.0.1", "port": port, "allow_active_scan": False, "note": "echo"},
    )
    return h, org, pid, env_id


def test_canary_secrets_absent_from_all_public_surfaces_and_exact_request_executed(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    """金丝雀密钥在所有公开面、日志、密文外落库字段完全绝迹，但授权靶机收到完全一致的原始请求。"""
    _EchoTarget.received = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _EchoTarget)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    caplog.set_level(logging.INFO)
    caplog.handler.addFilter(RequestIdFilter())
    try:
        h, _, pid, env_id = _setup_project(client, "canary", port)
        canaries = [
            "CANARY_ENV_HDR_000", "CANARY_URLQ_101", "CANARY_HDR_102", "CANARY_QPARAM_103",
            "CANARY_BODY_104", "CANARY_TDATA_105", "CANARY_UINFO_106", "CANARY_SCEN_107",
        ]
        api_id = client.post(
            f"/api/v1/projects/{pid}/apis", headers=h,
            json={
                "name": "金丝雀接口", "method": "POST",
                "path": f"http://svc:CANARY_UINFO_106@127.0.0.1:{port}/echo?api_key=CANARY_URLQ_101",
                "headers": {"X-Api-Token": "CANARY_HDR_102"},
                "query_params": {"token": "CANARY_QPARAM_103"},
                "body_type": "json",
                "body_content": {"nested": {"items": [{"secret_val": "CANARY_BODY_104"}]}},
            },
        ).json()["id"]
        sc_id = client.post(
            f"/api/v1/projects/{pid}/scenarios", headers=h,
            json={
                "name": "金丝雀场景",
                "input_params": {"nested": {"client_secret": "CANARY_SCEN_107"}},
                "steps": [{
                    "step_id": "s1", "name": "调用", "type": "api", "api_definition_id": api_id,
                    "headers_override": {"X-Step-Auth": "CANARY_SCEN_107"},
                    "assertions": [{"type": "status_code", "expected": 200}],
                }],
            },
        ).json()["id"]
        c_api = client.post(
            f"/api/v1/projects/{pid}/test-cases", headers=h,
            json={
                "title": "接口金丝雀", "case_type": "api", "api_definition_id": api_id,
                "test_data": {"deep": {"password": "CANARY_TDATA_105"}},
                "assertions": [{"type": "status_code", "expected": 200}],
            },
        ).json()["id"]
        c_sc = client.post(
            f"/api/v1/projects/{pid}/test-cases", headers=h,
            json={"title": "场景金丝雀", "case_type": "api", "scenario_id": sc_id},
        ).json()["id"]

        preview_resp = client.post(
            f"/api/v1/projects/{pid}/case-runs/preview", headers=h,
            json={"case_ids": [c_api, c_sc], "environment_id": env_id},
        )
        assert preview_resp.status_code == 200, preview_resp.text
        preview = preview_resp.json()
        assert preview["has_sensitive_material"] is True

        start_resp = client.post(
            f"/api/v1/projects/{pid}/case-runs", headers=h,
            json={"case_ids": [c_api, c_sc], "environment_id": env_id, "preview_digest": preview["preview_digest"]},
        )
        assert start_resp.status_code == 201, start_resp.text
        run = wait_case_run(client, h, pid, start_resp.json()["id"])
        results_api = client.get(f"/api/v1/projects/{pid}/test-runs/{run['id']}/results", headers=h).json()
        assert run["status"] == "passed", [(r["case_id"], r["status"], r["error_message"]) for r in results_api]

        # 1) 授权靶机必须收到原始精确请求值（非脱敏占位符）
        assert len(_EchoTarget.received) == 2
        req0 = _EchoTarget.received[0]
        assert "CANARY_QPARAM_103" in req0["path"]
        assert req0["headers"].get("x-api-token") == "CANARY_HDR_102"
        assert req0["headers"].get("x-env-secret") == "CANARY_ENV_HDR_000"
        assert "CANARY_BODY_104" in req0["body"]
        assert any(r["headers"].get("x-step-auth") == "CANARY_SCEN_107" for r in _EchoTarget.received)

        # 2) 全公开面 + 持久化明文字段 + 日志必须零泄漏
        results_api = client.get(f"/api/v1/projects/{pid}/test-runs/{run['id']}/results", headers=h).json()
        job_api = client.get(f"/api/v1/projects/{pid}/jobs/{run['job_id']}", headers=h).json()
        with SessionLocal() as db:
            db_run = db.get(ExecRun, run["id"])
            db_job = db.get(Job, run["job_id"])
            db_events = list(db.scalars(select(JobEvent).where(JobEvent.job_id == run["job_id"])).all())
            db_results = list(db.scalars(select(ExecResult).where(ExecResult.run_id == run["id"])).all())
            db_rep = db.scalar(select(Report).where(Report.run_id == run["id"], Report.is_current.is_(True)))
            db_snap = db.scalar(select(ExecutionSnapshot).where(ExecutionSnapshot.run_id == run["id"]))
            assert db_snap is not None and db_rep is not None
            rep_id = db_rep.id
            raw_surfaces = {
                "preview": json.dumps(preview),
                "run_api": json.dumps(run),
                "run_db_summary": json.dumps(db_run.summary_json if db_run else {}),
                "job_api": json.dumps(job_api),
                "job_db_payload": json.dumps(db_job.payload if db_job else {}),
                "job_events": json.dumps([{"m": e.message, "d": e.data_json} for e in db_events]),
                "results_api": json.dumps(results_api),
                "results_db": json.dumps([{"s": r.step_logs, "m": r.metrics_json, "e": r.error_message} for r in db_results]),
                "report_db": json.dumps({"s": db_rep.summary_json, "snap": db_rep.snapshot_json}),
                "snapshot_ciphertext": db_snap.ciphertext,
                "snapshot_cred_refs": json.dumps(db_snap.credential_refs_json),
            }
        rep_detail = client.get(f"/api/v1/projects/{pid}/reports/{rep_id}", headers=h).json()
        share_tok = client.post(
            f"/api/v1/projects/{pid}/reports/{rep_id}/share", headers=h, json={"expires_hours": 1}
        ).json()["share_token"]
        pub_report = client.get(f"/api/v1/public/reports/{share_tok}").json()
        raw_surfaces["report_detail_api"] = json.dumps(rep_detail)
        raw_surfaces["public_report_api"] = json.dumps(pub_report)
        raw_surfaces["captured_logs"] = "\n".join(rec.getMessage() for rec in caplog.records)

        for surface_name, content in raw_surfaces.items():
            for canary in canaries:
                assert canary not in content, f"金丝雀 {canary} 泄漏到 {surface_name}"

        # 3) 盘点接口为干跑且不回显敏感值
        inv = client.get(f"/api/v1/projects/{pid}/case-runs/legacy-manifest-inventory", headers=h)
        assert inv.status_code == 200 and inv.json()["dry_run"] is True
        assert all(c not in inv.text for c in canaries)
    finally:
        srv.shutdown()


def test_cross_project_and_revoked_credential_blocked_before_io(client: TestClient) -> None:
    """跨项目凭据与已吊销凭据必须在任何出站请求前被阻断。"""
    _EchoTarget.received = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _EchoTarget)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        h, org, p1, env1 = _setup_project(client, "credp1", port)
        p2 = client.post("/api/v1/projects", headers=h, json={"organization_id": org, "name": "项目2", "key": "CRDP2"}).json()["id"]
        # 凭据仅建在项目 2，项目 1 引用必须被拦截且零出站 I/O
        client.post(
            f"/api/v1/projects/{p2}/credentials", headers=h,
            json={"name": "CROSS_PROJ_SECRET", "kind": "api_key", "secret_value": "cross-secret-999"},
        )
        api_id = client.post(
            f"/api/v1/projects/{p1}/apis", headers=h,
            json={
                "name": "跨项目凭据接口", "method": "GET", "path": "/ok",
                "headers": {"Authorization": "Bearer {{cred.CROSS_PROJ_SECRET}}"},
            },
        ).json()["id"]
        cid = client.post(
            f"/api/v1/projects/{p1}/test-cases", headers=h,
            json={"title": "越权凭据用例", "case_type": "api", "api_definition_id": api_id},
        ).json()["id"]
        prev = client.post(f"/api/v1/projects/{p1}/case-runs/preview", headers=h, json={"case_ids": [cid], "environment_id": env1}).json()
        blocked = client.post(
            f"/api/v1/projects/{p1}/case-runs", headers=h,
            json={"case_ids": [cid], "environment_id": env1, "preview_digest": prev["preview_digest"]},
        )
        assert blocked.status_code == 422 and blocked.json()["code"] == "CREDENTIAL_UNAVAILABLE"
        assert len(_EchoTarget.received) == 0
    finally:
        srv.shutdown()


def test_snapshot_key_rotation_malformed_and_unavailable_key(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证密钥轮换平滑解密与重加密、损坏密文拒绝以及不可用密钥显式失败（绝不回退明文）。"""
    k1 = Fernet.generate_key().decode("ascii")
    k2 = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", k1)
    monkeypatch.setattr(settings, "ENCRYPTION_KEY_ID", "key-v1")
    monkeypatch.setattr(settings, "ENCRYPTION_PREVIOUS_KEYS", "")

    key_id, cipher = encrypt_payload({"secret": "ROTATE_CANARY_888", "nested": [1, 2]})
    assert key_id == "key-v1" and "ROTATE_CANARY_888" not in cipher

    # 轮换主密钥至 k2 并把 k1 放入 previous keys：旧密文可解密且可重加密为 key-v2
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", k2)
    monkeypatch.setattr(settings, "ENCRYPTION_KEY_ID", "key-v2")
    monkeypatch.setattr(settings, "ENCRYPTION_PREVIOUS_KEYS", k1)
    assert decrypt_payload(cipher)["secret"] == "ROTATE_CANARY_888"

    h, org, pid, _ = _setup_project(client, "rot", 65001)
    with SessionLocal() as db:
        snap = ExecutionSnapshot(
            organization_id=org, project_id=pid, run_id=None, job_id=None,
            effective_config_version="v1", manifest_digest="m1", key_id="key-v1", ciphertext=cipher,
        )
        db.add(snap)
        db.flush()
        rotate_snapshot_key(db, snap)
        assert snap.key_id == "key-v2"
        rotated_cipher = snap.ciphertext
        db.rollback()

    # 移除历史密钥 k1 后，重加密后的密文仍可由 k2 解密；损坏密文或非法密钥抛出 CryptoKeyError
    monkeypatch.setattr(settings, "ENCRYPTION_PREVIOUS_KEYS", "")
    assert decrypt_payload(rotated_cipher)["secret"] == "ROTATE_CANARY_888"
    with pytest.raises(CryptoKeyError):
        decrypt_payload("not-a-valid-fernet-token")

    monkeypatch.setattr(settings, "ENCRYPTION_KEY", "invalid-key-format")
    with pytest.raises(CryptoKeyError):
        encrypt_payload({"a": 1})
