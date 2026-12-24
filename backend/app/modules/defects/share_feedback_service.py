"""飞书缺陷匿名分享访问、外部公开反馈提交与审核回写服务。"""
from __future__ import annotations

from datetime import UTC, datetime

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
    PublicShareBatchView,
    PublicSharedDefectItem,
    PublicShareFeedbackRequest,
    ShareReviewDecision,
)
from app.modules.defects.state_machine import (
    validate_external_proposed_status,
    validate_status_transition,
)
from app.modules.notifications.notification_service import NotificationService
from app.modules.notifications.sanitizer import sanitize_message_text
from app.modules.projects.models import Project
from app.modules.system.service import record_audit

SAFE_SHAREABLE_FIELD_WHITELIST = set(DEFAULT_SHARE_ALLOWED_FIELDS)


def _sanitize_allowed_fields(requested: list[str] | None) -> list[str]:
    """强制将可见字段限制在安全白名单内，绝不允许暴露敏感环境、密钥或内部证据。"""
    if not requested:
        return list(DEFAULT_SHARE_ALLOWED_FIELDS)
    filtered = [field for field in requested if field in SAFE_SHAREABLE_FIELD_WHITELIST]
    for must_keep in ("defect_key", "title", "severity", "priority", "status"):
        if must_keep not in filtered:
            filtered.append(must_keep)
    return filtered


def _build_public_item(item: DefectShareItem, defect: Defect, allowed_fields: set[str]) -> PublicSharedDefectItem:
    """按允许字段白名单构造匿名脱敏缺陷视图。"""
    return PublicSharedDefectItem(
        share_item_id=item.id,
        defect_id=defect.id,
        defect_key=defect.defect_key,
        title=defect.title,
        module_name=defect.module_name or "",
        category=defect.category or "",
        severity=defect.severity,
        priority=defect.priority,
        status=defect.status,
        reproduction_steps=(
            sanitize_message_text(defect.reproduction_steps) if "reproduction_steps" in allowed_fields else ""
        ),
        actual_result=sanitize_message_text(defect.actual_result) if "actual_result" in allowed_fields else "",
        expected_result=sanitize_message_text(defect.expected_result) if "expected_result" in allowed_fields else "",
        proposed_status=item.proposed_status,
        proposed_fix_note=item.proposed_fix_note,
        submitted_by_name=item.submitted_by_name or "",
        submitted_at=item.submitted_at,
        writeback_status=item.writeback_status,
    )


def _load_valid_share_batch(db: Session, share_token: str) -> DefectShareBatch:
    """加载有效且未撤销、未过期的分享批次。"""
    batch = db.scalar(select(DefectShareBatch).where(DefectShareBatch.share_token == share_token))
    if batch is None or batch.revoked_at is not None:
        raise AppError(404, "SHARE_INVALID", "分享链接不存在或已撤销")
    if batch.expires_at <= datetime.now(UTC):
        raise AppError(410, "SHARE_EXPIRED", "分享链接已过期")
    return batch


def _record_denied_feedback(
    db: Session,
    *,
    batch_id: int,
    defect_id: int,
    operator_name: str,
    client_ip: str,
    user_agent: str,
) -> None:
    """记录越权访问非本批次缺陷的审计日志。"""
    db.add(
        DefectShareAccessLog(
            batch_id=batch_id,
            action="denied",
            defect_id=defect_id,
            actor_name=operator_name,
            client_ip=client_ip[:64],
            user_agent=user_agent[:255],
            detail_json={"reason": "defect_not_in_batch"},
        )
    )
    db.commit()


def _validate_writeback_transition(current_status: str, target_status: str) -> None:
    """按服务端状态机校验外部修复回写流转（待确认缺陷经审核/外发修复视为先确认再进入目标状态）。"""
    effective = current_status
    if effective == "待确认" and target_status in {"已修复", "待复测"}:
        validate_status_transition(effective, "已确认")
        effective = "已确认"
    validate_status_transition(effective, target_status)


def _apply_feedback_writeback(
    db: Session,
    *,
    batch: DefectShareBatch,
    item: DefectShareItem,
    defect: Defect,
    raw_status: str,
    normalized_status: str,
) -> None:
    """根据批次审核开关决定待审提案或直接受控回写，并生成系统评论。"""
    old_status = defect.status
    if batch.require_review_before_writeback:
        item.writeback_status = "pending_review"
        db.add(
            DefectComment(
                defect_id=defect.id,
                author_name=f"[外部回写待审]{item.submitted_by_name}",
                content=f"提议状态：{raw_status}（归一化为 {normalized_status}）；说明：{item.proposed_fix_note}",
                is_system_event=True,
                event_type="share_feedback",
            )
        )
        return

    _validate_writeback_transition(old_status, normalized_status)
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


