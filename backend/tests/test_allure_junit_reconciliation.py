"""C4 Allure 与 JUnit 双流对账与零双计验收测试（含真实 pytest 双输出、2000 逻辑/2200 尝试、冲突与损坏输入）。"""
from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

from app.modules.automation.reporters import parse_allure_results_dir, parse_junit_xml_file
from app.modules.test_management.services.automation_result_parser import (
    ParsedAttempt,
    attempt_from_allure,
    attempt_from_junit,
)
from app.modules.test_management.services.result_reconciler import reconcile_attempts
from tests.conftest import create_admin_and_login
from tests.helpers.execution_helpers import wait_pipeline_run


def test_real_pytest_dual_junit_and_allure_retains_case_key_without_double_counting(
    client: TestClient, tmp_path: Path
) -> None:
    """真实 pytest 同时生成 --junitxml 与 --alluredir：1 逻辑测试、1 次尝试、保留 Allure case_key 标签、零双计。"""
    _, tok = create_admin_and_login(client, "c4real", "c4real@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org = client.post("/api/v1/organizations", headers=h, json={"name": "C4组织", "slug": "c4-real"}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org, "name": "C4项目", "key": "C4REAL"}).json()["id"]
    case_id = client.post(
        f"/api/v1/projects/{pid}/test-cases",
        headers=h,
        json={"title": "真实双流支付校验", "external_id": "TC-DUAL-001"},
    ).json()["id"]

    ws = tmp_path / "dual_ws"
    ws.mkdir()
    (ws / "test_dual_pay.py").write_text(
        "import allure\n\n"
        "@allure.label('case_key', 'TC-DUAL-001')\n"
        "def test_pay_dual_format():\n"
        "    assert 1 + 1 == 2\n",
        encoding="utf-8",
    )
    lp_id = client.post(f"/api/v1/projects/{pid}/local-projects", headers=h, json={"name": "dual-ws", "root_path": str(ws)}).json()["id"]
    pipe_id = client.post(
        f"/api/v1/projects/{pid}/pipelines",
        headers=h,
        json={
            "name": "真实双流对账流水线",
            "local_project_id": lp_id,
            "definition_format": "json",
            "definition_json": {
                "steps": [{
                    "id": "pytest_dual",
                    "name": "运行 pytest 双流",
                    "command": [sys.executable, "-m", "pytest", "test_dual_pay.py", "--junitxml=junit.xml", "--alluredir=allure-results"],
                    "junit_xml_paths": ["junit.xml"],
                    "allure_results_dir": "allure-results",
                }]
            },
        },
    ).json()["id"]
    client.post(f"/api/v1/projects/{pid}/pipelines/{pipe_id}/publish", headers=h, json={"change_note": "v1"})

    prun = client.post(f"/api/v1/projects/{pid}/pipelines/{pipe_id}/trigger", headers=h, json={}).json()
    done = wait_pipeline_run(client, h, pid, prun["id"])
    assert done["status"] == "succeeded", done
    trun = client.get(f"/api/v1/projects/{pid}/test-runs/{done['test_run_id']}", headers=h).json()
    assert trun["total_count"] == 1 and trun["passed_count"] == 1
    recon = done["canonical_summary_json"].get("reconciliation") or {}
    assert recon.get("logical_count") == 1 and recon.get("attempt_count") == 1 and recon.get("matched_count") == 1

    # 确认 Allure 的 case_key 标签未被 JUnit 覆盖丢失，已自动建立用例绑定
    links = client.get(f"/api/v1/projects/{pid}/test-cases/{case_id}/execution-links", headers=h).json()
    assert len(links) == 1 and links[0]["asset_type"] == "automation_test"


def test_reconciler_2000_logical_2200_attempts_shards_conflicts_and_malformed_inputs(tmp_path: Path) -> None:
    """覆盖 C4 全量夹具：2000 逻辑/2200 尝试双格式去重、同名称不同参数/分片隔离、状态冲突阻断通过、畸形文件诊断。"""
    attempts: list[ParsedAttempt] = []
    for i in range(2000):
        mod = f"tests.test_suite_{i % 20}"
        fn = f"test_case_{i}"
        has_param = i % 2 == 0
        has_retry = i % 10 == 0
        allure_params = [{"name": "region", "value": "'cn'"}] if has_param else []
        junit_name = f"{fn}[cn]" if has_param else fn

        # Allure 尝试（每 10 个含 1 次失败重试 + 1 次通过）
        if has_retry:
            attempts.append(attempt_from_allure({
                "uuid": f"a-{i}-0", "fullName": f"{mod}#{fn}", "name": junit_name,
                "status": "failed", "start": 1000 + i, "stop": 1005 + i,
                "parameters": allure_params, "labels": [{"name": "framework", "value": "pytest"}],
            }, f"a-{i}-0", step_key="run"))
        attempts.append(attempt_from_allure({
            "uuid": f"a-{i}-1", "fullName": f"{mod}#{fn}", "name": junit_name,
            "status": "passed", "start": 2000 + i, "stop": 2005 + i,
            "parameters": allure_params,
            "labels": [{"name": "framework", "value": "pytest"}, {"name": "case_key", "value": f"TC-{i}"}],
        }, f"a-{i}-1", step_key="run"))

        # JUnit 同等输出
        if has_retry:
            attempts.append(attempt_from_junit(
                classname=mod, name=junit_name, status="failed", duration_ms=5, message="retry",
                file="t.py", order=i * 2, case_keys=[], step_key="run",
            ))
        attempts.append(attempt_from_junit(
            classname=mod, name=junit_name, status="passed", duration_ms=5, message="",
            file="t.py", order=i * 2 + 1, case_keys=[], step_key="run",
        ))

    res = reconcile_attempts(attempts)
    assert res.logical_count == 2000 and res.attempt_count == 2200
    assert res.matched_count == 2000 and res.conflict_count == 0
    assert res.unmatched_allure_count == 0 and res.unmatched_junit_count == 0

    # 不同参数与不同分片保持独立身份
    shard_attempts = [
        attempt_from_allure({"uuid": "s1", "fullName": "tests.m#test_x", "name": "test_x", "status": "passed", "start": 1, "stop": 2}, "s1", step_key="s", shard_id="shard-1"),
        attempt_from_allure({"uuid": "s2", "fullName": "tests.m#test_x", "name": "test_x", "status": "passed", "start": 3, "stop": 4}, "s2", step_key="s", shard_id="shard-2"),
    ]
    shard_res = reconcile_attempts(shard_attempts)
    assert shard_res.logical_count == 2 and shard_res.attempt_count == 2

    # 状态冲突：Allure=passed vs JUnit=failed → 必须产出冲突诊断与 reconciliation_conflict=True
    conflict_attempts = [
        attempt_from_allure({"uuid": "c1", "fullName": "tests.m#test_conflict", "name": "test_conflict", "status": "passed", "start": 10, "stop": 20}, "c1", step_key="st"),
        attempt_from_junit(classname="tests.m", name="test_conflict", status="failed", duration_ms=10, message="assertion error", file="m.py", order=0, case_keys=[], step_key="st"),
    ]
    conf = reconcile_attempts(conflict_attempts)
    assert conf.logical_count == 1 and conf.conflict_count == 1
    assert conf.attempts[-1].reconciliation_conflict is True
    assert any(d["kind"] == "status_conflict" for d in conf.diagnostics)

    # 畸形 XML / 损坏 JSON 产出诊断且绝不伪造结果
    bad_xml = tmp_path / "broken.xml"
    bad_xml.write_text("<testsuite><unclosed>", encoding="utf-8")
    bad_dir = tmp_path / "bad_allure"
    bad_dir.mkdir()
    (bad_dir / "1-result.json").write_text("{not valid json", encoding="utf-8")
    diags: list[dict] = []
    assert parse_junit_xml_file(bad_xml, step_key="s", diagnostics=diags) == []
    assert parse_allure_results_dir(bad_dir, step_key="s", diagnostics=diags) == []
    assert {d["kind"] for d in diags} == {"malformed_junit", "malformed_allure"}
