"""测试管理资产全生命周期、用例版本一致性、导入导出、回收站与权限隔离回归测试。"""
from __future__ import annotations

import io
import json
from typing import Any

from fastapi.testclient import TestClient

from tests.conftest import ensure_admin_headers, register_and_login


def _setup_project(
    client: TestClient, username: str, slug: str, key: str, base_url: str | None = None, port: int | None = None
) -> dict[str, Any]:
    uid, tok = register_and_login(client, username, f"{username}@example.com")
    headers = {"Authorization": f"Bearer {tok}"}
    h_admin = ensure_admin_headers(client)
    org_id = client.post("/api/v1/organizations", headers=h_admin, json={"name": f"组织-{slug}", "slug": slug}).json()["id"]
    pid = client.post(
        "/api/v1/projects", headers=h_admin, json={"organization_id": org_id, "name": f"项目-{key}", "key": key}
    ).json()["id"]
    client.post(f"/api/v1/organizations/{org_id}/members", headers=h_admin, json={"user_id": uid, "role": "member"})
    client.post(f"/api/v1/projects/{pid}/members", headers=h_admin, json={"user_id": uid, "role": "owner"})
    env_id = None
    if base_url and port:
        env_id = client.post(
            f"/api/v1/projects/{pid}/environments",
            headers=h_admin,
            json={"name": "staging", "base_url": base_url, "is_default": True, "is_production": False},
        ).json()["id"]
        client.post(
            f"/api/v1/projects/{pid}/targets",
            headers=h_admin,
            json={"scheme": "http", "host": "127.0.0.1", "port": port, "allow_active_scan": False, "note": "库存靶机"},
        )
    return {"user_id": uid, "headers": headers, "org_id": org_id, "project_id": pid, "env_id": env_id}


