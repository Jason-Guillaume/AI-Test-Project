"""G4 / D3 与 G5 / D4 验收测试：不可变报告修订、并发改判、分享撤销、发布重试、强制预览、原子幂等与 Worker 崩溃恢复。"""
from __future__ import annotations

import http.server
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.database import SessionLocal
from app.modules.execution.engine import execution_engine
from app.modules.execution.engine_context import ExecutionContext, JobExecutionOutcome
from app.modules.execution.job_recovery import finalize_job_outcome
from app.modules.execution.models import ExecutionOperationClaim, Job
from app.modules.execution.models import TestResult as ExecResult
from app.modules.execution.models import TestRun as ExecRun
from app.modules.reports.report_revision_service import publish_report_revision
from app.modules.test_management.services.case_run_fence import claim_and_mark_dispatched, mark_claim_terminal
from tests.conftest import create_admin_and_login, register_and_login
from tests.helpers.execution_helpers import wait_case_run


class _CountTarget(http.server.BaseHTTPRequestHandler):
    count = 0
    lock = threading.Lock()

    def do_POST(self) -> None:  # noqa: N802
        with self.lock:
            type(self).count += 1
        raw = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        self.do_POST()

    def log_message(self, *args: Any) -> None:
        return


def _setup(client: TestClient, slug: str, port: int | None = None) -> tuple[dict[str, str], int, int, int | None]:
    _, tok = create_admin_and_login(client, f"d34_{slug}", f"d34_{slug}@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org = client.post("/api/v1/organizations", headers=h, json={"name": f"组织-{slug}", "slug": f"d34-{slug}"}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org, "name": f"项目-{slug}", "key": slug[:6].upper()}).json()["id"]
    env_id = None
    if port is not None:
        env_id = client.post(f"/api/v1/projects/{pid}/environments", headers=h, json={"name": "test", "base_url": f"http://127.0.0.1:{port}"}).json()["id"]
        client.post(f"/api/v1/projects/{pid}/targets", headers=h, json={"scheme": "http", "host": "127.0.0.1", "port": port, "allow_active_scan": False, "note": "d4"})
    return h, org, pid, env_id


def test_manual_amendment_creates_immutable_report_revision_and_preserves_original_share(client: TestClient) -> None:
    """D3：人工改判同事务发布新不可变报告修订，原报告与历史分享维持原结论不变，支持权限/乐观锁与失败重试。"""
    h, org, pid, _ = _setup(client, "amend")
    cid = client.post(
        f"/api/v1/projects/{pid}/test-cases", headers=h,
        json={"title": "账务核对", "steps": [{"action": "核对入账", "expected": "金额一致"}]},
    ).json()["id"]
    run = client.post(f"/api/v1/projects/{pid}/case-runs", headers=h, json={"case_ids": [cid]}).json()
    res = client.get(f"/api/v1/projects/{pid}/test-runs/{run['id']}/results", headers=h).json()[0]
    rec = client.patch(
        f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{res['id']}", headers=h,
        json={"status": "failed", "actual_result": "首次核对差额", "comment": "暂未到账", "step_results": [{"index": 0, "status": "failed", "actual": "差额"}]},
    ).json()
    done = client.post(f"/api/v1/projects/{pid}/case-runs/{run['id']}/complete", headers=h).json()
    assert done["status"] == "failed" and done["current_report_id"] is not None
    orig_finished_at = done["finished_at"]
    rep1_id = done["current_report_id"]

    # 为 v1 报告生成公开分享链接
    share1 = client.post(f"/api/v1/projects/{pid}/reports/{rep1_id}/share", headers=h, json={"expires_hours": 24}).json()

    # Viewer 无权改判 → 403
    uid_v, tok_v = register_and_login(client, "d3_viewer", "d3_viewer@example.com")
    client.post(f"/api/v1/organizations/{org}/members", headers=h, json={"user_id": uid_v, "role": "member"})
    client.post(f"/api/v1/projects/{pid}/members", headers=h, json={"user_id": uid_v, "role": "viewer"})
    denied = client.post(
        f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{res['id']}/amend",
        headers={"Authorization": f"Bearer {tok_v}"},
        json={"status": "passed", "actual_result": "越权改判", "amendment_reason": "测试", "step_results": [{"index": 0, "status": "passed"}]},
    )
    assert denied.status_code == 403

    # 乐观锁版本不匹配 → 409
    stale_amend = client.post(
        f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{res['id']}/amend", headers=h,
        json={
            "status": "passed", "actual_result": "复核通过", "amendment_reason": "复核确认",
            "expected_version": 999, "step_results": [{"index": 0, "status": "passed", "actual": "ok"}],
        },
    )
    assert stale_amend.status_code == 409

    # 正常授权修订 → 保留原 finished_at，记录 amended_at，发布不可变修订 v2
    amended = client.post(
        f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{res['id']}/amend", headers=h,
        json={
            "status": "passed", "actual_result": "财务凭证确认已到账", "amendment_reason": "延迟入账复核通过",
            "expected_version": rec["version"], "expected_run_version": done["version"],
            "step_results": [{"index": 0, "status": "passed", "actual": "已入账"}],
        },
    )
    assert amended.status_code == 201, amended.text
    run_after = client.get(f"/api/v1/projects/{pid}/test-runs/{run['id']}", headers=h).json()
    assert run_after["status"] == "passed" and run_after["passed_count"] == 1 and run_after["total_count"] == 1
    assert run_after["finished_at"] == orig_finished_at and run_after["amended_at"] is not None
    rep2_id = run_after["current_report_id"]
    assert rep2_id is not None and rep2_id != rep1_id

    # 校验 v1 不可变历史报告 + 历史公开分享仍维持原 failed，v2 为 current 且为 passed
    d1 = client.get(f"/api/v1/projects/{pid}/reports/{rep1_id}", headers=h).json()
    d2 = client.get(f"/api/v1/projects/{pid}/reports/{rep2_id}", headers=h).json()
    assert d1["revision_no"] == 1 and d1["is_current"] is False and d1["run_status"] == "failed" and d1["current_report_id"] == rep2_id
    assert d2["revision_no"] == 2 and d2["is_current"] is True and d2["run_status"] == "passed" and d2["supersedes_report_id"] == rep1_id

    pub1 = client.get(f"/api/v1/public/reports/{share1['share_token']}").json()
    assert pub1["revision_no"] == 1 and pub1["summary"]["status"] == "failed" and pub1["results"][0]["status"] == "failed"
    # 撤销历史分享后立即失效
    client.post(f"/api/v1/projects/{pid}/report-shares/{share1['id']}/revoke", headers=h)
    assert client.get(f"/api/v1/public/reports/{share1['share_token']}").status_code == 404

    # 外部发布失败时保留 failed 状态，支持安全幂等重试而不重复创建报告
    with SessionLocal() as db:
        db_run = db.get(ExecRun, run["id"])
        assert db_run is not None
        failed_rep = publish_report_revision(
            db, run=db_run, report_type="case_run", amendment_reason="模拟发布故障",
            external_publish_hook=lambda _r: (_ for _ in ()).throw(RuntimeError("allure-export-timeout")),
        )
        db.commit()
        failed_rep_id = failed_rep.id
        assert failed_rep.publication_status == "failed"

    retried = client.post(f"/api/v1/projects/{pid}/reports/{failed_rep_id}/retry-publish", headers=h)
    assert retried.status_code == 200 and retried.json()["publication_status"] == "published"
    retried_again = client.post(f"/api/v1/projects/{pid}/reports/{failed_rep_id}/retry-publish", headers=h)
    assert retried_again.status_code == 200 and retried_again.json()["id"] == failed_rep_id


def test_mandatory_confirmation_concurrent_idempotency_and_post_mutation_replay(client: TestClient) -> None:
    """D4：缺少/过时预览零出站拦截；并发相同启动仅产 1 次运行/任务；改意图 409；失联后即使资产变更重放仍幂等。"""
    _CountTarget.count = 0
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _CountTarget)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        h, _, pid, env_id = _setup(client, "idem", srv.server_address[1])
        api_id = client.post(f"/api/v1/projects/{pid}/apis", headers=h, json={"name": "下单", "method": "POST", "path": "/orders"}).json()["id"]
        cid = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "并发幂等下单", "case_type": "api", "api_definition_id": api_id}).json()["id"]

        # 1) 缺少 preview_digest → 422 且零出站请求
        missing = client.post(f"/api/v1/projects/{pid}/case-runs", headers=h, json={"case_ids": [cid], "environment_id": env_id})
        assert missing.status_code == 422 and missing.json()["code"] == "PREVIEW_DIGEST_REQUIRED" and _CountTarget.count == 0
        digest = missing.json()["details"]["fresh_preview"]["preview_digest"]

        # 2) 6 路真并发使用相同 idempotency_key 与 preview_digest → 严格仅创建 1 条 TestRun + 1 条 Job
        barrier = threading.Barrier(6)
        payload = {"case_ids": [cid], "environment_id": env_id, "preview_digest": digest, "idempotency_key": "conc-key-1"}

        def _fire(_: int) -> tuple[int, dict[str, Any]]:
            barrier.wait(timeout=10)
            with TestClient(client.app) as c:
                r = c.post(f"/api/v1/projects/{pid}/case-runs", headers=h, json=payload)
                return r.status_code, r.json()

        with ThreadPoolExecutor(max_workers=6) as pool:
            outcomes = list(pool.map(_fire, range(6)))
        assert all(code == 201 for code, _ in outcomes), outcomes
        run_ids = {body["id"] for _, body in outcomes}
        assert len(run_ids) == 1
        run_id = next(iter(run_ids))
        wait_case_run(client, h, pid, run_id)
        assert _CountTarget.count == 1
        with SessionLocal() as db:
            assert db.scalar(select(func.count()).select_from(Job).where(Job.project_id == pid)) == 1

        # 3) 同一幂等键修改执行选项/摘要 → 409 IDEMPOTENCY_KEY_CONFLICT
        altered = client.post(
            f"/api/v1/projects/{pid}/case-runs", headers=h,
            json={**payload, "execution_mode": "parallel"},
        )
        assert altered.status_code == 409 and altered.json()["code"] == "IDEMPOTENCY_KEY_CONFLICT"

        # 4) 模拟响应丢失后实时资产已变更，按原幂等键+原意图重放仍返回原运行而非 409/新建
        client.patch(f"/api/v1/projects/{pid}/apis/{api_id}", headers=h, json={"path": "/orders-v2"})
        replay = client.post(f"/api/v1/projects/{pid}/case-runs", headers=h, json=payload)
        assert replay.status_code == 201 and replay.json()["id"] == run_id and _CountTarget.count == 1
    finally:
        srv.shutdown()


