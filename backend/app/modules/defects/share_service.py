"""飞书缺陷受控匿名分享与审核回写服务。

安全红线：
1. 不可预测高强度 Token、明确有效期、可随时撤销；
2. 最小可见范围（allowed_fields），默认不公开敏感环境、密钥、api_evidence 与内部附件；
3. 全量记录匿名访问与外部提交审计（DefectShareAccessLog）；
4. 外部操作仅允许提交「已解决」或「待复测」状态，禁止完整缺陷修改或非法状态越权；
5. 飞书群通知属于业务通知能力，经由 NotificationService 脱敏投递，失败不回滚主事务。
"""
from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.defects.defect_service import to_defect_out
from app.modules.defects.models import (
    DEFAULT_SHARE_ALLOWED_FIELDS,
    Defect,
    DefectComment,
    DefectShareAccessLog,
    DefectShareBatch,
    DefectShareItem,
)
from app.modules.defects.schemas import (
    DefectOut,
    DefectShareAccessLogOut,
    DefectShareBatchOut,
    DefectShareCreate,
    PublicShareBatchView,
    PublicShareFeedbackRequest,
    PublicSharedDefectItem,
    ShareReviewDecision,
)
from app.modules.defects.state_machine import validate_external_proposed_status
from app.modules.notifications.notification_service import NotificationService
from app.modules.notifications.sanitizer import sanitize_message_text
from app.modules.system.service import record_audit

SAFE_SHAREABLE_FIELD_WHITELIST = set(DEFAULT_SHARE_ALLOWED_FIELDS)


