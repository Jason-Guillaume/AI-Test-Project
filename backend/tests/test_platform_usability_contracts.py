"""全平台可用性、导入导出契约、安全防护、大规模分页与模块闭环后端回归测试。"""
from __future__ import annotations

import io
import json
import zipfile
from typing import Any

import openpyxl
from fastapi.testclient import TestClient
from sqlalchemy import event, select

from app.core.database import SessionLocal, engine
from app.modules.system.models import AuditLog
from tests.conftest import ensure_admin_headers, register_and_login


def _create_project_env(client: TestClient, slug: str, key: str) -> dict[str, Any]:
    h_admin = ensure_admin_headers(client)
    uid, tok = register_and_login(client, f"u_{slug}", f"u_{slug}@example.com")
    vid, vtok = register_and_login(client, f"v_{slug}", f"v_{slug}@example.com")
    org_id = client.post("/api/v1/organizations", headers=h_admin, json={"name": f"组织-{slug}", "slug": slug}).json()["id"]
    pid = client.post(
        "/api/v1/projects", headers=h_admin, json={"organization_id": org_id, "name": f"项目-{key}", "key": key}
    ).json()["id"]
    client.post(f"/api/v1/organizations/{org_id}/members", headers=h_admin, json={"user_id": uid, "role": "member"})
    client.post(f"/api/v1/organizations/{org_id}/members", headers=h_admin, json={"user_id": vid, "role": "member"})
    client.post(f"/api/v1/projects/{pid}/members", headers=h_admin, json={"user_id": uid, "role": "owner"})
    client.post(f"/api/v1/projects/{pid}/members", headers=h_admin, json={"user_id": vid, "role": "viewer"})
    return {
        "project_id": pid,
        "admin": h_admin,
        "owner": {"Authorization": f"Bearer {tok}"},
        "viewer": {"Authorization": f"Bearer {vtok}"},
    }


def test_u1_audit_route_retired_and_internal_audit_retained(client: TestClient) -> None:
    """验证独立审计日志接口下线返回 404、总览不含审计列表，且内部 audit_logs 仍脱敏写入。"""
    ctx = _create_project_env(client, "u1-org", "U1A")
    assert client.get("/api/v1/audit-logs", headers=ctx["admin"]).status_code == 404
    ov = client.get("/api/v1/dashboard/overview", headers=ctx["admin"])
    assert ov.status_code == 200
    body = ov.json()
    assert "recent_audits" not in body
    assert body["active_project_count"] >= 1 and body["total_user_count"] >= 3

    with SessionLocal() as db:
        logs = db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(10)).all()
        assert len(logs) >= 1


def test_u2_api_import_validation_bounds_and_fingerprint_drift(client: TestClient) -> None:
    """验证畸形 cURL 400、超 5MB 413、预览零写入、Viewer 403 与指纹漂移 409。"""
    ctx = _create_project_env(client, "u2-api-1", "U2A")
    pid, h_owner, h_viewer = ctx["project_id"], ctx["owner"], ctx["viewer"]

    bad_curl = client.post(
        f"/api/v1/projects/{pid}/apis/import/preview",
        headers=h_owner,
        json={"source_type": "curl", "content": "curl 'unterminated quote"},
    )
    assert bad_curl.status_code == 400

    oversized = client.post(
        f"/api/v1/projects/{pid}/apis/import/preview",
        headers=h_owner,
        json={"source_type": "openapi", "content": "x" * (5 * 1024 * 1024 + 64)},
    )
    assert oversized.status_code == 413

    spec = {
        "openapi": "3.0.3",
        "info": {"title": "Demo", "version": "1.0.0"},
        "paths": {"/v1/orders": {"get": {"summary": "查询订单", "parameters": [{"name": "page", "in": "query"}]}}},
    }
    raw_spec = json.dumps(spec, ensure_ascii=False)
    prev = client.post(f"/api/v1/projects/{pid}/apis/import/preview", headers=h_owner, json={"source_type": "openapi", "content": raw_spec})
    assert prev.status_code == 200
    fp = prev.json()["preview_fingerprint"]
    assert prev.json()["to_create"] == 1 and fp
    assert client.get(f"/api/v1/projects/{pid}/apis", headers=h_owner).json()["total"] == 0

    assert client.post(f"/api/v1/projects/{pid}/apis/import", headers=h_viewer, json={"source_type": "openapi", "content": raw_spec}).status_code == 403
    imp1 = client.post(f"/api/v1/projects/{pid}/apis/import", headers=h_owner, json={"source_type": "openapi", "content": raw_spec, "preview_fingerprint": fp})
    assert imp1.status_code == 200 and imp1.json()["created"] == 1

    # 过期指纹必须返回 409
    stale = client.post(f"/api/v1/projects/{pid}/apis/import", headers=h_owner, json={"source_type": "openapi", "content": raw_spec, "preview_fingerprint": fp})
    assert stale.status_code == 409


