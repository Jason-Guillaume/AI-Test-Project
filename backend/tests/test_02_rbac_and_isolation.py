"""P1 验收测试：组织/项目/成员 RBAC、环境、加密凭据、授权目标、跨组织与跨项目越权防护与审计。"""
from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.crypto import decrypt_secret
from app.core.database import SessionLocal
from app.modules.projects.models import Credential
from tests.conftest import register_and_login


def test_org_project_rbac_and_cross_tenant_isolation(client: TestClient, admin_token: str) -> None:
    """完整验证：组织创建、项目创建、成员权限控制、跨组织与跨项目越权统一 404。"""
    u1_id, u1_tok = register_and_login(client, "owner1", "owner1@example.com")
    u2_id, u2_tok = register_and_login(client, "tester2", "tester2@example.com")
    u3_id, u3_tok = register_and_login(client, "outsider3", "outsider3@example.com")
    h1 = {"Authorization": f"Bearer {u1_tok}"}
    h2 = {"Authorization": f"Bearer {u2_tok}"}
    h3 = {"Authorization": f"Bearer {u3_tok}"}
    h_admin = {"Authorization": f"Bearer {admin_token}"}

    # 1. 非平台管理员访问 /users 必须返回 403
    assert client.get("/api/v1/users", headers=h1).status_code == 403
    assert client.get("/api/v1/users", headers=h_admin).status_code == 200

    # 2. owner1 创建组织 A 与项目 P1
    org_a = client.post(
        "/api/v1/organizations",
        headers=h1,
        json={"name": "研发一部", "slug": "rd-team-a", "description": "核心测试组织"},
    )
    assert org_a.status_code == 201
    org_a_id = org_a.json()["id"]

    proj_1 = client.post(
        "/api/v1/projects",
        headers=h1,
        json={"organization_id": org_a_id, "name": "支付中台", "key": "PAY", "description": "支付接口与回归"},
    )
    assert proj_1.status_code == 201
    proj_1_id = proj_1.json()["id"]

    # 3. 跨组织越权：outsider3 访问组织 A 及项目 P1 统一返回 404（隐藏资源存在性）
    assert client.get(f"/api/v1/organizations/{org_a_id}", headers=h3).status_code == 404
    assert client.get(f"/api/v1/projects/{proj_1_id}", headers=h3).status_code == 404
    assert client.get(f"/api/v1/projects/{proj_1_id}/environments", headers=h3).status_code == 404
    assert client.get(f"/api/v1/projects/{proj_1_id}/credentials", headers=h3).status_code == 404

    # 4. 将 tester2 加入组织 A（member）并加入项目 P1（viewer -> tester）
    assert (
        client.post(
            f"/api/v1/organizations/{org_a_id}/members",
            headers=h1,
            json={"user_id": u2_id, "role": "member"},
        ).status_code
        == 201
    )
    # 组织 member 不能直接创建项目（403）
    assert (
        client.post(
            "/api/v1/projects",
            headers=h2,
            json={"organization_id": org_a_id, "name": "越权项目", "key": "ILLEGAL"},
        ).status_code
        == 403
    )
    # 加入项目 P1 为 viewer：可读不可写
    assert (
        client.post(
            f"/api/v1/projects/{proj_1_id}/members",
            headers=h1,
            json={"user_id": u2_id, "role": "viewer"},
        ).status_code
        == 201
    )
    assert client.get(f"/api/v1/projects/{proj_1_id}", headers=h2).status_code == 200
    assert (
        client.post(
            f"/api/v1/projects/{proj_1_id}/environments",
            headers=h2,
            json={"name": "staging", "base_url": "https://staging.pay.example"},
        ).status_code
        == 403
    )

    # 升级为 tester：可创建环境，但不可创建凭据（仅 owner）
    assert (
        client.patch(
            f"/api/v1/projects/{proj_1_id}/members/{u2_id}",
            headers=h1,
            json={"role": "tester"},
        ).status_code
        == 200
    )
    env_resp = client.post(
        f"/api/v1/projects/{proj_1_id}/environments",
        headers=h2,
        json={"name": "staging", "base_url": "https://staging.pay.example", "is_default": True},
    )
    assert env_resp.status_code == 201
    env_id = env_resp.json()["id"]

    # 默认环境不可直接删除（400）
    assert client.delete(f"/api/v1/projects/{proj_1_id}/environments/{env_id}", headers=h1).status_code == 400

    # tester 不能创建凭据（403）
    assert (
        client.post(
            f"/api/v1/projects/{proj_1_id}/credentials",
            headers=h2,
            json={"name": "PAY_KEY", "kind": "api_key", "secret_value": "sk-secret-value-9999"},
        ).status_code
        == 403
    )

    # 5. owner1 创建加密凭据：响应严格脱敏，数据库落盘为密文且可正确解密
    cred_resp = client.post(
        f"/api/v1/projects/{proj_1_id}/credentials",
        headers=h1,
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

    # 6. 授权出站目标管理 + 归档/恢复项目 + 操作审计日志验证
    tgt = client.post(
        f"/api/v1/projects/{proj_1_id}/targets",
        headers=h1,
        json={"scheme": "https", "host": "staging.pay.example", "port": 443, "allow_active_scan": False},
    )
    assert tgt.status_code == 201

    assert client.post(f"/api/v1/projects/{proj_1_id}/archive", headers=h1).status_code == 200
    assert client.post(f"/api/v1/projects/{proj_1_id}/restore", headers=h1).status_code == 200

    audits = client.get(f"/api/v1/audit-logs?organization_id={org_a_id}", headers=h1)
    assert audits.status_code == 200
    assert audits.json()["total"] >= 5
    # 审计日志里绝不能出现凭据明文
    assert "sk-secret-value-9999" not in audits.text

    # 7. 跨项目越权：在组织 A 下再建项目 P2，tester2 未加入 P2 时访问 P2 必须返回 404
    proj_2 = client.post(
        "/api/v1/projects",
        headers=h1,
        json={"organization_id": org_a_id, "name": "风控系统", "key": "RISK"},
    )
    assert proj_2.status_code == 201
    proj_2_id = proj_2.json()["id"]
    assert client.get(f"/api/v1/projects/{proj_2_id}", headers=h2).status_code == 404
