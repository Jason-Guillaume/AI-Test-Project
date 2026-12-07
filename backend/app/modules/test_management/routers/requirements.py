"""测试需求、测试范围树、测试策略与覆盖率追踪路由。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.core.pagination import PaginatedResponse
from app.modules.test_management.schemas.requirements import (
    TestCoverageSummary,
    TestRequirementCreate,
    TestRequirementImportRequest,
    TestRequirementOut,
    TestRequirementUpdate,
    TestScopeCreate,
    TestScopeOut,
    TestScopeTreeNode,
    TestScopeUpdate,
    TestStrategyCreate,
    TestStrategyOut,
    TestStrategyUpdate,
)
from app.modules.test_management.services.requirement_service import RequirementService

router = APIRouter(tags=["test_management"])


@router.get("/projects/{project_id}/test-requirements", response_model=PaginatedResponse[TestRequirementOut])
def list_requirements(
    project_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    keyword: str | None = Query(default=None),
    req_status: str | None = Query(default=None, alias="status"),
    priority: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[TestRequirementOut]:
    return RequirementService.list_requirements(
        db, auth, project_id, page=page, page_size=page_size, keyword=keyword, status=req_status, priority=priority
    )


@router.post("/projects/{project_id}/test-requirements", response_model=TestRequirementOut, status_code=status.HTTP_201_CREATED)
def create_requirement(
    project_id: int,
    body: TestRequirementCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestRequirementOut:
    return RequirementService.create_requirement(db, auth, project_id, body)


@router.post("/projects/{project_id}/test-requirements/import")
def import_requirements(
    project_id: int,
    body: TestRequirementImportRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return RequirementService.import_requirements(db, auth, project_id, body)


@router.patch("/projects/{project_id}/test-requirements/{requirement_id}", response_model=TestRequirementOut)
def update_requirement(
    project_id: int,
    requirement_id: int,
    body: TestRequirementUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestRequirementOut:
    return RequirementService.update_requirement(db, auth, project_id, requirement_id, body)


@router.delete("/projects/{project_id}/test-requirements/{requirement_id}")
def delete_requirement(
    project_id: int,
    requirement_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    return RequirementService.delete_requirement(db, auth, project_id, requirement_id)


@router.get("/projects/{project_id}/test-scopes", response_model=list[TestScopeOut])
def list_scopes(
    project_id: int,
    requirement_id: int | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[TestScopeOut]:
    return RequirementService.list_scopes(db, auth, project_id, requirement_id=requirement_id)


@router.get("/projects/{project_id}/test-scopes/tree", response_model=list[TestScopeTreeNode])
def get_scope_tree(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[TestScopeTreeNode]:
    return RequirementService.get_scope_tree(db, auth, project_id)


@router.post("/projects/{project_id}/test-scopes", response_model=TestScopeOut, status_code=status.HTTP_201_CREATED)
def create_scope(
    project_id: int,
    body: TestScopeCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestScopeOut:
    return RequirementService.create_scope(db, auth, project_id, body)


@router.patch("/projects/{project_id}/test-scopes/{scope_id}", response_model=TestScopeOut)
def update_scope(
    project_id: int,
    scope_id: int,
    body: TestScopeUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestScopeOut:
    return RequirementService.update_scope(db, auth, project_id, scope_id, body)


@router.delete("/projects/{project_id}/test-scopes/{scope_id}")
def delete_scope(
    project_id: int,
    scope_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    return RequirementService.delete_scope(db, auth, project_id, scope_id)


@router.get("/projects/{project_id}/test-strategies", response_model=list[TestStrategyOut])
def list_strategies(
    project_id: int,
    requirement_id: int | None = Query(default=None),
    scope_id: int | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[TestStrategyOut]:
    return RequirementService.list_strategies(db, auth, project_id, requirement_id=requirement_id, scope_id=scope_id)


@router.post("/projects/{project_id}/test-strategies", response_model=TestStrategyOut, status_code=status.HTTP_201_CREATED)
def create_strategy(
    project_id: int,
    body: TestStrategyCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestStrategyOut:
    return RequirementService.create_strategy(db, auth, project_id, body)


@router.patch("/projects/{project_id}/test-strategies/{strategy_id}", response_model=TestStrategyOut)
def update_strategy(
    project_id: int,
    strategy_id: int,
    body: TestStrategyUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestStrategyOut:
    return RequirementService.update_strategy(db, auth, project_id, strategy_id, body)


@router.delete("/projects/{project_id}/test-strategies/{strategy_id}")
def delete_strategy(
    project_id: int,
    strategy_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    return RequirementService.delete_strategy(db, auth, project_id, strategy_id)


@router.get("/projects/{project_id}/test-coverage", response_model=TestCoverageSummary)
def get_coverage(
    project_id: int,
    days: int = Query(30, ge=1, le=365),
    environment_id: int | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestCoverageSummary:
    return RequirementService.get_coverage(db, auth, project_id, days=days, environment_id=environment_id)
