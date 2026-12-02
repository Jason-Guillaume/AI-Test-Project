"""统一测试报告、真实 Allure/JUnit 导入、通知管理与统一回收站全链路验收测试。"""
from __future__ import annotations

import io
import json
import zipfile
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.execution.service import ExecutionService
from tests.conftest import ensure_admin_headers, register_and_login


def _setup_project(
    client: TestClient, username: str, email: str, org_slug: str, proj_key: str
) -> tuple[int, dict[str, str], int, int]:
    uid, tok = register_and_login(client, username, email)
    h = {"Authorization": f"Bearer {tok}"}
    h_admin = ensure_admin_headers(client)
    org_id = client.post("/api/v1/organizations", headers=h_admin, json={"name": f"组织-{proj_key}", "slug": org_slug}).json()["id"]
    pid = client.post(
        "/api/v1/projects",
        headers=h_admin,
        json={"organization_id": org_id, "name": f"项目-{proj_key}", "key": proj_key},
    ).json()["id"]
    client.post(f"/api/v1/organizations/{org_id}/members", headers=h_admin, json={"user_id": uid, "role": "member"})
    client.post(f"/api/v1/projects/{pid}/members", headers=h_admin, json={"user_id": uid, "role": "owner"})
    return uid, h, org_id, pid


