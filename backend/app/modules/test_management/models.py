"""测试管理、用例生成审核闭环与业务场景 ORM 模型。

复用自 jamofer/testjam (c23f6767, MIT) 测试套件/用例/版本快照/计划核心语义，
并按完整测试业务关系（需求→测试范围→测试策略→测试点→测试用例→测试套件→测试计划→执行/结果）
与可编排业务场景、用例生成审核闭环进行领域建模。
"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    """返回 UTC 时区当前时间。"""
    return datetime.now(UTC)


class TestRequirement(Base):
    """测试需求（测试资产链起点，支持来源追踪与知识库引用）。"""

    __tablename__ = "test_requirements"
    __table_args__ = (
        Index("ix_test_requirements_project_code", "project_id", "code"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    source_type: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")  # manual/import/doc/agent
    source_ref: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    priority: Mapped[str] = mapped_column(String(16), nullable=False, default="P2")  # P0/P1/P2/P3
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")  # draft/active/covered/archived
    tags: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    knowledge_refs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class TestScope(Base):
    """测试范围（支持树形层级组织与需求关联）。"""

    __tablename__ = "test_scopes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    requirement_id: Mapped[int | None] = mapped_column(ForeignKey("test_requirements.id", ondelete="SET NULL"), nullable=True, index=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("test_scopes.id", ondelete="CASCADE"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    scope_type: Mapped[str] = mapped_column(String(32), nullable=False, default="module")  # module/feature/boundary/regression
    in_scope: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    out_of_scope: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class TestStrategy(Base):
    """测试策略（关联需求与范围，定义测试方法、准入准出与风险）。"""

    __tablename__ = "test_strategies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    requirement_id: Mapped[int | None] = mapped_column(ForeignKey("test_requirements.id", ondelete="SET NULL"), nullable=True, index=True)
    scope_id: Mapped[int | None] = mapped_column(ForeignKey("test_scopes.id", ondelete="SET NULL"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    objectives: Mapped[str] = mapped_column(Text, nullable=False, default="")
    test_types: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    entry_criteria: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    exit_criteria: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    risks: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")  # draft/active/archived
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class CaseGenerationBatch(Base):
    """用例/测试点生成批次（支撑 Agent 与人工审核闭环，不直接覆盖正式资产）。"""

    __tablename__ = "case_generation_batches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    requirement_id: Mapped[int | None] = mapped_column(ForeignKey("test_requirements.id", ondelete="SET NULL"), nullable=True, index=True)
    scope_id: Mapped[int | None] = mapped_column(ForeignKey("test_scopes.id", ondelete="SET NULL"), nullable=True, index=True)
    strategy_id: Mapped[int | None] = mapped_column(ForeignKey("test_strategies.id", ondelete="SET NULL"), nullable=True, index=True)
    target_type: Mapped[str] = mapped_column(String(24), nullable=False, default="test_case")  # test_point/test_case
    source_type: Mapped[str] = mapped_column(String(32), nullable=False, default="agent")  # requirement/api/knowledge/agent
    source_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    knowledge_refs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    agent_session_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending_review")  # pending_review/partial_reviewed/completed/cancelled
    total_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    accepted_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rejected_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    committed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class TestPoint(Base):
    """测试点（连接需求/范围/策略与测试用例的关键追踪实体）。"""

    __tablename__ = "test_points"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    requirement_id: Mapped[int | None] = mapped_column(ForeignKey("test_requirements.id", ondelete="SET NULL"), nullable=True, index=True)
    scope_id: Mapped[int | None] = mapped_column(ForeignKey("test_scopes.id", ondelete="SET NULL"), nullable=True, index=True)
    strategy_id: Mapped[int | None] = mapped_column(ForeignKey("test_strategies.id", ondelete="SET NULL"), nullable=True, index=True)
    generation_batch_id: Mapped[int | None] = mapped_column(ForeignKey("case_generation_batches.id", ondelete="SET NULL"), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    category: Mapped[str] = mapped_column(String(48), nullable=False, default="functional")  # functional/boundary/exception/security/performance
    priority: Mapped[str] = mapped_column(String(16), nullable=False, default="P2")
    review_status: Mapped[str] = mapped_column(String(24), nullable=False, default="approved")  # draft/approved/rejected
    tags: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    knowledge_refs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class TestSuite(Base):
    """测试套件（支持树形层级组织、串/并行执行配置、软删除与执行顺序）。"""

    __tablename__ = "test_suites"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("test_suites.id", ondelete="CASCADE"), nullable=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    execution_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="serial")  # serial / parallel
    max_concurrency: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tags: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class BusinessScenario(Base):
    """可编排的业务测试场景（多接口串联、依赖、条件分支、数据准备与清理、版本快照）。"""

    __tablename__ = "business_scenarios"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    preconditions: Mapped[str] = mapped_column(Text, nullable=False, default="")
    input_params: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    setup_steps: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    steps: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    teardown_steps: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    assertions: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    tags: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    stop_on_failure: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class BusinessScenarioRevision(Base):
    """业务场景版本快照表。"""

    __tablename__ = "business_scenario_revisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_id: Mapped[int] = mapped_column(ForeignKey("business_scenarios.id", ondelete="CASCADE"), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    changed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    change_note: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class TestCase(Base):
    """统一测试用例表（手工 / API / Web UI / 脚本 / 场景引用，支持需求与测试点追踪）。"""

    __tablename__ = "test_cases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    suite_id: Mapped[int | None] = mapped_column(ForeignKey("test_suites.id", ondelete="SET NULL"), nullable=True, index=True)
    requirement_id: Mapped[int | None] = mapped_column(ForeignKey("test_requirements.id", ondelete="SET NULL"), nullable=True, index=True)
    scope_id: Mapped[int | None] = mapped_column(ForeignKey("test_scopes.id", ondelete="SET NULL"), nullable=True, index=True)
    test_point_id: Mapped[int | None] = mapped_column(ForeignKey("test_points.id", ondelete="SET NULL"), nullable=True, index=True)
    generation_batch_id: Mapped[int | None] = mapped_column(ForeignKey("case_generation_batches.id", ondelete="SET NULL"), nullable=True, index=True)
    api_definition_id: Mapped[int | None] = mapped_column(ForeignKey("api_definitions.id", ondelete="SET NULL"), nullable=True, index=True)
    scenario_id: Mapped[int | None] = mapped_column(ForeignKey("business_scenarios.id", ondelete="SET NULL"), nullable=True, index=True)
    external_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="functional")
    case_type: Mapped[str] = mapped_column(String(24), nullable=False, default="manual", index=True)  # manual/api/web/script/scenario
    priority: Mapped[str] = mapped_column(String(16), nullable=False, default="P2")  # P0/P1/P2/P3
    review_status: Mapped[str] = mapped_column(String(24), nullable=False, default="draft")  # draft/approved/rejected
    preconditions: Mapped[str] = mapped_column(Text, nullable=False, default="")
    steps: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    test_data: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    expected_result: Mapped[str] = mapped_column(Text, nullable=False, default="")
    assertions: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    tags: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    knowledge_refs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    is_idempotent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class TestCaseRevision(Base):
    """测试用例版本快照表（复用 TestJam case_revision 语义）。"""

    __tablename__ = "test_case_revisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("test_cases.id", ondelete="CASCADE"), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    changed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    change_note: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class CaseGenerationDraft(Base):
    """用例/测试点生成草稿明细（支持重复识别、单条/批量审核、修改后入库）。"""

    __tablename__ = "case_generation_drafts"
    __table_args__ = (
        Index("ix_case_generation_drafts_batch_status", "batch_id", "review_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("case_generation_batches.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    draft_type: Mapped[str] = mapped_column(String(24), nullable=False, default="test_case")  # test_point/test_case
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    review_status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")  # pending/accepted/rejected/modified
    review_comment: Mapped[str] = mapped_column(Text, nullable=False, default="")
    reviewed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duplicate_case_id: Mapped[int | None] = mapped_column(ForeignKey("test_cases.id", ondelete="SET NULL"), nullable=True)
    duplicate_point_id: Mapped[int | None] = mapped_column(ForeignKey("test_points.id", ondelete="SET NULL"), nullable=True)
    similarity_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    committed_point_id: Mapped[int | None] = mapped_column(ForeignKey("test_points.id", ondelete="SET NULL"), nullable=True)
    committed_case_id: Mapped[int | None] = mapped_column(ForeignKey("test_cases.id", ondelete="SET NULL"), nullable=True)
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class TestPlan(Base):
    """测试计划（支持范围选择、环境、执行参数、并发策略、计划版本与软删除）。"""

    __tablename__ = "test_plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    environment_id: Mapped[int | None] = mapped_column(ForeignKey("environments.id", ondelete="SET NULL"), nullable=True)
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    version_name: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    execution_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="serial")  # serial / parallel
    max_concurrency: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    execution_params: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")  # draft/active/completed/archived
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class TestPlanItem(Base):
    """测试计划关联的范围、套件、用例或业务场景项。"""

    __tablename__ = "test_plan_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("test_plans.id", ondelete="CASCADE"), nullable=False, index=True)
    scope_id: Mapped[int | None] = mapped_column(ForeignKey("test_scopes.id", ondelete="CASCADE"), nullable=True)
    suite_id: Mapped[int | None] = mapped_column(ForeignKey("test_suites.id", ondelete="CASCADE"), nullable=True)
    case_id: Mapped[int | None] = mapped_column(ForeignKey("test_cases.id", ondelete="CASCADE"), nullable=True)
    scenario_id: Mapped[int | None] = mapped_column(ForeignKey("business_scenarios.id", ondelete="CASCADE"), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
