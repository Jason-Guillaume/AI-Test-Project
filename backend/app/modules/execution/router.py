"""统一执行协议 API 路由（Jobs / Events SSE / Quota / TestRuns / TestResults / Artifacts）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Query, status
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context, require_project_role
from app.core.pagination import PaginatedResponse
from app.modules.execution.schemas import (
    ArtifactOut,
    JobApprovalRequest,
    JobEventOut,
    JobOut,
    JobSubmitRequest,
    ProjectQuotaOut,
    ProjectQuotaUpdate,
    TestResultOut,
    TestRunOut,
)
from app.modules.execution.service import ExecutionService

router = APIRouter(tags=["execution"])


@router.get("/projects/{project_id}/jobs", response_model=PaginatedResponse[JobOut])
def list_jobs(
    project_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    job_status: str | None = Query(default=None, alias="status"),
    job_type: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[JobOut]:
    return ExecutionService.list_jobs(
        db, auth, project_id, page=page, page_size=page_size, status=job_status, job_type=job_type
    )


@router.post("/projects/{project_id}/jobs", response_model=JobOut, status_code=status.HTTP_201_CREATED)
def submit_job(
    project_id: int,
    body: JobSubmitRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> JobOut:
    return ExecutionService.submit_job(db, auth, project_id, body)


@router.get("/projects/{project_id}/jobs/{job_id}", response_model=JobOut)
def get_job(
    project_id: int,
    job_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> JobOut:
    return ExecutionService.get_job(db, auth, project_id, job_id)


@router.post("/projects/{project_id}/jobs/{job_id}/cancel", response_model=JobOut)
def cancel_job(
    project_id: int,
    job_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> JobOut:
    return ExecutionService.cancel_job(db, auth, project_id, job_id)


@router.post("/projects/{project_id}/jobs/{job_id}/approval", response_model=JobOut)
def approve_job(
    project_id: int,
    job_id: int,
    body: JobApprovalRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> JobOut:
    return ExecutionService.approve_job(db, auth, project_id, job_id, body)


@router.get("/projects/{project_id}/jobs/{job_id}/events", response_model=list[JobEventOut])
def list_job_events(
    project_id: int,
    job_id: int,
    after_id: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=500),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[JobEventOut]:
    return ExecutionService.list_job_events(db, auth, project_id, job_id, after_id=after_id, limit=limit)


@router.get("/projects/{project_id}/jobs/{job_id}/events/stream")
def stream_job_events(
    project_id: int,
    job_id: int,
    after_id: int = Query(0, ge=0),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    require_project_role(db, auth, project_id, min_role="viewer")
    cursor = after_id
    if last_event_id and last_event_id.isdigit():
        cursor = max(cursor, int(last_event_id))
    return StreamingResponse(
        ExecutionService.stream_job_events_sse(project_id, job_id, after_id=cursor),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/projects/{project_id}/jobs/recover")
def recover_stale_jobs(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, list[int]]:
    return ExecutionService.recover_stale_jobs(db, auth, project_id)


@router.get("/projects/{project_id}/execution-quota", response_model=ProjectQuotaOut)
def get_project_quota(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ProjectQuotaOut:
    return ExecutionService.get_project_quota(db, auth, project_id)


@router.put("/projects/{project_id}/execution-quota", response_model=ProjectQuotaOut)
def update_project_quota(
    project_id: int,
    body: ProjectQuotaUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ProjectQuotaOut:
    return ExecutionService.upsert_project_quota(db, auth, project_id, body)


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


@router.get("/projects/{project_id}/test-runs/{run_id}", response_model=TestRunOut)
def get_test_run(
    project_id: int,
    run_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestRunOut:
    return ExecutionService.get_run(db, auth, project_id, run_id)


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
