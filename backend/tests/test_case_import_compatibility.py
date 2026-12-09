"""测试用例 Excel/CSV 导入通用能力：表头行探测、缺标题放行预览、多列合并映射与多工作表合并导入。"""
from __future__ import annotations

import io
import json

import openpyxl
from fastapi.testclient import TestClient

from app.modules.test_management.services.import_parser_service import build_field_mapping
from app.modules.test_management.services.import_validation_helpers import normalize_import_row
from tests.conftest import create_admin_and_login

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
BIZ_HEADERS = [
    "用例编号", "接口名称", "测试点", "优先级", "建议优先级", "测试类别",
    "前置条件", "方法与路径", "请求数据 / 变更", "执行步骤", "预期结果",
]
MERGE_MAPPING = {
    "用例编号": "external_id",
    "接口名称": "title",
    "测试点": "title",
    "优先级": "",
    "建议优先级": "priority",
    "测试类别": "category",
    "前置条件": "preconditions",
    "方法与路径": "steps",
    "请求数据 / 变更": "steps",
    "执行步骤": "steps",
    "预期结果": "expected_result",
}


def _setup_project(client: TestClient, slug: str, key: str) -> tuple[dict[str, str], int]:
    _, tok = create_admin_and_login(client, f"u_{slug}", f"{slug}@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org = client.post("/api/v1/organizations", headers=h, json={"name": f"组织-{slug}", "slug": slug}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org, "name": f"项目-{slug}", "key": key}).json()["id"]
    return h, pid


def _biz_row(case_id: str, api: str, point: str, suggested: str = "P1") -> list[str]:
    return [
        case_id, api, point, "新增无原级别", suggested, "接口功能",
        "已登录", f"POST /api/{case_id.lower()}", '{"name": "张三"}', "发送请求\n校验响应", "返回 200",
    ]


def _add_biz_sheet(wb: openpyxl.Workbook, name: str, rows: list[list[str]], extra_header: str | None = None) -> None:
    ws = wb.create_sheet(name)
    ws.append([f"{name} 接口测试用例"])
    ws.append(["填写说明：本表由测试团队维护，请勿修改表头；优先级以建议优先级为准，变更需评审。"])
    ws.append([*BIZ_HEADERS, *([extra_header] if extra_header else [])])
    for row in rows:
        ws.append(row)


def _build_workbook(extra_sheet_rows: int = 0) -> bytes:
    wb = openpyxl.Workbook()
    cover = wb.active
    cover.title = "封面"
    cover.append(["问舟接口测试用例"])
    cover.append(["版本", "V1.0"])
    snapshot = wb.create_sheet("审查快照")
    snapshot.append(["检查项", "结论", "责任人"])
    snapshot.append(["覆盖度", "通过", "张三"])
    _add_biz_sheet(wb, "客户资料", [
        _biz_row("TC-001", "编辑客户", "正常请求"),
        _biz_row("TC-002", "新增客户", "正常请求", suggested="P0"),
    ])
    module_rows = [[*_biz_row("TC-101", "生成邀请码", "正常请求"), "邀请/生成"]]
    module_rows += [[*_biz_row(f"TC-B{i}", f"批量接口{i}", "正常请求"), ""] for i in range(extra_sheet_rows)]
    _add_biz_sheet(wb, "邀请码", module_rows, extra_header="功能模块")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _post(client: TestClient, path: str, h: dict[str, str], payload: bytes, data: dict[str, str] | None = None):
    return client.post(path, headers=h, files={"file": ("cases.xlsx", payload, XLSX_MIME)}, data=data or {})


def _auto_bind_with_preview(client: TestClient, pid: int, h: dict[str, str], body: dict):
    prev = client.post(f"/api/v1/projects/{pid}/test-cases/auto-bind-apis/preview", headers=h, json=body)
    if prev.status_code != 200:
        return prev
    return client.post(f"/api/v1/projects/{pid}/test-cases/auto-bind-apis", headers=h, json={**body, "preview_digest": prev.json()["preview_digest"]})


def test_cover_sheet_auto_detects_business_sheet_and_header_row_without_400(client: TestClient) -> None:
    h, pid = _setup_project(client, "imp-cover", "IMPC")
    payload = _build_workbook()
    prev = _post(client, f"/api/v1/projects/{pid}/test-cases/import/preview", h, payload)
    assert prev.status_code == 200, prev.text
    body = prev.json()
    assert body["selected_sheet"] == "客户资料" and body["selected_sheets"] == ["客户资料"]
    assert body["available_sheets"] == ["封面", "审查快照", "客户资料", "邀请码"]
    assert body["header_row"] == 3 and body["detected_headers"] == BIZ_HEADERS
    assert body["sample_values"]["接口名称"] == "编辑客户" and body["sample_values"]["建议优先级"] == "P1"
    # 自动别名不把「接口名称」盲目映射为标题：预览放行并提示缺少标题映射，不刷逐行错误
    assert body["missing_required_fields"] == ["title"]
    assert body["items"] == [] and body["total_rows"] == 0 and body["invalid_rows"] == 0
    assert body["applied_mapping"]["执行步骤"] == "steps" and body["applied_mapping"]["测试类别"] == "category"


def test_non_case_sheet_previews_with_missing_title_but_confirm_rejects(client: TestClient) -> None:
    h, pid = _setup_project(client, "imp-notitle", "IMPN")
    payload = _build_workbook()
    prev = _post(client, f"/api/v1/projects/{pid}/test-cases/import/preview", h, payload, {"sheet_name": "审查快照"})
    assert prev.status_code == 200, prev.text
    assert prev.json()["missing_required_fields"] == ["title"] and prev.json()["selected_sheet"] == "审查快照"
    conf = _post(client, f"/api/v1/projects/{pid}/test-cases/import/confirm", h, payload, {"sheet_name": "审查快照", "preview_digest": prev.json()["preview_digest"]})
    assert conf.status_code == 400 and conf.json()["code"] == "MISSING_TITLE_COLUMN"


def test_manual_header_row_overrides_auto_detection(client: TestClient) -> None:
    h, pid = _setup_project(client, "imp-hdr", "IMPH")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "自定义"
    ws.append(["列一说明", "列二说明", "列三说明"])
    ws.append(["本表无标准列名"])
    ws.append(["名字", "描述", "级别"])
    ws.append(["自定义表头用例", "按第三行作为表头", "P1"])
    buf = io.BytesIO()
    wb.save(buf)
    url = f"/api/v1/projects/{pid}/test-cases/import/preview"
    auto = _post(client, url, h, buf.getvalue()).json()
    assert auto["header_row"] == 1 and auto["detected_headers"] == ["列一说明", "列二说明", "列三说明"]
    forced = _post(client, url, h, buf.getvalue(), {
        "header_row": "3", "field_mapping": json.dumps({"名字": "title", "级别": "priority"}),
    })
    assert forced.status_code == 200, forced.text
    data = forced.json()
    assert data["header_row"] == 3 and data["detected_headers"] == ["名字", "描述", "级别"]
    assert data["valid_rows"] == 1 and data["items"][0]["row"] == 4 and data["items"][0]["priority"] == "P1"
    assert _post(client, url, h, buf.getvalue(), {"header_row": "51"}).status_code == 422


def test_multi_column_merge_and_explicit_ignore_override(client: TestClient) -> None:
    h, pid = _setup_project(client, "imp-merge", "IMPM")
    payload = _build_workbook()
    prev = _post(client, f"/api/v1/projects/{pid}/test-cases/import/preview", h, payload, {
        "sheet_name": "客户资料", "field_mapping": json.dumps(MERGE_MAPPING, ensure_ascii=False),
    })
    assert prev.status_code == 200, prev.text
    data = prev.json()
    assert data["missing_required_fields"] == [] and "优先级" not in data["applied_mapping"]
    assert data["total_rows"] == 2 and data["valid_rows"] == 2 and data["duplicate_rows"] == 0
    first, second = data["items"]
    assert first["title"] == "编辑客户 - 正常请求" and second["title"] == "新增客户 - 正常请求"
    assert first["priority"] == "P1" and second["priority"] == "P0" and first["category"] == "接口功能"
    actions = [s["action"] for s in first["steps"]]
    assert actions[0] == "[方法与路径] POST /api/tc-001"
    assert '[请求数据 / 变更] {"name": "张三"}' in actions and "[执行步骤] 发送请求" in actions and "校验响应" in actions
    assert first["preconditions"] == "已登录" and first["expected_result"] == "返回 200"


def test_multi_sheet_merge_uses_sheet_as_suite_and_enforces_row_limit(client: TestClient) -> None:
    h, pid = _setup_project(client, "imp-multi", "IMPS")
    payload = _build_workbook()
    form = {
        "sheet_names": json.dumps(["客户资料", "邀请码"], ensure_ascii=False),
        "field_mapping": json.dumps(MERGE_MAPPING, ensure_ascii=False),
    }
    prev = _post(client, f"/api/v1/projects/{pid}/test-cases/import/preview", h, payload, form)
    assert prev.status_code == 200, prev.text
    data = prev.json()
    assert data["selected_sheets"] == ["客户资料", "邀请码"] and data["header_row"] == 3
    assert data["detected_headers"] == [*BIZ_HEADERS, "功能模块"] and data["valid_rows"] == 3
    by_title = {item["title"]: item for item in data["items"]}
    assert by_title["编辑客户 - 正常请求"]["suite_path"] == "客户资料"
    assert by_title["编辑客户 - 正常请求"]["sheet_name"] == "客户资料"
    assert by_title["生成邀请码 - 正常请求"]["suite_path"] == "邀请码/邀请/生成"

    conf = _post(client, f"/api/v1/projects/{pid}/test-cases/import/confirm", h, payload, {**form, "preview_digest": data["preview_digest"]})
    assert conf.status_code == 200, conf.text
    assert conf.json()["created"] == 3 and conf.json()["suites_created"] == 4
    tree = client.get(f"/api/v1/projects/{pid}/test-suites/tree", headers=h).json()
    assert sorted(node["name"] for node in tree) == ["客户资料", "邀请码"]

    flat = _post(client, f"/api/v1/projects/{pid}/test-cases/import/preview", h, payload, {**form, "use_sheet_as_suite": "false"})
    assert {item["suite_path"] for item in flat.json()["items"]} == {"", "邀请/生成"}

    big = _build_workbook(extra_sheet_rows=4999)
    over = _post(client, f"/api/v1/projects/{pid}/test-cases/import/preview", h, big, form)
    assert over.status_code == 400 and over.json()["code"] == "IMPORT_ROW_LIMIT_EXCEEDED"
    bad = _post(client, f"/api/v1/projects/{pid}/test-cases/import/preview", h, payload, {"sheet_names": "{}"})
    assert bad.status_code == 400 and bad.json()["code"] == "INVALID_SHEET_NAMES"


def test_field_mapping_explicit_scalar_beats_alias_and_merge_rules() -> None:
    headers = ["优先级", "建议优先级", "所属模块", "功能模块", "标签", "补充标签", "test_data_json", "自定义数据"]
    applied = build_field_mapping(headers, {"建议优先级": "priority", "补充标签": "tags", "自定义数据": "test_data_json"})
    assert applied == {
        "建议优先级": "priority",
        "所属模块": "suite_path",
        "功能模块": "suite_path",
        "标签": "tags",
        "补充标签": "tags",
        "自定义数据": "test_data_json",
    }
    norm = normalize_import_row(
        {
            "优先级": "P9", "建议优先级": "P1", "所属模块": "交易", "功能模块": "下单",
            "标签": "smoke", "补充标签": "api", "test_data_json": '{"old":1}', "自定义数据": '{"new":2}',
        },
        applied,
    )
    assert norm == {"priority": "P1", "suite_path": "交易/下单", "tags": "smoke,api", "test_data_json": '{"new":2}'}
    assert build_field_mapping(["标题", "优先级"], {"优先级": ""}) == {"标题": "title"}


def test_duplicate_headers_single_alias_cover_and_multisheet_error_sheet_name(client: TestClient) -> None:
    h, pid = _setup_project(client, "imp-edge", "IMPE")
    # 1. 封面含单通用词（功能模块）不劫持默认选表；同表重名列自动消歧不覆盖丢数据
    wb = openpyxl.Workbook()
    toc = wb.active
    toc.title = "目录概览"
    toc.append(["功能模块", "用例数", "负责人"])
    toc.append(["订单", "12", "张三"])
    biz = wb.create_sheet("订单用例")
    biz.append(["标题", "备注", "备注", "优先级"])
    biz.append(["下单校验", "第一列备注", "第二列备注", "P1"])
    biz.append(["非法优先级行", "x", "", "P9"])
    biz2 = wb.create_sheet("支付用例")
    biz2.append(["标题", "优先级"])
    biz2.append(["支付非法行", "P8"])
    buf = io.BytesIO()
    wb.save(buf)

    prev = _post(client, f"/api/v1/projects/{pid}/test-cases/import/preview", h, buf.getvalue())
    assert prev.status_code == 200, prev.text
    p = prev.json()
    assert p["selected_sheet"] == "订单用例"
    assert p["detected_headers"] == ["标题", "备注", "备注 (2)", "优先级"]

    merged = _post(client, f"/api/v1/projects/{pid}/test-cases/import/preview", h, buf.getvalue(), {
        "sheet_name": "订单用例",
        "field_mapping": json.dumps({"备注": "preconditions", "备注 (2)": "preconditions"}, ensure_ascii=False),
    }).json()
    assert merged["items"][0]["preconditions"] == "[备注] 第一列备注\n[备注 (2)] 第二列备注"

    # 2. 多表部分成功导入时，errors 保留 sheet_name 便于精准定位
    ms_form = {"sheet_names": json.dumps(["订单用例", "支付用例"], ensure_ascii=False)}
    ms_prev = _post(client, f"/api/v1/projects/{pid}/test-cases/import/preview", h, buf.getvalue(), ms_form)
    assert ms_prev.status_code == 200, ms_prev.text
    conf = _post(client, f"/api/v1/projects/{pid}/test-cases/import/confirm", h, buf.getvalue(), {
        **ms_form,
        "partial_success": "true",
        "preview_digest": ms_prev.json()["preview_digest"],
    })
    assert conf.status_code == 200, conf.text
    errs = conf.json()["errors"]
    assert {(e["sheet_name"], e["row"]) for e in errs} == {("订单用例", 3), ("支付用例", 2)}

    # 3. CSV 同名表头消歧不重复 key 且不丢前列数据
    csv_bytes = "标题,备注,备注\nCSV去重用例,前列,后列\n".encode("utf-8-sig")
    csv_prev = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/preview",
        headers=h,
        files={"file": ("dup.csv", csv_bytes, "text/csv")},
        data={"field_mapping": json.dumps({"备注": "preconditions", "备注 (2)": "preconditions"}, ensure_ascii=False)},
    )
    assert csv_prev.status_code == 200, csv_prev.text
    cp = csv_prev.json()
    assert cp["detected_headers"] == ["标题", "备注", "备注 (2)"]
    assert cp["items"][0]["preconditions"] == "[备注] 前列\n[备注 (2)] 后列"


