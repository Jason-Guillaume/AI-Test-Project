"""加密执行快照、操作围栏、不可变报告修订与显式证据审核迁移。

变更内容：
1. 新增 execution_snapshots 表（与公开视图物理隔离的认证加密执行快照）；
2. 新增 execution_operation_claims 表（持久化 Worker 所有权与非幂等操作派发状态围栏）；
3. 新增 test_case_evidence_reviews 表（版本化、可追溯的人工覆盖范围审核记录）；
4. jobs 增加 claim_token；test_runs 增加 intent_digest / current_report_id / amended_at；
5. reports 增加 revision_no / is_current / supersedes_report_id / publication_status /
   amendment_reason / amended_at / snapshot_json，并将部分唯一索引升级为仅约束当前活跃修订。

Revision ID: harden_execution_security
Revises: add_execution_integrity
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "harden_execution_security"
down_revision: str | Sequence[str] | None = "add_execution_integrity"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSONB = postgresql.JSONB(astext_type=sa.Text())
_TZ_DT = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column("jobs", sa.Column("claim_token", sa.String(64), nullable=False, server_default=""))

    op.add_column("test_runs", sa.Column("intent_digest", sa.String(64), nullable=True))
    op.add_column("test_runs", sa.Column("current_report_id", sa.Integer(), nullable=True))
    op.add_column("test_runs", sa.Column("amended_at", _TZ_DT, nullable=True))
    op.create_foreign_key(
        "fk_test_runs_current_report_id",
        "test_runs",
        "reports",
        ["current_report_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.add_column("reports", sa.Column("revision_no", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("reports", sa.Column("is_current", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column(
        "reports",
        sa.Column("supersedes_report_id", sa.Integer(), sa.ForeignKey("reports.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column(
        "reports",
        sa.Column("publication_status", sa.String(24), nullable=False, server_default="published"),
    )
    op.add_column(
        "reports",
        sa.Column("amendment_reason", sa.String(500), nullable=False, server_default=""),
    )
    op.add_column("reports", sa.Column("amended_at", _TZ_DT, nullable=True))
    op.add_column(
        "reports",
        sa.Column("snapshot_json", _JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    )

    op.drop_index("uq_reports_case_run_active", table_name="reports")
    op.create_index(
        "uq_reports_case_run_current",
        "reports",
        ["run_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL AND run_id IS NOT NULL AND report_type = 'case_run' AND is_current IS TRUE"),
    )
    op.create_index(
        "uq_reports_run_revision",
        "reports",
        ["run_id", "report_type", "revision_no"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL AND run_id IS NOT NULL"),
    )

    # 回填存量 case_run 报告指针，确保历史运行与当前报告一致
    op.execute(
        sa.text(
            "UPDATE test_runs tr SET current_report_id = r.id "
            "FROM reports r "
            "WHERE r.run_id = tr.id AND r.report_type = 'case_run' "
            "AND r.deleted_at IS NULL AND r.is_current IS TRUE AND tr.current_report_id IS NULL"
        )
    )

    op.create_table(
        "execution_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("test_runs.id", ondelete="CASCADE"), nullable=True),
        sa.Column("job_id", sa.Integer(), sa.ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("schema_version", sa.String(32), nullable=False, server_default="exec-snapshot-v1"),
        sa.Column("purpose", sa.String(48), nullable=False, server_default="case_run_execution"),
        sa.Column("effective_config_version", sa.String(64), nullable=False),
        sa.Column("manifest_digest", sa.String(64), nullable=False),
        sa.Column("key_id", sa.String(32), nullable=False, server_default="primary"),
        sa.Column("ciphertext", sa.Text(), nullable=False),
        sa.Column("credential_refs_json", _JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", _TZ_DT, nullable=False, server_default=sa.text("now()")),
        sa.Column("revoked_at", _TZ_DT, nullable=True),
    )
    op.create_index("ix_exec_snapshots_project_run", "execution_snapshots", ["project_id", "run_id"])
    op.create_index("ix_exec_snapshots_job", "execution_snapshots", ["job_id"])

    op.create_table(
        "execution_operation_claims",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("test_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("job_id", sa.Integer(), sa.ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("operation_key", sa.String(160), nullable=False),
        sa.Column("claim_token", sa.String(64), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("state", sa.String(24), nullable=False, server_default="claimed"),
        sa.Column("is_idempotent", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("intended_config_version", sa.String(64), nullable=False, server_default=""),
        sa.Column("observed_config_version", sa.String(64), nullable=False, server_default=""),
        sa.Column("block_reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("claimed_at", _TZ_DT, nullable=False, server_default=sa.text("now()")),
        sa.Column("dispatched_at", _TZ_DT, nullable=True),
        sa.Column("committed_at", _TZ_DT, nullable=True),
    )
    op.create_index("uq_exec_op_claims_run_op", "execution_operation_claims", ["run_id", "operation_key"], unique=True)
    op.create_index("ix_exec_op_claims_job_state", "execution_operation_claims", ["job_id", "state"])

    op.create_table(
        "test_case_evidence_reviews",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("case_id", sa.Integer(), sa.ForeignKey("test_cases.id", ondelete="CASCADE"), nullable=False),
        sa.Column("link_id", sa.Integer(), nullable=True),
        sa.Column("link_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("result_id", sa.Integer(), sa.ForeignKey("test_results.id", ondelete="CASCADE"), nullable=False),
        sa.Column("case_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("asset_revision", sa.String(64), nullable=False, server_default=""),
        sa.Column("approved_coverage_role", sa.String(16), nullable=False, server_default="full"),
        sa.Column("reason", sa.String(500), nullable=False, server_default=""),
        sa.Column("reviewed_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", _TZ_DT, nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_evidence_reviews_case_result", "test_case_evidence_reviews", ["project_id", "case_id", "result_id"])


def downgrade() -> None:
    op.drop_index("ix_evidence_reviews_case_result", table_name="test_case_evidence_reviews")
    op.drop_table("test_case_evidence_reviews")

    op.drop_index("ix_exec_op_claims_job_state", table_name="execution_operation_claims")
    op.drop_index("uq_exec_op_claims_run_op", table_name="execution_operation_claims")
    op.drop_table("execution_operation_claims")

    op.drop_index("ix_exec_snapshots_job", table_name="execution_snapshots")
    op.drop_index("ix_exec_snapshots_project_run", table_name="execution_snapshots")
    op.drop_table("execution_snapshots")

    op.drop_index("uq_reports_run_revision", table_name="reports")
    op.drop_index("uq_reports_case_run_current", table_name="reports")
    op.create_index(
        "uq_reports_case_run_active",
        "reports",
        ["run_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL AND run_id IS NOT NULL AND report_type = 'case_run'"),
    )

    op.drop_column("reports", "snapshot_json")
    op.drop_column("reports", "amended_at")
    op.drop_column("reports", "amendment_reason")
    op.drop_column("reports", "publication_status")
    op.drop_column("reports", "supersedes_report_id")
    op.drop_column("reports", "is_current")
    op.drop_column("reports", "revision_no")

    op.drop_constraint("fk_test_runs_current_report_id", "test_runs", type_="foreignkey")
    op.drop_column("test_runs", "amended_at")
    op.drop_column("test_runs", "current_report_id")
    op.drop_column("test_runs", "intent_digest")

    op.drop_column("jobs", "claim_token")
