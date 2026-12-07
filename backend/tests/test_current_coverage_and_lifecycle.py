"""C6 当前版本质量覆盖、环境隔离、归档生命周期、双模式失败重跑与 XLSX 便携键冲突警告验收测试。"""
from __future__ import annotations

import io

from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import func, select

from app.core.database import SessionLocal
from app.modules.execution.models import TestResult as ExecTestResult
from app.modules.execution.models import TestRun as ExecTestRun
from app.modules.execution.service import ExecutionService
from tests.conftest import create_admin_and_login


def _setup_project(client: TestClient, suffix: str) -> tuple[dict[str, str], int, int, int]:
    uid, tok = create_admin_and_login(client, f"c6_{suffix}", f"c6_{suffix}@example.com")
    headers = {"Authorization": f"Bearer {tok}"}
    org_id = client.post("/api/v1/organizations", headers=headers, json={"name": f"C6部{suffix}", "slug": f"c6-org-{suffix}"}).json()["id"]
    pid = client.post("/api/v1/projects", headers=headers, json={"organization_id": org_id, "name": f"C6项目{suffix}", "key": f"C6{suffix.upper()}"}).json()["id"]
    return headers, org_id, pid, uid


def _run_manual_pass(client: TestClient, headers: dict[str, str], pid: int, case_id: int, *, env_id: int | None = None, status: str = "passed") -> int:
    preview = client.post(
        f"/api/v1/projects/{pid}/case-runs/preview", headers=headers,
        json={"case_ids": [case_id], "environment_id": env_id},
    ).json()
    run = client.post(
        f"/api/v1/projects/{pid}/case-runs", headers=headers,
        json={"case_ids": [case_id], "environment_id": env_id, "preview_digest": preview["preview_digest"]},
    )
    assert run.status_code == 201, run.text
    run_id = run.json()["id"]
    res = client.get(f"/api/v1/projects/{pid}/test-runs/{run_id}/results", headers=headers).json()[0]
    snap = res["metrics_json"].get("step_snapshot") or []
    step_logs = [{"index": s["index"], "status": "passed" if status == "passed" else "failed", "actual": "实测"} for s in snap]
    rec = client.patch(
        f"/api/v1/projects/{pid}/case-runs/{run_id}/results/{res['id']}", headers=headers,
        json={"status": status, "actual_result": "完整人工核验观察", "step_results": step_logs, "submission_mode": "final"},
    )
    assert rec.status_code == 200, rec.text
    done = client.post(f"/api/v1/projects/{pid}/case-runs/{run_id}/complete", headers=headers)
    assert done.status_code == 200, done.text
    return run_id


def test_current_version_coverage_reverification_and_zero_denominator_na(client: TestClient) -> None:
    """分母为 0 返回 null（N/A）；V1 通过后升 V2 降级为需重新验证；归档用例从覆盖分母中排除。"""
    headers, _, pid, _ = _setup_project(client, "cov")
    empty_req = client.get(f"/api/v1/projects/{pid}/test-coverage", headers=headers).json()
    assert empty_req["total_requirements"] == 0 and empty_req["requirement_coverage_rate"] is None
    assert empty_req["point_coverage_rate"] is None and empty_req["execution_rate"] is None and empty_req["verified_pass_rate"] is None
    empty_exec = client.get(f"/api/v1/projects/{pid}/test-coverage/execution", headers=headers).json()
    assert empty_exec["total_cases"] == 0 and empty_exec["execution_rate"] is None and empty_exec["verified_pass_rate"] is None

    req_id = client.post(f"/api/v1/projects/{pid}/test-requirements", headers=headers, json={"code": "REQ-C6-1", "title": "订单支付"}).json()["id"]
    pt_id = client.post(f"/api/v1/projects/{pid}/test-points", headers=headers, json={"requirement_id": req_id, "title": "余额充足支付"}).json()["id"]
    c1 = client.post(
        f"/api/v1/projects/{pid}/test-cases", headers=headers,
        json={"title": "支付成功主流程", "requirement_id": req_id, "test_point_id": pt_id, "steps": [{"action": "点击支付", "expected": "扣款成功"}]},
    ).json()["id"]
    c2 = client.post(
        f"/api/v1/projects/{pid}/test-cases", headers=headers,
        json={"title": "支付取消流程", "requirement_id": req_id, "test_point_id": pt_id},
    ).json()["id"]
    rev = client.post(f"/api/v1/projects/{pid}/test-cases/{c1}/review", headers=headers, json={"review_status": "approved"})
    assert rev.status_code == 200, rev.text

    _run_manual_pass(client, headers, pid, c1, status="passed")
    cov1 = client.get(f"/api/v1/projects/{pid}/test-coverage", headers=headers).json()
    assert cov1["total_cases"] == 2 and cov1["approved_cases"] == 1
    assert cov1["executed_cases"] == 1 and cov1["verified_pass_cases"] == 1 and cov1["verified_requirements"] == 0
    assert cov1["rows"][0]["verified_pass_cases"] == 1 and cov1["rows"][0]["verified_pass_rate"] == 50.0

    # 编辑 c1 断言升至 v2：v1 历史留存，当前版本覆盖降至 0 且标为需重新验证
    upd = client.patch(
        f"/api/v1/projects/{pid}/test-cases/{c1}", headers=headers,
        json={"expected_result": "扣款成功且生成电子发票", "change_summary": "新增发票断言"},
    )
    assert upd.status_code == 200 and upd.json()["version"] == 2
    hist = client.get(f"/api/v1/projects/{pid}/test-cases/{c1}/execution-history", headers=headers).json()
    assert hist["derived_status"] == "needs_reverification" and len(hist["results"]) == 1 and hist["results"][0]["is_stale"] is True
    cov2 = client.get(f"/api/v1/projects/{pid}/test-coverage", headers=headers).json()
    assert cov2["verified_pass_cases"] == 0 and cov2["needs_reverification_cases"] == 1

    # 归档 c2 后，活跃用例分母从 2 降为 1
    client.post(f"/api/v1/projects/{pid}/test-cases/{c2}/archive", headers=headers)
    cov3 = client.get(f"/api/v1/projects/{pid}/test-coverage", headers=headers).json()
    assert cov3["total_cases"] == 1 and cov3["rows"][0]["case_count"] == 1