def test_full_test_asset_lifecycle_generation_review_and_coverage(client: TestClient) -> None:
    """验证需求导入 -> 范围树 -> 策略 -> 测试点草稿/审核/入库 -> 用例草稿/重复检测/审核/入库 -> 覆盖率追踪。"""
    ctx = _setup_project(client, "tm_owner_1", "tm-org-1", "TM1")
    h, pid = ctx["headers"], ctx["project_id"]

    # 1. 批量导入需求（含重复编号跳过验证）
    imp = client.post(
        f"/api/v1/projects/{pid}/test-requirements/import",
        headers=h,
        json={
            "duplicate_strategy": "skip",
            "items": [
                {"code": "REQ-INV-001", "title": "商品入库与库存累加", "priority": "P0", "knowledge_refs": [{"doc_id": 101, "title": "库存域规范"}]},
                {"code": "REQ-INV-002", "title": "商品出库与超卖拦截", "priority": "P0"},
            ],
        },
    )
    assert imp.status_code == 200, imp.text
    assert imp.json()["created"] == 2
    req1_id, req2_id = imp.json()["created_ids"]

    # 重复编号跳过
    imp_dup = client.post(
        f"/api/v1/projects/{pid}/test-requirements/import",
        headers=h,
        json={"duplicate_strategy": "skip", "items": [{"code": "REQ-INV-001", "title": "重复需求"}]},
    )
    assert imp_dup.status_code == 200 and imp_dup.json()["skipped"] == 1

    # 2. 树形测试范围 + 防循环引用校验
    root_scope = client.post(
        f"/api/v1/projects/{pid}/test-scopes",
        headers=h,
        json={"requirement_id": req1_id, "name": "库存中心", "in_scope": ["入库", "出库"], "out_of_scope": ["财务结算"]},
    )
    assert root_scope.status_code == 201
    root_scope_id = root_scope.json()["id"]

    child_scope = client.post(
        f"/api/v1/projects/{pid}/test-scopes",
        headers=h,
        json={"requirement_id": req1_id, "parent_id": root_scope_id, "name": "入库子域"},
    )
    assert child_scope.status_code == 201
    child_scope_id = child_scope.json()["id"]

    # 循环引用必须拦截
    cycle_resp = client.patch(
        f"/api/v1/projects/{pid}/test-scopes/{root_scope_id}",
        headers=h,
        json={"parent_id": child_scope_id},
    )
    assert cycle_resp.status_code == 400

    tree = client.get(f"/api/v1/projects/{pid}/test-scopes/tree", headers=h).json()
    assert len(tree) == 1 and len(tree[0]["children"]) == 1

    # 3. 测试策略
    strategy = client.post(
        f"/api/v1/projects/{pid}/test-strategies",
        headers=h,
        json={
            "requirement_id": req1_id,
            "scope_id": root_scope_id,
            "name": "库存核心回归策略",
            "test_types": ["api", "scenario"],
            "entry_criteria": ["接口契约冻结"],
            "exit_criteria": ["P0 用例 100% 通过"],
        },
    )
    assert strategy.status_code == 201
    strategy_id = strategy.json()["id"]

    # 4. 测试点生成批次 -> 人工审核（接受/修改/拒绝）-> 正式入库 -> 重复提交幂等保护
    pt_batch = client.post(
        f"/api/v1/projects/{pid}/generation-batches",
        headers=h,
        json={
            "requirement_id": req1_id,
            "scope_id": child_scope_id,
            "strategy_id": strategy_id,
            "target_type": "test_point",
            "source_type": "agent",
            "knowledge_refs": [{"doc_id": 101, "chunk": "入库数量必须大于0"}],
            "drafts": [
                {"title": "正常入库累加库存", "payload": {"priority": "P0", "category": "functional"}},
                {"title": "入库数量为负数拦截", "payload": {"priority": "P1", "category": "boundary"}},
                {"title": "无关噪音测试点", "payload": {"priority": "P3"}},
            ],
        },
    )
    assert pt_batch.status_code == 201, pt_batch.text
    pb_id = pt_batch.json()["id"]
    p_drafts = pt_batch.json()["drafts"]

    # 未审核前直接提交入库，必须 0 入库（Agent 绝不未经确认写入正式资产）
    unreviewed_commit = client.post(f"/api/v1/projects/{pid}/generation-batches/{pb_id}/commit", headers=h, json={})
    assert unreviewed_commit.status_code == 200 and unreviewed_commit.json()["committed_count"] == 0

    # 人工批量审核：接受第 1 条、修改后接受第 2 条、拒绝第 3 条
    rev_pt = client.post(
        f"/api/v1/projects/{pid}/generation-batches/{pb_id}/review",
        headers=h,
        json={
            "actions": [
                {"draft_id": p_drafts[0]["id"], "decision": "accepted", "comment": "核心路径"},
                {
                    "draft_id": p_drafts[1]["id"],
                    "decision": "modified",
                    "title": "入库数量小于等于零时拒绝入库",
                    "payload": {"priority": "P0"},
                    "comment": "补充边界条件 0",
                },
                {"draft_id": p_drafts[2]["id"], "decision": "rejected", "comment": "不在测试范围内"},
            ]
        },
    )
    assert rev_pt.status_code == 200
    assert rev_pt.json()["accepted_count"] == 2 and rev_pt.json()["rejected_count"] == 1

    # 正式入库
    commit_pt = client.post(f"/api/v1/projects/{pid}/generation-batches/{pb_id}/commit", headers=h, json={})
    assert commit_pt.status_code == 200
    assert commit_pt.json()["committed_count"] == 2
    point_ids = commit_pt.json()["created_point_ids"]

    # 重复提交入库必须幂等跳过
    commit_pt_again = client.post(f"/api/v1/projects/{pid}/generation-batches/{pb_id}/commit", headers=h, json={})
    assert commit_pt_again.status_code == 200 and commit_pt_again.json()["committed_count"] == 0

    # 5. 先手工创建一条正式用例，再提交用例生成批次验证重复识别与防覆盖
    existing_case = client.post(
        f"/api/v1/projects/{pid}/test-cases",
        headers=h,
        json={
            "requirement_id": req1_id,
            "scope_id": child_scope_id,
            "test_point_id": point_ids[0],
            "title": "正常入库累加库存校验",
            "case_type": "manual",
            "priority": "P0",
            "expected_result": "库存增加对应数量",
        },
    )
    assert existing_case.status_code == 201
    existing_case_id = existing_case.json()["id"]

    case_batch = client.post(
        f"/api/v1/projects/{pid}/generation-batches",
        headers=h,
        json={
            "requirement_id": req1_id,
            "scope_id": child_scope_id,
            "target_type": "test_case",
            "source_type": "agent",
            "knowledge_refs": [{"doc_id": 101}],
            "drafts": [
                {"title": "正常入库累加库存校验", "payload": {"test_point_id": point_ids[0], "priority": "P1"}},
                {"title": "入库数量为0或负数返回400错误", "payload": {"test_point_id": point_ids[1], "priority": "P0"}},
            ],
        },
    )
    assert case_batch.status_code == 201
    cb_id = case_batch.json()["id"]
    c_drafts = case_batch.json()["drafts"]
    # 第 1 条应被自动识别为与既有正式用例重复
    assert c_drafts[0]["duplicate_case_id"] == existing_case_id
    assert c_drafts[0]["similarity_score"] >= 0.85

    # 接受两条草稿，但入库时 skip_duplicates=True 跳过重复项，保证绝不覆盖既有正式用例
    client.post(
        f"/api/v1/projects/{pid}/generation-batches/{cb_id}/review",
        headers=h,
        json={
            "actions": [
                {"draft_id": c_drafts[0]["id"], "decision": "accepted"},
                {"draft_id": c_drafts[1]["id"], "decision": "accepted"},
            ]
        },
    )
    commit_case = client.post(
        f"/api/v1/projects/{pid}/generation-batches/{cb_id}/commit",
        headers=h,
        json={"skip_duplicates": True},
    )
    assert commit_case.status_code == 200
    assert commit_case.json()["committed_count"] == 1
    assert commit_case.json()["skipped_count"] == 1
    # 既有正式用例内容与优先级未被覆盖
    check_existing = client.get(f"/api/v1/projects/{pid}/test-cases/{existing_case_id}", headers=h).json()
    assert check_existing["priority"] == "P0"

    # 6. 验证需求覆盖率追踪矩阵
    cov = client.get(f"/api/v1/projects/{pid}/test-coverage", headers=h).json()
    assert cov["total_requirements"] == 2
    assert cov["covered_requirements"] == 1
    assert cov["total_points"] == 2
    assert cov["covered_points"] == 2
    assert cov["point_coverage_rate"] == 100.0
    req1_row = next(r for r in cov["rows"] if r["requirement_id"] == req1_id)
    assert req1_row["case_count"] == 2 and req1_row["point_coverage_rate"] == 100.0
    assert req2_id != req1_id


