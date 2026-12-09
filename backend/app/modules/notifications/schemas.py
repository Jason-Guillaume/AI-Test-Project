"""通知管理与飞书机器人渠道 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

NotificationEventType = Literal[
    "job_failed",
    "test_plan_run",
    "defect_status_changed",
    "defect_shared",
    "recycle_purge_request",
    "system",
]


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int | None = None
    project_id: int | None = None
    recipient_user_id: int
    event_type: str
    title: str
    content: str
    resource_type: str
    resource_id: int | None = None
    is_read: bool
    read_at: datetime | None = None
    created_at: datetime


class NotificationSummaryOut(BaseModel):
    total_count: int
    unread_count: int


class NotificationBatchReadRequest(BaseModel):
    notification_ids: list[int] | None = None
    project_id: int | None = None


class NotificationChannelCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    channel_type: Literal["feishu_bot"] = "feishu_bot"
    webhook_url: str = Field(..., min_length=10, max_length=1000)
    signing_secret: str | None = Field(default=None, max_length=256)
    subscribed_events: list[NotificationEventType] = Field(
        default_factory=lambda: ["job_failed", "defect_status_changed", "defect_shared"]
    )
    is_enabled: bool = True


class NotificationChannelUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    webhook_url: str | None = Field(default=None, min_length=10, max_length=1000)
    signing_secret: str | None = Field(default=None, max_length=256)
    subscribed_events: list[NotificationEventType] | None = None
    is_enabled: bool | None = None


class NotificationChannelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    channel_type: str
    webhook_url_masked: str
    has_signing_secret: bool = False
    subscribed_events: list[str]
    is_enabled: bool
    created_at: datetime
    updated_at: datetime


class NotificationDeliveryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    channel_id: int | None = None
    pipeline_run_id: int | None = None
    event_type: str
    payload_preview: str
    status: str
    http_status: int | None = None
    business_message: str = ""
    attempt_count: int = 1
    error_message: str
    last_attempt_at: datetime | None = None
    created_at: datetime
