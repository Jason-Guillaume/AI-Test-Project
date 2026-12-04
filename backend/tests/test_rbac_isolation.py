"""系统管理后台与项目工作台权限边界、项目 RBAC、加密凭据、授权目标与跨租户隔离回归测试。"""
from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.crypto import decrypt_secret
from app.core.database import SessionLocal
from app.modules.projects.models import Credential
from app.modules.system.models import AuditLog
from tests.conftest import register_and_login


def test_org_project_rbac_and_cross_tenant_isolation(client: TestClient, admin_token: str) -> None:
    """完整验证：管理后台权限边界、工作台仅可见授权活跃项目、加密凭据脱敏与跨项目越权统一 404。"""
    u1_id, u1_tok = register_and_login(client, "owner1", "owner1@example.com")
    u2_id, u2_tok = register_and_login(client, "tester2", "tester2@example.com")
    _, u3_tok = register_and_login(client, "outsider3", "outsider3@example.com")
    h1 = {"Authorization": f"Bearer {u1_tok}"}
    h2 = {"Authorization": f"Bearer {u2_tok}"}
    h3 = {"Authorization": f"Bearer {u3_tok}"}
    h_admin = {"Authorization": f"Bearer {admin_token}"}

    # 1. 非平台管理员访问系统管理后台接口（用户/组织/项目创建/审计/平台总览）必须全部返回 403
    assert client.get("/api/v1/users", headers=h1).status_code == 403
    assert client.get("/api/v1/users", headers=h_admin).status_code == 200
    assert (
        client.post(
            "/api/v1/organizations",
            headers=h1,
            json={"name": "越权组织", "slug": "illegal-org"},
        ).status_code
        == 403
    )
    # 独立审计日志列表接口已下线，统一返回 404；管理总览仅对平台管理员开放
    assert client.get("/api/v1/audit-logs", headers=h1).status_code == 404
    assert client.get("/api/v1/audit-logs", headers=h_admin).status_code == 404
    assert client.get("/api/v1/dashboard/overview", headers=h1).status_code == 403

    # 2. 平台管理员创建组织 A、项目 P1 与项目 P2，并配置组织与项目成员
    org_a = client.post(
        "/api/v1/organizations",
        headers=h_admin,
        json={"name": "研发一部", "slug": "rd-team-a", "description": "核心测试组织"},
    )
    assert org_a.status_code == 201
    org_a_id = org_a.json()["id"]

    proj_1 = client.post(
        "/api/v1/projects",
        headers=h_admin,
        json={"organization_id": org_a_id, "name": "支付中台", "key": "PAY", "description": "支付接口与回归"},
    )
    assert proj_1.status_code == 201
    proj_1_id = proj_1.json()["id"]

    proj_2 = client.post(
        "/api/v1/projects",
        headers=h_admin,
        json={"organization_id": org_a_id, "name": "风控系统", "key": "RISK"},
    )
    assert proj_2.status_code == 201
    proj_2_id = proj_2.json()["id"]

    # 将 owner1 与 tester2 加入组织 A，并将 owner1 设为 P1 owner、tester2 设为 P1 viewer
    assert client.post(f"/api/v1/organizations/{org_a_id}/members", headers=h_admin, json={"user_id": u1_id, "role": "member"}).status_code == 201
    assert client.post(f"/api/v1/organizations/{org_a_id}/members", headers=h_admin, json={"user_id": u2_id, "role": "member"}).status_code == 201
    assert client.post(f"/api/v1/projects/{proj_1_id}/members", headers=h_admin, json={"user_id": u1_id, "role": "owner"}).status_code == 201
    assert client.post(f"/api/v1/projects/{proj_1_id}/members", headers=h_admin, json={"user_id": u2_id, "role": "viewer"}).status_code == 201

    # 3. 跨组织与跨项目越权：outsider3 访问组织 A/项目 P1，tester2 访问未授权的 P2，统一返回 404
    assert client.get(f"/api/v1/organizations/{org_a_id}", headers=h3).status_code == 404
    assert client.get(f"/api/v1/projects/{proj_1_id}", headers=h3).status_code == 404
    assert client.get(f"/api/v1/projects/{proj_1_id}/environments", headers=h3).status_code == 404
    assert client.get(f"/api/v1/projects/{proj_1_id}/credentials", headers=h3).status_code == 404
    assert client.get(f"/api/v1/projects/{proj_2_id}", headers=h2).status_code == 404

    # 4. 工作台项目切换列表：仅返回当前用户有权限访问的活跃项目
    p_list_u2 = client.get("/api/v1/projects", headers=h2)
    assert p_list_u2.status_code == 200
    assert [p["id"] for p in p_list_u2.json()["items"]] == [proj_1_id]
    assert client.get("/api/v1/projects?include_archived=true", headers=h2).status_code == 403
    assert client.get("/api/v1/projects", headers=h3).json()["items"] == []

    # 5. 平台级治理（创建/归档/删除项目、组织级模型中心）仅允许平台管理员或组织管理员；
    #    项目级配置（成员/环境/凭据/授权目标/项目 AI 资源）允许授权项目维护者（owner）配置，但禁止 tester（h2）越权写操作
    assert client.patch(f"/api/v1/projects/{proj_1_id}/members/{u2_id}", headers=h_admin, json={"role": "tester"}).status_code == 200
    for non_admin_h in (h1, h2):
        assert client.post("/api/v1/projects", headers=non_admin_h, json={"organization_id": org_a_id, "name": "越权项目", "key": "ILLEGAL"}).status_code == 403
        assert client.patch(f"/api/v1/projects/{proj_1_id}", headers=non_admin_h, json={"name": "篡改名称"}).status_code == 403
        assert client.post(f"/api/v1/projects/{proj_1_id}/archive", headers=non_admin_h).status_code == 403
        assert client.delete(f"/api/v1/projects/{proj_1_id}", headers=non_admin_h).status_code == 403
        assert client.post(f"/api/v1/organizations/{org_a_id}/models", headers=non_admin_h, json={"name": "m", "model_id": "m"}).status_code == 403
    # tester 角色无权修改项目成员/环境/凭据/授权目标/MCP/Agent
    assert client.post(f"/api/v1/projects/{proj_1_id}/members", headers=h2, json={"user_id": u2_id, "role": "owner"}).status_code == 403
    assert client.post(f"/api/v1/projects/{proj_1_id}/environments", headers=h2, json={"name": "illegal", "base_url": "https://a.example"}).status_code == 403
    assert client.post(f"/api/v1/projects/{proj_1_id}/credentials", headers=h2, json={"name": "K", "kind": "api_key", "secret_value": "s"}).status_code == 403
    assert client.post(f"/api/v1/projects/{proj_1_id}/targets", headers=h2, json={"scheme": "https", "host": "a.example", "port": 443}).status_code == 403
    assert client.post(f"/api/v1/projects/{proj_1_id}/agents", headers=h2, json={"name": "越权Agent", "slug": "illegal-agent"}).status_code == 403
    # 项目 owner（h1）无需平台管理员即可配置本项目级 AI 资源（如导入本地 Skill）
    assert client.post(f"/api/v1/projects/{proj_1_id}/skills/import-local", headers=h1).status_code == 200

    # 6. 平台管理员完成环境、加密凭据与授权目标管理；成员可只读环境/目标供测试业务运行
    env_resp = client.post(
        f"/api/v1/projects/{proj_1_id}/environments",
        headers=h_admin,
        json={"name": "staging", "base_url": "https://staging.pay.example", "is_default": True},
    )
    assert env_resp.status_code == 201
    env_id = env_resp.json()["id"]
    assert client.delete(f"/api/v1/projects/{proj_1_id}/environments/{env_id}", headers=h_admin).status_code == 400
    assert len(client.get(f"/api/v1/projects/{proj_1_id}/environments", headers=h2).json()) == 1

    cred_resp = client.post(
        f"/api/v1/projects/{proj_1_id}/credentials",
        headers=h_admin,
        json={"name": "PAY_KEY", "kind": "api_key", "secret_value": "sk-secret-value-9999"},
    )
    assert cred_resp.status_code == 201
    cred_json = cred_resp.json()
    assert "sk-secret-value-9999" not in str(cred_json)
    assert "encrypted_value" not in cred_json
    assert cred_json["masked_value"] == "sk****99"

    with SessionLocal() as db:
        row = db.scalar(select(Credential).where(Credential.id == cred_json["id"]))
        assert row is not None
        assert row.encrypted_value != "sk-secret-value-9999"
        assert decrypt_secret(row.encrypted_value) == "sk-secret-value-9999"

    tgt = client.post(
        f"/api/v1/projects/{proj_1_id}/targets",
        headers=h_admin,
        json={"scheme": "https", "host": "staging.pay.example", "port": 443, "allow_active_scan": False},
    )
    assert tgt.status_code == 201

    # 7. 项目归档后，普通工作台成员不可访问也不可在列表中看到；管理员可查看并恢复
    assert client.post(f"/api/v1/projects/{proj_1_id}/archive", headers=h_admin).status_code == 200
    assert client.get("/api/v1/projects", headers=h2).json()["items"] == []
    assert client.get(f"/api/v1/projects/{proj_1_id}", headers=h2).status_code == 404
    assert client.get("/api/v1/projects?include_archived=true", headers=h_admin).json()["total"] == 2
    assert client.post(f"/api/v1/projects/{proj_1_id}/restore", headers=h_admin).status_code == 200
    assert [p["id"] for p in client.get("/api/v1/projects", headers=h2).json()["items"]] == [proj_1_id]

    # 8. 管理概览返回真实运行统计且不含产品面审计列表；底层内部安全留痕持续记录且绝不泄露凭据明文
    overview_resp = client.get("/api/v1/dashboard/overview", headers=h_admin)
    assert overview_resp.status_code == 200
    overview_body = overview_resp.json()
    assert "recent_audits" not in overview_body
    assert overview_body["organization_count"] >= 1
    assert overview_body["project_count"] >= 2
    assert overview_body["active_project_count"] >= 2

    with SessionLocal() as db:
        internal_audits = db.scalars(select(AuditLog).where(AuditLog.organization_id == org_a_id)).all()
        assert len(internal_audits) >= 5
        serialized = " ".join(f"{row.summary} {row.detail}" for row in internal_audits)
        assert "sk-secret-value-9999" not in serialized
