"""测试用例与接口定义安全匹配预览、确认及双向解绑/改绑子路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.test_management.schemas.api_matching import (
    ApiCasesLinkMutationOut,
    ApiCasesRebindRequest,
    ApiCasesUnbindRequest,
    AutoBindApisOut,
    AutoBindApisPreviewOut,
    AutoBindApisRequest,
    CaseApiRebindRequest,
    LinkedCaseItemOut,
    TestCaseApiLinksOut,
)
from app.modules.test_management.services.api_case_link_ops import (
    batch_rebind_api_cases,
    batch_unbind_api_cases,
    list_api_linked_cases,
    list_case_api_links,
    rebind_case_api_link,
    unbind_case_api_link,
)
from app.modules.test_management.services.api_case_match_preview import (
    confirm_auto_bind_api_cases,
    preview_auto_bind_api_cases,
)

router = APIRouter(tags=["test_management"])


@router.post("/projects/{project_id}/test-cases/auto-bind-apis/preview", response_model=AutoBindApisPreviewOut)
def preview_auto_bind_cases_to_apis(
    project_id: int,
    body: AutoBindApisRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AutoBindApisPreviewOut:
    return preview_auto_bind_api_cases(db, auth, project_id, body)


@router.post("/projects/{project_id}/test-cases/auto-bind-apis", response_model=AutoBindApisOut)
def auto_bind_cases_to_apis(
    project_id: int,
    body: AutoBindApisRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AutoBindApisOut:
    return confirm_auto_bind_api_cases(db, auth, project_id, body)


@router.get("/projects/{project_id}/test-cases/{case_id}/api-links", response_model=TestCaseApiLinksOut)
def get_case_api_links(
    project_id: int,
    case_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestCaseApiLinksOut:
    return list_case_api_links(db, auth, project_id, case_id)


@router.post("/projects/{project_id}/test-cases/{case_id}/api-links/rebind", response_model=TestCaseApiLinksOut)
def rebind_case_api(
    project_id: int,
    case_id: int,
    body: CaseApiRebindRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestCaseApiLinksOut:
    return rebind_case_api_link(db, auth, project_id, case_id, body)


@router.delete(
    "/projects/{project_id}/test-cases/{case_id}/api-links/{api_definition_id}",
    response_model=TestCaseApiLinksOut,
)
def unbind_case_api(
    project_id: int,
    case_id: int,
    api_definition_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestCaseApiLinksOut:
    return unbind_case_api_link(db, auth, project_id, case_id, api_definition_id)


@router.get("/projects/{project_id}/apis/{api_definition_id}/linked-cases", response_model=list[LinkedCaseItemOut])
def get_api_linked_cases(
    project_id: int,
    api_definition_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[LinkedCaseItemOut]:
    return list_api_linked_cases(db, auth, project_id, api_definition_id)


@router.post(
    "/projects/{project_id}/apis/{api_definition_id}/linked-cases/unbind",
    response_model=ApiCasesLinkMutationOut,
)
def unbind_api_linked_cases(
    project_id: int,
    api_definition_id: int,
    body: ApiCasesUnbindRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ApiCasesLinkMutationOut:
    return batch_unbind_api_cases(db, auth, project_id, api_definition_id, body)


@router.post(
    "/projects/{project_id}/apis/{api_definition_id}/linked-cases/rebind",
    response_model=ApiCasesLinkMutationOut,
)
def rebind_api_linked_cases(
    project_id: int,
    api_definition_id: int,
    body: ApiCasesRebindRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ApiCasesLinkMutationOut:
    return batch_rebind_api_cases(db, auth, project_id, api_definition_id, body)
