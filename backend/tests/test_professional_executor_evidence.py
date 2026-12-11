"""C3 专业执行器证据适配器端到端验收测试（Web UI、安全扫描、流水线基础设施边界与越权拦截）。"""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from tests.conftest import create_admin_and_login, register_and_login
from tests.helpers.execution_helpers import wait_pipeline_run, wait_web_run
from tests.helpers.web_security_target import setup_web_security_project, start_target_server


def test_web_ui_passing_and_failing_evidence_maps_to_case_history(client: TestClient, admin_token: str) -> None:
    srv, _, port = start_target_server()
    try:
        h, pid, env_id, _, _, _ = setup_web_security_project(client, admin_token, port)
        # 创建一个已审核 Web UI 资产用例，和一个业务用例绑定该 Web UI 用例
        web_cid = client.post(
            f"/api/v1/projects/{pid}/test-cases",
            headers=h,
            json={
                "title": "登录页真实 UI 检查",
                "case_type": "web",
                "steps": [
                    {"action": "navigate", "value": "/ui/login"},
                    {"action": "assert_text", "locator": {"strategy": "role", "value": "button", "name": "立即登录"}, "expected": "立即登录"},
                ],
            },
        ).json()["id"]
        client.post(f"/api/v1/projects/{pid}/test-cases/{web_cid}/review", headers=h, json={"review_status": "approved", "comment": "ok"})
        biz_cid = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "业务用例-登录验证"}).json()["id"]
        link = client.post(
            f"/api/v1/projects/{pid}/test-cases/{biz_cid}/execution-links",
            headers=h,
            json={"asset_type": "web_case", "asset_id": web_cid, "coverage_role": "full"},
        )
        assert link.status_code == 201 and link.json()["capability"] == "dedicated"

        # 1) 真实 Playwright 执行通过 → 业务用例历史可见且裁决为 passed，并记录 artifact_ids
        run_ok = client.post(
            f"/api/v1/projects/{pid}/web-testing/execute",
            headers=h,
            json={"case_id": web_cid, "environment_id": env_id, "headless": True},
        )
        assert run_ok.status_code == 200, run_ok.text
        run_ok_data = wait_web_run(client, h, pid, run_ok.json()["id"])
        assert run_ok_data["status"] == "passed", run_ok_data
        hist_ok = client.get(f"/api/v1/projects/{pid}/test-cases/{biz_cid}/execution-history", headers=h).json()
        assert hist_ok["derived_status"] == "passed"
        assert hist_ok["results"][0]["run_id"] == run_ok.json()["id"]
        assert hist_ok["results"][0]["evidence_scope"] == "web_ui_case"

        # 2) 真实 Playwright 断言失败 → 业务用例历史裁决为 failed，并留存失败截图/Trace 产物 ID
        run_fail = client.post(
            f"/api/v1/projects/{pid}/web-testing/execute",
            headers=h,
            json={
                "case_id": web_cid,
                "environment_id": env_id,
                "headless": True,
                "steps": [
                    {"action": "navigate", "value": "/ui/login"},
                    {"action": "assert_text", "locator": {"strategy": "role", "value": "button", "name": "立即登录"}, "expected": "不存在的文案"},
                ],
            },
        )
        assert run_fail.status_code == 200
        run_fail_data = wait_web_run(client, h, pid, run_fail.json()["id"])
        assert run_fail_data["status"] == "failed", run_fail_data
        hist_fail = client.get(f"/api/v1/projects/{pid}/test-cases/{biz_cid}/execution-history", headers=h).json()
        assert hist_fail["derived_status"] == "failed"
        assert len(hist_fail["results"][0]["artifact_ids"]) >= 1
    finally:
        srv.shutdown()


