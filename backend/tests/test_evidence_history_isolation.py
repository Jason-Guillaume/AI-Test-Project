"""G3 / D2 验收测试：版本化证据历史防篡改、分环境独立裁决与需求覆盖率一致口径。"""
from __future__ import annotations

import http.server
import json
import threading
import time
from typing import Any

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.execution.models import TestResult as ExecResult
from app.modules.execution.models import TestRun as ExecRun
from app.modules.execution.service import ExecutionService
from app.modules.test_management.asset_models import AutomationTest
from tests.conftest import create_admin_and_login
from tests.helpers.execution_helpers import wait_case_run


class _OkTarget(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        code = 500 if self.path.startswith("/fail") else 200
        raw = json.dumps({"ok": code == 200}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args: Any) -> None:
        return


def _setup(client: TestClient, slug: str, port: int) -> tuple[dict[str, str], int, int, int, int]:
    uid, tok = create_admin_and_login(client, f"d2_{slug}", f"d2_{slug}@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org = client.post("/api/v1/organizations", headers=h, json={"name": f"组织-{slug}", "slug": f"d2-{slug}"}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org, "name": f"项目-{slug}", "key": slug[:6].upper()}).json()["id"]
    env_test = client.post(f"/api/v1/projects/{pid}/environments", headers=h, json={"name": "test", "base_url": f"http://127.0.0.1:{port}"}).json()["id"]
    env_pre = client.post(f"/api/v1/projects/{pid}/environments", headers=h, json={"name": "preprod", "base_url": f"http://127.0.0.1:{port}"}).json()["id"]
    client.post(f"/api/v1/projects/{pid}/targets", headers=h, json={"scheme": "http", "host": "127.0.0.1", "port": port, "allow_active_scan": False, "note": "d2"})
    return h, org, pid, env_test, env_pre


def _run_link(client: TestClient, h: dict[str, str], pid: int, case_id: int, env_id: int, link_ids: list[int]) -> dict[str, Any]:
    prev = client.post(
        f"/api/v1/projects/{pid}/case-runs/preview", headers=h,
        json={"case_ids": [case_id], "environment_id": env_id, "link_ids": link_ids},
    ).json()
    resp = client.post(
        f"/api/v1/projects/{pid}/case-runs", headers=h,
        json={"case_ids": [case_id], "environment_id": env_id, "link_ids": link_ids, "preview_digest": prev["preview_digest"]},
    )
    assert resp.status_code == 201, resp.text
    return wait_case_run(client, h, pid, resp.json()["id"])


def test_mixed_environment_never_synthesizes_pass_and_coverage_agrees(client: TestClient) -> None:
    """API 在 test 通过、第二必选绑定在 preprod 通过 → 两个环境均不得判通过，需求覆盖率同步为 0。"""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _OkTarget)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        h, _, pid, env_test, env_pre = _setup(client, "mix", srv.server_address[1])
        req_id = client.post(f"/api/v1/projects/{pid}/test-requirements", headers=h, json={"code": "REQ-D2-1", "title": "跨环境防拼凑"}).json()["id"]
        a1 = client.post(f"/api/v1/projects/{pid}/apis", headers=h, json={"name": "API部分", "method": "GET", "path": "/api-ok"}).json()["id"]
        a2 = client.post(f"/api/v1/projects/{pid}/apis", headers=h, json={"name": "第二必选", "method": "GET", "path": "/ui-ok"}).json()["id"]
        cid = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "双必选跨环境", "requirement_id": req_id}).json()["id"]
        lk1 = client.post(f"/api/v1/projects/{pid}/test-cases/{cid}/execution-links", headers=h, json={"asset_type": "api_definition", "asset_id": a1, "coverage_role": "partial", "is_required": True}).json()["id"]
        lk2 = client.post(f"/api/v1/projects/{pid}/test-cases/{cid}/execution-links", headers=h, json={"asset_type": "api_definition", "asset_id": a2, "coverage_role": "full", "is_required": True}).json()["id"]

        # test 环境仅跑 lk1，preprod 环境仅跑 lk2
        _run_link(client, h, pid, cid, env_test, [lk1])
        _run_link(client, h, pid, cid, env_pre, [lk2])

        hist_all = client.get(f"/api/v1/projects/{pid}/test-cases/{cid}/execution-history", headers=h).json()
        assert hist_all["derived_status"] == "needs_verification"
        assert hist_all["current_version_verified"] is False
        assert len(hist_all["environment_verdicts"]) == 2
        assert all(ev["status"] == "needs_verification" for ev in hist_all["environment_verdicts"])

        assert client.get(f"/api/v1/projects/{pid}/test-cases/{cid}/execution-history", headers=h, params={"environment_id": env_test}).json()["derived_status"] == "needs_verification"
        assert client.get(f"/api/v1/projects/{pid}/test-cases/{cid}/execution-history", headers=h, params={"environment_id": env_pre}).json()["derived_status"] == "needs_verification"

        # 需求覆盖率与用例覆盖率必须一致：verified_pass_cases == 0
        req_cov = client.get(f"/api/v1/projects/{pid}/test-coverage", headers=h).json()
        exec_cov = client.get(f"/api/v1/projects/{pid}/test-coverage/execution", headers=h).json()
        assert req_cov["verified_pass_cases"] == 0 and exec_cov["verified_pass_cases"] == 0

        # 仅当在 test 环境补齐 lk2 后，test 环境独立通过，preprod 仍未通过，未指定环境仍不得误判全通过
        _run_link(client, h, pid, cid, env_test, [lk2])
        assert client.get(f"/api/v1/projects/{pid}/test-cases/{cid}/execution-history", headers=h, params={"environment_id": env_test}).json()["derived_status"] == "passed"
        assert client.get(f"/api/v1/projects/{pid}/test-cases/{cid}/execution-history", headers=h, params={"environment_id": env_pre}).json()["derived_status"] == "needs_verification"
        assert client.get(f"/api/v1/projects/{pid}/test-coverage", headers=h, params={"environment_id": env_test}).json()["verified_pass_cases"] == 1
        assert client.get(f"/api/v1/projects/{pid}/test-coverage", headers=h, params={"environment_id": env_pre}).json()["verified_pass_cases"] == 0
    finally:
        srv.shutdown()


