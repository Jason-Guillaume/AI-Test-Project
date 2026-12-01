"""测试管理资产体系、用例生成审核闭环与业务场景扩展表

Revision ID: 0004_test_mgmt_domain
Revises: 0003_p4_p5_ai
Create Date: 2026-12-01 13:30:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0004_test_mgmt_domain"
down_revision: Union[str, Sequence[str], None] = "0005_native_local_execution"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. 新建测试需求表
    op.create_table(
        "test_requirements",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(length=80), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("source_type", sa.String(length=32), nullable=False, server_default="manual"),
        sa.Column("source_ref", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("priority", sa.String(length=16), nullable=False, server_default="P2"),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="active"),
        sa.Column("tags", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("knowledge_refs", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_test_requirements_project_id", "test_requirements", ["project_id"])
    op.create_index("ix_test_requirements_project_code", "test_requirements", ["project_id", "code"])
    op.create_index("ix_test_requirements_archived_at", "test_requirements", ["archived_at"])
    op.create_index("ix_test_requirements_deleted_at", "test_requirements", ["deleted_at"])

    # 2. 新建测试范围表（树形结构）
    op.create_table(
        "test_scopes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("requirement_id", sa.Integer(), nullable=True),
        sa.Column("parent_id", sa.Integer(), nullable=True),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("scope_type", sa.String(length=32), nullable=False, server_default="module"),
        sa.Column("in_scope", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("out_of_scope", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["parent_id"], ["test_scopes.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requirement_id"], ["test_requirements.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_test_scopes_project_id", "test_scopes", ["project_id"])
    op.create_index("ix_test_scopes_requirement_id", "test_scopes", ["requirement_id"])
    op.create_index("ix_test_scopes_parent_id", "test_scopes", ["parent_id"])
    op.create_index("ix_test_scopes_deleted_at", "test_scopes", ["deleted_at"])

    # 3. 新建测试策略表
    op.create_table(
        "test_strategies",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("requirement_id", sa.Integer(), nullable=True),
        sa.Column("scope_id", sa.Integer(), nullable=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("objectives", sa.Text(), nullable=False, server_default=""),
        sa.Column("test_types", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("entry_criteria", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("exit_criteria", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("risks", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="active"),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requirement_id"], ["test_requirements.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["scope_id"], ["test_scopes.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_test_strategies_project_id", "test_strategies", ["project_id"])
    op.create_index("ix_test_strategies_requirement_id", "test_strategies", ["requirement_id"])
    op.create_index("ix_test_strategies_scope_id", "test_strategies", ["scope_id"])
    op.create_index("ix_test_strategies_deleted_at", "test_strategies", ["deleted_at"])

    # 4. 新建用例/测试点生成批次表
    op.create_table(
        "case_generation_batches",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("requirement_id", sa.Integer(), nullable=True),
        sa.Column("scope_id", sa.Integer(), nullable=True),
        sa.Column("strategy_id", sa.Integer(), nullable=True),
        sa.Column("target_type", sa.String(length=24), nullable=False, server_default="test_case"),
        sa.Column("source_type", sa.String(length=32), nullable=False, server_default="agent"),
        sa.Column("source_summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("knowledge_refs", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("agent_session_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending_review"),
        sa.Column("total_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("accepted_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rejected_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("committed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requirement_id"], ["test_requirements.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["scope_id"], ["test_scopes.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["strategy_id"], ["test_strategies.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_case_generation_batches_project_id", "case_generation_batches", ["project_id"])
    op.create_index("ix_case_generation_batches_requirement_id", "case_generation_batches", ["requirement_id"])
    op.create_index("ix_case_generation_batches_agent_session_id", "case_generation_batches", ["agent_session_id"])

    # 5. 新建测试点表
    op.create_table(
        "test_points",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("requirement_id", sa.Integer(), nullable=True),
        sa.Column("scope_id", sa.Integer(), nullable=True),
        sa.Column("strategy_id", sa.Integer(), nullable=True),
        sa.Column("generation_batch_id", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("category", sa.String(length=48), nullable=False, server_default="functional"),
        sa.Column("priority", sa.String(length=16), nullable=False, server_default="P2"),
        sa.Column("review_status", sa.String(length=24), nullable=False, server_default="approved"),
        sa.Column("tags", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("knowledge_refs", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["generation_batch_id"], ["case_generation_batches.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requirement_id"], ["test_requirements.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["scope_id"], ["test_scopes.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["strategy_id"], ["test_strategies.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_test_points_project_id", "test_points", ["project_id"])
    op.create_index("ix_test_points_requirement_id", "test_points", ["requirement_id"])
    op.create_index("ix_test_points_scope_id", "test_points", ["scope_id"])
    op.create_index("ix_test_points_strategy_id", "test_points", ["strategy_id"])
    op.create_index("ix_test_points_generation_batch_id", "test_points", ["generation_batch_id"])
    op.create_index("ix_test_points_deleted_at", "test_points", ["deleted_at"])

    # 6. 新建业务场景版本快照表
    op.create_table(
        "business_scenario_revisions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("scenario_id", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("changed_by", sa.Integer(), nullable=True),
        sa.Column("change_note", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["changed_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["scenario_id"], ["business_scenarios.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_business_scenario_revisions_scenario_id", "business_scenario_revisions", ["scenario_id"])

    # 7. 新建用例/测试点生成草稿表
    op.create_table(
        "case_generation_drafts",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("batch_id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("draft_type", sa.String(length=24), nullable=False, server_default="test_case"),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"),
        sa.Column("review_status", sa.String(length=24), nullable=False, server_default="pending"),
        sa.Column("review_comment", sa.Text(), nullable=False, server_default=""),
        sa.Column("reviewed_by", sa.Integer(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duplicate_case_id", sa.Integer(), nullable=True),
        sa.Column("duplicate_point_id", sa.Integer(), nullable=True),
        sa.Column("similarity_score", sa.Float(), nullable=False, server_default="0"),
        sa.Column("committed_point_id", sa.Integer(), nullable=True),
        sa.Column("committed_case_id", sa.Integer(), nullable=True),
        sa.Column("committed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["batch_id"], ["case_generation_batches.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["committed_case_id"], ["test_cases.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["committed_point_id"], ["test_points.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["duplicate_case_id"], ["test_cases.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["duplicate_point_id"], ["test_points.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["reviewed_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_case_generation_drafts_batch_id", "case_generation_drafts", ["batch_id"])
    op.create_index("ix_case_generation_drafts_project_id", "case_generation_drafts", ["project_id"])
    op.create_index("ix_case_generation_drafts_batch_status", "case_generation_drafts", ["batch_id", "review_status"])

    # 8. 扩展既有表字段
    op.add_column("test_suites", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_test_suites_deleted_at", "test_suites", ["deleted_at"])

    op.add_column("business_scenarios", sa.Column("preconditions", sa.Text(), nullable=False, server_default=""))
    op.add_column("business_scenarios", sa.Column("setup_steps", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"))
    op.add_column("business_scenarios", sa.Column("teardown_steps", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"))
    op.add_column("business_scenarios", sa.Column("assertions", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"))
    op.add_column("business_scenarios", sa.Column("tags", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"))
    op.add_column("business_scenarios", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_business_scenarios_deleted_at", "business_scenarios", ["deleted_at"])

    op.add_column("test_cases", sa.Column("requirement_id", sa.Integer(), nullable=True))
    op.add_column("test_cases", sa.Column("scope_id", sa.Integer(), nullable=True))
    op.add_column("test_cases", sa.Column("test_point_id", sa.Integer(), nullable=True))
    op.add_column("test_cases", sa.Column("generation_batch_id", sa.Integer(), nullable=True))
    op.add_column("test_cases", sa.Column("category", sa.String(length=64), nullable=False, server_default="functional"))
    op.add_column("test_cases", sa.Column("knowledge_refs", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"))
    op.create_foreign_key("fk_test_cases_requirement_id", "test_cases", "test_requirements", ["requirement_id"], ["id"], ondelete="SET NULL")
    op.create_foreign_key("fk_test_cases_scope_id", "test_cases", "test_scopes", ["scope_id"], ["id"], ondelete="SET NULL")
    op.create_foreign_key("fk_test_cases_test_point_id", "test_cases", "test_points", ["test_point_id"], ["id"], ondelete="SET NULL")
    op.create_foreign_key("fk_test_cases_generation_batch_id", "test_cases", "case_generation_batches", ["generation_batch_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_test_cases_requirement_id", "test_cases", ["requirement_id"])
    op.create_index("ix_test_cases_scope_id", "test_cases", ["scope_id"])
    op.create_index("ix_test_cases_test_point_id", "test_cases", ["test_point_id"])
    op.create_index("ix_test_cases_generation_batch_id", "test_cases", ["generation_batch_id"])

    op.add_column("test_plans", sa.Column("version", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("test_plans", sa.Column("execution_mode", sa.String(length=16), nullable=False, server_default="serial"))
    op.add_column("test_plans", sa.Column("max_concurrency", sa.Integer(), nullable=False, server_default="4"))
    op.add_column("test_plans", sa.Column("execution_params", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"))
    op.add_column("test_plans", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("test_plans", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_test_plans_archived_at", "test_plans", ["archived_at"])
    op.create_index("ix_test_plans_deleted_at", "test_plans", ["deleted_at"])

    op.add_column("test_plan_items", sa.Column("scope_id", sa.Integer(), nullable=True))
    op.add_column("test_plan_items", sa.Column("scenario_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_test_plan_items_scope_id", "test_plan_items", "test_scopes", ["scope_id"], ["id"], ondelete="CASCADE")
    op.create_foreign_key("fk_test_plan_items_scenario_id", "test_plan_items", "business_scenarios", ["scenario_id"], ["id"], ondelete="CASCADE")


def downgrade() -> None:
    op.drop_constraint("fk_test_plan_items_scenario_id", "test_plan_items", type_="foreignkey")
    op.drop_constraint("fk_test_plan_items_scope_id", "test_plan_items", type_="foreignkey")
    op.drop_column("test_plan_items", "scenario_id")
    op.drop_column("test_plan_items", "scope_id")

    op.drop_index("ix_test_plans_deleted_at", table_name="test_plans")
    op.drop_index("ix_test_plans_archived_at", table_name="test_plans")
    op.drop_column("test_plans", "deleted_at")
    op.drop_column("test_plans", "archived_at")
    op.drop_column("test_plans", "execution_params")
    op.drop_column("test_plans", "max_concurrency")
    op.drop_column("test_plans", "execution_mode")
    op.drop_column("test_plans", "version")

    op.drop_index("ix_test_cases_generation_batch_id", table_name="test_cases")
    op.drop_index("ix_test_cases_test_point_id", table_name="test_cases")
    op.drop_index("ix_test_cases_scope_id", table_name="test_cases")
    op.drop_index("ix_test_cases_requirement_id", table_name="test_cases")
    op.drop_constraint("fk_test_cases_generation_batch_id", "test_cases", type_="foreignkey")
    op.drop_constraint("fk_test_cases_test_point_id", "test_cases", type_="foreignkey")
    op.drop_constraint("fk_test_cases_scope_id", "test_cases", type_="foreignkey")
    op.drop_constraint("fk_test_cases_requirement_id", "test_cases", type_="foreignkey")
    op.drop_column("test_cases", "knowledge_refs")
    op.drop_column("test_cases", "category")
    op.drop_column("test_cases", "generation_batch_id")
    op.drop_column("test_cases", "test_point_id")
    op.drop_column("test_cases", "scope_id")
    op.drop_column("test_cases", "requirement_id")

    op.drop_index("ix_business_scenarios_deleted_at", table_name="business_scenarios")
    op.drop_column("business_scenarios", "deleted_at")
    op.drop_column("business_scenarios", "tags")
    op.drop_column("business_scenarios", "assertions")
    op.drop_column("business_scenarios", "teardown_steps")
    op.drop_column("business_scenarios", "setup_steps")
    op.drop_column("business_scenarios", "preconditions")

    op.drop_index("ix_test_suites_deleted_at", table_name="test_suites")
    op.drop_column("test_suites", "deleted_at")

    op.drop_table("case_generation_drafts")
    op.drop_table("business_scenario_revisions")
    op.drop_table("test_points")
    op.drop_table("case_generation_batches")
    op.drop_table("test_strategies")
    op.drop_table("test_scopes")
    op.drop_table("test_requirements")
