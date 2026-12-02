"""通知管理 ORM 模型（站内通知、飞书机器人业务渠道、投递审计日志）。

设计参考 jamofer/testjam (c23f6767, MIT) 站内通知与防 SSRF Webhook 投递模式，
补齐组织/项目权限隔离、敏感内容脱敏与飞书加签安全能力。
"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class Notification(Base):
    """站内通知表（严格按接收用户与项目范围隔离）。"""

    __tablename__ = "notifications"
    __table_args__ = (
        Index("ix_notifications_recipient_read", "recipient_user_id", "is_read"),
        Index("ix_notifications_project_created", "project_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organization_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True, index=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True)
    recipient_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    resource_type: Mapped[str] = mapped_column(String(48), nullable=False, default="")
    resource_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)


class NotificationChannel(Base):
    """飞书机器人等业务通知渠道配置表（Webhook URL 与签名密钥加密存储，不属于外部 CI）。"""

    __tablename__ = "notification_channels"
    __table_args__ = (
        Index("ix_notification_channels_project_enabled", "project_id", "is_enabled"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    channel_type: Mapped[str] = mapped_column(String(32), nullable=False, default="feishu_bot")
    webhook_url_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    webhook_url_masked: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    signing_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    subscribed_events: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class NotificationDelivery(Base):
    """外部机器人通知投递审计表（如实记录成功、失败、SSRF 拦截或无凭据跳过）。"""

    __tablename__ = "notification_deliveries"
    __table_args__ = (
        Index("ix_notification_deliveries_project_created", "project_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    channel_id: Mapped[int | None] = mapped_column(ForeignKey("notification_channels.id", ondelete="SET NULL"), nullable=True, index=True)
    pipeline_run_id: Mapped[int | None] = mapped_column(ForeignKey("pipeline_runs.id", ondelete="SET NULL"), nullable=True, index=True)
    delivery_key: Mapped[str | None] = mapped_column(String(200), nullable=True, unique=True, index=True)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    payload_preview: Mapped[str] = mapped_column(Text, nullable=False, default="")
    payload_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)  # sent/failed/uncertain/blocked_ssrf/skipped_no_credentials
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    business_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    business_message: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
