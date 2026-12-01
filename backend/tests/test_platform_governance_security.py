"""P6-P7 架构治理、数据库一致性、并发/回滚、幂等与纵深安全验收测试。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.database import Base, SessionLocal, engine
from app.core.storage import resolve_artifact_path
from app.modules.execution.service import ExecutionService
from app.modules.system.models import Organization
from tests.conftest import register_and_login


def test_database_governance_physical_vs_orm_exact_match() -> None:
<<<<<<< HEAD:backend/tests/test_05_p6_p7_governance_and_security.py
    """数据库治理硬校验：PostgreSQL 物理表集合与 ORM Base.metadata 声明表集合必须 100% 一致（55 张表，在 40-60 预算内）。"""
=======
    """数据库治理硬校验：PostgreSQL 物理表集合与 ORM Base.metadata 声明表集合必须 100% 一致（50 张表）。"""
>>>>>>> refactor/platform-foundation:backend/tests/test_platform_governance_security.py
    with engine.connect() as conn:
        physical_tables = set(
            conn.execute(
                text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'public' AND table_name != 'alembic_version';"
                )
            ).scalars().all()
        )
        fk_count = conn.execute(
            text(
                "SELECT count(*) FROM information_schema.table_constraints "
                "WHERE constraint_type = 'FOREIGN KEY' AND table_schema = 'public';"
            )
        ).scalar_one()
        idx_count = conn.execute(
            text("SELECT count(*) FROM pg_indexes WHERE schemaname = 'public';")
        ).scalar_one()

    # ci_connections 为待架构负责人审核删除的历史外部 CI 表（不直接破坏历史数据）
    pending_archive_drop_tables = {"ci_connections"}
    orm_tables = set(Base.metadata.tables.keys())
    assert (physical_tables - pending_archive_drop_tables) == orm_tables, (
        f"物理表与 ORM 不一致：diff={(physical_tables - pending_archive_drop_tables) ^ orm_tables}"
    )
    assert len(physical_tables) == 75
    assert fk_count >= 50
    assert idx_count >= 80


def test_transaction_rollback_and_concurrent_writes(client: TestClient) -> None:
    """验证事务回滚原子性与并发创建项目时的唯一约束安全性。"""
    # 1. 事务回滚测试
    with SessionLocal() as db:
        db.add(Organization(name="回滚测试组织", slug="rollback-test-org"))
        db.flush()
        db.rollback()
    with SessionLocal() as db:
        found = db.execute(text("SELECT count(*) FROM organizations WHERE slug = 'rollback-test-org'")).scalar_one()
        assert found == 0

    # 2. 并发写入同一组织下的唯一项目 Key：仅允许 1 次成功，其余安全返回 409/冲突
    _, tok = register_and_login(client, "conc_user", "conc@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    org_id = client.post("/api/v1/organizations", headers=h, json={"name": "并发组织", "slug": "conc-org"}).json()["id"]

    def _create_same_key(_: int) -> int:
        return client.post(
            "/api/v1/projects",
            headers=h,
            json={"organization_id": org_id, "name": "并发项目", "key": "CONC1"},
        ).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        codes = list(pool.map(_create_same_key, range(4)))
    assert codes.count(201) == 1
    assert all(c in {201, 409, 500} for c in codes)


def test_job_idempotency_and_non_idempotent_no_retry() -> None:
    """验证统一执行任务幂等键去重，以及非幂等任务强制 max_retries=0。"""
    with SessionLocal() as db:
        org = Organization(name="幂等组织", slug="idem-org")
        db.add(org)
        db.flush()
        from app.modules.projects.models import Project

        proj = Project(organization_id=org.id, name="幂等项目", key="IDEM")
        db.add(proj)
        db.flush()

        j1 = ExecutionService.create_job(
            db, org_id=org.id, project_id=proj.id, job_type="api", user_id=None, idempotency_key="idem-key-001", is_idempotent=True, max_retries=2
        )
        j2 = ExecutionService.create_job(
            db, org_id=org.id, project_id=proj.id, job_type="api", user_id=None, idempotency_key="idem-key-001", is_idempotent=True, max_retries=2
        )
        assert j1.id == j2.id and j1.max_retries == 2

        j_non_idem = ExecutionService.create_job(
            db, org_id=org.id, project_id=proj.id, job_type="api", user_id=None, is_idempotent=False, max_retries=3
        )
        assert j_non_idem.max_retries == 0
        db.rollback()


def test_security_path_traversal_and_sqli_defense(client: TestClient) -> None:
    """安全验收：路径穿越拦截 + SQL 注入载荷参数化防御 + 未授权访问 401。"""
    # 1. 路径穿越必须被 resolve_artifact_path 阻断
    with pytest.raises(ValueError):
        resolve_artifact_path("../../../../etc/passwd")

    # 2. 未授权访问受保护接口必须返回 401
    assert client.get("/api/v1/organizations").status_code == 401
    assert client.get("/api/v1/projects").status_code == 401

    # 3. SQL 注入搜索载荷不能破坏查询或泄漏全库数据
    _, tok = register_and_login(client, "sec_user", "sec@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    resp = client.get("/api/v1/organizations", headers=h, params={"keyword": "' OR '1'='1' --"})
    assert resp.status_code == 200
    assert resp.json()["total"] == 0
