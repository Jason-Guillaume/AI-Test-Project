"""测试管理与业务场景 REST API 路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Query, Response, UploadFile, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.core.pagination import PaginatedResponse
from app.modules.execution.schemas import TestRunOut
from app.modules.test_management.schemas import (
    BusinessScenarioCreate,
    BusinessScenarioOut,
    ExecuteRequest,
    TestCaseBatchDelete,
    TestCaseBatchUpdate,
    TestCaseCreate,
    TestCaseOut,
    TestCaseReviewRequest,
    TestCaseUpdate,
    TestPlanCreate,
    TestPlanOut,
    TestSuiteCreate,
    TestSuiteOut,
)
from app.modules.test_management.service import TestManagementService

router = APIRouter(tags=["test_management"])


@router.get("/projects/{project_id}/test-suites", response_model=list[TestSuiteOut])
def list_suites(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[TestSuiteOut]:
    return TestManagementService.list_suites(db, auth, project_id)


@router.post("/projects/{project_id}/test-suites", response_model=TestSuiteOut, status_code=status.HTTP_201_CREATED)
def create_suite(project_id: int, body: TestSuiteCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> TestSuiteOut:
    return TestManagementService.create_suite(db, auth, project_id, body)


@router.post("/projects/{project_id}/test-suites/{suite_id}/execute", response_model=TestRunOut)
def execute_suite(project_id: int, suite_id: int, body: ExecuteRequest, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> TestRunOut:
    return TestManagementService.execute_suite(db, auth, project_id, suite_id, body)


@router.get("/projects/{project_id}/scenarios", response_model=list[BusinessScenarioOut])
def list_scenarios(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[BusinessScenarioOut]:
    return TestManagementService.list_scenarios(db, auth, project_id)


@router.post("/projects/{project_id}/scenarios", response_model=BusinessScenarioOut, status_code=status.HTTP_201_CREATED)
def create_scenario(project_id: int, body: BusinessScenarioCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> BusinessScenarioOut:
    return TestManagementService.create_scenario(db, auth, project_id, body)


@router.post("/projects/{project_id}/scenarios/{scenario_id}/execute", response_model=TestRunOut)
def execute_scenario(project_id: int, scenario_id: int, body: ExecuteRequest, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> TestRunOut:
    return TestManagementService.execute_scenario(db, auth, project_id, scenario_id, body)


@router.get("/projects/{project_id}/test-cases", response_model=PaginatedResponse[TestCaseOut])
def list_cases(
    project_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    suite_id: int | None = Query(default=None),
    case_type: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    include_archived: bool = Query(default=False),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[TestCaseOut]:
    return TestManagementService.list_cases(
        db, auth, project_id, page=page, page_size=page_size, suite_id=suite_id, case_type=case_type, keyword=keyword, include_archived=include_archived
    )


@router.post("/projects/{project_id}/test-cases", response_model=TestCaseOut, status_code=status.HTTP_201_CREATED)
def create_case(project_id: int, body: TestCaseCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> TestCaseOut:
    return TestManagementService.create_case(db, auth, project_id, body)


@router.patch("/projects/{project_id}/test-cases/{case_id}", response_model=TestCaseOut)
def update_case(project_id: int, case_id: int, body: TestCaseUpdate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> TestCaseOut:
    return TestManagementService.update_case(db, auth, project_id, case_id, body)


@router.post("/projects/{project_id}/test-cases/{case_id}/review", response_model=TestCaseOut)
def review_case(project_id: int, case_id: int, body: TestCaseReviewRequest, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> TestCaseOut:
    return TestManagementService.review_case(db, auth, project_id, case_id, body)


@router.post("/projects/{project_id}/test-cases/{case_id}/archive", response_model=TestCaseOut)
def archive_case(project_id: int, case_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> TestCaseOut:
    return TestManagementService.archive_case(db, auth, project_id, case_id, restore=False)


@router.post("/projects/{project_id}/test-cases/{case_id}/restore", response_model=TestCaseOut)
def restore_case(project_id: int, case_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> TestCaseOut:
    return TestManagementService.archive_case(db, auth, project_id, case_id, restore=True)


@router.post("/projects/{project_id}/test-cases/batch-update")
def batch_update_cases(project_id: int, body: TestCaseBatchUpdate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> dict[str, int]:
    return TestManagementService.batch_update_cases(db, auth, project_id, body)


@router.post("/projects/{project_id}/test-cases/batch-delete")
def batch_delete_cases(project_id: int, body: TestCaseBatchDelete, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> dict[str, int]:
    return TestManagementService.batch_delete_cases(db, auth, project_id, body)


@router.get("/projects/{project_id}/test-cases/export-excel")
def export_cases_excel(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> Response:
    data = TestManagementService.export_cases_excel(db, auth, project_id)
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=project_{project_id}_cases.xlsx"},
    )


@router.post("/projects/{project_id}/test-cases/import-excel")
async def import_cases_excel(project_id: int, file: UploadFile = File(...), auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> dict[str, int]:
    return TestManagementService.import_cases_excel(db, auth, project_id, await file.read())


@router.get("/projects/{project_id}/test-plans", response_model=list[TestPlanOut])
def list_plans(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[TestPlanOut]:
    return TestManagementService.list_plans(db, auth, project_id)


@router.post("/projects/{project_id}/test-plans", response_model=TestPlanOut, status_code=status.HTTP_201_CREATED)
def create_plan(project_id: int, body: TestPlanCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> TestPlanOut:
    return TestManagementService.create_plan(db, auth, project_id, body)


@router.post("/projects/{project_id}/test-plans/{plan_id}/execute", response_model=TestRunOut)
def execute_plan(project_id: int, plan_id: int, body: ExecuteRequest, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> TestRunOut:
    return TestManagementService.execute_plan(db, auth, project_id, plan_id, body)


@router.post("/projects/{project_id}/test-runs/import-junit", response_model=TestRunOut)
async def import_junit(project_id: int, file: UploadFile = File(...), auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> TestRunOut:
    return TestManagementService.import_junit_xml(db, auth, project_id, await file.read(), run_name=f"JUnit 导入：{file.filename}")