def test_worker_crash_recovery_and_stale_worker_ownership_fence(client: TestClient) -> None:
    """D4：模拟派发前崩溃、外部副作用后崩溃（标未知待对账禁盲目重试）与过期 Worker 苏醒后禁止派发/提交。"""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _CountTarget)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    orig_dispatch = execution_engine.dispatch_pending_jobs
    try:
        h, _, pid, env_id = _setup(client, "crash", srv.server_address[1])
        api_id = client.post(f"/api/v1/projects/{pid}/apis", headers=h, json={"name": "扣款", "method": "POST", "path": "/charge"}).json()["id"]
        cid = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "非幂等扣款", "case_type": "api", "api_definition_id": api_id, "is_idempotent": False}).json()["id"]
        prev = client.post(f"/api/v1/projects/{pid}/case-runs/preview", headers=h, json={"case_ids": [cid], "environment_id": env_id}).json()

        # 暂停派发并手动模拟 Worker 抢占 → 写入 dispatched 状态（模拟外部副作用已发出）→ 租约过期崩溃
        execution_engine.dispatch_pending_jobs = lambda: []  # type: ignore[assignment]
        run = client.post(
            f"/api/v1/projects/{pid}/case-runs", headers=h,
            json={"case_ids": [cid], "environment_id": env_id, "preview_digest": prev["preview_digest"]},
        ).json()
        job_id = run["job_id"]
        with SessionLocal() as db:
            job = db.get(Job, job_id)
            assert job is not None
            job.status, job.claim_token, job.attempt_no = "running", "stale-tok-1", 1
            job.lease_expires_at = datetime.now(UTC) - timedelta(minutes=5)
            db.commit()
            stale_ctx = ExecutionContext(execution_engine, job_id, pid, 60, 30, claim_token="stale-tok-1", attempt_no=1)
            ok_disp, _ = claim_and_mark_dispatched(
                db, project_id=pid, run_id=run["id"], ctx=stale_ctx,
                operation_key=f"run:{run['id']}:op:{prev['targets'][0]['group_id']}",
                is_idempotent=False, intended_config_version="cfg1", observed_config_version="cfg1",
            )
            assert ok_disp is True

        # 执行租约过期恢复：非幂等已派发任务必须标为 failed + ambiguous_unknown + 待对账，绝不重入队
        rec = execution_engine.recover_stale_jobs(project_id=pid, auto_dispatch=False)
        assert job_id in rec["failed"] and job_id not in rec["requeued"]

        with SessionLocal() as db:
            claim = db.scalar(select(ExecutionOperationClaim).where(ExecutionOperationClaim.job_id == job_id))
            assert claim is not None and claim.state == "ambiguous_unknown"
            res = db.scalar(select(ExecResult).where(ExecResult.run_id == run["id"]))
            assert res is not None and res.metrics_json.get("requires_reconciliation") is True

            # 过期 Worker 苏醒后尝试继续派发、提交结果或结算终态 → 全部被所有权围栏拦截
            ok_late_disp, _ = claim_and_mark_dispatched(
                db, project_id=pid, run_id=run["id"], ctx=stale_ctx,
                operation_key=f"run:{run['id']}:op:late", is_idempotent=False,
                intended_config_version="cfg1", observed_config_version="cfg1",
            )
            assert ok_late_disp is False
            assert mark_claim_terminal(db, run_id=run["id"], ctx=stale_ctx, operation_key=claim.operation_key, state="committed") is False
        assert finalize_job_outcome(job_id, JobExecutionOutcome(status="succeeded"), claim_token="stale-tok-1", attempt_no=1) == "stale_rejected"
    finally:
        execution_engine.dispatch_pending_jobs = orig_dispatch  # type: ignore[assignment]
        srv.shutdown()
