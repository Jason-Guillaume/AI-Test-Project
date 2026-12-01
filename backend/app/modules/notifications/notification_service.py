"""通知管理核心服务：站内通知、已读/批量已读、飞书机器人渠道与无异常事件分发。"""
from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.database import SessionLocal
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.notifications.feishu_sender import FeishuDeliveryResult, send_feishu_text_message
from app.modules.notifications.models import Notification, NotificationChannel, NotificationDelivery
from app.modules.notifications.sanitizer import mask_webhook_url, sanitize_message_text
from app.modules.notifications.schemas import (
    NotificationBatchReadRequest,
    NotificationChannelCreate,
    NotificationChannelOut,
    NotificationChannelUpdate,
    NotificationDeliveryOut,
    NotificationOut,
    NotificationSummaryOut,
)
from app.modules.projects.models import Project, ProjectMember
from app.modules.system.service import record_audit

logger = logging.getLogger(__name__)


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


class NotificationService:
    """站内通知与飞书业务通知服务（遵循权限隔离、脱敏与失败不回滚主事务红线）。"""

    @staticmethod
    def list_notifications(
        db: Session,
        auth: AuthContext,
        *,
        page: int,
        page_size: int,
        project_id: int | None = None,
        is_read: bool | None = None,
        event_type: str | None = None,
    ) -> PaginatedResponse[NotificationOut]:
        if project_id is not None:
            require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(Notification).where(Notification.recipient_user_id == auth.user_id)
        if project_id is not None:
            stmt = stmt.where(Notification.project_id == project_id)
        if is_read is not None:
            stmt = stmt.where(Notification.is_read == is_read)
        if event_type:
            stmt = stmt.where(Notification.event_type == event_type)
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(stmt.order_by(Notification.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
        return PaginatedResponse(items=[NotificationOut.model_validate(r) for r in rows], total=total, page=page, page_size=page_size)

    @staticmethod
    def get_summary(db: Session, auth: AuthContext, *, project_id: int | None = None) -> NotificationSummaryOut:
        if project_id is not None:
            require_project_role(db, auth, project_id, min_role="viewer")
        base = select(Notification).where(Notification.recipient_user_id == auth.user_id)
        if project_id is not None:
            base = base.where(Notification.project_id == project_id)
        total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
        unread = db.scalar(select(func.count()).select_from(base.where(Notification.is_read.is_(False)).subquery())) or 0
        return NotificationSummaryOut(total_count=total, unread_count=unread)

    @staticmethod
    def mark_read(db: Session, auth: AuthContext, notification_id: int) -> NotificationOut:
        item = db.scalar(
            select(Notification).where(
                Notification.id == notification_id,
                Notification.recipient_user_id == auth.user_id,
            )
        )
        if item is None:
            raise AppError(404, "NOTIFICATION_NOT_FOUND", "通知不存在")
        if not item.is_read:
            item.is_read = True
            item.read_at = datetime.now(UTC)
            db.commit()
            db.refresh(item)
        return NotificationOut.model_validate(item)

    @staticmethod
    def mark_batch_read(db: Session, auth: AuthContext, body: NotificationBatchReadRequest) -> dict[str, int]:
        stmt = select(Notification).where(
            Notification.recipient_user_id == auth.user_id,
            Notification.is_read.is_(False),
        )
        if body.project_id is not None:
            require_project_role(db, auth, body.project_id, min_role="viewer")
            stmt = stmt.where(Notification.project_id == body.project_id)
        if body.notification_ids:
            stmt = stmt.where(Notification.id.in_(body.notification_ids))
        rows = db.scalars(stmt).all()
        now = datetime.now(UTC)
        for r in rows:
            r.is_read = True
            r.read_at = now
        db.commit()
        return {"updated": len(rows)}

    # ─── 飞书机器人业务渠道管理 ──────────────────────────────────────────────

    @staticmethod
    def list_channels(db: Session, auth: AuthContext, project_id: int) -> list[NotificationChannelOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(NotificationChannel)
            .where(NotificationChannel.project_id == project_id)
            .order_by(NotificationChannel.id.desc())
        ).all()
        return [_to_channel_out(c) for c in rows]

    @staticmethod
    def create_channel(db: Session, auth: AuthContext, project_id: int, body: NotificationChannelCreate) -> NotificationChannelOut:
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
    def test_channel(db: Session, auth: AuthContext, project_id: int, channel_id: int) -> NotificationDeliveryOut:
        """测试飞书机器人渠道连通性（如实返回发送结果，不伪造成功）。"""
        require_project_role(db, auth, project_id, min_role="owner")
        ch = db.scalar(
            select(NotificationChannel).where(
                NotificationChannel.id == channel_id,
                NotificationChannel.project_id == project_id,
            )
        )
        if ch is None:
            raise AppError(404, "CHANNEL_NOT_FOUND", "通知渠道不存在")
        webhook_url = decrypt_secret(ch.webhook_url_encrypted)
        signing_secret = decrypt_secret(ch.signing_secret_encrypted) if ch.signing_secret_encrypted else None
        res = send_feishu_text_message(
            webhook_url=webhook_url,
            signing_secret=signing_secret,
            title="AI 测试平台飞书通道测试",
            content=f"项目 #{project_id} 渠道 {ch.name} 连通性测试消息（触发人：{auth.username}）。",
        )
        delivery = NotificationDelivery(
            project_id=project_id,
            channel_id=ch.id,
            event_type="system",
            payload_preview=res.payload_preview,
            status=res.status,
            http_status=res.http_status,
            error_message=res.error_message,
        )
        db.add(delivery)
        db.commit()
        db.refresh(delivery)
        return NotificationDeliveryOut.model_validate(delivery)

    @staticmethod
    def list_deliveries(db: Session, auth: AuthContext, project_id: int, *, limit: int = 50) -> list[NotificationDeliveryOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(NotificationDelivery)
            .where(NotificationDelivery.project_id == project_id)
            .order_by(NotificationDelivery.id.desc())
            .limit(limit)
        ).all()
        return [NotificationDeliveryOut.model_validate(r) for r in rows]

    # ─── 跨模块事件分发（独立会话 + 异常隔离，绝不回滚核心业务事务） ────────

    @staticmethod
    def dispatch_event_safe(
        *,
        project_id: int,
        event_type: str,
        title: str,
        content: str,
        resource_type: str = "",
        resource_id: int | None = None,
        recipient_user_ids: list[int] | None = None,
        feishu_channel_id: int | None = None,
        ad_hoc_webhook_url: str | None = None,
    ) -> list[FeishuDeliveryResult]:
        """在独立数据库会话中落库站内通知并推送飞书群，任何异常均被捕获记录而不影响主事务。"""
        results: list[FeishuDeliveryResult] = []
        try:
            with SessionLocal() as ndb:
                project = ndb.get(Project, project_id)
                if project is None:
                    return results

                safe_title = sanitize_message_text(title, max_length=200)
                safe_content = sanitize_message_text(content, max_length=2000)

                # 1. 解析接收人集合（仅限本项目成员，防越权泄露）
                member_ids = set(
                    ndb.scalars(
                        select(ProjectMember.user_id).where(ProjectMember.project_id == project_id)
                    ).all()
                )
                if project.created_by:
                    member_ids.add(project.created_by)

                if recipient_user_ids is not None:
                    target_users = sorted(member_ids.intersection(set(recipient_user_ids)))
                else:
                    target_users = sorted(member_ids)

                for uid in target_users:
                    ndb.add(
                        Notification(
                            organization_id=project.organization_id,
                            project_id=project_id,
                            recipient_user_id=uid,
                            event_type=event_type,
                            title=safe_title,
                            content=safe_content,
                            resource_type=resource_type,
                            resource_id=resource_id,
                        )
                    )

                # 2. 飞书机器人推送（按渠道订阅事件或显式指定）
                if ad_hoc_webhook_url:
                    res = send_feishu_text_message(
                        webhook_url=ad_hoc_webhook_url,
                        title=safe_title,
                        content=safe_content,
                    )
                    results.append(res)
                    ndb.add(
                        NotificationDelivery(
                            project_id=project_id,
                            channel_id=None,
                            event_type=event_type,
                            payload_preview=res.payload_preview,
                            status=res.status,
                            http_status=res.http_status,
                            error_message=res.error_message,
                        )
                    )
                else:
                    ch_stmt = select(NotificationChannel).where(
                        NotificationChannel.project_id == project_id,
                        NotificationChannel.is_enabled.is_(True),
                    )
                    if feishu_channel_id is not None:
                        ch_stmt = ch_stmt.where(NotificationChannel.id == feishu_channel_id)
                    channels = ndb.scalars(ch_stmt).all()
                    for ch in channels:
                        subscribed = set(ch.subscribed_events or [])
                        if feishu_channel_id is None and event_type not in subscribed:
                            continue
                        webhook_url = decrypt_secret(ch.webhook_url_encrypted)
                        signing_secret = decrypt_secret(ch.signing_secret_encrypted) if ch.signing_secret_encrypted else None
                        res = send_feishu_text_message(
                            webhook_url=webhook_url,
                            signing_secret=signing_secret,
                            title=safe_title,
                            content=safe_content,
                        )
                        results.append(res)
                        ndb.add(
                            NotificationDelivery(
                                project_id=project_id,
                                channel_id=ch.id,
                                event_type=event_type,
                                payload_preview=res.payload_preview,
                                status=res.status,
                                http_status=res.http_status,
                                error_message=res.error_message,
                            )
                        )
                ndb.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning("通知分发失败（已隔离，不影响核心业务事务）：%s", exc)
        return results
