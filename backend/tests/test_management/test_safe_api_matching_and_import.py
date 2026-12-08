"""Track B2 安全接口匹配/双向关联与 Track B3 多工作表导入/便携导出端到端单元测试。"""
from __future__ import annotations

import csv
import io
import json
import zipfile

import openpyxl
from fastapi.testclient import TestClient

from tests.conftest import create_admin_and_login

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _setup_project(client: TestClient, slug: str, key: str) -> tuple[dict[str, str], int, int]:
    _, tok = create_admin_and_login(client, f"u_{slug}", f"{slug}@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org = client.post("/api/v1/organizations", headers=h, json={"name": f"组织-{slug}", "slug": slug}).json()["id"]
    pid = client.post(
        "/api/v1/projects", headers=h, json={"organization_id": org, "name": f"项目-{slug}", "key": key}
    ).json()["id"]
    return h, org, pid


def _create_api(client: TestClient, h: dict[str, str], pid: int, name: str, method: str, path: str) -> dict:
    resp = client.post(
        f"/api/v1/projects/{pid}/apis",
        headers=h,
        json={"name": name, "method": method, "path": path, "body_type": "json"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _create_case(client: TestClient, h: dict[str, str], pid: int, **payload: object) -> dict:
    resp = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_b2_full_index_ambiguity_route_identity_and_prerequisite_isolation(client: TestClient) -> None:
    """验证 B2.1/B2.2：全项目索引防隐藏竞争接口、大小写/尾斜杠保真、字面量优先于参数及登录前置隔离。"""
    h, _, pid = _setup_project(client, "b2-route", "B2RT")
    api_upper = _create_api(client, h, pid, "大写用户", "GET", "/v1/Users")
    api_lower = _create_api(client, h, pid, "小写用户", "GET", "/v1/users")
    api_slash = _create_api(client, h, pid, "带尾斜杠订单", "GET", "/v1/orders/{id}/")
    api_noslash = _create_api(client, h, pid, "无尾斜杠订单", "GET", "/v1/orders/{id}")
    api_lit_num = _create_api(client, h, pid, "固定状态码42", "GET", "/v1/items/42")
    api_param_num = _create_api(client, h, pid, "按ID查条目", "GET", "/v1/items/{id}")
    api_spec = _create_api(client, h, pid, "精确子资源", "GET", "/v1/users/{id}/profile")
    _create_api(client, h, pid, "宽泛参数路由", "GET", "/v1/{resource}/{id}/profile")
    api_login = _create_api(client, h, pid, "登录接口", "POST", "/v1/auth/login")

    c_upper = _create_case(client, h, pid, title="查大写用户", steps=[{"order": 1, "action": "GET /v1/Users"}])
    c_slash = _create_case(client, h, pid, title="带尾斜杠订单", steps=[{"order": 1, "action": "GET /v1/orders/99/"}])
    c_lit42 = _create_case(client, h, pid, title="字面量42", steps=[{"order": 1, "action": "GET /v1/items/42"}])
    c_num99 = _create_case(client, h, pid, title="动态ID99", steps=[{"order": 1, "action": "GET /v1/items/99"}])
    c_spec = _create_case(client, h, pid, title="字面量段优先", steps=[{"order": 1, "action": "GET /v1/users/7/profile"}])
    c_login_pre = _create_case(
        client, h, pid,
        title="GET /v1/users 查询用户列表",
        preconditions="先调用 POST /v1/auth/login 获取 Token",
        steps=[{"order": 1, "action": "发起查询请求"}],
    )
    c_pre_only = _create_case(
        client, h, pid,
        title="仅前置含登录路径",
        preconditions="先调用 POST /v1/auth/login 登录",
        steps=[{"order": 1, "action": "点击页面按钮"}],
    )
    c_amb = _create_case(
        client, h, pid,
        title="跨两个接口步骤",
        steps=[{"order": 1, "action": "GET /v1/Users"}, {"order": 2, "action": "GET /v1/items/42"}],
    )

    prev = client.post(f"/api/v1/projects/{pid}/test-cases/auto-bind-apis/preview", headers=h, json={})
    assert prev.status_code == 200, prev.text
    by_id = {it["case_id"]: it for it in prev.json()["candidates"]}

    assert by_id[c_upper["id"]]["matched_api_definition_id"] == api_upper["id"]
    assert by_id[c_upper["id"]]["match_tier"] == "exact_route"
    assert by_id[c_slash["id"]]["matched_api_definition_id"] == api_slash["id"]
    assert by_id[c_slash["id"]]["match_tier"] == "parameterized_route"
    assert by_id[c_lit42["id"]]["matched_api_definition_id"] == api_lit_num["id"]
    assert by_id[c_lit42["id"]]["match_tier"] == "exact_route"
    assert by_id[c_num99["id"]]["matched_api_definition_id"] == api_param_num["id"]
    assert by_id[c_spec["id"]]["matched_api_definition_id"] == api_spec["id"]
    # 标题目标接口优先于前置条件登录接口
    assert by_id[c_login_pre["id"]]["matched_api_definition_id"] == api_lower["id"]
    assert by_id[c_login_pre["id"]]["evidence_tier"] == "title"
    # 仅前置条件命中登录接口不盲目自动绑定
    assert by_id[c_pre_only["id"]]["matched_api_definition_id"] == api_login["id"]
    assert by_id[c_pre_only["id"]]["evidence_tier"] == "precondition"
    assert by_id[c_pre_only["id"]]["proposed_action"] == "review_precondition_only"
    # 单接口扫描仍保留竞争接口歧义检测，且无尾斜杠订单不误命中带尾斜杠订单
    single_prev = client.post(
        f"/api/v1/projects/{pid}/test-cases/auto-bind-apis/preview",
        headers=h,
        json={"api_definition_id": api_upper["id"]},
    ).json()
    single_map = {it["case_id"]: it for it in single_prev["candidates"]}
    assert single_map[c_amb["id"]]["is_ambiguous"] is True
    assert {c["api_definition_id"] for c in single_map[c_amb["id"]]["competing_candidates"]} == {
        api_upper["id"], api_lit_num["id"]
    }
    noslash_prev = client.post(
        f"/api/v1/projects/{pid}/test-cases/auto-bind-apis/preview",
        headers=h,
        json={"api_definition_id": api_noslash["id"], "case_ids": [c_slash["id"]]},
    ).json()
    assert noslash_prev["candidates"][0]["matched_api_definition_id"] is None


def test_b2_preview_digest_drift_safe_defaults_selective_idempotent_confirm(client: TestClient) -> None:
    """验证 B2.3/B2.4：摘要防漂移 409、默认不覆盖 case_type 与已有绑定、显式选择与幂等确认。"""
    h, _, pid = _setup_project(client, "b2-conf", "B2CF")
    api_a = _create_api(client, h, pid, "订单列表", "GET", "/v1/orders")
    api_b = _create_api(client, h, pid, "创建订单", "POST", "/v1/orders")

    c1 = _create_case(client, h, pid, external_id="ORD-1", title="查订单", case_type="manual", steps=[{"order": 1, "action": "GET /v1/orders"}])
    c2 = _create_case(
        client, h, pid, external_id="ORD-2", title="已绑其他接口", case_type="manual",
        api_definition_id=api_b["id"], steps=[{"order": 1, "action": "GET /v1/orders"}],
    )
    c_amb = _create_case(
        client, h, pid, external_id="ORD-3", title="多接口歧义",
        steps=[{"order": 1, "action": "GET /v1/orders"}, {"order": 2, "action": "POST /v1/orders"}],
    )

    prev = client.post(f"/api/v1/projects/{pid}/test-cases/auto-bind-apis/preview", headers=h, json={}).json()
    digest = prev["preview_digest"]
    assert len(digest) == 64

    # 1. 参数漂移（overwrite_existing 改变）携旧摘要应返 409
    drift_opt = client.post(
        f"/api/v1/projects/{pid}/test-cases/auto-bind-apis",
        headers=h,
        json={"preview_digest": digest, "overwrite_existing": True},
    )
    assert drift_opt.status_code == 409 and drift_opt.json()["code"] == "PREVIEW_DIGEST_MISMATCH"

    # 2. 用例内容变更后携旧摘要应返 409
    client.patch(f"/api/v1/projects/{pid}/test-cases/{c1['id']}", headers=h, json={"title": "查订单-已编辑"})
    drift_data = client.post(
        f"/api/v1/projects/{pid}/test-cases/auto-bind-apis",
        headers=h,
        json={"preview_digest": digest},
    )
    assert drift_data.status_code == 409

    # 3. 重新预览并仅应用选中绑定（含 1 条过期用例与 1 条不存在接口，返回准确计数）
    prev2 = client.post(f"/api/v1/projects/{pid}/test-cases/auto-bind-apis/preview", headers=h, json={}).json()
    digest2 = prev2["preview_digest"]
    conf = client.post(
        f"/api/v1/projects/{pid}/test-cases/auto-bind-apis",
        headers=h,
        json={
            "preview_digest": digest2,
            "selected_bindings": [
                {"case_id": c1["id"], "api_definition_id": api_a["id"]},
                {"case_id": c2["id"], "api_definition_id": api_a["id"]},
                {"case_id": c_amb["id"], "api_definition_id": api_b["id"]},
                {"case_id": 999999, "api_definition_id": api_a["id"]},
                {"case_id": c1["id"], "api_definition_id": 888888},
            ],
        },
    )
    assert conf.status_code == 200, conf.text
    body = conf.json()
    assert body["updated"] == 2 and body["stale"] == 1 and body["unresolved"] == 1 and body["failed"] == 3
    # 默认 set_case_type_api=False：c1 保持 manual；c2 既有绑定受保护不被覆盖；c_amb 被显式解决
    c1_after = client.get(f"/api/v1/projects/{pid}/test-cases/{c1['id']}", headers=h).json()
    c2_after = client.get(f"/api/v1/projects/{pid}/test-cases/{c2['id']}", headers=h).json()
    amb_after = client.get(f"/api/v1/projects/{pid}/test-cases/{c_amb['id']}", headers=h).json()
    assert c1_after["api_definition_id"] == api_a["id"] and c1_after["case_type"] == "manual"
    assert c2_after["api_definition_id"] == api_b["id"]
    assert amb_after["api_definition_id"] == api_b["id"]

    # 4. 再次以相同目标幂等执行，updated == 0 且版本不递增
    prev3 = client.post(f"/api/v1/projects/{pid}/test-cases/auto-bind-apis/preview", headers=h, json={}).json()
    idem = client.post(
        f"/api/v1/projects/{pid}/test-cases/auto-bind-apis",
        headers=h,
        json={"preview_digest": prev3["preview_digest"], "selected_bindings": [{"case_id": c1["id"], "api_definition_id": api_a["id"]}]},
    )
    assert idem.status_code == 200 and idem.json()["updated"] == 0
    assert client.get(f"/api/v1/projects/{pid}/test-cases/{c1['id']}", headers=h).json()["version"] == c1_after["version"]


def test_b2_bidirectional_unbind_and_rebind(client: TestClient) -> None:
    """验证 B2.5：用例侧与接口侧双向查看、主/辅绑定、改绑与解绑。"""
    h, _, pid = _setup_project(client, "b2-bidir", "B2BD")
    api_1 = _create_api(client, h, pid, "旧接口", "GET", "/v1/old")
    api_2 = _create_api(client, h, pid, "新接口", "GET", "/v1/new")
    c1 = _create_case(client, h, pid, title="用例一")
    c2 = _create_case(client, h, pid, title="用例二", api_definition_id=api_1["id"])

    # 用例侧绑定主接口 + 添加辅助接口
    r1 = client.post(
        f"/api/v1/projects/{pid}/test-cases/{c1['id']}/api-links/rebind",
        headers=h,
        json={"api_definition_id": api_1["id"], "make_primary": True},
    )
    assert r1.status_code == 200 and r1.json()["primary_api_definition_id"] == api_1["id"]
    r2 = client.post(
        f"/api/v1/projects/{pid}/test-cases/{c1['id']}/api-links/rebind",
        headers=h,
        json={"api_definition_id": api_2["id"], "make_primary": False},
    )
    assert r2.status_code == 200 and len(r2.json()["links"]) == 2

    # 接口侧列出关联用例，应同时包含主/辅关联
    linked_1 = client.get(f"/api/v1/projects/{pid}/apis/{api_1['id']}/linked-cases", headers=h).json()
    assert {it["case_id"] for it in linked_1} == {c1["id"], c2["id"]}

    # 用例侧解绑主接口 api_1 后自动降级提升辅助接口 api_2 为主接口
    after_unbind = client.delete(f"/api/v1/projects/{pid}/test-cases/{c1['id']}/api-links/{api_1['id']}", headers=h)
    assert after_unbind.status_code == 200 and after_unbind.json()["primary_api_definition_id"] == api_2["id"]

    # 接口侧批量改绑 c2：api_1 -> api_2，随后批量解绑 c1, c2
    rebind = client.post(
        f"/api/v1/projects/{pid}/apis/{api_1['id']}/linked-cases/rebind",
        headers=h,
        json={"case_ids": [c2["id"]], "target_api_definition_id": api_2["id"]},
    )
    assert rebind.status_code == 200 and rebind.json()["updated"] == 1
    assert client.get(f"/api/v1/projects/{pid}/apis/{api_1['id']}/linked-cases", headers=h).json() == []
    linked_2 = client.get(f"/api/v1/projects/{pid}/apis/{api_2['id']}/linked-cases", headers=h).json()
    assert {it["case_id"] for it in linked_2} == {c1["id"], c2["id"]}

    unbind_all = client.post(
        f"/api/v1/projects/{pid}/apis/{api_2['id']}/linked-cases/unbind",
        headers=h,
        json={"case_ids": [c1["id"], c2["id"], 999999]},
    )
    assert unbind_all.status_code == 200
    assert unbind_all.json()["updated"] == 2 and unbind_all.json()["stale"] == 1
    assert client.get(f"/api/v1/projects/{pid}/test-cases/{c2['id']}", headers=h).json()["api_definition_id"] is None


def _build_multisheet_merged_workbook() -> bytes:
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "订单用例"
    ws1.append(["订单模块测试用例（合并标题栏）"])
    ws1.merge_cells("A1:E1")
    ws1.append(["模块", "标题", "优先级", "测试步骤", "预期结果"])
    ws1.append(["核心下单", "创建普通订单", "P0", "1. 选择商品\n2. 提交订单", "返回订单号"])
    ws1.append([None, "取消待支付订单", "P1", "1. 打开订单\n2. 点击取消", "状态变更为已取消"])
    ws1.merge_cells("A3:A4")
    ws1.append([None, None, None, None, None])  # 纯空行应跳过
    ws1.append(["退款", "非法优先级校验", "P9", "提交退款", "拒绝"])

    ws2 = wb.create_sheet("用户用例")
    ws2.append(["说明1"])
    ws2.append(["说明2"])
    ws2.append(["说明3"])
    ws2.append(["自定义名称", "自定义级别", "动作步骤"])
    ws2.append(["修改用户头像", "P2", "上传图片\n点击保存"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_b3_multisheet_per_sheet_headers_merged_cells_digest_guard_and_gb18030(client: TestClient) -> None:
    """验证 B3.1/B3.2：逐表独立表头行/映射、合并单元格、纯空行过滤、防漂移 409、无静默跳过与 GB18030。"""
    h, _, pid = _setup_project(client, "b3-multi", "B3ML")
    payload = _build_multisheet_merged_workbook()
    form = {
        "sheet_names": json.dumps(["订单用例", "用户用例"], ensure_ascii=False),
        "sheet_header_rows": json.dumps({"订单用例": 2, "用户用例": 4}, ensure_ascii=False),
        "sheet_field_mappings": json.dumps(
            {"用户用例": {"自定义名称": "title", "自定义级别": "priority", "动作步骤": "steps"}}, ensure_ascii=False
        ),
        "duplicate_strategy": "skip",
    }
    prev = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/preview",
        headers=h,
        files={"file": ("multi.xlsx", payload, XLSX_MIME)},
        data=form,
    )
    assert prev.status_code == 200, prev.text
    pdata = prev.json()
    assert len(pdata["preview_digest"]) == 64
    sp = {s["sheet_name"]: s for s in pdata["sheet_previews"]}
    assert sp["订单用例"]["header_row"] == 2 and sp["订单用例"]["headers"] == ["模块", "标题", "优先级", "测试步骤", "预期结果"]
    assert sp["用户用例"]["header_row"] == 4 and sp["用户用例"]["headers"] == ["自定义名称", "自定义级别", "动作步骤"]
    assert sp["用户用例"]["sample_values"]["自定义名称"] == "修改用户头像"

    by_title = {it["title"]: it for it in pdata["items"]}
    # 合并单元格 A3:A4 正确向下补齐，纯空行不产生幽灵行，多行步骤完整保留
    assert by_title["取消待支付订单"]["suite_path"] == "订单用例/核心下单"
    assert len(by_title["创建普通订单"]["steps"]) == 2
    assert by_title["修改用户头像"]["suite_path"] == "用户用例" and by_title["修改用户头像"]["priority"] == "P2"
    assert pdata["total_rows"] == 4 and pdata["valid_rows"] == 3 and pdata["invalid_rows"] == 1

    # 修改冲突策略但沿用旧 preview_digest -> 409 拒绝漂移
    drift = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/confirm",
        headers=h,
        files={"file": ("multi.xlsx", payload, XLSX_MIME)},
        data={**form, "duplicate_strategy": "overwrite", "preview_digest": pdata["preview_digest"]},
    )
    assert drift.status_code == 409 and drift.json()["code"] == "IMPORT_PREVIEW_DIGEST_MISMATCH"

    # 正确摘要确认入库，错误行明确回报
    conf = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/confirm",
        headers=h,
        files={"file": ("multi.xlsx", payload, XLSX_MIME)},
        data={**form, "preview_digest": pdata["preview_digest"], "partial_success": "true"},
    )
    assert conf.status_code == 200, conf.text
    cdata = conf.json()
    assert cdata["created"] == 3 and cdata["failed"] == 1
    assert cdata["errors"][0]["sheet_name"] == "订单用例" and cdata["errors"][0]["row"] == 6

    # 重复导入 skip 策略时，skipped_items 显式报告每条跳过记录（无静默跳过）
    prev_dup = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/preview",
        headers=h,
        files={"file": ("multi.xlsx", payload, XLSX_MIME)},
        data=form,
    ).json()
    conf_dup = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/confirm",
        headers=h,
        files={"file": ("multi.xlsx", payload, XLSX_MIME)},
        data={**form, "preview_digest": prev_dup["preview_digest"], "partial_success": "true"},
    ).json()
    assert conf_dup["skipped"] == 3 and len(conf_dup["skipped_items"]) == 3

    # GB18030 中文 CSV 兼容解析
    gb_bytes = "标题,优先级,测试步骤\n中文编码用例,P1,第一步\n".encode("gb18030")
    gb_prev = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/preview",
        headers=h,
        files={"file": ("gb.csv", gb_bytes, "text/csv")},
    )
    assert gb_prev.status_code == 200 and gb_prev.json()["items"][0]["title"] == "中文编码用例"


