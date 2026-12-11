"""P2-P3 全量 9 项核心业务闭环自动化验收测试（真实 PostgreSQL + 受控本地测试靶机 + Playwright）。"""
from __future__ import annotations

import http.server
import json
import threading

from fastapi.testclient import TestClient

from app.modules.automation.service import parse_git_smart_http_refs
from tests.conftest import create_admin_and_login
from tests.helpers.execution_helpers import wait_case_run


class _ControlledTargetHandler(http.server.BaseHTTPRequestHandler):
    """受控本地 HTTP 靶机：模拟被测 API、登录令牌签发、HTML 页面与 Git Smart HTTP 响应。"""

    def do_GET(self) -> None:
        if self.path == "/api/items":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"items": [{"id": 101, "name": "order-a"}], "count": 1}).encode())
        elif self.path.startswith("/api/profile"):
            auth = self.headers.get("Authorization", "")
            code = 200 if auth == "Bearer tok_v2_999" else 401
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"user": "qa_bot", "authorized": code == 200}).encode())
        elif self.path == "/ui-target":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                b"<html><body><h1 id='title'>V2 Playwright Target</h1>"
                b"<input id='kw' /><button id='go' onclick=\"document.getElementById('out').innerText='OK:' + document.getElementById('kw').value\">Run</button>"
                b"<div id='out'></div></body></html>"
            )
        elif self.path.startswith("/repo.git/info/refs"):
            self.send_response(200)
            self.send_header("Content-Type", "application/x-git-upload-pack-advertisement")
            self.end_headers()
            self.wfile.write(
                b"001e# service=git-upload-pack\n0000"
                b"003f1111111111111111111111111111111111111111 refs/heads/main\n"
                b"00432222222222222222222222222222222222222222 refs/heads/rebuild/v2\n0000"
            )
        else:
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"ok")

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            self.rfile.read(length)
        if self.path == "/api/login":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"token": "tok_v2_999", "role": "tester"}).encode())
        elif self.path == "/jenkins-mcp":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'event: message\ndata: [{"text": "{\\"buildNumber\\": 42, \\"status\\": \\"QUEUED\\"}"}]\n\n')
        else:
            self.send_response(200)
            self.end_headers()

    def log_message(self, *args) -> None:
        pass


