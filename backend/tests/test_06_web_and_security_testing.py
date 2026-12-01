"""Web UI 自动化与业务安全测试重构端到端真实验收测试。

使用本地可控 HTTP Web 应用靶场、本地受控安全靶场及真实 Playwright Chromium 浏览器运行，
严禁使用伪造截图、固定扫描结果或空实现。
"""
from __future__ import annotations

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from app.modules.web_testing.browser_runtime import list_active_run_ids


class _ControlledAppHandler(BaseHTTPRequestHandler):
    """本地可控 Web 应用 + 安全靶场 + 模拟本地 ZAP API 端点。"""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send(self, code: int, body: bytes | str, content_type: str = "text/html; charset=utf-8", extra_headers: dict[str, str] | None = None) -> None:
        raw = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Server", "DemoTarget/2.4.1")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        # ── Web UI 靶场页面 ──
        if path == "/ui/login":
            html = """<!doctype html>
<html><head><title>受控业务登录页</title></head>
<body>
  <h1 data-testid="page-heading">业务控制台登录</h1>
  <label for="u_in">用户名</label>
  <input id="u_in" name="username" data-testid="username-input" placeholder="请输入用户名" />
  <label for="p_in">密码</label>
  <input id="p_in" type="password" name="password" data-testid="password-input" />
  <select data-testid="role-select"><option value="qa">测试工程师</option><option value="dev">研发工程师</option></select>
  <input type="checkbox" data-testid="remember-box" />
  <input type="file" data-testid="file-upload" />
  <button data-testid="login-btn" onclick="doLogin()">立即登录</button>
  <a data-testid="download-link" href="/ui/report.txt" download="ui_report.txt">下载报告</a>
  <a data-testid="popup-link" href="/ui/popup" target="_blank">打开子窗口</a>
  <div id="status" data-testid="login-status"></div>
  <script>
    function doLogin() {
      const u = document.getElementById('u_in').value;
      document.cookie = 'session_user=' + encodeURIComponent(u) + '; path=/';
      window.localStorage.setItem('auth_token', 'local-token-' + u);
      setTimeout(() => {
        document.getElementById('status').innerText = '登录成功:' + u;
      }, 150);
    }
  </script>
</body></html>"""
            self._send(200, html)
            return

        if path == "/ui/dashboard":
            cookie = self.headers.get("Cookie", "")
            if "session_user=" in cookie:
                self._send(200, "<html><head><title>已认证仪表盘</title></head><body><div data-testid='welcome'>欢迎回来，认证态复用成功</div></body></html>")
            else:
                self._send(200, "<html><head><title>未登录</title></head><body><div data-testid='welcome'>请先登录</div></body></html>")
            return

        if path == "/ui/popup":
            self._send(200, "<html><head><title>弹出详情页</title></head><body><div data-testid='popup-text'>新标签页切换成功</div></body></html>")
            return

        if path == "/ui/report.txt":
            self._send(
                200,
                "web-ui-downloaded-report-content",
                content_type="text/plain; charset=utf-8",
                extra_headers={"Content-Disposition": "attachment; filename=ui_report.txt"},
            )
            return

        if path == "/ui/slow":
            time.sleep(0.2)
            self._send(200, "<html><head><title>慢页面</title></head><body><div data-testid='slow-flag'>READY</div></body></html>")
            return

        # ── 安全测试靶场端点 ──
        if path == "/":
            q = (qs.get("q") or [""])[0]
            if "'" in q:
                self._send(500, "Traceback (most recent call last):\n  File 'app.py', line 42\nsqlalchemy.exc.ProgrammingError: SQL syntax error near ''")
                return
            self._send(
                200,
                "<html><body>Target Home AKIA1234567890ABCDEF Bearer secret_token_value_12345</body></html>",
                extra_headers={"Set-Cookie": "sid=demo_session_123; Path=/"},
            )
            return

        if path == "/api/private-orders":
            # 故意允许未认证访问，测试 CWE-306 检出
            self._send(200, json.dumps({"orders": [{"id": 101}]}), content_type="application/json")
            return

        if path == "/api/projects/999/secrets":
            # 故意允许携带当前项目凭据访问跨项目资源，测试 CWE-639 检出
            if self.headers.get("Authorization"):
                self._send(200, json.dumps({"other_project": 999, "data": "leaked"}), content_type="application/json")
            else:
                self._send(401, json.dumps({"detail": "unauthorized"}), content_type="application/json")
            return

        # ── 本地模拟 OWASP ZAP REST JSON API 协议端点 ──
        if path == "/zap/JSON/core/view/version/":
            self._send(200, json.dumps({"version": "2.15.0"}), content_type="application/json")
            return
        if path == "/zap/JSON/spider/action/scan/":
            self._send(200, json.dumps({"scan": "1"}), content_type="application/json")
            return
        if path == "/zap/JSON/spider/view/status/":
            self._send(200, json.dumps({"status": "100"}), content_type="application/json")
            return
        if path == "/zap/JSON/pscan/view/recordsToScan/":
            self._send(200, json.dumps({"recordsToScan": "0"}), content_type="application/json")
            return
        if path == "/zap/JSON/ascan/action/scan/":
            self._send(200, json.dumps({"scan": "2"}), content_type="application/json")
            return
        if path == "/zap/JSON/ascan/view/status/":
            self._send(200, json.dumps({"status": "100"}), content_type="application/json")
            return
        if path == "/zap/JSON/core/view/alerts/":
            self._send(
                200,
                json.dumps(
                    {
                        "alerts": [
                            {
                                "pluginId": "10021",
                                "alert": "X-Content-Type-Options Header Missing (ZAP)",
                                "riskcode": "1",
                                "cweid": "693",
                                "url": "http://127.0.0.1/",
                                "evidence": "Bearer zap_leaked_token_99999",
                                "solution": "Ensure X-Content-Type-Options: nosniff is set.",
                            }
                        ]
                    }
                ),
                content_type="application/json",
            )
            return

        self._send(404, "not found")


