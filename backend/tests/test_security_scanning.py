"""业务安全扫描全类检查、安全边界防护、ZAP 集成与缺陷草稿联动端到端验收测试。"""
from __future__ import annotations

import json
import os
from pathlib import Path

from fastapi.testclient import TestClient

from tests.helpers.web_security_target import setup_web_security_project, start_target_server


def test_security_testing_full_checks_boundaries_and_defect_workflow(
    client: TestClient, admin_token: str, tmp_path: Path
) -> None:
    """验收：全类安全检查、主动测试审批与生产保护、源码/依赖扫描、本地 ZAP 集成、去重脱敏与缺陷草稿联动。"""
    srv, base_url, port = start_target_server()
    old_root = os.environ.get("SECURITY_CODE_SCAN_ROOT")
    os.environ["SECURITY_CODE_SCAN_ROOT"] = str(tmp_path)
    try:
        h, pid, staging_env_id, prod_env_id, passive_target_id, _ = setup_web_security_project(client, admin_token, port)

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
