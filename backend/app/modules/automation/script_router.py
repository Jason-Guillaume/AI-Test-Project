"""自动化脚本工作区真实文件编辑、版本对比回滚与受控运行 REST API 路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.automation.script_schemas import (
    ScriptFileContentOut,
    ScriptFileDeleteOut,
    ScriptFileDiffOut,
    ScriptFileNode,
    ScriptFileRenameOut,
    ScriptFileRenameRequest,
    ScriptFileRevisionOut,
    ScriptFileRollbackRequest,
    ScriptFileSaveOut,
    ScriptFileSaveRequest,
    ScriptRunOut,
    ScriptRunRequest,
    ScriptSearchOut,
)
from app.modules.automation.script_workspace_service import ScriptWorkspaceService

router = APIRouter(tags=["automation"])


@router.get(
    "/projects/{project_id}/local-projects/{local_project_id}/files",
    response_model=list[ScriptFileNode],
)
def list_script_files(
    project_id: int,
    local_project_id: int,
    subpath: str = Query(default=""),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[ScriptFileNode]:
    return ScriptWorkspaceService.list_file_tree(db, auth, project_id, local_project_id, subpath=subpath)


@router.get(
    "/projects/{project_id}/local-projects/{local_project_id}/files/content",
    response_model=ScriptFileContentOut,
)
def read_script_file(
    project_id: int,
    local_project_id: int,
    rel_path: str = Query(..., min_length=1, max_length=500),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ScriptFileContentOut:
    return ScriptWorkspaceService.read_file(db, auth, project_id, local_project_id, rel_path=rel_path)


@router.put(
    "/projects/{project_id}/local-projects/{local_project_id}/files/content",
    response_model=ScriptFileSaveOut,
)
def save_script_file(
    project_id: int,
    local_project_id: int,
    body: ScriptFileSaveRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ScriptFileSaveOut:
    return ScriptWorkspaceService.save_file(
        db,
        auth,
        project_id,
        local_project_id,
        rel_path=body.rel_path,
        content=body.content,
        expected_sha256=body.expected_sha256,
        change_note=body.change_note,
    )


@router.post(
    "/projects/{project_id}/local-projects/{local_project_id}/files/rename",
    response_model=ScriptFileRenameOut,
)
def rename_script_file(
    project_id: int,
    local_project_id: int,
    body: ScriptFileRenameRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ScriptFileRenameOut:
    return ScriptWorkspaceService.rename_file(
        db, auth, project_id, local_project_id, old_path=body.old_path, new_path=body.new_path
    )


@router.delete(
    "/projects/{project_id}/local-projects/{local_project_id}/files/content",
    response_model=ScriptFileDeleteOut,
)
def delete_script_file(
    project_id: int,
    local_project_id: int,
    rel_path: str = Query(..., min_length=1, max_length=500),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ScriptFileDeleteOut:
    return ScriptWorkspaceService.delete_file(db, auth, project_id, local_project_id, rel_path=rel_path)


@router.get(
    "/projects/{project_id}/local-projects/{local_project_id}/files/search",
    response_model=ScriptSearchOut,
)
def search_script_files(
    project_id: int,
    local_project_id: int,
    query: str = Query(..., min_length=1, max_length=200),
    limit: int = Query(50, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ScriptSearchOut:
    return ScriptWorkspaceService.search_files(db, auth, project_id, local_project_id, query=query, limit=limit)


@router.get(
    "/projects/{project_id}/local-projects/{local_project_id}/files/revisions",
    response_model=list[ScriptFileRevisionOut],
)
def list_script_file_revisions(
    project_id: int,
    local_project_id: int,
    rel_path: str = Query(..., min_length=1, max_length=500),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[ScriptFileRevisionOut]:
    return ScriptWorkspaceService.list_revisions(db, auth, project_id, local_project_id, rel_path=rel_path)


@router.get(
    "/projects/{project_id}/local-projects/{local_project_id}/files/diff",
    response_model=ScriptFileDiffOut,
)
def diff_script_file_revisions(
    project_id: int,
    local_project_id: int,
    rel_path: str = Query(..., min_length=1, max_length=500),
    from_rev: int | None = Query(default=None, ge=1),
    to_rev: int | None = Query(default=None, ge=1),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ScriptFileDiffOut:
    return ScriptWorkspaceService.diff_revisions(
        db, auth, project_id, local_project_id, rel_path=rel_path, from_rev=from_rev, to_rev=to_rev
    )


@router.post(
    "/projects/{project_id}/local-projects/{local_project_id}/files/rollback",
    response_model=ScriptFileSaveOut,
)
def rollback_script_file(
    project_id: int,
    local_project_id: int,
    body: ScriptFileRollbackRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ScriptFileSaveOut:
    return ScriptWorkspaceService.rollback_file(
        db,
        auth,
        project_id,
        local_project_id,
        rel_path=body.rel_path,
        target_rev=body.target_rev,
        change_note=body.change_note,
    )


@router.post(
    "/projects/{project_id}/local-projects/{local_project_id}/run-script",
    response_model=ScriptRunOut,
)
def run_workspace_script_file(
    project_id: int,
    local_project_id: int,
    body: ScriptRunRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ScriptRunOut:
    return ScriptWorkspaceService.run_script_file(
        db,
        auth,
        project_id,
        local_project_id,
        rel_path=body.rel_path,
        environment_id=body.environment_id,
        timeout_seconds=body.timeout_seconds,
    )
