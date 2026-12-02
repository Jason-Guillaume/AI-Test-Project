"""V2 后端 pytest 全局夹具（使用独立 PostgreSQL 测试库 testplatform_v2_test）。"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text

from alembic import command

# 强制指向 V2 独立测试库，绝不触碰旧库 testplatform_dev
TEST_DB_URL = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://atp_v2:atp_v2_dev_pass@127.0.0.1:5433/testplatform_v2_test",
)
os.environ["DATABASE_URL"] = TEST_DB_URL
os.environ["ENVIRONMENT"] = "test"
os.environ["SCRIPT_ISOLATION_BACKEND"] = "process_fixture"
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
    """每个测试用例前等待后台执行线程排空并清理全部业务表数据，保证测试相互独立。"""
    from app.modules.agents.task_orchestrator import TaskOrchestrator
    from app.modules.execution.engine import execution_engine

    TaskOrchestrator.wait_all_idle(timeout=10.0)
    execution_engine.wait_idle(timeout=10.0)
    with engine.begin() as conn:
        tables = conn.execute(
            text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public' AND table_name != 'alembic_version';"
            )
        ).scalars().all()
        if tables:
            joined = ", ".join(f'"{t}"' for t in tables)
            conn.execute(text(f"TRUNCATE TABLE {joined} RESTART IDENTITY CASCADE;"))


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
    """创建普通用户账号并登录（平台已关闭自助注册，统一由管理员/夹具开通账号）。"""
    with SessionLocal() as db:
        user = User(
            username=username,
            email=email,
            full_name=username,
            password_hash=hash_password(password),
            is_active=True,
            is_admin=False,
        )
        db.add(user)
        db.commit()
        uid = user.id
    r2 = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r2.status_code == 200, r2.text
    return uid, r2.json()["access_token"]


def create_admin_and_login(client: TestClient, username: str, email: str, password: str = "AdminPass123!") -> tuple[int, str]:
    """创建平台管理员并登录（用于系统管理后台权限边界下的组织/项目测试夹具初始化）。"""
    with SessionLocal() as db:
        u = User(
            username=username,
            email=email,
            full_name=username,
            password_hash=hash_password(password),
            is_active=True,
            is_admin=True,
        )
        db.add(u)
        db.commit()
        uid = u.id
    r2 = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r2.status_code == 200, r2.text
    return uid, r2.json()["access_token"]


def ensure_admin_headers(client: TestClient) -> dict[str, str]:
    """幂等获取平台管理员请求头，用于为普通测试用户初始化组织与项目夹具。"""
    with SessionLocal() as db:
        existing = db.query(User).filter(User.username == "fixture_admin").first()
        if existing is None:
            db.add(
                User(
                    username="fixture_admin",
                    email="fixture_admin@example.com",
                    full_name="夹具管理员",
                    password_hash=hash_password("AdminPass123!"),
                    is_active=True,
                    is_admin=True,
                )
            )
            db.commit()
    r = client.post("/api/v1/auth/login", json={"username": "fixture_admin", "password": "AdminPass123!"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}