def test_natural_external_id_sort_import_auto_bind_and_batch_api_match(client: TestClient) -> None:
    h, pid = _setup_project(client, "imp-apibind", "IMPAPI")
    api_edit = client.post(
        f"/api/v1/projects/{pid}/apis",
        headers=h,
        json={"name": "编辑客户", "method": "POST", "path": "/api/tc-001", "body_type": "json"},
    ).json()
    api_create = client.post(
        f"/api/v1/projects/{pid}/apis",
        headers=h,
        json={"name": "新增客户", "method": "POST", "path": "/api/tc-002", "body_type": "json"},
    ).json()

    # 1. 导入开启 default_case_type=api & auto_bind_api=true：预览显示命中接口，确认自动绑定并归类
    payload = _build_workbook()
    form = {
        "sheet_name": "客户资料",
        "field_mapping": json.dumps(MERGE_MAPPING, ensure_ascii=False),
        "default_case_type": "api",
        "auto_bind_api": "true",
    }
    prev = _post(client, f"/api/v1/projects/{pid}/test-cases/import/preview", h, payload, form)
    assert prev.status_code == 200, prev.text
    p_items = prev.json()["items"]
    assert p_items[0]["case_type"] == "api" and p_items[0]["mapped_api_definition_id"] == api_edit["id"]
    assert "POST /api/tc-001" in p_items[0]["mapped_api_label"]

    conf = _post(client, f"/api/v1/projects/{pid}/test-cases/import/confirm", h, payload, {**form, "preview_digest": prev.json()["preview_digest"]})
    assert conf.status_code == 200 and conf.json()["created"] == 2

    linked_edit = client.get(
        f"/api/v1/projects/{pid}/test-cases",
        headers=h,
        params={"api_definition_id": api_edit["id"]},
    ).json()
    assert linked_edit["total"] == 1 and linked_edit["items"][0]["external_id"] == "TC-001"

    # 2. 自然排序校验（API-008-2 排在 API-008-10 前，空编号始终置后）+ 批量自动绑定与批量改类型
    for ext, title, path in [
        ("API-008-10", "用例10", "POST /api/tc-002"),
        ("API-008-2", "用例2", "POST /api/tc-002"),
        ("API-008-21", "用例21", ""),
        (None, "无编号用例", ""),
    ]:
        resp = client.post(
            f"/api/v1/projects/{pid}/test-cases",
            headers=h,
            json={"external_id": ext, "title": title, "case_type": "manual", "steps": [{"order": 1, "action": path, "expected": ""}]},
        )
        assert resp.status_code == 201, resp.text

    asc = client.get(
        f"/api/v1/projects/{pid}/test-cases",
        headers=h,
        params={"sort_by": "external_id", "sort_order": "asc", "page_size": 20},
    ).json()["items"]
    assert [c["external_id"] for c in asc] == ["API-008-2", "API-008-10", "API-008-21", "TC-001", "TC-002", None]

    desc = client.get(
        f"/api/v1/projects/{pid}/test-cases",
        headers=h,
        params={"sort_by": "external_id", "sort_order": "desc", "page_size": 20},
    ).json()["items"]
    assert [c["external_id"] for c in desc] == ["TC-002", "TC-001", "API-008-21", "API-008-10", "API-008-2", None]

    # 3. 已有未绑定用例按单个接口自动匹配绑定，并自动归类为 api
    auto_res = _auto_bind_with_preview(
        client, pid, h, {"api_definition_id": api_create["id"], "set_case_type_api": True},
    )
    assert auto_res.status_code == 200, auto_res.text
    body = auto_res.json()
    assert body["matched"] == 2 and body["updated"] >= 2

    linked_create = client.get(
        f"/api/v1/projects/{pid}/test-cases",
        headers=h,
        params={"api_definition_id": api_create["id"], "sort_by": "external_id", "sort_order": "asc"},
    ).json()
    assert [c["external_id"] for c in linked_create["items"]] == ["API-008-2", "API-008-10", "TC-002"]
    assert all(c["case_type"] == "api" for c in linked_create["items"])

    # 4. 批量修改类型（batch-update case_type）
    unbound_ids = [c["id"] for c in asc if c["external_id"] in {"API-008-21", None}]
    bu = client.post(
        f"/api/v1/projects/{pid}/test-cases/batch-update",
        headers=h,
        json={"case_ids": unbound_ids, "case_type": "web"},
    )
    assert bu.status_code == 200 and bu.json()["updated"] == 2
    web_cases = client.get(f"/api/v1/projects/{pid}/test-cases", headers=h, params={"case_type": "web"}).json()
    assert web_cases["total"] == 2


