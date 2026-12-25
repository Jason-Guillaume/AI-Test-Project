"""缺陷管理与飞书受控匿名分享 REST API 路由。"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.core.pagination import PaginatedResponse
from app.modules.defects.activity_service import DefectActivityService
from app.modules.defects.analytics_service import DefectAnalyticsService
from app.modules.defects.defect_service import DefectService
from app.modules.defects.io_service import DefectIOService
from app.modules.defects.schemas import (
    DefectAnalyticsOut,
    DefectAttachmentOut,
    DefectAttachmentVisibilityUpdate,
    DefectBatchDeleteRequest,
    DefectBatchUpdateRequest,
    DefectCommentCreate,
    DefectCommentOut,
    DefectCreate,
    DefectImportResult,
    DefectOut,
    DefectShareAccessLogOut,
    DefectShareAttachmentSummaryOut,
    DefectShareBatchOut,
    DefectShareCreate,
    DefectShareItemOut,
    DefectTransitionRequest,
    DefectUpdate,
    PublicShareBatchView,
    PublicSharedDefectItem,
    PublicShareFeedbackRequest,
    ShareReviewDecision,
)
from app.modules.defects.share_service import DefectShareService

router = APIRouter(tags=["defects"])

_SAFE_INLINE_IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
_SAFE_INLINE_IMAGE_EXT_MAP = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def _resolve_safe_inline_image_type(content_type: str, file_name: str) -> str | None:
    """仅允许安全光栅图片内联预览（禁止 SVG/HTML 等主动内容），并按扩展名补齐缺失 MIME。"""
    normalized = (content_type or "").split(";")[0].strip().lower()
    if normalized == "image/jpg":
        return "image/jpeg"
    if normalized in _SAFE_INLINE_IMAGE_TYPES:
        return normalized
    if normalized == "image/svg+xml":
        return None
    return _SAFE_INLINE_IMAGE_EXT_MAP.get(Path(file_name or "").suffix.lower())


@router.get("/projects/{project_id}/defects", response_model=PaginatedResponse[DefectOut])
def list_defects(
    project_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status_filter: str | None = Query(default=None, alias="status"),
    severity: str | None = Query(default=None),
    priority: str | None = Query(default=None),
    category: str | None = Query(default=None),
    assignee_user_id: int | None = Query(default=None),
    reporter_user_id: int | None = Query(default=None),
    linked_case_id: int | None = Query(default=None),
    linked_plan_id: int | None = Query(default=None),
    linked_run_id: int | None = Query(default=None),
    keyword: str | None = Query(default=None),
    sort_by: str = Query(default="id"),
    sort_order: str = Query(default="desc"),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[DefectOut]:
    return DefectService.list_defects(
        db,
        auth,
        project_id,
        page=page,
        page_size=page_size,
        status_filter=status_filter,
        severity=severity,
        priority=priority,
        category=category,
        assignee_user_id=assignee_user_id,
        reporter_user_id=reporter_user_id,
        linked_case_id=linked_case_id,
        linked_plan_id=linked_plan_id,
        linked_run_id=linked_run_id,
        keyword=keyword,
        sort_by=sort_by,
        sort_order=sort_order,
    )


@router.get("/projects/{project_id}/defects/analytics", response_model=DefectAnalyticsOut)
def get_defect_analytics(
    project_id: int,
    days: int = Query(14, ge=1, le=90),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DefectAnalyticsOut:
    return DefectAnalyticsService.get_analytics(db, auth, project_id, days=days)


@router.get("/projects/{project_id}/defects/export-excel")
def export_defects_excel(
    project_id: int,
    defect_ids: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    severity: str | None = Query(default=None),
    priority: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> Response:
    parsed_ids = [int(x) for x in defect_ids.split(",") if x.strip().isdigit()] if defect_ids else None
    data = DefectIOService.export_excel(
        db,
        auth,
        project_id,
        defect_ids=parsed_ids,
        status_filter=status_filter,
        severity=severity,
        priority=priority,
        keyword=keyword,
    )
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=project_{project_id}_defects.xlsx"},
    )


@router.post("/projects/{project_id}/defects/import", response_model=DefectImportResult)
async def import_defects(
    project_id: int,
    file: UploadFile = File(...),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DefectImportResult:
    content = await file.read()
    return DefectIOService.import_defects(
        db, auth, project_id, filename=file.filename or "defects.xlsx", content=content
    )


@router.post("/projects/{project_id}/defects", response_model=DefectOut, status_code=status.HTTP_201_CREATED)
def create_defect(
    project_id: int,
    body: DefectCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DefectOut:
    return DefectService.create_defect(db, auth, project_id, body)


@router.get("/projects/{project_id}/defects/{defect_id}", response_model=DefectOut)
def get_defect(
    project_id: int,
    defect_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DefectOut:
    return DefectService.get_defect(db, auth, project_id, defect_id)


@router.patch("/projects/{project_id}/defects/{defect_id}", response_model=DefectOut)
def update_defect(
    project_id: int,
    defect_id: int,
    body: DefectUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DefectOut:
    return DefectService.update_defect(db, auth, project_id, defect_id, body)


@router.post("/projects/{project_id}/defects/{defect_id}/transition", response_model=DefectOut)
def transition_defect(
    project_id: int,
    defect_id: int,
    body: DefectTransitionRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DefectOut:
    return DefectService.transition_defect(db, auth, project_id, defect_id, body)


@router.post("/projects/{project_id}/defects/batch-update")
def batch_update_defects(
    project_id: int,
    body: DefectBatchUpdateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    return DefectService.batch_update(db, auth, project_id, body)


@router.post("/projects/{project_id}/defects/batch-delete")
def batch_delete_defects(
    project_id: int,
    defect_ids: list[int] | DefectBatchDeleteRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    if isinstance(defect_ids, DefectBatchDeleteRequest):
        ids, reason = defect_ids.defect_ids, defect_ids.reason
    else:
        ids, reason = defect_ids, ""
    return DefectService.batch_delete_or_restore(db, auth, project_id, ids, restore=False, reason=reason)


@router.post("/projects/{project_id}/defects/batch-restore")
def batch_restore_defects(
    project_id: int,
    defect_ids: list[int],
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    return DefectService.batch_delete_or_restore(db, auth, project_id, defect_ids, restore=True)


@router.get("/projects/{project_id}/defects/{defect_id}/comments", response_model=list[DefectCommentOut])
def list_comments(
    project_id: int,
    defect_id: int,
    event_type: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[DefectCommentOut]:
    return DefectActivityService.list_comments(db, auth, project_id, defect_id, event_type=event_type)


@router.post(
    "/projects/{project_id}/defects/{defect_id}/comments",
    response_model=DefectCommentOut,
    status_code=status.HTTP_201_CREATED,
)
def add_comment(
    project_id: int,
    defect_id: int,
    body: DefectCommentCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DefectCommentOut:
    return DefectActivityService.add_comment(db, auth, project_id, defect_id, body)


@router.get("/projects/{project_id}/defects/{defect_id}/attachments", response_model=list[DefectAttachmentOut])
def list_defect_attachments(
    project_id: int,
    defect_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[DefectAttachmentOut]:
    return DefectActivityService.list_attachments(db, auth, project_id, defect_id)


@router.post(
    "/projects/{project_id}/defects/{defect_id}/attachments",
    response_model=DefectAttachmentOut,
    status_code=status.HTTP_201_CREATED,
)
async def upload_defect_attachment(
    project_id: int,
    defect_id: int,
    file: UploadFile = File(...),
    is_internal: bool = Form(default=True),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DefectAttachmentOut:
    content = await file.read()
    return DefectActivityService.upload_attachment(
        db,
        auth,
        project_id,
        defect_id,
        filename=file.filename or "attachment.bin",
        content=content,
        content_type=file.content_type or "application/octet-stream",
        is_internal=is_internal,
    )


@router.patch(
    "/projects/{project_id}/defects/{defect_id}/attachments/{attachment_id}",
    response_model=DefectAttachmentOut,
)
def update_defect_attachment_visibility(
    project_id: int,
    defect_id: int,
    attachment_id: int,
    body: DefectAttachmentVisibilityUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DefectAttachmentOut:
    return DefectActivityService.update_attachment_visibility(
        db, auth, project_id, defect_id, attachment_id, is_internal=body.is_internal
    )


@router.get("/projects/{project_id}/defects/{defect_id}/attachments/{attachment_id}/download")
def download_defect_attachment(
    project_id: int,
    defect_id: int,
    attachment_id: int,
    inline: bool = Query(default=False),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> FileResponse:
    att, path = DefectActivityService.get_attachment_file(db, auth, project_id, defect_id, attachment_id)
    inline_type = _resolve_safe_inline_image_type(att.content_type, att.file_name) if inline else None
    return FileResponse(
        path=path,
        media_type=inline_type or att.content_type,
        filename=att.file_name,
        content_disposition_type="inline" if inline_type else "attachment",
        headers={"X-Content-Type-Options": "nosniff"},
    )


# ─── 飞书受控匿名分享管理与审核回写 ──────────────────────────────────────────


@router.get("/projects/{project_id}/defect-shares/attachment-summary", response_model=DefectShareAttachmentSummaryOut)
def get_share_attachment_summary(
    project_id: int,
    defect_ids: str = Query(default=""),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DefectShareAttachmentSummaryOut:
    parsed_ids = [int(x) for x in defect_ids.split(",") if x.strip().isdigit()]
    return DefectShareService.get_attachment_summary(db, auth, project_id, parsed_ids)


@router.get("/projects/{project_id}/defect-shares", response_model=list[DefectShareBatchOut])
def list_share_batches(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[DefectShareBatchOut]:
    return DefectShareService.list_share_batches(db, auth, project_id)


@router.post("/projects/{project_id}/defect-shares", response_model=DefectShareBatchOut, status_code=status.HTTP_201_CREATED)
def create_share_batch(
    project_id: int,
    body: DefectShareCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DefectShareBatchOut:
    return DefectShareService.create_share_batch(db, auth, project_id, body)


@router.get("/projects/{project_id}/defect-shares/{batch_id}/items", response_model=list[DefectShareItemOut])
def list_share_batch_items(
    project_id: int,
    batch_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[DefectShareItemOut]:
    return DefectShareService.list_share_items(db, auth, project_id, batch_id)


@router.get("/projects/{project_id}/defect-shares/{batch_id}/access-logs", response_model=list[DefectShareAccessLogOut])
def list_share_access_logs(
    project_id: int,
    batch_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[DefectShareAccessLogOut]:
    return DefectShareService.list_access_logs(db, auth, project_id, batch_id)


@router.post("/projects/{project_id}/defect-shares/{batch_id}/revoke", status_code=status.HTTP_204_NO_CONTENT)
def revoke_share_batch(
    project_id: int,
    batch_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> None:
    DefectShareService.revoke_share_batch(db, auth, project_id, batch_id)


@router.post("/projects/{project_id}/defect-share-items/{share_item_id}/review", response_model=DefectOut)
def review_share_writeback(
    project_id: int,
    share_item_id: int,
    body: ShareReviewDecision,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DefectOut:
    return DefectShareService.review_share_writeback(db, auth, project_id, share_item_id, body)


# ─── 匿名受控分享访问与开发回写端点（仅凭高强度令牌访问授权缺陷） ──────────


@router.get("/public/defect-shares/{share_token}", response_model=PublicShareBatchView)
def get_public_defect_share(
    share_token: str,
    request: Request,
    db: Session = Depends(get_db),
) -> PublicShareBatchView:
    client_ip = request.client.host if request.client else ""
    ua = request.headers.get("user-agent", "")
    return DefectShareService.get_public_share(db, share_token, client_ip=client_ip, user_agent=ua)


@router.post("/public/defect-shares/{share_token}/defects/{defect_id}/feedback", response_model=PublicSharedDefectItem)
def submit_public_defect_feedback(
    share_token: str,
    defect_id: int,
    body: PublicShareFeedbackRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> PublicSharedDefectItem:
    client_ip = request.client.host if request.client else ""
    ua = request.headers.get("user-agent", "")
    return DefectShareService.submit_public_feedback(
        db, share_token, defect_id, body, client_ip=client_ip, user_agent=ua
    )


@router.get("/public/defect-shares/{share_token}/defects/{defect_id}/attachments/{attachment_id}/download")
def download_public_defect_attachment(
    share_token: str,
    defect_id: int,
    attachment_id: int,
    inline: bool = Query(default=False),
    db: Session = Depends(get_db),
) -> FileResponse:
    att, path = DefectShareService.get_public_attachment_file(db, share_token, defect_id, attachment_id)
    inline_type = _resolve_safe_inline_image_type(att.content_type, att.file_name) if inline else None
    return FileResponse(
        path=path,
        media_type=inline_type or att.content_type,
        filename=att.file_name,
        content_disposition_type="inline" if inline_type else "attachment",
        headers={"X-Content-Type-Options": "nosniff"},
    )