def test_environment_isolation_and_archive_restore_lifecycle(client: TestClient) -> None:
    """test 环境通过绝不外泄到 preprod 环境；归档用例/执行集在预览与启动均被拦截，恢复不自动触发执行。"""
    headers, _, pid, _ = _setup_project(client, "env")
    env_test = client.post(f"/api/v1/projects/{pid}/environments", headers=headers, json={"name": "test", "base_url": "https://test.example.local"}).json()["id"]
    env_pre = client.post(f"/api/v1/projects/{pid}/environments", headers=headers, json={"name": "preprod", "base_url": "https://pre.example.local"}).json()["id"]
    cid = client.post(f"/api/v1/projects/{pid}/test-cases", headers=headers, json={"title": "环境隔离用例"}).json()["id"]
    set_id = client.post(
        f"/api/v1/projects/{pid}/execution-sets", headers=headers,
        json={"name": "核心回归集", "members": [{"member_type": "case", "case_id": cid}]},
    ).json()["id"]

    _run_manual_pass(client, headers, pid, cid, env_id=env_test, status="passed")
    assert client.get(f"/api/v1/projects/{pid}/test-cases/{cid}/execution-history", headers=headers, params={"environment_id": env_test}).json()["derived_status"] == "passed"
    assert client.get(f"/api/v1/projects/{pid}/test-cases/{cid}/execution-history", headers=headers, params={"environment_id": env_pre}).json()["derived_status"] == "no_evidence"
    assert client.get(f"/api/v1/projects/{pid}/test-coverage", headers=headers, params={"environment_id": env_test}).json()["verified_pass_cases"] == 1
    assert client.get(f"/api/v1/projects/{pid}/test-coverage", headers=headers, params={"environment_id": env_pre}).json()["verified_pass_cases"] == 0

    # 归档执行集与用例：预览/启动必须拦截
    client.post(f"/api/v1/projects/{pid}/execution-sets/{set_id}/archive", headers=headers)
    assert client.post(f"/api/v1/projects/{pid}/case-runs/preview", headers=headers, json={"execution_set_id": set_id}).status_code == 422
    client.post(f"/api/v1/projects/{pid}/test-cases/{cid}/archive", headers=headers)
    assert client.post(f"/api/v1/projects/{pid}/case-runs", headers=headers, json={"case_ids": [cid]}).status_code == 422

    # 恢复用例与执行集绝不自动触发执行
    with SessionLocal() as db:
        runs_before = db.scalar(select(func.count()).select_from(ExecTestRun).where(ExecTestRun.project_id == pid))
    client.post(f"/api/v1/projects/{pid}/test-cases/{cid}/restore", headers=headers)
    client.post(f"/api/v1/projects/{pid}/execution-sets/{set_id}/restore", headers=headers)
    with SessionLocal() as db:
        runs_after = db.scalar(select(func.count()).select_from(ExecTestRun).where(ExecTestRun.project_id == pid))
    assert runs_after == runs_before