def test_api_matcher_edge_cases_overwrite_dedup_sort_and_unlink(client: TestClient) -> None:
    h, pid = _setup_project(client, "imp-apiedge", "IMPAE")
    api_order_get = client.post(
        f"/api/v1/projects/{pid}/apis", headers=h,
        json={"name": "查订单", "method": "GET", "path": "/api/v1/orders/{id}", "body_type": "json"},
    ).json()
    api_users_get = client.post(
        f"/api/v1/projects/{pid}/apis", headers=h,
        json={"name": "用户列表", "method": "GET", "path": "/api/v1/users/list", "body_type": "json"},
    ).json()
    api_other = client.post(
        f"/api/v1/projects/{pid}/apis", headers=h,
        json={"name": "其他接口", "method": "POST", "path": "/api/v1/other", "body_type": "json"},
    ).json()

    # 1. {id} 结尾接口可匹配实例路径与带查询串完整 URL；POST 不降级错绑 GET；多接口步骤判歧义不误绑
    c_param = client.post(
        f"/api/v1/projects/{pid}/test-cases", headers=h,
        json={"external_id": "TC-9999999999", "title": "查订单实例", "steps": [{"order": 1, "action": "访问 https://demo.local:8080/api/v1/orders/42?x=1", "expected": ""}]},
    ).json()
    c_post_only = client.post(
        f"/api/v1/projects/{pid}/test-cases", headers=h,
        json={"external_id": "TC-10000000000", "title": "POST不应错绑GET", "steps": [{"order": 1, "action": "POST /api/v1/users/list", "expected": ""}]},
    ).json()
    c_multi_api = client.post(
        f"/api/v1/projects/{pid}/test-cases", headers=h,
        json={"external_id": "   ", "title": "多接口步骤歧义", "steps": [{"order": 1, "action": "GET /api/v1/orders/1"}, {"order": 2, "action": "POST /api/v1/other"}]},
    ).json()
    c_other_bound = client.post(
        f"/api/v1/projects/{pid}/test-cases", headers=h,
        json={"external_id": "TC-20261208001", "title": "已绑他表用例", "case_type": "manual", "api_definition_id": api_other["id"]},
    ).json()

    # 单接口扫描：全项目索引保留竞争接口，仅匹配无歧义的 c_param；多接口步骤 c_multi_api 判为歧义不误绑，且不篡改已绑 api_other 的用例类型
    r_single = _auto_bind_with_preview(
        client, pid, h, {"api_definition_id": api_order_get["id"], "set_case_type_api": True},
    )
    assert r_single.status_code == 200
    assert r_single.json()["matched"] == 1 and r_single.json()["ambiguous"] == 1
    assert client.get(f"/api/v1/projects/{pid}/test-cases/{c_param['id']}", headers=h).json()["api_definition_id"] == api_order_get["id"]
    assert client.get(f"/api/v1/projects/{pid}/test-cases/{c_multi_api['id']}", headers=h).json()["api_definition_id"] is None
    assert client.get(f"/api/v1/projects/{pid}/test-cases/{c_other_bound['id']}", headers=h).json()["case_type"] == "manual"
    # 全项目扫描：POST /api/v1/users/list 不降级错绑到 GET 接口
    r_all = _auto_bind_with_preview(
        client, pid, h, {"case_ids": [c_post_only["id"]], "set_case_type_api": True},
    )
    assert r_all.status_code == 200 and r_all.json()["matched"] == 0
    assert client.get(f"/api/v1/projects/{pid}/test-cases/{c_post_only['id']}", headers=h).json()["api_definition_id"] is None
    # 多接口步骤在全项目索引下判为歧义不误绑
    c_multi_fresh = client.post(
        f"/api/v1/projects/{pid}/test-cases", headers=h,
        json={"title": "多接口未绑", "steps": [{"order": 1, "action": "GET /api/v1/orders/1"}, {"order": 2, "action": "POST /api/v1/other"}]},
    ).json()
    r_amb = _auto_bind_with_preview(
        client, pid, h, {"case_ids": [c_multi_fresh["id"]]},
    )
    assert r_amb.status_code == 200 and r_amb.json()["ambiguous"] == 1 and r_amb.json()["matched"] == 0
    # 传入不存在接口 ID 应返回 404
    assert _auto_bind_with_preview(client, pid, h, {"api_definition_id": 999999}).status_code == 404

    # 2. 11 位数字与纯空白串自然排序（9999999999 < 10000000000 < 20261208001，纯空白串置后）
    asc = client.get(f"/api/v1/projects/{pid}/test-cases", headers=h, params={"sort_by": "external_id", "sort_order": "asc"}).json()["items"]
    non_empty = [c["external_id"] for c in asc if (c["external_id"] or "").strip()]
    assert non_empty == ["TC-9999999999", "TC-10000000000", "TC-20261208001"]
    assert asc[-1]["id"] in {c_multi_api["id"], c_multi_fresh["id"]}

    # 3. 同文件 duplicate_strategy=overwrite + auto_bind_api=true 不触发唯一约束冲突
    csv_dup = (
        "外部编号,标题,测试步骤\n"
        "DUP-1,同批覆盖用例,GET /api/v1/users/list\n"
        "DUP-1,同批覆盖用例,GET /api/v1/users/list\n"
    ).encode("utf-8-sig")
    dup_data = {"duplicate_strategy": "overwrite", "default_case_type": "api", "auto_bind_api": "true"}
    prev_dup = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/preview", headers=h,
        files={"file": ("dup_api.csv", csv_dup, "text/csv")},
        data=dup_data,
    )
    assert prev_dup.status_code == 200, prev_dup.text
    conf_dup = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/confirm", headers=h,
        files={"file": ("dup_api.csv", csv_dup, "text/csv")},
        data={**dup_data, "preview_digest": prev_dup.json()["preview_digest"]},
    )
    assert conf_dup.status_code == 200, conf_dup.text
    assert conf_dup.json()["created"] == 1 and conf_dup.json()["updated"] == 1
    dup_linked = client.get(f"/api/v1/projects/{pid}/test-cases", headers=h, params={"api_definition_id": api_users_get["id"]}).json()
    assert dup_linked["total"] == 1 and dup_linked["items"][0]["external_id"] == "DUP-1"

    # 3b. 执行摘要返回具体 linked_api；显式 [方法与路径] 主接口行不被后续辅助接口或前置条件干扰
    dup_case_id = dup_linked["items"][0]["id"]
    summary = client.get(
        f"/api/v1/projects/{pid}/case-execution-summary",
        headers=h,
        params={"case_ids": [dup_case_id]},
    ).json()
    assert summary[str(dup_case_id)]["linked_api"]["id"] == api_users_get["id"]
    assert summary[str(dup_case_id)]["linked_api"]["path"] == "/api/v1/users/list"

    c_explicit_primary = client.post(
        f"/api/v1/projects/{pid}/test-cases", headers=h,
        json={
            "title": "正常请求含辅助校验步骤",
            "preconditions": "先调用 POST /api/v1/other 准备数据",
            "steps": [
                {"order": 1, "action": "[方法与路径] GET /api/v1/users/list"},
                {"order": 2, "action": "[执行步骤] 校验完成后再调 GET /api/v1/orders/1 核对"},
            ],
        },
    ).json()
    r_primary = _auto_bind_with_preview(
        client, pid, h, {"case_ids": [c_explicit_primary["id"]], "set_case_type_api": True},
    )
    assert r_primary.status_code == 200 and r_primary.json()["matched"] == 1
    assert client.get(f"/api/v1/projects/{pid}/test-cases/{c_explicit_primary['id']}", headers=h).json()["api_definition_id"] == api_users_get["id"]

    # 4. 解除接口执行绑定后，同步清空 api_definition_id，不再滞留关联用例列表
    links = client.get(f"/api/v1/projects/{pid}/test-cases/{c_param['id']}/execution-links", headers=h).json()
    api_link = next(lk for lk in links if lk["asset_type"] == "api_definition" and lk["asset_id"] == api_order_get["id"])
    assert client.delete(f"/api/v1/projects/{pid}/test-cases/{c_param['id']}/execution-links/{api_link['id']}", headers=h).status_code == 200
    assert client.get(f"/api/v1/projects/{pid}/test-cases/{c_param['id']}", headers=h).json()["api_definition_id"] is None
    still_linked = client.get(f"/api/v1/projects/{pid}/test-cases", headers=h, params={"api_definition_id": api_order_get["id"]}).json()["items"]
    assert all(c["id"] != c_param["id"] for c in still_linked)



