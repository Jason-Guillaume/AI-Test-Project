"""接口测试、契约测试、Mock 管理与测试数据工厂重构专项验收测试。

覆盖：
1. 接口资产管理（集合、详情、标签、版本变更历史、用例关联、cURL/OpenAPI/Swagger/Postman/Bruno 导入与差异预览）；
2. 统一 HTTP 执行内核（JSON/Form/Multipart 文件上传、凭据加密注入与脱敏、变量传递、断言成功/失败、幂等与非幂等重试、SSRF 防护、RESPX 单元测试替身）；
3. 契约测试（真实 Schemathesis + Hypothesis 正向/负向/边界/失败复现与统一 TestRun/Report 协议）；
4. Mock 管理（路径参数/Header/Query/Body 匹配、动态响应、延迟、异常故障、场景状态流转与重置、日志、项目隔离）；
5. 测试数据工厂（替代 952 行 random_tools.py：Faker 中文业务数据、Hypothesis 边界、Polyfactory 结构化、可复现种子、JSON/CSV/Excel 导入导出、参数引用、前置造数与后置接口清理、生产保护与项目隔离）。
"""
from __future__ import annotations

import base64
import http.server
import json
import threading
import time
from typing import Any

import httpx
import respx
from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.api_testing.http_executor import HttpExecutionKernel, HttpExecutionRequest
from tests.conftest import register_and_login


class _ApiRefactorTargetHandler(http.server.BaseHTTPRequestHandler):
    """本地受控 HTTP 靶机：支持正常/异常、鉴权、文件上传、幂等重试计数、造数与清理。"""

    get_flaky_attempts = 0
    post_flaky_attempts = 0
    provisioned_items: dict[str, dict[str, Any]] = {}
    deleted_ids: list[str] = []

    def do_GET(self) -> None:
        if self.path.startswith("/v1/orders/"):
            oid = self.path.split("/v1/orders/")[1].split("?")[0]
            auth = self.headers.get("Authorization", "")
            api_key = self.headers.get("X-API-Key", "")
            if auth != "Bearer secret-tok-888" and api_key != "k-secret-999":
                self._json(401, {"code": "UNAUTHORIZED"})
                return
            self._json(200, {"order_id": oid, "status": "paid", "amount": 99.5}, extra_headers={"X-Order-Trace": f"tr-{oid}"})
        elif self.path == "/v1/flaky-get":
            type(self).get_flaky_attempts += 1
            if type(self).get_flaky_attempts == 1:
                self._json(503, {"error": "temporary unavailable"})
            else:
                self._json(200, {"ok": True, "attempts": type(self).get_flaky_attempts})
        elif self.path.startswith("/contract/items"):
            if "limit=0" in self.path or "limit=-" in self.path or "limit=abc" in self.path:
                self._json(422, {"detail": "invalid limit"})
                return
            self._json(200, {"items": [{"id": 1, "name": "book"}], "total": 1})
        elif self.path.startswith("/contract/broken"):
            # 故意违反契约：返回字符串而非 integer
            self._json(200, {"count": "not-an-integer"})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b""
        if self.path == "/v1/upload":
            ct = self.headers.get("Content-Type", "")
            has_boundary = "multipart/form-data" in ct
            has_content = b"hello-upload-file" in raw and b"report.txt" in raw
            self._json(200 if (has_boundary and has_content) else 400, {"uploaded": has_boundary and has_content, "size": len(raw)})
        elif self.path == "/v1/form":
            text = raw.decode("utf-8", errors="ignore")
            self._json(200, {"form_raw": text, "ok": "username=alice" in text})
        elif self.path == "/v1/flaky-post":
            type(self).post_flaky_attempts += 1
            self._json(503, {"error": "post failed", "attempts": type(self).post_flaky_attempts})
        elif self.path == "/v1/test-users":
            data = json.loads(raw.decode("utf-8"))
            uid = f"u-{len(type(self).provisioned_items) + 1}"
            type(self).provisioned_items[uid] = data
            self._json(201, {"id": uid, "name": data.get("name", "")})
        else:
            self._json(200, {"echo": raw.decode("utf-8", errors="ignore")})

    def do_DELETE(self) -> None:
        if self.path.startswith("/v1/test-users/"):
            uid = self.path.split("/v1/test-users/")[1]
            type(self).provisioned_items.pop(uid, None)
            type(self).deleted_ids.append(uid)
            self._json(200, {"deleted": uid})
        else:
            self._json(404, {"error": "not found"})

    def _json(self, status: int, body: dict[str, Any], extra_headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode("utf-8"))

    def log_message(self, *args: Any) -> None:
        pass


