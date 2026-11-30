"""新增代码仓库 Git HTTP 用户名认证字段，并移除全项目出站白名单表。

本迁移在 0112 之后向前追加，不改写任何历史迁移：
- 为 automation_code_repository 增加 auth_username 字段，支持通用 Git HTTP 用户名/密码接入
  （密码加密复用既有 access_token_encrypted 列）。
- 删除全项目不再使用的 project_outbound_target 表。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0113"
down_revision = "0112"
branch_labels = None
depends_on = None


def _inspector():
    """获取当前数据库连接的元数据检查器。"""
    return sa.inspect(op.get_bind())


def _tables() -> set[str]:
    """返回当前库已存在的表名集合。"""
    return set(_inspector().get_table_names())


def _columns(table: str) -> set[str]:
    """返回指定表已存在的列名集合。"""
    if table not in _tables():
        return set()
    return {item["name"] for item in _inspector().get_columns(table)}


def upgrade() -> None:
    """扩展代码仓库表支持 Git HTTP 用户名，并删除项目出站白名单表。"""
    tables = _tables()

    if "automation_code_repository" in tables and "auth_username" not in _columns("automation_code_repository"):
        op.add_column(
            "automation_code_repository",
            sa.Column(
                "auth_username",
                sa.String(200),
                nullable=False,
                server_default=sa.text("''"),
                comment="Git HTTP 认证用户名",
            ),
        )

    # 幂等删除出站白名单表，同时清理残留软删除记录索引（随表级联删除）。
    if "project_outbound_target" in tables:
        op.drop_table("project_outbound_target")


def downgrade() -> None:
    """回滚 0113：恢复项目出站白名单表结构，并在无 Git HTTP 仓库数据时移除 auth_username 列。"""
    tables = _tables()
    conn = op.get_bind()

    if "automation_code_repository" in tables and "auth_username" in _columns("automation_code_repository"):
        git_http_count = conn.execute(
            sa.text("SELECT count(*) FROM automation_code_repository WHERE provider = 'GIT_HTTP'"),
        ).scalar_one()
        if git_http_count:
            raise RuntimeError("0113 无法安全降级：存在 Git HTTP 代码仓库配置，请恢复数据库备份")
        op.drop_column("automation_code_repository", "auth_username")

    if "project_outbound_target" not in tables:
        op.create_table(
            "project_outbound_target",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("project_id", sa.Integer(), sa.ForeignKey("project.id", ondelete="CASCADE"), nullable=False),
            sa.Column("scheme", sa.String(8), nullable=False),
            sa.Column("host", sa.String(253), nullable=False),
            sa.Column("port", sa.Integer(), nullable=False),
            sa.Column("is_production", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("approved_by", sa.Integer(), sa.ForeignKey("user.id"), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("deleted_at", sa.DateTime(), nullable=True),
            sa.Column("deleted_by", sa.Integer(), sa.ForeignKey("user.id", ondelete="SET NULL"), nullable=True),
            sa.Column("deletion_reason", sa.String(500), nullable=True),
            sa.Column("deletion_batch_id", sa.String(36), nullable=True),
            comment="项目出站目标、协议端口及生产目标授权",
        )
        op.create_index("ix_project_outbound_target_project_id", "project_outbound_target", ["project_id"])
        op.create_index(
            "uq_project_outbound_target_live",
            "project_outbound_target",
            ["project_id", "scheme", "host", "port"],
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
        )
