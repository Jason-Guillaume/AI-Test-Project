"""执行完整性与资产追溯增强迁移（C0–C6 增量可逆变更）。

变更内容：
1. test_case_execution_links 增加 is_required（必选绑定标记）与 version（绑定版本）；
2. test_runs 与 test_results 增加 version（并发控制与乐观锁版本）；
3. reports 增加部分唯一索引 uq_reports_case_run_active，保障单次用例运行最多生成一份活跃终态报告；
4. automation_tests 增加 source_repo_id / source_local_project_id 外键，并将唯一约束升级为包含 framework；
5. automation_ingestions 增加 amendment_no 与 reconciliation_json，将唯一约束收敛至 (project_id, source_key, run_identity, amendment_no)。

Revision ID: add_execution_integrity
Revises: add_business_workflow_closure
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "add_execution_integrity"
down_revision: str | Sequence[str] | None = "add_business_workflow_closure"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSONB = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.add_column(
        "test_case_execution_links",
        sa.Column("is_required", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "test_case_execution_links",
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )

    op.add_column(
        "test_runs",
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "test_results",
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )

    op.create_index(
        "uq_reports_case_run_active",
        "reports",
        ["run_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL AND run_id IS NOT NULL AND report_type = 'case_run'"),
    )

    op.add_column(
        "automation_tests",
        sa.Column("source_repo_id", sa.Integer(), sa.ForeignKey("git_repositories.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column(
        "automation_tests",
        sa.Column("source_local_project_id", sa.Integer(), sa.ForeignKey("local_projects.id", ondelete="SET NULL"), nullable=True),
    )
    op.drop_constraint("uq_automation_test_identity", "automation_tests", type_="unique")
    op.create_unique_constraint(
        "uq_automation_test_identity_v2",
        "automation_tests",
        ["project_id", "source_key", "framework", "canonical_key", "parameter_key"],
    )

    op.add_column(
        "automation_ingestions",
        sa.Column("amendment_no", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "automation_ingestions",
        sa.Column("reconciliation_json", _JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.drop_constraint("uq_automation_ingestion", "automation_ingestions", type_="unique")
    op.create_unique_constraint(
        "uq_automation_ingestion_run_scope",
        "automation_ingestions",
        ["project_id", "source_key", "run_identity", "amendment_no"],
    )


def downgrade() -> None:
    op.drop_constraint("uq_automation_ingestion_run_scope", "automation_ingestions", type_="unique")
    op.create_unique_constraint(
        "uq_automation_ingestion",
        "automation_ingestions",
        ["project_id", "source_key", "run_identity", "input_checksum"],
    )
    op.drop_column("automation_ingestions", "reconciliation_json")
    op.drop_column("automation_ingestions", "amendment_no")

    op.drop_constraint("uq_automation_test_identity_v2", "automation_tests", type_="unique")
    op.create_unique_constraint(
        "uq_automation_test_identity",
        "automation_tests",
        ["project_id", "source_key", "canonical_key", "parameter_key"],
    )
    op.drop_column("automation_tests", "source_local_project_id")
    op.drop_column("automation_tests", "source_repo_id")

    op.drop_index("uq_reports_case_run_active", table_name="reports")

    op.drop_column("test_results", "version")
    op.drop_column("test_runs", "version")

    op.drop_column("test_case_execution_links", "version")
    op.drop_column("test_case_execution_links", "is_required")
