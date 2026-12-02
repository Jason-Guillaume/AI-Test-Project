"""接口资产管理、统一 HTTP 执行内核与 Schemathesis 契约测试验收。"""
from __future__ import annotations

import base64
import http.server
import json
import threading

import httpx
import respx
from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.api_testing.http_executor import HttpExecutionKernel, HttpExecutionRequest
from tests.conftest import ensure_admin_headers
from tests.helpers.api_target import ApiTargetHandler, setup_api_project


def test_api_asset_management_imports_and_unified_http_kernel(client: TestClient) -> None:
    """验证接口资产全能力、多格式导入差异预览、统一 HTTP 内核、鉴权脱敏、文件上传、断言与幂等重试。"""
    ApiTargetHandler.get_flaky_attempts = 0
    ApiTargetHandler.post_flaky_attempts = 0
    srv = http.server.HTTPServer(("127.0.0.1", 0), ApiTargetHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    try:
        h, pid, env_id, _ = setup_api_project(client, "api_owner", "api-org", "API1", target_port=port)

        # 1. 集合分组 CRUD
        col = client.post(
            f"/api/v1/projects/{pid}/api-collections",
            headers=h,
            json={"name": "订单域", "variables": {"col_order_id": "ORD-7788"}},
        ).json()
        assert client.patch(f"/api/v1/projects/{pid}/api-collections/{col['id']}", headers=h, json={"description": "核心交易"}).status_code == 200

        # 2. 加密凭据注册（供安全注入与脱敏测试，归属管理后台权限）
        assert (
            client.post(
                f"/api/v1/projects/{pid}/credentials",
                headers=ensure_admin_headers(client),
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
        assert r_post["response_status"] == 503 and r_post["attempts"] == 1 and ApiTargetHandler.post_flaky_attempts == 1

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
    srv = http.server.HTTPServer(("127.0.0.1", 0), ApiTargetHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    try:
        h, pid, env_id, _ = setup_api_project(client, "contract_user", "contract-org", "CTR1", target_port=port)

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
