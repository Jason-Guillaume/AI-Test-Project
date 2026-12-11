"""E5 后端验收测试：Web UI 可复用步骤资产闭环、调试与正式执行分离、用例绑定、数据工厂绑定与安全重测。"""
from __future__ import annotations

import http.server
import threading

import pytest
from fastapi.testclient import TestClient

from app.core.database import SessionLocal, engine
from app.modules.data_factory.models import DataAssetBinding
from app.modules.execution.models import TestResult as ExecutionResultModel
from app.modules.web_testing.models import WebUiAsset
from tests.conftest import register_and_login
from tests.helpers.web_security_target import setup_web_security_project, start_target_server


@pytest.fixture(autouse=True)
def _ensure_e5_tables() -> None:
    """在主控生成统一 Alembic 迁移前，确保本测试依赖的新建模型表已在测试库就绪。"""
    WebUiAsset.__table__.create(bind=engine, checkfirst=True)
    DataAssetBinding.__table__.create(bind=engine, checkfirst=True)


def test_web_ui_asset_lifecycle_locking_paging_debug_and_binding(client: TestClient, admin_token: str) -> None:
    srv, base_url, port = start_target_server()
    try:
        h, pid, env_id, _, _, _ = setup_web_security_project(client, admin_token, port)

        # 1. 创建页面对象与 Web UI 步骤资产
        po = client.post(
            f"/api/v1/projects/{pid}/web-pages",
            headers=h,
            json={"name": "LoginPage", "url_path": "/ui/login", "locators": {"submit": {"strategy": "role", "value": "button", "name": "立即登录"}}},
        ).json()
        a1 = client.post(
            f"/api/v1/projects/{pid}/web-assets",
            headers=h,
            json={
                "name": "100%_login_flow",
                "description": "登录页基础校验",
                "start_url": f"{base_url}/ui/login",
                "page_object_ids": [po["id"]],
                "steps_json": [{"action": "assert_text", "locator": {"strategy": "role", "value": "button", "name": "立即登录"}, "expected": "立即登录"}],
            },
        )
        assert a1.status_code == 201, a1.text
        asset = a1.json()
        assert asset["version"] == 1 and asset["is_archived"] is False

        # 创建干扰名称验证字面 %/_ 转义
        assert client.post(
            f"/api/v1/projects/{pid}/web-assets",
            headers=h,
            json={"name": "1000XloginXflow", "description": "干扰项", "start_url": f"{base_url}/ui/login", "steps_json": []},
        ).status_code == 201

        paged = client.get(f"/api/v1/projects/{pid}/web-assets", headers=h, params={"keyword": "100%_login", "page": 1, "page_size": 10}).json()
        assert paged["total"] == 1 and paged["items"][0]["name"] == "100%_login_flow"

        # 2. 乐观锁冲突（409）与正常更新（version 递增）
        upd_ok = client.patch(
            f"/api/v1/projects/{pid}/web-assets/{asset['id']}",
            headers=h,
            json={"description": "已更新描述", "expected_version": 1},
        )
        assert upd_ok.status_code == 200 and upd_ok.json()["version"] == 2
        upd_conflict = client.patch(
            f"/api/v1/projects/{pid}/web-assets/{asset['id']}",
            headers=h,
            json={"description": "过期覆盖", "expected_version": 1},
        )
        assert upd_conflict.status_code == 409

        # 3. 调试运行（allow_draft_debug=True）不修改已保存资产，且不误标全量业务覆盖
        dbg = client.post(
            f"/api/v1/projects/{pid}/web-testing/execute",
            headers=h,
            json={
                "asset_id": asset["id"],
                "environment_id": env_id,
                "allow_draft_debug": True,
                "steps": [{"action": "assert_text", "locator": {"strategy": "role", "value": "button", "name": "立即登录"}, "expected": "立即登录"}],
            },
        )
        assert dbg.status_code == 200, dbg.text
        from tests.helpers.execution_helpers import wait_web_run

        dbg_run = wait_web_run(client, h, pid, dbg.json()["id"])
        assert dbg_run["status"] == "passed"
        assert dbg_run["summary_json"]["is_draft_debug"] is True
        assert dbg_run["summary_json"]["asset_id"] == asset["id"]
        # 资产未被调试步骤污染
        fresh_asset = client.get(f"/api/v1/projects/{pid}/web-assets/{asset['id']}", headers=h).json()
        assert fresh_asset["version"] == 2
        with SessionLocal() as db:
            res = db.query(ExecutionResultModel).filter(ExecutionResultModel.run_id == dbg_run["id"]).first()
            assert res is not None
            assert res.metrics_json["coverage_role"] == "partial"
            assert res.metrics_json["asset_type"] == "web_ui_asset"

        # 运行历史保留快照、截图、Trace 引用
        runs_resp = client.get(f"/api/v1/projects/{pid}/web-assets/{asset['id']}/runs", headers=h).json()
        assert runs_resp["total"] == 1
        assert runs_resp["items"][0]["is_draft_debug"] is True
        assert len(runs_resp["items"][0]["steps_snapshot"]) == 1
        assert len(runs_resp["items"][0]["trace_artifact_ids"]) >= 1

        # 4. 绑定业务用例 + 引用影响分析 + 复制 + 归档/恢复
        biz_cid = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "登录业务用例"}).json()["id"]
        link = client.post(
            f"/api/v1/projects/{pid}/web-assets/{asset['id']}/links",
            headers=h,
            json={"case_id": biz_cid, "note": "关联步骤资产"},
        )
        assert link.status_code == 201, link.text
        assert link.json()["asset_type"] == "web_ui_asset" and link.json()["coverage_role"] == "partial"

        refs = client.get(f"/api/v1/projects/{pid}/web-assets/{asset['id']}/references", headers=h).json()
        assert refs["bound_case_count"] == 1 and refs["recent_run_count"] == 1 and refs["can_delete"] is False

        cloned = client.post(f"/api/v1/projects/{pid}/web-assets/{asset['id']}/clone", headers=h)
        assert cloned.status_code == 201 and cloned.json()["version"] == 1

        arch = client.post(f"/api/v1/projects/{pid}/web-assets/{asset['id']}/archive", headers=h)
        assert arch.status_code == 200 and arch.json()["is_archived"] is True
        assert client.patch(f"/api/v1/projects/{pid}/web-assets/{asset['id']}", headers=h, json={"description": "fail"}).status_code == 409
        assert client.post(f"/api/v1/projects/{pid}/web-testing/execute", headers=h, json={"asset_id": asset["id"]}).status_code == 409
        rest = client.post(f"/api/v1/projects/{pid}/web-assets/{asset['id']}/restore", headers=h)
        assert rest.status_code == 200 and rest.json()["is_archived"] is False

        # 5. 非成员跨项目隔离（404）与 viewer 只读权限（403）
        uid_out, tok_out = register_and_login(client, "e5_outsider", "e5_out@example.com")
        h_out = {"Authorization": f"Bearer {tok_out}"}
        assert client.get(f"/api/v1/projects/{pid}/web-assets", headers=h_out).status_code == 404

        uid_v, tok_v = register_and_login(client, "e5_viewer", "e5_v@example.com")
        hv = {"Authorization": f"Bearer {tok_v}"}
        org_id = client.get(f"/api/v1/projects/{pid}", headers=h).json()["organization_id"]
        client.post(f"/api/v1/organizations/{org_id}/members", headers=h, json={"user_id": uid_v, "role": "member"})
        client.post(f"/api/v1/projects/{pid}/members", headers=h, json={"user_id": uid_v, "role": "viewer"})
        assert client.get(f"/api/v1/projects/{pid}/web-assets", headers=hv).status_code == 200
        assert client.post(f"/api/v1/projects/{pid}/web-assets", headers=hv, json={"name": "v_block"}).status_code == 403
        del uid_out
    finally:
        srv.shutdown()


