"""Web UI 自动化 REST API 路由。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.execution.schemas import TestRunOut
from app.modules.web_testing.service import WebTestingService

router = APIRouter(tags=["web_testing"])


class WebPageObjectCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    url_path: str = "/"
    locators: dict[str, Any] = Field(default_factory=dict)
    description: str = ""


class WebPageObjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    name: str
    url_path: str
    locators: dict[str, Any]
    description: str
    created_at: datetime


class WebAuthProfileCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    storage_state: dict[str, Any]


class WebAuthProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    name: str
    masked_summary: str
    created_at: datetime


class WebExecuteRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    start_url: str
    steps: list[dict[str, Any]] = Field(default_factory=list)
    auth_profile_id: int | None = None
    timeout_ms: int = Field(default=10000, ge=1000, le=60000)


@router.get("/projects/{project_id}/web-pages", response_model=list[WebPageObjectOut])
def list_pages(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[WebPageObjectOut]:
    return [WebPageObjectOut.model_validate(p) for p in WebTestingService.list_page_objects(db, auth, project_id)]


@router.post("/projects/{project_id}/web-pages", response_model=WebPageObjectOut, status_code=status.HTTP_201_CREATED)
def create_page(project_id: int, body: WebPageObjectCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> WebPageObjectOut:
    return WebPageObjectOut.model_validate(
        WebTestingService.create_page_object(db, auth, project_id, name=body.name, url_path=body.url_path, locators=body.locators, description=body.description)
    )


@router.get("/projects/{project_id}/web-auth-profiles", response_model=list[WebAuthProfileOut])
def list_auth_profiles(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[WebAuthProfileOut]:
    return [WebAuthProfileOut.model_validate(p) for p in WebTestingService.list_auth_profiles(db, auth, project_id)]


@router.post("/projects/{project_id}/web-auth-profiles", response_model=WebAuthProfileOut, status_code=status.HTTP_201_CREATED)
def create_auth_profile(project_id: int, body: WebAuthProfileCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> WebAuthProfileOut:
    return WebAuthProfileOut.model_validate(
        WebTestingService.create_auth_profile(db, auth, project_id, name=body.name, storage_state=body.storage_state)
    )


@router.post("/projects/{project_id}/web-testing/execute", response_model=TestRunOut)
def execute_web_ui(project_id: int, body: WebExecuteRequest, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> TestRunOut:
    return WebTestingService.execute_web_steps(
        db,
        auth,
        project_id,
        name=body.name,
        start_url=body.start_url,
        steps=body.steps,
        auth_profile_id=body.auth_profile_id,
        timeout_ms=body.timeout_ms,
    )