def _start_target_server() -> tuple[ThreadingHTTPServer, str, int]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _ControlledAppHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{port}", port


def _setup_project(client: TestClient, admin_token: str, port: int) -> tuple[dict[str, str], int, int, int, int, int]:
    h = {"Authorization": f"Bearer {admin_token}"}
    org_id = client.post("/api/v1/organizations", headers=h, json={"name": "安全与UI验收组织", "slug": "websec-org"}).json()["id"]
    pid = client.post(
        "/api/v1/projects",
        headers=h,
        json={"organization_id": org_id, "name": "Web与安全验收项目", "key": "WEBSEC"},
    ).json()["id"]
    staging_env_id = client.post(
        f"/api/v1/projects/{pid}/environments",
        headers=h,
        json={
            "name": "staging",
            "base_url": f"http://127.0.0.1:{port}",
            "variables": {"login_user": "qa_alice", "login_pwd": "Sup3rSecret!"},
            "is_default": True,
            "is_production": False,
        },
    ).json()["id"]
    prod_env_id = client.post(
        f"/api/v1/projects/{pid}/environments",
        headers=h,
        json={"name": "production", "base_url": f"http://127.0.0.1:{port}", "is_production": True},
    ).json()["id"]
    passive_target_id = client.post(
        f"/api/v1/projects/{pid}/targets",
        headers=h,
        json={"scheme": "http", "host": "127.0.0.1", "port": port, "allow_active_scan": False, "note": "本地可控靶场"},
    ).json()["id"]
    return h, pid, staging_env_id, prod_env_id, passive_target_id, org_id


def test_web_ui_playwright_full_lifecycle(client: TestClient, admin_token: str) -> None:
    """验收：浏览器安装检测、语义定位、上传下载、页面切换、认证态捕获与复用、断言失败证据、任务取消与探索草稿审核。"""
    srv, base_url, port = _start_target_server()
    try:
        h, pid, env_id, _, _, _ = _setup_project(client, admin_token, port)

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
        run1_data = run1.json()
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
        assert run2.status_code == 200 and run2.json()["status"] == "passed"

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
        fail_data = run_fail.json()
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

        # 7. 真实任务取消与资源回收
        cancel_result_holder: dict[str, Any] = {}

        def _run_cancellable() -> None:
            r = client.post(
                f"/api/v1/projects/{pid}/web-testing/execute",
                headers=h,
                json={
                    "name": "可取消慢任务",
                    "start_url": f"{base_url}/ui/slow",
                    "steps": [{"action": "wait", "value": 1500} for _ in range(6)],
                },
            )
            cancel_result_holder["resp"] = r

        worker = threading.Thread(target=_run_cancellable)
        worker.start()
        active_id: int | None = None
        for _ in range(50):
            ids = list_active_run_ids()
            if ids:
                active_id = ids[-1]
                break
            time.sleep(0.1)
        assert active_id is not None
        cancel_resp = client.post(f"/api/v1/projects/{pid}/web-testing/runs/{active_id}/cancel", headers=h)
        assert cancel_resp.status_code == 200 and cancel_resp.json()["cancel_signalled"] is True
        worker.join(timeout=15)
        assert cancel_result_holder["resp"].status_code == 200
        assert cancel_result_holder["resp"].json()["status"] == "cancelled"
        assert cancel_result_holder["resp"].json()["summary_json"]["resources_reclaimed"] is True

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
        assert exec_approved.status_code == 200 and exec_approved.json()["status"] == "passed", exec_approved.text
    finally:
        srv.shutdown()


