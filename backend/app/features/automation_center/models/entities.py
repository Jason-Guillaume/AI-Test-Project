"""自动化测试中心的数据模型。

本模块定义流水线 MCP 连接配置、自动化项目、流水线绑定、执行记录、Allure 报告及附件索引。
所有凭据列只保存 Fernet 密文，响应层不得读出明文；历史云效 Flow / Dagu 归档字段保留兼容读取。
"""

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, JSON, Numeric, String, Text, UniqueConstraint
from sqlalchemy.sql import func, text

from app.core.database.base import Base
from app.core.database.soft_delete import SoftDeleteBase


class AutomationIntegrationConfig(SoftDeleteBase):
    """一个业务项目下的流水线 MCP 连接配置（历史归档记录保留只读）。"""

    __tablename__ = "automation_integration_config"
    __table_args__ = (
        Index(
            "uq_automation_integration_project_name_live", "project_id", "name", unique=True,
            postgresql_where=text("deleted_at IS NULL"),
            sqlite_where=text("deleted_at IS NULL"),
        ),
        Index(
            "uq_automation_integration_callback_key_live", "callback_key", unique=True,
            postgresql_where=text("deleted_at IS NULL"),
            sqlite_where=text("deleted_at IS NULL"),
        ),
        {"comment": "流水线 MCP 接入配置与历史归档连接"},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("project.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(100), nullable=False, comment="连接名称")
    provider_type = Column(String(20), nullable=False, server_default=text("'MCP'"), comment="执行平台类型")
    enabled = Column(Boolean, nullable=False, server_default=text("true"))

    # 项目级 MCP 连接字段
    mcp_endpoint = Column(String(1000), nullable=True, comment="MCP Streamable HTTP 地址")
    mcp_auth_type = Column(String(20), nullable=False, server_default=text("'none'"), comment="认证方式：none、bearer 或 basic")
    mcp_username = Column(String(200), nullable=True, comment="Basic 认证用户名")
    mcp_secret_encrypted = Column(Text, nullable=True, comment="MCP Token / API Token 密文")
    mcp_server_profile = Column(String(40), nullable=False, server_default=text("'jenkins'"), comment="平台适配模板")
    mcp_tool_mapping = Column(JSON, nullable=True, comment="可扩展的工具名与参数映射")
    connection_status = Column(String(20), nullable=False, server_default=text("'unknown'"), comment="连接状态")
    executable_ready = Column(Boolean, nullable=False, server_default=text("false"), comment="是否满足可执行流水线条件")
    discovered_tools_json = Column(JSON, nullable=False, default=list, server_default=text("'[]'"))
    capabilities_json = Column(JSON, nullable=False, default=dict, server_default=text("'{}'"))
    last_checked_at = Column(DateTime, nullable=True, comment="最近检测时间")
    last_error = Column(String(500), nullable=True, comment="最近一次检测错误")

    # 历史归档列保留兼容，不再用于新接入写入
    api_base_url = Column(String(300), nullable=False, server_default=text("''"), comment="历史字段")
    organization_id = Column(String(64), nullable=False, server_default=text("''"), comment="历史字段")
    deployment = Column(String(20), nullable=False, server_default=text("'central'"), comment="历史字段")
    access_token_encrypted = Column(Text, nullable=False, server_default=text("''"), comment="历史字段")
    callback_key = Column(String(64), nullable=False, comment="内部唯一标识")
    callback_secret_encrypted = Column(Text, nullable=False, server_default=text("''"), comment="历史字段")
    dagu_base_url = Column(String(500), nullable=True, comment="历史字段")
    dagu_api_key_encrypted = Column(Text, nullable=True, comment="历史字段")
    dagu_api_key_configured = Column(Boolean, nullable=False, server_default=text("false"))

    default_timeout_seconds = Column(Integer, nullable=False, server_default=text("3600"), comment="默认执行超时秒数")
    created_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())


class AutomationCodeRepository(SoftDeleteBase):
    """一个业务项目下的代码仓库接入配置（本期支持云效 Codeup 只读查询与分支追溯）。"""

    __tablename__ = "automation_code_repository"
    __table_args__ = (
        Index(
            "uq_automation_code_repository_project_name_live", "project_id", "name", unique=True,
            postgresql_where=text("deleted_at IS NULL"),
            sqlite_where=text("deleted_at IS NULL"),
        ),
        {"comment": "项目级代码仓库接入配置（云效 Codeup）"},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("project.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(120), nullable=False, comment="代码仓库名称")
    provider = Column(String(30), nullable=False, server_default=text("'CODEUP'"), comment="代码托管平台")
    api_base_url = Column(
        String(300),
        nullable=False,
        server_default=text("'https://openapi-rdc.aliyuncs.com'"),
        comment="云效 Codeup OpenAPI 地址",
    )
    organization_id = Column(String(100), nullable=False, server_default=text("''"), comment="云效企业组织 ID")
    repository_id = Column(String(255), nullable=False, server_default=text("''"), comment="Codeup 仓库 ID 或路径标识")
    repository_url = Column(String(500), nullable=False, server_default=text("''"), comment="代码仓库地址")
    auth_username = Column(String(200), nullable=False, server_default=text("''"), comment="Git HTTP 认证用户名")
    default_branch = Column(String(200), nullable=False, server_default=text("''"), comment="选定的默认分支")
    remote_default_branch = Column(String(200), nullable=True, comment="远端默认分支")
    access_token_encrypted = Column(Text, nullable=True, comment="Codeup 个人访问令牌或 Git HTTP 密码密文")
    connection_status = Column(String(20), nullable=False, server_default=text("'unknown'"), comment="连通状态")
    last_checked_at = Column(DateTime, nullable=True, comment="最近检测时间")
    last_error = Column(String(500), nullable=True, comment="最近一次检测错误")
    enabled = Column(Boolean, nullable=False, server_default=text("true"))
    created_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())


class AutomationProject(SoftDeleteBase):
    """自动化项目：保存默认执行参数，可选绑定流水线 MCP 连接与远端任务。"""

    __tablename__ = "automation_project"
    __table_args__ = (
        Index(
            "uq_automation_project_name_live", "project_id", "name", unique=True,
            postgresql_where=text("deleted_at IS NULL"),
            sqlite_where=text("deleted_at IS NULL"),
        ),
        Index("ix_automation_project_project_created", "project_id", "created_at"),
        {"comment": "自动化项目：MCP 连接绑定、默认参数与通知策略"},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("project.id", ondelete="CASCADE"), nullable=False, index=True)
    integration_config_id = Column(
        Integer, ForeignKey("automation_integration_config.id", ondelete="RESTRICT"), nullable=True, index=True,
    )
    code_repository_id = Column(
        Integer, ForeignKey("automation_code_repository.id", ondelete="SET NULL"), nullable=True, index=True,
    )
    checkout_param_config = Column(JSON, nullable=True, comment="仓库/分支/提交传递给流水线 Job 的参数映射")
    binding_status = Column(
        String(20), nullable=False, server_default=text("'BOUND'"), comment="BOUND、LOCAL_ONLY 或 REBIND_REQUIRED",
    )
    legacy_provider_type = Column(String(20), nullable=True, comment="归档前的原平台名称")
    name = Column(String(120), nullable=False)
    description = Column(String(500), nullable=False, server_default=text("''"))
    repository_url = Column(String(500), nullable=False, server_default=text("''"), comment="代码仓库地址")
    repository_id = Column(String(64), nullable=False, server_default=text("''"), comment="仓库标识")
    default_branch = Column(String(200), nullable=False, server_default=text("'master'"))
    default_environment = Column(String(100), nullable=False, server_default=text("''"))
    pytest_args = Column(String(500), nullable=False, server_default=text("''"))
    test_tags = Column(String(300), nullable=False, server_default=text("''"))
    test_scope = Column(String(500), nullable=False, server_default=text("''"))
    pipeline_params = Column(JSON, nullable=True, comment="附加流水线参数")
    timeout_seconds = Column(Integer, nullable=False, server_default=text("3600"))
    notification_channel_id = Column(
        Integer, ForeignKey("notification_channel.id", ondelete="SET NULL"), nullable=True,
    )
    notify_condition = Column(String(20), nullable=False, server_default=text("'ALWAYS'"))
    enabled = Column(Boolean, nullable=False, server_default=text("true"))
    created_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())


class AutomationPipeline(Base):
    """自动化项目绑定的一条远端流水线 / Jenkins Job，明确记录连接 ID 与远端任务标识。"""

    __tablename__ = "automation_pipeline"
    __table_args__ = (
        UniqueConstraint("automation_project_id", "pipeline_id", name="uq_automation_pipeline_binding"),
        {"comment": "远端流水线 / Job 绑定"},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    automation_project_id = Column(
        Integer, ForeignKey("automation_project.id", ondelete="CASCADE"), nullable=False, index=True,
    )
    integration_config_id = Column(
        Integer, ForeignKey("automation_integration_config.id", ondelete="SET NULL"), nullable=True, index=True,
    )
    name = Column(String(120), nullable=False, server_default=text("''"))
    pipeline_id = Column(String(255), nullable=False, comment="远端 Job 全路径或任务标识")
    is_default = Column(Boolean, nullable=False, server_default=text("true"))
    extra_params = Column(JSON, nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())


class AutomationExecution(Base):
    """一次流水线执行记录。重复运行新增记录，不覆盖历史。"""

    __tablename__ = "automation_execution"
    __table_args__ = (
        Index("ix_automation_execution_project_status", "project_id", "status", "created_at"),
        Index("ix_automation_execution_automation_project", "automation_project_id", "created_at"),
        Index(
            "uq_automation_execution_pipeline_run",
            "automation_project_id",
            "pipeline_run_id",
            unique=True,
            postgresql_where=text("pipeline_run_id IS NOT NULL"),
        ),
        Index("ix_automation_execution_stop_requested", "status", "stop_requested_at"),
        Index("ix_automation_execution_mcp_queue", "integration_config_id", "mcp_queue_id"),
        Index("ix_automation_execution_mcp_build", "integration_config_id", "external_pipeline_id", "mcp_build_number"),
        {"comment": "自动化执行记录"},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("project.id", ondelete="CASCADE"), nullable=False)
    automation_project_id = Column(
        Integer, ForeignKey("automation_project.id", ondelete="CASCADE"), nullable=False,
    )
    pipeline_binding_id = Column(
        Integer, ForeignKey("automation_pipeline.id", ondelete="SET NULL"), nullable=True,
    )
    integration_config_id = Column(
        Integer, ForeignKey("automation_integration_config.id", ondelete="SET NULL"), nullable=True, index=True,
    )
    code_repository_id = Column(
        Integer, ForeignKey("automation_code_repository.id", ondelete="SET NULL"), nullable=True, index=True,
    )
    repository_name = Column(String(120), nullable=False, server_default=text("''"), comment="触发时快照的代码仓库名称")
    repository_url = Column(String(500), nullable=False, server_default=text("''"), comment="触发时快照的代码仓库地址")
    provider_type = Column(String(20), nullable=False, server_default=text("'MCP'"))
    legacy_provider_type = Column(String(20), nullable=True, comment="归档前的原平台名称")
    external_pipeline_id = Column(String(255), nullable=False, server_default=text("''"))
    pipeline_run_id = Column(String(64), nullable=True, comment="外部运行实例 ID")
    mcp_queue_id = Column(String(120), nullable=True, comment="MCP 远端队列项标识")
    mcp_build_number = Column(String(64), nullable=True, comment="MCP 远端构建号")
    external_run_url = Column(String(1000), nullable=False, server_default=text("''"))
    sync_stopped = Column(Boolean, nullable=False, server_default=text("false"), comment="是否已停止同步")
    stop_reason = Column(String(20), nullable=True, comment="外部终止请求原因：CANCELLED 或 TIMEOUT")
    stop_requested_at = Column(DateTime, nullable=True)
    trigger_source = Column(String(20), nullable=False, server_default=text("'MANUAL'"))
    status = Column(String(20), nullable=False, server_default=text("'PENDING'"), index=True)
    branch = Column(String(200), nullable=False, server_default=text("''"))
    environment_name = Column(String(100), nullable=False, server_default=text("''"))
    pytest_args = Column(String(500), nullable=False, server_default=text("''"))
    test_tags = Column(String(300), nullable=False, server_default=text("''"))
    test_scope = Column(String(500), nullable=False, server_default=text("''"))
    run_params = Column(JSON, nullable=True, comment="传给远端任务的非敏感参数")
    git_commit = Column(String(64), nullable=False, server_default=text("''"))
    expected_commit_sha = Column(String(64), nullable=False, server_default=text("''"), comment="触发时解析的目标提交 SHA")
    actual_commit_sha = Column(String(64), nullable=False, server_default=text("''"), comment="构建完成后实际检出的提交 SHA")
    commit_match_status = Column(
        String(20), nullable=False, server_default=text("'UNKNOWN'"), comment="MATCHED/MISMATCH/UNREPORTED/UNKNOWN",
    )
    checkout_warning = Column(String(500), nullable=False, server_default=text("''"), comment="检出与版本一致性提示")
    platform_run_token = Column(String(64), nullable=True, comment="本次运行唯一关联标识")
    external_status = Column(String(40), nullable=False, server_default=text("''"))
    log_excerpt = Column(Text, nullable=False, server_default=text("''"))
    error_message = Column(String(500), nullable=False, server_default=text("''"))
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    timeout_at = Column(DateTime, nullable=True)
    duration_ms = Column(Integer, nullable=True)
    notify_status = Column(String(20), nullable=False, server_default=text("'WAITING'"))
    notify_attempts = Column(Integer, nullable=False, server_default=text("0"))
    last_sync_at = Column(DateTime, nullable=True)
    dispatch_attempts = Column(Integer, nullable=False, server_default=text("0"))
    next_dispatch_at = Column(DateTime, nullable=True)
    dispatch_state = Column(
        String(20), nullable=False, server_default=text("'CONFIRMED'"), default="CONFIRMED",
        comment="CONFIRMED 表示已获得可追踪标识，UNVERIFIED 表示待核对，FAILED 表示触发失败",
    )
    created_by = Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())


class AutomationReport(Base):
    """Allure 报告元数据。HTML 与压缩包位于服务器目录，不写入本表。"""

    __tablename__ = "automation_report"
    __table_args__ = (
        UniqueConstraint("execution_id", name="uq_automation_report_execution"),
        Index("ix_automation_report_project_created", "automation_project_id", "created_at"),
        {"comment": "Allure 报告元数据与存储路径"},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    execution_id = Column(
        Integer, ForeignKey("automation_execution.id", ondelete="CASCADE"), nullable=False,
    )
    project_id = Column(Integer, ForeignKey("project.id", ondelete="CASCADE"), nullable=False, index=True)
    automation_project_id = Column(
        Integer, ForeignKey("automation_project.id", ondelete="CASCADE"), nullable=False,
    )
    storage_dir = Column(String(500), nullable=False, comment="相对报告根目录的 HTML 目录")
    archive_sha256 = Column(String(64), nullable=False, server_default=text("''"))
    archive_size = Column(Integer, nullable=False, server_default=text("0"))
    status = Column(String(20), nullable=False, server_default=text("'READY'"))
    total_cases = Column(Integer, nullable=False, server_default=text("0"))
    passed_cases = Column(Integer, nullable=False, server_default=text("0"))
    failed_cases = Column(Integer, nullable=False, server_default=text("0"))
    broken_cases = Column(Integer, nullable=False, server_default=text("0"))
    skipped_cases = Column(Integer, nullable=False, server_default=text("0"))
    unknown_cases = Column(Integer, nullable=False, server_default=text("0"))
    pass_rate = Column(Numeric(5, 2), nullable=False, server_default=text("0"))
    duration_ms = Column(Integer, nullable=True)
    suite_summary = Column(JSON, nullable=True, comment="测试套件分布")
    history_included = Column(Boolean, nullable=False, server_default=text("false"))
    generated_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())


class AutomationArtifact(Base):
    """报告压缩包、原始结果和执行日志的文件索引。"""

    __tablename__ = "automation_artifact"
    __table_args__ = ({"comment": "自动化执行附件索引"},)

    id = Column(Integer, primary_key=True, autoincrement=True)
    execution_id = Column(
        Integer, ForeignKey("automation_execution.id", ondelete="CASCADE"), nullable=False, index=True,
    )
    report_id = Column(Integer, ForeignKey("automation_report.id", ondelete="SET NULL"), nullable=True)
    kind = Column(String(40), nullable=False, comment="ALLURE_HTML_ZIP、ALLURE_RESULTS 或 LOG")
    relative_path = Column(String(500), nullable=False)
    sha256 = Column(String(64), nullable=False, server_default=text("''"))
    size_bytes = Column(Integer, nullable=False, server_default=text("0"))
    created_at = Column(DateTime, nullable=False, server_default=func.now())


class AutomationExecutionIdempotency(Base):
    """手动执行的幂等收据。同一个自动化项目下的幂等键只能对应一次执行。"""

    __tablename__ = "automation_execution_idempotency"
    __table_args__ = (
        UniqueConstraint(
            "automation_project_id", "idempotency_key", name="uq_automation_execution_idempotency",
        ),
        {"comment": "自动化执行请求幂等收据"},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    automation_project_id = Column(
        Integer, ForeignKey("automation_project.id", ondelete="CASCADE"), nullable=False,
    )
    idempotency_key = Column(String(120), nullable=False)
    request_fingerprint = Column(String(64), nullable=False, comment="请求参数摘要，防止不同执行被合并")
    execution_id = Column(
        Integer, ForeignKey("automation_execution.id", ondelete="CASCADE"), nullable=False,
    )
    expires_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, nullable=False, server_default=func.now())


class AutomationCallbackReceipt(Base):
    """历史回调幂等收据（保留表结构兼容历史库，不再写入）。"""

    __tablename__ = "automation_callback_receipt"
    __table_args__ = (
        UniqueConstraint("integration_config_id", "idempotency_key", name="uq_automation_callback_idempotency"),
        {"comment": "历史自动化回调幂等收据"},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    integration_config_id = Column(
        Integer, ForeignKey("automation_integration_config.id", ondelete="CASCADE"), nullable=False,
    )
    idempotency_key = Column(String(120), nullable=False)
    execution_id = Column(Integer, ForeignKey("automation_execution.id", ondelete="SET NULL"), nullable=True)
    payload_sha256 = Column(String(64), nullable=False, server_default=text("''"))
    created_at = Column(DateTime, nullable=False, server_default=func.now())


class AutomationReportGrant(Base):
    """报告静态资源的短期访问凭据。只保存哈希，明文只返回给当前浏览者一次。"""

    __tablename__ = "automation_report_grant"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_automation_report_grant_token"),
        {"comment": "Allure 报告文件访问凭据"},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    report_id = Column(Integer, ForeignKey("automation_report.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False)
    token_hash = Column(String(64), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
