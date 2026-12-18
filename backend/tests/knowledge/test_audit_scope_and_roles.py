"""知识中心审计第一批回归测试：项目角色契约（KC-01）与跨知识库批量维护范围保护（KC-08）。"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.projects.models import Project, ProjectMember
from app.modules.system.models import Organization, OrganizationMember
from tests.conftest import register_and_login


def _create_project_with_roles(
    *,
    org_name: str,
    org_slug: str,
    proj_name: str,
    proj_key: str,
    members: list[tuple[int, str]],
) -> int:
    with SessionLocal() as db:
        org = Organization(name=org_name, slug=org_slug, created_by=members[0][0])
        db.add(org)
        db.flush()
        proj = Project(organization_id=org.id, name=proj_name, key=proj_key, created_by=members[0][0])
        db.add(proj)
        db.flush()
        for user_id, role in members:
            db.add(OrganizationMember(organization_id=org.id, user_id=user_id, role="member"))
            db.add(ProjectMember(project_id=proj.id, user_id=user_id, role=role))
        db.commit()
        return proj.id


def _auth_user(client: TestClient, username: str) -> tuple[dict[str, str], int]:
    uid, token = register_and_login(client, username, f"{username}@example.com")
    return {"Authorization": f"Bearer {token}"}, uid


def test_project_role_contract_and_kb_rbac(client: TestClient) -> None:
    """KC-01：项目列表/详情返回一致 my_role，且后端 RBAC 精确区分 owner/tester 与 viewer。"""
    owner_auth, owner_id = _auth_user(client, "kc_role_owner")
    tester_auth, tester_id = _auth_user(client, "kc_role_tester")
    viewer_auth, viewer_id = _auth_user(client, "kc_role_viewer")

    proj_id = _create_project_with_roles(
        org_name="角色契约组织",
        org_slug="kc-role-contract-org",
        proj_name="角色契约项目",
        proj_key="KCROLE",
        members=[(owner_id, "owner"), (tester_id, "tester"), (viewer_id, "viewer")],
    )

    for headers, expected_role in [
        (owner_auth, "owner"),
        (tester_auth, "tester"),
        (viewer_auth, "viewer"),
    ]:
        list_resp = client.get("/api/v1/projects", headers=headers)
        assert list_resp.status_code == 200
        matched = [p for p in list_resp.json()["items"] if p["id"] == proj_id]
        assert len(matched) == 1
        assert matched[0]["my_role"] == expected_role

        detail_resp = client.get(f"/api/v1/projects/{proj_id}", headers=headers)
        assert detail_resp.status_code == 200
        assert detail_resp.json()["my_role"] == expected_role

    # viewer 不能创建知识库
    viewer_create = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/bases",
        headers=viewer_auth,
        json={"name": "越权知识库", "category": "general"},
    )
    assert viewer_create.status_code == 403

    # tester 可以创建知识库
    tester_create = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/bases",
        headers=tester_auth,
        json={"name": "测试团队知识库", "category": "general"},
    )
    assert tester_create.status_code == 201


def test_batch_delete_and_restore_reject_cross_base_document_ids(client: TestClient) -> None:
    """KC-08：指定 knowledge_base_id 执行批量删除或恢复时，必须拒绝不属于该知识库的文档 ID。"""
    owner_auth, owner_id = _auth_user(client, "kc_batch_scope_owner")
    proj_id = _create_project_with_roles(
        org_name="跨库删除保护组织",
        org_slug="kc-batch-scope-org",
        proj_name="跨库删除保护项目",
        proj_key="KCSCOPE",
        members=[(owner_id, "owner")],
    )

    kb_a = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/bases",
        headers=owner_auth,
        json={"name": "知识库A", "category": "general"},
    ).json()
    kb_b = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/bases",
        headers=owner_auth,
        json={"name": "知识库B", "category": "general"},
    ).json()

    doc_a = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/documents",
        headers=owner_auth,
        json={"title": "库A文档", "content": "# A\n库A正文内容", "knowledge_base_id": kb_a["id"]},
    ).json()
    doc_b = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/documents",
        headers=owner_auth,
        json={"title": "库B文档", "content": "# B\n库B正文内容", "knowledge_base_id": kb_b["id"]},
    ).json()

    # 在知识库 B 作用域下误传知识库 A 的文档 ID，必须被拦截且库 A 文档完好无损
    cross_del = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/documents/batch-delete",
        headers=owner_auth,
        json={"document_ids": [doc_a["id"]], "knowledge_base_id": kb_b["id"], "hard_delete": False},
    )
    assert cross_del.status_code == 400
    assert cross_del.json()["code"] == "DOCUMENT_SCOPE_MISMATCH"

    docs_a_after = client.get(
        f"/api/v1/projects/{proj_id}/knowledge/documents",
        headers=owner_auth,
        params={"knowledge_base_id": kb_a["id"], "include_deleted": False},
    ).json()
    assert [d["id"] for d in docs_a_after] == [doc_a["id"]]

    # 在正确知识库 A 下软删文档 A 应成功
    valid_del = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/documents/batch-delete",
        headers=owner_auth,
        json={"document_ids": [doc_a["id"]], "knowledge_base_id": kb_a["id"], "hard_delete": False},
    )
    assert valid_del.status_code == 200
    assert valid_del.json()["affected_documents"] == 1

    # 在知识库 B 作用域下误传知识库 A 的已删文档 ID 恢复，必须被拦截
    cross_restore = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/documents/restore",
        headers=owner_auth,
        json={"document_ids": [doc_a["id"]], "knowledge_base_id": kb_b["id"]},
    )
    assert cross_restore.status_code == 400
    assert cross_restore.json()["code"] == "DOCUMENT_SCOPE_MISMATCH"

    # 库 B 文档全程未受影响
    docs_b_after = client.get(
        f"/api/v1/projects/{proj_id}/knowledge/documents",
        headers=owner_auth,
        params={"knowledge_base_id": kb_b["id"], "include_deleted": False},
    ).json()
    assert [d["id"] for d in docs_b_after] == [doc_b["id"]]
