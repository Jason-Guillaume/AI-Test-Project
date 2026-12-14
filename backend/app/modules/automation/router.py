"""平台原生本地项目与自动化流水线 REST / SSE API 路由。

已彻底移除 /ci-connections 及 Jenkins / Dagu / 云效等外部 CI 端点。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal, get_db
from app.core.deps import AuthContext, bearer_scheme, get_auth_context, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.core.storage import resolve_artifact_path
from app.modules.automation.ci_delivery_router import router as ci_delivery_router
from app.modules.automation.models import PipelineRun, PipelineStepRun
from app.modules.automation.pipeline_lifecycle_router import router as pipeline_lifecycle_router
from app.modules.automation.pipeline_run_service import resolve_step_log
from app.modules.automation.reporters import stream_log_sse
from app.modules.automation.schemas import (
    GitRepoCreate,
    GitRepoOut,
    LocalProjectCreate,
    LocalProjectOut,
    LocalProjectUpdate,
    LogPageOut,
    PipelineCreate,
    PipelineOut,
    PipelinePublishRequest,
    PipelineRerunRequest,
    PipelineRunOut,
    PipelineTriggerRequest,
    PipelineUpdate,
    PipelineValidateResponse,
    PipelineVersionOut,
)
from app.modules.automation.script_router import router as script_router
from app.modules.automation.service import AutomationService

router = APIRouter(tags=["automation"])
router.include_router(script_router)
router.include_router(ci_delivery_router)
router.include_router(pipeline_lifecycle_router)


class BranchCheckoutRequest(BaseModel):
    branch: str = Field(..., min_length=1, max_length=120)


class PipelineValidateRequest(BaseModel):
    definition_format: str = "yaml"
    definition_yaml: str = ""
    definition_json: dict[str, Any] = Field(default_factory=dict)


# ─── 授权本地项目管理 ────────────────────────────────────────────────────────


@router.get("/projects/{project_id}/local-projects", response_model=list[LocalProjectOut])
def list_local_projects(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[LocalProjectOut]:
    return AutomationService.list_local_projects(db, auth, project_id)


@router.post("/projects/{project_id}/local-projects", response_model=LocalProjectOut, status_code=status.HTTP_201_CREATED)
def create_local_project(
    project_id: int,
    body: LocalProjectCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> LocalProjectOut:
    return AutomationService.create_local_project(db, auth, project_id, body)


@router.patch("/projects/{project_id}/local-projects/{local_project_id}", response_model=LocalProjectOut)
def update_local_project(
    project_id: int,
    local_project_id: int,
    body: LocalProjectUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> LocalProjectOut:
    return AutomationService.update_local_project(db, auth, project_id, local_project_id, body)


@router.post("/projects/{project_id}/local-projects/{local_project_id}/inspect", response_model=LocalProjectOut)
def inspect_local_project(
    project_id: int,
    local_project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> LocalProjectOut:
    return AutomationService.inspect_local_project(db, auth, project_id, local_project_id)


@router.get("/projects/{project_id}/local-projects/{local_project_id}/git-status")
def get_local_project_git_status(
    project_id: int,
    local_project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return AutomationService.get_local_project_git_status(db, auth, project_id, local_project_id)


@router.post("/projects/{project_id}/local-projects/{local_project_id}/checkout")
def checkout_local_project_branch(
    project_id: int,
    local_project_id: int,
    body: BranchCheckoutRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return AutomationService.checkout_local_project_branch(db, auth, project_id, local_project_id, body.branch)


# ─── 可选远端 Git 代码来源 ──────────────────────────────────────────────────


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


# ─── 原生流水线管理与版本发布 ────────────────────────────────────────────────


@router.post("/projects/{project_id}/pipelines/validate", response_model=PipelineValidateResponse)
def validate_pipeline(
    project_id: int,
    body: PipelineValidateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PipelineValidateResponse:
    require_project_role(db, auth, project_id, min_role="viewer")
    return AutomationService.validate_pipeline_definition(
        body.definition_format, body.definition_yaml, body.definition_json
    )


@router.get("/projects/{project_id}/pipelines", response_model=list[PipelineOut])
def list_pipelines(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[PipelineOut]:
    return AutomationService.list_pipelines(db, auth, project_id)


@router.post("/projects/{project_id}/pipelines", response_model=PipelineOut, status_code=status.HTTP_201_CREATED)
def create_pipeline(
    project_id: int, body: PipelineCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> PipelineOut:
    return PipelineOut.model_validate(AutomationService.create_pipeline(db, auth, project_id, body))


@router.get("/projects/{project_id}/pipelines/{pipeline_id}", response_model=PipelineOut)
def get_pipeline(
    project_id: int, pipeline_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> PipelineOut:
    return AutomationService.get_pipeline(db, auth, project_id, pipeline_id)


@router.patch("/projects/{project_id}/pipelines/{pipeline_id}", response_model=PipelineOut)
def update_pipeline(
    project_id: int,
    pipeline_id: int,
    body: PipelineUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PipelineOut:
    return AutomationService.update_pipeline(db, auth, project_id, pipeline_id, body)


@router.post("/projects/{project_id}/pipelines/{pipeline_id}/publish", response_model=PipelineOut)
def publish_pipeline(
    project_id: int,
    pipeline_id: int,
    body: PipelinePublishRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PipelineOut:
    return AutomationService.publish_pipeline(db, auth, project_id, pipeline_id, body)


@router.get("/projects/{project_id}/pipelines/{pipeline_id}/versions", response_model=list[PipelineVersionOut])
def list_pipeline_versions(
    project_id: int, pipeline_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[PipelineVersionOut]:
    return AutomationService.list_pipeline_versions(db, auth, project_id, pipeline_id)


# ─── 触发、重跑、执行记录、实时 SSE 日志与分页下载 ───────────────────────────


@router.post("/projects/{project_id}/pipelines/{pipeline_id}/trigger", response_model=PipelineRunOut)
def trigger_pipeline(
    project_id: int,
    pipeline_id: int,
    body: PipelineTriggerRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PipelineRunOut:
    return AutomationService.trigger_pipeline_run(db, auth, project_id, pipeline_id, body)


@router.get("/projects/{project_id}/pipeline-runs", response_model=list[PipelineRunOut])
def list_pipeline_runs(
    project_id: int,
    pipeline_id: int | None = Query(default=None),
    limit: int = Query(50, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[PipelineRunOut]:
    return AutomationService.list_pipeline_runs(db, auth, project_id, pipeline_id=pipeline_id, limit=limit)


@router.get("/projects/{project_id}/pipeline-runs/paged", response_model=PaginatedResponse[PipelineRunOut])
def list_pipeline_runs_paged(
    project_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    pipeline_id: int | None = Query(default=None),
    status: str | None = Query(default=None),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[PipelineRunOut]:
    return AutomationService.list_pipeline_runs_paged(
        db,
        auth,
        project_id,
        page=page,
        page_size=page_size,
        pipeline_id=pipeline_id,
        status=status,
        date_from=date_from,
        date_to=date_to,
        keyword=keyword,
    )


@router.get("/projects/{project_id}/pipeline-runs/{pipeline_run_id}", response_model=PipelineRunOut)
def get_pipeline_run(
    project_id: int,
    pipeline_run_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PipelineRunOut:
    return AutomationService.get_pipeline_run(db, auth, project_id, pipeline_run_id)


@router.post("/projects/{project_id}/pipeline-runs/{pipeline_run_id}/rerun-failed", response_model=PipelineRunOut)
def rerun_from_failed(
    project_id: int,
    pipeline_run_id: int,
    body: PipelineRerunRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PipelineRunOut:
    return AutomationService.rerun_from_failed(db, auth, project_id, pipeline_run_id, body)


@router.get("/projects/{project_id}/pipeline-runs/{pipeline_run_id}/steps/{step_key}/logs", response_model=LogPageOut)
def get_step_logs(
    project_id: int,
    pipeline_run_id: int,
    step_key: str,
    attempt: int | None = Query(None, ge=1),
    offset: int = Query(0, ge=0),
    limit_bytes: int = Query(32768, ge=256, le=524288),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> LogPageOut:
    data = AutomationService.get_step_log_page(
        db, auth, project_id, pipeline_run_id, step_key, offset=offset, limit_bytes=limit_bytes, attempt=attempt
    )
    return LogPageOut(**data)


@router.get("/projects/{project_id}/pipeline-runs/{pipeline_run_id}/steps/{step_key}/logs/stream")
def stream_step_logs(
    project_id: int,
    pipeline_run_id: int,
    step_key: str,
    attempt: int | None = Query(None, ge=1),
    offset: int = Query(0, ge=0),
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    require_project_role(db, auth, project_id, min_role="viewer")
    run = db.scalar(
        select(PipelineRun).where(PipelineRun.id == pipeline_run_id, PipelineRun.project_id == project_id)
    )
    if run is None:
        raise AppError(404, "PIPELINE_RUN_NOT_FOUND", "流水线执行记录不存在")
    step = db.scalar(
        select(PipelineStepRun).where(
            PipelineStepRun.pipeline_run_id == pipeline_run_id,
            PipelineStepRun.step_key == step_key,
        )
    )
    if step is None:
        raise AppError(404, "STEP_NOT_FOUND", "流水线步骤不存在")
    resolve_step_log(step, project_id, attempt)
    step_id = step.id
    db.close()

    def read_state() -> tuple[str, bool]:
        with SessionLocal() as session:
            principal = get_auth_context(credentials, session)
            require_project_role(session, principal, project_id, min_role="viewer")
            current = session.get(PipelineStepRun, step_id)
            if current is None or current.pipeline_run_id != pipeline_run_id:
                raise AppError(404, "STEP_NOT_FOUND", "流水线步骤不存在")
            return resolve_step_log(current, project_id, attempt)

    return StreamingResponse(
        stream_log_sse(read_state=read_state, offset=offset),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/projects/{project_id}/pipeline-runs/{pipeline_run_id}/steps/{step_key}/logs/download")
def download_step_logs(
    project_id: int,
    pipeline_run_id: int,
    step_key: str,
    attempt: int | None = Query(None, ge=1),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> FileResponse:
    require_project_role(db, auth, project_id, min_role="viewer")
    run = db.scalar(
        select(PipelineRun).where(PipelineRun.id == pipeline_run_id, PipelineRun.project_id == project_id)
    )
    if run is None:
        raise AppError(404, "PIPELINE_RUN_NOT_FOUND", "流水线执行记录不存在")
    step = db.scalar(
        select(PipelineStepRun).where(
            PipelineStepRun.pipeline_run_id == pipeline_run_id,
            PipelineStepRun.step_key == step_key,
        )
    )
    if step is None:
        raise AppError(404, "STEP_NOT_FOUND", "流水线步骤不存在")
    storage_path, _ = resolve_step_log(step, project_id, attempt)
    if not storage_path:
        raise AppError(404, "LOG_NOT_FOUND", "步骤日志不存在")
    path = resolve_artifact_path(storage_path)
    if not path.exists():
        raise AppError(404, "LOG_FILE_MISSING", "日志文件不存在")
    return FileResponse(path=path, filename=f"run_{pipeline_run_id}_{step_key}.log", media_type="text/plain")
