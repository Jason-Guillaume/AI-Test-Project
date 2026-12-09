"""E6 后端验收测试：流水线运行历史、Allure 报告版本与通知投递记录的完整服务端分页、筛选与边界验证。"""
from __future__ import annotations

import io
import tempfile
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.automation.models import PipelineRun
from app.modules.execution.service import ExecutionService
from app.modules.notifications.models import NotificationDelivery
from app.modules.reports.models import AllureReportVersion, PublicReport, Report
from tests.conftest import create_admin_and_login, register_and_login


def _make_allure_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("index.html", "<html><body>Allure</body></html>")
        zf.writestr("app.js", "console.log('allure');")
        zf.writestr("widgets/summary.json", '{"statistic":{"passed":1,"total":1}}')
    return buf.getvalue()


def _setup_project(client: TestClient, tmpdir: str) -> tuple[dict[str, str], int, int, int, int, int]:
    uid, token = create_admin_and_login(client, "e6_owner", "e6_owner@example.com")
    h = {"Authorization": f"Bearer {token}"}
    org_id = client.post("/api/v1/organizations", headers=h, json={"name": "E6组织", "slug": "e6-org"}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "E6分页", "key": "E6PAGE"}).json()["id"]
    lp_id = client.post(f"/api/v1/projects/{pid}/local-projects", headers=h, json={"name": "ws", "root_path": str(Path(tmpdir).resolve())}).json()["id"]
    pipe1 = client.post(f"/api/v1/projects/{pid}/pipelines", headers=h, json={
        "name": "主干流水线", "local_project_id": lp_id, "definition_format": "yaml", "definition_yaml": "steps:\n  - id: s1\n    command: echo ok\n",
    }).json()["id"]
    pipe2 = client.post(f"/api/v1/projects/{pid}/pipelines", headers=h, json={
        "name": "回归流水线", "local_project_id": lp_id, "definition_format": "yaml", "definition_yaml": "steps:\n  - id: s1\n    command: echo ok\n",
    }).json()["id"]
    return h, org_id, pid, uid, pipe1, pipe2


