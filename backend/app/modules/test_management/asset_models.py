"""测试资产执行侧模型：可复用执行集、用例与可执行资产的类型化绑定、代码优先自动化资产与结果导入台账。

- 用例（TestCase）描述业务意图与预期；执行绑定描述由哪个真实执行器验证它；结果（TestResult）是一次尝试的不可变观测。
- 执行集只是用例/目录的引用清单，不复制用例记录，也不是测试计划。
- 自动化资产以项目 + 来源 + 框架限定标识 + 参数标识作为稳定身份，绝不使用单次结果 UUID。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.modules.test_management.models import utcnow


class TestExecutionSet(Base):
    """用例库内可复用的执行集：显式成员清单，可直接运行，不承担计划/周期管理语义。"""

    __tablename__ = "test_execution_sets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    source_plan_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 经评审从历史测试计划迁移时记录来源
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class TestExecutionSetMember(Base):
    """执行集成员：引用单条用例，或引用一个目录（是否包含子目录必须显式声明）。"""

    __tablename__ = "test_execution_set_members"
    __table_args__ = (
        UniqueConstraint("set_id", "case_id", name="uq_execution_set_member_case"),
        UniqueConstraint("set_id", "suite_id", name="uq_execution_set_member_suite"),
        CheckConstraint("(case_id IS NULL) <> (suite_id IS NULL)", name="ck_execution_set_member_target"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    set_id: Mapped[int] = mapped_column(ForeignKey("test_execution_sets.id", ondelete="CASCADE"), nullable=False, index=True)
    case_id: Mapped[int | None] = mapped_column(ForeignKey("test_cases.id", ondelete="CASCADE"), nullable=True, index=True)
    suite_id: Mapped[int | None] = mapped_column(ForeignKey("test_suites.id", ondelete="CASCADE"), nullable=True, index=True)
    include_children: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class TestCaseExecutionLink(Base):
    """业务用例与可执行资产的多对多类型化绑定（类型白名单见 execution_link_service.ASSET_TYPES）。"""

    __tablename__ = "test_case_execution_links"
    __table_args__ = (
        UniqueConstraint("case_id", "asset_type", "asset_id", name="uq_case_execution_link"),
        Index("ix_case_execution_links_asset", "project_id", "asset_type", "asset_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("test_cases.id", ondelete="CASCADE"), nullable=False, index=True)
    asset_type: Mapped[str] = mapped_column(String(32), nullable=False)
    asset_id: Mapped[int] = mapped_column(Integer, nullable=False)
    asset_revision: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    coverage_role: Mapped[str] = mapped_column(String(16), nullable=False, default="full")  # full / partial
    is_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")  # active / stale
    provenance: Mapped[str] = mapped_column(String(24), nullable=False, default="manual")  # manual / migrated / label
    note: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class AutomationTest(Base):
    """代码优先发现或结果导入得到的独立自动化资产（不要求对应业务用例）。"""

    __tablename__ = "automation_tests"
    __table_args__ = (
        UniqueConstraint("project_id", "source_key", "framework", "canonical_key", "parameter_key", name="uq_automation_test_identity_v2"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    source_key: Mapped[str] = mapped_column(String(200), nullable=False)  # repo:<id> / local_project:<id> / pipeline:<id> / upload:<name>
    source_repo_id: Mapped[int | None] = mapped_column(ForeignKey("git_repositories.id", ondelete="SET NULL"), nullable=True)
    source_local_project_id: Mapped[int | None] = mapped_column(ForeignKey("local_projects.id", ondelete="SET NULL"), nullable=True)
    framework: Mapped[str] = mapped_column(String(32), nullable=False, default="pytest")
    canonical_key: Mapped[str] = mapped_column(String(500), nullable=False)
    parameter_key: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    display_name: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    source_path: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    labels: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    explicit_case_keys: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")  # active / renamed / retired
    alias_of_id: Mapped[int | None] = mapped_column(ForeignKey("automation_tests.id", ondelete="SET NULL"), nullable=True)
    last_git_sha: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    last_branch: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    last_status: Mapped[str] = mapped_column(String(24), nullable=False, default="")
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class AutomationIngestion(Base):
    """结果导入台账：按来源 + 运行标识 + 输入校验和去重，重放不产生重复资产、结果或通知。"""

    __tablename__ = "automation_ingestions"
    __table_args__ = (
        UniqueConstraint("project_id", "source_key", "run_identity", "amendment_no", name="uq_automation_ingestion_run_scope"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    source_key: Mapped[str] = mapped_column(String(200), nullable=False)
    run_identity: Mapped[str] = mapped_column(String(200), nullable=False)
    amendment_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    input_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    parser_version: Mapped[str] = mapped_column(String(32), nullable=False)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("test_runs.id", ondelete="SET NULL"), nullable=True, index=True)
    git_sha: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    branch: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    logical_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_asset_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unresolved_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    reconciliation_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class TestCaseEvidenceReview(Base):
    """显式授权的覆盖范围人工审核记录（绑定精确结果 ID、绑定版本与资产修订，禁止静默提升历史证据）。"""

    __tablename__ = "test_case_evidence_reviews"
    __table_args__ = (
        Index("ix_evidence_reviews_case_result", "project_id", "case_id", "result_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("test_cases.id", ondelete="CASCADE"), nullable=False, index=True)
    link_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    link_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    result_id: Mapped[int] = mapped_column(ForeignKey("test_results.id", ondelete="CASCADE"), nullable=False, index=True)
    case_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    asset_revision: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    approved_coverage_role: Mapped[str] = mapped_column(String(16), nullable=False, default="full")
    reason: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    reviewed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