def test_version_consistency_batch_ops_recycle_bin_and_multi_format_import_export(client: TestClient) -> None:
    """验证用例版本回滚、复制、批量操作、统一回收站恢复、CSV/Excel/XMind 导入导出及异常策略。"""
    ctx = _setup_project(client, "ie_owner", "ie-org", "IE1")
    h, pid = ctx["headers"], ctx["project_id"]

    # 1. 版本一致性：创建 v1 -> 更新 v2 -> 回滚至 v1 生成 v3
    c1 = client.post(
        f"/api/v1/projects/{pid}/test-cases",
        headers=h,
        json={"title": "登录初始标题", "priority": "P1", "expected_result": "登录成功"},
    ).json()
    cid = c1["id"]
    c1_v2 = client.patch(
        f"/api/v1/projects/{pid}/test-cases/{cid}",
        headers=h,
        json={"title": "登录修改后标题", "priority": "P0", "change_note": "提升优先级"},
    ).json()
    assert c1_v2["version"] == 2
    c1_v3 = client.post(f"/api/v1/projects/{pid}/test-cases/{cid}/rollback/1", headers=h).json()
    assert c1_v3["version"] == 3 and c1_v3["title"] == "登录初始标题" and c1_v3["priority"] == "P1"
    revs = client.get(f"/api/v1/projects/{pid}/test-cases/{cid}/revisions", headers=h).json()
    assert len(revs) == 3

    # 2. 用例复制 + 批量更新 + 软删除 + 统一回收站恢复
    c2 = client.post(f"/api/v1/projects/{pid}/test-cases/{cid}/clone", headers=h, json={"title": "登录副本"}).json()
    assert c2["id"] != cid and c2["title"] == "登录副本"

    bu = client.post(
        f"/api/v1/projects/{pid}/test-cases/batch-update",
        headers=h,
        json={"case_ids": [cid, c2["id"]], "priority": "P0", "tags": ["smoke", "auth"]},
    )
    assert bu.status_code == 200 and bu.json()["updated"] == 2

    bd = client.post(f"/api/v1/projects/{pid}/test-cases/batch-delete", headers=h, json={"case_ids": [c2["id"]]})
    assert bd.status_code == 200 and bd.json()["deleted"] == 1

    # 回收站应能查到被删用例并恢复
    rb = client.get(f"/api/v1/projects/{pid}/test-recycle-bin?resource_type=test_case", headers=h).json()
    assert any(it["resource_id"] == c2["id"] for it in rb)
    restored = client.post(
        f"/api/v1/projects/{pid}/test-recycle-bin/restore",
        headers=h,
        json={"resource_type": "test_case", "resource_ids": [c2["id"]]},
    )
    assert restored.status_code == 200 and restored.json()["affected"] == 1
    assert client.get(f"/api/v1/projects/{pid}/test-cases/{c2['id']}", headers=h).status_code == 200

    # 3. CSV 导入预览（自定义字段映射 + 重复识别 + 校验失败明细）与部分成功策略
    csv_content = (
        "模块路径,用例名,级别,用例类型,测试步骤,结果预期\n"
        "订单域/下单,正常创建订单,P0,api,提交订单,返回201\n"
        "订单域/下单,登录初始标题,P1,manual,重复标题,应被识别重复\n"
        "订单域/异常,非法优先级用例,P9,manual,触发校验失败,应报错\n"
    ).encode()
    mapping = json.dumps({"模块路径": "suite_path", "用例名": "title", "级别": "priority", "结果预期": "expected_result"})

    prev = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/preview",
        headers=h,
        files={"file": ("orders.csv", io.BytesIO(csv_content), "text/csv")},
        data={"file_format": "csv", "field_mapping": mapping},
    )
    assert prev.status_code == 200, prev.text
    p_data = prev.json()
    assert p_data["total_rows"] == 3 and p_data["valid_rows"] == 2 and p_data["invalid_rows"] == 1 and p_data["duplicate_rows"] == 1

    # 非部分成功模式（partial_success=false）存在非法行必须整体拒绝
    strict_imp = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/confirm",
        headers=h,
        files={"file": ("orders.csv", io.BytesIO(csv_content), "text/csv")},
        data={"file_format": "csv", "field_mapping": mapping, "partial_success": "false"},
    )
    assert strict_imp.status_code == 400

    # 部分成功模式（partial_success=true, duplicate_strategy=skip）：1 条新建、1 条跳过重复、1 条失败明细，并自动建二级套件树
    part_imp = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/confirm",
        headers=h,
        files={"file": ("orders.csv", io.BytesIO(csv_content), "text/csv")},
        data={"file_format": "csv", "field_mapping": mapping, "duplicate_strategy": "skip", "partial_success": "true", "preview_digest": p_data["preview_digest"]},
    )
    assert part_imp.status_code == 200, part_imp.text
    c_data = part_imp.json()
    assert c_data["created"] == 1 and c_data["skipped"] == 1 and c_data["failed"] == 1 and c_data["suites_created"] == 2

    # 4. Excel / CSV / XMind 三格式导出 + XMind/Excel 回环预览导入
    exp_xlsx = client.get(f"/api/v1/projects/{pid}/test-cases/export?format=xlsx", headers=h)
    exp_csv = client.get(f"/api/v1/projects/{pid}/test-cases/export?format=csv", headers=h)
    exp_xmind = client.get(f"/api/v1/projects/{pid}/test-cases/export?format=xmind", headers=h)
    assert exp_xlsx.status_code == 200 and len(exp_xlsx.content) > 100
    assert exp_csv.status_code == 200 and "正常创建订单" in exp_csv.content.decode("utf-8-sig")
    assert exp_xmind.status_code == 200 and len(exp_xmind.content) > 100

    # 将导出的 XMind 预览导入（所有条目标题均已存在，应全部识别为重复）
    xmind_prev = client.post(
        f"/api/v1/projects/{pid}/test-cases/import/preview",
        headers=h,
        files={"file": ("export.xmind", io.BytesIO(exp_xmind.content), "application/octet-stream")},
        data={"file_format": "xmind"},
    )
    assert xmind_prev.status_code == 200, xmind_prev.text
    assert xmind_prev.json()["total_rows"] >= 3
    assert xmind_prev.json()["duplicate_rows"] >= 3