def test_data_factory_asset_binding_and_security_retest(client: TestClient, admin_token: str) -> None:
    srv, _, port = start_target_server()
    try:
        h, pid, env_id, _, passive_target_id, _ = setup_web_security_project(client, admin_token, port)

        # Data Factory 模板/数据池 <-> 用例/场景绑定闭环
        tpl = client.post(f"/api/v1/projects/{pid}/data-templates", headers=h, json={"name": "绑定模板", "schema_spec": {"name": "name"}}).json()
        pool = client.post(f"/api/v1/projects/{pid}/data-pools/generate", headers=h, json={"name": "绑定池", "template_id": tpl["id"], "count": 2}).json()
        case = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "数据驱动用例"}).json()
        scen = client.post(f"/api/v1/projects/{pid}/scenarios", headers=h, json={"name": "数据驱动场景", "steps": []}).json()

        b1 = client.post(f"/api/v1/projects/{pid}/data-factory/bindings", headers=h, json={
            "asset_kind": "template", "asset_id": tpl["id"], "target_type": "test_case", "target_id": case["id"], "param_alias": "user_tpl",
        })
        assert b1.status_code == 201 and b1.json()["asset_name"] == "绑定模板" and b1.json()["target_title"] == "数据驱动用例"
        b2 = client.post(f"/api/v1/projects/{pid}/data-factory/bindings", headers=h, json={
            "asset_kind": "pool", "asset_id": pool["id"], "target_type": "business_scenario", "target_id": scen["id"],
        })
        assert b2.status_code == 201
        assert client.post(f"/api/v1/projects/{pid}/data-factory/bindings", headers=h, json={
            "asset_kind": "template", "asset_id": tpl["id"], "target_type": "test_case", "target_id": case["id"],
        }).status_code == 409
        listed = client.get(f"/api/v1/projects/{pid}/data-factory/bindings", headers=h, params={"target_type": "test_case", "target_id": case["id"]}).json()
        assert len(listed) == 1
        assert client.delete(f"/api/v1/projects/{pid}/data-factory/bindings/{b1.json()['id']}", headers=h).status_code == 204

        # Security 历史扫描与 Finding 快捷重测闭环
        cfg = client.post(
            f"/api/v1/projects/{pid}/security-scans",
            headers=h,
            json={"target_id": passive_target_id, "environment_id": env_id, "name": "重测基线", "scan_mode": "passive", "options": {"check_types": ["headers"]}},
        ).json()
        run1 = client.post(f"/api/v1/projects/{pid}/security-scans/{cfg['id']}/execute", headers=h)
        assert run1.status_code == 200
        findings = client.get(f"/api/v1/projects/{pid}/security-findings", headers=h, params={"run_id": run1.json()["id"]}).json()
        assert len(findings) >= 1

        run_retest = client.post(f"/api/v1/projects/{pid}/security-scans/runs/{run1.json()['id']}/retest", headers=h)
        assert run_retest.status_code == 200 and run_retest.json()["id"] != run1.json()["id"]

        f_retest = client.post(f"/api/v1/projects/{pid}/security-findings/{findings[0]['id']}/retest", headers=h)
        assert f_retest.status_code == 200
        assert f_retest.json()["still_present"] is True and f_retest.json()["remediated"] is False

        # 验证目标修复响应头后 Finding 重测判定为 remediated=True
        class _SecureHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                self.send_response(200)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Content-Security-Policy", "default-src 'self'")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args: object) -> None:
                return

        sec_srv = http.server.HTTPServer(("127.0.0.1", 0), _SecureHandler)
        sec_port = sec_srv.server_address[1]
        threading.Thread(target=sec_srv.serve_forever, daemon=True).start()
        try:
            clean_target = client.post(
                f"/api/v1/projects/{pid}/targets",
                headers=h,
                json={"scheme": "http", "host": "127.0.0.1", "port": sec_port, "allow_active_scan": False},
            ).json()
            clean_cfg = client.post(
                f"/api/v1/projects/{pid}/security-scans",
                headers=h,
                json={"target_id": clean_target["id"], "environment_id": env_id, "name": "已修复目标", "scan_mode": "passive", "options": {"check_types": ["headers"]}},
            ).json()
            # 模拟历史遗留 Finding 绑定至 clean_cfg
            with SessionLocal() as db:
                from app.modules.security_testing.models import SecurityFinding

                old_f = SecurityFinding(
                    project_id=pid, run_id=run1.json()["id"], scan_config_id=clean_cfg["id"],
                    title="缺少 X-Content-Type-Options 响应头", risk_level="low", cwe_id="CWE-693",
                    url=f"http://127.0.0.1:{sec_port}/", evidence="missing", remediation="add header",
                )
                db.add(old_f)
                db.commit()
                fixed_fid = old_f.id
            fixed_res = client.post(f"/api/v1/projects/{pid}/security-findings/{fixed_fid}/retest", headers=h)
            assert fixed_res.status_code == 200
            assert fixed_res.json()["still_present"] is False and fixed_res.json()["remediated"] is True
        finally:
            sec_srv.shutdown()
    finally:
        srv.shutdown()
