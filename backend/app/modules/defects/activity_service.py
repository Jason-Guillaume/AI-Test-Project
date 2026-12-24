"""缺陷评论、变更历史与附件/截图管理服务。"""
from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.storage import resolve_artifact_path
from app.modules.defects.models import Defect, DefectAttachment, DefectComment
from app.modules.defects.schemas import DefectAttachmentOut, DefectCommentCreate, DefectCommentOut
from app.modules.execution.models import Artifact
from app.modules.execution.service import ExecutionService
from app.modules.system.service import record_audit

MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024  # 单附件上限 10MB
SCREENSHOT_CONTENT_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}


class DefectActivityService:
    """缺陷评论、变更历史与附件/截图托管服务。"""

    @staticmethod
    def _ensure_defect(db: Session, project_id: int, defect_id: int) -> Defect:
        defect = db.scalar(
            select(Defect).where(Defect.id == defect_id, Defect.project_id == project_id, Defect.deleted_at.is_(None))
        )
        if defect is None:
            raise AppError(404, "DEFECT_NOT_FOUND", "缺陷不存在")
        return defect

    @staticmethod
    def add_comment(
        db: Session, auth: AuthContext, project_id: int, defect_id: int, body: DefectCommentCreate
    ) -> DefectCommentOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        defect = DefectActivityService._ensure_defect(db, project_id, defect_id)
        comment = DefectComment(
            defect_id=defect.id,
            author_user_id=auth.user_id,
            author_name=auth.username,
            content=body.content.strip(),
            is_system_event=False,
            event_type="comment",
        )
        db.add(comment)
        db.commit()
        db.refresh(comment)
        return DefectCommentOut.model_validate(comment)

    @staticmethod
    def list_comments(
        db: Session, auth: AuthContext, project_id: int, defect_id: int, *, event_type: str | None = None
    ) -> list[DefectCommentOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        DefectActivityService._ensure_defect(db, project_id, defect_id)
        stmt = select(DefectComment).where(DefectComment.defect_id == defect_id)
        if event_type:
            stmt = stmt.where(DefectComment.event_type == event_type)
        rows = db.scalars(stmt.order_by(DefectComment.id.asc())).all()
        return [DefectCommentOut.model_validate(c) for c in rows]

    @staticmethod
    def upload_attachment(
        db: Session,
        auth: AuthContext,
        project_id: int,
        defect_id: int,
        *,
        filename: str,
        content: bytes,
        content_type: str,
        is_internal: bool = True,
    ) -> DefectAttachmentOut:
        """上传缺陷附件或截图至受控产物存储，默认标记为内部附件（匿名分享不可见）。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        defect = DefectActivityService._ensure_defect(db, project_id, defect_id)
        if not content:
            raise AppError(400, "EMPTY_ATTACHMENT", "附件内容不能为空")
        if len(content) > MAX_ATTACHMENT_BYTES:
            raise AppError(400, "ATTACHMENT_TOO_LARGE", "单个附件不能超过 10MB")

        is_screenshot = content_type.lower() in SCREENSHOT_CONTENT_TYPES or Path(filename).suffix.lower() in {
            ".png",
            ".jpg",
            ".jpeg",
            ".webp",
            ".gif",
        }
        artifact = ExecutionService.save_artifact(
            db,
            project_id=project_id,
            kind="screenshot" if is_screenshot else "attachment",
            filename=filename,
            content=content,
            content_type=content_type or "application/octet-stream",
            run_id=defect.linked_run_id,
            result_id=defect.linked_result_id,
        )
        attachment = DefectAttachment(
            project_id=project_id,
            defect_id=defect.id,
            artifact_id=artifact.id,
            file_name=artifact.name,
            content_type=artifact.content_type,
            size_bytes=artifact.size_bytes,
            is_screenshot=is_screenshot,
            is_internal=is_internal,
            uploaded_by=auth.user_id,
        )
        db.add(attachment)
        db.add(
            DefectComment(
                defect_id=defect.id,
                author_user_id=auth.user_id,
                author_name=auth.username,
                content=f"上传{'截图' if is_screenshot else '附件'}：{artifact.name}（{'内部附件' if is_internal else '可分享附件'}）",
                is_system_event=True,
                event_type="attachment",
            )
        )
        record_audit(
            db,
            action="defect.attachment.upload",
            resource_type="defect",
            resource_id=defect.id,
            summary=f"上传缺陷附件：{defect.defect_key} / {artifact.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(attachment)
        return DefectAttachmentOut.model_validate(attachment)

    @staticmethod
    def list_attachments(
        db: Session, auth: AuthContext, project_id: int, defect_id: int
    ) -> list[DefectAttachmentOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        DefectActivityService._ensure_defect(db, project_id, defect_id)
        rows = db.scalars(
            select(DefectAttachment)
            .where(DefectAttachment.defect_id == defect_id, DefectAttachment.project_id == project_id)
            .order_by(DefectAttachment.id.desc())
        ).all()
        return [DefectAttachmentOut.model_validate(r) for r in rows]

    @staticmethod
    def update_attachment_visibility(
        db: Session,
        auth: AuthContext,
        project_id: int,
        defect_id: int,
        attachment_id: int,
        *,
        is_internal: bool,
    ) -> DefectAttachmentOut:
        """切换缺陷附件的公开可见性（仅 is_internal=False 的附件可随公开分享批次展示）。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        defect = DefectActivityService._ensure_defect(db, project_id, defect_id)
        att = db.scalar(
            select(DefectAttachment).where(
                DefectAttachment.id == attachment_id,
                DefectAttachment.defect_id == defect_id,
                DefectAttachment.project_id == project_id,
            )
        )
        if att is None:
            raise AppError(404, "ATTACHMENT_NOT_FOUND", "缺陷附件不存在")
        att.is_internal = is_internal
        record_audit(
            db,
            action="defect.attachment.visibility",
            resource_type="defect",
            resource_id=defect.id,
            summary=f"调整缺陷附件可见性：{defect.defect_key} / {att.file_name} -> {'内部附件' if is_internal else '可公开分享'}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(att)
        return DefectAttachmentOut.model_validate(att)

    @staticmethod
    def get_attachment_file(
        db: Session, auth: AuthContext, project_id: int, defect_id: int, attachment_id: int
    ) -> tuple[DefectAttachment, Path]:
        require_project_role(db, auth, project_id, min_role="viewer")
        att = db.scalar(
            select(DefectAttachment).where(
                DefectAttachment.id == attachment_id,
                DefectAttachment.defect_id == defect_id,
                DefectAttachment.project_id == project_id,
            )
        )
        if att is None:
            raise AppError(404, "ATTACHMENT_NOT_FOUND", "缺陷附件不存在")
        art = db.get(Artifact, att.artifact_id)
        if art is None:
            raise AppError(404, "ARTIFACT_NOT_FOUND", "关联产物不存在")
        path = resolve_artifact_path(art.storage_path)
        if not path.exists():
            raise AppError(404, "ARTIFACT_FILE_MISSING", "附件文件不存在")
        return att, path