def test_project_isolation_and_rbac_permissions(client: TestClient) -> None:
    """验证跨项目严格隔离与 viewer/tester/owner RBAC 权限控制。"""
    proj_a = _setup_project(client, "iso_owner_a", "iso-a", "ISOA")
    proj_b = _setup_project(client, "iso_owner_b", "iso-b", "ISOB")
    h_a, pid_a, org_a = proj_a["headers"], proj_a["project_id"], proj_a["org_id"]
    h_b = proj_b["headers"]

    # 在项目 A 创建需求、用例与场景
    req_a = client.post(
        f"/api/v1/projects/{pid_a}/test-requirements", headers=h_a, json={"code": "REQ-A-1", "title": "项目A机密需求"}
    ).json()
    case_a = client.post(f"/api/v1/projects/{pid_a}/test-cases", headers=h_a, json={"title": "项目A机密用例"}).json()

    # 项目 B 用户访问项目 A 的任何测试管理资源一律被拒（403/404）
    assert client.get(f"/api/v1/projects/{pid_a}/test-requirements", headers=h_b).status_code in {403, 404}
    assert client.get(f"/api/v1/projects/{pid_a}/test-cases/{case_a['id']}", headers=h_b).status_code in {403, 404}
    assert client.get(f"/api/v1/projects/{pid_a}/test-coverage", headers=h_b).status_code in {403, 404}
    assert client.get(f"/api/v1/projects/{pid_a}/test-recycle-bin", headers=h_b).status_code in {403, 404}

    # 为项目 A 添加 viewer 与 tester 成员
    viewer_id, viewer_tok = register_and_login(client, "iso_viewer", "iso_viewer@example.com")
    tester_id, tester_tok = register_and_login(client, "iso_tester", "iso_tester@example.com")
    h_viewer = {"Authorization": f"Bearer {viewer_tok}"}
    h_tester = {"Authorization": f"Bearer {tester_tok}"}

    h_admin = ensure_admin_headers(client)
    client.post(f"/api/v1/organizations/{org_a}/members", headers=h_admin, json={"user_id": viewer_id, "role": "member"})
    client.post(f"/api/v1/organizations/{org_a}/members", headers=h_admin, json={"user_id": tester_id, "role": "member"})
    client.post(f"/api/v1/projects/{pid_a}/members", headers=h_admin, json={"user_id": viewer_id, "role": "viewer"})
    client.post(f"/api/v1/projects/{pid_a}/members", headers=h_admin, json={"user_id": tester_id, "role": "tester"})

    # viewer 可读，禁止写
    assert client.get(f"/api/v1/projects/{pid_a}/test-requirements", headers=h_viewer).status_code == 200
    assert client.get(f"/api/v1/projects/{pid_a}/test-coverage", headers=h_viewer).status_code == 200
    assert (
        client.post(f"/api/v1/projects/{pid_a}/test-requirements", headers=h_viewer, json={"code": "REQ-V", "title": "越权写入"}).status_code
        == 403
    )

    # tester 可软删除需求，但不能彻底物理清理（purge 仅 owner 可执行）
    assert client.delete(f"/api/v1/projects/{pid_a}/test-requirements/{req_a['id']}", headers=h_tester).status_code == 200
    assert (
        client.post(
            f"/api/v1/projects/{pid_a}/test-recycle-bin/purge",
            headers=h_tester,
            json={"resource_type": "requirement", "resource_ids": [req_a["id"]]},
        ).status_code
        == 403
    )
    # owner 可以执行彻底清理
    purge_ok = client.post(
        f"/api/v1/projects/{pid_a}/test-recycle-bin/purge",
        headers=h_a,
        json={"resource_type": "requirement", "resource_ids": [req_a["id"]]},
    )
    assert purge_ok.status_code == 200 and purge_ok.json()["affected"] == 1
