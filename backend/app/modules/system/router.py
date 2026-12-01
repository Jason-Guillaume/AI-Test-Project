"""系统模块 REST API 路由（全部挂载于 /api/v1）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.auth_deps import AuthContext, get_auth_context, require_platform_admin
from app.core.database import get_db
from app.core.pagination import PaginatedResponse
from app.modules.system.models import User
from app.modules.system.schemas import (
    ApiTokenCreateRequest,
    ApiTokenCreateResponse,
    ApiTokenOut,
    AuditLogOut,
    ChangePasswordRequest,
    LoginRequest,
    OrganizationCreateRequest,
    OrganizationOut,
    OrganizationUpdateRequest,
    OrgMemberAddRequest,
    OrgMemberOut,
    OrgMemberUpdateRequest,
    RegisterRequest,
    ResetPasswordRequest,
    TokenResponse,
    UserCreateRequest,
    UserOut,
    UserUpdateRequest,
)
from app.modules.system.service import (
    ApiTokenService,
    AuditService,
    AuthService,
    OrganizationService,
    UserService,
)

router = APIRouter(tags=["system"])


# ─── 认证与当前用户 ───────────────────────────────────────────────────────────

@router.post("/auth/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def register(body: RegisterRequest, db: Session = Depends(get_db)) -> UserOut:
    return AuthService.register(db, body)


@router.post("/auth/login", response_model=TokenResponse)
def login(body: LoginRequest, db: Session = Depends(get_db)) -> TokenResponse:
    return AuthService.login(db, body)


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> None:
    AuthService.logout(db, auth)


@router.get("/auth/me", response_model=UserOut)
def get_me(
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> UserOut:
    user = db.get(User, auth.user_id)
    assert user is not None
    return UserOut.model_validate(user)


@router.post("/auth/change-password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(
    body: ChangePasswordRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> None:
    AuthService.change_password(db, auth, body)


# ─── 用户管理（平台管理员） ───────────────────────────────────────────────────

@router.get("/users", response_model=PaginatedResponse[UserOut])
def list_users(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    keyword: str | None = Query(default=None),
    is_active: bool | None = Query(default=None),
    _: AuthContext = Depends(require_platform_admin),
    db: Session = Depends(get_db),
) -> PaginatedResponse[UserOut]:
    return UserService.list_users(db, page=page, page_size=page_size, keyword=keyword, is_active=is_active)


@router.post("/users", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def create_user(
    body: UserCreateRequest,
    auth: AuthContext = Depends(require_platform_admin),
    db: Session = Depends(get_db),
) -> UserOut:
    return UserService.create_user(db, auth, body)


@router.patch("/users/{user_id}", response_model=UserOut)
def update_user(
    user_id: int,
    body: UserUpdateRequest,
    auth: AuthContext = Depends(require_platform_admin),
    db: Session = Depends(get_db),
) -> UserOut:
    return UserService.update_user(db, auth, user_id, body)


@router.post("/users/{user_id}/reset-password", status_code=status.HTTP_204_NO_CONTENT)
def reset_user_password(
    user_id: int,
    body: ResetPasswordRequest,
    auth: AuthContext = Depends(require_platform_admin),
    db: Session = Depends(get_db),
) -> None:
    UserService.reset_password(db, auth, user_id, body.new_password)


# ─── 组织与成员管理 ───────────────────────────────────────────────────────────

@router.get("/organizations", response_model=PaginatedResponse[OrganizationOut])
def list_organizations(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    keyword: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[OrganizationOut]:
    return OrganizationService.list_organizations(db, auth, page=page, page_size=page_size, keyword=keyword)


@router.post("/organizations", response_model=OrganizationOut, status_code=status.HTTP_201_CREATED)
def create_organization(
    body: OrganizationCreateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> OrganizationOut:
    return OrganizationService.create_organization(db, auth, body)


@router.get("/organizations/{organization_id}", response_model=OrganizationOut)
def get_organization(
    organization_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> OrganizationOut:
    return OrganizationService.get_organization(db, auth, organization_id)


@router.patch("/organizations/{organization_id}", response_model=OrganizationOut)
def update_organization(
    organization_id: int,
    body: OrganizationUpdateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> OrganizationOut:
    return OrganizationService.update_organization(db, auth, organization_id, body)


@router.delete("/organizations/{organization_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_organization(
    organization_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> None:
    OrganizationService.delete_organization(db, auth, organization_id)


@router.post("/organizations/{organization_id}/restore", response_model=OrganizationOut)
def restore_organization(
    organization_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> OrganizationOut:
    return OrganizationService.restore_organization(db, auth, organization_id)


@router.get("/organizations/{organization_id}/members", response_model=list[OrgMemberOut])
def list_organization_members(
    organization_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[OrgMemberOut]:
    return OrganizationService.list_members(db, auth, organization_id)


@router.post(
    "/organizations/{organization_id}/members",
    response_model=OrgMemberOut,
    status_code=status.HTTP_201_CREATED,
)
def add_organization_member(
    organization_id: int,
    body: OrgMemberAddRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> OrgMemberOut:
    return OrganizationService.add_member(db, auth, organization_id, body)


@router.patch("/organizations/{organization_id}/members/{user_id}", response_model=OrgMemberOut)
def update_organization_member(
    organization_id: int,
    user_id: int,
    body: OrgMemberUpdateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> OrgMemberOut:
    return OrganizationService.update_member(db, auth, organization_id, user_id, body)


@router.delete("/organizations/{organization_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_organization_member(
    organization_id: int,
    user_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> None:
    OrganizationService.remove_member(db, auth, organization_id, user_id)


# ─── API 令牌、操作审计与工作台概览 ──────────────────────────────────────────

@router.get("/api-tokens", response_model=list[ApiTokenOut])
def list_api_tokens(
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[ApiTokenOut]:
    return ApiTokenService.list_tokens(db, auth)


@router.post("/api-tokens", response_model=ApiTokenCreateResponse, status_code=status.HTTP_201_CREATED)
def create_api_token(
    body: ApiTokenCreateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ApiTokenCreateResponse:
    return ApiTokenService.create_token(db, auth, body)


@router.delete("/api-tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_api_token(
    token_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> None:
    ApiTokenService.revoke_token(db, auth, token_id)


@router.get("/audit-logs", response_model=PaginatedResponse[AuditLogOut])
def list_audit_logs(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    organization_id: int | None = Query(default=None),
    action: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[AuditLogOut]:
    return AuditService.list_audits(
        db, auth, page=page, page_size=page_size, organization_id=organization_id, action=action, keyword=keyword
    )
