"""将流水线接入切换为项目级 MCP 连接并归档云效 Flow 与 Dagu 旧绑定。

本迁移只向前追加：
- 为 automation_integration_config 增加 MCP 地址、认证方式、用户名、密文凭据、能力与工具映射列。
- 为 automation_project 增加 binding_status 与 legacy_provider_type，将旧绑定项目标为待重新绑定。
- 为 automation_pipeline 增加 integration_config_id，明确每条流水线绑定的连接与远端任务。
- 为 automation_execution 增加 mcp_queue_id、mcp_build_number、sync_stopped、legacy_provider_type；
  对旧平台在途运行保留最后已知状态并标记已停止同步，完整保留历史运行、报告和附件。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0110"
down_revision = "0109"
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
    """新增流水线 MCP 接入结构并归档云效 Flow / Dagu 历史绑定。"""
    tables = _tables()
    if "automation_integration_config" not in tables:
        return

    # 1. automation_integration_config 扩展项目级 MCP 连接字段
    _add_column(
        "automation_integration_config",
        sa.Column("mcp_endpoint", sa.String(1000), nullable=True, comment="MCP Streamable HTTP 地址"),
    )
    _add_column(
        "automation_integration_config",
        sa.Column(
            "mcp_auth_type", sa.String(20), nullable=False,
            server_default=sa.text("'none'"), comment="认证方式：none、bearer 或 basic",
        ),
    )
    _add_column(
        "automation_integration_config",
        sa.Column("mcp_username", sa.String(200), nullable=True, comment="Basic 认证用户名"),
    )
    _add_column(
        "automation_integration_config",
        sa.Column("mcp_secret_encrypted", sa.Text(), nullable=True, comment="MCP Token / API Token 密文"),
    )
    _add_column(
        "automation_integration_config",
        sa.Column(
            "mcp_server_profile", sa.String(40), nullable=False,
            server_default=sa.text("'jenkins'"), comment="平台适配模板：jenkins 或 custom",
        ),
    )
    _add_column(
        "automation_integration_config",
        sa.Column("mcp_tool_mapping", sa.JSON(), nullable=True, comment="可扩展的工具名与参数映射"),
    )
    _add_column(
        "automation_integration_config",
        sa.Column(
            "connection_status", sa.String(20), nullable=False,
            server_default=sa.text("'unknown'"), comment="连接状态：unknown、connected、error、archived",
        ),
    )
    _add_column(
        "automation_integration_config",
        sa.Column(
            "executable_ready", sa.Boolean(), nullable=False,
            server_default=sa.false(), comment="是否具备可执行流水线所需的全部 MCP 工具",
        ),
    )
    _add_column(
        "automation_integration_config",
        sa.Column(
            "discovered_tools_json", sa.JSON(), nullable=False,
            server_default=sa.text("'[]'"), comment="最近一次检测发现的 MCP 工具摘要",
        ),
    )
    _add_column(
        "automation_integration_config",
        sa.Column(
            "capabilities_json", sa.JSON(), nullable=False,
            server_default=sa.text("'{}'"), comment="能力评估与缺失必需工具明细",
        ),
    )
    _add_column(
        "automation_integration_config",
        sa.Column("last_checked_at", sa.DateTime(), nullable=True, comment="最近一次连接检测时间"),
    )
    _add_column(
        "automation_integration_config",
        sa.Column("last_error", sa.String(500), nullable=True, comment="最近一次检测错误（已脱敏）"),
    )

    # 2. automation_project 增加待重新绑定状态与原平台名称
    if "automation_project" in tables:
        _add_column(
            "automation_project",
            sa.Column(
                "binding_status", sa.String(20), nullable=False,
                server_default=sa.text("'BOUND'"), comment="绑定状态：BOUND 或 REBIND_REQUIRED",
            ),
        )
        _add_column(
            "automation_project",
            sa.Column("legacy_provider_type", sa.String(20), nullable=True, comment="归档前的原平台名称"),
        )

    # 3. automation_pipeline 明确绑定连接 ID
    if "automation_pipeline" in tables:
        _add_column(
            "automation_pipeline",
            sa.Column(
                "integration_config_id",
                sa.Integer(),
                sa.ForeignKey("automation_integration_config.id", ondelete="SET NULL"),
                nullable=True,
                comment="流水线绑定的接入连接 ID",
            ),
        )
        if "ix_automation_pipeline_integration_config_id" not in _indexes("automation_pipeline"):
            op.create_index(
                "ix_automation_pipeline_integration_config_id",
                "automation_pipeline",
                ["integration_config_id"],
            )

    # 4. automation_execution 增加 MCP 队列/构建标识与停止同步标记
    if "automation_execution" in tables:
        _add_column(
            "automation_execution",
            sa.Column("mcp_queue_id", sa.String(120), nullable=True, comment="MCP 远端队列项标识"),
        )
        _add_column(
            "automation_execution",
            sa.Column("mcp_build_number", sa.String(64), nullable=True, comment="MCP 远端构建号"),
        )
        _add_column(
            "automation_execution",
            sa.Column(
                "sync_stopped", sa.Boolean(), nullable=False,
                server_default=sa.false(), comment="是否已停止外部状态同步",
            ),
        )
        _add_column(
            "automation_execution",
            sa.Column("legacy_provider_type", sa.String(20), nullable=True, comment="归档前的原平台名称"),
        )
        exec_indexes = _indexes("automation_execution")
        if "ix_automation_execution_mcp_queue" not in exec_indexes:
            op.create_index(
                "ix_automation_execution_mcp_queue",
                "automation_execution",
                ["integration_config_id", "mcp_queue_id"],
            )
        if "ix_automation_execution_mcp_build" not in exec_indexes:
            op.create_index(
                "ix_automation_execution_mcp_build",
                "automation_execution",
                ["integration_config_id", "external_pipeline_id", "mcp_build_number"],
            )

    # 5. 归档旧绑定：停用旧连接、标记旧项目为待重新绑定、保留历史运行和报告关联
    conn = op.get_bind()
    config_cols = _columns("automation_integration_config")
    if {"provider_type", "enabled", "connection_status", "executable_ready"}.issubset(config_cols):
        conn.execute(sa.text(
            "UPDATE automation_integration_config "
            "SET enabled = false, connection_status = 'archived', executable_ready = false "
            "WHERE provider_type IN ('YUNXIAO', 'DAGU', 'LEGACY')"
        ))

    if "automation_project" in tables:
        project_cols = _columns("automation_project")
        if {"integration_config_id", "binding_status", "legacy_provider_type", "enabled"}.issubset(project_cols):
            # 保留原平台名称并标记待重新绑定；不得自动指向任何新连接。
            conn.execute(sa.text(
                "UPDATE automation_project AS ap "
                "SET binding_status = 'REBIND_REQUIRED', "
                "    legacy_provider_type = COALESCE(ap.legacy_provider_type, cfg.provider_type), "
                "    enabled = false "
                "FROM automation_integration_config AS cfg "
                "WHERE ap.integration_config_id = cfg.id "
                "  AND cfg.provider_type IN ('YUNXIAO', 'DAGU', 'LEGACY')"
            ))

    if "automation_pipeline" in tables and "automation_project" in tables:
        pipeline_cols = _columns("automation_pipeline")
        if {"automation_project_id", "integration_config_id"}.issubset(pipeline_cols):
            conn.execute(sa.text(
                "UPDATE automation_pipeline AS pl "
                "SET integration_config_id = ap.integration_config_id "
                "FROM automation_project AS ap "
                "WHERE pl.automation_project_id = ap.id "
                "  AND pl.integration_config_id IS NULL"
            ))

    if "automation_execution" in tables:
        exec_cols = _columns("automation_execution")
        if {"provider_type", "sync_stopped", "legacy_provider_type"}.issubset(exec_cols):
            # 保留旧平台所有历史运行与原平台名；在途记录保留最后已知状态并标记已停止同步。
            conn.execute(sa.text(
                "UPDATE automation_execution "
                "SET legacy_provider_type = COALESCE(legacy_provider_type, provider_type), "
                "    sync_stopped = true "
                "WHERE provider_type IN ('YUNXIAO', 'DAGU', 'LEGACY')"
            ))
            if {"status", "stop_requested_at", "next_dispatch_at", "error_message"}.issubset(exec_cols):
                conn.execute(sa.text(
                    "UPDATE automation_execution "
                    "SET stop_requested_at = NULL, "
                    "    next_dispatch_at = NULL, "
                    "    error_message = CASE "
                    "      WHEN COALESCE(error_message, '') = '' THEN '原平台已下线，已停止同步，保留最后已知状态' "
                    "      ELSE error_message "
                    "    END "
                    "WHERE provider_type IN ('YUNXIAO', 'DAGU', 'LEGACY') "
                    "  AND (status IN ('PENDING', 'RUNNING') OR stop_requested_at IS NOT NULL)"
                ))


def downgrade() -> None:
    """无 MCP 数据时回滚 0110 结构；存在 MCP 连接或执行数据时拒绝降级防丢数。"""
    tables = _tables()
    conn = op.get_bind()
    if "automation_integration_config" in tables and "provider_type" in _columns("automation_integration_config"):
        mcp_configs = conn.execute(sa.text(
            "SELECT count(*) FROM automation_integration_config WHERE provider_type = 'MCP'"
        )).scalar_one()
        if mcp_configs:
            raise RuntimeError("0110 无法安全降级：存在流水线 MCP 连接配置，请恢复数据库备份")
    if "automation_execution" in tables and "provider_type" in _columns("automation_execution"):
        mcp_runs = conn.execute(sa.text(
            "SELECT count(*) FROM automation_execution WHERE provider_type = 'MCP'"
        )).scalar_one()
        if mcp_runs:
            raise RuntimeError("0110 无法安全降级：存在流水线 MCP 执行记录，请恢复数据库备份")

    if "automation_execution" in tables:
        for index_name in ("ix_automation_execution_mcp_build", "ix_automation_execution_mcp_queue"):
            if index_name in _indexes("automation_execution"):
                op.drop_index(index_name, table_name="automation_execution")
        for col_name in ("legacy_provider_type", "sync_stopped", "mcp_build_number", "mcp_queue_id"):
            if col_name in _columns("automation_execution"):
                op.drop_column("automation_execution", col_name)

    if "automation_pipeline" in tables:
        if "ix_automation_pipeline_integration_config_id" in _indexes("automation_pipeline"):
            op.drop_index("ix_automation_pipeline_integration_config_id", table_name="automation_pipeline")
        if "integration_config_id" in _columns("automation_pipeline"):
            op.drop_column("automation_pipeline", "integration_config_id")

    if "automation_project" in tables:
        for col_name in ("legacy_provider_type", "binding_status"):
            if col_name in _columns("automation_project"):
                op.drop_column("automation_project", col_name)

    if "automation_integration_config" in tables:
        for col_name in (
            "last_error", "last_checked_at", "capabilities_json", "discovered_tools_json",
            "executable_ready", "connection_status", "mcp_tool_mapping", "mcp_server_profile",
            "mcp_secret_encrypted", "mcp_username", "mcp_auth_type", "mcp_endpoint",
        ):
            if col_name in _columns("automation_integration_config"):
                op.drop_column("automation_integration_config", col_name)
