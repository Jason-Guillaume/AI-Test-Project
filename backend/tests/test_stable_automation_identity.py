"""C5 代码自动化稳定标识、并发冲突安全摄入、歧义 case_key 对账与遗留 pipeline:<id> 归并验收测试。"""
from __future__ import annotations

import io
import json
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.database import SessionLocal
from app.modules.automation.models import GitRepository, Pipeline
from app.modules.automation.reporters import parse_junit_xml_file
from app.modules.automation.result_archiver import _persist_test_results
from app.modules.execution.models import TestResult as ExecTestResult
from app.modules.execution.service import ExecutionService
from app.modules.test_management.asset_models import AutomationIngestion, AutomationTest
from tests.conftest import create_admin_and_login


def _setup_project(client: TestClient, suffix: str) -> tuple[dict[str, str], int, int, int]:
    uid, tok = create_admin_and_login(client, f"c5_{suffix}", f"c5_{suffix}@example.com")
    headers = {"Authorization": f"Bearer {tok}"}
    org_id = client.post("/api/v1/organizations", headers=headers, json={"name": f"C5部{suffix}", "slug": f"c5-org-{suffix}"}).json()["id"]
    pid = client.post("/api/v1/projects", headers=headers, json={"organization_id": org_id, "name": f"C5项目{suffix}", "key": f"C5{suffix.upper()}"}).json()["id"]
    return headers, org_id, pid, uid


def _junit_xml(test_name: str = "test_checkout", *, status: str = "passed") -> bytes:
    fail = '<failure message="assert failed"/>' if status == "failed" else ""
    return (
        f'<testsuite name="orders"><testcase classname="tests.test_orders" name="{test_name}" time="0.12">{fail}</testcase></testsuite>'
    ).encode()