def test_binding_delete_revision_and_code_link_no_silent_promotion(client: TestClient) -> None:
    """绑定删除/修订后保留历史但不算当前通过；代码自动化绑定从 partial 改 full 绝不静默提升旧结果。"""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _OkTarget)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        h, org, pid, env_test, _ = _setup(client, "ver", srv.server_address[1])
        api_id = client.post(f"/api/v1/projects/{pid}/apis", headers=h, json={"name": "直接接口", "method": "GET", "path": "/ok"}).json()["id"]
        c_dir = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "删除绑定防误判"}).json()["id"]
        lk_dir = client.post(f"/api/v1/projects/{pid}/test-cases/{c_dir}/execution-links", headers=h, json={"asset_type": "api_definition", "asset_id": api_id, "coverage_role": "full"}).json()["id"]
        _run_link(client, h, pid, c_dir, env_test, [lk_dir])
        assert client.get(f"/api/v1/projects/{pid}/test-cases/{c_dir}/execution-history", headers=h).json()["derived_status"] == "passed"

        # 删除绑定后：历史记录保留，但不再作为当前版本验证通过
        client.delete(f"/api/v1/projects/{pid}/test-cases/{c_dir}/execution-links/{lk_dir}", headers=h)
        hist_del = client.get(f"/api/v1/projects/{pid}/test-cases/{c_dir}/execution-history", headers=h).json()
        assert hist_del["derived_status"] == "needs_reverification"
        assert hist_del["current_version_verified"] is False
        assert len(hist_del["results"]) == 1 and hist_del["results"][0]["is_stale"] is True

        # 代码自动化资产先以 partial 执行通过，事后直接 PATCH 改为 full（无显式审核）→ 绝不静默提升为 passed
        c_code = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "代码绑定防静默提升"}).json()["id"]
        with SessionLocal() as db:
            asset = AutomationTest(
                project_id=pid, source_key="repo:1", framework="pytest",
                canonical_key="tests/test_pay.py::test_ok", parameter_key="", last_git_sha="abc123456789",
            )
            db.add(asset)
            db.flush()
            asset_id = asset.id
            db.commit()
        lk_code = client.post(
            f"/api/v1/projects/{pid}/test-cases/{c_code}/execution-links", headers=h,
            json={"asset_type": "automation_test", "asset_id": asset_id, "coverage_role": "partial"},
        ).json()["id"]
        with SessionLocal() as db:
            run = ExecutionService.create_run(db, org_id=org, project_id=pid, run_type="ci_import", user_id=None, name="ci-1", environment_id=env_test)
            db.add(ExecResult(
                run_id=run.id, project_id=pid, case_title="test_ok", status="passed",
                automation_test_id=asset_id, is_final=True,
                metrics_json={"asset_type": "automation_test", "asset_id": asset_id, "asset_revision": "abc123456789", "coverage_role": "partial"},
            ))
            db.commit()
        assert client.get(f"/api/v1/projects/{pid}/test-cases/{c_code}/execution-history", headers=h).json()["derived_status"] == "partial_evidence"

        time.sleep(0.05)
        client.patch(f"/api/v1/projects/{pid}/test-cases/{c_code}/execution-links/{lk_code}", headers=h, json={"coverage_role": "full"})
        hist_after_patch = client.get(f"/api/v1/projects/{pid}/test-cases/{c_code}/execution-history", headers=h).json()
        assert hist_after_patch["derived_status"] != "passed"
        assert hist_after_patch["current_version_verified"] is False
        assert hist_after_patch["results"][0]["is_stale"] is True

        # 显式授权批量审核并记录理由后，针对该精确结果与当前修订可核准通过
        rev = client.post(
            f"/api/v1/projects/{pid}/automation-tests/bulk-review-links", headers=h,
            json={"link_ids": [lk_code], "coverage_role": "full", "reason": "人工复核断言覆盖全部业务路径"},
        )
        assert rev.status_code == 200 and len(rev.json()["reviewed_evidence_ids"]) == 1
        hist_reviewed = client.get(f"/api/v1/projects/{pid}/test-cases/{c_code}/execution-history", headers=h).json()
        assert hist_reviewed["derived_status"] == "passed"
        assert hist_reviewed["current_version_verified"] is True
    finally:
        srv.shutdown()


