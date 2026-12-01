"""缺陷管理、飞书受控分享、统一测试报告、真实 Allure/JUnit、通知与统一回收站全链路验收测试。"""
from __future__ import annotations

import io
import json
import zipfile
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.execution.service import ExecutionService
from tests.conftest import register_and_login


def _setup_project(client: TestClient, username: str, email: str, org_slug: str, proj_key: str) -> tuple[int, dict[str, str], int, int]:
    uid, tok = register_and_login(client, username, email)
    h = {"Authorization": f"Bearer {tok}"}
    org_id = client.post("/api/v1/organizations", headers=h, json={"name": f"组织-{proj_key}", "slug": org_slug}).json()["id"]
    pid = client.post(
        "/api/v1/projects",
        headers=h,
        json={"organization_id": org_id, "name": f"项目-{proj_key}", "key": proj_key},
    ).json()["id"]
    return uid, h, org_id, pid


def _make_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_defect_lifecycle_state_machine_batch_io_and_analytics(client: TestClient) -> None:
    """验收缺陷完整生命周期、服务端状态机拦截、评论历史、附件截图、批量操作、导入导出与统计趋势。"""
    owner_id, h, _, pid = _setup_project(client, "qm_owner", "qm_owner@example.com", "qm-org-1", "QM1")
    _, h_other, _, pid_other = _setup_project(client, "qm_other", "qm_other@example.com", "qm-org-2", "QM2")

    # 准备测试用例与测试计划用于资产关联
    suite_id = client.post(f"/api/v1/projects/{pid}/test-suites", headers=h, json={"name": "质量回归套件"}).json()["id"]
    case_id = client.post(
        f"/api/v1/projects/{pid}/test-cases",
        headers=h,
        json={"suite_id": suite_id, "title": "提交订单校验", "case_type": "manual", "priority": "P1"},
    ).json()["id"]
    plan_id = client.post(
        f"/api/v1/projects/{pid}/test-plans",
        headers=h,
        json={"name": "迭代质量计划", "suite_ids": [suite_id]},
    ).json()["id"]

    # 跨项目关联用例必须被 404 拒绝
    bad_link = client.post(
        f"/api/v1/projects/{pid_other}/defects",
        headers=h_other,
        json={"title": "越权关联测试", "linked_case_id": case_id},
    )
    assert bad_link.status_code == 404

    # 1. 创建缺陷并校验编号、报告人、资产关联与合法下一状态
    created = client.post(
        f"/api/v1/projects/{pid}/defects",
        headers=h,
        json={
            "title": "下单接口超时导致订单重复创建",
            "module_name": "订单中心",
            "category": "api",
            "severity": "critical",
            "priority": "P0",
            "reproduction_steps": "1. 提交订单\n2. 模拟网络超时重试",
            "actual_result": "生成两条重复订单",
            "expected_result": "幂等拦截仅生成一条订单",
            "linked_case_id": case_id,
            "linked_plan_id": plan_id,
        },
    )
    assert created.status_code == 201, created.text
    bug = created.json()
    bug_id = bug["id"]
    assert bug["defect_key"] == "QM1-BUG-0001"
    assert bug["status"] == "待确认"
    assert bug["reporter_user_id"] == owner_id
    assert bug["linked_case_id"] == case_id
    assert bug["linked_plan_id"] == plan_id
    assert "已确认" in bug["allowed_next_statuses"]

    # 2. 非法状态跳转必须由服务端拒绝（待确认 -> 已关闭 / 已修复 均非法）
    illegal_patch = client.patch(
        f"/api/v1/projects/{pid}/defects/{bug_id}",
        headers=h,
        json={"status": "已关闭"},
    )
    assert illegal_patch.status_code == 400
    assert illegal_patch.json()["code"] == "INVALID_STATUS_TRANSITION"

    illegal_action = client.post(
        f"/api/v1/projects/{pid}/defects/{bug_id}/transition",
        headers=h,
        json={"action": "close", "comment": "尝试跳过修复直接关闭"},
    )
    assert illegal_action.status_code == 400

    # 3. 完整合法生命周期：分配 -> 确认 -> 开始处理 -> 修复 -> 复测 -> 关闭 -> 重新打开
    for payload, expected_status in [
        ({"action": "assign", "assignee_user_id": owner_id, "comment": "分配给负责人"}, "待确认"),
        ({"action": "confirm", "comment": "已复现确认"}, "已确认"),
        ({"action": "start", "comment": "开始排查"}, "处理中"),
        ({"action": "fix", "fix_record": "增加幂等锁校验", "comment": "修复完成"}, "已修复"),
        ({"action": "retest", "comment": "提测复测"}, "待复测"),
        ({"action": "close", "comment": "复测通过关闭"}, "已关闭"),
        ({"action": "reopen", "comment": "压测复现重新打开"}, "重新打开"),
    ]:
        r = client.post(f"/api/v1/projects/{pid}/defects/{bug_id}/transition", headers=h, json=payload)
        assert r.status_code == 200, r.text
        assert r.json()["status"] == expected_status

    # 4. 评论与变更历史
    cmt = client.post(f"/api/v1/projects/{pid}/defects/{bug_id}/comments", headers=h, json={"content": "补充压测日志证据"})
    assert cmt.status_code == 201
    history = client.get(f"/api/v1/projects/{pid}/defects/{bug_id}/comments", headers=h).json()
    assert len(history) >= 8
    assert any(item["event_type"] == "status_change" and item["field_changes"] for item in history)
    assert any(item["event_type"] == "comment" and "压测日志" in item["content"] for item in history)

    # 5. 附件与截图上传、列表与下载
    att = client.post(
        f"/api/v1/projects/{pid}/defects/{bug_id}/attachments",
        headers=h,
        files={"file": ("bug_screen.png", b"\x89PNG\r\n\x1a\nFAKEPNGDATA", "image/png")},
        data={"is_internal": "true"},
    )
    assert att.status_code == 201
    att_data = att.json()
    assert att_data["is_screenshot"] is True and att_data["is_internal"] is True
    atts = client.get(f"/api/v1/projects/{pid}/defects/{bug_id}/attachments", headers=h).json()
    assert len(atts) == 1
    dl = client.get(f"/api/v1/projects/{pid}/defects/{bug_id}/attachments/{att_data['id']}/download", headers=h)
    assert dl.status_code == 200 and dl.content.startswith(b"\x89PNG")

    # 6. 批量导入（CSV：2条合法 + 1条非法严重程度）与 Excel 导出
    csv_content = (
        "标题,模块,类型,严重程度,优先级,复现步骤\n"
        "导入缺陷A,支付,api,high,P1,步骤A\n"
        "导入缺陷B,用户,ui,low,P3,步骤B\n"
        "非法枚举缺陷,用户,api,ultra_bad,P1,步骤C\n"
    ).encode("utf-8")
    imp = client.post(
        f"/api/v1/projects/{pid}/defects/import",
        headers=h,
        files={"file": ("defects.csv", csv_content, "text/csv")},
    )
    assert imp.status_code == 200, imp.text
    imp_res = imp.json()
    assert imp_res["created_count"] == 2 and imp_res["failed_count"] == 1
    assert imp_res["errors"][0]["row_number"] == 4

    xls = client.get(f"/api/v1/projects/{pid}/defects/export-excel", headers=h)
    assert xls.status_code == 200 and len(xls.content) > 200

    # 7. 批量修改（合法修改 + 含非法状态整批拒绝）
    all_bugs = client.get(f"/api/v1/projects/{pid}/defects", headers=h).json()["items"]
    bug_ids = [b["id"] for b in all_bugs]
    bad_batch = client.post(
        f"/api/v1/projects/{pid}/defects/batch-update",
        headers=h,
        json={"defect_ids": bug_ids, "status": "已关闭"},
    )
    assert bad_batch.status_code == 400

    ok_batch = client.post(
        f"/api/v1/projects/{pid}/defects/batch-update",
        headers=h,
        json={"defect_ids": bug_ids, "priority": "P1", "status": "处理中", "comment": "统一进入处理中"},
    )
    assert ok_batch.status_code == 200 and ok_batch.json()["affected"] == 3

    # 8. 缺陷统计与趋势
    analytics = client.get(f"/api/v1/projects/{pid}/defects/analytics?days=7", headers=h)
    assert analytics.status_code == 200
    stat = analytics.json()
    assert stat["total_count"] == 3
    assert stat["by_status"]["处理中"] == 3
    assert len(stat["trend"]) == 7

    # 9. 权限隔离：项目外用户访问缺陷详情被拒绝
    assert client.get(f"/api/v1/projects/{pid}/defects/{bug_id}", headers=h_other).status_code in {403, 404}


