"""C0 证据策略与聚合裁决矩阵回归测试。

覆盖每项必测裁决场景：
1. 仅 partial 接口绑定通过（未执行 UI）→ partial_evidence（绝不判通过）；
2. 必选绑定 A 通过 + 必选绑定 B 失败 → failed（保留双份结果且标记矛盾/复核）；
3. 必选绑定 A 通过 + 必选绑定 B 缺失或过时 → needs_verification（不得被替代 full 绑定掩盖）；
4. 显式替代 full 绑定通过且无矛盾证据 → passed；
5. 所有选中目标均未执行/取消/跳过 → not_verified（不判通过）；
6. Job 成功但用例失败 → Job succeeded，TestRun 与用例裁决为 failed；
7. 失败后重试通过 → 最终裁决取被接受的最终尝试并保留重试历史；
8. 同用例双直接绑定与事后修改绑定不得追溯篡改历史结果覆盖角色；
9. 缺少覆盖角色或版本的历史证据标注 historical_unverified，不自动提升为 full。
"""
from __future__ import annotations

import http.server
import json
import threading
from typing import Any

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.execution.models import TestResult, TestRun
from tests.conftest import create_admin_and_login
from tests.helpers.execution_helpers import wait_case_run


class _VerdictTarget(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        code = 500 if self.path.startswith("/fail") else 200
        raw = json.dumps({"ok": code == 200, "path": self.path}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args: Any) -> None:
        return


def _setup_project(client: TestClient, slug: str, port: int) -> tuple[dict[str, str], int, int]:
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
        json={"scheme": "http", "host": "127.0.0.1", "port": port, "allow_active_scan": False, "note": "c0靶机"},
    )
    return h, pid, env_id


def _create_api(client: TestClient, h: dict[str, str], pid: int, name: str, path: str) -> int:
    resp = client.post(f"/api/v1/projects/{pid}/apis", headers=h, json={"name": name, "method": "GET", "path": path})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _create_case(client: TestClient, h: dict[str, str], pid: int, title: str, **extra: Any) -> int:
    resp = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": title, **extra})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _create_link(
    client: TestClient, h: dict[str, str], pid: int, case_id: int, asset_type: str, asset_id: int,
    *, coverage_role: str = "full", is_required: bool = False,
) -> dict[str, Any]:
    resp = client.post(
        f"/api/v1/projects/{pid}/test-cases/{case_id}/execution-links",
        headers=h,
        json={"asset_type": asset_type, "asset_id": asset_id, "coverage_role": coverage_role, "is_required": is_required},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _run_case_links(
    client: TestClient, h: dict[str, str], pid: int, case_id: int, env_id: int, link_ids: list[int]
) -> dict[str, Any]:
    preview = client.post(
        f"/api/v1/projects/{pid}/case-runs/preview",
        headers=h,
        json={"case_ids": [case_id], "environment_id": env_id, "link_ids": link_ids},
    )
    assert preview.status_code == 200, preview.text
    resp = client.post(
        f"/api/v1/projects/{pid}/case-runs",
        headers=h,
        json={
            "case_ids": [case_id],
            "environment_id": env_id,
            "link_ids": link_ids,
            "preview_digest": preview.json()["preview_digest"],
        },
    )
    assert resp.status_code == 201, resp.text
    return wait_case_run(client, h, pid, resp.json()["id"])


def test_partial_direct_binding_never_passes_and_later_edit_not_retroactive(client: TestClient) -> None:
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _VerdictTarget)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        h, pid, env_id = _setup_project(client, "c0partial", srv.server_address[1])
        api_ok = _create_api(client, h, pid, "下单接口", "/ok-order")
        cid = _create_case(client, h, pid, "端到端下单", assertions=[{"type": "status_code", "expected": 200}])
        link = _create_link(client, h, pid, cid, "api_definition", api_ok, coverage_role="partial")

        run = _run_case_links(client, h, pid, cid, env_id, [link["id"]])
        assert run["status"] == "passed"

        hist = client.get(f"/api/v1/projects/{pid}/test-cases/{cid}/execution-history", headers=h).json()
        assert hist["derived_status"] == "partial_evidence"
        assert hist["current_version_verified"] is False
        assert hist["results"][0]["coverage_role"] == "partial"

        # 事后把绑定改成 full，绝不能追溯篡改已完成的 partial 执行证据为 full 通过
        upd = client.patch(
            f"/api/v1/projects/{pid}/test-cases/{cid}/execution-links/{link['id']}",
            headers=h,
            json={"coverage_role": "full"},
        )
        assert upd.status_code == 200 and upd.json()["version"] == 2
        hist_after = client.get(f"/api/v1/projects/{pid}/test-cases/{cid}/execution-history", headers=h).json()
        assert hist_after["derived_status"] in {"needs_reverification", "partial_evidence"}
        assert hist_after["current_version_verified"] is False
        assert hist_after["results"][0]["coverage_role"] == "partial"
        assert hist_after["results"][0]["is_stale"] is True

        cov = client.get(f"/api/v1/projects/{pid}/test-coverage/execution", headers=h).json()
        assert cov["verified_pass_cases"] == 0 and cov["executed_cases"] == 1
    finally:
        srv.shutdown()