def test_unknown_environment_cannot_certify_named_environment_and_contradiction_fails(client: TestClient) -> None:
    """未知环境证据不可认证命名环境；同作用域内既有通过又有失败必须判失败且双保留。"""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _OkTarget)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        h, _, pid, env_test, _ = _setup(client, "unk", srv.server_address[1])
        cid = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "未知环境隔离"}).json()["id"]
        # 在无环境（unknown）下手工通过
        run = client.post(f"/api/v1/projects/{pid}/case-runs", headers=h, json={"case_ids": [cid]}).json()
        res_id = client.get(f"/api/v1/projects/{pid}/test-runs/{run['id']}/results", headers=h).json()[0]["id"]
        client.patch(f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{res_id}", headers=h, json={"status": "passed", "actual_result": "无环境人工核验"})
        client.post(f"/api/v1/projects/{pid}/case-runs/{run['id']}/complete", headers=h)

        # 命名环境 test 仍为 no_evidence，未知环境不可替其背书
        assert client.get(f"/api/v1/projects/{pid}/test-cases/{cid}/execution-history", headers=h, params={"environment_id": env_test}).json()["derived_status"] == "no_evidence"
        # 同作用域（test 环境）同时存在 full pass 与 failed 证据 → 必须判 failed 且保留两条结果
        api_ok = client.post(f"/api/v1/projects/{pid}/apis", headers=h, json={"name": "通过", "method": "GET", "path": "/ok"}).json()["id"]
        api_fail = client.post(f"/api/v1/projects/{pid}/apis", headers=h, json={"name": "失败", "method": "GET", "path": "/fail"}).json()["id"]
        c_con = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "同域矛盾"}).json()["id"]
        lk_ok = client.post(f"/api/v1/projects/{pid}/test-cases/{c_con}/execution-links", headers=h, json={"asset_type": "api_definition", "asset_id": api_ok, "coverage_role": "full"}).json()["id"]
        lk_fail = client.post(f"/api/v1/projects/{pid}/test-cases/{c_con}/execution-links", headers=h, json={"asset_type": "api_definition", "asset_id": api_fail, "coverage_role": "partial"}).json()["id"]
        _run_link(client, h, pid, c_con, env_test, [lk_ok, lk_fail])
        hist_con = client.get(f"/api/v1/projects/{pid}/test-cases/{c_con}/execution-history", headers=h, params={"environment_id": env_test}).json()
        assert hist_con["derived_status"] == "failed" and hist_con["has_contradiction"] is True and len(hist_con["results"]) == 2
        with SessionLocal() as db:
            assert db.query(ExecRun).filter(ExecRun.project_id == pid).count() >= 2
    finally:
        srv.shutdown()
