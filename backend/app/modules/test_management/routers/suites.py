"""测试套件树、CRUD、用例编排与执行路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.execution.schemas import TestRunOut
from app.modules.test_management.schemas.suites_plans import (
    ExecuteRequest,
    TestSuiteCreate,
    TestSuiteOut,
    TestSuiteReorderCasesRequest,
    TestSuiteTreeNode,
    TestSuiteUpdate,
)
from app.modules.test_management.services.suite_service import SuiteService

router = APIRouter(tags=["test_management"])


@router.get("/projects/{project_id}/test-suites", response_model=list[TestSuiteOut])
def list_suites(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[TestSuiteOut]:
    return SuiteService.list_suites(db, auth, project_id)


@router.get("/projects/{project_id}/test-suites/tree", response_model=list[TestSuiteTreeNode])
def get_suite_tree(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[TestSuiteTreeNode]:
    return SuiteService.get_suite_tree(db, auth, project_id)


@router.post("/projects/{project_id}/test-suites", response_model=TestSuiteOut, status_code=status.HTTP_201_CREATED)
def create_suite(
    project_id: int,
    body: TestSuiteCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestSuiteOut:
    return SuiteService.create_suite(db, auth, project_id, body)


@router.patch("/projects/{project_id}/test-suites/{suite_id}", response_model=TestSuiteOut)
def update_suite(
    project_id: int,
    suite_id: int,
    body: TestSuiteUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestSuiteOut:
    return SuiteService.update_suite(db, auth, project_id, suite_id, body)


@router.delete("/projects/{project_id}/test-suites/{suite_id}")
def delete_suite(
    project_id: int, suite_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> dict[str, int]:
    return SuiteService.delete_suite(db, auth, project_id, suite_id)


@router.post("/projects/{project_id}/test-suites/{suite_id}/reorder-cases")
def reorder_suite_cases(
    project_id: int,
    suite_id: int,
    body: TestSuiteReorderCasesRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    return SuiteService.reorder_cases(db, auth, project_id, suite_id, body)


@router.get("/projects/{project_id}/test-suites/{suite_id}/runs", response_model=list[TestRunOut])
def list_suite_runs(
    project_id: int, suite_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[TestRunOut]:
    return SuiteService.list_suite_runs(db, auth, project_id, suite_id)


@router.post("/projects/{project_id}/test-suites/{suite_id}/execute", response_model=TestRunOut)
def execute_suite(
    project_id: int,
    suite_id: int,
    body: ExecuteRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestRunOut:
    return SuiteService.execute_suite(db, auth, project_id, suite_id, body)
