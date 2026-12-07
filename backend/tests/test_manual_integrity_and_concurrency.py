"""C2 手工步骤强校验、不可变快照、附件权限与 PostgreSQL 并发完结竞态回归测试。"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import SessionLocal
from app.modules.reports.models import Report
from tests.conftest import create_admin_and_login


def _setup(client: TestClient, slug: str) -> tuple[dict[str, str], int]:
    _, tok = create_admin_and_login(client, f"u_{slug}", f"u_{slug}@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org = client.post("/api/v1/organizations", headers=h, json={"name": f"组织-{slug}", "slug": slug}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org, "name": f"项目-{slug}", "key": slug[:6].upper()}).json()["id"]
    return h, pid


def test_manual_step_validation_snapshot_immutability_draft_and_attachments(client: TestClient) -> None:
    h, pid = _setup(client, "c2val")
    cid = client.post(
        f"/api/v1/projects/{pid}/test-cases",
        headers=h,
        json={
            "title": "退款人工核验",
            "steps": [
                {"action": "步骤1-提交退款", "expected": "显示待审批"},
                {"action": "步骤2-审批放款", "expected": "资金到账"},
            ],
        },
    ).json()["id"]
    zero_cid = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "零步骤人工检查", "steps": []}).json()["id"]

    run = client.post(f"/api/v1/projects/{pid}/case-runs", headers=h, json={"case_ids": [cid, zero_cid]}).json()
    results = client.get(f"/api/v1/projects/{pid}/test-runs/{run['id']}/results", headers=h).json()
    res_steps = next(r for r in results if r["case_id"] == cid)
    res_zero = next(r for r in results if r["case_id"] == zero_cid)

    # 启动后修改用例步骤，运行快照不得漂移
    client.patch(f"/api/v1/projects/{pid}/test-cases/{cid}", headers=h, json={"steps": [{"action": "新版步骤", "expected": "新版预期"}]})

    # 1) 有失败步骤提交 passed → 422 拒绝且无数据篡改
    bad_fail = client.patch(
        f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{res_steps['id']}",
        headers=h,
        json={
            "status": "passed",
            "step_results": [{"index": 0, "status": "passed"}, {"index": 1, "status": "failed", "actual": "未到账"}],
        },
    )
    assert bad_fail.status_code == 422 and bad_fail.json()["code"] == "MANUAL_STATUS_STEP_CONFLICT"

    # 2) 空步骤结果提交 passed → 422 拒绝
    bad_empty = client.patch(
        f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{res_steps['id']}",
        headers=h,
        json={"status": "passed", "step_results": []},
    )
    assert bad_empty.status_code == 422

    # 3) 重复索引、负索引、越界索引 → 422 拒绝
    bad_dup = client.patch(
        f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{res_steps['id']}",
        headers=h,
        json={"status": "passed", "step_results": [{"index": 0, "status": "passed"}, {"index": 0, "status": "passed"}]},
    )
    assert bad_dup.status_code == 422
    bad_neg = client.patch(
        f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{res_steps['id']}",
        headers=h,
        json={"status": "passed", "step_results": [{"index": -1, "status": "passed"}]},
    )
    assert bad_neg.status_code == 422
    bad_oob = client.patch(
        f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{res_steps['id']}",
        headers=h,
        json={"status": "passed", "step_results": [{"index": 5, "status": "passed"}]},
    )
    assert bad_oob.status_code == 422

    # 4) 零步骤用例无实际观察提交 passed → 422；带观察结果则允许
    bad_zero = client.patch(
        f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{res_zero['id']}",
        headers=h,
        json={"status": "passed", "actual_result": ""},
    )
    assert bad_zero.status_code == 422 and bad_zero.json()["code"] == "MANUAL_OBSERVATION_REQUIRED"
    ok_zero = client.patch(
        f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{res_zero['id']}",
        headers=h,
        json={"status": "passed", "actual_result": "现场核验账单流水与余额一致"},
    )
    assert ok_zero.status_code == 200 and ok_zero.json()["status"] == "passed"

    # 5) 跳过未填原因拒绝
    bad_skip = client.patch(
        f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{res_steps['id']}",
        headers=h,
        json={"status": "skipped", "comment": ""},
    )
    assert bad_skip.status_code == 422

    # 6) 草稿保存保留进度但保持 unexecuted；版本冲突返 409；受控附件不暴露存储路径
    att = client.post(
        f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{res_steps['id']}/attachments",
        headers=h,
        files={"file": ("proof.txt", b"manual proof bytes", "text/plain")},
    )
    assert att.status_code == 201 and "storage_path" not in att.json()
    att_id = att.json()["id"]

    draft = client.patch(
        f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{res_steps['id']}",
        headers=h,
        json={
            "status": "passed",
            "submission_mode": "draft",
            "expected_version": res_steps["version"],
            "attachment_artifact_ids": [att_id],
            "step_results": [{"index": 0, "status": "passed", "actual": "已提交"}],
        },
    )
    assert draft.status_code == 200 and draft.json()["status"] == "unexecuted"
    assert draft.json()["metrics_json"]["is_draft"] is True
    assert draft.json()["step_logs"][0]["action"] == "步骤1-提交退款"

    stale_ver = client.patch(
        f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{res_steps['id']}",
        headers=h,
        json={"status": "failed", "comment": "旧版本写", "expected_version": res_steps["version"]},
    )
    assert stale_ver.status_code == 409 and stale_ver.json()["code"] == "MANUAL_RESULT_VERSION_CONFLICT"

    # 7) 最终提交失败并完结运行，完结后直接修改返 409，走授权修订新增 attempt=2 且原记录保留
    final_fail = client.patch(
        f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{res_steps['id']}",
        headers=h,
        json={
            "status": "failed",
            "actual_result": "审批失败",
            "comment": "网关返回 502",
            "expected_version": draft.json()["version"],
            "attachment_artifact_ids": [att_id],
            "step_results": [{"index": 0, "status": "passed"}, {"index": 1, "status": "failed", "actual": "502"}],
        },
    )
    assert final_fail.status_code == 200 and final_fail.json()["status"] == "failed"
    done = client.post(f"/api/v1/projects/{pid}/case-runs/{run['id']}/complete", headers=h)
    assert done.status_code == 200 and done.json()["status"] == "failed"

    amended = client.post(
        f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{res_steps['id']}/amend",
        headers=h,
        json={
            "status": "passed",
            "actual_result": "复核确认已补发成功",
            "amendment_reason": "原观察误判，经财务凭证复核已到账",
            "step_results": [{"index": 0, "status": "passed"}, {"index": 1, "status": "passed", "actual": "已到账"}],
        },
    )
    assert amended.status_code == 201 and amended.json()["attempt_no"] == 2 and amended.json()["is_final"] is True
    all_rows = client.get(f"/api/v1/projects/{pid}/test-runs/{run['id']}/results", headers=h).json()
    case_rows = [r for r in all_rows if r["case_id"] == cid]
    assert len(case_rows) == 2 and {r["attempt_no"] for r in case_rows} == {1, 2}


def test_postgresql_concurrent_complete_and_submit_races_produce_one_report(client: TestClient) -> None:
    h, pid = _setup(client, "c2race")
    cid = client.post(
        f"/api/v1/projects/{pid}/test-cases",
        headers=h,
        json={"title": "并发完结压测", "steps": [{"action": "核对状态", "expected": "成功"}]},
    ).json()["id"]
    run = client.post(f"/api/v1/projects/{pid}/case-runs", headers=h, json={"case_ids": [cid]}).json()
    res_id = client.get(f"/api/v1/projects/{pid}/test-runs/{run['id']}/results", headers=h).json()[0]["id"]

    # 使用真正 Barrier 制造 6 并发（4 次同时 complete + 2 次同时提交结果）打向真实 PostgreSQL
    barrier = threading.Barrier(6)

    def _call(kind: str) -> tuple[str, int, Any]:
        barrier.wait()
        if kind == "complete":
            r = client.post(f"/api/v1/projects/{pid}/case-runs/{run['id']}/complete", headers=h)
            return kind, r.status_code, r.json()
        r = client.patch(
            f"/api/v1/projects/{pid}/case-runs/{run['id']}/results/{res_id}",
            headers=h,
            json={"status": "passed", "step_results": [{"index": 0, "status": "passed", "actual": "ok"}]},
        )
        return kind, r.status_code, r.json()

    kinds = ["complete", "complete", "complete", "complete", "submit", "submit"]
    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(_call, kinds))

    complete_codes = [code for k, code, _ in outcomes if k == "complete"]
    submit_codes = [code for k, code, _ in outcomes if k == "submit"]
    assert all(c == 200 for c in complete_codes), outcomes
    assert all(c in {200, 409} for c in submit_codes), outcomes

    with SessionLocal() as db:
        reps = db.scalars(
            select(Report).where(Report.run_id == run["id"], Report.report_type == "case_run", Report.deleted_at.is_(None))
        ).all()
        assert len(reps) == 1, f"并发完结应仅产出 1 份报告，实际 {len(reps)}"
