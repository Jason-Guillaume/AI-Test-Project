"""缺陷管理与飞书受控匿名分享/审核回写服务（复用 TestJam bug 编号与活动流模式）。"""
from __future__ import annotations

import io
import secrets
from datetime import UTC, datetime, timedelta

import openpyxl
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.outbound_http import BlockedDestinationError, build_guarded_client
from app.core.pagination import PaginatedResponse
from app.modules.defects.models import Defect, DefectComment, DefectShareBatch, DefectShareItem
from app.modules.defects.schemas import (
    DefectCommentCreate,
    DefectCommentOut,
    DefectCreate,
    DefectOut,
    DefectShareBatchOut,
    DefectShareCreate,
    DefectUpdate,
    PublicShareBatchView,
    PublicShareFeedbackRequest,
    PublicSharedDefectItem,
    ShareReviewDecision,
)
from app.modules.projects.models import Project
from app.modules.system.service import record_audit


class DefectService:
    """缺陷全生命周期、批量导入导出与飞书受控分享回写。"""

    @staticmethod
    def _next_defect_key(db: Session, project_id: int) -> str:
        project = db.get(Project, project_id)
        prefix = project.key if project else f"P{project_id}"
        count = db.scalar(select(func.count()).select_from(Defect).where(Defect.project_id == project_id)) or 0
        return f"{prefix}-BUG-{count + 1:04d}"

    @staticmethod
    def list_defects(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        page: int,
        page_size: int,
        status_filter: str | None = None,
        severity: str | None = None,
        keyword: str | None = None,
    ) -> PaginatedResponse[DefectOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(Defect).where(Defect.project_id == project_id, Defect.deleted_at.is_(None))
        if status_filter:
            stmt = stmt.where(Defect.status == status_filter)
        if severity:
            stmt = stmt.where(Defect.severity == severity)
        if keyword:
            pattern = f"%{keyword.strip()}%"
            stmt = stmt.where(or_(Defect.title.ilike(pattern), Defect.defect_key.ilike(pattern)))
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(stmt.order_by(Defect.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
        return PaginatedResponse(items=[DefectOut.model_validate(d) for d in rows], total=total, page=page, page_size=page_size)

    @staticmethod
    def create_defect(db: Session, auth: AuthContext, project_id: int, body: DefectCreate) -> DefectOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        defect = Defect(
            project_id=project_id,
            defect_key=DefectService._next_defect_key(db, project_id),
            reporter_user_id=auth.user_id,
            **body.model_dump(),
        )
        db.add(defect)
        db.flush()
        db.add(
            DefectComment(
                defect_id=defect.id,
                author_user_id=auth.user_id,
                author_name=auth.username,
                content=f"创建缺陷 {defect.defect_key}",
                is_system_event=True,
            )
        )
        record_audit(
            db,
            action="defect.create",
            resource_type="defect",
            resource_id=defect.id,
            summary=f"创建缺陷：{defect.defect_key} {defect.title}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(defect)
        return DefectOut.model_validate(defect)

    @staticmethod
    def update_defect(db: Session, auth: AuthContext, project_id: int, defect_id: int, body: DefectUpdate) -> DefectOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        defect = db.scalar(select(Defect).where(Defect.id == defect_id, Defect.project_id == project_id, Defect.deleted_at.is_(None)))
        if defect is None:
            raise AppError(404, "DEFECT_NOT_FOUND", "缺陷不存在")
        old_status = defect.status
        for k, v in body.model_dump(exclude_unset=True).items():
            setattr(defect, k, v)
        if body.status and body.status != old_status:
            db.add(
                DefectComment(
                    defect_id=defect.id,
                    author_user_id=auth.user_id,
                    author_name=auth.username,
                    content=f"状态变更：{old_status} -> {body.status}",
                    is_system_event=True,
                )
            )
        record_audit(
            db,
            action="defect.update",
            resource_type="defect",
            resource_id=defect.id,
            summary=f"更新缺陷：{defect.defect_key}（{defect.status}）",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(defect)
        return DefectOut.model_validate(defect)

    @staticmethod
    def batch_delete_or_restore(db: Session, auth: AuthContext, project_id: int, defect_ids: list[int], *, restore: bool = False) -> dict[str, int]:
        require_project_role(db, auth, project_id, min_role="tester")
        rows = db.scalars(select(Defect).where(Defect.project_id == project_id, Defect.id.in_(defect_ids))).all()
        now = None if restore else datetime.now(UTC)
        for d in rows:
            d.deleted_at = now
        db.commit()
        return {"affected": len(rows)}

    @staticmethod
    def add_comment(db: Session, auth: AuthContext, project_id: int, defect_id: int, body: DefectCommentCreate) -> DefectCommentOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        defect = db.scalar(select(Defect).where(Defect.id == defect_id, Defect.project_id == project_id, Defect.deleted_at.is_(None)))
        if defect is None:
            raise AppError(404, "DEFECT_NOT_FOUND", "缺陷不存在")
        c = DefectComment(defect_id=defect.id, author_user_id=auth.user_id, author_name=auth.username, content=body.content)
        db.add(c)
        db.commit()
        db.refresh(c)
        return DefectCommentOut.model_validate(c)

    @staticmethod
    def list_comments(db: Session, auth: AuthContext, project_id: int, defect_id: int) -> list[DefectCommentOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(select(DefectComment).where(DefectComment.defect_id == defect_id).order_by(DefectComment.id.asc())).all()
        return [DefectCommentOut.model_validate(c) for c in rows]

    @staticmethod
    def export_excel(db: Session, auth: AuthContext, project_id: int) -> bytes:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(select(Defect).where(Defect.project_id == project_id, Defect.deleted_at.is_(None)).order_by(Defect.id.desc())).all()
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Defects"
        ws.append(["编号", "标题", "严重程度", "优先级", "状态", "复现步骤", "修复记录"])
        for d in rows:
            ws.append([d.defect_key, d.title, d.severity, d.priority, d.status, d.reproduction_steps, d.fix_record])
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    # ─── 飞书受控匿名分享与审核回写 ──────────────────────────────────────────

    @staticmethod
    def create_share_batch(db: Session, auth: AuthContext, project_id: int, body: DefectShareCreate) -> DefectShareBatchOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        defects = db.scalars(
            select(Defect).where(Defect.project_id == project_id, Defect.id.in_(body.defect_ids), Defect.deleted_at.is_(None))
        ).all()
        if not defects:
            raise AppError(400, "NO_DEFECTS_SELECTED", "未找到可分享的有效缺陷")

        token = secrets.token_urlsafe(36)
        batch = DefectShareBatch(
            project_id=project_id,
            title=body.title.strip(),
            share_token=token,
            require_review_before_writeback=body.require_review_before_writeback,
            expires_at=datetime.now(UTC) + timedelta(hours=body.expires_hours),
            created_by=auth.user_id,
        )
        db.add(batch)
        db.flush()
        for d in defects:
            db.add(DefectShareItem(batch_id=batch.id, defect_id=d.id))

        # 若配置飞书机器人 Webhook，走防 SSRF 的 GuardedClient 推送
        if body.feishu_webhook_url:
            try:
                with build_guarded_client(timeout=10.0) as client:
                    resp = client.post(
                        body.feishu_webhook_url,
                        json={"msg_type": "text", "content": {"text": f"[缺陷分享] {batch.title}（共 {len(defects)} 条）令牌：{token[:8]}..."}},
                    )
                    batch.feishu_webhook_notified = resp.status_code < 400
            except (BlockedDestinationError, Exception):  # noqa: BLE001
                batch.feishu_webhook_notified = False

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
        return DefectShareBatchOut.model_validate(batch)

    @staticmethod
    def list_share_batches(db: Session, auth: AuthContext, project_id: int) -> list[DefectShareBatchOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(select(DefectShareBatch).where(DefectShareBatch.project_id == project_id).order_by(DefectShareBatch.id.desc())).all()
        return [DefectShareBatchOut.model_validate(b) for b in rows]

    @staticmethod
    def revoke_share_batch(db: Session, auth: AuthContext, project_id: int, batch_id: int) -> None:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        batch = db.scalar(select(DefectShareBatch).where(DefectShareBatch.id == batch_id, DefectShareBatch.project_id == project_id))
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
    def get_public_share(db: Session, share_token: str) -> PublicShareBatchView:
        batch = DefectService._load_valid_share_batch(db, share_token)
        rows = db.execute(
            select(DefectShareItem, Defect)
            .join(Defect, Defect.id == DefectShareItem.defect_id)
            .where(DefectShareItem.batch_id == batch.id, Defect.deleted_at.is_(None))
        ).all()
        return PublicShareBatchView(
            title=batch.title,
            expires_at=batch.expires_at,
            require_review_before_writeback=batch.require_review_before_writeback,
            items=[
                PublicSharedDefectItem(
                    share_item_id=item.id,
                    defect_id=d.id,
                    defect_key=d.defect_key,
                    title=d.title,
                    severity=d.severity,
                    priority=d.priority,
                    status=d.status,
                    reproduction_steps=d.reproduction_steps,
                    actual_result=d.actual_result,
                    expected_result=d.expected_result,
                    proposed_status=item.proposed_status,
                    proposed_fix_note=item.proposed_fix_note,
                    writeback_status=item.writeback_status,
                )
                for item, d in rows
            ],
        )

    @staticmethod
    def submit_public_feedback(
        db: Session, share_token: str, defect_id: int, body: PublicShareFeedbackRequest
    ) -> PublicSharedDefectItem:
        """开发通过匿名分享页提交处理结果：根据批次策略直接受控回写或进入待测试人员确认。"""
        batch = DefectService._load_valid_share_batch(db, share_token)
        item = db.scalar(
            select(DefectShareItem).where(DefectShareItem.batch_id == batch.id, DefectShareItem.defect_id == defect_id)
        )
        if item is None:
            raise AppError(404, "SHARED_DEFECT_NOT_FOUND", "该缺陷未在此分享批次授权范围内")
        defect = db.get(Defect, defect_id)
        assert defect is not None

        item.proposed_status = body.proposed_status
        item.proposed_fix_note = body.fix_note.strip()
        item.submitted_by_name = body.operator_name.strip()
        item.submitted_source = body.source
        item.submitted_at = datetime.now(UTC)

        if batch.require_review_before_writeback:
            item.writeback_status = "pending_review"
            db.add(
                DefectComment(
                    defect_id=defect.id,
                    author_name=f"[外部回写待审]{item.submitted_by_name}",
                    content=f"提议状态：{body.proposed_status}；说明：{item.proposed_fix_note}",
                    is_system_event=True,
                )
            )
        else:
            item.writeback_status = "applied"
            defect.status = body.proposed_status
            defect.fix_record = item.proposed_fix_note
            db.add(
                DefectComment(
                    defect_id=defect.id,
                    author_name=f"[授权回写]{item.submitted_by_name}",
                    content=f"已更新状态为 {body.proposed_status}；说明：{item.proposed_fix_note}",
                    is_system_event=True,
                )
            )

        record_audit(
            db,
            action="defect.share.feedback",
            resource_type="defect",
            resource_id=defect.id,
            summary=f"外部提交缺陷处理：{defect.defect_key} -> {body.proposed_status}（{item.writeback_status}）",
            actor_username=item.submitted_by_name,
            project_id=batch.project_id,
        )
        db.commit()
        db.refresh(item)
        db.refresh(defect)
        return PublicSharedDefectItem(
            share_item_id=item.id,
            defect_id=defect.id,
            defect_key=defect.defect_key,
            title=defect.title,
            severity=defect.severity,
            priority=defect.priority,
            status=defect.status,
            reproduction_steps=defect.reproduction_steps,
            actual_result=defect.actual_result,
            expected_result=defect.expected_result,
            proposed_status=item.proposed_status,
            proposed_fix_note=item.proposed_fix_note,
            writeback_status=item.writeback_status,
        )

    @staticmethod
    def review_share_writeback(
        db: Session, auth: AuthContext, project_id: int, share_item_id: int, body: ShareReviewDecision
    ) -> DefectOut:
        """测试人员审核外部提交的缺陷修复提案并回写正式缺陷状态。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        item = db.get(DefectShareItem, share_item_id)
        if item is None:
            raise AppError(404, "SHARE_ITEM_NOT_FOUND", "分享回写记录不存在")
        batch = db.get(DefectShareBatch, item.batch_id)
        if batch is None or batch.project_id != project_id:
            raise AppError(404, "SHARE_ITEM_NOT_FOUND", "分享回写记录不存在")
        defect = db.get(Defect, item.defect_id)
        assert defect is not None

        item.reviewed_by = auth.user_id
        item.reviewed_at = datetime.now(UTC)
        if body.approve and item.proposed_status:
            item.writeback_status = "applied"
            defect.status = item.proposed_status
            defect.fix_record = item.proposed_fix_note
            db.add(
                DefectComment(
                    defect_id=defect.id,
                    author_user_id=auth.user_id,
                    author_name=auth.username,
                    content=f"审核通过并回写状态：{defect.status}（提交人：{item.submitted_by_name}）",
                    is_system_event=True,
                )
            )
        else:
            item.writeback_status = "rejected"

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
        return DefectOut.model_validate(defect)