def test_security_testing_full_checks_boundaries_and_defect_workflow(
    client: TestClient, admin_token: str, tmp_path: Path
) -> None:
    """验收：全类安全检查、主动测试审批与生产保护、源码/依赖扫描、本地 ZAP 集成、去重脱敏与缺陷草稿联动。"""
    srv, base_url, port = _start_target_server()
    old_root = os.environ.get("SECURITY_CODE_SCAN_ROOT")
    os.environ["SECURITY_CODE_SCAN_ROOT"] = str(tmp_path)
    try:
        h, pid, staging_env_id, prod_env_id, passive_target_id, _ = _setup_project(client, admin_token, port)

        # 准备受控源码与依赖扫描样本文件
        sample_py = tmp_path / "insecure_sample.py"
        sample_py.write_text(
            "import subprocess\n"
            "API_KEY = 'super_hardcoded_secret_987654'\n"
            "def run(x):\n"
            "    eval(x)\n"
            "    subprocess.run(x, shell=True)\n",
            encoding="utf-8",
        )
        sample_req = tmp_path / "requirements_sample.txt"
        sample_req.write_text("--extra-index-url http://insecure.local/simple\nrequests\n", encoding="utf-8")

        # 创建项目加密凭据用于越权探测
        cred_resp = client.post(
            f"/api/v1/projects/{pid}/credentials",
            headers=h,
            json={"name": "project-a-token", "kind": "bearer_token", "secret_value": "proj_a_secret_token_xyz"},
        )
        assert cred_resp.status_code == 201, cred_resp.text
        cred_id = cred_resp.json()["id"]

        # 1. 安全边界：未开启 allow_active_scan 禁止主动扫描（403）
        assert (
            client.post(
                f"/api/v1/projects/{pid}/security-scans",
                headers=h,
                json={"target_id": passive_target_id, "environment_id": staging_env_id, "name": "未授权主动", "scan_mode": "active"},
            ).status_code
            == 403
        )

        # 2. 创建允许主动扫描的同源目标（使用 localhost 区分唯一约束）
        active_target_id = client.post(
            f"/api/v1/projects/{pid}/targets",
            headers=h,
            json={"scheme": "http", "host": "localhost", "port": port, "allow_active_scan": True, "note": "非生产主动靶场"},
        ).json()["id"]

        # 生产环境即使目标 allow_active_scan=True 也禁止配置主动扫描（403）
        assert (
            client.post(
                f"/api/v1/projects/{pid}/security-scans",
                headers=h,
                json={"target_id": active_target_id, "environment_id": prod_env_id, "name": "生产主动", "scan_mode": "active"},
            ).status_code
            == 403
        )

        # 公网 ZAP 地址禁止配置（403）
        assert (
            client.post(
                f"/api/v1/projects/{pid}/security-scans",
                headers=h,
                json={
                    "target_id": passive_target_id,
                    "environment_id": staging_env_id,
                    "name": "公网ZAP",
                    "scan_mode": "passive",
                    "zap_api_url": "http://8.8.8.8:8080",
                },
            ).status_code
            == 403
        )

        # 3. 完整被动 + 权限/越权 + 源码/依赖/密钥 + 本地 ZAP 适配器扫描
        cfg = client.post(
            f"/api/v1/projects/{pid}/security-scans",
            headers=h,
            json={
                "target_id": passive_target_id,
                "environment_id": staging_env_id,
                "name": "全维业务安全基线",
                "scan_mode": "passive",
                "auth_credential_id": cred_id,
                "zap_api_url": f"{base_url}/zap",
                "options": {
                    "check_types": [
                        "headers",
                        "tls",
                        "auth_session",
                        "access_control",
                        "isolation",
                        "input_validation",
                        "sensitive_leak",
                        "dependency_audit",
                        "source_code_audit",
                        "secret_scan",
                        "zap",
                    ],
                    "rate_limit_rps": 20.0,
                    "protected_endpoints": [{"method": "GET", "path": "/api/private-orders"}],
                    "cross_project_endpoints": [{"method": "GET", "path": "/api/projects/999/secrets"}],
                    "source_path": str(sample_py),
                    "requirements_path": str(sample_req),
                },
            },
        )
        assert cfg.status_code == 201, cfg.text
        cfg_id = cfg.json()["id"]

        run_sec = client.post(f"/api/v1/projects/{pid}/security-scans/{cfg_id}/execute", headers=h)
        assert run_sec.status_code == 200, run_sec.text
        sec_data = run_sec.json()
        assert sec_data["summary_json"]["findings_count"] >= 8
        assert "owasp-zap" in sec_data["summary_json"]["engines_used"].values()

        findings = client.get(f"/api/v1/projects/{pid}/security-findings", headers=h).json()
        cwes = {f["cwe_id"] for f in findings}
        # 校验关键安全类别均真实检出：响应头/TLS/Cookie/未认证(306)/越权(639)/输入异常(209)/泄露(200)/源码(95,78)/密钥(798)
        assert {"CWE-693", "CWE-319", "CWE-1004", "CWE-306", "CWE-639", "CWE-209", "CWE-200", "CWE-798"}.issubset(cwes)

        # 校验所有落库证据已脱敏，不含明文 AWS Key / Bearer Token / 硬编码密码
        dumped_findings = json.dumps(findings, ensure_ascii=False)
        assert "AKIA1234567890ABCDEF" not in dumped_findings
        assert "secret_token_value_12345" not in dumped_findings
        assert "zap_leaked_token_99999" not in dumped_findings
        assert "proj_a_secret_token_xyz" not in dumped_findings

        # 校验脱敏请求响应摘要与证据包已作为 Artifact 归档
        arts = client.get(f"/api/v1/projects/{pid}/artifacts", headers=h, params={"run_id": sec_data["id"]}).json()
        art_names = {a["name"] for a in arts}
        assert "security_http_transcripts.json" in art_names
        assert "security_findings_evidence.json" in art_names

        # 4. 去重验证：再次执行同配置，新增发现应为 0 且 deduplicated_count > 0
        run_sec_2 = client.post(f"/api/v1/projects/{pid}/security-scans/{cfg_id}/execute", headers=h)
        assert run_sec_2.status_code == 200
        assert run_sec_2.json()["summary_json"]["findings_count"] == 0
        assert run_sec_2.json()["summary_json"]["deduplicated_count"] >= 8

        # 5. 主动扫描审批门禁：未审批禁止执行（403）-> 人工审批 -> 执行成功
        active_cfg = client.post(
            f"/api/v1/projects/{pid}/security-scans",
            headers=h,
            json={
                "target_id": active_target_id,
                "environment_id": staging_env_id,
                "name": "受控非生产主动扫描",
                "scan_mode": "active",
                "options": {"check_types": ["headers", "input_validation"], "rate_limit_rps": 20.0},
            },
        )
        assert active_cfg.status_code == 201
        active_cfg_id = active_cfg.json()["id"]
        assert client.post(f"/api/v1/projects/{pid}/security-scans/{active_cfg_id}/execute", headers=h).status_code == 403

        approved = client.post(
            f"/api/v1/projects/{pid}/security-scans/{active_cfg_id}/approve-active",
            headers=h,
            json={"approved": True, "approval_note": "已确认非生产测试环境窗口，同意主动探测"},
        )
        assert approved.status_code == 200
        active_run = client.post(f"/api/v1/projects/{pid}/security-scans/{active_cfg_id}/execute", headers=h)
        assert active_run.status_code == 200

        # 6. 缺陷草稿与人工确认转正式缺陷闭环
        target_finding_id = findings[0]["id"]
        draft = client.get(f"/api/v1/projects/{pid}/security-findings/{target_finding_id}/defect-draft", headers=h)
        assert draft.status_code == 200
        assert draft.json()["requires_human_confirmation"] is True
        assert draft.json()["category"] == "security"

        # 误报状态下禁止转缺陷（400）
        bad_conv = client.post(
            f"/api/v1/projects/{pid}/security-findings/{target_finding_id}/review",
            headers=h,
            json={"review_status": "false_positive", "convert_to_defect": True},
        )
        assert bad_conv.status_code == 400

        # 人工确认并转正式缺陷
        good_conv = client.post(
            f"/api/v1/projects/{pid}/security-findings/{target_finding_id}/review",
            headers=h,
            json={"review_status": "confirmed", "convert_to_defect": True},
        )
        assert good_conv.status_code == 200
        assert good_conv.json()["review_status"] == "converted"
        assert good_conv.json()["defect_id"] is not None

        # 禁止重复转缺陷（409）
        dup_conv = client.post(
            f"/api/v1/projects/{pid}/security-findings/{target_finding_id}/review",
            headers=h,
            json={"review_status": "confirmed", "convert_to_defect": True},
        )
        assert dup_conv.status_code == 409

        # 7. 引擎探测接口可用
        eng_resp = client.get(f"/api/v1/projects/{pid}/security-testing/engines", headers=h)
        assert eng_resp.status_code == 200
        assert eng_resp.json()["engines"]["builtin_web_checks"]["installed"] is True
    finally:
        if old_root is None:
            os.environ.pop("SECURITY_CODE_SCAN_ROOT", None)
        else:
            os.environ["SECURITY_CODE_SCAN_ROOT"] = old_root
        srv.shutdown()
