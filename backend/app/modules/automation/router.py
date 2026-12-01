"""自动化中心 REST API 路由（纯本地执行器，禁止外部 CI 平台）。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.automation.service import AutomationService
from app.modules.execution.schemas import TestRunOut

router = APIRouter(tags=["automation"])


class CiConnectionCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    provider: Literal["local"] = "local"
    base_url: str = ""
    credential_id: int | None = None
    extra_config: dict[str, Any] = Field(default_factory=dict)


class CiConnectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    name: str
    provider: str
    base_url: str
    status: str
    created_at: datetime


class GitRepoCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    repo_url: str = Field(..., min_length=1, max_length=500)
    default_branch: str = "main"
    credential_id: int | None = None


class GitRepoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    name: str
    repo_url: str
    default_branch: str
    cached_branches: list[str]
    created_at: datetime


class PipelineCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    connection_id: int | None = None
    repository_id: int | None = None
    external_pipeline_id: str = ""
    default_params: dict[str, Any] = Field(default_factory=dict)
    notify_webhook_url: str = ""
    description: str = ""


class PipelineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    connection_id: int | None = None
    repository_id: int | None = None
    name: str
    external_pipeline_id: str
    created_at: datetime


class PipelineTriggerRequest(BaseModel):
    branch: str = "main"
    params: dict[str, Any] = Field(default_factory=dict)


@router.get("/projects/{project_id}/ci-connections", response_model=list[CiConnectionOut])
def list_connections(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[CiConnectionOut]:
    return [CiConnectionOut.model_validate(c) for c in AutomationService.list_connections(db, auth, project_id)]


@router.post("/projects/{project_id}/ci-connections", response_model=CiConnectionOut, status_code=status.HTTP_201_CREATED)
def create_connection(
    project_id: int, body: CiConnectionCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> CiConnectionOut:
    return CiConnectionOut.model_validate(AutomationService.create_connection(db, auth, project_id, body.model_dump()))


@router.get("/projects/{project_id}/git-repositories", response_model=list[GitRepoOut])
def list_repos(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[GitRepoOut]:
    return [GitRepoOut.model_validate(r) for r in AutomationService.list_repositories(db, auth, project_id)]


@router.post("/projects/{project_id}/git-repositories", response_model=GitRepoOut, status_code=status.HTTP_201_CREATED)
def create_repo(
    project_id: int, body: GitRepoCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> GitRepoOut:
    return GitRepoOut.model_validate(AutomationService.create_repository(db, auth, project_id, body.model_dump()))


@router.post("/projects/{project_id}/git-repositories/{repo_id}/sync-branches")
def sync_repo_branches(
    project_id: int, repo_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> dict[str, list[str]]:
    return {"branches": AutomationService.sync_repository_branches(db, auth, project_id, repo_id)}


@router.get("/projects/{project_id}/pipelines", response_model=list[PipelineOut])
def list_pipelines(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[PipelineOut]:
    return [PipelineOut.model_validate(p) for p in AutomationService.list_pipelines(db, auth, project_id)]


@router.post("/projects/{project_id}/pipelines", response_model=PipelineOut, status_code=status.HTTP_201_CREATED)
def create_pipeline(
    project_id: int, body: PipelineCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> PipelineOut:
    return PipelineOut.model_validate(AutomationService.create_pipeline(db, auth, project_id, body.model_dump()))


@router.post("/projects/{project_id}/pipelines/{pipeline_id}/trigger", response_model=TestRunOut)
def trigger_pipeline(
    project_id: int,
    pipeline_id: int,
    body: PipelineTriggerRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestRunOut:
    return AutomationService.trigger_pipeline(
        db, auth, project_id, pipeline_id, branch=body.branch, params=body.params
    )
