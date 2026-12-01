"""测试计划、历史运行、重跑失败用例与 JUnit XML 导入路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Query, UploadFile, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.execution.schemas import TestRunOut
from app.modules.test_management.schemas.suites_plans import (
    ExecuteRequest,
    TestPlanCreate,
    TestPlanDetailOut,
    TestPlanOut,
    TestPlanUpdate,
)
from app.modules.test_management.services.import_export_service import ImportExportService
from app.modules.test_management.services.plan_service import PlanService

router = APIRouter(tags=["test_management"])


@router.get("/projects/{project_id}/test-plans", response_model=list[TestPlanOut])
def list_plans(
    project_id: int,
    include_archived: bool = Query(default=False),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[TestPlanOut]:
    return PlanService.list_plans(db, auth, project_id, include_archived=include_archived)


@router.post("/projects/{project_id}/test-plans", response_model=TestPlanOut, status_code=status.HTTP_201_CREATED)
def create_plan(
    project_id: int,
    body: TestPlanCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestPlanOut:
    return PlanService.create_plan(db, auth, project_id, body)


@router.get("/projects/{project_id}/test-plans/{plan_id}", response_model=TestPlanDetailOut)
def get_plan(
    project_id: int, plan_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> TestPlanDetailOut:
    return PlanService.get_plan_detail(db, auth, project_id, plan_id)


@router.patch("/projects/{project_id}/test-plans/{plan_id}", response_model=TestPlanDetailOut)
def update_plan(
    project_id: int,
    plan_id: int,
    body: TestPlanUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestPlanDetailOut:
    return PlanService.update_plan(db, auth, project_id, plan_id, body)


@router.delete("/projects/{project_id}/test-plans/{plan_id}")
def delete_plan(
    project_id: int, plan_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> dict[str, int]:
    return PlanService.delete_plan(db, auth, project_id, plan_id)


@router.get("/projects/{project_id}/test-plans/{plan_id}/runs", response_model=list[TestRunOut])
def list_plan_runs(
    project_id: int, plan_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[TestRunOut]:
    return PlanService.list_plan_runs(db, auth, project_id, plan_id)


@router.post("/projects/{project_id}/test-plans/{plan_id}/execute", response_model=TestRunOut)
def execute_plan(
    project_id: int,
    plan_id: int,
    body: ExecuteRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestRunOut:
    return PlanService.execute_plan(db, auth, project_id, plan_id, body)


@router.post("/projects/{project_id}/test-plans/{plan_id}/runs/{run_id}/rerun-failed", response_model=TestRunOut)
def rerun_failed_plan_cases(
    project_id: int,
    plan_id: int,
    run_id: int,
    body: ExecuteRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestRunOut:
    return PlanService.rerun_failed_cases(db, auth, project_id, plan_id, run_id, body)


@router.post("/projects/{project_id}/test-runs/import-junit", response_model=TestRunOut)
async def import_junit(
    project_id: int,
    file: UploadFile = File(...),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestRunOut:
    return ImportExportService.import_junit_xml(
        db, auth, project_id, await file.read(), run_name=f"JUnit 导入：{file.filename}"
    )