def _start_target_server() -> tuple[http.server.HTTPServer, int]:
    srv = http.server.HTTPServer(("127.0.0.1", 0), _ControlledTargetHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, port


def test_all_9_p2_p3_business_workflows(client: TestClient) -> None:
    """一次性验证 P2-P3 全部 9 项业务闭环与安全红线。"""
    srv, port = _start_target_server()
    base_url = f"http://127.0.0.1:{port}"
    try:
        _, tok = create_admin_and_login(client, "p2owner", "p2owner@example.com")
        h = {"Authorization": f"Bearer {tok}"}

        # 准备组织、项目、测试环境、生产环境与授权目标
        org_id = client.post("/api/v1/organizations", headers=h, json={"name": "测试研发组", "slug": "qa-v2"}).json()["id"]
        pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "全链路测试平台", "key": "QA"}).json()["id"]
        env_id = client.post(
            f"/api/v1/projects/{pid}/environments",
            headers=h,
            json={"name": "staging", "base_url": base_url, "is_default": True, "is_production": False},
        ).json()["id"]
        prod_env_id = client.post(
            f"/api/v1/projects/{pid}/environments",
            headers=h,
            json={"name": "production", "base_url": base_url, "is_default": False, "is_production": True},
        ).json()["id"]
        target_id = client.post(
            f"/api/v1/projects/{pid}/targets",
            headers=h,
            json={"scheme": "http", "host": "127.0.0.1", "port": port, "allow_active_scan": False, "note": "本地受控靶机"},
        ).json()["id"]

        # ── 闭环 1：项目 -> OpenAPI/curl 导入与差异识别 -> 接口调试 ─────────────
        openapi_yaml = """
openapi: 3.0.3
info: {title: Demo, version: "1.0"}
paths:
  /api/items:
    get: {summary: 查询订单列表}
  /api/login:
    post: {summary: 模拟登录}
  /api/profile:
    get: {summary: 获取用户信息}
"""
        imp = client.post(f"/api/v1/projects/{pid}/apis/import", headers=h, json={"source_type": "openapi", "content": openapi_yaml})
        assert imp.status_code == 200
        assert imp.json()["created"] == 3

        apis = client.get(f"/api/v1/projects/{pid}/apis", headers=h).json()["items"]
        api_by_path = {a["path"]: a for a in apis}
        items_api_id = api_by_path["/api/items"]["id"]
        login_api_id = api_by_path["/api/login"]["id"]
        profile_api_id = api_by_path["/api/profile"]["id"]

        # 为 profile 接口配置 Bearer 模板头并导出 curl
        assert client.patch(
            f"/api/v1/projects/{pid}/apis/{profile_api_id}",
            headers=h,
            json={"headers": {"Authorization": "Bearer {{auth_token}}"}},
        ).status_code == 200
        curl_out = client.get(f"/api/v1/projects/{pid}/apis/{items_api_id}/export-curl?base_url={base_url}", headers=h)
        assert curl_out.status_code == 200 and "/api/items" in curl_out.json()["curl"]

        # 在线调试
        dbg = client.post(f"/api/v1/projects/{pid}/apis/{items_api_id}/debug", headers=h, json={"environment_id": env_id})
        assert dbg.status_code == 200
        assert dbg.json()["response_status"] == 200
        assert dbg.json()["response_json"]["count"] == 1

        # ── 闭环 2：接口 -> 测试用例 -> 套件 -> 计划 -> 自动执行 -> 报告 ────────
        suite_id = client.post(f"/api/v1/projects/{pid}/test-suites", headers=h, json={"name": "核心冒烟套件"}).json()["id"]
        case_ok = client.post(
            f"/api/v1/projects/{pid}/test-cases",
            headers=h,
            json={
                "suite_id": suite_id,
                "api_definition_id": items_api_id,
                "title": "校验订单列表返回 200 且 count=1",
                "case_type": "api",
                "priority": "P0",
                "assertions": [
                    {"type": "status_code", "expected": 200},
                    {"type": "jsonpath", "target": "$.count", "expected": 1},
                ],
            },
        ).json()["id"]
        # 评审 + Excel 导出验证
        assert client.post(f"/api/v1/projects/{pid}/test-cases/{case_ok}/review", headers=h, json={"review_status": "approved"}).status_code == 200
        xls = client.get(f"/api/v1/projects/{pid}/test-cases/export-excel", headers=h)
        assert xls.status_code == 200 and len(xls.content) > 100

        prev = client.post(
            f"/api/v1/projects/{pid}/case-runs/preview",
            headers=h,
            json={"case_ids": [case_ok], "environment_id": env_id},
        ).json()
        started = client.post(
            f"/api/v1/projects/{pid}/case-runs",
            headers=h,
            json={"case_ids": [case_ok], "environment_id": env_id, "name": "V2 发布回归", "preview_digest": prev["preview_digest"]},
        )
        assert started.status_code == 201, started.text
        run_plan = wait_case_run(client, h, pid, started.json()["id"])
        assert run_plan["passed_count"] == 1 and run_plan["failed_count"] == 0
        # 验证自动生成报告与公开报告只读访问
        reports = client.get(f"/api/v1/projects/{pid}/reports", headers=h).json()["items"]
        assert len(reports) >= 1
        pub_share = client.post(f"/api/v1/projects/{pid}/reports/{reports[0]['id']}/share", headers=h, json={"expires_hours": 24}).json()
        pub_view = client.get(f"/api/v1/public/reports/{pub_share['share_token']}")
        assert pub_view.status_code == 200 and pub_view.json()["results"][0]["status"] == "passed"

        # ── 闭环 3：业务场景 -> 变量提取 -> 多步骤串联执行 -> 断言 ──────────────
        sc_id = client.post(
            f"/api/v1/projects/{pid}/scenarios",
            headers=h,
            json={
                "name": "登录后查询用户信息",
                "steps": [
                    {
                        "name": "步骤1：登录提取 token",
                        "type": "api",
                        "api_definition_id": login_api_id,
                        "is_idempotent": False,
                        "extract": [{"name": "auth_token", "jsonpath": "$.token"}],
                        "assertions": [{"type": "status_code", "expected": 200}],
                    },
                    {
                        "name": "步骤2：携带 token 查 profile",
                        "type": "api",
                        "api_definition_id": profile_api_id,
                        "assertions": [
                            {"type": "status_code", "expected": 200},
                            {"type": "jsonpath", "target": "$.authorized", "expected": True},
                        ],
                    },
                ],
            },
        ).json()["id"]
        sc_run = client.post(f"/api/v1/projects/{pid}/scenarios/{sc_id}/execute", headers=h, json={"environment_id": env_id})
        assert sc_run.status_code == 200
        assert sc_run.json()["status"] == "passed"

        # ── 闭环 4：Web UI Playwright 真实执行 -> 截图与 Trace 产物落盘 ─────────
        web_run = client.post(
            f"/api/v1/projects/{pid}/web-testing/execute",
            headers=h,
            json={
                "name": "受控本地页表单交互验证",
                "start_url": f"{base_url}/ui-target",
                "steps": [
                    {"action": "assert_text", "selector": "#title", "value": "V2 Playwright Target"},
                    {"action": "fill", "selector": "#kw", "value": "hello-v2"},
                    {"action": "click", "selector": "#go"},
                    {"action": "assert_text", "selector": "#out", "value": "OK:hello-v2"},
                ],
            },
        )
        assert web_run.status_code == 200
        from tests.helpers.execution_helpers import wait_web_run

        web_run_final = wait_web_run(client, h, pid, web_run.json()["id"])
        assert web_run_final["status"] == "passed", web_run_final
        arts = client.get(f"/api/v1/projects/{pid}/artifacts?run_id={web_run.json()['id']}", headers=h).json()
        kinds = {a["kind"] for a in arts}
        assert "screenshot" in kinds and "trace" in kinds
        # 验证产物受控下载
        dl = client.get(f"/api/v1/projects/{pid}/artifacts/{arts[0]['id']}/download", headers=h)
        assert dl.status_code == 200 and len(dl.content) > 0

        # ── 闭环 5：执行失败 -> 创建缺陷 -> 飞书受控分享 -> 外部提交 -> 审核回写 ─
        bug = client.post(
            f"/api/v1/projects/{pid}/defects",
            headers=h,
            json={"title": "支付回调偶发 500", "severity": "high", "priority": "P1", "linked_run_id": run_plan["id"]},
        ).json()
        share_batch = client.post(
            f"/api/v1/projects/{pid}/defect-shares",
            headers=h,
            json={"title": "本周高优缺陷排查", "defect_ids": [bug["id"]], "expires_hours": 48, "require_review_before_writeback": True},
        ).json()
        stoken = share_batch["share_token"]
        # 匿名访问仅返授权字段
        pub_bugs = client.get(f"/api/v1/public/defect-shares/{stoken}")
        assert pub_bugs.status_code == 200
        share_item_id = pub_bugs.json()["items"][0]["share_item_id"]
        # 开发匿名提交修复提案（待审，不直接篡改正式状态）
        fb = client.post(
            f"/api/v1/public/defect-shares/{stoken}/defects/{bug['id']}/feedback",
            json={"proposed_status": "已修复", "fix_note": "已修复空指针并补单测", "operator_name": "dev_zhang"},
        )
        assert fb.status_code == 200 and fb.json()["writeback_status"] == "pending_review"
        # 测试审核通过 -> 正式回写状态为“已修复”
        reviewed = client.post(
            f"/api/v1/projects/{pid}/defect-share-items/{share_item_id}/review",
            headers=h,
            json={"approve": True},
        )
        assert reviewed.status_code == 200 and reviewed.json()["status"] == "已修复"
        # 撤销分享链接后匿名访问立即 404
        assert client.post(f"/api/v1/projects/{pid}/defect-shares/{share_batch['id']}/revoke", headers=h).status_code == 204
        assert client.get(f"/api/v1/public/defect-shares/{stoken}").status_code == 404

        # ── 闭环 6：可选远端 Git HTTP 分支查询 + 外部 CI 下线验证 + 原生本地流水线 ─
        assert parse_git_smart_http_refs("003f1111 refs/heads/main\n00402222 refs/heads/rebuild/v2\n") == ["main", "rebuild/v2"]

        repo_id = client.post(
            f"/api/v1/projects/{pid}/git-repositories",
            headers=h,
            json={"name": "demo-repo", "repo_url": f"{base_url}/repo.git", "default_branch": "main"},
        ).json()["id"]
        branches_res = client.post(f"/api/v1/projects/{pid}/git-repositories/{repo_id}/sync-branches", headers=h)
        assert branches_res.status_code == 200 and "rebuild/v2" in branches_res.json()["branches"]

        # 外部 CI 连接路由已彻底下线（返回 404）
        assert client.get(f"/api/v1/projects/{pid}/ci-connections", headers=h).status_code == 404

        import tempfile
        with tempfile.TemporaryDirectory(prefix="atp_e2e_ws_") as ws_dir:
            lp_id = client.post(
                f"/api/v1/projects/{pid}/local-projects",
                headers=h,
                json={"name": "demo-local-ws", "root_path": ws_dir, "default_branch": "main"},
            ).json()["id"]
            pipe_id = client.post(
                f"/api/v1/projects/{pid}/pipelines",
                headers=h,
                json={
                    "name": "原生本地回归流水线",
                    "local_project_id": lp_id,
                    "definition_format": "yaml",
                    "definition_yaml": "steps:\n  - id: hello\n    name: 本地回显\n    command: echo local-ok\n",
                },
            ).json()["id"]
            assert client.post(f"/api/v1/projects/{pid}/pipelines/{pipe_id}/publish", headers=h, json={"change_note": "首次发布"}).status_code == 200
            ci_run = client.post(f"/api/v1/projects/{pid}/pipelines/{pipe_id}/trigger", headers=h, json={"branch": "main"})
            assert ci_run.status_code == 200
            prun_id = ci_run.json()["id"]
            import time
            for _ in range(40):
                st = client.get(f"/api/v1/projects/{pid}/pipeline-runs/{prun_id}", headers=h).json()
                if st["status"] in {"succeeded", "failed", "cancelled", "timed_out"}:
                    break
                time.sleep(0.1)
            assert st["status"] == "succeeded" and st["duration_ms"] > 0 and st["log_artifact_id"] is not None

        # ── 闭环 7：数据工厂（GeniusQA 工具 + Faker 批量造数 + 生产保护 + 清理） ─
        b64 = client.post(
            f"/api/v1/projects/{pid}/data-factory/invoke",
            headers=h,
            json={"tool_name": "base64_encode", "payload": {"text": "v2-data"}},
        )
        assert b64.status_code == 200 and b64.json()["result"] == "djItZGF0YQ=="
        # 生产环境禁止批量造数（403）
        assert (
            client.post(
                f"/api/v1/projects/{pid}/data-pools/generate",
                headers=h,
                json={"name": "illegal-prod-pool", "environment_id": prod_env_id, "count": 3},
            ).status_code
            == 403
        )
        pool = client.post(
            f"/api/v1/projects/{pid}/data-pools/generate",
            headers=h,
            json={"name": "staging-users", "environment_id": env_id, "count": 5},
        ).json()
        assert len(pool["records_json"]) == 5
        cleaned = client.post(f"/api/v1/projects/{pid}/data-pools/{pool['id']}/cleanup", headers=h).json()
        assert cleaned["status"] == "cleaned" and cleaned["records_json"] == []

        # ── 闭环 8：Mock 规则配置 -> 请求匹配 -> 请求日志 ───────────────────────
        mock_rule = client.post(
            f"/api/v1/projects/{pid}/mock-rules",
            headers=h,
            json={
                "name": "模拟支付网关",
                "method": "GET",
                "path_pattern": "/pay/status",
                "response_status": 200,
                "response_body": {"paid": True, "trace_id": "{{faker.uuid}}"},
            },
        )
        assert mock_rule.status_code == 201
        mock_resp = client.get(f"/api/v1/mock/{pid}/pay/status")
        assert mock_resp.status_code == 200 and mock_resp.json()["paid"] is True
        mock_logs = client.get(f"/api/v1/projects/{pid}/mock-logs", headers=h).json()
        assert len(mock_logs) >= 1

        # ── 闭环 9：授权安全测试 -> 发现问题 -> 人工复核转缺陷 -> 报告 ──────────
        # 未开启 allow_active_scan 的目标禁止建主动扫描（403）
        assert (
            client.post(
                f"/api/v1/projects/{pid}/security-scans",
                headers=h,
                json={"target_id": target_id, "environment_id": env_id, "name": "非法主动扫描", "scan_mode": "active"},
            ).status_code
            == 403
        )
        scan_cfg_id = client.post(
            f"/api/v1/projects/{pid}/security-scans",
            headers=h,
            json={"target_id": target_id, "environment_id": env_id, "name": "受控被动安全基线", "scan_mode": "passive"},
        ).json()["id"]
        sec_run = client.post(f"/api/v1/projects/{pid}/security-scans/{scan_cfg_id}/execute", headers=h)
        assert sec_run.status_code == 200
        findings = client.get(f"/api/v1/projects/{pid}/security-findings", headers=h).json()
        assert len(findings) >= 1
        converted = client.post(
            f"/api/v1/projects/{pid}/security-findings/{findings[0]['id']}/review",
            headers=h,
            json={"review_status": "confirmed", "convert_to_defect": True},
        )
        assert converted.status_code == 200 and converted.json()["defect_id"] is not None
    finally:
        srv.shutdown()