def _record_feedback_logs(
    db: Session,
    *,
    batch: DefectShareBatch,
    item: DefectShareItem,
    defect: Defect,
    raw_status: str,
    normalized_status: str,
    client_ip: str,
    user_agent: str,
) -> None:
    """记录公开反馈的访问日志与操作审计。"""
    db.add(
        DefectShareAccessLog(
            batch_id=batch.id,
            action="feedback",
            defect_id=defect.id,
            actor_name=item.submitted_by_name,
            client_ip=client_ip[:64],
            user_agent=user_agent[:255],
            detail_json={
                "raw_status": raw_status,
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


def _apply_review_decision(
    db: Session,
    *,
    auth: AuthContext,
    item: DefectShareItem,
    defect: Defect,
    body: ShareReviewDecision,
) -> bool:
    """应用审核批准或拒绝决策并写入系统评论，返回缺陷状态是否发生变更。"""
    old_status = defect.status
    item.reviewed_by = auth.user_id
    item.reviewed_at = datetime.now(UTC)
    if body.approve and item.proposed_status:
        _validate_writeback_transition(old_status, item.proposed_status)
        item.writeback_status = "applied"
        defect.status = item.proposed_status
        defect.fix_record = item.proposed_fix_note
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
        return old_status != defect.status

    item.writeback_status = "rejected"
    suffix = f"；说明：{body.comment.strip()}" if body.comment.strip() else ""
    db.add(
        DefectComment(
            defect_id=defect.id,
            author_user_id=auth.user_id,
            author_name=auth.username,
            content=f"拒绝外部回写提案（提交人：{item.submitted_by_name}）{suffix}",
            is_system_event=True,
            event_type="share_feedback",
        )
    )
    return False


class DefectShareFeedbackMixin:
    """公开分享查看、外部反馈提交与内部审核回写能力集合。"""

    _sanitize_allowed_fields = staticmethod(_sanitize_allowed_fields)
    _build_public_item = staticmethod(_build_public_item)
    _load_valid_share_batch = staticmethod(_load_valid_share_batch)

    @staticmethod
    def get_public_share(
        db: Session, share_token: str, *, client_ip: str = "", user_agent: str = ""
    ) -> PublicShareBatchView:
        batch = _load_valid_share_batch(db, share_token)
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

        project = db.get(Project, batch.project_id)
        allowed_fields = set(batch.allowed_fields or DEFAULT_SHARE_ALLOWED_FIELDS)
        return PublicShareBatchView(
            project_name=project.name if project else "",
            title=batch.title,
            expires_at=batch.expires_at,
            require_review_before_writeback=batch.require_review_before_writeback,
            allowed_external_statuses=["已解决", "待复测"],
            items=[_build_public_item(item, defect, allowed_fields) for item, defect in rows],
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
        batch = _load_valid_share_batch(db, share_token)
        item = db.scalar(
            select(DefectShareItem).where(DefectShareItem.batch_id == batch.id, DefectShareItem.defect_id == defect_id)
        )
        if item is None:
            _record_denied_feedback(
                db,
                batch_id=batch.id,
                defect_id=defect_id,
                operator_name=body.operator_name.strip(),
                client_ip=client_ip,
                user_agent=user_agent,
            )
            raise AppError(404, "SHARED_DEFECT_NOT_FOUND", "该缺陷未在此分享批次授权范围内")

        defect = db.scalar(select(Defect).where(Defect.id == defect_id, Defect.deleted_at.is_(None)))
        if defect is None:
            raise AppError(404, "DEFECT_NOT_FOUND", "缺陷不存在或已删除")

        normalized_status = validate_external_proposed_status(body.proposed_status, defect.status)
        item.proposed_status = normalized_status
        item.proposed_fix_note = sanitize_message_text(body.fix_note.strip(), max_length=2000)
        item.submitted_by_name = body.operator_name.strip()
        item.submitted_source = body.source
        item.submitted_at = datetime.now(UTC)

        _apply_feedback_writeback(
            db,
            batch=batch,
            item=item,
            defect=defect,
            raw_status=body.proposed_status,
            normalized_status=normalized_status,
        )
        _record_feedback_logs(
            db,
            batch=batch,
            item=item,
            defect=defect,
            raw_status=body.proposed_status,
            normalized_status=normalized_status,
            client_ip=client_ip,
            user_agent=user_agent,
        )
        db.commit()
        db.refresh(item)
        db.refresh(defect)

        NotificationService.dispatch_event_safe(
            project_id=batch.project_id,
            event_type="defect_status_changed",
            title=f"飞书分享外部反馈：{defect.defect_key} -> {normalized_status}",
            content=(
                f"外部开发 {item.submitted_by_name} 提交状态「{body.proposed_status}」"
                f"（{item.writeback_status}），说明：{item.proposed_fix_note}"
            ),
            resource_type="defect",
            resource_id=defect.id,
        )
        allowed_fields = set(batch.allowed_fields or DEFAULT_SHARE_ALLOWED_FIELDS)
        return _build_public_item(item, defect, allowed_fields)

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
        if item.writeback_status != "pending_review":
            raise AppError(
                409,
                "SHARE_ITEM_ALREADY_REVIEWED",
                f"该分享回写提案当前状态为 {item.writeback_status}，不可重复审核",
            )
        if body.approve and not item.proposed_status:
            raise AppError(400, "PROPOSED_STATUS_MISSING", "分享回写提案缺少目标状态，无法批准回写")

        status_changed = _apply_review_decision(db, auth=auth, item=item, defect=defect, body=body)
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