def test_pipeline_runs_and_deliveries_server_paging_51_and_2000_boundaries(client: TestClient) -> None:
    with tempfile.TemporaryDirectory(prefix="atp_e6_") as tmpdir:
        h, org_id, pid, uid, pipe1, pipe2 = _setup_project(client, tmpdir)
        base_dt = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
        with SessionLocal() as db:
            job = ExecutionService.create_job(db, org_id=org_id, project_id=pid, job_type="pipeline", user_id=uid, payload={})
            trun = ExecutionService.create_run(db, org_id=org_id, project_id=pid, run_type="pipeline", name="base", user_id=uid, job_id=job.id)
            db.flush()

            # 51 条 PipelineRun（含相同时间戳检验 id DESC 稳定排序，及字面 %/_ 分支名）
            runs: list[PipelineRun] = []
            for i in range(51):
                is_special = i == 0
                runs.append(
                    PipelineRun(
                        project_id=pid,
                        pipeline_id=pipe1 if i < 40 else pipe2,
                        job_id=job.id,
                        test_run_id=trun.id,
                        version_number=1,
                        trigger_source="manual",
                        branch="feat/100%_match" if is_special else ("feat/1000Xmatch" if i == 1 else f"main-{i}"),
                        status="failed" if i % 5 == 0 else "succeeded",
                        error_message="boom" if i % 5 == 0 else "",
                        created_at=base_dt if i < 5 else base_dt + timedelta(minutes=i),
                    )
                )
            db.add_all(runs)

            # 2,000 条 NotificationDelivery 验证大规模分页与字面 %/_ 搜索
            deliveries = [
                NotificationDelivery(
                    project_id=pid,
                    event_type="defect_shared" if i % 4 == 0 else "job_failed",
                    payload_preview="alert 100%_literal" if i == 10 else ("alert 1000Xliteral" if i == 11 else f"msg-{i}"),
                    status="failed" if i % 3 == 0 else "sent",
                    created_at=base_dt + timedelta(seconds=i),
                )
                for i in range(2000)
            ]
            db.add_all(deliveries)
            db.commit()

        # 51 条流水线运行分页边界：20 + 20 + 11
        r_url = f"/api/v1/projects/{pid}/pipeline-runs/paged"
        p1 = client.get(r_url, headers=h, params={"page": 1, "page_size": 20}).json()
        p2 = client.get(r_url, headers=h, params={"page": 2, "page_size": 20}).json()
        p3 = client.get(r_url, headers=h, params={"page": 3, "page_size": 20}).json()
        assert p1["total"] == 51 and len(p1["items"]) == 20 and len(p2["items"]) == 20 and len(p3["items"]) == 11
        ids1 = {x["id"] for x in p1["items"]}
        ids2 = {x["id"] for x in p2["items"]}
        ids3 = {x["id"] for x in p3["items"]}
        assert ids1.isdisjoint(ids2) and ids2.isdisjoint(ids3) and ids1.isdisjoint(ids3)
        # 末页同时间戳按 id DESC 稳定降序
        assert p3["items"][-2]["id"] > p3["items"][-1]["id"]

        # pipeline_id / status / date_from / date_to / keyword(%_) 筛选
        by_pipe2 = client.get(r_url, headers=h, params={"pipeline_id": pipe2, "page": 1, "page_size": 20}).json()
        assert by_pipe2["total"] == 11
        by_failed = client.get(r_url, headers=h, params={"status": "failed", "page": 1, "page_size": 50}).json()
        assert by_failed["total"] == 11
        by_kw = client.get(r_url, headers=h, params={"keyword": "100%_match"}).json()
        assert by_kw["total"] == 1 and by_kw["items"][0]["branch"] == "feat/100%_match"
        by_date = client.get(r_url, headers=h, params={"date_from": "2026-12-01", "date_to": "2026-12-01", "page_size": 100}).json()
        assert by_date["total"] == 51

        # 2,000 条通知投递分页边界
        d_url = f"/api/v1/projects/{pid}/notification-deliveries/paged"
        d_p1 = client.get(d_url, headers=h, params={"page": 1, "page_size": 100}).json()
        d_p20 = client.get(d_url, headers=h, params={"page": 20, "page_size": 100}).json()
        d_p21 = client.get(d_url, headers=h, params={"page": 21, "page_size": 100}).json()
        assert d_p1["total"] == 2000 and len(d_p1["items"]) == 100 and len(d_p20["items"]) == 100 and len(d_p21["items"]) == 0
        assert d_p1["items"][0]["id"] > d_p20["items"][-1]["id"]
        d_kw = client.get(d_url, headers=h, params={"keyword": "100%_literal"}).json()
        assert d_kw["total"] == 1 and d_kw["items"][0]["payload_preview"] == "alert 100%_literal"


