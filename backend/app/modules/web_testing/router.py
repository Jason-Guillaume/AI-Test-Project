"""Web UI 自动化 REST API 路由。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Response, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.execution.schemas import TestRunOut
from app.modules.web_testing.schemas import (
    WebAuthProfileCreate,
    WebAuthProfileOut,
    WebAuthProfileUpdate,
    WebBrowserStatusOut,
    WebDraftReviewRequest,
    WebExecuteRequest,
    WebExploreDraftOut,
    WebExploreRequest,
    WebPageObjectCloneRequest,
    WebPageObjectCreate,
    WebPageObjectOut,
    WebPageObjectUpdate,
)
from app.modules.web_testing.service import WebTestingService

router = APIRouter(tags=["web_testing"])


@router.get("/projects/{project_id}/web-testing/runtime", response_model=WebBrowserStatusOut)
def get_web_runtime_status(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WebBrowserStatusOut:
    return WebTestingService.get_runtime_status(db, auth, project_id)


@router.get("/projects/{project_id}/web-pages", response_model=list[WebPageObjectOut])
def list_pages(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[WebPageObjectOut]:
    return [WebPageObjectOut.model_validate(p) for p in WebTestingService.list_page_objects(db, auth, project_id)]


@router.post("/projects/{project_id}/web-pages", response_model=WebPageObjectOut, status_code=status.HTTP_201_CREATED)
def create_page(
    project_id: int,
    body: WebPageObjectCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WebPageObjectOut:
    return WebPageObjectOut.model_validate(
        WebTestingService.create_page_object(
            db, auth, project_id, name=body.name, url_path=body.url_path, locators=body.locators, description=body.description
        )
    )


@router.patch("/projects/{project_id}/web-pages/{page_id}", response_model=WebPageObjectOut)
def update_page(
    project_id: int,
    page_id: int,
    body: WebPageObjectUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WebPageObjectOut:
    return WebPageObjectOut.model_validate(WebTestingService.update_page_object(db, auth, project_id, page_id, body))


@router.delete("/projects/{project_id}/web-pages/{page_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_page(
    project_id: int,
    page_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> Response:
    WebTestingService.delete_page_object(db, auth, project_id, page_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/projects/{project_id}/web-pages/{page_id}/clone", response_model=WebPageObjectOut, status_code=status.HTTP_201_CREATED)
def clone_page(
    project_id: int,
    page_id: int,
    body: WebPageObjectCloneRequest | None = Body(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WebPageObjectOut:
    return WebPageObjectOut.model_validate(
        WebTestingService.clone_page_object(db, auth, project_id, page_id, new_name=body.name if body else None)
    )


@router.get("/projects/{project_id}/web-auth-profiles", response_model=list[WebAuthProfileOut])
def list_auth_profiles(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[WebAuthProfileOut]:
    return [WebAuthProfileOut.model_validate(p) for p in WebTestingService.list_auth_profiles(db, auth, project_id)]


@router.post("/projects/{project_id}/web-auth-profiles", response_model=WebAuthProfileOut, status_code=status.HTTP_201_CREATED)
def create_auth_profile(
    project_id: int,
    body: WebAuthProfileCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WebAuthProfileOut:
    return WebAuthProfileOut.model_validate(
        WebTestingService.create_auth_profile(db, auth, project_id, name=body.name, storage_state=body.storage_state)
    )


@router.patch("/projects/{project_id}/web-auth-profiles/{profile_id}", response_model=WebAuthProfileOut)
def update_auth_profile(
    project_id: int,
    profile_id: int,
    body: WebAuthProfileUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WebAuthProfileOut:
    return WebAuthProfileOut.model_validate(
        WebTestingService.update_auth_profile(db, auth, project_id, profile_id, body)
    )


@router.delete("/projects/{project_id}/web-auth-profiles/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_auth_profile(
    project_id: int,
    profile_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> Response:
    WebTestingService.delete_auth_profile(db, auth, project_id, profile_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/projects/{project_id}/web-testing/execute", response_model=TestRunOut)
def execute_web_ui(
    project_id: int,
    body: WebExecuteRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestRunOut:
    return WebTestingService.execute_web_steps(
        db,
        auth,
        project_id,
        name=body.name,
        start_url=body.start_url,
        steps=body.steps,
        case_id=body.case_id,
        browser=body.browser,
        headless=body.headless,
        viewport_width=body.viewport_width,
        viewport_height=body.viewport_height,
        environment_id=body.environment_id,
        auth_profile_id=body.auth_profile_id,
        save_auth_profile_name=body.save_auth_profile_name,
        test_data=body.test_data,
        timeout_ms=body.timeout_ms,
        max_duration_seconds=body.max_duration_seconds,
        record_trace=body.record_trace,
        allow_draft_debug=body.allow_draft_debug,
    )


@router.post("/projects/{project_id}/web-testing/runs/{run_id}/cancel")
def cancel_web_run(
    project_id: int,
    run_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return WebTestingService.cancel_run(db, auth, project_id, run_id)


@router.post("/projects/{project_id}/web-testing/explore-draft", response_model=WebExploreDraftOut, status_code=status.HTTP_201_CREATED)
def explore_web_draft(
    project_id: int,
    body: WebExploreRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WebExploreDraftOut:
    return WebTestingService.explore_and_generate_draft(db, auth, project_id, body)


@router.post("/projects/{project_id}/web-testing/drafts/{case_id}/review")
def review_web_draft(
    project_id: int,
    case_id: int,
    body: WebDraftReviewRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return WebTestingService.review_draft_case(db, auth, project_id, case_id, body)