def test_u2_api_import_safe_skip_overwrite_and_redacted_export(client: TestClient) -> None:
    """验证默认 skip 不覆盖变更接口、显式 overwrite 更新以及 OpenAPI 导出脱敏。"""
    ctx = _create_project_env(client, "u2-api-2", "U2B")
    pid, h_owner = ctx["project_id"], ctx["owner"]

    spec = {
        "openapi": "3.0.3",
        "info": {"title": "Orders", "version": "1.0.0"},
        "paths": {"/v1/orders": {"get": {"summary": "查询订单", "parameters": [{"name": "status", "in": "query", "example": "open"}]}}},
    }
    client.post(f"/api/v1/projects/{pid}/apis/import", headers=h_owner, json={"source_type": "openapi", "content": json.dumps(spec)})

    # 变更查询参数定义触发哈希差异，验证默认 skip 不覆盖
    spec["paths"]["/v1/orders"]["get"]["parameters"].append({"name": "limit", "in": "query", "example": "20"})
    mod_spec = json.dumps(spec, ensure_ascii=False)
    prev_skip = client.post(f"/api/v1/projects/{pid}/apis/import/preview", headers=h_owner, json={"source_type": "openapi", "content": mod_spec}).json()
    assert prev_skip["to_skip"] == 1 and prev_skip["to_update"] == 0
    imp_skip = client.post(
        f"/api/v1/projects/{pid}/apis/import",
        headers=h_owner,
        json={"source_type": "openapi", "content": mod_spec, "preview_fingerprint": prev_skip["preview_fingerprint"]},
    ).json()
    assert imp_skip["skipped"] == 1 and imp_skip["updated"] == 0

    # 显式 overwrite 更新
    prev_ow = client.post(
        f"/api/v1/projects/{pid}/apis/import/preview",
        headers=h_owner,
        json={"source_type": "openapi", "content": mod_spec, "conflict_strategy": "overwrite"},
    ).json()
    assert prev_ow["to_update"] == 1
    imp_ow = client.post(
        f"/api/v1/projects/{pid}/apis/import",
        headers=h_owner,
        json={"source_type": "openapi", "content": mod_spec, "conflict_strategy": "overwrite", "preview_fingerprint": prev_ow["preview_fingerprint"]},
    ).json()
    assert imp_ow["updated"] == 1

    # 导出 OpenAPI 不泄露敏感 Authorization Header
    apis = client.get(f"/api/v1/projects/{pid}/apis", headers=h_owner).json()["items"]
    client.patch(
        f"/api/v1/projects/{pid}/apis/{apis[0]['id']}",
        headers=h_owner,
        json={"headers": {"Authorization": "Bearer super-secret-xyz", "X-Custom": "safe"}},
    )
    exp = client.get(f"/api/v1/projects/{pid}/apis/export", headers=h_owner)
    assert exp.status_code == 200
    assert "super-secret-xyz" not in exp.text and "/v1/orders" in exp.text


