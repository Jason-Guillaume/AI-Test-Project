"""业务流程闭环：执行集、用例执行绑定、代码优先自动化资产与导入台账，结果重试语义，流水线归档时间。

不删除任何既有表与列：测试计划表保留为只读历史元数据（不再提供创建/执行入口），
用例既有 api_definition_id / scenario_id 映射迁移为类型化绑定（provenance=migrated），原列保留供回滚。

Revision ID: add_business_workflow_closure
Revises: add_rag_ecosystem_cols
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "add_business_workflow_closure"
down_revision: str | Sequence[str] | None = "add_rag_ecosystem_cols"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSONB = postgresql.JSONB(astext_type=sa.Text())


def _ts(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable, server_default=None if nullable else sa.func.now())


def _create_execution_sets() -> None:
    op.create_table(
        "test_execution_sets",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("source_plan_id", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True, index=True),
        _ts("created_at"),
        _ts("updated_at"),
    )
    op.create_table(
        "test_execution_set_members",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("set_id", sa.Integer(), sa.ForeignKey("test_execution_sets.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("case_id", sa.Integer(), sa.ForeignKey("test_cases.id", ondelete="CASCADE"), nullable=True, index=True),
        sa.Column("suite_id", sa.Integer(), sa.ForeignKey("test_suites.id", ondelete="CASCADE"), nullable=True, index=True),
        sa.Column("include_children", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        _ts("created_at"),
        sa.UniqueConstraint("set_id", "case_id", name="uq_execution_set_member_case"),
        sa.UniqueConstraint("set_id", "suite_id", name="uq_execution_set_member_suite"),
        sa.CheckConstraint("(case_id IS NULL) <> (suite_id IS NULL)", name="ck_execution_set_member_target"),
    )


def _create_links_and_automation() -> None:
    op.create_table(
        "test_case_execution_links",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("case_id", sa.Integer(), sa.ForeignKey("test_cases.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("asset_type", sa.String(32), nullable=False),
        sa.Column("asset_id", sa.Integer(), nullable=False),
        sa.Column("asset_revision", sa.String(64), nullable=False, server_default=""),
        sa.Column("coverage_role", sa.String(16), nullable=False, server_default="full"),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("provenance", sa.String(24), nullable=False, server_default="manual"),
        sa.Column("note", sa.String(255), nullable=False, server_default=""),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        _ts("created_at"),
        _ts("updated_at"),
        sa.UniqueConstraint("case_id", "asset_type", "asset_id", name="uq_case_execution_link"),
    )
    op.create_index("ix_case_execution_links_asset", "test_case_execution_links", ["project_id", "asset_type", "asset_id"])
    op.create_table(
        "automation_tests",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("source_key", sa.String(200), nullable=False),
        sa.Column("framework", sa.String(32), nullable=False, server_default="pytest"),
        sa.Column("canonical_key", sa.String(500), nullable=False),
        sa.Column("parameter_key", sa.String(255), nullable=False, server_default=""),
        sa.Column("display_name", sa.String(500), nullable=False, server_default=""),
        sa.Column("source_path", sa.String(500), nullable=False, server_default=""),
        sa.Column("labels", _JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("explicit_case_keys", _JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("alias_of_id", sa.Integer(), sa.ForeignKey("automation_tests.id", ondelete="SET NULL"), nullable=True),
        sa.Column("last_git_sha", sa.String(64), nullable=False, server_default=""),
        sa.Column("last_branch", sa.String(160), nullable=False, server_default=""),
        sa.Column("last_status", sa.String(24), nullable=False, server_default=""),
        _ts("first_seen_at"),
        _ts("last_seen_at"),
        sa.UniqueConstraint("project_id", "source_key", "canonical_key", "parameter_key", name="uq_automation_test_identity"),
    )
    op.create_table(
        "automation_ingestions",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("source_key", sa.String(200), nullable=False),
        sa.Column("run_identity", sa.String(200), nullable=False),
        sa.Column("input_checksum", sa.String(64), nullable=False),
        sa.Column("parser_version", sa.String(32), nullable=False),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("test_runs.id", ondelete="SET NULL"), nullable=True, index=True),
        sa.Column("git_sha", sa.String(64), nullable=False, server_default=""),
        sa.Column("branch", sa.String(160), nullable=False, server_default=""),
        sa.Column("logical_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_asset_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("unresolved_json", _JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        _ts("created_at"),
        sa.UniqueConstraint("project_id", "source_key", "run_identity", "input_checksum", name="uq_automation_ingestion"),
    )


_MIGRATE_LEGACY_LINKS = """
INSERT INTO test_case_execution_links (project_id, case_id, asset_type, asset_id, coverage_role, status, provenance, note)
SELECT c.project_id, c.id, '{asset_type}', c.{column}, 'full', 'active', 'migrated', '由用例旧字段 {column} 迁移'
FROM test_cases c
WHERE c.{column} IS NOT NULL AND c.deleted_at IS NULL
ON CONFLICT ON CONSTRAINT uq_case_execution_link DO NOTHING
"""


def upgrade() -> None:
    _create_execution_sets()
    _create_links_and_automation()
    op.add_column("test_results", sa.Column("automation_test_id", sa.Integer(), nullable=True))
    op.create_index("ix_test_results_automation_test_id", "test_results", ["automation_test_id"])
    op.add_column("test_results", sa.Column("attempt_no", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("test_results", sa.Column("is_final", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column(
        "test_results",
        sa.Column("executed_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column("pipelines", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(_MIGRATE_LEGACY_LINKS.format(asset_type="api_definition", column="api_definition_id"))
    op.execute(_MIGRATE_LEGACY_LINKS.format(asset_type="scenario", column="scenario_id"))


def downgrade() -> None:
    op.drop_column("pipelines", "archived_at")
    op.drop_column("test_results", "executed_by")
    op.drop_column("test_results", "is_final")
    op.drop_column("test_results", "attempt_no")
    op.drop_index("ix_test_results_automation_test_id", table_name="test_results")
    op.drop_column("test_results", "automation_test_id")
    op.drop_table("automation_ingestions")
    op.drop_table("automation_tests")
    op.drop_index("ix_case_execution_links_asset", table_name="test_case_execution_links")
    op.drop_table("test_case_execution_links")
    op.drop_table("test_execution_set_members")
    op.drop_table("test_execution_sets")
