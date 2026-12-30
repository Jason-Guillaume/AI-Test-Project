"""Alembic 迁移版本号长度、唯一性与真实 PostgreSQL 升级降级验证测试。"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy import create_engine, inspect, text

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
VERSIONS_DIR = BACKEND_DIR / "alembic" / "versions"
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from gate_checks import validate_alembic_revisions  # noqa: E402

DEFAULT_TEST_DB_URL = "postgresql+psycopg://atp_v2:atp_v2_dev_pass@127.0.0.1:5433/testplatform_v2_test"


def _run_alembic(args: list[str], db_url: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.update(
        {
            "DATABASE_URL": db_url,
            "ENVIRONMENT": "test",
            "SECRET_KEY": "test-v2-secret-key-at-least-32-characters-long",
        }
    )
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_alembic_revisions_length_and_uniqueness() -> None:
    """所有迁移 revision 必须 <= 32 字符、全局唯一且仅存在单一 head。"""
    errors = validate_alembic_revisions(VERSIONS_DIR, max_length=32)
    assert errors == [], f"Alembic 迁移校验失败: {errors}"


def test_alembic_revisions_rejects_overlong_and_duplicate(tmp_path: Path) -> None:
    """校验器必须拦截超过 32 字符与重复 revision。"""
    (tmp_path / "m_a.py").write_text(
        'revision = "create_web_ui_assets_and_data_bindings"\ndown_revision = None\n',
        encoding="utf-8",
    )
    (tmp_path / "m_b.py").write_text(
        'revision = "dup_rev"\ndown_revision = "create_web_ui_assets_and_data_bindings"\n',
        encoding="utf-8",
    )
    (tmp_path / "m_c.py").write_text(
        'revision = "dup_rev"\ndown_revision = "dup_rev"\n',
        encoding="utf-8",
    )
    errors = validate_alembic_revisions(tmp_path, max_length=32)
    assert any("超 32 字符" in err for err in errors)
    assert any("重复" in err for err in errors)


def test_postgres_varchar32_historical_upgrade_downgrade_and_reupgrade() -> None:
    """使用真实 PostgreSQL VARCHAR(32) 版本表验证历史库升级、空库初始化、降级与再升级。"""
    db_url = os.getenv("TEST_DATABASE_URL", DEFAULT_TEST_DB_URL)
    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))

        # 1. 模拟历史库：升级至 harden_execution_security
        res = _run_alembic(["upgrade", "harden_execution_security"], db_url)
        assert res.returncode == 0, f"升级历史基线失败:\n{res.stdout}\n{res.stderr}"

        with engine.connect() as conn:
            max_len = conn.execute(
                text(
                    "SELECT character_maximum_length FROM information_schema.columns "
                    "WHERE table_schema='public' AND table_name='alembic_version' AND column_name='version_num'"
                )
            ).scalar_one()
            current_ver = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert max_len == 32
        assert current_ver == "harden_execution_security"

        # 2. 历史库升级至 Web 资产版本（真实 VARCHAR(32) 约束下）
        res = _run_alembic(["upgrade", "add_web_assets_and_bindings"], db_url)
        assert res.returncode == 0, f"历史库升级 head 失败:\n{res.stdout}\n{res.stderr}"

        tables = set(inspect(engine).get_table_names())
        assert "web_ui_assets" in tables
        assert "data_asset_bindings" in tables
        with engine.connect() as conn:
            head_ver = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert head_ver == "add_web_assets_and_bindings"
        assert len(head_ver) <= 32

        # 3. 降级 1 步并确认表已清理
        res = _run_alembic(["downgrade", "-1"], db_url)
        assert res.returncode == 0, f"downgrade -1 失败:\n{res.stdout}\n{res.stderr}"
        tables_after_down = set(inspect(engine).get_table_names())
        assert "web_ui_assets" not in tables_after_down
        assert "data_asset_bindings" not in tables_after_down

        # 4. 升级至 pipeline_attempt_history 并验证 attempts 列升降级
        res = _run_alembic(["upgrade", "pipeline_attempt_history"], db_url)
        assert res.returncode == 0, f"升级 pipeline_attempt_history 失败:\n{res.stdout}\n{res.stderr}"
        tables_after_reup = set(inspect(engine).get_table_names())
        assert "web_ui_assets" in tables_after_reup
        assert "data_asset_bindings" in tables_after_reup

        assert "attempts" in {c["name"] for c in inspect(engine).get_columns("pipeline_step_runs")}
        res = _run_alembic(["downgrade", "-1"], db_url)
        assert res.returncode == 0, res.stderr
        assert "attempts" not in {c["name"] for c in inspect(engine).get_columns("pipeline_step_runs")}
        assert "web_ui_assets" in inspect(engine).get_table_names()

        # 4b. 升级至 add_knowledge_center_tables 与最新 head（add_defect_cause_share_att）验证升降级
        res = _run_alembic(["upgrade", "add_knowledge_center_tables"], db_url)
        assert res.returncode == 0, res.stderr
        assert "attempts" in {c["name"] for c in inspect(engine).get_columns("pipeline_step_runs")}
        assert {"knowledge_sections", "knowledge_summaries"}.issubset(set(inspect(engine).get_table_names()))
        res = _run_alembic(["downgrade", "-1"], db_url)
        assert res.returncode == 0, res.stderr
        assert "knowledge_sections" not in inspect(engine).get_table_names()

        res = _run_alembic(["upgrade", "head"], db_url)
        assert res.returncode == 0, res.stderr
        assert "root_cause" in {c["name"] for c in inspect(engine).get_columns("defects")}
        assert "include_attachments" in {c["name"] for c in inspect(engine).get_columns("defect_share_batches")}
        res = _run_alembic(["downgrade", "-1"], db_url)
        assert res.returncode == 0, res.stderr
        assert "root_cause" not in {c["name"] for c in inspect(engine).get_columns("defects")}
        assert "include_attachments" not in {c["name"] for c in inspect(engine).get_columns("defect_share_batches")}
        assert "verification_status" in {c["name"] for c in inspect(engine).get_columns("knowledge_summaries")}
        res = _run_alembic(["downgrade", "-1"], db_url)
        assert res.returncode == 0, res.stderr
        assert "verification_status" not in {c["name"] for c in inspect(engine).get_columns("knowledge_summaries")}
        res = _run_alembic(["upgrade", "head"], db_url)
        assert res.returncode == 0, res.stderr

        # 5. 空库全量初始化到 head
        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
        res = _run_alembic(["upgrade", "head"], db_url)
        assert res.returncode == 0, f"空库初始化 head 失败:\n{res.stdout}\n{res.stderr}"
        with engine.connect() as conn:
            fresh_ver = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert fresh_ver == "add_defect_cause_share_att"
    finally:
        _run_alembic(["upgrade", "head"], db_url)
        engine.dispose()