def _allure_zip_for_keys(case_keys: list[tuple[str, str]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for idx, (name, ck) in enumerate(case_keys):
            zf.writestr(f"{idx}-result.json", json.dumps({
                "uuid": f"u-{idx}-{name}", "fullName": f"tests.test_map#{name}", "name": name,
                "status": "passed", "start": 1000 + idx, "stop": 1010 + idx,
                "labels": [{"name": "framework", "value": "pytest"}, {"name": "case_key", "value": ck}],
            }))
    return buf.getvalue()


def test_same_repo_two_pipelines_share_identity_and_two_repos_separate(client: TestClient, tmp_path: Path) -> None:
    """同一仓库的 smoke 与 full 流水线共享逻辑资产并累积多次运行；不同仓库同名测试保持独立。"""
    headers, org_id, pid, uid = _setup_project(client, "id1")
    xml_path = tmp_path / "junit.xml"
    xml_path.write_bytes(_junit_xml("test_checkout"))
    parsed_cases = parse_junit_xml_file(xml_path, step_key="pytest")

    with SessionLocal() as db:
        repo_a = GitRepository(project_id=pid, name="orders-a", repo_url="https://example.local/a.git")
        repo_b = GitRepository(project_id=pid, name="orders-b", repo_url="https://example.local/b.git")
        db.add_all([repo_a, repo_b])
        db.flush()
        p_smoke = Pipeline(project_id=pid, repository_id=repo_a.id, name="smoke")
        p_full = Pipeline(project_id=pid, repository_id=repo_a.id, name="full")
        p_other = Pipeline(project_id=pid, repository_id=repo_b.id, name="other")
        db.add_all([p_smoke, p_full, p_other])
        db.flush()

        for idx, (pipe, tag) in enumerate([(p_smoke, "r1"), (p_full, "r2"), (p_other, "r3")], start=1):
            run = ExecutionService.create_run(db, org_id=org_id, project_id=pid, run_type="local_pipeline", user_id=uid, name=f"run-{tag}")
            _persist_test_results(
                db, t_run=run, pipeline_run_id=idx, parsed_cases=parsed_cases,
                pipe=pipe, pipeline_id=pipe.id, git_sha=f"sha-{tag}", branch="main",
            )
        db.commit()
        repo_a_id, repo_b_id = repo_a.id, repo_b.id

    assets = client.get(f"/api/v1/projects/{pid}/automation-tests", headers=headers).json()["items"]
    assert len(assets) == 2
    by_source = {a["source_key"]: a for a in assets}
    assert set(by_source.keys()) == {f"repo:{repo_a_id}", f"repo:{repo_b_id}"}
    assert by_source[f"repo:{repo_a_id}"]["source_repo_id"] == repo_a_id
    assert by_source[f"repo:{repo_a_id}"]["latest_run_id"] is not None

    with SessionLocal() as db:
        repo_a_asset_id = by_source[f"repo:{repo_a_id}"]["id"]
        run_ids = list(db.scalars(select(ExecTestResult.run_id).where(ExecTestResult.automation_test_id == repo_a_asset_id)).all())
        assert len(set(run_ids)) == 2


def test_concurrent_identical_ingestion_and_payload_conflict_amendment(client: TestClient) -> None:
    """并发上传相同批次只落库 1 条台账与 1 次运行且零 500；同标识改载荷默认 409，开启 allow_amendment 递增修订号。"""
    headers, _, pid, _ = _setup_project(client, "conc")
    payload = _junit_xml("test_concurrent_pay")
    barrier = threading.Barrier(4)

    def _worker() -> tuple[int, dict]:
        barrier.wait(timeout=10)
        with TestClient(client.app) as c:
            resp = c.post(
                f"/api/v1/projects/{pid}/automation-tests/ingest", headers=headers,
                files={"file": ("junit.xml", payload, "application/xml")},
                data={"source_key": "repo:orders", "run_identity": "build-conc-1", "git_sha": "abc111"},
            )
            return resp.status_code, resp.json()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: _worker(), range(4)))

    assert all(code == 201 for code, _ in results), results
    run_ids = {body["run_id"] for _, body in results}
    assert len(run_ids) == 1
    assert sum(1 for _, body in results if not body["deduplicated"]) == 1

    with SessionLocal() as db:
        ledger_cnt = db.scalar(select(func.count()).select_from(AutomationIngestion).where(
            AutomationIngestion.project_id == pid, AutomationIngestion.run_identity == "build-conc-1"
        ))
        assert ledger_cnt == 1

    # 同 run_identity 上传不同载荷默认返回 409 INGESTION_PAYLOAD_CONFLICT
    changed = _junit_xml("test_concurrent_pay", status="failed")
    conflict = client.post(
        f"/api/v1/projects/{pid}/automation-tests/ingest", headers=headers,
        files={"file": ("junit.xml", changed, "application/xml")},
        data={"source_key": "repo:orders", "run_identity": "build-conc-1"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "INGESTION_PAYLOAD_CONFLICT"

    # 显式开启 allow_amendment=true 创建修订批次 #1
    amended = client.post(
        f"/api/v1/projects/{pid}/automation-tests/ingest", headers=headers,
        files={"file": ("junit.xml", changed, "application/xml")},
        data={"source_key": "repo:orders", "run_identity": "build-conc-1", "allow_amendment": "true"},
    )
    assert amended.status_code == 201, amended.text
    assert amended.json()["amendment_no"] == 1
    assert amended.json()["deduplicated"] is False


def test_case_key_ambiguity_archived_and_bulk_review(client: TestClient) -> None:
    """重复 external_id、TC-{id} 歧义与归档用例必须进入 unresolved；正常标签绑定默认 partial 并可批量审核提升。"""
    headers, _, pid, _ = _setup_project(client, "amb")
    client.post(f"/api/v1/projects/{pid}/test-cases", headers=headers, json={"title": "重复1", "external_id": "TC-DUP-1"})
    client.post(f"/api/v1/projects/{pid}/test-cases", headers=headers, json={"title": "重复2", "external_id": "TC-DUP-1"})
    target_a = client.post(f"/api/v1/projects/{pid}/test-cases", headers=headers, json={"title": "用例A"}).json()["id"]
    client.post(f"/api/v1/projects/{pid}/test-cases", headers=headers, json={"title": "用例B撞号", "external_id": f"TC-{target_a}"})
    arch_id = client.post(f"/api/v1/projects/{pid}/test-cases", headers=headers, json={"title": "归档用例", "external_id": "TC-ARCH-1"}).json()["id"]
    client.post(f"/api/v1/projects/{pid}/test-cases/{arch_id}/archive", headers=headers)
    ok_id = client.post(f"/api/v1/projects/{pid}/test-cases", headers=headers, json={"title": "正常用例", "external_id": "TC-OK-1"}).json()["id"]

    blob = _allure_zip_for_keys([
        ("test_dup", "TC-DUP-1"),
        ("test_amb", f"TC-{target_a}"),
        ("test_arch", "TC-ARCH-1"),
        ("test_ok", "TC-OK-1"),
    ])
    resp = client.post(
        f"/api/v1/projects/{pid}/automation-tests/ingest", headers=headers,
        files={"file": ("allure.zip", blob, "application/zip")},
        data={"source_key": "repo:map", "run_identity": "b-amb"},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["mapped_case_links"] == 1
    reasons = {u["case_key"]: u["reason"] for u in body["unresolved"]}
    assert reasons == {"TC-DUP-1": "duplicate_external_id", f"TC-{target_a}": "tc_id_ambiguity", "TC-ARCH-1": "archived_case"}

    pending_links = client.get(f"/api/v1/projects/{pid}/automation-tests/label-links", headers=headers).json()
    assert len(pending_links) == 1 and pending_links[0]["case_id"] == ok_id and pending_links[0]["coverage_role"] == "partial"

    reviewed = client.post(
        f"/api/v1/projects/{pid}/automation-tests/bulk-review-links", headers=headers,
        json={"link_ids": [pending_links[0]["link_id"]], "coverage_role": "full", "is_required": True},
    )
    assert reviewed.status_code == 200 and reviewed.json()["updated"] == 1
    hist = client.get(f"/api/v1/projects/{pid}/test-cases/{ok_id}/execution-history", headers=headers).json()
    assert hist["derived_status"] == "passed"


def test_legacy_pipeline_reconcile_dry_run_and_apply(client: TestClient) -> None:
    """遗留 pipeline:<id> 资产支持干跑报告与事务归并（合并已存在目标、重命名独立项、保留无仓库项与历史结果）。"""
    headers, org_id, pid, uid = _setup_project(client, "leg")
    with SessionLocal() as db:
        repo = GitRepository(project_id=pid, name="legacy-repo", repo_url="https://example.local/leg.git")
        db.add(repo)
        db.flush()
        p_bound = Pipeline(project_id=pid, repository_id=repo.id, name="bound-pipe")
        p_unbound = Pipeline(project_id=pid, name="unbound-pipe")
        db.add_all([p_bound, p_unbound])
        db.flush()
        run = ExecutionService.create_run(db, org_id=org_id, project_id=pid, run_type="local_pipeline", user_id=uid, name="hist")
        target = AutomationTest(
            project_id=pid, source_key=f"repo:{repo.id}", source_repo_id=repo.id,
            canonical_key="tests.test_a::test_merge", parameter_key="", framework="junit",
        )
        legacy_merge = AutomationTest(
            project_id=pid, source_key=f"pipeline:{p_bound.id}",
            canonical_key="tests.test_a::test_merge", parameter_key="", framework="junit",
        )
        legacy_rekey = AutomationTest(
            project_id=pid, source_key=f"pipeline:{p_bound.id}",
            canonical_key="tests.test_a::test_only_legacy", parameter_key="", framework="junit",
        )
        legacy_unres = AutomationTest(
            project_id=pid, source_key=f"pipeline:{p_unbound.id}",
            canonical_key="tests.test_a::test_unbound", parameter_key="", framework="junit",
        )
        db.add_all([target, legacy_merge, legacy_rekey, legacy_unres])
        db.flush()
        for a in (legacy_merge, legacy_rekey, legacy_unres):
            db.add(ExecTestResult(run_id=run.id, project_id=pid, case_title=a.canonical_key, status="passed", automation_test_id=a.id, is_final=True))
        db.commit()
        repo_id = repo.id
        merge_id, rekey_id = legacy_merge.id, legacy_rekey.id

    dry = client.post(f"/api/v1/projects/{pid}/automation-tests/reconcile-legacy?dry_run=true", headers=headers).json()
    assert dry["dry_run"] is True and dry["scanned_legacy_assets"] == 3
    assert len(dry["proposed_merges"]) == 1 and len(dry["proposed_rekeys"]) == 1 and len(dry["unresolved"]) == 1
    assert dry["applied_merges"] == 0 and dry["applied_rekeys"] == 0

    applied = client.post(f"/api/v1/projects/{pid}/automation-tests/reconcile-legacy?dry_run=false", headers=headers).json()
    assert applied["dry_run"] is False and applied["applied_merges"] == 1 and applied["applied_rekeys"] == 1
    with SessionLocal() as db:
        m = db.get(AutomationTest, merge_id)
        r = db.get(AutomationTest, rekey_id)
        assert m is not None and m.status == "renamed" and m.alias_of_id is not None
        assert r is not None and r.source_key == f"repo:{repo_id}" and r.source_repo_id == repo_id
        # 历史 TestResult 零丢失
        assert db.scalar(select(func.count()).select_from(ExecTestResult).where(ExecTestResult.project_id == pid)) == 3
