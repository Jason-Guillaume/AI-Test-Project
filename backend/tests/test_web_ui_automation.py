"""Web UI Playwright 自动化测试端到端真实验收测试。"""
from __future__ import annotations

import json
import time

from fastapi.testclient import TestClient

from app.modules.web_testing.browser_runtime import list_active_run_ids
from tests.helpers.execution_helpers import wait_web_run
from tests.helpers.web_security_target import setup_web_security_project, start_target_server


def test_web_ui_playwright_full_lifecycle(client: TestClient, admin_token: str) -> None:
    """验收：浏览器安装检测、语义定位、上传下载、页面切换、认证态捕获与复用、断言失败证据、任务取消与探索草稿审核。"""
    srv, base_url, port = start_target_server()
    try:
        h, pid, env_id, _, _, _ = setup_web_security_project(client, admin_token, port)

        # 1. 验证真实浏览器安装状态
        rt = client.get(f"/api/v1/projects/{pid}/web-testing/runtime", headers=h)
        assert rt.status_code == 200
        assert rt.json()["browsers"]["chromium"]["installed"] is True

        # 2. 创建页面对象（语义化定位器优先）与公共操作（复用 BusinessScenario）
        po = client.post(
            f"/api/v1/projects/{pid}/web-pages",
            headers=h,
            json={
                "name": "LoginPage",
                "url_path": "/ui/login",
                "locators": {
                    "username": {"strategy": "test_id", "value": "username-input"},
                    "password": {"strategy": "label", "value": "密码"},
                    "submit": {"strategy": "role", "value": "button", "name": "立即登录"},
                },
            },
        )
        assert po.status_code == 201
        scenario = client.post(
            f"/api/v1/projects/{pid}/scenarios",
            headers=h,
            json={
                "name": "公共登录操作",
                "steps": [
                    {"action": "fill", "locator": {"strategy": "page_object", "page_object": "LoginPage", "value": "username"}, "value": "${env.login_user}"},
                    {"action": "fill", "locator": {"strategy": "page_object", "page_object": "LoginPage", "value": "password"}, "value": "${env.login_pwd}", "sensitive": True},
                    {"action": "click", "locator": {"strategy": "page_object", "page_object": "LoginPage", "value": "submit"}},
                ],
            },
        )
        assert scenario.status_code == 201
        scenario_id = scenario.json()["id"]

        # 3. 完整 UI 执行：公共操作 + 下拉/勾选/上传/下载/动态等待/新标签页切换/认证态捕获
        run1 = client.post(
            f"/api/v1/projects/{pid}/web-testing/execute",
            headers=h,
            json={
                "name": "登录与全功能交互",
                "start_url": "/ui/login",
                "environment_id": env_id,
                "save_auth_profile_name": "qa-logged-in",
                "steps": [
                    {"action": "call_action", "scenario_id": scenario_id},
                    {"action": "select", "selector": "testid=role-select", "value": "qa"},
                    {"action": "check", "selector": "testid=remember-box"},
                    {"action": "upload", "selector": "testid=file-upload", "file_name": "sample.txt", "file_content": "hello-upload"},
                    {"action": "wait_for_text", "value": "登录成功:qa_alice"},
                    {"action": "assert_text", "selector": "testid=login-status", "expected": "登录成功:qa_alice"},
                    {"action": "download", "selector": "testid=download-link"},
                    {"action": "click", "selector": "testid=popup-link"},
                    {"action": "wait", "value": 300},
                    {"action": "switch_page", "page_index": 1},
                    {"action": "assert_text", "selector": "testid=popup-text", "expected": "新标签页切换成功"},
                ],
            },
        )
        assert run1.status_code == 200, run1.text
        run1_data = wait_web_run(client, h, pid, run1.json()["id"])
        assert run1_data["status"] == "passed", run1_data
        assert run1_data["summary_json"]["resources_reclaimed"] is True
        saved_auth_id = run1_data["summary_json"]["saved_auth_profile_id"]
        assert saved_auth_id is not None

        # 验证产物包含截图、Trace 与下载文件，且脱敏日志不含明文密码
        arts = client.get(f"/api/v1/projects/{pid}/artifacts", headers=h, params={"run_id": run1_data["id"]}).json()
        kinds = {a["kind"] for a in arts}
        assert {"screenshot", "trace", "attachment"}.issubset(kinds)
        results = client.get(f"/api/v1/projects/{pid}/runs/{run1_data['id']}/results", headers=h).json()
        assert "Sup3rSecret!" not in json.dumps(results, ensure_ascii=False)

        # 验证认证配置列表不回显明文 storage_state
        profiles = client.get(f"/api/v1/projects/{pid}/web-auth-profiles", headers=h).json()
        assert len(profiles) == 1
        assert "encrypted_storage_state" not in profiles[0]
        assert "cookies=1" in profiles[0]["masked_summary"]

        # 4. 独立新上下文复用已保存认证状态，直接访问 /ui/dashboard 成功
        run2 = client.post(
            f"/api/v1/projects/{pid}/web-testing/execute",
            headers=h,
            json={
                "name": "认证态复用验证",
                "start_url": f"{base_url}/ui/dashboard",
                "auth_profile_id": saved_auth_id,
                "steps": [
                    {"action": "assert_text", "selector": "testid=welcome", "expected": "认证态复用成功"},
                ],
            },
        )
        assert run2.status_code == 200
        assert wait_web_run(client, h, pid, run2.json()["id"])["status"] == "passed"

        # 5. 断言失败场景：验证自动采集失败截图与 Trace 且资源回收
        run_fail = client.post(
            f"/api/v1/projects/{pid}/web-testing/execute",
            headers=h,
            json={
                "name": "断言失败证据采集",
                "start_url": f"{base_url}/ui/login",
                "steps": [
                    {"action": "assert_text", "selector": "testid=page-heading", "expected": "绝对不存在的标题文本"},
                ],
            },
        )
        assert run_fail.status_code == 200
        fail_data = wait_web_run(client, h, pid, run_fail.json()["id"])
        assert fail_data["status"] == "failed"
        assert fail_data["summary_json"]["resources_reclaimed"] is True
        fail_arts = client.get(f"/api/v1/projects/{pid}/artifacts", headers=h, params={"run_id": fail_data["id"]}).json()
        fail_names = {a["name"] for a in fail_arts}
        assert "failure_screenshot.png" in fail_names
        assert "playwright_trace.zip" in fail_names

        # 6. 未授权目标拦截（403）
        unauth = client.post(
            f"/api/v1/projects/{pid}/web-testing/execute",
            headers=h,
            json={"name": "未授权目标", "start_url": "http://127.0.0.1:19999/", "steps": []},
        )
        assert unauth.status_code == 403

        # 7. 真实任务取消与资源回收（异步提交立刻返回 run_id，后台 Worker 运行中被取消）
        r_cancel_submit = client.post(
            f"/api/v1/projects/{pid}/web-testing/execute",
            headers=h,
            json={
                "name": "可取消慢任务",
                "start_url": f"{base_url}/ui/slow",
                "steps": [{"action": "wait", "value": 1500} for _ in range(6)],
            },
        )
        assert r_cancel_submit.status_code == 200
        slow_run_id = r_cancel_submit.json()["id"]
        active_id: int | None = None
        for _ in range(50):
            ids = list_active_run_ids()
            if slow_run_id in ids:
                active_id = slow_run_id
                break
            time.sleep(0.1)
        assert active_id is not None
        cancel_resp = client.post(f"/api/v1/projects/{pid}/web-testing/runs/{active_id}/cancel", headers=h)
        assert cancel_resp.status_code == 200 and cancel_resp.json()["cancel_signalled"] is True
        cancelled_run = wait_web_run(client, h, pid, slow_run_id)
        assert cancelled_run["status"] == "cancelled"
        assert cancelled_run["summary_json"]["resources_reclaimed"] is True

        # 8. Agent 受控页面探索生成草稿 -> 未审核拒绝执行 -> 人工审核通过 -> 正式执行通过
        draft = client.post(
            f"/api/v1/projects/{pid}/web-testing/explore-draft",
            headers=h,
            json={
                "target_url": f"{base_url}/ui/login",
                "draft_title": "探索生成登录页草稿",
                "page_object_name": "ExploredLoginPage",
            },
        )
        assert draft.status_code == 201, draft.text
        draft_data = draft.json()
        assert draft_data["review_status"] == "draft"
        assert len(draft_data["discovered_elements"]) >= 3
        assert draft_data["screenshot_artifact_id"] is not None

        # 未经人工审核直接按正式用例执行 -> 403
        blocked_exec = client.post(
            f"/api/v1/projects/{pid}/web-testing/execute",
            headers=h,
            json={"case_id": draft_data["case_id"]},
        )
        assert blocked_exec.status_code == 403

        # 人工审核通过后正式执行
        approved = client.post(
            f"/api/v1/projects/{pid}/web-testing/drafts/{draft_data['case_id']}/review",
            headers=h,
            json={"decision": "approved", "note": "定位器清晰稳定，同意发布"},
        )
        assert approved.status_code == 200 and approved.json()["review_status"] == "approved"

        exec_approved = client.post(
            f"/api/v1/projects/{pid}/web-testing/execute",
            headers=h,
            json={
                "case_id": draft_data["case_id"],
                "test_data": {"username_input_2": "qa_bob", "password": "Pwd123456!"},
            },
        )
        assert exec_approved.status_code == 200, exec_approved.text
        approved_run = wait_web_run(client, h, pid, exec_approved.json()["id"])
        assert approved_run["status"] == "passed", approved_run
    finally:
        srv.shutdown()