def test_required_bindings_contradictions_missing_and_alternative_policy(client: TestClient) -> None:
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _VerdictTarget)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        h, pid, env_id = _setup_project(client, "c0matrix", srv.server_address[1])
        api_ok = _create_api(client, h, pid, "通过接口", "/ok-a")
        api_fail = _create_api(client, h, pid, "失败接口", "/fail-b")
        api_alt = _create_api(client, h, pid, "替代全量接口", "/ok-alt")

        # 场景 2：双直接必选绑定，A 通过、B 失败 → failed 且保留两份结果，Job 基础设施仍 succeeded
        c_both = _create_case(client, h, pid, "必选A过B挂", assertions=[{"type": "status_code", "expected": 200}])
        lk_a = _create_link(client, h, pid, c_both, "api_definition", api_ok, coverage_role="full", is_required=True)
        lk_b = _create_link(client, h, pid, c_both, "api_definition", api_fail, coverage_role="full", is_required=True)
        run_both = _run_case_links(client, h, pid, c_both, env_id, [lk_a["id"], lk_b["id"]])
        assert run_both["status"] == "failed"
        job = client.get(f"/api/v1/projects/{pid}/jobs/{run_both['job_id']}", headers=h).json()
        assert job["status"] == "succeeded"

        hist_both = client.get(f"/api/v1/projects/{pid}/test-cases/{c_both}/execution-history", headers=h).json()
        assert hist_both["derived_status"] == "failed"
        assert hist_both["has_contradiction"] is True
        assert len(hist_both["results"]) == 2
        assert {r["status"] for r in hist_both["results"]} == {"passed", "failed"}

        # 场景 3：必选 A 通过、必选 B 未执行，且存在已通过的替代 full 绑定 → 仍为 needs_verification（不被替代掩盖）
        c_req_miss = _create_case(client, h, pid, "必选缺失不被替代掩盖", assertions=[{"type": "status_code", "expected": 200}])
        lk_r1 = _create_link(client, h, pid, c_req_miss, "api_definition", api_ok, coverage_role="full", is_required=True)
        _create_link(client, h, pid, c_req_miss, "api_definition", api_fail, coverage_role="partial", is_required=True)
        lk_alt = _create_link(client, h, pid, c_req_miss, "api_definition", api_alt, coverage_role="full", is_required=False)
        _run_case_links(client, h, pid, c_req_miss, env_id, [lk_r1["id"], lk_alt["id"]])
        hist_miss = client.get(f"/api/v1/projects/{pid}/test-cases/{c_req_miss}/execution-history", headers=h).json()
        assert hist_miss["derived_status"] == "needs_verification"
        assert hist_miss["current_version_verified"] is False

        # 场景 4：显式替代 full 绑定通过且无矛盾证据 → passed
        c_alt_ok = _create_case(client, h, pid, "替代策略通过", assertions=[{"type": "status_code", "expected": 200}])
        lk_only_alt = _create_link(client, h, pid, c_alt_ok, "api_definition", api_alt, coverage_role="full", is_required=False)
        _run_case_links(client, h, pid, c_alt_ok, env_id, [lk_only_alt["id"]])
        hist_alt = client.get(f"/api/v1/projects/{pid}/test-cases/{c_alt_ok}/execution-history", headers=h).json()
        assert hist_alt["derived_status"] == "passed"
        assert hist_alt["current_version_verified"] is True
    finally:
        srv.shutdown()


def test_unexecuted_retry_and_historical_unverified_verdicts(client: TestClient) -> None:
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _VerdictTarget)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        h, pid, env_id = _setup_project(client, "c0hist", srv.server_address[1])
        c_unexec = _create_case(client, h, pid, "全未执行")
        c_retry = _create_case(client, h, pid, "失败后重试通过")
        c_legacy = _create_case(client, h, pid, "历史无角色结果")

        # 场景 5：仅未执行/跳过/取消 → not_verified
        run_unexec = client.post(f"/api/v1/projects/{pid}/case-runs", headers=h, json={"case_ids": [c_unexec]}).json()
        client.post(f"/api/v1/projects/{pid}/case-runs/{run_unexec['id']}/complete", headers=h)
        h_unexec = client.get(f"/api/v1/projects/{pid}/test-cases/{c_unexec}/execution-history", headers=h).json()
        assert h_unexec["derived_status"] == "not_verified"

        # 场景 7 & 9：构造重试（attempt 1 失败 is_final=False，attempt 2 通过 is_final=True）与历史无角色记录
        with SessionLocal() as db:
            run_obj = db.get(TestRun, run_unexec["id"])
            assert run_obj is not None
            db.add(TestResult(
                run_id=run_obj.id, project_id=pid, case_id=c_retry, case_title="重试1",
                status="failed", attempt_no=1, is_final=False,
                metrics_json={"mode": "manual", "case_version": 1, "coverage_role": "full"},
            ))
            db.add(TestResult(
                run_id=run_obj.id, project_id=pid, case_id=c_retry, case_title="重试2",
                status="passed", attempt_no=2, is_final=True,
                metrics_json={"evidence": {
                    "schema_version": "evidence-v1", "project_id": pid, "run_id": run_obj.id,
                    "case_key": f"TC-{c_retry}", "case_version": 1, "coverage_role": "full",
                    "is_required": False, "environment_id": env_id, "attempt_no": 2, "is_final": True,
                    "provenance": "manual", "evidence_scope": "manual_steps",
                }},
            ))
            # 历史记录无 evidence 信封且无 coverage_role / case_version
            db.add(TestResult(
                run_id=run_obj.id, project_id=pid, case_id=c_legacy, case_title="历史旧记录",
                status="passed", attempt_no=1, is_final=True, metrics_json={},
            ))
            db.commit()

        h_retry = client.get(f"/api/v1/projects/{pid}/test-cases/{c_retry}/execution-history", headers=h).json()
        assert h_retry["derived_status"] == "passed"
        assert len(h_retry["results"]) == 2
        assert {r["attempt_no"] for r in h_retry["results"]} == {1, 2}

        h_legacy = client.get(f"/api/v1/projects/{pid}/test-cases/{c_legacy}/execution-history", headers=h).json()
        assert h_legacy["derived_status"] == "historical_unverified"
        assert h_legacy["results"][0]["historical_unverified"] is True
    finally:
        srv.shutdown()