def _setup_project(client: TestClient, username: str, slug: str, key: str, target_port: int | None = None) -> tuple[dict[str, str], int, int, int]:
    _, tok = register_and_login(client, username, f"{username}@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org_id = client.post("/api/v1/organizations", headers=h, json={"name": f"Org-{slug}", "slug": slug}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": f"Proj-{key}", "key": key}).json()["id"]
    base_url = f"http://127.0.0.1:{target_port}" if target_port else "http://127.0.0.1:9999"
    env_id = client.post(
        f"/api/v1/projects/{pid}/environments",
        headers=h,
        json={"name": "staging", "base_url": base_url, "variables": {"env_tag": "stg"}, "is_default": True, "is_production": False},
    ).json()["id"]
    prod_env_id = client.post(
        f"/api/v1/projects/{pid}/environments",
        headers=h,
        json={"name": "prod", "base_url": base_url, "is_default": False, "is_production": True},
    ).json()["id"]
    if target_port is not None:
        client.post(
            f"/api/v1/projects/{pid}/targets",
            headers=h,
            json={"scheme": "http", "host": "127.0.0.1", "port": target_port, "allow_active_scan": False, "note": "本地靶机"},
        )
    return h, pid, env_id, prod_env_id


def test_api_asset_management_imports_and_unified_http_kernel(client: TestClient) -> None:
    """验证接口资产全能力、多格式导入差异预览、统一 HTTP 内核、鉴权脱敏、文件上传、断言与幂等重试。"""
    _ApiRefactorTargetHandler.get_flaky_attempts = 0
    _ApiRefactorTargetHandler.post_flaky_attempts = 0
    srv = http.server.HTTPServer(("127.0.0.1", 0), _ApiRefactorTargetHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    try:
        h, pid, env_id, _ = _setup_project(client, "api_owner", "api-org", "API1", target_port=port)

        # 1. 集合分组 CRUD
        col = client.post(
            f"/api/v1/projects/{pid}/api-collections",
            headers=h,
            json={"name": "订单域", "variables": {"col_order_id": "ORD-7788"}},
        ).json()
        assert client.patch(f"/api/v1/projects/{pid}/api-collections/{col['id']}", headers=h, json={"description": "核心交易"}).status_code == 200

        # 2. 加密凭据注册（供安全注入与脱敏测试）
        assert (
            client.post(
                f"/api/v1/projects/{pid}/credentials",
                headers=h,
                json={"name": "ORDER_TOKEN", "kind": "api_key", "secret_value": "secret-tok-888"},
            ).status_code
            == 201
        )

        # 3. 批量导入差异预览（含批内重复识别）+ OpenAPI/Postman/Bruno/cURL 导入
        postman_doc = json.dumps(
            {
                "info": {"name": "Orders"},
                "item": [
                    {
                        "name": "订单分组",
                        "item": [
                            {"name": "查订单", "request": {"method": "GET", "url": "https://demo.local/v1/orders/{order_id}?from=pm"}},
                            {"name": "查订单重复", "request": {"method": "GET", "url": "https://demo.local/v1/orders/{order_id}?from=pm"}},
                        ],
                    }
                ],
            }
        )
        prev = client.post(
            f"/api/v1/projects/{pid}/apis/import/preview",
            headers=h,
            json={"source_type": "postman", "content": postman_doc, "collection_id": col["id"]},
        )
        assert prev.status_code == 200
        assert prev.json()["to_create"] == 1 and prev.json()["duplicates_in_batch"] == 1

        imp_pm = client.post(
            f"/api/v1/projects/{pid}/apis/import",
            headers=h,
            json={"source_type": "postman", "content": postman_doc, "collection_id": col["id"]},
        )
        assert imp_pm.status_code == 200 and imp_pm.json()["created"] == 1 and imp_pm.json()["skipped"] == 1

        # Bruno .bru DSL 导入
        bru_doc = "meta {\n  name: 提交表单\n}\npost {\n  url: {{base_url}}/v1/form\n}\nbody:form-urlencoded {\n  username: alice\n}\n"
        imp_bru = client.post(f"/api/v1/projects/{pid}/apis/import", headers=h, json={"source_type": "bruno", "content": bru_doc})
        assert imp_bru.status_code == 200 and imp_bru.json()["created"] == 1

        # cURL 导入（含 multipart -F）
        curl_doc = "curl -X POST 'http://example.local/v1/upload' -F 'file=@report.txt'"
        imp_curl = client.post(f"/api/v1/projects/{pid}/apis/import", headers=h, json={"source_type": "curl", "content": curl_doc})
        assert imp_curl.status_code == 200 and imp_curl.json()["created"] == 1

        apis = client.get(f"/api/v1/projects/{pid}/apis", headers=h).json()["items"]
        by_path = {a["path"]: a for a in apis}
        order_api = by_path["/v1/orders/{order_id}"]
        upload_api = by_path["/v1/upload"]
        form_api = by_path["/v1/form"]

        # 4. 更新标签、鉴权配置 -> 验证版本号递增与变更历史
        upd = client.patch(
            f"/api/v1/projects/{pid}/apis/{order_api['id']}",
            headers=h,
            json={
                "tags": ["smoke", "order"],
                "auth_config": {"type": "bearer", "credential_name": "ORDER_TOKEN"},
                "path_params": {"order_id": "{{col_order_id}}"},
            },
        )
        assert upd.status_code == 200
        assert upd.json()["version"] == 2 and "order" in upd.json()["tags"]
        hist = client.get(f"/api/v1/projects/{pid}/apis/{order_api['id']}/history", headers=h)
        assert hist.status_code == 200 and len(hist.json()) >= 1

        # 关联测试用例查询
        tc = client.post(
            f"/api/v1/projects/{pid}/test-cases",
            headers=h,
            json={"api_definition_id": order_api["id"], "title": "订单详情鉴权用例", "case_type": "api"},
        )
        assert tc.status_code == 201
        linked = client.get(f"/api/v1/projects/{pid}/apis/{order_api['id']}/test-cases", headers=h)
        assert linked.status_code == 200 and len(linked.json()) == 1

        # 5. 在线调试：加密凭据自动注入 + 路径参数替换 + 断言成功/失败 + Header/JSONPath 提取 + 脱敏校验
        dbg_ok = client.post(
            f"/api/v1/projects/{pid}/apis/{order_api['id']}/debug",
            headers=h,
            json={
                "environment_id": env_id,
                "assertions": [
                    {"type": "status_code", "expected": 200},
                    {"type": "jsonpath", "target": "$.order_id", "expected": "ORD-7788"},
                    {"type": "header_equals", "target": "X-Order-Trace", "expected": "tr-ORD-7788"},
                    {"type": "response_time_ms", "expected": 5000},
                    {
                        "type": "json_schema",
                        "expected": {"type": "object", "properties": {"amount": {"type": "number"}}, "required": ["order_id", "amount"]},
                    },
                ],
                "extract_rules": [
                    {"name": "order_status", "source": "jsonpath", "jsonpath": "$.status"},
                    {"name": "trace_id", "source": "header", "header": "X-Order-Trace"},
                ],
            },
        )
        assert dbg_ok.status_code == 200
        body_ok = dbg_ok.json()
        assert body_ok["response_status"] == 200
        assert body_ok["assertions_passed"] is True
        assert body_ok["extracted_variables"] == {"order_status": "paid", "trace_id": "tr-ORD-7788"}
        assert "secret-tok-888" not in json.dumps(body_ok)

        # 断言失败验证
        dbg_fail = client.post(
            f"/api/v1/projects/{pid}/apis/{order_api['id']}/debug",
            headers=h,
            json={"environment_id": env_id, "assertions": [{"type": "jsonpath", "target": "$.status", "expected": "cancelled"}]},
        )
        assert dbg_fail.status_code == 200 and dbg_fail.json()["assertions_passed"] is False

        # 6. Multipart 文件上传 & Form 提交实测
        dbg_up = client.post(
            f"/api/v1/projects/{pid}/apis/{upload_api['id']}/debug",
            headers=h,
            json={
                "environment_id": env_id,
                "body_type_override": "multipart",
                "files": [
                    {
                        "field_name": "file",
                        "filename": "report.txt",
                        "content_base64": base64.b64encode(b"hello-upload-file").decode("ascii"),
                        "content_type": "text/plain",
                    }
                ],
            },
        )
        assert dbg_up.status_code == 200 and dbg_up.json()["response_json"]["uploaded"] is True

        dbg_form = client.post(f"/api/v1/projects/{pid}/apis/{form_api['id']}/debug", headers=h, json={"environment_id": env_id})
        assert dbg_form.status_code == 200 and dbg_form.json()["response_json"]["ok"] is True

        # 7. 幂等重试 vs 非幂等禁止重试
        flaky_get = client.post(
            f"/api/v1/projects/{pid}/apis", headers=h, json={"name": "幂等GET", "method": "GET", "path": "/v1/flaky-get"}
        ).json()
        r_get = client.post(
            f"/api/v1/projects/{pid}/apis/{flaky_get['id']}/debug",
            headers=h,
            json={"environment_id": env_id, "is_idempotent": True, "max_retries": 2},
        ).json()
        assert r_get["response_status"] == 200 and r_get["attempts"] == 2

        flaky_post = client.post(
            f"/api/v1/projects/{pid}/apis", headers=h, json={"name": "非幂等POST", "method": "POST", "path": "/v1/flaky-post"}
        ).json()
        r_post = client.post(
            f"/api/v1/projects/{pid}/apis/{flaky_post['id']}/debug",
            headers=h,
            json={"environment_id": env_id, "is_idempotent": True, "max_retries": 3},
        ).json()
        # POST 即使传入 max_retries=3 也强制只执行 1 次，严禁重复提交
        assert r_post["response_status"] == 503 and r_post["attempts"] == 1 and _ApiRefactorTargetHandler.post_flaky_attempts == 1

        # 8. SSRF 防护：未授权内网地址必须返回 SSRF_BLOCKED
        ssrf_api = client.post(
            f"/api/v1/projects/{pid}/apis", headers=h, json={"name": "元数据探针", "method": "GET", "path": "http://169.254.169.254/latest/meta-data/"}
        ).json()
        r_ssrf = client.post(f"/api/v1/projects/{pid}/apis/{ssrf_api['id']}/debug", headers=h, json={}).json()
        assert r_ssrf["error_code"] == "SSRF_BLOCKED"

        # 9. RESPX 单元测试替身验证（仅作 HTTPX 单元测试替身）
        with respx.mock(assert_all_called=True) as router:
            router.get("https://unit-double.example/ping").mock(return_value=httpx.Response(200, json={"pong": True}))
            with SessionLocal() as db, httpx.Client(trust_env=False) as mock_client:
                res = HttpExecutionKernel.execute(
                    db,
                    HttpExecutionRequest(project_id=pid, method="GET", url="https://unit-double.example/ping"),
                    client_override=mock_client,
                )
                assert res.status_code == 200 and res.json_body == {"pong": True}
    finally:
        srv.shutdown()


def test_schemathesis_hypothesis_contract_testing(client: TestClient) -> None:
    """验证 Schemathesis + Hypothesis 契约测试（正向/负向/边界/失败复现/统一执行记录与报告）。"""
    srv = http.server.HTTPServer(("127.0.0.1", 0), _ApiRefactorTargetHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    try:
        h, pid, env_id, _ = _setup_project(client, "contract_user", "contract-org", "CTR1", target_port=port)

        # 1. 合规契约：正向通过 + 负向被正确拒绝
        valid_spec = """
openapi: 3.0.3
info: {title: Contract Demo, version: "1.0"}
paths:
  /contract/items:
    get:
      parameters:
        - name: limit
          in: query
          required: true
          schema: {type: integer, minimum: 1, maximum: 10}
      responses:
        "200":
          description: ok
          content:
            application/json:
              schema:
                type: object
                properties:
                  items: {type: array}
                  total: {type: integer}
                required: [items, total]
        "422":
          description: validation error
"""
        resp_ok = client.post(
            f"/api/v1/projects/{pid}/apis/contract-test",
            headers=h,
            json={"name": "合规契约验证", "environment_id": env_id, "openapi_content": valid_spec, "max_examples": 3, "include_negative": True, "seed": 2026},
        )
        assert resp_ok.status_code == 200, resp_ok.text
        data_ok = resp_ok.json()
        assert data_ok["seed"] == 2026
        assert data_ok["total_cases"] >= 4
        assert any(c["generation_mode"] == "positive" and c["passed"] for c in data_ok["cases"])
        assert any(c["generation_mode"] == "negative" for c in data_ok["cases"])

        # 验证已写入统一 TestRun(run_type=contract) 与 Report
        runs = client.get(f"/api/v1/projects/{pid}/test-runs?run_type=contract", headers=h).json()["items"]
        assert any(r["id"] == data_ok["run_id"] for r in runs)

        # 2. 违反契约的接口：捕获 Schema 失败并生成可复现 cURL 与固定种子
        broken_spec = """
openapi: 3.0.3
info: {title: Broken Contract, version: "1.0"}
paths:
  /contract/broken:
    get:
      responses:
        "200":
          description: ok
          content:
            application/json:
              schema:
                type: object
                properties:
                  count: {type: integer}
                required: [count]
"""
        resp_fail = client.post(
            f"/api/v1/projects/{pid}/apis/contract-test",
            headers=h,
            json={"name": "契约破坏检测", "environment_id": env_id, "openapi_content": broken_spec, "max_examples": 2, "include_negative": False, "seed": 9527},
        )
        assert resp_fail.status_code == 200
        data_fail = resp_fail.json()
        assert data_fail["status"] == "failed" and data_fail["failed_cases"] >= 1
        assert "curl" in data_fail["cases"][0]["reproduce_curl"]
    finally:
        srv.shutdown()


def test_mocking_engine_matching_scenarios_faults_and_isolation(client: TestClient) -> None:
    """验证统一运行期 Mock 规则引擎（路径参数/Header/Query/Body 匹配、动态响应、延迟、异常、场景状态与项目隔离）。"""
    h1, pid1, _, _ = _setup_project(client, "mock_u1", "mock-org1", "MK1")
    h2, pid2, _, _ = _setup_project(client, "mock_u2", "mock-org2", "MK2")

    # 1. 路径参数 + Header + Query + Body 匹配 + 动态响应
    r1 = client.post(
        f"/api/v1/projects/{pid1}/mock-rules",
        headers=h1,
        json={
            "name": "动态订单回调",
            "method": "POST",
            "path_pattern": "/orders/{order_id}/pay",
            "match_headers": {"X-Channel": "wechat"},
            "match_query": {"mode": "fast"},
            "match_body": {"currency": "CNY"},
            "response_status": 200,
            "delay_ms": 30,
            "response_body": {
                "order_id": "{{request.path.order_id}}",
                "mode": "{{request.query.mode}}",
                "amount": "{{request.body.amount}}",
                "trace_id": "{{faker.uuid}}",
            },
        },
    )
    assert r1.status_code == 201
    rule_id = r1.json()["id"]

    t0 = time.perf_counter()
    hit = client.post(
        f"/api/v1/mock/{pid1}/orders/ORD-99/pay?mode=fast",
        headers={"X-Channel": "wechat"},
        json={"currency": "CNY", "amount": 88},
    )
    elapsed = (time.perf_counter() - t0) * 1000
    assert hit.status_code == 200 and elapsed >= 25
    assert hit.json()["order_id"] == "ORD-99" and hit.json()["mode"] == "fast" and hit.json()["amount"] == 88

    # 项目隔离：Project 2 下相同路径必须 404
    assert client.post(f"/api/v1/mock/{pid2}/orders/ORD-99/pay?mode=fast", headers={"X-Channel": "wechat"}, json={"currency": "CNY"}).status_code == 404

    # 停用规则后必须 404
    assert client.patch(f"/api/v1/projects/{pid1}/mock-rules/{rule_id}/toggle?enabled=false", headers=h1).status_code == 200
    assert client.post(f"/api/v1/mock/{pid1}/orders/ORD-99/pay?mode=fast", headers={"X-Channel": "wechat"}, json={"currency": "CNY"}).status_code == 404

    # 2. 场景状态流转 + 重置
    client.post(
        f"/api/v1/projects/{pid1}/mock-rules",
        headers=h1,
        json={"name": "步骤1-待支付", "method": "GET", "path_pattern": "/pay/state", "scenario_name": "pay_flow", "required_state": "Started", "next_state": "Paid", "response_body": {"step": 1, "state": "pending"}},
    )
    client.post(
        f"/api/v1/projects/{pid1}/mock-rules",
        headers=h1,
        json={"name": "步骤2-已支付", "method": "GET", "path_pattern": "/pay/state", "scenario_name": "pay_flow", "required_state": "Paid", "next_state": "Completed", "response_body": {"step": 2, "state": "paid"}},
    )
    assert client.get(f"/api/v1/mock/{pid1}/pay/state").json()["step"] == 1
    assert client.get(f"/api/v1/mock/{pid1}/pay/state").json()["step"] == 2
    assert client.post(f"/api/v1/projects/{pid1}/mock-scenarios/reset?scenario_name=pay_flow", headers=h1).status_code == 200
    assert client.get(f"/api/v1/mock/{pid1}/pay/state").json()["step"] == 1

    # 3. 异常响应（malformed_json）
    client.post(
        f"/api/v1/projects/{pid1}/mock-rules",
        headers=h1,
        json={"name": "畸形JSON故障", "method": "GET", "path_pattern": "/fault/broken", "response_status": 502, "fault_config": {"type": "malformed_json", "status_code": 502}},
    )
    fault_resp = client.get(f"/api/v1/mock/{pid1}/fault/broken")
    assert fault_resp.status_code == 502 and fault_resp.text.startswith('{"broken"')

    # 4. 日志过滤与清空
    logs = client.get(f"/api/v1/projects/{pid1}/mock-logs?method=GET", headers=h1).json()
    assert len(logs) >= 3
    assert client.delete(f"/api/v1/projects/{pid1}/mock-logs", headers=h1).json()["deleted"] >= 3


def test_data_factory_seeded_chinese_io_provisioning_and_isolation(client: TestClient) -> None:
    """验证重构后的测试数据工厂（中文业务数据、可复现种子、边界/异常、Polyfactory、导入导出、参数引用、前置造数与清理）。"""
    _ApiRefactorTargetHandler.provisioned_items.clear()
    _ApiRefactorTargetHandler.deleted_ids.clear()
    srv = http.server.HTTPServer(("127.0.0.1", 0), _ApiRefactorTargetHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    try:
        h1, pid1, env_id, prod_env_id = _setup_project(client, "df_u1", "df-org1", "DF1", target_port=port)
        h2, pid2, _, _ = _setup_project(client, "df_u2", "df-org2", "DF2")

        # 1. 中文业务数据 + 可复现随机种子
        schema_spec = {
            "name": "name",
            "phone": "phone",
            "id_card": "cn_id_card",
            "bank_card": "cn_bank_card",
            "uscc": "cn_uscc",
            "plate": "cn_plate",
            "status": "enum:active,pending",
            "age": {"type": "int", "min": 18, "max": 60},
        }
        tpl = client.post(
            f"/api/v1/projects/{pid1}/data-templates",
            headers=h1,
            json={
                "name": "中文用户模板",
                "schema_spec": schema_spec,
                "cleanup_config": {"method": "DELETE", "api_url": "/v1/test-users/{_provisioned_id}"},
            },
        ).json()

        p1 = client.post(
            f"/api/v1/projects/{pid1}/data-pools/generate",
            headers=h1,
            json={"name": "seed-run-1", "template_id": tpl["id"], "environment_id": env_id, "count": 3, "seed": 20261201},
        ).json()
        p2 = client.post(
            f"/api/v1/projects/{pid1}/data-pools/generate",
            headers=h1,
            json={"name": "seed-run-2", "template_id": tpl["id"], "environment_id": env_id, "count": 3, "seed": 20261201},
        ).json()
        assert p1["records_json"] == p2["records_json"]
        assert len(p1["records_json"][0]["id_card"]) == 18
        assert len(p1["records_json"][0]["bank_card"]) == 16

        # 2. 边界与异常数据模式 + Polyfactory
        boundary_pool = client.post(
            f"/api/v1/projects/{pid1}/data-pools/generate",
            headers=h1,
            json={"name": "boundary-set", "template_id": tpl["id"], "count": 4, "seed": 7, "mode": "boundary"},
        ).json()
        assert len(boundary_pool["records_json"]) == 4

        abnormal_pool = client.post(
            f"/api/v1/projects/{pid1}/data-pools/generate",
            headers=h1,
            json={"name": "abnormal-set", "template_id": tpl["id"], "count": 3, "mode": "abnormal"},
        ).json()
        assert abnormal_pool["records_json"][0]["name"] is None

        pf = client.post(
            f"/api/v1/projects/{pid1}/data-factory/invoke",
            headers=h1,
            json={"tool_name": "polyfactory_batch", "payload": {"field_types": {"sku": "str", "qty": "int"}, "count": 2, "seed": 99}},
        )
        assert pf.status_code == 200 and pf.json()["count"] == 2

        # 3. JSON / CSV / Excel 导入导出闭环
        csv_exp = client.get(f"/api/v1/projects/{pid1}/data-pools/{p1['id']}/export?format=csv", headers=h1)
        assert csv_exp.status_code == 200 and "id_card" in csv_exp.text
        xlsx_exp = client.get(f"/api/v1/projects/{pid1}/data-pools/{p1['id']}/export?format=excel", headers=h1)
        assert xlsx_exp.status_code == 200 and len(xlsx_exp.content) > 100

        imp_xlsx = client.post(
            f"/api/v1/projects/{pid1}/data-pools/import",
            headers=h1,
            json={"name": "reimported-xlsx", "format": "excel", "content": base64.b64encode(xlsx_exp.content).decode("ascii"), "is_base64": True},
        )
        assert imp_xlsx.status_code == 201 and len(imp_xlsx.json()["records_json"]) == 3

        # 4. 数据参数引用解析（${dataset.<pool_id>.0.name}）
        ref_res = client.post(
            f"/api/v1/projects/{pid1}/data-factory/resolve-references",
            headers=h1,
            json={"payload": {"buyer": f"${{dataset.{p1['id']}.0.name}}", "phone": f"{{{{dataset.{p1['id']}.0.phone}}}}"}},
        )
        assert ref_res.status_code == 200
        assert ref_res.json()["resolved"]["buyer"] == p1["records_json"][0]["name"]

        # 5. 前置授权业务接口造数 + 后置自动接口清理
        prov_pool = client.post(
            f"/api/v1/projects/{pid1}/data-pools/generate",
            headers=h1,
            json={
                "name": "provisioned-users",
                "template_id": tpl["id"],
                "environment_id": env_id,
                "count": 2,
                "seed": 11,
                "provision_via_api": {"method": "POST", "url": "/v1/test-users", "extract_id_jsonpath": "$.id"},
            },
        ).json()
        assert len(_ApiRefactorTargetHandler.provisioned_items) == 2
        assert prov_pool["records_json"][0]["_provisioned_id"] == "u-1"

        cleaned = client.post(f"/api/v1/projects/{pid1}/data-pools/{prov_pool['id']}/cleanup", headers=h1).json()
        assert cleaned["status"] == "cleaned" and len(_ApiRefactorTargetHandler.deleted_ids) == 2

        # 6. 生产环境保护（403）+ 历史记录 + 跨项目隔离（404）
        assert (
            client.post(
                f"/api/v1/projects/{pid1}/data-pools/generate",
                headers=h1,
                json={"name": "prod-blocked", "environment_id": prod_env_id, "count": 1},
            ).status_code
            == 403
        )
        assert len(client.get(f"/api/v1/projects/{pid1}/data-factory/history", headers=h1).json()) >= 3
        assert client.get(f"/api/v1/projects/{pid1}/data-pools", headers=h2).status_code == 404
    finally:
        srv.shutdown()
