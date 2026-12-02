"""项目模块 REST API 路由（全部挂载于 /api/v1）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context, require_platform_admin
from app.core.pagination import PaginatedResponse
from app.modules.projects.schemas import (
    AuthorizedTargetCreateRequest,
    AuthorizedTargetOut,
    AuthorizedTargetUpdateRequest,
    CredentialCreateRequest,
    CredentialOut,
    CredentialUpdateRequest,
    EnvironmentCreateRequest,
    EnvironmentOut,
    EnvironmentUpdateRequest,
    ProjectCreateRequest,
    ProjectMemberAddRequest,
    ProjectMemberOut,
    ProjectMemberUpdateRequest,
    ProjectOut,
    ProjectUpdateRequest,
)
from app.modules.projects.service import (
    AuthorizedTargetService,
    CredentialService,
    DashboardOverviewService,
    EnvironmentService,
    ProjectService,
)
from app.modules.system.schemas import DashboardOverviewOut

router = APIRouter(tags=["projects"])


@router.get("/projects", response_model=PaginatedResponse[ProjectOut])
def list_projects(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    organization_id: int | None = Query(default=None),
    keyword: str | None = Query(default=None),
    include_archived: bool = Query(default=False),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[ProjectOut]:
    return ProjectService.list_projects(
        db,
        auth,
        page=page,
        page_size=page_size,
        organization_id=organization_id,
        keyword=keyword,
        include_archived=include_archived,
    )


@router.post("/projects", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
def create_project(
    body: ProjectCreateRequest,
    auth: AuthContext = Depends(require_platform_admin),
    db: Session = Depends(get_db),
) -> ProjectOut:
    return ProjectService.create_project(db, auth, body)


@router.get("/projects/{project_id}", response_model=ProjectOut)
def get_project(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ProjectOut:
    return ProjectService.get_project(db, auth, project_id)


@router.patch("/projects/{project_id}", response_model=ProjectOut)
def update_project(
    project_id: int,
    body: ProjectUpdateRequest,
    auth: AuthContext = Depends(require_platform_admin),
    db: Session = Depends(get_db),
) -> ProjectOut:
    return ProjectService.update_project(db, auth, project_id, body)


@router.post("/projects/{project_id}/archive", response_model=ProjectOut)
def archive_project(
    project_id: int,
    auth: AuthContext = Depends(require_platform_admin),
    db: Session = Depends(get_db),
) -> ProjectOut:
    return ProjectService.archive_project(db, auth, project_id, restore=False)


@router.post("/projects/{project_id}/restore", response_model=ProjectOut)
def restore_project(
    project_id: int,
    auth: AuthContext = Depends(require_platform_admin),
    db: Session = Depends(get_db),
) -> ProjectOut:
    return ProjectService.archive_project(db, auth, project_id, restore=True)


@router.delete("/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project(
    project_id: int,
    auth: AuthContext = Depends(require_platform_admin),
    db: Session = Depends(get_db),
) -> None:
    ProjectService.delete_project(db, auth, project_id)


@router.post("/projects/{project_id}/undelete", response_model=ProjectOut)
def undelete_project(
    project_id: int,
    auth: AuthContext = Depends(require_platform_admin),
    db: Session = Depends(get_db),
) -> ProjectOut:
    return ProjectService.restore_deleted_project(db, auth, project_id)


@router.get("/dashboard/overview", response_model=DashboardOverviewOut, tags=["system"])
def dashboard_overview(
    auth: AuthContext = Depends(require_platform_admin),
    db: Session = Depends(get_db),
) -> DashboardOverviewOut:
    return DashboardOverviewService.get_overview(db, auth)


# ─── 项目成员 ─────────────────────────────────────────────────────────────────

@router.get("/projects/{project_id}/members", response_model=list[ProjectMemberOut])
def list_project_members(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[ProjectMemberOut]:
    return ProjectService.list_members(db, auth, project_id)


@router.post(
    "/projects/{project_id}/members",
    response_model=ProjectMemberOut,
    status_code=status.HTTP_201_CREATED,
)
def add_project_member(
    project_id: int,
    body: ProjectMemberAddRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ProjectMemberOut:
    return ProjectService.add_member(db, auth, project_id, body)


@router.patch("/projects/{project_id}/members/{user_id}", response_model=ProjectMemberOut)
def update_project_member(
    project_id: int,
    user_id: int,
    body: ProjectMemberUpdateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ProjectMemberOut:
    return ProjectService.update_member(db, auth, project_id, user_id, body)


@router.delete("/projects/{project_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_project_member(
    project_id: int,
    user_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> None:
    ProjectService.remove_member(db, auth, project_id, user_id)


# ─── 环境管理 ─────────────────────────────────────────────────────────────────

@router.get("/projects/{project_id}/environments", response_model=list[EnvironmentOut])
def list_environments(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[EnvironmentOut]:
    return EnvironmentService.list_environments(db, auth, project_id)


@router.post(
    "/projects/{project_id}/environments",
    response_model=EnvironmentOut,
    status_code=status.HTTP_201_CREATED,
)
def create_environment(
    project_id: int,
    body: EnvironmentCreateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> EnvironmentOut:
    return EnvironmentService.create_environment(db, auth, project_id, body)


@router.patch("/projects/{project_id}/environments/{env_id}", response_model=EnvironmentOut)
def update_environment(
    project_id: int,
    env_id: int,
    body: EnvironmentUpdateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> EnvironmentOut:
    return EnvironmentService.update_environment(db, auth, project_id, env_id, body)


@router.delete("/projects/{project_id}/environments/{env_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_environment(
    project_id: int,
    env_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> None:
    EnvironmentService.delete_environment(db, auth, project_id, env_id)


# ─── 凭据管理 ─────────────────────────────────────────────────────────────────

@router.get("/projects/{project_id}/credentials", response_model=list[CredentialOut])
def list_credentials(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[CredentialOut]:
    return CredentialService.list_credentials(db, auth, project_id)


@router.post(
    "/projects/{project_id}/credentials",
    response_model=CredentialOut,
    status_code=status.HTTP_201_CREATED,
)
def create_credential(
    project_id: int,
    body: CredentialCreateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> CredentialOut:
    return CredentialService.create_credential(db, auth, project_id, body)


@router.patch("/projects/{project_id}/credentials/{credential_id}", response_model=CredentialOut)
def update_credential(
    project_id: int,
    credential_id: int,
    body: CredentialUpdateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> CredentialOut:
    return CredentialService.update_credential(db, auth, project_id, credential_id, body)


@router.delete(
    "/projects/{project_id}/credentials/{credential_id}", status_code=status.HTTP_204_NO_CONTENT
)
def delete_credential(
    project_id: int,
    credential_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> None:
    CredentialService.delete_credential(db, auth, project_id, credential_id)


# ─── 授权出站目标 ─────────────────────────────────────────────────────────────

@router.get("/projects/{project_id}/targets", response_model=list[AuthorizedTargetOut])
def list_authorized_targets(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[AuthorizedTargetOut]:
    return AuthorizedTargetService.list_targets(db, auth, project_id)


@router.post(
    "/projects/{project_id}/targets",
    response_model=AuthorizedTargetOut,
    status_code=status.HTTP_201_CREATED,
)
def create_authorized_target(
    project_id: int,
    body: AuthorizedTargetCreateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AuthorizedTargetOut:
    return AuthorizedTargetService.create_target(db, auth, project_id, body)


@router.patch("/projects/{project_id}/targets/{target_id}", response_model=AuthorizedTargetOut)
def update_authorized_target(
    project_id: int,
    target_id: int,
    body: AuthorizedTargetUpdateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AuthorizedTargetOut:
    return AuthorizedTargetService.update_target(db, auth, project_id, target_id, body)


@router.delete("/projects/{project_id}/targets/{target_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_authorized_target(
    project_id: int,
    target_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> None:
    AuthorizedTargetService.delete_target(db, auth, project_id, target_id)