def test_feishu_controlled_share_audit_and_revocation(client: TestClient) -> None:
    """验收飞书缺陷匿名分享：脱敏、最小可见范围、访问审计、仅允许已解决/待复测、审核回写与撤销。"""
    _, h, _, pid = _setup_project(client, "share_owner", "share_owner@example.com", "share-org", "SHR")

    b1 = client.post(
        f"/api/v1/projects/{pid}/defects",
        headers=h,
        json={
            "title": "登录态异常失效",
            "severity": "high",
            "priority": "P1",
            "reproduction_steps": "携带 Authorization: Bearer secret_abc_999 请求接口",
            "api_evidence": {"internal_env": "prod-db", "secret": "should_never_leak"},
        },
    ).json()
    b2 = client.post(
        f"/api/v1/projects/{pid}/defects",
        headers=h,
        json={"title": "未授权分享的内部缺陷", "severity": "low", "priority": "P3"},
    ).json()

    # 仅选择 b1 创建受控分享批次（不传真实飞书凭据时，feishu_webhook_notified 必须为 False）
    batch_resp = client.post(
        f"/api/v1/projects/{pid}/defect-shares",
        headers=h,
        json={
            "title": "开发联调修复清单",
            "defect_ids": [b1["id"]],
            "expires_hours": 24,
            "require_review_before_writeback": True,
            "allowed_fields": ["defect_key", "title", "reproduction_steps", "api_evidence"],  # api_evidence 会被白名单过滤
        },
    )
    assert batch_resp.status_code == 201, batch_resp.text
    batch = batch_resp.json()
    token = batch["share_token"]
    assert len(token) >= 40
    assert "api_evidence" not in batch["allowed_fields"]
    assert batch["feishu_webhook_notified"] is False

    # 匿名查看：不泄露 api_evidence，敏感 Bearer Token 已脱敏
    pub = client.get(f"/api/v1/public/defect-shares/{token}")
    assert pub.status_code == 200
    pub_data = pub.json()
    assert pub_data["allowed_external_statuses"] == ["已解决", "待复测"]
    assert len(pub_data["items"]) == 1
    item = pub_data["items"][0]
    assert "api_evidence" not in item
    assert "secret_abc_999" not in item["reproduction_steps"]
    assert "[REDACTED]" in item["reproduction_steps"]

    # 外部尝试提交非法状态（如 已关闭）被拒绝
    bad_status = client.post(
        f"/api/v1/public/defect-shares/{token}/defects/{b1['id']}/feedback",
        json={"proposed_status": "已关闭", "fix_note": "非法关闭", "operator_name": "dev_x"},
    )
    assert bad_status.status_code == 422

    # 外部尝试操作未在批次内的缺陷 b2 被 404 拦截并记入审计
    out_of_scope = client.post(
        f"/api/v1/public/defect-shares/{token}/defects/{b2['id']}/feedback",
        json={"proposed_status": "已解决", "fix_note": "越权修改", "operator_name": "dev_x"},
    )
    assert out_of_scope.status_code == 404

    # 外部合法提交“已解决” -> 进入待审（归一化为 已修复）
    fb = client.post(
        f"/api/v1/public/defect-shares/{token}/defects/{b1['id']}/feedback",
        json={"proposed_status": "已解决", "fix_note": "已修复 Token 刷新竞态", "operator_name": "dev_li"},
    )
    assert fb.status_code == 200
    assert fb.json()["writeback_status"] == "pending_review"
    assert fb.json()["proposed_status"] == "已修复"

    # 审计日志完整记录了 view / denied / feedback
    logs = client.get(f"/api/v1/projects/{pid}/defect-shares/{batch['id']}/access-logs", headers=h).json()
    actions = {entry["action"] for entry in logs}
    assert {"view", "denied", "feedback"}.issubset(actions)

    # 测试审核通过 -> 正式回写状态为 已修复
    reviewed = client.post(
        f"/api/v1/projects/{pid}/defect-share-items/{item['share_item_id']}/review",
        headers=h,
        json={"approve": True, "comment": "代码已合入，同意回写"},
    )
    assert reviewed.status_code == 200 and reviewed.json()["status"] == "已修复"

    # 撤销分享链接后匿名访问立即 404
    assert client.post(f"/api/v1/projects/{pid}/defect-shares/{batch['id']}/revoke", headers=h).status_code == 204
    assert client.get(f"/api/v1/public/defect-shares/{token}").status_code == 404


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
    assert client.post(
        f"/api/v1/projects/{pid}/reports/import-junit",
        headers=h,
        files={"file": ("xxe.xml", xxe_xml, "application/xml")},
    ).status_code == 400

    empty_xml = b'<?xml version="1.0"?><testsuite name="empty"></testsuite>'
    assert client.post(
        f"/api/v1/projects/{pid}/reports/import-junit",
        headers=h,
        files={"file": ("empty.xml", empty_xml, "application/xml")},
    ).status_code == 400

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

    assert client.post(
        f"/api/v1/projects/{pid}/defects/{d1['id']}/transition",
        headers=h_owner,
        json={"action": "confirm", "comment": "确认存在风险"},
    ).status_code == 200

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
