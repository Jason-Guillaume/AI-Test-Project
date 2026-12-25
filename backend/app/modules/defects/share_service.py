"""飞书缺陷受控匿名分享批次管理与外发服务（公开反馈与审核回写由 share_feedback_service 承载并在此兼容导出）。

安全红线：
1. 不可预测高强度 Token、明确有效期、可随时撤销；
2. 最小可见范围（allowed_fields），默认不公开敏感环境、密钥、api_evidence 与内部附件；
3. 全量记录匿名访问与外部提交审计（DefectShareAccessLog）；
4. 外部操作仅允许提交「已解决」或「待复测」状态，禁止完整缺陷修改或非法状态越权；
5. 飞书群通知属于业务通知能力，经由 NotificationService 脱敏投递，失败不回滚主事务。
"""
from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.defects.models import (
    Defect,
    DefectAttachment,
    DefectShareAccessLog,
    DefectShareBatch,
    DefectShareItem,
)
from app.modules.defects.schemas import (
    DefectShareAccessLogOut,
    DefectShareAttachmentSummaryOut,
    DefectShareBatchOut,
    DefectShareCreate,
    DefectShareItemOut,
)
from app.modules.defects.share_feedback_service import (
    SAFE_SHAREABLE_FIELD_WHITELIST,
    DefectShareFeedbackMixin,
    _sanitize_allowed_fields,
)
from app.modules.notifications.feishu_sender import build_defect_share_feishu_card
from app.modules.notifications.notification_service import NotificationService
from app.modules.projects.models import Project
from app.modules.system.service import record_audit

__all__ = ["DefectShareService", "SAFE_SHAREABLE_FIELD_WHITELIST"]


