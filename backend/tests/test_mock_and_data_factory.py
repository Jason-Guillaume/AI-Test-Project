"""统一运行期 Mock 规则引擎与测试数据工厂全能力验收测试。"""
from __future__ import annotations

import base64
import http.server
import threading
import time

from fastapi.testclient import TestClient

from tests.helpers.api_target import ApiTargetHandler, setup_api_project


def test_mocking_engine_matching_scenarios_faults_and_isolation(client: TestClient) -> None:
    """验证统一运行期 Mock 规则引擎（路径参数/Header/Query/Body 匹配、动态响应、延迟、异常、场景状态与项目隔离）。"""
    h1, pid1, _, _ = setup_api_project(client, "mock_u1", "mock-org1", "MK1")
    h2, pid2, _, _ = setup_api_project(client, "mock_u2", "mock-org2", "MK2")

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
    ApiTargetHandler.provisioned_items.clear()
    ApiTargetHandler.deleted_ids.clear()
    srv = http.server.HTTPServer(("127.0.0.1", 0), ApiTargetHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    try:
        h1, pid1, env_id, prod_env_id = setup_api_project(client, "df_u1", "df-org1", "DF1", target_port=port)
        h2, pid2, _, _ = setup_api_project(client, "df_u2", "df-org2", "DF2")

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
        assert len(ApiTargetHandler.provisioned_items) == 2
        assert prov_pool["records_json"][0]["_provisioned_id"] == "u-1"

        cleaned = client.post(f"/api/v1/projects/{pid1}/data-pools/{prov_pool['id']}/cleanup", headers=h1).json()
        assert cleaned["status"] == "cleaned" and len(ApiTargetHandler.deleted_ids) == 2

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
        assert pid2 != pid1
    finally:
        srv.shutdown()
