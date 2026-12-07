"""代码优先结果导入验收：2000 个逻辑测试含重试与参数、重放去重、显式 case_key 映射、改名对账与覆盖口径。"""
from __future__ import annotations

import io
import json
import time
import zipfile

from fastapi.testclient import TestClient

from tests.conftest import create_admin_and_login


def _project(client: TestClient) -> tuple[dict[str, str], int]:
    _, tok = create_admin_and_login(client, "ingest_own", "ingest_own@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org = client.post("/api/v1/organizations", headers=h, json={"name": "导入部", "slug": "ingest-org"}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org, "name": "导入项目", "key": "INGEST"}).json()["id"]
    return h, pid


def _allure_zip(n_logical: int, *, retry_every: int = 10, labels: dict[int, str] | None = None, rename: bool = False) -> bytes:
    """构造 allure-results：每个逻辑测试 1 份结果，每 retry_every 个额外 1 次失败重试；偶数编号带参数。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i in range(n_logical):
            name = f"test_order_{i}{'_v2' if rename and i == 0 else ''}"
            base = {"fullName": f"tests.test_orders#{name}", "name": name,
                    "labels": [{"name": "framework", "value": "pytest"}, {"name": "package", "value": "tests.test_orders"}],
                    "parameters": [{"name": "region", "value": "cn"}] if i % 2 == 0 else []}
            if labels and i in labels:
                base["labels"].append({"name": "case_key", "value": labels[i]})
            attempts = [("failed", 1000), ("passed", 2000)] if i % retry_every == 0 else [("passed", 2000)]
            for j, (status, start) in enumerate(attempts):
                zf.writestr(f"{i}-{j}-result.json", json.dumps({**base, "uuid": f"u-{i}-{j}-{rename}", "status": status,
                                                               "start": start + i, "stop": start + i + 5}))
    return buf.getvalue()


def _ingest(client: TestClient, h: dict, pid: int, payload: bytes, run_identity: str, name: str = "allure-results.zip") -> dict:
    resp = client.post(f"/api/v1/projects/{pid}/automation-tests/ingest", headers=h,
                       files={"file": (name, payload, "application/zip")},
                       data={"source_key": "repo:codeup/orders", "run_identity": run_identity, "git_sha": "abc123", "branch": "main"})
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_two_thousand_logical_tests_with_retries_and_replay(client: TestClient) -> None:
    h, pid = _project(client)
    payload = _allure_zip(2000)
    began = time.monotonic()
    first = _ingest(client, h, pid, payload, "build-1")
    elapsed = time.monotonic() - began
    assert first["logical_count"] == 2000 and first["attempt_count"] == 2200 and first["created_asset_count"] == 2000
    run = client.get(f"/api/v1/projects/{pid}/test-runs/{first['run_id']}", headers=h).json()
    # 逻辑总数只计最终结论：200 个先失败后通过的测试计为通过，不重复计入失败
    assert run["total_count"] == 2000 and run["passed_count"] == 2000 and run["failed_count"] == 0
    assert run["summary_json"]["attempt_count"] == 2200
    replay = _ingest(client, h, pid, payload, "build-1")
    assert replay["deduplicated"] is True and replay["run_id"] == first["run_id"]
    second = _ingest(client, h, pid, payload, "build-2")
    assert second["created_asset_count"] == 0 and second["run_id"] != first["run_id"]
    listing = client.get(f"/api/v1/projects/{pid}/automation-tests", headers=h, params={"page_size": 1}).json()
    assert listing["total"] == 2000
    assert elapsed < 60, f"2000 逻辑测试导入耗时 {elapsed:.1f}s"


def test_explicit_case_key_mapping_alias_and_coverage(client: TestClient) -> None:
    h, pid = _project(client)
    order = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "下单", "external_id": "TC-ORDER-001"}).json()["id"]
    refund = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "退款"}).json()["id"]
    client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json={"title": "无证据"})
    labels = {0: "TC-ORDER-001", 1: "TC-ORDER-001", 2: f"TC-{refund}", 3: "TC-MISSING-9"}
    out = _ingest(client, h, pid, _allure_zip(5, labels=labels), "b1")
    assert out["mapped_case_links"] == 3
    assert [u["case_key"] for u in out["unresolved"]] == ["TC-MISSING-9"]
    links = client.get(f"/api/v1/projects/{pid}/test-cases/{order}/execution-links", headers=h).json()
    assert len(links) == 2 and {lk["provenance"] for lk in links} == {"label"}
    # C5 规则：标签自动建立的绑定默认 coverage_role='partial'，人工显式审核提升前不直接判为 passed
    assert {lk["coverage_role"] for lk in links} == {"partial"}
    assert client.get(f"/api/v1/projects/{pid}/test-cases/{order}/execution-history", headers=h).json()["derived_status"] == "partial_evidence"
    assert client.get(f"/api/v1/projects/{pid}/test-cases/{refund}/execution-history", headers=h).json()["derived_status"] == "partial_evidence"
    # 人工批量审核将 order 的标签绑定显式提升为 full，refund 仍保持 partial
    promoted = client.post(
        f"/api/v1/projects/{pid}/automation-tests/bulk-review-links",
        headers=h,
        json={"link_ids": [lk["id"] for lk in links], "coverage_role": "full"},
    )
    assert promoted.status_code == 200 and promoted.json()["updated"] == 2
    assert client.get(f"/api/v1/projects/{pid}/test-cases/{refund}/execution-history", headers=h).json()["derived_status"] == "partial_evidence"
    assert client.get(f"/api/v1/projects/{pid}/test-cases/{order}/execution-history", headers=h).json()["derived_status"] == "passed"
    cov = client.get(f"/api/v1/projects/{pid}/test-coverage/execution", headers=h).json()
    assert cov["total_cases"] == 3 and cov["executed_cases"] == 2 and cov["verified_pass_cases"] == 1
    assert cov["status_breakdown"] == {"partial_evidence": 1, "passed": 1}
    # 改名：新身份不会自动继承绑定，需显式对账；旧身份保留历史并标记 renamed
    renamed = _ingest(client, h, pid, _allure_zip(1, rename=True), "b2")
    assert renamed["created_asset_count"] == 1
    tests = client.get(f"/api/v1/projects/{pid}/automation-tests", headers=h, params={"keyword": "test_order_0"}).json()["items"]
    old = next(t for t in tests if t["canonical_key"].endswith("#test_order_0"))
    new = next(t for t in tests if t["canonical_key"].endswith("_v2"))
    aliased = client.post(f"/api/v1/projects/{pid}/automation-tests/{old['id']}/alias", headers=h, json={"target_id": new["id"]}).json()
    assert aliased["status"] == "renamed" and aliased["alias_of_id"] == new["id"]
    moved = client.get(f"/api/v1/projects/{pid}/automation-tests", headers=h, params={"keyword": "_v2"}).json()["items"][0]
    assert moved["linked_case_ids"] == [order]


def test_junit_parameters_and_empty_or_invalid_uploads(client: TestClient) -> None:
    h, pid = _project(client)
    xml = (b'<testsuite><testcase classname="tests.test_pay" name="test_refund[cn]" time="0.1"/>'
           b'<testcase classname="tests.test_pay" name="test_refund[us]" time="0.1"><failure message="boom"/></testcase>'
           b'<testcase classname="tests.test_pay" name="test_refund[us]" time="0.1"/></testsuite>')
    out = _ingest(client, h, pid, xml, "j1", name="junit.xml")
    assert out["logical_count"] == 2 and out["attempt_count"] == 3
    items = client.get(f"/api/v1/projects/{pid}/automation-tests", headers=h).json()["items"]
    assert {(i["canonical_key"], i["parameter_key"]) for i in items} == {("tests.test_pay::test_refund", "cn"), ("tests.test_pay::test_refund", "us")}
    bad = client.post(f"/api/v1/projects/{pid}/automation-tests/ingest", headers=h, files={"file": ("x.txt", b"x")},
                      data={"source_key": "s", "run_identity": "r"})
    assert bad.status_code == 422