def _assert_portable_xlsx_roundtrip(
    client: TestClient, h: dict[str, str], org_id: int, xlsx_bytes: bytes
) -> None:
    """验证原生 XLSX 携带便携接口列往返导入：同路由项目自动重连，缺路由项目显式预警未解析。"""
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
        xml_all = "".join(zf.read(n).decode("utf-8", errors="ignore") for n in zf.namelist() if n.endswith(".xml"))
        assert "<f>" not in xml_all and "<f " not in xml_all

    pid_b = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "项目B", "key": "B3EXB"}).json()["id"]
    api_b = _create_api(client, h, pid_b, "目标支付接口", "POST", "/api/v1/pay/Orders/")
    prev_b = client.post(
        f"/api/v1/projects/{pid_b}/test-cases/import/preview",
        headers=h,
        files={"file": ("roundtrip.xlsx", xlsx_bytes, XLSX_MIME)},
    ).json()
    assert prev_b["unresolved_api_links"] == 0 and prev_b["items"][0]["mapped_api_definition_id"] == api_b["id"]
    assert prev_b["items"][0]["test_data"]["amount"] == 100
    conf_b = client.post(
        f"/api/v1/projects/{pid_b}/test-cases/import/confirm",
        headers=h,
        files={"file": ("roundtrip.xlsx", xlsx_bytes, XLSX_MIME)},
        data={"preview_digest": prev_b["preview_digest"]},
    ).json()
    imported_b = client.get(f"/api/v1/projects/{pid_b}/test-cases/{conf_b['created_case_ids'][0]}", headers=h).json()
    assert imported_b["api_definition_id"] == api_b["id"] and imported_b["test_data"]["currency"] == "CNY"

    pid_c = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "项目C", "key": "B3EXC"}).json()["id"]
    prev_c = client.post(
        f"/api/v1/projects/{pid_c}/test-cases/import/preview",
        headers=h,
        files={"file": ("roundtrip.xlsx", xlsx_bytes, XLSX_MIME)},
    ).json()
    assert prev_c["unresolved_api_links"] == 1 and prev_c["items"][0]["api_link_unresolved"] is True
    assert prev_c["items"][0]["mapped_api_definition_id"] is None
    assert any("/api/v1/pay/Orders/" in w for w in prev_c["items"][0]["warnings"])
    conf_c = client.post(
        f"/api/v1/projects/{pid_c}/test-cases/import/confirm",
        headers=h,
        files={"file": ("roundtrip.xlsx", xlsx_bytes, XLSX_MIME)},
        data={"preview_digest": prev_c["preview_digest"]},
    ).json()
    assert conf_c["created"] == 1
    assert client.get(f"/api/v1/projects/{pid_c}/test-cases/{conf_c['created_case_ids'][0]}", headers=h).json()["api_definition_id"] is None


