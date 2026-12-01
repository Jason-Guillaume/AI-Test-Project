"""Web UI 自动化与安全扫描测试公共受控靶场与项目初始化夹具。"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient


class ControlledAppHandler(BaseHTTPRequestHandler):
    """本地可控 Web 应用 + 安全靶场 + 模拟本地 ZAP API 端点。"""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send(
        self,
        code: int,
        body: bytes | str,
        content_type: str = "text/html; charset=utf-8",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        raw = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Server", "DemoTarget/2.4.1")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _handle_ui_routes(self, path: str) -> bool:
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
            return True

        if path == "/ui/dashboard":
            cookie = self.headers.get("Cookie", "")
            if "session_user=" in cookie:
                self._send(
                    200,
                    "<html><head><title>已认证仪表盘</title></head><body><div data-testid='welcome'>欢迎回来，认证态复用成功</div></body></html>",
                )
            else:
                self._send(
                    200,
                    "<html><head><title>未登录</title></head><body><div data-testid='welcome'>请先登录</div></body></html>",
                )
            return True

        if path == "/ui/popup":
            self._send(
                200,
                "<html><head><title>弹出详情页</title></head><body><div data-testid='popup-text'>新标签页切换成功</div></body></html>",
            )
            return True

        if path == "/ui/report.txt":
            self._send(
                200,
                "web-ui-downloaded-report-content",
                content_type="text/plain; charset=utf-8",
                extra_headers={"Content-Disposition": "attachment; filename=ui_report.txt"},
            )
            return True

        if path == "/ui/slow":
            time.sleep(0.2)
            self._send(200, "<html><head><title>慢页面</title></head><body><div data-testid='slow-flag'>READY</div></body></html>")
            return True

        return False

    def _handle_security_routes(self, path: str, qs: dict[str, list[str]]) -> bool:
        if path == "/":
            q = (qs.get("q") or [""])[0]
            if "'" in q:
                self._send(
                    500,
                    "Traceback (most recent call last):\n  File 'app.py', line 42\nsqlalchemy.exc.ProgrammingError: SQL syntax error near ''",
                )
                return True
            self._send(
                200,
                "<html><body>Target Home AKIA1234567890ABCDEF Bearer secret_token_value_12345</body></html>",
                extra_headers={"Set-Cookie": "sid=demo_session_123; Path=/"},
            )
            return True

        if path == "/api/private-orders":
            # 故意允许未认证访问，测试 CWE-306 检出
            self._send(200, json.dumps({"orders": [{"id": 101}]}), content_type="application/json")
            return True

        if path == "/api/projects/999/secrets":
            # 故意允许携带当前项目凭据访问跨项目资源，测试 CWE-639 检出
            if self.headers.get("Authorization"):
                self._send(200, json.dumps({"other_project": 999, "data": "leaked"}), content_type="application/json")
            else:
                self._send(401, json.dumps({"detail": "unauthorized"}), content_type="application/json")
            return True

        return False

    def _handle_zap_routes(self, path: str) -> bool:
        zap_responses: dict[str, dict[str, Any]] = {
            "/zap/JSON/core/view/version/": {"version": "2.15.0"},
            "/zap/JSON/spider/action/scan/": {"scan": "1"},
            "/zap/JSON/spider/view/status/": {"status": "100"},
            "/zap/JSON/pscan/view/recordsToScan/": {"recordsToScan": "0"},
            "/zap/JSON/ascan/action/scan/": {"scan": "2"},
            "/zap/JSON/ascan/view/status/": {"status": "100"},
            "/zap/JSON/core/view/alerts/": {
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
            },
        }
        if path in zap_responses:
            self._send(200, json.dumps(zap_responses[path]), content_type="application/json")
            return True
        return False

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        if self._handle_ui_routes(path):
            return
        if self._handle_security_routes(path, qs):
            return
        if self._handle_zap_routes(path):
            return
        self._send(404, "not found")


def start_target_server() -> tuple[ThreadingHTTPServer, str, int]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ControlledAppHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{port}", port


def setup_web_security_project(
    client: TestClient, admin_token: str, port: int
) -> tuple[dict[str, str], int, int, int, int, int]:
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
