"""缺陷管理与飞书受控分享 REST API 路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.core.pagination import PaginatedResponse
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
from app.modules.defects.service import DefectService

router = APIRouter(tags=["defects"])


@router.get("/projects/{project_id}/defects", response_model=PaginatedResponse[DefectOut])
def list_defects(
    project_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status_filter: str | None = Query(default=None, alias="status"),
    severity: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[DefectOut]:
    return DefectService.list_defects(
        db, auth, project_id, page=page, page_size=page_size, status_filter=status_filter, severity=severity, keyword=keyword
    )


@router.post("/projects/{project_id}/defects", response_model=DefectOut, status_code=status.HTTP_201_CREATED)
def create_defect(project_id: int, body: DefectCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> DefectOut:
    return DefectService.create_defect(db, auth, project_id, body)


@router.patch("/projects/{project_id}/defects/{defect_id}", response_model=DefectOut)
def update_defect(project_id: int, defect_id: int, body: DefectUpdate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> DefectOut:
    return DefectService.update_defect(db, auth, project_id, defect_id, body)


@router.post("/projects/{project_id}/defects/batch-delete")
def batch_delete_defects(project_id: int, defect_ids: list[int], auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> dict[str, int]:
    return DefectService.batch_delete_or_restore(db, auth, project_id, defect_ids, restore=False)


@router.post("/projects/{project_id}/defects/batch-restore")
def batch_restore_defects(project_id: int, defect_ids: list[int], auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> dict[str, int]:
    return DefectService.batch_delete_or_restore(db, auth, project_id, defect_ids, restore=True)


@router.get("/projects/{project_id}/defects/{defect_id}/comments", response_model=list[DefectCommentOut])
def list_comments(project_id: int, defect_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[DefectCommentOut]:
    return DefectService.list_comments(db, auth, project_id, defect_id)


@router.post("/projects/{project_id}/defects/{defect_id}/comments", response_model=DefectCommentOut, status_code=status.HTTP_201_CREATED)
def add_comment(project_id: int, defect_id: int, body: DefectCommentCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> DefectCommentOut:
    return DefectService.add_comment(db, auth, project_id, defect_id, body)


@router.get("/projects/{project_id}/defects/export-excel")
def export_defects_excel(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> Response:
    data = DefectService.export_excel(db, auth, project_id)
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=project_{project_id}_defects.xlsx"},
    )


@router.get("/projects/{project_id}/defect-shares", response_model=list[DefectShareBatchOut])
def list_share_batches(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[DefectShareBatchOut]:
    return DefectService.list_share_batches(db, auth, project_id)


@router.post("/projects/{project_id}/defect-shares", response_model=DefectShareBatchOut, status_code=status.HTTP_201_CREATED)
def create_share_batch(project_id: int, body: DefectShareCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> DefectShareBatchOut:
    return DefectService.create_share_batch(db, auth, project_id, body)


@router.post("/projects/{project_id}/defect-shares/{batch_id}/revoke", status_code=status.HTTP_204_NO_CONTENT)
def revoke_share_batch(project_id: int, batch_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> None:
    DefectService.revoke_share_batch(db, auth, project_id, batch_id)


@router.post("/projects/{project_id}/defect-share-items/{share_item_id}/review", response_model=DefectOut)
def review_share_writeback(
    project_id: int,
    share_item_id: int,
    body: ShareReviewDecision,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DefectOut:
    return DefectService.review_share_writeback(db, auth, project_id, share_item_id, body)


# ─── 匿名受控分享访问与开发回写端点（仅凭高强度令牌访问授权缺陷） ──────────

@router.get("/public/defect-shares/{share_token}", response_model=PublicShareBatchView)
def get_public_defect_share(share_token: str, db: Session = Depends(get_db)) -> PublicShareBatchView:
    return DefectService.get_public_share(db, share_token)


@router.post("/public/defect-shares/{share_token}/defects/{defect_id}/feedback", response_model=PublicSharedDefectItem)
def submit_public_defect_feedback(
    share_token: str,
    defect_id: int,
    body: PublicShareFeedbackRequest,
    db: Session = Depends(get_db),
) -> PublicSharedDefectItem:
    return DefectService.submit_public_feedback(db, share_token, defect_id, body)
