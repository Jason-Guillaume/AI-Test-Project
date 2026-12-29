"""缺陷管理全生命周期状态机与飞书受控分享验收测试。"""
from __future__ import annotations

from fastapi.testclient import TestClient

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


def test_defect_lifecycle_state_machine_batch_io_and_analytics(client: TestClient) -> None:
    """验收缺陷完整生命周期、服务端状态机拦截、评论历史、附件截图、批量操作、导入导出与统计趋势。"""
    owner_id, h, _, pid = _setup_project(client, "qm_owner", "qm_owner@example.com", "qm-org-1", "QM1")
    _, h_other, _, pid_other = _setup_project(client, "qm_other", "qm_other@example.com", "qm-org-2", "QM2")

    # 准备测试用例与运行记录用于资产关联
    suite_id = client.post(f"/api/v1/projects/{pid}/test-suites", headers=h, json={"name": "质量回归套件"}).json()["id"]
    case_id = client.post(
        f"/api/v1/projects/{pid}/test-cases",
        headers=h,
        json={"suite_id": suite_id, "title": "提交订单校验", "case_type": "manual", "priority": "P1"},
    ).json()["id"]
    # 测试计划已下线：缺陷关联到一次真实的手工用例运行
    run_id = client.post(
        f"/api/v1/projects/{pid}/case-runs",
        headers=h,
        json={"case_ids": [case_id], "name": "迭代质量手工回归"},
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
            "linked_run_id": run_id,
        },
    )
    assert created.status_code == 201, created.text
    bug = created.json()
    bug_id = bug["id"]
    assert bug["defect_key"] == "QM1-BUG-0001"
    assert bug["status"] == "待确认"
    assert bug["reporter_user_id"] == owner_id
    assert bug["linked_case_id"] == case_id
    assert bug["linked_run_id"] == run_id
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
    ).encode()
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

    # 外部不填写处理人姓名与修复说明也允许提交
    blank_fb = client.post(
        f"/api/v1/public/defect-shares/{token}/defects/{b1['id']}/feedback",
        json={"proposed_status": "待复测"},
    )
    assert blank_fb.status_code == 200
    assert blank_fb.json()["writeback_status"] == "pending_review"
    assert blank_fb.json()["proposed_status"] == "待复测"
    assert blank_fb.json()["submitted_by_name"] == ""
    assert blank_fb.json()["proposed_fix_note"] == ""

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