def test_rerun_failed_original_manifest_vs_current_version(client: TestClient) -> None:
    """失败重跑显式区分 original_manifest（锁定原版本步骤快照）与 current_version（重跑最新版本），缺失清单返回 422。"""
    headers, org_id, pid, uid = _setup_project(client, "rr")
    cid = client.post(
        f"/api/v1/projects/{pid}/test-cases", headers=headers,
        json={"title": "重跑验证用例", "steps": [{"action": "步骤1", "expected": "预期1"}, {"action": "步骤2", "expected": "预期2"}]},
    ).json()["id"]
    src_run_id = _run_manual_pass(client, headers, pid, cid, status="failed")

    # 升级用例到 v2（增加第 3 步）
    client.patch(
        f"/api/v1/projects/{pid}/test-cases/{cid}", headers=headers,
        json={"steps": [{"action": "步骤1", "expected": "预期1"}, {"action": "步骤2", "expected": "预期2"}, {"action": "步骤3", "expected": "预期3"}]},
    )

    orig = client.post(f"/api/v1/projects/{pid}/test-runs/{src_run_id}/rerun-failed", headers=headers, json={"mode": "original_manifest"})
    assert orig.status_code == 201, orig.text
    orig_run = orig.json()
    assert orig_run["summary_json"]["rerun_mode"] == "original_manifest"
    assert orig_run["summary_json"]["source_run_id"] == src_run_id
    orig_res = client.get(f"/api/v1/projects/{pid}/test-runs/{orig_run['id']}/results", headers=headers).json()[0]
    assert orig_res["metrics_json"]["case_version"] == 1
    assert len(orig_res["metrics_json"]["step_snapshot"]) == 2

    curr = client.post(f"/api/v1/projects/{pid}/test-runs/{src_run_id}/rerun-failed", headers=headers, json={"mode": "current_version"})
    assert curr.status_code == 201, curr.text
    curr_run = curr.json()
    assert curr_run["summary_json"]["rerun_mode"] == "current_version"
    curr_res = client.get(f"/api/v1/projects/{pid}/test-runs/{curr_run['id']}/results", headers=headers).json()[0]
    assert curr_res["metrics_json"]["case_version"] == 2
    assert len(curr_res["metrics_json"]["step_snapshot"]) == 3

    # 无清单的旧运行请求 original_manifest 应明确拒绝并提示
    with SessionLocal() as db:
        legacy_run = ExecutionService.create_run(db, org_id=org_id, project_id=pid, run_type="case_run", user_id=uid, name="旧运行")
        db.add(ExecTestResult(run_id=legacy_run.id, project_id=pid, case_id=cid, case_title="重跑验证用例", status="failed", is_final=True))
        db.commit()
        legacy_id = legacy_run.id
    denied = client.post(f"/api/v1/projects/{pid}/test-runs/{legacy_id}/rerun-failed", headers=headers, json={"mode": "original_manifest"})
    assert denied.status_code == 422 and denied.json()["code"] == "RERUN_ORIGINAL_UNAVAILABLE"


def test_xlsx_conflicting_requirement_key_warns_without_arbitrary_binding(client: TestClient) -> None:
    """同项目两条需求共享相同名称时，XLSX 按名称匹配发出冲突警告不乱绑，同时完整保留步骤；按唯一编码可精确匹配。"""
    headers, _, pid, _ = _setup_project(client, "xlsx")
    r1 = client.post(f"/api/v1/projects/{pid}/test-requirements", headers=headers, json={"code": "REQ-SET-1", "title": "结算中心"}).json()["id"]
    client.post(f"/api/v1/projects/{pid}/test-requirements", headers=headers, json={"code": "REQ-SET-2", "title": "结算中心"})

    wb = Workbook()
    ws = wb.active
    ws.title = "TestCases"
    ws.append(["import_key", "title", "requirement_key", "steps", "step_expected"])
    ws.append(["K1", "同名冲突用例", "结算中心", "1. 登录\n2. 结算", "1. 成功\n2. 出账"])
    ws.append(["K2", "编码精确用例", "REQ-SET-1", "1. 登录", "1. 成功"])
    buf = io.BytesIO()
    wb.save(buf)

    prev = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/preview", headers=headers,
        files={"file": ("cases.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert prev.status_code == 200, prev.text
    items = prev.json()["items"]
    conflict_row, exact_row = items[0], items[1]
    assert conflict_row["mapped_requirement_id"] is None
    assert any("冲突" in w for w in conflict_row["warnings"])
    assert len(conflict_row["steps"]) == 2
    assert exact_row["mapped_requirement_id"] == r1
    assert exact_row["warnings"] == []
