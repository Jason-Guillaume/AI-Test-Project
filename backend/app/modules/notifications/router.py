"""通知管理与飞书渠道 REST API 路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.core.pagination import PaginatedResponse
from app.modules.notifications.notification_service import NotificationService
from app.modules.notifications.schemas import (
    NotificationBatchReadRequest,
    NotificationChannelCreate,
    NotificationChannelOut,
    NotificationChannelUpdate,
    NotificationDeliveryOut,
    NotificationOut,
    NotificationSummaryOut,
)

router = APIRouter(tags=["notifications"])


@router.get("/notifications", response_model=PaginatedResponse[NotificationOut])
def list_notifications(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    project_id: int | None = Query(default=None),
    is_read: bool | None = Query(default=None),
    event_type: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[NotificationOut]:
    return NotificationService.list_notifications(
        db, auth, page=page, page_size=page_size, project_id=project_id, is_read=is_read, event_type=event_type
    )


@router.get("/notifications/summary", response_model=NotificationSummaryOut)
def get_notification_summary(
    project_id: int | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> NotificationSummaryOut:
    return NotificationService.get_summary(db, auth, project_id=project_id)


@router.post("/notifications/{notification_id}/read", response_model=NotificationOut)
def mark_notification_read(
    notification_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> NotificationOut:
    return NotificationService.mark_read(db, auth, notification_id)


@router.post("/notifications/batch-read")
def batch_mark_notifications_read(
    body: NotificationBatchReadRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    return NotificationService.mark_batch_read(db, auth, body)


@router.get("/projects/{project_id}/notification-channels", response_model=list[NotificationChannelOut])
def list_notification_channels(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[NotificationChannelOut]:
    return NotificationService.list_channels(db, auth, project_id)


@router.post("/projects/{project_id}/notification-channels", response_model=NotificationChannelOut, status_code=status.HTTP_201_CREATED)
def create_notification_channel(
    project_id: int,
    body: NotificationChannelCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> NotificationChannelOut:
    return NotificationService.create_channel(db, auth, project_id, body)


@router.patch("/projects/{project_id}/notification-channels/{channel_id}", response_model=NotificationChannelOut)
def update_notification_channel(
    project_id: int,
    channel_id: int,
    body: NotificationChannelUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> NotificationChannelOut:
    return NotificationService.update_channel(db, auth, project_id, channel_id, body)


@router.delete("/projects/{project_id}/notification-channels/{channel_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_notification_channel(
    project_id: int,
    channel_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> None:
    NotificationService.delete_channel(db, auth, project_id, channel_id)


@router.post("/projects/{project_id}/notification-channels/{channel_id}/test", response_model=NotificationDeliveryOut)
def test_notification_channel(
    project_id: int,
    channel_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> NotificationDeliveryOut:
    return NotificationService.test_channel(db, auth, project_id, channel_id)


@router.get("/projects/{project_id}/notification-deliveries", response_model=list[NotificationDeliveryOut])
def list_notification_deliveries(
    project_id: int,
    limit: int = Query(50, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[NotificationDeliveryOut]:
    return NotificationService.list_deliveries(db, auth, project_id, limit=limit)


@router.get(
    "/projects/{project_id}/notification-deliveries/paged",
    response_model=PaginatedResponse[NotificationDeliveryOut],
)
def list_notification_deliveries_paged(
    project_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    channel_id: int | None = Query(default=None),
    status: str | None = Query(default=None),
    event_type: str | None = Query(default=None),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[NotificationDeliveryOut]:
    return NotificationService.list_deliveries_paged(
        db,
        auth,
        project_id,
        page=page,
        page_size=page_size,
        channel_id=channel_id,
        status=status,
        event_type=event_type,
        date_from=date_from,
        date_to=date_to,
        keyword=keyword,
    )
