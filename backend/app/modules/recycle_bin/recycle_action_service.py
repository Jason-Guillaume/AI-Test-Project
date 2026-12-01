"""统一回收站批量恢复、永久删除审批与保留期清理执行服务。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.notifications.notification_service import NotificationService
from app.modules.recycle_bin.models import RecycleBinRecord, RecyclePurgeApproval
from app.modules.recycle_bin.registry import soft_delete_registry
from app.modules.recycle_bin.schemas import (
    RecycleBatchRestoreRequest,
    RecycleBatchRestoreResponse,
    RecycleCleanupPolicyRequest,
    RecycleCleanupResult,
    RecyclePurgeApprovalOut,
    RecyclePurgeRequestCreate,
    RecyclePurgeReviewDecision,
    RecycleRestoreItemResult,
)
from app.modules.system.service import record_audit


def _restore_single_record(
    db: Session,
    *,
    project_id: int,
    rec: RecycleBinRecord,
    conflict_strategy: str,
    user_id: int,
    now: datetime,
) -> RecycleRestoreItemResult:
    """对单条回收站记录执行注册契约校验与恢复。"""
    handler = soft_delete_registry.get(rec.resource_type)
    if handler is None:
        return RecycleRestoreItemResult(
            record_id=rec.id,
            resource_type=rec.resource_type,
            resource_id=rec.resource_id,
            restored=False,
            conflict_reason=f"资源类型 {rec.resource_type} 未注册软删除恢复契约",
        )

    check = handler.check_restore(db, project_id=project_id, resource_id=rec.resource_id)
    if check.missing_dependencies:
        return RecycleRestoreItemResult(
            record_id=rec.id,
            resource_type=rec.resource_type,
            resource_id=rec.resource_id,
            restored=False,
            conflict_reason=f"关联依赖缺失：{'; '.join(check.missing_dependencies)}",
        )
    if not check.can_restore and conflict_strategy == "reject":
        return RecycleRestoreItemResult(
            record_id=rec.id,
            resource_type=rec.resource_type,
            resource_id=rec.resource_id,
            restored=False,
            conflict_reason=check.conflict_reason or "恢复存在唯一标识冲突",
        )

    outcome = handler.restore(
        db,
        project_id=project_id,
        resource_id=rec.resource_id,
        conflict_strategy=conflict_strategy,
    )
    if not outcome.restored:
        return RecycleRestoreItemResult(
            record_id=rec.id,
            resource_type=rec.resource_type,
            resource_id=rec.resource_id,
            restored=False,
            conflict_reason=outcome.detail or "恢复失败",
        )

    rec.status = "restored"
    rec.restored_at = now
    rec.restored_by = user_id
    return RecycleRestoreItemResult(
        record_id=rec.id,
        resource_type=rec.resource_type,
        resource_id=rec.resource_id,
        restored=True,
        renamed_key=outcome.renamed_key,
    )


class RecycleActionMixin:
    """回收站批量恢复、永久删除审批与保留期清理能力集合。"""

    @staticmethod
    def batch_restore(
        db: Session, auth: AuthContext, project_id: int, body: RecycleBatchRestoreRequest
    ) -> RecycleBatchRestoreResponse:
        """批量恢复回收站资源：逐项经注册契约执行关联与冲突校验。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        records = db.scalars(
            select(RecycleBinRecord).where(
                RecycleBinRecord.project_id == project_id,
                RecycleBinRecord.id.in_(body.record_ids),
                RecycleBinRecord.status.in_(["deleted", "purge_pending"]),
            )
        ).all()

        results: list[RecycleRestoreItemResult] = []
        restored_count = 0
        conflict_count = 0
        now = datetime.now(UTC)

        for rec in records:
            item_result = _restore_single_record(
                db,
                project_id=project_id,
                rec=rec,
                conflict_strategy=body.conflict_strategy,
                user_id=auth.user_id,
                now=now,
            )
            results.append(item_result)
            if item_result.restored:
                restored_count += 1
            else:
                conflict_count += 1

        if restored_count > 0:
            record_audit(
                db,
                action="recycle_bin.batch_restore",
                resource_type="recycle_bin",
                resource_id=project_id,
                summary=f"批量恢复回收站资源 {restored_count} 项（冲突跳过 {conflict_count} 项）",
                actor_user_id=auth.user_id,
                actor_username=auth.username,
                organization_id=org_id,
                project_id=project_id,
            )
        db.commit()
        return RecycleBatchRestoreResponse(
            restored_count=restored_count,
            conflict_count=conflict_count,
            results=results,
        )

    @staticmethod
    def request_purge_approval(
        db: Session, auth: AuthContext, project_id: int, record_id: int, body: RecyclePurgeRequestCreate
    ) -> RecyclePurgeApprovalOut:
        """发起永久删除审批申请（先执行所属模块关联关系校验）。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        rec = db.scalar(
            select(RecycleBinRecord).where(
                RecycleBinRecord.id == record_id,
                RecycleBinRecord.project_id == project_id,
                RecycleBinRecord.status.in_(["deleted", "purge_pending"]),
            )
        )
        if rec is None:
            raise AppError(404, "RECYCLE_RECORD_NOT_FOUND", "回收站记录不存在或已处理")

        handler = soft_delete_registry.get(rec.resource_type)
        if handler is None:
            raise AppError(400, "SOFT_DELETE_HANDLER_MISSING", f"资源类型 {rec.resource_type} 未注册清理契约")

        purge_check = handler.check_purge(db, project_id=project_id, resource_id=rec.resource_id)
        if not purge_check.can_purge:
            raise AppError(
                409,
                "PURGE_DEPENDENCY_BLOCKED",
                f"存在未解除关联，禁止永久删除：{'; '.join(purge_check.blocking_reasons)}",
            )

        existing_pending = db.scalar(
            select(RecyclePurgeApproval).where(
                RecyclePurgeApproval.record_id == rec.id,
                RecyclePurgeApproval.status == "pending",
            )
        )
        if existing_pending is not None:
            raise AppError(409, "PURGE_APPROVAL_EXISTS", "该记录已有待审批的永久删除申请")

        rec.status = "purge_pending"
        approval = RecyclePurgeApproval(
            project_id=project_id,
            record_id=rec.id,
            requested_by=auth.user_id,
            requested_by_name=auth.username,
            request_reason=body.reason.strip(),
            status="pending",
        )
        db.add(approval)
        db.flush()
        record_audit(
            db,
            action="recycle_bin.purge_request",
            resource_type=rec.resource_type,
            resource_id=rec.resource_id,
            summary=f"申请永久删除 {rec.resource_type}:{rec.resource_key or rec.resource_id}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(approval)

        NotificationService.dispatch_event_safe(
            project_id=project_id,
            event_type="recycle_purge_request",
            title=f"回收站永久删除待审批：{rec.resource_key or rec.resource_name}",
            content=f"{auth.username} 申请永久删除 {rec.resource_type}（{rec.resource_name}），原因：{approval.request_reason}",
            resource_type="recycle_purge_approval",
            resource_id=approval.id,
        )
        return RecyclePurgeApprovalOut.model_validate(approval)

    @staticmethod
    def list_purge_approvals(
        db: Session, auth: AuthContext, project_id: int, *, status_filter: str | None = None
    ) -> list[RecyclePurgeApprovalOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(RecyclePurgeApproval).where(RecyclePurgeApproval.project_id == project_id)
        if status_filter:
            stmt = stmt.where(RecyclePurgeApproval.status == status_filter)
        rows = db.scalars(stmt.order_by(RecyclePurgeApproval.id.desc())).all()
        return [RecyclePurgeApprovalOut.model_validate(row) for row in rows]

    @staticmethod
    def review_purge_approval(
        db: Session, auth: AuthContext, project_id: int, approval_id: int, body: RecyclePurgeReviewDecision
    ) -> RecyclePurgeApprovalOut:
        """项目负责人或平台管理员审批永久删除；审批通过后经注册契约执行物理清除。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        approval = db.scalar(
            select(RecyclePurgeApproval).where(
                RecyclePurgeApproval.id == approval_id,
                RecyclePurgeApproval.project_id == project_id,
            )
        )
        if approval is None:
            raise AppError(404, "PURGE_APPROVAL_NOT_FOUND", "永久删除审批单不存在")
        if approval.status != "pending":
            raise AppError(400, "PURGE_APPROVAL_ALREADY_REVIEWED", "该审批单已处理")

        rec = db.get(RecycleBinRecord, approval.record_id)
        if rec is None or rec.project_id != project_id:
            raise AppError(404, "RECYCLE_RECORD_NOT_FOUND", "关联回收站记录不存在")

        now = datetime.now(UTC)
        approval.reviewed_by = auth.user_id
        approval.reviewed_by_name = auth.username
        approval.review_comment = body.comment.strip()
        approval.reviewed_at = now

        if body.approve:
            handler = soft_delete_registry.get(rec.resource_type)
            if handler is None:
                raise AppError(400, "SOFT_DELETE_HANDLER_MISSING", f"资源类型 {rec.resource_type} 未注册清理契约")
            check = handler.check_purge(db, project_id=project_id, resource_id=rec.resource_id)
            if not check.can_purge:
                raise AppError(
                    409,
                    "PURGE_DEPENDENCY_BLOCKED",
                    f"存在未解除关联，禁止永久删除：{'; '.join(check.blocking_reasons)}",
                )
            handler.purge(db, project_id=project_id, resource_id=rec.resource_id)
            approval.status = "approved"
            rec.status = "purged"
            rec.purged_at = now
            rec.purged_by = auth.user_id
        else:
            approval.status = "rejected"
            if rec.status == "purge_pending":
                rec.status = "deleted"

        record_audit(
            db,
            action="recycle_bin.purge_review",
            resource_type=rec.resource_type,
            resource_id=rec.resource_id,
            summary=f"审批永久删除 {rec.resource_type}:{rec.resource_key or rec.resource_id} -> {approval.status}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(approval)
        return RecyclePurgeApprovalOut.model_validate(approval)

    @staticmethod
    def run_cleanup_policy(
        db: Session, auth: AuthContext, project_id: int, body: RecycleCleanupPolicyRequest
    ) -> RecycleCleanupResult:
        """按保留期清理回收站过期资源（仅项目负责人/管理员可执行，支持 dry_run）。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        cutoff = datetime.now(UTC) - timedelta(days=body.retention_days)
        stmt = select(RecycleBinRecord).where(
            RecycleBinRecord.project_id == project_id,
            RecycleBinRecord.status == "deleted",
            RecycleBinRecord.deleted_at <= cutoff,
        )
        if body.resource_type:
            stmt = stmt.where(RecycleBinRecord.resource_type == body.resource_type)
        records = db.scalars(stmt.order_by(RecycleBinRecord.deleted_at.asc())).all()

        purged = 0
        skipped = 0
        reasons: list[str] = []
        now = datetime.now(UTC)

        for rec in records:
            handler = soft_delete_registry.get(rec.resource_type)
            if handler is None:
                skipped += 1
                reasons.append(f"{rec.resource_type}#{rec.resource_id}: 未注册清理契约")
                continue
            check = handler.check_purge(db, project_id=project_id, resource_id=rec.resource_id)
            if not check.can_purge:
                skipped += 1
                reasons.append(f"{rec.resource_type}#{rec.resource_id}: {'; '.join(check.blocking_reasons)}")
                continue
            if not body.dry_run:
                handler.purge(db, project_id=project_id, resource_id=rec.resource_id)
                rec.status = "purged"
                rec.purged_at = now
                rec.purged_by = auth.user_id
                purged += 1

        if not body.dry_run and purged > 0:
            record_audit(
                db,
                action="recycle_bin.cleanup_policy",
                resource_type="recycle_bin",
                resource_id=project_id,
                summary=f"执行回收站保留期清理（>{body.retention_days}天）：清除 {purged} 项，跳过 {skipped} 项",
                actor_user_id=auth.user_id,
                actor_username=auth.username,
                organization_id=org_id,
                project_id=project_id,
            )
            db.commit()

        return RecycleCleanupResult(
            matched_count=len(records),
            purged_count=purged,
            skipped_blocked_count=skipped,
            dry_run=body.dry_run,
            skipped_reasons=reasons,
        )
