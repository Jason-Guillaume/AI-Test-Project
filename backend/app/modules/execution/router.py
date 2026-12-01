"""统一执行协议 API 路由（Jobs / TestRuns / TestResults / Artifacts）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.core.pagination import PaginatedResponse
from app.modules.execution.schemas import ArtifactOut, JobOut, TestResultOut, TestRunOut
from app.modules.execution.service import ExecutionService

router = APIRouter(tags=["execution"])


@router.get("/projects/{project_id}/jobs", response_model=PaginatedResponse[JobOut])
def list_jobs(
    project_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[JobOut]:
    return ExecutionService.list_jobs(db, auth, project_id, page=page, page_size=page_size)


@router.post("/projects/{project_id}/jobs/{job_id}/cancel", response_model=JobOut)
def cancel_job(
    project_id: int,
    job_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> JobOut:
    return ExecutionService.cancel_job(db, auth, project_id, job_id)


@router.get("/projects/{project_id}/test-runs", response_model=PaginatedResponse[TestRunOut])
def list_test_runs(
    project_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    run_type: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[TestRunOut]:
    return ExecutionService.list_runs(db, auth, project_id, page=page, page_size=page_size, run_type=run_type)


@router.get("/projects/{project_id}/test-runs/{run_id}/results", response_model=list[TestResultOut])
def list_run_results(
    project_id: int,
    run_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[TestResultOut]:
    return ExecutionService.list_results(db, auth, project_id, run_id)


@router.get("/projects/{project_id}/artifacts", response_model=list[ArtifactOut])
def list_artifacts(
    project_id: int,
    run_id: int | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[ArtifactOut]:
    return ExecutionService.list_artifacts(db, auth, project_id, run_id=run_id)


@router.get("/projects/{project_id}/artifacts/{artifact_id}/download")
def download_artifact(
    project_id: int,
    artifact_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> FileResponse:
    art, path = ExecutionService.get_artifact_file(db, auth, project_id, artifact_id)
    return FileResponse(path=path, filename=art.name, media_type=art.content_type)