def _make_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_unified_reports_no_false_pass_allure_and_junit(client: TestClient) -> None:
    """验收统一报告绝不假通过、真实 Allure 产物校验/预览/下载/清理、安全 JUnit XML 幂等导入。"""
    uid, h, org_id, pid = _setup_project(client, "rpt_owner", "rpt_owner@example.com", "rpt-org", "RPT")
    _, h_other, _, _ = _setup_project(client, "rpt_other", "rpt_other@example.com", "rpt-org-2", "RPT2")

    # 1. 验证严禁将空结果 / 全量未执行 / 全量阻塞 / 全量取消判定为 passed
    with SessionLocal() as db:
        empty_run = ExecutionService.create_run(db, org_id=org_id, project_id=pid, run_type="manual", name="空运行", user_id=uid)
        ExecutionService.finalize_run(db, empty_run)

        unexec_run = ExecutionService.create_run(db, org_id=org_id, project_id=pid, run_type="manual", name="全量未执行", user_id=uid)
        ExecutionService.add_result(db, run=unexec_run, case_title="用例1", status="unexecuted")
        ExecutionService.finalize_run(db, unexec_run)

        blocked_run = ExecutionService.create_run(db, org_id=org_id, project_id=pid, run_type="scenario", name="全量阻塞", user_id=uid)
        ExecutionService.add_result(db, run=blocked_run, case_title="阻塞用例", status="blocked", error_message="依赖服务不可用")
        ExecutionService.finalize_run(db, blocked_run)

        mixed_run = ExecutionService.create_run(db, org_id=org_id, project_id=pid, run_type="ui", name="UI回归", user_id=uid)
        ExecutionService.add_result(db, run=mixed_run, case_title="登录页", status="passed", duration_ms=150)
        ExecutionService.add_result(db, run=mixed_run, case_title="结算页", status="failed", duration_ms=220, error_message="按钮未出现")
        ExecutionService.add_result(db, run=mixed_run, case_title="导出页", status="cancelled", duration_ms=10)
        ExecutionService.save_artifact(
            db, project_id=pid, run_id=mixed_run.id, kind="screenshot", filename="fail.png", content=b"\x89PNGDATA", content_type="image/png"
        )
        ExecutionService.finalize_run(db, mixed_run)
        db.commit()
        empty_id, unexec_id, blocked_id, mixed_id = empty_run.id, unexec_run.id, blocked_run.id, mixed_run.id

    for rid, expected_st in [(empty_id, "incomplete"), (unexec_id, "incomplete"), (blocked_id, "blocked"), (mixed_id, "failed")]:
        rep = client.post(f"/api/v1/projects/{pid}/reports/from-run", headers=h, json={"run_id": rid})
        assert rep.status_code == 201
        detail = client.get(f"/api/v1/projects/{pid}/reports/{rep.json()['id']}", headers=h).json()
        assert detail["run_status"] == expected_st
        assert detail["run_status"] != "passed"
        if rid == mixed_id:
            mixed_report_id = rep.json()["id"]
            assert detail["passed_count"] == 1 and detail["failed_count"] == 1 and detail["cancelled_count"] == 1
            assert len(detail["failure_reasons"]) == 1
            assert len(detail["evidences"]) == 1

    # 2. JUnit XML 安全解析：XXE 防御 + 空用例拒绝 + 幂等导入
    xxe_xml = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><testsuite><testcase name="&xxe;"/></testsuite>'
    assert (
        client.post(
            f"/api/v1/projects/{pid}/reports/import-junit",
            headers=h,
            files={"file": ("xxe.xml", xxe_xml, "application/xml")},
        ).status_code
        == 400
    )

    empty_xml = b'<?xml version="1.0"?><testsuite name="empty"></testsuite>'
    assert (
        client.post(
            f"/api/v1/projects/{pid}/reports/import-junit",
            headers=h,
            files={"file": ("empty.xml", empty_xml, "application/xml")},
        ).status_code
        == 400
    )

    valid_junit = b"""<?xml version="1.0" encoding="UTF-8"?>
<testsuites>
  <testsuite name="suite1" tests="3">
    <testcase classname="order.test" name="test_create" time="0.25"/>
    <testcase classname="order.test" name="test_pay" time="0.40">
      <failure type="AssertionError" message="expected 200 got 500">stack line 1</failure>
    </testcase>
    <testcase classname="order.test" name="test_refund" time="0.05">
      <skipped message="blocked by gateway"/>
    </testcase>
  </testsuite>
</testsuites>"""
    j1 = client.post(
        f"/api/v1/projects/{pid}/reports/import-junit",
        headers=h,
        files={"file": ("junit.xml", valid_junit, "application/xml")},
        data={"run_name": "本地流水线构建 #12", "idempotency_key": "local-build-12"},
    )
    assert j1.status_code == 200, j1.text
    j1_data = j1.json()
    assert j1_data["idempotent_reused"] is False
    assert j1_data["total_count"] == 3 and j1_data["passed_count"] == 1 and j1_data["failed_count"] == 1 and j1_data["blocked_count"] == 1
    assert j1_data["run_status"] == "failed"
    assert len(j1_data["failures"]) == 2

    # 幂等重复导入返回相同 run_id 和 report_id
    j2 = client.post(
        f"/api/v1/projects/{pid}/reports/import-junit",
        headers=h,
        files={"file": ("junit.xml", valid_junit, "application/xml")},
        data={"run_name": "本地流水线构建 #12", "idempotency_key": "local-build-12"},
    )
    assert j2.status_code == 200 and j2.json()["idempotent_reused"] is True
    assert j2.json()["run_id"] == j1_data["run_id"]

    # 3. 真实 Allure 报告：拒绝伪造 HTML 与 Zip Slip；接受真实 Allure Results 与静态报告包
    forged_zip = _make_zip({"index.html": b"<html><body>fake allure</body></html>"})
    r_forged = client.post(
        f"/api/v1/projects/{pid}/allure-reports/upload",
        headers=h,
        files={"file": ("forged.zip", forged_zip, "application/zip")},
        data={"source_type": "allure_static_bundle", "report_id": str(mixed_report_id)},
    )
    assert r_forged.status_code == 400 and r_forged.json()["code"] == "FORGED_ALLURE_HTML_REJECTED"

    slip_zip = _make_zip({"../evil.txt": b"boom", "index.html": b"ok", "app.js": b"ok"})
    r_slip = client.post(
        f"/api/v1/projects/{pid}/allure-reports/upload",
        headers=h,
        files={"file": ("slip.zip", slip_zip, "application/zip")},
        data={"source_type": "allure_static_bundle"},
    )
    assert r_slip.status_code == 400 and r_slip.json()["code"] == "UNSAFE_ARCHIVE_PATH"

    # 上传真实 Allure Results zip
    results_zip = _make_zip(
        {
            "abc-result.json": json.dumps({"name": "test_checkout", "status": "passed", "start": 1000, "stop": 1350}).encode(),
            "def-result.json": json.dumps({"name": "test_coupon", "status": "failed", "start": 1350, "stop": 1500}).encode(),
        }
    )
    v1 = client.post(
        f"/api/v1/projects/{pid}/allure-reports/upload",
        headers=h,
        files={"file": ("allure-results.zip", results_zip, "application/zip")},
        data={"source_type": "allure_results", "report_id": str(mixed_report_id)},
    )
    assert v1.status_code == 201 and v1.json()["version_no"] == 1
    assert v1.json()["summary_json"]["passed"] == 1 and v1.json()["summary_json"]["failed"] == 1

    # 上传真实 Allure 静态报告包
    static_zip = _make_zip(
        {
            "index.html": b"<!doctype html><html><body><div id='allure-root'>Real Allure</div></body></html>",
            "app.js": b"console.log('allure');",
            "widgets/summary.json": json.dumps({"statistic": {"total": 2, "passed": 1, "failed": 1}}).encode(),
        }
    )
    v2 = client.post(
        f"/api/v1/projects/{pid}/allure-reports/upload",
        headers=h,
        files={"file": ("allure-report.zip", static_zip, "application/zip")},
        data={"source_type": "allure_static_bundle", "report_id": str(mixed_report_id)},
    )
    assert v2.status_code == 201 and v2.json()["version_no"] == 2
    v2_id = v2.json()["id"]

    # 受控在线查看 + 越权访问拒绝 + 公开报告分享查看 + 下载归档 + 存储清理
    view_ok = client.get(f"/api/v1/projects/{pid}/allure-reports/{v2_id}/view/index.html", headers=h)
    assert view_ok.status_code == 200 and b"Real Allure" in view_ok.content
    assert client.get(f"/api/v1/projects/{pid}/allure-reports/{v2_id}/view/index.html", headers=h_other).status_code in {403, 404}

    pub_rep = client.post(f"/api/v1/projects/{pid}/reports/{mixed_report_id}/share", headers=h, json={"expires_hours": 12}).json()
    pub_allure = client.get(f"/api/v1/public/reports/{pub_rep['share_token']}/allure/{v2_id}/view/index.html")
    assert pub_allure.status_code == 200 and b"Real Allure" in pub_allure.content

    dl_zip = client.get(f"/api/v1/projects/{pid}/allure-reports/{v2_id}/download", headers=h)
    assert dl_zip.status_code == 200 and len(dl_zip.content) > 50

    cleaned = client.post(
        f"/api/v1/projects/{pid}/allure-reports/cleanup",
        headers=h,
        json={"keep_latest_versions": 1, "older_than_days": 0},
    )
    assert cleaned.status_code == 200 and cleaned.json()["cleaned_versions"] == 1