def test_security_scan_and_pipeline_infrastructure_never_auto_pass_business_case(
    client: TestClient, admin_token: str, tmp_path: Path
) -> None:
    srv, _, port = start_target_server()
    try:
        h, pid, env_id, _, passive_target_id, _ = setup_web_security_project(client, admin_token, port)
        # 1) 安全扫描（仅检查 headers 会发现风险；再对比仅执行零发现检查也绝不自动判业务全量通过）
        cfg_id = client.post(
            f"/api/v1/projects/{pid}/security-scans",
            headers=h,
            json={"target_id": passive_target_id, "environment_id": env_id, "name": "被动安全基线", "scan_mode": "passive"},
        ).json()["id"]
        biz_sec = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "安全合规业务用例"}).json()["id"]
        lk_sec = client.post(
            f"/api/v1/projects/{pid}/test-cases/{biz_sec}/execution-links",
            headers=h,
            json={"asset_type": "security_scan", "asset_id": cfg_id, "coverage_role": "full"},
        )
        assert lk_sec.status_code == 201 and lk_sec.json()["capability"] == "dedicated"

        scan_with_findings = client.post(
            f"/api/v1/projects/{pid}/security-scans/{cfg_id}/execute",
            headers=h,
            json={"check_types": ["headers"]},
        )
        assert scan_with_findings.status_code == 200
        hist_sec = client.get(f"/api/v1/projects/{pid}/test-cases/{biz_sec}/execution-history", headers=h).json()
        assert hist_sec["derived_status"] in {"failed", "partial_evidence"}
        assert hist_sec["derived_status"] != "passed"

        # 2) 本地流水线 exit 0（无业务测试映射）→ 仅基础设施证据，绝不判业务用例 passed
        ws = tmp_path / "pipe_ws"
        ws.mkdir()
        lp_id = client.post(
            f"/api/v1/projects/{pid}/local-projects",
            headers=h,
            json={"name": "infra-ws", "root_path": str(ws)},
        ).json()["id"]
        pipe_id = client.post(
            f"/api/v1/projects/{pid}/pipelines",
            headers=h,
            json={
                "name": "仅基础设施脚本流水线",
                "local_project_id": lp_id,
                "definition_format": "json",
                "definition_json": {"steps": [{"id": "s1", "name": "echo", "command": ["python3", "-c", "print('ok')"]}]},
            },
        ).json()["id"]
        client.post(f"/api/v1/projects/{pid}/pipelines/{pipe_id}/publish", headers=h, json={"change_note": "v1"})
        biz_pipe = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "关联流水线业务用例"}).json()["id"]
        client.post(
            f"/api/v1/projects/{pid}/test-cases/{biz_pipe}/execution-links",
            headers=h,
            json={"asset_type": "pipeline", "asset_id": pipe_id, "coverage_role": "full"},
        )
        prun = client.post(f"/api/v1/projects/{pid}/pipelines/{pipe_id}/trigger", headers=h, json={}).json()
        done = wait_pipeline_run(client, h, pid, prun["id"])
        assert done["status"] == "succeeded"

        hist_pipe = client.get(f"/api/v1/projects/{pid}/test-cases/{biz_pipe}/execution-history", headers=h).json()
        assert hist_pipe["derived_status"] == "partial_evidence"
        assert hist_pipe["current_version_verified"] is False
    finally:
        srv.shutdown()


def test_cross_project_binding_and_revoked_viewer_permission_rejected(client: TestClient) -> None:
    _, tok_a = create_admin_and_login(client, "c3owner", "c3owner@example.com")
    ha = {"Authorization": f"Bearer {tok_a}"}
    org = client.post("/api/v1/organizations", headers=ha, json={"name": "C3组织", "slug": "c3-org"}).json()["id"]
    p1 = client.post("/api/v1/projects", headers=ha, json={"organization_id": org, "name": "项目A", "key": "C3A"}).json()["id"]
    p2 = client.post("/api/v1/projects", headers=ha, json={"organization_id": org, "name": "项目B", "key": "C3B"}).json()["id"]

    api_p2 = client.post(f"/api/v1/projects/{p2}/apis", headers=ha, json={"name": "跨项目接口", "method": "GET", "path": "/x"}).json()["id"]
    case_p1 = client.post(f"/api/v1/projects/{p1}/test-cases", headers=ha, json={"title": "A项目用例"}).json()["id"]

    # 跨项目绑定必须返回 404
    cross = client.post(
        f"/api/v1/projects/{p1}/test-cases/{case_p1}/execution-links",
        headers=ha,
        json={"asset_type": "api_definition", "asset_id": api_p2},
    )
    assert cross.status_code == 404

    # viewer 权限无权发起绑定或运行（403）
    uid, tok_v = register_and_login(client, "c3viewer", "c3viewer@example.com")
    hv = {"Authorization": f"Bearer {tok_v}"}
    client.post(f"/api/v1/organizations/{org}/members", headers=ha, json={"user_id": uid, "role": "member"})
    client.post(f"/api/v1/projects/{p1}/members", headers=ha, json={"user_id": uid, "role": "viewer"})
    api_p1 = client.post(f"/api/v1/projects/{p1}/apis", headers=ha, json={"name": "同项目接口", "method": "GET", "path": "/ok"}).json()["id"]
    denied_link = client.post(
        f"/api/v1/projects/{p1}/test-cases/{case_p1}/execution-links",
        headers=hv,
        json={"asset_type": "api_definition", "asset_id": api_p1},
    )
    assert denied_link.status_code == 403
    denied_run = client.post(f"/api/v1/projects/{p1}/case-runs", headers=hv, json={"case_ids": [case_p1]})
    assert denied_run.status_code == 403