def test_b3_scoped_export_formula_protection_and_portable_api_link_roundtrip(client: TestClient) -> None:
    """验证 B3.3：跨页 scope（selected/filtered/all）导出、公式注入防护及便携接口列跨项目往返。"""
    h, org_id, pid_a = _setup_project(client, "b3-exp", "B3EX")
    api_a = _create_api(client, h, pid_a, "支付下单", "POST", "/api/v1/pay/Orders/")
    suite_a = client.post(f"/api/v1/projects/{pid_a}/test-suites", headers=h, json={"name": "支付套件"}).json()

    created_ids: list[int] = []
    for idx in range(25):
        tc = _create_case(
            client, h, pid_a,
            suite_id=suite_a["id"] if idx < 5 else None,
            api_definition_id=api_a["id"] if idx == 0 else None,
            title=f"=SUM(A1:A2) 支付用例-{idx:02d}" if idx == 0 else f"普通用例-{idx:02d}",
            priority="P0" if idx < 3 else "P2",
            steps=[{"order": 1, "action": "+1+1 执行下单", "expected": "返回成功", "data_ref": "ord_1"}],
            test_data={"amount": 100, "currency": "CNY"} if idx == 0 else {},
            expected_result="@SUM(1,2) 扣款完成",
        )
        created_ids.append(tc["id"])

    cnt_all = client.get(f"/api/v1/projects/{pid_a}/test-cases/export/count", headers=h, params={"scope": "all", "priority": "P0"})
    assert cnt_all.status_code == 200 and cnt_all.json()["count"] == 25
    cnt_filtered = client.get(f"/api/v1/projects/{pid_a}/test-cases/export/count", headers=h, params={"scope": "filtered", "priority": "P0"})
    assert cnt_filtered.status_code == 200 and cnt_filtered.json()["count"] == 3
    bad_sel = client.get(f"/api/v1/projects/{pid_a}/test-cases/export", headers=h, params={"scope": "selected"})
    assert bad_sel.status_code == 400 and bad_sel.json()["code"] == "EXPORT_SELECTION_REQUIRED"

    csv_resp = client.get(
        f"/api/v1/projects/{pid_a}/test-cases/export",
        headers=h,
        params={"format": "csv", "scope": "selected", "case_ids": f"{created_ids[0]},{created_ids[24]}"},
    )
    assert csv_resp.status_code == 200
    rows = list(csv.DictReader(io.StringIO(csv_resp.content.decode("utf-8-sig"))))
    assert len(rows) == 2
    assert rows[0]["标题"].startswith("'=") and rows[0]["步骤"].startswith("'+") and rows[0]["预期结果"].startswith("'@")
    assert rows[0]["接口方法"] == "POST" and rows[0]["接口路径"] == "/api/v1/pay/Orders/"
    assert json.loads(rows[0]["测试数据"])["amount"] == 100

    xlsx_resp = client.get(
        f"/api/v1/projects/{pid_a}/test-cases/export",
        headers=h,
        params={"format": "xlsx", "scope": "selected", "case_ids": str(created_ids[0])},
    )
    assert xlsx_resp.status_code == 200
    _assert_portable_xlsx_roundtrip(client, h, org_id, xlsx_resp.content)