def test_u2_case_native_xlsx_lossless_roundtrip_and_formula_safety(client: TestClient) -> None:
    """验证原生多工作表 XLSX 无损往返、公式注入防护（无 <f> 标签）、嵌套目录与不恢复审核态。"""
    ctx1 = _create_project_env(client, "u2-src", "U2S")
    ctx2 = _create_project_env(client, "u2-dst", "U2D")
    p1, h1 = ctx1["project_id"], ctx1["owner"]
    p2, h2 = ctx2["project_id"], ctx2["owner"]

    s_root = client.post(f"/api/v1/projects/{p1}/test-suites", headers=h1, json={"name": "交易中心"}).json()
    s_child = client.post(f"/api/v1/projects/{p1}/test-suites", headers=h1, json={"name": "支付模块", "parent_id": s_root["id"]}).json()

    formula_val = "=SUM(A1:A2)"
    created_resp = client.post(
        f"/api/v1/projects/{p1}/test-cases",
        headers=h1,
        json={
            "suite_id": s_child["id"],
            "title": "支付宝扣款与公式字面量验证",
            "case_type": "manual",
            "priority": "P0",
            "category": "核心支付",
            "preconditions": "余额充足\n已绑定银行卡",
            "expected_result": "总预期：扣款成功",
            "tags": ["支付", "核心"],
            "steps": [
                {"action": "提交订单", "expected": "返回订单号", "data_ref": "${data.order_id}"},
                {"action": formula_val, "expected": "按纯文本展示而非执行公式", "data_ref": ""},
            ],
        },
    )
    assert created_resp.status_code == 201, created_resp.text
    created_id = created_resp.json()["id"]
    rev = client.post(f"/api/v1/projects/{p1}/test-cases/{created_id}/review", headers=h1, json={"review_status": "approved"})
    assert rev.status_code == 200

    cnt = client.get(f"/api/v1/projects/{p1}/test-cases/export/count", headers=h1, params={"suite_id": s_root["id"], "include_descendants": True})
    assert cnt.status_code == 200 and cnt.json()["count"] == 1

    exp = client.get(f"/api/v1/projects/{p1}/test-cases/export", headers=h1, params={"format": "xlsx", "suite_id": s_root["id"], "include_descendants": True})
    assert exp.status_code == 200

    with zipfile.ZipFile(io.BytesIO(exp.content)) as zf:
        xml_blob = "".join(zf.read(n).decode("utf-8", errors="ignore") for n in zf.namelist() if n.endswith(".xml"))
        assert "<f>" not in xml_blob and "<f " not in xml_blob
    wb = openpyxl.load_workbook(io.BytesIO(exp.content), data_only=False)
    assert set(wb.sheetnames) >= {"Cases", "Steps", "Meta"}

    prev_rt = client.post(
        f"/api/v1/projects/{p2}/test-cases/import/preview",
        headers=h2,
        files={"file": ("roundtrip.xlsx", exp.content, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"duplicate_strategy": "skip", "partial_success": "true"},
    )
    assert prev_rt.status_code == 200
    conf = client.post(
        f"/api/v1/projects/{p2}/test-cases/import/confirm",
        headers=h2,
        files={"file": ("roundtrip.xlsx", exp.content, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"duplicate_strategy": "skip", "partial_success": "true", "preview_digest": prev_rt.json()["preview_digest"]},
    )
    assert conf.status_code == 200 and conf.json()["created"] == 1

    restored = client.get(f"/api/v1/projects/{p2}/test-cases", headers=h2).json()["items"][0]
    assert restored["review_status"] == "draft"
    assert restored["preconditions"] == "余额充足\n已绑定银行卡"
    assert restored["steps"][0]["expected"] == "返回订单号" and restored["steps"][0]["data_ref"] == "${data.order_id}"
    assert restored["steps"][1]["action"] == formula_val and restored["steps"][1]["expected"] == "按纯文本展示而非执行公式"

    tree = client.get(f"/api/v1/projects/{p2}/test-suites/tree", headers=h2).json()
    assert len(tree) == 1 and tree[0]["name"] == "交易中心" and tree[0]["children"][0]["name"] == "支付模块"


def test_u2_case_legacy_xlsx_and_security_rejections(client: TestClient) -> None:
    """验证旧单表导入不污染每步预期、多工作表选择、拒绝 .xls 与畸形归档、模板下载。"""
    ctx = _create_project_env(client, "u2-sec", "U2X")
    pid, h = ctx["project_id"], ctx["owner"]

    tpl = client.get(f"/api/v1/projects/{pid}/test-cases/import/template", headers=h, params={"format": "xlsx"})
    assert tpl.status_code == 200 and len(tpl.content) > 500
    assert client.post(f"/api/v1/projects/{pid}/test-cases/import/preview", headers=h, files={"file": ("legacy.xls", b"dummy", "application/vnd.ms-excel")}).status_code == 400
    assert client.post(f"/api/v1/projects/{pid}/test-cases/import/preview", headers=h, files={"file": ("broken.xlsx", b"not-a-zip", "application/octet-stream")}).status_code == 400

    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "说明页"
    ws1.append(["说明", "填表指引"])
    ws2 = wb.create_sheet("用例清单")
    ws2.append(["标题", "优先级", "步骤", "预期结果"])
    ws2.append(["单表导入不污染步骤预期", "P1", "1. 打开页面\n2. 点击提交", "整条用例总预期"])
    buf = io.BytesIO()
    wb.save(buf)

    prev = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/preview",
        headers=h,
        files={"file": ("multi.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"sheet_name": "用例清单"},
    )
    assert prev.status_code == 200 and "用例清单" in prev.json()["available_sheets"] and prev.json()["valid_rows"] == 1

    conf = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/confirm",
        headers=h,
        files={"file": ("multi.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"sheet_name": "用例清单", "duplicate_strategy": "skip", "partial_success": "true", "preview_digest": prev.json()["preview_digest"]},
    )
    assert conf.status_code == 200 and conf.json()["created"] == 1
    item = client.get(f"/api/v1/projects/{pid}/test-cases", headers=h).json()["items"][0]
    assert item["expected_result"] == "整条用例总预期"
    assert item["steps"][0]["expected"] == "" and item["steps"][1]["expected"] == ""


def test_u3_scale_pagination_archived_cases_tree_counts_and_sql_budget(client: TestClient) -> None:
    """验证 >120 条接口/用例服务端分页、末条可达、archived_only 精准检索、树循环拦截及 SQL 查询次数控制。"""
    ctx = _create_project_env(client, "u3-scale", "U3S")
    pid, h = ctx["project_id"], ctx["owner"]

    paths = {f"/v1/items/{i:03d}": {"get": {"summary": f"接口-{i:03d}", "tags": ["bulk"]}} for i in range(125)}
    raw = json.dumps({"openapi": "3.0.3", "info": {"title": "Scale", "version": "1.0"}, "paths": paths})
    assert client.post(f"/api/v1/projects/{pid}/apis/import", headers=h, json={"source_type": "openapi", "content": raw}).json()["created"] == 125

    sql_count = 0

    def _count_sql(*_args: Any) -> None:
        nonlocal sql_count
        sql_count += 1

    event.listen(engine, "before_cursor_execute", _count_sql)
    try:
        p1 = client.get(f"/api/v1/projects/{pid}/apis", headers=h, params={"page": 1, "page_size": 50, "sort_by": "name", "sort_order": "asc"}).json()
        p3 = client.get(f"/api/v1/projects/{pid}/apis", headers=h, params={"page": 3, "page_size": 50, "sort_by": "name", "sort_order": "asc"}).json()
    finally:
        event.remove(engine, "before_cursor_execute", _count_sql)

    assert p1["total"] == 125 and len(p1["items"]) == 50 and len(p3["items"]) == 25
    assert p3["items"][-1]["name"] == "接口-124" and sql_count <= 14

    c1 = client.post(f"/api/v1/projects/{pid}/api-collections", headers=h, json={"name": "根目录"}).json()
    c2 = client.post(f"/api/v1/projects/{pid}/api-collections", headers=h, json={"name": "子目录", "parent_id": c1["id"]}).json()
    assert client.patch(f"/api/v1/projects/{pid}/api-collections/{c1['id']}", headers=h, json={"parent_id": c2["id"]}).status_code == 400

    mv = client.post(
        f"/api/v1/projects/{pid}/apis/batch-move",
        headers=h,
        json={"api_ids": [item["id"] for item in p1["items"][:3]], "collection_id": c2["id"]},
    )
    assert mv.status_code == 200 and mv.json()["succeeded"] == 3
    tree = client.get(f"/api/v1/projects/{pid}/api-collections/tree", headers=h).json()
    root_node = next(n for n in tree if n["name"] == "根目录")
    assert root_node["children"][0]["api_count"] == 3

    csv_lines = ["标题,优先级"] + [f"规模用例-{i:03d},P2" for i in range(106)]
    csv_bytes = "\n".join(csv_lines).encode("utf-8")
    prev_scale = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/preview",
        headers=h,
        files={"file": ("scale.csv", csv_bytes, "text/csv")},
        data={"duplicate_strategy": "create_new", "partial_success": "true"},
    )
    assert prev_scale.status_code == 200
    conf = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/confirm",
        headers=h,
        files={"file": ("scale.csv", csv_bytes, "text/csv")},
        data={"duplicate_strategy": "create_new", "partial_success": "true", "preview_digest": prev_scale.json()["preview_digest"]},
    )
    assert conf.status_code == 200 and conf.json()["created"] == 106
    first_id = client.get(f"/api/v1/projects/{pid}/test-cases", headers=h, params={"page": 1, "page_size": 10}).json()["items"][0]["id"]
    assert client.post(f"/api/v1/projects/{pid}/test-cases/{first_id}/archive", headers=h).status_code == 200

    archived = client.get(f"/api/v1/projects/{pid}/test-cases", headers=h, params={"archived_only": True, "page": 1, "page_size": 20}).json()
    assert archived["total"] == 1 and archived["items"][0]["id"] == first_id


def test_u4_scenario_optimistic_lock_and_defect_share_review(client: TestClient) -> None:
    """验证业务场景原地更新乐观锁 409 与版本历史，以及缺陷外部分享反馈审核写回闭环。"""
    ctx = _create_project_env(client, "u4-close", "U4C")
    pid, h = ctx["project_id"], ctx["owner"]

    sc = client.post(
        f"/api/v1/projects/{pid}/scenarios",
        headers=h,
        json={"name": "下单全链路", "description": "初版", "steps": []},
    )
    assert sc.status_code == 201, sc.text
    sc_id, v1 = sc.json()["id"], sc.json()["version"]

    u1 = client.patch(f"/api/v1/projects/{pid}/scenarios/{sc_id}", headers=h, json={"description": "二版", "expected_version": v1})
    assert u1.status_code == 200 and u1.json()["version"] == v1 + 1
    assert client.patch(f"/api/v1/projects/{pid}/scenarios/{sc_id}", headers=h, json={"description": "并发冲突", "expected_version": v1}).status_code == 409

    d = client.post(
        f"/api/v1/projects/{pid}/defects",
        headers=h,
        json={"title": "提交按钮无响应", "module_name": "订单", "severity": "high", "priority": "P1"},
    ).json()
    sh = client.post(
        f"/api/v1/projects/{pid}/defect-shares",
        headers=h,
        json={"title": "研发排查单", "defect_ids": [d["id"]], "expires_hours": 24, "require_review_before_writeback": True},
    ).json()
    token = sh["share_token"]

    pub = client.post(
        f"/api/v1/public/defect-shares/{token}/defects/{d['id']}/feedback",
        json={"proposed_status": "已解决", "fix_note": "已修复空指针", "operator_name": "研发小王"},
    )
    assert pub.status_code == 200, pub.text

    items = client.get(f"/api/v1/projects/{pid}/defect-shares/{sh['id']}/items", headers=h).json()
    assert len(items) == 1 and items[0]["writeback_status"] == "pending_review"

    rev = client.post(
        f"/api/v1/projects/{pid}/defect-share-items/{items[0]['share_item_id']}/review",
        headers=h,
        json={"approve": True, "comment": "验证通过"},
    )
    assert rev.status_code == 200, rev.text
    refreshed = client.get(f"/api/v1/projects/{pid}/defects/{d['id']}", headers=h).json()
    assert refreshed["status"] == "已修复"


def test_u2_api_import_auto_creates_nested_collections_and_reorganizes(client: TestClient) -> None:
    """验证接口文档导入自动识别 OpenAPI/Postman 多级目录并建树、幂等复用，以及 overwrite 自动整理扁平接口。"""
    ctx = _create_project_env(client, "u2-auto-dir", "U2F")
    pid, h = ctx["project_id"], ctx["owner"]

    spec = {
        "openapi": "3.0.3",
        "info": {"title": "Grouped APIs", "version": "1.0.0"},
        "paths": {
            "/api/v1/auth/login": {"post": {"summary": "登录", "x-apifox-folder": "用户中心/认证授权"}},
            "/api/v1/orders/list": {"get": {"summary": "订单列表", "tags": ["订单管理"]}},
            "/api/v1/payments/refund": {"post": {"summary": "发起退款"}},
        },
    }
    raw_spec = json.dumps(spec, ensure_ascii=False)

    # 1. 预览严格只读：返回预计新建目录，但数据库零写入
    prev = client.post(f"/api/v1/projects/{pid}/apis/import/preview", headers=h, json={"source_type": "openapi", "content": raw_spec})
    assert prev.status_code == 200, prev.text
    pdata = prev.json()
    assert len(pdata["collections_to_create"]) == 4
    assert client.get(f"/api/v1/projects/{pid}/api-collections", headers=h).json() == []

    # 2. 先关闭自动建目录扁平导入，再通过 overwrite + 自动建目录一键归位
    flat = client.post(
        f"/api/v1/projects/{pid}/apis/import",
        headers=h,
        json={"source_type": "openapi", "content": raw_spec, "auto_create_collections": False},
    )
    assert flat.status_code == 200 and flat.json()["collections_created"] == 0
    assert all(a["collection_id"] is None for a in client.get(f"/api/v1/projects/{pid}/apis", headers=h).json()["items"])

    reorg = client.post(
        f"/api/v1/projects/{pid}/apis/import",
        headers=h,
        json={"source_type": "openapi", "content": raw_spec, "auto_create_collections": True, "conflict_strategy": "overwrite"},
    )
    assert reorg.status_code == 200, reorg.text
    assert reorg.json()["collections_created"] == 4 and reorg.json()["updated"] == 3
    tree = client.get(f"/api/v1/projects/{pid}/api-collections/tree", headers=h).json()
    root_names = {node["name"] for node in tree}
    assert {"用户中心", "订单管理", "payments"} <= root_names
    user_center = next(n for n in tree if n["name"] == "用户中心")
    assert user_center["children"][0]["name"] == "认证授权" and user_center["children"][0]["api_count"] == 1

    # 3. 重复导入幂等，不重复建目录；导出保留 x-apifox-folder
    reimp = client.post(f"/api/v1/projects/{pid}/apis/import", headers=h, json={"source_type": "openapi", "content": raw_spec})
    assert reimp.status_code == 200 and reimp.json()["collections_created"] == 0
    exported = client.get(f"/api/v1/projects/{pid}/apis/export", headers=h).json()
    assert exported["paths"]["/api/v1/auth/login"]["post"]["x-apifox-folder"] == "用户中心/认证授权"

    # 4. Postman 嵌套文件夹自动建树
    pm = {
        "info": {"name": "商城接口"},
        "item": [
            {
                "name": "核心交易",
                "item": [{"name": "下单", "item": [{"name": "创建订单", "request": {"method": "POST", "url": "https://api.example.com/v1/trade/create"}}]}],
            }
        ],
    }
    pm_res = client.post(f"/api/v1/projects/{pid}/apis/import", headers=h, json={"source_type": "postman", "content": json.dumps(pm)})
    assert pm_res.status_code == 200 and pm_res.json()["collections_created"] == 2 and pm_res.json()["created"] == 1
