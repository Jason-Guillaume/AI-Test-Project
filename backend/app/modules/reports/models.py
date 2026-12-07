"""统一测试报告、公开只读报告与真实 Allure 报告版本 ORM 模型。

公开只读报告语义参考 jamofer/testjam (c23f6767, MIT)；
Allure 静态报告托管对接 allure-framework/allure2 (Apache-2.0) 真实产物协议，严禁伪造 HTML。
"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class Report(Base):
    """全平台统一测试报告表（手工/接口/业务场景/UI/本地流水线/安全测试统一入口）。"""

    __tablename__ = "reports"
    __table_args__ = (
        Index("ix_reports_project_type_deleted", "project_id", "report_type", "deleted_at"),
        Index(
            "uq_reports_case_run_current",
            "run_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND run_id IS NOT NULL AND report_type = 'case_run' AND is_current IS TRUE"),
        ),
        Index(
            "uq_reports_run_revision",
            "run_id",
            "report_type",
            "revision_no",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND run_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("test_runs.id", ondelete="SET NULL"), nullable=True, index=True)
    report_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)  # manual/api/scenario/ui/local_pipeline/security/plan/ci
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    revision_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    supersedes_report_id: Mapped[int | None] = mapped_column(ForeignKey("reports.id", ondelete="SET NULL"), nullable=True)
    publication_status: Mapped[str] = mapped_column(String(24), nullable=False, default="published")  # published / pending / failed
    amendment_reason: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    amended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    summary_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    snapshot_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    allure_artifact_id: Mapped[int | None] = mapped_column(ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    deleted_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    delete_source: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)


class PublicReport(Base):
    """可撤销、可过期的只读公开报告分享链接表。"""

    __tablename__ = "public_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("reports.id", ondelete="CASCADE"), nullable=False, index=True)
    share_token: Mapped[str] = mapped_column(String(96), unique=True, nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    access_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_accessed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class AllureReportVersion(Base):
    """真实 Allure Results 与 Allure 静态报告历史版本表（禁止伪造 HTML）。"""

    __tablename__ = "allure_report_versions"
    __table_args__ = (
        Index("ix_allure_versions_project_report", "project_id", "report_id", "version_no"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    report_id: Mapped[int | None] = mapped_column(ForeignKey("reports.id", ondelete="SET NULL"), nullable=True, index=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("test_runs.id", ondelete="SET NULL"), nullable=True, index=True)
    pipeline_id: Mapped[int | None] = mapped_column(ForeignKey("pipelines.id", ondelete="SET NULL"), nullable=True, index=True)
    environment_id: Mapped[int | None] = mapped_column(ForeignKey("environments.id", ondelete="SET NULL"), nullable=True)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)  # allure_results / allure_static_bundle
    results_artifact_id: Mapped[int | None] = mapped_column(ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True)
    bundle_artifact_id: Mapped[int | None] = mapped_column(ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True)
    extracted_rel_dir: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    entry_file: Mapped[str] = mapped_column(String(120), nullable=False, default="index.html")
    summary_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    canonical_summary_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_cleaned: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    cleaned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
