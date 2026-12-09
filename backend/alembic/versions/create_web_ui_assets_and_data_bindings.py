"""新增可复用 Web UI 步骤资产表与数据工厂资产绑定表。"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "create_web_ui_assets_and_data_bindings"
down_revision = "harden_execution_security"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "web_ui_assets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("start_url", sa.String(length=1000), nullable=False, server_default=""),
        sa.Column("steps_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("page_object_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("auth_profile_id", sa.Integer(), sa.ForeignKey("web_auth_profiles.id", ondelete="SET NULL"), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("is_archived", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("project_id", "name", name="uq_web_ui_asset_project_name"),
    )
    op.create_index("ix_web_ui_assets_project_id", "web_ui_assets", ["project_id"])
    op.create_index("ix_web_ui_assets_is_archived", "web_ui_assets", ["is_archived"])
    op.create_index("ix_web_ui_assets_project_archived", "web_ui_assets", ["project_id", "is_archived"])

    op.create_table(
        "data_asset_bindings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("asset_kind", sa.String(length=24), nullable=False),
        sa.Column("asset_id", sa.Integer(), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=False),
        sa.Column("param_alias", sa.String(length=80), nullable=False, server_default=""),
        sa.Column("note", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("project_id", "asset_kind", "asset_id", "target_type", "target_id", name="uq_data_asset_binding"),
    )
    op.create_index("ix_data_asset_bindings_project_id", "data_asset_bindings", ["project_id"])
    op.create_index("ix_data_asset_bindings_target", "data_asset_bindings", ["project_id", "target_type", "target_id"])


def downgrade() -> None:
    op.drop_index("ix_data_asset_bindings_target", table_name="data_asset_bindings")
    op.drop_index("ix_data_asset_bindings_project_id", table_name="data_asset_bindings")
    op.drop_table("data_asset_bindings")
    op.drop_index("ix_web_ui_assets_project_archived", table_name="web_ui_assets")
    op.drop_index("ix_web_ui_assets_is_archived", table_name="web_ui_assets")
    op.drop_index("ix_web_ui_assets_project_id", table_name="web_ui_assets")
    op.drop_table("web_ui_assets")