class DefectShareService:
    """飞书受控匿名缺陷分享、外部回写与访问审计服务。"""

    @staticmethod
    def _sanitize_allowed_fields(requested: list[str] | None) -> list[str]:
        """强制将可见字段限制在安全白名单内，绝不允许暴露敏感环境、密钥或内部证据。"""
        if not requested:
            return list(DEFAULT_SHARE_ALLOWED_FIELDS)
        filtered = [f for f in requested if f in SAFE_SHAREABLE_FIELD_WHITELIST]
        # 始终保留最小识别字段
        for must_keep in ("defect_key", "title", "severity", "priority", "status"):
            if must_keep not in filtered:
                filtered.append(must_keep)
        return filtered

    @staticmethod
    def _build_public_item(item: DefectShareItem, defect: Defect, allowed_fields: set[str]) -> PublicSharedDefectItem:
        return PublicSharedDefectItem(
            share_item_id=item.id,
            defect_id=defect.id,
            defect_key=defect.defect_key,
            title=defect.title,
            severity=defect.severity,
            priority=defect.priority,
            status=defect.status,
            reproduction_steps=sanitize_message_text(defect.reproduction_steps) if "reproduction_steps" in allowed_fields else "",
            actual_result=sanitize_message_text(defect.actual_result) if "actual_result" in allowed_fields else "",
            expected_result=sanitize_message_text(defect.expected_result) if "expected_result" in allowed_fields else "",
            proposed_status=item.proposed_status,
            proposed_fix_note=item.proposed_fix_note,
            writeback_status=item.writeback_status,
        )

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
        allowed_fields = DefectShareService._sanitize_allowed_fields(body.allowed_fields)
        batch = DefectShareBatch(
            project_id=project_id,
            title=body.title.strip(),
            share_token=token,
            require_review_before_writeback=body.require_review_before_writeback,
            allowed_fields=allowed_fields,
            feishu_channel_id=body.feishu_channel_id,
            expires_at=datetime.now(UTC) + timedelta(hours=body.expires_hours),
            created_by=auth.user_id,
        )
        db.add(batch)
        db.flush()
        for d in defects:
            db.add(DefectShareItem(batch_id=batch.id, defect_id=d.id))

        record_audit(
            db,
            action="defect.share.create",
            resource_type="defect_share_batch",
            resource_id=batch.id,
            summary=f"创建飞书缺陷分享批次：{batch.title}（{len(defects)} 条）",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(batch)

        # 通过通知服务推送飞书群（异常与无凭据已隔离，不回滚主事务，也不伪造成功）
        defect_summary = "、".join(d.defect_key for d in defects[:5])
        if len(defects) > 5:
            defect_summary += f" 等共 {len(defects)} 条"
        delivery_results = NotificationService.dispatch_event_safe(
            project_id=project_id,
            event_type="defect_shared",
            title=f"缺陷分享：{batch.title}",
            content=f"包含缺陷：{defect_summary}；有效期至 {batch.expires_at.isoformat()}；受控分享路径：/share/defects/{token}",
            resource_type="defect_share_batch",
            resource_id=batch.id,
            feishu_channel_id=body.feishu_channel_id,
            ad_hoc_webhook_url=body.feishu_webhook_url,
        )
        if any(r.status == "sent" for r in delivery_results):
            batch.feishu_webhook_notified = True
            db.commit()
            db.refresh(batch)

        return DefectShareBatchOut.model_validate(batch)

    @staticmethod
    def list_share_batches(db: Session, auth: AuthContext, project_id: int) -> list[DefectShareBatchOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(DefectShareBatch)
            .where(DefectShareBatch.project_id == project_id)
            .order_by(DefectShareBatch.id.desc())
        ).all()
        return [DefectShareBatchOut.model_validate(b) for b in rows]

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
        return [DefectShareAccessLogOut.model_validate(r) for r in rows]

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

    @staticmethod
    def _load_valid_share_batch(db: Session, share_token: str) -> DefectShareBatch:
        batch = db.scalar(select(DefectShareBatch).where(DefectShareBatch.share_token == share_token))
        if batch is None or batch.revoked_at is not None:
            raise AppError(404, "SHARE_INVALID", "分享链接不存在或已撤销")
        if batch.expires_at <= datetime.now(UTC):
            raise AppError(410, "SHARE_EXPIRED", "分享链接已过期")
        return batch

    @staticmethod
    def get_public_share(
        db: Session, share_token: str, *, client_ip: str = "", user_agent: str = ""
    ) -> PublicShareBatchView:
        batch = DefectShareService._load_valid_share_batch(db, share_token)
        now = datetime.now(UTC)
        batch.access_count += 1
        batch.last_accessed_at = now
        db.add(
            DefectShareAccessLog(
                batch_id=batch.id,
                action="view",
                actor_name="anonymous",
                client_ip=client_ip[:64],
                user_agent=user_agent[:255],
            )
        )
        rows = db.execute(
            select(DefectShareItem, Defect)
            .join(Defect, Defect.id == DefectShareItem.defect_id)
            .where(DefectShareItem.batch_id == batch.id, Defect.deleted_at.is_(None))
        ).all()
        db.commit()

        allowed_fields = set(batch.allowed_fields or DEFAULT_SHARE_ALLOWED_FIELDS)
        return PublicShareBatchView(
            title=batch.title,
            expires_at=batch.expires_at,
            require_review_before_writeback=batch.require_review_before_writeback,
            allowed_external_statuses=["已解决", "待复测"],
            items=[DefectShareService._build_public_item(item, d, allowed_fields) for item, d in rows],
        )

    @staticmethod
    def submit_public_feedback(
        db: Session,
        share_token: str,
        defect_id: int,
        body: PublicShareFeedbackRequest,
        *,
        client_ip: str = "",
        user_agent: str = "",
    ) -> PublicSharedDefectItem:
        """开发通过匿名分享页提交「已解决」或「待复测」状态。"""
        batch = DefectShareService._load_valid_share_batch(db, share_token)
        item = db.scalar(
            select(DefectShareItem).where(DefectShareItem.batch_id == batch.id, DefectShareItem.defect_id == defect_id)
        )
        if item is None:
            db.add(
                DefectShareAccessLog(
                    batch_id=batch.id,
                    action="denied",
                    defect_id=defect_id,
                    actor_name=body.operator_name.strip(),
                    client_ip=client_ip[:64],
                    user_agent=user_agent[:255],
                    detail_json={"reason": "defect_not_in_batch"},
                )
            )
            db.commit()
            raise AppError(404, "SHARED_DEFECT_NOT_FOUND", "该缺陷未在此分享批次授权范围内")

        defect = db.scalar(select(Defect).where(Defect.id == defect_id, Defect.deleted_at.is_(None)))
        if defect is None:
            raise AppError(404, "DEFECT_NOT_FOUND", "缺陷不存在或已删除")

        # 严格校验外部允许状态（仅允许 已解决->已修复 或 待复测）
        normalized_status = validate_external_proposed_status(body.proposed_status, defect.status)
        old_status = defect.status

        item.proposed_status = normalized_status
        item.proposed_fix_note = sanitize_message_text(body.fix_note.strip(), max_length=2000)
        item.submitted_by_name = body.operator_name.strip()
        item.submitted_source = body.source
        item.submitted_at = datetime.now(UTC)

        if batch.require_review_before_writeback:
            item.writeback_status = "pending_review"
            db.add(
                DefectComment(
                    defect_id=defect.id,
                    author_name=f"[外部回写待审]{item.submitted_by_name}",
                    content=f"提议状态：{body.proposed_status}（归一化为 {normalized_status}）；说明：{item.proposed_fix_note}",
                    is_system_event=True,
                    event_type="share_feedback",
                )
            )
        else:
            item.writeback_status = "applied"
            defect.status = normalized_status
            defect.fix_record = item.proposed_fix_note
            db.add(
                DefectComment(
                    defect_id=defect.id,
                    author_name=f"[授权回写]{item.submitted_by_name}",
                    content=f"外部回写状态：{old_status} -> {normalized_status}；说明：{item.proposed_fix_note}",
                    is_system_event=True,
                    event_type="share_feedback",
                    field_changes={"status": {"old": old_status, "new": normalized_status}},
                )
            )

        db.add(
            DefectShareAccessLog(
                batch_id=batch.id,
                action="feedback",
                defect_id=defect.id,
                actor_name=item.submitted_by_name,
                client_ip=client_ip[:64],
                user_agent=user_agent[:255],
                detail_json={
                    "raw_status": body.proposed_status,
                    "normalized_status": normalized_status,
                    "writeback_status": item.writeback_status,
                },
            )
        )
        record_audit(
            db,
            action="defect.share.feedback",
            resource_type="defect",
            resource_id=defect.id,
            summary=f"外部提交缺陷处理：{defect.defect_key} -> {normalized_status}（{item.writeback_status}）",
            actor_username=item.submitted_by_name,
            project_id=batch.project_id,
        )
        db.commit()
        db.refresh(item)
        db.refresh(defect)

        NotificationService.dispatch_event_safe(
            project_id=batch.project_id,
            event_type="defect_status_changed",
            title=f"飞书分享外部反馈：{defect.defect_key} -> {normalized_status}",
            content=f"外部开发 {item.submitted_by_name} 提交状态「{body.proposed_status}」（{item.writeback_status}），说明：{item.proposed_fix_note}",
            resource_type="defect",
            resource_id=defect.id,
        )
        allowed_fields = set(batch.allowed_fields or DEFAULT_SHARE_ALLOWED_FIELDS)
        return DefectShareService._build_public_item(item, defect, allowed_fields)

    @staticmethod
    def review_share_writeback(
        db: Session, auth: AuthContext, project_id: int, share_item_id: int, body: ShareReviewDecision
    ) -> DefectOut:
        """测试人员审核外部提交的缺陷修复提案并受控回写正式缺陷状态。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        item = db.get(DefectShareItem, share_item_id)
        if item is None:
            raise AppError(404, "SHARE_ITEM_NOT_FOUND", "分享回写记录不存在")
        batch = db.get(DefectShareBatch, item.batch_id)
        if batch is None or batch.project_id != project_id:
            raise AppError(404, "SHARE_ITEM_NOT_FOUND", "分享回写记录不存在")
        defect = db.scalar(select(Defect).where(Defect.id == item.defect_id, Defect.deleted_at.is_(None)))
        if defect is None:
            raise AppError(404, "DEFECT_NOT_FOUND", "缺陷不存在或已删除")

        old_status = defect.status
        item.reviewed_by = auth.user_id
        item.reviewed_at = datetime.now(UTC)
        status_changed = False
        if body.approve and item.proposed_status:
            item.writeback_status = "applied"
            defect.status = item.proposed_status
            defect.fix_record = item.proposed_fix_note
            status_changed = old_status != defect.status
            db.add(
                DefectComment(
                    defect_id=defect.id,
                    author_user_id=auth.user_id,
                    author_name=auth.username,
                    content=f"审核通过并回写状态：{old_status} -> {defect.status}（提交人：{item.submitted_by_name}）",
                    is_system_event=True,
                    event_type="status_change",
                    field_changes={"status": {"old": old_status, "new": defect.status}},
                )
            )
        else:
            item.writeback_status = "rejected"
            db.add(
                DefectComment(
                    defect_id=defect.id,
                    author_user_id=auth.user_id,
                    author_name=auth.username,
                    content=f"拒绝外部回写提案（提交人：{item.submitted_by_name}）{('；说明：' + body.comment.strip()) if body.comment.strip() else ''}",
                    is_system_event=True,
                    event_type="share_feedback",
                )
            )

        record_audit(
            db,
            action="defect.share.review",
            resource_type="defect",
            resource_id=defect.id,
            summary=f"审核外部回写：{defect.defect_key} -> {item.writeback_status}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(defect)

        if status_changed:
            NotificationService.dispatch_event_safe(
                project_id=project_id,
                event_type="defect_status_changed",
                title=f"外部回写已审核通过：{defect.defect_key} -> {defect.status}",
                content=f"{auth.username} 审核通过了 {item.submitted_by_name} 的修复提案，当前状态：{defect.status}。",
                resource_type="defect",
                resource_id=defect.id,
            )
        return to_defect_out(defect)
