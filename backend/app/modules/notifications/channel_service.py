"""飞书机器人业务通知渠道 CRUD 与投递历史查询服务。"""
from __future__ import annotations

from datetime import UTC, datetime, time

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.crypto import encrypt_secret
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.notifications.models import NotificationChannel, NotificationDelivery
from app.modules.notifications.sanitizer import mask_webhook_url
from app.modules.notifications.schemas import (
    NotificationChannelCreate,
    NotificationChannelOut,
    NotificationChannelUpdate,
    NotificationDeliveryOut,
)
from app.modules.system.service import record_audit


def _escape_like(keyword: str) -> str:
    escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _parse_date_bound(raw: str | None, *, end_of_day: bool) -> datetime | None:
    if not raw or not raw.strip():
        return None
    text = raw.strip()
    try:
        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            d = datetime.strptime(text, "%Y-%m-%d").date()
            return datetime.combine(d, time.max if end_of_day else time.min, tzinfo=UTC)
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    except ValueError as exc:
        raise AppError(422, "INVALID_DATE_FILTER", f"日期筛选格式无效：{raw}") from exc


def _to_channel_out(ch: NotificationChannel) -> NotificationChannelOut:
    return NotificationChannelOut(
        id=ch.id,
        project_id=ch.project_id,
        name=ch.name,
        channel_type=ch.channel_type,
        webhook_url_masked=ch.webhook_url_masked,
        has_signing_secret=bool(ch.signing_secret_encrypted),
        subscribed_events=list(ch.subscribed_events or []),
        is_enabled=ch.is_enabled,
        created_at=ch.created_at,
        updated_at=ch.updated_at,
    )


class NotificationChannelMixin:
    """飞书机器人通知渠道配置与投递日志查询能力集合。"""

    @staticmethod
    def list_channels(db: Session, auth: AuthContext, project_id: int) -> list[NotificationChannelOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(NotificationChannel)
            .where(NotificationChannel.project_id == project_id)
            .order_by(NotificationChannel.id.desc())
        ).all()
        return [_to_channel_out(ch) for ch in rows]

    @staticmethod
    def create_channel(
        db: Session, auth: AuthContext, project_id: int, body: NotificationChannelCreate
    ) -> NotificationChannelOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        ch = NotificationChannel(
            project_id=project_id,
            name=body.name.strip(),
            channel_type=body.channel_type,
            webhook_url_encrypted=encrypt_secret(body.webhook_url.strip()),
            webhook_url_masked=mask_webhook_url(body.webhook_url),
            signing_secret_encrypted=encrypt_secret(body.signing_secret.strip()) if body.signing_secret else None,
            subscribed_events=list(body.subscribed_events),
            is_enabled=body.is_enabled,
            created_by=auth.user_id,
        )
        db.add(ch)
        db.flush()
        record_audit(
            db,
            action="notification_channel.create",
            resource_type="notification_channel",
            resource_id=ch.id,
            summary=f"创建飞书通知渠道：{ch.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(ch)
        return _to_channel_out(ch)

    @staticmethod
    def update_channel(
        db: Session, auth: AuthContext, project_id: int, channel_id: int, body: NotificationChannelUpdate
    ) -> NotificationChannelOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        ch = db.scalar(
            select(NotificationChannel).where(
                NotificationChannel.id == channel_id,
                NotificationChannel.project_id == project_id,
            )
        )
        if ch is None:
            raise AppError(404, "CHANNEL_NOT_FOUND", "通知渠道不存在")
        if body.name is not None:
            ch.name = body.name.strip()
        if body.webhook_url is not None:
            ch.webhook_url_encrypted = encrypt_secret(body.webhook_url.strip())
            ch.webhook_url_masked = mask_webhook_url(body.webhook_url)
        if body.signing_secret is not None:
            ch.signing_secret_encrypted = encrypt_secret(body.signing_secret.strip()) if body.signing_secret.strip() else None
        if body.subscribed_events is not None:
            ch.subscribed_events = list(body.subscribed_events)
        if body.is_enabled is not None:
            ch.is_enabled = body.is_enabled
        record_audit(
            db,
            action="notification_channel.update",
            resource_type="notification_channel",
            resource_id=ch.id,
            summary=f"更新飞书通知渠道：{ch.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(ch)
        return _to_channel_out(ch)

    @staticmethod
    def delete_channel(db: Session, auth: AuthContext, project_id: int, channel_id: int) -> None:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        ch = db.scalar(
            select(NotificationChannel).where(
                NotificationChannel.id == channel_id,
                NotificationChannel.project_id == project_id,
            )
        )
        if ch is None:
            raise AppError(404, "CHANNEL_NOT_FOUND", "通知渠道不存在")
        name = ch.name
        db.delete(ch)
        record_audit(
            db,
            action="notification_channel.delete",
            resource_type="notification_channel",
            resource_id=channel_id,
            summary=f"删除飞书通知渠道：{name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()

    @staticmethod
    def list_deliveries(
        db: Session, auth: AuthContext, project_id: int, *, limit: int = 50
    ) -> list[NotificationDeliveryOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(NotificationDelivery)
            .where(NotificationDelivery.project_id == project_id)
            .order_by(NotificationDelivery.created_at.desc(), NotificationDelivery.id.desc())
            .limit(limit)
        ).all()
        return [NotificationDeliveryOut.model_validate(row) for row in rows]

    @staticmethod
    def list_deliveries_paged(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        page: int = 1,
        page_size: int = 20,
        channel_id: int | None = None,
        status: str | None = None,
        event_type: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        keyword: str | None = None,
    ) -> PaginatedResponse[NotificationDeliveryOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(NotificationDelivery).where(NotificationDelivery.project_id == project_id)
        if channel_id is not None:
            stmt = stmt.where(NotificationDelivery.channel_id == channel_id)
        if status and status.strip():
            stmt = stmt.where(NotificationDelivery.status == status.strip())
        if event_type and event_type.strip():
            stmt = stmt.where(NotificationDelivery.event_type == event_type.strip())
        start_dt = _parse_date_bound(date_from, end_of_day=False)
        end_dt = _parse_date_bound(date_to, end_of_day=True)
        if start_dt is not None:
            stmt = stmt.where(NotificationDelivery.created_at >= start_dt)
        if end_dt is not None:
            stmt = stmt.where(NotificationDelivery.created_at <= end_dt)
        if keyword and keyword.strip():
            pat = _escape_like(keyword.strip())
            stmt = stmt.where(
                or_(
                    NotificationDelivery.payload_preview.ilike(pat, escape="\\"),
                    NotificationDelivery.error_message.ilike(pat, escape="\\"),
                    NotificationDelivery.business_message.ilike(pat, escape="\\"),
                    NotificationDelivery.event_type.ilike(pat, escape="\\"),
                )
            )
        total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
        rows = db.scalars(
            stmt.order_by(NotificationDelivery.created_at.desc(), NotificationDelivery.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        return PaginatedResponse(
            items=[NotificationDeliveryOut.model_validate(row) for row in rows],
            total=total,
            page=page,
            page_size=page_size,
        )
