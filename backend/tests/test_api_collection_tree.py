"""接口目录树递归聚合计数、父目录递归筛选/导出、未分类筛选与防环边界回归测试。"""
from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import event

from app.core.database import SessionLocal, engine
from app.modules.api_testing.collection_resolver import collect_descendant_collection_ids
from app.modules.api_testing.models import ApiCollection
from tests.conftest import ensure_admin_headers, register_and_login


def _setup_project(client: TestClient, slug: str, key: str) -> tuple[int, dict[str, str]]:
    h_admin = ensure_admin_headers(client)
    uid, tok = register_and_login(client, f"u_{slug}", f"u_{slug}@example.com")
    org_id = client.post("/api/v1/organizations", headers=h_admin, json={"name": f"组织-{slug}", "slug": slug}).json()["id"]
    pid = client.post(
        "/api/v1/projects", headers=h_admin, json={"organization_id": org_id, "name": f"项目-{key}", "key": key}
    ).json()["id"]
    client.post(f"/api/v1/organizations/{org_id}/members", headers=h_admin, json={"user_id": uid, "role": "member"})
    client.post(f"/api/v1/projects/{pid}/members", headers=h_admin, json={"user_id": uid, "role": "owner"})
    return pid, {"Authorization": f"Bearer {tok}"}


def _create_collection(client: TestClient, pid: int, headers: dict[str, str], name: str, parent_id: int | None = None) -> int:
    resp = client.post(
        f"/api/v1/projects/{pid}/api-collections",
        headers=headers,
        json={"name": name, "parent_id": parent_id},
    )
    assert resp.status_code == 201, resp.text
    return int(resp.json()["id"])


def _create_api(
    client: TestClient,
    pid: int,
    headers: dict[str, str],
    *,
    name: str,
    path: str,
    collection_id: int | None = None,
    method: str = "GET",
) -> int:
    resp = client.post(
        f"/api/v1/projects/{pid}/apis",
        headers=headers,
        json={"name": name, "method": method, "path": path, "collection_id": collection_id},
    )
    assert resp.status_code == 201, resp.text
    return int(resp.json()["id"])


