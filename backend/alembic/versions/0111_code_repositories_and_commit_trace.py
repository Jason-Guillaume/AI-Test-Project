"""新增项目级代码仓库绑定（云效 Codeup）及执行版本追溯字段。

本迁移在 0110 之后向前追加，不改写任何已发布迁移：
- 新增 automation_code_repository 表：独立保存项目级 Codeup 仓库地址、标识、默认分支、
  加密只读访问令牌及连通诊断状态，与 Jenkins MCP 凭据及 Jenkins 拉代码凭据隔离。
- 为 automation_project 增加 code_repository_id 与 checkout_param_config，复用既有
  repository_url / repository_id / default_branch 列，完全兼容存量自动化项目。
- 为 automation_execution 增加仓库快照、触发时解析的目标提交 SHA（expected_commit_sha）、
  构建完成后实际检出的提交 SHA（actual_commit_sha）、比对状态（commit_match_status）、
  检出提示（checkout_warning）与本次运行关联标识（platform_run_token）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0111"
down_revision = "0110"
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


def _indexes(table: str) -> set[str]:
    """返回指定表已存在的索引名集合。"""
    if table not in _tables():
        return set()
    return {item["name"] for item in _inspector().get_indexes(table)}


def _add_column(table: str, column: sa.Column) -> None:
    """幂等加列，避免部分环境已补列时重复报错。"""
    if column.name not in _columns(table):
        op.add_column(table, column)


def upgrade() -> None:
    """创建代码仓库表并扩展自动化项目与执行记录的版本追溯字段。"""
    tables = _tables()

    if "automation_code_repository" not in tables:
        op.create_table(
            "automation_code_repository",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "project_id",
                sa.Integer(),
                sa.ForeignKey("project.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("name", sa.String(120), nullable=False, comment="代码仓库名称"),
            sa.Column(
                "provider",
                sa.String(30),
                nullable=False,
                server_default=sa.text("'CODEUP'"),
                comment="代码托管平台：CODEUP",
            ),
            sa.Column(
                "api_base_url",
                sa.String(300),
                nullable=False,
                server_default=sa.text("'https://openapi-rdc.aliyuncs.com'"),
                comment="云效 Codeup OpenAPI 地址",
            ),
            sa.Column(
                "organization_id",
                sa.String(100),
                nullable=False,
                server_default=sa.text("''"),
                comment="云效企业组织 ID",
            ),
            sa.Column(
                "repository_id",
                sa.String(255),
                nullable=False,
                server_default=sa.text("''"),
                comment="Codeup 仓库 ID 或路径标识",
            ),
            sa.Column(
                "repository_url",
                sa.String(500),
                nullable=False,
                server_default=sa.text("''"),
                comment="代码仓库地址",
            ),
            sa.Column(
                "default_branch",
                sa.String(200),
                nullable=False,
                server_default=sa.text("''"),
                comment="项目选定的默认分支",
            ),
            sa.Column(
                "remote_default_branch",
                sa.String(200),
                nullable=True,
                comment="远端 Codeup 仓库默认分支",
            ),
            sa.Column(
                "access_token_encrypted",
                sa.Text(),
                nullable=True,
                comment="Codeup 只读个人访问令牌密文",
            ),
            sa.Column(
                "connection_status",
                sa.String(20),
                nullable=False,
                server_default=sa.text("'unknown'"),
                comment="连通状态：unknown、connected、error",
            ),
            sa.Column("last_checked_at", sa.DateTime(), nullable=True, comment="最近检测时间"),
            sa.Column("last_error", sa.String(500), nullable=True, comment="最近一次检测错误（已脱敏）"),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column(
                "created_by",
                sa.Integer(),
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("deleted_at", sa.DateTime(), nullable=True, comment="软删除时间"),
            sa.Column(
                "deleted_by",
                sa.Integer(),
                sa.ForeignKey("user.id", name="fk_code_repo_deleted_by_user", ondelete="SET NULL"),
                nullable=True,
                comment="删除操作人",
            ),
            sa.Column("deletion_reason", sa.String(500), nullable=True, comment="删除原因"),
            sa.Column("deletion_batch_id", sa.String(36), nullable=True, comment="删除批次 ID"),
            comment="项目级代码仓库接入配置（云效 Codeup 只读查询与分支追溯）",
        )
        op.create_index(
            "ix_automation_code_repository_project_id",
            "automation_code_repository",
            ["project_id"],
        )
        op.create_index(
            "uq_automation_code_repository_project_name_live",
            "automation_code_repository",
            ["project_id", "name"],
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
        )

    if "automation_project" in tables:
        _add_column(
            "automation_project",
            sa.Column(
                "code_repository_id",
                sa.Integer(),
                sa.ForeignKey("automation_code_repository.id", ondelete="SET NULL"),
                nullable=True,
                comment="绑定的项目级代码仓库 ID",
            ),
        )
        _add_column(
            "automation_project",
            sa.Column(
                "checkout_param_config",
                sa.JSON(),
                nullable=True,
                comment="仓库/分支/提交传递给流水线 Job 的参数映射配置",
            ),
        )
        if "ix_automation_project_code_repository_id" not in _indexes("automation_project"):
            op.create_index(
                "ix_automation_project_code_repository_id",
                "automation_project",
                ["code_repository_id"],
            )

    if "automation_execution" in tables:
        _add_column(
            "automation_execution",
            sa.Column(
                "code_repository_id",
                sa.Integer(),
                sa.ForeignKey("automation_code_repository.id", ondelete="SET NULL"),
                nullable=True,
                comment="本次执行使用的代码仓库 ID",
            ),
        )
        _add_column(
            "automation_execution",
            sa.Column(
                "repository_name",
                sa.String(120),
                nullable=False,
                server_default=sa.text("''"),
                comment="触发时快照的代码仓库名称",
            ),
        )
        _add_column(
            "automation_execution",
            sa.Column(
                "repository_url",
                sa.String(500),
                nullable=False,
                server_default=sa.text("''"),
                comment="触发时快照的代码仓库地址",
            ),
        )
        _add_column(
            "automation_execution",
            sa.Column(
                "expected_commit_sha",
                sa.String(64),
                nullable=False,
                server_default=sa.text("''"),
                comment="触发前从代码仓库解析的目标分支提交 SHA",
            ),
        )
        _add_column(
            "automation_execution",
            sa.Column(
                "actual_commit_sha",
                sa.String(64),
                nullable=False,
                server_default=sa.text("''"),
                comment="构建完成后从远端构建回传的实际检出 SHA",
            ),
        )
        _add_column(
            "automation_execution",
            sa.Column(
                "commit_match_status",
                sa.String(20),
                nullable=False,
                server_default=sa.text("'UNKNOWN'"),
                comment="提交核对结果：MATCHED、MISMATCH、UNREPORTED、UNKNOWN",
            ),
        )
        _add_column(
            "automation_execution",
            sa.Column(
                "checkout_warning",
                sa.String(500),
                nullable=False,
                server_default=sa.text("''"),
                comment="版本检出或提交不一致的可操作提示",
            ),
        )
        _add_column(
            "automation_execution",
            sa.Column(
                "platform_run_token",
                sa.String(64),
                nullable=True,
                comment="本次平台执行唯一关联标识（用于并发构建核对）",
            ),
        )
        if "ix_automation_execution_code_repository_id" not in _indexes("automation_execution"):
            op.create_index(
                "ix_automation_execution_code_repository_id",
                "automation_execution",
                ["code_repository_id"],
            )


def downgrade() -> None:
    """无代码仓库数据时回滚 0111 结构；存在仓库记录时拒绝降级防丢数。"""
    tables = _tables()
    conn = op.get_bind()
    if "automation_code_repository" in tables:
        repo_count = conn.execute(sa.text("SELECT count(*) FROM automation_code_repository")).scalar_one()
        if repo_count:
            raise RuntimeError("0111 无法安全降级：存在项目代码仓库配置，请恢复数据库备份")

    if "automation_execution" in tables:
        if "ix_automation_execution_code_repository_id" in _indexes("automation_execution"):
            op.drop_index("ix_automation_execution_code_repository_id", table_name="automation_execution")
        for col_name in (
            "platform_run_token",
            "checkout_warning",
            "commit_match_status",
            "actual_commit_sha",
            "expected_commit_sha",
            "repository_url",
            "repository_name",
            "code_repository_id",
        ):
            if col_name in _columns("automation_execution"):
                op.drop_column("automation_execution", col_name)

    if "automation_project" in tables:
        if "ix_automation_project_code_repository_id" in _indexes("automation_project"):
            op.drop_index("ix_automation_project_code_repository_id", table_name="automation_project")
        for col_name in ("checkout_param_config", "code_repository_id"):
            if col_name in _columns("automation_project"):
                op.drop_column("automation_project", col_name)

    if "automation_code_repository" in tables:
        for index_name in (
            "uq_automation_code_repository_project_name_live",
            "ix_automation_code_repository_project_id",
        ):
            if index_name in _indexes("automation_code_repository"):
                op.drop_index(index_name, table_name="automation_code_repository")
        op.drop_table("automation_code_repository")
