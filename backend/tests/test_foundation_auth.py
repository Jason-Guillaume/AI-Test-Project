"""P1 验收测试：基础工程、健康检查、认证、Token 过期/吊销、锁定、API Token 与 SSRF 防护。"""
from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.database import engine
from app.core.outbound_http import BlockedDestinationError, _pinned_requests
from app.core.security import create_access_token
from tests.conftest import register_and_login


def test_health_ready_and_table_count(client: TestClient) -> None:
    """验证 /healthz、/readyz、X-Request-ID 及真实 PostgreSQL 表数量（11 张 P1 业务表）。"""
    r_health = client.get("/healthz")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"
    assert r_health.headers.get("X-Request-ID")

    r_ready = client.get("/readyz")
    assert r_ready.status_code == 200
    assert r_ready.json()["status"] == "ready"

    with engine.connect() as conn:
        table_count = conn.execute(
            text(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_schema = 'public' AND table_name != 'alembic_version';"
            )
        ).scalar_one()
    assert table_count == 96  # +5：执行集、执行集成员、用例执行绑定、自动化资产、结果导入台账


def test_no_langgraph_dependency_in_v2_requirements() -> None:
    """强制红线：V2 requirements.txt 不得包含 langgraph 依赖声明。"""
    with open("requirements.txt", encoding="utf-8") as f:
        deps = [line.strip().lower() for line in f if line.strip() and not line.strip().startswith("#")]
    assert not any("langgraph" in dep for dep in deps)


def test_auth_logout_revokes_token_and_change_password_invalidates_all(client: TestClient) -> None:
    """验证自助注册接口已移除，以及登录、退出后 Token 立即失效、改密后历史 Token 全部失效。"""
    assert (
        client.post(
            "/api/v1/auth/register",
            json={"username": "no_reg", "email": "no_reg@example.com", "password": "UserPass123!"},
        ).status_code
        == 404
    )
    user_id, token1 = register_and_login(client, "alice", "alice@example.com")
    headers1 = {"Authorization": f"Bearer {token1}"}

    me = client.get("/api/v1/auth/me", headers=headers1)
    assert me.status_code == 200
    assert me.json()["username"] == "alice"

    # 退出登录 -> 原 token 必须立即失效
    r_out = client.post("/api/v1/auth/logout", headers=headers1)
    assert r_out.status_code == 204
    r_after_out = client.get("/api/v1/auth/me", headers=headers1)
    assert r_after_out.status_code == 401
    assert r_after_out.json()["code"] == "TOKEN_REVOKED"
    assert r_after_out.json()["request_id"]

    # 重新登录获取两个会话 token，修改密码后全部失效
    t2 = client.post("/api/v1/auth/login", json={"username": "alice", "password": "UserPass123!"}).json()["access_token"]
    t3 = client.post("/api/v1/auth/login", json={"username": "alice", "password": "UserPass123!"}).json()["access_token"]

    r_chg = client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {t2}"},
        json={"old_password": "UserPass123!", "new_password": "NewStrongPass456!"},
    )
    assert r_chg.status_code == 204
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {t2}"}).status_code == 401
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {t3}"}).status_code == 401

    # 过期 Token 测试
    expired_token, _, _ = create_access_token(user_id=user_id, token_version=2, expires_minutes=-1)
    r_exp = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {expired_token}"})
    assert r_exp.status_code == 401
    assert r_exp.json()["code"] == "TOKEN_EXPIRED"


def test_login_lockout_and_api_token_lifecycle(client: TestClient) -> None:
    """验证连续失败登录锁定与 API Token 创建/鉴权/吊销闭环。"""
    _, token = register_and_login(client, "bob", "bob@example.com")
    headers = {"Authorization": f"Bearer {token}"}

    # API Token 闭环
    r_tok = client.post("/api/v1/api-tokens", headers=headers, json={"name": "CI Token", "expires_days": 30})
    assert r_tok.status_code == 201
    plain = r_tok.json()["plain_token"]
    tok_id = r_tok.json()["id"]
    assert plain.startswith("atp_")

    # 使用 API Token 访问受保护端点
    r_me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {plain}"})
    assert r_me.status_code == 200
    assert r_me.json()["username"] == "bob"

    # 吊销 API Token 后立即失效
    assert client.delete(f"/api/v1/api-tokens/{tok_id}", headers=headers).status_code == 204
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {plain}"}).status_code == 401

    # 连续 5 次错误密码触发账号锁定（423）
    for _ in range(5):
        r_bad = client.post("/api/v1/auth/login", json={"username": "bob", "password": "WrongPassword!"})
        assert r_bad.status_code == 401
    r_locked = client.post("/api/v1/auth/login", json={"username": "bob", "password": "UserPass123!"})
    assert r_locked.status_code == 423
    assert r_locked.json()["code"] == "ACCOUNT_LOCKED"


def test_ssrf_guard_blocks_private_and_metadata_ips() -> None:
    """验证复用自 TestJam 的出站 HTTP SSRF 防护拦截内网与云元数据地址。"""
    for bad_url in [
        "http://127.0.0.1:8000/internal",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/admin",
    ]:
        with pytest.raises(BlockedDestinationError):
            _pinned_requests(httpx.Request("GET", bad_url))