def _index_tree_by_id(nodes: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    indexed: dict[int, dict[str, Any]] = {}
    stack = list(nodes)
    while stack:
        node = stack.pop()
        indexed[int(node["id"])] = node
        stack.extend(node.get("children") or [])
    return indexed


def test_recursive_tree_counts_parent_filtering_export_and_uncategorized(client: TestClient) -> None:
    """验证多级目录递归计数、父目录筛选与导出含子孙接口，以及 uncategorized 优先级与软删隔离。"""
    pid, h = _setup_project(client, "tree-agg-1", "TA1")

    root_id = _create_collection(client, pid, h, "B端（FDS）")
    child_id = _create_collection(client, pid, h, "订单域", parent_id=root_id)
    grandchild_id = _create_collection(client, pid, h, "退款子域", parent_id=child_id)
    sibling_id = _create_collection(client, pid, h, "库存域", parent_id=root_id)
    other_root_id = _create_collection(client, pid, h, "C端（HC）")

    _create_api(client, pid, h, name="根目录直属接口", path="/fds/root", collection_id=root_id)
    _create_api(client, pid, h, name="订单查询", path="/fds/orders", collection_id=child_id)
    _create_api(client, pid, h, name="订单创建", path="/fds/orders", method="POST", collection_id=child_id)
    _create_api(client, pid, h, name="退款申请", path="/fds/refund/apply", method="POST", collection_id=grandchild_id)
    _create_api(client, pid, h, name="退款详情", path="/fds/refund/detail", collection_id=grandchild_id)
    _create_api(client, pid, h, name="退款撤回", path="/fds/refund/cancel", method="DELETE", collection_id=grandchild_id)
    _create_api(client, pid, h, name="库存扣减", path="/fds/stock/deduct", method="POST", collection_id=sibling_id)
    _create_api(client, pid, h, name="HC首页", path="/hc/home", collection_id=other_root_id)
    _create_api(client, pid, h, name="HC详情", path="/hc/detail", collection_id=other_root_id)

    deleted_id = _create_api(client, pid, h, name="已软删子目录接口", path="/fds/deleted", collection_id=grandchild_id)
    assert client.delete(f"/api/v1/projects/{pid}/apis/{deleted_id}", headers=h).status_code == 204

    _create_api(client, pid, h, name="未分类健康检查", path="/healthz", collection_id=None)
    _create_api(client, pid, h, name="未分类版本信息", path="/version", collection_id=None)

    # 1. 验证目录树递归计数（api_count 与 direct_api_count）及无 N+1 查询
    sql_count = 0

    def _count_sql(*_args: Any) -> None:
        nonlocal sql_count
        sql_count += 1

    event.listen(engine, "before_cursor_execute", _count_sql)
    try:
        tree_resp = client.get(f"/api/v1/projects/{pid}/api-collections/tree", headers=h)
    finally:
        event.remove(engine, "before_cursor_execute", _count_sql)

    assert tree_resp.status_code == 200
    assert sql_count <= 8
    by_id = _index_tree_by_id(tree_resp.json())

    assert by_id[grandchild_id]["direct_api_count"] == 3 and by_id[grandchild_id]["api_count"] == 3
    assert by_id[child_id]["direct_api_count"] == 2 and by_id[child_id]["api_count"] == 5
    assert by_id[sibling_id]["direct_api_count"] == 1 and by_id[sibling_id]["api_count"] == 1
    assert by_id[root_id]["direct_api_count"] == 1 and by_id[root_id]["api_count"] == 7
    assert by_id[other_root_id]["direct_api_count"] == 2 and by_id[other_root_id]["api_count"] == 2

    # 2. 选中父目录与子目录筛选接口，应包含自身及全部子孙目录接口
    root_list = client.get(f"/api/v1/projects/{pid}/apis", headers=h, params={"collection_id": root_id, "page_size": 50}).json()
    assert root_list["total"] == 7
    assert {item["path"] for item in root_list["items"]} == {
        "/fds/root",
        "/fds/orders",
        "/fds/refund/apply",
        "/fds/refund/detail",
        "/fds/refund/cancel",
        "/fds/stock/deduct",
    }

    child_list = client.get(f"/api/v1/projects/{pid}/apis", headers=h, params={"collection_id": child_id, "page_size": 50}).json()
    assert child_list["total"] == 5

    missing_list = client.get(f"/api/v1/projects/{pid}/apis", headers=h, params={"collection_id": 999999}).json()
    assert missing_list["total"] == 0 and missing_list["items"] == []

    # 3. 导出父目录应包含自身及子孙目录接口并保留完整目录路径
    exported_root = client.get(f"/api/v1/projects/{pid}/apis/export", headers=h, params={"collection_id": root_id})
    assert exported_root.status_code == 200
    root_spec = json.loads(exported_root.content)
    assert set(root_spec["paths"].keys()) == {
        "/fds/root",
        "/fds/orders",
        "/fds/refund/apply",
        "/fds/refund/detail",
        "/fds/refund/cancel",
        "/fds/stock/deduct",
    }
    assert root_spec["paths"]["/fds/refund/apply"]["post"]["x-apifox-folder"] == "B端（FDS）/订单域/退款子域"

    # 4. uncategorized 筛选与导出（且优先级高于 collection_id）
    uncat_list = client.get(
        f"/api/v1/projects/{pid}/apis",
        headers=h,
        params={"uncategorized": True, "collection_id": root_id, "page_size": 50},
    ).json()
    assert uncat_list["total"] == 2
    assert {item["path"] for item in uncat_list["items"]} == {"/healthz", "/version"}

    uncat_export = client.get(
        f"/api/v1/projects/{pid}/apis/export",
        headers=h,
        params={"uncategorized": True, "collection_id": root_id},
    )
    assert uncat_export.status_code == 200
    uncat_spec = json.loads(uncat_export.content)
    assert set(uncat_spec["paths"].keys()) == {"/healthz", "/version"}


def test_collection_tree_and_descendant_helper_cycle_guard(client: TestClient) -> None:
    """验证存在脏环数据或不存在 collection_id 时，树聚合与 BFS 子孙收集均不死循环且结果稳定。"""
    pid, h = _setup_project(client, "tree-cycle-1", "TC1")

    col_a = _create_collection(client, pid, h, "目录A")
    col_b = _create_collection(client, pid, h, "目录B", parent_id=col_a)
    col_c = _create_collection(client, pid, h, "目录C")

    _create_api(client, pid, h, name="接口A", path="/cycle/a", collection_id=col_a)
    _create_api(client, pid, h, name="接口B", path="/cycle/b", collection_id=col_b)
    _create_api(client, pid, h, name="接口C", path="/cycle/c", collection_id=col_c)

    # 绕过服务层校验直接构造数据库双向环（A <-> B）及自环（C -> C），验证防环守卫
    with SessionLocal() as db:
        row_a = db.get(ApiCollection, col_a)
        row_c = db.get(ApiCollection, col_c)
        assert row_a is not None and row_c is not None
        row_a.parent_id = col_b
        row_c.parent_id = col_c
        db.commit()

        desc_a = collect_descendant_collection_ids(db, pid, col_a)
        desc_c = collect_descendant_collection_ids(db, pid, col_c)
        desc_missing = collect_descendant_collection_ids(db, pid, 888888)

    assert set(desc_a) == {col_a, col_b} and len(desc_a) == 2
    assert desc_c == [col_c]
    assert desc_missing == [888888]

    tree_resp = client.get(f"/api/v1/projects/{pid}/api-collections/tree", headers=h)
    assert tree_resp.status_code == 200
    roots = tree_resp.json()
    by_id = _index_tree_by_id(roots)
    assert set(by_id.keys()) == {col_a, col_b, col_c}
    assert sum(node["api_count"] for node in roots) == 3

    listed = client.get(f"/api/v1/projects/{pid}/apis", headers=h, params={"collection_id": col_a}).json()
    assert listed["total"] == 2
