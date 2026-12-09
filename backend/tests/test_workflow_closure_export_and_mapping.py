"""B0 历史计划只读导出与 B3 原生 XLSX 便携业务键关联映射验收测试。"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config import settings
from tests.conftest import create_admin_and_login

REPO_ROOT = Path(__file__).resolve().parents[2]


def _setup_project(client: TestClient, slug: str, key: str) -> tuple[dict[str, str], int]:
    _, tok = create_admin_and_login(client, f"u_{slug}", f"{slug}@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org = client.post("/api/v1/organizations", headers=h, json={"name": f"组织-{slug}", "slug": slug}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org, "name": f"项目-{slug}", "key": key}).json()["id"]
    return h, pid


def test_native_xlsx_portable_requirement_and_point_mapping(client: TestClient) -> None:
    h, pid_a = _setup_project(client, "xlsx-map-a", "XMAPA")
    req_a = client.post(
        f"/api/v1/projects/{pid_a}/test-requirements", headers=h,
        json={"code": "REQ-ORDER-01", "title": "订单支付主流程"},
    ).json()
    pt_a = client.post(
        f"/api/v1/projects/{pid_a}/test-points", headers=h,
        json={"title": "余额充足支付成功", "requirement_id": req_a["id"]},
    ).json()
    suite_a = client.post(f"/api/v1/projects/{pid_a}/test-suites", headers=h, json={"name": "支付模块"}).json()
    case_a = client.post(
        f"/api/v1/projects/{pid_a}/test-cases", headers=h,
        json={
            "title": "余额充足下单支付",
            "external_id": "TC-PAY-001",
            "suite_id": suite_a["id"],
            "requirement_id": req_a["id"],
            "test_point_id": pt_a["id"],
            "steps": [{"action": "提交订单", "expected": "返回订单号", "data_ref": "order_ok"}],
            "expected_result": "支付成功",
        },
    ).json()
    client.post(
        f"/api/v1/projects/{pid_a}/test-cases/{case_a['id']}/review", headers=h,
        json={"review_status": "approved", "comment": "审批通过"},
    )

    exp = client.get(f"/api/v1/projects/{pid_a}/test-cases/export", headers=h, params={"file_format": "xlsx"})
    assert exp.status_code == 200
    xlsx_bytes = exp.content

    # 在另一项目中：仅存在同名需求但缺少测试点，且审批态绝不自动恢复为 approved
    org_id = client.get(f"/api/v1/projects/{pid_a}", headers=h).json()["organization_id"]
    pid_b = client.post(
        "/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "项目B", "key": "XMAPB"}
    ).json()["id"]
    req_b = client.post(
        f"/api/v1/projects/{pid_b}/test-requirements", headers=h,
        json={"code": "REQ-ORDER-01", "title": "订单支付主流程"},
    ).json()

    preview = client.post(
        f"/api/v1/projects/{pid_b}/test-cases/import/preview", headers=h,
        files={"file": ("cases.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"duplicate_strategy": "create_new"},
    )
    assert preview.status_code == 200, preview.text
    pbody = preview.json()
    assert pbody["is_native_format"] is True
    row = pbody["items"][0]
    assert row["requirement_key"] in {"REQ-ORDER-01", "订单支付主流程"}
    assert row["mapped_requirement_id"] == req_b["id"]
    assert row["mapped_test_point_id"] is None
    assert any("余额充足支付成功" in w for w in row["warnings"])

    confirmed = client.post(
        f"/api/v1/projects/{pid_b}/test-cases/import/confirm", headers=h,
        files={"file": ("cases.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"duplicate_strategy": "create_new", "preview_digest": pbody["preview_digest"]},
    )
    assert confirmed.status_code == 200, confirmed.text
    imported_id = confirmed.json()["created_case_ids"][0]
    imported = client.get(f"/api/v1/projects/{pid_b}/test-cases/{imported_id}", headers=h).json()
    assert imported["requirement_id"] == req_b["id"]
    assert imported["test_point_id"] is None
    assert imported["review_status"] == "draft"
    assert imported["steps"][0]["data_ref"] == "order_ok"


def test_legacy_test_plan_export_script_readonly_snapshot(client: TestClient) -> None:
    _setup_project(client, "legacy-exp", "LEGEXP")
    spec = importlib.util.spec_from_file_location("export_legacy_test_plans", REPO_ROOT / "scripts" / "export_legacy_test_plans.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    snap = mod.export_legacy_plans(settings.DATABASE_URL, include_mapping_preview=True)
    assert "exported_at" in snap and "counts" in snap and "checksums" in snap
    assert len(snap["checksums"]["test_plans_sha256"]) == 64
    assert "mapping_preview" in snap and "candidate_execution_sets" in snap["mapping_preview"]