def test_notifications_desensitization_no_rollback_and_recycle_bin(client: TestClient) -> None:
    """验收通知管理（权限隔离、脱敏、SSRF 拦截、失败不回滚主事务）与统一回收站全闭环。"""
    _, h_owner, _, pid = _setup_project(client, "ntf_owner", "ntf_owner@example.com", "ntf-org", "NTF")
    _, h_outsider, _, _ = _setup_project(client, "ntf_out", "ntf_out@example.com", "ntf-org-2", "OUT")

    # 1. 创建飞书机器人渠道（内网地址测试会被 SSRF 防护拦截并如实记录 blocked_ssrf，不伪造成功）
    ch = client.post(
        f"/api/v1/projects/{pid}/notification-channels",
        headers=h_owner,
        json={
            "name": "研发质量飞书群",
            "webhook_url": "http://127.0.0.1:19999/open-apis/bot/v2/hook/secret_hook_token",
            "signing_secret": "feishu-sign-secret",
            "subscribed_events": ["defect_status_changed", "job_failed", "test_plan_run"],
        },
    )
    assert ch.status_code == 201
    ch_data = ch.json()
    assert "secret_hook_token" not in ch_data["webhook_url_masked"]
    assert ch_data["has_signing_secret"] is True

    test_deliv = client.post(f"/api/v1/projects/{pid}/notification-channels/{ch_data['id']}/test", headers=h_owner)
    assert test_deliv.status_code == 200
    assert test_deliv.json()["status"] == "blocked_ssrf"

    # 2. 创建缺陷并流转状态 -> 验证站内通知脱敏、权限隔离、已读与批量已读
    d1 = client.post(
        f"/api/v1/projects/{pid}/defects",
        headers=h_owner,
        json={"title": "接口泄露 password=MySuperSecret123 问题", "severity": "high"},
    ).json()
    d2 = client.post(
        f"/api/v1/projects/{pid}/defects",
        headers=h_owner,
        json={"title": "待回收测试缺陷", "severity": "medium"},
    ).json()

    assert (
        client.post(
            f"/api/v1/projects/{pid}/defects/{d1['id']}/transition",
            headers=h_owner,
            json={"action": "confirm", "comment": "确认存在风险"},
        ).status_code
        == 200
    )

    # 通知异常时不能导致主业务回滚
    with patch("app.modules.notifications.notification_service.send_feishu_text_message", side_effect=RuntimeError("模拟飞书网络崩溃")):
        r_start = client.post(
            f"/api/v1/projects/{pid}/defects/{d1['id']}/transition",
            headers=h_owner,
            json={"action": "start"},
        )
        assert r_start.status_code == 200 and r_start.json()["status"] == "处理中"

    notifs = client.get(f"/api/v1/notifications?project_id={pid}", headers=h_owner).json()["items"]
    assert len(notifs) >= 1
    assert all("MySuperSecret123" not in (n["title"] + n["content"]) for n in notifs)
    assert any("[REDACTED]" in (n["title"] + n["content"]) for n in notifs)

    # 项目外用户无权看到本项目通知
    outsider_notifs = client.get("/api/v1/notifications", headers=h_outsider).json()["items"]
    assert len(outsider_notifs) == 0

    # 单条已读 + 批量已读
    summary_before = client.get(f"/api/v1/notifications/summary?project_id={pid}", headers=h_owner).json()
    assert summary_before["unread_count"] >= 1
    assert client.post(f"/api/v1/notifications/{notifs[0]['id']}/read", headers=h_owner).status_code == 200
    assert client.post("/api/v1/notifications/batch-read", headers=h_owner, json={"project_id": pid}).status_code == 200
    summary_after = client.get(f"/api/v1/notifications/summary?project_id={pid}", headers=h_owner).json()
    assert summary_after["unread_count"] == 0

    # 3. 统一回收站：批量删除 -> 资源类型筛选 -> 批量恢复 -> 永久删除审批与关联拦截 -> 清理策略
    del_resp = client.post(
        f"/api/v1/projects/{pid}/defects/batch-delete",
        headers=h_owner,
        json={"defect_ids": [d1["id"], d2["id"]], "reason": "误建清理"},
    )
    assert del_resp.status_code == 200 and del_resp.json()["affected"] == 2

    # 列表不再显示已删除缺陷
    assert client.get(f"/api/v1/projects/{pid}/defects", headers=h_owner).json()["total"] == 0

    # 回收站可见 2 条 defect 记录，且项目外用户无法访问
    assert client.get(f"/api/v1/projects/{pid}/recycle-bin", headers=h_outsider).status_code in {403, 404}
    rb = client.get(f"/api/v1/projects/{pid}/recycle-bin?resource_type=defect", headers=h_owner).json()
    assert rb["total"] == 2
    rec_by_res = {r["resource_id"]: r for r in rb["items"]}
    assert rec_by_res[d1["id"]]["deleted_by_name"] == "ntf_owner"
    assert rec_by_res[d1["id"]]["delete_reason"] == "误建清理"

    # 通过回收站契约批量恢复 d1
    restored = client.post(
        f"/api/v1/projects/{pid}/recycle-bin/batch-restore",
        headers=h_owner,
        json={"record_ids": [rec_by_res[d1["id"]]["id"]], "conflict_strategy": "reject"},
    )
    assert restored.status_code == 200 and restored.json()["restored_count"] == 1
    assert client.get(f"/api/v1/projects/{pid}/defects/{d1['id']}", headers=h_owner).status_code == 200

    # 对 d2 发起永久删除审批 -> 项目负责人审批通过 -> 彻底物理清除
    purge_req = client.post(
        f"/api/v1/projects/{pid}/recycle-bin/{rec_by_res[d2['id']]['id']}/purge-request",
        headers=h_owner,
        json={"reason": "确认废弃测试数据"},
    )
    assert purge_req.status_code == 201
    approval_id = purge_req.json()["id"]

    approve = client.post(
        f"/api/v1/projects/{pid}/recycle-bin/purge-approvals/{approval_id}/review",
        headers=h_owner,
        json={"approve": True, "comment": "同意物理清除"},
    )
    assert approve.status_code == 200 and approve.json()["status"] == "approved"

    # 验证回收站清理策略 dry_run 接口可用
    dry_clean = client.post(
        f"/api/v1/projects/{pid}/recycle-bin/cleanup",
        headers=h_owner,
        json={"retention_days": 0, "dry_run": True},
    )
    assert dry_clean.status_code == 200 and dry_clean.json()["dry_run"] is True
