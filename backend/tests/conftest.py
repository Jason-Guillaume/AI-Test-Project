"""V2 后端 pytest 全局夹具（使用独立 PostgreSQL 测试库 testplatform_v2_test）。"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text

# 强制指向 V2 独立测试库，绝不触碰旧库 testplatform_dev
TEST_DB_URL = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://root:root@127.0.0.1:5432/testplatform_v2_test",
)
os.environ["DATABASE_URL"] = TEST_DB_URL
os.environ["ENVIRONMENT"] = "test"
os.environ["SECRET_KEY"] = "test-v2-secret-key-at-least-32-characters-long"

from app.core.database import SessionLocal, engine  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.main import create_app  # noqa: E402
from app.modules.system.models import User  # noqa: E402

BACKEND_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session", autouse=True)
def migrate_test_db() -> None:
    """从空库执行全新 Alembic upgrade head，验证迁移脚本完整性。"""
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")


@pytest.fixture(autouse=True)
def clean_tables() -> None:
    """每个测试用例前清理全部业务表数据，保证测试相互独立。"""
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE TABLE authorized_targets, credentials, environments, "
                "project_members, projects, audit_logs, api_tokens, "
                "organization_members, organizations, revoked_tokens, users "
                "RESTART IDENTITY CASCADE;"
            )
        )


@pytest.fixture()
def client() -> TestClient:
    return TestClient(create_app())


@pytest.fixture()
def admin_token(client: TestClient) -> str:
    with SessionLocal() as db:
        db.add(
            User(
                username="admin",
                email="admin@example.com",
                full_name="平台管理员",
                password_hash=hash_password("AdminPass123!"),
                is_active=True,
                is_admin=True,
            )
        )
        db.commit()
    resp = client.post("/api/v1/auth/login", json={"username": "admin", "password": "AdminPass123!"})
    assert resp.status_code == 200
    return resp.json()["access_token"]


def register_and_login(client: TestClient, username: str, email: str, password: str = "UserPass123!") -> tuple[int, str]:
    r1 = client.post(
        "/api/v1/auth/register",
        json={"username": username, "email": email, "password": password, "full_name": username},
    )
    assert r1.status_code == 201, r1.text
    r2 = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r2.status_code == 200, r2.text
    return r1.json()["id"], r2.json()["access_token"]
