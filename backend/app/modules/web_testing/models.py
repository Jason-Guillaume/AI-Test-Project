"""Web UI 自动化 ORM 模型（Playwright 页面定位器与 Fernet 加密登录态）。"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class WebPageObject(Base):
    """Web 页面与稳定元素定位器管理表（优先 test_id/role/label/text）。"""

    __tablename__ = "web_page_objects"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_web_page_project_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    url_path: Mapped[str] = mapped_column(String(500), nullable=False, default="/")
    locators: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)  # key -> {strategy, value}
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class WebAuthProfile(Base):
    """Playwright 登录态加密配置表（storage_state 经 Fernet 加密，绝不回显明文）。"""

    __tablename__ = "web_auth_profiles"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_web_auth_project_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    encrypted_storage_state: Mapped[str] = mapped_column(Text, nullable=False)
    masked_summary: Mapped[str] = mapped_column(String(120), nullable=False, default="encrypted")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class WebUiAsset(Base):
    """可复用 Web UI 步骤资产表（支持页面对象/登录态引用、乐观锁版本、归档与执行绑定）。"""

    __tablename__ = "web_ui_assets"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_web_ui_asset_project_name"),
        Index("ix_web_ui_assets_project_archived", "project_id", "is_archived"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    start_url: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    steps_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    page_object_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    auth_profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("web_auth_profiles.id", ondelete="SET NULL"), nullable=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)
