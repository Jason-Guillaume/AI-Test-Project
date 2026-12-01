"""Mock 管理 ORM 模型（对接 WireMock Admin API 并支持受控 Stub 规则与请求日志）。"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class MockRule(Base):
    """Mock 规则定义表（方法、路径匹配、响应模板、延迟、异常、场景状态、环境绑定）。"""

    __tablename__ = "mock_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    environment_id: Mapped[int | None] = mapped_column(ForeignKey("environments.id", ondelete="SET NULL"), nullable=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    method: Mapped[str] = mapped_column(String(12), nullable=False, default="GET")
    path_pattern: Mapped[str] = mapped_column(String(500), nullable=False)
    match_headers: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    match_query: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    response_status: Mapped[int] = mapped_column(Integer, nullable=False, default=200)
    response_headers: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    response_body: Mapped[dict | list | str | None] = mapped_column(JSONB, nullable=True)
    delay_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    scenario_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    required_state: Mapped[str | None] = mapped_column(String(80), nullable=True)
    next_state: Mapped[str | None] = mapped_column(String(80), nullable=True)
    wiremock_stub_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class MockRequestLog(Base):
    """Mock 命中与请求记录表。"""

    __tablename__ = "mock_request_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    rule_id: Mapped[int | None] = mapped_column(ForeignKey("mock_rules.id", ondelete="SET NULL"), nullable=True, index=True)
    method: Mapped[str] = mapped_column(String(12), nullable=False)
    path: Mapped[str] = mapped_column(String(500), nullable=False)
    request_headers: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    request_body: Mapped[str] = mapped_column(Text, nullable=False, default="")
    response_status: Mapped[int] = mapped_column(Integer, nullable=False, default=200)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)
