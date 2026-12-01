"""测试点管理路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.core.pagination import PaginatedResponse
from app.modules.test_management.schemas.points import TestPointCreate, TestPointOut, TestPointUpdate
from app.modules.test_management.services.point_service import PointService

router = APIRouter(tags=["test_management"])


@router.get("/projects/{project_id}/test-points", response_model=PaginatedResponse[TestPointOut])
def list_points(
    project_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    requirement_id: int | None = Query(default=None),
    scope_id: int | None = Query(default=None),
    strategy_id: int | None = Query(default=None),
    keyword: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[TestPointOut]:
    return PointService.list_points(
        db,
        auth,
        project_id,
        page=page,
        page_size=page_size,
        requirement_id=requirement_id,
        scope_id=scope_id,
        strategy_id=strategy_id,
        keyword=keyword,
    )


@router.post("/projects/{project_id}/test-points", response_model=TestPointOut, status_code=status.HTTP_201_CREATED)
def create_point(
    project_id: int,
    body: TestPointCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestPointOut:
    return PointService.create_point(db, auth, project_id, body)


@router.patch("/projects/{project_id}/test-points/{point_id}", response_model=TestPointOut)
def update_point(
    project_id: int,
    point_id: int,
    body: TestPointUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestPointOut:
    return PointService.update_point(db, auth, project_id, point_id, body)


@router.delete("/projects/{project_id}/test-points/{point_id}")
def delete_point(
    project_id: int,
    point_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    return PointService.delete_point(db, auth, project_id, point_id)