def test_allure_reports_server_paging_101_old_report_access_and_rbac(client: TestClient) -> None:
    with tempfile.TemporaryDirectory(prefix="atp_e6_allure_") as tmpdir:
        h, org_id, pid, uid, _, _ = _setup_project(client, tmpdir)
        zip_bytes = _make_allure_zip()
        # 上传 1 份真实静态 Allure 报告（最旧的旧报告 #1）并生成分享链接
        rep = Report(project_id=pid, report_type="local_pipeline", title="100%_old_allure", summary_json={}, created_by=uid)
        with SessionLocal() as db:
            db.add(rep)
            db.flush()
            rep_id = rep.id
            db.commit()
        up = client.post(
            f"/api/v1/projects/{pid}/allure-reports/upload",
            headers=h,
            files={"file": ("allure.zip", zip_bytes, "application/zip")},
            data={"source_type": "allure_static_bundle", "report_id": str(rep_id)},
        )
        assert up.status_code == 201, up.text
        oldest_ver_id = up.json()["id"]
        share = client.post(f"/api/v1/projects/{pid}/reports/{rep_id}/share", headers=h, json={"expires_hours": 72})
        assert share.status_code == 201
        share_token = share.json()["share_token"]

        # 补齐至 101 条 Allure 版本记录（模拟超过旧 100 上限）
        base_dt = datetime(2026, 12, 2, 0, 0, tzinfo=UTC)
        with SessionLocal() as db:
            oldest = db.get(AllureReportVersion, oldest_ver_id)
            assert oldest is not None
            oldest.created_at = base_dt - timedelta(hours=1)
            extra_versions = [
                AllureReportVersion(
                    project_id=pid,
                    version_no=i + 2,
                    source_type="allure_results",
                    entry_file="index.html" if i != 50 else "1000Xold_allure.html",
                    summary_json={"total": 1, "passed": 1},
                    size_bytes=128,
                    created_by=uid,
                    created_at=base_dt + timedelta(minutes=i),
                )
                for i in range(100)
            ]
            db.add_all(extra_versions)
            db.commit()

        a_url = f"/api/v1/projects/{pid}/allure-reports/paged"
        p6 = client.get(a_url, headers=h, params={"page": 6, "page_size": 20}).json()
        assert p6["total"] == 101 and len(p6["items"]) == 1
        oldest_item = p6["items"][0]
        assert oldest_item["id"] == oldest_ver_id
        assert oldest_item["report_title"] == "100%_old_allure"
        assert oldest_item["share_token"] == share_token
        assert f"/api/v1/public/reports/{share_token}/allure/{oldest_ver_id}/view/" in (oldest_item["share_url"] or "")

        # 第 101 条最旧真实报告仍可直接在线访问与公开分享访问
        assert client.get(oldest_item["view_url"], headers=h).status_code == 200
        assert client.get(oldest_item["share_url"]).status_code == 200

        # 清理存储时保护存在有效分享链接的旧报告
        clean = client.post(f"/api/v1/projects/{pid}/allure-reports/cleanup", headers=h, json={"keep_latest_versions": 5, "older_than_days": 0}).json()
        assert clean["cleaned_versions"] == 95
        assert client.get(oldest_item["share_url"]).status_code == 200

        # 字面 %/_ 搜索只命中 100%_old_allure
        kw = client.get(a_url, headers=h, params={"keyword": "100%_old"}).json()
        assert kw["total"] == 1 and kw["items"][0]["id"] == oldest_ver_id

        # 跨项目隔离 404 与 viewer 只读允许 200
        _, out_tok = register_and_login(client, "e6_out", "e6_out@example.com")
        h_out = {"Authorization": f"Bearer {out_tok}"}
        assert client.get(f"/api/v1/projects/{pid}/pipeline-runs/paged", headers=h_out).status_code == 404
        assert client.get(a_url, headers=h_out).status_code == 404
        assert client.get(f"/api/v1/projects/{pid}/notification-deliveries/paged", headers=h_out).status_code == 404

        v_uid, v_tok = register_and_login(client, "e6_viewer", "e6_viewer@example.com")
        hv = {"Authorization": f"Bearer {v_tok}"}
        client.post(f"/api/v1/organizations/{org_id}/members", headers=h, json={"user_id": v_uid, "role": "member"})
        client.post(f"/api/v1/projects/{pid}/members", headers=h, json={"user_id": v_uid, "role": "viewer"})
        assert client.get(f"/api/v1/projects/{pid}/pipeline-runs/paged", headers=hv).status_code == 200
        assert client.get(a_url, headers=hv).status_code == 200
        assert client.get(f"/api/v1/projects/{pid}/notification-deliveries/paged", headers=hv).status_code == 200
        # 清理保留报告确保 PublicReport 不影响后续验证
        with SessionLocal() as db:
            pub = db.query(PublicReport).filter(PublicReport.report_id == rep_id).first()
            assert pub is not None
