"""统一回收站核心服务：删除索引记录、批量恢复、永久删除审批、关联校验与清理策略。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.notifications.notification_service import NotificationService
from app.modules.recycle_bin.models import RecycleBinRecord, RecyclePurgeApproval
from app.modules.recycle_bin.registry import soft_delete_registry
from app.modules.recycle_bin.schemas import (
    RecycleBatchRestoreRequest,
    RecycleBatchRestoreResponse,
    RecycleBinRecordOut,
    RecycleCleanupPolicyRequest,
    RecycleCleanupResult,
    RecyclePurgeApprovalOut,
    RecyclePurgeRequestCreate,
    RecyclePurgeReviewDecision,
    RecycleRestoreItemResult,
)
from app.modules.system.service import record_audit


class RecycleBinService:
    """统一资源回收站服务（仅通过 SoftDeleteRegistry 契约调用所属模块）。"""

    @staticmethod
    def record_soft_delete(
        db: Session,
        *,
        organization_id: int,
        project_id: int,
        resource_type: str,
        resource_id: int,
        resource_key: str,
        resource_name: str,
        deleted_by: int | None,
        deleted_by_name: str,
        delete_source: str = "manual",
        delete_reason: str = "",
        snapshot_json: dict[str, Any] | None = None,
        retention_days: int = 30,
    ) -> RecycleBinRecord:
        """由各业务模块在执行软删除时登记回收站索引（同事务内 flush）。"""
        now = datetime.now(UTC)
        existing = db.scalar(
            select(RecycleBinRecord).where(
                RecycleBinRecord.project_id == project_id,
                RecycleBinRecord.resource_type == resource_type,
                RecycleBinRecord.resource_id == resource_id,
                RecycleBinRecord.status == "deleted",
            )
        )
        if existing is not None:
            existing.deleted_at = now
            existing.deleted_by = deleted_by
            existing.deleted_by_name = deleted_by_name
            existing.delete_source = delete_source
            existing.delete_reason = delete_reason
            existing.snapshot_json = snapshot_json or existing.snapshot_json
            existing.retention_expires_at = now + timedelta(days=retention_days)
            db.flush()
            return existing

        rec = RecycleBinRecord(
            organization_id=organization_id,
            project_id=project_id,
            resource_type=resource_type,
            resource_id=resource_id,
            resource_key=resource_key,
            resource_name=resource_name,
            deleted_by=deleted_by,
            deleted_by_name=deleted_by_name,
            delete_source=delete_source,
            delete_reason=delete_reason,
            snapshot_json=snapshot_json or {},
            status="deleted",
            deleted_at=now,
            retention_expires_at=now + timedelta(days=retention_days),
        )
        db.add(rec)
        db.flush()
        return rec

    @staticmethod
    def mark_restored_by_resource(
        db: Session,
        *,
        project_id: int,
        resource_type: str,
        resource_id: int,
        restored_by: int | None,
    ) -> None:
        """业务模块直接恢复自身资源时，同步更新回收站索引状态。"""
        rec = db.scalar(
            select(RecycleBinRecord).where(
                RecycleBinRecord.project_id == project_id,
                RecycleBinRecord.resource_type == resource_type,
                RecycleBinRecord.resource_id == resource_id,
                RecycleBinRecord.status.in_(["deleted", "purge_pending"]),
            )
        )
        if rec is not None:
            rec.status = "restored"
            rec.restored_at = datetime.now(UTC)
            rec.restored_by = restored_by
            db.flush()

    @staticmethod
    def list_records(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        page: int,
        page_size: int,
        resource_type: str | None = None,
        status_filter: str | None = "deleted",
        keyword: str | None = None,
    ) -> PaginatedResponse[RecycleBinRecordOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(RecycleBinRecord).where(RecycleBinRecord.project_id == project_id)
        if resource_type:
            stmt = stmt.where(RecycleBinRecord.resource_type == resource_type)
        if status_filter:
            stmt = stmt.where(RecycleBinRecord.status == status_filter)
        if keyword and keyword.strip():
            pat = f"%{keyword.strip()}%"
            stmt = stmt.where(
                RecycleBinRecord.resource_name.ilike(pat) | RecycleBinRecord.resource_key.ilike(pat)
            )
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(stmt.order_by(RecycleBinRecord.deleted_at.desc()).offset((page - 1) * page_size).limit(page_size)).all()
        return PaginatedResponse(items=[RecycleBinRecordOut.model_validate(r) for r in rows], total=total, page=page, page_size=page_size)

    @staticmethod
    def list_registered_types(db: Session, auth: AuthContext, project_id: int) -> list[str]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return soft_delete_registry.list_resource_types()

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
            handler = soft_delete_registry.get(rec.resource_type)
            if handler is None:
                conflict_count += 1
                results.append(
                    RecycleRestoreItemResult(
                        record_id=rec.id,
                        resource_type=rec.resource_type,
                        resource_id=rec.resource_id,
                        restored=False,
                        conflict_reason=f"资源类型 {rec.resource_type} 未注册软删除恢复契约",
                    )
                )
                continue

            check = handler.check_restore(db, project_id=project_id, resource_id=rec.resource_id)
            if check.missing_dependencies:
                conflict_count += 1
                results.append(
                    RecycleRestoreItemResult(
                        record_id=rec.id,
                        resource_type=rec.resource_type,
                        resource_id=rec.resource_id,
                        restored=False,
                        conflict_reason=f"关联依赖缺失：{'; '.join(check.missing_dependencies)}",
                    )
                )
                continue

            if not check.can_restore and body.conflict_strategy == "reject":
                conflict_count += 1
                results.append(
                    RecycleRestoreItemResult(
                        record_id=rec.id,
                        resource_type=rec.resource_type,
                        resource_id=rec.resource_id,
                        restored=False,
                        conflict_reason=check.conflict_reason or "恢复存在唯一标识冲突",
                    )
                )
                continue

            outcome = handler.restore(
                db,
                project_id=project_id,
                resource_id=rec.resource_id,
                conflict_strategy=body.conflict_strategy,
            )
            if outcome.restored:
                rec.status = "restored"
                rec.restored_at = now
                rec.restored_by = auth.user_id
                restored_count += 1
                results.append(
                    RecycleRestoreItemResult(
                        record_id=rec.id,
                        resource_type=rec.resource_type,
                        resource_id=rec.resource_id,
                        restored=True,
                        renamed_key=outcome.renamed_key,
                    )
                )
            else:
                conflict_count += 1
                results.append(
                    RecycleRestoreItemResult(
                        record_id=rec.id,
                        resource_type=rec.resource_type,
                        resource_id=rec.resource_id,
                        restored=False,
                        conflict_reason=outcome.detail or "恢复失败",
                    )
                )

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
        return [RecyclePurgeApprovalOut.model_validate(r) for r in rows]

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
