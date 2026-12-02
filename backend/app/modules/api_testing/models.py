"""接口管理 ORM 模型（参考 usebruno/bruno Schema 设计，全平台唯一接口真相源）。"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class ApiCollection(Base):
    """接口目录与集合（支持树形分类与集合级变量）。"""

    __tablename__ = "api_collections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("api_collections.id", ondelete="CASCADE"), nullable=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    variables: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class ApiDefinition(Base):
    """平台唯一接口定义表（被测试用例、业务场景和 Agent 通过外键引用，禁止重复拷贝）。"""

    __tablename__ = "api_definitions"
    __table_args__ = (
        Index(
            "uq_api_def_active_project_method_path",
            "project_id",
            "method",
            "path",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    collection_id: Mapped[int | None] = mapped_column(ForeignKey("api_collections.id", ondelete="SET NULL"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    method: Mapped[str] = mapped_column(String(12), nullable=False, default="GET")
    path: Mapped[str] = mapped_column(String(500), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    headers: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    query_params: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    path_params: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    cookies: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    auth_config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    body_type: Mapped[str] = mapped_column(String(24), nullable=False, default="none")  # none/json/form/multipart/raw
    body_content: Mapped[dict | list | str | None] = mapped_column(JSONB, nullable=True)
    response_schema: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    definition_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    source_type: Mapped[str] = mapped_column(String(24), nullable=False, default="manual")  # manual/openapi/curl/postman/bruno
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class ApiDebugHistory(Base):
    """接口在线调试请求与响应历史记录。"""

    __tablename__ = "api_debug_histories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    api_id: Mapped[int | None] = mapped_column(ForeignKey("api_definitions.id", ondelete="SET NULL"), nullable=True, index=True)
    environment_id: Mapped[int | None] = mapped_column(ForeignKey("environments.id", ondelete="SET NULL"), nullable=True)
    method: Mapped[str] = mapped_column(String(12), nullable=False)
    resolved_url: Mapped[str] = mapped_column(String(1000), nullable=False)
    request_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    response_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_headers: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    response_body: Mapped[str] = mapped_column(Text, nullable=False, default="")
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)