class DefectShareService(DefectShareFeedbackMixin):
    """飞书受控匿名缺陷分享、外部回写与访问审计服务。"""

    @staticmethod
    def create_share_batch(
        db: Session, auth: AuthContext, project_id: int, body: DefectShareCreate
    ) -> DefectShareBatchOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        defects = db.scalars(
            select(Defect).where(
                Defect.project_id == project_id,
                Defect.id.in_(body.defect_ids),
                Defect.deleted_at.is_(None),
            )
        ).all()
        if not defects:
            raise AppError(400, "NO_DEFECTS_SELECTED", "未找到可分享的有效缺陷")

        token = secrets.token_urlsafe(36)
        allowed_fields = _sanitize_allowed_fields(body.allowed_fields)
        batch = DefectShareBatch(
            project_id=project_id,
            title=body.title.strip(),
            share_token=token,
            require_review_before_writeback=body.require_review_before_writeback,
            include_attachments=body.include_attachments,
            allowed_fields=allowed_fields,
            feishu_channel_id=body.feishu_channel_id,
            expires_at=datetime.now(UTC) + timedelta(hours=body.expires_hours),
            created_by=auth.user_id,
        )
        db.add(batch)
        db.flush()
        for defect in defects:
            db.add(DefectShareItem(batch_id=batch.id, defect_id=defect.id))

        published_attachment_count = 0
        if body.include_attachments and body.publish_internal_attachments:
            defect_id_list = [defect.id for defect in defects]
            internal_atts = db.scalars(
                select(DefectAttachment).where(
                    DefectAttachment.project_id == project_id,
                    DefectAttachment.defect_id.in_(defect_id_list),
                    DefectAttachment.is_internal.is_(True),
                )
            ).all()
            for att in internal_atts:
                att.is_internal = False
            published_attachment_count = len(internal_atts)

        record_audit(
            db,
            action="defect.share.create",
            resource_type="defect_share_batch",
            resource_id=batch.id,
            summary=(
                f"创建飞书缺陷分享批次：{batch.title}（{len(defects)} 条"
                + (f"，并同步公开 {published_attachment_count} 个附件" if published_attachment_count else "")
                + "）"
            ),
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
            detail={
                "include_attachments": body.include_attachments,
                "published_internal_attachments": published_attachment_count,
            },
        )
        db.commit()
        db.refresh(batch)

        project = db.get(Project, project_id)
        project_name = project.name if project else f"项目 #{project_id}"
        base_url = (settings.PUBLIC_APP_BASE_URL or "").strip().rstrip("/")
        share_path = f"/share/defects/{token}"
        share_url = f"{base_url}{share_path}" if base_url else share_path
        expires_display = batch.expires_at.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")

        card_payload = build_defect_share_feishu_card(
            project_name=project_name,
            batch_title=batch.title,
            defect_count=len(defects),
            share_url=share_url,
            expires_at_display=expires_display,
            require_review=batch.require_review_before_writeback,
        )
        delivery_results = NotificationService.dispatch_event_safe(
            project_id=project_id,
            event_type="defect_shared",
            title=f"缺陷分享：{batch.title}",
            content=f"所属项目：{project_name}；缺陷数量：{len(defects)} 条；有效期至：{expires_display}；访问链接：{share_url}",
            resource_type="defect_share_batch",
            resource_id=batch.id,
            feishu_channel_id=body.feishu_channel_id,
            ad_hoc_webhook_url=body.feishu_webhook_url,
            card_payload=card_payload,
        )
        if any(result.status == "sent" for result in delivery_results):
            batch.feishu_webhook_notified = True
            db.commit()
            db.refresh(batch)

        return DefectShareBatchOut.model_validate(batch)

    @staticmethod
    def get_attachment_summary(
        db: Session, auth: AuthContext, project_id: int, defect_ids: list[int]
    ) -> DefectShareAttachmentSummaryOut:
        """统计所选缺陷的附件/截图数量及公开状态，供分享弹窗明确提示。"""
        require_project_role(db, auth, project_id, min_role="viewer")
        if not defect_ids:
            return DefectShareAttachmentSummaryOut()
        atts = db.scalars(
            select(DefectAttachment)
            .join(Defect, Defect.id == DefectAttachment.defect_id)
            .where(
                DefectAttachment.project_id == project_id,
                DefectAttachment.defect_id.in_(defect_ids[:100]),
                Defect.deleted_at.is_(None),
            )
        ).all()
        image_count = sum(1 for a in atts if a.is_screenshot)
        public_atts = [a for a in atts if not a.is_internal]
        internal_atts = [a for a in atts if a.is_internal]
        return DefectShareAttachmentSummaryOut(
            total_count=len(atts),
            image_count=image_count,
            public_count=len(public_atts),
            public_image_count=sum(1 for a in public_atts if a.is_screenshot),
            internal_count=len(internal_atts),
            internal_image_count=sum(1 for a in internal_atts if a.is_screenshot),
        )

    @staticmethod
    def list_share_batches(db: Session, auth: AuthContext, project_id: int) -> list[DefectShareBatchOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(DefectShareBatch)
            .where(DefectShareBatch.project_id == project_id)
            .order_by(DefectShareBatch.id.desc())
        ).all()
        return [DefectShareBatchOut.model_validate(batch) for batch in rows]

    @staticmethod
    def list_share_items(
        db: Session, auth: AuthContext, project_id: int, batch_id: int
    ) -> list[DefectShareItemOut]:
        """查询分享批次下的全部缺陷授权项与回写提案明细（供内部审核人获取 share_item_id）。"""
        require_project_role(db, auth, project_id, min_role="viewer")
        batch = db.scalar(
            select(DefectShareBatch).where(DefectShareBatch.id == batch_id, DefectShareBatch.project_id == project_id)
        )
        if batch is None:
            raise AppError(404, "SHARE_BATCH_NOT_FOUND", "分享批次不存在")
        rows = db.execute(
            select(DefectShareItem, Defect)
            .join(Defect, Defect.id == DefectShareItem.defect_id)
            .where(DefectShareItem.batch_id == batch.id)
            .order_by(DefectShareItem.id.asc())
        ).all()
        return [
            DefectShareItemOut(
                share_item_id=item.id,
                batch_id=item.batch_id,
                defect_id=defect.id,
                defect_key=defect.defect_key,
                title=defect.title,
                severity=defect.severity,
                priority=defect.priority,
                current_status=defect.status,
                proposed_status=item.proposed_status,
                proposed_fix_note=item.proposed_fix_note,
                submitted_by_name=item.submitted_by_name,
                submitted_source=item.submitted_source,
                submitted_at=item.submitted_at,
                writeback_status=item.writeback_status,
                reviewed_by=item.reviewed_by,
                reviewed_at=item.reviewed_at,
            )
            for item, defect in rows
        ]

    @staticmethod
    def list_access_logs(
        db: Session, auth: AuthContext, project_id: int, batch_id: int
    ) -> list[DefectShareAccessLogOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        batch = db.scalar(
            select(DefectShareBatch).where(DefectShareBatch.id == batch_id, DefectShareBatch.project_id == project_id)
        )
        if batch is None:
            raise AppError(404, "SHARE_BATCH_NOT_FOUND", "分享批次不存在")
        rows = db.scalars(
            select(DefectShareAccessLog)
            .where(DefectShareAccessLog.batch_id == batch.id)
            .order_by(DefectShareAccessLog.id.desc())
            .limit(200)
        ).all()
        return [DefectShareAccessLogOut.model_validate(row) for row in rows]

    @staticmethod
    def revoke_share_batch(db: Session, auth: AuthContext, project_id: int, batch_id: int) -> None:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        batch = db.scalar(
            select(DefectShareBatch).where(DefectShareBatch.id == batch_id, DefectShareBatch.project_id == project_id)
        )
        if batch is None:
            raise AppError(404, "SHARE_BATCH_NOT_FOUND", "分享批次不存在")
        batch.revoked_at = datetime.now(UTC)
        record_audit(
            db,
            action="defect.share.revoke",
            resource_type="defect_share_batch",
            resource_id=batch.id,
            summary=f"撤销飞书缺陷分享链接：{batch.title}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
